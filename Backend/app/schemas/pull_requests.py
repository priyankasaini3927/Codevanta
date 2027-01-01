from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class PullRequestRepositoryInfo(BaseModel):
    repository_id: str
    repository_name: str
    repository_full_name: str
    repository_url: str


class GitHubPullRequestAuthor(BaseModel):
    login: str
    avatar_url: str | None = None
    html_url: str | None = None


class GitHubPullRequestResponse(BaseModel):
    id: int
    number: int
    title: str
    body: str | None = None

    state: Literal["open", "closed", "merged"]
    draft: bool = False

    html_url: str
    author: GitHubPullRequestAuthor

    source_branch: str
    target_branch: str

    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None = None
    merged_at: datetime | None = None

    repository: PullRequestRepositoryInfo


class PullRequestsDashboardResponse(BaseModel):
    total: int
    open: int
    merged: int
    closed: int
    has_partial_failures: bool = False
    failed_repositories: list[str] = Field(default_factory=list)
    pull_requests: list[GitHubPullRequestResponse] = Field(default_factory=list)