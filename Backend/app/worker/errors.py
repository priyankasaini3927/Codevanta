"""Worker-domain typed errors.

These errors are used by worker/runtime boundary code to communicate safe,
classified failures. They do not schedule retries, claim jobs, or mutate
job lifecycle state.
"""

from __future__ import annotations

import re
import unicodedata

from app.core.exceptions import AppException

MAX_ERROR_CODE_LENGTH = 100
MAX_ERROR_MESSAGE_LENGTH = 500

# This mirrors the enqueue boundary's secret-key markers so a rejected payload
# key cannot slip through the worker handoff either.
SECRET_KEY_MARKERS = (
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "authorization",
    "private_key",
    "api_key",
    "apikey",
)

_SECRET_PATTERNS = (
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bbearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE),
    re.compile(r"\bbearer[_:-][A-Za-z0-9._~+/-]{20,}=*", re.IGNORECASE),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)
_CODE_PATTERN = re.compile(r"\A[a-z0-9][a-z0-9_.:-]{0,99}\Z")

# Ordinary space and tab are the only whitespace characters kept by the
# existing error-text contract; every other control/format character is unsafe.
_ALLOWED_WHITESPACE = frozenset({" ", "\t"})


def validate_safe_text(value: object, *, field_name: str) -> str:
    """Return stripped text containing only safe, non-control characters.

    Every failure is raised with ``from None`` so a rejected secret-bearing
    input cannot survive in a rendered traceback through implicit chaining.
    """

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string") from None
    text = value.strip()
    for char in text:
        codepoint = ord(char)
        if (
            codepoint < 0x20 and char not in _ALLOWED_WHITESPACE
        ) or 0x7F <= codepoint <= 0x9F:
            raise ValueError(f"{field_name} contains unsafe characters") from None
        if unicodedata.category(char) == "Cf" or (
            char.isspace() and char not in _ALLOWED_WHITESPACE
        ):
            raise ValueError(f"{field_name} contains unsafe characters") from None
    return text


def validate_safe_error_text(value: object, *, field_name: str) -> str:
    """Reject unsafe/secret-shaped error text.

    The value itself is never echoed back in validation errors.
    """

    text = validate_safe_text(value, field_name=field_name)
    lowered = text.lower()
    if any(marker in lowered for marker in SECRET_KEY_MARKERS):
        raise ValueError(f"{field_name} contains unsafe content") from None
    if any(pattern.search(text) for pattern in _SECRET_PATTERNS):
        raise ValueError(f"{field_name} contains unsafe content") from None
    return text


def validate_error_code(code: object) -> str:
    """Validate a safe, bounded, lowercase error code."""

    safe = validate_safe_error_text(code, field_name="error_code")
    if len(safe) > MAX_ERROR_CODE_LENGTH:
        raise ValueError("error_code exceeds maximum length") from None
    if not _CODE_PATTERN.fullmatch(safe):
        raise ValueError("error_code contains invalid characters") from None
    return safe


def validate_error_message(message: object) -> str:
    """Validate a safe, bounded error message."""

    safe = validate_safe_error_text(message, field_name="error_message")
    if len(safe) > MAX_ERROR_MESSAGE_LENGTH:
        raise ValueError("error_message exceeds maximum length") from None
    return safe


class WorkerJobError(AppException):
    """Base safe worker-domain error."""

    status_code = 500
    code = "worker_job_error"
    message = "Worker job execution failed."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
    ) -> None:
        safe_message = validate_error_message(message or self.message)
        safe_code = validate_error_code(code or self.code)
        super().__init__(message=safe_message, code=safe_code)


class RetryableJobError(WorkerJobError):
    """Safe error indicating the worker may retry according to policy."""

    code = "worker_job_retryable"
    message = "Worker job failed with a retryable error."


class TerminalJobError(WorkerJobError):
    """Safe error indicating the worker must not retry automatically."""

    code = "worker_job_terminal"
    message = "Worker job failed with a terminal error."


class LeaseLostError(WorkerJobError):
    """Safe error indicating lease ownership/fencing was lost."""

    code = "worker_lease_lost"
    message = "Worker job lease is no longer owned by this worker."
