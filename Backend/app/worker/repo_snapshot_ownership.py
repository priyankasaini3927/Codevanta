"""M3 repository ownership and eligibility validation for repo snapshot sync.

This module enforces the DB-only, execution-time ownership boundary defined by
the repo snapshot sync contract. It does not call GitHub, mutate state, or
perform installation lifecycle validation (M4).
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.worker.errors import TerminalJobError

REPO_SNAPSHOT_ACCESS_DENIED_CODE = "repo_snapshot_access_denied"
REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE = "Repository snapshot synchronization failed."


def _access_denied() -> TerminalJobError:
    return TerminalJobError(
        REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE,
        code=REPO_SNAPSHOT_ACCESS_DENIED_CODE,
    )


def validate_repo_snapshot_ownership_in_session(
    session: Session,
    *,
    repository_id: str,
    user_id: str,
) -> None:
    """Ownership predicate evaluated on an existing caller-owned session.

    Used by the public validator and by shared-session Phase 1 composition so
    the ownership query is never duplicated. The caller owns session cleanup.
    """
    authorized_repository_id = session.scalar(
        select(Repository.id)
        .join(
            UserInstallationAccess,
            UserInstallationAccess.installation_id == Repository.installation_id,
        )
        .join(User, User.id == UserInstallationAccess.user_id)
        .where(
            Repository.id == repository_id,
            Repository.is_active.is_(True),
            UserInstallationAccess.user_id == user_id,
        )
        .limit(1)
    )
    if authorized_repository_id is None:
        raise _access_denied()


def validate_repo_snapshot_ownership(
    *,
    session_factory: Callable[[], Session],
    repository_id: str,
    user_id: str,
) -> None:
    """Validate that ``user_id`` may sync ``repository_id`` at execution time.

    Authorization is evaluated against current database state in a short-lived
    read-only session. The check passes only when:
    - the repository exists,
    - ``Repository.is_active`` is TRUE,
    - a ``User`` row exists for ``user_id``, and
    - a ``UserInstallationAccess`` row links ``user_id`` to the repository's
      current installation.

    Missing/inactive repository, missing user, or missing access association all
    fail closed with the same safe terminal ``repo_snapshot_access_denied``
    error. Installation lifecycle (``deleted_at``/``suspended_at``) is M4 and is
    intentionally not checked here.
    """
    session = session_factory()
    try:
        validate_repo_snapshot_ownership_in_session(
            session,
            repository_id=repository_id,
            user_id=user_id,
        )
    finally:
        session.rollback()
        session.close()
