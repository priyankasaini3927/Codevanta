"""Schemas for repository source retrieval.

These models describe read-only source snapshots for later code-intelligence
stages. They deliberately carry no credentials, tokens, or provider URLs.

Validation is strict because these objects are producer/consumer contracts:
callers must not rely on implicit coercion of identifiers, hashes or sizes.
"""

from __future__ import annotations

import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

_SHA_PATTERN = re.compile(r"\A(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
_CANONICAL_UUID_LENGTH = 36
_MAX_PATH_LENGTH = 4096


def validate_canonical_uuid(value: object, *, field_name: str) -> str:
    """Return a canonical lowercase UUID string for ``field_name``."""
    if not isinstance(value, str) or len(value) != _CANONICAL_UUID_LENGTH:
        raise ValueError(f"{field_name} must be a canonical UUID")
    try:
        parsed = UUID(value)
    except (AttributeError, TypeError, ValueError):
        raise ValueError(f"{field_name} must be a canonical UUID") from None
    if str(parsed) != value:
        raise ValueError(f"{field_name} must be a canonical lowercase UUID")
    return value


def validate_repository_id(value: object) -> str:
    """Return a canonical lowercase UUID repository identifier."""
    return validate_canonical_uuid(value, field_name="repository_id")


def validate_commit_sha(value: object) -> str:
    """Return a normalized full-length hexadecimal commit SHA."""
    if not isinstance(value, str) or not _SHA_PATTERN.fullmatch(value):
        raise ValueError("commit_sha must be 40 or 64 hexadecimal characters")
    return value.lower()


class RepositorySourceFile(BaseModel):
    """One retrieved source file pinned to an exact commit."""

    model_config = ConfigDict(extra="forbid", strict=True)

    repository_id: str = Field(
        min_length=_CANONICAL_UUID_LENGTH,
        max_length=_CANONICAL_UUID_LENGTH,
    )
    github_repo_id: int = Field(gt=0)
    repository_name: str = Field(min_length=1)
    commit_sha: str = Field(min_length=40, max_length=64)
    file_path: str = Field(min_length=1, max_length=_MAX_PATH_LENGTH)
    file_name: str = Field(min_length=1)
    file_extension: str = Field(min_length=1)
    detected_language: str = Field(min_length=1)
    file_size: int = Field(ge=0)
    source_content: str
    directory_hierarchy: list[str] = Field(default_factory=list)

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)


class SkippedRepositoryFile(BaseModel):
    """A tree entry that was not retrieved, with a safe, generic reason."""

    model_config = ConfigDict(extra="forbid", strict=True)

    file_path: str = Field(min_length=1, max_length=_MAX_PATH_LENGTH)
    reason: str = Field(min_length=1)


class RepositoryCodeSnapshot(BaseModel):
    """Structured result of one commit-pinned repository retrieval."""

    model_config = ConfigDict(extra="forbid", strict=True)

    repository_id: str = Field(
        min_length=_CANONICAL_UUID_LENGTH,
        max_length=_CANONICAL_UUID_LENGTH,
    )
    github_repo_id: int = Field(gt=0)
    repository_name: str = Field(min_length=1)
    repository_full_name: str = Field(min_length=1)
    commit_sha: str = Field(min_length=40, max_length=64)
    files: list[RepositorySourceFile] = Field(default_factory=list)
    skipped_files: list[SkippedRepositoryFile] = Field(default_factory=list)
    total_tree_entries: int = Field(ge=0)
    selected_file_count: int = Field(ge=0)
    retrieved_file_count: int = Field(ge=0)

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)


__all__ = [
    "RepositoryCodeSnapshot",
    "RepositorySourceFile",
    "SkippedRepositoryFile",
    "validate_canonical_uuid",
    "validate_commit_sha",
    "validate_repository_id",
]
