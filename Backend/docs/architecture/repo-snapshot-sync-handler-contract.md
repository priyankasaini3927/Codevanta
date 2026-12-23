# Repo Snapshot Sync Handler Contract

## 1. Purpose, scope and status

This document defines the **Option A — single-repository, commit-pinned snapshot
synchronization** contract for the `repo_snapshot_sync` executable job type.
It is a **Microtask 1 (M1) documentation and current-contract conformance
artifact only**. It defines interfaces, boundaries, and tests; it does **not**
implement any future behavior.

Explicitly out of scope:

- `RepositoryService.sync_repositories()` installation-wide catalog
  synchronization. M6 ("integrate existing repository sync service") is
  interpreted under approved Option A as integrating the existing
  **single-repository** code retrieval service
  `RepositoryCodeService.retrieve_repository_code`
  (`Backend/app/services/repository_code_service.py:208-333`).
- Any Day 6–12 work (`analysis_run` handler, findings/analysis APIs, retry
  redesign, recovery redesign, or observability work). `analysis_run` is
  referenced only where its payload schema inherits `RepoSnapshotSyncPayload`.

**Authorization status:** M1 is approved for these two files only. The
following prerequisites are **pending human authorization** and are not
implemented or assumed to exist:

- **P2** — default-branch HEAD → canonical commit SHA resolver, including a new
  Git refname validator and mock-HTTP coverage.
- **P3** — minimal `RepositoryCodeService` read-transaction split
  (`RepositoryRetrievalContext`) so no DB transaction spans GitHub HTTP.
- **P4** — durable `repository_snapshots` model, Alembic migration, and narrow
  `save_if_absent`/`get` store.

No model, migration, handler, payload schema change, ref validator, retrieval
refactor, or handler registration is created by M1.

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
     durable snapshot table with `save_if_absent` no-op. Repeated requests for
     the same HEAD write no duplicate artifact; a moved HEAD writes a new
     immutable row.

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
    installation_api_id: int      # GitHubInstallation.installation_id (BigInteger)
    repository_id: str            # canonical lowercase UUID (Repository.id)
    github_repo_id: int           # Repository.github_repo_id (> 0)
    repository_name: str          # Repository.name
    repository_full_name: str     # Repository.full_name
    default_branch: str | None    # Repository.default_branch; must validate non-None before ref call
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
   enforce size/serialization gates, then
   `snapshot_store.save_if_absent(snapshot)` in one `with db.begin():` unit;
   commit/close. Never writes `jobs`, `lease_token`, or `locked_at`/`locked_by`.
   Lock order if any locking read is used:
   `GitHubInstallation → UserInstallationAccess → Repository → Job`
   (`job_enqueue_service.py:32-43`), never locking `Job`.
4. **Runtime:** claim and lease-fenced terminal persistence remain separate
   short transactions; no session is open during `run()`
   (`app/worker/runtime.py:3-16,266-339,380-474`).

---

## 7. Git branch refname validation (P2 — pending authorization)

**Verified:** the project has **no Git refname/branch validator**. The only
`refs/heads/` occurrence is a webhook test fixture
(`tests/test_github_webhooks.py:631`). `Repository.default_branch` is nullable
`String(255)` (`app/models/repository.py:59-62`); `parse_github_repository`
only checks `isinstance(str)` and `len <= 255`
(`app/core/repository_metadata.py:95,109-110,124`).

**Specification (not implemented):** add a pure function
`validate_git_branch_name(value: object) -> str` in the style of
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

## 8. Snapshot serialization and size contract (P4 — pending authorization)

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
  (`job_enqueue_service.py:354-369`).
- **Read:** `RepositoryCodeSnapshot.model_validate(row.snapshot_json)`;
  `RepositoryCodeSnapshot` and nested models use `ConfigDict(extra="forbid", strict=True)`
  (`app/schemas/repository_code.py:42-109`).

### 8.3 Proposed Day 5 persistence limits (narrowed per-handler config only)

| Limit | Proposed value | Justification |
|---|---|---|
| `max_files` | **250** | `AnalysisLimits.max_files`; default 500 is too high. |
| `max_file_bytes` | **524,288** (512 KiB) | `min(RepositoryFileFilterConfig.max_file_bytes, AnalysisLimits.max_source_bytes)`; implies `len(source_content) <= 1_000_000` chars. |
| per-file `count_source_lines` | **≤ 50,000** | `count_source_lines = LF + CR - CRLF + 1` (`core/python_source_parser.py:304-312`); 512 KiB of newlines could exceed 50,000 lines. |
| `max_total_source_bytes` | **8,388,608** (8 MiB) | Below 64 MiB filter cap and typical MySQL default `max_allowed_packet` (64 MiB), leaving headroom for escaping/metadata. |
| `max_serialized_snapshot_bytes` | **16,777,216** (16 MiB) | Canonical JSON UTF-8 bytes of the full `model_dump(mode="json")` dict including `skipped_files` and metadata; ~4x headroom under default MySQL packet; SQLite stores JSON as TEXT. |
| `max_skipped_files` | **1,000** individual entries + **1 aggregate sentinel** | `skipped_files` otherwise grows with up to 100,000 tree entries × ≤4096-char paths (`repository_code_service.py:258-320`). |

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
existing `retrieve_repository_code` callers unchanged):** when the 1,001st
skip would be appended, stop appending individual
`SkippedRepositoryFile` entries and append exactly one deterministic sentinel
`SkippedRepositoryFile(file_path="<skipped_files_aggregated>", reason="skipped_file_limit_exceeded")`
(valid non-empty `file_path` per `app/schemas/repository_code.py:78`; no
repository path, ref, token, or source leakage). If the resulting canonical
serialized snapshot exceeds 16 MiB, reject with TERMINAL
`repo_snapshot_too_large` (retry cannot shrink source). No global change to
`RepositoryFileFilterConfig` defaults. No persistence code exists in M1.

**Sensitive data:** no source content, `snapshot_json`, ref names, GitHub URLs,
tokens, payload values (`user_id`, `repository_id`), or provider exception text
in logs, `JobExecutionResult`, or any Day 5 API response; only fixed safe error
codes and `type(exc).__name__` (`app/worker/errors.py:88-105`,
`app/worker/logging.py:7-12,31-45`, `app/services/github_webhook_service.py:100-109`).

---

## 9. Failure taxonomy and runtime-owned outcomes (proposed)

Handlers should return typed `JobExecutionResult` values (`contracts.py:283-312`)
using fixed safe codes/messages that satisfy `validate_error_code` /
`validate_error_message` (`worker/errors.py:88-105`):

| Class | Safe error code | Cause |
|---|---|---|
| TERMINAL | `repo_snapshot_access_denied` | **M3 only:** missing repository, inactive repository (`is_active` is not `TRUE`), missing user, or missing `UserInstallationAccess` for the repository's current installation. Same safe message/code for all these cases (no existence leak). |
| TERMINAL | `repo_snapshot_access_denied` | **M4 only:** installation lifecycle denied (`GitHubInstallation.deleted_at IS NOT NULL` or `suspended_at IS NOT NULL`). Same safe message/code as M3 ownership denial (no lifecycle-state leak). |
| TERMINAL | `repo_snapshot_owner_unavailable` | Ambiguous/invalid persisted ownership rows. |
| TERMINAL | `repo_snapshot_ref_unavailable` | `default_branch is None`, invalid refname, 404/410 on ref endpoint. |
| TERMINAL | `repo_snapshot_too_large` | Snapshot exceeds per-file, total, line, or serialized limits. |
| RETRYABLE | `repo_snapshot_provider_unavailable` | `GitHubAppProviderError`, 409/422/429/5xx, transport/timeout, malformed provider JSON. |
| RETRYABLE | `repo_snapshot_store_unavailable` | Recoverable DB errors: `OperationalError`, `InterfaceError`, `SQLAlchemyTimeoutError` (`runtime.py:63-67`). |

Runtime-owned codes: `execution_timeout` (`timeout.py:40-41`), `handler_error`
(`runtime.py:58-59`), `job.lease_lost`, `handler_unavailable`,
`persistence_unavailable`. `RETRYABLE` follows `failure_service.py` retry/exhaustion
policy; `TERMINAL` exhausts unconditionally. Handlers never write `jobs` fields.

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
| M5 Implement handler (+ M6 integration) | Ref/commit resolution (P2), `RepositoryRetrievalContext` split and no DB tx during HTTP (P3), size/serialization gates (P4), `save_if_absent`, duplicate execution, logging redaction, typed success/failure results. |
| M9 Add success tests | Successful end-to-end sync, persisted strict `RepositoryCodeSnapshot`, idempotent repeat (no duplicate artifact), new-commit snapshot. |
| M10 Add failure tests | Full failure taxonomy (terminal vs retryable, `handler_error`, `execution_timeout`, `job.lease_lost`), inaccessible/deleted repositories, exhaustion. |
| M11 Add MySQL integration tests | Opt-in `CODEVANTA_TEST_MYSQL_URL`: binary collation uniqueness for enqueue and snapshot keys, JSON round-trip, size limits, UTC timestamps. |

Original Day 5 task sequence and prerequisite conflicts:

| # | Original task | Option A scope | Depends on |
|---|---|---|---|
| 2 | Validate payload (implemented) | Added `user_id` to `RepoSnapshotSyncPayload`, per-request enqueue key contract, schema/enqueue/docs/negative tests | M1 |
| 3 | Validate repository ownership/eligibility | Repo exists + `is_active = TRUE` + matching `UserInstallationAccess` for repo's current installation; DB-only current-state check; terminal `repo_snapshot_access_denied` (no existence leak); no GitHub HTTP; no lifecycle validation | M2 |
| 4 | Validate installation lifecycle | `deleted_at IS NULL` and `suspended_at IS NULL` for the associated installation; DB-only current-state check; terminal `repo_snapshot_access_denied`; no lifecycle mutation; no GitHub HTTP | M3 |
| 5 | Implement handler | `RepoSnapshotSyncHandler` typed results, size gates, logging (after M3/M4 boundaries) | M2–M4, P2–P4 |
| 6 | Integrate existing repository sync service | Integrate `RepositoryCodeService` DB-free single-repository path; **not** `RepositoryService.sync_repositories` | M3, M4, P2, P3 |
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
authorization**. M5 and M6 are also coupled: under Option A, M5 cannot produce
a snapshot without the retrieval path delivered in M6.
