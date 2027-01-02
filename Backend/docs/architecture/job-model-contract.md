# Job Model Contract

## Purpose

The `Job` model represents persisted coordination records and executable background work.

It supports two distinct job categories:

- `marker`: idempotency or coordination records used by existing application workflows.
- `executable`: jobs eligible for background worker execution.

The model is defined in `app/models/job.py`.

## Job classification

Every job must explicitly provide:

- `job_kind`
- `job_type`
- `status`

The allowed combinations are enforced by `validate_job_state()` and the database constraint `ck_jobs_kind_type_status`.

Adding a job type or status requires updating the lifecycle registry and the corresponding database constraint migration.

## Core fields

| Field | Contract |
|---|---|
| `id` | String primary key; worker-generated executable job IDs must use canonical UUID strings. |
| `job_kind` | Either marker or executable. |
| `job_type` | Registered operation type. |
| `payload` | Non-null JSON object containing operation input. |
| `status` | Registered lifecycle status valid for the job kind and type. |
| `attempts` | Number of execution starts or claims already consumed. |
| `max_attempts` | Maximum permitted execution-start budget. |
| `available_at` | Earliest time the job is eligible for execution. |
| `correlation_id` | Optional correlation identifier. |
| `last_error` | Optional diagnostic error text. |
| `error_code` | Optional machine-readable error identifier. |
| `idempotency_key` | Optional unique operation key; MySQL comparisons use binary collation. |
| `created_at` | Creation timestamp, stored as naive UTC. |
| `updated_at` | Last-update timestamp, stored as naive UTC. |
| `completed_at` | Optional terminal completion timestamp. |

## Attempt budget

The database constraint `ck_jobs_attempt_budget` enforces:

- `attempts >= 0`
- `max_attempts >= 1`
- `max_attempts <= MAX_ATTEMPTS`
- `attempts <= max_attempts`

A fresh job starts with zero consumed attempts.

An execution claim consumes an attempt. Lease expiry and requeue operations must not increment the attempt count a second time for the same execution start.

Application-level SQLAlchemy listeners validate the effective attempt budget before insert and update.

## Worker ownership and leases

Executable jobs have the following ownership and execution fields:

| Field | Contract |
|---|---|
| `lease_token` | Optional UUID fencing token identifying the current claim owner. |
| `lease_expires_at` | Optional lease expiry timestamp. |
| `started_at` | Optional execution start timestamp. |
| `worker_heartbeat_at` | Optional heartbeat timestamp written by the heartbeat renewal service when invoked and cleared by terminal persistence, recovery, and manual requeue. It is not authoritative for lease ownership or liveness; `lease_token` and `lease_expires_at` remain authoritative. |

`lease_token` and `lease_expires_at` are the authoritative ownership and fencing mechanism for executable jobs.

Implemented worker behavior uses these fields as follows:

- Atomic claiming acquires ownership by transitioning an eligible job to `running`, generating a lease token, and setting lease/attempt timestamps.
- Terminal persistence paths (completion/failure) verify lease ownership via the lease token before writing terminal state.

Heartbeat renewal and expired-lease recovery/reaper services exist, but they are not wired into `WorkerRuntime`. They must follow the same lease/fencing and attempt-budget rules when used.

The legacy `locked_at` and `locked_by` fields belong to historical marker workflows. They must not be used as the ownership mechanism for executable jobs.

## Idempotency

`idempotency_key` is nullable and unique.

On MySQL, the column uses `utf8mb4_bin` so keys differing only by case remain distinct.

The enqueue service defines the application-level behavior for repeated idempotency keys. The database uniqueness constraint provides an additional persistence-level safeguard.

## Database constraints and indexes

The model declares:

- `ix_jobs_status_available` on `(status, available_at)`.
- `ck_jobs_kind_type_status` for valid job classification and lifecycle combinations.
- `ck_jobs_attempt_budget` for attempt-budget invariants.
- A unique constraint on `idempotency_key`.

The MySQL-specific binary collation is applied to exact-match string fields. Other database backends retain their native collation behavior.

## Timestamp convention

Persisted datetimes are naive UTC throughout the application.

MySQL sessions are configured to UTC by the database connection layer. Server-side `func.now()` defaults depend on this invariant.

Worker code must not introduce local-time timestamps into persisted job fields.

## Worker implementation boundaries

The `Job` model provides persistence fields and database-level invariants. It does not implement worker execution behavior; `WorkerRuntime` and worker services implement execution behavior while preserving these contracts.

Implemented (outside this model):

- Eligible-job discovery.
- Atomic job claiming and lease acquisition.
- Lease-token generation and lease-token ownership verification/fencing in terminal persistence paths.
- Worker runtime execution and handler dispatch.
- Execution timeout handling.
- Safe terminal-state transitions.
- Graceful worker shutdown.

Implemented but not wired into `WorkerRuntime`:

- Heartbeat renewal service.
- Expired-lease recovery/reaper service.

Still not implemented:

- Retry backoff scheduling.
- Automatic retry field-reset/scheduling helper (manual requeue support remains distinct).

These behaviors must preserve the lifecycle registry, attempt budget, transaction ownership, and lease-fencing contracts.

## Change requirements

Changes to job types or statuses must update both the Python lifecycle registry and the corresponding database constraint migration.

Changes to persisted fields or their semantics require migration review and regression tests.

Worker implementation must preserve existing marker-job behavior and must not reinterpret legacy lock fields as executable-job leases.
