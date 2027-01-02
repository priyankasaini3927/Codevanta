"""Database-backed recovery of expired executable-job leases.

The caller supplies a validated request and owns the transaction. This service
re-runs the shared validators so a forged DTO cannot bypass validation, then
recovers one expired lease with a single conditional Core ``UPDATE`` against the
current row. Every eligibility rule is rechecked in that UPDATE; the expired
lease predicate is intentionally separate from the live-lease predicate because
its expiry comparison is ``<= now`` rather than ``> now``.

The resulting status mirrors ``_valid_attempt_budget()`` and the lifecycle
constants: a valid persisted budget with a remaining start becomes ``queued``;
an exhausted or invalid budget becomes ``exhausted``. Attempt counters are never
changed here; retry scheduling is a separate responsibility.

MySQL has no portable ``UPDATE ... RETURNING`` here, so a single follow-up
``SELECT`` reads back the persisted status only after the UPDATE reports one
row. There is no preliminary SELECT.

Transaction ownership
---------------------
Like ``app.worker.failure_service``, this service never commits, rolls back,
flushes, or closes the caller's session. All work happens inside
``Session.no_autoflush`` so unrelated pending ORM state is never flushed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (
    Boolean,
    and_,
    case,
    literal,
    select,
    update,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import ColumnElement

from app.core.job_lifecycle import (
    EXECUTABLE_JOB_TYPES,
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    MAX_ATTEMPTS,
    MIN_ATTEMPTS,
)
from app.models.job import Job
from app.worker.errors import LeaseLostError
from app.worker.lease import (
    _validate_lease_identity,
    _validate_second_precision_utc_datetime,
)
from app.worker.lease_predicates import _ExactLeaseTokenMatch

_TABLE = Job.__table__

# A stable tuple preserves deterministic SQL for the trusted lifecycle set.
_EXECUTABLE_TYPES_SQL = tuple(sorted(EXECUTABLE_JOB_TYPES))


@dataclass(frozen=True, slots=True)
class ValidatedRecoveryRequest:
    """Immutable, fully validated inputs for one expired-lease recovery."""

    job_id: str
    job_type: str
    lease_token: str
    now: datetime

    def __post_init__(self) -> None:
        (
            validated_job_id,
            validated_job_type,
            validated_token,
        ) = _validate_lease_identity(self.job_id, self.job_type, self.lease_token)
        object.__setattr__(self, "job_id", validated_job_id)
        object.__setattr__(self, "job_type", validated_job_type)
        object.__setattr__(self, "lease_token", validated_token)
        object.__setattr__(
            self,
            "now",
            _validate_second_precision_utc_datetime(self.now, name="now"),
        )


def validate_recovery_request(
    *,
    job_id: object,
    job_type: object,
    lease_token: object,
    now: object,
) -> ValidatedRecoveryRequest:
    """Validate a recovery request without touching the database."""
    return ValidatedRecoveryRequest(
        job_id=job_id,
        job_type=job_type,
        lease_token=lease_token,
        now=now,
    )


@dataclass(frozen=True, slots=True)
class ExpiredLeaseCandidate:
    """Read-only identity snapshot for one expired running executable lease."""

    job_id: str
    job_type: str
    lease_token: str


def _validated_request(request: ValidatedRecoveryRequest) -> ValidatedRecoveryRequest:
    """Re-run shared validators so a forged DTO cannot bypass validation."""
    if not isinstance(request, ValidatedRecoveryRequest):
        raise TypeError("request must be a ValidatedRecoveryRequest")
    return validate_recovery_request(
        job_id=request.job_id,
        job_type=request.job_type,
        lease_token=request.lease_token,
        now=request.now,
    )


def _exact_token_match(lease_token: str) -> ColumnElement[bool]:
    """Build exact lease-token equality with MySQL binary collation."""
    token_column = _TABLE.c.lease_token
    return _ExactLeaseTokenMatch(
        token_column,
        literal(lease_token, type_=token_column.type),
        operators.custom_op("="),
        type_=Boolean(),
    )


def _expired_lease_predicate(
    request: ValidatedRecoveryRequest,
) -> ColumnElement[bool]:
    """Build the current-row predicate for one expired executable lease."""
    return and_(
        _TABLE.c.id == request.job_id,
        _TABLE.c.job_kind == JOB_KIND_EXECUTABLE,
        _TABLE.c.job_type.in_(_EXECUTABLE_TYPES_SQL),
        _TABLE.c.job_type == request.job_type,
        _TABLE.c.status == JOB_STATUS_RUNNING,
        _TABLE.c.lease_token.is_not(None),
        _exact_token_match(request.lease_token),
        _TABLE.c.lease_expires_at.is_not(None),
        _TABLE.c.lease_expires_at <= request.now,
    )


def _recovery_status_case() -> ColumnElement[str]:
    """Build the SQL CASE mirroring the persisted attempt-budget contract."""
    return case(
        (
            and_(
                _TABLE.c.attempts >= MIN_ATTEMPTS,
                _TABLE.c.max_attempts >= 1,
                _TABLE.c.max_attempts <= MAX_ATTEMPTS,
                _TABLE.c.attempts <= _TABLE.c.max_attempts,
                _TABLE.c.attempts < _TABLE.c.max_attempts,
            ),
            JOB_STATUS_QUEUED,
        ),
        else_=JOB_STATUS_EXHAUSTED,
    )


def _recovery_statement(request: ValidatedRecoveryRequest):
    """Build the single conditional UPDATE used to recover one expired lease."""
    return (
        update(_TABLE)
        .where(_expired_lease_predicate(request))
        .values(
            status=_recovery_status_case(),
            lease_token=None,
            lease_expires_at=None,
            worker_heartbeat_at=None,
            completed_at=None,
        )
    )


def _stored_status_statement(job_id: str):
    """Read the status persisted by the successful conditional UPDATE."""
    return select(_TABLE.c.status).where(_TABLE.c.id == job_id)


def discover_expired_executable_leases(
    db: Session,
    *,
    now: datetime,
) -> list[ExpiredLeaseCandidate]:
    """Return expired running executable lease identities in deterministic order.

    This helper is read-only. It never mutates job state and never claims or
    recovers a row. The caller owns the surrounding transaction, if any.
    """
    validated_now = _validate_second_precision_utc_datetime(now, name="now")
    stmt = (
        select(_TABLE.c.id, _TABLE.c.job_type, _TABLE.c.lease_token)
        .where(
            _TABLE.c.job_kind == JOB_KIND_EXECUTABLE,
            _TABLE.c.job_type.in_(_EXECUTABLE_TYPES_SQL),
            _TABLE.c.status == JOB_STATUS_RUNNING,
            _TABLE.c.lease_token.is_not(None),
            _TABLE.c.lease_expires_at.is_not(None),
            _TABLE.c.lease_expires_at <= validated_now,
        )
        .order_by(_TABLE.c.lease_expires_at.asc(), _TABLE.c.id.asc())
    )

    with db.no_autoflush:
        rows = db.execute(stmt).all()

    candidates: list[ExpiredLeaseCandidate] = []
    for row in rows:
        lease_token = row.lease_token
        if not isinstance(lease_token, str) or not lease_token:
            # Defensive: the SQL predicate already excludes NULL; malformed values
            # are ignored so a scan cannot fabricate a recovery request.
            continue
        candidates.append(
            ExpiredLeaseCandidate(
                job_id=row.id,
                job_type=row.job_type,
                lease_token=lease_token,
            )
        )
    return candidates


def recover_expired_executable_job(
    db: Session,
    request: ValidatedRecoveryRequest,
) -> str:
    """Recover one expired executable lease and return its persisted status.

    A zero-row update means the observed lease is no longer recoverable and
    raises :class:`LeaseLostError`. A caller that discards the transaction
    discards the recovery with it. The status is read only after the UPDATE
    reports one row changed.
    """
    validated = _validated_request(request)

    with db.no_autoflush:
        connection = db.connection()
        result = connection.execute(_recovery_statement(validated))
        if result.rowcount == 1:
            status = connection.execute(
                _stored_status_statement(validated.job_id)
            ).scalar_one()
            return str(status)
        if result.rowcount == 0:
            raise LeaseLostError()
        raise RuntimeError("recovery UPDATE affected more than one row")


__all__ = [
    "ExpiredLeaseCandidate",
    "ValidatedRecoveryRequest",
    "discover_expired_executable_leases",
    "recover_expired_executable_job",
    "validate_recovery_request",
]
