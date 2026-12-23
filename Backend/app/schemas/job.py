"""Payload contracts for executable background jobs.

These models are the single source of truth for the ``payload`` accepted by
``app.services.job_enqueue_service.enqueue_executable_job``. They are derived
from the existing persistence models:

- ``repo_snapshot_sync`` targets an existing ``repositories`` row through its
  ``String(36)`` primary key and selects the requesting user identity through
  ``user_id`` (an identity selector, not an authorization grant).
- ``analysis_run`` targets a repository at a specific commit, matching the
  ``analysis_runs.repository_id`` / ``analysis_runs.commit_sha`` columns.

The contracts are intentionally closed (``extra="forbid"``) and flat. A job
payload must never carry GitHub tokens, App private keys, bearer tokens, or
other credentials: workers resolve credentials from the installation at
execution time, outside the enqueue transaction.

Validation is strict so that a caller cannot rely on implicit coercion (for
example, passing an integer for ``repository_id``).
"""

from __future__ import annotations

import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

# GitHub commit SHAs are SHA-1 (40 hex characters) today; SHA-256 support uses
# 64 hex characters and fits the ``String(64)`` model column.
_COMMIT_SHA_PATTERN = re.compile(r"\A(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")

_REPOSITORY_ID_LENGTH = 36
_USER_ID_LENGTH = 36


class RepoSnapshotSyncPayload(BaseModel):
    """Payload for a repository snapshot sync job."""

    model_config = ConfigDict(extra="forbid", strict=True)

    repository_id: str = Field(
        min_length=_REPOSITORY_ID_LENGTH,
        max_length=_REPOSITORY_ID_LENGTH,
    )
    user_id: str = Field(
        min_length=_USER_ID_LENGTH,
        max_length=_USER_ID_LENGTH,
    )

    @field_validator("repository_id", "user_id")
    @classmethod
    def _validate_canonical_uuid(cls, value: str, info: ValidationInfo) -> str:
        field_name = info.field_name
        try:
            parsed = UUID(value)
        except (AttributeError, TypeError, ValueError):
            raise ValueError(f"{field_name} must be a canonical UUID") from None
        if str(parsed) != value:
            raise ValueError(f"{field_name} must be a lowercase canonical UUID")
        return value


class AnalysisRunPayload(RepoSnapshotSyncPayload):
    """Payload for an analysis run at a specific commit."""

    commit_sha: str = Field(min_length=40, max_length=64)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        if not _COMMIT_SHA_PATTERN.fullmatch(value):
            raise ValueError("commit_sha must be 40 or 64 hexadecimal characters")
        # Normalise case so the same commit cannot be enqueued twice with
        # different casing under one idempotency key.
        return value.lower()


__all__ = ["AnalysisRunPayload", "RepoSnapshotSyncPayload"]
