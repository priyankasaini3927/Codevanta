"""M4 GitHub installation lifecycle validation for repo snapshot sync.

This module enforces the DB-only, execution-time installation lifecycle boundary
defined by the repo snapshot sync contract. It does not call GitHub, mutate
state, or perform M3 repository ownership/eligibility validation.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.worker.errors import TerminalJobError

REPO_SNAPSHOT_ACCESS_DENIED_CODE = "repo_snapshot_access_denied"
REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE = "Repository snapshot synchronization failed."


def _access_denied() -> TerminalJobError:
    return TerminalJobError(
        REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE,
        code=REPO_SNAPSHOT_ACCESS_DENIED_CODE,
    )


def validate_repo_snapshot_installation_lifecycle_in_session(
    session: Session,
    *,
    repository_id: str,
) -> None:
    """Lifecycle predicate evaluated on an existing caller-owned session.

    Used by the public validator and by shared-session Phase 1 composition so
    the lifecycle query is never duplicated. The caller owns session cleanup.
    """
    eligible_installation_id = session.scalar(
        select(GitHubInstallation.id)
        .select_from(Repository)
        .join(
            GitHubInstallation,
            GitHubInstallation.id == Repository.installation_id,
        )
        .where(
            Repository.id == repository_id,
            GitHubInstallation.deleted_at.is_(None),
            GitHubInstallation.suspended_at.is_(None),
        )
        .limit(1)
    )
    if eligible_installation_id is None:
        raise _access_denied()


def validate_repo_snapshot_installation_lifecycle(
    *,
    session_factory: Callable[[], Session],
    repository_id: str,
) -> None:
    """Validate installation lifecycle for ``repository_id`` at execution time.

    Authorization/lifecycle is evaluated against current database state in a
    short-lived read-only session. The check passes only when:
    - the repository exists,
    - its currently associated ``GitHubInstallation`` row exists, and
    - ``GitHubInstallation.deleted_at IS NULL`` and
      ``GitHubInstallation.suspended_at IS NULL``.

    Missing repository, missing associated installation, deleted installation, or
    suspended installation all fail closed with the same safe terminal
    ``repo_snapshot_access_denied`` error. M3 ownership/eligibility checks are
    intentionally not performed here.
    """
    session = session_factory()
    try:
        validate_repo_snapshot_installation_lifecycle_in_session(
            session,
            repository_id=repository_id,
        )
    finally:
        try:
            session.rollback()
        finally:
            session.close()
