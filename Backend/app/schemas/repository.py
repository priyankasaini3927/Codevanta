from datetime import datetime

from pydantic import BaseModel, ConfigDict


class RepositoryResponse(BaseModel):
    """Installation-scoped repository catalog entry."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    github_repo_id: int
    name: str
    full_name: str
    repo_url: str
    default_branch: str | None
    language: str | None
    is_active: bool
    last_analyzed_at: datetime | None


class RepositorySyncSummary(BaseModel):
    """Outcome of a full installation repository sync."""

    installation_id: int
    fetched: int
    created: int
    updated: int
    deactivated: int


def to_repository_response(repository) -> RepositoryResponse:
    return RepositoryResponse.model_validate(repository)
