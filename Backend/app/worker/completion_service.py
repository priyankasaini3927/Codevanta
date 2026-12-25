"""Database-backed completion for live executable-job leases.

The caller supplies a validated request and owns the transaction. This service
re-runs the shared validator so a forged DTO cannot bypass validation, then
completes ownership with one conditional Core ``UPDATE`` against the current
row. Expired, stale-token, marker, and non-running rows cannot be completed.

Transaction ownership
---------------------
Like ``app.worker.heartbeat_service``, this service never commits, rolls back,
flushes, or closes the caller's session. All work happens inside
``Session.no_autoflush`` so unrelated pending ORM state is never flushed.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.job_lifecycle import JOB_STATUS_SUCCEEDED
from app.models.job import Job
from app.worker.errors import LeaseLostError
from app.worker.lease import ValidatedCompletionRequest, validate_completion_request
from app.worker.lease_predicates import build_live_lease_predicate

_TABLE = Job.__table__


def _validated_request(
    request: ValidatedCompletionRequest,
) -> ValidatedCompletionRequest:
    """Re-run shared validators so a forged DTO cannot bypass validation."""
    if not isinstance(request, ValidatedCompletionRequest):
        raise TypeError("request must be a ValidatedCompletionRequest")
    return validate_completion_request(
        job_id=request.job_id,
        job_type=request.job_type,
        lease_token=request.lease_token,
        now=request.now,
    )


def _completion_statement(request: ValidatedCompletionRequest):
    """Build the single conditional UPDATE used to complete one live lease."""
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
            status=JOB_STATUS_SUCCEEDED,
            completed_at=request.now,
            lease_token=None,
            lease_expires_at=None,
            worker_heartbeat_at=None,
        )
    )


def complete_executable_job(
    db: Session,
    request: ValidatedCompletionRequest,
) -> datetime:
    """Complete a live executable lease and return the supplied completion time.

    A zero-row update means current ownership was already lost and raises
    :class:`LeaseLostError`. A caller that discards the transaction discards the
    completion with it.
    """
    validated = _validated_request(request)

    with db.no_autoflush:
        result = db.connection().execute(_completion_statement(validated))
        if result.rowcount == 1:
            return validated.now
        if result.rowcount == 0:
            raise LeaseLostError()
        raise RuntimeError("completion UPDATE affected more than one row")


__all__ = ["complete_executable_job"]
