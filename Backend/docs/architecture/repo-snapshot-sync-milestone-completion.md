# Repo Snapshot Sync Milestone Completion (M6-M8)

## Status

This record documents the evidence-backed completion assessment for Day 5 milestones **M6**, **M7**, and **M8** for `repo_snapshot_sync`.

- Scope: documentation-only completion record.
- Implementation/tests/migrations: unchanged by this record.
- Source of truth for contract scope: `Backend/docs/architecture/repo-snapshot-sync-handler-contract.md` (roadmap rows 6-8).
- Runtime baseline inspected: HEAD `3db76e6 feat(worker): implement repository snapshot sync handler` (read-only verification only).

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

## Separate Outstanding Findings (Not M8 Scope)

The following findings remain unchanged and are **not** marked complete by M6/M7/M8:

1. **Mid-flight access revocation / GitHub-side deletion after Phase 1**
   - If DB state is valid at Phase 1 but repository access is revoked or the repository is deleted/inaccessible on GitHub during Phase 2, current classification depends on endpoint/exception path and may surface as retryable provider-unavailable in some cases.
   - This is outside M8's DB-detected installation lifecycle denial scope and requires a separate contract/implementation decision.

2. **Real-client commit/tree HTTP 404/410 classification mismatch**
   - Contract text states resolved commit/tree 404/410 should map to terminal `repo_snapshot_ref_unavailable`.
   - The handler contains that mapping for `GitHubResourceNotFoundError`, but the real GitHub client currently classifies 404/410 as `GitHubResourceNotFoundError` only when `allow_missing=True`; commit/tree retrieval calls do not set `allow_missing=True`.
   - This can make real commit/tree 404/410 classify as retryable provider-unavailable. It is a separate contract/implementation alignment item and is not changed by this record.

## Completion Record

- M6: complete by existing M5 integration of P2 + P3 DB-free single-repository retrieval path (no separate M6 implementation required).
- M7: PASS / no-code conclusion for ownership/eligibility inaccessibility denial paths covered by M3 + M5 Phase 1.
- M8: PASS / no-code conclusion for deleted/suspended/missing installation lifecycle denial paths covered by M4 + M5 Phase 1.
- Outstanding findings listed above remain open and intentionally unchanged.
