"""Focused tests for claim validation and the atomic CAS claim primitive.

The validation tests remain database-free. The CAS tests use in-memory SQLite
only; they never contact MySQL or the application database.
"""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import (
    create_engine,
    event,
    func,
    insert,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.job_lifecycle import (
    EXECUTABLE_JOB_TYPES,
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
)
from app.models.job import Job
from app.worker import claim as claim_module
from app.worker import claim_service
from app.worker.claim import ValidatedClaimRequest, validate_claim_request
from app.worker.claim_service import claim_executable_jobs
from app.worker.contracts import ClaimedJob
from app.worker.discovery import (
    DEFAULT_DISCOVERY_LIMIT,
    MAX_DISCOVERY_LIMIT,
    DiscoveredJob,
    discover_executable_jobs,
)

NOW = datetime(2026, 1, 1, 12, 0, 0)
FUTURE = datetime(2026, 1, 1, 12, 0, 1)
WORKER_ID = "worker-01.alpha"
LEASE_SECONDS = 300
LEASE_EXPIRY = NOW + timedelta(seconds=LEASE_SECONDS)
REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "55555555-5555-4555-8555-555555555555"
COMMIT_SHA = "a" * 40
WINNER_TOKEN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SQL_TOKEN = "33333333-3333-4333-8333-333333333333"
IMMUTABLE_CLAIM_FIELDS = (
    "job_kind",
    "job_type",
    "payload",
    "available_at",
    "locked_at",
    "locked_by",
    "worker_heartbeat_at",
    "completed_at",
    "last_error",
    "error_code",
    "idempotency_key",
    "correlation_id",
    "created_at",
)


def _request(**overrides: object) -> ValidatedClaimRequest:
    values: dict[str, object] = {
        "now": NOW,
        "worker_id": WORKER_ID,
        "lease_seconds": LEASE_SECONDS,
        "limit": DEFAULT_DISCOVERY_LIMIT,
        "job_type": None,
    }
    values.update(overrides)
    return validate_claim_request(**values)


def _claim(db: Session, **overrides: object) -> list[ClaimedJob]:
    return claim_executable_jobs(db, _request(**overrides))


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
        return {
            "repository_id": REPO_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA,
        }
    return {"repository_id": REPO_ID, "user_id": USER_ID}


def _make_job(
    *,
    job_id: str,
    job_type: str = "repo_snapshot_sync",
    status: str = JOB_STATUS_QUEUED,
    available_at: datetime = NOW,
    attempts: int = 0,
    max_attempts: int = 3,
    job_kind: str = JOB_KIND_EXECUTABLE,
    idempotency_key: str | None = None,
    payload: dict[str, str] | None = None,
) -> Job:
    return Job(
        id=job_id,
        job_kind=job_kind,
        job_type=job_type,
        payload=payload if payload is not None else _payload_for(job_type),
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        available_at=available_at,
        idempotency_key=idempotency_key or f"claim-{job_id}",
    )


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
                    table.c.correlation_id,
                    table.c.completed_at,
                    table.c.last_error,
                    table.c.error_code,
                    table.c.idempotency_key,
                    table.c.created_at,
                    table.c.updated_at,
                ).where(table.c.id == job_id)
            )
            .one_or_none()
        )
    return dict(row._mapping) if row is not None else None


def _insert_unsupported_executable_job(db: Session, job_id: str) -> None:
    """Insert a deliberately invalid row that the lifecycle CHECK would reject.

    The test-only PRAGMA lets the CAS recheck be exercised against a row that
    production validators and the database CHECK normally make impossible.
    """
    connection = db.connection()
    connection.execute(text("PRAGMA ignore_check_constraints = ON"))
    try:
        connection.execute(
            insert(Job.__table__).values(
                id=job_id,
                job_kind=JOB_KIND_EXECUTABLE,
                job_type="unsupported_job_type",
                payload=_payload_for("repo_snapshot_sync"),
                status=JOB_STATUS_QUEUED,
                attempts=0,
                max_attempts=3,
                available_at=NOW,
                idempotency_key=f"claim-unsupported-{job_id}",
            )
        )
    finally:
        connection.execute(text("PRAGMA ignore_check_constraints = OFF"))


def _assert_unchanged(
    before: dict[str, object],
    after: dict[str, object],
    fields: tuple[str, ...] = IMMUTABLE_CLAIM_FIELDS,
) -> None:
    for field in fields:
        assert after[field] == before[field], field


# --- claim request validation (database-free) ---


def test_valid_claim_request_returns_immutable_validated_dto() -> None:
    result = _request()

    assert isinstance(result, ValidatedClaimRequest)
    assert result.now is NOW
    assert result.worker_id == WORKER_ID
    assert result.lease_seconds == LEASE_SECONDS
    assert result.limit == DEFAULT_DISCOVERY_LIMIT
    assert result.job_type is None
    assert not hasattr(result, "__dict__")
    with pytest.raises(FrozenInstanceError):
        result.worker_id = "other-worker"  # type: ignore[misc]


@pytest.mark.parametrize(
    "value",
    [NOW, datetime(2026, 1, 1, 0, 0, 0, 123456)],
)
def test_naive_utc_now_is_accepted_without_conversion(value: datetime) -> None:
    assert _request(now=value).now is value


@pytest.mark.parametrize(
    "value",
    [
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=5, minutes=30))),
    ],
)
def test_aware_now_is_rejected(value: datetime) -> None:
    with pytest.raises(ValueError, match="now must be a naive UTC datetime"):
        _request(now=value)


@pytest.mark.parametrize("value", [None, "2026-01-01", 123, object()])
def test_non_datetime_now_is_rejected(value: object) -> None:
    with pytest.raises(TypeError, match="now must be a naive UTC datetime"):
        _request(now=value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("worker-1", "worker-1"),
        ("worker-01.alpha_:A", "worker-01.alpha_:A"),
        ("a" * 64, "a" * 64),
        ("  worker-1  ", "worker-1"),
    ],
)
def test_valid_worker_id_is_accepted(value: object, expected: str) -> None:
    assert _request(worker_id=value).worker_id == expected


@pytest.mark.parametrize(
    "value",
    ["", "   ", "worker 1", "worker/1", "worker@host", "a" * 65, None, 123],
)
def test_empty_or_invalid_worker_id_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="worker_id"):
        _request(worker_id=value)


@pytest.mark.parametrize("value", [1, 300, 3600])
def test_valid_positive_lease_duration_is_accepted(value: int) -> None:
    assert _request(lease_seconds=value).lease_seconds == value


@pytest.mark.parametrize("value", [0, -1, -300])
def test_zero_and_negative_lease_duration_are_rejected(value: int) -> None:
    with pytest.raises(ValueError, match="lease_seconds must be greater than zero"):
        _request(lease_seconds=value)


@pytest.mark.parametrize("value", [True, False, 5.0, "300", None, object()])
def test_bool_and_non_integer_lease_duration_are_rejected(value: object) -> None:
    with pytest.raises(TypeError, match="lease_seconds must be an integer"):
        _request(lease_seconds=value)


@pytest.mark.parametrize("value", [1, DEFAULT_DISCOVERY_LIMIT, MAX_DISCOVERY_LIMIT])
def test_valid_batch_limits_are_accepted(value: int) -> None:
    assert _request(limit=value).limit == value


@pytest.mark.parametrize("value", [0, -1, MAX_DISCOVERY_LIMIT + 1, 1000])
def test_invalid_batch_limits_are_rejected(value: int) -> None:
    with pytest.raises(ValueError):
        _request(limit=value)


@pytest.mark.parametrize("value", [True, False])
def test_bool_batch_limit_is_rejected(value: bool) -> None:
    with pytest.raises(TypeError, match="limit must be an integer"):
        _request(limit=value)


@pytest.mark.parametrize("value", sorted(EXECUTABLE_JOB_TYPES))
def test_supported_executable_job_types_are_accepted(value: str) -> None:
    assert _request(job_type=value).job_type == value


@pytest.mark.parametrize(
    "value",
    [
        "github_webhook_delivery",
        "github_installation_claim",
        "unknown_job_type",
        "",
    ],
)
def test_unsupported_job_types_are_rejected(value: str) -> None:
    with pytest.raises(ValueError, match="registered executable job type"):
        _request(job_type=value)


@pytest.mark.parametrize("value", [123, b"analysis_run", [], {}])
def test_invalid_job_type_input_types_are_rejected(value: object) -> None:
    with pytest.raises(TypeError, match="job_type must be a string or None"):
        _request(job_type=value)


def test_none_job_type_filter_is_accepted() -> None:
    assert _request(job_type=None).job_type is None


def test_validation_reuses_existing_validators() -> None:
    with (
        patch.object(
            claim_module, "_validate_now", wraps=claim_module._validate_now
        ) as now_spy,
        patch.object(
            claim_module, "_validate_worker_id", wraps=claim_module._validate_worker_id
        ) as worker_spy,
        patch.object(
            claim_module,
            "_validate_lease_seconds",
            wraps=claim_module._validate_lease_seconds,
        ) as lease_spy,
        patch.object(
            claim_module, "_validate_limit", wraps=claim_module._validate_limit
        ) as limit_spy,
        patch.object(
            claim_module,
            "_validate_job_type_filter",
            wraps=claim_module._validate_job_type_filter,
        ) as job_type_spy,
    ):
        _request()

    assert now_spy.call_count == 1
    assert worker_spy.call_count == 1
    assert lease_spy.call_count == 1
    assert limit_spy.call_count == 1
    assert job_type_spy.call_count == 1


def test_validation_uses_discovery_batch_size_boundaries() -> None:
    assert claim_module.DEFAULT_DISCOVERY_LIMIT is DEFAULT_DISCOVERY_LIMIT

    with pytest.raises(ValueError, match="exceeds maximum allowed value"):
        _request(limit=MAX_DISCOVERY_LIMIT + 1)


def test_claim_validation_module_has_no_database_or_token_generation_imports() -> None:
    source = Path(claim_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported == {"__future__", "dataclasses", "datetime", "app"}

    forbidden_calls = {"uuid4", "uuid5", "create_engine", "select", "update", "Session"}
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert not called & forbidden_calls


# --- atomic compare-and-set claim tests (in-memory SQLite) ---


def test_claim_service_revalidates_request_and_rejects_unvalidated_objects(
    db: Session,
) -> None:
    with patch.object(
        claim_service,
        "validate_claim_request",
        wraps=claim_service.validate_claim_request,
    ) as validator:
        result = _claim(db)

    assert validator.call_count == 1
    assert len(result) == 0

    with pytest.raises(TypeError, match="request must be a ValidatedClaimRequest"):
        claim_executable_jobs(db, object())  # type: ignore[arg-type]


def test_eligible_queued_job_transitions_to_running(db: Session) -> None:
    job_id = "10000000-0000-4000-8000-000000000001"
    db.add(_make_job(job_id=job_id, attempts=1, max_attempts=3))
    db.commit()
    before = _row_state(db, job_id)
    assert before is not None

    result = _claim(db)

    assert len(result) == 1
    claimed = result[0]
    assert isinstance(claimed, ClaimedJob)
    assert claimed.job_id == job_id
    assert claimed.job_type == "repo_snapshot_sync"
    assert dict(claimed.payload) == {"repository_id": REPO_ID, "user_id": USER_ID}
    assert claimed.attempts == 2
    assert claimed.max_attempts == 3
    assert claimed.available_at == NOW
    assert claimed.started_at == NOW
    assert claimed.lease_expires_at == LEASE_EXPIRY

    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["attempts"] == 2
    assert after["started_at"] == NOW
    assert after["lease_expires_at"] == LEASE_EXPIRY
    assert after["lease_token"] == claimed.lease_token
    _assert_unchanged(before, after)


def test_claim_increments_attempts_exactly_once(db: Session) -> None:
    job_id = "10000000-0000-4000-8000-000000000002"
    db.add(_make_job(job_id=job_id, attempts=0, max_attempts=2))
    db.commit()

    claimed = _claim(db)

    assert len(claimed) == 1
    assert claimed[0].attempts == 1
    state = _row_state(db, job_id)
    assert state is not None
    assert state["attempts"] == 1


def test_claim_generates_canonical_uuid_lease_token(db: Session) -> None:
    job_id = "10000000-0000-4000-8000-000000000003"
    db.add(_make_job(job_id=job_id))
    db.commit()

    claimed = _claim(db)

    assert len(claimed) == 1
    token = claimed[0].lease_token
    parsed = UUID(token)
    assert str(parsed) == token
    assert len(token) == 36
    state = _row_state(db, job_id)
    assert state is not None
    assert state["lease_token"] == token


def test_claim_uses_validated_now_for_expiry_and_started_at(db: Session) -> None:
    job_id = "10000000-0000-4000-8000-000000000004"
    db.add(_make_job(job_id=job_id))
    db.commit()

    claimed = claim_executable_jobs(
        db, _request(now=NOW, lease_seconds=60, worker_id=" worker-b ")
    )

    assert len(claimed) == 1
    assert claimed[0].lease_expires_at == NOW + timedelta(seconds=60)
    assert claimed[0].started_at == NOW
    state = _row_state(db, job_id)
    assert state is not None
    assert state["lease_expires_at"] == NOW + timedelta(seconds=60)
    assert state["started_at"] == NOW


@pytest.mark.parametrize(
    "job_type",
    [
        MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
        MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
    ],
)
def test_marker_jobs_cannot_be_claimed(db: Session, job_type: str) -> None:
    job_id = "50000000-0000-4000-8000-000000000001"
    key = (
        "github-webhook:delivery-1"
        if job_type == MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY
        else "github-installation-claim:1"
    )
    db.add(
        _make_job(
            job_id=job_id,
            job_type=job_type,
            job_kind=JOB_KIND_MARKER,
            status=JOB_STATUS_COMPLETED,
            payload={},
            idempotency_key=key,
        )
    )
    db.commit()
    before = _row_state(db, job_id)

    assert _claim(db) == []

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_COMPLETED
    _assert_unchanged(before, after)


@pytest.mark.parametrize(
    ("status", "attempts"),
    [
        (JOB_STATUS_RUNNING, 1),
        (JOB_STATUS_SUCCEEDED, 3),
        (JOB_STATUS_FAILED, 1),
        (JOB_STATUS_CANCELLED, 0),
        (JOB_STATUS_EXHAUSTED, 3),
    ],
)
def test_non_queued_jobs_cannot_be_claimed(
    db: Session, status: str, attempts: int
) -> None:
    job_id = f"60000000-0000-4000-8000-{attempts:012d}"
    db.add(_make_job(job_id=job_id, status=status, attempts=attempts))
    db.commit()
    before = _row_state(db, job_id)

    assert _claim(db) == []

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == status
    assert after["attempts"] == attempts
    _assert_unchanged(before, after)


def test_future_jobs_cannot_be_claimed(db: Session) -> None:
    job_id = "80000000-0000-4000-8000-000000000001"
    db.add(_make_job(job_id=job_id, available_at=FUTURE))
    db.commit()
    before = _row_state(db, job_id)

    assert _claim(db) == []

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["available_at"] == FUTURE
    _assert_unchanged(before, after)


def test_exhausted_jobs_cannot_be_claimed(db: Session) -> None:
    job_id = "70000000-0000-4000-8000-000000000001"
    db.add(
        _make_job(
            job_id=job_id,
            status=JOB_STATUS_QUEUED,
            attempts=3,
            max_attempts=3,
        )
    )
    db.commit()
    before = _row_state(db, job_id)

    assert _claim(db) == []

    after = _row_state(db, job_id)
    assert before is not None and after is not None
    assert after["status"] == JOB_STATUS_QUEUED
    assert after["attempts"] == 3
    _assert_unchanged(before, after)


def test_unsupported_executable_job_types_cannot_be_claimed(db: Session) -> None:
    job_id = "90000000-0000-4000-8000-000000000001"
    _insert_unsupported_executable_job(db, job_id)
    before = _row_state(db, job_id)
    assert before is not None
    assert before["job_type"] == "unsupported_job_type"

    assert _claim(db) == []

    after = _row_state(db, job_id)
    assert after is not None
    assert after["status"] == JOB_STATUS_QUEUED
    assert after["attempts"] == 0
    _assert_unchanged(before, after)


def test_repeated_claim_calls_do_not_increment_attempts_twice(db: Session) -> None:
    job_id = "10000000-0000-4000-8000-000000000005"
    db.add(_make_job(job_id=job_id, attempts=1, max_attempts=3))
    db.commit()

    first = _claim(db)
    db.commit()
    second = _claim(db)

    assert len(first) == 1
    assert first[0].attempts == 2
    assert second == []
    state = _row_state(db, job_id)
    assert state is not None
    assert state["status"] == JOB_STATUS_RUNNING
    assert state["attempts"] == 2


def test_lost_cas_race_returns_unsuccessful_result(db: Session) -> None:
    job_id = "10000000-0000-4000-8000-000000000006"
    db.add(_make_job(job_id=job_id))
    db.commit()

    # Simulate another worker winning after discovery produced this stale DTO.
    db.connection().execute(
        update(Job.__table__)
        .where(Job.__table__.c.id == job_id)
        .values(
            status=JOB_STATUS_RUNNING,
            attempts=1,
            lease_token=WINNER_TOKEN,
            lease_expires_at=LEASE_EXPIRY,
            started_at=NOW,
        )
    )
    winner_state = _row_state(db, job_id)
    stale = DiscoveredJob(
        id=job_id,
        job_type="repo_snapshot_sync",
        available_at=NOW,
        attempts=0,
        max_attempts=3,
    )

    with patch.object(
        claim_service, "discover_executable_jobs", return_value=[stale]
    ) as discover:
        result = claim_executable_jobs(db, _request())

    assert discover.call_count == 1
    assert result == []
    after = _row_state(db, job_id)
    assert winner_state is not None and after is not None
    for field in (
        "status",
        "attempts",
        "lease_token",
        "lease_expires_at",
        "started_at",
    ):
        assert after[field] == winner_state[field]


def test_claim_does_not_control_transaction(engine, db: Session) -> None:
    job_id = "10000000-0000-4000-8000-000000000007"
    db.add(_make_job(job_id=job_id))
    db.commit()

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

    def on_commit(connection) -> None:
        connection_events.append("commit")

    def on_rollback(connection) -> None:
        connection_events.append("rollback")

    event.listen(engine, "commit", on_commit)
    event.listen(engine, "rollback", on_rollback)
    try:
        result = _claim(db)
    finally:
        event.remove(engine, "commit", on_commit)
        event.remove(engine, "rollback", on_rollback)
        for name, original in originals.items():
            setattr(db, name, original)  # type: ignore[method-assign]

    assert len(result) == 1
    assert calls == []
    assert connection_events == []


def test_claim_does_not_flush_unrelated_orm_state(db: Session) -> None:
    job_id = "10000000-0000-4000-8000-000000000008"
    db.add(_make_job(job_id=job_id))
    db.commit()

    pending = _make_job(
        job_id="b0000000-0000-4000-8000-000000000001",
        available_at=datetime(2099, 1, 1, 0, 0, 0),
        idempotency_key="claim-pending-1",
    )
    db.autoflush = True
    db.add(pending)
    try:
        result = _claim(db)

        assert len(result) == 1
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


def test_claim_rollback_preserves_database_consistency(db: Session) -> None:
    job_ids = [
        "c0000000-0000-4000-8000-000000000001",
        "c0000000-0000-4000-8000-000000000002",
    ]
    for job_id in job_ids:
        db.add(_make_job(job_id=job_id))
    db.commit()

    claimed = _claim(db, limit=2)

    assert [job.job_id for job in claimed] == job_ids
    for job_id in job_ids:
        running = _row_state(db, job_id)
        assert running is not None
        assert running["status"] == JOB_STATUS_RUNNING
        assert running["attempts"] == 1

    db.rollback()

    for job_id in job_ids:
        restored = _row_state(db, job_id)
        assert restored is not None
        assert restored["status"] == JOB_STATUS_QUEUED
        assert restored["attempts"] == 0
        assert restored["lease_token"] is None
        assert restored["lease_expires_at"] is None
        assert restored["started_at"] is None


def test_claim_follows_discovery_order(db: Session) -> None:
    ids = [
        "d0000000-0000-4000-8000-000000000001",
        "d0000000-0000-4000-8000-000000000002",
        "d0000000-0000-4000-8000-000000000003",
    ]
    db.add_all(
        [
            _make_job(
                job_id=ids[2],
                available_at=NOW - timedelta(seconds=2),
                idempotency_key="claim-order-3",
            ),
            _make_job(job_id=ids[0], idempotency_key="claim-order-1"),
            _make_job(job_id=ids[1], idempotency_key="claim-order-2"),
        ]
    )
    db.commit()
    expected = [job.id for job in discover_executable_jobs(db, now=NOW)]

    claimed = _claim(db, limit=3)

    assert [job.job_id for job in claimed] == expected == [ids[2], ids[0], ids[1]]


def test_claim_job_type_filter_only_claims_selected_type(db: Session) -> None:
    analysis_id = "e0000000-0000-4000-8000-000000000001"
    repo_id = "e0000000-0000-4000-8000-000000000002"
    db.add_all(
        [
            _make_job(
                job_id=analysis_id,
                job_type="analysis_run",
                idempotency_key="claim-filter-analysis",
            ),
            _make_job(
                job_id=repo_id,
                job_type="repo_snapshot_sync",
                idempotency_key="claim-filter-repo",
            ),
        ]
    )
    db.commit()

    claimed = _claim(db, job_type="analysis_run")

    assert [job.job_id for job in claimed] == [analysis_id]
    repo_state = _row_state(db, repo_id)
    assert repo_state is not None
    assert repo_state["status"] == JOB_STATUS_QUEUED
    assert repo_state["attempts"] == 0


def test_claim_statement_contains_all_cas_predicates_and_no_legacy_locks() -> None:
    candidate = DiscoveredJob(
        id="f0000000-0000-4000-8000-000000000001",
        job_type="repo_snapshot_sync",
        available_at=NOW,
        attempts=0,
        max_attempts=3,
    )

    statement = claim_service._claim_statement(
        candidate,
        now=NOW,
        lease_token=SQL_TOKEN,
        lease_expires_at=LEASE_EXPIRY,
    )
    sql = str(statement.compile(compile_kwargs={"literal_binds": True})).lower()

    assert "update jobs set" in sql
    assert f"id = '{candidate.id}'" in sql
    assert "job_kind = 'executable'" in sql
    assert "job_type in" in sql
    assert "'analysis_run'" in sql and "'repo_snapshot_sync'" in sql
    assert "status = 'queued'" in sql
    assert "available_at <= '2026-01-01 12:00:00'" in sql
    assert "attempts < jobs.max_attempts" in sql
    assert "attempts >= 0" in sql
    assert "max_attempts <= 2147483647" in sql
    assert "max_attempts >= 1" in sql
    assert "status='running'" in sql or "status = 'running'" in sql
    assert "attempts=(jobs.attempts + 1)" in sql
    assert f"lease_token='{SQL_TOKEN}'" in sql
    assert "lease_expires_at='2026-01-01 12:05:00'" in sql
    assert "started_at='2026-01-01 12:00:00'" in sql
    assert "updated_at" in sql

    assert "locked_at" not in sql
    assert "locked_by" not in sql
    assert "worker_heartbeat_at" not in sql
    assert "for update" not in sql
    assert "skip locked" not in sql


def test_claim_contract_failure_propagates_and_caller_rollback_restores_row(
    db: Session,
) -> None:
    job_id = "a0000000-0000-4000-8000-000000000001"
    db.add(
        _make_job(
            job_id=job_id,
            job_type="repo_snapshot_sync",
            payload={"wrong_field": "value"},
        )
    )
    db.commit()

    with pytest.raises(ValueError, match="payload does not match"):
        _claim(db)

    running = _row_state(db, job_id)
    assert running is not None
    assert running["status"] == JOB_STATUS_RUNNING
    assert running["attempts"] == 1

    db.rollback()

    restored = _row_state(db, job_id)
    assert restored is not None
    assert restored["status"] == JOB_STATUS_QUEUED
    assert restored["attempts"] == 0
    assert restored["lease_token"] is None
