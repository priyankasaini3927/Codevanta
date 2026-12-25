"""Tests for the centralized executable-job enqueue service."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.exceptions import (
    JobEnqueueValidationError,
    JobIdempotencyConflictError,
)
from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_QUEUED,
    MARKER_IDEMPOTENCY_NAMESPACE_INSTALLATION_CLAIM,
    MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    marker_idempotency_key,
)
from app.models.job import Job
from app.services import job_enqueue_service
from app.services.job_enqueue_service import enqueue_executable_job

REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER_ID = "44444444-4444-4444-8444-444444444444"
UPPERCASE_REPO_ID = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
UPPERCASE_USER_ID = "BBBBBBBB-BBBB-4BBB-8BBB-BBBBBBBBBBBB"
COMMIT_SHA = "a" * 40


class _FakeDBAPIError(Exception):
    """Stand-in for a structured DBAPI error such as PyMySQL's 1062."""


@pytest.fixture
def engine():
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # pysqlite's implicit transaction handling treats a released savepoint as
    # the outermost transaction and can commit it. These are the documented
    # SQLAlchemy workarounds that make SAVEPOINT behave like InnoDB: disable
    # pysqlite's implicit BEGIN and emit an explicit BEGIN instead.
    @event.listens_for(db_engine, "connect")
    def _disable_pysqlite_implicit_begin(dbapi_connection, _connection_record):
        dbapi_connection.isolation_level = None

    @event.listens_for(db_engine, "begin")
    def _emit_explicit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    Job.__table__.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def db(engine) -> Session:
    # Mirror the application session: autoflush is disabled, so the service
    # must flush explicitly and must never rely on implicit commits.
    session = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )()
    try:
        yield session
    finally:
        session.close()


def _snapshot_payload(
    repository_id: str = REPO_ID,
    user_id: str = USER_ID,
) -> dict[str, str]:
    return {"repository_id": repository_id, "user_id": user_id}


def _analysis_payload(
    repository_id: str = REPO_ID,
    commit_sha: str = COMMIT_SHA,
    user_id: str = USER_ID,
) -> dict[str, str]:
    return {
        "repository_id": repository_id,
        "user_id": user_id,
        "commit_sha": commit_sha,
    }


def _count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(Job)) or 0)


def _count_key(db: Session, idempotency_key: str) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.idempotency_key == idempotency_key)
        )
        or 0
    )


@contextmanager
def _capture_state_at_savepoint(session: Session, obj: Job):
    savepoint_states: list[bool] = []

    with session.no_autoflush:
        connection = session.connection()

    def before_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        if str(statement).lstrip().upper().startswith("SAVEPOINT"):
            savepoint_states.append(inspect(obj).pending)

    event.listen(connection, "before_cursor_execute", before_cursor_execute)

    try:
        yield savepoint_states
    finally:
        event.remove(connection, "before_cursor_execute", before_cursor_execute)


def _marker_job(*, idempotency_key: str = "github-webhook:marker") -> Job:
    now = datetime.now(UTC).replace(tzinfo=None)
    return Job(
        id=str(uuid4()),
        job_kind=JOB_KIND_MARKER,
        job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
        payload={},
        status=JOB_STATUS_COMPLETED,
        available_at=now,
        completed_at=now,
        idempotency_key=idempotency_key,
    )


# --- creation ---


def test_enqueue_repo_snapshot_sync_creates_queued_executable_job(
    db: Session,
) -> None:
    job = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:repo-1",
        3,
    )

    assert job.job_kind == JOB_KIND_EXECUTABLE
    assert job.job_type == "repo_snapshot_sync"
    assert job.status == JOB_STATUS_QUEUED
    assert job.payload == {"repository_id": REPO_ID, "user_id": USER_ID}
    assert job.idempotency_key == "repo-snapshot:repo-1"
    assert job.attempts == 0
    assert job.max_attempts == 3
    assert job.available_at is not None
    assert job.started_at is None
    assert job.completed_at is None
    assert job.lease_token is None
    assert job.lease_expires_at is None
    assert job.worker_heartbeat_at is None
    assert job.locked_at is None
    assert job.locked_by is None
    assert job.last_error is None
    assert job.error_code is None
    assert job.correlation_id is None
    assert _count(db) == 1

    db.commit()
    row = db.get(Job, job.id)
    assert row is not None
    assert row.job_kind == JOB_KIND_EXECUTABLE
    assert row.status == JOB_STATUS_QUEUED


def test_enqueue_persists_naive_utc_available_at() -> None:
    before = datetime.now(UTC).replace(tzinfo=None)
    now = job_enqueue_service._now()
    after = datetime.now(UTC).replace(tzinfo=None)

    assert now.tzinfo is None
    assert before <= now <= after


def test_enqueue_analysis_run_normalises_commit_sha(db: Session) -> None:
    job = enqueue_executable_job(
        db,
        "analysis_run",
        _analysis_payload(commit_sha="A" * 40),
        "analysis-run:commit-1",
        5,
    )

    assert job.job_type == "analysis_run"
    assert job.status == JOB_STATUS_QUEUED
    assert job.payload == {
        "repository_id": REPO_ID,
        "user_id": USER_ID,
        "commit_sha": "a" * 40,
    }
    assert job.max_attempts == 5
    assert _count(db) == 1


def test_max_attempts_has_no_default(db: Session) -> None:
    with pytest.raises(TypeError):
        enqueue_executable_job(  # type: ignore[call-arg]
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:no-max-attempts",
        )


def test_max_attempts_upper_bound_is_accepted(db: Session) -> None:
    job = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:max-attempts-boundary",
        job_enqueue_service.MAX_ATTEMPTS,
    )
    assert job.max_attempts == job_enqueue_service.MAX_ATTEMPTS


# --- validation ---


@pytest.mark.parametrize(
    "job_type",
    [
        None,
        1,
        "",
        "unknown",
        "github_webhook_delivery",
        "github_installation_claim",
    ],
)
def test_only_registered_executable_job_types_are_accepted(
    db: Session,
    job_type: object,
) -> None:
    with pytest.raises(JobEnqueueValidationError):
        enqueue_executable_job(
            db,
            job_type,  # type: ignore[arg-type]
            _snapshot_payload(),
            "repo-snapshot:type",
            3,
        )
    assert _count(db) == 0


@pytest.mark.parametrize(
    ("job_type", "payload"),
    [
        ("repo_snapshot_sync", None),
        ("repo_snapshot_sync", []),
        ("repo_snapshot_sync", "payload"),
        ("repo_snapshot_sync", 1),
        ("repo_snapshot_sync", {}),
        ("repo_snapshot_sync", {1: "value"}),
        ("repo_snapshot_sync", {"repository_id": 123, "user_id": USER_ID}),
        ("repo_snapshot_sync", {"repository_id": True, "user_id": USER_ID}),
        ("repo_snapshot_sync", {"repository_id": "not-a-uuid", "user_id": USER_ID}),
        (
            "repo_snapshot_sync",
            {"repository_id": UPPERCASE_REPO_ID, "user_id": USER_ID},
        ),
        (
            "repo_snapshot_sync",
            {"repository_id": REPO_ID},
        ),
        (
            "repo_snapshot_sync",
            {"repository_id": REPO_ID, "user_id": UPPERCASE_USER_ID},
        ),
        (
            "repo_snapshot_sync",
            {"repository_id": REPO_ID, "user_id": "not-a-uuid"},
        ),
        (
            "repo_snapshot_sync",
            {"repository_id": REPO_ID, "user_id": 123},
        ),
        (
            "repo_snapshot_sync",
            {"repository_id": REPO_ID, "user_id": True},
        ),
        (
            "repo_snapshot_sync",
            {"repository_id": REPO_ID, "user_id": "a" * 35},
        ),
        (
            "repo_snapshot_sync",
            {"repository_id": REPO_ID, "user_id": "a" * 37},
        ),
        (
            "repo_snapshot_sync",
            {"repository_id": REPO_ID, "user_id": USER_ID, "extra": "value"},
        ),
        (
            "repo_snapshot_sync",
            {
                "repository_id": REPO_ID,
                "user_id": USER_ID,
                "access_token": "ghp_" + "a" * 36,
            },
        ),
        ("analysis_run", {"repository_id": REPO_ID, "commit_sha": COMMIT_SHA}),
        ("analysis_run", {"user_id": USER_ID, "commit_sha": COMMIT_SHA}),
        (
            "analysis_run",
            {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": 123},
        ),
        (
            "analysis_run",
            {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": "xyz"},
        ),
        (
            "analysis_run",
            {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": "a" * 39},
        ),
        (
            "analysis_run",
            {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": "a" * 65},
        ),
        (
            "analysis_run",
            {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": "g" * 40},
        ),
        (
            "analysis_run",
            {
                "repository_id": REPO_ID,
                "user_id": USER_ID,
                "commit_sha": COMMIT_SHA,
                "extra": "value",
            },
        ),
    ],
)
def test_invalid_payloads_are_rejected(
    db: Session,
    job_type: str,
    payload: object,
) -> None:
    with pytest.raises(JobEnqueueValidationError):
        enqueue_executable_job(
            db,
            job_type,
            payload,  # type: ignore[arg-type]
            "repo-snapshot:invalid-payload",
            3,
        )
    assert _count(db) == 0


@pytest.mark.parametrize(
    "max_attempts",
    [0, -1, 1.5, "3", True, None, job_enqueue_service.MAX_ATTEMPTS + 1],
)
def test_invalid_max_attempts_is_rejected(
    db: Session,
    max_attempts: object,
) -> None:
    with pytest.raises(JobEnqueueValidationError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:invalid-max",
            max_attempts,  # type: ignore[arg-type]
        )
    assert _count(db) == 0


@pytest.mark.parametrize(
    "idempotency_key",
    [
        "repo-snapshot:test-1",
        "repo_snapshot_sync:test-1",
        "analysis-run:" + str(uuid4()),
        "x:1",
        "a" * 32 + ":" + "b" * 222,
    ],
)
def test_bounded_namespaced_idempotency_keys_are_accepted(
    db: Session,
    idempotency_key: str,
) -> None:
    job = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        idempotency_key,
        1,
    )
    assert job.idempotency_key == idempotency_key


@pytest.mark.parametrize(
    "idempotency_key",
    [
        "",
        "no-namespace",
        ":value",
        "Upper:value",
        "repo-snapshot:ABC",
        "repo-snapshot:MiXeD-value",
        "github-webhook:delivery-1",
        "github-installation-claim:123",
        "repo-snapshot:ghp_" + "a" * 36,
        "repo-snapshot:github_pat_" + "a" * 36,
        "repo-snapshot:bearer_" + "a" * 40,
        "1namespace:value",
        "a:",
        "a: value",
        "a:bad\nvalue",
        "a" * 33 + ":value",
        "a:" + "b" * 254,
        123,
        None,
    ],
)
def test_invalid_idempotency_keys_are_rejected(
    db: Session,
    idempotency_key: object,
) -> None:
    with pytest.raises(JobEnqueueValidationError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            idempotency_key,  # type: ignore[arg-type]
            3,
        )
    assert _count(db) == 0


def test_payload_size_limit_is_enforced(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_enqueue_service, "MAX_PAYLOAD_BYTES", 8)
    with pytest.raises(JobEnqueueValidationError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:too-large",
            3,
        )
    assert _count(db) == 0


@pytest.mark.parametrize("payload", [{"value": object()}, {"value": float("nan")}])
def test_payload_must_be_json_serializable(payload: dict[str, object]) -> None:
    with pytest.raises(JobEnqueueValidationError):
        job_enqueue_service._serialize_payload(payload)


def test_secret_material_is_rejected_by_defence_in_depth() -> None:
    with pytest.raises(JobEnqueueValidationError):
        job_enqueue_service._reject_secret_material({"api_key": "value"})
    with pytest.raises(JobEnqueueValidationError):
        job_enqueue_service._reject_secret_material(
            {"repository_id": "ghp_" + "a" * 36}
        )


@pytest.mark.parametrize(
    "idempotency_key",
    [
        "repo-snapshot:ghp_" + "a" * 36,
        "repo-snapshot:gho_" + "a" * 36,
        "repo-snapshot:github_pat_" + "a" * 36,
        "repo-snapshot:bearer_" + "a" * 40,
        "repo-snapshot:bearer-eyJhbGciOi" + "a" * 30,
        "repo-snapshot:bearer:" + "a" * 40,
    ],
)
def test_secret_material_in_idempotency_key_is_rejected(
    db: Session,
    idempotency_key: str,
) -> None:
    with pytest.raises(JobEnqueueValidationError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            idempotency_key,
            3,
        )
    assert _count(db) == 0


def test_marker_namespace_constants_preserve_exact_key_identity() -> None:
    assert MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK == "github-webhook"
    assert (
        MARKER_IDEMPOTENCY_NAMESPACE_INSTALLATION_CLAIM == "github-installation-claim"
    )
    # Marker identifiers are case-sensitive external identities. Lowercasing
    # them would break idempotency for existing mixed-case deliveries.
    assert (
        marker_idempotency_key(MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, "Delivery-ABC")
        == "github-webhook:Delivery-ABC"
    )
    assert (
        marker_idempotency_key(
            MARKER_IDEMPOTENCY_NAMESPACE_INSTALLATION_CLAIM,
            "123",
        )
        == "github-installation-claim:123"
    )


# --- idempotency ---


def test_same_key_and_payload_returns_the_existing_job(db: Session) -> None:
    first = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:idempotent",
        3,
    )
    db.commit()

    second = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:idempotent",
        3,
    )

    assert second.id == first.id
    assert _count(db) == 1


def test_same_key_and_payload_within_one_transaction_is_idempotent(
    db: Session,
) -> None:
    first = enqueue_executable_job(
        db,
        "analysis_run",
        _analysis_payload(),
        "analysis-run:open-transaction",
        3,
    )
    second = enqueue_executable_job(
        db,
        "analysis_run",
        _analysis_payload(),
        "analysis-run:open-transaction",
        3,
    )

    assert second.id == first.id
    assert _count(db) == 1


def test_existing_job_max_attempts_is_authoritative(db: Session) -> None:
    first = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:budget",
        3,
    )
    db.commit()

    second = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:budget",
        99,
    )

    assert second.id == first.id
    assert second.max_attempts == 3
    assert _count(db) == 1


def test_same_key_with_different_payload_is_rejected(db: Session) -> None:
    enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(REPO_ID),
        "repo-snapshot:conflict",
        3,
    )
    db.commit()

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(OTHER_REPO_ID),
            "repo-snapshot:conflict",
            3,
        )
    assert _count(db) == 1


def test_same_key_with_different_job_type_is_rejected(db: Session) -> None:
    enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "shared:operation",
        3,
    )
    db.commit()

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "analysis_run",
            _analysis_payload(),
            "shared:operation",
            3,
        )
    assert _count(db) == 1


def test_same_key_as_marker_job_is_rejected(db: Session) -> None:
    db.add(_marker_job(idempotency_key="shared:marker"))
    db.commit()

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "shared:marker",
            3,
        )
    assert _count(db) == 1


@pytest.mark.parametrize(
    "idempotency_key",
    [
        "github-webhook:delivery-1",
        "github-installation-claim:123",
    ],
)
def test_marker_namespaces_are_reserved_for_executable_jobs(
    db: Session,
    idempotency_key: str,
) -> None:
    with pytest.raises(JobEnqueueValidationError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            idempotency_key,
            3,
        )
    assert _count(db) == 0


def test_exact_key_equality_is_required_for_idempotent_return(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A legacy case-variant row must not satisfy a lowercase key lookup."""
    legacy = Job(
        id=str(uuid4()),
        job_kind=JOB_KIND_EXECUTABLE,
        job_type="repo_snapshot_sync",
        payload=_snapshot_payload(),
        status=JOB_STATUS_QUEUED,
        available_at=datetime.now(UTC).replace(tzinfo=None),
        attempts=0,
        max_attempts=3,
        idempotency_key="repo-snapshot:Case-Variant",
    )
    monkeypatch.setattr(
        job_enqueue_service,
        "_load_job_by_key",
        lambda *_args, **_kwargs: legacy,
    )

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:case-variant",
            3,
        )


def test_idempotency_conflict_does_not_discard_caller_work(db: Session) -> None:
    enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(REPO_ID),
        "repo-snapshot:caller-work",
        3,
    )
    db.commit()

    pending_marker = _marker_job(idempotency_key="github-webhook:pending")
    db.add(pending_marker)

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(OTHER_REPO_ID),
            "repo-snapshot:caller-work",
            3,
        )

    db.commit()
    assert db.get(Job, pending_marker.id) is not None
    assert _count(db) == 2


# --- transaction ownership ---


def test_enqueue_does_not_flush_unrelated_pending_caller_objects(
    db: Session,
) -> None:
    pending_marker = _marker_job(idempotency_key="github-webhook:pending-no-flush")
    db.add(pending_marker)
    assert inspect(pending_marker).pending is True

    with _capture_state_at_savepoint(db, pending_marker) as savepoint_states:
        job = enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:no-flush",
            3,
        )

    assert savepoint_states == [True]
    assert inspect(pending_marker).pending is True

    # Opening the savepoint/inserting the job must not flush caller work.
    assert _count_key(db, pending_marker.idempotency_key) == 0
    assert db.get(Job, job.id) is not None
    assert db.get(Job, pending_marker.id) is None

    db.commit()
    assert db.get(Job, pending_marker.id) is not None
    assert _count_key(db, pending_marker.idempotency_key) == 1


def test_enqueue_never_commits_or_rolls_back_the_caller_transaction(
    db: Session,
) -> None:
    with (
        patch.object(
            db,
            "commit",
            side_effect=AssertionError("enqueue must not commit"),
        ) as commit_mock,
        patch.object(
            db,
            "rollback",
            side_effect=AssertionError("enqueue must not roll back"),
        ) as rollback_mock,
    ):
        job = enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:transaction-owned",
            3,
        )
        assert commit_mock.call_count == 0
        assert rollback_mock.call_count == 0

    # The caller decides the transaction outcome. Verify from a fresh session
    # because the rolled-back ORM object remains expired in this session.
    job_id = job.id
    db.rollback()
    db.expire_all()
    with sessionmaker(bind=db.get_bind(), autoflush=False)() as other:
        assert other.get(Job, job_id) is None
    assert _count(db) == 0


def test_caller_rollback_removes_the_enqueued_job(db: Session) -> None:
    job = enqueue_executable_job(
        db,
        "analysis_run",
        _analysis_payload(),
        "analysis-run:rollback",
        3,
    )
    assert db.get(Job, job.id) is not None

    job_id = job.id
    db.rollback()
    db.expire_all()

    with sessionmaker(bind=db.get_bind(), autoflush=False)() as other:
        assert other.get(Job, job_id) is None
    assert _count(db) == 0


def test_caller_commit_persists_the_enqueued_job(
    db: Session,
    engine,
) -> None:
    job = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:commit",
        3,
    )
    db.commit()

    with sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )() as other:
        row = other.get(Job, job.id)
        assert row is not None
        assert row.status == JOB_STATUS_QUEUED


def test_enqueue_with_autoflush_enabled_does_not_flush_unrelated_pending_objects(
    engine,
) -> None:
    """F-3: caller autoflush=True must not flush pending objects during enqueue."""
    autoflush_session = sessionmaker(
        bind=engine,
        autoflush=True,
        expire_on_commit=False,
    )()
    try:
        pending_marker = _marker_job(
            idempotency_key="github-webhook:autoflush-true-pending"
        )
        autoflush_session.add(pending_marker)
        assert autoflush_session.autoflush is True
        assert inspect(pending_marker).pending is True

        job = enqueue_executable_job(
            autoflush_session,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:autoflush-true",
            3,
        )

        assert autoflush_session.autoflush is True
        assert inspect(pending_marker).pending is True
        with autoflush_session.no_autoflush:
            assert _count_key(autoflush_session, pending_marker.idempotency_key) == 0
            assert _count_key(autoflush_session, job.idempotency_key) == 1

        autoflush_session.commit()
        assert _count_key(autoflush_session, pending_marker.idempotency_key) == 1
        assert _count_key(autoflush_session, job.idempotency_key) == 1
    finally:
        autoflush_session.close()


def test_enqueue_refreshes_stale_identity_map_object_on_key_lookup(
    db: Session,
    engine,
) -> None:
    """F-4: populate_existing=True prevents stale identity-map conflicts."""
    key = "repo-snapshot:stale-identity-map"
    seeded = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(REPO_ID),
        key,
        3,
    )
    db.commit()
    assert seeded.payload == _snapshot_payload(REPO_ID)

    # Another session updates the row while `seeded` remains in `db`'s identity map.
    with sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)() as other:
        other_row = other.get(Job, seeded.id)
        assert other_row is not None
        other_row.payload = _snapshot_payload(OTHER_REPO_ID)
        other.commit()

    # Requesting with the new DB payload must refresh `seeded` instead of
    # raising a false conflict against the stale identity-map attributes.
    refreshed = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(OTHER_REPO_ID),
        key,
        3,
    )
    assert refreshed is seeded
    assert refreshed.payload == _snapshot_payload(OTHER_REPO_ID)

    # Conversely, requesting with the old stale payload must raise a conflict.
    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(REPO_ID),
            key,
            3,
        )


def test_post_insert_fallback_returns_session_managed_instance_without_flushing(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-11: defensive post-insert fallback merges cleanly without flushing caller work."""
    pending_marker = _marker_job(idempotency_key="github-webhook:fallback-pending")
    db.add(pending_marker)
    assert inspect(pending_marker).pending is True

    original_get = db.get
    original_loader = job_enqueue_service._load_job_by_key
    get_calls = 0
    load_calls = 0

    def get_returning_none_once(entity, ident, *args, **kwargs):
        nonlocal get_calls
        if entity is Job:
            get_calls += 1
            if get_calls == 1:
                return None
        return original_get(entity, ident, *args, **kwargs)

    def loader_returning_none_after_insert(
        session: Session,
        idempotency_key: str,
        *,
        for_update: bool = False,
    ) -> Job | None:
        nonlocal load_calls
        load_calls += 1
        if load_calls == 1:
            return original_loader(session, idempotency_key, for_update=for_update)
        return None

    monkeypatch.setattr(db, "get", get_returning_none_once)
    monkeypatch.setattr(
        job_enqueue_service,
        "_load_job_by_key",
        loader_returning_none_after_insert,
    )

    created = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:fallback-path",
        3,
    )

    assert inspect(created).session is db
    assert inspect(created).persistent is True
    assert inspect(pending_marker).pending is True
    assert _count_key(db, pending_marker.idempotency_key) == 0
    assert _count_key(db, "repo-snapshot:fallback-path") == 1

    db.commit()
    assert _count_key(db, pending_marker.idempotency_key) == 1
    assert _count_key(db, "repo-snapshot:fallback-path") == 1


# --- concurrent duplicates ---


def test_concurrent_duplicate_recovers_the_winning_row(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_type = "analysis_run"
    payload = _analysis_payload()
    key = "analysis-run:race"

    winner = enqueue_executable_job(db, job_type, payload, key, 3)
    db.commit()

    original_loader = job_enqueue_service._load_job_by_key
    calls: list[bool] = []

    def racing_loader(
        session: Session,
        idempotency_key: str,
        *,
        for_update: bool = False,
    ) -> Job | None:
        calls.append(for_update)
        # Simulate the loser's pre-insert read happening before the winner
        # committed. The real unique index then raises on insert and the
        # service must recover via the locking read.
        if len(calls) == 1:
            return None
        return original_loader(
            session,
            idempotency_key,
            for_update=for_update,
        )

    monkeypatch.setattr(
        job_enqueue_service,
        "_load_job_by_key",
        racing_loader,
    )

    loser = enqueue_executable_job(db, job_type, payload, key, 3)

    assert loser.id == winner.id
    assert calls == [False, True]
    assert _count(db) == 1

    # The failed insert was rolled back to its savepoint; committing the
    # caller's transaction must not resurrect it or fail on the unique key.
    db.commit()
    assert _count(db) == 1


def test_duplicate_recovery_requires_exact_key_equality(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "analysis-run:case-recovery"
    winner = enqueue_executable_job(
        db,
        "analysis_run",
        _analysis_payload(),
        key,
        3,
    )
    db.commit()

    case_variant = Job(
        id=str(uuid4()),
        job_kind=JOB_KIND_EXECUTABLE,
        job_type="analysis_run",
        payload=_analysis_payload(),
        status=JOB_STATUS_QUEUED,
        available_at=datetime.now(UTC).replace(tzinfo=None),
        attempts=0,
        max_attempts=3,
        idempotency_key="analysis-run:CASE-RECOVERY",
    )
    calls: list[bool] = []

    def racing_loader(
        session: Session,
        idempotency_key: str,
        *,
        for_update: bool = False,
    ) -> Job | None:
        calls.append(for_update)
        if len(calls) == 1:
            return None
        # Simulate a case-insensitive MySQL recovery read returning a legacy
        # row whose stored key is not byte-for-byte identical.
        return case_variant

    monkeypatch.setattr(job_enqueue_service, "_load_job_by_key", racing_loader)

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "analysis_run",
            _analysis_payload(),
            key,
            3,
        )

    assert calls == [False, True]
    assert winner.id != case_variant.id
    db.rollback()
    assert _count(db) == 1


def test_concurrent_duplicate_with_different_payload_raises_conflict(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    winner = enqueue_executable_job(
        db,
        "analysis_run",
        _analysis_payload(REPO_ID),
        "analysis-run:race-conflict",
        3,
    )
    db.commit()

    original_loader = job_enqueue_service._load_job_by_key
    calls: list[bool] = []

    def racing_loader(
        session: Session,
        idempotency_key: str,
        *,
        for_update: bool = False,
    ) -> Job | None:
        calls.append(for_update)
        if len(calls) == 1:
            return None
        return original_loader(
            session,
            idempotency_key,
            for_update=for_update,
        )

    monkeypatch.setattr(
        job_enqueue_service,
        "_load_job_by_key",
        racing_loader,
    )

    pending_marker = _marker_job(idempotency_key="github-webhook:race-pending")
    db.add(pending_marker)

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "analysis_run",
            _analysis_payload(OTHER_REPO_ID),
            "analysis-run:race-conflict",
            3,
        )

    assert calls == [False, True]
    # Recovering from the race must not discard unrelated caller work.
    db.commit()
    assert db.get(Job, pending_marker.id) is not None
    assert winner.id != pending_marker.id
    assert _count(db) == 2


def test_unrelated_integrity_error_is_not_swallowed(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = enqueue_executable_job(
        db,
        "analysis_run",
        _analysis_payload(),
        "analysis-run:existing",
        3,
    )
    db.commit()
    # Remove the persistent instance from the identity map so the forced
    # primary-key collision is reported by the database, not by SQLAlchemy's
    # identity-map bookkeeping.
    db.expunge(existing)

    # Force a primary-key collision, which is unrelated to idempotency. The
    # savepoint rollback must not hide the failure.
    monkeypatch.setattr(
        job_enqueue_service,
        "_new_job_id",
        lambda: existing.id,
    )

    with pytest.raises(IntegrityError):
        enqueue_executable_job(
            db,
            "analysis_run",
            _analysis_payload(OTHER_REPO_ID),
            "analysis-run:unrelated",
            3,
        )

    assert _count(db) == 1


def test_structured_mysql_duplicate_key_is_classified(db: Session) -> None:
    index_names = job_enqueue_service._idempotency_index_names(db)
    # SQLite reflects the column-level UNIQUE as an unnamed constraint; the
    # column-name fallback is also what MySQL reports for the unnamed index.
    assert "idempotency_key" in index_names
    actual_index = "idempotency_key"
    exc = IntegrityError(
        "INSERT INTO jobs",
        {},
        _FakeDBAPIError(
            1062,
            f"Duplicate entry 'repo-snapshot:dup' for key '{actual_index}'",
        ),
    )
    assert job_enqueue_service._is_idempotency_key_conflict(exc, db) is True


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (1062, "Duplicate entry '1' for key 'PRIMARY'"),
        (1062, "Duplicate entry '1' for key 'ix_jobs_other'"),
        (1064, "Duplicate entry 'x' for key 'idempotency_key'"),
        (3819, "Check constraint 'ck_jobs_attempt_budget' is violated"),
    ],
)
def test_structured_unrelated_errors_are_not_idempotency_conflicts(
    db: Session,
    code: int,
    message: str,
) -> None:
    exc = IntegrityError("INSERT INTO jobs", {}, _FakeDBAPIError(code, message))
    assert job_enqueue_service._is_idempotency_key_conflict(exc, db) is False


def test_check_constraint_violation_is_not_swallowed(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Bypass the Python validators so the database CHECK alone rejects the row.
    with monkeypatch.context() as patch:
        patch.setattr(job_enqueue_service, "validate_attempt_budget", lambda *_: None)
        patch.setattr(job_enqueue_service, "_validate_max_attempts", lambda *_: -1)
        with pytest.raises(IntegrityError):
            enqueue_executable_job(
                db,
                "repo_snapshot_sync",
                _snapshot_payload(),
                "repo-snapshot:check-violation",
                3,
            )

    # The savepoint rollback preserved the caller's outer transaction.
    assert _count(db) == 0
    job = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:after-check-violation",
        3,
    )
    db.commit()
    assert db.get(Job, job.id) is not None


def test_unknown_integrity_error_propagates(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raise_unknown(*_args, **_kwargs):
        raise IntegrityError("INSERT INTO jobs", {}, Exception("unclassified"))

    monkeypatch.setattr(job_enqueue_service, "_insert_job_row", raise_unknown)

    with pytest.raises(IntegrityError, match="unclassified"):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:unknown-integrity",
            3,
        )
    assert _count(db) == 0


# --- marker compatibility ---


def test_enqueue_does_not_change_marker_jobs(db: Session) -> None:
    marker = _marker_job(idempotency_key="github-webhook:unchanged")
    db.add(marker)
    db.commit()

    job = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        "repo-snapshot:after-marker",
        3,
    )
    db.commit()

    assert db.get(Job, job.id) is not None
    marker_row = db.get(Job, marker.id)
    assert marker_row is not None
    assert marker_row.job_kind == JOB_KIND_MARKER
    assert marker_row.status == JOB_STATUS_COMPLETED
    assert _count(db) == 2


# --- producer-owned per-request idempotency contract (M2) ---


def test_per_request_key_deduplicates_retries_of_one_logical_request(
    db: Session,
) -> None:
    key = f"repo-snapshot:{REPO_ID}:{USER_ID}"
    assert len(key) <= job_enqueue_service.MAX_IDEMPOTENCY_KEY_LENGTH

    first = enqueue_executable_job(
        db, "repo_snapshot_sync", _snapshot_payload(), key, 3
    )
    db.commit()
    retry = enqueue_executable_job(
        db, "repo_snapshot_sync", _snapshot_payload(), key, 3
    )

    assert retry.id == first.id
    assert retry.payload == {"repository_id": REPO_ID, "user_id": USER_ID}
    assert _count(db) == 1


def test_new_request_id_creates_distinct_job_for_same_repository(
    db: Session,
) -> None:
    first = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        f"repo-snapshot:{REPO_ID}:{USER_ID}",
        3,
    )
    db.commit()
    second = enqueue_executable_job(
        db,
        "repo_snapshot_sync",
        _snapshot_payload(),
        f"repo-snapshot:{REPO_ID}:{OTHER_USER_ID}",
        3,
    )

    assert first.id != second.id
    assert first.idempotency_key != second.idempotency_key
    assert (
        first.payload
        == second.payload
        == {"repository_id": REPO_ID, "user_id": USER_ID}
    )
    assert _count(db) == 2


def test_per_request_key_rejects_changed_user_id(db: Session) -> None:
    key = f"repo-snapshot:{REPO_ID}:{USER_ID}"
    enqueue_executable_job(db, "repo_snapshot_sync", _snapshot_payload(), key, 3)
    db.commit()

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _snapshot_payload(user_id=OTHER_USER_ID),
            key,
            3,
        )
    assert _count(db) == 1
