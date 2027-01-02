# Codevanta Worker Implementation Gap Analysis

> **Historical / Superseded Notice**
>
> This document records a **pre-implementation historical audit** and is **not an authoritative description of the current implementation**. Subsequent implementation work introduced the worker runtime, discovery and CAS claiming, handler registry and dispatch, lease-token fencing, executable handlers (`repo_snapshot_sync` and `analysis_run`), the analysis status API, and associated tests.
>
> For current architecture details, see [analysis-run-handler-contract.md](analysis-run-handler-contract.md) and [ADR-008-analysis-run-lifecycle.md](ADR-008-analysis-run-lifecycle.md).
>
> Remaining operational gaps:
>
> - The recovery/reaper service and heartbeat renewal are not wired into the runtime loop.
> - Retry backoff is not implemented.
> - Handler timeout is best-effort and cannot forcibly terminate a Python thread.
> - A generic jobs API and a dedicated paginated findings API are absent.
> - A metrics backend and multi-worker coordination remain outside the current MVP scope.
>
> The original historical findings and recommendations below are intentionally preserved unchanged for audit provenance.

## 1. Executive Summary

**VERIFIED FACTS**

- A durable `jobs` table, executable/marker lifecycle contract, executable payload schemas, and a centralized `enqueue_executable_job()` service exist (`app/models/job.py`, `app/core/job_lifecycle.py`, `app/schemas/job.py`, `app/services/job_enqueue_service.py`).
- Executable job types are currently registered as `repo_snapshot_sync` and `analysis_run` (`app/core/job_lifecycle.py:105-111`).
- The job system is schema/lifecycle-ready in places (lease columns, status/attempt CHECK constraints, idempotency key uniqueness, MySQL UTC/session contract) but **no worker runtime is implemented**. No claim query, no lease renewal, no handler registry/dispatch loop, no reaper, and no job/analysis/finding HTTP status/read APIs were found.
- The analysis domain can execute in-process (`CodeAnalysisService.analyze()` orchestrates understanding + static tools + provider + terminal persistence) and can persist terminal `AnalysisRun`/`Finding` rows atomically (`app/services/code_analysis_service.py`, `app/services/analysis_persistence_service.py`). However, it is not wired to a queued worker or to API endpoints.
- `AnalysisRun`/`Finding` models are terminal-result oriented (no `queued/running` lifecycle, no `job_id`/attempt linkage) and the API router only exposes health/database/auth/installations/webhooks endpoints (`app/models/analysis_run.py`, `app/models/finding.py`, `app/api/v1/router.py`).

**RECOMMENDATIONS (not implemented)**

- Build a single-process MySQL worker in this order: worker config + logging context -> atomic claim/requeue primitives -> handler registry/dispatch -> `repo_snapshot_sync` handler -> `analysis_run` handler -> recovery/reaper -> status/read APIs -> graceful shutdown/observability hardening.
- Preserve existing contracts: caller-owned transactions outside worker loops, SAVEPOINT enqueue semantics, exact-string lifecycle values, attempt semantics (`attempts` = starts/claims consumed), lock order `GitHubInstallation -> UserInstallationAccess -> Repository -> Job`, and safe/redacted errors.

## 2. Existing Architecture Inventory

### VERIFIED FACTS (repository evidence)

| Area | Evidence (files/classes/functions) | Existing behavior |
|---|---|---|
| Job persistence model | `app/models/job.py` (`Job`, `_KIND_TYPE_STATUS_CHECK`, `_ATTEMPT_BUDGET_CHECK`, ORM listeners) | Defines `jobs` table, marker/executable classification, JSON payload, attempts/max_attempts, available_at, legacy locks, lease fields, heartbeat field, correlation/error fields, timestamps, idempotency unique key, status/attempt CHECK constraints, and ORM validation on insert/update. |
| Job lifecycle contract | `app/core/job_lifecycle.py` (`validate_job_state`, `validate_attempt_budget`, `can_automatically_retry`, `next_failure_status`, `can_transition_executable_status`, `manual_requeue_values`) | Central source of truth for kinds/types/statuses/transitions/attempt semantics/manual requeue field values. Explicitly states no claiming/workers/schedulers/reapers/handlers implemented. |
| Executable payload contract | `app/schemas/job.py` (`RepoSnapshotSyncPayload`, `AnalysisRunPayload`) | Strict (`extra="forbid"`, `strict=True`) payload validation; canonical lowercase UUID repo ID; commit SHA 40/64 hex normalized lowercase; no credentials in payload. |
| Enqueue service | `app/services/job_enqueue_service.py` (`enqueue_executable_job`, `_insert_job_row`, `_resolve_existing`, `_is_idempotency_key_conflict`) | Validates type/payload/key/max_attempts, rejects secret-shaped values, serializes payload deterministically, enforces size limit, inserts queued executable row via Core SQL + SAVEPOINT, recovers only idempotency-key duplicate races, returns existing matching row, never commits/rolls back caller transaction. |
| Job-related docs/contracts | `Backend/docs/architecture/job-model-contract.md`, `job-lifecycle-contract.md`, `job-enqueue-contract.md`, `job-payload-contract.md`, `job-migration-contract.md` | Document schema/lifecycle/enqueue/payload/migration boundaries; repeatedly state worker runtime not implemented. |
| Repository retrieval (Day 5) | `app/services/repository_code_service.py` (`RepositoryCodeService.retrieve_repository_code`) | Read-only GitHub tree/blob retrieval for one owned repo + exact commit SHA; validates ownership/installation suspension; enforces filters/limits; returns `RepositoryCodeSnapshot` (no DB writes, no source execution). |
| Code understanding (Day 6) | `app/services/code_understanding_service.py` (`CodeUnderstandingService.understand_repository_code`) | Pure in-memory parsing/structural extraction from snapshot; deterministic ordering/count reconciliation; no DB/GitHub/network/filesystem side effects. |
| Analysis orchestration (Day 7) | `app/services/code_analysis_service.py` (`CodeAnalysisService.analyze`, `AnalysisExecutionError`) | In-process analysis: bind input, run static tools, optional provider envelope, normalize findings, build terminal result, persist once terminally (if persistence configured). No enqueue, no HTTP routes, no worker loop. |
| Analysis persistence | `app/services/analysis_persistence_service.py` (`AnalysisPersistenceService.persist_completed_result/persist_failed_result`) | Persists terminal success/failure `AnalysisRun` rows (and findings on success) atomically in a DB transaction (`with self.db.begin()`); redacts finding descriptions; no retries; no running-row creation. |
| Analysis/finding models | `app/models/analysis_run.py` (`AnalysisRun`), `app/models/finding.py` (`Finding`) | Persist terminal analysis metadata and findings. No job linkage, no queued/running analysis status contract, no attempt/lease fields. |
| API surface | `app/api/v1/router.py` (+ `health.py`, `database.py`, `auth.py`, `installations.py`, `webhooks.py`) | Only health/database/auth/installations/webhooks routers are mounted. No jobs/analysis/finding endpoints. |
| Config/runtime | `app/core/config.py`, `app/database/connection.py`, `app/database/session.py` | Central settings include analysis tool/provider config only; MySQL sessions forced to UTC; request-scoped `get_db()` session dependency only. No worker-specific settings. |
| Tests (job/analysis related) | `tests/test_job_lifecycle.py`, `test_job_enqueue.py`, `test_job_enqueue_mysql.py`, `test_job_lifecycle_migrations.py`, `test_analysis_*`, `test_repository_code_service.py`, `test_code_understanding_service.py` | Coverage exists for lifecycle/constraints/enqueue semantics and analysis pipeline/persistence; no worker runtime tests found. |

### VERIFIED FACTS (not found by search)

- No files matching worker/runtime naming patterns under `Backend/app` (`worker|runner|claim|lease|reaper|heartbeat|dispatch|handler|scheduler|backoff`) were found.
- No `analysis_engine_service.py` file exists; the implemented orchestration service is `app/services/code_analysis_service.py`.

## 3. Component-by-Component Implementation Status

Status legend used (required): **IMPLEMENTED / PARTIAL / MISSING / NOT REQUIRED FOR MVP**.

| # | Component | Status | Evidence (exact) | Existing behavior (verified) | Missing behavior | Dependencies | Recommended implementation order | Risks if implemented incorrectly |
|---|---|---|---|---|---|---|---|---|
| 1 | Pending-job discovery | PARTIAL | `app/models/job.py` (`status`, `available_at`, `ix_jobs_status_available`); `app/core/job_lifecycle.py` (`JOB_STATUS_QUEUED`) | Schema/index exists for querying executable jobs by status/availability; enqueue creates `queued` rows. | No query/service selecting eligible executable jobs (`queued`, `available_at <= now`), no batching/ordering policy, no executable-only filter in runtime code. | Lifecycle constants, DB session/UTC clock, attempt/lease semantics. | 2 (after worker config/bootstrap scaffold) | Non-executable/marker rows claimed; future jobs run early; hot-loop or starvation; inconsistent UTC comparisons. |
| 2 | Atomic job claiming | MISSING | Contract-only references in `app/core/job_lifecycle.py`, `app/models/job.py` doc/comments, job docs; no claim function/module | No runtime claim implementation. Only transition/attempt rules exist. | Atomic `queued -> running` claim with lease token, lease expiry, started_at, attempts increment, row locking/`SKIP LOCKED`/compare-and-set strategy. | Pending-job discovery, lifecycle transitions, DB dialect behavior (MySQL), UUID/token generation. | 3 | Double-claim/race execution, lost updates, attempt double-counting, deadlocks. |
| 3 | Worker process/runtime | MISSING | No worker module/process entrypoint found under `app/`; `app/main.py` only starts FastAPI | Application runs API only. | Worker entrypoint/loop, poll interval, graceful startup/shutdown, single-process execution coordinator. | Config, logging, DB session factory, claim/dispatch services. | 1 (bootstrap skeleton) then 4+ | Jobs never execute; tight loops; orphaned in-flight work on shutdown. |
| 4 | Lease acquisition and renewal | PARTIAL | `app/models/job.py` (`lease_expires_at`, `lease_token`, `started_at`, `worker_heartbeat_at` columns exist) | Persistence fields exist; comments state no lease/heartbeat implementation. | Lease issuance on claim, renewal/extension policy, heartbeat writer, lease validation on state changes. | Atomic claim, worker runtime, time source/UTC, config. | 3 (acquire) / 7 (renewal+reaper integration) | Stolen leases, premature takeover, or permanent stuck `running` jobs. |
| 5 | Lease-token fencing | PARTIAL | `app/models/job.py` (`lease_token` String(36), comment requires UUID fencing); lifecycle/manual requeue clears token | Token field and manual-requeue clearing contract exist. | Token generation (`uuid4` string), propagation through handler context, compare-and-swap on every write/terminal transition, rejection on mismatch. | Claim implementation, handler execution wrapper, persistence updates. | 3 (with claim) and enforced in 4/5 handlers | Stale worker overwrites newer attempt result (duplicate/lost result corruption). |
| 6 | Handler registry and dispatch | MISSING | Executable types declared (`app/core/job_lifecycle.py`); no registry/dispatcher module found | Only type registry exists; no runtime dispatch map. | Registry mapping `job_type -> handler`, payload schema/handler validation, unknown-type fail-closed behavior, execution context. | Job types/payload schemas, worker runtime, services for handlers. | 4 | Wrong handler runs, silent no-op jobs, unsafe execution of unknown types. |
| 7 | Repository snapshot sync handler | MISSING | Job type/payload exist (`repo_snapshot_sync`, `RepoSnapshotSyncPayload` in `app/schemas/job.py`; registered in `app/core/job_lifecycle.py`); retrieval service exists (`RepositoryCodeService.retrieve_repository_code`) but no handler/worker caller | Snapshot retrieval can be run as a service call given `(db, client, *, user, installation_id, repository_id, commit_sha, ...)`; no queued handler uses it. | Handler that loads repo/install/user context, defines commit/ref selection (current payload carries only `repository_id`), calls retrieval, stores/schedules downstream result, handles retries/errors. | Claim/dispatch, repository+installation lookup services, GitHub API client, job payload/result schema decision. | 5 | Wrong repo/installation access, token leakage, unbounded fetches, no progress/output persistence. |
| 8 | Analysis execution handler | PARTIAL | `CodeAnalysisService.analyze()` exists; `AnalysisRunPayload` exists; persistence services exist | Can analyze an in-memory `RepositoryCodeSnapshot` and persist terminal `AnalysisRun`/`Finding` rows. | Queue payload-to-snapshot orchestration, analysis job claiming context, linking analysis run to job, status transitions around execution, failure classification/retry mapping. | Snapshot sync/retrieval path, claim/dispatch, DB session boundaries, analysis config/provider/tool availability. | 6 | Duplicate analyses, orphaned jobs vs runs, partial persistence without job terminalization. |
| 9 | Attempt accounting | PARTIAL | `Job.attempts/max_attempts` + DB CHECK + ORM validator; lifecycle helpers (`can_automatically_retry`, `next_failure_status`) | Rules and storage exist; enqueue sets `attempts=0`. | Atomic increment on claim/start only; no increment on lease-recovery requeue; exhaustion transition on failure path. | Claim SQL, failure handler, reaper/retry logic. | 3 and 6 | Infinite retries, premature exhaustion, audit/count corruption. |
| 10 | Retry scheduling and backoff | PARTIAL | Lifecycle has retry eligibility and status transitions; `available_at` field exists | Automatic retry is representable as status transition contract only. | Backoff calculation, `available_at` update, retryable vs permanent error classification, max-attempt exhaustion path. | Failure handling wrapper, config, error taxonomy, claim/discovery timestamps. | 6 | Retry storms, immediate hot-loop retries, permanent failures retried forever. |
| 11 | Abandoned-job recovery/reaper | MISSING | Lease/heartbeat columns exist; comments explicitly say no reaper/heartbeat implementation | No recovery code. | Scan expired `running` executable leases, fenced requeue/fail transition, audit/logging, no-attempt-increment requeue. | Lease fields, claim/fencing, retry policy, scheduler/worker loop. | 7 | Duplicate concurrent execution after takeover; stuck jobs never recover. |
| 12 | Job status API | MISSING | No `/jobs` routes in `app/api/v1`; no job read schema/service | Jobs only exist in DB/model/service internals. | Authenticated endpoint(s) to read job by ID/list by repo/status with safe fields; pagination/filtering. | API router/schema/service, auth/ownership checks, job persistence. | 8 | Leaks internal errors/tokens, unauthorized cross-tenant access. |
| 13 | Analysis status API | MISSING | `AnalysisRun` model exists but no routes/schemas/services for reads | Terminal rows can be persisted only. | Read endpoint(s) for analysis run status/result summary by repo/commit/job; status mapping for queued/running if added. | AnalysisRun persistence/model decisions, API/auth, job linkage. | 8 | Frontend cannot poll; ambiguous status semantics. |
| 14 | Findings retrieval API | MISSING | `Finding` model exists; no routes/schemas/services for reads | Findings can be persisted atomically on completed analysis. | Read endpoint(s) by analysis/repo with pagination/filtering and safe redacted fields. | AnalysisRun/Finding schema, auth/ownership checks, indexes/pagination. | 8 | Data leaks, slow/unbounded queries, inconsistent ordering. |
| 15 | Graceful worker shutdown | MISSING | No worker runtime/process loop | Nothing to shut down. | SIGINT/SIGTERM handling, stop claiming, await/timeout in-flight job, lease-safe cancellation/cleanup. | Worker runtime, dispatch wrapper, config. | 9 | Interrupted jobs stuck running; duplicate reclaims during deploys. |
| 16 | Worker configuration | PARTIAL | `app/core/config.py` has analysis tool/provider settings only; no worker settings | Central settings pattern exists. | Poll interval, lease duration, heartbeat interval, claim batch size, worker ID, shutdown timeout, retry/backoff limits, max concurrency (MVP=1). | Config module, worker runtime/reaper/claim. | 1 | Unsafe defaults (tight polling, zero lease), accidental multi-worker overload. |
| 17 | Logging and observability | PARTIAL | `app/core/logging.py` basic stdout logger; some services use `get_logger`; enqueue/analysis services mostly silent | Basic app logging exists; GitHub services log selected events. | Structured worker/job logs (job_id/type/attempt/lease/correlation), claim/dispatch/retry/reaper metrics/events, no secret/payload/source logging. | Logger setup, worker runtime, handler wrappers. | 1 and continuous | Undebuggable stuck jobs or accidental secret/source leakage in logs. |
| 18 | Concurrency and duplicate-execution protection | PARTIAL | DB unique idempotency key; attempt CHECK; lease token field; lifecycle retry rules | Enqueue duplicate protection is strong. Execution-time duplicate protection is not implemented. | Atomic claim, fenced writes, single-worker default, idempotency around side effects/analysis-run creation, reaper safety. | Claim/reaper/handlers/persistence schema decisions. | 3,5,6,7 | Double execution, duplicated findings/runs, conflicting terminal states. |
| 19 | Transaction ownership and boundaries | PARTIAL | Enqueue explicitly caller-owned tx + SAVEPOINT/no_autoflush; analysis persistence uses `db.begin()`; request DB uses per-request session | Good boundaries for enqueue and terminal analysis persistence. | Worker-owned per-job transaction policy, claim/update transaction scope, no external I/O inside DB tx, handler/persistence boundary for non-terminal states. | Session factory, worker loop, handlers, analysis persistence. | 2-6 | Long-held locks, lost updates, partial state, deadlocks with GitHub calls in tx. |
| 20 | Worker-related tests | MISSING | Existing tests cover lifecycle/enqueue/migrations/analysis/retrieval/understanding; no `tests/test_worker*.py` or claim/lease/reaper tests | Strong foundation tests exist for prerequisites. | Tests for claim atomicity, lease fencing, dispatch, retries/backoff, reaper, handler success/failure, API status endpoints, shutdown/concurrency. | Pytest fixtures, SQLite/MySQL test support, worker modules. | Parallel with each implementation slice | Regressions in double-claim/retry/fencing semantics unnoticed. |

## 4. Missing Worker Runtime Components

### VERIFIED FACTS

Missing (no implementation found):

- Worker process entrypoint/module and runnable loop.
- Pending executable-job discovery query/service.
- Atomic claim function (no `SELECT ... FOR UPDATE`/`SKIP LOCKED`/conditional update claim code for jobs).
- Lease acquisition/renewal/heartbeat writer.
- Lease-token fencing checks on job state transitions/completions.
- Handler registry/dispatcher for `repo_snapshot_sync` and `analysis_run`.
- `repo_snapshot_sync` execution handler.
- `analysis_run` queue execution handler (service exists, but no queued worker integration).
- Retry scheduler/backoff calculator and retry requeue writer.
- Abandoned lease reaper.
- Job status API, analysis status API, findings retrieval API.
- Graceful shutdown signaling/stop-claim/in-flight handling.
- Worker-specific config values.
- Worker observability (structured job lifecycle metrics/log fields).
- Worker-focused automated tests.

### RECOMMENDATIONS

Minimum MVP runtime components to add (smallest safe set):

1. `app/worker/*` (or equivalent) bootstrap + config + structured logging context.
2. Job claim/transition repository/service with atomic SQL and lease-token fencing.
3. Handler registry with exactly two executable handlers.
4. `analysis_run` handler path that performs retrieval+understanding+analysis and persists terminal result.
5. Failure classifier + bounded retry/backoff + exhausted transition.
6. Reaper for expired running leases (can run inside same single worker loop).
7. Read-only status APIs for job/analysis/findings (polling).

## 5. Dependency Map

### VERIFIED FACTS

Existing dependency anchors:

- Enqueue depends on lifecycle + payload schema + Job model (`job_enqueue_service.py`).
- Analysis depends on snapshot + understanding + static analysis + provider + finding pipeline + persistence (`code_analysis_service.py`).
- Retrieval depends on GitHub API client + installation ownership checks + repository DB row (`repository_code_service.py`).
- Persistence depends on analysis schemas and SQLAlchemy models (`analysis_persistence_service.py`).

### RECOMMENDATIONS (dependency-ordered)

```text
[Config + logging + session factory conventions]
                    |
                    v
          [Atomic claim/requeue primitives]
                    |
                    v
            [Worker loop + dispatcher]
               /                 \
              v                   v
 [repo_snapshot_sync handler]   (optional direct path)
              |                         |
              +------------+------------+
                           v
                 [analysis_run handler]
                           |
                           v
             [CodeAnalysisService.analyze()]
                           |
                           v
        [AnalysisPersistenceService terminal write]
                           |
                           v
              [Job status/finding read APIs]

Reaper/lease renewal depend on claim+lease fields+retry rules.
APIs depend on persisted job/analysis/finding records and auth/ownership rules.
```

## 6. Recommended Implementation Sequence

### RECOMMENDATIONS (MVP-safe order)

1. **Worker bootstrap/config/logging (no behavior change yet)**: worker settings, process entrypoint, UTC clock use, structured log fields, single-worker guard.
2. **Claim/lease primitives (DB-only)**: atomic claim query/update, UUID lease token generation, `attempts` increment on claim only, fenced status update helper.
3. **Worker loop + dispatch skeleton**: poll queued jobs, claim one, dispatch by `job_type`, terminalize unknown type as safe failure/exhausted path per policy.
4. **Repository retrieval execution path**: implement `repo_snapshot_sync` handler or a shared internal retrieval function used by analysis handler; keep GitHub HTTP outside DB transactions.
5. **`analysis_run` handler**: load repo/installation context, retrieve snapshot, run `CodeAnalysisService`, map outcome to job status (`succeeded`/retryable `failed`/`exhausted`), persist fenced job terminal state.
6. **Retry/backoff + failure taxonomy**: classify transient vs permanent errors; schedule with `available_at`; use lifecycle helpers for retry eligibility.
7. **Reaper/lease renewal**: recover expired running leases without incrementing attempts; optionally heartbeat renewal for long analysis.
8. **Read APIs for polling**: job status, analysis status, findings retrieval (read-only, auth-scoped, paginated).
9. **Graceful shutdown + tests hardening**: stop claiming on signal, finish/timeout in-flight job safely, add concurrency/race tests.

Rationale: establishes safe state machine and fencing before any side effects; reuses existing analysis/retrieval services before adding APIs.

## 7. MVP Scope vs Future Scope

### VERIFIED FACTS (MVP constraints from task)

- MySQL-backed persistent worker.
- One worker process initially.
- No Redis/Celery.
- REST polling (no WebSockets).
- Static-first analysis; existing Noop AI provider.
- Python repository scope.
- No AI-powered code fixes or PR creation.

### RECOMMENDATIONS

**MVP scope**

- Single-process poller with DB-atomic claim and lease fencing.
- Two handlers only: `repo_snapshot_sync`, `analysis_run`.
- Bounded retries with backoff and terminal exhausted state.
- Basic abandoned-job recovery (expired lease requeue/fail).
- Minimal authenticated read APIs for job/analysis/finding polling.
- Structured logs and counters (or log-derived metrics) for claim/execute/retry/fail.

**Future scope (post-MVP / not required now)**

- Multiple workers / horizontal scaling coordination.
- Redis/Celery/queue broker.
- WebSockets/SSE push updates.
- Heartbeat liveness beyond simple lease expiry (if needed).
- Dead-letter queue / operator UI.
- Non-Python languages and richer analysis providers.
- AI fix suggestions / PR creation.
- Distributed tracing/metrics backend.

## 8. Security and Concurrency Risks

### VERIFIED FACTS (relevant existing controls)

- Enqueue rejects secret-shaped payload/key material and enforces strict payload schemas.
- Job idempotency key is unique and binary-collation hardened for MySQL in migrations.
- Lifecycle/attempt invariants are enforced in code and DB CHECK constraints.
- Analysis persistence redacts finding descriptions before storage and uses safe persistence errors.

### Risks / Gaps (VERIFIED by absence or partiality)

- **No execution fencing:** lease token exists but is never checked; stale worker could overwrite terminal state once runtime is added.
- **No atomic claim:** duplicate workers/process restarts could double-run the same queued job.
- **No reaper:** crashed worker can leave jobs permanently `running`.
- **No auth-scoped status/read APIs:** future endpoints may expose cross-tenant job/analysis/finding data if ownership checks are omitted.
- **Transaction boundary risk:** retrieval/analysis includes GitHub and subprocess work; doing this inside DB transactions can hold locks and cause contention/timeouts.
- **Retry storms / duplicate side effects:** no backoff/jitter or idempotent handler side-effect strategy.
- **Secret leakage risk in logs:** raw payloads/errors/source excerpts must not be logged by future worker handlers.
- **Time drift/naive UTC mismatch risk:** worker code must preserve naive-UTC convention used across models/services.

## 9. Testing Requirements

### VERIFIED FACTS (existing tests)

- Present: lifecycle invariants/transitions (`tests/test_job_lifecycle.py`), enqueue behavior/idempotency/races (`tests/test_job_enqueue.py`), MySQL-specific enqueue behavior (`tests/test_job_enqueue_mysql.py`), migration contracts (`tests/test_job_lifecycle_migrations.py`), analysis engine/persistence/static/retrieval/understanding tests.
- Not present: worker runtime/claim/lease/reaper/handler/API tests.

### RECOMMENDATIONS (tests to add before/with MVP worker)

1. **Claim atomicity tests (SQLite + MySQL dialect-aware where needed):** two contenders claim one queued job -> exactly one success.
2. **Lease fencing tests:** stale lease token cannot succeed/fail/requeue a job after reacquire.
3. **Attempt accounting tests:** claim increments once; lease-expiry requeue does not increment; exhausted when budget consumed.
4. **Retry/backoff tests:** retryable failure schedules future `available_at`; permanent failure/exhausted path is terminal.
5. **Reaper tests:** expired running job recovered safely; no recovery for fresh lease.
6. **Handler dispatch tests:** known types dispatch; unknown type fails closed safely.
7. **`analysis_run` handler integration tests:** snapshot -> analysis -> `analysis_runs`/`findings` persisted; job terminal state matches outcome.
8. **Transaction-boundary tests:** no external HTTP/subprocess inside open DB transaction (unit/instrumented).
9. **API tests (when added):** authz/ownership, pagination, safe error shapes, no secret leakage.
10. **Graceful shutdown tests:** stop-claim on signal and no duplicate terminal write.

## 10. Explicit Non-Goals

### VERIFIED FACTS / MVP NON-GOALS

- No Redis, Celery, Kafka, or external queue broker.
- No multi-worker distributed coordination beyond a single-process MVP design.
- No WebSockets/SSE; frontend polling only.
- No AI code-fix generation, PR creation, or auto-remediation.
- No non-Python analysis scope expansion.
- No new job types beyond currently registered executable types unless contract/migration/tests/docs are updated together.
- No reinterpretation of marker jobs or legacy lock fields (`locked_at`/`locked_by`) as executable lease ownership.
- No application DB migration execution as part of this audit.

## 11. Final Audit Verdict

**VERIFIED FACTS**

- **Foundation status:** Strong schema/contract foundation for jobs + working in-process analysis pipeline.
- **Worker runtime status:** **MISSING** (core execution runtime and operational controls absent).
- **End-to-end MVP flow status:** **PARTIAL at components, MISSING as integrated flow**. The system can enqueue executable jobs and can run/persist analysis in-process, but cannot automatically discover/claim/dispatch queued jobs or expose polling APIs for job/analysis/finding status.

**MVP readiness verdict (for requested worker-executed flow):** **NOT READY**.

**RECOMMENDATIONS**

- Implement the missing runtime in the sequence in Section 6, starting with atomic claim + fenced state transitions, then handler dispatch, then reaper/retry, then polling APIs.
- Treat lease-token fencing, attempt semantics, and transaction boundaries as release-blocking correctness constraints.
