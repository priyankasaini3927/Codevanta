"""Database-backed heartbeat renewal for live executable-job leases.

The caller supplies a validated request and owns the transaction. This service
re-runs the shared validator so a forged DTO cannot bypass validation, then
renews ownership with one conditional Core ``UPDATE`` against the current row.
Expired, stale-token, marker, and non-running rows cannot be revived.

Transaction ownership
---------------------
Like ``app.worker.claim_service``, this service never commits, rolls back,
flushes, or closes the caller's session. All work happens inside
``Session.no_autoflush`` so unrelated pending ORM state is never flushed.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.job import Job
from app.worker.errors import LeaseLostError
from app.worker.lease import ValidatedHeartbeatRequest, validate_heartbeat_request
from app.worker.lease_predicates import build_live_lease_predicate

_TABLE = Job.__table__


def _validated_request(request: ValidatedHeartbeatRequest) -> ValidatedHeartbeatRequest:
    """Re-run shared validators so a forged DTO cannot bypass validation."""
    if not isinstance(request, ValidatedHeartbeatRequest):
        raise TypeError("request must be a ValidatedHeartbeatRequest")
    return validate_heartbeat_request(
        job_id=request.job_id,
        job_type=request.job_type,
        lease_token=request.lease_token,
        now=request.now,
        lease_seconds=request.lease_seconds,
    )


def _heartbeat_statement(
    request: ValidatedHeartbeatRequest,
    *,
    new_expiry: datetime,
):
    """Build the single conditional UPDATE used to renew one live lease."""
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
            lease_expires_at=new_expiry,
            worker_heartbeat_at=request.now,
        )
    )


def heartbeat_executable_job(
    db: Session,
    request: ValidatedHeartbeatRequest,
) -> datetime:
    """Renew a live executable lease and return its new expiry.

    A zero-row update means current ownership was already lost and raises
    :class:`LeaseLostError`. A caller that discards the transaction discards the
    heartbeat with it.
    """
    validated = _validated_request(request)
    new_expiry = validated.now + timedelta(seconds=validated.lease_seconds)

    with db.no_autoflush:
        result = db.connection().execute(
            _heartbeat_statement(validated, new_expiry=new_expiry)
        )
        if result.rowcount == 1:
            return new_expiry
        if result.rowcount == 0:
            raise LeaseLostError()
        raise RuntimeError("heartbeat UPDATE affected more than one row")


__all__ = ["heartbeat_executable_job"]
