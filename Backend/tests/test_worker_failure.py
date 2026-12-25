"""Focused tests for database-backed executable lease failure recording.

These tests use in-memory SQLite only. They never contact MySQL or the
application database.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import (
    create_engine,
    event,
    func,
    inspect,
    select,
    update,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    next_failure_status,
)
from app.models.job import Job
from app.worker import failure_service
from app.worker.contracts import JobFailureClass
from app.worker.errors import LeaseLostError
from app.worker.failure_service import fail_executable_job
from app.worker.lease import ValidatedFailureRequest, validate_failure_request

NOW = datetime(2026, 1, 1, 12, 0, 0)
LEASE_EXPIRY = NOW + timedelta(seconds=300)
REPO_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
LEASE_TOKEN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_TOKEN = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
NON_V4_TOKEN = "cccccccc-cccc-1ccc-8ccc-cccccccccccc"
NEWER_TOKEN = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
NEWER_EXPIRY = NOW + timedelta(seconds=600)
ERROR_CODE = "upstream_timeout"
ERROR_MESSAGE = "Upstream request timed out"
PRESERVED_FIELDS = (
    "job_kind",
    "job_type",
    "payload",
    "attempts",
    "max_attempts",
    "started_at",
    "available_at",
    "locked_at",
    "locked_by",
    "completed_at",
    "correlation_id",
    "idempotency_key",
    "created_at",
)


@pytest.fixture
def engine():
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Job.__table__.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def db(engine) -> Session:
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()


def _payload_for(job_type: str) -> dict[str, str]:
    if job_type == "analysis_run":
        return {"repository_id": REPO_ID, "commit_sha": COMMIT_SHA}
    return {"repository_id": REPO_ID}


def _make_job(
    *,
    job_id: str,
    job_type: str = "repo_snapshot_sync",
    job_kind: str = JOB_KIND_EXECUTABLE,
    status: str = JOB_STATUS_RUNNING,
    attempts: int = 1,
    max_attempts: int = 3,
    available_at: datetime = NOW,
    lease_token: str | None = LEASE_TOKEN,
    lease_expires_at: datetime | None = LEASE_EXPIRY,
    started_at: datetime | None = NOW,
    worker_heartbeat_at: datetime | None = NOW,
    locked_at: datetime | None = NOW - timedelta(hours=1),
    locked_by: str | None = "legacy-worker",
    idempotency_key: str | None = None,
) -> Job:
    return Job(
        id=job_id,
        job_kind=job_kind,
        job_type=job_type,
        payload=({} if job_kind == JOB_KIND_MARKER else _payload_for(job_type)),
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        available_at=available_at,
        lease_token=lease_token,
        lease_expires_at=lease_expires_at,
        started_at=started_at,
        worker_heartbeat_at=worker_heartbeat_at,
        locked_at=locked_at,
        locked_by=locked_by,
        idempotency_key=idempotency_key or f"failure-{job_id}",
    )


def _seed(db: Session, job: Job) -> None:
    db.add(job)
    db.commit()


def _request(**overrides: object) -> ValidatedFailureRequest:
    values: dict[str, object] = {
        "job_id": "10000000-0000-4000-8000-000000000001",
        "job_type": "repo_snapshot_sync",
        "lease_token": LEASE_TOKEN,
        "now": NOW,
        "failure_class": JobFailureClass.RETRYABLE,
        "error_code": ERROR_CODE,
        "error_message": ERROR_MESSAGE,
    }
    values.update(overrides)
    return validate_failure_request(**values)


def _fail(db: Session, **overrides: object) -> str:
    return fail_executable_job(db, _request(**overrides))


def _row_state(db: Session, job_id: str) -> dict[str, object] | None:
    table = Job.__table__
    with db.no_autoflush:
        row = (
            db.connection()
            .execute(
                select(
                    table.c.id,
                    table.c.job_kind,
                    table.c.job_type,
                    table.c.payload,
                    table.c.status,
                    table.c.attempts,
                    table.c.max_attempts,
                    table.c.available_at,
                    table.c.locked_at,
                    table.c.locked_by,
                    table.c.lease_token,
                    table.c.lease_expires_at,
                    table.c.started_at,
                    table.c.worker_heartbeat_at,
                    table.c.completed_at,
                    table.c.last_error,
                    table.c.error_code,
                    table.c.correlation_id,
                    table.c.idempotency_key,
                    table.c.created_at,
                    table.c.updated_at,
                ).where(table.c.id == job_id)
            )
            .one_or_none()
        )
    return dict(row._mapping) if row is not None else None


def _assert_preserved(before: dict[str, object], after: dict[str, object]) -> None:
    for field in PRESERVED_FIELDS:
        assert after[field] == before[field], field


@pytest.mark.parametrize(
    ("failure_class", "attempts", "max_attempts", "expected_status"),
    [
        (JobFailureClass.RETRYABLE, 1, 3, JOB_STATUS_FAILED),
        (JobFailureClass.RETRYABLE, 3, 3, JOB_STATUS_EXHAUSTED),
        (JobFailureClass.TERMINAL, 1, 3, JOB_STATUS_EXHAUSTED),
        (JobFailureClass.TERMINAL, 3, 3, JOB_STATUS_EXHAUSTED),
    ],
)
def test_failure_status_uses_persisted_attempt_budget(
    db: Session,
    failure_class: JobFailureClass,
    attempts: int,
    max_attempts: int,
    expected_status: str,
) -> None:
    job_id = _request().job_id
    _seed(
        db,
        _make_job(
            job_id=job_id,
            attempts=attempts,
            max_attempts=max_attempts,
        ),
    )
    before = _row_state(db, job_id)
    retryable = failure_class is JobFailureClass.RETRYABLE
    assert expected_status == next_failure_status(
        attempts, max_attempts, retryable=retryable
    )

    result = _fail(db, failure_class=failure_class)

    assert result == expected_status
    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == expected_status
    _assert_preserved(before, after)


def test_failure_persists_validated_error_fields(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    code = "github_timeout"
    message = " GitHub request timed out "

    result = _fail(db, error_code=code, error_message=message)

    assert result == JOB_STATUS_FAILED
    after = _row_state(db, job_id)
    assert after is not None
    assert after["error_code"] == "github_timeout"
    assert after["last_error"] == "GitHub request timed out"


def test_failure_clears_all_lease_ownership_fields(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    before = _row_state(db, job_id)

    result = _fail(db)

    assert result == JOB_STATUS_FAILED
    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["lease_token"] is None
    assert after["lease_expires_at"] is None
    assert after["worker_heartbeat_at"] is None
    assert after["completed_at"] is None
    assert after["completed_at"] == before["completed_at"]


@pytest.mark.parametrize(
    "lease_expires_at",
    [NOW - timedelta(seconds=1), NOW],
)
def test_expired_or_boundary_lease_is_rejected(
    db: Session, lease_expires_at: datetime
) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_expires_at=lease_expires_at))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _fail(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["last_error"] is None
    assert after["error_code"] is None
    assert after["lease_expires_at"] == lease_expires_at


def test_wrong_job_id_is_rejected(db: Session) -> None:
    seeded_id = _request().job_id
    other_id = "10000000-0000-4000-8000-000000000099"
    _seed(db, _make_job(job_id=seeded_id))
    before = _row_state(db, seeded_id)

    with pytest.raises(LeaseLostError):
        _fail(db, job_id=other_id)

    after = _row_state(db, seeded_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    _assert_preserved(before, after)
    assert _row_state(db, other_id) is None


def test_wrong_job_type_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, job_type="analysis_run"))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _fail(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    _assert_preserved(before, after)


@pytest.mark.parametrize("stored_token", [OTHER_TOKEN, LEASE_TOKEN.upper()])
def test_wrong_or_differently_cased_token_is_rejected(
    db: Session, stored_token: str
) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_token=stored_token))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _fail(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == stored_token
    _assert_preserved(before, after)


def test_stale_owner_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    db.connection().execute(
        update(Job.__table__)
        .where(Job.__table__.c.id == job_id)
        .values(lease_token=NEWER_TOKEN, lease_expires_at=NEWER_EXPIRY)
    )

    with pytest.raises(LeaseLostError):
        _fail(db)

    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == NEWER_TOKEN
    assert after["lease_expires_at"] == NEWER_EXPIRY
    assert after["last_error"] is None


def test_non_running_job_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, status=JOB_STATUS_QUEUED))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _fail(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_QUEUED
    _assert_preserved(before, after)


def test_marker_job_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(
        db,
        _make_job(
            job_id=job_id,
            job_kind=JOB_KIND_MARKER,
            job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
            status=JOB_STATUS_COMPLETED,
        ),
    )
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _fail(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_COMPLETED
    assert after["lease_token"] == LEASE_TOKEN
    _assert_preserved(before, after)


def test_legacy_lock_fields_do_not_establish_ownership(db: Session) -> None:
    job_id = _request().job_id
    _seed(
        db,
        _make_job(
            job_id=job_id,
            lease_token=OTHER_TOKEN,
            lease_expires_at=NOW - timedelta(seconds=1),
        ),
    )
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _fail(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["locked_at"] == before["locked_at"]
    assert after["locked_by"] == before["locked_by"]
    assert after["status"] == JOB_STATUS_RUNNING


def test_service_revalidates_request_and_reuses_live_lease_predicate(
    db: Session,
) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    request = _request()

    with (
        patch.object(
            failure_service,
            "validate_failure_request",
            wraps=failure_service.validate_failure_request,
        ) as validator_spy,
        patch.object(
            failure_service,
            "build_live_lease_predicate",
            wraps=failure_service.build_live_lease_predicate,
        ) as predicate_spy,
    ):
        result = fail_executable_job(db, request)

    assert result == JOB_STATUS_FAILED
    validator_spy.assert_called_once_with(
        job_id=job_id,
        job_type="repo_snapshot_sync",
        lease_token=LEASE_TOKEN,
        now=NOW,
        failure_class=JobFailureClass.RETRYABLE,
        error_code=ERROR_CODE,
        error_message=ERROR_MESSAGE,
    )
    predicate_spy.assert_called_once_with(
        failure_service._TABLE,
        job_id=job_id,
        job_type="repo_snapshot_sync",
        lease_token=LEASE_TOKEN,
        now=NOW,
    )


def test_failure_executes_one_update_and_no_preliminary_select(
    engine, db: Session
) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    statements: list[str] = []

    def before_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        statements.append(str(statement))

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        result = _fail(db)
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)

    assert result == JOB_STATUS_FAILED
    update_indexes = [
        index
        for index, statement in enumerate(statements)
        if statement.lstrip().upper().startswith("UPDATE JOBS")
    ]
    select_indexes = [
        index
        for index, statement in enumerate(statements)
        if statement.lstrip().upper().startswith("SELECT")
    ]
    assert len(update_indexes) == 1
    assert len(select_indexes) == 1
    assert select_indexes[0] > update_indexes[0]
    assert not any(index < update_indexes[0] for index in select_indexes)


def _forged_request(**overrides: object) -> ValidatedFailureRequest:
    values: dict[str, object] = {
        "job_id": "10000000-0000-4000-8000-000000000001",
        "job_type": "repo_snapshot_sync",
        "lease_token": LEASE_TOKEN,
        "now": NOW,
        "failure_class": JobFailureClass.RETRYABLE,
        "error_code": ERROR_CODE,
        "error_message": ERROR_MESSAGE,
    }
    values.update(overrides)
    forged = object.__new__(ValidatedFailureRequest)
    for name, value in values.items():
        object.__setattr__(forged, name, value)
    return forged


@pytest.mark.parametrize(
    ("candidate", "match"),
    [
        (object(), "request must be a ValidatedFailureRequest"),
        (_forged_request(lease_token="not-a-uuid"), "canonical UUID"),
        (_forged_request(lease_token=NON_V4_TOKEN), "UUID4"),
        (
            _forged_request(now=NOW.replace(microsecond=1)),
            "second precision",
        ),
        (
            _forged_request(now=NOW.replace(tzinfo=UTC)),
            "naive UTC datetime",
        ),
        (
            _forged_request(failure_class="retryable"),
            "failure_class must be a JobFailureClass",
        ),
        (
            _forged_request(error_code="BAD_CODE"),
            "error_code contains invalid characters",
        ),
        (
            _forged_request(error_message=""),
            "error_message must be a non-empty string",
        ),
        (
            _forged_request(job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY),
            "registered executable job type",
        ),
    ],
)
def test_invalid_or_forged_request_is_rejected_before_database_access(
    db: Session, candidate: object, match: str
) -> None:
    with (
        patch.object(db, "connection") as connection,
        pytest.raises((TypeError, ValueError), match=match),
    ):
        fail_executable_job(db, candidate)  # type: ignore[arg-type]

    connection.assert_not_called()


def test_unexpected_multi_row_update_is_an_internal_error(db: Session) -> None:
    class FakeConnection:
        def execute(self, _statement):
            return SimpleNamespace(rowcount=2)

    fake = FakeConnection()
    with (
        patch.object(db, "connection", return_value=fake),
        pytest.raises(RuntimeError, match="more than one row"),
    ):
        _fail(db)


def test_service_does_not_control_transaction(engine, db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    calls: list[str] = []
    originals = {
        "commit": db.commit,
        "rollback": db.rollback,
        "flush": db.flush,
        "close": db.close,
    }
    for name in originals:
        setattr(
            db,
            name,
            (lambda name=name, *args, **kwargs: calls.append(name)),  # type: ignore[method-assign]
        )

    connection_events: list[str] = []

    def on_commit(_connection) -> None:
        connection_events.append("commit")

    def on_rollback(_connection) -> None:
        connection_events.append("rollback")

    event.listen(engine, "commit", on_commit)
    event.listen(engine, "rollback", on_rollback)
    try:
        result = _fail(db)
    finally:
        event.remove(engine, "commit", on_commit)
        event.remove(engine, "rollback", on_rollback)
        for name, original in originals.items():
            setattr(db, name, original)  # type: ignore[method-assign]

    assert result == JOB_STATUS_FAILED
    assert calls == []
    assert connection_events == []


def test_service_does_not_flush_unrelated_orm_state(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))

    pending = _make_job(
        job_id="b0000000-0000-4000-8000-000000000001",
        available_at=datetime(2099, 1, 1, 0, 0, 0),
        idempotency_key="failure-pending-1",
    )
    db.autoflush = True
    db.add(pending)
    try:
        result = _fail(db)

        assert result == JOB_STATUS_FAILED
        assert inspect(pending).pending is True
        with db.no_autoflush:
            count = (
                db.connection()
                .execute(
                    select(func.count())
                    .select_from(Job.__table__)
                    .where(Job.__table__.c.id == pending.id)
                )
                .scalar_one()
            )
        assert count == 0
    finally:
        db.autoflush = False
        db.rollback()


def test_caller_rollback_reverses_failure(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    before = _row_state(db, job_id)

    assert _fail(db) == JOB_STATUS_FAILED
    in_transaction = _row_state(db, job_id)
    assert in_transaction is not None
    assert in_transaction["status"] == JOB_STATUS_FAILED
    assert in_transaction["last_error"] == ERROR_MESSAGE
    assert in_transaction["lease_token"] is None

    db.rollback()

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["last_error"] is None
    assert after["error_code"] is None
    assert after["lease_token"] == LEASE_TOKEN
    assert after["lease_expires_at"] == LEASE_EXPIRY
    assert after["worker_heartbeat_at"] == NOW


def test_service_source_has_no_clock_token_or_transaction_operations() -> None:
    source = Path(failure_service.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported == {"__future__", "sqlalchemy", "app"}

    forbidden_calls = {
        "close",
        "commit",
        "flush",
        "rollback",
        "utcnow",
        "uuid4",
        "uuid5",
    }
    called: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            called.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            called.add(node.func.attr)
    assert not called & forbidden_calls


def test_conditional_update_uses_sql_case_and_only_agreed_fields() -> None:
    for failure_class, expected_fragment in (
        (JobFailureClass.RETRYABLE, "jobs.attempts < jobs.max_attempts"),
        (
            JobFailureClass.TERMINAL,
            "case when false then 'failed' else 'exhausted' end",
        ),
    ):
        statement = failure_service._failure_statement(
            _request(failure_class=failure_class)
        )
        sql = str(statement.compile(compile_kwargs={"literal_binds": True})).lower()
        set_clause, where_clause = sql.split(" where ", 1)

        assert set_clause.startswith("update jobs set ")
        assignments = {
            assignment.split("=", 1)[0].strip()
            for assignment in set_clause.removeprefix("update jobs set ").split(", ")
        }
        assert assignments == {
            "status",
            "last_error",
            "error_code",
            "lease_token",
            "lease_expires_at",
            "worker_heartbeat_at",
            "completed_at",
            "updated_at",
        }
        assert "case when" in set_clause
        assert expected_fragment in set_clause
        assert f"last_error='{ERROR_MESSAGE.lower()}'" in set_clause
        assert f"error_code='{ERROR_CODE}'" in set_clause
        assert "lease_token=null" in set_clause
        assert "lease_expires_at=null" in set_clause
        assert "worker_heartbeat_at=null" in set_clause
        assert "completed_at=null" in set_clause
        assert "updated_at=now()" in set_clause
        assert "queued" not in set_clause

        for condition in (
            "jobs.id =",
            "jobs.job_kind = 'executable'",
            "jobs.job_type = 'repo_snapshot_sync'",
            "jobs.status = 'running'",
            "jobs.lease_token =",
            f"jobs.lease_expires_at > '{NOW}'",
        ):
            assert condition in where_clause
        assert "for update" not in sql
        assert "skip locked" not in sql
