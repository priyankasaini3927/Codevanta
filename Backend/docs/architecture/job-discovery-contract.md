# Job Discovery Contract

## Purpose

This document defines the contract for discovering pending executable jobs.

Executable-job discovery is implemented in `app/worker/discovery.py` as a read-only query. The broader worker lifecycle now includes implemented atomic conditional-UPDATE claiming (with eligibility revalidation and lease acquisition), lease-token fencing for completion and failure, worker polling/runtime handler dispatch, and graceful shutdown coordination. Heartbeat renewal and expired-lease recovery exist as separate services but are not wired into `WorkerRuntime`; retry backoff scheduling remains unimplemented.

The authoritative lifecycle definitions remain in `app/core/job_lifecycle.py`. Database-level job invariants remain in `app/models/job.py` and the job migrations. This document does not introduce new lifecycle constants.

## Scope

Discovery is the read-only selection of executable jobs that are eligible for a future claim.

Discovery is not claiming.

## Eligibility criteria

A job is eligible for discovery only when all of the following are true:

1. `job_kind == JOB_KIND_EXECUTABLE`.
2. `job_type` belongs to `EXECUTABLE_JOB_TYPES`.
3. `status == JOB_STATUS_QUEUED`.
4. `available_at <= now`.
5. `attempts < max_attempts`.
6. `attempts >= 0`.
7. `max_attempts >= 1`.
8. `max_attempts <= MAX_ATTEMPTS`.

These criteria are grounded in the existing job lifecycle and attempt-budget contracts:

- `JOB_KIND_EXECUTABLE` identifies executable jobs.
- `EXECUTABLE_JOB_TYPES` is the registered executable job-type set defined by the lifecycle registry.
- `JOB_STATUS_QUEUED` is the executable status that means the job is waiting for execution eligibility.
- `available_at` is the earliest time the job is eligible for execution.
- `attempts` counts execution starts/claims already consumed; the lifecycle also defines `MIN_ATTEMPTS = 0`.
- `max_attempts` is the total execution-start budget, including the first start.
- `MAX_ATTEMPTS` is the maximum allowed `max_attempts` value in the lifecycle contract.
- `now` uses the existing naive-UTC datetime convention used by persisted job timestamps.

## Time eligibility boundary

- A job is eligible when `available_at <= now`.
- A job is not eligible when `available_at > now`.
- Equality MUST be included: a job whose `available_at` is exactly equal to `now` is eligible.
- `now` MUST be explicitly supplied by the discovery caller.
- `now` and persisted `available_at` MUST follow the existing naive UTC datetime convention.
- Discovery MUST NOT obtain the current time internally using system-clock functions.
- Discovery MUST NOT silently convert aware timestamps or mix timezone-aware and timezone-naive values.

## Exclusions

The following jobs are not eligible for discovery:

- Marker jobs. Marker jobs use `job_kind == JOB_KIND_MARKER`, registered marker types, and the legacy `completed` status; they are coordination/idempotency records, not executable work.
- Non-queued executable jobs. Executable jobs in `running`, `succeeded`, `failed`, `cancelled`, or `exhausted` status are outside discovery.
- Future-scheduled jobs. A queued executable job with `available_at` later than `now` is not eligible until its scheduled time is reached.
- Exhausted jobs. An exhausted job has no automatic execution attempts remaining (or reached a terminal non-retryable outcome) and is not eligible for discovery.

## Ordering

Eligible jobs MUST be ordered deterministically:

1. `available_at ASC`.
2. `id ASC` as a deterministic tie-breaker.

This ordering ensures:

- Earlier-eligible jobs are discovered before later-eligible jobs.
- Jobs with identical `available_at` values have stable ordering.
- Repeated discovery queries against an unchanged dataset return the same order.

Discovery must not use priority scheduling or additional ordering fields.

## Batch size limits

Discovery applies bounded batch-size validation:

- Default discovery limit: `10`.
- Minimum accepted limit: `1`.
- Maximum accepted limit: `100`.
- Both boundaries are inclusive.
- Boolean and non-integer inputs raise `TypeError`.
- Values below `1` or above `100` raise `ValueError`.
- The validated limit is applied to the SQL query.
- Batch-size validation does not change job state.

## Boundaries

- Discovery is read-only.
- Discovery does not claim jobs.
- Discovery does not increment attempts.
- Discovery does not modify status or lease fields.
- Discovery does not use `locked_at` or `locked_by` as executable ownership.
- Running jobs with expired leases remain outside discovery; recovery belongs to a separate worker lifecycle operation.

## Ownership and recovery notes

`lease_token` and `lease_expires_at` are the authoritative executable ownership/lease fields defined by the job model contract. Legacy `locked_at` and `locked_by` fields exist for historical marker workflows and must not be used as executable ownership.

A running job whose lease has expired is still `running` until a separate recovery/claim-lifecycle operation handles it. Because discovery eligibility requires `status == JOB_STATUS_QUEUED`, expired-lease running jobs are not discovery candidates. Lease recovery must follow the lifecycle attempt-budget rule that requeue/recovery does not increment attempts again for an execution start that has already been counted.

## Current implementation status

The repository currently provides lifecycle validation, job persistence constraints, enqueue behavior, worker contract/registry foundations, and an executable-job discovery query in `app/worker/discovery.py`.

The implemented discovery query:

- Performs read-only pending executable-job selection.
- Supports optional filtering by registered executable job type.

Implemented worker capabilities (separate from discovery's read-only boundary):

- Atomic conditional-UPDATE claiming with eligibility revalidation and lease acquisition during claim (`app/worker/claim.py`, `app/worker/claim_service.py`).
- Lease-token fencing for completion and failure transitions (`app/worker/lease_predicates.py`, `app/worker/completion_service.py`, `app/worker/failure_service.py`, `app/worker/runtime.py`).
- Worker polling/runtime, handler dispatch, bootstrap/entrypoint wiring, and graceful shutdown coordination (`app/worker/runtime.py`, `app/worker/bootstrap.py`, `app/worker/__main__.py`, `app/worker/shutdown.py`).

Implemented but not integrated into `WorkerRuntime`:

- Heartbeat renewal service (`app/worker/heartbeat_service.py`).
- Expired-lease recovery/reaper service (`app/worker/recovery_service.py`).

Not implemented:

- Retry backoff scheduling.

Manual requeue support remains distinct from the still-absent automatic-retry field-reset helper.
