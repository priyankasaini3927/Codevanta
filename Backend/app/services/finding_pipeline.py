"""Pure validation, location resolution, fingerprinting, and result building."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.core.analysis_config import AnalysisLimits
from app.schemas.analysis import (
    AnalysisCategory,
    AnalysisIssue,
    AnalysisIssueCode,
    AnalysisOutcome,
    AnalysisSeverity,
    AnalysisSummary,
    BoundedAnalysisInput,
    BoundedSourceFile,
    Confidence,
    FindingSource,
    ProviderSeverity,
    RawFinding,
    RepositoryAnalysisResult,
    ToolStatus,
    ValidatedFinding,
    canonical_json,
    validate_finding_path,
)
from app.schemas.code_understanding import VARIABLE_DEFINITION_KINDS

_SEVERITY_RANK: dict[ProviderSeverity, int] = {
    "info": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}
_FINAL_SEVERITY_RANK: dict[AnalysisSeverity, int] = {
    "info": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
}
_SOURCE_RANK: dict[FindingSource, int] = {"ruff": 0, "bandit": 1, "ai": 2}

_RULE_PATTERN = re.compile(r"\A[A-Z0-9_.:-]{1,100}\Z")
_SECRET_IDENTIFIER_SUFFIXES = (
    "api_key",
    "api-key",
    "apikey",
    "authorization",
    "bearer",
    "password",
    "passwd",
    "secret",
    "token",
)
_UNQUOTED_STOP_CHARS = frozenset(" \t\r\n,;()[]{}\"'")
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{8,}")
_BEARER_ASSIGNMENT_VALUE = re.compile(r"(?i)Bearer[ \t]+[A-Za-z0-9._-]{8,}")
_PEM_PATTERN = re.compile(
    r"-----BEGIN [A-Z0-9 ]+-----.*?-----END [A-Z0-9 ]+-----",
    re.DOTALL,
)
_TOKEN_PATTERNS = (
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)
_REDACTED = "<redacted>"
_MAX_VALUE_SCAN_CHARS = 4096
_PROSE_VALUE_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "be",
        "been",
        "being",
        "cannot",
        "for",
        "in",
        "invalid",
        "is",
        "it",
        "missing",
        "no",
        "none",
        "not",
        "null",
        "of",
        "on",
        "or",
        "required",
        "that",
        "the",
        "this",
        "too",
        "true",
        "false",
        "very",
        "was",
        "were",
        "with",
    }
)


def _is_identifier_start(char: str) -> bool:
    return char == "_" or char.isalpha()


def _is_identifier_char(char: str) -> bool:
    return char in "_-" or char.isalnum()


def _is_secret_identifier(identifier: str) -> bool:
    """Match identifiers ending in a secret-shaped component, not arbitrary text."""

    folded = unicodedata.normalize("NFKD", identifier.lower())
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return any(folded.endswith(suffix) for suffix in _SECRET_IDENTIFIER_SUFFIXES)


def _quote_delimiter_length(text: str, start: int) -> int:
    """Return 3 for triple-quoted delimiters, otherwise 1."""

    if text[start : start + 3] in ('"""', "'''"):
        return 3
    return 1


def _fail_closed_end(text: str, bound: int) -> int:
    """Return the end of the unsafe bounded value, preserving later lines."""

    newline = text.find("\n", bound)
    return len(text) if newline == -1 else newline


def _fail_closed_excerpt_end(text: str) -> int:
    """Return the end of the excerpt for an unresolved logical value."""

    return len(text)


def _scan_quoted(text: str, start: int) -> int:
    """Return the index after the closing delimiter; fail closed if unterminated."""

    delimiter_length = _quote_delimiter_length(text, start)
    delimiter = text[start : start + delimiter_length]
    bound = min(len(text), start + _MAX_VALUE_SCAN_CHARS)
    index = start + delimiter_length
    while index < bound:
        if text[index] == "\\":
            index += 2
            continue
        if text.startswith(delimiter, index):
            return index + delimiter_length
        index += 1
    if delimiter_length == 1:
        newline = text.find("\n", start, bound)
        if newline != -1:
            return newline
    elif delimiter_length == 3:
        # Triple-quoted values may legitimately span lines. If no closing
        # delimiter is found in the bounded window, nothing later on any line
        # can be proven safe, so redact through the end of the excerpt.
        return len(text)
    return _fail_closed_end(text, bound)


def _scan_parenthesized(text: str, start: int) -> int:
    """Return the index after a balanced parenthesized value.

    Newlines are part of the logical value; a line boundary alone never proves
    that the value ended. Scanning continues internally until the matching
    ``)`` is found or the bounded window is exhausted. The caller resumes
    redaction only after this function returns an established boundary.
    """

    depth = 0
    delimiter: str | None = None
    escaped = False
    bound = min(len(text), start + _MAX_VALUE_SCAN_CHARS)
    index = start
    while index < bound:
        char = text[index]
        if delimiter is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif text.startswith(delimiter, index):
                index += len(delimiter)
                delimiter = None
                continue
            index += 1
            continue
        if char in ("'", '"'):
            delimiter = text[index : index + _quote_delimiter_length(text, index)]
            index += len(delimiter)
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        # Newlines and carriage returns stay inside the value. Only a balanced
        # closing parenthesis or the scan bound ends this logical value.
        index += 1
    # Reaching the bound means the logical parenthesized value was not closed.
    # No later line can be proven outside that value, so redact through the end
    # of the excerpt instead of resuming normal scanning at a newline.
    return _fail_closed_excerpt_end(text)


def _scan_unquoted(text: str, start: int) -> int:
    """Stop at whitespace or ordinary punctuation instead of eating prose."""

    index = start
    while index < len(text) and text[index] not in _UNQUOTED_STOP_CHARS:
        index += 1
    return index


def _find_assignment_value_start(text: str, end: int) -> tuple[int | None, bool, bool]:
    """Return (value_start, colon_separator, quoted_key) for a secret identifier."""

    length = len(text)
    cursor = end
    while cursor < length and text[cursor] in " \t":
        cursor += 1
    if cursor >= length:
        return None, False, False
    if text[cursor] in "=:":
        separator = text[cursor]
        cursor += 1
        while cursor < length and text[cursor] in " \t":
            cursor += 1
        return cursor, separator == ":", False
    if text[cursor] in ("'", '"'):
        delimiter = text[cursor : cursor + _quote_delimiter_length(text, cursor)]
        probe = cursor + len(delimiter)
        while probe < length and text[probe] in " \t":
            probe += 1
        if probe < length and text[probe] in "=:":
            separator = text[probe]
            cursor = probe + 1
            while cursor < length and text[cursor] in " \t":
                cursor += 1
            return cursor, separator == ":", True
    return None, False, False


def _assignment_value_end(
    text: str, cursor: int, *, colon_separator: bool
) -> int | None:
    """Return the end index of a bounded assignment value, or None for prose."""

    if cursor >= len(text):
        return None
    if text[cursor] in ("'", '"'):
        return _scan_quoted(text, cursor)
    if text[cursor] == "(":
        return _scan_parenthesized(text, cursor)
    bearer = _BEARER_ASSIGNMENT_VALUE.match(text, cursor)
    if bearer is not None:
        return bearer.end()
    end = _scan_unquoted(text, cursor)
    if end == cursor:
        return None
    if colon_separator and text[cursor:end].lower() in _PROSE_VALUE_WORDS:
        return None
    return end


def _redact_assignments(text: str) -> str:
    """Redact complete values of secret-shaped assignments with a bounded scan."""

    output: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if _is_identifier_start(char):
            end = index + 1
            while end < length and _is_identifier_char(text[end]):
                end += 1
            identifier = text[index:end]
            if _is_secret_identifier(identifier):
                value_start, colon_separator, _quoted_key = (
                    _find_assignment_value_start(text, end)
                )
                if value_start is not None:
                    value_end = _assignment_value_end(
                        text, value_start, colon_separator=colon_separator
                    )
                    if value_end is not None and value_end > value_start:
                        output.append(identifier)
                        output.append(text[end:value_start])
                        output.append(_REDACTED)
                        index = value_end
                        continue
            output.append(identifier)
            index = end
            continue
        output.append(char)
        index += 1
    return "".join(output)


def issue(
    code: AnalysisIssueCode, message: str, source: str = "system"
) -> AnalysisIssue:
    """Create a safe generic analysis issue."""

    return AnalysisIssue(code=code, message=message, source=source)  # type: ignore[arg-type]


def redact_text(value: str, limit: int) -> str:
    """Best-effort redaction of secret-shaped evidence before persistence.

    This is a bounded pattern/scanner pass, not universal secret detection.
    It handles assignments to secret-shaped identifiers, including Unicode and
    quoted-key forms, with single-, triple-quoted, multiline parenthesized,
    bearer and unquoted values. Unterminated or overlong bounded values fail
    closed and are redacted rather than emitted verbatim. PEM blocks and
    well-known token shapes are also covered. Ordinary prose is preserved;
    secret-shaped text without an assignment remains out of scope.
    """

    text = unicodedata.normalize("NFC", value)
    text = _PEM_PATTERN.sub(_REDACTED, text)
    text = _redact_assignments(text)
    text = _BEARER_PATTERN.sub(f"Bearer {_REDACTED}", text)
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub(_REDACTED, text)
    return text[:limit]


def evidence_digest(redacted_excerpt: str) -> str:
    """Return the SHA-256 digest of canonical redacted evidence."""

    if not redacted_excerpt:
        return ""
    return hashlib.sha256(redacted_excerpt.encode("utf-8")).hexdigest()


def normalize_rule_id(value: str) -> str:
    """Canonicalize a rule identifier and reject non-conforming values."""

    normalized = unicodedata.normalize("NFC", value.strip()).upper()
    if not _RULE_PATTERN.fullmatch(normalized):
        raise ValueError("rule_id is not canonical")
    return normalized


def compute_fingerprint(
    repository_id: str,
    file_path: str,
    rule_id: str,
    category: AnalysisCategory,
    location_key: str,
) -> str:
    """Compute approved fingerprint v1 without commit SHA or volatile data."""

    payload = [
        "codevanta.fingerprint.v1",
        repository_id,
        validate_finding_path(file_path),
        normalize_rule_id(rule_id),
        category,
        location_key,
    ]
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _symbol_candidates(
    bound_file: BoundedSourceFile, line: int
) -> list[tuple[int, str, str, str]]:
    """Return (span, qualified_name, kind, key) candidates covering a line."""

    module = bound_file.understanding.module
    if module is None:
        return []
    raw: list[tuple[str, str, int, int | None]] = []
    for function in module.functions:
        raw.append(
            (
                function.qualified_name,
                "method" if function.is_method else "function",
                function.line,
                function.end_line,
            )
        )
    for class_item in module.classes:
        raw.append(
            (class_item.qualified_name, "class", class_item.line, class_item.end_line)
        )
        for method in class_item.methods:
            raw.append(
                (
                    method.qualified_name,
                    "method" if method.is_method else "function",
                    method.line,
                    method.end_line,
                )
            )
        for nested in class_item.class_definitions:
            if nested.kind == "class":
                raw.append((nested.qualified_name, "class", nested.line, None))
    for definition in module.module_definitions:
        if definition.kind in VARIABLE_DEFINITION_KINDS:
            raw.append((definition.qualified_name, "variable", definition.line, None))

    candidates: list[tuple[int, str, str, str]] = []
    seen: set[tuple[str, str, int, int | None]] = set()
    for qualified_name, kind, start, end in raw:
        key_tuple = (qualified_name, kind, start, end)
        if key_tuple in seen:
            continue
        seen.add(key_tuple)
        if end is None:
            if line != start:
                continue
            span = 0
        else:
            if not start <= line <= end:
                continue
            span = end - start
        location_key = canonical_json(["symbol", qualified_name, kind])
        candidates.append((span, qualified_name, kind, location_key))
    return candidates


def resolve_symbol_location(
    bound_file: BoundedSourceFile,
    line: int,
) -> tuple[str, str | None] | None:
    """Resolve the innermost Day 6 symbol covering a finding line."""

    candidates = _symbol_candidates(bound_file, line)
    if not candidates:
        return None
    candidates.sort(
        key=lambda item: (
            item[0],
            -item[1].count("."),
            item[2],
            item[1],
        )
    )
    _, qualified_name, _, location_key = candidates[0]
    return location_key, qualified_name


def _final_severity(
    source: FindingSource,
    severity: ProviderSeverity,
    notes: list[str],
) -> AnalysisSeverity:
    if source == "ai" and severity == "critical":
        notes.append("critical AI severity downgraded to high")
        return "high"
    if severity == "critical":
        return "high"
    return severity


def _truncate(value: str, limit: int, notes: list[str], label: str) -> str:
    if len(value) <= limit:
        return value
    notes.append(f"{label} truncated to persistence limit")
    return value[:limit]


@dataclass(frozen=True)
class _PreparedFinding:
    """Validated candidate awaiting deterministic ordinal resolution."""

    repository_id: str
    source: FindingSource
    rule_id: str
    title: str
    description: str
    file_path: str
    line_number: int | None
    severity: ProviderSeverity
    category: AnalysisCategory
    confidence: Confidence
    evidence_excerpt_redacted: str
    evidence_digest_value: str
    symbol_qualified_name: str | None
    final_severity: AnalysisSeverity
    final_category: AnalysisCategory
    validation_notes: tuple[str, ...]
    location_type: Literal["symbol", "evidence_anchor", "line_bucket"]
    location_base: str
    original_index: int


def _validate_candidate(
    finding: RawFinding,
    input_data: BoundedAnalysisInput,
    limits: AnalysisLimits,
    original_index: int,
) -> _PreparedFinding | None:
    notes: list[str] = []
    eligible = {
        file.file_path: file
        for file in input_data.files
        if file.understanding.parse_status == "parsed"
    }
    bound_file = eligible.get(finding.file_path)
    if bound_file is None:
        return None

    line = finding.line_number or 1
    if line > bound_file.line_count:
        return None

    try:
        rule_id = normalize_rule_id(finding.rule_id)
    except ValueError:
        return None

    title = _truncate(finding.title.strip(), limits.max_title_chars, notes, "title")
    description = _truncate(
        finding.description.strip(), limits.max_description_chars, notes, "description"
    )
    if not title or not description:
        return None

    redacted = redact_text(
        finding.evidence_excerpt_redacted,
        limits.evidence_excerpt_chars,
    )
    digest = evidence_digest(redacted)
    final_severity = _final_severity(finding.source, finding.severity, notes)

    location = resolve_symbol_location(bound_file, line)
    if location is not None:
        location_key, symbol_name = location
        location_type: Literal["symbol", "evidence_anchor", "line_bucket"] = "symbol"
        location_base = location_key
    elif digest:
        location_type = "evidence_anchor"
        location_base = digest
        symbol_name = None
    else:
        location_type = "line_bucket"
        location_base = str((line - 1) // 10)
        symbol_name = None

    return _PreparedFinding(
        repository_id=input_data.repository_id,
        source=finding.source,
        rule_id=rule_id,
        title=title,
        description=description,
        file_path=finding.file_path,
        line_number=finding.line_number,
        severity=finding.severity,
        category=finding.category,
        confidence=finding.confidence,
        evidence_excerpt_redacted=redacted,
        evidence_digest_value=digest,
        symbol_qualified_name=symbol_name,
        final_severity=final_severity,
        final_category=finding.category,
        validation_notes=tuple(notes),
        location_type=location_type,
        location_base=location_base,
        original_index=original_index,
    )


def _assign_location_keys(prepared: list[_PreparedFinding]) -> list[ValidatedFinding]:
    """Resolve ordered ordinals, then construct fully validated findings."""

    groups: dict[tuple[str, str, str, AnalysisCategory, str, str], list[int]] = (
        defaultdict(list)
    )
    for index, candidate in enumerate(prepared):
        groups[
            (
                candidate.repository_id,
                candidate.file_path,
                candidate.rule_id,
                candidate.final_category,
                candidate.location_type,
                candidate.location_base,
            )
        ].append(index)

    resolved: list[ValidatedFinding | None] = [None] * len(prepared)
    for indexes in groups.values():
        indexes.sort(
            key=lambda index: (
                prepared[index].line_number or 0,
                _SOURCE_RANK[prepared[index].source],
                prepared[index].title,
                prepared[index].original_index,
            )
        )
        location_type = prepared[indexes[0]].location_type
        ordinal_by_line: dict[int, int] = {}
        if location_type != "symbol":
            lines = sorted({prepared[index].line_number or 0 for index in indexes})
            ordinal_by_line = {
                line_number: ordinal for ordinal, line_number in enumerate(lines, 1)
            }
        for index in indexes:
            candidate = prepared[index]
            if candidate.location_type == "symbol":
                location_key = candidate.location_base
            elif candidate.location_type == "evidence_anchor":
                line_number = candidate.line_number or 0
                location_key = canonical_json(
                    [
                        "evidence_anchor",
                        candidate.location_base,
                        ordinal_by_line[line_number],
                    ]
                )
            else:
                line_number = candidate.line_number or 0
                location_key = canonical_json(
                    [
                        "line_bucket",
                        int(candidate.location_base),
                        ordinal_by_line[line_number],
                    ]
                )
            fingerprint = compute_fingerprint(
                candidate.repository_id,
                candidate.file_path,
                candidate.rule_id,
                candidate.final_category,
                location_key,
            )
            resolved[index] = ValidatedFinding(
                repository_id=candidate.repository_id,
                source=candidate.source,
                rule_id=candidate.rule_id,
                title=candidate.title,
                description=candidate.description,
                file_path=candidate.file_path,
                line_number=candidate.line_number,
                severity=candidate.severity,
                category=candidate.category,
                confidence=candidate.confidence,
                evidence_excerpt_redacted=candidate.evidence_excerpt_redacted,
                evidence_digest=candidate.evidence_digest_value,
                fingerprint=fingerprint,
                symbol_qualified_name=candidate.symbol_qualified_name,
                location_key=location_key,
                location_source=candidate.location_type,
                final_severity=candidate.final_severity,
                final_category=candidate.final_category,
                validation_notes=list(candidate.validation_notes),
            )
    return [item for item in resolved if item is not None]


def process_findings(
    input_data: BoundedAnalysisInput,
    raw_findings: Iterable[RawFinding],
    limits: AnalysisLimits,
    issues: list[AnalysisIssue],
) -> list[ValidatedFinding]:
    """Validate, locate, fingerprint, deduplicate, and sort raw findings."""

    prepared: list[_PreparedFinding] = []
    rejected = 0
    for original_index, raw in enumerate(raw_findings):
        candidate = _validate_candidate(raw, input_data, limits, original_index)
        if candidate is None:
            rejected += 1
            continue
        prepared.append(candidate)

    if rejected:
        issues.append(
            issue(
                "finding_validation_rejected",
                "One or more candidate findings failed validation.",
            )
        )

    validated_findings = _assign_location_keys(prepared)

    grouped: dict[str, list[ValidatedFinding]] = defaultdict(list)
    for finding in validated_findings:
        grouped[finding.fingerprint].append(finding)

    deduplicated: list[ValidatedFinding] = []
    duplicate_count = 0
    for fingerprint in sorted(grouped):
        candidates = grouped[fingerprint]
        candidates.sort(
            key=lambda item: (
                _SOURCE_RANK[item.source],
                -_SEVERITY_RANK[item.final_severity],
                item.line_number or 0,
                item.title,
            )
        )
        kept = candidates[0]
        if len(candidates) > 1:
            duplicate_count += 1
            notes = list(kept.validation_notes)
            for duplicate in candidates[1:]:
                for note in duplicate.validation_notes:
                    if note not in notes:
                        notes.append(note)
            kept.validation_notes = notes
        deduplicated.append(kept)

    if duplicate_count:
        issues.append(
            issue("duplicate_merged", "One or more duplicate findings were merged.")
        )

    if any(
        "critical AI severity downgraded to high" in item.validation_notes
        for item in deduplicated
    ):
        issues.append(
            issue("severity_normalized", "An AI severity was normalized by policy.")
        )

    deduplicated.sort(
        key=lambda item: (
            item.file_path,
            item.line_number or 0,
            item.rule_id,
            item.fingerprint,
        )
    )
    if len(deduplicated) > limits.max_persisted_findings:
        deduplicated = deduplicated[: limits.max_persisted_findings]
        issues.append(
            issue("finding_limit_exceeded", "Finding output was limited by policy.")
        )
    return deduplicated


def build_summary(
    input_data: BoundedAnalysisInput,
    raw_finding_count: int,
    findings: list[ValidatedFinding],
    analyzers: list[ToolStatus],
    provider_name: str,
    outcome: AnalysisOutcome,
) -> AnalysisSummary:
    """Build deterministic in-memory summary statistics."""

    severity_counts = Counter(item.final_severity for item in findings)
    category_counts = Counter(item.final_category for item in findings)
    parsed_count = sum(
        1 for file in input_data.files if file.understanding.parse_status == "parsed"
    )
    return AnalysisSummary(
        files_analyzed=parsed_count,
        files_skipped=len(input_data.skipped_paths),
        files_errored=len(input_data.error_paths),
        raw_finding_count=raw_finding_count,
        validated_finding_count=len(findings),
        counts_by_severity=dict(sorted(severity_counts.items())),
        counts_by_category=dict(sorted(category_counts.items())),
        analyzers=analyzers,
        provider_name=provider_name,
        partial=outcome == "partial_static",
    )


def build_result(
    input_data: BoundedAnalysisInput,
    findings: list[ValidatedFinding],
    outcome: AnalysisOutcome,
    issues: list[AnalysisIssue],
    analyzers: list[ToolStatus],
    raw_finding_count: int,
    provider_name: str,
    started_at: datetime,
    completed_at: datetime,
    error_message: str | None = None,
) -> RepositoryAnalysisResult:
    """Construct the immutable-in-practice in-memory analysis result."""

    summary = build_summary(
        input_data,
        raw_finding_count,
        findings,
        analyzers,
        provider_name,
        outcome,
    )
    if error_message and len(error_message) > 2000:
        error_message = error_message[:2000]
    return RepositoryAnalysisResult(
        repository_id=input_data.repository_id,
        github_repo_id=input_data.github_repo_id,
        commit_sha=input_data.commit_sha,
        input_digest=input_data.input_digest,
        understanding_digest=input_data.understanding_digest,
        outcome=outcome,
        findings=findings,
        summary=summary,
        issues=issues,
        error_message=error_message,
        started_at=started_at,
        completed_at=completed_at,
    )


__all__ = [
    "build_result",
    "build_summary",
    "compute_fingerprint",
    "evidence_digest",
    "issue",
    "normalize_rule_id",
    "process_findings",
    "redact_text",
    "resolve_symbol_location",
]
