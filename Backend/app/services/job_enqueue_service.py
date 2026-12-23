"""Centralized, idempotent enqueue service for executable background jobs.

Scope of this module (Day 5, Phase 2):

- Validate and persist a ``queued`` executable job in one caller-owned
  transaction.
- Make enqueueing idempotent through the ``jobs.idempotency_key`` unique
  constraint, including the concurrent-duplicate race.
- Enforce the job/payload contract before anything reaches the database.

Explicitly out of scope: claiming, leases, heartbeats, reapers, retry
scheduling, and worker execution. A job created here is only a durable
``queued`` row.

Transaction contract
--------------------
``enqueue_executable_job`` never calls ``Session.commit`` or
``Session.rollback``; the caller owns the outer transaction. It uses a
connection-level SAVEPOINT and a Core ``INSERT`` so opening the savepoint
cannot flush unrelated pending ORM objects (``Session.begin_nested()`` does
flush them unconditionally), and it wraps its ORM reads in
``Session.no_autoflush`` so the guarantee does not depend on the caller's
session configuration. A duplicate-key race is recovered by rolling back only
that savepoint. The Core insert is guarded by the same lifecycle and
attempt-budget validators used by the ORM listeners, and by the database CHECK
constraints.

No external I/O happens here. Callers must resolve GitHub metadata and
credentials *before* opening the database transaction; this service only
writes to ``jobs``.

Lock order contract
-------------------
When a caller needs more than one lock, acquire them in this order:

    GitHubInstallation -> UserInstallationAccess -> Repository -> Job

This service only touches ``jobs``, and it never acquires an
installation/access/repository lock. It is therefore safe to call at the end
of a transaction that already holds those domain locks. Do not call it before
acquiring installation/access locks: its idempotency index insert/wait would
then precede them. The recovery read uses ``SELECT ... FOR UPDATE`` on the
``jobs`` row, which is still a Job lock and must remain last.

Attempt-counter semantics
-------------------------
``max_attempts`` is required and must be an integer between 1 and the
signed 32-bit MySQL ``INT`` maximum. It is the total number of execution
starts allowed, including the first. ``attempts`` starts at zero and counts
*execution starts/claims already consumed*; it is never a count of completed
runs. A future claim increments ``attempts`` atomically, while lease/reaper
recovery requeues the already-counted start without incrementing again.
Automatic retry is allowed only while ``attempts < max_attempts``, so
``max_attempts=1`` permits exactly one execution start. Once ``attempts``
reaches ``max_attempts``, the next failure is terminal (``exhausted``). This
matches ``app.core.job_lifecycle.can_automatically_retry`` and the
``ck_jobs_attempt_budget`` database CHECK.

Idempotency contract
--------------------
Keys are caller-supplied, bounded to 255 characters, and must be namespaced
as ``<namespace>:<value>`` (for example ``repo-snapshot:<id>`` or
``analysis-run:<id>``). Both namespace and value are lowercase only; uppercase
is rejected rather than normalised. The marker namespaces ``github-webhook``
and ``github-installation-claim`` are reserved, so executable jobs cannot
impersonate marker rows. Secret-shaped values are rejected in keys as well as
in payloads. The MySQL column/index uses a binary collation, and duplicate
recovery additionally verifies exact key equality before returning a row.

- Same key + same ``job_type`` + same normalised payload: return the existing
  row unchanged (its persisted ``max_attempts`` remains authoritative).
- Same key + different ``job_type`` or payload: raise
  ``JobIdempotencyConflictError``.
- Concurrent duplicates: the unique index serialises them; the loser recovers
  the winner's committed row. Only an ``idempotency_key`` unique violation is
  recovered - any other ``IntegrityError`` is re-raised.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import insert, inspect, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    JobEnqueueValidationError,
    JobIdempotencyConflictError,
)
from app.core.job_lifecycle import (
    EXECUTABLE_JOB_TYPES,
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_QUEUED,
    MARKER_IDEMPOTENCY_NAMESPACE_INSTALLATION_CLAIM,
    MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK,
    MAX_ATTEMPTS,
    validate_attempt_budget,
    validate_job_state,
)
from app.models.job import Job
from app.schemas.job import AnalysisRunPayload, RepoSnapshotSyncPayload

# Small executable payloads only. Workers receive identifiers, never large
# documents or credentials.
MAX_PAYLOAD_BYTES = 16 * 1024

# Matches the ``jobs.idempotency_key`` column (String(255)).
MAX_IDEMPOTENCY_KEY_LENGTH = 255

# ``jobs.max_attempts`` is a signed 32-bit MySQL ``INT``. ``MAX_ATTEMPTS`` is
# imported from the lifecycle contract so the service, ORM validator, and DB
# CHECK all agree on the same bound.

# ``<namespace>:<value>``. Namespace and value are lowercase only. The
# namespace is 1-32 lowercase characters and may
# contain hyphens or underscores (matching the job-type naming style); the
# value starts lowercase alphanumeric and may contain ``.``, ``_``, ``-``, and
# ``:``. The lengths add up to at most 255 characters. Lowercase-only keys
# are the executable-job contract; the DB binary collation makes the physical
# unique index exact as well.
_IDEMPOTENCY_KEY_PATTERN = re.compile(
    r"\A[a-z][a-z0-9_-]{0,31}:[a-z0-9][a-z0-9._:-]{0,221}\Z"
)

# Marker producers own these prefixes. The constants live in the lifecycle
# contract so producers and this validator cannot drift apart.
_RESERVED_IDEMPOTENCY_NAMESPACES = frozenset(
    {
        MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK,
        MARKER_IDEMPOTENCY_NAMESPACE_INSTALLATION_CLAIM,
    }
)

_PAYLOAD_MODELS = {
    "repo_snapshot_sync": RepoSnapshotSyncPayload,
    "analysis_run": AnalysisRunPayload,
}

# Defence in depth on top of ``extra="forbid"``: reject secret-looking field
# names and credential-shaped values even if a future payload schema grows.
_SECRET_KEY_MARKERS = (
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
_SECRET_VALUE_PATTERNS = (
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bbearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE),
    # Lowercase idempotency keys cannot contain whitespace, so also reject
    # bearer-shaped tokens joined with ``_``, ``-``, or ``:``.
    re.compile(r"\bbearer[_:-][A-Za-z0-9._~+/-]{20,}=*", re.IGNORECASE),
)


def enqueue_executable_job(
    db: Session,
    job_type: str,
    payload: Mapping[str, object],
    idempotency_key: str,
    max_attempts: int,
) -> Job:
    """Create (or return) a ``queued`` executable job.

    The caller owns ``db``'s transaction: this function never commits or rolls
    back the caller's transaction. It does not perform HTTP calls, claim jobs,
    or schedule retries.

    ``payload`` must match the registered contract for ``job_type``:
    ``repo_snapshot_sync`` requires ``repository_id`` and ``user_id``;
    ``analysis_run`` requires ``repository_id``, ``user_id``, and
    ``commit_sha``. Unknown fields, wrong types, secret material, oversized
    payloads, and non-JSON values are rejected.

    Returns the newly inserted ``Job`` or the existing job that owns
    ``idempotency_key``. Raises ``JobEnqueueValidationError`` for an invalid
    request and ``JobIdempotencyConflictError`` when the key is reused for a
    different operation. Unrelated ``IntegrityError`` exceptions propagate.
    """
    # Autoflush is a caller-level setting. Do not rely on it being disabled:
    # no_autoflush suppresses it for every ORM read below and restores the
    # previous value on all exit paths, without committing or rolling back.
    with db.no_autoflush:
        return _enqueue_in_caller_transaction(
            db, job_type, payload, idempotency_key, max_attempts
        )


def _enqueue_in_caller_transaction(
    db: Session,
    job_type: str,
    payload: Mapping[str, object],
    idempotency_key: str,
    max_attempts: int,
) -> Job:
    """Implementation body; always invoked inside ``db.no_autoflush``."""
    normalised_type = _validate_job_type(job_type)
    normalised_payload = _validate_payload(normalised_type, payload)
    normalised_key = _validate_idempotency_key(idempotency_key)
    normalised_max_attempts = _validate_max_attempts(max_attempts)

    existing = _load_job_by_key(db, normalised_key)
    if existing is not None:
        return _resolve_existing(
            existing, normalised_key, normalised_type, normalised_payload
        )

    job_values = {
        "id": _new_job_id(),
        "job_kind": JOB_KIND_EXECUTABLE,
        "job_type": normalised_type,
        "payload": normalised_payload,
        "status": JOB_STATUS_QUEUED,
        "attempts": 0,
        "max_attempts": normalised_max_attempts,
        "available_at": _now(),
        "idempotency_key": normalised_key,
    }

    try:
        # Connection-level SAVEPOINT: unlike Session.begin_nested(), this does
        # not flush unrelated pending ORM objects before the savepoint opens.
        _insert_job_row(db, job_values)
    except IntegrityError as exc:
        if not _is_idempotency_key_conflict(exc, db):
            # A primary-key collision, a CHECK violation, or any other
            # integrity failure is not an idempotency race. Never swallow it.
            raise
        # The winner committed while our insert waited on the unique index.
        # A locking read sees the latest committed row even under MySQL's
        # REPEATABLE READ snapshot.
        existing = _load_job_by_key(db, normalised_key, for_update=True)
        if existing is None:
            raise
        return _resolve_existing(
            existing, normalised_key, normalised_type, normalised_payload
        )

    # Load the inserted row back into the caller's session. The primary-key
    # lookup uses the identity map first, so a caller-held instance is reused
    # rather than duplicated; the key lookup is the fallback for drivers whose
    # key comparison differs from the application's exact contract.
    created = db.get(Job, job_values["id"])
    if created is None:
        created = _load_job_by_key(db, normalised_key)
    if created is None:
        # Defensive fallback: the insert is visible to its own transaction, so
        # this should be unreachable unless a driver changes visibility.
        # merge() reuses the identity-mapped/DB row for this primary key and
        # returns a session-managed instance; it never creates a second
        # instance for the same PK. no_autoflush keeps caller state untouched.
        created = db.merge(Job(**job_values))
    return created


# --- validation ---


def _validate_job_type(job_type: object) -> str:
    if (
        not isinstance(job_type, str)
        or job_type not in EXECUTABLE_JOB_TYPES
        or job_type not in _PAYLOAD_MODELS
    ):
        raise JobEnqueueValidationError("Unsupported executable job type.")
    return job_type


def _validate_payload(
    job_type: str,
    payload: object,
) -> dict[str, object]:
    if not isinstance(payload, Mapping):
        raise JobEnqueueValidationError("Job payload must be a mapping.")
    if any(not isinstance(key, str) for key in payload):
        raise JobEnqueueValidationError("Job payload keys must be strings.")

    model = _PAYLOAD_MODELS[job_type]
    try:
        validated = model.model_validate(dict(payload))
    except ValidationError:
        # Pydantic may include the rejected input in its error details. The
        # service exposes only a safe, generic message.
        raise JobEnqueueValidationError("Job payload is invalid.") from None

    normalised = validated.model_dump()
    _reject_secret_material(normalised)
    _serialize_payload(normalised)
    return normalised


def _validate_idempotency_key(idempotency_key: object) -> str:
    if (
        not isinstance(idempotency_key, str)
        or not 1 <= len(idempotency_key) <= MAX_IDEMPOTENCY_KEY_LENGTH
        or not _IDEMPOTENCY_KEY_PATTERN.fullmatch(idempotency_key)
    ):
        raise JobEnqueueValidationError(
            "Idempotency key must be a bounded, lowercase, namespaced key "
            "of the form 'namespace:value'."
        )
    namespace = idempotency_key.split(":", 1)[0]
    if namespace in _RESERVED_IDEMPOTENCY_NAMESPACES:
        raise JobEnqueueValidationError(
            "The idempotency key namespace is reserved for marker jobs."
        )
    _reject_secret_value(idempotency_key)
    return idempotency_key


def _validate_max_attempts(max_attempts: object) -> int:
    # bool is an int subclass; True must not silently become max_attempts=1.
    if (
        isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or not 1 <= max_attempts <= MAX_ATTEMPTS
    ):
        raise JobEnqueueValidationError(
            f"max_attempts must be an integer between 1 and {MAX_ATTEMPTS}."
        )
    return max_attempts


def _reject_secret_value(value: str, *, context: str = "Job payload") -> None:
    if any(pattern.search(value) for pattern in _SECRET_VALUE_PATTERNS):
        raise JobEnqueueValidationError(
            f"{context} must not contain credentials or secrets."
        )


def _reject_secret_material(payload: Mapping[str, object]) -> None:
    for key, value in payload.items():
        lowered = key.lower()
        if any(marker in lowered for marker in _SECRET_KEY_MARKERS):
            raise JobEnqueueValidationError(
                "Job payload must not contain credentials or secrets."
            )
        if isinstance(value, str):
            _reject_secret_value(value)


def _serialize_payload(payload: object) -> str:
    try:
        encoded = json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        raise JobEnqueueValidationError(
            "Job payload must be JSON-serializable."
        ) from None
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise JobEnqueueValidationError("Job payload exceeds the maximum allowed size.")
    return encoded


# --- persistence helpers ---


def _insert_job_row(db: Session, job_values: Mapping[str, object]) -> None:
    """Insert one queued executable row without flushing caller ORM state.

    A Core insert bypasses ORM listeners, so the same lifecycle and attempt
    validators are invoked explicitly. Database CHECK constraints remain the
    second line of defence.
    """
    validate_job_state(
        job_values["job_kind"],
        job_values["job_type"],
        job_values["status"],
    )
    validate_attempt_budget(
        job_values["attempts"],
        job_values["max_attempts"],
    )
    connection = db.connection()
    with connection.begin_nested():
        connection.execute(insert(Job.__table__).values(**job_values))


def _load_job_by_key(
    db: Session,
    idempotency_key: str,
    *,
    for_update: bool = False,
) -> Job | None:
    # populate_existing refreshes an already identity-mapped row instead of
    # returning stale attributes, so a caller that preloaded this key cannot
    # receive a false idempotency conflict (or a stale payload on recovery).
    statement = (
        select(Job)
        .where(Job.idempotency_key == idempotency_key)
        .execution_options(populate_existing=True)
    )
    if for_update:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _resolve_existing(
    existing: Job,
    idempotency_key: str,
    job_type: str,
    payload: Mapping[str, object],
) -> Job:
    # The binary unique index is exact, but keep byte-for-byte equality as an
    # explicit defence in depth: a legacy row from before the collation
    # migration must never satisfy a differently-cased request.
    if existing.idempotency_key != idempotency_key:
        raise JobIdempotencyConflictError()
    if existing.job_kind != JOB_KIND_EXECUTABLE or existing.job_type != job_type:
        raise JobIdempotencyConflictError()
    try:
        same_payload = _serialize_payload(existing.payload) == _serialize_payload(
            payload
        )
    except JobEnqueueValidationError:
        same_payload = False
    if not same_payload:
        raise JobIdempotencyConflictError()
    return existing


_MYSQL_DUPLICATE_ENTRY = 1062
_IDEMPOTENCY_KEY_COLUMN = "idempotency_key"
_DUPLICATE_KEY_PATTERN = re.compile(r"for key ['\"]([^'\"]+)['\"]", re.IGNORECASE)


def _idempotency_index_names(db: Session | None) -> set[str]:
    """Return the DB index/constraint names that protect the key column."""
    names = {_IDEMPOTENCY_KEY_COLUMN}
    if db is None:
        return names
    try:
        inspector = inspect(db.get_bind())
        candidates = list(inspector.get_indexes("jobs"))
        candidates.extend(inspector.get_unique_constraints("jobs"))
        for candidate in candidates:
            columns = tuple(candidate.get("column_names") or ())
            name = candidate.get("name")
            is_unique = (
                candidate.get("unique") in (True, 1) or "unique" not in candidate
            )
            if name and is_unique and columns == (_IDEMPOTENCY_KEY_COLUMN,):
                names.add(str(name))
    except SQLAlchemyError:
        # Reflection is best-effort; the column-name fallback above still
        # prevents unrelated constraints from being treated as key conflicts.
        pass
    return {name.lower() for name in names}


def _duplicate_key_names(args: tuple) -> set[str]:
    """Extract index names from a structured duplicate-entry detail string."""
    detail = " ".join(str(argument) for argument in args[1:]).lower()
    return {
        match.split(".")[-1].strip("`\"'")
        for match in _DUPLICATE_KEY_PATTERN.findall(detail)
    }


def _is_idempotency_key_conflict(
    exc: IntegrityError,
    db: Session | None = None,
) -> bool:
    """Return True only for a duplicate on the idempotency unique index.

    PyMySQL exposes MySQL error 1062 and the conflicting key name in
    ``exc.orig.args``; that structured path is preferred. SQLite does not
    provide an error code, so its backend-specific message is handled as a
    narrow fallback.
    """
    original = getattr(exc, "orig", exc)
    args = getattr(original, "args", ())
    if args and isinstance(args[0], int):
        if args[0] != _MYSQL_DUPLICATE_ENTRY:
            return False
        conflicting = _duplicate_key_names(args)
        return bool(conflicting & _idempotency_index_names(db))

    message = str(original).lower()
    if _IDEMPOTENCY_KEY_COLUMN not in message:
        return False
    return "unique" in message or "duplicate" in message


def _new_job_id() -> str:
    return str(uuid4())


def _now() -> datetime:
    """Return a UTC datetime compatible with the existing naive DB columns."""
    return datetime.now(UTC).replace(tzinfo=None)


__all__ = [
    "MAX_ATTEMPTS",
    "MAX_IDEMPOTENCY_KEY_LENGTH",
    "MAX_PAYLOAD_BYTES",
    "enqueue_executable_job",
]
