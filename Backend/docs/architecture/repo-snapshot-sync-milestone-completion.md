# Repo Snapshot Sync Milestone Completion (M6-M8, M10-M11)

## Status

This record documents the evidence-backed completion assessment for Day 5 milestones **M6**, **M7**, **M8**, **M10**, and **M11** for `repo_snapshot_sync`.

- Scope: documentation-only completion record.
- Implementation/tests/migrations: unchanged by this record.
- Source of truth for contract scope: `Backend/docs/architecture/repo-snapshot-sync-handler-contract.md` (roadmap rows 6-8, 10-11).
- M6-M8 runtime baseline inspected: HEAD `3db76e6 feat(worker): implement repository snapshot sync handler` (read-only verification only).
- M10 audit/regression baseline inspected: HEAD `1dda74a` (read-only verification only).
- M11 real-MySQL integration baseline inspected: HEAD `117dbd5` (read-only verification only).

## M6 - Existing Retrieval Service Integration

### Evidence-backed conclusion

**No separate M6 implementation was necessary.** M5 already integrates the existing single-repository retrieval path required by approved Option A.

### Verified implementation evidence

- `Backend/app/worker/repo_snapshot_sync_handler.py` (`RepoSnapshotSyncHandler.run`)
  - Phase 1 captures detached retrieval context via `capture_repository_retrieval_context(...)`.
  - Phase 2 resolves the default-branch HEAD commit SHA via `resolve_repository_default_branch_head(...)`.
  - Phase 2 passes the resolved canonical `commit_sha` into `RepositoryCodeService.retrieve_repository_code_for_context(...)`.
  - The handler does not call installation-wide repository catalog sync.
- `Backend/app/worker/repo_snapshot_ref_resolver.py` (`resolve_repository_default_branch_head`)
  - Validates the default branch/ref input and resolves the default branch to a canonical commit SHA through the Git ref endpoint.
  - Uses the existing GitHub API client path (`get_json(..., allow_missing=True)` for the ref lookup) and returns the parsed canonical SHA.
- `Backend/app/services/repository_code_service.py` (`RepositoryRetrievalContext`, `retrieve_repository_code_for_context`, `_retrieve_commit_scoped`)
  - Provides the DB-free, commit-pinned retrieval path consumed by M5.
  - `retrieve_repository_code_for_context(...)` validates the detached context/client/SHA and delegates to `_retrieve_commit_scoped(...)`.
  - `_retrieve_commit_scoped(...)` performs commit/tree/blob retrieval using the supplied commit SHA (no branch-moving retrieval path).
  - The existing DB-backed `retrieve_repository_code(...)` remains a separate preserved entry point; M5 uses the DB-free context path.

### Why no separate M6 code was needed

- The M6 contract scope is integration of the existing single-repository retrieval service (Option A), not installation-wide `RepositoryService.sync_repositories()`.
- M5 already performs the required integration by composing P2 ref resolution + P3 DB-free commit-pinned retrieval.
- Adding a separate M6 service/abstraction would duplicate existing orchestration/retrieval boundaries without changing behavior.

## M7 - Inaccessible Repositories

### Evidence-backed conclusion

**PASS / no-code conclusion (M7 audit).** The required inaccessible-repository denial behavior is already enforced by M3 ownership/eligibility checks composed into M5 Phase 1.

### Verified implementation evidence

- `Backend/app/worker/repo_snapshot_ownership.py` (`validate_repo_snapshot_ownership_in_session`, `validate_repo_snapshot_ownership`)
  - DB-only, execution-time ownership/eligibility validation.
  - Missing/inactive repository, missing user, or missing `UserInstallationAccess` fails closed with terminal `repo_snapshot_access_denied` (`Repository snapshot synchronization failed.`).
- `Backend/app/worker/repo_snapshot_context.py` (`capture_repository_retrieval_context`)
  - Runs M3 ownership validation before M4 lifecycle validation in one short Phase 1 read session.
  - Rolls back and closes the session in `finally`; no GitHub HTTP is performed in this module.
- `Backend/app/worker/repo_snapshot_sync_handler.py` (`RepoSnapshotSyncHandler.run`)
  - Calls context capture in Phase 1 and returns a typed failure result for `TerminalJobError`/`RetryableJobError` before Phase 2.
  - GitHub client construction and GitHub retrieval occur only after successful Phase 1.
  - No repository/installation lifecycle mutation is performed by the handler; Phase 3 persistence runs only after successful retrieval.

### M7 behavior record

- Terminal classification for Phase 1 ownership/eligibility denial: `repo_snapshot_access_denied`.
- No GitHub HTTP after Phase 1 denial (Phase 2 is not reached).
- No source leakage by handler error path (fixed safe error code/message).
- No lifecycle/ownership/domain mutation by handler/M3 validation path.
- No snapshot persistence on denial path.

## M8 - Deleted Repositories

### Evidence-backed conclusion

**PASS / no-code conclusion (M8 audit).** The required deleted-repository lifecycle denial behavior is already enforced by M4 installation lifecycle validation composed into M5 Phase 1.

### Verified implementation evidence

- `Backend/app/worker/repo_snapshot_installation_lifecycle.py` (`validate_repo_snapshot_installation_lifecycle_in_session`, `validate_repo_snapshot_installation_lifecycle`)
  - DB-only, execution-time installation lifecycle validation.
  - Missing repository/missing associated installation/deleted installation/suspended installation fail closed with terminal `repo_snapshot_access_denied`.
  - No GitHub calls and no lifecycle mutation.
- `Backend/app/worker/repo_snapshot_context.py` (`capture_repository_retrieval_context`)
  - Composes M3 then M4 in one short-lived Phase 1 read session.
  - Captures detached scalars only after M3+M4 pass; rolls back and closes the session in `finally`.
- `Backend/app/worker/repo_snapshot_sync_handler.py` (`RepoSnapshotSyncHandler.run`)
  - Uses Phase 1 context capture before any GitHub HTTP.
  - Returns terminal failure for Phase 1 lifecycle denial without entering Phase 2 retrieval.
  - Does not persist snapshots on denial and does not mutate installation/repository lifecycle state.

### M8 behavior record

- Terminal classification for deleted/suspended/missing installation lifecycle denial: `repo_snapshot_access_denied`.
- No GitHub HTTP after Phase 1 denial.
- No snapshot persistence after denial.
- No installation/repository/ownership/lifecycle mutation after denial.
- Runtime job-state updates (claim/fail/complete bookkeeping owned by the worker runtime/services) are distinct from forbidden installation/lifecycle mutations.

### Focused audit result

Focused M8 audit command (read-only; `PYTHONDONTWRITEBYTECODE=1`):

```powershell
cd D:\Codevanta\Backend; $env:PYTHONDONTWRITEBYTECODE='1'; & 'D:\Codevanta\.venv\Scripts\python.exe' -m pytest -p no:cacheprovider -q tests/test_repo_snapshot_installation_lifecycle.py tests/test_repo_snapshot_ownership.py tests/test_repo_snapshot_retrieval_split.py tests/test_repo_snapshot_sync_handler.py
```

Result: `107 passed in 3.49s`.

## M10 - Failure-Path Tests

### Contract scope and acceptance criteria

**Contract source:** `Backend/docs/architecture/repo-snapshot-sync-handler-contract.md` (roadmap row 10 / §10 table: M10; original task row 10).

**M10 scope (authoritative):**
- Terminal vs retryable failure classification.
- Unexpected handler exceptions mapped to safe `handler_error`.
- `execution_timeout` classification and retry/exhaustion behavior.
- `job.lease_lost` fencing and prevention of stale-worker overwrites.
- M3 ownership/eligibility denials (inaccessible repositories).
- M4 deleted/suspended installation lifecycle denials (deleted repositories).
- Retry budget and maximum-attempt exhaustion.
- Provider failures.
- Database availability failures.
- Oversize and MySQL packet-too-large classification.

**Acceptance criteria (evidence-backed):**
- Existing tests prove terminal/retryable classification and persisted job outcomes for the covered failure paths.
- Unexpected handler exceptions persist safe terminal `handler_error` (`Job execution failed.`) with no secret leakage.
- Timeouts classify as retryable `execution_timeout` and follow retry/exhaustion budget behavior; abandonment is fenced.
- Lease loss emits/logs lease-lost outcome and does not overwrite another worker's state or claim false success/failure.
- M3/M4 denial paths remain terminal `repo_snapshot_access_denied` with no GitHub HTTP, no snapshot persistence, and no lifecycle/ownership mutation.
- Retryable failures retry only while attempts remain and exhaust correctly at max-attempt boundaries; terminal failures exhaust as specified.
- Provider failures, DB availability failures, and oversize/packet-too-large cases map to the existing safe classifications.

### Evidence-backed conclusion

**PASS (M10 audit).** Existing implementation and existing tests already satisfy M10 acceptance criteria. **M10 required no production or test-code changes.**

### Failure-path coverage matrix

| Failure category | Contract/behavior expectation | Existing test evidence (representative) | Evidence confirms |
|---|---|---|---|
| Terminal vs retryable classification | Typed terminal failures exhaust; retryable failures persist retryable state when budget remains | `tests/test_worker_runtime.py::test_retry_and_exhausted_outcomes`; `tests/test_worker_runtime.py::test_typed_worker_errors_classify_retryability`; `tests/test_repo_snapshot_sync_handler.py::test_runtime_failure_persistence_and_error_codes` | Persisted status/error code/outcome events and lease clearing |
| Unexpected handler exception -> `handler_error` | Unexpected exception becomes safe terminal `handler_error` / `Job execution failed.`; no secret leakage | `tests/test_worker_runtime.py::test_unexpected_handler_exception_persists_safe_failure`; `tests/test_repo_snapshot_sync_handler.py::test_handler_rejects_unrecognized_error_class_without_wrapping`; `tests/test_repo_snapshot_sync_handler.py::test_unexpected_integrity_failure_propagates_for_runtime_handler_error`; `tests/test_repo_snapshot_sync_handler.py::test_corrupt_persisted_snapshot_is_not_repaired_or_overwritten` | Safe terminal persistence, no token leakage, no snapshot repair/overwrite |
| `execution_timeout` | Timeout is retryable `execution_timeout`; bounded/best-effort; respects retry/exhaustion | `tests/test_worker_timeout.py` timeout classification/abandonment/fencing tests; `tests/test_worker_runtime.py::test_handler_timeout_persists_retryable_failure`; `tests/test_worker_timeout_mysql.py` fenced/exhaustion cases | Timeout code/message, timed-out outcome, abandonment event, no late overwrite, DB fencing |
| `job.lease_lost` fencing | Lost/stolen lease cannot complete/fail/overwrite; no false success | `tests/test_worker_runtime.py::test_lease_lost_outcome_is_logged_and_does_not_overwrite_row`; completion/failure/recovery lease-fencing suites (`tests/test_worker_completion.py`, `tests/test_worker_failure.py`, `tests/test_worker_recovery.py`, `tests/test_worker_lease.py`) | Lease-lost event/logging, unchanged fenced row/state, conditional-update safety |
| M3 ownership/eligibility denials | Terminal `repo_snapshot_access_denied`; no GitHub HTTP; no snapshot/lifecycle mutation | `tests/test_repo_snapshot_sync_handler.py::test_authorization_denials_are_terminal_without_github_http[...]`; `tests/test_repo_snapshot_sync_handler.py::test_access_revocation_between_runs_fails_closed`; `tests/test_repo_snapshot_ownership.py`; `tests/test_repo_snapshot_retrieval_split.py` | Terminal denial, no HTTP calls, no snapshot rows |
| M4 deleted/suspended lifecycle denials | Terminal `repo_snapshot_access_denied`; no GitHub HTTP; no snapshot/lifecycle mutation | `tests/test_repo_snapshot_sync_handler.py::test_authorization_denials_are_terminal_without_github_http[deleted_installation/suspended_installation]`; `tests/test_repo_snapshot_installation_lifecycle.py`; `tests/test_repo_snapshot_retrieval_split.py` | Terminal denial, no HTTP calls, no snapshot rows, no lifecycle mutation |
| Retry budget / exhaustion | Retryable uses budget; no retry past exhaustion; terminal exhausts | `tests/test_worker_runtime.py::test_retry_and_exhausted_outcomes`; `tests/test_repo_snapshot_sync_handler.py::test_runtime_retryable_exhaustion_policy`; `tests/test_worker_failure.py::test_failure_status_uses_persisted_attempt_budget` | Attempts/status transitions and exhausted outcomes |
| Provider failures | Provider outages classified retryable; ref unavailable classified terminal per implemented path; config errors propagate to safe handler_error | `tests/test_repo_snapshot_sync_handler.py::test_provider_outages_are_retryable`; `tests/test_repo_snapshot_sync_handler.py::test_404_410_ref_commit_tree_is_terminal_ref_unavailable`; `tests/test_repo_snapshot_sync_handler.py::test_missing_or_invalid_default_branch_terminal_ref_unavailable`; `tests/test_repo_snapshot_sync_handler.py::test_configuration_error_propagates_to_runtime_handler_error`; `tests/test_repo_snapshot_ref_resolver.py` | Safe error codes/messages, no snapshot persistence on failure |
| DB availability failures | Recoverable DB availability errors retryable (`repo_snapshot_store_unavailable`); persistence DB errors fenced | `tests/test_repo_snapshot_sync_handler.py::test_store_availability_failures_are_retryable`; `tests/test_worker_runtime.py::test_completion_persistence_operational_error_does_not_claim_success`; `tests/test_worker_runtime.py::test_failure_persistence_operational_error_does_not_retry_stale_lease` | Retryable classification and no false success/failure on persistence errors |
| Oversize / MySQL packet-too-large | Oversize limits and MySQL error 1153 map to terminal `repo_snapshot_too_large` | `tests/test_repo_snapshot_sync_handler.py::test_persistence_limits_reject_with_terminal_too_large`; `tests/test_repo_snapshot_sync_handler.py::test_mysql_packet_too_large_1153_is_terminal`; `tests/test_repository_snapshot_persistence.py` | Terminal too-large result, no snapshot rows |

### Regression evidence (fresh)

Focused M10 regression command covered these 13 modules (read-only evidence recorded as provided):

1. `tests/test_worker_runtime.py`
2. `tests/test_repo_snapshot_sync_handler.py`
3. `tests/test_worker_timeout.py`
4. `tests/test_worker_failure.py`
5. `tests/test_worker_completion.py`
6. `tests/test_worker_recovery.py`
7. `tests/test_worker_lease.py`
8. `tests/test_repo_snapshot_ownership.py`
9. `tests/test_repo_snapshot_installation_lifecycle.py`
10. `tests/test_repo_snapshot_ref_resolver.py`
11. `tests/test_repo_snapshot_retrieval_split.py`
12. `tests/test_worker_logging.py`
13. `tests/test_worker_bootstrap.py`

Result: **808 passed in 9.01s** (0 failures).

The existing tests above provide the required state-transition, event, retry, exhaustion, and lease-fencing assertions for the M10 failure-path scope (including persisted job status/attempt/error/lease-field checks, timeout/abandonment behavior, lease-lost non-overwrite assertions, and no false success/failure on persistence errors).

### Remaining non-blocking findings (not M10 blockers)

- **Runtime lease loss during failure-persistence path lacks a dedicated direct runtime assertion.** Existing coverage is symmetric (completion-path lease-loss runtime test plus failure/completion/recovery service fencing tests), so this is an optional hardening opportunity, not an M10 acceptance gap.
- **Real-client commit/tree HTTP 404/410 classification mismatch remains a separately documented issue.** Contract text expects terminal `repo_snapshot_ref_unavailable` for resolved commit/tree 404/410; handler maps `GitHubResourceNotFoundError`, but the real GitHub client currently maps 404/410 to `GitHubResourceNotFoundError` only when `allow_missing=True` and commit/tree retrieval calls do not set that flag. This is outside M10 and requires a separate contract/implementation decision.
- **Mid-flight GitHub access revocation semantics remain outside M10.** Post-Phase-1 revocation/deleted-on-GitHub behavior can be classified as retryable provider-unavailable in some paths; it is safe (no leak/mutation/partial persistence) but not an M10 contract closure item.

### Explicit exclusion

- **M11 real-MySQL integration breadth is excluded from M10.** M11 remains a separate opt-in MySQL integration milestone (`CODEVANTA_TEST_MYSQL_URL`-gated) and is not claimed complete by this M10 record.

## Separate Outstanding Findings (Not M8 Scope)

The following findings remain unchanged and are **not** marked complete by M6/M7/M8:

1. **Mid-flight access revocation / GitHub-side deletion after Phase 1**
   - If DB state is valid at Phase 1 but repository access is revoked or the repository is deleted/inaccessible on GitHub during Phase 2, current classification depends on endpoint/exception path and may surface as retryable provider-unavailable in some cases.
   - This is outside M8's DB-detected installation lifecycle denial scope and requires a separate contract/implementation decision.

2. **Real-client commit/tree HTTP 404/410 classification mismatch**
   - Contract text states resolved commit/tree 404/410 should map to terminal `repo_snapshot_ref_unavailable`.
   - The handler contains that mapping for `GitHubResourceNotFoundError`, but the real GitHub client currently classifies 404/410 as `GitHubResourceNotFoundError` only when `allow_missing=True`; commit/tree retrieval calls do not set `allow_missing=True`.
   - This can make real commit/tree 404/410 classify as retryable provider-unavailable. It is a separate contract/implementation alignment item and is not changed by this record.

## M11 - MySQL Integration Tests

### Contract scope

**Contract source:** `Backend/docs/architecture/repo-snapshot-sync-handler-contract.md` (§10 roadmap row 11 / original task row 11).

**M11 scope (authoritative):** opt-in real-MySQL integration coverage (`CODEVANTA_TEST_MYSQL_URL`) for binary collation uniqueness for enqueue keys; binary `commit_sha` and parent-compatible `repository_id` collation for snapshot `(repository_id, commit_sha)`; surrogate-UUID PK and portable length checks; linear migration from `f6a7b8c9d0e1`; strict JSON dictionary round-trip; `RepositorySnapshotPersistenceLimits` size limits (including 1,000 skipped-file rejection and terminal error-1153 classification); UTC timestamps; and transaction-isolation duplicate-save behavior.

**Dependencies / scope boundary:** P4, M9, M10. M11 is opt-in real-MySQL integration coverage only. No new production behavior or schema changes. No changes to unrelated M10 failure taxonomy or other outstanding findings.

### Real-MySQL integration run (fresh)

- Environment: opt-in `CODEVANTA_TEST_MYSQL_URL` mechanism; dedicated scratch database `codevanta_enqueue_test_m11`; scratch DB URL passed the project's `mysql_scratch_url()` safety validation (isolated loopback scratch DB). No production database was used.
- MySQL server version: **8.0.46**.
- Modules executed (9):

1. `tests/test_repository_snapshot_store_mysql.py`
2. `tests/test_job_enqueue_mysql.py`
3. `tests/test_worker_discovery_mysql.py`
4. `tests/test_worker_claim_mysql.py`
5. `tests/test_worker_completion_mysql.py`
6. `tests/test_worker_failure_mysql.py`
7. `tests/test_worker_heartbeat_mysql.py`
8. `tests/test_worker_recovery_mysql.py`
9. `tests/test_worker_timeout_mysql.py`

- Result: **51 passed in 48.11 seconds** (0 failures).

### Snapshot-store focused run

- Module: `tests/test_repository_snapshot_store_mysql.py`
- Result: **8 passed in 38.18 seconds**.
- This focused run is included in the nine-module suite's 51 tests above; counts are not additive.

### Acceptance evidence

| M11 acceptance area | Evidence (real MySQL / integration) |
|---|---|
| Binary collation behavior and enqueue-key uniqueness | `tests/test_job_enqueue_mysql.py` (real MySQL/InnoDB): case-variant executable/marker idempotency keys remain distinct under binary collation; exact-key idempotency/conflict behavior and concurrent enqueue race behavior verified on the scratch MySQL DB. |
| Snapshot `commit_sha` binary comparison and repository ID collation compatibility | `tests/test_repository_snapshot_store_mysql.py::test_mysql_snapshot_schema_collations_fk_and_checks` confirms `commit_sha` uses `utf8mb4_bin` and `repository_id` collation matches the parent `repositories.id` collation; `test_mysql_binary_collation_makes_case_variant_shas_distinct` proves case-variant SHAs are distinct rows on real MySQL. |
| Surrogate UUID primary key metadata | `tests/test_repository_snapshot_store_mysql.py::test_mysql_snapshot_schema_collations_fk_and_checks` asserts real MySQL `information_schema` primary-key metadata: `KEY_COLUMN_USAGE` shows `('id', 1)` for `PRIMARY`, `TABLE_CONSTRAINTS` shows `PRIMARY KEY`, and `COLUMNS` shows `id` is `varchar(36)`, `NOT NULL`, `PRI`. |
| Portable length CHECK constraints (including real invalid-value rejection) | `tests/test_repository_snapshot_store_mysql.py::test_mysql_snapshot_schema_collations_fk_and_checks` confirms both CHECK constraint names exist on real MySQL; `test_mysql_length_constraints_reject_invalid_values` executes invalid inserts against real MySQL and asserts actual rejection (MySQL errno 3819 / check-constraint error carrying the expected constraint name) for `ck_repository_snapshots_repository_id_length` (35-char repository_id) and `ck_repository_snapshots_commit_sha_length` (39-char commit_sha), with rollback leaving no partial/invalid rows. |
| Linear Alembic migration from `f6a7b8c9d0e1` | `tests/test_repository_snapshot_store_mysql.py` uses the validated scratch DB fixture that resets the scratch DB and runs Alembic upgrade to head (`run_alembic`/`assert_alembic_ok`) before snapshot tests; migration `a7b8c9d0e1f2_add_repository_snapshots.py` is linearly revised from `f6a7b8c9d0e1` and was applied successfully on the real MySQL scratch DB. |
| Strict JSON dictionary round-trip and corrupt JSON rejection | `tests/test_repository_snapshot_store_mysql.py::test_mysql_save_get_no_overwrite_native_json_and_utc` verifies typed MySQL JSON reads back as a Python `dict` equal to `model_dump(mode="json")` (native JSON column) with no overwrite on duplicate save; `test_mysql_skipped_file_limit_and_corrupt_json` verifies corrupt stored JSON is rejected by strict read (no silent repair). |
| Persistence size limits (1,000 skipped accepted / 1,001 rejected) | `tests/test_repository_snapshot_store_mysql.py::test_mysql_skipped_file_limit_and_corrupt_json` persists a snapshot with 1,000 skipped files and rejects 1,001 skipped files as terminal `repo_snapshot_too_large` (`RepositorySnapshotTooLargeError`) on the real MySQL-backed persistence path. |
| UTC timestamp behavior | `tests/test_repository_snapshot_store_mysql.py` verifies snapshot `created_at` is UTC-consistent on real MySQL; worker MySQL suites verify UTC session/second-precision timestamp behavior for jobs (`test_job_enqueue_mysql.py`, `test_worker_discovery_mysql.py`, claim/completion/failure/heartbeat/recovery/timeout MySQL tests). |
| REPEATABLE READ duplicate detection and concurrent save behavior | `tests/test_repository_snapshot_store_mysql.py::test_mysql_repeatable_read_stale_snapshot_detects_competing_insert` proves a stale REPEATABLE READ snapshot still detects a committed competing insert (no overwrite/false success); `test_mysql_concurrent_saves_insert_once_without_overwriting` proves two real MySQL sessions/threads racing on the same identity yield one insert/one duplicate outcome with no overwrite. |
| Worker lifecycle integration (discovery/claim/completion/failure/heartbeat/recovery/timeout) | Real-MySQL worker suites passed in the same 9-module run: `test_worker_discovery_mysql.py`, `test_worker_claim_mysql.py`, `test_worker_completion_mysql.py`, `test_worker_failure_mysql.py`, `test_worker_heartbeat_mysql.py`, `test_worker_recovery_mysql.py`, `test_worker_timeout_mysql.py` (discovery predicates/order/limits/read-only/UTC boundary; claim fencing/concurrency; completion/failure/heartbeat/recovery lease fencing and token-exactness; timeout failure fencing/exhaustion with no late stale overwrite). |

### Error-1153 evidence (precise; limitation preserved)

- Production implementation (`Backend/app/services/repository_snapshot_store.py`): `save_if_absent()` translates MySQL errno 1153 (`ER_NET_PACKET_TOO_LARGE`) into `RepositorySnapshotTooLargeError`, preserving the terminal error code `repo_snapshot_too_large` (and safe message classification path).
- Unit test `tests/test_repository_snapshot_persistence.py::test_mysql_1153_is_terminal_too_large_before_generic_operational_error` verifies: injected SQLAlchemy `OperationalError` with errno 1153 becomes the expected terminal `repo_snapshot_too_large` error; the public error message is safe; other operational errors remain operational errors; integrity errors are not incorrectly converted.
- Handler-level classification is also covered by deterministic simulation (`tests/test_repo_snapshot_sync_handler.py::test_mysql_packet_too_large_1153_is_terminal`).

**Mandatory limitation:** The MySQL server itself did **not** generate errno 1153 during these integration runs. Error-1153 classification was verified through an injected `OperationalError` (and deterministic simulation), not a real server-generated packet-too-large failure. The observed MySQL global and session `max_allowed_packet` values were both **67,108,864 bytes (64 MiB)**. No server configuration was changed to force this error. This record does not claim that every possible MySQL packet-size failure was reproduced.

### Completion verdict

**M11 is complete** based on the contract's opt-in real-MySQL integration and error-classification coverage (P4/M9/M10 dependency scope), with the server-generated-1153 limitation explicitly preserved. No new production behavior or schema changes were required for M11. No unrelated M10 failure taxonomy or other outstanding findings were changed.

## Completion Record

- M6: complete by existing M5 integration of P2 + P3 DB-free single-repository retrieval path (no separate M6 implementation required).
- M7: PASS / no-code conclusion for ownership/eligibility inaccessibility denial paths covered by M3 + M5 Phase 1.
- M8: PASS / no-code conclusion for deleted/suspended/missing installation lifecycle denial paths covered by M4 + M5 Phase 1.
- M10: PASS / no-code conclusion. Existing implementation and tests satisfy failure-path acceptance criteria (terminal/retryable taxonomy, safe `handler_error`, `execution_timeout`, `job.lease_lost` fencing, M3/M4 denials, retry/exhaustion, provider/DB availability/oversize/packet-too-large failures). Fresh regression evidence: 808 passed in 9.01s across the 13 listed modules; no production or test-code changes required.
- M11: PASS / complete (opt-in real-MySQL integration). Nine integration modules passed (**51 passed in 48.11s**, MySQL 8.0.46, dedicated scratch DB `codevanta_enqueue_test_m11`, validated by `mysql_scratch_url()`; no production DB). Snapshot-store focused run: **8 passed in 38.18s** (included in the 51; not additive). Contract acceptance evidence covered (collation/PK/length checks with real invalid-value rejection, migration from `f6a7b8c9d0e1`, strict JSON round-trip/corrupt rejection, 1,000/1,001 skipped-file limit, UTC timestamps, REPEATABLE READ/concurrent duplicate-save, worker lifecycle MySQL suites). Error-1153 classification verified by injected/simulated `OperationalError` (not server-generated); `max_allowed_packet` observed 67,108,864 bytes (global/session), unchanged. No production/schema changes.
- Outstanding findings listed above remain open and intentionally unchanged.
