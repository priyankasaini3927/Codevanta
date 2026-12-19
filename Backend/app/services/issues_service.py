
from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import GitHubAppProviderError
from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.issues import (
    AIFindingResponse,
    GitHubIssueAssignee,
    GitHubIssueResponse,
    IssueRepositoryInfo,
    IssuesDashboardResponse,
    IssuesDashboardSummary,
)
from app.services.github_api_client import GitHubApiClient


_GITHUB_ISSUES_PARAMS = {
    "state": "all",
    "per_page": 100,
}


class IssuesService:
    """Retrieve owner-scoped CodeVanta findings and GitHub Issues."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        api_client: GitHubApiClient | None = None,
    ) -> None:
        self.db = db
        self.api_client = api_client or GitHubApiClient(settings)

    def get_dashboard(self, user: User) -> IssuesDashboardResponse:
        findings = self._get_ai_findings(user)
        github_issues = self._get_github_issues(user)

        summary = IssuesDashboardSummary(
            total=len(findings) + len(github_issues),
            ai_findings=len(findings),
            github_issues=len(github_issues),
            open_ai_findings=sum(
                finding.status == "open" for finding in findings
            ),
            high_severity_findings=sum(
                finding.severity == "high" for finding in findings
            ),
            open_github_issues=sum(
                issue.state == "open" for issue in github_issues
            ),
            closed_github_issues=sum(
                issue.state == "closed" for issue in github_issues
            ),
        )

        return IssuesDashboardResponse(
            summary=summary,
            findings=findings,
            github_issues=github_issues,
        )

    def _get_ai_findings(
        self,
        user: User,
    ) -> list[AIFindingResponse]:
        rows = self.db.execute(
            select(Finding, Repository, AnalysisRun)
            .join(
                Repository,
                Finding.repository_id == Repository.id,
            )
            .join(
                AnalysisRun,
                Finding.analysis_id == AnalysisRun.id,
            )
            .join(
                GitHubInstallation,
                Repository.installation_id == GitHubInstallation.id,
            )
            .join(
                UserInstallationAccess,
                UserInstallationAccess.installation_id
                == GitHubInstallation.id,
            )
            .where(
                UserInstallationAccess.user_id == user.id,
                Repository.is_active.is_(True),
                GitHubInstallation.deleted_at.is_(None),
                GitHubInstallation.suspended_at.is_(None),
            )
            .order_by(Finding.created_at.desc())
        ).all()

        results: list[AIFindingResponse] = []

        for finding, repository, analysis in rows:
            results.append(
                AIFindingResponse(
                    id=finding.id,
                    analysis_id=finding.analysis_id,
                    rule_id=finding.rule_id,
                    title=finding.title,
                    description=finding.description,
                    severity=finding.severity,
                    category=finding.category,
                    file_path=finding.file_path,
                    line_number=finding.line_number,
                    status=finding.status,
                    created_at=finding.created_at,
                    repository=IssueRepositoryInfo(
                        repository_id=repository.id,
                        repository_name=repository.name,
                        repository_full_name=repository.full_name,
                        repository_url=repository.repo_url,
                    ),
                    commit_sha=analysis.commit_sha,
                )
            )

        return results

    def _get_github_issues(
        self,
        user: User,
    ) -> list[GitHubIssueResponse]:
        repositories = self.db.execute(
            select(Repository, GitHubInstallation)
            .join(
                GitHubInstallation,
                Repository.installation_id == GitHubInstallation.id,
            )
            .join(
                UserInstallationAccess,
                UserInstallationAccess.installation_id
                == GitHubInstallation.id,
            )
            .where(
                UserInstallationAccess.user_id == user.id,
                Repository.is_active.is_(True),
                GitHubInstallation.deleted_at.is_(None),
                GitHubInstallation.suspended_at.is_(None),
            )
            .order_by(Repository.full_name)
        ).all()

        results: list[GitHubIssueResponse] = []

        for repository, installation in repositories:
            owner, repo_name = self._split_full_name(repository.full_name)

            raw_issues = self.api_client.get_paginated_list(
                installation.installation_id,
                f"/repos/{owner}/{repo_name}/issues",
                params=dict(_GITHUB_ISSUES_PARAMS),
            )

            if not isinstance(raw_issues, list):
                raise GitHubAppProviderError()

            repository_info = IssueRepositoryInfo(
                repository_id=repository.id,
                repository_name=repository.name,
                repository_full_name=repository.full_name,
                repository_url=repository.repo_url,
            )

            for raw_issue in raw_issues:
                if not isinstance(raw_issue, dict):
                    raise GitHubAppProviderError()

                # GitHub's Issues API also returns pull requests.
                if "pull_request" in raw_issue:
                    continue

                results.append(
                    self._parse_github_issue(
                        raw_issue,
                        repository_info,
                    )
                )

        return sorted(
            results,
            key=lambda issue: issue.created_at,
            reverse=True,
        )

    @staticmethod
    def _split_full_name(full_name: str) -> tuple[str, str]:
        parts = full_name.split("/")

        if (
            len(parts) != 2
            or not parts[0].strip()
            or not parts[1].strip()
        ):
            raise GitHubAppProviderError()

        return parts[0], parts[1]

    @staticmethod
    def _parse_github_issue(
        raw_issue: dict[str, Any],
        repository: IssueRepositoryInfo,
    ) -> GitHubIssueResponse:
        try:
            raw_labels = raw_issue.get("labels", [])
            raw_assignees = raw_issue.get("assignees", [])

            if not isinstance(raw_labels, list):
                raise GitHubAppProviderError()

            if not isinstance(raw_assignees, list):
                raise GitHubAppProviderError()

            labels = [
                label["name"]
                for label in raw_labels
                if isinstance(label, dict)
                and isinstance(label.get("name"), str)
            ]

            assignees = [
                GitHubIssueAssignee(
                    login=assignee["login"],
                    avatar_url=assignee.get("avatar_url"),
                    html_url=assignee.get("html_url"),
                )
                for assignee in raw_assignees
                if isinstance(assignee, dict)
                and isinstance(assignee.get("login"), str)
            ]

            return GitHubIssueResponse(
                id=raw_issue["id"],
                number=raw_issue["number"],
                title=raw_issue["title"],
                body=raw_issue.get("body"),
                state=raw_issue["state"],
                state_reason=raw_issue.get("state_reason"),
                html_url=raw_issue["html_url"],
                comments=raw_issue.get("comments", 0),
                labels=labels,
                assignees=assignees,
                created_at=raw_issue["created_at"],
                updated_at=raw_issue["updated_at"],
                closed_at=raw_issue.get("closed_at"),
                repository=repository,
            )

        except (KeyError, TypeError, ValueError, ValidationError):
            raise GitHubAppProviderError() from None
