"""Worker execution contracts.

These are internal runtime contracts for the future MySQL-backed single-process
worker. They define typed, validated handoff objects between claim/runtime code
and job handlers. They do not execute jobs, access the database, call GitHub,
or transition job lifecycle state.

Payloads are JSON snapshots. They are strictly type-checked, recursively
frozen, and revalidated against the registered ``app.schemas.job`` payload
models before a handler can see them.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NoReturn, Protocol
from uuid import UUID

from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.core.job_lifecycle import (
    EXECUTABLE_JOB_TYPES,
    MARKER_JOB_TYPES,
    is_executable_job_type,
    validate_attempt_budget,
)
from app.schemas.job import AnalysisRunPayload, RepoSnapshotSyncPayload
from app.worker.errors import (
    SECRET_KEY_MARKERS,
    validate_error_code,
    validate_error_message,
    validate_safe_text,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

# The Pydantic models in app.schemas.job are the single payload contract. This
# mapping only selects the already-registered model for a validated job type;
# it must fail closed if a lifecycle type is added without its schema.
_PAYLOAD_MODELS: dict[str, type[BaseModel]] = {
    "repo_snapshot_sync": RepoSnapshotSyncPayload,
    "analysis_run": AnalysisRunPayload,
}


class JobFailureClass(StrEnum):
    """Worker-owned classification for a failed execution outcome."""

    RETRYABLE = "retryable"
    TERMINAL = "terminal"


class JobOutcome(StrEnum):
    """Typed execution outcome returned by a handler."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"


def _invalid(message: str) -> NoReturn:
    """Raise a safe ValueError with suppressed implicit chaining."""

    raise ValueError(message) from None


def _validate_job_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        _invalid("job_id must be a non-empty string")
    job_id = value.strip()
    if len(job_id) > 36:
        _invalid("job_id must be 36 characters or fewer")
    return job_id


def _validate_executable_job_type(value: object) -> str:
    # Only an exact built-in str may reach the registry lookups below. A str
    # subclass could otherwise override __hash__/__eq__ and select a different
    # payload schema than the canonical job_type text stored on ClaimedJob.
    if type(value) is not str or not value:
        _invalid("job_type must be a registered executable job type")
    if value in MARKER_JOB_TYPES or not is_executable_job_type(value):
        _invalid("job_type must be a registered executable job type")
    if value not in EXECUTABLE_JOB_TYPES:
        _invalid("job_type must be a registered executable job type")
    return value


def _validate_lease_token(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("lease_token must be a canonical UUID string") from None  # noqa: TRY004 - preserve ValueError-based contract validation
    try:
        parsed = UUID(value)
    except (AttributeError, TypeError, ValueError):
        raise ValueError("lease_token must be a canonical UUID string") from None
    canonical = str(parsed)
    if value != canonical:
        _invalid("lease_token must be a canonical UUID string")
    return canonical


def _validate_utc_datetime(value: object, *, name: str) -> datetime:
    if not isinstance(value, datetime):
        _invalid(f"{name} must be a datetime")
    if value.tzinfo is not None:
        _invalid(f"{name} must be a naive UTC datetime")
    return value


def _validate_worker_id(value: object) -> str:
    if not isinstance(value, str):
        _invalid("worker_id must be a non-empty string")
    worker_id = value.strip()
    if not worker_id:
        _invalid("worker_id must be a non-empty string")
    if len(worker_id) > 64:
        _invalid("worker_id must be 64 characters or fewer")
    if not re.fullmatch(r"[A-Za-z0-9._:-]+", worker_id):
        _invalid("worker_id contains invalid characters")
    return worker_id


def _freeze_payload_value(value: object) -> Any:
    """Return an immutable JSON-native representation of ``value``.

    Only exact JSON-native Python types are accepted. In particular, tuples,
    sets, bytearray, memoryview, deque, enums, and custom objects are rejected
    instead of being copied behind a read-only mapping.
    """

    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            _invalid("payload contains a non-finite float")
        return value
    if isinstance(value, Mapping):
        return MappingProxyType(_freeze_payload_mapping(value))
    if isinstance(value, list):
        return tuple(_freeze_payload_value(item) for item in value)
    _invalid("payload contains an unsupported value type")


def _freeze_payload_mapping(payload: Mapping[object, object]) -> dict[str, Any]:
    """Build a new plain dict with strict keys and recursively frozen values."""

    frozen: dict[str, Any] = {}
    for key, value in payload.items():
        if type(key) is not str:
            _invalid("payload keys must be strings")
        if key in frozen:
            _invalid("payload contains duplicate keys")
        if any(marker in key.lower() for marker in SECRET_KEY_MARKERS):
            _invalid("payload contains unsafe key material")
        frozen[key] = _freeze_payload_value(value)
    return frozen


def _freeze_payload(payload: object) -> Mapping[str, Any]:
    """Strictly copy a JSON payload into a deeply immutable mapping."""

    if not isinstance(payload, Mapping):
        _invalid("payload must be a mapping")
    return MappingProxyType(_freeze_payload_mapping(payload))


def _plain_for_validation(value: Any) -> Any:
    """Convert frozen containers back to JSON-like containers for Pydantic."""

    if isinstance(value, Mapping):
        return {key: _plain_for_validation(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain_for_validation(item) for item in value]
    return value


def _prepare_payload(payload: object, job_type: str) -> Mapping[str, Any]:
    """Freeze and revalidate a payload using the registered schema model."""

    frozen = _freeze_payload(payload)
    model = _PAYLOAD_MODELS.get(job_type)
    if model is None:
        _invalid("job type has no registered payload contract")
    try:
        validated = model.model_validate(_plain_for_validation(frozen))
    except ValidationError:
        raise ValueError("payload does not match the registered job contract") from None
    return _freeze_payload(validated.model_dump())


def _validate_error_code(value: object) -> str | None:
    if value is None:
        return None
    return validate_error_code(value)


def _validate_error_message(value: object) -> str | None:
    if value is None:
        return None
    return validate_error_message(value)


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    """Immutable snapshot of a claimed executable job row."""

    job_id: str
    job_type: str
    payload: Mapping[str, Any]
    attempts: int
    max_attempts: int
    lease_token: str
    lease_expires_at: datetime
    correlation_id: str | None = None
    available_at: datetime | None = None
    started_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "job_id", _validate_job_id(self.job_id))
        job_type = _validate_executable_job_type(self.job_type)
        object.__setattr__(self, "job_type", job_type)
        object.__setattr__(self, "payload", _prepare_payload(self.payload, job_type))
        validate_attempt_budget(self.attempts, self.max_attempts)
        object.__setattr__(self, "lease_token", _validate_lease_token(self.lease_token))
        object.__setattr__(
            self,
            "lease_expires_at",
            _validate_utc_datetime(self.lease_expires_at, name="lease_expires_at"),
        )
        if self.correlation_id is not None:
            correlation_id = validate_safe_text(
                self.correlation_id, field_name="correlation_id"
            )
            if len(correlation_id) > 100:
                _invalid("correlation_id exceeds maximum length")
            object.__setattr__(self, "correlation_id", correlation_id)
        if self.available_at is not None:
            object.__setattr__(
                self,
                "available_at",
                _validate_utc_datetime(self.available_at, name="available_at"),
            )
        if self.started_at is not None:
            object.__setattr__(
                self,
                "started_at",
                _validate_utc_datetime(self.started_at, name="started_at"),
            )


@dataclass(frozen=True, slots=True)
class JobExecutionContext:
    """Worker-owned execution context passed to a handler.

    The worker runtime owns session lifecycle and job state transitions.
    """

    job: ClaimedJob
    worker_id: str
    settings: Settings
    clock: Callable[[], datetime]
    session_factory: Callable[[], Session]

    def __post_init__(self) -> None:
        if not isinstance(self.job, ClaimedJob):
            _invalid("job must be a ClaimedJob")
        object.__setattr__(self, "worker_id", _validate_worker_id(self.worker_id))
        if not isinstance(self.settings, Settings):
            _invalid("settings must be a Settings instance")
        if not callable(self.clock):
            _invalid("clock must be callable")
        if not callable(self.session_factory):
            _invalid("session_factory must be callable")


@dataclass(frozen=True, slots=True)
class JobExecutionResult:
    """Typed handler outcome. Worker runtime owns lifecycle transitions."""

    outcome: JobOutcome
    error_code: str | None = None
    error_message: str | None = None
    failure_class: JobFailureClass | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, JobOutcome):
            _invalid("outcome must be a JobOutcome")
        object.__setattr__(self, "error_code", _validate_error_code(self.error_code))
        object.__setattr__(
            self, "error_message", _validate_error_message(self.error_message)
        )
        if self.failure_class is not None and not isinstance(
            self.failure_class, JobFailureClass
        ):
            _invalid("failure_class must be a JobFailureClass")

        if self.outcome == JobOutcome.SUCCEEDED:
            if self.failure_class is not None:
                _invalid("failure_class is not allowed for succeeded outcomes")
            if self.error_code is not None or self.error_message is not None:
                _invalid("error fields are not allowed for succeeded outcomes")
            return

        if self.failure_class is None:
            _invalid("failure_class is required for failed outcomes")
        if self.error_code is None:
            _invalid("error_code is required for failed outcomes")
        if self.error_message is None:
            _invalid("error_message is required for failed outcomes")


class JobHandler(Protocol):
    """Structural handler contract for worker-dispatched executable jobs."""

    job_type: str

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        """Execute one claimed job and return a typed outcome."""
