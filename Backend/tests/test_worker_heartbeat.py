"""Focused tests for database-backed executable lease heartbeats.

These tests use in-memory SQLite only. They never contact MySQL or the
application database.
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta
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
    JOB_STATUS_RUNNING,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
)
from app.models.job import Job
from app.worker import heartbeat_service
from app.worker.errors import LeaseLostError
from app.worker.heartbeat_service import heartbeat_executable_job
from app.worker.lease import ValidatedHeartbeatRequest, validate_heartbeat_request

NOW = datetime(2026, 1, 1, 12, 0, 0)
LEASE_SECONDS = 300
NEW_EXPIRY = NOW + timedelta(seconds=LEASE_SECONDS)
REPO_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
LEASE_TOKEN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_TOKEN = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
NEWER_TOKEN = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
UNCHANGED_FIELDS = (
    "job_kind",
    "job_type",
    "payload",
    "status",
    "attempts",
    "max_attempts",
    "available_at",
    "locked_at",
    "locked_by",
    "lease_token",
    "started_at",
    "completed_at",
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
    available_at: datetime = NOW,
    lease_token: str | None = LEASE_TOKEN,
    lease_expires_at: datetime | None = NEW_EXPIRY,
    started_at: datetime | None = NOW,
    worker_heartbeat_at: datetime | None = None,
    locked_at: datetime | None = None,
    locked_by: str | None = None,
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
        idempotency_key=idempotency_key or f"heartbeat-{job_id}",
    )


def _seed(db: Session, job: Job) -> None:
    db.add(job)
    db.commit()


def _request(**overrides: object) -> ValidatedHeartbeatRequest:
    values: dict[str, object] = {
        "job_id": "10000000-0000-4000-8000-000000000001",
        "job_type": "repo_snapshot_sync",
        "lease_token": LEASE_TOKEN,
        "now": NOW,
        "lease_seconds": LEASE_SECONDS,
    }
    values.update(overrides)
    return validate_heartbeat_request(**values)


def _heartbeat(db: Session, **overrides: object) -> datetime:
    return heartbeat_executable_job(db, _request(**overrides))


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


def _assert_unchanged(before: dict[str, object], after: dict[str, object]) -> None:
    for field in UNCHANGED_FIELDS:
        assert after[field] == before[field], field


def test_valid_live_lease_is_renewed(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    before = _row_state(db, job_id)
    assert before is not None

    result = _heartbeat(db)

    assert result == NEW_EXPIRY
    after = _row_state(db, job_id)
    assert after is not None
    assert after["lease_expires_at"] == NEW_EXPIRY
    assert after["worker_heartbeat_at"] == NOW
    _assert_unchanged(before, after)


def test_new_expiry_is_exactly_now_plus_lease_seconds(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_expires_at=NOW + timedelta(seconds=60)))

    result = _heartbeat(db, lease_seconds=90)

    assert result == datetime(2026, 1, 1, 12, 1, 30)
    after = _row_state(db, job_id)
    assert after is not None
    assert after["lease_expires_at"] == result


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
        _heartbeat(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["lease_expires_at"] == lease_expires_at
    assert after["worker_heartbeat_at"] is None


def test_wrong_lease_token_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_token=OTHER_TOKEN))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _heartbeat(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["lease_token"] == OTHER_TOKEN
    _assert_unchanged(before, after)


def test_differently_cased_lease_token_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_token=LEASE_TOKEN.upper()))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _heartbeat(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["lease_token"] == LEASE_TOKEN.upper()
    assert after["lease_expires_at"] == NEW_EXPIRY
    assert after["worker_heartbeat_at"] is None


def test_wrong_job_type_is_rejected(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, job_type="analysis_run"))
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _heartbeat(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    _assert_unchanged(before, after)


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
        _heartbeat(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    _assert_unchanged(before, after)


def test_stale_worker_cannot_overwrite_a_newer_lease(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id, lease_token=LEASE_TOKEN))
    newer_expiry = NOW + timedelta(seconds=600)
    db.connection().execute(
        update(Job.__table__)
        .where(Job.__table__.c.id == job_id)
        .values(lease_token=NEWER_TOKEN, lease_expires_at=newer_expiry)
    )

    with pytest.raises(LeaseLostError):
        _heartbeat(db)

    after = _row_state(db, job_id)
    assert after is not None
    assert after["lease_token"] == NEWER_TOKEN
    assert after["lease_expires_at"] == newer_expiry
    assert after["worker_heartbeat_at"] is None


def test_legacy_lock_fields_do_not_establish_ownership(db: Session) -> None:
    job_id = _request().job_id
    _seed(
        db,
        _make_job(
            job_id=job_id,
            lease_token=OTHER_TOKEN,
            lease_expires_at=NOW - timedelta(seconds=1),
            locked_at=NEW_EXPIRY,
            locked_by="legacy-worker",
        ),
    )
    before = _row_state(db, job_id)

    with pytest.raises(LeaseLostError):
        _heartbeat(db)

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    _assert_unchanged(before, after)


def test_service_revalidates_request_and_reuses_live_lease_predicate(
    db: Session,
) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    request = _request()

    with (
        patch.object(
            heartbeat_service,
            "validate_heartbeat_request",
            wraps=heartbeat_service.validate_heartbeat_request,
        ) as validator_spy,
        patch.object(
            heartbeat_service,
            "build_live_lease_predicate",
            wraps=heartbeat_service.build_live_lease_predicate,
        ) as predicate_spy,
    ):
        result = heartbeat_executable_job(db, request)

    assert result == NEW_EXPIRY
    validator_spy.assert_called_once_with(
        job_id=job_id,
        job_type="repo_snapshot_sync",
        lease_token=LEASE_TOKEN,
        now=NOW,
        lease_seconds=LEASE_SECONDS,
    )
    predicate_spy.assert_called_once_with(
        heartbeat_service._TABLE,
        job_id=job_id,
        job_type="repo_snapshot_sync",
        lease_token=LEASE_TOKEN,
        now=NOW,
    )


def _forged_request(**overrides: object) -> ValidatedHeartbeatRequest:
    values: dict[str, object] = {
        "job_id": "10000000-0000-4000-8000-000000000001",
        "job_type": "repo_snapshot_sync",
        "lease_token": LEASE_TOKEN,
        "now": NOW,
        "lease_seconds": LEASE_SECONDS,
    }
    values.update(overrides)
    forged = object.__new__(ValidatedHeartbeatRequest)
    for name, value in values.items():
        object.__setattr__(forged, name, value)
    return forged


@pytest.mark.parametrize(
    ("candidate", "match"),
    [
        (object(), "request must be a ValidatedHeartbeatRequest"),
        (_forged_request(lease_seconds=True), "lease_seconds must be an integer"),
        (_forged_request(lease_token="not-a-uuid"), "canonical UUID"),
        (_forged_request(now=NOW.replace(microsecond=1)), "second precision"),
        (
            _forged_request(job_type="github_webhook_delivery"),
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
        heartbeat_executable_job(db, candidate)  # type: ignore[arg-type]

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
        _heartbeat(db)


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
        result = _heartbeat(db)
    finally:
        event.remove(engine, "commit", on_commit)
        event.remove(engine, "rollback", on_rollback)
        for name, original in originals.items():
            setattr(db, name, original)  # type: ignore[method-assign]

    assert result == NEW_EXPIRY
    assert calls == []
    assert connection_events == []


def test_service_does_not_flush_unrelated_orm_state(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))

    pending = _make_job(
        job_id="b0000000-0000-4000-8000-000000000001",
        available_at=datetime(2099, 1, 1, 0, 0, 0),
        idempotency_key="heartbeat-pending-1",
    )
    db.autoflush = True
    db.add(pending)
    try:
        result = _heartbeat(db)

        assert result == NEW_EXPIRY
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


def test_caller_rollback_reverses_the_heartbeat(db: Session) -> None:
    job_id = _request().job_id
    _seed(db, _make_job(job_id=job_id))
    before = _row_state(db, job_id)

    assert _heartbeat(db) == NEW_EXPIRY
    in_transaction = _row_state(db, job_id)
    assert in_transaction is not None
    assert in_transaction["lease_expires_at"] == NEW_EXPIRY
    assert in_transaction["worker_heartbeat_at"] == NOW

    db.rollback()

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["lease_expires_at"] == before["lease_expires_at"]
    assert after["worker_heartbeat_at"] is None


def test_service_source_has_no_clock_token_or_transaction_operations() -> None:
    source = Path(heartbeat_service.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported == {"__future__", "datetime", "sqlalchemy", "app"}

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


def test_conditional_update_uses_supplied_values_and_shared_predicate() -> None:
    statement = heartbeat_service._heartbeat_statement(
        _request(), new_expiry=NEW_EXPIRY
    )
    sql = str(statement.compile(compile_kwargs={"literal_binds": True})).lower()
    set_clause, where_clause = sql.split(" where ", 1)

    assert set_clause.startswith("update jobs set")
    assert f"lease_expires_at='{NEW_EXPIRY}'" in set_clause
    assert f"worker_heartbeat_at='{NOW}'" in set_clause
    for forbidden in (
        "status=",
        "attempts=",
        "lease_token=",
        "started_at=",
        "locked_at=",
        "locked_by=",
    ):
        assert forbidden not in set_clause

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
