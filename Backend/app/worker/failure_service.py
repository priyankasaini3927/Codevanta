"""Database-backed failure recording for live executable-job leases.

The caller supplies a validated request and owns the transaction. This service
re-runs the shared validator so a forged DTO cannot bypass validation, then
records one failure with a single conditional Core ``UPDATE`` against the
current row. Expired, stale-token, marker, and non-running rows cannot fail
through this path.

The resulting status mirrors ``next_failure_status()``: a retryable failure with
a valid persisted attempt budget still has a start available becomes ``failed``;
every other case becomes ``exhausted``. The decision is evaluated inside SQL
from the persisted ``attempts`` and ``max_attempts`` values, so no preliminary
``SELECT`` is needed. MySQL has no portable ``UPDATE ... RETURNING`` here, so a
single follow-up ``SELECT`` reads back the persisted status for the return
value after the conditional update succeeds.

Transaction ownership
---------------------
Like ``app.worker.completion_service``, this service never commits, rolls back,
flushes, or closes the caller's session. All work happens inside
``Session.no_autoflush`` so unrelated pending ORM state is never flushed.
"""

from __future__ import annotations

from sqlalchemy import and_, case, false, select, update
from sqlalchemy.orm import Session

from app.core.job_lifecycle import (
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    MAX_ATTEMPTS,
    MIN_ATTEMPTS,
)
from app.models.job import Job
from app.worker.contracts import JobFailureClass
from app.worker.errors import LeaseLostError
from app.worker.lease import ValidatedFailureRequest, validate_failure_request
from app.worker.lease_predicates import build_live_lease_predicate

_TABLE = Job.__table__


def _validated_request(request: ValidatedFailureRequest) -> ValidatedFailureRequest:
    """Re-run shared validators so a forged DTO cannot bypass validation."""
    if not isinstance(request, ValidatedFailureRequest):
        raise TypeError("request must be a ValidatedFailureRequest")
    return validate_failure_request(
        job_id=request.job_id,
        job_type=request.job_type,
        lease_token=request.lease_token,
        now=request.now,
        failure_class=request.failure_class,
        error_code=request.error_code,
        error_message=request.error_message,
    )


def _failure_status_case(request: ValidatedFailureRequest):
    """Build the SQL CASE mirroring ``next_failure_status()`` semantics."""
    if request.failure_class is JobFailureClass.RETRYABLE:
        can_retry = and_(
            _TABLE.c.attempts >= MIN_ATTEMPTS,
            _TABLE.c.max_attempts >= 1,
            _TABLE.c.max_attempts <= MAX_ATTEMPTS,
            _TABLE.c.attempts <= _TABLE.c.max_attempts,
            _TABLE.c.attempts < _TABLE.c.max_attempts,
        )
    else:
        can_retry = false()
    return case((can_retry, JOB_STATUS_FAILED), else_=JOB_STATUS_EXHAUSTED)


def _failure_statement(request: ValidatedFailureRequest):
    """Build the single conditional UPDATE used to record one live failure."""
    return (
        update(_TABLE)
        .where(
            build_live_lease_predicate(
                _TABLE,
                job_id=request.job_id,
                job_type=request.job_type,
                lease_token=request.lease_token,
                now=request.now,
            )
        )
        .values(
            status=_failure_status_case(request),
            last_error=request.error_message,
            error_code=request.error_code,
            lease_token=None,
            lease_expires_at=None,
            worker_heartbeat_at=None,
            completed_at=None,
        )
    )


def _stored_status_statement(job_id: str):
    """Read the status persisted by the successful conditional UPDATE."""
    return select(_TABLE.c.status).where(_TABLE.c.id == job_id)


def fail_executable_job(db: Session, request: ValidatedFailureRequest) -> str:
    """Record a live executable failure and return its persisted status.

    A zero-row update means current ownership was already lost and raises
    :class:`LeaseLostError`. A caller that discards the transaction discards the
    failure with it. The status is read only after the UPDATE reports one row
    changed.
    """
    validated = _validated_request(request)

    with db.no_autoflush:
        connection = db.connection()
        result = connection.execute(_failure_statement(validated))
        if result.rowcount == 1:
            status = connection.execute(
                _stored_status_statement(validated.job_id)
            ).scalar_one()
            return str(status)
        if result.rowcount == 0:
            raise LeaseLostError()
        raise RuntimeError("failure UPDATE affected more than one row")


__all__ = ["fail_executable_job"]
