"""Focused M5 tests for the ``repo_snapshot_sync`` handler orchestration.

All tests use in-memory SQLite and a fake ``get_json`` transport; no production
producer endpoints or external HTTP calls are involved. Test-only enqueue uses
the existing ``enqueue_executable_job`` service.
"""

from __future__ import annotations

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import (
    IntegrityError,
    InterfaceError,
    OperationalError,
)
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.exceptions import (
    GitHubAppConfigurationError,
    GitHubAppProviderError,
    GitHubResourceNotFoundError,
)
from app.core.job_lifecycle import (
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_SUCCEEDED,
)
from app.core.repository_snapshot_limits import RepositorySnapshotPersistenceLimits
from app.database.base import Base
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.repository_snapshot import RepositorySnapshot
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services import repository_snapshot_store
from app.services.job_enqueue_service import enqueue_executable_job
from app.services.repository_code_service import RepositoryFileFilterConfig
from app.worker.bootstrap import build_default_registry
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import TerminalJobError
from app.worker.repo_snapshot_sync_handler import RepoSnapshotSyncHandler
from app.worker.runtime import WorkerRuntime

REPOSITORY_ID = "11111111-1111-4111-8111-111111111111"
INSTALLATION_ID = "22222222-2222-4222-8222-222222222222"
GITHUB_INSTALLATION_API_ID = 777
USER_ID = "33333333-3333-4333-8333-333333333333"
ACCESS_ID = "44444444-4444-4444-8444-444444444444"
JOB_ID = "55555555-5555-4555-8555-555555555555"
LEASE_TOKEN = "66666666-6666-4666-8666-666666666666"
COMMIT_SHA = "a" * 40
TREE_SHA = "b" * 40
BLOB_SHA = "c" * 40
SOURCE = "print('hello')\n"
REF_PATH = "/repos/org/repo/git/ref/heads/main"
COMMIT_PATH = f"/repos/org/repo/commits/{COMMIT_SHA}"
TREE_PATH = f"/repos/org/repo/git/trees/{TREE_SHA}"
BLOB_PATH = f"/repos/org/repo/git/blobs/{BLOB_SHA}"

_ALL_TABLES = [
    GitHubInstallation.__table__,
    Repository.__table__,
    User.__table__,
    UserInstallationAccess.__table__,
    RepositorySnapshot.__table__,
    Job.__table__,
]


class FakeApiClient:
    """Deterministic DB-free stand-in for ``GitHubApiClient.get_json``."""

    def __init__(
        self,
        *,
        commit_sha: str = COMMIT_SHA,
        tree_entries: list[dict] | None = None,
        source: str = SOURCE,
        missing_paths: frozenset[str] = frozenset(),
        error_by_path: dict[str, BaseException] | None = None,
        on_call: object = None,
    ) -> None:
        self.commit_sha = commit_sha
        self.tree_entries = (
            tree_entries
            if tree_entries is not None
            else [
                {
                    "path": "sample.py",
                    "mode": "100644",
                    "type": "blob",
                    "sha": BLOB_SHA,
                    "size": len(source.encode("utf-8")),
                }
            ]
        )
        self.source = source
        self.missing_paths = missing_paths
        self.error_by_path = error_by_path or {}
        self.on_call = on_call
        self.calls: list[tuple[int, str, bool]] = []

    def get_json(
        self, installation_id: int, path: str, *, params=None, allow_missing=False
    ):
        self.calls.append((installation_id, path, allow_missing))
        if self.on_call is not None:
            self.on_call()
        if path in self.error_by_path:
            raise self.error_by_path[path]
        if path in self.missing_paths:
            raise GitHubResourceNotFoundError()
        if path == REF_PATH:
            return {
                "ref": "refs/heads/main",
                "object": {"type": "commit", "sha": self.commit_sha},
            }
        commit_path = f"/repos/org/repo/commits/{self.commit_sha}"
        if path == commit_path:
            return {"sha": self.commit_sha, "commit": {"tree": {"sha": TREE_SHA}}}
        if path == TREE_PATH:
            return {"tree": self.tree_entries, "truncated": False}
        if path == BLOB_PATH:
            encoded = base64.b64encode(self.source.encode("utf-8")).decode("ascii")
            return {
                "sha": BLOB_SHA,
                "encoding": "base64",
                "content": encoded,
                "size": len(self.source.encode("utf-8")),
            }
        raise GitHubResourceNotFoundError()


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _seed(
    engine,
    *,
    repo_exists: bool = True,
    is_active: bool = True,
    default_branch: str | None = "main",
    user_exists: bool = True,
    has_access: bool = True,
    deleted_at: datetime | None = None,
    suspended_at: datetime | None = None,
) -> None:
    with Session(engine) as db, db.begin():
        db.execute(
            GitHubInstallation.__table__.insert().values(
                id=INSTALLATION_ID,
                installation_id=GITHUB_INSTALLATION_API_ID,
                account_login="org",
                account_type="Organization",
                deleted_at=deleted_at,
                suspended_at=suspended_at,
            )
        )
        if user_exists:
            db.execute(
                User.__table__.insert().values(
                    id=USER_ID,
                    github_user_id=101,
                    username="octocat",
                )
            )
        if has_access and user_exists:
            db.execute(
                UserInstallationAccess.__table__.insert().values(
                    id=ACCESS_ID,
                    user_id=USER_ID,
                    installation_id=INSTALLATION_ID,
                    access_role="owner",
                )
            )
        if repo_exists:
            db.execute(
                Repository.__table__.insert().values(
                    id=REPOSITORY_ID,
                    installation_id=INSTALLATION_ID,
                    github_repo_id=42,
                    name="repo",
                    full_name="org/repo",
                    repo_url="https://github.com/org/repo",
                    default_branch=default_branch,
                    is_active=is_active,
                )
            )


@pytest.fixture
def db_env():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=_ALL_TABLES)
    active_connections: list[object] = []

    @event.listens_for(engine, "checkout")
    def _on_checkout(dbapi_connection, connection_record, connection_proxy):
        active_connections.append(dbapi_connection)

    @event.listens_for(engine, "checkin")
    def _on_checkin(dbapi_connection, connection_record):
        active_connections.remove(dbapi_connection)

    _seed(engine)
    yield engine, active_connections
    engine.dispose()


def _claimed_job(
    *, payload: dict[str, object] | None = None, max_attempts: int = 3
) -> ClaimedJob:
    return ClaimedJob(
        job_id=JOB_ID,
        job_type="repo_snapshot_sync",
        payload=payload or {"repository_id": REPOSITORY_ID, "user_id": USER_ID},
        attempts=1,
        max_attempts=max_attempts,
        lease_token=LEASE_TOKEN,
        lease_expires_at=_now(),
    )


def _context(
    db_env,
    *,
    job: ClaimedJob | None = None,
    assert_no_db_on_http: bool = True,
) -> tuple[JobExecutionContext, list[Session], list[object]]:
    engine, active_connections = db_env
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    active_sessions: list[Session] = []

    def _tracked_factory() -> Session:
        session = session_factory()
        active_sessions.append(session)
        original_close = session.close

        def _close() -> None:
            if session in active_sessions:
                active_sessions.remove(session)
            original_close()

        session.close = _close  # type: ignore[method-assign]
        return session

    def _assert_no_db() -> None:
        if assert_no_db_on_http:
            assert active_sessions == [], "DB session was held across GitHub HTTP"
            assert active_connections == [], "DB connection was held across GitHub HTTP"

    context = JobExecutionContext(
        job=job or _claimed_job(),
        worker_id="test-worker",
        settings=Settings(),
        clock=_now,
        session_factory=_tracked_factory,
    )
    return context, active_sessions, active_connections


def _handler(
    client: FakeApiClient,
    *,
    limits: RepositorySnapshotPersistenceLimits | None = None,
    file_filter: RepositoryFileFilterConfig | None = None,
) -> RepoSnapshotSyncHandler:
    client.on_call = None  # set by _run below
    return RepoSnapshotSyncHandler(
        api_client_factory=lambda _settings: client,
        limits=limits,
        file_filter=file_filter,
    )


def _run(
    db_env,
    handler: RepoSnapshotSyncHandler,
    client: FakeApiClient,
    **kwargs,
) -> tuple[JobExecutionResult, list[Session]]:
    context, active_sessions, _ = _context(db_env, **kwargs)
    client.on_call = lambda: (
        None
        if not active_sessions and not db_env[1]
        else pytest.fail("DB session/connection held across GitHub HTTP")
    )
    try:
        return handler.run(context), active_sessions
    finally:
        client.on_call = None


def _snapshot_rows(engine):
    with Session(engine) as db:
        return db.execute(select(RepositorySnapshot.__table__)).all()


def _job_row(engine) -> dict:
    with Session(engine) as db:
        row = db.execute(select(Job.__table__).limit(1)).first()
        return dict(row._mapping) if row is not None else {}


def _assert_failure(
    result: JobExecutionResult,
    *,
    failure_class: JobFailureClass,
    error_code: str,
    message: str = "Repository snapshot synchronization failed.",
) -> None:
    assert result.outcome is JobOutcome.FAILED
    assert result.failure_class is failure_class
    assert result.error_code == error_code
    assert result.error_message == message


# --- Handler success, idempotency, and boundary guarantees ---


def test_successful_snapshot_retrieval_and_persistence(db_env) -> None:
    engine, _ = db_env
    client = FakeApiClient()
    before_job = _job_row(engine)

    result, active_sessions = _run(db_env, _handler(client), client)

    assert result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert active_sessions == []
    assert client.calls[0][0] == GITHUB_INSTALLATION_API_ID
    assert client.calls[0][1] == REF_PATH
    rows = _snapshot_rows(engine)
    assert len(rows) == 1
    with Session(engine) as db:
        stored = repository_snapshot_store.get(db, REPOSITORY_ID, COMMIT_SHA)
    assert stored is not None
    assert stored.commit_sha == COMMIT_SHA
    assert stored.repository_full_name == "org/repo"
    assert [file.source_content for file in stored.files] == [SOURCE]
    assert stored.selected_file_count == 1
    assert stored.retrieved_file_count == 1
    # No direct or indirect jobs-row writes from the handler.
    assert _job_row(engine) == before_job


def test_duplicate_snapshot_is_successful_no_op(db_env) -> None:
    engine, _ = db_env
    client = FakeApiClient()
    handler = _handler(client)

    first, _ = _run(db_env, handler, client)
    first_row = _snapshot_rows(engine)[0]
    second, _ = _run(db_env, handler, client)
    rows = _snapshot_rows(engine)

    assert first == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert second == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert len(rows) == 1
    assert rows[0] == first_row


def test_moved_head_persists_new_immutable_snapshot(db_env) -> None:
    engine, _ = db_env
    moved_sha = "d" * 40
    client = FakeApiClient(commit_sha=COMMIT_SHA)
    handler = _handler(client)

    assert _run(db_env, handler, client)[0].outcome is JobOutcome.SUCCEEDED
    client.commit_sha = moved_sha
    assert _run(db_env, handler, client)[0].outcome is JobOutcome.SUCCEEDED

    rows = _snapshot_rows(engine)
    assert {row.commit_sha for row in rows} == {COMMIT_SHA, moved_sha}
    assert len({row.id for row in rows}) == 2


# --- Phase 1: M3 ownership and M4 installation lifecycle denials ---


@pytest.mark.parametrize(
    "seed_kwargs",
    [
        {"repo_exists": False},
        {"is_active": False},
        {"has_access": False},
        {"user_exists": False},
        {"deleted_at": _now()},
        {"suspended_at": _now()},
    ],
    ids=[
        "missing_repository",
        "inactive_repository",
        "missing_installation_access",
        "missing_user",
        "deleted_installation",
        "suspended_installation",
    ],
)
def test_authorization_denials_are_terminal_without_github_http(
    db_env, seed_kwargs
) -> None:
    engine, _ = db_env
    # Reseed the SQLite scratch DB for this parametrized case.
    with Session(engine) as db, db.begin():
        db.execute(GitHubInstallation.__table__.delete())
        db.execute(Repository.__table__.delete())
        db.execute(UserInstallationAccess.__table__.delete())
        db.execute(User.__table__.delete())
    _seed(engine, **seed_kwargs)
    client = FakeApiClient()

    result, active_sessions = _run(db_env, _handler(client), client)

    _assert_failure(
        result,
        failure_class=JobFailureClass.TERMINAL,
        error_code="repo_snapshot_access_denied",
    )
    assert client.calls == []
    assert _snapshot_rows(engine) == []
    assert active_sessions == []


def test_access_revocation_between_runs_fails_closed(db_env) -> None:
    engine, _ = db_env
    client = FakeApiClient()
    handler = _handler(client)

    assert _run(db_env, handler, client)[0].outcome is JobOutcome.SUCCEEDED
    with Session(engine) as db, db.begin():
        db.execute(UserInstallationAccess.__table__.delete())
    client.calls.clear()

    result, _ = _run(db_env, handler, client)
    _assert_failure(
        result,
        failure_class=JobFailureClass.TERMINAL,
        error_code="repo_snapshot_access_denied",
    )
    assert client.calls == []


# --- Phase 2: ref resolution and provider errors ---


@pytest.mark.parametrize("default_branch", [None, "bad branch", "refs/heads/main"])
def test_missing_or_invalid_default_branch_terminal_ref_unavailable(
    db_env, default_branch
) -> None:
    engine, _ = db_env
    with Session(engine) as db, db.begin():
        db.execute(
            Repository.__table__.update()
            .where(Repository.__table__.c.id == REPOSITORY_ID)
            .values(default_branch=default_branch)
        )
    client = FakeApiClient()

    result, _ = _run(db_env, _handler(client), client)

    _assert_failure(
        result,
        failure_class=JobFailureClass.TERMINAL,
        error_code="repo_snapshot_ref_unavailable",
    )
    assert client.calls == []
    assert _snapshot_rows(engine) == []


@pytest.mark.parametrize(
    "path",
    [REF_PATH, COMMIT_PATH, TREE_PATH],
    ids=["ref_endpoint", "commit_endpoint", "tree_endpoint"],
)
def test_404_410_ref_commit_tree_is_terminal_ref_unavailable(db_env, path) -> None:
    client = FakeApiClient(missing_paths=frozenset({path}))

    result, _ = _run(db_env, _handler(client), client)

    _assert_failure(
        result,
        failure_class=JobFailureClass.TERMINAL,
        error_code="repo_snapshot_ref_unavailable",
    )
    assert _snapshot_rows(db_env[0]) == []


@pytest.mark.parametrize(
    "path",
    [REF_PATH, COMMIT_PATH, TREE_PATH, BLOB_PATH],
    ids=["ref_endpoint", "commit_endpoint", "tree_endpoint", "blob_endpoint"],
)
def test_provider_outages_are_retryable(db_env, path) -> None:
    client = FakeApiClient(
        error_by_path={path: GitHubAppProviderError("429 rate limited")}
    )

    result, _ = _run(db_env, _handler(client), client)

    _assert_failure(
        result,
        failure_class=JobFailureClass.RETRYABLE,
        error_code="repo_snapshot_provider_unavailable",
    )
    assert "429" not in (result.error_message or "")
    assert _snapshot_rows(db_env[0]) == []


@pytest.mark.parametrize(
    "fail_at_client_creation",
    [False, True],
    ids=["during_http", "during_client_creation"],
)
def test_configuration_error_propagates_to_runtime_handler_error(
    db_env, fail_at_client_creation
) -> None:
    engine, _ = db_env
    before_job = _job_row(engine)
    client = FakeApiClient(
        error_by_path={REF_PATH: GitHubAppConfigurationError("private key missing")}
    )
    if fail_at_client_creation:
        handler = RepoSnapshotSyncHandler(
            api_client_factory=lambda _settings: (_ for _ in ()).throw(
                GitHubAppConfigurationError("private key missing")
            )
        )
    else:
        handler = _handler(client)

    with pytest.raises(GitHubAppConfigurationError):
        _run(db_env, handler, client)

    assert _snapshot_rows(engine) == []
    assert _job_row(engine) == before_job


# --- Phase 3: P4 size gates and store failures ---


@pytest.mark.parametrize(
    "limits,source,extra_tree_entries",
    [
        (
            RepositorySnapshotPersistenceLimits(max_files=1),
            SOURCE,
            [
                {
                    "path": "second.py",
                    "mode": "100644",
                    "type": "blob",
                    "sha": BLOB_SHA,
                    "size": len(SOURCE.encode("utf-8")),
                }
            ],
        ),
        (RepositorySnapshotPersistenceLimits(max_file_bytes=4), SOURCE, None),
        (RepositorySnapshotPersistenceLimits(max_source_lines=1), "a\nb\n", None),
        (RepositorySnapshotPersistenceLimits(max_total_source_bytes=4), SOURCE, None),
        (
            RepositorySnapshotPersistenceLimits(max_serialized_snapshot_bytes=10),
            SOURCE,
            None,
        ),
        (
            RepositorySnapshotPersistenceLimits(max_skipped_files=1),
            SOURCE,
            [
                {
                    "path": "notes.txt",
                    "mode": "100644",
                    "type": "blob",
                    "sha": BLOB_SHA,
                    "size": 1,
                },
                {
                    "path": "README.md",
                    "mode": "100644",
                    "type": "blob",
                    "sha": BLOB_SHA,
                    "size": 1,
                },
            ],
        ),
    ],
    ids=[
        "max_files",
        "max_file_bytes",
        "max_source_lines",
        "max_total_source_bytes",
        "max_serialized_snapshot_bytes",
        "max_skipped_files",
    ],
)
def test_persistence_limits_reject_with_terminal_too_large(
    db_env, limits, source, extra_tree_entries
) -> None:
    engine, _ = db_env
    with Session(engine) as db, db.begin():
        db.execute(Repository.__table__.update().values(default_branch="main"))
    entries = FakeApiClient(source=source).tree_entries
    if extra_tree_entries:
        entries = entries + extra_tree_entries
    client = FakeApiClient(source=source, tree_entries=entries)

    result, _ = _run(db_env, _handler(client, limits=limits), client)

    _assert_failure(
        result,
        failure_class=JobFailureClass.TERMINAL,
        error_code="repo_snapshot_too_large",
        message="Repository snapshot exceeds persistence limits.",
    )
    assert _snapshot_rows(engine) == []


@pytest.mark.parametrize(
    "error",
    [
        OperationalError("INSERT", {}, Exception("db unavailable")),
        InterfaceError("SELECT", {}, Exception("connection lost")),
        SQLAlchemyTimeoutError("SELECT", {}, Exception("pool timeout")),
    ],
    ids=["operational_error", "interface_error", "sqlalchemy_timeout"],
)
def test_store_availability_failures_are_retryable(db_env, error) -> None:
    client = FakeApiClient()
    handler = _handler(client)

    with patch(
        "app.worker.repo_snapshot_sync_handler.save_if_absent", side_effect=error
    ):
        result, _ = _run(db_env, handler, client)

    _assert_failure(
        result,
        failure_class=JobFailureClass.RETRYABLE,
        error_code="repo_snapshot_store_unavailable",
    )
    assert _snapshot_rows(db_env[0]) == []


def test_mysql_packet_too_large_1153_is_terminal(db_env) -> None:
    client = FakeApiClient()
    handler = _handler(client)
    insert_sentinel = object()
    real_execute = Connection.execute

    def _execute_with_packet_too_large(self, statement, *args, **kwargs):
        if statement is insert_sentinel:
            # Mirrors PyMySQL's DBAPI error surfaced by the real P4 store.
            raise OperationalError(
                "INSERT",
                {},
                SimpleNamespace(errno=1153, args=(1153, "packet too large")),
            )
        return real_execute(self, statement, *args, **kwargs)

    with (
        patch.object(
            repository_snapshot_store,
            "_insert_if_absent_statement",
            return_value=insert_sentinel,
        ),
        patch.object(
            Connection,
            "execute",
            autospec=True,
            side_effect=_execute_with_packet_too_large,
        ),
    ):
        result, _ = _run(db_env, handler, client)

    _assert_failure(
        result,
        failure_class=JobFailureClass.TERMINAL,
        error_code="repo_snapshot_too_large",
        message="Repository snapshot exceeds persistence limits.",
    )
    assert _snapshot_rows(db_env[0]) == []


def test_unexpected_integrity_failure_propagates_for_runtime_handler_error(
    db_env,
) -> None:
    engine, _ = db_env
    client = FakeApiClient()
    handler = _handler(client)

    with (
        patch(
            "app.worker.repo_snapshot_sync_handler.save_if_absent",
            side_effect=IntegrityError(
                "INSERT", {}, Exception("fk violation with secret token")
            ),
        ),
        pytest.raises(IntegrityError),
    ):
        _run(db_env, handler, client)

    assert _snapshot_rows(engine) == []


def test_corrupt_persisted_snapshot_is_not_repaired_or_overwritten(db_env) -> None:
    engine, active_connections = db_env
    corrupt_payload = {"unexpected": "payload", "source": SOURCE, "token": "ghp_secret"}
    corrupt_id = str(uuid4())
    with Session(engine) as db, db.begin():
        db.execute(
            RepositorySnapshot.__table__.insert().values(
                id=corrupt_id,
                repository_id=REPOSITORY_ID,
                commit_sha=COMMIT_SHA,
                snapshot_json=corrupt_payload,
            )
        )
    client = FakeApiClient()

    # Direct handler invocation: strict get() validation propagates unwrapped.
    with pytest.raises(ValidationError):
        _run(db_env, _handler(client), client)

    rows = _snapshot_rows(engine)
    assert len(rows) == 1
    assert rows[0].id == corrupt_id
    assert rows[0].snapshot_json == corrupt_payload
    with Session(engine) as db, pytest.raises(ValidationError):
        repository_snapshot_store.get(db, REPOSITORY_ID, COMMIT_SHA)

    # Worker runtime: the propagated ValidationError becomes safe terminal
    # `handler_error` with no secret leakage and no repair of the stored row.
    _enqueue_test_job(engine)
    events: list[dict] = []
    runtime = _runtime(
        engine,
        active_connections,
        handler=_handler(client),
        event_logger=lambda **kwargs: events.append(kwargs),
    )
    runtime._run_cycle()

    state = _job_row(engine)
    assert state["status"] == JOB_STATUS_EXHAUSTED
    assert state["error_code"] == "handler_error"
    assert state["last_error"] == "Job execution failed."
    assert "ghp_" not in state["last_error"]
    assert SOURCE.strip() not in state["last_error"]
    assert any(
        e.get("event") == "job.exhausted" and e.get("error_code") == "handler_error"
        for e in events
    )
    rows_after_runtime = _snapshot_rows(engine)
    assert len(rows_after_runtime) == 1
    assert rows_after_runtime[0].id == corrupt_id
    assert rows_after_runtime[0].snapshot_json == corrupt_payload


def test_no_sensitive_values_in_failure_results(db_env) -> None:
    client = FakeApiClient(
        error_by_path={
            REF_PATH: GitHubAppProviderError(
                "token ghp_abcdefghijklmnopqrstuvwxyz123456 at https://api.github.com/org/repo"
            )
        }
    )

    result, _ = _run(db_env, _handler(client), client)

    for value in (result.error_code, result.error_message):
        assert value is not None
        assert "ghp_" not in value
        assert "https://" not in value
        assert SOURCE.strip() not in value


# --- Runtime integration (test-only enqueue, no producer endpoint) ---


def _runtime(
    engine, active_connections, *, handler: RepoSnapshotSyncHandler, event_logger
):
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return WorkerRuntime(
        settings=Settings(),
        registry=build_default_registry([handler]),
        session_factory=session_factory,
        clock=lambda: _now() + timedelta(seconds=1),
        event_logger=event_logger,
        stop_check=lambda: False,
    )


def _enqueue_test_job(
    engine, *, max_attempts: int = 3, request_id: str | None = None
) -> str:
    with Session(engine) as db, db.begin():
        job = enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            {"repository_id": REPOSITORY_ID, "user_id": USER_ID},
            f"repo-snapshot:{REPOSITORY_ID}:{request_id or uuid4()}",
            max_attempts,
        )
        return job.id


def test_runtime_end_to_end_success_with_test_only_enqueue(db_env) -> None:
    engine, active_connections = db_env
    client = FakeApiClient()
    handler = _handler(client)
    job_id = _enqueue_test_job(engine)
    events: list[dict] = []

    runtime = _runtime(
        engine,
        active_connections,
        handler=handler,
        event_logger=lambda **kwargs: events.append(kwargs),
    )
    runtime._run_cycle()

    state = _job_row(engine)
    assert state["id"] == job_id
    assert state["status"] == JOB_STATUS_SUCCEEDED
    assert state["attempts"] == 1
    assert state["lease_token"] is None
    assert len(_snapshot_rows(engine)) == 1

    # Strict read: proves persisted row exists for the expected repo+commit and
    # that stored JSON validates as a RepositoryCodeSnapshot (no corruption).
    with Session(engine) as db:
        snapshot = repository_snapshot_store.get(db, REPOSITORY_ID, COMMIT_SHA)
    assert snapshot is not None
    assert snapshot.repository_id == REPOSITORY_ID
    assert snapshot.github_repo_id == 42
    assert snapshot.repository_name == "repo"
    assert snapshot.repository_full_name == "org/repo"
    assert snapshot.commit_sha == COMMIT_SHA
    assert snapshot.total_tree_entries == 1
    assert snapshot.selected_file_count == 1
    assert snapshot.retrieved_file_count == 1
    assert snapshot.skipped_files == []
    assert len(snapshot.files) == 1
    persisted_file = snapshot.files[0]
    assert persisted_file.repository_id == REPOSITORY_ID
    assert persisted_file.github_repo_id == 42
    assert persisted_file.repository_name == "repo"
    assert persisted_file.commit_sha == COMMIT_SHA
    assert persisted_file.file_path == "sample.py"
    assert persisted_file.file_name == "sample.py"
    assert persisted_file.file_extension == ".py"
    assert persisted_file.detected_language == "Python"
    assert persisted_file.file_size == len(SOURCE.encode("utf-8"))
    assert persisted_file.source_content == SOURCE
    assert persisted_file.directory_hierarchy == []

    assert any(e.get("event") == "job.succeeded" for e in events)
    for logged_event in events:
        assert set(logged_event) <= {
            "event",
            "worker_id",
            "job_id",
            "job_type",
            "correlation_id",
            "outcome",
            "error_code",
            "duration_ms",
        }
        for value in logged_event.values():
            if isinstance(value, str):
                assert SOURCE.strip() not in value
                assert "ghp_" not in value


@pytest.mark.parametrize(
    "client_factory,expected_status,expected_code,expected_outcome",
    [
        (
            lambda: FakeApiClient(missing_paths=frozenset({REF_PATH})),
            JOB_STATUS_EXHAUSTED,
            "repo_snapshot_ref_unavailable",
            "exhausted",
        ),
        (
            lambda: FakeApiClient(error_by_path={REF_PATH: GitHubAppProviderError()}),
            JOB_STATUS_FAILED,
            "repo_snapshot_provider_unavailable",
            "failed",
        ),
        (
            lambda: FakeApiClient(
                error_by_path={REF_PATH: GitHubAppConfigurationError("bad key")}
            ),
            JOB_STATUS_EXHAUSTED,
            "handler_error",
            "exhausted",
        ),
    ],
    ids=[
        "terminal_ref_unavailable",
        "retryable_provider_unavailable",
        "configuration_error",
    ],
)
def test_runtime_failure_persistence_and_error_codes(
    db_env, client_factory, expected_status, expected_code, expected_outcome
) -> None:
    engine, active_connections = db_env
    client = client_factory()
    _enqueue_test_job(engine, max_attempts=3)
    events: list[dict] = []

    runtime = _runtime(
        engine,
        active_connections,
        handler=_handler(client),
        event_logger=lambda **kwargs: events.append(kwargs),
    )
    runtime._run_cycle()

    state = _job_row(engine)
    assert state["status"] == expected_status
    assert state["error_code"] == expected_code
    assert state["last_error"] in {
        "Repository snapshot synchronization failed.",
        "Job execution failed.",
    }
    assert any(e.get("event") == f"job.{expected_outcome}" for e in events)
    assert _snapshot_rows(engine) == []


def test_runtime_retryable_exhaustion_policy(db_env) -> None:
    """Retryable failure stays retryable while attempts remain, else exhausts."""

    engine, active_connections = db_env
    client = FakeApiClient(error_by_path={REF_PATH: GitHubAppProviderError()})
    retryable_job_id = _enqueue_test_job(engine, max_attempts=3)
    runtime = _runtime(
        engine,
        active_connections,
        handler=_handler(client),
        event_logger=lambda **kwargs: None,
    )

    runtime._run_cycle()
    with Session(engine) as db:
        retryable = db.get(Job, retryable_job_id)
    assert retryable is not None
    assert retryable.status == JOB_STATUS_FAILED
    assert retryable.attempts == 1
    assert retryable.error_code == "repo_snapshot_provider_unavailable"

    # The runtime does not itself reclaim `failed` rows; exhaustion follows
    # failure_service.py once claim consumes the final attempt budget.
    with Session(engine) as db, db.begin():
        db.execute(
            Job.__table__.update()
            .where(Job.__table__.c.id == retryable_job_id)
            .values(
                status="queued",
                attempts=2,
                available_at=_now() - timedelta(seconds=1),
            )
        )
    runtime._run_cycle()
    with Session(engine) as db:
        exhausted = db.get(Job, retryable_job_id)
    assert exhausted is not None
    assert exhausted.status == JOB_STATUS_EXHAUSTED
    assert exhausted.attempts == 3
    assert exhausted.error_code == "repo_snapshot_provider_unavailable"


def test_handler_rejects_unrecognized_error_class_without_wrapping(db_env) -> None:
    """Unexpected errors must not be converted into a new safe code."""
    engine, _ = db_env
    client = FakeApiClient()
    handler = _handler(client)

    with (
        patch(
            "app.worker.repo_snapshot_sync_handler.capture_repository_retrieval_context",
            side_effect=RuntimeError(
                "unexpected failure with token ghp_abcdefghijklmnopqrstuvwxyz123456"
            ),
        ),
        pytest.raises(RuntimeError),
    ):
        _run(db_env, handler, client)

    assert _snapshot_rows(engine) == []


def test_handler_class_matches_contract_protocol() -> None:
    handler = RepoSnapshotSyncHandler()
    assert type(handler.job_type) is str
    assert handler.job_type == "repo_snapshot_sync"
    assert callable(handler.run)
    assert isinstance(TerminalJobError("safe", code="safe_code"), TerminalJobError)
    assert replace(RepositorySnapshotPersistenceLimits(), max_files=10).max_files == 10
