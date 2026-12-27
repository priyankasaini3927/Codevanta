"""Strict contracts for the Day 7 in-process analysis engine.

These models are producer/consumer contracts only. They carry no credentials,
provider URLs, raw source text in persisted fields, or database identifiers.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.job_lifecycle import MAX_ATTEMPTS
from app.schemas.code_understanding import RepositorySourceUnderstanding
from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import (
    validate_canonical_uuid,
    validate_commit_sha,
    validate_repository_id,
)

AnalysisOutcome = Literal["complete", "partial_static", "failed"]
FindingSource = Literal["ruff", "bandit", "ai"]
AnalysisSeverity = Literal["info", "low", "medium", "high"]
ProviderSeverity = AnalysisSeverity | Literal["critical"]
AnalysisCategory = Literal[
    "correctness",
    "security",
    "style",
    "maintainability",
    "performance",
    "best_practice",
    "complexity",
]
FindingStatus = Literal["open"]
AnalysisTriggerType = Literal["manual"]
AnalyzerStatus = Literal["ok", "failed"]
Confidence = Literal["low", "medium", "high"]

AnalysisIssueCode = Literal[
    "analysis_failed",
    "analysis_input_invalid",
    "analysis_input_mismatch",
    "source_integrity_failed",
    "ruff_unavailable",
    "bandit_unavailable",
    "static_analysis_unavailable",
    "provider_unavailable",
    "invalid_provider_output",
    "finding_validation_rejected",
    "duplicate_merged",
    "severity_normalized",
    "finding_limit_exceeded",
    "analysis_persistence_failed",
]

_SHA256_PATTERN = re.compile(r"\A[0-9a-f]{64}\Z")


def canonical_json(value: Any) -> str:
    """Return a deterministic JSON string for hashing and comparison."""

    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AnalysisRequest(_StrictModel):
    """Caller-controlled, credential-free analysis request metadata."""

    trigger_type: AnalysisTriggerType = "manual"


class AnalysisRunRequest(_StrictModel):
    """Strict API request body for queuing one ``analysis_run`` job.

    Carries only the caller-specified target identity: the repository primary
    key and an exact commit SHA. The requesting ``user_id`` is supplied by the
    authenticated session in the API layer, never by the request body.
    Authentication, ownership/installation checks, idempotency keys, and
    enqueueing are separate API responsibilities; this model only validates
    and normalizes the target fields through the shared repository-code
    validators so the API, job payload, and persistence contracts stay aligned.
    """

    repository_id: str = Field(min_length=36, max_length=36)
    commit_sha: str = Field(min_length=40, max_length=64)

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)


ExecutableJobStatus = Literal[
    "queued",
    "running",
    "succeeded",
    "failed",
    "cancelled",
    "exhausted",
]

AnalysisRunStatus = Literal["queued", "succeeded", "failed"]


class AnalysisJobEnqueueResponse(_StrictModel):
    """Strict, closed representation of one ``analysis_run`` job after enqueue.

    Every field is derived from an actual ``jobs`` row and its validated
    ``AnalysisRunPayload``. It intentionally carries no findings, analysis
    rows, credentials, or terminal analysis results: those belong to the
    worker/persistence lifecycle and are never produced by enqueueing.

    API endpoints wrap this model in ``APIResponse[AnalysisJobEnqueueResponse]``.
    """

    model_config = ConfigDict(from_attributes=True)

    job_id: str = Field(min_length=36, max_length=36)
    job_kind: Literal["executable"]
    job_type: Literal["analysis_run"]
    repository_id: str = Field(min_length=36, max_length=36)
    commit_sha: str = Field(min_length=40, max_length=64)
    status: ExecutableJobStatus
    attempts: int = Field(ge=0)
    max_attempts: int = Field(ge=1, le=MAX_ATTEMPTS)
    available_at: datetime
    created_at: datetime
    updated_at: datetime

    @field_validator("job_id")
    @classmethod
    def _validate_job_id(cls, value: str) -> str:
        return validate_canonical_uuid(value, field_name="job_id")

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)

    @field_validator("available_at", "created_at", "updated_at")
    @classmethod
    def _validate_naive_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("timestamps must be naive UTC datetimes")
        return value


def to_analysis_job_enqueue_response(job: Any) -> AnalysisJobEnqueueResponse:
    """Build the enqueue response from a real ``Job`` row.

    Reads actual ``job.job_kind`` and ``job.job_type`` (so an unrelated job
    fails validation instead of inheriting response defaults), persists status
    and timestamps unchanged, and validates the payload through
    ``AnalysisRunPayload``. Never invents findings, status, or results.
    """
    payload = AnalysisRunPayload.model_validate(job.payload)
    return AnalysisJobEnqueueResponse(
        job_id=job.id,
        job_kind=job.job_kind,
        job_type=job.job_type,
        repository_id=payload.repository_id,
        commit_sha=payload.commit_sha,
        status=job.status,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        available_at=job.available_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


class AnalysisRunStatusResponse(_StrictModel):
    """Strict status representation combining executable job status,
    mapped analysis status, retry counters, and analysis lifecycle timestamps.
    """

    model_config = ConfigDict(from_attributes=True)

    job_id: str = Field(min_length=36, max_length=36)
    repository_id: str = Field(min_length=36, max_length=36)
    commit_sha: str = Field(min_length=40, max_length=64)
    job_status: ExecutableJobStatus
    analysis_status: AnalysisRunStatus | None
    attempts: int = Field(ge=0)
    max_attempts: int = Field(ge=1, le=MAX_ATTEMPTS)
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None

    @field_validator("job_id")
    @classmethod
    def _validate_job_id(cls, value: str) -> str:
        return validate_canonical_uuid(value, field_name="job_id")

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)

    @field_validator("created_at", "started_at", "completed_at")
    @classmethod
    def _validate_naive_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            raise ValueError("timestamps must be naive UTC datetimes")
        return value


class FileReconciliationReport(_StrictModel):
    """Proof that the Day 5 file universe exactly matches regenerated Day 6."""

    day5_file_paths: list[str] = Field(default_factory=list)
    day5_skipped_paths: list[str] = Field(default_factory=list)
    day6_file_paths: list[str] = Field(default_factory=list)
    day6_day5_skipped_paths: list[str] = Field(default_factory=list)
    day6_day6_skipped_paths: list[str] = Field(default_factory=list)
    parsed_paths: list[str] = Field(default_factory=list)
    skipped_paths: list[str] = Field(default_factory=list)
    error_paths: list[str] = Field(default_factory=list)


class BoundedSourceFile(_StrictModel):
    """One source file bound to its regenerated Day 6 understanding."""

    file_path: str = Field(min_length=1, max_length=2048)
    source_content: str
    line_count: int = Field(ge=0)
    source_digest: str
    file_size: int = Field(ge=0)
    understanding: RepositorySourceUnderstanding

    @field_validator("file_path")
    @classmethod
    def _validate_file_path(cls, value: str) -> str:
        return validate_finding_path(value)

    @field_validator("source_digest")
    @classmethod
    def _validate_source_digest(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("source_digest must be lowercase sha256 hex")
        return value


class BoundedAnalysisInput(_StrictModel):
    """Validated source/structure input for one analysis run."""

    repository_id: str = Field(min_length=36, max_length=36)
    github_repo_id: int = Field(gt=0)
    repository_name: str = Field(min_length=1)
    repository_full_name: str = Field(min_length=1)
    commit_sha: str = Field(min_length=40, max_length=64)
    input_digest: str
    understanding_digest: str
    files: list[BoundedSourceFile] = Field(default_factory=list)
    skipped_paths: list[str] = Field(default_factory=list)
    error_paths: list[str] = Field(default_factory=list)
    reconciliation: FileReconciliationReport

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)

    @field_validator("input_digest", "understanding_digest")
    @classmethod
    def _validate_digest(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("digest must be lowercase sha256 hex")
        return value


class RawFinding(_StrictModel):
    """Normalized candidate finding before validation and fingerprinting."""

    source: FindingSource
    rule_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1, max_length=4000)
    file_path: str = Field(min_length=1, max_length=2048)
    line_number: int | None = Field(default=None, ge=1, le=2_147_483_647)
    severity: ProviderSeverity
    category: AnalysisCategory
    confidence: Confidence
    evidence_excerpt_redacted: str = Field(default="", max_length=2000)
    evidence_digest: str = Field(default="", max_length=64)

    @field_validator("file_path")
    @classmethod
    def _validate_file_path(cls, value: str) -> str:
        return validate_finding_path(value)

    @field_validator("evidence_digest")
    @classmethod
    def _validate_evidence_digest(cls, value: str) -> str:
        if value and not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("evidence_digest must be lowercase sha256 hex or empty")
        return value


class ProviderCandidate(RawFinding):
    """An AI candidate finding; the source is fixed to ``ai``."""

    source: Literal["ai"] = "ai"


class ValidatedFinding(RawFinding):
    """A validated finding with in-memory cross-commit identity."""

    repository_id: str = Field(min_length=36, max_length=36)
    fingerprint: str
    symbol_qualified_name: str | None = None
    location_key: str = Field(min_length=1, max_length=4000)
    location_source: Literal["symbol", "evidence_anchor", "line_bucket"]
    final_severity: AnalysisSeverity
    final_category: AnalysisCategory
    validation_notes: list[str] = Field(default_factory=list)

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("fingerprint")
    @classmethod
    def _validate_fingerprint(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("fingerprint must be lowercase sha256 hex")
        return value


class AnalysisIssue(_StrictModel):
    """Safe, generic issue code and explanation."""

    code: AnalysisIssueCode
    message: str = Field(min_length=1, max_length=512)
    source: FindingSource | Literal["system"] = "system"


class ToolStatus(_StrictModel):
    """In-memory status for one static analyzer."""

    name: Literal["ruff", "bandit"]
    status: AnalyzerStatus
    finding_count: int = Field(ge=0)


class AnalysisSummary(_StrictModel):
    """In-memory statistics reconstructed from validated findings."""

    files_analyzed: int = Field(ge=0)
    files_skipped: int = Field(ge=0)
    files_errored: int = Field(ge=0)
    raw_finding_count: int = Field(ge=0)
    validated_finding_count: int = Field(ge=0)
    persisted_finding_count: int = Field(ge=0, default=0)
    counts_by_severity: dict[str, int] = Field(default_factory=dict)
    counts_by_category: dict[str, int] = Field(default_factory=dict)
    analyzers: list[ToolStatus] = Field(default_factory=list)
    provider_name: str = Field(min_length=1, max_length=50)
    partial: bool = False


class PromptContext(_StrictModel):
    """Minimal bounded context passed to a provider interface.

    No provider is enabled in the MVP, so the noop provider never needs this
    object. It exists to keep the interface provider-agnostic.
    """

    repository_id: str = Field(min_length=36, max_length=36)
    commit_sha: str = Field(min_length=40, max_length=64)
    file_paths: list[str] = Field(default_factory=list, max_length=250)
    raw_finding_count: int = Field(ge=0)

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)


class ProviderFindingsEnvelope(_StrictModel):
    """Strict provider response schema used by the interface and test doubles."""

    findings: list[ProviderCandidate] = Field(default_factory=list, max_length=1000)


class ProviderResult(_StrictModel):
    """Provider-agnostic result returned to the orchestrator."""

    provider_name: str = Field(min_length=1, max_length=50)
    provider_model: str = Field(default="", max_length=100)
    candidates: list[RawFinding] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list, max_length=20)
    unavailable: bool = False
    prompt_count: int = Field(ge=0, default=0)
    prompt_tokens_estimate: int = Field(ge=0, default=0)
    output_tokens_estimate: int = Field(ge=0, default=0)

    @field_validator("candidates")
    @classmethod
    def _validate_candidates(cls, values: list[RawFinding]) -> list[RawFinding]:
        for candidate in values:
            if candidate.source != "ai":
                raise ValueError("provider candidates must use source='ai'")
        return values


class RepositoryAnalysisResult(_StrictModel):
    """Complete in-memory result for one analysis run."""

    repository_id: str = Field(min_length=36, max_length=36)
    github_repo_id: int = Field(gt=0)
    commit_sha: str = Field(min_length=40, max_length=64)
    input_digest: str
    understanding_digest: str
    outcome: AnalysisOutcome
    findings: list[ValidatedFinding] = Field(default_factory=list)
    summary: AnalysisSummary
    issues: list[AnalysisIssue] = Field(default_factory=list, max_length=100)
    error_message: str | None = Field(default=None, max_length=2000)
    started_at: datetime
    completed_at: datetime

    @field_validator("repository_id")
    @classmethod
    def _validate_repository_id(cls, value: str) -> str:
        return validate_repository_id(value)

    @field_validator("commit_sha")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        return validate_commit_sha(value)

    @field_validator("input_digest", "understanding_digest")
    @classmethod
    def _validate_digest(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("digest must be lowercase sha256 hex")
        return value


def validate_finding_path(value: object) -> str:
    """Return a canonical, persistence-safe repository-relative POSIX path."""

    if not isinstance(value, str) or not value:
        raise ValueError("file_path must be a non-empty string")
    if len(value) > 2048:
        raise ValueError("file_path exceeds the persistence limit")
    if "\\" in value or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("file_path contains unsupported characters")
    normalized = unicodedata_normalize(value)
    if normalized != value:
        raise ValueError("file_path must be NFC-normalized")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("file_path must be a relative POSIX path without traversal")
    if normalized.startswith("/"):
        raise ValueError("file_path must be relative")
    return normalized


def unicodedata_normalize(value: str) -> str:
    """Normalize text with NFC."""

    return unicodedata.normalize("NFC", value)


__all__ = [
    "AnalysisCategory",
    "AnalysisIssue",
    "AnalysisIssueCode",
    "AnalysisJobEnqueueResponse",
    "AnalysisOutcome",
    "AnalysisRequest",
    "AnalysisRunRequest",
    "AnalysisRunStatus",
    "AnalysisRunStatusResponse",
    "AnalysisSeverity",
    "AnalysisSummary",
    "AnalysisTriggerType",
    "AnalyzerStatus",
    "BoundedAnalysisInput",
    "BoundedSourceFile",
    "Confidence",
    "ExecutableJobStatus",
    "FileReconciliationReport",
    "FindingSource",
    "FindingStatus",
    "PromptContext",
    "ProviderCandidate",
    "ProviderFindingsEnvelope",
    "ProviderResult",
    "ProviderSeverity",
    "RawFinding",
    "RepositoryAnalysisResult",
    "ToolStatus",
    "ValidatedFinding",
    "canonical_json",
    "to_analysis_job_enqueue_response",
    "validate_finding_path",
]
