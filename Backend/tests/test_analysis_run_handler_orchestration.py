"""Microtask 11 unit tests for whole-sequence analysis handler invariants.

M1-M10 tests cover individual boundaries in isolation. This module exercises
the documented contract 16 sequence across all boundaries together and asserts
the properties that only hold at the orchestration level:

* exact call order, call counts, and object identity preservation from the
  claimed-job payload through ownership, snapshot, engine, and persistence;
* short-lived read-only sessions with no DB transaction or open connection held
  across analysis execution, and no leaked sessions after return;
* worker ``jobs`` rows are never mutated by the handler on any outcome;
* short-circuiting and safe-error mapping at every boundary.

Uses isolated in-memory SQLite databases with the real ``Job``, ownership,
snapshot, ``AnalysisRun``, and ``Finding`` tables. No production code or
existing tests are modified. Class-based ``AnalysisRunHandler`` registration
with the worker runtime remains Microtask 12 scope; this module drives the
real M1-M10 functions in their contract order via a test-only sequence runner.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterator, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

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
from app.services.repository_snapshot_store import serialize_snapshot
from app.services.static_analysis_service import StaticAnalysisResult
from app.worker import analysis_run_handler
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import (
    LeaseLostError,
    RetryableJobError,
    TerminalJobError,
    validate_error_code,
    validate_error_message,
)
from app.worker.repo_snapshot_ownership import (
    validate_repo_snapshot_ownership_in_session,
)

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
SOURCE_CONTENT = "def alpha():\n    return 'ghp_SUPERSECRET_TOKEN_DO_NOT_LEAK_99887766'\n"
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
    "repository_snapshots",
    REPO_ID,
    USER_ID,
    COMMIT_SHA,
    JOB_ID,
)
_WRITE_TABLE_SQL = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+([A-Za-z0-9_]+)\b",
    re.IGNORECASE,
)


@dataclass
class Audit:
    """Records DB connections, SQL statements, and Session lifecycle."""

    phase: str = "idle"
    enabled: bool = False
    active_connections: int = 0
    statements: list[tuple[str, str]] = field(default_factory=list)
    created: list[Session] = field(default_factory=list)
    created_phases: list[str] = field(default_factory=list)
    rollbacks: list[Session] = field(default_factory=list)
    closes: list[Session] = field(default_factory=list)
    commits: list[Session] = field(default_factory=list)
    commit_events: list[str] = field(default_factory=list)
    open_sessions: set[int] = field(default_factory=set)

    @property
    def written_tables(self) -> set[str]:
        return {
            match.group(1).lower()
            for _phase, statement in self.statements
            if (match := _WRITE_TABLE_SQL.search(statement)) is not None
        }


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee no test performs GitHub, subprocess, or snapshot-write work."""

    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("M11 handler sequence must not perform external I/O")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
    monkeypatch.setattr(subprocess, "Popen", _unexpected)


@pytest.fixture
def audit() -> Audit:
    return Audit()


@pytest.fixture
def db_engine(audit: Audit) -> Iterator[Engine]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _disable_pysqlite_implicit_begin(dbapi_connection, _connection_record) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _emit_explicit_begin(connection) -> None:
        connection.exec_driver_sql("BEGIN")

    @event.listens_for(engine, "checkout")
    def _on_checkout(*_args: Any) -> None:
        audit.active_connections += 1

    @event.listens_for(engine, "checkin")
    def _on_checkin(*_args: Any) -> None:
        audit.active_connections -= 1

    @event.listens_for(engine, "before_cursor_execute")
    def _on_sql(
        _conn,
        _cursor,
        statement: str,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        if audit.enabled:
            audit.statements.append((audit.phase, statement.strip()))

    @event.listens_for(engine, "commit")
    def _on_commit(_conn) -> None:
        if audit.enabled:
            audit.commit_events.append(audit.phase)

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
def session_factory(db_engine: Engine) -> Iterator[sessionmaker[Session]]:
    yield sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)


def _tracking_factory(
    real_factory: sessionmaker[Session], audit: Audit
) -> Callable[[], Session]:
    """Return a session factory that audits rollback/close/commit and leaks."""

    def _create() -> Session:
        session = real_factory()
        real_rollback = session.rollback
        real_close = session.close
        real_commit = session.commit

        def _rollback() -> None:
            audit.rollbacks.append(session)
            real_rollback()

        def _close() -> None:
            audit.closes.append(session)
            audit.open_sessions.discard(id(session))
            real_close()

        def _commit() -> None:
            audit.commits.append(session)
            real_commit()

        session.rollback = _rollback  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        session.commit = _commit  # type: ignore[method-assign]
        audit.created.append(session)
        audit.created_phases.append(audit.phase)
        audit.open_sessions.add(id(session))
        return session

    return _create


def _make_snapshot() -> Any:
    from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile

    source_file = RepositorySourceFile(
        repository_id=REPO_ID,
        github_repo_id=42,
        repository_name="demo",
        commit_sha=COMMIT_SHA,
        file_path="sample.py",
        file_name="sample.py",
        file_extension=".py",
        detected_language="python",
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


def _store_snapshot(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session, session.begin():
        session.execute(
            RepositorySnapshot.__table__.insert().values(
                id=SNAPSHOT_ROW_ID,
                repository_id=REPO_ID,
                commit_sha=COMMIT_SHA,
                snapshot_json=serialize_snapshot(_make_snapshot()),
            )
        )


def _raw_snapshot_json(session_factory: sessionmaker[Session]) -> Any:
    with session_factory() as session:
        return session.scalar(select(RepositorySnapshot.__table__.c.snapshot_json))


def _seed(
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
        session.add(
            Job(
                id=JOB_ID,
                job_kind="executable",
                job_type="analysis_run",
                status="running",
                attempts=1,
                max_attempts=3,
                available_at=datetime.now(UTC).replace(tzinfo=None),
                locked_at=datetime.now(UTC).replace(tzinfo=None),
                locked_by="worker-1",
                lease_expires_at=datetime.now(UTC).replace(tzinfo=None)
                + timedelta(minutes=5),
                lease_token=LEASE_TOKEN,
                started_at=datetime.now(UTC).replace(tzinfo=None),
                worker_heartbeat_at=datetime.now(UTC).replace(tzinfo=None),
                correlation_id="corr-1",
                last_error=None,
                error_code=None,
                payload={
                    "repository_id": REPO_ID,
                    "user_id": USER_ID,
                    "commit_sha": COMMIT_SHA,
                },
            )
        )
    if with_snapshot:
        _store_snapshot(session_factory)


def _job_row_values(session_factory: sessionmaker[Session]) -> dict[str, Any]:
    with session_factory() as session:
        job = session.get(Job, JOB_ID)
        assert job is not None
        return {column.name: getattr(job, column.name) for column in Job.__table__.columns}


def _claimed_job() -> ClaimedJob:
    return ClaimedJob(
        job_id=JOB_ID,
        job_type="analysis_run",
        payload=MappingProxyType(
            {
                "repository_id": REPO_ID,
                "user_id": USER_ID,
                "commit_sha": COMMIT_SHA,
            }
        ),
        attempts=1,
        max_attempts=3,
        lease_token=LEASE_TOKEN,
        lease_expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=5),
        correlation_id="corr-1",
    )


def _finding(fingerprint: str) -> ValidatedFinding:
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


def _engine_result(
    *,
    outcome: str = "complete",
    commit_sha: str = COMMIT_SHA,
    error_message: str | None = None,
) -> RepositoryAnalysisResult:
    now = datetime.now(UTC).replace(tzinfo=None)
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
        started_at=now,
        completed_at=now,
    )


class ControlledEngine:
    """Test-only ``CodeAnalysisService`` seam that records the execution context."""

    def __init__(
        self,
        *,
        result: RepositoryAnalysisResult | None = None,
        exc: Exception | None = None,
        audit: Audit | None = None,
    ) -> None:
        self.result = result if result is not None else _engine_result()
        self.exc = exc
        self.audit = audit
        self.calls: list[tuple[Any, AnalysisRequest]] = []
        self.execution_context: dict[str, Any] = {}

    def analyze(
        self, snapshot: Any, *, request: AnalysisRequest
    ) -> RepositoryAnalysisResult:
        self.calls.append((snapshot, request))
        if self.audit is not None:
            self.execution_context = {
                "active_connections": self.audit.active_connections,
                "open_sessions": len(self.audit.open_sessions),
                "statement_count": len(self.audit.statements),
            }
        if self.exc is not None:
            raise self.exc
        return self.result


class CountingUnderstandingService(CodeUnderstandingService):
    """Real Day 6 understanding service that counts and records invocations."""

    def __init__(self, audit: Audit | None = None) -> None:
        super().__init__()
        self.audit = audit
        self.calls: list[Any] = []
        self.execution_context: dict[str, Any] = {}

    def understand_repository_code(self, snapshot: Any) -> Any:
        self.calls.append(snapshot)
        if self.audit is not None:
            self.execution_context = {
                "active_connections": self.audit.active_connections,
                "open_sessions": len(self.audit.open_sessions),
            }
        return super().understand_repository_code(snapshot)


class FakeStaticService:
    def __init__(self) -> None:
        self.calls = 0

    def run(self, input_data: Any) -> StaticAnalysisResult:
        self.calls += 1
        return StaticAnalysisResult(True, True, [], [])


def _run_sequence(
    *,
    session_factory: Callable[[], Session],
    claimed_job: ClaimedJob,
    analysis_service: CodeAnalysisService | None = None,
    understanding_service: CodeUnderstandingService | None = None,
    raw_payload: Mapping[str, Any] | None = None,
    audit: Audit | None = None,
    trace: list[str] | None = None,
) -> PersistedAnalysisRun:
    """Drive the contract 16 sequence using the real M1-M10 boundary functions."""

    def _mark(name: str) -> None:
        if trace is not None:
            trace.append(name)

    if audit is not None:
        audit.enabled = True

    try:
        if audit is not None:
            audit.phase = "payload"
        payload = analysis_run_handler.validate_analysis_run_payload(
            raw_payload if raw_payload is not None else claimed_job.payload
        )
        _mark("payload")

        if audit is not None:
            audit.phase = "ownership"
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=session_factory, payload=payload
        )
        _mark("ownership")

        if audit is not None:
            audit.phase = "snapshot"
        snapshot = analysis_run_handler.load_analysis_run_snapshot(
            session_factory=session_factory, payload=payload
        )
        _mark("snapshot")

        if audit is not None:
            audit.phase = "engine"
        try:
            result = analysis_run_handler.execute_analysis_run_engine(
                snapshot=snapshot,
                understanding_service=understanding_service,
                analysis_service=analysis_service,
            )
        except Exception as exc:  # noqa: BLE001 - mirror M10 failure routing for any engine error
            _mark("engine_failed")
            if audit is not None:
                audit.phase = "persist"
            identity = analysis_run_handler.handle_analysis_failure(
                session_factory=session_factory,
                payload=payload,
                job_id=claimed_job.job_id,
                failure=exc,
            )
            _mark("failed_persisted")
            return identity

        _mark("engine")
        if audit is not None:
            audit.phase = "persist"
        identity = analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=payload,
            result=result,
            job_id=claimed_job.job_id,
        )
        _mark("succeeded")
        return identity
    finally:
        if audit is not None:
            audit.phase = "after"
            audit.enabled = False


def _assert_sessions_closed(audit: Audit) -> None:
    assert audit.active_connections == 0
    assert audit.open_sessions == set()
    # The M9 job-id conflict recovery path intentionally closes the failed
    # session once inside the service and once on context-manager exit.
    assert set(audit.closes) == set(audit.created)
    assert all(session.get_transaction() is None for session in audit.created)


def _assert_safe_error(
    exc_info: pytest.ExceptionInfo[TerminalJobError], expected_code: str
) -> None:
    error = exc_info.value
    assert isinstance(error, TerminalJobError)
    assert error.code == expected_code
    assert validate_error_code(error.code) == error.code
    assert validate_error_message(error.message) == error.message
    assert error.__cause__ is None
    rendered = " ".join((str(error), repr(error), error.code, error.message))
    for fragment in _FORBIDDEN_LEAK_FRAGMENTS:
        assert fragment not in rendered


def _assert_no_analysis_rows(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        assert list(session.scalars(select(AnalysisRun)).all()) == []
        assert list(session.scalars(select(Finding)).all()) == []


def test_full_sequence_calls_each_boundary_once_in_contract_order(
    session_factory: sessionmaker[Session],
    audit: Audit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    before_job = _job_row_values(session_factory)
    ownership_calls: list[tuple[str, str]] = []
    snapshot_get_calls: list[tuple[str, str]] = []
    loaded_snapshots: list[Any] = []
    persist_calls: list[tuple[Any, str]] = []
    real_ownership = validate_repo_snapshot_ownership_in_session
    real_get = repository_snapshot_store.get
    real_load = analysis_run_handler.load_analysis_run_snapshot
    real_persist = (
        analysis_persistence_service.AnalysisPersistenceService.persist_terminal_result
    )

    def _spy_ownership(session: Session, *, repository_id: str, user_id: str) -> None:
        ownership_calls.append((repository_id, user_id))
        real_ownership(session, repository_id=repository_id, user_id=user_id)

    def _spy_get(session: Session, repository_id: str, commit_sha: str) -> Any:
        snapshot_get_calls.append((repository_id, commit_sha))
        return real_get(session, repository_id, commit_sha)

    def _spy_load(**kwargs: Any) -> Any:
        loaded = real_load(**kwargs)
        loaded_snapshots.append(loaded)
        return loaded

    def _spy_persist(
        self: analysis_persistence_service.AnalysisPersistenceService,
        result: RepositoryAnalysisResult,
        *,
        job_id: str | None = None,
        **kwargs: Any,
    ) -> PersistedAnalysisRun:
        persist_calls.append((result, job_id or ""))
        return real_persist(self, result, job_id=job_id, **kwargs)

    monkeypatch.setattr(
        analysis_run_handler,
        "validate_repo_snapshot_ownership_in_session",
        _spy_ownership,
    )
    monkeypatch.setattr(repository_snapshot_store, "get", _spy_get)
    monkeypatch.setattr(analysis_run_handler, "load_analysis_run_snapshot", _spy_load)
    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_terminal_result",
        _spy_persist,
    )

    engine = ControlledEngine(audit=audit)
    trace: list[str] = []
    identity = _run_sequence(
        session_factory=_tracking_factory(session_factory, audit),
        claimed_job=_claimed_job(),
        analysis_service=engine,  # type: ignore[arg-type]
        audit=audit,
        trace=trace,
    )

    assert trace == [
        "payload",
        "ownership",
        "snapshot",
        "engine",
        "succeeded",
    ]
    assert ownership_calls == [(REPO_ID, USER_ID)]
    assert snapshot_get_calls == [(REPO_ID, COMMIT_SHA)]
    assert len(loaded_snapshots) == 1
    assert len(engine.calls) == 1
    assert engine.calls[0][0] is loaded_snapshots[0]
    assert engine.calls[0][1] == AnalysisRequest()
    assert len(persist_calls) == 1
    assert persist_calls[0][0] is engine.result
    assert persist_calls[0][1] == JOB_ID

    assert identity == PersistedAnalysisRun(
        id=identity.id,
        job_id=JOB_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
        status="succeeded",
    )
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == identity.id
    assert runs[0].job_id == JOB_ID
    assert runs[0].status == "succeeded"
    assert len(findings) == 2
    assert {finding.analysis_id for finding in findings} == {identity.id}
    assert _job_row_values(session_factory) == before_job
    assert audit.written_tables == {"analysis_runs", "findings"}
    assert audit.commit_events == ["persist"]
    _assert_sessions_closed(audit)


def test_orchestrated_real_engine_executes_understanding_once_outside_db(
    session_factory: sessionmaker[Session],
    audit: Audit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    constructions: list[dict[str, Any]] = []
    understanding = CountingUnderstandingService(audit=audit)
    static_service = FakeStaticService()

    def _tracking_code_analysis(**kwargs: Any) -> CodeAnalysisService:
        constructions.append(kwargs)
        return CodeAnalysisService(
            understanding_service=kwargs.get("understanding_service"),
            persistence=kwargs.get("persistence"),
            static_service=static_service,  # type: ignore[arg-type]
            provider=NoopProvider(),
        )

    monkeypatch.setattr(
        analysis_run_handler, "CodeAnalysisService", _tracking_code_analysis
    )

    identity = _run_sequence(
        session_factory=_tracking_factory(session_factory, audit),
        claimed_job=_claimed_job(),
        understanding_service=understanding,
        audit=audit,
    )

    assert len(constructions) == 1
    assert constructions[0]["persistence"] is None
    assert constructions[0]["understanding_service"] is understanding
    assert len(understanding.calls) == 1
    assert understanding.calls[0].repository_id == REPO_ID
    assert understanding.calls[0].commit_sha == COMMIT_SHA
    assert understanding.execution_context == {
        "active_connections": 0,
        "open_sessions": 0,
    }
    assert static_service.calls == 1
    assert identity.status == "succeeded"
    assert audit.written_tables == {"analysis_runs"}
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 1
    assert runs[0].job_id == JOB_ID
    assert runs[0].status == "succeeded"
    _assert_sessions_closed(audit)


def test_no_db_transaction_is_held_across_engine_execution(
    session_factory: sessionmaker[Session],
    audit: Audit,
) -> None:
    _seed(session_factory)
    engine = ControlledEngine(audit=audit)

    _run_sequence(
        session_factory=_tracking_factory(session_factory, audit),
        claimed_job=_claimed_job(),
        analysis_service=engine,  # type: ignore[arg-type]
        audit=audit,
    )

    assert engine.execution_context == {
        "active_connections": 0,
        "open_sessions": 0,
        "statement_count": len(
            [
                stmt
                for phase, stmt in audit.statements
                if phase in {"ownership", "snapshot"}
            ]
        ),
    }
    assert engine.execution_context["statement_count"] > 0
    assert audit.created_phases[:2] == ["ownership", "snapshot"]
    assert audit.rollbacks == audit.created[:2]
    assert audit.commits == []
    assert audit.written_tables == {"analysis_runs", "findings"}
    assert all(
        statement.split(None, 1)[0].upper() in {"BEGIN", "SELECT", "ROLLBACK"}
        for phase, statement in audit.statements
        if phase in {"ownership", "snapshot", "engine"}
    )
    assert any(
        "INSERT INTO analysis_runs" in statement
        for phase, statement in audit.statements
        if phase == "persist"
    )
    assert len(audit.created) == 3
    assert audit.commits == []
    assert audit.commit_events == ["persist"]
    _assert_sessions_closed(audit)


def test_invalid_payload_short_circuits_before_any_session_or_dependency(
    session_factory: sessionmaker[Session],
    audit: Audit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    before_job = _job_row_values(session_factory)
    calls: list[str] = []

    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        calls.append("unexpected")
        raise AssertionError("invalid payload must short-circuit")

    monkeypatch.setattr(
        analysis_run_handler,
        "validate_repo_snapshot_ownership_in_session",
        _unexpected,
    )
    monkeypatch.setattr(repository_snapshot_store, "get", _unexpected)
    monkeypatch.setattr(analysis_run_handler, "persist_analysis_run_result", _unexpected)

    with pytest.raises(TerminalJobError) as exc_info:
        _run_sequence(
            session_factory=_tracking_factory(session_factory, audit),
            claimed_job=_claimed_job(),
            raw_payload=MappingProxyType(
                {
                    "repository_id": REPO_ID,
                    "user_id": USER_ID,
                    "commit_sha": COMMIT_SHA,
                    "token": SECRET_DETAIL,
                }
            ),
            audit=audit,
        )

    _assert_safe_error(exc_info, analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE)
    assert calls == []
    assert audit.created == []
    assert audit.statements == []
    assert audit.commit_events == []
    assert _job_row_values(session_factory) == before_job


@pytest.mark.parametrize("scenario", ["no_access", "inactive_repo"])
def test_ownership_denial_short_circuits_before_snapshot_engine_and_persistence(
    scenario: str,
    session_factory: sessionmaker[Session],
    audit: Audit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(
        session_factory,
        with_access=scenario != "no_access",
        active_repo=scenario != "inactive_repo",
    )
    before_job = _job_row_values(session_factory)
    engine = ControlledEngine(audit=audit)
    calls: list[str] = []
    real_get = repository_snapshot_store.get
    real_persist = analysis_persistence_service.AnalysisPersistenceService.persist_terminal_result

    def _spy_get(session: Session, repository_id: str, commit_sha: str) -> Any:
        calls.append("snapshot_get")
        return real_get(session, repository_id, commit_sha)

    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        calls.append("unexpected")
        raise AssertionError("ownership denial must short-circuit")

    monkeypatch.setattr(repository_snapshot_store, "get", _spy_get)
    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_terminal_result",
        _unexpected,
    )
    assert real_persist is not None

    with pytest.raises(TerminalJobError) as exc_info:
        _run_sequence(
            session_factory=_tracking_factory(session_factory, audit),
            claimed_job=_claimed_job(),
            analysis_service=engine,  # type: ignore[arg-type]
            audit=audit,
        )

    assert exc_info.value.code == "repo_snapshot_access_denied"
    assert exc_info.value.__cause__ is None
    assert calls == []
    assert engine.calls == []
    assert len(audit.created) == 1
    assert audit.created_phases == ["ownership"]
    assert audit.rollbacks == audit.created
    assert audit.closes == audit.created
    assert audit.commits == []
    assert audit.commit_events == []
    assert audit.written_tables == set()
    assert _job_row_values(session_factory) == before_job
    _assert_sessions_closed(audit)


@pytest.mark.parametrize("scenario", ["missing", "corrupt"])
def test_missing_and_corrupt_snapshot_short_circuit_before_engine_and_persistence(
    scenario: str,
    session_factory: sessionmaker[Session],
    audit: Audit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory, with_snapshot=scenario != "missing")
    if scenario == "corrupt":
        with session_factory() as session, session.begin():
            session.execute(
                RepositorySnapshot.__table__.update()
                .where(RepositorySnapshot.__table__.c.id == SNAPSHOT_ROW_ID)
                .values(snapshot_json={"unexpected": "field"})
            )
    raw_before = _raw_snapshot_json(session_factory)
    before_job = _job_row_values(session_factory)
    engine = ControlledEngine(audit=audit)
    calls: list[str] = []
    real_get = repository_snapshot_store.get

    def _spy_get(session: Session, repository_id: str, commit_sha: str) -> Any:
        calls.append("snapshot_get")
        return real_get(session, repository_id, commit_sha)

    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        calls.append("unexpected")
        raise AssertionError("snapshot failure must short-circuit")

    monkeypatch.setattr(repository_snapshot_store, "get", _spy_get)
    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_terminal_result",
        _unexpected,
    )

    with pytest.raises(TerminalJobError) as exc_info:
        _run_sequence(
            session_factory=_tracking_factory(session_factory, audit),
            claimed_job=_claimed_job(),
            analysis_service=engine,  # type: ignore[arg-type]
            audit=audit,
        )

    expected_code = (
        analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE
        if scenario == "missing"
        else analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE
    )
    _assert_safe_error(exc_info, expected_code)
    assert calls == ["snapshot_get"]
    assert engine.calls == []
    assert len(audit.created) == 2
    assert audit.created_phases == ["ownership", "snapshot"]
    assert audit.rollbacks == audit.created
    assert audit.closes == audit.created
    assert audit.commits == []
    assert audit.commit_events == []
    assert audit.written_tables == set()
    assert _raw_snapshot_json(session_factory) == raw_before
    assert _job_row_values(session_factory) == before_job
    _assert_sessions_closed(audit)


def test_engine_identity_mismatch_short_circuits_before_persistence(
    session_factory: sessionmaker[Session],
    audit: Audit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    before_job = _job_row_values(session_factory)
    engine = ControlledEngine(
        result=_engine_result(commit_sha=OTHER_COMMIT_SHA), audit=audit
    )
    calls: list[str] = []

    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        calls.append("unexpected")
        raise AssertionError("identity mismatch must short-circuit")

    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_terminal_result",
        _unexpected,
    )

    with pytest.raises(TerminalJobError) as exc_info:
        _run_sequence(
            session_factory=_tracking_factory(session_factory, audit),
            claimed_job=_claimed_job(),
            analysis_service=engine,  # type: ignore[arg-type]
            audit=audit,
        )

    _assert_safe_error(exc_info, analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE)
    assert calls == []
    assert len(engine.calls) == 1
    assert len(audit.created) == 2
    assert audit.created_phases == ["ownership", "snapshot"]
    assert audit.written_tables == set()
    assert audit.commit_events == []
    _assert_no_analysis_rows(session_factory)
    assert _job_row_values(session_factory) == before_job
    _assert_sessions_closed(audit)


def test_engine_failure_records_safe_failed_run_without_job_mutation(
    session_factory: sessionmaker[Session],
    audit: Audit,
) -> None:
    _seed(session_factory)
    before_job = _job_row_values(session_factory)
    engine = ControlledEngine(
        exc=AnalysisExecutionError("static_analysis_unavailable"), audit=audit
    )
    trace: list[str] = []

    identity = _run_sequence(
        session_factory=_tracking_factory(session_factory, audit),
        claimed_job=_claimed_job(),
        analysis_service=engine,  # type: ignore[arg-type]
        audit=audit,
        trace=trace,
    )

    assert trace == [
        "payload",
        "ownership",
        "snapshot",
        "engine_failed",
        "failed_persisted",
    ]
    assert identity.status == "failed"
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == identity.id
    assert runs[0].job_id == JOB_ID
    assert runs[0].status == "failed"
    assert runs[0].error_message == "static_analysis_unavailable"
    assert findings == []
    assert _job_row_values(session_factory) == before_job
    assert audit.written_tables == {"analysis_runs"}
    assert audit.commit_events == ["persist"]
    _assert_sessions_closed(audit)


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError(f"token={SECRET_DETAIL}"),
        RetryableJobError(
            "Worker job failed with a retryable error.",
            code="analysis_persistence_unavailable",
        ),
        LeaseLostError(),
    ],
    ids=["unknown_exception", "retryable", "lease_lost"],
)
def test_runtime_errors_propagate_unchanged_without_analysis_rows_or_job_writes(
    failure: Exception,
    session_factory: sessionmaker[Session],
    audit: Audit,
) -> None:
    _seed(session_factory)
    before_job = _job_row_values(session_factory)
    engine = ControlledEngine(exc=failure, audit=audit)

    with pytest.raises(type(failure)) as exc_info:
        _run_sequence(
            session_factory=_tracking_factory(session_factory, audit),
            claimed_job=_claimed_job(),
            analysis_service=engine,  # type: ignore[arg-type]
            audit=audit,
        )

    assert exc_info.value is failure
    assert len(engine.calls) == 1
    assert len(audit.created) == 2
    assert audit.created_phases == ["ownership", "snapshot"]
    assert audit.written_tables == set()
    assert audit.commit_events == []
    _assert_no_analysis_rows(session_factory)
    assert _job_row_values(session_factory) == before_job
    _assert_sessions_closed(audit)


def test_persistence_failure_maps_to_safe_terminal_error_without_job_writes(
    session_factory: sessionmaker[Session],
    audit: Audit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    before_job = _job_row_values(session_factory)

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
        _run_sequence(
            session_factory=_tracking_factory(session_factory, audit),
            claimed_job=_claimed_job(),
            analysis_service=ControlledEngine(audit=audit),  # type: ignore[arg-type]
            audit=audit,
        )

    _assert_safe_error(
        exc_info, analysis_run_handler.ANALYSIS_PERSISTENCE_FAILED_CODE
    )
    assert exc_info.value.code != analysis_run_handler.ANALYSIS_FAILED_CODE
    assert audit.written_tables == set()
    assert audit.commit_events == []
    _assert_no_analysis_rows(session_factory)
    assert _job_row_values(session_factory) == before_job
    _assert_sessions_closed(audit)


def test_same_job_replay_through_full_sequence_is_idempotent(
    session_factory: sessionmaker[Session],
    audit: Audit,
) -> None:
    _seed(session_factory)
    before_job = _job_row_values(session_factory)
    claimed_job = _claimed_job()
    engine = ControlledEngine(audit=audit)

    first = _run_sequence(
        session_factory=_tracking_factory(session_factory, audit),
        claimed_job=claimed_job,
        analysis_service=engine,  # type: ignore[arg-type]
        audit=audit,
    )
    second = _run_sequence(
        session_factory=_tracking_factory(session_factory, audit),
        claimed_job=claimed_job,
        analysis_service=engine,  # type: ignore[arg-type]
        audit=audit,
    )

    assert second == first
    assert len(engine.calls) == 2
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == first.id
    assert runs[0].job_id == JOB_ID
    assert len(findings) == 2
    assert _job_row_values(session_factory) == before_job
    assert audit.written_tables == {"analysis_runs", "findings"}
    # First sequence commits the insert; replay commits the fresh read-verify tx.
    assert len(audit.commit_events) == 2
    assert set(audit.commit_events) == {"persist"}
    _assert_sessions_closed(audit)


@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "engine_failure",
        "persistence_failure",
        "invalid_payload",
        "ownership_denial",
        "snapshot_missing",
        "identity_mismatch",
        "unexpected_exception",
    ],
)
def test_worker_job_row_is_never_mutated_on_any_path(
    scenario: str,
    session_factory: sessionmaker[Session],
    audit: Audit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory, with_snapshot=scenario != "snapshot_missing")
    before_job = _job_row_values(session_factory)
    engine_exc: Exception | None = None
    engine_result = _engine_result()
    raw_payload = None
    if scenario == "engine_failure":
        engine_exc = AnalysisExecutionError("static_analysis_unavailable")
    elif scenario == "identity_mismatch":
        engine_result = _engine_result(commit_sha=OTHER_COMMIT_SHA)
    elif scenario == "unexpected_exception":
        engine_exc = RuntimeError(f"token={SECRET_DETAIL}")
    elif scenario == "invalid_payload":
        raw_payload = MappingProxyType(
            {
                "repository_id": REPO_ID,
                "user_id": USER_ID,
                "commit_sha": "not-a-sha",
            }
        )
    elif scenario == "ownership_denial":
        with session_factory() as session, session.begin():
            session.execute(
                UserInstallationAccess.__table__.delete().where(
                    UserInstallationAccess.__table__.c.id == ACCESS_ID
                )
            )
    elif scenario == "persistence_failure":
        monkeypatch.setattr(
            analysis_persistence_service.AnalysisPersistenceService,
            "persist_terminal_result",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                OperationalError("INSERT failed", {}, RuntimeError(SECRET_DETAIL))
            ),
        )

    expected_terminal_code: str | None = {
        "invalid_payload": analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE,
        "ownership_denial": "repo_snapshot_access_denied",
        "snapshot_missing": analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE,
        "identity_mismatch": analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE,
        "persistence_failure": analysis_run_handler.ANALYSIS_PERSISTENCE_FAILED_CODE,
    }.get(scenario)
    context: Any = (
        pytest.raises(TerminalJobError)
        if expected_terminal_code is not None
        else (
            pytest.raises(RuntimeError)
            if scenario == "unexpected_exception"
            else nullcontext()
        )
    )
    with context as exc_info:
        identity = _run_sequence(
            session_factory=_tracking_factory(session_factory, audit),
            claimed_job=_claimed_job(),
            analysis_service=ControlledEngine(
                result=engine_result, exc=engine_exc, audit=audit
            ),  # type: ignore[arg-type]
            raw_payload=raw_payload,
            audit=audit,
        )

    if expected_terminal_code is not None:
        assert exc_info.value.code == expected_terminal_code
    elif scenario == "unexpected_exception":
        assert exc_info.value is engine_exc
    elif scenario == "engine_failure":
        assert identity.status == "failed"
    else:
        assert identity.status == "succeeded"

    assert _job_row_values(session_factory) == before_job
    assert audit.written_tables.isdisjoint({"jobs", "repository_snapshots"})
    _assert_sessions_closed(audit)


def test_safe_error_constructors_match_runtime_output_contract() -> None:
    errors = (
        analysis_run_handler.analysis_invalid_payload_error(),
        analysis_run_handler.analysis_snapshot_error(
            analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE
        ),
        analysis_run_handler.analysis_snapshot_error(
            analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE
        ),
        analysis_run_handler.analysis_input_invalid_error(),
        analysis_run_handler.analysis_persistence_error(),
        analysis_run_handler.analysis_failed_error(),
    )
    for error in errors:
        assert isinstance(error, TerminalJobError)
        assert validate_error_code(error.code) == error.code
        assert validate_error_message(error.message) == error.message
        assert error.__cause__ is None
        rendered = " ".join((str(error), repr(error), error.code, error.message))
        for fragment in _FORBIDDEN_LEAK_FRAGMENTS:
            assert fragment not in rendered
        result = JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=JobFailureClass.TERMINAL,
            error_code=error.code,
            error_message=error.message,
        )
        assert result.error_code == error.code
        assert result.error_message == error.message

    invalid_payload_result = analysis_run_handler.analysis_invalid_payload_result()
    assert invalid_payload_result == JobExecutionResult(
        outcome=JobOutcome.FAILED,
        failure_class=JobFailureClass.TERMINAL,
        error_code=analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE,
        error_message=analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_MESSAGE,
    )
    succeeded = JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert succeeded.failure_class is None
    assert succeeded.error_code is None
    assert succeeded.error_message is None
