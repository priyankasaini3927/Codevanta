"""Day 8 / M9 integration: orchestrated queued AnalysisRun through worker execution.

Exercises the real lifecycle:

``enqueue_analysis_run`` -> Job + queued AnalysisRun -> ``WorkerRuntime._run_cycle``
-> ``AnalysisRunHandler.run`` -> ``AnalysisPersistenceService.persist_terminal_result``
-> lease-fenced completion/failure persistence.

Only external boundaries (GitHub HTTP, subprocess, static analyzers, AI provider,
and controlled exception injection) are faked. All database state is real in an
isolated in-memory SQLite database. No MySQL locking or concurrency is claimed.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.job_lifecycle import (
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
)
from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.repository_snapshot import RepositorySnapshot
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.analysis import ProviderFindingsEnvelope, ProviderResult, RawFinding
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import github_api_client, repository_snapshot_store
from app.services.ai_provider import AIProvider, NoopProvider
from app.services.analysis_persistence_service import AnalysisPersistenceService
from app.services.analysis_run_enqueue_service import enqueue_analysis_run
from app.services.code_analysis_service import CodeAnalysisService
from app.services.job_enqueue_service import enqueue_executable_job
from app.services.static_analysis_service import StaticAnalysisResult
from app.worker import analysis_run_handler
from app.worker.bootstrap import build_worker_registry
from app.worker.contracts import ClaimedJob
from app.worker.errors import LeaseLostError, RetryableJobError
from app.worker.runtime import WorkerRuntime

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "33333333-3333-4333-8333-333333333333"
INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ACCESS_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
SNAPSHOT_ROW_ID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
COMMIT_SHA = "a" * 40
IDEMPOTENCY_KEY = "analysis-run:integration-1"
SOURCE_CONTENT = "def alpha():\n    return 1\n"
CLOCK_BASE = (
    datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=10)
)
_EMPTY_STATIC_RESULT = StaticAnalysisResult(True, True, [], [])
_COMPLETE_STATIC_RESULT = StaticAnalysisResult(
    True,
    True,
    [
        RawFinding(
            source="ruff",
            rule_id="S105",
            title="S105",
            description="A deterministic persisted finding.",
            file_path="sample.py",
            line_number=1,
            severity="medium",
            category="security",
            confidence="medium",
            evidence_excerpt_redacted="",
        ),
        RawFinding(
            source="ruff",
            rule_id="S106",
            title="S106",
            description="A second deterministic finding.",
            file_path="sample.py",
            line_number=2,
            severity="low",
            category="security",
            confidence="medium",
            evidence_excerpt_redacted="",
        ),
    ],
    [],
)


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("M9 integration must not perform external I/O")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
    monkeypatch.setattr(subprocess, "Popen", _unexpected)


@pytest.fixture
def db_engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _disable_implicit_begin(dbapi_connection, _connection_record) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _explicit_begin(connection) -> None:
        connection.exec_driver_sql("BEGIN")

    for table in (
        User.__table__,
        GitHubInstallation.__table__,
        Repository.__table__,
        UserInstallationAccess.__table__,
        RepositorySnapshot.__table__,
        Job.__table__,
        AnalysisRun.__table__,
        Finding.__table__,
    ):
        table.create(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=db_engine,
        autoflush=False,
        expire_on_commit=False,
    )


class FakeStaticService:
    def __init__(self, result: StaticAnalysisResult) -> None:
        self.result = result
        self.calls = 0

    def run(self, input_data: Any) -> StaticAnalysisResult:
        self.calls += 1
        return self.result


class FakeProvider(AIProvider):
    name = "fake"
    model = "fake-v1"
    requires_context = False

    def __init__(self, *, unavailable: bool = False) -> None:
        self.unavailable = unavailable
        self.calls = 0

    def complete_json(
        self,
        context: Any,
        response_model: type[ProviderFindingsEnvelope],
        limits: Any,
    ) -> ProviderResult:
        self.calls += 1
        return ProviderResult(
            provider_name=self.name,
            provider_model=self.model,
            candidates=[],
            unavailable=self.unavailable,
        )


def _make_snapshot() -> RepositoryCodeSnapshot:
    source_file = RepositorySourceFile(
        repository_id=REPO_ID,
        github_repo_id=42,
        repository_name="demo",
        commit_sha=COMMIT_SHA,
        file_path="sample.py",
        file_name="sample.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(SOURCE_CONTENT.encode("utf-8")),
        source_content=SOURCE_CONTENT,
        directory_hierarchy=[],
    )
    return RepositoryCodeSnapshot(
        repository_id=REPO_ID,
        github_repo_id=42,
        repository_name="demo",
        repository_full_name="octo-a/demo",
        commit_sha=COMMIT_SHA,
        files=[source_file],
        skipped_files=[],
        total_tree_entries=1,
        selected_file_count=1,
        retrieved_file_count=1,
    )


def _seed_base_graph(factory: sessionmaker[Session]) -> None:
    with factory() as session, session.begin():
        session.add_all(
            [
                User(id=USER_ID, github_user_id=1001, username="alice"),
                GitHubInstallation(
                    id=INSTALLATION_ID,
                    installation_id=9001,
                    account_login="octo-a",
                    account_type="Organization",
                ),
                Repository(
                    id=REPO_ID,
                    installation_id=INSTALLATION_ID,
                    github_repo_id=42,
                    name="demo",
                    full_name="octo-a/demo",
                    repo_url="https://github.com/octo-a/demo",
                    default_branch="main",
                    is_active=True,
                ),
                UserInstallationAccess(
                    id=ACCESS_ID,
                    user_id=USER_ID,
                    installation_id=INSTALLATION_ID,
                    access_role="owner",
                ),
            ]
        )
    with factory() as session, session.begin():
        session.execute(
            RepositorySnapshot.__table__.insert().values(
                id=SNAPSHOT_ROW_ID,
                repository_id=REPO_ID,
                commit_sha=COMMIT_SHA,
                snapshot_json=repository_snapshot_store.serialize_snapshot(
                    _make_snapshot()
                ),
            )
        )


def _enqueue_via_orchestration(
    factory: sessionmaker[Session],
    *,
    max_attempts: int = 3,
) -> tuple[str, str, datetime]:
    with factory() as session, session.begin():
        job = enqueue_analysis_run(
            session,
            repository_id=REPO_ID,
            user_id=USER_ID,
            commit_sha=COMMIT_SHA,
            idempotency_key=IDEMPOTENCY_KEY,
            max_attempts=max_attempts,
        )
        job_id = job.id
    with factory() as session:
        run = session.scalar(select(AnalysisRun).where(AnalysisRun.job_id == job_id))
        assert run is not None
        assert run.status == "queued"
        return job_id, run.id, run.created_at


def _enqueue_legacy_job(factory: sessionmaker[Session]) -> str:
    with factory() as session, session.begin():
        job = enqueue_executable_job(
            session,
            "analysis_run",
            {
                "repository_id": REPO_ID,
                "user_id": USER_ID,
                "commit_sha": COMMIT_SHA,
            },
            IDEMPOTENCY_KEY,
            3,
        )
        return job.id


def _rows(
    factory: sessionmaker[Session],
) -> tuple[list[Job], list[AnalysisRun], list[Finding]]:
    with factory() as session:
        return (
            list(session.scalars(select(Job)).all()),
            list(session.scalars(select(AnalysisRun)).all()),
            list(session.scalars(select(Finding)).all()),
        )


def _job_row(factory: sessionmaker[Session], job_id: str) -> Job:
    with factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        return job


def _same_queued_identity(
    run: AnalysisRun, *, run_id: str, created_at: datetime, job_id: str
) -> None:
    assert run.id == run_id
    assert run.created_at == created_at
    assert run.job_id == job_id
    assert run.repository_id == REPO_ID
    assert run.commit_sha == COMMIT_SHA
    assert run.trigger_type == "manual"


def _assert_terminal_timestamps(run: AnalysisRun) -> None:
    assert run.started_at is not None
    assert run.completed_at is not None
    assert run.started_at.tzinfo is None
    assert run.completed_at.tzinfo is None
    assert run.started_at <= run.completed_at


def _install_engine(
    monkeypatch: pytest.MonkeyPatch,
    *,
    static_result: StaticAnalysisResult = _EMPTY_STATIC_RESULT,
    provider: AIProvider | None = None,
) -> None:
    """Use the real handler and engine with deterministic external boundaries."""
    monkeypatch.setattr(
        analysis_run_handler,
        "CodeAnalysisService",
        lambda **kwargs: CodeAnalysisService(
            understanding_service=kwargs.get("understanding_service"),
            persistence=kwargs.get("persistence"),
            static_service=FakeStaticService(static_result),  # type: ignore[arg-type]
            provider=provider or NoopProvider(),
        ),
    )


def _install_controlled_engine(
    monkeypatch: pytest.MonkeyPatch,
    *,
    exc: Exception | None = None,
    mutate_job: Callable[[Session], None] | None = None,
    job_id: str | None = None,
    factory: sessionmaker[Session] | None = None,
) -> Callable[[], None]:
    """Inject a failure at the external analysis-execution boundary only.

    Returns a callback that restores the real execution boundary so a later
    retry attempt can exercise the real engine again.
    """
    original = analysis_run_handler.execute_analysis_run_engine

    def _execute(**_kwargs: Any) -> Any:
        if mutate_job is not None and job_id is not None and factory is not None:
            with factory() as session, session.begin():
                mutate_job(session)
        if exc is not None:
            raise exc
        raise AssertionError("Controlled engine expected an injected exception")

    monkeypatch.setattr(analysis_run_handler, "execute_analysis_run_engine", _execute)

    def _restore() -> None:
        monkeypatch.setattr(
            analysis_run_handler, "execute_analysis_run_engine", original
        )

    return _restore


def _runtime(
    factory: Callable[[], Session],
    events: list[dict[str, Any]],
) -> WorkerRuntime:
    return WorkerRuntime(
        settings=Settings(
            DATABASE_URL="mysql+pymysql://u:p@localhost:3306/db",
            WORKER_LEASE_SECONDS=60,
            WORKER_POLL_INTERVAL_SECONDS=1,
            WORKER_ID="m9-integration-worker",
        ),
        registry=build_worker_registry(),
        session_factory=factory,
        clock=lambda: CLOCK_BASE + timedelta(seconds=1),
        event_logger=lambda **kwargs: events.append(kwargs),
        stop_check=lambda: False,
    )


# --- A + B. Queued AnalysisRun consumed in place; complete outcome ---


def test_orchestrated_queued_run_transitions_in_place_on_complete(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id, run_id, created_at = _enqueue_via_orchestration(session_factory)
    _install_engine(monkeypatch, static_result=_COMPLETE_STATIC_RESULT)
    events: list[dict[str, Any]] = []

    _runtime(session_factory, events)._run_cycle()

    jobs, runs, findings = _rows(session_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    run = runs[0]
    _same_queued_identity(run, run_id=run_id, created_at=created_at, job_id=job_id)
    assert run.status == "succeeded"
    assert run.error_message is None
    _assert_terminal_timestamps(run)
    assert len(findings) == 2
    assert {finding.analysis_id for finding in findings} == {run_id}
    assert {finding.rule_id for finding in findings} == {"S105", "S106"}
    assert jobs[0].status == JOB_STATUS_SUCCEEDED
    assert jobs[0].lease_token is None
    assert jobs[0].attempts == 1
    assert any(event.get("event") == "job.succeeded" for event in events)


# --- C. Partial-static outcome ---


def test_partial_static_maps_to_succeeded_and_preserves_queued_identity(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id, run_id, created_at = _enqueue_via_orchestration(session_factory)
    provider = FakeProvider(unavailable=True)
    _install_engine(
        monkeypatch,
        static_result=_COMPLETE_STATIC_RESULT,
        provider=provider,
    )
    events: list[dict[str, Any]] = []

    _runtime(session_factory, events)._run_cycle()

    assert provider.calls == 1
    jobs, runs, findings = _rows(session_factory)
    assert len(runs) == 1
    run = runs[0]
    _same_queued_identity(run, run_id=run_id, created_at=created_at, job_id=job_id)
    assert run.status == "succeeded"  # no partial_static AnalysisRun status
    assert run.error_message is None
    _assert_terminal_timestamps(run)
    assert len(findings) == 2
    assert {finding.analysis_id for finding in findings} == {run_id}
    assert jobs[0].status == JOB_STATUS_SUCCEEDED
    assert any(event.get("event") == "job.succeeded" for event in events)


# --- D. Failed analysis lifecycle + Job lifecycle authority ---


def test_failed_analysis_transitions_queued_run_to_failed_without_findings(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id, run_id, created_at = _enqueue_via_orchestration(session_factory)
    _install_engine(
        monkeypatch,
        static_result=StaticAnalysisResult(False, False, [], []),
    )
    events: list[dict[str, Any]] = []

    _runtime(session_factory, events)._run_cycle()

    jobs, runs, findings = _rows(session_factory)
    assert len(runs) == 1
    run = runs[0]
    _same_queued_identity(run, run_id=run_id, created_at=created_at, job_id=job_id)
    assert run.status == "failed"
    assert run.error_message == "static_analysis_unavailable"
    _assert_terminal_timestamps(run)
    assert findings == []
    assert jobs[0].status == JOB_STATUS_SUCCEEDED
    assert any(event.get("event") == "job.succeeded" for event in events)


def test_retryable_worker_failure_keeps_queued_run_until_job_retry_succeeds(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id, run_id, created_at = _enqueue_via_orchestration(session_factory, max_attempts=3)
    events: list[dict[str, Any]] = []
    restore_engine = _install_controlled_engine(
        monkeypatch,
        exc=RetryableJobError(
            "Worker job failed with a retryable error.",
            code="analysis_persistence_unavailable",
        ),
    )

    _runtime(session_factory, events)._run_cycle()

    failed_job = _job_row(session_factory, job_id)
    assert failed_job.status == JOB_STATUS_FAILED
    assert failed_job.attempts == 1
    assert failed_job.error_code == "analysis_persistence_unavailable"
    _, runs, findings = _rows(session_factory)
    assert len(runs) == 1
    _same_queued_identity(runs[0], run_id=run_id, created_at=created_at, job_id=job_id)
    assert runs[0].status == "queued"  # Job controls retry; AnalysisRun stays queued
    assert findings == []
    assert any(event.get("event") == "job.failed" for event in events)

    # Recovery requeues the same Job for another attempt within the existing budget.
    with session_factory() as session, session.begin():
        session.execute(
            Job.__table__.update()
            .where(Job.__table__.c.id == job_id)
            .values(status="queued", available_at=CLOCK_BASE - timedelta(minutes=1))
        )
    restore_engine()
    _install_engine(monkeypatch, static_result=_COMPLETE_STATIC_RESULT)
    _runtime(session_factory, events)._run_cycle()

    succeeded_job = _job_row(session_factory, job_id)
    assert succeeded_job.status == JOB_STATUS_SUCCEEDED
    assert succeeded_job.attempts == 2
    jobs, runs, findings = _rows(session_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    _same_queued_identity(runs[0], run_id=run_id, created_at=created_at, job_id=job_id)
    assert runs[0].status == "succeeded"
    assert len(findings) == 2
    assert {finding.analysis_id for finding in findings} == {run_id}


def test_job_exhaustion_leaves_orchestrated_run_queued_without_terminal_update(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id, run_id, created_at = _enqueue_via_orchestration(session_factory, max_attempts=1)
    events: list[dict[str, Any]] = []
    _install_controlled_engine(
        monkeypatch,
        exc=RetryableJobError(
            "Worker job failed with a retryable error.",
            code="analysis_persistence_unavailable",
        ),
    )

    _runtime(session_factory, events)._run_cycle()

    job = _job_row(session_factory, job_id)
    assert job.status == JOB_STATUS_EXHAUSTED
    assert job.attempts == 1
    assert job.error_code == "analysis_persistence_unavailable"
    _, runs, findings = _rows(session_factory)
    assert len(runs) == 1
    _same_queued_identity(runs[0], run_id=run_id, created_at=created_at, job_id=job_id)
    assert runs[0].status == "queued"
    assert runs[0].started_at is None
    assert runs[0].completed_at is None
    assert findings == []
    assert any(event.get("event") == "job.exhausted" for event in events)
    assert not any(event.get("event") == "job.succeeded" for event in events)


# --- E. Replay, worker failure, and lease fencing ---


def test_replay_of_terminal_result_does_not_duplicate_findings_or_run(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id, run_id, created_at = _enqueue_via_orchestration(session_factory)
    _install_engine(monkeypatch, static_result=_COMPLETE_STATIC_RESULT)
    events: list[dict[str, Any]] = []
    runtime = _runtime(session_factory, events)
    claimed: list[ClaimedJob] = []
    real_process = runtime._process_job

    def _capture(job: ClaimedJob) -> None:
        claimed.append(job)
        real_process(job)

    runtime._process_job = _capture  # type: ignore[method-assign]
    runtime._run_cycle()

    committed_job = _job_row(session_factory, job_id)
    _, runs_before, findings_before = _rows(session_factory)
    assert committed_job.status == JOB_STATUS_SUCCEEDED
    assert len(runs_before) == 1
    assert len(findings_before) == 2

    events.clear()
    runtime._process_job(claimed[0])

    assert _job_row(session_factory, job_id).status == committed_job.status
    _, runs_after, findings_after = _rows(session_factory)
    assert len(runs_after) == 1
    _same_queued_identity(
        runs_after[0], run_id=run_id, created_at=created_at, job_id=job_id
    )
    assert runs_after[0].status == "succeeded"
    assert [finding.id for finding in findings_after] == [
        finding.id for finding in findings_before
    ]
    assert any(event.get("event") == "job.lease_lost" for event in events)
    assert not any(event.get("event") == "job.succeeded" for event in events)


@pytest.mark.parametrize("scenario", ["engine_crash", "persistence_error"])
def test_worker_processing_failure_does_not_mark_analysis_run_succeeded(
    scenario: str,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id, run_id, created_at = _enqueue_via_orchestration(session_factory)
    events: list[dict[str, Any]] = []

    if scenario == "engine_crash":
        _install_controlled_engine(
            monkeypatch, exc=RuntimeError("external analysis boundary crashed")
        )
        expected_code = "handler_error"
    else:
        _install_engine(monkeypatch, static_result=_COMPLETE_STATIC_RESULT)

        def _failing_persist(*_args: Any, **_kwargs: Any) -> Any:
            raise OperationalError(
                "INSERT INTO analysis_runs ...", {}, RuntimeError("db unavailable")
            )

        monkeypatch.setattr(
            AnalysisPersistenceService, "persist_terminal_result", _failing_persist
        )
        expected_code = analysis_run_handler.ANALYSIS_PERSISTENCE_FAILED_CODE

    _runtime(session_factory, events)._run_cycle()

    job = _job_row(session_factory, job_id)
    assert job.status == JOB_STATUS_EXHAUSTED
    assert job.error_code == expected_code
    _, runs, findings = _rows(session_factory)
    assert len(runs) == 1
    _same_queued_identity(runs[0], run_id=run_id, created_at=created_at, job_id=job_id)
    assert runs[0].status == "queued"  # never incorrectly marked succeeded
    assert runs[0].started_at is None
    assert runs[0].completed_at is None
    assert findings == []
    assert any(event.get("event") == "job.exhausted" for event in events)


def test_lease_loss_during_processing_preserves_queued_run_and_fencing(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id, run_id, created_at = _enqueue_via_orchestration(session_factory)
    events: list[dict[str, Any]] = []

    def _steal_lease(session: Session) -> None:
        session.execute(
            Job.__table__.update()
            .where(Job.__table__.c.id == job_id)
            .values(lease_token=str(uuid4()))
        )

    _install_controlled_engine(
        monkeypatch,
        exc=LeaseLostError(),
        job_id=job_id,
        factory=session_factory,
        mutate_job=_steal_lease,
    )
    runtime = _runtime(session_factory, events)
    claimed: list[ClaimedJob] = []
    real_process = runtime._process_job

    def _capture(job: ClaimedJob) -> None:
        claimed.append(job)
        real_process(job)

    runtime._process_job = _capture  # type: ignore[method-assign]
    runtime._run_cycle()

    assert len(claimed) == 1
    job = _job_row(session_factory, job_id)
    assert job.status == JOB_STATUS_RUNNING
    assert job.lease_token is not None
    assert job.lease_token != claimed[0].lease_token
    _, runs, findings = _rows(session_factory)
    assert len(runs) == 1
    _same_queued_identity(runs[0], run_id=run_id, created_at=created_at, job_id=job_id)
    assert runs[0].status == "queued"
    assert findings == []
    assert any(event.get("event") == "job.lease_lost" for event in events)
    assert not any(
        event.get("event") in {"job.succeeded", "job.failed", "job.exhausted"}
        for event in events
    )


# --- F. Legacy compatibility ---


def test_legacy_job_without_precreated_analysis_run_uses_terminal_insert_path(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_legacy_job(session_factory)
    _, runs_before, _ = _rows(session_factory)
    assert runs_before == []
    _install_engine(monkeypatch, static_result=_COMPLETE_STATIC_RESULT)
    events: list[dict[str, Any]] = []

    _runtime(session_factory, events)._run_cycle()

    jobs, runs, findings = _rows(session_factory)
    assert len(jobs) == 1
    assert jobs[0].id == job_id
    assert jobs[0].status == JOB_STATUS_SUCCEEDED
    assert len(runs) == 1
    assert runs[0].job_id == job_id
    assert runs[0].status == "succeeded"
    _assert_terminal_timestamps(runs[0])
    assert len(findings) == 2
    assert {finding.analysis_id for finding in findings} == {runs[0].id}
    assert any(event.get("event") == "job.succeeded" for event in events)
