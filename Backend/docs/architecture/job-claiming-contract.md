# Job Claiming Contract

## Status

**This document defines the approved conditional-UPDATE CAS architecture. Atomic claiming, the worker runtime, and lease fencing are implemented.**

The repository provides `app/worker/claim.py` (claim-request validation), `app/worker/claim_service.py` (`claim_executable_jobs`: conditional `UPDATE` CAS with eligibility rechecks, canonical UUID lease-token creation, and same-transaction readback), `app/worker/runtime.py` (`WorkerRuntime` poll loop, claiming, handler dispatch, timeout, and graceful shutdown), `app/worker/bootstrap.py` and `app/worker/__main__.py` (default registry and entrypoint), and lease-fenced completion, failure, heartbeat, and recovery services (`app/worker/{completion_service,failure_service,heartbeat_service,recovery_service,lease,lease_predicates}.py`). SQLite and opt-in MySQL test modules exist for these components (§11).

**Runtime-integrated services:** heartbeat renewal (`app/worker/heartbeat_service.py`) runs in a short transaction per in-flight job while its handler executes, and expired-lease recovery/reaper (`app/worker/recovery_service.py`) runs a read-only candidate scan plus one short transaction per expired lease at the start of each poll cycle before claiming, both invoked by `WorkerRuntime` with caller-owned transaction boundaries and `LeaseLostError` fencing. Heartbeat renewal uses an isolated heartbeat engine with tighter PyMySQL socket timeouts and a dedicated small pool; normal worker operations and handlers use a separate worker engine, while the API engine remains unchanged. Driver timeouts improve operational liveness but do not provide a hard end-to-end shutdown deadline. Expired-lease recovery of stale `running` leases is distinct from automatic `failed -> queued` retry requeue. **Still incomplete:** automatic `failed -> queued` retry requeue, retry backoff, and an automatic-retry field-reset helper are not implemented (`app/core/job_lifecycle.py` provides `manual_requeue_values()` only). This status does not assert test execution or production readiness.

The authoritative lifecycle definitions remain in `app/core/job_lifecycle.py`. Database-level job invariants remain in `app/models/job.py` and the job migrations. Discovery behavior is specified in `docs/architecture/job-discovery-contract.md`. This document introduces no new lifecycle constants, new exception classes, or new schema.

## 1. Purpose and scope

### Why atomic claiming is necessary

Discovery only returns a snapshot of jobs that were eligible at the moment of the SELECT. It does not reserve, lock, or transition any row. Without an atomic transition, two workers (or two restarts of the same worker) can discover the same queued job and both begin executing it. That would double-run external side effects, double-count attempts, and allow competing terminal writes to corrupt the job state.

Atomic claiming closes that gap by making the `queued -> running` transition a single conditional SQL `UPDATE`. The database row itself is the coordination point: exactly one contender can change a given row from `queued` to `running`, and that same statement records lease ownership and consumes one attempt.

### Double-claim prevention

Double-claim prevention relies on the InnoDB row lock taken by the conditional `UPDATE` and on re-checking the eligibility predicates inside its `WHERE` clause. The loser of a race does not receive an error; its statement affects zero rows and the candidate is skipped.

### Relationship with existing job discovery

Claiming is the write-side continuation of read-only discovery:

- `discover_executable_jobs()` selects candidates in deterministic order (`available_at ASC, id ASC`) and returns immutable `DiscoveredJob` snapshots.
- The claim service uses those snapshots only as a candidate list. It never trusts them as authorization and re-checks every eligibility predicate in the conditional `UPDATE`.
- Discovery stays read-only and unchanged. Claiming adds a separate module; it does not alter the discovery contract.

### Explicitly excluded functionality

The following are **out of scope** for this contract and are not implemented by claiming (they belong to other worker components; see Status and §9):

- Handler execution and dispatch.
- Worker process entrypoint, poll loop, graceful shutdown, and concurrency control.
- Lease renewal/heartbeat writing.
- Lease-token fencing checks on terminal or retry writes (specified as a future dependency in section 9).
- Retry scheduling, backoff, and exhausted-transition writing.
- Expired-job recovery/reaper.
- Job/analysis/finding status APIs.
- Marker jobs, legacy lock fields, and any schema or migration change.
- `SELECT ... FOR UPDATE SKIP LOCKED` claim queries.

## 2. Existing architecture

All references below are to implemented repository code.

| Component | Location | Verified behavior |
|---|---|---|
| `discover_executable_jobs(db, *, now, limit=10, job_type=None)` | `app/worker/discovery.py` | Read-only column projection; validates `now`, `limit`, and optional executable `job_type`; filters executable kind/type/`queued`/due/budget; orders `available_at ASC, id ASC`; applies limit; wraps execution in `db.no_autoflush`; performs no commit/rollback/flush/close/lock/write. |
| `DiscoveredJob` | `app/worker/discovery.py` | Frozen, slotted dataclass exposing only `id`, `job_type`, `available_at`, `attempts`, `max_attempts`. No payload, lease, or ownership data. |
| `ClaimedJob` | `app/worker/contracts.py` | Frozen, slotted handoff object with `job_id`, `job_type`, `payload`, `attempts`, `max_attempts`, `lease_token`, `lease_expires_at`, and optional `correlation_id`, `available_at`, `started_at`. Validates job id, exact executable job type, payload against the registered Pydantic schema, attempt budget, canonical UUID lease token, and naive-UTC datetimes. |
| `JobExecutionContext` | `app/worker/contracts.py` | Injects `job`, validated `worker_id`, `settings`, a `clock` callable, and a `session_factory` callable. Holds no persistence surface. |
| `JobExecutionResult`, `JobOutcome`, `JobFailureClass` | `app/worker/contracts.py` | Typed, validated handler outcome contracts. The implemented worker runtime (`app/worker/runtime.py`) owns lifecycle transitions. |
| `HandlerRegistry` | `app/worker/registry.py` | Immutable mapping of executable job type to one handler instance. Reuses `contracts._validate_executable_job_type`; never invokes `run()`. |
| Worker errors | `app/worker/errors.py` | `WorkerJobError`, `RetryableJobError`, `TerminalJobError`, and `LeaseLostError` (`"Worker job lease is no longer owned by this worker."`). No claim-specific error class exists or is proposed. |
| Lifecycle constants and transitions | `app/core/job_lifecycle.py` | `JOB_KIND_EXECUTABLE`, `JOB_STATUS_QUEUED`, `JOB_STATUS_RUNNING`, `MIN_ATTEMPTS=0`, `MAX_ATTEMPTS=2_147_483_647`, `EXECUTABLE_JOB_TYPES`, `validate_attempt_budget`, `can_automatically_retry`, `can_transition_executable_status`, `manual_requeue_values`. `queued -> running` is an allowed transition. |
| `Job` model | `app/models/job.py` | Index `ix_jobs_status_available` on (`status`, `available_at`); CHECKs `ck_jobs_kind_type_status` and `ck_jobs_attempt_budget`; ORM listeners `before_insert`/`before_update` call `validate_job_state` and `validate_attempt_budget`. |
| Lease ownership fields | `app/models/job.py` | `lease_token` (`String(36)`, documented as canonical `str(uuid.uuid4())`), `lease_expires_at`, `started_at`, `worker_heartbeat_at` (reserved, no writer). Legacy `locked_at`/`locked_by` are retained only for historical marker rows. |
| Enqueue transaction precedent | `app/services/job_enqueue_service.py` | Caller-owned transaction; no commit/rollback; `db.no_autoflush`; Core insert inside a connection-level SAVEPOINT (`connection.begin_nested()`); `SELECT ... FOR UPDATE` only for idempotency-race recovery. |
| Session and UTC precedent | `app/database/session.py`, `app/database/connection.py` | `SessionLocal(autoflush=False, autocommit=False)`; MySQL connections forced to `SET time_zone = '+00:00'` by a `connect` listener via `create_configured_engine`. |
| Worker settings | `app/core/config.py` | `WORKER_POLL_INTERVAL_SECONDS=5`, `WORKER_LEASE_SECONDS=300`, `WORKER_SHUTDOWN_GRACE_SECONDS=30`, `WORKER_ID=""`; lease duration must exceed poll interval. |

Existing executable job types (`app/core/job_lifecycle.py`, `EXECUTABLE_JOB_TYPES`) are exactly:

- `repo_snapshot_sync`
- `analysis_run`

No other executable type may be claimed. `github_webhook_delivery` and `github_installation_claim` are marker types and are never claimable.

## 3. Claim eligibility

Discovery already filters on these rules. The conditional `UPDATE` **must repeat all of them** against the persisted row, using the same constants from `app/core/job_lifecycle.py`:

1. `job_kind = JOB_KIND_EXECUTABLE` (`'executable'`).
2. `job_type` belongs to `EXECUTABLE_JOB_TYPES`.
3. `status = JOB_STATUS_QUEUED` (`'queued'`).
4. `available_at <= now`, inclusive at equality.
5. `attempts < max_attempts`.
6. Valid attempt budget: `attempts >= MIN_ATTEMPTS` (`>= 0`), `1 <= max_attempts <= MAX_ATTEMPTS` (`MAX_ATTEMPTS = 2_147_483_647`), and `attempts <= max_attempts`.

These are the same predicates, in the same terms, as the discovery contract. No new eligibility constant is introduced.

### Why discovery results alone cannot authorize a claim

`DiscoveredJob` is a snapshot, not a reservation. Between the discovery `SELECT` and the claim `UPDATE`, another worker can claim the row, a reaper/cancellation can change its status, or a retry can move `available_at` into the future. A plain `SELECT` under MySQL `REPEATABLE READ` may additionally return a snapshot that is older than the latest committed row. Authorizing a claim from the snapshot would therefore allow double-claiming and stale execution.

The conditional `UPDATE` is the authoritative check: it is evaluated against the current row version while holding the row lock, so a candidate that became ineligible simply fails to match and affects zero rows.

## 4. Atomic CAS algorithm

The approved strategy is a single conditional SQL `UPDATE` (Compare-and-Set), driven by read-only discovery. `SELECT ... FOR UPDATE SKIP LOCKED` is explicitly not used.

Sequence:

1. **Validate explicit inputs.** `now` must be a naive UTC `datetime` (no internal clock lookup, no silent timezone conversion); `limit` must be a bounded integer; optional `job_type` must be `None` or a registered executable type; `worker_id` must satisfy the existing worker-id validator; lease duration must be a positive value consistent with `WORKER_LEASE_SECONDS`. Reuse existing validators rather than duplicating rules.
2. **Discover candidates in deterministic order.** Call `discover_executable_jobs(db, now=now, limit=limit, job_type=job_type)`. Retain the returned order (`available_at ASC, id ASC`).
3. **Generate a canonical UUID lease token.** Use `str(uuid.uuid4())`, which fits `lease_token`'s `String(36)` contract and satisfies `ClaimedJob._validate_lease_token`. A fresh token is generated per successful claim, not per candidate batch.
4. **Calculate lease expiry.** `lease_expires_at = now + timedelta(seconds=lease_seconds)`, using the caller-supplied naive UTC `now` so all persisted timestamps share one convention.
5. **Execute a conditional `UPDATE` for each candidate.** Use a Core statement (for example `update(Job.__table__) ...`) executed through `db.connection()` inside `db.no_autoflush`. The `WHERE` clause repeats every predicate from section 3 and includes `id = :id`.
6. **Increment attempts atomically.** Set `attempts = attempts + 1` in that same statement. Never perform a Python read-modify-write, which would be a lost-update race, and never increment on recovery or requeue.
7. **Inspect affected row count.** `rowcount == 1` means this caller won the claim. `rowcount == 0` means the row is no longer eligible or another worker claimed it first.
8. **On success, read back required columns in the same transaction.** Select `id`, `job_type`, `payload`, `attempts`, `max_attempts`, `lease_token`, `lease_expires_at`, `available_at`, `started_at` for the claimed row. The row lock from the `UPDATE` is still held, so the readback sees this transaction's values. MySQL has no `UPDATE ... RETURNING`, so this readback is required.
9. **Construct and return a validated `ClaimedJob`.** Pass the readback values to the existing contract so payload-schema validation, attempt-budget validation, canonical token validation, and naive-UTC validation all run before a handler can see the job.
10. **Skip candidates that another worker already claimed.** Continue to the next candidate until the batch is filled or candidates are exhausted. A skipped candidate is not an error and must not be retried within the same loop iteration.

### Important updated fields

A successful claim updates exactly these columns in one statement:

| Column | Value |
|---|---|
| `status` | `JOB_STATUS_RUNNING` |
| `attempts` | `attempts + 1` (once, atomically, inside the same statement) |
| `lease_token` | Fresh canonical `str(uuid.uuid4())` |
| `lease_expires_at` | `now + timedelta(seconds=lease_seconds)` |
| `started_at` | `now` |
| `updated_at` | Database-managed `onupdate=func.now()` on the `Job` model; no application code writes it |

The claim must not write `locked_at`, `locked_by`, `worker_heartbeat_at`, `completed_at`, `last_error`, `error_code`, or `available_at`. The `before_update` ORM listener is not a substitute for the conditional `UPDATE`'s validation: use Core SQL so the claim does not flush unrelated pending ORM objects, while the database CHECKs remain the second line of defence.

## 5. Transaction ownership

The claim service follows the enqueue service's ownership convention exactly:

- The claim service **does not commit**.
- The claim service **does not rollback**.
- The claim service **does not flush**.
- The claim service **does not close the session**.
- All ORM-facing reads are wrapped in `db.no_autoflush`, so correctness does not depend on the caller's session configuration.
- The caller (the future worker loop) owns a **short transaction** around discovery, the conditional `UPDATE`, and the readback, and commits immediately after the last successful claim.
- Commit **before invoking the handler**. The row lock must be released before any potentially slow work begins.
- **Never perform GitHub calls, subprocess/static analysis, provider calls, or other external analysis inside the claim transaction.** Those activities belong to the handler phase and to terminal-persistence transactions.
- On any exception, the caller-owned short transaction is rolled back, so no partially claimed batch is persisted.

`SessionLocal` is configured with `autoflush=False, autocommit=False` (`app/database/session.py`), and MySQL sessions are forced to UTC (`app/database/connection.py`); the claim service relies on both existing configurations and does not reconfigure them. The API engine (`app.database.connection.engine`), `SessionLocal`, `get_db`, and Alembic are unchanged. Production workers instead receive dedicated factories: `create_worker_session_factory` / `create_worker_engine` for recovery, claim, handlers, and terminal persistence, and `create_heartbeat_session_factory` / `create_heartbeat_engine` for heartbeat renewal only. Both dedicated engines are created through `create_configured_engine` (so each physical MySQL connection receives the UTC listener), with independent pools and PyMySQL `connect_timeout`, `read_timeout`, and `write_timeout` supplied as numeric `connect_args`. `run_worker` owns and disposes only the engines it creates; caller-injected session factories are never disposed.

## 6. Concurrency guarantees

- **Two workers cannot successfully claim the same queued job.** The conditional `UPDATE` takes an exclusive InnoDB row lock. The first writer changes `status` to `running`; the second writer's `WHERE status = 'queued'` no longer matches the current row version, so it affects zero rows and skips.
- **Conditional UPDATE rechecks eligibility.** All section-3 predicates are evaluated at claim time against the current row, not against the discovery snapshot.
- **Attempts increment exactly once per successful claim.** `attempts = attempts + 1` is part of the single successful statement. A zero-row update changes nothing, and recovery/requeue paths must never increment.
- **Discovery-to-claim TOCTOU protection.** Any state change between discovery and claim (claim by another worker, cancellation, retry rescheduling, budget consumption) makes the `WHERE` fail. The stale discovery result cannot authorize work.
- **MySQL REPEATABLE READ compatibility.** Under `REPEATABLE READ`, a plain `SELECT` can observe an older snapshot, but an `UPDATE` is a current read that re-evaluates its predicates against the latest committed row while locking it. The existing enqueue recovery path already relies on this same guarantee for `SELECT ... FOR UPDATE`. No isolation-level change is required.
- **Why SKIP LOCKED is not required.** `SKIP LOCKED` is an optimization for contenders that want to avoid waiting on rows another transaction has locked. CAS already prevents double-claiming because losing writers affect zero rows; skipping is implemented in application logic by continuing to the next candidate. Avoiding `SKIP LOCKED` also removes a dialect/version compatibility dependency (section 10).
- **Deadlock avoidance.** Keep the transaction short, touch only the `jobs` table (last in the documented lock order `GitHubInstallation -> UserInstallationAccess -> Repository -> Job`), and process candidates in deterministic id order when claiming a batch.

## 7. Lease ownership

- `lease_token` is the authoritative executable ownership/fencing field (`app/models/job.py`, `String(36)`, canonical `str(uuid.uuid4())`). A worker owns a running job only while it can prove possession of that token.
- `lease_expires_at` defines when the lease expires and the execution becomes a recovery candidate. It is a naive UTC `DATETIME`; `WorkerRuntime` renews it through `app/worker/heartbeat_service.py` in short transactions while a handler is in flight, stopping and joining the heartbeat thread before terminal persistence. Heartbeat renewal uses `self._heartbeat_session_factory` (the isolated heartbeat engine by default), while handler context and terminal persistence use `self._session_factory` (the worker engine). `stop_and_join()` remains an unconditional join: terminal persistence never starts while the heartbeat thread is alive. Tighter PyMySQL socket timeouts and a small dedicated pool improve operational liveness under ordinary network stalls, but they are per-socket-operation settings, not a hard end-to-end shutdown deadline; external process supervision remains the final termination backstop.
- `started_at` records when the claim succeeded.
- `locked_at` and `locked_by` are legacy marker-job fields retained for historical marker rows. **Executable claims must never read or write them.** They are not ownership for executable work.
- `worker_heartbeat_at` is written by `app/worker/heartbeat_service.py` through `WorkerRuntime`'s heartbeat loop; claiming must not treat this field as authoritative.
- There is no dedicated worker-owner column for executable jobs. Worker attribution for logs and context comes from validated `worker_id` and `correlation_id`, not from legacy lock columns.

## 8. Error and failure behaviour

No new exception classes are introduced. Behavior for each case:

| Case | Expected behavior |
|---|---|
| Invalid input (bad `now`, `limit`, `job_type`, `worker_id`, lease duration, attempt budget) | Fail closed before any SQL using the existing validators. These raise `TypeError`/`ValueError` (worker contract validators use `ValueError` via `_invalid`; `validate_attempt_budget` raises `ValueError`). No row is touched. |
| Ineligible candidates | The zero-row `UPDATE` is a normal skip, not an error. No exception, no increment, no state change. |
| Lost claim race | Same as ineligible: `rowcount == 0`, skip the candidate and continue. Do not retry the same candidate in the same iteration. |
| Database errors | SQLAlchemy exceptions propagate to the caller; the caller-owned short transaction is rolled back, leaving no partial claim. Do not swallow generic `IntegrityError` or other `SQLAlchemyError`. |
| `ClaimedJob` construction failure | `ValueError` from the existing contract validators (payload schema mismatch, malformed token, invalid budget, aware datetime). Treat as a failed claim: do not dispatch the job, and let the caller roll back the short transaction so the row is not left running without a valid handoff object. |
| Transaction rollback | The entire claim batch is atomic at the transaction level: no commit means no claimed rows. A rollback leaves previously committed rows untouched and all claimed rows back in their pre-claim state. |
| Handler registry has no handler for the claimed type | `HandlerRegistry.get_handler()` raises the existing `HandlerRegistryError`. This is a dispatch-phase concern after claim commit; it must not be handled by inventing a claim error class. |

## 9. Fencing and future lifecycle integration

**Claiming alone does not prevent a stale worker from writing.** It establishes ownership by issuing a lease token; it does not enforce that token on later writes. Every terminal or retry write must compare the current `jobs.lease_token` with the token held in `ClaimedJob` and raise the existing `LeaseLostError` (`app/worker/errors.py`) when ownership has been lost. That fencing contract is implemented: `app/worker/lease_predicates.py` builds the exact-token live-lease predicate (compiled with binary collation on MySQL), `app/worker/completion_service.py` and `app/worker/failure_service.py` use it in conditional `UPDATE`s, and `app/worker/runtime.py` passes `ClaimedJob.lease_token` and handles `LeaseLostError` on completion/failure persistence.

Additional dependencies not covered by claiming:

- **Automatic-retry field-reset helper is still missing.** `app/core/job_lifecycle.py` provides `manual_requeue_values(now)` for explicit operator requeues (resets `attempts` to zero and clears lease/heartbeat/error fields), and `can_transition_executable_status()` permits automatic `failed -> queued` and `running -> queued` retries while budget remains. There is no helper that produces the field values for an automatic retry requeue. Without one, an implementation could leave stale `lease_token`, `lease_expires_at`, or `worker_heartbeat_at` values on a requeued job and admit a claim with ambiguous ownership. A future automatic-retry operation must clear those fields before the job becomes claimable again.
- **Expired-lease recovery/reaper is wired into `WorkerRuntime`.** `app/worker/recovery_service.py` (`discover_expired_executable_leases` and `recover_expired_executable_job`) scans for expired `running` executable leases in a short read-only transaction, then conditionally recovers each candidate to `queued` or `exhausted` in its own short transaction without incrementing `attempts` again (the abandoned start was already counted on claim), using the same fenced token identity and treating `LeaseLostError` as a benign lost race. This recovers abandoned in-flight leases only; it does **not** perform automatic `failed -> queued` retry requeue. Reaper scans run before claiming on each poll cycle; separately scheduled scans remain out of scope.
- **Heartbeat renewal is integrated into the runtime; retry backoff scheduling is not.** `app/worker/heartbeat_service.py` (`heartbeat_executable_job`) is invoked by `app/worker/runtime.py` with `LeaseLostError` fencing in a fresh short transaction per renewal while the handler executes; the heartbeat thread is stopped and joined before terminal completion/failure persistence. Recoverable heartbeat DB errors emit `job.heartbeat_error` (`persistence_unavailable`) and retry on the next interval without weakening lease-token CAS. Retry backoff scheduling and automatic `failed -> queued` requeue are not implemented; expired-lease recovery of abandoned `running` leases remains a separate mechanism. Graceful shutdown (`app/worker/shutdown.py`) and handler dispatch (`app/worker/runtime.py`, `app/worker/bootstrap.py`) are implemented.

## 10. MySQL compatibility

- **Test target:** opt-in integration tests in this repository target a throw-away **MySQL 8.0** scratch database (`Backend/tests/test_job_lifecycle_migrations.py`). No deployment minimum version has been pinned in repository configuration, and this document does not claim one.
- **Isolation:** existing MySQL concurrency tests assert `@@transaction_isolation = 'REPEATABLE-READ'` (`Backend/tests/test_job_enqueue_mysql.py`). CAS is correct under that isolation because `UPDATE` is a current read with row locking; no isolation change is needed.
- **UTC connection configuration:** `app/database/connection.py` forces every MySQL connection to `SET time_zone = '+00:00'` through `create_configured_engine`; all application timestamps are naive UTC. The API engine and both worker-owned engines (worker and heartbeat) are created through `create_configured_engine`, so each MySQL connection pool receives the UTC listener. The claim service must use the caller-supplied naive UTC `now` and must not mix aware and naive datetimes.
- **Second-precision naive UTC DATETIME:** the `Job` datetime columns are plain `DateTime` with no fractional-second precision. Claim timestamps should be supplied at second precision so stored values round-trip exactly; sub-second values would be truncated by MySQL.
- **No `UPDATE ... RETURNING` dependency:** MySQL does not provide it, so the algorithm reads the claimed row back with a `SELECT` inside the same transaction after the conditional `UPDATE`.
- **Why CAS avoids SKIP LOCKED version concerns:** `SKIP LOCKED` requires MySQL 8.0.1+ and has version-dependent support on MariaDB, which `app/database/connection.py` also recognizes as a dialect. CAS needs only ordinary InnoDB row locking and a current-read `UPDATE`, so it has no `SKIP LOCKED` feature requirement. Losing contenders are handled by `rowcount == 0` and application-level skipping, not by a locking-clause hint.
- **CHECK constraints:** MySQL 8.0 enforces `ck_jobs_kind_type_status` and `ck_jobs_attempt_budget`; the claim UPDATE leaves a valid executable `running` row with `attempts <= max_attempts`, so constraints remain satisfied.
- **Binary collation:** executable kind/type/status strings are compared with exact `utf8mb4_bin` semantics on MySQL (`app/models/job.py`); using the lifecycle constants preserves that exactness.

## 11. Testing strategy

### Existing verified tests (present in repository, not written by this contract)

- `Backend/tests/test_worker_discovery.py`: 19 SQLite unit tests covering empty-queue behavior, eligible DTO values, deterministic ordering, time and attempt-budget boundaries, job-type filtering, batch limits, read-only behavior, and exclusion of marker/non-queued/future/exhausted jobs.
- `Backend/tests/test_worker_discovery_mysql.py`: 5 opt-in real-MySQL tests covering ordering, predicates/equality boundary/filtering, batch limits, read-only SQL allowlist, and UTC boundary. These skip when `CODEVANTA_TEST_MYSQL_URL` is not configured; no application database is used.
- `Backend/tests/test_worker_contracts.py`, `test_worker_registry.py`, `test_worker_config.py`, `test_worker_architecture.py`: worker foundation tests for contracts, registry, config validation, and infrastructure-free architecture boundaries.
- `Backend/tests/test_job_enqueue_mysql.py`: existing scratch-DB concurrency pattern (`threading.Barrier`, `ThreadPoolExecutor`, `REPEATABLE-READ` assertion) to be reused, not modified.

### Implemented test modules (presence verified; not executed by this status correction)

The previously planned test modules now exist: `Backend/tests/test_worker_claim.py` (SQLite unit tests, e.g. `test_eligible_queued_job_transitions_to_running`, `test_claim_increments_attempts_exactly_once`, `test_claim_generates_canonical_uuid_lease_token`, `test_marker_jobs_cannot_be_claimed`, `test_claim_does_not_control_transaction`, `test_claim_follows_discovery_order`, `test_claim_statement_contains_all_cas_predicates_and_no_legacy_locks`, `test_claim_contract_failure_propagates_and_caller_rollback_restores_row`) and `Backend/tests/test_worker_claim_mysql.py` (opt-in MySQL tests, e.g. `test_claim_mysql_two_concurrent_claimers_one_winner`, `test_claim_mysql_revalidates_eligibility_after_discovery`, `test_claim_mysql_lease_values_use_utc_second_precision`, `test_claim_mysql_caller_rollback_restores_original_row`). Related runtime/service test modules exist as well: `test_worker_runtime.py`, `test_worker_completion.py`, `test_worker_failure.py`, `test_worker_heartbeat.py`, `test_worker_recovery.py`, `test_worker_lease.py`, `test_worker_lease_predicates.py`, `test_worker_shutdown.py`, `test_worker_timeout.py` (and opt-in `*_mysql.py` counterparts where present). The enumerated design checklist below is preserved as originally specified; this note does not assert test execution or pass results.

SQLite unit test checklist — `Backend/tests/test_worker_claim.py`:

1. Successful claim sets `status=running`, `attempts+1`, canonical UUID `lease_token`, `lease_expires_at`, `started_at`; no other fields change; returns a valid `ClaimedJob`.
2. `attempts` increments exactly once per successful claim; a second claim of the same row affects zero rows and does not increment.
3. Marker jobs, non-queued statuses, future `available_at`, exhausted budgets, and unknown/marker job types are not claimed.
4. Optional `job_type` filter restricts claims; no filter allows any registered executable type.
5. Candidates are attempted in discovery order (`available_at ASC, id ASC`).
6. No `commit`/`rollback`/`flush`/`close` calls and no DML outside the claim `UPDATE`.
7. Invalid `now`, `limit`, `job_type`, `worker_id`, and lease duration fail closed before any SQL.
8. `ClaimedJob` construction failure propagates and leaves no claimed state after caller rollback.

MySQL integration/concurrency test checklist — `Backend/tests/test_worker_claim_mysql.py`:

9. Scratch-DB safety gate via `mysql_test_support`, plus UTC session and `REPEATABLE-READ` assertions before concurrency tests.
10. Two barrier-synchronised claimers on one queued job: exactly one success, one skip; final `attempts == 1` and one consistent lease token.
11. Concurrent claims on distinct jobs: each contender claims a different job; no cross-claiming.
12. Discovery-to-claim TOCTOU: mutate a discovered row to non-queued before the claim; claim returns no job and the row is unchanged by the claim.
13. SQL observation: only `SELECT`, the single conditional `UPDATE`, and transaction-control statements occur during claim; rollback leaves no partial state.
14. `available_at == now` equality boundary on second-precision MySQL storage.

All MySQL tests remain opt-in through `CODEVANTA_TEST_MYSQL_URL` and the existing loopback/scratch-name safety validation; they never substitute the application database.

## 12. Implementation boundaries

The implemented claim slice uses these files:

- `Backend/app/worker/claim.py` — database-free claim-request validation (`ValidatedClaimRequest`, `validate_claim_request`).
- `Backend/app/worker/claim_service.py` — CAS `claim_executable_jobs`, lease-token creation, and same-transaction `ClaimedJob` readback.
- `Backend/tests/test_worker_claim.py` — SQLite unit tests.
- `Backend/tests/test_worker_claim_mysql.py` — opt-in MySQL integration/concurrency tests.

The claim implementation keeps `app/worker/discovery.py`, `app/worker/contracts.py`, `app/worker/errors.py`, `app/worker/registry.py`, models, migrations, and config unchanged, and keeps `contracts.py` free of runtime persistence imports, as enforced by `test_worker_architecture.py`; `ClaimedJob` is built from scalar row values in `claim_service.py`.

No schema or migration changes were required. The existing `lease_token`, `lease_expires_at`, `started_at`, `worker_heartbeat_at` columns, the `ix_jobs_status_available` index, and the `ck_jobs_kind_type_status` / `ck_jobs_attempt_budget` constraints are sufficient for CAS claiming. Legacy `locked_at`/`locked_by` are not repurposed.

## Recommendation

Retain the conditional-UPDATE CAS design described here as the approved claiming architecture. Discovery stays read-only and unchanged, the claim transaction stays short and caller-owned, and existing lifecycle constants/validators/contracts are reused. Claiming, dispatch, worker-loop/shutdown, lease fencing, in-flight heartbeat renewal, and expired-lease recovery are implemented in `WorkerRuntime`, with isolated worker and heartbeat database engines providing operationally bounded driver I/O while preserving UTC session configuration and the unconditional heartbeat join before terminal persistence. Automatic `failed -> queued` retry requeue, retry backoff, and an automatic-retry field-reset helper remain separate future work.
