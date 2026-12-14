"""Job lifecycle constants, invariants, and transition validation.

This module defines the Phase 1 contract for the background-job foundation.
It does not implement claiming, workers, schedulers, reapers, or handlers.

Rules:
- A ``marker`` job exists only for idempotency/coordination and keeps the
  legacy ``completed`` status.
- An ``executable`` job uses the executable status set and must be an
  explicitly registered executable type.
- Unknown kinds, types, or statuses fail closed.
"""

from __future__ import annotations

from datetime import datetime

# --- job categories ---

JOB_KIND_MARKER = "marker"
JOB_KIND_EXECUTABLE = "executable"
JOB_KINDS = frozenset({JOB_KIND_MARKER, JOB_KIND_EXECUTABLE})

# --- executable statuses ---

JOB_STATUS_QUEUED = "queued"
JOB_STATUS_RUNNING = "running"
JOB_STATUS_SUCCEEDED = "succeeded"
JOB_STATUS_FAILED = "failed"
JOB_STATUS_CANCELLED = "cancelled"
# Terminal state for a job that exhausted its attempts or hit a permanent,
# non-retryable failure. Only an explicit manual requeue may revive it.
JOB_STATUS_EXHAUSTED = "exhausted"

EXECUTABLE_JOB_STATUSES = frozenset(
    {
        JOB_STATUS_QUEUED,
        JOB_STATUS_RUNNING,
        JOB_STATUS_SUCCEEDED,
        JOB_STATUS_FAILED,
        JOB_STATUS_CANCELLED,
        JOB_STATUS_EXHAUSTED,
    }
)

# --- legacy marker status (preserved; do not reinterpret) ---

JOB_STATUS_COMPLETED = "completed"
MARKER_JOB_STATUSES = frozenset({JOB_STATUS_COMPLETED})

ALL_JOB_STATUSES = EXECUTABLE_JOB_STATUSES | MARKER_JOB_STATUSES

# Statuses that require no further automatic work. ``cancelled`` is terminal
# for automatic processing but may be manually requeued; ``failed`` may be
# retried while attempts remain.
TERMINAL_EXECUTABLE_STATUSES = frozenset(
    {JOB_STATUS_SUCCEEDED, JOB_STATUS_EXHAUSTED}
)

# --- job types ---

# Canonical marker types. Production services must use these constants instead
# of duplicating the literals.
MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY = "github_webhook_delivery"
MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM = "github_installation_claim"

MARKER_JOB_TYPES = frozenset(
    {
        MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
        MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
    }
)

# Initial executable job types. Handlers are not implemented in Phase 1.
EXECUTABLE_JOB_TYPES = frozenset(
    {
        "repo_snapshot_sync",
        "analysis_run",
    }
)

# --- manual requeue contract ---

# A manual requeue is an explicit operator action, not a worker retry. It must
# be audited by the caller (actor + reason) and resets the attempt budget so the
# revived job can make a fresh set of attempts.
MANUAL_REQUEUE_STATUSES = frozenset(
    {JOB_STATUS_FAILED, JOB_STATUS_CANCELLED, JOB_STATUS_EXHAUSTED}
)
MANUAL_REQUEUE_ATTEMPT_VALUE = 0

# --- transition table ---

# Conditional transitions (running/failed -> queued and running -> exhausted)
# are evaluated in ``can_transition_executable_status`` because they depend on
# the attempt budget and on whether the operation is an automatic retry or an
# explicit manual requeue.
_ALLOWED_EXECUTABLE_TRANSITIONS: dict[str, frozenset[str]] = {
    JOB_STATUS_QUEUED: frozenset({JOB_STATUS_RUNNING, JOB_STATUS_CANCELLED}),
    JOB_STATUS_RUNNING: frozenset(
        {
            JOB_STATUS_SUCCEEDED,
            JOB_STATUS_FAILED,
            JOB_STATUS_CANCELLED,
        }
    ),
    JOB_STATUS_FAILED: frozenset({JOB_STATUS_EXHAUSTED}),
    JOB_STATUS_CANCELLED: frozenset(),
    JOB_STATUS_EXHAUSTED: frozenset(),
    JOB_STATUS_SUCCEEDED: frozenset(),
}


# --- lookups ---


def is_marker_job_type(job_type: str) -> bool:
    return job_type in MARKER_JOB_TYPES


def is_executable_job_type(job_type: str) -> bool:
    return job_type in EXECUTABLE_JOB_TYPES


def is_known_job_status(status: str) -> bool:
    return status in ALL_JOB_STATUSES


def is_terminal_executable_status(status: str) -> bool:
    return status in TERMINAL_EXECUTABLE_STATUSES


# --- validation ---


def validate_job_kind(job_kind: str) -> None:
    if job_kind not in JOB_KINDS:
        raise ValueError(f"Unsupported job kind: {job_kind!r}")


def validate_job_status_for_kind(job_kind: str, status: str) -> None:
    """Validate status is compatible with the job kind.

    Markers preserve legacy ``completed``. Executable jobs use executable
    statuses only.
    """
    validate_job_kind(job_kind)
    if job_kind == JOB_KIND_MARKER:
        if status not in MARKER_JOB_STATUSES:
            raise ValueError(
                f"Invalid status {status!r} for marker job; "
                f"expected one of {sorted(MARKER_JOB_STATUSES)!r}"
            )
        return
    if status not in EXECUTABLE_JOB_STATUSES:
        raise ValueError(
            f"Invalid status {status!r} for executable job; "
            f"expected one of {sorted(EXECUTABLE_JOB_STATUSES)!r}"
        )


def validate_job_state(job_kind: str, job_type: str, status: str) -> None:
    """Validate kind, type, and status together and fail closed.

    This is the persistence-boundary invariant used by the ``Job`` ORM
    listeners and mirrored by a database CHECK constraint:

    - marker + registered marker type + ``completed``
    - executable + registered executable type + executable status

    Marker types are never accepted as executable and executable types are
    never accepted as marker. Unknown values raise ``ValueError``.
    """
    if not is_known_job_status(status):
        raise ValueError(f"Unsupported job status: {status!r}")
    validate_job_kind(job_kind)

    if job_kind == JOB_KIND_MARKER:
        if job_type not in MARKER_JOB_TYPES:
            raise ValueError(
                f"Unregistered marker job type: {job_type!r}; "
                f"expected one of {sorted(MARKER_JOB_TYPES)!r}"
            )
        if status not in MARKER_JOB_STATUSES:
            raise ValueError(
                f"Marker job status must be {JOB_STATUS_COMPLETED!r}, "
                f"got {status!r}"
            )
        return

    if job_type in MARKER_JOB_TYPES:
        raise ValueError(
            f"Marker job type {job_type!r} cannot be used by an executable job"
        )
    if job_type not in EXECUTABLE_JOB_TYPES:
        raise ValueError(
            f"Unregistered executable job type: {job_type!r}; "
            f"expected one of {sorted(EXECUTABLE_JOB_TYPES)!r}"
        )
    if status not in EXECUTABLE_JOB_STATUSES:
        raise ValueError(
            f"Executable job status cannot be {status!r}; "
            f"expected one of {sorted(EXECUTABLE_JOB_STATUSES)!r}"
        )


def can_automatically_retry(
    attempts: int,
    max_attempts: int,
    *,
    retryable: bool = True,
) -> bool:
    """Return True when an automatic retry is still within the attempt budget.

    Non-retryable failures never qualify, even when attempts remain.
    """
    if not retryable:
        return False
    try:
        return int(attempts) < int(max_attempts)
    except (TypeError, ValueError):
        return False


def next_failure_status(
    attempts: int,
    max_attempts: int,
    *,
    retryable: bool = True,
) -> str:
    """Return the state to record after a failure.

    ``failed`` means the job may still be retried automatically. ``exhausted``
    means no automatic retry is allowed and only a manual requeue can revive it.
    """
    if can_automatically_retry(attempts, max_attempts, retryable=retryable):
        return JOB_STATUS_FAILED
    return JOB_STATUS_EXHAUSTED


def can_manually_requeue(status: str) -> bool:
    """Return True when an explicit manual requeue may revive the job."""
    return status in MANUAL_REQUEUE_STATUSES


def manual_requeue_values(now: datetime) -> dict:
    """Return the field values for an explicit manual requeue.

    The caller is responsible for persisting these values and for writing an
    audit record that identifies the actor and reason. Attempts are reset to
    zero so the revived job receives a fresh budget. Lease/ownership fields are
    cleared because the previous execution is finished or abandoned.
    """
    return {
        "status": JOB_STATUS_QUEUED,
        "attempts": MANUAL_REQUEUE_ATTEMPT_VALUE,
        "available_at": now,
        "lease_token": None,
        "lease_expires_at": None,
        "started_at": None,
        "worker_heartbeat_at": None,
        "locked_at": None,
        "locked_by": None,
        "completed_at": None,
        "last_error": None,
        "error_code": None,
    }


def can_transition_executable_status(
    current: str,
    new: str,
    *,
    attempts: int = 0,
    max_attempts: int = 3,
    retryable: bool = True,
    manual: bool = False,
) -> bool:
    """Return True when an executable-job status transition is allowed.

    ``failed -> queued`` and ``running -> queued`` are automatic retries and
    require the attempt budget to remain. ``cancelled -> queued`` and
    ``exhausted -> queued`` require ``manual=True``. ``running -> exhausted``
    is allowed only when the job is not eligible for an automatic retry (or by
    an explicit manual action), so a permanent failure cannot bypass the
    attempt budget.
    """
    if (
        current not in EXECUTABLE_JOB_STATUSES
        or new not in EXECUTABLE_JOB_STATUSES
    ):
        return False

    if new == JOB_STATUS_QUEUED:
        if current in {JOB_STATUS_RUNNING, JOB_STATUS_FAILED}:
            return manual or can_automatically_retry(
                attempts, max_attempts, retryable=retryable
            )
        if current in {JOB_STATUS_CANCELLED, JOB_STATUS_EXHAUSTED}:
            return manual
        return False

    if current == JOB_STATUS_RUNNING and new == JOB_STATUS_EXHAUSTED:
        return manual or not can_automatically_retry(
            attempts, max_attempts, retryable=retryable
        )

    return new in _ALLOWED_EXECUTABLE_TRANSITIONS.get(current, frozenset())


def validate_executable_status_transition(
    current: str,
    new: str,
    *,
    attempts: int = 0,
    max_attempts: int = 3,
    retryable: bool = True,
    manual: bool = False,
) -> None:
    """Raise ValueError for an illegal executable-job status transition."""
    if not can_transition_executable_status(
        current,
        new,
        attempts=attempts,
        max_attempts=max_attempts,
        retryable=retryable,
        manual=manual,
    ):
        raise ValueError(
            f"Illegal executable job status transition: {current!r} -> {new!r} "
            f"(attempts={attempts}, max_attempts={max_attempts}, "
            f"retryable={retryable}, manual={manual})"
        )
