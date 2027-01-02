"""Focused tests for expired executable-job lease recovery.

These tests use in-memory SQLite only. They never contact MySQL or the
application database.
"""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import (
    create_engine,
    event,
    func,
    insert,
    inspect,
    select,
    update,
)
from sqlalchemy.dialects import mysql as mysql_dialect
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    MAX_ATTEMPTS,
    MIN_ATTEMPTS,
)
from app.models.job import MYSQL_BINARY_COLLATION, Job
from app.worker import recovery_service
from app.worker.errors import LeaseLostError
from app.worker.recovery_service import (
    ValidatedRecoveryRequest,
    recover_expired_executable_job,
    validate_recovery_request,
)

NOW = datetime(2026, 1, 1, 12, 0, 0)
LEASE_EXPIRY = NOW
NEW_EXPIRY = NOW + timedelta(seconds=300)
NEWER_TOKEN = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
NEWER_EXPIRY = NOW + timedelta(seconds=600)
OLD_UPDATED_AT = datetime(2000, 1, 1, 0, 0, 0)
REPO_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
LEASE_TOKEN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_TOKEN = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
NON_V4_TOKEN = "cccccccc-cccc-1ccc-8ccc-cccccccccccc"
LAST_ERROR = "previous worker error"
ERROR_CODE = "previous_error"
CORRELATION_ID = "corr-recovery-1"
PRESERVED_FIELDS = (
    "job_kind",
    "job_type",
    "payload",
    "attempts",
    "max_attempts",
    "available_at",
    "started_at",
    "locked_at",
    "locked_by",
    "last_error",
    "error_code",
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
    available_at: datetime = NOW - timedelta(minutes=5),
    lease_token: str | None = LEASE_TOKEN,
    lease_expires_at: datetime | None = LEASE_EXPIRY,
    started_at: datetime | None = NOW - timedelta(minutes=1),
    worker_heartbeat_at: datetime | None = NOW - timedelta(seconds=30),
    locked_at: datetime | None = NOW - timedelta(hours=1),
    locked_by: str | None = "legacy-worker",
    completed_at: datetime | None = OLD_UPDATED_AT,
    last_error: str | None = LAST_ERROR,
    error_code: str | None = ERROR_CODE,
    correlation_id: str | None = CORRELATION_ID,
    updated_at: datetime | None = None,
    idempotency_key: str | None = None,
) -> Job:
    values: dict[str, object] = {
        "id": job_id,
        "job_kind": job_kind,
        "job_type": job_type,
        "payload": ({} if job_kind == JOB_KIND_MARKER else _payload_for(job_type)),
        "status": status,
        "attempts": attempts,
        "max_attempts": max_attempts,
        "available_at": available_at,
        "lease_token": lease_token,
        "lease_expires_at": lease_expires_at,
        "started_at": started_at,
        "worker_heartbeat_at": worker_heartbeat_at,
        "locked_at": locked_at,
        "locked_by": locked_by,
        "completed_at": completed_at,
        "last_error": last_error,
        "error_code": error_code,
        "correlation_id": correlation_id,
        "idempotency_key": idempotency_key or f"recovery-{job_id}",
    }
    if updated_at is not None:
        values["updated_at"] = updated_at
    return Job(**values)


def _seed(db: Session, job: Job) -> None:
    db.add(job)
    db.commit()


def _request(**overrides: object) -> ValidatedRecoveryRequest:
    values: dict[str, object] = {
        "job_id": "10000000-0000-4000-8000-000000000001",
        "job_type": "repo_snapshot_sync",
        "lease_token": LEASE_TOKEN,
        "now": NOW,
    }
    values.update(overrides)
    return validate_recovery_request(**values)


def _recover(db: Session, **overrides: object) -> str:
    return recover_expired_executable_job(db, _request(**overrides))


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


def test_request_dto_is_frozen_and_slotted() -> None:
    request = _request()

    with pytest.raises(FrozenInstanceError):
        request.now = NOW  # type: ignore[misc]
    assert not hasattr(request, "__dict__")


def test_request_reuses_existing_lease_validators() -> None:
    with (
        patch.object(
            recovery_service,
            "_validate_lease_identity",
            wraps=recovery_service._validate_lease_identity,
        ) as identity_spy,
        patch.object(
            recovery_service,
            "_validate_second_precision_utc_datetime",
            wraps=recovery_service._validate_second_precision_utc_datetime,
        ) as now_spy,
    ):
        _request()

    identity_spy.assert_called_once_with(
        "10000000-0000-4000-8000-000000000001",
        "repo_snapshot_sync",
        LEASE_TOKEN,
    )
    now_spy.assert_called_once_with(NOW, name="now")


@pytest.mark.parametrize(
    ("attempts", "max_attempts", "expected_status"),
    [
        (1, 3, JOB_STATUS_QUEUED),
        (2, 3, JOB_STATUS_QUEUED),
        (3, 3, JOB_STATUS_EXHAUSTED),
        (0, 1, JOB_STATUS_QUEUED),
        (1, 1, JOB_STATUS_EXHAUSTED),
    ],
)
def test_recovery_status_uses_persisted_attempt_budget(
    db: Session,
    attempts: int,
    max_attempts: int,
    expected_status: str,
) -> None:
    job_id = _request().job_id
    _seed(
        db,
        _make_job(job_id=job_id, attempts=attempts, max_attempts=max_attempts),
    )
    before = _row_state(db, job_id)

    result = _recover(db)

    assert result == expected_status
    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == expected_status
    _assert_preserved(before, after)


def test_invalid_attempt_budget_recovers_to_exhausted(db: Session) -> None:
    job_id = _request().job_id
    table = Job.__table__
    connection = db.connection()
    connection.exec_driver_sql("PRAGMA ignore_check_constraints=ON")
    try:
        connection.execute(
            insert(table).values(
                id=job_id,
                job_kind=JOB_KIND_EXECUTABLE,
                job_type="repo_snapshot_sync",
                payload={"repository_id": REPO_ID},
                status=JOB_STATUS_RUNNING,
                attempts=4,
                max_attempts=3,
                available_at=NOW - timedelta(minutes=5),
                lease_token=LEASE_TOKEN,
                lease_expires_at=LEASE_EXPIRY,
                started_at=NOW - timedelta(minutes=1),
                worker_heartbeat_at=NOW - timedelta(seconds=30),
                idempotency_key=f"recovery-invalid-{job_id}",
                updated_at=OLD_UPDATED_AT,
            )
        )
    finally:
        connection.exec_driver_sql("PRAGMA ignore_check_constraints=OFF")

    result = _recover(db)

    assert result == JOB_STATUS_EXHAUSTED
    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == JOB_STATUS_EXHAUSTED
    assert after["attempts"] == 4
    assert after["max_attempts"] == 3


@pytest.mark.parametrize(
    "lease_expires_at",
    [NOW, NOW - timedelta(seconds=1)],
)
def test_expired_lease_at_or_before_now_is_recovered(
    db: Session, lease_expires_at: datetime
) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_expires_at=lease_expires_at))

    assert _recover(db) == JOB_STATUS_QUEUED
    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == JOB_STATUS_QUEUED
    assert after["lease_token"] is None


def test_future_lease_expiry_is_not_recovered(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_expires_at=NOW + timedelta(seconds=1)))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _recover(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == LEASE_TOKEN
    _assert_preserved(before, after)


def test_recovery_clears_lease_fields_and_completed_at(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    before = _row_state(db, job_id)
    assert before is not None
    assert before["lease_token"] == LEASE_TOKEN
    assert before["lease_expires_at"] == LEASE_EXPIRY
    assert before["worker_heartbeat_at"] is not None
    assert before["completed_at"] == OLD_UPDATED_AT

    assert _recover(db) == JOB_STATUS_QUEUED

    after = _row_state(db, job_id)
    assert after is not None
    assert after["lease_token"] is None
    assert after["lease_expires_at"] is None
    assert after["worker_heartbeat_at"] is None
    assert after["completed_at"] is None


def test_recovery_preserves_all_unspecified_fields(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    before = _row_state(db, job_id)

    assert _recover(db) == JOB_STATUS_QUEUED

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    _assert_preserved(before, after)


def test_recovery_updates_updated_at_via_model_onupdate(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, updated_at=OLD_UPDATED_AT))
    before = _row_state(db, job_id)
    assert before is not None
    assert before["updated_at"] == OLD_UPDATED_AT

    assert _recover(db) == JOB_STATUS_QUEUED

    after = _row_state(db, job_id)
    assert after is not None
    assert after["updated_at"] > OLD_UPDATED_AT


def test_wrong_job_id_is_rejected(db: Session) -> None:
    seeded_id = _request().job_id
    other_id = "10000000-0000-4000-8000-000000000099"
    _seed(db, _make_job(job_id=seeded_id))
    before = _row_state(db, seeded_id)

    with pytest.raises(LeaseLostError):
        _recover(db, job_id=other_id)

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
        _recover(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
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
        _recover(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_COMPLETED
    assert after["lease_token"] == LEASE_TOKEN
    _assert_preserved(before, after)


def test_non_running_job_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, status=JOB_STATUS_QUEUED))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _recover(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_QUEUED
    _assert_preserved(before, after)


@pytest.mark.parametrize("stored_token", [OTHER_TOKEN, LEASE_TOKEN.upper()])
def test_wrong_or_differently_cased_token_is_rejected(
    db: Session, stored_token: str
) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_token=stored_token))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _recover(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == stored_token
    _assert_preserved(before, after)


@pytest.mark.parametrize(
    ("lease_token", "lease_expires_at"),
    [
        (None, LEASE_EXPIRY),
        (LEASE_TOKEN, None),
        (None, None),
    ],
)
def test_null_lease_fields_are_not_recoverable(
    db: Session, lease_token: str | None, lease_expires_at: datetime | None
) -> None:
    job_id = _request().job_id
    _seed(
        db,
        _make_job(
            job_id=job_id,
            lease_token=lease_token,
            lease_expires_at=lease_expires_at,
        ),
    )
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _recover(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == lease_token
    assert after["lease_expires_at"] == lease_expires_at


def test_stale_owner_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    db.connection().execute(
        update(Job.__table__)
        .where(Job.__table__.c.id == job_id)
        .values(lease_token=NEWER_TOKEN, lease_expires_at=NEWER_EXPIRY)
    )

    with pytest.raises(LeaseLostError):
        _recover(db)

    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == NEWER_TOKEN
    assert after["lease_expires_at"] == NEWER_EXPIRY


def test_ownership_changed_before_update_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    real_connection = db.connection()
    changed = False

    class RacingConnection:
        def execute(self, statement, *args, **kwargs):
            nonlocal changed
            if not changed and str(statement).lstrip().upper().startswith(
                "UPDATE JOBS"
            ):
                changed = True
                real_connection.execute(
                    update(Job.__table__)
                    .where(Job.__table__.c.id == job_id)
                    .values(lease_token=NEWER_TOKEN, lease_expires_at=NEWER_EXPIRY)
                )
            return real_connection.execute(statement, *args, **kwargs)

    with (
        patch.object(db, "connection", return_value=RacingConnection()),
        pytest.raises(LeaseLostError),
    ):
        _recover(db)

    assert changed is True
    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == NEWER_TOKEN
    assert after["lease_expires_at"] == NEWER_EXPIRY
    assert after["completed_at"] == OLD_UPDATED_AT


def test_service_revalidates_request_before_database_access(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    request = _request()

    with patch.object(
        recovery_service,
        "validate_recovery_request",
        wraps=recovery_service.validate_recovery_request,
    ) as validator_spy:
        result = recover_expired_executable_job(db, request)

    assert result == JOB_STATUS_QUEUED
    validator_spy.assert_called_once_with(
        job_id=job_id,
        job_type="repo_snapshot_sync",
        lease_token=LEASE_TOKEN,
        now=NOW,
    )


def test_recovery_executes_one_update_and_no_preliminary_select(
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
        result = _recover(db)
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)

    assert result == JOB_STATUS_QUEUED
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


def _forged_request(**overrides: object) -> ValidatedRecoveryRequest:
    values: dict[str, object] = {
        "job_id": "10000000-0000-4000-8000-000000000001",
        "job_type": "repo_snapshot_sync",
        "lease_token": LEASE_TOKEN,
        "now": NOW,
    }
    values.update(overrides)
    forged = object.__new__(ValidatedRecoveryRequest)
    for name, value in values.items():
        object.__setattr__(forged, name, value)
    return forged


@pytest.mark.parametrize(
    ("candidate", "match"),
    [
        (object(), "request must be a ValidatedRecoveryRequest"),
        (_forged_request(job_id=""), "job_id must be a non-empty string"),
        (
            _forged_request(job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY),
            "registered executable job type",
        ),
        (_forged_request(lease_token="not-a-uuid"), "canonical UUID"),
        (_forged_request(lease_token=NON_V4_TOKEN), "UUID4"),
        (_forged_request(now=NOW.replace(microsecond=1)), "second precision"),
        (_forged_request(now=NOW.replace(tzinfo=UTC)), "naive UTC datetime"),
    ],
)
def test_invalid_or_forged_request_is_rejected_before_database_access(
    db: Session, candidate: object, match: str
) -> None:
    with (
        patch.object(db, "connection") as connection,
        pytest.raises((TypeError, ValueError), match=match),
    ):
        recover_expired_executable_job(db, candidate)  # type: ignore[arg-type]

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
        _recover(db)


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
        result = _recover(db)
    finally:
        event.remove(engine, "commit", on_commit)
        event.remove(engine, "rollback", on_rollback)
        for name, original in originals.items():
            setattr(db, name, original)  # type: ignore[method-assign]

    assert result == JOB_STATUS_QUEUED
    assert calls == []
    assert connection_events == []


def test_service_does_not_flush_unrelated_orm_state(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))

    pending = _make_job(
        job_id="b0000000-0000-4000-8000-000000000001",
        available_at=datetime(2099, 1, 1, 0, 0, 0),
        idempotency_key="recovery-pending-1",
    )
    db.autoflush = True
    db.add(pending)
    try:
        result = _recover(db)

        assert result == JOB_STATUS_QUEUED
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


def test_caller_rollback_reverses_recovery(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    before = _row_state(db, job_id)

    assert _recover(db) == JOB_STATUS_QUEUED
    in_transaction = _row_state(db, job_id)
    assert in_transaction is not None
    assert in_transaction["status"] == JOB_STATUS_QUEUED
    assert in_transaction["lease_token"] is None

    db.rollback()

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == LEASE_TOKEN
    assert after["lease_expires_at"] == LEASE_EXPIRY
    assert after["worker_heartbeat_at"] == NOW - timedelta(seconds=30)
    assert after["completed_at"] == OLD_UPDATED_AT


def test_service_source_has_no_clock_token_or_transaction_operations() -> None:
    source = Path(recovery_service.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported == {"__future__", "dataclasses", "datetime", "sqlalchemy", "app"}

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


def test_conditional_update_uses_only_agreed_fields_and_expired_predicate() -> None:
    statement = recovery_service._recovery_statement(_request())
    sql = str(statement.compile(compile_kwargs={"literal_binds": True})).lower()
    set_clause, where_clause = sql.split(" where ", 1)

    assert set_clause.startswith("update jobs set ")
    assignments = {
        assignment.split("=", 1)[0].strip()
        for assignment in set_clause.removeprefix("update jobs set ").split(", ")
    }
    assert assignments == {
        "status",
        "lease_token",
        "lease_expires_at",
        "worker_heartbeat_at",
        "completed_at",
        "updated_at",
    }
    assert "case when" in set_clause
    assert "then 'queued' else 'exhausted' end" in set_clause
    assert f"attempts >= {MIN_ATTEMPTS}" in set_clause
    assert f"max_attempts <= {MAX_ATTEMPTS}" in set_clause
    assert "attempts < jobs.max_attempts" in set_clause
    assert "lease_token=null" in set_clause
    assert "lease_expires_at=null" in set_clause
    assert "worker_heartbeat_at=null" in set_clause
    assert "completed_at=null" in set_clause
    assert "updated_at=now()" in set_clause
    for forbidden in (
        "attempts=null",
        "max_attempts=",
        "available_at=",
        "started_at=",
        "locked_at=",
        "locked_by=",
        "payload=",
        "last_error=",
        "error_code=",
        "correlation_id=",
        "idempotency_key=",
        "created_at=",
    ):
        assert forbidden not in set_clause

    for condition in (
        "jobs.id =",
        "jobs.job_kind = 'executable'",
        "jobs.job_type in ('analysis_run', 'repo_snapshot_sync')",
        "jobs.job_type = 'repo_snapshot_sync'",
        "jobs.status = 'running'",
        "jobs.lease_token is not null",
        "jobs.lease_token =",
        "jobs.lease_expires_at is not null",
        f"jobs.lease_expires_at <= '{NOW}'",
    ):
        assert condition in where_clause
    assert "jobs.lease_expires_at >" not in where_clause
    assert "for update" not in sql
    assert "skip locked" not in sql


def test_mysql_compilation_uses_binary_collation_for_lease_token() -> None:
    statement = recovery_service._recovery_statement(_request())
    sql = str(
        statement.compile(
            dialect=mysql_dialect.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()

    assert MYSQL_BINARY_COLLATION in sql
    assert f"jobs.lease_token collate {MYSQL_BINARY_COLLATION} =" in sql


# --- Read-only expired lease candidate discovery ---


def test_discover_expired_executable_leases_filters_and_orders(db: Session) -> None:
    from app.worker.recovery_service import (
        ExpiredLeaseCandidate,
        discover_expired_executable_leases,
    )

    later_id = "10000000-0000-4000-8000-000000000002"
    earlier_id = "10000000-0000-4000-8000-000000000003"
    boundary_id = "10000000-0000-4000-8000-000000000004"
    live_id = "10000000-0000-4000-8000-000000000005"
    null_token_id = "10000000-0000-4000-8000-000000000006"
    null_expiry_id = "10000000-0000-4000-8000-000000000007"
    marker_id = "10000000-0000-4000-8000-000000000008"
    queued_id = "10000000-0000-4000-8000-000000000009"

    _seed(db, _make_job(job_id=later_id, lease_expires_at=NOW - timedelta(seconds=1)))
    _seed(db, _make_job(job_id=earlier_id, lease_expires_at=NOW - timedelta(minutes=5)))
    _seed(db, _make_job(job_id=boundary_id, lease_expires_at=NOW))
    _seed(db, _make_job(job_id=live_id, lease_expires_at=NOW + timedelta(seconds=1)))
    _seed(
        db,
        _make_job(
            job_id=null_token_id,
            lease_token=None,
            lease_expires_at=NOW - timedelta(minutes=10),
        ),
    )
    _seed(db, _make_job(job_id=null_expiry_id, lease_expires_at=None))
    _seed(
        db,
        _make_job(
            job_id=marker_id,
            job_kind=JOB_KIND_MARKER,
            job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
            status=JOB_STATUS_COMPLETED,
            lease_expires_at=NOW - timedelta(minutes=10),
        ),
    )
    _seed(
        db,
        _make_job(
            job_id=queued_id,
            status=JOB_STATUS_QUEUED,
            lease_expires_at=NOW - timedelta(minutes=10),
        ),
    )

    candidates = discover_expired_executable_leases(db, now=NOW)

    assert candidates == [
        ExpiredLeaseCandidate(
            job_id=earlier_id,
            job_type="repo_snapshot_sync",
            lease_token=LEASE_TOKEN,
        ),
        ExpiredLeaseCandidate(
            job_id=later_id,
            job_type="repo_snapshot_sync",
            lease_token=LEASE_TOKEN,
        ),
        ExpiredLeaseCandidate(
            job_id=boundary_id,
            job_type="repo_snapshot_sync",
            lease_token=LEASE_TOKEN,
        ),
    ]


def test_discover_expired_executable_leases_is_read_only_and_respects_caller_tx(
    db: Session, engine
) -> None:
    from app.worker.recovery_service import discover_expired_executable_leases

    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    before = _row_state(db, job_id)

    pending_id = "10000000-0000-4000-8000-000000000099"
    db.add(_make_job(job_id=pending_id, lease_expires_at=NOW + timedelta(hours=1)))
    assert pending_id in {obj.id for obj in db.new}

    executed: list[str] = []

    def _before_cursor_execute(_conn, _cursor, statement, *_args, **_kwargs):
        executed.append(statement.lstrip().split(None, 1)[0].upper())

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        with (
            patch.object(db, "commit", side_effect=AssertionError("commit called")),
            patch.object(db, "rollback", side_effect=AssertionError("rollback called")),
            patch.object(db, "flush", side_effect=AssertionError("flush called")),
            patch.object(db, "close", side_effect=AssertionError("close called")),
        ):
            candidates = discover_expired_executable_leases(db, now=NOW)
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    assert [c.job_id for c in candidates] == [job_id]
    assert executed == ["SELECT"]
    assert pending_id in {obj.id for obj in db.new}
    assert _row_state(db, job_id) == before
    db.rollback()
    assert _row_state(db, job_id) == before


def test_discover_expired_executable_leases_validates_now(db: Session) -> None:
    from app.worker.recovery_service import discover_expired_executable_leases

    with pytest.raises(ValueError, match="second precision"):
        discover_expired_executable_leases(db, now=NOW + timedelta(microseconds=1))
    with pytest.raises(ValueError, match="naive UTC datetime"):
        discover_expired_executable_leases(db, now=NOW.replace(tzinfo=UTC))
    with pytest.raises(ValueError):
        discover_expired_executable_leases(db, now="2026-01-01 12:00:00")  # type: ignore[arg-type]

    assert discover_expired_executable_leases(db, now=NOW) == []


def test_discover_expired_executable_leases_skips_blank_token() -> None:
    from app.worker.recovery_service import discover_expired_executable_leases

    class _Result:
        @staticmethod
        def all():
            return [SimpleNamespace(lease_token="")]

    class _NoAutoflush:
        def __enter__(self):
            return None

        def __exit__(self, *_args):
            return False

    class _FakeSession:
        no_autoflush = _NoAutoflush()

        def execute(self, _statement):
            return _Result()

    assert discover_expired_executable_leases(_FakeSession(), now=NOW) == []  # type: ignore[arg-type]
