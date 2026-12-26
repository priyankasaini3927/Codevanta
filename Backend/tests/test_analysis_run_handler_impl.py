"""Unit tests for the production ``AnalysisRunHandler`` orchestration class.

These tests exercise the real registered handler implementation directly with a
validated ``JobExecutionContext``. They focus on the handler's orchestration
responsibilities: dependency reuse and identity, safe-error propagation,
failure recording, idempotency, and session/transaction boundaries. The full
claim-to-completion worker path is covered in
``test_analysis_run_pipeline_integration.py``.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.repository_snapshot import RepositorySnapshot
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.analysis import (
    AnalysisRequest,
    AnalysisSummary,
    RepositoryAnalysisResult,
    ValidatedFinding,
)
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import (
    analysis_persistence_service,
    github_api_client,
    repository_snapshot_store,
)
from app.services.ai_provider import NoopProvider
from app.services.analysis_persistence_service import PersistedAnalysisRun
from app.services.code_analysis_service import (
    AnalysisExecutionError,
    CodeAnalysisService,
)
from app.services.code_understanding_service import CodeUnderstandingService
from app.services.static_analysis_service import StaticAnalysisResult
from app.worker import analysis_run_handler
from app.worker.contracts import (
    JobExecutionContext,
    JobExecutionResult,
    JobOutcome,
)
from app.worker.errors import LeaseLostError, RetryableJobError, TerminalJobError
from app.worker.registry import HandlerRegistry

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "33333333-3333-4333-8333-333333333333"
INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ACCESS_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
SNAPSHOT_ROW_ID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
JOB_ID = "44444444-4444-4444-8444-444444444444"
LEASE_TOKEN = str(UUID("66666666-6666-4666-8666-666666666666"))
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
SECRET_DETAIL = "ghp_SUPERSECRET_TOKEN_DO_NOT_LEAK_99887766"
CLOCK = datetime(2026, 1, 1, 12, 0, 0)
_FORBIDDEN_LEAK_FRAGMENTS = (
    SECRET_DETAIL,
    "token=",
    "OperationalError",
    "pydantic",
    "ValidationError",
    "SELECT",
    "INSERT",
    REPO_ID,
    USER_ID,
    COMMIT_SHA,
    JOB_ID,
)


class SessionAudit:
    """Tracks sessions, active connections, and open transactions."""

    def __init__(self) -> None:
        self.enabled = False
        self.active_connections = 0
        self.open_transactions: set[int] = set()
        self.sessions: list[Session] = []
        self.closed: list[Session] = []
        self.statements: list[str] = []


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("AnalysisRunHandler must not perform external I/O")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
    monkeypatch.setattr(subprocess, "Popen", _unexpected)


@pytest.fixture
def audit() -> SessionAudit:
    return SessionAudit()


@pytest.fixture
def db_engine(audit: SessionAudit) -> Iterator[Engine]:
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

    @event.listens_for(engine, "checkout")
    def _on_checkout(*_args: Any) -> None:
        audit.active_connections += 1

    @event.listens_for(engine, "checkin")
    def _on_checkin(*_args: Any) -> None:
        audit.active_connections -= 1

    @event.listens_for(engine, "commit")
    def _on_commit(connection, *_args: Any) -> None:
        audit.open_transactions.discard(id(connection))

    @event.listens_for(engine, "rollback")
    def _on_rollback(connection, *_args: Any) -> None:
        audit.open_transactions.discard(id(connection))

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


def _tracking_session_factory(
    real_factory: sessionmaker[Session], audit: SessionAudit
) -> Callable[[], Session]:
    def _create() -> Session:
        session = real_factory()
        real_close = session.close

        def _close() -> None:
            audit.closed.append(session)
            real_close()

        session.close = _close  # type: ignore[method-assign]
        audit.sessions.append(session)
        return session

    return _create


def _make_snapshot(commit_sha: str = COMMIT_SHA) -> RepositoryCodeSnapshot:
    source = "def alpha():\n    return 1\n"
    source_file = RepositorySourceFile(
        repository_id=REPO_ID,
        github_repo_id=42,
        repository_name="demo",
        commit_sha=commit_sha,
        file_path="sample.py",
        file_name="sample.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(source.encode("utf-8")),
        source_content=source,
        directory_hierarchy=[],
    )
    return RepositoryCodeSnapshot(
        repository_id=REPO_ID,
        github_repo_id=42,
        repository_name="demo",
        repository_full_name="octo-a/demo",
        commit_sha=commit_sha,
        files=[source_file],
        skipped_files=[],
        total_tree_entries=1,
        selected_file_count=1,
        retrieved_file_count=1,
    )


def _seed(
    session_factory: sessionmaker[Session],
    *,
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
                    is_active=True,
                ),
                UserInstallationAccess(
                    id=ACCESS_ID,
                    user_id=USER_ID,
                    installation_id=INSTALLATION_ID,
                    access_role="owner",
                ),
                Job(
                    id=JOB_ID,
                    job_kind="executable",
                    job_type="analysis_run",
                    status="running",
                    attempts=1,
                    max_attempts=3,
                    available_at=CLOCK - timedelta(seconds=1),
                    locked_at=CLOCK,
                    locked_by="worker-1",
                    lease_expires_at=CLOCK + timedelta(minutes=5),
                    lease_token=LEASE_TOKEN,
                    started_at=CLOCK,
                    worker_heartbeat_at=CLOCK,
                    correlation_id="corr-1",
                    payload={
                        "repository_id": REPO_ID,
                        "user_id": USER_ID,
                        "commit_sha": COMMIT_SHA,
                    },
                ),
            ]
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


def _job_row(session_factory: sessionmaker[Session]) -> dict[str, Any]:
    with session_factory() as session:
        job = session.get(Job, JOB_ID)
        assert job is not None
        return {column.name: getattr(job, column.name) for column in Job.__table__.columns}


def _claimed_job() -> Any:
    from app.worker.contracts import ClaimedJob

    return ClaimedJob(
        job_id=JOB_ID,
        job_type="analysis_run",
        payload={
            "repository_id": REPO_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA,
        },
        attempts=1,
        max_attempts=3,
        lease_token=LEASE_TOKEN,
        lease_expires_at=CLOCK + timedelta(minutes=5),
        correlation_id="corr-1",
        started_at=CLOCK,
    )


def _context(
    session_factory: Callable[[], Session],
    *,
    claimed_job: Any | None = None,
) -> JobExecutionContext:
    return JobExecutionContext(
        job=claimed_job if claimed_job is not None else _claimed_job(),
        worker_id="worker-1",
        settings=Settings(
            DATABASE_URL="mysql+pymysql://u:p@localhost:3306/db",
            WORKER_LEASE_SECONDS=60,
        ),
        clock=lambda: CLOCK + timedelta(seconds=1),
        session_factory=session_factory,
    )


def _finding(fingerprint: str = "a" * 64) -> ValidatedFinding:
    return ValidatedFinding(
        repository_id=REPO_ID,
        source="ruff",
        rule_id="S105",
        title="S105",
        description="A deterministic finding.",
        file_path="pkg/a.py",
        line_number=1,
        severity="medium",
        category="security",
        confidence="medium",
        evidence_excerpt_redacted="",
        evidence_digest="",
        fingerprint=fingerprint,
        symbol_qualified_name=None,
        location_key='["line_bucket",0,1]',
        location_source="line_bucket",
        final_severity="medium",
        final_category="security",
        validation_notes=[],
    )


def _result(
    *,
    outcome: str = "complete",
    commit_sha: str = COMMIT_SHA,
    error_message: str | None = None,
) -> RepositoryAnalysisResult:
    findings = [_finding("a" * 64), _finding("b" * 64)]
    return RepositoryAnalysisResult(
        repository_id=REPO_ID,
        github_repo_id=42,
        commit_sha=commit_sha,
        input_digest="c" * 64,
        understanding_digest="d" * 64,
        outcome=outcome,  # type: ignore[arg-type]
        findings=findings,
        summary=AnalysisSummary(
            files_analyzed=1,
            files_skipped=0,
            files_errored=0,
            raw_finding_count=len(findings),
            validated_finding_count=len(findings),
            analyzers=[],
            provider_name="noop",
        ),
        issues=[],
        error_message=error_message,
        started_at=CLOCK,
        completed_at=CLOCK,
    )


class ControlledEngine:
    def __init__(
        self,
        *,
        result: RepositoryAnalysisResult | None = None,
        exc: Exception | None = None,
        audit: SessionAudit | None = None,
    ) -> None:
        self.result = result if result is not None else _result()
        self.exc = exc
        self.audit = audit
        self.calls: list[tuple[Any, AnalysisRequest]] = []
        self.context: dict[str, Any] = {}

    def analyze(self, snapshot: Any, *, request: AnalysisRequest) -> Any:
        self.calls.append((snapshot, request))
        if self.audit is not None:
            self.context = {
                "active_connections": self.audit.active_connections,
                "open_transactions": len(self.audit.open_transactions),
                "open_sessions": sum(
                    s.get_transaction() is not None for s in self.audit.sessions
                ),
                "statement_count": len(self.audit.statements),
            }
        if self.exc is not None:
            raise self.exc
        return self.result


class CountingUnderstandingService(CodeUnderstandingService):
    def __init__(self, audit: SessionAudit | None = None) -> None:
        super().__init__()
        self.audit = audit
        self.calls: list[Any] = []
        self.context: dict[str, Any] = {}

    def understand_repository_code(self, snapshot: Any) -> Any:
        self.calls.append(snapshot)
        if self.audit is not None:
            self.context = {
                "active_connections": self.audit.active_connections,
                "open_transactions": len(self.audit.open_transactions),
            }
        return super().understand_repository_code(snapshot)


class FakeStaticService:
    def __init__(self) -> None:
        self.calls = 0

    def run(self, input_data: Any) -> StaticAnalysisResult:
        self.calls += 1
        return StaticAnalysisResult(True, True, [], [])


def _assert_safe_error(exc_info: pytest.ExceptionInfo[TerminalJobError]) -> None:
    error = exc_info.value
    assert error.__cause__ is None
    rendered = " ".join((str(error), repr(error), error.code, error.message))
    for fragment in _FORBIDDEN_LEAK_FRAGMENTS:
        assert fragment not in rendered


def test_handler_satisfies_job_handler_protocol_without_side_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("handler construction must be side-effect free")

    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "__init__",
        _unexpected,
    )
    monkeypatch.setattr(CodeAnalysisService, "__init__", _unexpected)

    handler = analysis_run_handler.AnalysisRunHandler(
        understanding_service=CountingUnderstandingService()
    )
    assert handler.job_type == "analysis_run"
    assert type(handler.job_type) is str
    assert callable(handler.run)
    registry = HandlerRegistry([handler])
    assert registry.get_handler("analysis_run") is handler


def test_handler_run_requires_valid_context() -> None:
    with pytest.raises(TypeError, match="JobExecutionContext"):
        analysis_run_handler.AnalysisRunHandler().run(None)  # type: ignore[arg-type]


def test_handler_calls_each_m1_to_m9_boundary_once_with_exact_identity(
    session_factory: sessionmaker[Session],
    audit: SessionAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    before_job = _job_row(session_factory)
    calls: list[str] = []
    loaded_snapshots: list[Any] = []
    real_ownership = analysis_run_handler.validate_analysis_run_ownership
    real_load = analysis_run_handler.load_analysis_run_snapshot
    real_engine = analysis_run_handler.execute_analysis_run_engine
    real_persist = analysis_run_handler.persist_analysis_run_result

    def _spy_ownership(*, session_factory: Any, payload: Any) -> None:
        calls.append("ownership")
        real_ownership(session_factory=session_factory, payload=payload)

    def _spy_load(*, session_factory: Any, payload: Any) -> Any:
        calls.append("load")
        snapshot = real_load(session_factory=session_factory, payload=payload)
        loaded_snapshots.append(snapshot)
        return snapshot

    def _spy_engine(**kwargs: Any) -> Any:
        calls.append("engine")
        return real_engine(**kwargs)

    def _spy_persist(**kwargs: Any) -> PersistedAnalysisRun:
        calls.append("persist")
        return real_persist(**kwargs)

    monkeypatch.setattr(analysis_run_handler, "validate_analysis_run_ownership", _spy_ownership)
    monkeypatch.setattr(analysis_run_handler, "load_analysis_run_snapshot", _spy_load)
    monkeypatch.setattr(analysis_run_handler, "execute_analysis_run_engine", _spy_engine)
    monkeypatch.setattr(analysis_run_handler, "persist_analysis_run_result", _spy_persist)

    engine = ControlledEngine(audit=audit)
    audit.enabled = True
    result = analysis_run_handler.AnalysisRunHandler(
        analysis_service=engine  # type: ignore[arg-type]
    ).run(_context(_tracking_session_factory(session_factory, audit)))
    audit.enabled = False

    assert result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert calls == ["ownership", "load", "engine", "persist"]
    assert len(engine.calls) == 1
    assert engine.calls[0][0] is loaded_snapshots[0]
    assert engine.calls[0][1] == AnalysisRequest()
    assert engine.context["active_connections"] == 0
    assert engine.context["open_transactions"] == 0
    assert engine.context["open_sessions"] == 0
    assert engine.context["statement_count"] > 0
    assert all(
        statement.split(None, 1)[0].upper() in {"BEGIN", "SELECT"}
        for statement in audit.statements[: engine.context["statement_count"]]
    )
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].job_id == JOB_ID
    assert runs[0].status == "succeeded"
    assert len(findings) == 2
    assert _job_row(session_factory) == before_job
    assert audit.sessions != []
    assert audit.closed == audit.sessions
    assert audit.active_connections == 0
    assert audit.open_transactions == set()


def test_handler_reuses_injected_understanding_once_outside_db(
    session_factory: sessionmaker[Session],
    audit: SessionAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    constructions: list[dict[str, Any]] = []
    understanding = CountingUnderstandingService(audit=audit)
    static_service = FakeStaticService()

    def _tracking_factory(**kwargs: Any) -> CodeAnalysisService:
        constructions.append(kwargs)
        return CodeAnalysisService(
            understanding_service=kwargs.get("understanding_service"),
            persistence=kwargs.get("persistence"),
            static_service=static_service,  # type: ignore[arg-type]
            provider=NoopProvider(),
        )

    monkeypatch.setattr(analysis_run_handler, "CodeAnalysisService", _tracking_factory)
    audit.enabled = True
    result = analysis_run_handler.AnalysisRunHandler(
        understanding_service=understanding
    ).run(_context(_tracking_session_factory(session_factory, audit)))
    audit.enabled = False

    assert result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert len(constructions) == 1
    assert constructions[0]["persistence"] is None
    assert constructions[0]["understanding_service"] is understanding
    assert len(understanding.calls) == 1
    assert understanding.calls[0].commit_sha == COMMIT_SHA
    assert understanding.context == {
        "active_connections": 0,
        "open_transactions": 0,
    }
    assert static_service.calls == 1
    assert audit.closed == audit.sessions
    assert audit.open_transactions == set()


def test_handler_failed_engine_result_records_safe_failed_run_without_findings(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory)
    before_job = _job_row(session_factory)
    engine = ControlledEngine(
        result=_result(
            outcome="failed",
            error_message=f"tool leaked {SECRET_DETAIL}",
        )
    )

    result = analysis_run_handler.AnalysisRunHandler(
        analysis_service=engine  # type: ignore[arg-type]
    ).run(_context(session_factory))

    assert result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].job_id == JOB_ID
    assert runs[0].status == "failed"
    assert runs[0].error_message == "analysis_failed"
    assert findings == []
    assert _job_row(session_factory) == before_job


def test_handler_analysis_execution_error_records_failed_run(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory)
    engine = ControlledEngine(exc=AnalysisExecutionError("static_analysis_unavailable"))

    result = analysis_run_handler.AnalysisRunHandler(
        analysis_service=engine  # type: ignore[arg-type]
    ).run(_context(session_factory))

    assert result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].status == "failed"
    assert runs[0].error_message == "static_analysis_unavailable"
    assert findings == []


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError(f"token={SECRET_DETAIL}"),
        RetryableJobError(
            "Worker job failed with a retryable error.",
            code="analysis_persistence_unavailable",
        ),
        LeaseLostError(),
        TerminalJobError("Worker job failed with a terminal error.", code="handler_error"),
    ],
    ids=["unknown", "retryable", "lease_lost", "worker_terminal"],
)
def test_handler_propagates_worker_and_unknown_errors_unchanged(
    failure: Exception,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    monkeypatch.setattr(
        analysis_run_handler,
        "persist_analysis_run_result",
        lambda **_kwargs: pytest.fail("must not persist on propagated error"),
    )
    monkeypatch.setattr(
        analysis_run_handler,
        "handle_analysis_failure",
        lambda **_kwargs: pytest.fail("must not record failed analysis"),
    )

    with pytest.raises(type(failure)) as exc_info:
        analysis_run_handler.AnalysisRunHandler(
            analysis_service=ControlledEngine(exc=failure)  # type: ignore[arg-type]
        ).run(_context(session_factory))

    assert exc_info.value is failure
    with session_factory() as session:
        assert list(session.scalars(select(AnalysisRun)).all()) == []
        assert list(session.scalars(select(Finding)).all()) == []


def test_handler_identity_mismatch_short_circuits_without_persistence(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_terminal_result",
        lambda *_args, **_kwargs: pytest.fail("mismatch must not persist"),
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.AnalysisRunHandler(
            analysis_service=ControlledEngine(
                result=_result(commit_sha=OTHER_COMMIT_SHA)
            )  # type: ignore[arg-type]
        ).run(_context(session_factory))

    assert exc_info.value.code == analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE
    _assert_safe_error(exc_info)


def test_handler_persistence_failure_maps_to_safe_terminal_error(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)

    def _failing_persist(*_args: Any, **_kwargs: Any) -> Any:
        raise OperationalError(
            "INSERT INTO analysis_runs ...", {}, RuntimeError(SECRET_DETAIL)
        )

    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_terminal_result",
        _failing_persist,
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.AnalysisRunHandler(
            analysis_service=ControlledEngine()  # type: ignore[arg-type]
        ).run(_context(session_factory))

    assert exc_info.value.code == analysis_run_handler.ANALYSIS_PERSISTENCE_FAILED_CODE
    _assert_safe_error(exc_info)
    with session_factory() as session:
        assert list(session.scalars(select(AnalysisRun)).all()) == []


def test_handler_same_job_replay_is_idempotent(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory)
    context = _context(session_factory)
    handler = analysis_run_handler.AnalysisRunHandler(
        analysis_service=ControlledEngine()  # type: ignore[arg-type]
    )

    assert handler.run(context) == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert handler.run(context) == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].job_id == JOB_ID
    assert len(findings) == 2


def test_handler_invalid_context_payload_is_rejected_before_any_session(
    session_factory: sessionmaker[Session],
    audit: SessionAudit,
) -> None:
    _seed(session_factory)
    claimed = _claimed_job()
    object.__setattr__(
        claimed,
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
    audit.enabled = True
    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.AnalysisRunHandler().run(
            _context(_tracking_session_factory(session_factory, audit), claimed_job=claimed)
        )
    audit.enabled = False

    assert exc_info.value.code == analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE
    _assert_safe_error(exc_info)
    assert audit.sessions == []
    assert audit.statements == []
