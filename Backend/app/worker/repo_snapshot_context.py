"""P3 Phase 1: shared-session M3/M4 validation and detached context capture.

Runs M3 ownership validation, then M4 installation lifecycle validation, then
captures the six detached-safe scalars used by the DB-free Phase 2 retrieval
entry point. No GitHub HTTP, writes, commits, or ORM instances escape this
short-lived read-only session.

Transaction isolation: the application does not explicitly configure a database
isolation level. On MySQL, the default REPEATABLE-READ (verified in
``tests/test_job_enqueue_mysql.py``) gives all plain SELECTs in one transaction
a consistent read view; no cross-engine consistent-snapshot guarantee is
asserted here. All queries in this phase are plain SELECTs on one session.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.services.repository_code_service import RepositoryRetrievalContext
from app.worker.errors import TerminalJobError
from app.worker.repo_snapshot_installation_lifecycle import (
    validate_repo_snapshot_installation_lifecycle_in_session,
)
from app.worker.repo_snapshot_ownership import (
    REPO_SNAPSHOT_ACCESS_DENIED_CODE,
    REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE,
    validate_repo_snapshot_ownership_in_session,
)


def _access_denied() -> TerminalJobError:
    return TerminalJobError(
        REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE,
        code=REPO_SNAPSHOT_ACCESS_DENIED_CODE,
    )


def capture_repository_retrieval_context(
    *,
    session_factory: Callable[[], Session],
    repository_id: str,
    user_id: str,
) -> RepositoryRetrievalContext:
    """Validate M3 then M4 in one read transaction and capture retrieval scalars."""
    session = session_factory()
    try:
        validate_repo_snapshot_ownership_in_session(
            session,
            repository_id=repository_id,
            user_id=user_id,
        )
        validate_repo_snapshot_installation_lifecycle_in_session(
            session,
            repository_id=repository_id,
        )
        row = session.execute(
            select(
                GitHubInstallation.installation_id,
                Repository.id,
                Repository.github_repo_id,
                Repository.name,
                Repository.full_name,
                Repository.default_branch,
            )
            .select_from(Repository)
            .join(
                GitHubInstallation,
                GitHubInstallation.id == Repository.installation_id,
            )
            .where(Repository.id == repository_id)
            .limit(1)
        ).first()
        if row is None:
            raise _access_denied()

        (
            installation_api_id,
            captured_repository_id,
            github_repo_id,
            repository_name,
            repository_full_name,
            default_branch,
        ) = row
        return RepositoryRetrievalContext(
            installation_api_id=installation_api_id,
            repository_id=captured_repository_id,
            github_repo_id=github_repo_id,
            repository_name=repository_name,
            repository_full_name=repository_full_name,
            default_branch=default_branch,
        )
    finally:
        try:
            session.rollback()
        finally:
            session.close()
