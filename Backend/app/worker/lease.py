"""Validation for lease ownership request DTOs.

This module is deliberately database-free. It validates the inputs required by
future heartbeat, completion, and failure services, reusing the existing worker
contract and claim validators so the lease contract cannot drift from the rest
of the worker foundation.

No SQL, session operations, transaction control, token generation, or clock
lookups happen here. The caller owns both validation and transaction lifetime.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.worker.claim import _validate_lease_seconds
from app.worker.contracts import (
    JobFailureClass,
    _validate_executable_job_type,
    _validate_job_id,
    _validate_lease_token,
    _validate_utc_datetime,
)
from app.worker.errors import validate_error_code, validate_error_message


def _validate_uuid4_lease_token(value: object) -> str:
    """Return a canonical UUID4 lease token string."""
    canonical = _validate_lease_token(value)
    if UUID(canonical).version != 4:
        raise ValueError("lease_token must be a canonical UUID4 string") from None
    return canonical


def _validate_second_precision_utc_datetime(
    value: object,
    *,
    name: str,
) -> datetime:
    """Return a naive UTC datetime with no sub-second component."""
    validated = _validate_utc_datetime(value, name=name)
    if validated.microsecond != 0:
        raise ValueError(f"{name} must use second precision") from None
    return validated


def _validate_failure_class(value: object) -> JobFailureClass:
    if not isinstance(value, JobFailureClass):
        raise ValueError(  # noqa: TRY004 - preserve ValueError-based validation contract
            "failure_class must be a JobFailureClass"
        ) from None
    return value


def _validate_lease_identity(
    job_id: object,
    job_type: object,
    lease_token: object,
) -> tuple[str, str, str]:
    return (
        _validate_job_id(job_id),
        _validate_executable_job_type(job_type),
        _validate_uuid4_lease_token(lease_token),
    )


@dataclass(frozen=True, slots=True)
class ValidatedHeartbeatRequest:
    """Immutable, fully validated inputs for one lease heartbeat."""

    job_id: str
    job_type: str
    lease_token: str
    now: datetime
    lease_seconds: int

    def __post_init__(self) -> None:
        (
            validated_job_id,
            validated_job_type,
            validated_token,
        ) = _validate_lease_identity(self.job_id, self.job_type, self.lease_token)
        object.__setattr__(self, "job_id", validated_job_id)
        object.__setattr__(self, "job_type", validated_job_type)
        object.__setattr__(self, "lease_token", validated_token)
        object.__setattr__(
            self,
            "now",
            _validate_second_precision_utc_datetime(self.now, name="now"),
        )
        object.__setattr__(
            self, "lease_seconds", _validate_lease_seconds(self.lease_seconds)
        )


@dataclass(frozen=True, slots=True)
class ValidatedCompletionRequest:
    """Immutable, fully validated inputs for one lease-owned completion."""

    job_id: str
    job_type: str
    lease_token: str
    now: datetime

    def __post_init__(self) -> None:
        (
            validated_job_id,
            validated_job_type,
            validated_token,
        ) = _validate_lease_identity(self.job_id, self.job_type, self.lease_token)
        object.__setattr__(self, "job_id", validated_job_id)
        object.__setattr__(self, "job_type", validated_job_type)
        object.__setattr__(self, "lease_token", validated_token)
        object.__setattr__(
            self,
            "now",
            _validate_second_precision_utc_datetime(self.now, name="now"),
        )


@dataclass(frozen=True, slots=True)
class ValidatedFailureRequest:
    """Immutable, fully validated inputs for one lease-owned failure.

    ``failure_class`` records retryability only. It is not a target status: the
    future failure service must choose the persisted transition from the current
    database row and remaining attempt budget.
    """

    job_id: str
    job_type: str
    lease_token: str
    now: datetime
    failure_class: JobFailureClass
    error_code: str
    error_message: str

    def __post_init__(self) -> None:
        (
            validated_job_id,
            validated_job_type,
            validated_token,
        ) = _validate_lease_identity(self.job_id, self.job_type, self.lease_token)
        object.__setattr__(self, "job_id", validated_job_id)
        object.__setattr__(self, "job_type", validated_job_type)
        object.__setattr__(self, "lease_token", validated_token)
        object.__setattr__(
            self,
            "now",
            _validate_second_precision_utc_datetime(self.now, name="now"),
        )
        object.__setattr__(
            self,
            "failure_class",
            _validate_failure_class(self.failure_class),
        )
        object.__setattr__(self, "error_code", validate_error_code(self.error_code))
        object.__setattr__(
            self,
            "error_message",
            validate_error_message(self.error_message),
        )


def validate_heartbeat_request(
    *,
    job_id: object,
    job_type: object,
    lease_token: object,
    now: object,
    lease_seconds: object,
) -> ValidatedHeartbeatRequest:
    """Validate a heartbeat request without touching the database."""
    return ValidatedHeartbeatRequest(
        job_id=job_id,
        job_type=job_type,
        lease_token=lease_token,
        now=now,
        lease_seconds=lease_seconds,
    )


def validate_completion_request(
    *,
    job_id: object,
    job_type: object,
    lease_token: object,
    now: object,
) -> ValidatedCompletionRequest:
    """Validate a completion request without touching the database."""
    return ValidatedCompletionRequest(
        job_id=job_id,
        job_type=job_type,
        lease_token=lease_token,
        now=now,
    )


def validate_failure_request(
    *,
    job_id: object,
    job_type: object,
    lease_token: object,
    now: object,
    failure_class: object,
    error_code: object,
    error_message: object,
) -> ValidatedFailureRequest:
    """Validate a failure request without touching the database."""
    return ValidatedFailureRequest(
        job_id=job_id,
        job_type=job_type,
        lease_token=lease_token,
        now=now,
        failure_class=failure_class,
        error_code=error_code,
        error_message=error_message,
    )


__all__ = [
    "ValidatedCompletionRequest",
    "ValidatedFailureRequest",
    "ValidatedHeartbeatRequest",
    "validate_completion_request",
    "validate_failure_request",
    "validate_heartbeat_request",
]
