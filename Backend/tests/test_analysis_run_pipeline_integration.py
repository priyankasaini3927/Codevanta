"""End-to-end integration tests for the registered ``analysis_run`` worker path.

These tests exercise the actual production path:

``enqueue_executable_job`` -> ``WorkerRuntime._run_cycle`` (claim in a short
transaction) -> ``build_worker_registry`` -> ``AnalysisRunHandler.run`` ->
M1/M3/M5 short read sessions -> M6/M7 DB-free analysis -> M8/M9/M10 atomic
persistence -> ``JobExecutionResult`` -> lease-fenced completion/failure
persistence.

External boundaries (GitHub HTTP, subprocess, AI providers, static analyzers)
are deterministic fakes. All database state is real in isolated in-memory
SQLite databases; no production MySQL server or external API is contacted.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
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
from app.schemas.analysis import ProviderFindingsEnvelope, ProviderResult
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import (
    analysis_persistence_service,
    github_api_client,
    repository_snapshot_store,
)
from app.services.ai_provider import AIProvider, NoopProvider
from app.services.code_analysis_service import (
    AnalysisExecutionError,
    CodeAnalysisService,
)
from app.services.code_understanding_service import CodeUnderstandingService
from app.services.job_enqueue_service import enqueue_executable_job
from app.services.static_analysis_service import StaticAnalysisResult
from app.worker import analysis_run_handler
from app.worker.bootstrap import build_worker_registry
from app.worker.contracts import ClaimedJob
from app.worker.errors import LeaseLostError, RetryableJobError
from app.worker.repo_snapshot_ownership import REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE
from app.worker.runtime import WorkerRuntime

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "33333333-3333-4333-8333-333333333333"
INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ACCESS_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
SNAPSHOT_ROW_ID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
SECRET_DETAIL = "ghp_SUPERSECRET_TOKEN_DO_NOT_LEAK_99887766"
SOURCE_CONTENT = "def alpha():\n    return 1\n"
CLOCK_BASE = (
    datetime.now(UTC).replace(tzinfo=None, microsecond=0) + timedelta(minutes=10)
)
_FORBIDDEN_LEAK_FRAGMENTS = (
    SECRET_DETAIL,
    "token=",
    "IntegrityError",
    "OperationalError",
    "pydantic",
    "ValidationError",
    "SELECT",
    "INSERT",
    "analysis_runs",
    REPO_ID,
    USER_ID,
    COMMIT_SHA,
)
_WRITE_TABLE_SQL = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+([A-Za-z0-9_]+)\b",
    re.IGNORECASE,
)
_REAL_EXECUTE_ENGINE = analysis_run_handler.execute_analysis_run_engine
_EMPTY_STATIC_RESULT = StaticAnalysisResult(True, True, [], [])


class PipelineAudit:
    """Records connection checkout, transaction state, SQL, and sessions."""

    def __init__(self) -> None:
        self.enabled = False
        self.active_connections = 0
        self.open_transactions: set[int] = set()
        self.statements: list[str] = []
        self.commit_events: list[str] = []
        self.sessions: list[Session] = []
        self.closed: list[Session] = []

    @property
    def written_tables(self) -> set[str]:
        return {
            match.group(1).lower()
            for statement in self.statements
            if (match := _WRITE_TABLE_SQL.search(statement)) is not None
        }


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("M12 integration path must not perform external I/O")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
    monkeypatch.setattr(subprocess, "Popen", _unexpected)


@pytest.fixture
def audit() -> PipelineAudit:
    return PipelineAudit()


@pytest.fixture
def db_engine(audit: PipelineAudit) -> Iterator[Engine]:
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
        audit.open_transactions.add(id(connection))
        connection.exec_driver_sql("BEGIN")

    @event.listens_for(engine, "commit")
    def _on_commit(connection, *_args: Any) -> None:
        audit.open_transactions.discard(id(connection))
        if audit.enabled:
            audit.commit_events.append("commit")

    @event.listens_for(engine, "rollback")
    def _on_rollback(connection, *_args: Any) -> None:
        audit.open_transactions.discard(id(connection))

    @event.listens_for(engine, "checkout")
    def _on_checkout(*_args: Any) -> None:
        audit.active_connections += 1

    @event.listens_for(engine, "checkin")
    def _on_checkin(*_args: Any) -> None:
        audit.active_connections -= 1

    @event.listens_for(engine, "before_cursor_execute")
    def _on_sql(_conn, _cursor, statement: str, *_args: Any) -> None:
        if audit.enabled:
            audit.statements.append(statement.strip())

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


def _tracking_factory(
    real_factory: sessionmaker[Session], audit: PipelineAudit
) -> Callable[[], Session]:
    def _create() -> Session:
        session = real_factory()
        real_close = session.close

        def _close() -> None:
            if session not in audit.closed:
                audit.closed.append(session)
            real_close()

        session.close = _close  # type: ignore[method-assign]
        audit.sessions.append(session)
        return session

    return _create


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


def _seed_base_graph(
    session_factory: sessionmaker[Session],
    *,
    with_access: bool = True,
    active_repo: bool = True,
    with_snapshot: bool = True,
) -> None:
    with session_factory() as session, session.begin():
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
                    is_active=active_repo,
                ),
            ]
        )
        if with_access:
            session.add(
                UserInstallationAccess(
                    id=ACCESS_ID,
                    user_id=USER_ID,
                    installation_id=INSTALLATION_ID,
                    access_role="owner",
                )
            )
    if with_snapshot:
        with session_factory() as session, session.begin():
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


def _enqueue_job(
    session_factory: sessionmaker[Session],
    *,
    max_attempts: int = 3,
    idempotency_key: str | None = None,
) -> str:
    with session_factory() as session, session.begin():
        job = enqueue_executable_job(
            session,
            "analysis_run",
            {
                "repository_id": REPO_ID,
                "user_id": USER_ID,
                "commit_sha": COMMIT_SHA,
            },
            idempotency_key or f"analysis-run:{REPO_ID}:{uuid4()}",
            max_attempts,
        )
        return job.id


def _job_row(session_factory: sessionmaker[Session], job_id: str) -> dict[str, Any]:
    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        return {column.name: getattr(job, column.name) for column in Job.__table__.columns}


def _analysis_rows(session_factory: sessionmaker[Session]) -> list[AnalysisRun]:
    with session_factory() as session:
        return list(session.scalars(select(AnalysisRun)).all())


def _finding_rows(session_factory: sessionmaker[Session]) -> list[Finding]:
    with session_factory() as session:
        return list(session.scalars(select(Finding)).all())


def _raw_snapshot_json(session_factory: sessionmaker[Session]) -> Any:
    with session_factory() as session:
        return session.scalar(select(RepositorySnapshot.__table__.c.snapshot_json))


def _runtime(
    tracked_factory: Callable[[], Session],
    events: list[dict[str, Any]],
    *,
    clock: Callable[[], datetime] | None = None,
) -> WorkerRuntime:
    return WorkerRuntime(
        settings=Settings(
            DATABASE_URL="mysql+pymysql://u:p@localhost:3306/db",
            WORKER_LEASE_SECONDS=60,
            WORKER_POLL_INTERVAL_SECONDS=1,
            WORKER_ID="m12-integration-worker",
        ),
        registry=build_worker_registry(),
        session_factory=tracked_factory,
        clock=clock or (lambda: CLOCK_BASE + timedelta(seconds=1)),
        event_logger=lambda **kwargs: events.append(kwargs),
        stop_check=lambda: False,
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


class SpyUnderstandingService(CodeUnderstandingService):
    """Real Day 6 understanding service that audits its DB-free execution."""

    def __init__(
        self,
        audit: PipelineAudit,
        tracked_factory: Callable[[], Session] | None = None,
        *,
        job_id: str | None = None,
        observed_states: list[str] | None = None,
    ) -> None:
        super().__init__()
        self.audit = audit
        self.tracked_factory = tracked_factory
        self.job_id = job_id
        self.observed_states = observed_states
        self.calls = 0
        self.context: dict[str, Any] = {}

    def understand_repository_code(self, snapshot: Any) -> Any:
        self.calls += 1
        self.context = {
            "active_connections": self.audit.active_connections,
            "open_transactions": len(self.audit.open_transactions),
            "statement_count": len(self.audit.statements),
        }
        if (
            self.tracked_factory is not None
            and self.job_id is not None
            and self.observed_states is not None
        ):
            with self.tracked_factory() as probe:
                job = probe.get(Job, self.job_id)
                self.observed_states.append(job.status if job is not None else "missing")
        return super().understand_repository_code(snapshot)


def _install_real_engine(
    monkeypatch: pytest.MonkeyPatch,
    audit: PipelineAudit,
    tracked_factory: Callable[[], Session] | None = None,
    *,
    static_result: StaticAnalysisResult = _EMPTY_STATIC_RESULT,
    provider: AIProvider | None = None,
    job_id: str | None = None,
    observed_states: list[str] | None = None,
) -> SpyUnderstandingService:
    understanding = SpyUnderstandingService(
        audit, tracked_factory, job_id=job_id, observed_states=observed_states
    )
    monkeypatch.setattr(
        analysis_run_handler,
        "resolve_analysis_understanding_service",
        lambda **_kwargs: understanding,
    )
    monkeypatch.setattr(
        analysis_run_handler,
        "execute_analysis_run_engine",
        _REAL_EXECUTE_ENGINE,
    )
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
    return understanding


def _install_controlled_engine(
    monkeypatch: pytest.MonkeyPatch,
    audit: PipelineAudit,
    tracked_factory: Callable[[], Session] | None = None,
    *,
    exc: Exception | None = None,
    result: Any = None,
    job_id: str | None = None,
    observed_states: list[str] | None = None,
    mutate_job: Callable[[Session], None] | None = None,
) -> list[dict[str, Any]]:
    contexts: list[dict[str, Any]] = []
    real_execute = analysis_run_handler.execute_analysis_run_engine

    def _execute(**kwargs: Any) -> Any:
        contexts.append(
            {
                "active_connections": audit.active_connections,
                "open_transactions": set(audit.open_transactions),
            }
        )
        if tracked_factory is not None and job_id is not None:
            with tracked_factory() as probe:
                job = probe.get(Job, job_id)
                if observed_states is not None:
                    observed_states.append(job.status if job is not None else "missing")
                if mutate_job is not None:
                    mutate_job(probe)
                    probe.commit()
        if exc is not None:
            raise exc
        if result is not None:
            return result
        return real_execute(**kwargs)

    monkeypatch.setattr(analysis_run_handler, "execute_analysis_run_engine", _execute)
    return contexts


def _assert_no_leaks(audit: PipelineAudit) -> None:
    assert audit.active_connections == 0
    assert audit.open_transactions == set()
    assert audit.sessions != []
    assert audit.closed == audit.sessions
    assert all(session.get_transaction() is None for session in audit.sessions)


def _assert_safe_text(value: str | None) -> None:
    assert value is not None
    rendered = str(value)
    for fragment in _FORBIDDEN_LEAK_FRAGMENTS:
        assert fragment not in rendered


def test_happy_path_through_real_worker_registry_runtime_and_persistence(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    job_states_during_engine: list[str] = []
    understanding = _install_real_engine(
        monkeypatch,
        audit,
        tracked,
        job_id=job_id,
        observed_states=job_states_during_engine,
    )

    audit.enabled = True
    runtime = _runtime(tracked, events)
    runtime._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_SUCCEEDED
    assert row["attempts"] == 1
    assert row["lease_token"] is None
    assert row["lease_expires_at"] is None
    assert row["completed_at"] == CLOCK_BASE + timedelta(seconds=1)
    assert row["error_code"] is None
    assert row["last_error"] is None

    runs = _analysis_rows(session_factory)
    findings = _finding_rows(session_factory)
    assert len(runs) == 1
    assert runs[0].job_id == job_id
    assert runs[0].repository_id == REPO_ID
    assert runs[0].commit_sha == COMMIT_SHA
    assert runs[0].status == "succeeded"
    assert runs[0].error_message is None
    assert findings == []

    assert understanding.calls == 1
    assert understanding.context["active_connections"] == 0
    assert understanding.context["open_transactions"] == 0
    assert job_states_during_engine == [JOB_STATUS_RUNNING] * understanding.calls
    assert any(event.get("event") == "job.succeeded" for event in events)
    assert any(event.get("event") == "job.started" for event in events)
    assert audit.written_tables == {"jobs", "analysis_runs"}
    # Recovery scan, claim, handler persistence, and terminal completion.
    assert audit.commit_events == ["commit", "commit", "commit", "commit"]
    _assert_no_leaks(audit)


def test_partial_static_analysis_persists_partial_result_and_completes_job(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.schemas.analysis import RawFinding

    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    static_result = StaticAnalysisResult(
        True,
        True,
        [
            RawFinding(
                source="ruff",
                rule_id="S105",
                title="S105",
                description="A deterministic finding.",
                file_path="sample.py",
                line_number=1,
                severity="medium",
                category="security",
                confidence="medium",
                evidence_excerpt_redacted="",
            )
        ],
        [],
    )
    _install_real_engine(
        monkeypatch,
        audit,
        tracked,
        static_result=static_result,
        provider=FakeProvider(unavailable=True),
    )

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_SUCCEEDED
    runs = _analysis_rows(session_factory)
    findings = _finding_rows(session_factory)
    assert len(runs) == 1
    assert runs[0].job_id == job_id
    assert runs[0].status == "succeeded"
    assert len(findings) == 1
    assert findings[0].analysis_id == runs[0].id
    assert findings[0].rule_id == "S105"
    assert findings[0].file_path == "sample.py"
    assert audit.written_tables == {"jobs", "analysis_runs", "findings"}
    assert any(event.get("event") == "job.succeeded" for event in events)
    _assert_no_leaks(audit)


def test_engine_failed_outcome_persists_failed_analysis_run_without_findings(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    _install_real_engine(
        monkeypatch,
        audit,
        tracked,
        static_result=StaticAnalysisResult(False, False, [], []),
    )

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_SUCCEEDED
    runs = _analysis_rows(session_factory)
    assert len(runs) == 1
    assert runs[0].job_id == job_id
    assert runs[0].status == "failed"
    assert runs[0].error_message == "static_analysis_unavailable"
    assert _finding_rows(session_factory) == []
    assert any(event.get("event") == "job.succeeded" for event in events)
    assert audit.written_tables == {"jobs", "analysis_runs"}
    _assert_no_leaks(audit)


def test_analysis_execution_error_records_failed_run_and_completes_job(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    contexts = _install_controlled_engine(
        monkeypatch,
        audit,
        tracked,
        exc=AnalysisExecutionError("static_analysis_unavailable"),
    )

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    assert contexts == [{"active_connections": 0, "open_transactions": set()}]
    assert _job_row(session_factory, job_id)["status"] == JOB_STATUS_SUCCEEDED
    runs = _analysis_rows(session_factory)
    assert len(runs) == 1
    assert runs[0].status == "failed"
    assert runs[0].error_message == "static_analysis_unavailable"
    assert _finding_rows(session_factory) == []
    _assert_no_leaks(audit)


def test_invalid_payload_is_rejected_safely_with_no_analysis_persistence(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    runtime = _runtime(tracked, events)

    # Claim a real live job, then simulate a corrupt payload handoff to the
    # handler (the enqueue/claim boundaries normally reject this earlier).
    claimed_rows: list[ClaimedJob] = []
    real_process = runtime._process_job

    def _capture(job: ClaimedJob) -> None:
        claimed_rows.append(job)
        object.__setattr__(
            job,
            "payload",
            MappingProxyType(
                {
                    "repository_id": REPO_ID,
                    "user_id": USER_ID,
                    "commit_sha": COMMIT_SHA,
                    "token": SECRET_DETAIL,
                }
            ),
        )
        real_process(job)

    runtime._process_job = _capture  # type: ignore[method-assign]
    audit.enabled = True
    runtime._run_cycle()
    audit.enabled = False

    assert len(claimed_rows) == 1
    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_EXHAUSTED
    assert row["error_code"] == analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE
    assert row["last_error"] == analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_MESSAGE
    assert _analysis_rows(session_factory) == []
    assert _finding_rows(session_factory) == []
    assert any(event.get("event") == "job.exhausted" for event in events)
    for recorded_event in events:
        for value in recorded_event.values():
            if isinstance(value, str):
                assert SECRET_DETAIL not in value
    _assert_no_leaks(audit)


@pytest.mark.parametrize("scenario", ["no_access", "inactive_repo"])
def test_ownership_denial_is_terminal_with_no_analysis_writes(
    scenario: str,
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
) -> None:
    _seed_base_graph(
        session_factory,
        with_access=scenario != "no_access",
        active_repo=scenario != "inactive_repo",
    )
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_EXHAUSTED
    assert row["error_code"] == "repo_snapshot_access_denied"
    assert row["last_error"] == REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE
    assert _analysis_rows(session_factory) == []
    assert _finding_rows(session_factory) == []
    assert any(event.get("event") == "job.exhausted" for event in events)
    assert audit.written_tables == {"jobs"}
    _assert_no_leaks(audit)


@pytest.mark.parametrize("scenario", ["missing", "corrupt"])
def test_missing_and_corrupt_snapshot_fail_terminal_without_repair(
    scenario: str,
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
) -> None:
    _seed_base_graph(session_factory, with_snapshot=scenario != "missing")
    if scenario == "corrupt":
        with session_factory() as session, session.begin():
            session.execute(
                RepositorySnapshot.__table__.update()
                .where(RepositorySnapshot.__table__.c.id == SNAPSHOT_ROW_ID)
                .values(snapshot_json={"unexpected": "field"})
            )
    raw_before = _raw_snapshot_json(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_EXHAUSTED
    assert row["error_code"] == (
        analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE
        if scenario == "missing"
        else analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE
    )
    assert row["last_error"] == analysis_run_handler.ANALYSIS_SNAPSHOT_MESSAGE
    assert _analysis_rows(session_factory) == []
    assert _raw_snapshot_json(session_factory) == raw_before
    assert audit.written_tables == {"jobs"}
    assert any(event.get("event") == "job.exhausted" for event in events)
    _assert_no_leaks(audit)


def test_engine_identity_mismatch_is_terminal_without_analysis_writes(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.schemas.analysis import AnalysisSummary, RepositoryAnalysisResult

    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    wrong_commit_result = RepositoryAnalysisResult(
        repository_id=REPO_ID,
        github_repo_id=42,
        commit_sha=OTHER_COMMIT_SHA,
        input_digest="c" * 64,
        understanding_digest="d" * 64,
        outcome="complete",
        findings=[],
        summary=AnalysisSummary(
            files_analyzed=1,
            files_skipped=0,
            files_errored=0,
            raw_finding_count=0,
            validated_finding_count=0,
            analyzers=[],
            provider_name="noop",
        ),
        issues=[],
        error_message=None,
        started_at=CLOCK_BASE,
        completed_at=CLOCK_BASE,
    )
    _install_controlled_engine(monkeypatch, audit, tracked, result=wrong_commit_result)

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_EXHAUSTED
    assert row["error_code"] == analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE
    assert row["last_error"] == analysis_run_handler.ANALYSIS_INPUT_INVALID_MESSAGE
    assert _analysis_rows(session_factory) == []
    assert _finding_rows(session_factory) == []
    assert audit.written_tables == {"jobs"}
    _assert_no_leaks(audit)


def test_retryable_failure_stays_retryable_with_no_analysis_rows(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory, max_attempts=3)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    _install_controlled_engine(
        monkeypatch,
        audit,
        tracked,
        exc=RetryableJobError(
            "Worker job failed with a retryable error.",
            code="analysis_persistence_unavailable",
        ),
    )

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_FAILED
    assert row["error_code"] == "analysis_persistence_unavailable"
    assert row["attempts"] == 1
    assert row["last_error"] == "Worker job failed with a retryable error."
    assert _analysis_rows(session_factory) == []
    assert any(event.get("event") == "job.failed" for event in events)
    assert audit.written_tables == {"jobs"}
    _assert_no_leaks(audit)


def test_lease_lost_propagates_without_transition_or_analysis_rows(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    claimed: list[ClaimedJob] = []

    def _steal_lease(session: Session) -> None:
        session.execute(
            Job.__table__.update()
            .where(Job.__table__.c.id == job_id)
            .values(lease_token=str(uuid4()))
        )

    _install_controlled_engine(
        monkeypatch,
        audit,
        tracked,
        exc=LeaseLostError(),
        job_id=job_id,
        mutate_job=_steal_lease,
    )
    runtime = _runtime(tracked, events)
    real_process = runtime._process_job

    def _capture(job: ClaimedJob) -> None:
        claimed.append(job)
        real_process(job)

    runtime._process_job = _capture  # type: ignore[method-assign]

    audit.enabled = True
    runtime._run_cycle()
    audit.enabled = False

    assert len(claimed) == 1
    after = _job_row(session_factory, job_id)
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] != claimed[0].lease_token
    assert after["attempts"] == claimed[0].attempts
    assert after["error_code"] is None
    assert _analysis_rows(session_factory) == []
    assert any(event.get("event") == "job.lease_lost" for event in events)
    assert not any(
        event.get("event") in {"job.succeeded", "job.failed", "job.exhausted"}
        for event in events
    )
    _assert_no_leaks(audit)


def test_persistence_failure_never_completes_job_and_maps_safely(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []

    def _failing_persist(*_args: Any, **_kwargs: Any) -> Any:
        raise OperationalError(
            "INSERT INTO analysis_runs ...", {}, RuntimeError(SECRET_DETAIL)
        )

    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_terminal_result",
        _failing_persist,
    )

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_EXHAUSTED
    assert row["error_code"] == analysis_run_handler.ANALYSIS_PERSISTENCE_FAILED_CODE
    assert row["last_error"] == analysis_run_handler.ANALYSIS_PERSISTENCE_MESSAGE
    _assert_safe_text(row["last_error"])
    assert _analysis_rows(session_factory) == []
    assert _finding_rows(session_factory) == []
    assert any(event.get("event") == "job.exhausted" for event in events)
    for recorded_event in events:
        for value in recorded_event.values():
            if isinstance(value, str):
                assert SECRET_DETAIL not in value
    _assert_no_leaks(audit)


def test_duplicate_execution_is_idempotent_and_runtime_fencing_holds(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    _install_real_engine(monkeypatch, audit, tracked)

    runtime = _runtime(tracked, events)
    claimed: list[ClaimedJob] = []
    real_process = runtime._process_job

    def _capture(job: ClaimedJob) -> None:
        claimed.append(job)
        real_process(job)

    runtime._process_job = _capture  # type: ignore[method-assign]
    audit.enabled = True
    runtime._run_cycle()
    committed_row = _job_row(session_factory, job_id)
    assert committed_row["status"] == JOB_STATUS_SUCCEEDED
    assert committed_row["lease_token"] is None

    # Replay the same claimed job: handler must read-verify without duplicating
    # rows, and runtime completion must be fenced by the cleared lease.
    events.clear()
    runtime._process_job(claimed[0])
    audit.enabled = False

    assert _job_row(session_factory, job_id) == committed_row
    assert len(_analysis_rows(session_factory)) == 1
    assert _analysis_rows(session_factory)[0].job_id == job_id
    assert len(_finding_rows(session_factory)) == 0
    assert any(event.get("event") == "job.lease_lost" for event in events)
    assert not any(event.get("event") == "job.succeeded" for event in events)
    _assert_no_leaks(audit)


def test_retry_then_success_reuses_same_job_id_without_duplicate_analysis_rows(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory, max_attempts=3)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    _install_controlled_engine(
        monkeypatch,
        audit,
        tracked,
        exc=RetryableJobError(
            "Worker job failed with a retryable error.",
            code="analysis_persistence_unavailable",
        ),
    )

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    assert _job_row(session_factory, job_id)["status"] == JOB_STATUS_FAILED

    # Simulate recovery returning the same job row to queued for another attempt.
    with session_factory() as session, session.begin():
        session.execute(
            Job.__table__.update()
            .where(Job.__table__.c.id == job_id)
            .values(status="queued", available_at=CLOCK_BASE - timedelta(minutes=1))
        )
    _install_real_engine(monkeypatch, audit, tracked)
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    row = _job_row(session_factory, job_id)
    assert row["status"] == JOB_STATUS_SUCCEEDED
    assert row["attempts"] == 2
    runs = _analysis_rows(session_factory)
    assert len(runs) == 1
    assert runs[0].job_id == job_id
    assert runs[0].status == "succeeded"
    _assert_no_leaks(audit)


def test_no_long_running_db_transaction_during_engine_execution(
    session_factory: sessionmaker[Session],
    audit: PipelineAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    job_id = _enqueue_job(session_factory)
    tracked = _tracking_factory(session_factory, audit)
    events: list[dict[str, Any]] = []
    job_states: list[str] = []
    engine_contexts = _install_controlled_engine(
        monkeypatch, audit, tracked, job_id=job_id, observed_states=job_states
    )

    audit.enabled = True
    _runtime(tracked, events)._run_cycle()
    audit.enabled = False

    assert engine_contexts == [{"active_connections": 0, "open_transactions": set()}]
    assert job_states == [JOB_STATUS_RUNNING]
    assert _job_row(session_factory, job_id)["status"] == JOB_STATUS_SUCCEEDED
    assert len(_analysis_rows(session_factory)) == 1
    assert len(audit.commit_events) >= 2
    assert audit.written_tables == {"jobs", "analysis_runs"}
    _assert_no_leaks(audit)
