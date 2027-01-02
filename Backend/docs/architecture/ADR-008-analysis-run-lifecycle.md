# ADR-008: AnalysisRun Lifecycle and Atomic Enqueue Integration

- **Status:** Approved (design locked for Day 8 implementation planning)
- **Date:** 2026-12-27
- **Scope:** Day 8 M2 architecture decision for integrating `AnalysisRun` creation with `analysis_run` job enqueueing. Documentation only; no production code, tests, migrations, or configuration changed by this ADR.
- **Related contracts/docs:** `Backend/docs/architecture/job-enqueue-contract.md`, `Backend/docs/architecture/job-lifecycle-contract.md`, `Backend/docs/architecture/job-payload-contract.md`, `Backend/docs/architecture/analysis-run-handler-contract.md`, `Backend/docs/architecture/repo-snapshot-sync-milestone-completion.md`.

## 1. Context

### 1.1 Verified current behavior (source-backed)

| Area | Verified current behavior | Evidence |
|---|---|---|
| API enqueue boundary | `POST /api/v1/analysis/runs` validates request, resolves current user, enforces repository access + active installation, computes deterministic idempotency key, enqueues `analysis_run`, commits on success / rolls back on exception, and returns `APIResponse[AnalysisJobEnqueueResponse]`. It does not execute analysis, retrieve files, call GitHub, or invoke worker handlers. | `Backend/app/api/v1/analysis.py` (`enqueue_analysis_run`, `build_analysis_run_idempotency_key`), `Backend/app/api/v1/router.py` |
| Request/response contract | `AnalysisRunRequest` accepts only `repository_id` (canonical UUID) and `commit_sha` (40/64 hex, normalized lowercase). `AnalysisJobEnqueueResponse` is job-row-derived only (no `analysis_run_id`, no findings/results). | `Backend/app/schemas/analysis.py` (`AnalysisRunRequest`, `AnalysisJobEnqueueResponse`, `to_analysis_job_enqueue_response`) |
| Job payload contract | `AnalysisRunPayload` is closed/strict and contains canonical `repository_id`, canonical `user_id`, and normalized lowercase `commit_sha`; no credentials. | `Backend/app/schemas/job.py` |
| Job enqueue semantics | `enqueue_executable_job()` is caller-transaction-owned: no commit/rollback, no autoflush reliance, SAVEPOINT-protected Core insert, duplicate recovery by idempotency-key unique conflict with locking read (`FOR UPDATE`) on recovery path. Same key + same type + same normalized payload returns existing job; same key with different type/payload raises `JobIdempotencyConflictError`. | `Backend/app/services/job_enqueue_service.py` |
| API transaction ownership | Endpoint owns outer request transaction (`db.commit()`/`db.refresh()` on success; `db.rollback()` on exception). Session dependency yields/closes session only. | `Backend/app/api/v1/analysis.py`, `Backend/app/database/session.py` |
| AnalysisRun schema | `analysis_runs` has required `id/repository_id/commit_sha/status/trigger_type/created_at`, nullable `job_id/started_at/completed_at/error_message`; unique `uq_analysis_runs_job_id`; index on `(repository_id, started_at)`. `job_id` is MySQL binary-collation variant; no FK to `jobs.id`; no request-idempotency column/constraint. | `Backend/app/models/analysis_run.py`, migrations `1da2313205a3...`, `579644b2c13f...`, `c9d0e1f2a3b4...` |
| AnalysisRun creation timing | AnalysisRun is currently created only during terminal persistence. `AnalysisPersistenceService` inserts a terminal row (`succeeded` or `failed`) in a DB transaction; it does not create queued/running rows. | `Backend/app/services/analysis_persistence_service.py` (`persist_terminal_result`, `_write_terminal`) |
| Result/status mapping | `complete` and `partial_static` outcomes persist as AnalysisRun status `succeeded`; `failed` persists as `failed`. | `Backend/app/services/analysis_persistence_service.py` |
| Replay/idempotency (persistence) | When `job_id` is supplied, the terminal insert/findings are isolated in a SAVEPOINT (`db.begin_nested()`); on an exact `uq_analysis_runs_job_id` conflict, only that SAVEPOINT is rolled back and the existing row is read on the same caller-owned session (`populate_existing=True`, `FOR UPDATE` where supported), without opening a second session or closing/rolling back the caller's session. Replay is accepted only when `job_id`, `repository_id`, `commit_sha`, and expected terminal status match. Mismatch/missing is a safe persistence failure. | `Backend/app/services/analysis_persistence_service.py` (`_write_terminal`, `_load_existing_run_for_job`, `_replay_existing_run`, `_is_job_id_unique_conflict`) |
| Worker execution boundary | Worker runtime claims in a short tx, executes handler outside DB tx, then records completion/failure in a separate short tx with lease fencing. `AnalysisRunHandler` validates payload/ownership/snapshot, executes analysis, then persists terminal result; on engine failure it maps to safe failed-result persistence. | `Backend/app/worker/runtime.py`, `Backend/app/worker/claim_service.py`, `Backend/app/worker/completion_service.py`, `Backend/app/worker/failure_service.py`, `Backend/app/worker/analysis_run_handler.py` |
| Job lifecycle authority | Job is authoritative for executable lifecycle and lease/retry state. Executable statuses include `queued`, `running`, `succeeded`, `failed`, `cancelled`, `exhausted`. Terminal executable statuses are `succeeded` and `exhausted` (`TERMINAL_EXECUTABLE_STATUSES`); `failed` may be auto-retryable depending on attempt budget; `cancelled` is terminal for automatic processing but manually requeueable. | `Backend/app/core/job_lifecycle.py` |

### 1.2 Verified gap (motivating Day 8)

- There is no persisted pre-execution `AnalysisRun` row for an accepted enqueue request.
- Current terminal persistence is insert-only and replay-expects-terminal-row; a pre-created queued row would require an explicit transition path.
- Job idempotency currently protects duplicate enqueue requests; there is no AnalysisRun request-idempotency key/constraint.

## 2. Decision

### 2.1 Approved future design decisions

1. **AnalysisRun lifecycle (v1):** `queued -> succeeded` or `queued -> failed`.
2. **Job remains authoritative** for execution state, attempts, retries, exhaustion, cancellation, and lease/fencing.
3. **Outcome mapping:** analysis result outcome `partial_static` maps to AnalysisRun status `succeeded` (same as `complete`); `failed` maps to `failed`. No `partial_static` AnalysisRun status.
4. **Association:** `AnalysisRun.job_id` is the unique Job association for v1 (no reverse FK; no new FK required for v1).
5. **Canonical request idempotency:** Job idempotency key is the canonical request idempotency mechanism. No second AnalysisRun idempotency system in v1.
6. **Legacy terminal/cancelled Jobs without AnalysisRun:** must **not** receive a new queued AnalysisRun during enqueue/idempotent repair. Preserve legacy behavior and return the existing Job.
7. **Nonterminal Jobs missing AnalysisRun:** may be repaired by creating a queued AnalysisRun in the same caller-owned transaction.
8. **Concurrency/race recovery:** AnalysisRun insert is SAVEPOINT-protected. On `uq_analysis_runs_job_id` unique-key race loss, roll back only that SAVEPOINT and recover using a locking/current read (`SELECT ... FOR UPDATE` or equivalent), then validate identity/status. Do not rely on ordinary consistent SELECT under MySQL REPEATABLE READ for winner recovery.
9. **Transaction ownership:** API owns the outer request transaction; a new orchestration service participates in caller-owned transaction and must not commit/rollback/close it. `enqueue_executable_job()` remains caller-transaction-owned and unchanged.
10. **Terminal persistence transition:** terminal persistence updates an existing queued AnalysisRun row when present; supports legacy terminal insert when no AnalysisRun row exists; preserves replay safety and duplicate-finding protection.
11. **No compensating failure write in v1:** if terminal persistence fails after job execution/failure mapping, do not add a compensating AnalysisRun failure write.
12. **Schema migration:** no schema migration required for the current v1 design.

### 2.2 Approved non-goals for this design

- No API request/response contract change (no `analysis_run_id` in enqueue response).
- No `running` AnalysisRun status.
- No AnalysisRun status for `partial_static`.
- No second request-idempotency constraint/key for AnalysisRun in v1.
- No worker lease/retry/lifecycle redesign.

## 3. Status and Lifecycle Semantics

### 3.1 AnalysisRun state diagram (approved)

```text
(no row)
  -> queued                                 (atomic with accepted/enqueued Job)

queued -> succeeded                          (terminal result persisted; outcome complete|partial_static)
queued -> failed                             (terminal failure result persisted)
queued -> queued                             (idempotent duplicate request / validated existing row)

Illegal / integrity conflict (fail safely, no overwrite):
any row -> different repository_id/commit_sha/job_id identity for same association
terminal row -> different terminal status/identity for same job_id replay
```

### 3.2 Semantics (approved)

| Status | Meaning | Notes |
|---|---|---|
| `queued` | No terminal analysis result has been durably persisted for this AnalysisRun. | Does **not** assert that the associated Job is queued/running/retryable/lease-owned. |
| `succeeded` | Terminal analysis result durably persisted. | Includes analysis outcomes `complete` and `partial_static`. |
| `failed` | Terminal analysis failure result durably persisted. | Represents terminal persisted analysis failure result, not Job retry state. |

**Job authority (verified + retained):** Job is authoritative for execution, retries, exhaustion, cancellation, and lease state (`Backend/app/core/job_lifecycle.py`, worker claim/failure/completion/runtime services).

**Operational consequence (approved):** a terminal Job may have an AnalysisRun still marked `queued` when terminal result persistence failed or no terminal result was durably persisted.

## 4. Job/AnalysisRun Association and Idempotency

### 4.1 Association rules (approved)

- `AnalysisRun.job_id` is the unique association to `Job.id` (`uq_analysis_runs_job_id`, verified existing).
- AnalysisRun identity must match the associated Job payload identity: same `job_id`, same `repository_id`, same `commit_sha`.
- A valid existing terminal AnalysisRun for the same job is preserved unchanged.
- A valid existing queued AnalysisRun for the same job is preserved unchanged.

### 4.2 Canonical idempotency (approved)

- Canonical request idempotency key remains the Job key built by API: `analysis-run:{sha256(canonical_json([user_id, repository_id, commit_sha]).hexdigest())}` (verified existing).
- Same key + same type + same normalized payload returns existing Job (verified existing enqueue behavior).
- Same key + different payload/type remains a conflict (`JobIdempotencyConflictError`, 409 path) (verified existing behavior).

### 4.3 Legacy compatibility (approved)

Use existing Job lifecycle constants only (no guessed strings):

- **Terminal executable Job statuses (verified):** `TERMINAL_EXECUTABLE_STATUSES = {JOB_STATUS_SUCCEEDED, JOB_STATUS_EXHAUSTED}` (`is_terminal_executable_status`).
- **Cancelled Job status (verified):** `JOB_STATUS_CANCELLED` is terminal for automatic processing but manually requeueable; not in `TERMINAL_EXECUTABLE_STATUSES`.
- **Nonterminal executable statuses for repair eligibility (verified):** `JOB_STATUS_QUEUED`, `JOB_STATUS_RUNNING`, `JOB_STATUS_FAILED` (retryable/nonterminal by lifecycle rules).

Decision table:

| Existing condition | Approved behavior |
|---|---|
| Existing Job is nonterminal (`queued`/`running`/`failed`) and no AnalysisRun exists | Create queued AnalysisRun in caller-owned outer transaction (SAVEPOINT-protected). |
| Existing Job is terminal (`succeeded`/`exhausted`) and no AnalysisRun exists | Do **not** create queued AnalysisRun; return existing Job. |
| Existing Job is `cancelled` and no AnalysisRun exists | Do **not** create queued AnalysisRun; return existing Job (avoid false pending signal). |
| Existing terminal AnalysisRun exists | Validate identity/status; preserve unchanged; return existing Job. |
| Existing queued AnalysisRun exists | Validate identity; preserve unchanged; return existing Job. |
| Existing AnalysisRun identity/status mismatch | Fail safely (integrity/conflict/internal invariant as implemented by safe mapping); do not overwrite. |

## 5. Transaction Ownership and Atomic Operation Sequence

### 5.1 Ownership (approved)

- **API endpoint owns outer transaction** (commit/rollback boundary).
- **Orchestration service is caller-owned-tx**: accepts `Session`, performs domain steps, does not commit/rollback/close.
- **`enqueue_executable_job()` remains unchanged** in ownership/semantics (caller-owned tx, SAVEPOINT insert, no external I/O).

### 5.2 Exact operation sequence (approved)

1. API authenticates request and validates body (`AnalysisRunRequest`).
2. API enforces repository access and active installation (existing DB-only checks).
3. API computes deterministic Job idempotency key from authenticated `user_id`, canonical `repository_id`, canonical lowercase `commit_sha`.
4. Orchestration (same outer tx) calls `enqueue_executable_job()` for `analysis_run` with validated payload and key.
5. Orchestration ensures AnalysisRun for returned `job.id`:
   - if matching terminal/queued AnalysisRun exists: validate and preserve;
   - if Job is terminal/cancelled and no AnalysisRun exists: do nothing;
   - if Job is nonterminal and no AnalysisRun exists: SAVEPOINT insert queued AnalysisRun.
6. On success, API commits outer transaction, refreshes job as needed, returns existing job response DTO.
7. On any exception, API rolls back outer transaction and propagates mapped error (including existing 409 conflict behavior).

**Atomicity contract:** Job enqueue/return outcome and any required AnalysisRun create/repair commit together, or neither commits.

## 6. Concurrency and Duplicate Behavior

### 6.1 Duplicate/idempotency matrix (approved)

| Case | Result |
|---|---|
| Same request repeated sequentially | Same Job returned; same AnalysisRun preserved/ensured as applicable; no duplicate rows. |
| Same request concurrently | One Job row and one AnalysisRun row for that job; losers recover safely. |
| Same idempotency key, different payload | `JobIdempotencyConflictError` / 409 behavior preserved; no partial commit. |
| Existing Job, missing AnalysisRun, Job nonterminal | Create queued AnalysisRun (repair). |
| Existing Job, missing AnalysisRun, Job terminal/cancelled | No queued AnalysisRun created; preserve existing Job. |
| Existing AnalysisRun with mismatched identity/status | Safe failure; no overwrite; outer tx rollback. |

### 6.2 Exact MySQL-safe AnalysisRun insert recovery sequence (approved)

1. Determine whether queued AnalysisRun repair/create is required by Job status rules.
2. Begin SAVEPOINT for AnalysisRun insert.
3. Attempt insert of queued AnalysisRun (`job_id`, repository/commit identity, `status='queued'`, terminal timestamps/error null).
4. If insert succeeds: continue.
5. If unique-key conflict is for `uq_analysis_runs_job_id` only:
   - roll back only that SAVEPOINT;
   - acquire locking/current row with `SELECT ... FROM analysis_runs WHERE job_id = :job_id FOR UPDATE`;
   - if row exists: validate `job_id`, `repository_id`, `commit_sha`, and permitted status (`queued`, `succeeded`, `failed`);
   - if row is valid: preserve (idempotent/recovered winner);
   - if row is missing or invalid: raise safe invariant/integrity error (no blind reinsert, no overwrite).
6. If integrity error is not the expected `uq_analysis_runs_job_id` conflict: re-raise.
7. Do not use ordinary consistent non-locking SELECT as winner-recovery proof under MySQL REPEATABLE READ.

**MySQL runtime verification not performed:** this sequence is design-approved and consistent with existing enqueue patterns/tests, but actual MySQL runtime verification has not yet been executed for this Day 8 flow.

## 7. Terminal Persistence Transition

### 7.1 Approved transition behavior

- Terminal persistence must support existing queued AnalysisRun rows.
- On terminal result for a job with existing queued AnalysisRun: validate identity, then update same row to terminal `succeeded`/`failed` in the same DB transaction used for findings persistence.
- On terminal result for a job with existing terminal AnalysisRun: replay only when identity and expected terminal status match; no duplicate findings/rows.
- On missing AnalysisRun row: support legacy terminal insert path for compatibility with older jobs/rows.
- On identity/status mismatch: fail safely (`AnalysisPersistenceError` / safe mapped error path); do not overwrite.

### 7.2 Mapping (approved)

- `complete` -> AnalysisRun `succeeded` (with findings as currently validated/persisted).
- `partial_static` -> AnalysisRun `succeeded` (with findings as currently validated/persisted).
- `failed` -> AnalysisRun `failed` (no findings).

## 8. Worker Failure/Retry Semantics

### 8.1 Verified baseline

- Worker claim/failure/completion/recovery are lease- and attempt-budget-driven Job operations.
- Handler executes outside DB transaction; terminal persistence and worker lifecycle persistence are separate concerns.

### 8.2 Approved semantics

- **Job retried:** Job follows existing retry/requeue lifecycle; AnalysisRun may remain `queued` until terminal result is durably persisted.
- **Worker crash before terminal persistence:** no terminal AnalysisRun transition committed; AnalysisRun remains `queued`.
- **Terminal persistence fails:** no compensating AnalysisRun failure write in v1. Outer persistence transaction rolls back; AnalysisRun may remain `queued` while Job may become terminally failed by worker/runtime error handling.
- **Job exhausted/cancelled/terminal without persisted result:** AnalysisRun may remain `queued` (meaning no terminal result durably persisted).
- **Successful replay:** same-job terminal replay is idempotent; no duplicate findings.
- **Lease fencing remains authoritative** for job completion/failure/recovery.

## 9. Schema and API Contract Impact

- **Schema migration required:** none for current v1 design.
- **Model/schema changes:** none required by this ADR.
- **API contract changes:** none. Keep `AnalysisRunRequest` and `APIResponse[AnalysisJobEnqueueResponse]` unchanged.

## 10. M3–M10 Implementation Roadmap

| Milestone | Planned scope (design-approved) |
|---|---|
| M3 | Confirm no schema migration; document/lock implementation constraints (no contract/schema drift). |
| M4 | Add caller-owned orchestration service to enqueue Job then ensure AnalysisRun by Job status/identity rules (SAVEPOINT + locking recovery). |
| M5 | Wire API endpoint to orchestration service; preserve request/response contract and endpoint-owned transaction semantics. |
| M6 | Update terminal persistence to transition existing queued AnalysisRun rows, retain legacy insert fallback, preserve replay/idempotency safety. |
| M7 | Add service/unit tests for repair/no-repair rules, conflict handling, atomic rollback, and identity mismatch safety. |
| M8 | Extend API tests for atomic Job+AnalysisRun visibility and unchanged API contract/conflict behavior. |
| M9 | Extend worker integration tests for queued->terminal transitions, retries/crashes/replay, and no duplicate rows/findings. |
| M10 | Add/execute real MySQL integration tests (opt-in scratch DB) for atomicity and concurrent race recovery (`SAVEPOINT` + `SELECT ... FOR UPDATE`). Record runtime verification results. |

## 11. Risks and Assumptions

### Risks

- **Persistence compatibility risk:** current insert-only terminal persistence is incompatible with pre-created queued rows until M6 is implemented.
- **Concurrency risk:** incorrect recovery (non-locking read or wrong conflict classification) can cause false conflicts or inconsistent behavior under MySQL REPEATABLE READ.
- **Operational ambiguity risk:** `AnalysisRun.queued` may remain after Job terminal failure/exhaustion when terminal persistence never succeeded (accepted v1 consequence).
- **Integrity risk:** no DB FK from `analysis_runs.job_id` to `jobs.id`; application logic must enforce identity consistency.
- **Verification risk:** MySQL runtime verification has not yet been performed for this Day 8 flow.

### Assumptions

- v1 keeps Job idempotency as the only request-idempotency mechanism.
- v1 keeps API response contract unchanged.
- `JOB_STATUS_CANCELLED` is treated as non-runnable for missing-AnalysisRun repair (no queued AnalysisRun created), even though it is not in `TERMINAL_EXECUTABLE_STATUSES`.
- Legacy terminal jobs missing AnalysisRun rows are valid historical rows and must not be mutated by enqueue repair.
- No schema migration is needed for v1.

## 12. Verification Note

- **MySQL runtime verification has not yet been performed** for this ADR's Day 8 atomic enqueue/AnalysisRun concurrency flow.
- Existing MySQL integration infrastructure and tests are present in the repository (e.g. `tests/mysql_test_support.py`, `tests/test_job_enqueue_mysql.py`, `tests/test_analysis_run_handler_persistence_mysql.py`), but they were not executed as part of this design/ADR documentation task.
