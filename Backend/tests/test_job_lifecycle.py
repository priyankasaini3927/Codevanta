from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from app.core.job_lifecycle import (
    EXECUTABLE_JOB_STATUSES,
    EXECUTABLE_JOB_TYPES,
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_KINDS,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    MANUAL_REQUEUE_ATTEMPT_VALUE,
    MARKER_JOB_STATUSES,
    MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    MARKER_JOB_TYPES,
    MAX_ATTEMPTS,
    can_automatically_retry,
    can_manually_requeue,
    can_transition_executable_status,
    is_executable_job_type,
    is_marker_job_type,
    is_terminal_executable_status,
    manual_requeue_values,
    next_failure_status,
    validate_attempt_budget,
    validate_executable_status_transition,
    validate_job_kind,
    validate_job_state,
    validate_job_status_for_kind,
)
from app.models.job import Job


def test_job_kind_and_status_constants_are_consistent() -> None:
    assert JOB_KINDS == {"marker", "executable"}
    assert JOB_KIND_MARKER == "marker"
    assert JOB_KIND_EXECUTABLE == "executable"
    assert EXECUTABLE_JOB_STATUSES == {
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
        "exhausted",
    }
    assert MARKER_JOB_STATUSES == {"completed"}
    assert JOB_STATUS_COMPLETED == "completed"


def test_marker_types_are_not_executable_types() -> None:
    assert MARKER_JOB_TYPES == {
        "github_webhook_delivery",
        "github_installation_claim",
    }
    assert MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY == "github_webhook_delivery"
    assert MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM == "github_installation_claim"
    assert EXECUTABLE_JOB_TYPES == {"repo_snapshot_sync", "analysis_run"}
    assert not (MARKER_JOB_TYPES & EXECUTABLE_JOB_TYPES)
    for marker_type in MARKER_JOB_TYPES:
        assert is_marker_job_type(marker_type)
        assert not is_executable_job_type(marker_type)
    for executable_type in EXECUTABLE_JOB_TYPES:
        assert is_executable_job_type(executable_type)
        assert not is_marker_job_type(executable_type)


def test_job_kind_validation() -> None:
    validate_job_kind(JOB_KIND_MARKER)
    validate_job_kind(JOB_KIND_EXECUTABLE)
    with pytest.raises(ValueError):
        validate_job_kind("unknown")
    with pytest.raises(ValueError):
        validate_job_kind("")


def test_marker_status_is_completed_only() -> None:
    validate_job_status_for_kind(JOB_KIND_MARKER, JOB_STATUS_COMPLETED)
    for status in EXECUTABLE_JOB_STATUSES:
        with pytest.raises(ValueError):
            validate_job_status_for_kind(JOB_KIND_MARKER, status)


def test_executable_statuses_only() -> None:
    for status in EXECUTABLE_JOB_STATUSES:
        validate_job_status_for_kind(JOB_KIND_EXECUTABLE, status)
    with pytest.raises(ValueError):
        validate_job_status_for_kind(JOB_KIND_EXECUTABLE, JOB_STATUS_COMPLETED)


@pytest.mark.parametrize(
    ("kind", "job_type", "status"),
    [
        (
            JOB_KIND_MARKER,
            MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
            JOB_STATUS_COMPLETED,
        ),
        (
            JOB_KIND_MARKER,
            MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
            JOB_STATUS_COMPLETED,
        ),
        (JOB_KIND_EXECUTABLE, "repo_snapshot_sync", JOB_STATUS_QUEUED),
        (JOB_KIND_EXECUTABLE, "analysis_run", JOB_STATUS_EXHAUSTED),
    ],
)
def test_validate_job_state_accepts_coherent_states(
    kind: str, job_type: str, status: str
) -> None:
    validate_job_state(kind, job_type, status)


@pytest.mark.parametrize(
    ("kind", "job_type", "status"),
    [
        (JOB_KIND_MARKER, MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_RUNNING),
        (JOB_KIND_MARKER, MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_QUEUED),
        (
            JOB_KIND_EXECUTABLE,
            MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
            JOB_STATUS_QUEUED,
        ),
        (
            JOB_KIND_EXECUTABLE,
            MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
            JOB_STATUS_QUEUED,
        ),
        ("unknown", MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_COMPLETED),
        (JOB_KIND_MARKER, "unknown_type", JOB_STATUS_COMPLETED),
        (JOB_KIND_EXECUTABLE, "unknown_type", JOB_STATUS_QUEUED),
        (JOB_KIND_EXECUTABLE, "repo_snapshot_sync", "unknown_status"),
    ],
)
def test_validate_job_state_rejects_invalid_combinations(
    kind: str, job_type: str, status: str
) -> None:
    with pytest.raises(ValueError):
        validate_job_state(kind, job_type, status)


@pytest.mark.parametrize(
    ("kind", "job_type", "status"),
    [
        ("Marker", MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_COMPLETED),
        (JOB_KIND_MARKER, "Github_Webhook_Delivery", JOB_STATUS_COMPLETED),
        (JOB_KIND_MARKER, MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, "COMPLETED"),
        ("EXECUTABLE", "repo_snapshot_sync", JOB_STATUS_QUEUED),
        (JOB_KIND_EXECUTABLE, "Repo_Snapshot_Sync", JOB_STATUS_QUEUED),
        (JOB_KIND_EXECUTABLE, "repo_snapshot_sync", "QUEUED"),
    ],
)
def test_validate_job_state_rejects_uppercase_variants(
    kind: str, job_type: str, status: str
) -> None:
    with pytest.raises(ValueError):
        validate_job_state(kind, job_type, status)


@pytest.mark.parametrize(
    ("current", "new"),
    [
        (JOB_STATUS_QUEUED, JOB_STATUS_RUNNING),
        (JOB_STATUS_QUEUED, JOB_STATUS_CANCELLED),
        (JOB_STATUS_RUNNING, JOB_STATUS_SUCCEEDED),
        (JOB_STATUS_RUNNING, JOB_STATUS_FAILED),
        (JOB_STATUS_RUNNING, JOB_STATUS_CANCELLED),
        (JOB_STATUS_FAILED, JOB_STATUS_EXHAUSTED),
    ],
)
def test_unconditional_executable_transitions(current: str, new: str) -> None:
    assert can_transition_executable_status(current, new)
    validate_executable_status_transition(current, new)


@pytest.mark.parametrize("attempts", [0, 1, 2])
def test_failed_job_may_be_retried_within_budget(attempts: int) -> None:
    assert can_transition_executable_status(
        JOB_STATUS_FAILED,
        JOB_STATUS_QUEUED,
        attempts=attempts,
        max_attempts=3,
    )
    assert can_transition_executable_status(
        JOB_STATUS_RUNNING,
        JOB_STATUS_QUEUED,
        attempts=attempts,
        max_attempts=3,
    )


def test_exhausted_budget_blocks_automatic_retry() -> None:
    for current in (JOB_STATUS_FAILED, JOB_STATUS_RUNNING):
        assert not can_transition_executable_status(
            current,
            JOB_STATUS_QUEUED,
            attempts=3,
            max_attempts=3,
        )
    assert not can_transition_executable_status(
        JOB_STATUS_FAILED,
        JOB_STATUS_QUEUED,
        attempts=0,
        max_attempts=3,
        retryable=False,
    )


@pytest.mark.parametrize("attempts", [3, 4, 10])
def test_attempts_at_or_above_budget_block_automatic_retry(attempts: int) -> None:
    assert not can_automatically_retry(attempts, 3)
    assert next_failure_status(attempts, 3) == JOB_STATUS_EXHAUSTED
    for current in (JOB_STATUS_FAILED, JOB_STATUS_RUNNING):
        assert not can_transition_executable_status(
            current,
            JOB_STATUS_QUEUED,
            attempts=attempts,
            max_attempts=3,
        )


def test_zero_max_attempts_allows_no_automatic_retry() -> None:
    assert not can_automatically_retry(0, 0)
    assert next_failure_status(0, 0) == JOB_STATUS_EXHAUSTED
    for current in (JOB_STATUS_FAILED, JOB_STATUS_RUNNING):
        assert not can_transition_executable_status(
            current,
            JOB_STATUS_QUEUED,
            attempts=0,
            max_attempts=0,
        )
    # With no budget, a running job that cannot be retried may exhaust.
    assert can_transition_executable_status(
        JOB_STATUS_RUNNING,
        JOB_STATUS_EXHAUSTED,
        attempts=0,
        max_attempts=0,
    )


def test_attempt_counter_semantics_match_execution_starts() -> None:
    # attempts counts execution starts/claims already consumed; max_attempts
    # includes the first start. A fresh job still has its first start available.
    assert can_automatically_retry(0, 1)
    assert not can_automatically_retry(1, 1)
    assert can_automatically_retry(0, 2)
    assert can_automatically_retry(1, 2)
    assert not can_automatically_retry(2, 2)

    # Lease recovery requeues an already-counted start without incrementing.
    assert not can_automatically_retry(1, 1)
    assert next_failure_status(1, 1) == JOB_STATUS_EXHAUSTED


def test_invalid_attempt_budgets_fail_closed() -> None:
    assert not can_automatically_retry(-1, 3)
    assert not can_automatically_retry(0, 0)
    assert not can_automatically_retry(2, 1)
    assert not can_automatically_retry(0, MAX_ATTEMPTS + 1)
    assert not can_automatically_retry(True, 1)
    assert next_failure_status(-1, 3) == JOB_STATUS_EXHAUSTED


@pytest.mark.parametrize(
    ("attempts", "max_attempts"),
    [
        (-1, 3),
        (2, 1),
        (0, 0),
        (0, -1),
        (0, MAX_ATTEMPTS + 1),
        (True, 1),
        (0, True),
        (1.5, 3),
        (0, "3"),
    ],
)
def test_validate_attempt_budget_rejects_invalid_states(
    attempts: object,
    max_attempts: object,
) -> None:
    with pytest.raises(ValueError):
        validate_attempt_budget(attempts, max_attempts)


@pytest.mark.parametrize(
    ("attempts", "max_attempts"),
    [(0, 1), (1, 1), (0, 3), (2, 3), (0, MAX_ATTEMPTS)],
)
def test_validate_attempt_budget_accepts_persistable_states(
    attempts: int,
    max_attempts: int,
) -> None:
    validate_attempt_budget(attempts, max_attempts)


def test_retry_transition_without_explicit_budget_fails_closed() -> None:
    for current in (JOB_STATUS_FAILED, JOB_STATUS_RUNNING):
        assert not can_transition_executable_status(
            current,
            JOB_STATUS_QUEUED,
        )


def test_cancelled_and_exhausted_require_manual_requeue() -> None:
    for current in (JOB_STATUS_CANCELLED, JOB_STATUS_EXHAUSTED):
        assert not can_transition_executable_status(
            current, JOB_STATUS_QUEUED, attempts=0, max_attempts=3
        )
        assert can_transition_executable_status(
            current, JOB_STATUS_QUEUED, attempts=3, max_attempts=3, manual=True
        )
    assert can_transition_executable_status(
        JOB_STATUS_FAILED, JOB_STATUS_QUEUED, attempts=3, max_attempts=3, manual=True
    )


def test_running_to_exhausted_respects_retry_eligibility() -> None:
    assert can_transition_executable_status(
        JOB_STATUS_RUNNING,
        JOB_STATUS_EXHAUSTED,
        attempts=3,
        max_attempts=3,
    )
    assert can_transition_executable_status(
        JOB_STATUS_RUNNING,
        JOB_STATUS_EXHAUSTED,
        attempts=0,
        max_attempts=3,
        retryable=False,
    )
    assert not can_transition_executable_status(
        JOB_STATUS_RUNNING,
        JOB_STATUS_EXHAUSTED,
        attempts=0,
        max_attempts=3,
    )


@pytest.mark.parametrize(
    ("current", "new"),
    [
        (JOB_STATUS_SUCCEEDED, JOB_STATUS_QUEUED),
        (JOB_STATUS_SUCCEEDED, JOB_STATUS_RUNNING),
        (JOB_STATUS_QUEUED, JOB_STATUS_SUCCEEDED),
        (JOB_STATUS_QUEUED, JOB_STATUS_FAILED),
        (JOB_STATUS_FAILED, JOB_STATUS_RUNNING),
        (JOB_STATUS_CANCELLED, JOB_STATUS_RUNNING),
        (JOB_STATUS_EXHAUSTED, JOB_STATUS_RUNNING),
        (JOB_STATUS_COMPLETED, JOB_STATUS_QUEUED),
    ],
)
def test_illegal_executable_transitions(current: str, new: str) -> None:
    assert not can_transition_executable_status(current, new)
    with pytest.raises(ValueError):
        validate_executable_status_transition(current, new)


def test_retry_eligibility_and_failure_status() -> None:
    assert can_automatically_retry(0, 3)
    assert can_automatically_retry(2, 3)
    assert not can_automatically_retry(3, 3)
    assert not can_automatically_retry(0, 3, retryable=False)

    assert next_failure_status(0, 3) == JOB_STATUS_FAILED
    assert next_failure_status(3, 3) == JOB_STATUS_EXHAUSTED
    assert next_failure_status(0, 3, retryable=False) == JOB_STATUS_EXHAUSTED


def test_terminal_statuses() -> None:
    assert is_terminal_executable_status(JOB_STATUS_SUCCEEDED)
    assert is_terminal_executable_status(JOB_STATUS_EXHAUSTED)
    assert not is_terminal_executable_status(JOB_STATUS_FAILED)
    assert not is_terminal_executable_status(JOB_STATUS_CANCELLED)


def test_manual_requeue_contract() -> None:
    for status in (JOB_STATUS_FAILED, JOB_STATUS_CANCELLED, JOB_STATUS_EXHAUSTED):
        assert can_manually_requeue(status)
    for status in (
        JOB_STATUS_QUEUED,
        JOB_STATUS_RUNNING,
        JOB_STATUS_SUCCEEDED,
        JOB_STATUS_COMPLETED,
    ):
        assert not can_manually_requeue(status)

    now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    values = manual_requeue_values(now)
    assert values["status"] == JOB_STATUS_QUEUED
    assert values["attempts"] == MANUAL_REQUEUE_ATTEMPT_VALUE == 0
    assert values["available_at"] is now
    for field in (
        "lease_token",
        "lease_expires_at",
        "started_at",
        "worker_heartbeat_at",
        "locked_at",
        "locked_by",
        "completed_at",
        "last_error",
        "error_code",
    ):
        assert values[field] is None


def test_job_model_has_new_lifecycle_fields() -> None:
    columns = Job.__table__.columns
    for name in (
        "job_kind",
        "lease_expires_at",
        "lease_token",
        "started_at",
        "worker_heartbeat_at",
        "correlation_id",
        "error_code",
    ):
        assert name in columns
    assert columns["job_kind"].nullable is False
    assert columns["lease_expires_at"].nullable is True
    assert columns["lease_token"].nullable is True
    assert columns["started_at"].nullable is True
    assert columns["worker_heartbeat_at"].nullable is True
    assert columns["correlation_id"].nullable is True
    assert columns["error_code"].nullable is True


def test_job_model_has_no_executable_default_for_job_kind() -> None:
    column = Job.__table__.columns["job_kind"]
    assert column.server_default is None
    assert column.default is None


def test_job_model_declares_kind_type_status_check_constraint() -> None:
    checks = [
        constraint.name
        for constraint in Job.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    ]
    assert "ck_jobs_kind_type_status" in checks


def test_job_model_declares_attempt_budget_check_constraint() -> None:
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in Job.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    }
    expression = checks["ck_jobs_attempt_budget"]
    assert "attempts >= 0" in expression
    assert "max_attempts >= 1" in expression
    assert f"max_attempts <= {MAX_ATTEMPTS}" in expression
    assert "attempts <= max_attempts" in expression


def test_mysql_model_ddl_uses_binary_collation_for_exact_columns() -> None:
    ddl = str(CreateTable(Job.__table__).compile(dialect=mysql.dialect()))
    for column in ("idempotency_key", "job_kind", "job_type", "status"):
        assert f"{column} VARCHAR" in ddl
    assert ddl.count("COLLATE utf8mb4_bin") >= 4


@pytest.mark.parametrize(
    ("kind", "job_type", "status"),
    [
        ("MARKER", MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_COMPLETED),
        (JOB_KIND_MARKER, "GITHUB_WEBHOOK_DELIVERY", JOB_STATUS_COMPLETED),
        (JOB_KIND_MARKER, MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, "COMPLETED"),
        ("EXECUTABLE", "repo_snapshot_sync", JOB_STATUS_QUEUED),
        (JOB_KIND_EXECUTABLE, "REPO_SNAPSHOT_SYNC", JOB_STATUS_QUEUED),
        (JOB_KIND_EXECUTABLE, "repo_snapshot_sync", "QUEUED"),
    ],
)
def test_database_check_rejects_uppercase_lifecycle_values(
    kind: str, job_type: str, status: str
) -> None:
    """SQLite's binary comparisons mirror the new MySQL binary collation."""
    engine = _make_engine()
    try:
        with engine.begin() as connection, pytest.raises(IntegrityError):
            connection.execute(
                Job.__table__.insert().values(
                    **_job_values(
                        id=f"uppercase-{len(kind)}-{len(job_type)}-{len(status)}",
                        job_kind=kind,
                        job_type=job_type,
                        status=status,
                        idempotency_key=None,
                    )
                )
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("attempts", "max_attempts"),
    [(-1, 3), (2, 1), (0, 0), (0, MAX_ATTEMPTS + 1)],
)
def test_job_model_rejects_invalid_attempt_budget_on_insert(
    attempts: int,
    max_attempts: int,
) -> None:
    session = _make_session()
    try:
        session.add(
            Job(
                **_job_values(
                    id=f"invalid-budget-{attempts}-{max_attempts}",
                    attempts=attempts,
                    max_attempts=max_attempts,
                )
            )
        )
        with pytest.raises(ValueError):
            session.commit()
    finally:
        session.close()


def _make_engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Job.__table__.create(engine)
    return engine


def _make_session(engine=None) -> Session:
    engine = engine or _make_engine()
    return sessionmaker(bind=engine, expire_on_commit=False)()


def _job_values(**overrides):
    values = {
        "id": "job-1",
        "job_kind": JOB_KIND_MARKER,
        "job_type": MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
        "payload": {},
        "status": JOB_STATUS_COMPLETED,
        "available_at": datetime.now(UTC).replace(tzinfo=None),
        "idempotency_key": "job-1",
    }
    values.update(overrides)
    return values


def test_existing_marker_rows_remain_readable() -> None:
    session = _make_session()
    try:
        session.add(
            Job(
                id="marker-1",
                job_kind=JOB_KIND_MARKER,
                job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
                payload={},
                status=JOB_STATUS_COMPLETED,
                available_at=datetime.now(UTC).replace(tzinfo=None),
                idempotency_key="github-webhook:m1",
            )
        )
        session.commit()

        row = session.scalar(select(Job).where(Job.id == "marker-1"))
        assert row is not None
        assert row.job_kind == JOB_KIND_MARKER
        assert row.status == JOB_STATUS_COMPLETED
        assert row.lease_token is None
        assert row.lease_expires_at is None
        assert row.started_at is None
    finally:
        session.close()


def test_executable_job_requires_explicit_kind_and_queued_status() -> None:
    session = _make_session()
    try:
        session.add(
            Job(
                id="executable-1",
                job_kind=JOB_KIND_EXECUTABLE,
                job_type="repo_snapshot_sync",
                payload={"repository_id": "repo-1"},
                status=JOB_STATUS_QUEUED,
                available_at=datetime.now(UTC).replace(tzinfo=None),
                idempotency_key="repo-snapshot:repo-1:abc",
            )
        )
        session.commit()

        row = session.scalar(select(Job).where(Job.id == "executable-1"))
        assert row is not None
        assert row.job_kind == JOB_KIND_EXECUTABLE
        assert row.status == JOB_STATUS_QUEUED
    finally:
        session.close()


@pytest.mark.parametrize(
    ("kind", "job_type", "status"),
    [
        (JOB_KIND_MARKER, MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_RUNNING),
        (JOB_KIND_MARKER, MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_QUEUED),
        (
            JOB_KIND_EXECUTABLE,
            MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
            JOB_STATUS_QUEUED,
        ),
        (
            JOB_KIND_EXECUTABLE,
            MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
            JOB_STATUS_QUEUED,
        ),
        ("unknown", MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_COMPLETED),
        (JOB_KIND_MARKER, "unknown_type", JOB_STATUS_COMPLETED),
        (JOB_KIND_EXECUTABLE, "unknown_type", JOB_STATUS_QUEUED),
        (JOB_KIND_EXECUTABLE, "repo_snapshot_sync", "unknown_status"),
    ],
)
def test_orm_rejects_invalid_job_state(kind: str, job_type: str, status: str) -> None:
    session = _make_session()
    try:
        session.add(Job(**_job_values(job_kind=kind, job_type=job_type, status=status)))
        with pytest.raises(ValueError):
            session.commit()
        session.rollback()
        assert session.scalars(select(Job)).all() == []
    finally:
        session.close()


def test_orm_update_rejects_invalid_job_state() -> None:
    session = _make_session()
    try:
        job = Job(
            **_job_values(
                id="executable-update",
                job_kind=JOB_KIND_EXECUTABLE,
                job_type="repo_snapshot_sync",
                status=JOB_STATUS_QUEUED,
                idempotency_key=None,
            )
        )
        session.add(job)
        session.commit()

        job.status = JOB_STATUS_RUNNING
        session.commit()
        assert session.get(Job, "executable-update").status == JOB_STATUS_RUNNING

        job.job_type = MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY
        with pytest.raises(ValueError):
            session.commit()
        session.rollback()
    finally:
        session.close()


@pytest.mark.parametrize(
    ("kind", "job_type", "status"),
    [
        (JOB_KIND_MARKER, MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_RUNNING),
        (JOB_KIND_MARKER, MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_QUEUED),
        (
            JOB_KIND_EXECUTABLE,
            MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
            JOB_STATUS_QUEUED,
        ),
        (
            JOB_KIND_EXECUTABLE,
            MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
            JOB_STATUS_QUEUED,
        ),
        ("unknown", MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY, JOB_STATUS_COMPLETED),
        (JOB_KIND_MARKER, "unknown_type", JOB_STATUS_COMPLETED),
        (JOB_KIND_EXECUTABLE, "unknown_type", JOB_STATUS_QUEUED),
        (JOB_KIND_EXECUTABLE, "repo_snapshot_sync", "unknown_status"),
    ],
)
def test_database_check_rejects_invalid_job_state(
    kind: str, job_type: str, status: str
) -> None:
    """Bypass the ORM listeners to prove the CHECK constraint is present."""
    engine = _make_engine()
    try:
        with engine.begin() as connection, pytest.raises(IntegrityError):
            connection.execute(
                Job.__table__.insert().values(
                    **_job_values(job_kind=kind, job_type=job_type, status=status)
                )
            )
    finally:
        engine.dispose()


def test_database_check_accepts_valid_marker_and_executable_rows() -> None:
    engine = _make_engine()
    try:
        with engine.begin() as connection:
            connection.execute(Job.__table__.insert().values(**_job_values()))
            connection.execute(
                Job.__table__.insert().values(
                    **_job_values(
                        id="executable-db",
                        job_kind=JOB_KIND_EXECUTABLE,
                        job_type="repo_snapshot_sync",
                        status=JOB_STATUS_QUEUED,
                        idempotency_key="executable-db",
                    )
                )
            )
    finally:
        engine.dispose()
