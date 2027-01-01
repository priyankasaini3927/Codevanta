from __future__ import annotations

from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import GitHubAppProviderError
from app.core.logging import get_logger
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.pull_requests import (
    GitHubPullRequestAuthor,
    GitHubPullRequestResponse,
    PullRequestRepositoryInfo,
    PullRequestsDashboardResponse,
)
from app.services.github_api_client import GitHubApiClient

logger = get_logger(__name__)

_PULL_REQUESTS_PARAMS = {"state": "all", "per_page": 100}


class PullRequestService:
    """Read-only GitHub pull request dashboard for an authenticated user."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        api_client: GitHubApiClient | None = None,
    ) -> None:
        self.db = db
        self.api_client = api_client or GitHubApiClient(settings)

    def get_dashboard(self, user: User) -> PullRequestsDashboardResponse:
        accessible_repositories = self.db.execute(
            select(Repository, GitHubInstallation)
            .join(
                UserInstallationAccess,
                UserInstallationAccess.installation_id == Repository.installation_id,
            )
            .join(
                GitHubInstallation,
                GitHubInstallation.id == Repository.installation_id,
            )
            .where(
                UserInstallationAccess.user_id == user.id,
                Repository.is_active.is_(True),
                GitHubInstallation.deleted_at.is_(None),
                GitHubInstallation.suspended_at.is_(None),
            )
            .order_by(Repository.full_name)
        ).all()

        pull_requests: list[GitHubPullRequestResponse] = []
        failed_repositories: list[str] = []

        for repository, installation in accessible_repositories:
            path = f"/repos/{quote(repository.full_name, safe='/')}/pulls"

            try:
                raw_pull_requests = self.api_client.get_paginated_list(
                    installation.installation_id,
                    path,
                    params=dict(_PULL_REQUESTS_PARAMS),
                )
            except GitHubAppProviderError as exc:
                failed_repositories.append(repository.full_name)
                logger.warning(
                    "Skipping pull request fetch for repository %s (%s)",
                    repository.full_name,
                    type(exc).__name__,
                )
                continue

            repository_has_malformed_records = False

            for raw_pull_request in raw_pull_requests:
                try:
                    pull_requests.append(
                        self._parse_pull_request(raw_pull_request, repository)
                    )
                except GitHubAppProviderError as exc:
                    repository_has_malformed_records = True
                    logger.warning(
                        "Skipping malformed pull request from repository %s (%s)",
                        repository.full_name,
                        type(exc).__name__,
                    )

            if repository_has_malformed_records:
                failed_repositories.append(repository.full_name)

        pull_requests.sort(
            key=lambda pr: pr.updated_at,
            reverse=True,
        )

        return PullRequestsDashboardResponse(
            total=len(pull_requests),
            open=sum(pr.state == "open" for pr in pull_requests),
            merged=sum(pr.state == "merged" for pr in pull_requests),
            closed=sum(pr.state == "closed" for pr in pull_requests),
            has_partial_failures=bool(failed_repositories),
            failed_repositories=failed_repositories,
            pull_requests=pull_requests,
        )

    @staticmethod
    def _parse_pull_request(
        item: object,
        repository: Repository,
    ) -> GitHubPullRequestResponse:
        if not isinstance(item, dict):
            raise GitHubAppProviderError()

        author = item.get("user")
        head = item.get("head")
        base = item.get("base")

        if not all(isinstance(value, dict) for value in (author, head, base)):
            raise GitHubAppProviderError()

        login = author.get("login")
        source_branch = head.get("ref")
        target_branch = base.get("ref")

        if not all(
            isinstance(value, str) and value.strip()
            for value in (login, source_branch, target_branch)
        ):
            raise GitHubAppProviderError()

        merged_at = item.get("merged_at")
        raw_state = item.get("state")

        if raw_state == "open":
            state = "open"
        elif raw_state == "closed" and merged_at is not None:
            state = "merged"
        elif raw_state == "closed":
            state = "closed"
        else:
            raise GitHubAppProviderError()

        try:
            return GitHubPullRequestResponse(
                id=item["id"],
                number=item["number"],
                title=item["title"],
                body=item.get("body"),
                state=state,
                draft=item.get("draft", False),
                html_url=item["html_url"],
                author=GitHubPullRequestAuthor(
                    login=login,
                    avatar_url=author.get("avatar_url"),
                    html_url=author.get("html_url"),
                ),
                source_branch=source_branch,
                target_branch=target_branch,
                created_at=item["created_at"],
                updated_at=item["updated_at"],
                closed_at=item.get("closed_at"),
                merged_at=merged_at,
                repository=PullRequestRepositoryInfo(
                    repository_id=repository.id,
                    repository_name=repository.name,
                    repository_full_name=repository.full_name,
                    repository_url=repository.repo_url,
                ),
            )
        except (KeyError, TypeError, ValueError):
            raise GitHubAppProviderError() from None
