# Repo Snapshot Sync Handler Contract

## 1. Purpose, scope and status

This document defines the **Option A — single-repository, commit-pinned snapshot
synchronization** contract for the `repo_snapshot_sync` executable job type.
It originated as a **Microtask 1 (M1) documentation and current-contract
conformance artifact only**, defining interfaces, boundaries, and tests without
implementing future behavior. The P4 persistence subset of its §8–§9 decisions
has since been **authorized and implemented**. P2 (default-branch/refname
resolution) and P3 (retrieval-context separation and the DB-free retrieval path)
are implemented. M5 `RepoSnapshotSyncHandler` orchestration is implemented, and
the default worker registry/bootstrap registers the handler
(`app/worker/bootstrap.py`). This does **not** mean an end-to-end
user-accessible or production-ready repo-snapshot-sync feature is complete.

Explicitly out of scope / remaining gap:

- `RepositoryService.sync_repositories()` installation-wide catalog
  synchronization. M6 ("integrate existing repository sync service") is
  interpreted under approved Option A as integrating the existing
  **single-repository** code retrieval service
  `RepositoryCodeService.retrieve_repository_code`
  (`Backend/app/services/repository_code_service.py:208-333`). This remains a
  separate operation and is **not** a `repo_snapshot_sync` job producer.
- No dedicated `repo_snapshot_sync` API producer/endpoint was found. The
  existing installation-wide repository catalog sync endpoint is not a
  snapshot-sync job producer.
- Any Day 6–12 work (`analysis_run` handler, findings/analysis APIs, retry
  redesign, recovery redesign, or observability work). `analysis_run` is
  referenced only where its payload schema inherits `RepoSnapshotSyncPayload`.

**Authorization status:** M1 was approved for the contract and conformance-test
files only (historical authorization boundary). P2 (refname validator and
default-branch HEAD resolution) and P3 (`RepositoryRetrievalContext`
read-transaction split) are implemented. P4 implementation (durable
`repository_snapshots` model, linear Alembic migration, and narrow
`save_if_absent`/`get` store) is now **authorized and implemented**, including
the intentional MySQL `repository_id` collation exception documented in §8.4.
M5 handler orchestration and default registry/bootstrap integration are now
implemented (separately from the P4 persistence delivery boundary below). Later
microtask work not covered by this status requires its own authorization.

**P4 scope boundary (historical delivery boundary):** P4 delivered the
snapshot-persistence responsibility: persistence schema, migration, store, and
narrow size/serialization rules. P4 **excluded** M5 handler orchestration and
`HandlerRegistry`/bootstrap integration (`app/worker/registry.py`,
`app/worker/bootstrap.py`), as well as any `jobs` row writes, GitHub HTTP, or
installation-wide `RepositoryService.sync_repositories()`. M5 orchestration and
default registry/bootstrap integration were implemented separately afterward;
their historical exclusion from P4 does not mean they remain unimplemented.

M1 itself created no model, migration, handler, payload schema change, ref
validator, retrieval refactor, or handler registration; the P4 persistence
implementation is covered by the authorization status above.

---

## 2. Verified current architecture baseline (exact paths and lines)

All line references below are to the repository state at M1
(`HEAD = dc78136`, `feat(worker): implement minimal worker runtime`).

| Component | Verified location and facts |
|---|---|
| `Job` | `Backend/app/models/job.py:75-227`: no `user_id` column; `payload` is `sa.JSON()` (`:114-117`); `idempotency_key` is `_exact_string(255)`, `unique=True`, `nullable=True` (`:199-205`); naive UTC timestamps (`:207-209`). |
| `RepoSnapshotSyncPayload` | `Backend/app/schemas/job.py:37-61` (M2): `ConfigDict(extra="forbid", strict=True)`; `repository_id` and `user_id` (both 36-char canonical lowercase UUIDs, shared `_validate_canonical_uuid` at `:51-61`). `AnalysisRunPayload` inherits both and adds `commit_sha` (`:64-76`). |
| `_PAYLOAD_MODELS` | `Backend/app/worker/contracts.py:48-51` and `Backend/app/services/job_enqueue_service.py:140-143`: map `repo_snapshot_sync` and `analysis_run` to their schemas. |
| `enqueue_executable_job` | `Backend/app/services/job_enqueue_service.py:169-198`: `(db, job_type, payload, idempotency_key, max_attempts)`; no user or `request_id` parameter; caller owns the transaction. Key pattern at `:127-129`, max length at `:114`, `_resolve_existing` at `:415-436`, existing-job return at `:214-218`. Canonical JSON byte convention at `:354-369`. |
| `HandlerRegistry` | `Backend/app/worker/registry.py:45-62` (`_validate_handler`), `:65-106` (`HandlerRegistry`, `get_handler`); requires an instance, exact built-in `str` `job_type`, callable `run`. |
| `JobHandler` | `Backend/app/worker/contracts.py:315-321`: `job_type: str` and `run(context: JobExecutionContext) -> JobExecutionResult`. |
| `ClaimedJob` | `Backend/app/worker/contracts.py:210-255`: frozen, slots, revalidates payload via `_prepare_payload` (`:184-195`) into a `MappingProxyType`. |
| `JobExecutionContext` | `Backend/app/worker/contracts.py:258-280`: exactly `job`, `worker_id`, `settings`, `clock`, `session_factory`; no `Session`, `User`, or `user_id`. |
| `JobExecutionResult` | `Backend/app/worker/contracts.py:283-312`: `SUCCEEDED` forbids all error fields; `FAILED` requires `failure_class`, `error_code`, `error_message`. |
| `WorkerRuntime` | `Backend/app/worker/runtime.py:55-67`, `:136-139`, `:266-339`, `:380-474`: `_MVP_CLAIM_LIMIT = 1`; claim and terminal persistence in separate short lease-fenced transactions; no session held during `run()`. |
| Timeout/error codes | `Backend/app/worker/timeout.py:40-41` (`execution_timeout`); `runtime.py:56-60` (`handler_unavailable`, `handler_error`, `persistence_unavailable`); `worker/errors.py:88-105` (`validate_error_code`, `validate_error_message`), `:126-144` (`RetryableJobError`, `TerminalJobError`, `LeaseLostError`). |
| Worker logging | `Backend/app/worker/logging.py:7-12,31-45`: explicit allowlist `ALLOWED_EVENT_FIELDS`; forbids lease tokens, payloads, credentials, and source code. |
| `InstallationService` | `Backend/app/services/installation_service.py:43` (`OWNER_ROLE = "owner"`), `:330-337` (access creation), `:492-502` (`get_installation_for_user`), `:532-548` (`_owned_installation`: joins `UserInstallationAccess` + `deleted_at IS NULL`). |
| `UserInstallationAccess` | `Backend/app/models/user_installation_access.py:7-41`: `UniqueConstraint("user_id", "installation_id")`; cardinality permits multiple users per installation. |
| `RepositoryCodeService` | `Backend/app/services/repository_code_service.py:58-108` (`RepositoryFileFilterConfig`), `:208-333` (`retrieve_repository_code`), `:345-363` (`_owner_and_repo`, `_repository_path`), `:366-399` (`_parse_commit`, `_parse_tree`), `:445-506` (`_fetch_source`), `:508-532` (`_source_file`). |
| `GitHubApiClient` | `Backend/app/services/github_api_client.py:55-72` (`get_json`), `:165-204` (`_resolve_url`), `:222-263` (`_send`, `_json_body`). |
| `AnalysisLimits` | `Backend/app/core/analysis_config.py:26-43`: `max_source_bytes=1_000_000`, `max_source_chars=1_000_000`, `max_source_lines=50_000`, `max_files=250`, `max_persisted_findings=500`, `max_file_path_chars=2_048`. `Settings.ANALYSIS_MAX_FILES=250` (`app/core/config.py:55`). |
| `RepositoryCodeSnapshot` | `Backend/app/schemas/repository_code.py:42-109`: strict, `extra="forbid"`; `RepositorySourceFile` (`:42-70`), `SkippedRepositoryFile` (`:73-80`, `file_path` `min_length=1`). |
| UTF-8 / line accounting | `Backend/app/services/analysis_input_service.py:443-474,549-589`; `Backend/app/core/python_source_parser.py:304-312` (`count_source_lines = LF + CR - CRLF + 1`). |
| Executable producers | None exist. Only `Job(...)` producers are marker rows: `Backend/app/services/github_webhook_service.py:125-145` and `Backend/app/services/installation_service.py:314-326`. `Backend/app/api/v1/router.py:1-18` mounts no sync or jobs endpoint. |

---

## 3. Payload contract

### 3.1 Current (M2 implemented)

`RepoSnapshotSyncPayload` is
`{"repository_id": <canonical lowercase UUID>, "user_id": <canonical lowercase UUID>}`
(`app/schemas/job.py:37-61`, `ConfigDict(extra="forbid", strict=True)` at `:40`;
shared `_validate_canonical_uuid` at `:51-61`). `analysis_run` payloads are `{"repository_id",
"user_id", "commit_sha"}` via `AnalysisRunPayload` inheritance (`:64-76`).
`ClaimedJob` freezes and revalidates the payload on construction
(`app/worker/contracts.py:184-195,229`); the handler does not re-validate
schema or mutate the payload.

### 3.2 M2 identity and compatibility notes

- `user_id` is an **identity selector only**, never an authorization grant.
  Authorization is evaluated against **current database state at execution
  time** (not enqueue time) and is DB-enforced only.
- **M3 (ownership/eligibility):** the repository must exist, `Repository.is_active`
  must be `TRUE`, and the explicit payload `user_id` must have a matching
  `UserInstallationAccess` row for the installation currently associated with
  that repository (`Repository.installation_id -> GitHubInstallation.id`).
  Missing repository, inactive repository, missing user, or missing access
  association fail closed with the same safe terminal error
  `repo_snapshot_access_denied` / `Repository snapshot synchronization failed.`
  (no existence leak). Multiple users may have valid access to one
  installation; never infer a unique owner.
- **M4 (installation lifecycle, exclusively):** `GitHubInstallation.deleted_at IS NULL`
  and `GitHubInstallation.suspended_at IS NULL`. M3 does not perform lifecycle
  validation.
- `user_id` is not secret material and passes the secret-material checks at
  `job_enqueue_service.py:145-166`; `MAX_PAYLOAD_BYTES = 16 * 1024` (`:111`)
  is unaffected.
- `RepoSnapshotSyncPayload` has **no `commit_sha` or `request_id`**; the
  snapshot represents the current default-branch HEAD resolved at execution
  time (P2), and `request_id` is producer-owned in the idempotency key (§4.3).
- M2 updated `app/schemas/job.py`, enqueue docstrings/docs, and tests. Because
  `ClaimedJob` revalidates on claim, any pre-existing persisted executable row
  without `user_id` fails closed and requires an explicit operator-approved
  cleanup or backfill (`job-payload-contract.md:119-140`). Before M2, the
  known local development and test databases were verified to have zero such
  rows after an operator-approved removal of one legacy queued test row.

---

## 4. Enqueue idempotency contract

### 4.1 Current uniqueness and retention semantics (verified)

- `jobs.idempotency_key` is permanently unique (`app/models/job.py:199-205`)
  with MySQL `utf8mb4_bin` binary collation
  (`migrations/versions/f6a7b8c9d0e1_harden_job_string_collations.py:7-20,33-41,148-169`).
  Key format is lowercase `<namespace>:<value>`, ≤255 chars
  (`job_enqueue_service.py:114,127-129,304-320`), with marker namespaces
  reserved (`:133-138`).
- `_resolve_existing` (`:415-436`): same key + same `job_type` + same canonical
  payload → return the existing `Job` unchanged (its `max_attempts` remains
  authoritative); same key + different payload/type →
  `JobIdempotencyConflictError`; concurrent duplicate insert recovers only on
  an `idempotency_key` unique violation (`:439-499`).
- **No retention, TTL, or pruning of `jobs` rows exists** in `app/` or
  `app/worker/`; terminal rows (`succeeded`/`exhausted`, `completed_at`,
  `app/core/job_lifecycle.py:42-60,72`) persist indefinitely. Only test
  fixtures delete rows (`tests/test_job_lifecycle_migrations.py:485,672`).

### 4.2 Why `repo-snapshot:<repository_id>` is unsuitable

Because keys are permanent and unique, a repository-scoped key permits exactly
one enqueue for the lifetime of the `jobs` table. After the first job reaches
any terminal status, a repeated sync request for the same repository either
silently returns the old terminal row (if the payload is identical — no new
sync work is performed) or raises `JobIdempotencyConflictError` (if any payload
field changed, e.g. a different `user_id`). There is no TTL or cleanup to
release the key.

### 4.3 Correct enqueue key and producer retention contract

- **Key:** `repo-snapshot:<repository_id>:<request_id>` where `<request_id>` is
  a canonical lowercase UUID (`str(uuid4())`) generated once per logical sync
  request. Length `13 + 1 + 36 + 1 + 36 = 87` ≤255; matches
  `_IDEMPOTENCY_KEY_PATTERN` (`job_enqueue_service.py:127-129`).
- **Producer retention:** the producer (not yet existing — do not invent an
  endpoint or service) generates `request_id` once per logical request and
  durably associates it with that request (persisted on the producer's request
  record, or supplied explicitly by the caller as an idempotency token). Every
  retry of the same logical request reuses the retained `request_id` and
  constructs the identical key and identical normalized payload
  `{"repository_id": ..., "user_id": ...}`; `_resolve_existing` then returns
  the existing `Job`. A genuinely new sync request allocates a fresh
  `request_id`, producing a new key and a new `queued` job, never blocked by
  retained terminal rows. Reusing a `request_id` with a different payload
  raises `JobIdempotencyConflictError`.
- **API boundary:** the only executable enqueue entry point is
  `enqueue_executable_job(db, "repo_snapshot_sync", payload, idempotency_key, max_attempts)`
  (`job_enqueue_service.py:169-198`), called inside the producer's own
  transaction. It has no `request_id` parameter; `Job.correlation_id`
  (`app/models/job.py:184-187`) is not populated by this service and must not
  be repurposed as an idempotency key.
- **Three distinct uniqueness layers:**
  1. *Enqueue idempotency* = `jobs.idempotency_key` unique per logical request
     (permanent, no pruning).
  2. *Execution dedupe* = atomic claim + canonical UUID `lease_token` fencing
     + `_MVP_CLAIM_LIMIT = 1` (`app/worker/runtime.py:62,118-119,380-474`).
  3. *Artifact uniqueness* (P4) = `UNIQUE(repository_id, commit_sha)` on the
     durable `repository_snapshots` table (surrogate UUID primary key; MySQL
     `utf8mb4_bin` on `commit_sha`, `repository_id` using the same collation as
     `repositories.id` for foreign-key compatibility, and mandatory canonical
     lowercase UUID validation), with an atomic
     dialect-aware `save_if_absent(snapshot) -> bool` no-op on duplicate.
     Repeated requests for the same HEAD write no duplicate artifact and never
     overwrite the existing row; a moved HEAD writes a new immutable row. No
     check-then-insert, no overwrite, and no `Job` row locking (§8.4–§8.5).

---

## 5. Identity, ownership, and lifecycle boundaries

- **Target handler:** `Backend/app/worker/repo_snapshot_sync_handler.py` →
  `class RepoSnapshotSyncHandler` (flat `app/worker/*` naming), with
  `job_type: str = "repo_snapshot_sync"` (exact built-in `str`,
  `registry.py:45-62`) and `def run(self, context: JobExecutionContext) -> JobExecutionResult`
  (synchronous, thread-safe on the runtime's daemon thread, non-cancellable).

### 5.1 M3 — repository ownership and eligibility (DB-only, execution-time)

M3 validates current database state at execution time, in a short read-only
query/transaction, with **no GitHub API/HTTP calls**:

1. `Repository` exists for `repository_id` and `Repository.is_active = TRUE`.
2. The explicit payload `user_id` has a matching `UserInstallationAccess` row for
   the installation currently associated with that repository:
   `Repository.installation_id -> GitHubInstallation.id` and
   `UserInstallationAccess.installation_id == GitHubInstallation.id` and
   `UserInstallationAccess.user_id == user_id` (and the `User` row exists).
3. The check uses current DB state when the handler runs (not enqueue-time
   state), so ownership/repository changes between enqueue and execution fail
   closed.

Missing repository, inactive repository, missing user, or missing access
association all fail closed with the same safe terminal error:
`TerminalJobError("Repository snapshot synchronization failed.", code="repo_snapshot_access_denied")`
(classification terminal / `JobFailureClass.TERMINAL`; no repository-existence
leak). `user_id` is an identity selector only and never grants authorization by
itself.

`UserInstallationAccess` permits multiple users per installation
(`app/models/user_installation_access.py:10-16`); any matching access row is
sufficient. Never infer a unique owner. A repository is bound to exactly one
installation via `Repository.installation_id` (`app/models/repository.py:32-36`).

### 5.2 M4 — installation lifecycle validation (exclusively M4)

M4 performs installation lifecycle validation after/with the M3 ownership
boundary, before any GitHub HTTP:

- `GitHubInstallation.deleted_at IS NULL`
- `GitHubInstallation.suspended_at IS NULL`

M3 does **not** perform installation lifecycle validation. M4 does **not**
mutate installation lifecycle state. The numeric GitHub installation API ID used
later by P2/M6 is derived only from the validated `GitHubInstallation.installation_id`
(BigInteger, distinct from UUID PK `id`, `app/models/github_installation.py:8-67`),
never from the payload.

---

## 6. `RepositoryRetrievalContext` and session/transaction boundary (P3 — retrieval transaction split)

### 6.1 Verified problem

`SessionLocal` uses `autoflush=False, autocommit=False`
(`app/database/session.py:7-20`). Inside
`RepositoryCodeService.retrieve_repository_code` (`:208-333`), two `SELECT`s
run at `:223` (via `_owned_installation`) and `:228`, starting a
connection-level transaction that stays open because the service never calls
`commit()`, `rollback()`, or `close()`. All GitHub HTTP calls then execute
inside that open transaction: commit (`:243`), tree (`:247`), and up to 500
blob GETs via `_fetch_source` (`:459`), potentially for the full runtime
execution timeout (`WORKER_LEASE_SECONDS - 1 = 299s`,
`app/worker/runtime.py:136-139`). `_source_file()` (`:508-532`) also reads ORM
attributes while building each `RepositorySourceFile`. A handler **cannot**
end this transaction mid-method; a minimal service-boundary split is required.

### 6.2 `RepositoryRetrievalContext` (detached-safe primitives only)

`@dataclass(frozen=True, slots=True)` containing **only detached-safe primitive
metadata — no `User`, `Repository`, `GitHubInstallation`, or any ORM instance**:

```python
@dataclass(frozen=True, slots=True)
class RepositoryRetrievalContext:
    installation_api_id: int  # GitHubInstallation.installation_id (BigInteger)
    repository_id: str  # canonical lowercase UUID (Repository.id)
    github_repo_id: int  # Repository.github_repo_id (> 0)
    repository_name: str  # Repository.name
    repository_full_name: str  # Repository.full_name
    default_branch: (
        str | None
    )  # Repository.default_branch; must validate non-None before ref call
```

Minimum metadata justification:

- `installation_api_id` + `repository_full_name` + `commit_sha` drive every
  GitHub REST path; `default_branch` drives HEAD resolution (P2).
- `repository_id`, `github_repo_id`, `repository_name` populate
  `RepositorySourceFile` (`app/schemas/repository_code.py:47-59`);
  `repository_full_name` populates `RepositoryCodeSnapshot.repository_full_name`
  (`:93`) and `_owner_and_repo` (`repository_code_service.py:345-363`).
- `User.id`, `UserInstallationAccess`, `deleted_at`, `suspended_at`,
  `is_active`, and `GitHubInstallation.id` are consumed **only in Phase 1** with
  live ORM objects and are never detached.
- `file_filter: RepositoryFileFilterConfig`, `api_client: GitHubApiClient`, and
  `commit_sha: str` are method arguments to the DB-free retrieval entry point,
  not fields of the context.

### 6.3 Preserving callers and checks

Keep the public signature and semantics of
`RepositoryCodeService.retrieve_repository_code(user, installation_id, repository_id, commit_sha)`
unchanged so all existing callers and `tests/test_repository_code_service.py`
remain valid; it delegates to shared helpers inside one session. Add a DB-free
method (e.g. `retrieve_repository_code_for_context(context, commit_sha, *, api_client, file_filter)`)
reusing `_owner_and_repo`, `_repository_path`, `_parse_commit`, `_parse_tree`,
`_filter_reason`, `_fetch_source`, and `_source_file` adapted to accept scalar
`(repository_id, github_repo_id, repository_name)` instead of a `Repository`
ORM object.

### 6.4 Exact transaction and session boundaries

1. **Phase 1 — short read transaction** (`session = context.session_factory()`):
   perform **M3** repository ownership/eligibility (DB-only, current state):
   repository exists and `is_active = TRUE`, and payload `user_id` has a matching
   `UserInstallationAccess` row for the repository's current installation (and
   `User` exists). Then perform **M4** installation lifecycle validation:
   `GitHubInstallation.deleted_at IS NULL` and `suspended_at IS NULL`. Copy the
   six scalars into `RepositoryRetrievalContext`; end the read view explicitly
   with `session.rollback()` then `session.close()`.
   **No GitHub HTTP occurs in this phase.**
2. **Phase 2 — no DB session or transaction:** validate `default_branch`,
   resolve HEAD SHA (P2), then call the DB-free retrieval method (commit, tree,
   blob GETs). Zero pooled connections or InnoDB read views are held across
   HTTP.
3. **Phase 3 — short write transaction** (fresh `context.session_factory()`):
   enforce the `RepositorySnapshotPersistenceLimits` size/serialization gates
   (§8.3, including canonical JSON UTF-8 byte measurement), then call
   `save_if_absent(db, snapshot, *, limits=None) -> bool` (§8.5) in one
   `with db.begin():` unit; commit/close. Never writes `jobs`, `lease_token`,
   `locked_at`, or `locked_by`. The P4 store performs an atomic
   dialect-aware insert-if-absent and never locks a `Job` row; on MySQL it uses
   a post-insert current/locking read (`SELECT ... FOR UPDATE`) of
   `repository_snapshots.id` for duplicate detection (§8.5). If any other
   locking read is ever added elsewhere, the lock order remains
   `GitHubInstallation → UserInstallationAccess → Repository → Job`
   (`job_enqueue_service.py:32-43`), never locking `Job`.
4. **Runtime:** claim and lease-fenced terminal persistence remain separate
   short transactions; no session is open during `run()`
   (`app/worker/runtime.py:3-16,266-339,380-474`).

---

## 7. Git branch refname validation (P2 — implemented)

**Verified:** the project has **no Git refname/branch validator**. The only
`refs/heads/` occurrence is a webhook test fixture
(`tests/test_github_webhooks.py:631`). `Repository.default_branch` is nullable
`String(255)` (`app/models/repository.py:59-62`); `parse_github_repository`
only checks `isinstance(str)` and `len <= 255`
(`app/core/repository_metadata.py:95,109-110,124`).

**Implemented specification:** `validate_git_branch_name(value: object) -> str`
in the style of
`app/core/repository_metadata.py:12,83-126`, raising a safe typed error
mapped to TERMINAL `repo_snapshot_ref_unavailable`. Requirements for a short
branch name under `refs/heads/`:

1. Exact `str`, non-empty, UTF-8 byte length ≤255 (`Repository.default_branch`
   column bound).
2. Reject NUL and all ASCII control characters (`ord(c) < 0x20` or `0x7f`),
   and all whitespace (space, tab, CR, LF, Unicode separators).
3. Reject leading/trailing `/`, `//` anywhere, leading/trailing `.`, `..`
   anywhere, and `.lock` suffix on any `/`-separated component.
4. Reject any `/`-separated component starting with `.`.
5. Reject `~`, `^`, `:`, `?`, `*`, `[`, `\`, and `@{` anywhere; reject bare
   `@`; reject an already-prefixed `refs/heads/` value (the handler constructs
   `heads/{branch}`).
6. Return the branch name unchanged (no normalization/coercion).

**Encoding order:** validate **first**, then percent-encode **after**
validation with `quote(validated_branch, safe='/')` (preserving intentional
`/` while encoding `%`, `#`, `?`, spaces, non-ASCII), and build
`f"/repos/{quote(owner, safe='')}/{quote(repo_name, safe='')}/git/ref/heads/{encoded_branch}"`.
Pass the path to `GitHubApiClient.get_json(installation_api_id, path, allow_missing=True)`;
`_resolve_url` (`github_api_client.py:165-188`) performs final origin/CRLF
checks without following redirects.

**Response and error mapping:** require `object.type == "commit"` and
`validate_commit_sha(object.sha)` → lowercase canonical SHA, then hand off to
Phase 2 retrieval (which re-verifies `returned_sha == requested_sha`,
`repository_code_service.py:366-385`). 404/410 → TERMINAL
`repo_snapshot_ref_unavailable`; 409/422/429/5xx/transport/invalid JSON or
malformed ref object → RETRYABLE `repo_snapshot_provider_unavailable`.

---

## 8. Snapshot serialization, persistence, and size contract (P4 — approved and implemented)

### 8.1 Verified existing limits (do not change)

| Setting | Value | Location |
|---|---|---|
| `AnalysisLimits.max_source_bytes` | `1_000_000` | `app/core/analysis_config.py:30` |
| `AnalysisLimits.max_source_chars` | `1_000_000` | `:31` |
| `AnalysisLimits.max_source_lines` | `50_000` | `:32` |
| `AnalysisLimits.max_files` | `250` | `:33`; `Settings.ANALYSIS_MAX_FILES=250` (`app/core/config.py:55`) |
| `AnalysisLimits.max_persisted_findings` | `500` | `:35` |
| `AnalysisLimits.max_file_path_chars` | `2_048` | `:39` |
| `CodeUnderstandingConfig.max_source_chars` / `max_source_lines` | `1_000_000` / `50_000` | `app/services/code_understanding_service.py:43-44` |
| `RepositoryFileFilterConfig.max_file_bytes` | `524_288` | `app/services/repository_code_service.py:104` |
| `RepositoryFileFilterConfig.max_total_source_bytes` | `67_108_864` | `:105` |
| `RepositoryFileFilterConfig.max_files` | `500` | `:106` |
| `RepositoryFileFilterConfig.max_tree_entries` / `max_path_length` | `100_000` / `4096` | `:107-108`; enforced at `:253-254` |

### 8.2 JSON serialization/deserialization contract

A SQLAlchemy `sa.JSON()` column stores **Python objects**, not pre-encoded JSON
strings (`app/models/job.py:114-117`; `migrations/versions/fb53ea268b0f...:27`;
`job_enqueue_service.py:220-230,415-436`):

- **Write:** `snapshot.model_dump(mode="json")` → plain `dict` assigned to the
  JSON column. **Never** `snapshot.model_dump_json()` (a `str` would
  double-encode and fail strict revalidation).
- **Canonical byte measure:** `json.dumps(data, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")`
  (`job_enqueue_service.py:354-369`). This canonical UTF-8 byte length — not
  `model_dump_json()` length — is the serialized-size gate (§8.3).
- **Read:** `get(repository_id, commit_sha)` returns
  `RepositoryCodeSnapshot | None` and strictly validates any stored payload with
  `RepositoryCodeSnapshot.model_validate(row.snapshot_json)`;
  `RepositoryCodeSnapshot` and nested models use `ConfigDict(extra="forbid", strict=True)`
  (`app/schemas/repository_code.py:42-109`). Corrupt stored JSON fails safely
  (§8.5, §9) and is never silently repaired.

### 8.3 Approved Day 5 persistence limits (`RepositorySnapshotPersistenceLimits`)

A dedicated `RepositorySnapshotPersistenceLimits` configuration holds these
narrowed per-handler values; `AnalysisLimits` and `RepositoryFileFilterConfig`
defaults are not changed.

| Limit | Approved value | Justification |
|---|---|---|
| `max_files` | **250** | `AnalysisLimits.max_files`; default 500 is too high. |
| `max_file_bytes` | **524,288** (512 KiB) | `min(RepositoryFileFilterConfig.max_file_bytes, AnalysisLimits.max_source_bytes)`; implies `len(source_content) <= 1_000_000` chars. |
| per-file `count_source_lines` | **≤ 50,000** | `count_source_lines = LF + CR - CRLF + 1` (`core/python_source_parser.py:304-312`); 512 KiB of newlines could exceed 50,000 lines. |
| `max_total_source_bytes` | **8,388,608** (8 MiB) | Below 64 MiB filter cap and typical MySQL default `max_allowed_packet` (64 MiB), leaving headroom for escaping/metadata. |
| `max_serialized_snapshot_bytes` | **16,777,216** (16 MiB) | Canonical JSON UTF-8 bytes of the full `model_dump(mode="json")` dict including `skipped_files` and metadata; ~4x headroom under default MySQL packet; SQLite stores JSON as TEXT. |
| `max_skipped_files` | **1,000** individual entries; **reject on overflow** | `skipped_files` otherwise grows with up to 100,000 tree entries × ≤4096-char paths (`repository_code_service.py:258-320`). No aggregate sentinel (see below). |

**UTF-8 / JSON overhead accounting:** `_fetch_source` enforces
`size == len(decoded) == payload["size"]`, UTF-8 decoding, and C0/C1 control
character rejection (`repository_code_service.py:445-506`);
`analysis_input_service._validate_file_integrity` checks
`len(source_content.encode("utf-8")) == file_size`, `<= max_source_bytes`,
`<= max_source_chars`, and `count_source_lines <= max_source_lines`
(`:443-474`), with `len(snapshot.files) <= max_files` at `:549-589`.
JSON serialization adds per-field keys, structural punctuation, and escaping
of `"`, `\`, and control characters; `ensure_ascii=False` preserves non-ASCII
as multi-byte UTF-8; MySQL binary JSON adds per-object/key overhead. Both
`max_total_source_bytes` and `max_serialized_snapshot_bytes` are therefore
checked before the Phase 3 write; serialized size is measured on the canonical
dict, not `model_dump_json()`.

**Exact `skipped_files` overflow behavior (handler persistence phase only;
existing `retrieve_repository_code` callers unchanged):** if there are more
than **1,000** `SkippedRepositoryFile` entries (i.e. a 1,001st skip), reject the
snapshot with TERMINAL `repo_snapshot_too_large` (retry cannot shrink source).
There is **no aggregate sentinel** entry, no truncation of `skipped_files`, and
**no change to `selected_file_count`** (it remains
`len(selected)` at `repository_code_service.py:449`), so Day 6 accounting
(`analysis_input_service.py:58-98`, especially
`selected_file_count == len(files) + len(skipped_files)` at `:66`) and
`compute_input_digest` (`:210-240`) remain unchanged. If the canonical
serialized snapshot exceeds 16 MiB, also reject with TERMINAL
`repo_snapshot_too_large`. No global change to `RepositoryFileFilterConfig`
defaults. No persistence code exists in M1.

**Sensitive data:** no source content, `snapshot_json`, ref names, GitHub URLs,
tokens, payload values (`user_id`, `repository_id`), or provider exception text
in logs, `JobExecutionResult`, or any Day 5 API response; only fixed safe error
codes and `type(exc).__name__` (`app/worker/errors.py:88-105`,
`app/worker/logging.py:7-12,31-45`, `app/services/github_webhook_service.py:100-109`).

### 8.4 `RepositorySnapshot` model and linear migration

The durable `repository_snapshots` table uses a **surrogate UUID primary key**,
not a composite primary key:

- `id: Mapped[str]` — `String(36)`, primary key, canonical lowercase `str(uuid4())`.
- `repository_id: Mapped[str]` — `String(36)`, `nullable=False`, on MySQL with
  **the same collation as `repositories.id`**, not `utf8mb4_bin`
  (`ForeignKey("repositories.id", ondelete="RESTRICT")`). MySQL requires
  compatible (identical) collations on referencing and referenced string
  columns for a foreign key; declaring `utf8mb4_bin` against the existing
  `repositories.id` collation (`utf8mb4_0900_ai_ci` on MySQL 8.0,
  `utf8mb4_unicode_ci` on older servers) fails with MySQL error 3780. This is
  an **intentional exception** to the earlier requirement for `utf8mb4_bin` on
  both identity columns: `commit_sha` keeps `utf8mb4_bin`, while
  `repository_id` matches the parent. **Canonical lowercase UUID validation
  remains mandatory** (`validate_repository_id` in
  `app/schemas/repository_code.py:22-32`), and **existing `repositories` and
  dependent tables must not be altered** to force a binary collation. The
  database-level consequence is that repository ID comparison in
  `repository_snapshots` (including the `UNIQUE(repository_id, commit_sha)`
  index) **follows the parent column's collation**; exactness for valid
  identity values is guaranteed by canonical lowercase UUID validation and by
  the binary `commit_sha` column. **Live vs. offline MySQL:** on live MySQL, the
  migration introspects `repositories.id` and emits its collation explicitly
  for `repository_id`; in offline SQL generation and in the ORM model,
  `repository_id` declares no collation and inherits the database default,
  matching the existing `Repository` model (`app/models/repository.py:27-30`).
  The repository foreign key **must not cascade-delete** historical snapshots:
  neither the model nor the migration may use `ON DELETE CASCADE`, so removing
  a `Repository` row can never erase immutable commit-pinned snapshot
  artifacts. The linear migration (below) must emit the matching non-cascading
  foreign key.
- `commit_sha: Mapped[str]` — `String(64)` with MySQL `utf8mb4_bin` binary
  collation, `nullable=False`.
- `snapshot_json: Mapped[dict]` — `sa.JSON()`, `nullable=False`; stores the
  native JSON dictionary from `model_dump(mode="json")` (§8.2), never an encoded
  JSON string.
- `created_at: Mapped[DateTime]` — `DateTime`, `server_default=func.now()`,
  `nullable=False`; persisted as naive UTC under the shared MySQL UTC-session
  contract (`app/database/connection.py:15-51`, `app/models/job.py:207-209`).
- `UniqueConstraint("repository_id", "commit_sha", name="uq_repository_snapshots_identity")`
  is the snapshot identity contract (§4.3, §8.5). On MySQL, `commit_sha`
  retains `utf8mb4_bin` so SHA comparisons are case-sensitive, while
  `repository_id` follows `repositories.id`'s collation per the intentional FK
  exception above; canonical lowercase UUID validation keeps repository
  identity exact for every valid ID.

The P4 snapshot migration `9c432d0069fc_add_immutable_repository_snapshots.py`
(`down_revision = "f6a7b8c9d0e1"`) creates the initial `repository_snapshots`
table. Follow-up migration `a7b8c9d0e1f2_add_repository_snapshots.py`
(`down_revision = "9c432d0069fc"`) hardens that schema to the current P4 shape.
Together these migrations implement the snapshot schema with `utf8mb4_bin` on
`commit_sha`, `repository_id` inheriting the database default in offline SQL
and using the parent's introspected collation on live MySQL, and **portable
length checks** (e.g.
`LENGTH(repository_id) = 36`, `LENGTH(commit_sha) IN (40, 64)` in
`CheckConstraint`s that work on both MySQL and SQLite; SQLite has no
`CHAR_LENGTH`). `f6a7b8c9d0e1` is the parent revision of the initial snapshot
migration, not the current file-based Alembic head. The current file-based
Alembic head is `c9d0e1f2a3b4` (`Backend/migrations/versions/` inspection,
file-based migration history only); the deployed database revision has not been
verified.

The model must be imported in `Backend/app/models/__init__.py` so
`Backend/migrations/env.py:3,16` sees it in `Base.metadata`.
`Backend/tests/test_job_lifecycle_migrations.py:35-40,64-79` must update `HEAD`
and the linear-chain assertions; offline DDL checks and opt-in
`CODEVANTA_TEST_MYSQL_URL` scratch-DB tests cover binary `commit_sha`
uniqueness, parent-compatible `repository_id` collation, portable length
checks, strict JSON round-trip, size limits, and UTC timestamps (§10). No
`jobs` columns are added or altered by these migrations, and no existing
`repositories` or dependent table is altered.

### 8.5 Store contract and transaction/error semantics

The narrow P4 store exposes exactly two operations:

- `save_if_absent(db: Session, snapshot: RepositoryCodeSnapshot, *, limits: RepositorySnapshotPersistenceLimits | None = None) -> bool`:
  the caller owns the short transaction (Phase 3 `with db.begin():` unit); returns
  `True` if a new row was inserted, `False` if `(repository_id, commit_sha)` was
  already present. Implementations use an **atomic dialect-aware insert-if-absent**
  (MySQL `INSERT ... ON DUPLICATE KEY UPDATE` no-op on the unique identity key;
  SQLite/other `INSERT ... ON CONFLICT DO NOTHING`), with **no check-then-insert**,
  **no overwrite** of an existing `snapshot_json` or `created_at`, and **no
  `Job` row locking**. Because SQLAlchemy enables `CLIENT.FOUND_ROWS` on
  PyMySQL (so a no-op duplicate also reports `rowcount == 1`), MySQL
  duplicate detection uses a **current/locking read** (`SELECT ... FOR UPDATE`)
  of the winning surrogate `id` after the atomic insert; an ordinary consistent
  `SELECT` is unsafe under InnoDB `REPEATABLE READ` when the transaction read
  before a competing insert. A duplicate is a clean no-op, not an error or
  retry.
- `get(db: Session, repository_id: str, commit_sha: str) -> RepositoryCodeSnapshot | None`:
  returns `None` when absent; otherwise strictly validates the stored payload
  with `RepositoryCodeSnapshot.model_validate(row.snapshot_json)` (§8.2).

Phase 3 calls `save_if_absent` in one short `with db.begin():` unit only after
all `RepositorySnapshotPersistenceLimits` gates have passed; any failure rolls
back that unit alone and the session is closed. Error classification (§9):

- MySQL packet-too-large **error 1153** (`ER_NET_PACKET_TOO_LARGE`) maps to
  TERMINAL `repo_snapshot_too_large`; it is never retried.
- Recoverable database availability failures (`OperationalError`,
  `InterfaceError`, `SQLAlchemyTimeoutError`, `app/worker/runtime.py:63-67`,
  excluding error 1153) map to RETRYABLE `repo_snapshot_store_unavailable`.
- **Non-duplicate integrity/constraint failures** (FK, CHECK, or unexpected
  unique violations, e.g. `IntegrityError`) and **corrupt stored JSON** (JSON
  decode failure or strict Pydantic `ValidationError` in `get`) are never
  silently repaired, overwritten, or deleted, and must **not** be translated to
  a new error code or into `RetryableJobError`. Neither exception class is in
  `_RECOVERABLE_DB_ERRORS` (`app/worker/runtime.py:63-67`), so they propagate
  out of the Phase 3 store call into `WorkerRuntime._process_job`'s
  `except Exception` branch (`app/worker/runtime.py:329-337`), which persists
  the **existing safe TERMINAL outcome**: `error_code = "handler_error"`,
  `error_message = "Job execution failed."`
  (`_UNHANDLED_ERROR_CODE` / `_UNHANDLED_ERROR_MESSAGE`, `runtime.py:58-59`;
  `fail_executable_job` writes `jobs.last_error` and `jobs.error_code` at
  `app/worker/failure_service.py:89-90`). `_persist_failure` runs in a separate
  short session (`runtime.py:419-458`), after the Phase 3 `with db.begin():`
  unit has rolled back. No raw database error text, exception message, or
  stored `snapshot_json`/source content is written to `jobs.last_error`,
  `JobExecutionResult`, or worker events: worker logging enforces the
  `ALLOWED_EVENT_FIELDS` allowlist and discards exception details in
  `WorkerJsonFormatter._fallback_json`
  (`app/worker/logging.py:31-42,190-221,310-327`), and P4 code must never log
  `str(exc)`, SQL errors, or snapshot payloads.

### 8.6 P4 scope boundary (historical)

P4 delivered only the model, linear snapshot-schema migrations
(`9c432d0069fc`, hardened by `a7b8c9d0e1f2`), narrow `save_if_absent`/`get`
store, `RepositorySnapshotPersistenceLimits`, serialization/size helpers, and
P4 migration/store/MySQL test evidence. As a P4 delivery boundary, P4
**excluded** M5 handler orchestration and `HandlerRegistry`/bootstrap
integration, plus any GitHub HTTP calls, M3/M4/P2/P3 implementation edits,
producer `request_id` generation, `jobs` row writes, installation-wide
`RepositoryService.sync_repositories()`, and changes to `AnalysisLimits` or
`RepositoryFileFilterConfig` defaults.

M5 handler orchestration and default registry/bootstrap integration were
implemented separately afterward (`app/worker/repo_snapshot_sync_handler.py`,
`app/worker/bootstrap.py`); their historical exclusion from P4 does not mean
they remain unimplemented. The other P4 exclusions above remain outside the P4
persistence delivery.

---

## 9. Failure taxonomy and runtime-owned outcomes (mixed approval status)

Handlers should return typed `JobExecutionResult` values (`contracts.py:283-312`)
using fixed safe codes/messages that satisfy `validate_error_code` /
`validate_error_message` (`worker/errors.py:88-105`):

**Approval status within this section:** only the **P4-specific error mappings**
are approved architecture — the skipped-file and MySQL error-1153 clauses of
`repo_snapshot_too_large`, the error-1153 exclusion in
`repo_snapshot_store_unavailable`, and the safe terminal `handler_error` outcome
for non-duplicate integrity/constraint failures and corrupt stored JSON (§8.5).
The pre-existing **M3/M4/provider taxonomy rows** and the runtime-owned outcome
list retain their previously documented **proposed** status. This section does
not carry a single uniform approval status.

| Class | Safe error code | Cause |
|---|---|---|
| TERMINAL | `repo_snapshot_access_denied` | **M3 only:** missing repository, inactive repository (`is_active` is not `TRUE`), missing user, or missing `UserInstallationAccess` for the repository's current installation. Same safe message/code for all these cases (no existence leak). |
| TERMINAL | `repo_snapshot_access_denied` | **M4 only:** installation lifecycle denied (`GitHubInstallation.deleted_at IS NOT NULL` or `suspended_at IS NOT NULL`). Same safe message/code as M3 ownership denial (no lifecycle-state leak). |
| TERMINAL | `repo_snapshot_ref_unavailable` | `default_branch is None`, invalid refname, 404/410 on ref endpoint, or 404/410 on resolved commit/tree retrieval. |
| TERMINAL | `repo_snapshot_too_large` | Snapshot exceeds per-file, total, line, skipped-file, or canonical serialized limits (`RepositorySnapshotPersistenceLimits`, §8.3), or MySQL packet-too-large **error 1153** (`ER_NET_PACKET_TOO_LARGE`, §8.5). |
| RETRYABLE | `repo_snapshot_provider_unavailable` | `GitHubAppProviderError`, 409/422/429/5xx, transport/timeout, malformed provider JSON. |
| RETRYABLE | `repo_snapshot_store_unavailable` | Recoverable DB availability errors (excluding error 1153): `OperationalError`, `InterfaceError`, `SQLAlchemyTimeoutError` (`runtime.py:63-67`). |

Runtime-owned codes: `execution_timeout` (`timeout.py:40-41`), `handler_error`
(`runtime.py:58-59`), `job.lease_lost`, `handler_unavailable`,
`persistence_unavailable`. `GitHubAppConfigurationError` is not a provider
outage; it propagates to the runtime's `except Exception` branch as TERMINAL
`handler_error`. Non-duplicate integrity/constraint failures and
corrupt stored JSON likewise propagate to the runtime's `except Exception` branch and
fail as runtime-owned TERMINAL `handler_error` without silent repair,
overwrite, or deletion (§8.5). `RETRYABLE` follows `failure_service.py`
retry/exhaustion policy; `TERMINAL` exhausts unconditionally. Handlers never
write `jobs` fields.

---

## 10. M1 test boundary and M2–M11 dependency map

M1's test file (`Backend/tests/test_repo_snapshot_sync_handler_contract.py`)
tests **only currently existing interfaces** and passes against the current
codebase with zero imports of future features. M2 updated its baseline payload
assertions to the post-M2 contract.

Test ownership after M1/M2:

| Microtask | Test ownership |
|---|---|
| M2 Validate payload (implemented) | `user_id` canonical UUID validation, `repo-snapshot:<repository_id>:<request_id>` retry/new-request behavior, `JobIdempotencyConflictError` on changed `user_id` under the same request key, secret-material checks, `AnalysisRunPayload` inheritance, compatibility negatives. |
| M3 Validate repository ownership/eligibility | DB-only, execution-time check: repo exists, `Repository.is_active = TRUE`, and payload `user_id` has `UserInstallationAccess` for the repo's current installation; missing/inactive repo, missing user, missing access, cross-installation repo, and enqueue-to-exec ownership change fail closed as terminal `repo_snapshot_access_denied` with no GitHub HTTP and no existence leak. Multiple users per installation allowed; never infer owner. |
| M4 Validate installation lifecycle | DB-only, execution-time check: `GitHubInstallation.deleted_at IS NULL` and `suspended_at IS NULL`; deleted/suspended installation fails closed as terminal `repo_snapshot_access_denied` with no lifecycle mutation and no GitHub HTTP. |
| M5 Implement handler (+ M6 integration) — implemented | Implemented `RepoSnapshotSyncHandler` orchestration (`app/worker/repo_snapshot_sync_handler.py`) consuming P2 ref/commit resolution, P3 `RepositoryRetrievalContext`/DB-free retrieval split, and P4 `RepositorySnapshotPersistenceLimits` + `save_if_absent`/`get` persistence gates. Default worker registry/bootstrap registers the handler (`app/worker/bootstrap.py`). Covers duplicate execution/no-overwrite read path, logging redaction, and typed success/failure results. M5 consumes the P3 DB-free retrieval path directly; M6 is not a prerequisite under approved Option A. |
| M9 Add success tests | Planned/owned success scenarios (successful end-to-end sync, persisted strict `RepositoryCodeSnapshot`, idempotent repeat/no duplicate artifact, new-commit snapshot). Test modules/cases exist (e.g. `Backend/tests/test_repo_snapshot_sync_handler.py`: `test_successful_snapshot_retrieval_and_persistence`, `test_duplicate_snapshot_is_successful_no_op`, `test_moved_head_persists_new_immutable_snapshot`, `test_runtime_end_to_end_success_with_test_only_enqueue`); test execution/passing is not claimed by this document revision. |
| M10 Add failure tests | Planned/owned failure scenarios (terminal vs retryable taxonomy, `handler_error`, `execution_timeout`/lease-lost runtime outcomes, inaccessible/deleted repositories, exhaustion). Test modules/cases exist (e.g. `Backend/tests/test_repo_snapshot_sync_handler.py`: authorization/ref/provider/limit/store/integrity/corrupt-snapshot/runtime-failure cases); related ownership/lifecycle/resolver/retrieval-split/persistence/store tests also exist. Test execution/passing and complete planned-scenario coverage are not claimed by this document revision. |
| M11 Add MySQL integration tests | Opt-in MySQL integration test cases are present in `Backend/tests/test_repository_snapshot_store_mysql.py` (scratch DB upgraded to Alembic `head`; binary `commit_sha`/parent-compatible `repository_id` collation behavior, FK/length checks, strict JSON round-trip/no-overwrite, skipped-file limit/corrupt-JSON handling, stale-snapshot/concurrent-save behavior). The snapshot migration chain is `9c432d0069fc` (down_revision `f6a7b8c9d0e1`) hardened by `a7b8c9d0e1f2`; current file-based Alembic head is `c9d0e1f2a3b4` (deployed DB revision not verified). Test execution/passing is not claimed by this document revision. |

Original Day 5 task sequence and prerequisite conflicts:

| # | Original task | Option A scope | Depends on |
|---|---|---|---|
| 2 | Validate payload (implemented) | Added `user_id` to `RepoSnapshotSyncPayload`, per-request enqueue key contract, schema/enqueue/docs/negative tests | M1 |
| 3 | Validate repository ownership/eligibility | Repo exists + `is_active = TRUE` + matching `UserInstallationAccess` for repo's current installation; DB-only current-state check; terminal `repo_snapshot_access_denied` (no existence leak); no GitHub HTTP; no lifecycle validation | M2 |
| 4 | Validate installation lifecycle | `deleted_at IS NULL` and `suspended_at IS NULL` for the associated installation; DB-only current-state check; terminal `repo_snapshot_access_denied`; no lifecycle mutation; no GitHub HTTP | M3 |
| 5 | Implement handler | `RepoSnapshotSyncHandler` typed results, size gates, logging (after M3/M4 boundaries) | M2–M4, P2–P4 |
| 6 | Integrate existing repository sync service | Integrate `RepositoryCodeService` DB-free single-repository path; **not** `RepositoryService.sync_repositories` (consumed directly by M5; not a prerequisite) | M3, M4, P2, P3 |
| 7 | Handle inaccessible repositories | Terminal classification, no source leakage (ownership/eligibility denial paths) | M3, M6 |
| 8 | Handle deleted repositories | Terminal classification, no lifecycle mutation (installation lifecycle denial paths) | M4, M6 |
| 9 | Add success tests | Persisted strict snapshot, idempotent repeat, moved HEAD | M5, M6, P4 |
| 10 | Add failure tests | Terminal/retryable, ownership/eligibility, lifecycle, oversize, provider/DB/timeout errors | M5–M8 |
| 11 | Add MySQL integration tests | Opt-in real-MySQL collation/JSON/UTC/limit tests | P4, M9, M10 |

**Genuine prerequisite conflict recorded (not silently roadmapped):** P2
(ref resolution + Git refname validator), P3 (retrieval transaction split),
and P4 (snapshot schema/migration/store) have no corresponding original task.
They are independent of each other and must all precede M5/M6/M9, explicitly
reordering or augmenting the original sequence **only with human
authorization**. Under approved Option A, M5 directly consumes the P3 DB-free
retrieval path, so M6 is not a prerequisite.
