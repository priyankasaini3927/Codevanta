"""Authenticated API endpoints for ``analysis_run`` enqueue and status lookup.

This module validates the enqueue request contract, authorizes the target
repository, checks the installation lifecycle, orchestrates one durable queued
job and its AnalysisRun row, and exposes the persisted status of one owned
analysis run. It never executes analysis, retrieves repository files, calls
GitHub, or invokes worker handlers.
"""

from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models.user import User
from app.schemas.analysis import (
    AnalysisJobEnqueueResponse,
    AnalysisRunRequest,
    AnalysisRunStatusResponse,
    canonical_json,
    to_analysis_job_enqueue_response,
)
from app.schemas.common import APIResponse
from app.services.analysis_run_enqueue_service import (
    enqueue_analysis_run as enqueue_analysis_run_service,
)
from app.services.analysis_status_service import (
    build_analysis_run_status_response,
    get_accessible_analysis_run_and_job,
)
from app.services.repository_access_service import require_repository_access
from app.services.repository_installation_service import (
    require_active_repository_installation,
)

router = APIRouter(prefix="/analysis")

_DEFAULT_MAX_ATTEMPTS = 3
ANALYSIS_RUN_IDEMPOTENCY_NAMESPACE = "analysis-run"


def get_analysis_run_max_attempts() -> int:
    """Return the attempt budget for newly enqueued ``analysis_run`` jobs."""
    return _DEFAULT_MAX_ATTEMPTS


def build_analysis_run_idempotency_key(
    *,
    user_id: str,
    repository_id: str,
    commit_sha: str,
) -> str:
    """Return the stable namespaced key for one authenticated analysis identity.

    The identity tuple uses the authenticated ``user_id``, the validated
    lowercase ``repository_id``, and the normalized lowercase ``commit_sha``.
    Hashing its canonical JSON representation produces a fixed-length lowercase
    hex value (76 characters total, well below ``MAX_IDEMPOTENCY_KEY_LENGTH`` =
    255) with no delimiter ambiguity or process-local state, so identical
    identities resolve to the same key across requests and restarts.
    """
    identity = canonical_json([user_id, repository_id, commit_sha])
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"{ANALYSIS_RUN_IDEMPOTENCY_NAMESPACE}:{digest}"


@router.post("/runs", response_model=APIResponse[AnalysisJobEnqueueResponse])
def enqueue_analysis_run(
    payload: AnalysisRunRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    max_attempts: int = Depends(get_analysis_run_max_attempts),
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

        enqueue_key = build_analysis_run_idempotency_key(
            user_id=user.id,
            repository_id=payload.repository_id,
            commit_sha=payload.commit_sha,
        )
        job = enqueue_analysis_run_service(
            db,
            repository_id=payload.repository_id,
            user_id=user.id,
            commit_sha=payload.commit_sha,
            idempotency_key=enqueue_key,
            max_attempts=max_attempts,
        )
        response = to_analysis_job_enqueue_response(job)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return APIResponse.ok(data=response)


class _AnalysisStatusLookupMissPlaceholder(RuntimeError):
    """Temporary internal placeholder for a missing or inaccessible status lookup.

    M8 owns the final missing-record / indistinguishable not-found HTTP error
    contract. This placeholder intentionally avoids inventing that behavior in
    M4; the status endpoint does not duplicate authorization or mapping logic.
    """


@router.get("/runs/{job_id}", response_model=APIResponse[AnalysisRunStatusResponse])
def get_analysis_run_status(
    job_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> APIResponse[AnalysisRunStatusResponse]:
    """Return the persisted status of one accessible ``analysis_run`` job."""

    found = get_accessible_analysis_run_and_job(db, user=user, job_id=job_id)
    if found is None:
        # M8 replaces this internal placeholder with the final HTTP error.
        raise _AnalysisStatusLookupMissPlaceholder(job_id)
    analysis_run, job = found
    response = build_analysis_run_status_response(analysis_run, job)
    return APIResponse.ok(data=response)
