"""Database-only GitHub installation lifecycle validation for API endpoints."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository


def require_active_repository_installation(
    db: Session,
    *,
    repository_id: str,
) -> str:
    """Return ``repository_id`` only when its installation is active.

    Authorization is a bounded existence-style query joining ``Repository`` to
    ``GitHubInstallation`` on the internal installation UUID and requiring both
    ``deleted_at IS NULL`` and ``suspended_at IS NULL``. It uses only the
    database: no GitHub API calls, state mutations, or session lifecycle
    operations are performed, and repository ownership is not checked here.

    A missing repository, missing associated installation, deleted installation,
    and suspended installation are deliberately indistinguishable; all raise
    ``NotFoundError``.
    """
    active_repository_id = db.scalar(
        select(Repository.id)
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
    if active_repository_id is None:
        raise NotFoundError()
    return active_repository_id


__all__ = ["require_active_repository_installation"]
