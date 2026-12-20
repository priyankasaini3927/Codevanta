"""Validation for atomic executable-job claim requests.

This module is deliberately database-free. It validates the inputs that a
future claim service will need, using the same validators and constants as
read-only discovery and the worker contracts, so validation cannot drift from
the lifecycle and batch-size rules already enforced elsewhere.

Atomic claiming itself is NOT implemented here. This module performs no SQL,
no session operations, no lease-token generation, and no clock lookups.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.worker.contracts import _validate_worker_id
from app.worker.discovery import (
    DEFAULT_DISCOVERY_LIMIT,
    _validate_job_type_filter,
    _validate_limit,
    _validate_now,
)


@dataclass(frozen=True, slots=True)
class ValidatedClaimRequest:
    """Immutable, fully validated inputs for one claim request."""

    now: datetime
    worker_id: str
    lease_seconds: int
    limit: int
    job_type: str | None


def _validate_lease_seconds(value: object) -> int:
    """Return a positive integer lease duration; reject bools explicitly."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("lease_seconds must be an integer")
    if value <= 0:
        raise ValueError("lease_seconds must be greater than zero")
    return value


def validate_claim_request(
    now: object,
    *,
    worker_id: object,
    lease_seconds: object,
    limit: object = DEFAULT_DISCOVERY_LIMIT,
    job_type: object = None,
) -> ValidatedClaimRequest:
    """Validate claim inputs without touching the database or generating a token.

    ``now`` must be a naive UTC datetime, ``worker_id`` must satisfy the worker
    contract's worker-id rules, ``lease_seconds`` must be a positive integer,
    ``limit`` must satisfy discovery's batch-size rules, and ``job_type`` must
    be ``None`` or a registered executable job type. Existing validators are
    reused directly; no value is silently converted or normalised except the
    worker-id trimming already performed by the worker contract validator.
    """
    validated_now = _validate_now(now)
    validated_worker_id = _validate_worker_id(worker_id)
    validated_lease_seconds = _validate_lease_seconds(lease_seconds)
    validated_limit = _validate_limit(limit)
    validated_job_type = _validate_job_type_filter(job_type)

    return ValidatedClaimRequest(
        now=validated_now,
        worker_id=validated_worker_id,
        lease_seconds=validated_lease_seconds,
        limit=validated_limit,
        job_type=validated_job_type,
    )


__all__ = ["ValidatedClaimRequest", "validate_claim_request"]
