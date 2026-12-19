"""Read-only discovery of eligible executable jobs.

This module selects pending executable jobs that are eligible for a future
claim. It never claims jobs, never mutates job state, and never performs
external I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.job_lifecycle import (
    EXECUTABLE_JOB_TYPES,
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_QUEUED,
    MAX_ATTEMPTS,
    MIN_ATTEMPTS,
)
from app.models.job import Job

DEFAULT_DISCOVERY_LIMIT = 10
MAX_DISCOVERY_LIMIT = 100


@dataclass(frozen=True, slots=True)
class DiscoveredJob:
    """Immutable read-only snapshot of a discoverable executable job."""

    id: str
    job_type: str
    available_at: datetime
    attempts: int
    max_attempts: int


def _validate_now(now: object) -> datetime:
    if not isinstance(now, datetime):
        raise TypeError("now must be a naive UTC datetime")
    if now.utcoffset() is not None:
        raise ValueError("now must be a naive UTC datetime")
    return now


def _validate_limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer")
    if limit < 1:
        raise ValueError("limit must be at least 1")
    if limit > MAX_DISCOVERY_LIMIT:
        raise ValueError("limit exceeds maximum allowed value")
    return limit


def discover_executable_jobs(
    db: Session,
    *,
    now: datetime,
    limit: int = DEFAULT_DISCOVERY_LIMIT,
) -> list[DiscoveredJob]:
    """Return eligible executable jobs in deterministic discovery order.

    The query is read-only. It does not lock, claim, mutate, or schedule jobs.
    """
    validated_now = _validate_now(now)
    validated_limit = _validate_limit(limit)

    stmt = (
        select(
            Job.id,
            Job.job_type,
            Job.available_at,
            Job.attempts,
            Job.max_attempts,
        )
        .where(
            Job.job_kind == JOB_KIND_EXECUTABLE,
            Job.job_type.in_(EXECUTABLE_JOB_TYPES),
            Job.status == JOB_STATUS_QUEUED,
            Job.available_at <= validated_now,
            Job.attempts < Job.max_attempts,
            Job.attempts >= MIN_ATTEMPTS,
            Job.max_attempts >= 1,
            Job.max_attempts <= MAX_ATTEMPTS,
        )
        .order_by(Job.available_at.asc(), Job.id.asc())
        .limit(validated_limit)
    )

    with db.no_autoflush:
        rows = db.execute(stmt).all()

    return [
        DiscoveredJob(
            id=row.id,
            job_type=row.job_type,
            available_at=row.available_at,
            attempts=row.attempts,
            max_attempts=row.max_attempts,
        )
        for row in rows
    ]
