"""Database-backed compare-and-set claiming for executable jobs.

This module is the write-side counterpart to :mod:`app.worker.discovery`.
Discovery supplies an ordered candidate snapshot; this service never trusts that
snapshot as authorization. Every eligibility rule is re-checked inside one
conditional SQL ``UPDATE`` against the current row version.

Input validation stays in :mod:`app.worker.claim`, which remains deliberately
free of database and token-generation imports. Lease tokens and lease expiry are
created here, immediately before the claim statement that persists them.

Transaction ownership
---------------------
Like ``app.services.job_enqueue_service``, this service never commits, rolls
back, flushes, or closes the caller's session. All work is wrapped in
``Session.no_autoflush`` and uses Core SQL, so unrelated pending ORM state is
never flushed. The future worker loop owns a short transaction around discovery,
claiming, and readback. No external I/O happens here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.job_lifecycle import (
    EXECUTABLE_JOB_TYPES,
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    MAX_ATTEMPTS,
    MIN_ATTEMPTS,
)
from app.models.job import Job
from app.worker.claim import ValidatedClaimRequest, validate_claim_request
from app.worker.contracts import ClaimedJob
from app.worker.discovery import DiscoveredJob, discover_executable_jobs

_TABLE = Job.__table__

# A stable tuple preserves deterministic SQL for the trusted lifecycle set.
_EXECUTABLE_TYPES_SQL = tuple(sorted(EXECUTABLE_JOB_TYPES))


def _validated_request(request: ValidatedClaimRequest) -> ValidatedClaimRequest:
    """Re-run the shared validators so a forged DTO cannot bypass validation."""
    if not isinstance(request, ValidatedClaimRequest):
        raise TypeError("request must be a ValidatedClaimRequest")
    return validate_claim_request(
        request.now,
        worker_id=request.worker_id,
        lease_seconds=request.lease_seconds,
        limit=request.limit,
        job_type=request.job_type,
    )


def _claim_statement(
    candidate: DiscoveredJob,
    *,
    now: datetime,
    lease_token: str,
    lease_expires_at: datetime,
):
    """Build the single conditional UPDATE used to claim one candidate."""
    return (
        update(_TABLE)
        .where(
            _TABLE.c.id == candidate.id,
            _TABLE.c.job_kind == JOB_KIND_EXECUTABLE,
            _TABLE.c.job_type.in_(_EXECUTABLE_TYPES_SQL),
            _TABLE.c.job_type == candidate.job_type,
            _TABLE.c.status == JOB_STATUS_QUEUED,
            _TABLE.c.available_at <= now,
            _TABLE.c.attempts < _TABLE.c.max_attempts,
            _TABLE.c.attempts >= MIN_ATTEMPTS,
            _TABLE.c.max_attempts <= MAX_ATTEMPTS,
            _TABLE.c.max_attempts >= 1,
        )
        .values(
            status=JOB_STATUS_RUNNING,
            attempts=_TABLE.c.attempts + 1,
            lease_token=lease_token,
            lease_expires_at=lease_expires_at,
            started_at=now,
        )
    )


def _claimed_job_statement(job_id: str):
    """Build the same-transaction readback needed on backends without RETURNING."""
    return select(
        _TABLE.c.id,
        _TABLE.c.job_type,
        _TABLE.c.payload,
        _TABLE.c.attempts,
        _TABLE.c.max_attempts,
        _TABLE.c.lease_token,
        _TABLE.c.lease_expires_at,
        _TABLE.c.available_at,
        _TABLE.c.started_at,
    ).where(_TABLE.c.id == job_id)


def _build_claimed_job(row) -> ClaimedJob:
    """Validate scalar readback values through the existing handoff contract."""
    return ClaimedJob(
        job_id=row.id,
        job_type=row.job_type,
        payload=row.payload,
        attempts=row.attempts,
        max_attempts=row.max_attempts,
        lease_token=row.lease_token,
        lease_expires_at=row.lease_expires_at,
        available_at=row.available_at,
        started_at=row.started_at,
    )


def claim_executable_jobs(
    db: Session,
    request: ValidatedClaimRequest,
) -> list[ClaimedJob]:
    """Claim eligible executable jobs with one conditional UPDATE per candidate.

    ``worker_id`` is validated as part of the request because the future worker
    runtime uses it as execution attribution. It is not written to the jobs
    table: executable ownership is represented only by the lease token.

    A zero-row update is a normal loss of a race and is skipped without error.
    The caller owns the transaction; no commit, rollback, flush, or close occurs
    here. A caller that discards the transaction discards every claim made by
    this call.
    """
    validated = _validated_request(request)
    lease_expires_at = validated.now + timedelta(seconds=validated.lease_seconds)

    with db.no_autoflush:
        candidates = discover_executable_jobs(
            db,
            now=validated.now,
            limit=validated.limit,
            job_type=validated.job_type,
        )
        if not candidates:
            return []

        connection = db.connection()
        claimed: list[ClaimedJob] = []
        for candidate in candidates:
            lease_token = str(uuid4())
            result = connection.execute(
                _claim_statement(
                    candidate,
                    now=validated.now,
                    lease_token=lease_token,
                    lease_expires_at=lease_expires_at,
                )
            )
            if result.rowcount == 0:
                continue
            if result.rowcount != 1:
                raise RuntimeError("claim UPDATE affected more than one row")

            row = connection.execute(_claimed_job_statement(candidate.id)).one()
            claimed.append(_build_claimed_job(row))

        return claimed


__all__ = ["claim_executable_jobs"]
