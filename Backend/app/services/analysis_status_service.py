"""Status mapping and owner-scoped lookup for the Day 9 analysis status response.

M2 provides the pure ``jobs.status`` -> ``AnalysisRunStatus`` mapping.
M3 adds a database-only, owner-scoped lookup for one ``AnalysisRun`` and its
associated executable ``analysis_run`` ``Job``; it never calls GitHub or any
other external service.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
)
from app.models.analysis_run import AnalysisRun
from app.models.job import Job
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.analysis import AnalysisRunStatus, AnalysisRunStatusResponse

ANALYSIS_RUN_STATUS_QUEUED: AnalysisRunStatus = "queued"
ANALYSIS_RUN_STATUS_SUCCEEDED: AnalysisRunStatus = "succeeded"
ANALYSIS_RUN_STATUS_FAILED: AnalysisRunStatus = "failed"

_JOB_STATUS_TO_ANALYSIS_STATUS: dict[str, AnalysisRunStatus] = {
    JOB_STATUS_QUEUED: ANALYSIS_RUN_STATUS_QUEUED,
    JOB_STATUS_RUNNING: ANALYSIS_RUN_STATUS_QUEUED,
    JOB_STATUS_FAILED: ANALYSIS_RUN_STATUS_QUEUED,
    JOB_STATUS_SUCCEEDED: ANALYSIS_RUN_STATUS_SUCCEEDED,
    JOB_STATUS_CANCELLED: ANALYSIS_RUN_STATUS_FAILED,
    JOB_STATUS_EXHAUSTED: ANALYSIS_RUN_STATUS_FAILED,
}


def map_job_status_to_analysis_run_status(job_status: str) -> AnalysisRunStatus:
    """Return the public analysis-run status for one executable job status.

    ``failed`` is retryable and therefore remains ``queued``; ``cancelled`` and
    ``exhausted`` are terminal negative outcomes mapped to ``failed``. Any
    unknown or unsupported status (including legacy marker ``completed``) fails
    closed with ``ValueError`` instead of silently defaulting to ``queued``.
    """

    try:
        return _JOB_STATUS_TO_ANALYSIS_STATUS[job_status]
    except (KeyError, TypeError) as exc:
        raise ValueError("unsupported executable job status") from exc


_ANALYSIS_RUN_JOB_TYPE = "analysis_run"


def get_accessible_analysis_run_and_job(
    db: Session,
    *,
    user: User,
    job_id: str,
) -> tuple[AnalysisRun, Job] | None:
    """Return ``(AnalysisRun, Job)`` when ``user`` has access to its repository.

    Database-only lookup joining ``AnalysisRun`` -> ``Repository`` ->
    ``UserInstallationAccess`` (filtered by ``user.id``) and ``AnalysisRun.job_id``
    -> ``Job.id``, requiring an executable ``analysis_run`` job. Missing records,
    inaccessible records, null ``job_id`` rows, and unrelated job types are all
    indistinguishable ``None`` results. Never calls GitHub or another service.
    """

    row = db.execute(
        select(AnalysisRun, Job)
        .join(Repository, AnalysisRun.repository_id == Repository.id)
        .join(
            UserInstallationAccess,
            UserInstallationAccess.installation_id == Repository.installation_id,
        )
        .join(Job, AnalysisRun.job_id == Job.id)
        .where(
            AnalysisRun.job_id == job_id,
            UserInstallationAccess.user_id == user.id,
            Job.job_kind == JOB_KIND_EXECUTABLE,
            Job.job_type == _ANALYSIS_RUN_JOB_TYPE,
        )
        .limit(1)
    ).first()
    if row is None:
        return None
    analysis_run, job = row
    return analysis_run, job


def build_analysis_run_status_response(
    analysis_run: AnalysisRun,
    job: Job,
) -> AnalysisRunStatusResponse:
    """Build the analysis status response from its persisted records."""

    return AnalysisRunStatusResponse(
        job_id=job.id,
        repository_id=analysis_run.repository_id,
        commit_sha=analysis_run.commit_sha,
        job_status=job.status,
        analysis_status=map_job_status_to_analysis_run_status(job.status),
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        created_at=analysis_run.created_at,
        started_at=analysis_run.started_at,
        completed_at=analysis_run.completed_at,
    )
