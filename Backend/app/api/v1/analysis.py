"""Authenticated API endpoint for enqueueing ``analysis_run`` jobs.

This module only validates the request contract, authorizes the target
repository, checks the installation lifecycle, and inserts one durable queued
job. It never executes analysis, retrieves repository files, calls GitHub, or
invokes worker handlers.
"""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models.user import User
from app.schemas.analysis import (
    AnalysisJobEnqueueResponse,
    AnalysisRunRequest,
    to_analysis_job_enqueue_response,
)
from app.schemas.common import APIResponse
from app.services.job_enqueue_service import enqueue_executable_job
from app.services.repository_access_service import require_repository_access
from app.services.repository_installation_service import (
    require_active_repository_installation,
)

router = APIRouter(prefix="/analysis")

_DEFAULT_MAX_ATTEMPTS = 3


def get_analysis_run_max_attempts() -> int:
    """Return the attempt budget for newly enqueued ``analysis_run`` jobs."""
    return _DEFAULT_MAX_ATTEMPTS


def get_analysis_run_enqueue_key() -> str:
    """Return a fresh namespaced enqueue key for one ``analysis_run`` request.

    Deterministic idempotency is intentionally deferred to M8; M7 uses a unique
    key per request so ``enqueue_executable_job``'s required key does not
    preempt the M8 idempotency contract.
    """
    return f"analysis-run:{uuid4()}"


@router.post("/runs", response_model=APIResponse[AnalysisJobEnqueueResponse])
def enqueue_analysis_run(
    payload: AnalysisRunRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    max_attempts: int = Depends(get_analysis_run_max_attempts),
    enqueue_key: str = Depends(get_analysis_run_enqueue_key),
) -> APIResponse[AnalysisJobEnqueueResponse]:
    """Authorize the target and enqueue one ``analysis_run`` job."""

    try:
        require_repository_access(
            db,
            user=user,
            repository_id=payload.repository_id,
        )
        require_active_repository_installation(
            db,
            repository_id=payload.repository_id,
        )

        job = enqueue_executable_job(
            db,
            "analysis_run",
            {
                "repository_id": payload.repository_id,
                "user_id": user.id,
                "commit_sha": payload.commit_sha,
            },
            enqueue_key,
            max_attempts,
        )
        response = to_analysis_job_enqueue_response(job)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return APIResponse.ok(data=response)
