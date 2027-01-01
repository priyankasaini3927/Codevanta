# Job Enqueue Service Contract

## Purpose

The centralized enqueue service creates durable, idempotent executable job records.

It is implemented in `app/services/job_enqueue_service.py`.

Its responsibility ends after creating or retrieving a valid queued job. It does not execute the operation.

## Public interface

`enqueue_executable_job()` accepts:

| Parameter | Contract |
|---|---|
| `db` | Caller-owned SQLAlchemy session. |
| `job_type` | Registered executable job type. |
| `payload` | Mapping validated against the job-type-specific Pydantic schema. |
| `idempotency_key` | Caller-supplied namespaced unique operation key. |
| `max_attempts` | Integer execution-start budget within the configured limit. |

It returns the newly created `Job` or an existing matching job.

## Supported job types

| Job type | Payload schema | Required fields |
|---|---|---|
| `repo_snapshot_sync` | `RepoSnapshotSyncPayload` | `repository_id`, `user_id` |
| `analysis_run` | `AnalysisRunPayload` | `repository_id`, `user_id`, `commit_sha` |

The service requires the job type to exist in both the executable lifecycle registry and its payload-model registry.

Unknown job types fail validation.

## Transaction ownership

The caller owns the outer database transaction.

The enqueue service:

- Does not call `Session.commit()`.
- Does not call `Session.rollback()`.
- Does not perform external HTTP or GitHub requests.
- Does not modify unrelated pending ORM objects.
- Uses `Session.no_autoflush` around its ORM operations.

The service uses a connection-level SAVEPOINT for insertion.

This avoids the unconditional ORM flush associated with `Session.begin_nested()` and preserves unrelated pending session state.

A duplicate-key race rolls back only the insertion SAVEPOINT. The caller remains responsible for the outer transaction.

## External I/O boundary

GitHub metadata and credentials must be resolved before opening the database transaction.

The enqueue service performs persistence operations against the `jobs` table only.

Future callers must not introduce network requests or other external I/O inside this service.

## Idempotency contract

Idempotency keys must:

- Be between 1 and 255 characters.
- Follow the lowercase `namespace:value` format.
- Use a namespace of 1–32 lowercase characters.
- Use an allowed lowercase value format.
- Avoid reserved marker namespaces.
- Contain no recognized secret-shaped material.

Reserved namespaces:

- `github-webhook`
- `github-installation-claim`

Executable job producers must use their own namespaces.

### Duplicate behavior

| Condition | Result |
|---|---|
| Same key, same job type, same normalized payload | Return existing job unchanged. |
| Same key, different job type | Raise `JobIdempotencyConflictError`. |
| Same key, different payload | Raise `JobIdempotencyConflictError`. |
| Concurrent duplicate insertion | Recover the winning committed row. |
| Unrelated integrity violation | Re-raise the original `IntegrityError`. |

An existing job's persisted `max_attempts` remains authoritative when the same operation is requested again.

The service verifies exact idempotency-key equality before returning a recovered row.

## Payload validation and security

Payload validation includes:

1. Input must be a mapping.
2. Every payload key must be a string.
3. The payload must satisfy its registered Pydantic schema.
4. Unknown fields are rejected by the payload schemas.
5. Secret-looking field names and credential-shaped values are rejected.
6. Payload must be JSON-serializable.
7. Non-finite JSON numbers are rejected.
8. Serialization uses sorted keys for deterministic comparison.
9. UTF-8 encoded payload size must not exceed 16 KiB.

Validation errors expose safe generic messages rather than rejected input contents.

Workers receive operation identifiers, not large source documents or credentials.

## Attempt-budget contract

`max_attempts` must be an integer between 1 and `MAX_ATTEMPTS`.

Boolean values are explicitly rejected even though Python treats `bool` as a subclass of `int`.

New jobs start with:

- `attempts = 0`
- `status = queued`

Attempts count execution starts or claims already consumed, not completed runs.

The claim operation increments `attempts` atomically.

Lease expiry and abandoned-job recovery must not consume another attempt for an execution start already counted.

## Persistence behavior

The service:

1. Validates the requested job type.
2. Validates and normalizes the payload.
3. Validates the idempotency key.
4. Validates the maximum attempt budget.
5. Checks for an existing matching key.
6. Builds a queued executable job record.
7. Validates lifecycle state and attempt budget.
8. Inserts the row through a Core INSERT inside a SAVEPOINT.
9. Resolves concurrent duplicate insertion when applicable.
10. Loads and returns a session-managed `Job` instance.

The Core INSERT bypasses ORM event listeners, so lifecycle and attempt-budget validators are explicitly invoked before insertion. Database CHECK constraints provide additional enforcement.

## Concurrent duplicate recovery

The database unique index serializes concurrent insertions for the same idempotency key.

If another transaction wins the insertion race:

- The losing insertion SAVEPOINT is rolled back.
- The service performs a locking read using `SELECT ... FOR UPDATE`.
- The latest committed row is loaded.
- Exact key, job kind, job type and normalized payload are checked.
- The existing row is returned only when the operation matches.

Only an idempotency-key uniqueness violation is recoverable.

Other integrity failures must propagate.

## Lock ordering

When a transaction acquires multiple domain locks, the required order is:

`GitHubInstallation → UserInstallationAccess → Repository → Job`

The enqueue service touches only the Job row.

Callers must acquire installation, access and repository locks before invoking the enqueue service.

The recovery locking read must remain the final Job-level lock in this order.

## Error contract

| Error | Meaning |
|---|---|
| `JobEnqueueValidationError` | Invalid job type, payload, key, attempt budget or security-related input. |
| `JobIdempotencyConflictError` | Existing idempotency key belongs to a different operation. |
| `IntegrityError` | Unrelated database integrity violation; propagated. |

The service must not silently convert unrelated database failures into successful duplicate recovery.

## Worker implementation boundaries

The enqueue service does not implement:

- Job discovery.
- Atomic claiming.
- Lease acquisition or renewal.
- Heartbeat updates.
- Handler dispatch.
- Job execution.
- Retry scheduling.
- Abandoned-job recovery.
- Worker shutdown.

Implemented worker capabilities reside in `app.worker`, including discovery, atomic claim, lease acquisition, dispatch/runtime execution, timeout handling, and graceful shutdown. Heartbeat renewal and expired-lease recovery/reaper services exist, but are not wired into `WorkerRuntime`. Retry backoff scheduling remains unimplemented.

## Change requirements

Changes to enqueue behavior must preserve:

1. Caller-owned transaction semantics.
2. SAVEPOINT isolation from unrelated pending ORM state.
3. Exact idempotency behavior.
4. Narrow duplicate-key recovery.
5. Payload and credential validation.
6. Lifecycle and attempt-budget invariants.
7. Global domain lock ordering.
8. Existing marker-job behavior.