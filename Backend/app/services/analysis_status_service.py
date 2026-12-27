"""Pure status mapping for the Day 9 analysis status response (M2).

Maps an executable ``jobs.status`` into the closed ``AnalysisRunStatus``
contract defined by ``app.schemas.analysis``. This module has no database,
session, or I/O dependencies and owns no transaction or query logic.
"""

from __future__ import annotations

from app.core.job_lifecycle import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
)
from app.schemas.analysis import AnalysisRunStatus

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
