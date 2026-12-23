"""P2 Git branch validation and default-branch HEAD commit resolution.

Resolves a repository default branch to a canonical commit SHA via GitHub's Git
References API. This module is DB-free and does not perform retrieval,
persistence, or handler wiring.
"""

from __future__ import annotations

from urllib.parse import quote

from app.core.exceptions import (
    GitHubAppConfigurationError,
    GitHubAppProviderError,
    GitHubResourceNotFoundError,
)
from app.core.repository_metadata import (
    InvalidRepositoryMetadataError,
    validate_git_branch_name,
)
from app.schemas.repository_code import validate_commit_sha
from app.services.github_api_client import GitHubApiClient
from app.services.repository_code_service import RepositoryCodeService
from app.worker.errors import RetryableJobError, TerminalJobError

REPO_SNAPSHOT_REF_UNAVAILABLE_CODE = "repo_snapshot_ref_unavailable"
REPO_SNAPSHOT_PROVIDER_UNAVAILABLE_CODE = "repo_snapshot_provider_unavailable"
REPO_SNAPSHOT_RESOLUTION_MESSAGE = "Repository snapshot synchronization failed."


def _terminal_ref_unavailable() -> TerminalJobError:
    return TerminalJobError(
        REPO_SNAPSHOT_RESOLUTION_MESSAGE,
        code=REPO_SNAPSHOT_REF_UNAVAILABLE_CODE,
    )


def _retryable_provider_unavailable() -> RetryableJobError:
    return RetryableJobError(
        REPO_SNAPSHOT_RESOLUTION_MESSAGE,
        code=REPO_SNAPSHOT_PROVIDER_UNAVAILABLE_CODE,
    )


def _validated_installation_api_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _terminal_ref_unavailable()
    return value


def resolve_repository_default_branch_head(
    *,
    api_client: GitHubApiClient,
    installation_api_id: int,
    repository_full_name: str,
    default_branch: object,
) -> str:
    """Resolve ``default_branch`` HEAD to a canonical lowercase commit SHA."""

    get_json = getattr(api_client, "get_json", None)
    if not callable(get_json):
        raise _terminal_ref_unavailable()

    validated_installation_api_id = _validated_installation_api_id(installation_api_id)

    try:
        owner, repo_name = RepositoryCodeService._owner_and_repo(repository_full_name)
    except (GitHubAppProviderError, GitHubAppConfigurationError, TypeError, ValueError):
        raise _terminal_ref_unavailable() from None

    try:
        validated_branch = validate_git_branch_name(default_branch)
    except InvalidRepositoryMetadataError:
        raise _terminal_ref_unavailable() from None

    encoded_branch = quote(validated_branch, safe="/")
    path = (
        f"/repos/{quote(owner, safe='')}/{quote(repo_name, safe='')}"
        f"/git/ref/heads/{encoded_branch}"
    )

    try:
        payload = get_json(
            validated_installation_api_id,
            path,
            allow_missing=True,
        )
    except GitHubResourceNotFoundError:
        raise _terminal_ref_unavailable() from None
    except GitHubAppConfigurationError:
        # Permanent configuration/auth-setup errors must not be classified as
        # retryable provider-unavailable. They are not part of the P2 ref
        # contract taxonomy; propagate for existing runtime safe handling.
        raise
    except GitHubAppProviderError:
        raise _retryable_provider_unavailable() from None

    return _parse_head_commit_ref(payload, validated_branch=validated_branch)


def _parse_head_commit_ref(payload: object, *, validated_branch: str) -> str:
    if not isinstance(payload, dict):
        raise _retryable_provider_unavailable()

    expected_ref = f"refs/heads/{validated_branch}"
    if payload.get("ref") != expected_ref:
        raise _retryable_provider_unavailable()

    ref_object = payload.get("object")
    if not isinstance(ref_object, dict):
        raise _retryable_provider_unavailable()
    if ref_object.get("type") != "commit":
        raise _retryable_provider_unavailable()

    try:
        return validate_commit_sha(ref_object.get("sha"))
    except ValueError:
        raise _retryable_provider_unavailable() from None
