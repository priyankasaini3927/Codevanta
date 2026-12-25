from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import GitHubAppProviderError
from app.core.repository_metadata import (
    InvalidRepositoryMetadataError,
    parse_github_repository,
)
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.schemas.repository import RepositorySyncSummary
from app.services.github_api_client import GitHubApiClient
from app.services.installation_service import InstallationService

_INSTALLATION_REPOS_PATH = "/installation/repositories"
_INSTALLATION_REPOS_PARAMS = {"per_page": 100}
_ITEMS_KEY = "repositories"


class RepositoryService:
    """Owner-scoped repository catalog listing and GitHub sync.

    Sync is strictly two-phase: all GitHub fetches and validation run before
    any database mutation. Catalog writes then commit once; any write failure
    rolls the transaction back and re-raises the original exception.
    """

    def __init__(
        self,
        db: Session,
        settings: Settings,
        api_client: GitHubApiClient | None = None,
        installation_service: InstallationService | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.api_client = api_client or GitHubApiClient(settings)
        self.installation_service = installation_service or InstallationService(
            db, settings
        )

    def list_repositories(self, user: User, installation_id: int) -> list[Repository]:
        installation = self.installation_service.get_installation_for_user(
            user, installation_id
        )
        return list(
            self.db.scalars(
                select(Repository)
                .where(Repository.installation_id == installation.id)
                .order_by(Repository.full_name)
            ).all()
        )

    def sync_repositories(
        self, user: User, installation_id: int
    ) -> RepositorySyncSummary:
        # Phase A — ownership, fetch, validate. No database writes.
        installation = self.installation_service.get_installation_for_user(
            user, installation_id
        )
        raw_items = self.api_client.get_paginated_list(
            installation.installation_id,
            _INSTALLATION_REPOS_PATH,
            params=dict(_INSTALLATION_REPOS_PARAMS),
            items_key=_ITEMS_KEY,
        )
        validated = self._validate_repository_collection(raw_items)
        self._ensure_no_cross_installation_collisions(installation, validated)

        # Phase B — single transactional catalog mutation.
        try:
            summary = self._apply_sync(installation, validated)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return summary

    def _validate_repository_collection(self, items: list[object]) -> list[dict]:
        if not isinstance(items, list):
            raise GitHubAppProviderError()
        seen_ids: set[int] = set()
        validated: list[dict] = []
        for item in items:
            parsed = self._parse_repository(item)
            repo_id = parsed["id"]
            if repo_id in seen_ids:
                raise GitHubAppProviderError()
            seen_ids.add(repo_id)
            validated.append(parsed)
        return validated

    @staticmethod
    def _parse_repository(item: object) -> dict:
        try:
            return parse_github_repository(item)
        except InvalidRepositoryMetadataError:
            raise GitHubAppProviderError() from None

    def _ensure_no_cross_installation_collisions(
        self,
        installation: GitHubInstallation,
        validated: list[dict],
    ) -> None:
        if not validated:
            return
        github_ids = [repo["id"] for repo in validated]
        existing_rows = self.db.scalars(
            select(Repository).where(Repository.github_repo_id.in_(github_ids))
        ).all()
        for row in existing_rows:
            if row.installation_id != installation.id:
                raise GitHubAppProviderError()

    def _apply_sync(
        self,
        installation: GitHubInstallation,
        validated: list[dict],
    ) -> RepositorySyncSummary:
        existing_for_installation = {
            row.github_repo_id: row
            for row in self.db.scalars(
                select(Repository).where(Repository.installation_id == installation.id)
            ).all()
        }
        fetched_ids: set[int] = set()
        created = 0
        updated = 0

        for repo in validated:
            github_repo_id = repo["id"]
            fetched_ids.add(github_repo_id)
            current = existing_for_installation.get(github_repo_id)
            if current is None:
                current = self.db.scalar(
                    select(Repository).where(
                        Repository.github_repo_id == github_repo_id
                    )
                )
            if current is None:
                self.db.add(
                    Repository(
                        id=str(uuid4()),
                        installation_id=installation.id,
                        github_repo_id=github_repo_id,
                        name=repo["name"],
                        full_name=repo["full_name"],
                        repo_url=repo["html_url"],
                        default_branch=repo["default_branch"],
                        language=repo["language"],
                        is_active=True,
                    )
                )
                created += 1
            else:
                # Ownership already verified in Phase A; never transfer rows.
                if current.installation_id != installation.id:
                    raise GitHubAppProviderError()
                current.name = repo["name"]
                current.full_name = repo["full_name"]
                current.repo_url = repo["html_url"]
                current.default_branch = repo["default_branch"]
                current.language = repo["language"]
                current.is_active = True
                updated += 1

        deactivated = 0
        for github_repo_id, row in existing_for_installation.items():
            if github_repo_id not in fetched_ids and row.is_active:
                row.is_active = False
                deactivated += 1

        return RepositorySyncSummary(
            installation_id=installation.installation_id,
            fetched=len(validated),
            created=created,
            updated=updated,
            deactivated=deactivated,
        )
