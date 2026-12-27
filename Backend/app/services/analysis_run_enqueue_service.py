"""Caller-owned orchestration for enqueueing analysis_run jobs (Day 8 / M4).

This service coordinates two existing domain concerns in one caller-owned
transaction:

1. enqueue the executable ``analysis_run`` Job through
   ``app.services.job_enqueue_service.enqueue_executable_job`` (unchanged), and
2. ensure the corresponding ``AnalysisRun`` row exists when ADR-008 permits it.

It does not execute analysis, does not call GitHub/AI providers, does not
create worker sessions, and never commits/rolls back/closes the caller's
session.
"""

from __future__ import annotations

import re
import sqlite3
from uuid import uuid4

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AnalysisRunEnqueueInvariantError,
    JobEnqueueValidationError,
)
from app.core.job_lifecycle import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    can_automatically_retry,
    is_terminal_executable_status,
)
from app.models.analysis_run import AnalysisRun
from app.models.job import Job
from app.services.job_enqueue_service import enqueue_executable_job

ANALYSIS_RUN_STATUS_QUEUED = "queued"
ANALYSIS_RUN_STATUS_SUCCEEDED = "succeeded"
ANALYSIS_RUN_STATUS_FAILED = "failed"
ANALYSIS_RUN_TRIGGER_MANUAL = "manual"
_ALLOWED_ANALYSIS_RUN_STATUSES = frozenset(
    {
        ANALYSIS_RUN_STATUS_QUEUED,
        ANALYSIS_RUN_STATUS_SUCCEEDED,
        ANALYSIS_RUN_STATUS_FAILED,
    }
)
_ALLOWED_TRIGGER_TYPES = frozenset({ANALYSIS_RUN_TRIGGER_MANUAL})

_JOB_ID_CONSTRAINT = "uq_analysis_runs_job_id"
_SQLITE_JOB_ID_UNIQUE_MESSAGE = "UNIQUE constraint failed: analysis_runs.job_id"
_MYSQL_DUP_ENTRY_ERRNO = 1062
_MYSQL_JOB_ID_KEY_PATTERN = re.compile(
    rf"\bfor key\s+['\"]?(?:analysis_runs\.)?{_JOB_ID_CONSTRAINT}['\"]?(?=$|[\s,;])"
)


def enqueue_analysis_run(
    db: Session,
    *,
    repository_id: str,
    user_id: str,
    commit_sha: str,
    idempotency_key: str,
    max_attempts: int,
    trigger_type: str = ANALYSIS_RUN_TRIGGER_MANUAL,
) -> Job:
    """Enqueue an analysis_run Job and ensure its AnalysisRun row.

    Transaction ownership: caller owns ``db``. This function never commits,
    rolls back, or closes the session. It uses a SAVEPOINT only for the
    AnalysisRun insert-if-absent race. Unexpected errors propagate so the
    caller can roll back the outer transaction.
    """

    with db.no_autoflush:
        normalised_trigger_type = _validate_trigger_type(trigger_type)
        job = enqueue_executable_job(
            db,
            "analysis_run",
            {
                "repository_id": repository_id,
                "user_id": user_id,
                "commit_sha": commit_sha,
            },
            idempotency_key,
            max_attempts,
        )
        _ensure_analysis_run_for_job(
            db,
            job=job,
            repository_id=repository_id,
            commit_sha=commit_sha,
            trigger_type=normalised_trigger_type,
        )
        return job


def _ensure_analysis_run_for_job(
    db: Session,
    *,
    job: Job,
    repository_id: str,
    commit_sha: str,
    trigger_type: str,
) -> AnalysisRun | None:
    existing = _load_analysis_run_by_job_id(db, job.id)
    if existing is not None:
        _validate_existing_analysis_run(
            existing,
            job_id=job.id,
            repository_id=repository_id,
            commit_sha=commit_sha,
        )
        return existing

    if not _should_create_queued_analysis_run(job):
        return None

    try:
        return _insert_queued_analysis_run(
            db,
            job_id=job.id,
            repository_id=repository_id,
            commit_sha=commit_sha,
            trigger_type=trigger_type,
        )
    except IntegrityError as exc:
        if not _is_analysis_run_job_id_conflict(exc, db):
            raise
        winner = _load_analysis_run_by_job_id(db, job.id, for_update=True)
        if winner is None:
            raise AnalysisRunEnqueueInvariantError() from None
        _validate_existing_analysis_run(
            winner,
            job_id=job.id,
            repository_id=repository_id,
            commit_sha=commit_sha,
        )
        return winner


def _should_create_queued_analysis_run(job: Job) -> bool:
    status = job.status
    if status in {JOB_STATUS_QUEUED, JOB_STATUS_RUNNING}:
        return True
    if is_terminal_executable_status(status) or status == JOB_STATUS_CANCELLED:
        return False
    if status == JOB_STATUS_FAILED:
        return can_automatically_retry(job.attempts, job.max_attempts)
    return False


def _insert_queued_analysis_run(
    db: Session,
    *,
    job_id: str,
    repository_id: str,
    commit_sha: str,
    trigger_type: str,
) -> AnalysisRun:
    values = {
        "id": str(uuid4()),
        "job_id": job_id,
        "repository_id": repository_id,
        "commit_sha": commit_sha,
        "status": ANALYSIS_RUN_STATUS_QUEUED,
        "trigger_type": trigger_type,
        "started_at": None,
        "completed_at": None,
        "error_message": None,
    }
    connection = db.connection()
    with connection.begin_nested():
        connection.execute(insert(AnalysisRun.__table__).values(**values))

    created = db.get(AnalysisRun, values["id"])
    if created is None:
        created = db.scalar(
            select(AnalysisRun)
            .where(AnalysisRun.id == values["id"])
            .execution_options(populate_existing=True)
        )
    if created is None:
        raise AnalysisRunEnqueueInvariantError()
    return created


def _load_analysis_run_by_job_id(
    db: Session,
    job_id: str,
    *,
    for_update: bool = False,
) -> AnalysisRun | None:
    statement = (
        select(AnalysisRun)
        .where(AnalysisRun.job_id == job_id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _validate_existing_analysis_run(
    existing: AnalysisRun,
    *,
    job_id: str,
    repository_id: str,
    commit_sha: str,
) -> None:
    if existing.job_id != job_id:
        raise AnalysisRunEnqueueInvariantError()
    if existing.repository_id != repository_id or existing.commit_sha != commit_sha:
        raise AnalysisRunEnqueueInvariantError()
    if existing.status not in _ALLOWED_ANALYSIS_RUN_STATUSES:
        raise AnalysisRunEnqueueInvariantError()
    # Valid queued/terminal rows are preserved unchanged (no overwrite).


def _validate_trigger_type(trigger_type: object) -> str:
    if not isinstance(trigger_type, str) or trigger_type not in _ALLOWED_TRIGGER_TYPES:
        raise JobEnqueueValidationError("Analysis run trigger type is invalid.")
    return trigger_type


def _is_analysis_run_job_id_conflict(exc: IntegrityError, db: Session) -> bool:
    """Identify only the exact ``uq_analysis_runs_job_id`` uniqueness violation."""

    try:
        dialect = db.get_bind().dialect.name
    except Exception:  # noqa: BLE001 - unknown dialect means unknown constraint
        return False
    original = exc.orig
    args = getattr(original, "args", ())
    if dialect in {"mysql", "mariadb"}:
        return (
            len(args) >= 2
            and args[0] == _MYSQL_DUP_ENTRY_ERRNO
            and isinstance(args[1], str)
            and _MYSQL_JOB_ID_KEY_PATTERN.search(args[1]) is not None
        )
    if dialect == "sqlite":
        return (
            isinstance(original, sqlite3.IntegrityError)
            and len(args) == 1
            and args[0] == _SQLITE_JOB_ID_UNIQUE_MESSAGE
        )
    return False


__all__ = [
    "ANALYSIS_RUN_STATUS_FAILED",
    "ANALYSIS_RUN_STATUS_QUEUED",
    "ANALYSIS_RUN_STATUS_SUCCEEDED",
    "ANALYSIS_RUN_TRIGGER_MANUAL",
    "enqueue_analysis_run",
]
