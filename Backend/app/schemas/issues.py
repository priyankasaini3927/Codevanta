
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class IssueRepositoryInfo(BaseModel):
    """Repository information associated with an issue."""

    repository_id: str
    repository_name: str
    repository_full_name: str
    repository_url: str


class AIFindingResponse(BaseModel):
    """A finding produced by CodeVanta's code analysis pipeline."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    analysis_id: str
    rule_id: str
    title: str
    description: str
    severity: Literal["info", "low", "medium", "high"]
    category: str
    file_path: str
    line_number: int | None
    status: str
    created_at: datetime

    source: Literal["codevanta_ai"] = "codevanta_ai"
    repository: IssueRepositoryInfo
    commit_sha: str


class GitHubIssueAssignee(BaseModel):
    """Public GitHub account information for an issue assignee."""

    login: str
    avatar_url: str | None = None
    html_url: str | None = None


class GitHubIssueResponse(BaseModel):
    """An actual issue retrieved from the GitHub Issues API."""

    id: int
    number: int
    title: str
    body: str | None = None
    state: Literal["open", "closed"]
    state_reason: str | None = None
    html_url: str
    comments: int = 0

    labels: list[str] = Field(default_factory=list)
    assignees: list[GitHubIssueAssignee] = Field(default_factory=list)

    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None = None

    source: Literal["github"] = "github"
    repository: IssueRepositoryInfo


class IssuesDashboardSummary(BaseModel):
    """Combined statistics for both issue sources."""

    total: int
    ai_findings: int
    github_issues: int

    open_ai_findings: int
    high_severity_findings: int

    open_github_issues: int
    closed_github_issues: int


class IssuesDashboardResponse(BaseModel):
    """Combined CodeVanta findings and actual GitHub issues."""

    summary: IssuesDashboardSummary
    findings: list[AIFindingResponse]
    github_issues: list[GitHubIssueResponse]
