# ADR-008 Schema Compatibility Audit — AnalysisRun Lifecycle (Day 8 / M3)

- **Status:** Completed (audit approved; documentation-only record)
- **Date:** 2026-12-27
- **Scope:** Read-only Day 8 M3 schema compatibility audit for the approved design in `Backend/docs/architecture/ADR-008-analysis-run-lifecycle.md`.
- **Audited artifacts (read-only):** `Backend/app/models/analysis_run.py`, `Backend/app/models/job.py`, `Backend/app/models/repository.py`, `Backend/app/models/finding.py`, `Backend/app/database/base.py`/SQLAlchemy model metadata as declared, Alembic migration history under `Backend/migrations/versions/` (including current head), and existing AnalysisRun/Job tests including MySQL-marked tests.
- **No implementation changes:** no source, tests, migrations, configuration, or other documentation modified. No formatters/auto-fix commands run. No Git mutations performed.

## 1. Verdict

**PASS (schema-level, model + migration evidence) / CONDITIONAL PASS (deployment confidence).**

- **Verified (model/migration evidence):** the existing schema definition is compatible with ADR-008 v1 (queued/succeeded/failed lifecycle representation, nullable unique `job_id` association, terminal transition by row update, no new idempotency column/reverse FK/migration required).
- **Condition (unverified deployed state):** live/deployed MySQL schema was **not** verified against migration head in this audit. Deployment confidence is conditional until real MySQL/runtime schema verification is performed.

## 2. Verification method and limits

- **Verified by inspection:** SQLAlchemy model declarations, Alembic migration scripts/history, and test code references.
- **Verified by read-only command during audit:** `alembic heads` reported `c9d0e1f2a3b4 (head)`; `alembic history` reported `a7b8c9d0e1f2 -> c9d0e1f2a3b4 (head), add nullable unique job_id to analysis_runs`.
- **Not performed:** live MySQL schema inspection, Alembic upgrade/downgrade against MySQL, or execution of MySQL-marked tests. **Live MySQL runtime verification was NOT performed.**
- **Important distinction:** Python model declarations and migration scripts do **not** prove the deployed MySQL database matches migration head. This audit distinguishes verified model/migration evidence from unverified deployed database state.

## 3. Requirement-by-requirement evidence

| Requirement | Result | Verified evidence (model/migration/tests) | Assessment |
|---|---|---|---|
| AnalysisRun can represent `queued`, `succeeded`, and `failed` | PASS (schema) | `Backend/app/models/analysis_run.py`: `AnalysisRun.status = mapped_column(String(30), nullable=False)` (no enum/DB CHECK). `__table_args__` contains only `Index("ix_analysis_runs_repository_started", "repository_id", "started_at")` and `UniqueConstraint("job_id", name="uq_analysis_runs_job_id")`. `Backend/migrations/versions/1da2313205a3_add_repository_management_tables.py`: creates `analysis_runs.status` as `sa.Column("status", sa.String(length=30), nullable=False)`; no status CHECK/enum. `Backend/migrations/versions/c9d0e1f2a3b4_add_analysis_run_job_id.py`: only adds `job_id` + unique constraint; does not alter `status`. | DB schema can store the ADR-v1 status strings. Absence of CHECK means app invariants must enforce allowed values (consistent with current schema style). |
| `job_id` supports approved nullable, unique Job association | PASS | `Backend/app/models/analysis_run.py`: `job_id` is `Mapped[str | None] = mapped_column(String(36).with_variant(String(36, collation="utf8mb4_bin"), "mysql"), nullable=True)`; unique constraint `uq_analysis_runs_job_id`. `Backend/migrations/versions/c9d0e1f2a3b4_add_analysis_run_job_id.py`: adds nullable `job_id` (MySQL `utf8mb4_bin` for mysql/mariadb; plain `String(36)` otherwise), then `create_unique_constraint("uq_analysis_runs_job_id", "analysis_runs", ["job_id"])`; downgrade drops constraint then column. Migration comment states legacy rows keep `job_id = NULL` and SQL unique constraints permit multiple NULLs. | Supports one AnalysisRun per non-null `job_id` and legacy NULL `job_id` rows. No FK to `jobs.id` (matches ADR). |
| Existing repository and commit identity fields support lifecycle identity validation | PASS | `Backend/app/models/analysis_run.py`: `repository_id = mapped_column(String(36), ForeignKey("repositories.id"), nullable=False)`; `commit_sha = mapped_column(String(64), nullable=False)`. `Backend/migrations/versions/1da2313205a3_add_repository_management_tables.py`: creates `repository_id` FK to `repositories.id` and non-null `commit_sha` String(64). `Backend/app/models/repository.py`: `Repository.id` is String(36) PK; `github_repo_id` unique. | Fields required for ADR identity validation (`job_id`, `repository_id`, `commit_sha`) exist. |
| Existing timestamps support queued creation and terminal completion | PASS | `Backend/app/models/analysis_run.py`: `started_at` nullable DateTime; `completed_at` nullable DateTime; `created_at` non-null `server_default=func.now()`. `Backend/migrations/versions/1da2313205a3_add_repository_management_tables.py`: `started_at`/`completed_at` nullable; `created_at` non-null `server_default=sa.text("now()")`. | Queued row can be created with null `started_at`/`completed_at`; terminal transition can populate completion timestamps (and/or started_at per service behavior). |
| Existing columns support updating a queued AnalysisRun to a terminal result | PASS (schema) | Existing mutable/result columns: `status` (`String(30)`, non-null), `started_at`/`completed_at` (nullable), `error_message` (nullable `Text`) in model/migration. No DB trigger/check/enum prevents updating these columns. Current persistence code already writes these terminal fields (`Backend/app/services/analysis_persistence_service.py`: `_write_terminal` sets `status`, `started_at`, `completed_at`, `error_message`). | Schema supports in-place update. Current service is insert-only today (implementation gap for M6), not a schema blocker. |
| Existing uniqueness constraints support one AnalysisRun per Job | PASS | Model: `UniqueConstraint("job_id", name="uq_analysis_runs_job_id")`. Migration c9d0e1f2a3b4 creates same named unique constraint. MySQL-marked test `Backend/tests/test_analysis_run_handler_persistence_mysql.py::test_mysql_analysis_runs_job_id_schema_and_binary_collation` asserts `analysis_runs.job_id` collation and unique constraint `uq_analysis_runs_job_id` (test not executed in this audit). | One AnalysisRun per non-null `job_id` is enforced by declared schema. |
| No additional idempotency column or reverse foreign key is required | PASS for ADR-v1 | No idempotency/request-key column on `analysis_runs` in model or migrations. No FK from `analysis_runs.job_id` to `jobs.id` in model/migration. No `jobs.analysis_run_id` in `Backend/app/models/job.py` or inspected job migrations. ADR-008 locks Job idempotency key as canonical and states no second AnalysisRun idempotency system/reverse FK required for v1. | Schema is compatible with ADR-v1 decision; no additional schema object required. |
| Existing migrations and deployed-schema assumptions do not contradict the ADR | PASS (migration history) / CONDITIONAL (deployed) | Migration chain affecting `analysis_runs`: `1da2313205a3_add_repository_management_tables.py` (creates `analysis_runs` table), `579644b2c13f_add_findings_and_fix_management_tables.py` (adds `ix_analysis_runs_repository_started`), `c9d0e1f2a3b4_add_analysis_run_job_id.py` (adds nullable unique `job_id`; head). No later migration alters `analysis_runs`. Alembic head verified read-only as `c9d0e1f2a3b4`. | Migration history does not contradict ADR. Deployed DB may differ if not migrated to head; unverified. |
| No hidden status constraint or database-level restriction prevents approved transitions | PASS (inspected code/migrations) | No `CheckConstraint`/Enum for `analysis_runs.status` in `analysis_run.py` or `analysis_runs` migrations. `jobs` has status/kind/attempt CHECK constraints (`Backend/app/models/job.py`, lifecycle migrations) but these apply to `jobs`, not `analysis_runs`. `Backend/app/core/job_lifecycle.py` terminal/status constants apply to Job lifecycle. | No hidden AnalysisRun status DB restriction found in inspected schema/migrations. |

## 4. Existing AnalysisRun schema (verified model/migration evidence)

### 4.1 Model: `Backend/app/models/analysis_run.py` (`AnalysisRun`)

- Table: `analysis_runs`
- Columns:
  - `id` (`String(36)`, primary key, non-null)
  - `job_id` (`String(36)`, MySQL variant `utf8mb4_bin`, nullable)
  - `repository_id` (`String(36)`, FK `repositories.id`, non-null)
  - `commit_sha` (`String(64)`, non-null)
  - `status` (`String(30)`, non-null)
  - `trigger_type` (`String(30)`, non-null)
  - `started_at` (`DateTime`, nullable)
  - `completed_at` (`DateTime`, nullable)
  - `error_message` (`Text`, nullable)
  - `created_at` (`DateTime`, non-null, `server_default=func.now()`)
- Table args/constraints/indexes:
  - `Index("ix_analysis_runs_repository_started", "repository_id", "started_at")`
  - `UniqueConstraint("job_id", name="uq_analysis_runs_job_id")`
- Not present (verified absence): status CHECK/enum, request-idempotency column, FK from `job_id` to `jobs.id`.

### 4.2 Migration history affecting `analysis_runs`

| Migration | Revision / Down revision | Relevant `analysis_runs` operations (verified) |
|---|---|---|
| `Backend/migrations/versions/1da2313205a3_add_repository_management_tables.py` | `1da2313205a3` / `8c12a0d8d2a8` | Creates `analysis_runs` with `id`, `repository_id` FK to `repositories.id`, `commit_sha`, `status`(30), `trigger_type`(30), `started_at`, `completed_at`, `error_message`, `created_at` server default `now()`; PK `id`. No `job_id`, no status CHECK, no unique repo/commit constraint. Downgrade drops `analysis_runs`. |
| `Backend/migrations/versions/579644b2c13f_add_findings_and_fix_management_tables.py` | `579644b2c13f` / `1da2313205a3` | Adds `ix_analysis_runs_repository_started` on (`repository_id`, `started_at`); downgrade drops it. Also creates `findings` referencing `analysis_runs.id`. |
| `Backend/migrations/versions/c9d0e1f2a3b4_add_analysis_run_job_id.py` | `c9d0e1f2a3b4` / `a7b8c9d0e1f2` (**head**) | Adds nullable `job_id` (`String(36)`, MySQL `utf8mb4_bin` on mysql/mariadb) and unique constraint `uq_analysis_runs_job_id`. Downgrade drops constraint then column. Notes legacy NULL `job_id` rows remain valid. |

**No later migration alters `analysis_runs`** (verified by migration scan: only the three files above contain `analysis_runs` operations).

## 5. No-migration conclusion and rationale

**Conclusion:** No migration is genuinely required for ADR-008 v1.

**Rationale (verified):**
- Required status values (`queued`, `succeeded`, `failed`) fit existing unconstrained `status` String(30).
- Required association is already present as nullable unique `job_id` (`uq_analysis_runs_job_id`) with MySQL binary collation.
- Required identity fields (`repository_id`, `commit_sha`) and lifecycle timestamps (`started_at`, `completed_at`, `created_at`, nullable/error fields) already exist.
- Terminal transition can be implemented as an in-place row update; schema does not block this.
- ADR-008 explicitly chose no second idempotency column, no reverse FK, no `running`/`partial_static` AnalysisRun status column changes, and no schema migration for v1.

**Explicitly not required (would be speculative):** status CHECK enum, AnalysisRun idempotency key/unique request constraint, FK `analysis_runs.job_id -> jobs.id`, `jobs.analysis_run_id`, or new repo/commit uniqueness constraint.

## 6. Model/migration discrepancies and assessed impact

| Discrepancy | Verified evidence | Impact | Action |
|---|---|---|---|
| `created_at` server default expression style differs (model `func.now()` vs migration `sa.text("now()")`) | `Backend/app/models/analysis_run.py` uses `server_default=func.now()`; `Backend/migrations/versions/1da2313205a3_add_repository_management_tables.py` uses `server_default=sa.text("now()")`. | Low / cosmetic ORM-DDL metadata mismatch. No column type/nullability/constraint difference indicated. | No migration/action required for M3. |
| Migration is source of deployed DDL; model does not restate every server-default detail | Model declares ORM metadata; migration defines DDL. No conflicting nullable/type/PK/FK/unique/index differences observed for inspected AnalysisRun requirements. | Low. | No action. |
| `analysis_runs.repository_id` has no explicit MySQL collation while MySQL-sensitive columns elsewhere do (`job_id` has `utf8mb4_bin`; repository snapshot migration handles parent collation for FK compatibility) | `analysis_run.py` declares plain `String(36)` FK; migration 1da2313205a3 creates plain String(36) FK. `Backend/migrations/versions/a7b8c9d0e1f2_add_repository_snapshots.py` includes MySQL collation handling for repository FK compatibility. | Observed difference; no current failure evidenced. Live MySQL behavior not verified. | Not a Day 8 blocker/migration requirement based on current evidence; confirm via MySQL verification before merge. |
| Status domain not DB-constrained | `status` is unconstrained `String(30)` in model and migration. | Intentional/compatible; relies on application invariants. | Enforce via service/persistence logic per ADR; no schema change. |

## 7. Live MySQL runtime verification

**Live MySQL runtime verification was NOT performed.**

- No MySQL connection was made.
- No Alembic migration was applied/inspected against a live MySQL database.
- No MySQL-marked tests were executed.

**Existing (not executed) MySQL verification assets:**
- `Backend/tests/mysql_test_support.py` (opt-in `CODEVANTA_TEST_MYSQL_URL`; loopback-only; isolated scratch DB name prefixes; destructive reset; runs Alembic for scratch DB).
- `Backend/tests/test_analysis_run_handler_persistence_mysql.py` (includes schema/collation/unique-constraint assertions and persistence behavior).
- Other MySQL-marked tests in `Backend/tests/` (job/worker/repository snapshot related) were not executed.

## 8. M4/M6 implementation caveats

These are implementation caveats, not schema blockers:

- **M6 required for lifecycle correctness:** current `Backend/app/services/analysis_persistence_service.py` is insert-only and replay-expects-existing-terminal-status (`persist_terminal_result` / `_write_terminal` / `_replay_existing_run`). Pre-created queued AnalysisRun rows require the ADR-approved terminal transition path (update queued row or replay terminal row; legacy insert fallback when no row exists).
- **No DB FK from `analysis_runs.job_id` to `jobs.id`:** M4/M6 must enforce identity/association integrity in application logic.
- **No AnalysisRun request-idempotency column by design:** M4 must rely on Job idempotency key + `uq_analysis_runs_job_id` + SAVEPOINT/locking recovery per ADR.
- **Legacy/cancelled-job repair rule:** M4 must follow ADR rule (no queued AnalysisRun for terminal/cancelled Jobs missing AnalysisRun; repair only nonterminal missing AnalysisRun cases).
- **Deployed schema unverified:** migration history is compatible, but live MySQL schema may drift if deployments are behind head.

## 9. Recommended MySQL verification before merge

Before merging Day 8 M4+ changes, run opt-in real MySQL verification against an approved loopback scratch database (`CODEVANTA_TEST_MYSQL_URL`, per `Backend/tests/mysql_test_support.py` safeguards):

1. Run `Backend/tests/test_analysis_run_handler_persistence_mysql.py` (schema/collation/unique + persistence behavior baseline).
2. Run `Backend/tests/test_job_enqueue_mysql.py` (enqueue idempotency/race/SAVEPOINT behavior baseline).
3. Add/run Day 8-specific MySQL integration tests for atomic Job+AnalysisRun enqueue/repair behavior and concurrent `uq_analysis_runs_job_id` race recovery (`SAVEPOINT` + `SELECT ... FOR UPDATE`) as planned in ADR-008 M10.
4. Confirm deployed target environments are at Alembic head `c9d0e1f2a3b4` (or later compatible head including no contradictory `analysis_runs` changes).

This confirms real MySQL constraints/collations/transaction visibility; it does **not** replace application-level identity checks. 

## 10. Final recommendation

Proceed to **M4** with **no schema/migration changes**. Preserve API contract and existing enqueue/worker semantics; implement ADR-008 orchestration and M6 persistence transition in follow-up microtasks with MySQL scratch-DB verification before merge.