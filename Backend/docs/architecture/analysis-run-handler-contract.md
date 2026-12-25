# Analysis Run Handler Contract (Day 6)

## 1. Purpose and scope

**Purpose (proposed contract, grounded in verified architecture).** Define the source-backed contract for a future `analysis_run` worker handler that executes one claimed analysis job for an authorized repository/commit, reuses existing Day 5 snapshot data and Day 6/7 analysis services, persists one terminal analysis result, and returns a worker-runtime-compatible execution result.

**Scope (Microtask 1 documentation only).**
- Covers the `analysis_run` executable job type already registered in the job lifecycle/payload contracts.
- Covers handler behavior, dependencies, validation, transaction/lease boundaries, idempotency design, failure taxonomy, and acceptance criteria for Day 6 microtasks 1-12.
- Does **not** implement the handler, tests, migrations, enqueue producers, HTTP endpoints, or schema changes.

**Out of scope (verified current non-goals for this contract).** No GitHub retrieval/fetch during analysis execution; no runtime lifecycle ownership changes; no running analysis-row persistence; no new provider enablement; no Day 5/Day 7 behavior redesign.

## 2. Existing architecture and source references

Verified references (read-only inspection, HEAD `7bdcaee`):

| Area | Verified source | Verified behavior |
|---|---|---|
| Job model | `Backend/app/models/job.py:23-99` | `jobs` stores executable/marker lifecycle fields, JSON payload snapshot, attempts/lease/ownership/error fields. |
| Lifecycle/types | `Backend/app/core/job_lifecycle.py:23-141,165-411` | Executable types include `repo_snapshot_sync`, `analysis_run` (`104-110`); executable statuses include queued/running/succeeded/failed/cancelled/exhausted (`41-73`); transition/attempt/retry/manual-requeue rules defined. |
| Payload schema | `Backend/app/schemas/job.py:10-12,64-138` | `AnalysisRunPayload(RepoSnapshotSyncPayload)` requires `repository_id`, `user_id`, `commit_sha` (`64-91`); strict `extra="forbid"`; canonical `model_dump(mode="json")`; registered for `analysis_run` (`135-138`). |
| Enqueue service | `Backend/app/services/job_enqueue_service.py:142-186,235-438` | `analysis_run` is a supported executable type with payload validation, secret rejection, canonical JSON serialization, savepoint insert, exact-key/same-type/same-payload idempotency conflict handling. |
| Worker contracts | `Backend/app/worker/contracts.py:50-53,71-205,221-357` | `JOB_TYPE_PAYLOAD_MODELS` includes `analysis_run`; `JobExecutionContext` is frozen/validated with immutable JSON payload snapshot and `session_factory`/`settings`; handler protocol is `job_type` + `run(context) -> JobExecutionResult`; `validate_handler` enforces executable type/protocol. |
| Registry/bootstrap | `Backend/app/worker/registry.py:66-107`; `Backend/app/worker/bootstrap.py:23-31` | Registry validates/registers handlers and rejects unknown/duplicate types. Default handlers currently register only `RepoSnapshotSyncHandler()`; **no `analysis_run` handler is registered**. |
| Runtime ownership | `Backend/app/worker/runtime.py:90-123,190-505`; `Backend/app/worker/errors.py:12-31` | Runtime requires registry/session factory/UTC clock, rejects empty registry, claims jobs, builds validated context, executes handler outside DB transaction, maps result/timeout/exception to completion/failure persistence, owns lease-fenced lifecycle transitions. |
| Snapshot handler precedent | `Backend/app/worker/repo_snapshot_sync_handler.py:87-236` | DB-free GitHub retrieval path; Phase 1 auth/context in short session; no long DB tx during network/retrieval; Phase 3 persistence in short session; known failures mapped to safe terminal/retryable codes; unknown exceptions propagate. |
| M3 ownership | `Backend/app/worker/repo_snapshot_ownership.py:20-90` | DB-only check: active repo + existing user + `UserInstallationAccess` for repo installation; all misses denied as terminal `repo_snapshot_access_denied` with safe generic message. |
| M4 lifecycle + Phase 1 context | `Backend/app/worker/repo_snapshot_context.py:43-101`; `Backend/app/worker/repo_snapshot_installation_lifecycle.py` (used by context) | One short read session validates M3 then M4, captures detached `RepositoryRetrievalContext`, then rollbacks/closes. No writes/commits/GitHub calls. |
| Snapshot store | `Backend/app/services/repository_snapshot_store.py:29-42,78-106,170-333`; `Backend/app/schemas/repository_code.py:57-80,175-320` | `get()` returns `RepositoryCodeSnapshot|None`, validates IDs, raises `ValidationError` on corrupt/malformed stored JSON (no repair). `save_if_absent()` is atomic/idempotent by `(repository_id,commit_sha)`, maps 1153 too-large terminal and availability errors retryable. |
| Code understanding | `Backend/app/services/code_understanding_service.py:92-367` | Pure deterministic `understand_repository_code(snapshot)`; no DB/network/AI/filesystem/subprocess; validates snapshot consistency. |
| Analysis input binding | `Backend/app/services/analysis_input_service.py:1-120` (and tests) | Pure fail-closed reconciliation/binding of Day 5 snapshot + regenerated Day 6 understanding; validates IDs/SHAs/paths/digests/bounds. |
| Analysis engine | `Backend/app/services/code_analysis_service.py:84-332`; `Backend/app/schemas/analysis.py:76-325` | `CodeAnalysisService.analyze(snapshot, request=AnalysisRequest())` regenerates understanding, binds input, runs static/provider pipeline, builds `RepositoryAnalysisResult`; persists terminal result only when `persistence` is configured (`261-276`); constructor accepts `persistence=None` (`89-107`). |
| Persistence | `Backend/app/services/analysis_persistence_service.py:29-184` | Terminal-only atomic persistence: succeeded run + findings in one tx, or failed run only; no running row; no DB retry; validates/redacts finding fields. |
| Analysis schema/models | `Backend/app/models/analysis_run.py:15-87`; `Backend/app/models/finding.py:10-90`; `Backend/migrations/versions/579644b2c13f_add_findings_and_fix_management_tables.py:24-43` | `analysis_runs` has no unique idempotency key for repo/commit/job; findings fingerprint index is non-unique. No job linkage column exists. |

## 3. AnalysisRunPayload input contract

**Verified existing contract (reuse as-is).** Source: `Backend/app/schemas/job.py:64-91,135-138`; validators in `Backend/app/schemas/repository_code.py:57-80`.

| Field | Type | Required | Validation (verified) |
|---|---|---:|---|
| `repository_id` | `str` | yes | Strict string, len 36, canonical UUID string via `validate_repository_id`. |
| `user_id` | `str` | yes | Strict string UUID input, canonicalized to `str(UUID(user_id))`. |
| `commit_sha` | `str` | yes | Strict string, len 40-64, lowercase hex via `validate_commit_sha`. |

**Model rules (verified):** `extra="forbid"`, `strict=True`, no optional fields, flat payload. `canonical_payload()` returns `model_dump(mode="json")`.

**Contract decision (recommended):** `analysis_run` handler must accept only this existing payload shape. No payload expansion (no trigger/provider/snapshot metadata/token fields) in Day 6.

## 4. Handler protocol and registry integration

**Verified protocol requirements.**
- Handler must satisfy `app.worker.contracts.JobHandler`: `job_type: str` and `run(self, context: JobExecutionContext) -> JobExecutionResult` (`contracts.py:156-163`).
- `validate_handler()` requires registered executable job type, exact string `job_type` match, and protocol/callable conformance (`contracts.py:165-205`).
- Registry stores validated handlers and resolves by `job_type`; unknown/missing handler is an error (`registry.py:66-107`).
- Runtime resolves handler by claimed `job.job_type`; missing handler is treated as dispatch failure and recorded as terminal `handler_error` (`runtime.py:284-289,347-355`).
- Default bootstrap currently registers only repo snapshot handler (`bootstrap.py:23-31`).

**Contract decision (recommended):**
- New handler class: `AnalysisRunHandler` (name proposed) with `job_type = "analysis_run"`.
- Register in default handler bootstrap as part of implementation microtask(s), after handler exists.
- Handler must be import-safe and side-effect free at construction/registration time (consistent with existing handler pattern).

## 5. Repository ownership and installation lifecycle

**Verified existing behavior to reuse.** Use existing M3/M4 validation path; do not reimplement rules.

- M3 (`repo_snapshot_ownership.py`): allows only when repository exists, `repositories.is_active` is true, requesting user exists, and `UserInstallationAccess` links user to repository's current installation. Any miss returns terminal `repo_snapshot_access_denied` with generic safe message.
- M4 (`repo_snapshot_installation_lifecycle.py`, invoked by `repo_snapshot_context.py`): validates installation lifecycle state; denies inactive/deleted/suspended/missing lifecycle cases per existing contract.
- `capture_repository_retrieval_context()` composes M3 then M4 in one short-lived read session and closes/rolls back (`repo_snapshot_context.py:43-101`).

**Contract decision (recommended):**
- Analysis handler must perform M3 + M4 before loading snapshot/analysis work that depends on authorization.
- Handler may reuse `validate_repo_snapshot_ownership_in_session` / lifecycle validator directly or reuse `capture_repository_retrieval_context` where its scalar capture is harmless. The chosen reuse must preserve existing denial semantics.
- Default denial mapping: keep existing safe `repo_snapshot_access_denied` code/message for ownership/lifecycle denials unless a dedicated analysis-specific code is explicitly introduced later (recommendation: reuse existing code to avoid semantic drift).

## 6. Commit SHA validation

**Verified existing validation.**
- Payload `commit_sha` is canonicalized/validated by schema (`schemas/job.py:89-91`, `schemas/repository_code.py:70-80`): lowercase hex SHA, length 40 or 64.
- Worker context revalidates payload against registered payload model before handler sees it (`contracts.py:120-125,333-357`).
- Snapshot store `get/save_if_absent` also validate repository_id/commit_sha (`repository_snapshot_store.py:82-87,173-175`).

**Contract decision (recommended):**
- Handler must treat payload `commit_sha` as canonical commit identity.
- Handler must not accept non-canonical SHAs, alternate refs, branch names, or floating revisions.
- Defensive revalidation inside handler is allowed but must not weaken schema rules.

## 7. Day 5 repository snapshot retrieval

**Verified dependency.**
- `repository_snapshot_store.get(db, repository_id, commit_sha)` is the existing Day 5 read path (`repository_snapshot_store.py:78-106`).
- Returns `None` when snapshot is absent.
- Raises `ValidationError` when stored JSON is corrupt/malformed for `RepositoryCodeSnapshot` (no repair/overwrite).
- Repo snapshot handler pattern proves snapshot retrieval/persistence should use short-lived sessions and no long-lived business transaction (`repo_snapshot_sync_handler.py:130-139`, `repo_snapshot_context.py:96-101`).

**Contract decisions (required by this microtask).**
- Analysis handler reads the existing snapshot by `repository_id` and `commit_sha` only.
- Analysis handler does **not** perform GitHub retrieval, token minting, ref resolution, or snapshot creation.
- **Missing snapshot is terminal `analysis_snapshot_missing`** with a safe generic message (recommended code/message; message must not expose source/payload internals).
- **Corrupt snapshot is terminal `analysis_snapshot_invalid`** with a safe generic message. The handler must not attempt repair, overwrite, or partial salvage.

## 8. CodeUnderstandingService integration

**Verified dependency.**
- `CodeUnderstandingService.understand_repository_code(snapshot)` is pure/deterministic and performs no DB/network/AI/filesystem/subprocess access (`code_understanding_service.py:1-8,103-204`).
- It validates snapshot identity/count consistency and returns `RepositoryCodeUnderstanding`.
- `CodeAnalysisService` currently owns the understanding call internally (`code_analysis_service.py:118-120`) and accepts an injected `understanding_service` constructor argument (`code_analysis_service.py:89-107`); there is no verified separate `analyze(..., understanding=...)`/precomputed-understanding API.

**Contract decision (recommended):**
- **Microtask 6 (independently verifiable deliverable):** integrate the existing `CodeUnderstandingService` as an explicit handler/orchestration dependency (construct or inject the real service) so tests can verify the Day 6 understanding component is wired for the loaded snapshot. Verification may use the existing constructor injection seam on `CodeAnalysisService` or an equivalent existing seam; no new service API is required.
- **Microtask 7:** integrate `CodeAnalysisService.analyze()` for full analysis orchestration and verify `complete`, `partial_static`, and `failed` outcomes.
- **No double execution:** the final handler flow must execute understanding once. Reuse the same `CodeUnderstandingService` integration/instance through `CodeAnalysisService` (injected) rather than calling understanding separately and then calling `analyze()` in a way that regenerates it again.
- **Architecture limitation / non-artificial resolution:** because `CodeAnalysisService.analyze()` currently performs understanding internally and no precomputed-understanding API exists, the clean boundary is a dependency/wiring seam (Microtask 6) plus full analyze/outcome orchestration (Microtask 7), not two runtime understanding passes. If implementation finds this seam insufficient, the non-artificial resolution is to add a narrow explicit constructor-injected seam only if already absent (not needed here; constructor injection exists) or to document/test the single injected-service call path; do not add artificial wrapper APIs or duplicate work.
- Any understanding execution remains outside DB transactions.

## 9. CodeAnalysisService integration

**Verified dependency.**
- `CodeAnalysisService` exists (`code_analysis_service.py:84-332`); there is no `AIAnalysisService` class.
- Constructor supports `config`, `persistence`, `understanding_service`, `static_service`, `provider` (`89-107`).
- `analyze()` runs understanding/input binding/static/provider/finding processing and returns `RepositoryAnalysisResult` (`111-259`).
- Persistence is optional: `_persist_terminal()` returns immediately when `self.persistence is None` (`268-276`).
- If persistence is configured and fails, service raises `AnalysisExecutionError` preserving analysis/persistence codes (`261-282`).

**Contract decisions (required by this microtask).**
- Reuse `CodeAnalysisService` (Day 7 engine) rather than duplicating analysis logic.
- Configure `CodeAnalysisService` without its internal persistence path for handler orchestration when supported by inspected constructor: pass `persistence=None` (verified supported).
- Handler owns terminal persistence via `AnalysisPersistenceService` so DB transaction scope is explicit and separated from expensive analysis.
- Engine/provider/tool configuration source is an implementation detail to finalize in Microtask 7; defaults must remain bounded and must not expose secrets.

## 10. Repository/commit consistency

**Verified existing consistency controls.**
- Payload schema validates canonical `repository_id` and `commit_sha`.
- M3/M4 validates repository/user/installation access for `repository_id` and `user_id`.
- Snapshot store reads by exact `(repository_id, commit_sha)`.
- `RepositoryCodeSnapshot` validates internal identity/count consistency (`schemas/repository_code.py:299-320`).
- `bind_analysis_input()` / analysis service validates snapshot-understanding reconciliation and commit/repo identity (`analysis_input_service.py`, `code_analysis_service.py:118-125`).

**Contract decision (recommended):**
- The analyzed snapshot must be the exact row for the authorized `repository_id` and payload `commit_sha`.
- Handler must not substitute another commit, default branch head, or "latest" snapshot.
- If snapshot content is internally inconsistent for the requested identity (ValidationError / input mismatch), treat as terminal `analysis_snapshot_invalid` or `analysis_input_invalid` depending on where detected; error must remain safe and generic.

## 11. Analysis result persistence

**Verified existing persistence service.**
- `AnalysisPersistenceService(db)` provides terminal-only atomic writes (`analysis_persistence_service.py:66-184`).
- `persist_completed_result()` inserts one succeeded `analysis_runs` row and all findings in one DB transaction.
- `persist_failed_result()` inserts one failed `analysis_runs` row and no findings in one DB transaction.
- No running-row creation, no DB write retries, finding validation/redaction applied.

**Contract decision (recommended):**
- Persist exactly one terminal analysis result per successful handler execution.
- Use `persist_completed_result` when analysis result outcome is `complete` or `partial_static` (both are terminal analysis outcomes with findings/summary already built); use `persist_failed_result` when outcome is `failed`.
- Persist in a short-lived DB session/transaction opened only after analysis completes.
- Do not call persistence before authorization/snapshot validation/analysis completes.

## 12. Idempotency and replay safety

**Verified current state (gap).**
- Job enqueue has idempotency-key conflict protection (`job_enqueue_service.py:397-438`).
- Runtime is at-least-once and lease-fenced; handler may be re-executed after timeout/lease loss/retry.
- `analysis_runs` / `findings` have no unique DB idempotency constraint for analysis identity and no `job_id` linkage (`analysis_run.py:18-24`, `finding.py:16-27`, migration 579644b2c13f).
- `AnalysisPersistenceService` always inserts new rows.

**Mandatory proposed design (recommended; pending implementation-level verification):**
- **Analysis execution identity is the worker `job_id`.** The handler's durable write identity for one execution attempt lineage is the claimed job.
- **Re-executing the same job must not create duplicate `analysis_runs` or `findings`.** This covers runtime retry/replay/timeout-uncertainty for the same claimed job.
- **A different job may intentionally analyze the same repository commit again.** Same repo+commit is not the global uniqueness key.
- **Proposed persistence mechanism:** add a unique nullable `job_id` association on `analysis_runs` (schema/migration + model + persistence API update), with uniqueness enforced at DB level.
- **Same-job duplicate/conflict handling (required):** on a unique conflict for `job_id`, persistence must use a fresh, usable DB session to retrieve the existing `analysis_runs` row by `job_id` (not a poisoned/rolled-back session). It must verify `job_id`, `repository_id`, and `commit_sha` all match the current job/request identity before treating the conflict as replay.
- **Safe replay vs integrity failure:** treat the conflict as successful replay only when all identities match. If the existing row is missing, inaccessible, or any identity mismatches, return/raise a safe persistence-integrity failure (terminal, safe code/message); do not treat as success.
- **No blind retry/duplication:** never blindly retry the insert after conflict and never insert duplicate findings for the same job. The conflict path must be read-verify-return (or safe integrity failure), not write-retry.
- **Retry after uncertain successful DB commit:** this same read-verify path covers uncertain-commit retries where the first insert may have committed before the worker lost certainty.
- **Microtask boundary:** schema and persistence changes belong to **Microtask 9**, not Microtask 1. Microtask 1 defines the contract only.

**Non-binding implementation note (recommended):** enqueue `idempotency_key` naming should remain deterministic per intended analysis request, but DB-safe replay protection for the same job execution must not rely only on enqueue key because worker/runtime replay is keyed by job lifecycle.

## 13. Transaction and session boundaries

**Verified constraints to preserve.**
- Runtime executes handlers outside DB transaction (`runtime.py:356-363`).
- Repo snapshot handler uses short session for auth/context and separate short session for persistence; no business DB tx during external/expensive work (`repo_snapshot_sync_handler.py:107-139`, `repo_snapshot_context.py:50-101`).
- Analysis engine performs CPU/subprocess/provider work and should not hold DB sessions/transactions (`code_analysis_service.py` flow).

**Contract decision (recommended):**
1. **Auth/session 1 (short, read-only):** validate M3/M4 (and optionally capture minimal repo identity). Roll back/close.
2. **Snapshot/session 2 (short, read-only):** load snapshot by repo+commit. Close.
3. **No DB transaction:** run understanding/binding/static/provider analysis and result construction.
4. **Persistence/session 3 (short, write tx):** persist terminal analysis result atomically. Commit/rollback by persistence/session scope.
5. **No session after return:** handler must not leak sessions/connections.

## 14. Worker lease and lifecycle ownership

**Verified runtime ownership (must not change).**
- Worker runtime claims jobs, creates execution context, enforces timeout, interprets result/exception, and persists success/failure/retry/exhaustion (`runtime.py:203-505`).
- Completion/failure persistence is lease-fenced; lease loss means no job-state transition (`runtime.py:372-408,434-445`, `failure_service.py` contract).
- Handler must not mutate `jobs` rows, heartbeat, reclaim, requeue, or complete/fail jobs directly.

**Contract decision (recommended):**
- Handler returns `JobExecutionResult` only.
- Handler may raise `TerminalJobError` for safe terminal failures or allow known mapped exceptions to be converted by handler/runtime; unexpected exceptions propagate to runtime and become safe terminal `handler_error`.
- On uncertain post-persistence state, handler must not attempt job-row writes; runtime lease/fencing rules decide.

## 15. Failure taxonomy

**Verified runtime taxonomy (baseline):** `terminal`/`retryable` handler results, `TerminalJobError`, timeout -> `execution_timeout` (retryable by budget), unexpected -> `handler_error` (`runtime.py`, `errors.py`).

**Proposed analysis handler taxonomy (recommended; safe codes/messages only):**

| Condition | Class | Code (proposed) | Message rule |
|---|---|---|---|
| Payload invalid / fails defensive validation | terminal | `analysis_invalid_payload` | Generic safe message. |
| Ownership/lifecycle denied (reuse M3/M4) | terminal | `repo_snapshot_access_denied` (reuse verified code) | Reuse existing safe generic message. |
| Snapshot missing for repo+commit | terminal | `analysis_snapshot_missing` | Generic safe message; no repo/user/commit echo required. |
| Snapshot JSON corrupt/malformed/unreadable | terminal | `analysis_snapshot_invalid` | Generic safe message; no source/JSON details. |
| Analysis input binding/consistency invalid | terminal | `analysis_input_invalid` | Generic safe message; may map internal code to safe code. |
| Analysis engine produced failed terminal result (e.g. static unavailable / input failure) | terminal | `analysis_failed` or mapped safe analysis code (decision in implementation) | Generic safe message; no tool/provider internals. |
| Persistence validation/constraint failure (non-transient) | terminal | `analysis_persistence_failed` | Generic safe message. |
| Persistence DB unavailable/timeout/transient SQLAlchemy error | retryable | `analysis_persistence_unavailable` | Generic safe message. |
| Execution timeout | retryable by runtime budget | `execution_timeout` (runtime-owned) | Runtime-owned safe message. |
| Lease lost before finalize | no transition | n/a | Runtime-owned warning/log only. |
| Unexpected exception / unknown error | terminal by runtime | `handler_error` (runtime-owned) | Runtime-owned safe message. |

**Safety rule (required):** never expose source code, tokens, credentials, provider output, raw tool output, SQL, stack traces, or internal exception details in errors/logs/result messages.

## 16. Processing sequence

Recommended handler sequence (aligned with verified runtime/snapshot patterns):

1. **Receive context** from runtime (`analysis_run`, validated immutable payload snapshot).
2. **Defensively validate payload** as `AnalysisRunPayload` (terminal `analysis_invalid_payload` on failure).
3. **Open short read session (M3/M4):** validate ownership and installation lifecycle for `repository_id` + `user_id`; close/rollback.
4. **Open short read session (snapshot):** `get(repository_id, commit_sha)`.
5. **Classify snapshot absence/corruption:** missing -> terminal `analysis_snapshot_missing`; corrupt/invalid -> terminal `analysis_snapshot_invalid`.
6. **Run analysis outside DB tx:** construct `CodeAnalysisService(persistence=None, ...)` and call `analyze(snapshot, request=AnalysisRequest())`.
7. **Open short persistence session/tx:** persist terminal result with `AnalysisPersistenceService` (completed for complete/partial_static, failed for failed). Apply Microtask 9 idempotency rule for same-job replay.
8. **Return success** (`JobExecutionResult.succeeded()`) after durable terminal persistence.
9. **Map known errors** to safe terminal/retryable results; let unknown errors propagate to runtime.

## 17. Output contract

**Verified runtime-compatible output:** `JobExecutionResult` (`worker/contracts.py:127-153`).

- Success: `JobExecutionResult(outcome=JobOutcome.SUCCEEDED)`.
- Failure: `JobExecutionResult(outcome=JobOutcome.FAILED, failure_class=TERMINAL|RETRYABLE, error_code=<safe>, error_message=<safe>)`.
- Handler must not return malformed results; malformed results are treated by runtime as terminal `handler_error`.

**Recommended handler result semantics:**
- Return success only when analysis completed (including engine-produced terminal failed result) **and** terminal persistence completed safely.
- Do not return success when snapshot/prerequisite validation fails or persistence fails.

## 18. Explicit non-responsibilities

The `analysis_run` handler must not:
- claim jobs, renew heartbeats, complete/fail/requeue jobs, or mutate `jobs` lifecycle state (runtime owns this).
- perform GitHub API calls, ref resolution, or snapshot retrieval/creation.
- open long-lived DB transactions during analysis.
- execute static tools/providers while holding DB transactions.
- create running `analysis_runs` rows.
- persist secrets, source code, provider prompts/outputs, raw tool output, or internal exception details.
- enqueue follow-up jobs or expose HTTP/API behavior.
- redesign Day 5/Day 7 schemas/services except the explicitly proposed Microtask 9 persistence/idempotency change.

## 19. Acceptance criteria for all 12 Day 6 microtasks

### Microtask 1 — Define analysis handler contract
- `Backend/docs/architecture/analysis-run-handler-contract.md` exists and contains required sections 1-19.
- Decisions are source-backed; verified behavior is distinguished from recommendations.
- Idempotency design is documented as proposed and assigned to Microtask 9.
- No production code/tests/migrations/other architecture docs changed.

### Microtask 2 — Validate AnalysisRunPayload
- Handler/validation path accepts only canonical `AnalysisRunPayload` (`repository_id`, `user_id`, `commit_sha`) with existing strict rules.
- Invalid/missing/extra/non-canonical payload is rejected with safe terminal `analysis_invalid_payload` (or equivalent documented safe code).
- Unit tests prove valid payload pass and representative invalid payload failures.

### Microtask 3 — Validate repository ownership
- Handler enforces M3 ownership/eligibility before snapshot read/analysis/persistence.
- Missing repo, inactive repo, missing user, or missing installation access yields safe terminal access denial (reusing existing M3 semantics).
- Unit tests prove allow/deny paths and no analysis/persistence side effects on denial.

### Microtask 4 — Validate commit SHA
- Handler accepts only canonical 40/64 lowercase hex commit SHA (schema-aligned).
- Non-canonical/invalid SHA is rejected safely; no GitHub/ref lookup is attempted.
- Unit tests cover canonical SHA acceptance and invalid SHA rejection.

### Microtask 5 — Integrate Day 5 retrieval service
- Handler loads snapshot via existing store by `(repository_id, commit_sha)` using short-lived session.
- Missing snapshot => terminal `analysis_snapshot_missing`.
- Corrupt snapshot => terminal `analysis_snapshot_invalid` with safe message; no repair/overwrite.
- No GitHub retrieval in analysis handler path.
- Unit tests prove loaded/missing/corrupt snapshot behavior.

### Microtask 6 — Integrate Day 6 code understanding
- Deliverable is an independently verifiable `CodeUnderstandingService` integration seam for the handler/orchestration path (real service constructed/injected via existing seam; no invented API, no artificial wrapper).
- Tests prove the injected/constructed `CodeUnderstandingService` is the Day 6 component used for the loaded snapshot and that understanding runs outside DB transaction with snapshot/commit-consistent input.
- The same integration is reused by Microtask 7; no duplicate understanding execution.

### Microtask 7 — Integrate Day 7 analysis engine
- Handler uses `CodeAnalysisService.analyze()` with `persistence=None` for handler orchestration, reusing the Microtask 6 understanding integration (same injected service/instance) without executing understanding twice.
- Engine output `RepositoryAnalysisResult` is handled for `complete`, `partial_static`, and `failed` outcomes.
- Expensive analysis runs outside DB transaction.
- Unit tests prove engine invocation/config seam, single understanding execution, and outcome handling for `complete`, `partial_static`, and `failed`.

### Microtask 8 — Validate repository/commit consistency
- Handler analyzes only the snapshot matching authorized `repository_id` + payload `commit_sha`.
- Internal snapshot/input identity mismatch is rejected safely (terminal) with no partial persistence.
- Tests prove mismatch is surfaced as safe failure and no wrong-commit substitution occurs.

### Microtask 9 — Persist analysis results
- Handler persists terminal analysis result through `AnalysisPersistenceService` in a short transaction.
- Success/partial_static persist succeeded run + findings; failed analysis persists failed run only.
- Proposed same-job replay protection (`job_id` uniqueness on `analysis_runs`, safe duplicate handling) is implemented and verified.
- Migration/model/service/tests included for persistence/idempotency change; no duplicate rows for same job replay.

### Microtask 10 — Handle failed analysis
- Engine/persistence/prerequisite failures map to documented safe terminal/retryable taxonomy.
- No secrets/source/provider output/internal exception details leak in result/log/error fields.
- Unexpected exceptions propagate to runtime for safe `handler_error` handling unless explicitly mapped.
- Unit tests cover missing snapshot, corrupt snapshot, access denied, engine failure, persistence transient failure, and unexpected exception behavior.

### Microtask 11 — Add handler unit tests
- New unit tests cover contract/validation/authorization/snapshot load/engine orchestration/persistence mapping/idempotency guards.
- Tests assert no DB transaction is held across engine execution and no sessions leak.
- Tests assert worker job rows are not mutated by handler.

### Microtask 12 — Add complete pipeline integration tests
- Integration tests exercise claimed `analysis_run` job through worker runtime with registered handler.
- Happy path proves snapshot -> analysis -> persisted terminal result -> job succeeded.
- Failure paths prove safe job failure/retry/exhaustion behavior and no duplicate analysis rows on replay/duplicate job handling per Microtask 9 design.
- Existing worker/runtime/snapshot/analysis suites remain green.
