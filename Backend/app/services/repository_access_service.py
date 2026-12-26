"""Database-only repository ownership authorization for API endpoints."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess


def require_repository_access(
    db: Session,
    *,
    user: User,
    repository_id: str,
) -> str:
    """Return ``repository_id`` only when ``user`` has installation access to it.

    Authorization is a bounded existence-style query joining ``Repository`` to
    ``UserInstallationAccess`` on the internal installation UUID and filtering
    by both ``Repository.id`` and ``UserInstallationAccess.user_id``. It uses
    only the database: no GitHub API calls, installation lifecycle checks, or
    worker ownership rules are applied here.

    A missing repository and a missing access association are deliberately
    indistinguishable; both raise ``NotFoundError``.
    """
    accessible_repository_id = db.scalar(
        select(Repository.id)
        .join(
            UserInstallationAccess,
            UserInstallationAccess.installation_id == Repository.installation_id,
        )
        .where(
            Repository.id == repository_id,
            UserInstallationAccess.user_id == user.id,
        )
        .limit(1)
    )
    if accessible_repository_id is None:
        raise NotFoundError()
    return accessible_repository_id


__all__ = ["require_repository_access"]
