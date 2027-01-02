# Analysis Run Handler Contract (Day 6; M1.1 source baseline `937b7aa`, current documentation HEAD `8e9a212`)

## Document status and evidence boundary

- **Historical proposal (commit `59d5c2d`, verified source snapshot `7bdcaee`):** This contract was originally written as the Day 6 Microtask 1 design document, before an `analysis_run` handler existed. Its original "proposed" statements are superseded by the current-state statements below and are not presented as current verification.
- **Current-state verification (source baseline `937b7aa`, read-only source inspection):** Every source reference below was verified against tracked files at `937b7aa docs(ci): scope branch protection evidence to snapshot` during Microtask 1.1. Day 6 Microtasks 2-12 and the Day 8 ADR-008 `AnalysisRun` lifecycle are already implemented in tracked history. That reconciliation (Microtask 1.1, commit `3fddfc0`) was documentation-only: it changed no production code, tests, migrations, or ADRs. Subsequent commits `54cc577` (M1.2) and `8e9a212` (M1.3) are also documentation-only; `git diff` confirms no production code, tests, or migrations changed between `937b7aa` and the current documentation HEAD `8e9a212`. This M1.4 note re-checks `ADR-008:22` and the SAVEPOINT replay implementation at `8e9a212`; it does not claim a fresh full-source re-verification.
- **Approved architectural decisions applied here:**
  1. Duplicate replay retains the **SAVEPOINT + caller-owned database session** architecture (`db.begin_nested()`, then `populate_existing=True` / locking read on the same session). No fresh-session requirement is asserted.
  2. **M3** repository ownership validation belongs to handler execution; **M4** active installation validation belongs to API enqueue. The handler does not duplicate M4 validation.
- **Resolved documentation discrepancy (M1.2, commit `54cc577`):** `Backend/docs/architecture/ADR-008-analysis-run-lifecycle.md:22` previously described conflict replay as closing the failed session and reading the existing row in a fresh session; M1.2 corrected that line to the SAVEPOINT-based, caller-owned same-session replay architecture (`db.begin_nested()`, then `populate_existing=True` / `FOR UPDATE` on the same session), consistent with `analysis_persistence_service.py:316-328,455-490` and this contract (§12). This resolution is limited to the `ADR-008:22` replay-lifecycle discrepancy; it does not assert that unrelated architecture discrepancies have been exhaustively ruled out.
- **Verification boundary:** Statements below are source-backed read-only inspection of tracked files. They do not assert CI results, test execution outcomes, or branch-protection enforcement.

## 1. Purpose and scope

**Purpose (reconciled, source-backed contract).** Define the implemented contract for the `analysis_run` worker handler: it executes one claimed analysis job for an authorized repository/commit, reuses existing Day 5 snapshot data and Day 6/7 analysis services, persists one terminal analysis result with same-job idempotency, and returns a worker-runtime-compatible execution result.

**Scope (Microtask 1.1 documentation only).**
- Documents the `analysis_run` executable job type already registered in the job lifecycle/payload contracts and dispatched through the default worker registry.
- Covers handler behavior, dependencies, validation, transaction/lease boundaries, implemented idempotency, failure taxonomy, acceptance criteria for Day 6 microtasks 1-12, and a verified Required Tests map.
- Does **not** implement or modify the handler, tests, migrations, enqueue producers, HTTP endpoints, schemas, or ADRs.

**Out of scope (verified current non-goals for this contract).** No GitHub retrieval/fetch during analysis execution; no runtime lifecycle ownership changes; no running analysis-row persistence; no new provider enablement; no Day 5/Day 7 behavior redesign; no duplicate M4 installation-lifecycle validation in the handler.

## 2. Existing architecture and source references

Verified source references (read-only inspection at source baseline `937b7aa`; no source/test/migration changes through current documentation HEAD `8e9a212`):

| Area | Verified source | Verified behavior |
|---|---|---|
| Job model | `Backend/app/models/job.py:28-228` | `jobs` stores executable/marker lifecycle fields, JSON payload snapshot, attempts/lease/ownership/error fields, unique binary-collation `idempotency_key`, and DB CHECK constraints for kind/type/status coherence and attempt budget. |
| Lifecycle/types | `Backend/app/core/job_lifecycle.py:41-73,104-110,165-411` | Executable types include `repo_snapshot_sync`, `analysis_run` (`104-110`); executable statuses queued/running/succeeded/failed/cancelled/exhausted (`42-60`); transition/attempt/retry/manual-requeue rules defined. |
| Payload schema | `Backend/app/schemas/job.py:37-79` | `AnalysisRunPayload(RepoSnapshotSyncPayload)` (`64-76`) requires canonical lowercase UUID `repository_id`, `user_id`, and 40/64 hex `commit_sha`; uppercase hex input is normalized to lowercase; `extra="forbid"`, `strict=True`; `_PAYLOAD_MODELS` registers it for `analysis_run` (`contracts.py:48-51`). |
| Enqueue + orchestration | `Backend/app/services/job_enqueue_service.py:169-444,469-502`; `Backend/app/services/analysis_run_enqueue_service.py:62-253`; `Backend/app/api/v1/analysis.py:52-111` | `enqueue_executable_job()` is caller-transaction-owned with payload/secret validation and idempotency-key conflict recovery. `enqueue_analysis_run()` adds the `queued` `AnalysisRun` row when permitted and validates existing rows; API endpoint enforces repository access + active installation, computes a deterministic key, and owns the outer commit/rollback. |
| Worker contracts | `Backend/app/worker/contracts.py:48-51,184-196,211-325` | `_PAYLOAD_MODELS` selects `AnalysisRunPayload`; `ClaimedJob` freezes and revalidates payload; `JobExecutionContext` is frozen/validated with `session_factory`/`settings`/`clock`; `JobHandler` protocol is `job_type` + `run(context) -> JobExecutionResult` (`319-325`). |
| Registry/bootstrap/dispatch | `Backend/app/worker/registry.py:65-107`; `Backend/app/worker/bootstrap.py:18-35`; `Backend/app/worker/__main__.py:14-20`; `Backend/app/worker/runtime.py:282-292` | Registry validates/registers handlers and rejects unknown/duplicate types. `build_default_handlers()` returns `[RepoSnapshotSyncHandler(), AnalysisRunHandler()]`; `build_default_registry()` / `build_worker_registry()` and `main()` use it; runtime dispatches via `registry.get_handler(job.job_type)`, recording terminal `handler_unavailable` when absent. |
| Runtime ownership | `Backend/app/worker/runtime.py:56-67,266-465`; `Backend/app/worker/errors.py:12-31` | Runtime requires registry/session factory/UTC clock, claims jobs, builds validated context, executes handler outside DB transaction with timeout, maps result/timeout/exception to lease-fenced completion/failure persistence, and owns retry/exhaustion. |
| Analysis run handler | `Backend/app/worker/analysis_run_handler.py:58-76,123-164,166-202,205-259,262-293,296-332,335-497,500-585` | `AnalysisRunHandler` (`job_type = "analysis_run"`) composes M1-M10 boundaries: payload validation, M3 ownership, snapshot load, M6 understanding DI seam, M7 engine execution, M8 consistency, M9 idempotent persistence, M10 failed-result handling. |
| M3 ownership (handler) | `Backend/app/worker/repo_snapshot_ownership.py:20-90`; `Backend/app/worker/analysis_run_handler.py:139-164` | DB-only check in one short read-only session: active repo + existing user + `UserInstallationAccess` for repo installation; all misses denied as terminal `repo_snapshot_access_denied` with safe generic message. Installation lifecycle (M4) is not checked here. |
| M4 active installation (API enqueue) | `Backend/app/api/v1/analysis.py:82-104`; `Backend/app/services/repository_installation_service.py:13` | `require_active_repository_installation()` runs at API enqueue before `enqueue_analysis_run_service()`. For the separate `repo_snapshot_sync` handler, M3+M4 composition lives in `Backend/app/worker/repo_snapshot_context.py:43-101` and `Backend/app/worker/repo_snapshot_installation_lifecycle.py:30-87`. |
| Snapshot handler precedent | `Backend/app/worker/repo_snapshot_sync_handler.py:68-266` | DB-free GitHub retrieval path; short sessions for auth/context and persistence; no long DB tx during network/retrieval; known failures mapped to safe terminal/retryable codes; unknown exceptions propagate. |
| Snapshot store | `Backend/app/services/repository_snapshot_store.py:162-248`; `Backend/app/schemas/repository_code.py:22-45,87-124` | `get()` returns `RepositoryCodeSnapshot\|None`, validates IDs and normalizes uppercase SHA (`40-44`), raises `ValidationError` on corrupt/malformed stored JSON (no repair). `save_if_absent()` is atomic/idempotent by `(repository_id,commit_sha)`. |
| Code understanding | `Backend/app/services/code_understanding_service.py:93-381` (`understand_repository_code` at `104`) | Pure deterministic `understand_repository_code(snapshot)`; no DB/network/AI/filesystem/subprocess access; validates snapshot consistency. |
| Analysis input binding | `Backend/app/services/analysis_input_service.py:38-58,609-650` | Pure fail-closed reconciliation/binding of Day 5 snapshot + regenerated Day 6 understanding; validates IDs/SHAs/paths/digests/bounds. |
| Analysis engine | `Backend/app/services/code_analysis_service.py:86-334` (`analyze` at `111-304`, `_persist_terminal` at `306-334`); `Backend/app/schemas/analysis.py:44-59,79-479` | `CodeAnalysisService.analyze(snapshot, request=AnalysisRequest())` regenerates understanding once via injected service (`122-124`), binds input, runs static/provider pipeline, builds `RepositoryAnalysisResult`; constructor defaults to `analysis_config_from_settings(settings)` and `NoopProvider()` (`89-109`); `_persist_terminal()` returns immediately when `persistence is None` (`313-314`). |
| Persistence | `Backend/app/services/analysis_persistence_service.py:1-19,54-59,138-490` | Caller-transaction-owned terminal persistence: succeeded run + findings or failed run alone; queued-to-terminal transition; same-job replay with `populate_existing=True`/`FOR UPDATE` and SAVEPOINT conflict isolation; no running row; no DB write retries; finding validation/redaction; `AnalysisPersistenceError.code = "analysis_persistence_failed"`. |
| Analysis schema/models/migration | `Backend/app/models/analysis_run.py:15-51`; `Backend/app/models/finding.py:15-45`; `Backend/migrations/versions/579644b2c13f_add_findings_and_fix_management_tables.py:24-43`; `Backend/migrations/versions/c9d0e1f2a3b4_add_analysis_run_job_id.py:1-49` | `analysis_runs` has nullable unique `job_id` (`uq_analysis_runs_job_id`, `utf8mb4_bin` on MySQL); legacy `job_id = NULL` rows remain valid; findings fingerprint index is non-unique. |
| Lifecycle design context | `Backend/docs/architecture/ADR-008-analysis-run-lifecycle.md` (§§1-12); `Backend/app/services/analysis_run_enqueue_service.py` | Approved `queued -> succeeded` / `queued -> failed` lifecycle, legacy terminal insert preservation, no compensating failure write. `ADR-008:22` was corrected in M1.2 (`54cc577`) to describe SAVEPOINT + same-session replay consistently with §12 (see Document status). |

## 3. AnalysisRunPayload input contract

**Verified implemented contract (reused as-is).** Source: `Backend/app/schemas/job.py:37-79`; validators in `Backend/app/schemas/repository_code.py:22-45`; defensive handler validation in `Backend/app/worker/analysis_run_handler.py:123-136`.

| Field | Type | Required | Validation (verified) |
|---|---|---:|---|
| `repository_id` | `str` | yes | Strict string, len 36, lowercase canonical UUID via `_validate_canonical_uuid`. |
| `user_id` | `str` | yes | Strict string, len 36, lowercase canonical UUID via `_validate_canonical_uuid`. |
| `commit_sha` | `str` | yes | Strict string, len 40-64, 40 or 64 hexadecimal characters; uppercase hex input is accepted and normalized to lowercase by `_validate_commit_sha` (`schemas/job.py:69-76`). |

**Model rules (verified):** `extra="forbid"`, `strict=True`, no optional fields, flat payload. `validate_analysis_run_payload()` accepts the runtime's frozen `Mapping` without mutation and converts `ValidationError` into safe terminal `analysis_invalid_payload` with suppressed chaining.

**Payload normalization vs canonical JSON serialization (verified):** payload normalization is `AnalysisRunPayload.model_validate(...).model_dump()` at enqueue (`Backend/app/services/job_enqueue_service.py:282-302`) and when the worker freezes/revalidates the claimed payload (`Backend/app/worker/contracts.py:184-195`); there is no production `canonical_payload()` helper or `model_dump(mode="json")` payload path. Canonical JSON serialization of the normalized payload is performed separately by `_serialize_payload()` (`Backend/app/services/job_enqueue_service.py:355-370`) using `json.dumps(payload, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`, enforcing sorted keys, compact separators, and the UTF-8 byte limit.

**Contract rule:** `analysis_run` handler accepts only this existing payload shape; no payload expansion (no trigger/provider/snapshot metadata/token fields).

## 4. Handler protocol and registry integration

**Verified implementation.**
- `AnalysisRunHandler` (`analysis_run_handler.py:500-585`) satisfies `app.worker.contracts.JobHandler`: `job_type = "analysis_run"` and `run(self, context: JobExecutionContext) -> JobExecutionResult` (`contracts.py:319-325`). Construction is side-effect free and accepts optional `understanding_service`/`analysis_service` injection for tests.
- `validate_handler()` / `HandlerRegistry` require a registered executable job type, exact string `job_type`, callable `run`, and no duplicate handler types or job types (`registry.py:45-93`).
- **Registration is already in place:** `bootstrap.build_default_handlers()` returns `[RepoSnapshotSyncHandler(), AnalysisRunHandler()]` (`bootstrap.py:18-21`); `build_default_registry()` / `build_worker_registry()` (`24-35`) and `worker/__main__.py:17` wire it into the executable worker. `test_worker_bootstrap.py:63-73` asserts `registry.get_handler("analysis_run")` is an `AnalysisRunHandler`.
- **Dispatch:** runtime resolves the claimed job's type with `registry.get_handler(job.job_type)` (`runtime.py:282-292`). A missing handler is recorded as terminal **`handler_unavailable`** ("No handler registered for this job type.", `runtime.py:56-57,284-292`).
- **Distinct code:** unexpected handler exceptions and malformed `JobExecutionResult` values are recorded by runtime as terminal **`handler_error`** ("Job execution failed.", `runtime.py:58-59,329-337,362-369`). Do not conflate `handler_unavailable` with `handler_error`.

**Contract rule:** keep `AnalysisRunHandler` registered in default bootstrap; no new handler class or registration change is needed.

## 5. Repository ownership and installation lifecycle

**Approved M3/M4 boundary (implemented).**
- **M3 — handler execution.** `validate_analysis_run_ownership()` (`analysis_run_handler.py:139-164`) calls the existing `validate_repo_snapshot_ownership_in_session` (`repo_snapshot_ownership.py:31-90`) in one short-lived, read-only session and always rolls back/closes it. It checks active repository, existing user, and `UserInstallationAccess` linking the user to the repository's current installation. Any denial propagates terminal `repo_snapshot_access_denied` with the existing safe generic message ("Repository snapshot synchronization failed.", `repo_snapshot_ownership.py:20-28`). It is called before snapshot load (`analysis_run_handler.py:542-549`).
- **M4 — API enqueue.** `require_active_repository_installation()` (`api/v1/analysis.py:87-90`; `repository_installation_service.py:13`) enforces active installation lifecycle before enqueue. The handler **does not** perform M4 validation and does not call `capture_repository_retrieval_context()` (that M3+M4 composition remains specific to `repo_snapshot_sync` in `repo_snapshot_context.py:43-101`).
- **No duplicate authorization logic:** M3 predicate and M4 service are reused, not reimplemented. `test_analysis_run_handler_ownership.py` covers M3 at execution; `test_analysis_api.py` and `test_repository_installation_service.py` cover M4 at API enqueue.

## 6. Commit SHA validation

**Verified behavior.**
- `AnalysisRunPayload._validate_commit_sha()` (`schemas/job.py:69-76`) accepts 40 or 64 hexadecimal characters in either case, then normalizes to **lowercase**; the canonical stored representation is lowercase. `validate_commit_sha()` in `schemas/repository_code.py:40-44` applies the same normalization for snapshot identities. Uppercase hexadecimal input is **not** rejected; it is normalized.
- Worker context freezes and revalidates the payload against `_PAYLOAD_MODELS["analysis_run"]` before the handler sees it (`contracts.py:48-51,184-196,225-229`).
- Snapshot store `get()` / `save_if_absent()` validate repository_id/commit_sha (`repository_snapshot_store.py:162-248`).
- `test_analysis_run_handler_payload.py:100`, `test_analysis_run_handler_commit_sha.py:97,131`, `test_analysis_run_handler_snapshot.py:485`, and `test_analysis_api.py:245` verify uppercase-hex normalization and invalid-SHA rejection.

**Contract rule:** treat the validated lowercase SHA as canonical commit identity; never accept refs, branch names, or floating revisions; defensive revalidation must not weaken schema rules.

## 7. Day 5 repository snapshot retrieval

**Verified implementation (`load_analysis_run_snapshot`, `analysis_run_handler.py:166-202`).**
- Uses `repository_snapshot_store.get(session, payload.repository_id, payload.commit_sha)` (`repository_snapshot_store.py:222-248`) in one short-lived read-only session, always rolling back and closing it.
- `None` → terminal `analysis_snapshot_missing` ("Analysis run failed.").
- `ValidationError` from corrupt/malformed stored JSON, or snapshot `repository_id`/`commit_sha` not matching the payload → terminal `analysis_snapshot_invalid` with the same safe generic message; no repair, overwrite, or partial salvage.
- No GitHub retrieval, token minting, ref resolution, or snapshot creation in the handler path.

## 8. CodeUnderstandingService integration (M6 boundary)

**Verified M6 dependency-injection seam.**
- `resolve_analysis_understanding_service()` (`analysis_run_handler.py:205-222`) returns the injected `CodeUnderstandingService` instance unchanged, or constructs one default `CodeUnderstandingService()` when none is supplied. It is a **selection/DI seam only**: it never calls `understand_repository_code` and performs no DB/network/AI/filesystem work.
- `CodeAnalysisService` owns the understanding call internally at `code_analysis_service.py:122-124` and accepts `understanding_service` via constructor injection (`89-109`); there is no separate `analyze(..., understanding=...)` API.

**Verified M7/orchestration single-pass execution.**
- `execute_analysis_run_engine()` (`analysis_run_handler.py:225-259`) passes the exact M6-resolved instance into `CodeAnalysisService(understanding_service=selected_understanding, persistence=None)`; understanding executes **exactly once** inside `analyze()`, outside any DB transaction. The handler never calls `understand_repository_code()` separately and contains no duplicated understanding logic.
- **Boundary:** M6 tests verify DI seam identity, default construction, constructor compatibility, and absence of executed work (`test_analysis_run_handler_understanding.py`). Execution-time assertions (single understanding pass through the real engine, outside DB transactions, snapshot/commit-consistent input) belong to M7/orchestration (`test_analysis_run_handler_engine.py`, `test_analysis_run_handler_orchestration.py`, `test_analysis_run_pipeline_integration.py`).

## 9. CodeAnalysisService integration

**Verified implementation (`code_analysis_service.py:86-334`).**
- Constructor (`89-109`) supports `config`, `persistence`, `understanding_service`, `static_service`, `provider`; defaults are `analysis_config_from_settings(settings)`, `NoopProvider()`, `CodeUnderstandingService(...)`, `StaticAnalysisService(config)`. There is no `AIAnalysisService` class.
- `analyze()` (`111-304`) runs understanding (`122-124`), input binding (`125-127`), static/provider pipeline, finding processing, and returns `RepositoryAnalysisResult` (`complete`, `partial_static`, or `failed`).
- `_persist_terminal()` (`306-334`) returns immediately when `self.persistence is None` (`313-314`); when persistence is configured and fails, it raises `AnalysisExecutionError` with safe analysis/persistence codes (`324-334`).
- `execute_analysis_run_engine()` (`analysis_run_handler.py:225-259`) constructs `CodeAnalysisService(understanding_service=..., persistence=None)` unless an `analysis_service` is injected (used as supplied, without replacement). The handler owns terminal persistence so DB transaction scope is explicit and separated from expensive analysis.

## 10. Repository/commit consistency

**Verified controls.**
- Payload schema validates canonical `repository_id` and lowercase-normalized `commit_sha` (`schemas/job.py:37-79`).
- M3 validates repository/user/installation access for `repository_id` + `user_id` at handler execution (`analysis_run_handler.py:139-164`).
- Snapshot identity is checked against the payload (`analysis_run_handler.py:192-196`). `RepositoryCodeSnapshot` (`schemas/repository_code.py:87-124`) applies field-level validation only (`extra="forbid"`, `strict=True`, canonical lowercase UUID `repository_id`, 40/64 lowercase hex `commit_sha`, and field bounds); it has no cross-field identity or count-vs-files validator.
- Cross-field snapshot identity/accounting consistency is enforced downstream: `CodeUnderstandingService._validate_snapshot()` (`code_understanding_service.py:212-241`, called from `understand_repository_code()` at `:110`) checks per-file `repository_id`/`commit_sha`/`github_repo_id`/`repository_name` identity and count/path consistency; `validate_snapshot_accounting()` (`analysis_input_service.py:58-125`, called by `reconcile_file_universe()` at `:158`, which is called by `bind_analysis_input()` at `:619`) revalidates identity/counts/paths and raises safe `AnalysisInputError` codes.
- `bind_analysis_input()` / `CodeAnalysisService.analyze()` validates snapshot-understanding reconciliation (`analysis_input_service.py:141-162,609-650`, `code_analysis_service.py:122-127`).
- `validate_analysis_run_result_consistency()` (`analysis_run_handler.py:262-293`) requires the result's `repository_id` and `commit_sha` to match the canonical `AnalysisRunPayload`; any mismatch, missing field, or wrong object type raises safe terminal `analysis_input_invalid`. It is invoked by `persist_analysis_run_result()` (`:316`) and `handle_analysis_failure()` (`:467-469`).

**Contract rule:** analyze only the snapshot matching authorized `repository_id` + payload `commit_sha`; never substitute another commit, default branch head, or "latest" snapshot.

## 11. Analysis result persistence

**Verified implementation (`analysis_persistence_service.py:1-19,138-490`; `analysis_run_handler.py:296-332,408-497`).**
- **Caller-owned transaction semantics:** `AnalysisPersistenceService` never begins, commits, rolls back, or closes `self.db`; it requires `self.db.in_transaction()` (`:237-238,285-286`). `persist_analysis_run_result()` (`analysis_run_handler.py:296-332`) owns the short write transaction: `with session_factory() as session, session.begin():` and passes `session_factory=session_factory` to `AnalysisPersistenceService(...).persist_terminal_result(validated, job_id=job_id)`.
- **Queued AnalysisRun lifecycle (ADR-008):** `enqueue_analysis_run()` (`analysis_run_enqueue_service.py:62-100,103-144,147-190`) creates one `queued` `AnalysisRun` atomically with an accepted/repaired nonterminal `analysis_run` job. `persist_terminal_result()` (`analysis_persistence_service.py:203-262`) loads any existing row for `job_id` with `populate_existing=True` and `FOR UPDATE` where supported (`:347-360`), verifies identity (`:424-436`), and transitions `queued -> succeeded` or `queued -> failed` in place (`:362-396`) without duplicating findings. When no `AnalysisRun` exists for the `job_id` (legacy/cancelled/terminal jobs), the legacy terminal insert path is preserved (`:304-345`).
- **Outcome mapping:** `complete` and `partial_static` → `AnalysisRun.status = "succeeded"` with validated/redacted findings; `failed` → `"failed"` with no findings and a safe generic error message (`:226-235`).
- **Terminal persistence failure code:** every persistence or replay-integrity failure maps to safe terminal **`analysis_persistence_failed`** ("Analysis results could not be persisted.", `AnalysisPersistenceError` at `analysis_persistence_service.py:54-59`; handler mapping at `analysis_run_handler.py:65-66,94-100,324-332`). There is **no** retryable `analysis_persistence_unavailable` code. Per ADR-008 §2.1(11) and §8.2 (`ADR-008:46,200`), **no compensating failure write** is attempted: the outer transaction rolls back, the `AnalysisRun` may remain `queued`, and the job lifecycle is decided by runtime error handling.
- **Safe failed-result error codes:** `_SAFE_FAILED_ERROR_CODES` (`analysis_run_handler.py:70-76`) is `get_args(AnalysisIssueCode)` (`schemas/analysis.py:44-59`) minus `analysis_persistence_failed`. `analysis_failure_error_code()` (`347-357`) maps `AnalysisExecutionError.analysis_code` into that fixed set or falls back to `analysis_failed`; non-engine exceptions propagate unchanged. `handle_analysis_failure()` (`408-497`) only accepts an engine-produced `failed` `RepositoryAnalysisResult` or an `AnalysisExecutionError`, sanitizes `error_message` via `_safe_failed_error_code()` (`341-344`), and never copies exception text, worker-only codes, credentials, or source content into `analysis_runs.error_message`.
- **Successful handler outcome after persisted engine failure:** when the engine produces a `failed` result or raises `AnalysisExecutionError`, `AnalysisRunHandler.run()` records a failed terminal `AnalysisRun` via `handle_analysis_failure()` and returns `JobExecutionResult(outcome=JobOutcome.SUCCEEDED)` (`analysis_run_handler.py:551-577`), because the engine failure is now durably recorded. Persistence failures instead raise terminal `analysis_persistence_failed`.

## 12. Idempotency and replay safety (implemented)

**Implemented unique identity.** `AnalysisRun.job_id` is nullable with DB-unique constraint `uq_analysis_runs_job_id` (`models/analysis_run.py:18-31`; migration `Backend/migrations/versions/c9d0e1f2a3b4_add_analysis_run_job_id.py:1-49`), using `utf8mb4_bin` on MySQL for exact case-sensitive job identity. Multiple `NULL` values remain valid for legacy rows. The handler passes `job_id=job.job_id` on every terminal persistence call (`analysis_run_handler.py:561,572,583`). Enqueue idempotency remains keyed by the deterministic `idempotency_key` (`api/v1/analysis.py:52-69`, `job_enqueue_service.py:397-444`), while DB-safe replay protection is keyed by worker `job_id`.

**Same-job duplicate / conflict handling (approved SAVEPOINT + caller-owned session design).**
1. **Existing-row path:** `_write_terminal()` (`analysis_persistence_service.py:264-345`) calls `_load_existing_run_for_job(job_id, for_update=True)` (`:347-360`) using `populate_existing=True` and `with_for_update()` where supported (non-SQLite). `_persist_existing_run()` (`:362-396`) calls `_validate_existing_run_identity()` (`:424-436`) to verify **`job_id`, `repository_id`, and `commit_sha`**. A matching terminal row is replayed without writes or duplicate findings; a `queued` row is transitioned in place; any status/identity mismatch raises safe `AnalysisPersistenceError`.
2. **Exact uniqueness conflict path:** the insert and findings are isolated in `with self.db.begin_nested():` (`:316-328`). Only an exact `uq_analysis_runs_job_id` violation (`:86-115`: MySQL `ER_DUP_ENTRY` 1062 + named constraint key, or SQLite exact column message) raises the internal `_AnalysisJobConflict` signal; the SAVEPOINT rolls back the conflicting insert while the caller-owned outer transaction stays active, and any unrelated `IntegrityError` becomes an ordinary persistence failure.
3. **Same-session winner lookup:** `persist_terminal_result()` routes `_AnalysisJobConflict` to `_replay_existing_run()` (`:250-254,455-490`). It reads the winner through the **same caller-owned `self.db`** via `_load_existing_run_for_job(..., for_update=True)` (`populate_existing=True` + `FOR UPDATE` where supported), never opening a second session, never closing/rolling back `self.db`, and never writing findings. It verifies **`job_id`, `repository_id`, `commit_sha`, and `expected_status`** before treating the conflict as successful replay. A missing, `queued`, or mismatched winner is a safe `AnalysisPersistenceError` (mapped to terminal `analysis_persistence_failed`).
4. **No blind retry or duplication:** the conflict path is read-verify-return or safe failure; no insert is blindly retried and no duplicate findings are created. This covers runtime retry/replay/timeout and uncertain-commit retries for the same job. A different `job_id` may intentionally analyze the same repository commit independently.
5. **Legacy/cold path:** when no pre-created `AnalysisRun` exists for `job_id`, the legacy terminal insert path (`_write_terminal`, `:304-345`) inserts one terminal row atomically, still protected by `uq_analysis_runs_job_id` and the SAVEPOINT replay path above.

**Explicit architecture decision:** no fresh-session requirement exists in this contract. `ADR-008:22` was corrected in M1.2 (`54cc577`) to describe SAVEPOINT-based, caller-owned same-session replay; on this point this contract and ADR-008 are consistent (see Document status).

## 13. Transaction and session boundaries

**Verified constraints.**
- Runtime executes handlers outside a DB transaction (`runtime.py:294-300`).
- `validate_analysis_run_ownership()` uses one short-lived read-only session with `rollback()`/`close()` in `finally` (`analysis_run_handler.py:152-163`).
- `load_analysis_run_snapshot()` uses a second short-lived read-only session with `rollback()`/`close()` in `finally` (`:182-202`).
- **No DB session/transaction is held** during understanding, input binding, static tools, or provider work (`:225-259`; `test_analysis_run_handler_orchestration.py`, `test_analysis_run_pipeline_integration.py`).
- `persist_analysis_run_result()` opens one short caller-owned write transaction after analysis completes (`:324-332`); `AnalysisPersistenceService` performs ORM work only. No sessions leak after return.

## 14. Worker lease and lifecycle ownership

**Verified runtime ownership (unchanged).**
- Runtime claims jobs, creates `JobExecutionContext`, enforces execution timeout, interprets handler result/exception, and persists completion/failure/retry/exhaustion (`runtime.py:266-465`; `timeout.py:40,191,270-271`; `completion_service.py`; `failure_service.py:104-124`).
- Completion/failure persistence is lease-fenced (`runtime.py:380-458`); `LeaseLostError` produces no job-state transition (`runtime.py:320-328,390-398,441-449`).
- Missing handler → terminal `handler_unavailable`; `RetryableJobError` → retryable; `TerminalJobError` → terminal; `execution_timeout` → retryable by budget; unexpected exception or malformed result → terminal `handler_error`.
- **Handler contract:** never mutate `jobs` rows, heartbeat, reclaim, requeue, or complete/fail jobs directly. `AnalysisRunHandler.run()` returns `JobExecutionResult(outcome=JobOutcome.SUCCEEDED)` after durable terminal persistence (`analysis_run_handler.py:533-585`) and propagates safe `TerminalJobError` / `RetryableJobError` / `LeaseLostError` / unknown exceptions unchanged for runtime classification. On uncertain post-persistence state, runtime lease/fencing rules decide.

## 15. Failure taxonomy (implemented, safe codes/messages only)

**Baseline runtime taxonomy:** `JobFailureClass.TERMINAL`/`RETRYABLE`, `TerminalJobError`, `RetryableJobError`, `LeaseLostError`, timeout → `execution_timeout` (retryable by budget), unexpected exception/malformed result → `handler_error`, missing handler → `handler_unavailable` (`runtime.py:56-60,282-378`; `errors.py:12-31`).

| Condition | Class / destination | Code (verified) | Message rule |
|---|---|---|---|
| Payload invalid / defensive validation failure | terminal | `analysis_invalid_payload` (`analysis_run_handler.py:58-59,103-136`) | "Analysis run failed." |
| M3 ownership denied at handler execution | terminal | `repo_snapshot_access_denied` (`repo_snapshot_ownership.py:20-28`) | "Repository snapshot synchronization failed." |
| Snapshot missing for repo+commit | terminal | `analysis_snapshot_missing` (`analysis_run_handler.py:60-62,79-82,190-191`) | "Analysis run failed." |
| Snapshot JSON corrupt/malformed or identity mismatch | terminal | `analysis_snapshot_invalid` (`:61-62,188-189,192-196`) | "Analysis run failed." |
| Input/result identity inconsistency | terminal | `analysis_input_invalid` (`:63-64,85-91,262-293`) | "Analysis run failed." |
| Engine produced failed result or `AnalysisExecutionError` | persisted `failed` `AnalysisRun`; handler returns `SUCCEEDED` | safe `AnalysisIssueCode` from `_SAFE_FAILED_ERROR_CODES` or `analysis_failed` (`:70-76,335-357,408-497,551-577`) | Fixed safe code only; no tool/provider/exception internals. |
| Persistence failure (any, including transient DB error or unsafe replay winner) | terminal | `analysis_persistence_failed` (`:65-66,94-100,324-332`; `analysis_persistence_service.py:54-59`) | "Analysis results could not be persisted." No compensating write. |
| Missing handler (runtime dispatch) | terminal | `handler_unavailable` (`runtime.py:56-57,284-292`) | Runtime-owned safe message. |
| Execution timeout | retryable by runtime budget | `execution_timeout` (`timeout.py:40,191,270-271`) | Runtime-owned safe message. |
| Lease lost before finalize | no transition | n/a (`runtime.py:320-328,390-398,441-449`) | Runtime-owned event only. |
| Unexpected exception / malformed result | terminal by runtime | `handler_error` (`runtime.py:58-59,329-337,362-369`) | Runtime-owned safe message. |

**Safety rule (verified):** never expose source code, tokens, credentials, provider output, raw tool output, SQL, stack traces, or internal exception details in errors/logs/result messages or `analysis_runs.error_message`.

## 16. Processing sequence

Implemented sequence in `AnalysisRunHandler.run()` (`analysis_run_handler.py:533-585`):

1. **Receive context** from runtime and check `JobExecutionContext` type; read claimed `job` and `job.job_id`.
2. **Defensively validate payload** with `validate_analysis_run_payload()` (M2/M4 commit SHA rules; terminal `analysis_invalid_payload` on failure).
3. **M3 ownership in short read-only session:** `validate_analysis_run_ownership()`; close/rollback. No M4 check in handler.
4. **Snapshot in short read-only session:** `load_analysis_run_snapshot()`; classify missing/corrupt snapshot; close/rollback.
5. **Run engine outside DB tx:** `execute_analysis_run_engine()` resolves the M6 understanding service and calls `CodeAnalysisService(understanding_service=..., persistence=None).analyze(snapshot, request=AnalysisRequest())`.
6. **Persist / map engine failure:** on `AnalysisExecutionError` or engine-produced `failed` result, `handle_analysis_failure()` persists a failed terminal `AnalysisRun` with safe error code and returns `SUCCEEDED`; otherwise `persist_analysis_run_result()` validates result identity (M8) and persists with `job_id=job.job_id` (M9), including SAVEPOINT + same-session replay.
7. **Propagate** `TerminalJobError`, `RetryableJobError`, `LeaseLostError`, and unknown exceptions unchanged for runtime classification. Handler never writes `jobs` rows.

## 17. Output contract

**Verified runtime-compatible output:** `JobExecutionResult` (`worker/contracts.py:283-316`).

- Success: `JobExecutionResult(outcome=JobOutcome.SUCCEEDED)` — returned only after durable terminal `AnalysisRun` persistence, including when an engine-produced `failed` result was persisted (`analysis_run_handler.py:551-585`).
- Failure: `JobExecutionResult(outcome=JobOutcome.FAILED, failure_class=TERMINAL|RETRYABLE, error_code=<safe>, error_message=<safe>)`; malformed results are converted by runtime to terminal `handler_error` (`runtime.py:362-369`).
- Handler prerequisite/persistence failures surface as safe `TerminalJobError` rather than a failed `JobExecutionResult`; runtime persists the job failure with lease fencing.

## 18. Explicit non-responsibilities

The `analysis_run` handler must not:
- claim jobs, renew heartbeats, complete/fail/requeue jobs, or mutate `jobs` lifecycle state (runtime owns this).
- perform GitHub API calls, ref resolution, or snapshot retrieval/creation.
- duplicate M4 active installation validation (owned by API enqueue).
- open long-lived DB transactions or execute static tools/providers while holding DB transactions.
- execute `CodeUnderstandingService` separately from `CodeAnalysisService.analyze()` (single pass only).
- create running `analysis_runs` rows or write compensating failure rows when persistence fails.
- persist secrets, source code, provider prompts/outputs, raw tool output, or internal exception details.
- enqueue follow-up jobs or expose HTTP/API behavior.
- redesign Day 5/Day 7 schemas/services; the Microtask 9 persistence/idempotency change is already implemented.

## 19. Acceptance criteria for all 12 Day 6 microtasks

### Required tests (verified module names at source baseline `937b7aa`; no test files changed through `8e9a212`)

Every module below was verified to exist in `Backend/tests/`. The table maps responsibilities to existing test modules; it does not assert test execution results.

| Microtask | Responsibility | Existing test modules |
|---|---|---|
| M2 | Payload validation, invalid payload safe terminal failure | `test_analysis_run_handler_payload.py`, `test_analysis_run_handler_impl.py`, `test_analysis_run_handler_orchestration.py` |
| M3 | M3 ownership at handler execution; M4 active installation at API enqueue (no handler M4) | `test_analysis_run_handler_ownership.py`, `test_analysis_run_handler_snapshot.py` (M3 precedes snapshot), `test_repo_snapshot_ownership.py`, `test_analysis_api.py`, `test_repository_installation_service.py` |
| M4 | Commit SHA 40/64 hex validation, uppercase normalization to canonical lowercase | `test_analysis_run_handler_commit_sha.py`, `test_analysis_run_handler_payload.py`, `test_analysis_run_handler_snapshot.py`, `test_analysis_api.py` |
| M5 | Day 5 snapshot load, missing/corrupt classification, no GitHub/repair | `test_analysis_run_handler_snapshot.py`, `test_repository_snapshot_store.py`, `test_repository_snapshot_store_mysql.py` |
| M6 | `CodeUnderstandingService` DI seam: injected identity, default construction, constructor compatibility, no executed work | `test_analysis_run_handler_understanding.py`, `test_code_understanding_service.py` |
| M7 | Engine orchestration, single understanding pass via injected service, `complete`/`partial_static`/`failed` outcomes, outside DB tx | `test_analysis_run_handler_engine.py`, `test_analysis_run_handler_orchestration.py`, `test_analysis_run_handler_impl.py`, `test_analysis_run_pipeline_integration.py` |
| M8 | Result repository/commit identity consistency vs validated payload | `test_analysis_run_handler_consistency.py`, `test_analysis_run_handler_orchestration.py`, `test_analysis_run_handler_impl.py` |
| M9 | `uq_analysis_runs_job_id`, queued-to-terminal transition, legacy terminal insert, SAVEPOINT + same-session winner lookup, identity/status validation, replay without duplicate rows/findings | `test_analysis_run_handler_persistence.py`, `test_analysis_run_handler_persistence_mysql.py`, `test_analysis_persistence.py`, `test_analysis_run_enqueue_service.py`, `test_analysis_run_enqueue_mysql.py`, `test_analysis_run_worker_integration.py`, `test_analysis_api.py` |
| M10 | Engine failure mapping, safe failed-result codes, terminal `analysis_persistence_failed` (no retryable persistence code), no compensating writes, no secret leakage | `test_analysis_run_handler_failure.py`, `test_analysis_run_handler_orchestration.py`, `test_analysis_run_pipeline_integration.py`, `test_analysis_run_worker_integration.py` |
| M11 | Handler unit boundaries, no DB tx across engine, no session leaks, no `jobs` mutations | `test_analysis_run_handler_impl.py`, `test_analysis_run_handler_orchestration.py`, `test_analysis_run_handler_payload.py`, `test_analysis_run_handler_ownership.py`, `test_analysis_run_handler_commit_sha.py`, `test_analysis_run_handler_snapshot.py`, `test_analysis_run_handler_understanding.py`, `test_analysis_run_handler_engine.py`, `test_analysis_run_handler_consistency.py`, `test_analysis_run_handler_persistence.py`, `test_analysis_run_handler_failure.py` |
| M12 | End-to-end claimed job through real worker registry/runtime, bootstrap/dispatch, retry/lease fencing, API enqueue/status, MySQL behavior | `test_analysis_run_pipeline_integration.py`, `test_analysis_run_worker_integration.py`, `test_worker_bootstrap.py`, `test_worker_registry.py`, `test_worker_main.py`, `test_worker_runtime.py`, `test_worker_architecture.py`, `test_worker_timeout.py`, `test_worker_failure.py`, `test_analysis_api.py`, `test_analysis_status_mapping.py`, `test_analysis_status_response.py`, `test_analysis_status_query.py`, `test_analysis_job_enqueue_response_schema.py`, `test_analysis_run_handler_persistence_mysql.py`, `test_analysis_run_enqueue_mysql.py` |

### Microtask 1 — Define analysis handler contract (historical, at `7bdcaee`)
- Historically delivered by commit `59d5c2d`: `Backend/docs/architecture/analysis-run-handler-contract.md` with sections 1-19; idempotency documented as proposed and assigned to Microtask 9; no production code/tests/migrations/other architecture docs changed.
- Superseded for current-state accuracy by Microtask 1.1; M2-M12 and persistence/idempotency are implemented at `937b7aa`.

### Microtask 1.1 — Reconcile contract with verified source baseline `937b7aa` (historical, documentation-only)
- Only `Backend/docs/architecture/analysis-run-handler-contract.md` changed; no production code, tests, migrations, or ADRs changed.
- Verified registration/dispatch, SAVEPOINT + caller-owned replay, M3/M4 boundary, `handler_unavailable` vs `handler_error`, terminal `analysis_persistence_failed`, and the Required Tests table are documented.
- The then-stale ADR-008:22 fresh-session wording was flagged as a separate documentation follow-up; that follow-up was completed in M1.2 (`54cc577`), and the ADR-008:22 replay-lifecycle statement now agrees with this contract.

### Microtask 2 — Validate AnalysisRunPayload
- `validate_analysis_run_payload()` accepts only canonical `AnalysisRunPayload` (`repository_id`, `user_id`, `commit_sha`) and rejects invalid/missing/extra/non-canonical payload with safe terminal `analysis_invalid_payload`.
- Verified by `test_analysis_run_handler_payload.py`, `test_analysis_run_handler_impl.py`, `test_analysis_run_handler_orchestration.py`.

### Microtask 3 — Validate repository ownership (M3 only)
- `validate_analysis_run_ownership()` enforces M3 in a short read-only session before snapshot read/analysis/persistence; denials yield `repo_snapshot_access_denied` with no analysis or persistence side effects.
- M4 active installation validation is enforced at API enqueue, not duplicated in the handler.
- Verified by `test_analysis_run_handler_ownership.py`, `test_analysis_run_handler_snapshot.py`, `test_analysis_api.py`.

### Microtask 4 — Validate commit SHA
- Canonical lowercase 40/64 hex commit SHA is stored after schema normalization of uppercase hex input; refs/branch names/floating revisions are rejected safely with no GitHub/ref lookup.
- Verified by `test_analysis_run_handler_commit_sha.py`, `test_analysis_run_handler_payload.py`, `test_analysis_run_handler_snapshot.py`, `test_analysis_api.py`.

### Microtask 5 — Integrate Day 5 retrieval service
- `load_analysis_run_snapshot()` reads by `(repository_id, commit_sha)` in a short session; missing → `analysis_snapshot_missing`; corrupt/identity mismatch → `analysis_snapshot_invalid` with no repair/overwrite; no GitHub retrieval.
- Verified by `test_analysis_run_handler_snapshot.py`.

### Microtask 6 — Integrate Day 6 code understanding (DI seam only)
- `resolve_analysis_understanding_service()` returns the injected `CodeUnderstandingService` by identity or constructs one default instance, compatible with `CodeAnalysisService` constructor injection; performs no understanding/analysis/DB/GitHub work.
- Verified by `test_analysis_run_handler_understanding.py`; execution-time assertions are assigned to M7/orchestration.

### Microtask 7 — Integrate Day 7 analysis engine
- `execute_analysis_run_engine()` passes the M6 instance into `CodeAnalysisService(understanding_service=..., persistence=None)` so understanding executes once inside `analyze()`, outside DB transactions; `complete`, `partial_static`, and `failed` outcomes are preserved.
- Verified by `test_analysis_run_handler_engine.py`, `test_analysis_run_handler_orchestration.py`, `test_analysis_run_pipeline_integration.py`.

### Microtask 8 — Validate repository/commit consistency
- `validate_analysis_run_result_consistency()` requires result `repository_id` + `commit_sha` to match the validated payload; mismatch is rejected safely as terminal `analysis_input_invalid` with no partial persistence.
- Verified by `test_analysis_run_handler_consistency.py`, `test_analysis_run_handler_orchestration.py`.

### Microtask 9 — Persist analysis results (implemented)
- Caller-owned transaction persists one terminal result via `AnalysisPersistenceService.persist_terminal_result(..., job_id=job.job_id)`; `complete`/`partial_static` → succeeded + findings, `failed` → failed without findings.
- `uq_analysis_runs_job_id`, `queued -> terminal` in-place transition, legacy terminal insert, and SAVEPOINT + same-session `populate_existing=True`/`FOR UPDATE` winner lookup verify `job_id`, `repository_id`, `commit_sha`, and expected status; no duplicate rows/findings on same-job replay.
- Verified by `test_analysis_run_handler_persistence.py`, `test_analysis_run_handler_persistence_mysql.py`, `test_analysis_persistence.py`, `test_analysis_run_enqueue_service.py`, `test_analysis_run_enqueue_mysql.py`, `test_analysis_run_worker_integration.py`.

### Microtask 10 — Handle failed analysis
- Engine failures persist a safe failed `AnalysisRun` using `_SAFE_FAILED_ERROR_CODES` / `analysis_failed`; persistence failures map to terminal `analysis_persistence_failed` with no compensating write; worker/unknown exceptions propagate unchanged.
- Verified by `test_analysis_run_handler_failure.py`, `test_analysis_run_handler_orchestration.py`, `test_analysis_run_pipeline_integration.py`.

### Microtask 11 — Add handler unit tests
- Unit modules cover validation, M3 ownership, commit SHA, snapshot load, M6 DI seam, M7 engine, M8 consistency, M9 persistence/idempotency, M10 failure mapping, no DB tx across engine, no session leaks, and no `jobs` mutations. Bootstrap/registry wiring is covered by the M12 worker integration modules.
- Modules are enumerated in the Required tests table above.

### Microtask 12 — Add complete pipeline integration tests
- Claimed `analysis_run` jobs run through the real worker registry/runtime/persistence: happy path, partial static, failed outcome, retry/exhaustion, lease loss, duplicate execution/replay, and no long-running DB tx during engine execution.
- Verified module map: `test_analysis_run_pipeline_integration.py`, `test_analysis_run_worker_integration.py`, `test_worker_bootstrap.py`, `test_worker_main.py`, `test_worker_runtime.py`, `test_analysis_api.py`, and the status/MySQL modules listed above.
