from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    event,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.job_lifecycle import (
    EXECUTABLE_JOB_STATUSES,
    EXECUTABLE_JOB_TYPES,
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    MARKER_JOB_STATUSES,
    MARKER_JOB_TYPES,
    MAX_ATTEMPTS,
    validate_attempt_budget,
    validate_job_state,
)
from app.database.base import Base


def _sql_in_list(values: frozenset[str]) -> str:
    """Render a small, trusted constant set as a SQL ``IN`` list."""
    return ", ".join("'" + value.replace("'", "''") + "'" for value in sorted(values))


# MySQL's default ``utf8mb4_unicode_ci`` makes ``=``/``IN`` comparisons and
# unique indexes case-insensitive. The binary collation restores the exact
# semantics enforced by the Python validators. The variant keeps SQLite and
# other backends on their native binary/default collation so in-memory tests
# do not need a custom collation registered.
MYSQL_BINARY_COLLATION = "utf8mb4_bin"


def _exact_string(length: int):
    return String(length).with_variant(
        String(length, collation=MYSQL_BINARY_COLLATION),
        "mysql",
    )


# Mirrors ``app.core.job_lifecycle.validate_job_state`` at the database level.
# Adding a job type/status therefore requires updating both the registry and a
# migration that replaces this constraint. The CHECK enforces kind/type/status
# coherence, including rejecting marker types for executable jobs.
_KIND_TYPE_STATUS_CHECK = (
    "("
    f"(job_kind = '{JOB_KIND_MARKER}'"
    f" AND job_type IN ({_sql_in_list(MARKER_JOB_TYPES)})"
    f" AND status IN ({_sql_in_list(MARKER_JOB_STATUSES)}))"
    " OR "
    f"(job_kind = '{JOB_KIND_EXECUTABLE}'"
    f" AND job_type IN ({_sql_in_list(EXECUTABLE_JOB_TYPES)})"
    f" AND status IN ({_sql_in_list(EXECUTABLE_JOB_STATUSES)}))"
    ")"
)

# ``attempts`` counts execution starts/claims already consumed. A fresh row is
# ``(0, n)`` with ``n >= 1``; a claimed-once row with a one-start budget is
# ``(1, 1)``. Lease/reaper requeues must not increment ``attempts`` again.
_ATTEMPT_BUDGET_CHECK = (
    "(attempts >= 0"
    " AND max_attempts >= 1"
    f" AND max_attempts <= {MAX_ATTEMPTS}"
    " AND attempts <= max_attempts)"
)


class Job(Base):
    __tablename__ = "jobs"

    __table_args__ = (
        Index(
            "ix_jobs_status_available",
            "status",
            "available_at",
        ),
        CheckConstraint(
            _KIND_TYPE_STATUS_CHECK,
            name="ck_jobs_kind_type_status",
        ),
        CheckConstraint(
            _ATTEMPT_BUDGET_CHECK,
            name="ck_jobs_attempt_budget",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
    )

    # 'marker' (idempotency/coordination) or 'executable' (background work).
    # The expand migration temporarily supplies a server default of 'marker' so
    # pre-Phase-1 instances can still insert rows during a rolling deploy. The
    # contract migration removes that default; the final model has no default,
    # so new rows must be classified explicitly by application code.
    job_kind: Mapped[str] = mapped_column(
        _exact_string(20),
        nullable=False,
    )

    job_type: Mapped[str] = mapped_column(
        _exact_string(100),
        nullable=False,
    )

    payload: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        _exact_string(30),
        nullable=False,
    )

    attempts: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )

    max_attempts: Mapped[int] = mapped_column(
        Integer,
        default=3,
        server_default="3",
        nullable=False,
    )

    available_at: Mapped[DateTime] = mapped_column(
        DateTime,
        nullable=False,
    )

    # Legacy marker-era lock fields. For executable jobs the authoritative
    # ownership/fencing fields are ``lease_token`` and ``lease_expires_at``;
    # ``locked_at``/``locked_by`` are retained only for historical marker rows
    # and must not be used by future worker claim/reaper code.
    locked_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    locked_by: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    # Lease/fencing fields for the future executable worker (Phase 1 schema
    # only; no claim/lease/heartbeat implementation exists yet).
    lease_expires_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Canonical UUID string: exactly 36 characters (8-4-4-4-12). Future worker
    # code must generate ``str(uuid.uuid4())``; a prefixed/longer fencing token
    # would require widening this column in a later migration.
    lease_token: Mapped[str | None] = mapped_column(
        String(36),
        nullable=True,
    )

    started_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Reserved for a future heartbeat contract. No heartbeat writer or reaper
    # exists in Phase 1, so this column must not be treated as authoritative yet.
    worker_heartbeat_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    correlation_id: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    last_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    error_code: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    # Binary collation is part of the uniqueness contract: keys that differ
    # only by case are distinct operations and must not collide.
    idempotency_key: Mapped[str | None] = mapped_column(
        _exact_string(255),
        unique=True,
        nullable=True,
    )

    # Persisted datetimes are naive UTC throughout. ``func.now()`` is safe
    # because app.database.connection forces every MySQL session to UTC; it
    # must not be changed to a local-time default without updating that
    # invariant. See migration fb53ea268b0f for the original server defaults.
    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    completed_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True,
    )


def _validate_job_budget(target: Job) -> None:
    """Validate the effective counters before SQLAlchemy applies Python defaults."""
    attempts = target.attempts
    max_attempts = target.max_attempts
    if attempts is None:
        attempts = Job.__table__.c.attempts.default.arg
    if max_attempts is None:
        max_attempts = Job.__table__.c.max_attempts.default.arg
    validate_attempt_budget(attempts, max_attempts)


# Persistence-boundary enforcement. The database CHECK is the second line of
# defence; these listeners fail closed before an invalid row reaches the DB and
# produce a clear application error.
@event.listens_for(Job, "before_insert")
def _validate_job_state_on_insert(mapper, connection, target: Job) -> None:
    validate_job_state(target.job_kind, target.job_type, target.status)
    _validate_job_budget(target)


@event.listens_for(Job, "before_update")
def _validate_job_state_on_update(mapper, connection, target: Job) -> None:
    validate_job_state(target.job_kind, target.job_type, target.status)
    _validate_job_budget(target)
