# Job Lifecycle Contract

## Purpose

The job lifecycle registry defines the supported job categories, registered job types, executable statuses, attempt-budget rules, manual requeue behavior, and permitted executable status transitions.

It is implemented in `app/core/job_lifecycle.py`.

The registry is the application-level source of truth for job lifecycle validation. Corresponding database constraints must remain consistent with it.

## Job categories

| Category | Contract |
|---|---|
| `marker` | Idempotency and coordination records. |
| `executable` | Registered operations eligible for future worker execution. |

Unknown job kinds, types, and statuses must fail closed.

## Registered job types

### Marker job types

| Constant | Value | Purpose |
|---|---|---|
| `MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY` | `github_webhook_delivery` | GitHub webhook delivery coordination. |
| `MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM` | `github_installation_claim` | GitHub installation claim coordination. |

Marker jobs preserve the legacy `completed` status. Their status must not be reinterpreted as an executable lifecycle state.

### Executable job types

| Job type | Intended operation |
|---|---|
| `repo_snapshot_sync` | Repository snapshot synchronization. |
| `analysis_run` | Repository analysis execution. |

Adding a job type requires updating the registry and the database classification constraint.

## Status registry

Executable jobs support:

| Status | Meaning |
|---|---|
| `queued` | Waiting for execution eligibility. |
| `running` | Currently claimed or executing. |
| `succeeded` | Execution completed successfully. |
| `failed` | Execution failed but may still qualify for automatic retry. |
| `cancelled` | Automatically terminal; may be manually requeued. |
| `exhausted` | No automatic execution attempts remain, or the failure is permanently non-retryable. |

Marker jobs support only:

- `completed`

The registry exposes `TERMINAL_EXECUTABLE_STATUSES` containing `succeeded` and `exhausted`. `cancelled` is also terminal for automatic processing, but it is intentionally handled separately because manual requeue is permitted.

## Executable status transitions

The base transition table is:

| Current status | Allowed next statuses |
|---|---|
| `queued` | `running`, `cancelled` |
| `running` | `succeeded`, `failed`, `cancelled` |
| `failed` | `exhausted` |
| `cancelled` | None |
| `exhausted` | None |
| `succeeded` | None |

Additional conditional transitions are evaluated by `can_transition_executable_status()`.

### Automatic retry

- `running -> queued` and `failed -> queued` require another execution start to remain within the attempt budget.
- The caller must supply the persisted `max_attempts` value.
- A non-retryable failure cannot qualify for automatic retry.
- Missing or invalid attempt-budget information fails closed.

### Manual requeue

The following statuses may be manually requeued:

- `failed`
- `cancelled`
- `exhausted`

Manual requeue is an explicit operator action, not an automatic retry.

The caller must record the actor and reason for the operation. The lifecycle helper returns values that reset attempts to zero and clear previous lease, execution, completion, and error fields.

## Attempt-budget contract

`attempts` counts execution starts or claims already consumed.

`max_attempts` is the total number of execution starts permitted, including the first.

The invariant is:

- `attempts >= 0`
- `max_attempts >= 1`
- `max_attempts <= MAX_ATTEMPTS`
- `attempts <= max_attempts`

A fresh executable job starts with `attempts = 0`.

For example, with `max_attempts = 1`, one execution start is permitted. Once `attempts = 1`, no automatic retry is allowed.

Lease expiry and abandoned-job recovery must not increment attempts again for an execution start that has already been counted.

## Failure classification

`can_automatically_retry()` determines whether another execution start is permitted based on:

- Current attempts.
- Maximum attempts.
- Whether the failure is retryable.

`next_failure_status()` returns:

- `failed` when an automatic retry remains possible.
- `exhausted` when no automatic retry is permitted.

A permanent failure must not bypass the attempt budget.

## Idempotency namespaces

Marker producers use the following registered namespaces:

| Constant | Value |
|---|---|
| `MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK` | `github-webhook` |
| `MARKER_IDEMPOTENCY_NAMESPACE_INSTALLATION_CLAIM` | `github-installation-claim` |

`marker_idempotency_key()` combines the namespace and exact external identifier.

Marker identifiers are case-sensitive. Existing external identifiers must not be lowercased or otherwise normalized in a way that changes their persisted identity.

Executable jobs must not use marker-owned namespace prefixes.

## Validation functions

| Function | Responsibility |
|---|---|
| `is_marker_job_type()` | Checks whether a type is registered as a marker type. |
| `is_executable_job_type()` | Checks whether a type is registered as executable. |
| `is_known_job_status()` | Checks whether a status exists in the complete registry. |
| `is_terminal_executable_status()` | Checks the registered terminal executable statuses. |
| `validate_job_kind()` | Rejects unsupported job categories. |
| `validate_job_status_for_kind()` | Validates status compatibility with the job category. |
| `validate_job_state()` | Validates job kind, type, and status together. |
| `validate_attempt_budget()` | Rejects invalid attempt counters. |
| `can_automatically_retry()` | Evaluates remaining automatic retry eligibility. |
| `next_failure_status()` | Determines the status to record after a failure. |
| `can_manually_requeue()` | Checks manual requeue eligibility. |
| `manual_requeue_values()` | Produces the field values for manual requeue. |
| `can_transition_executable_status()` | Evaluates a proposed executable status transition. |
| `validate_executable_status_transition()` | Raises an error for an invalid executable transition. |

## Worker implementation boundaries

The lifecycle registry defines rules but does not implement:

- Job discovery or claiming.
- Lease acquisition or renewal.
- Worker execution.
- Handler dispatch.
- Retry scheduling.
- Abandoned-job recovery.
- Operator audit persistence.
- Worker shutdown.

Future worker components must call the appropriate lifecycle helpers and preserve their invariants.

## Change requirements

When adding or changing job types or statuses:

1. Update the lifecycle registry.
2. Update the corresponding database constraint migration.
3. Update job model and enqueue validation where applicable.
4. Add tests for valid and invalid combinations.
5. Add transition and attempt-budget regression tests.

Changes must preserve existing marker-job behavior and must not weaken fail-closed validation.