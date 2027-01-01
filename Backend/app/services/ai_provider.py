"""Provider-agnostic AI interface with a mandatory noop implementation.

No hosted or local HTTP provider is enabled in the Day 7 MVP. The noop provider
intentionally skips prompt/context work entirely. When a context-consuming
provider is wired in later, ``build_minimal_context`` supplies bounded,
redacted, deterministic repository context with explicit omission metadata.
"""

from __future__ import annotations

import re
import unicodedata
from abc import ABC, abstractmethod
from typing import TypeVar

from app.core.analysis_config import AIProviderConfig, AnalysisLimits
from app.core.exceptions import AppException
from app.schemas.analysis import (
    PROMPT_CONTEXT_DESCRIPTION_CHARS,
    PROMPT_CONTEXT_EXCERPT_CHARS,
    PROMPT_CONTEXT_MAX_CHARS,
    PROMPT_CONTEXT_MAX_FILES,
    PROMPT_CONTEXT_MAX_FINDINGS,
    BoundedAnalysisInput,
    BoundedSourceFile,
    ContextSourceExcerpt,
    ContextStaticFinding,
    ContextTruncation,
    PromptContext,
    ProviderFindingsEnvelope,
    ProviderResult,
    RawFinding,
    prompt_context_expected_truncated,
    prompt_context_payload,
    prompt_context_payload_chars,
)
from app.services.finding_pipeline import redact_text

TEnvelope = TypeVar("TEnvelope", bound=ProviderFindingsEnvelope)

_LINE_TERMINATOR = re.compile(r"\r\n|\n|\r")
_SENSITIVE_PATH_COMPONENTS = frozenset(
    {
        "env",
        "secret",
        "secrets",
        "credential",
        "credentials",
        "token",
        "tokens",
        "password",
        "passwd",
        "private",
        "key",
        "keys",
        "apikey",
        "bearer",
        "authorization",
        "id_rsa",
        "id_ed25519",
        "npmrc",
        "pypirc",
        "netrc",
        "htpasswd",
        "ssh",
        "aws",
        "gnupg",
        "pem",
    }
)
_SENSITIVE_PATH_SUFFIXES = (
    ".env",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
)
_SENSITIVE_PATH_MARKERS = ("private_key", "id_rsa", "id_ed25519", ".env")
_UNREDACTED_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]+-----"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{8,}"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]+@"),
)


class AIProviderError(AppException):
    """Safe exception for an unavailable or invalid AI provider."""

    status_code = 502
    code = "provider_unavailable"
    message = "The configured AI provider is unavailable."


class AIProvider(ABC):
    """Minimal interface implemented by current and future providers."""

    name: str
    requires_context: bool = True
    model: str = ""

    @abstractmethod
    def complete_json(
        self,
        context: PromptContext | None,
        response_model: type[TEnvelope],
        limits: AIProviderConfig,
    ) -> ProviderResult:
        """Return candidate findings using a strict JSON response schema."""


class NoopProvider(AIProvider):
    """Disabled provider that performs no context or prompt construction."""

    name = "noop"
    model = "noop"
    requires_context = False

    def complete_json(
        self,
        context: PromptContext | None,
        response_model: type[TEnvelope],
        limits: AIProviderConfig,
    ) -> ProviderResult:
        return ProviderResult(
            provider_name=self.name,
            provider_model=self.model,
            candidates=[],
            warnings=[],
            unavailable=False,
            prompt_count=0,
            prompt_tokens_estimate=0,
            output_tokens_estimate=0,
        )


def _is_secret_sensitive_path(path: str) -> bool:
    """Exclude secret-bearing file paths before reading any source text."""

    normalized = unicodedata.normalize("NFC", path).lower().replace("\\", "/")
    if normalized.endswith(_SENSITIVE_PATH_SUFFIXES):
        return True
    if any(marker in normalized for marker in _SENSITIVE_PATH_MARKERS):
        return True
    for part in normalized.split("/"):
        if part in _SENSITIVE_PATH_COMPONENTS:
            return True
        if any(
            segment in _SENSITIVE_PATH_COMPONENTS
            for segment in re.split(r"[-_.]", part)
        ):
            return True
    return False


def _contains_unredacted_secret(text: str) -> bool:
    """Fail closed if obvious secret shapes survive redaction."""

    return any(
        pattern.search(text) is not None for pattern in _UNREDACTED_SECRET_PATTERNS
    )


def _redact(text: str, limit: int) -> tuple[str, bool, bool]:
    """Return (redacted_text, redaction_applied, secret_survived)."""

    normalized = unicodedata.normalize("NFC", text)
    redacted = redact_text(normalized, limit)
    return (
        redacted,
        redacted != normalized[:limit],
        _contains_unredacted_secret(redacted),
    )


def _count_physical_lines(text: str) -> int:
    if not text:
        return 0
    return text.count("\n") + text.count("\r") - text.count("\r\n") + 1


def _line_offset(source: str, line_number: int) -> int:
    """Return the character offset of the start of a 1-based physical line."""

    offset = 0
    for _ in range(max(0, line_number - 1)):
        match = _LINE_TERMINATOR.search(source, offset)
        if match is None:
            return len(source)
        offset = match.end()
    return offset


def _record_omission(reasons: dict[str, int], reason: str, count: int) -> None:
    if count > 0:
        reasons[reason] = reasons.get(reason, 0) + count


def build_minimal_context(
    input_data: BoundedAnalysisInput,
    raw_findings: list[RawFinding],
    limits: AnalysisLimits | None = None,
) -> PromptContext:
    """Build a bounded, deterministic, privacy-aware context for a provider.

    The noop provider never calls this function. Selection is ordered by file
    path for files and by (path, line, rule, source, title, description) for
    static findings. Hard bounds come from the validated ``AnalysisLimits``
    plus a fixed total character budget applied to the complete serialized
    ``PromptContext`` (including file paths, metadata, omission reasons, and
    JSON structure); every omission is reported explicitly in ``truncation``.
    Source excerpts and finding descriptions are redacted, secret-sensitive
    paths/files are excluded, and all text is untrusted data.
    """

    effective_limits = limits or AnalysisLimits()
    max_files = min(effective_limits.max_files, PROMPT_CONTEXT_MAX_FILES)
    max_findings = min(
        effective_limits.max_persisted_findings, PROMPT_CONTEXT_MAX_FINDINGS
    )
    excerpt_char_limit = min(
        effective_limits.evidence_excerpt_chars, PROMPT_CONTEXT_EXCERPT_CHARS
    )
    description_char_limit = min(
        PROMPT_CONTEXT_DESCRIPTION_CHARS, effective_limits.max_description_chars
    )
    total_char_limit = min(PROMPT_CONTEXT_MAX_CHARS, effective_limits.max_source_chars)

    reasons: dict[str, int] = {}
    omitted_by_path: dict[str, int] = {}

    # Only static findings are relevant context; AI candidates are never fed
    # back into a provider. Descriptions are concise and redacted.
    static_candidates = sorted(
        (item for item in raw_findings if item.source in ("ruff", "bandit")),
        key=lambda item: (
            item.file_path,
            item.line_number or 0,
            item.rule_id,
            item.source,
            item.title,
            item.description,
        ),
    )
    static_findings: list[ContextStaticFinding] = []
    for index, finding in enumerate(static_candidates):
        if len(static_findings) >= max_findings:
            _record_omission(reasons, "finding_limit", len(static_candidates) - index)
            break
        if _is_secret_sensitive_path(finding.file_path):
            _record_omission(reasons, "finding_secret_sensitive_path", 1)
            continue
        description, redaction_applied, secret_survived = _redact(
            finding.description, description_char_limit
        )
        if secret_survived or _contains_unredacted_secret(finding.rule_id):
            _record_omission(reasons, "finding_secret_sensitive_content", 1)
            continue
        static_findings.append(
            ContextStaticFinding(
                source=finding.source,  # type: ignore[arg-type]
                file_path=finding.file_path,
                line_number=finding.line_number,
                rule_id=finding.rule_id,
                severity=finding.severity,
                description=description,
                description_truncated=len(finding.description) > description_char_limit,
                redaction_applied=redaction_applied,
            )
        )

    eligible_by_path: dict[str, BoundedSourceFile] = {}
    for file in input_data.files:
        if file.understanding.parse_status == "parsed":
            eligible_by_path.setdefault(file.file_path, file)
    eligible_files = [eligible_by_path[path] for path in sorted(eligible_by_path)]
    source_chars_by_path = {
        file.file_path: len(file.source_content) for file in eligible_files
    }

    secret_path_files = [
        file for file in eligible_files if _is_secret_sensitive_path(file.file_path)
    ]
    _record_omission(reasons, "excerpt_secret_sensitive_path", len(secret_path_files))
    for file in secret_path_files:
        omitted_by_path[file.file_path] = source_chars_by_path[file.file_path]
    candidate_files = [
        file for file in eligible_files if not _is_secret_sensitive_path(file.file_path)
    ]

    source_excerpts: list[ContextSourceExcerpt] = []
    for index, file in enumerate(candidate_files):
        if len(source_excerpts) >= max_files:
            _record_omission(
                reasons, "excerpt_file_limit", len(candidate_files) - index
            )
            for item in candidate_files[index:]:
                omitted_by_path[item.file_path] = source_chars_by_path[item.file_path]
            break

        source = file.source_content
        anchor_lines = [
            finding.line_number
            for finding in static_findings
            if finding.file_path == file.file_path and finding.line_number is not None
        ]
        anchor_offset = _line_offset(source, min(anchor_lines) if anchor_lines else 1)
        start = max(0, anchor_offset - (excerpt_char_limit // 4))
        end = min(len(source), start + excerpt_char_limit)
        window = source[start:end]
        content, redaction_applied, secret_survived = _redact(
            window, excerpt_char_limit
        )
        if secret_survived:
            _record_omission(reasons, "excerpt_secret_sensitive_content", 1)
            omitted_by_path[file.file_path] = source_chars_by_path[file.file_path]
            continue

        line_start = _count_physical_lines(source[:start]) if start else 1
        line_end = max(line_start, line_start + _count_physical_lines(content) - 1)
        source_excerpts.append(
            ContextSourceExcerpt(
                file_path=file.file_path,
                line_start=line_start,
                line_end=line_end,
                total_lines=max(file.line_count, line_end),
                content=content,
                truncated=(
                    start > 0
                    or end < len(source)
                    or content != unicodedata.normalize("NFC", window)
                ),
                redaction_applied=redaction_applied,
            )
        )
        omitted_by_path[file.file_path] = max(0, len(source) - len(content))

    def _skeleton_and_chars() -> tuple[ContextTruncation, int]:
        files_omitted = len(eligible_files) - len(source_excerpts)
        findings_omitted = len(static_candidates) - len(static_findings)
        omitted_source_chars = sum(omitted_by_path.values())
        skeleton = ContextTruncation(
            files_eligible=len(eligible_files),
            files_included=len(source_excerpts),
            files_omitted=files_omitted,
            excerpts_truncated=sum(1 for item in source_excerpts if item.truncated),
            omitted_source_chars=omitted_source_chars,
            findings_eligible=len(static_candidates),
            findings_included=len(static_findings),
            findings_omitted=findings_omitted,
            omitted_reasons=dict(sorted(reasons.items())),
            context_chars=0,
            context_char_limit=total_char_limit,
            excerpt_char_limit=excerpt_char_limit,
            max_files=max_files,
            max_findings=max_findings,
            truncated=prompt_context_expected_truncated(
                files_omitted=files_omitted,
                findings_omitted=findings_omitted,
                omitted_source_chars=omitted_source_chars,
                omitted_reasons=reasons,
                source_excerpts=source_excerpts,
                static_findings=static_findings,
            ),
        )
        payload = prompt_context_payload(
            repository_id=input_data.repository_id,
            commit_sha=input_data.commit_sha,
            file_paths=[item.file_path for item in source_excerpts],
            raw_finding_count=len(raw_findings),
            source_excerpts=source_excerpts,
            static_findings=static_findings,
            truncation=skeleton,
        )
        exact_chars = prompt_context_payload_chars(payload)
        return skeleton.model_copy(update={"context_chars": exact_chars}), exact_chars

    # The complete serialized context — including duplicated paths, omission
    # metadata, and JSON structure — must satisfy the hard budget. Deterministic
    # reverse-order omission continues until the exact serialized size fits.
    while True:
        truncation, serialized_chars = _skeleton_and_chars()
        if serialized_chars <= total_char_limit:
            return PromptContext(
                repository_id=input_data.repository_id,
                commit_sha=input_data.commit_sha,
                file_paths=[item.file_path for item in source_excerpts],
                raw_finding_count=len(raw_findings),
                source_excerpts=source_excerpts,
                static_findings=static_findings,
                truncation=truncation,
            )
        if source_excerpts:
            dropped = source_excerpts.pop()
            _record_omission(reasons, "excerpt_context_char_limit", 1)
            omitted_by_path[dropped.file_path] = source_chars_by_path[dropped.file_path]
            continue
        if static_findings:
            static_findings.pop()
            _record_omission(reasons, "finding_context_char_limit", 1)
            continue
        raise ValueError("prompt context cannot fit within its hard character limit")


__all__ = [
    "AIProvider",
    "AIProviderError",
    "NoopProvider",
    "build_minimal_context",
]
