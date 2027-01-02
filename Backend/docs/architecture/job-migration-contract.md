# Codevanta — Job Migration Contract

## 1. Purpose

This document records the existing Alembic migration history and database-level contracts for Codevanta's job system.

It establishes the schema guarantees that future worker implementation must preserve.

This document describes existing migrations. It does not introduce new migrations or claim that worker runtime functionality is already implemented.

## 2. Complete Alembic Revision Chain

The verified migration chain is:

| Revision | Migration | Parent |
|---|---|---|
| `8c12a0d8d2a8` | Initial core tables | `None` |
| `1da2313205a3` | Repository management tables | `8c12a0d8d2a8` |
| `579644b2c13f` | Findings and fix management tables | `1da2313205a3` |
| `fb53ea268b0f` | Pull request report, audit and initial jobs table | `579644b2c13f` |
| `a4d9e65c3b21` | GitHub OAuth tokens and user sessions | `fb53ea268b0f` |
| `b7c9e1f4a2d8` | Installation lifecycle state | `a4d9e65c3b21` |
| `c1f2a3b4d5e6` | Job lifecycle foundation fields | `b7c9e1f4a2d8` |
| `d2e3f4a5b6c7` | Remove temporary `job_kind` default | `c1f2a3b4d5e6` |
| `e5f6a7b8c9d0` | Job attempt-budget CHECK constraint | `d2e3f4a5b6c7` |
| `f6a7b8c9d0e1` | Job string collation hardening | `e5f6a7b8c9d0` |
| `9c432d0069fc` | Immutable repository snapshots | `f6a7b8c9d0e1` |
| `a7b8c9d0e1f2` | Harden existing repository snapshots schema | `9c432d0069fc` |
| `c9d0e1f2a3b4` | Add nullable unique `job_id` to `analysis_runs` | `a7b8c9d0e1f2` |

**Verified file-based Alembic head:** `c9d0e1f2a3b4`.

This identifies the head in the inspected migration files. It does not establish the migration version currently applied to any deployed database.

## 3. Initial Jobs Table

Migration: `fb53ea268b0f`

The initial jobs table establishes the persistence foundation.

Its original columns include:

- `id`
- `job_type`
- `payload`
- `status`
- `attempts`
- `max_attempts`
- `available_at`
- `locked_at`
- `locked_by`
- `last_error`
- `idempotency_key`
- `created_at`
- `updated_at`
- `completed_at`

Important existing database structures:

- Primary key on `id`.
- Unique constraint on `idempotency_key`.
- Index `ix_jobs_status_available` on `(status, available_at)`.
- `attempts` server default of `0`.
- `max_attempts` server default of `3`.

The initial migration establishes job persistence, not an executable worker runtime.

## 4. Lifecycle Foundation — Expand Migration

Migration: `c1f2a3b4d5e6`

This migration introduces job classification and lifecycle-related fields.

### 4.1 Added columns

| Column | Type | Purpose |
|---|---|---|
| `job_kind` | String(20), NOT NULL | Distinguishes marker and executable jobs |
| `lease_expires_at` | DateTime, nullable | Stores lease expiry |
| `lease_token` | String(36), nullable | Supports lease ownership and fencing |
| `started_at` | DateTime, nullable | Records execution start |
| `worker_heartbeat_at` | DateTime, nullable | Reserved for worker heartbeat tracking |
| `correlation_id` | String(100), nullable | Correlates related operations |
| `error_code` | String(100), nullable | Stores structured error classification |

### 4.2 Lifecycle CHECK constraint

Constraint:

`ck_jobs_kind_type_status`

The constraint enforces the following combinations:

**Marker jobs**
- Kind: `marker`
- Types: `github_installation_claim`, `github_webhook_delivery`
- Status: `completed`

**Executable jobs**
- Kind: `executable`
- Types: `analysis_run`, `repo_snapshot_sync`
- Statuses: `cancelled`, `exhausted`, `failed`, `queued`, `running`, `succeeded`

The migration keeps its constraint expression literal rather than dynamically importing application registries. This preserves migration reproducibility.

### 4.3 Temporary server default

The expand migration adds `job_kind` with:

`NOT NULL DEFAULT 'marker'`

This temporary default supports rolling deployments where older application instances still insert jobs without explicitly supplying `job_kind`.

Existing rows are classified as `marker` when the column is introduced.

The migration also contains recovery logic for a partially applied nullable/backfill version.

### 4.4 Deployment order

The required deployment sequence is:

1. Apply `c1f2a3b4d5e6`.
2. Deploy application code that explicitly supplies `job_kind`.
3. Stop all older application instances that omit `job_kind`.
4. Apply `d2e3f4a5b6c7`.

The contract migration must not run while older writers remain active.

### 4.5 Downgrade protection

Before removing lifecycle classification, the downgrade checks for executable jobs.

If executable jobs exist, the migration refuses to remove `job_kind`, because their classification cannot be reconstructed from the remaining columns.

MySQL DDL can auto-commit. A failed migration may therefore leave a partially changed schema. The migration uses schema inspection and existence checks to support recovery.

## 5. Remove Temporary Default — Contract Migration

Migration: `d2e3f4a5b6c7`

This migration removes the temporary server default from `jobs.job_kind`.

Final behavior:

- `job_kind` remains NOT NULL.
- New application writers must supply `job_kind` explicitly.
- Older writers that omit `job_kind` will fail under MySQL strict mode.

The migration is intentionally separate from the expand migration.

Its downgrade restores the temporary `DEFAULT 'marker'`.

Restoring this default is only a schema compatibility step. It does not automatically make the entire application compatible with older code.

## 6. Attempt-Budget Constraint

Migration: `e5f6a7b8c9d0`

Constraint:

`ck_jobs_attempt_budget`

The database enforces:

```sql
attempts >= 0
AND max_attempts >= 1
AND max_attempts <= 2147483647
AND attempts <= max_attempts
```

### 6.1 Attempt semantics

The attempt count represents execution starts or claims already consumed.

It does not represent the number of completed executions.

Examples:

| Situation | attempts | max_attempts |
|---|---:|---:|
| Fresh job | 0 | 3 |
| First execution starts | 1 | 3 |
| Second execution starts | 2 | 3 |
| Final allowed execution starts | 3 | 3 |

### 6.2 Worker implications

Future claiming and recovery implementations must preserve these invariants:

- Increment `attempts` atomically when an execution start consumes an attempt.
- Never increment again merely because a lease expires.
- Recovery must not consume an additional attempt for the same execution start.
- Do not allow attempts to exceed max_attempts.

### 6.3 Migration safeguards

Before adding the constraint, the migration checks existing rows for invalid values.

If invalid rows exist, it refuses to proceed and reports the count.

It does not automatically repair or delete existing data.

The downgrade removes only this attempt-budget constraint. The lifecycle constraint remains owned by `c1f2a3b4d5e6`.

## 7. Binary Collation Hardening

Migration: `f6a7b8c9d0e1`

On MySQL and MariaDB, this migration changes four job string columns to `utf8mb4_bin`.

| Column | Length | Purpose |
|---|---:|---|
| `idempotency_key` | 255 | Case-sensitive idempotency |
| `job_kind` | 20 | Exact lifecycle classification |
| `job_type` | 100 | Exact job-type matching |
| `status` | 30 | Exact status matching |

### 7.1 Why binary collation matters

The lifecycle CHECK constraint uses equality and `IN` comparisons.

Under a case-insensitive collation, values that differ only by case may compare as equal.

Binary collation aligns MySQL comparisons with the exact-value semantics expected by Python lifecycle validators.

For `idempotency_key`, it also means keys differing only by case can represent distinct operations.

### 7.2 Upgrade safeguards

Before changing collations, the migration checks that existing lifecycle values do not contain uppercase characters.

If incompatible values exist, it refuses the upgrade.

It does not automatically normalize or delete data.

### 7.3 Downgrade safeguards

Restoring `utf8mb4_unicode_ci` could cause previously distinct idempotency keys to collide.

The downgrade groups existing keys using the target legacy collation and refuses to proceed if collisions would occur.

No automatic data modification is performed.

### 7.4 Dialect behavior

The migration applies collation changes only to MySQL and MariaDB.

Other dialects are left unchanged.

## 8. Migration Safety and Operational Requirements

The inspected migrations establish the following operational requirements:

1. Preserve the expand-contract deployment sequence.
2. Do not remove lifecycle classification while executable jobs exist.
3. Validate legacy rows before introducing new CHECK constraints.
4. Preserve attempt-budget semantics during worker recovery.
5. Preserve exact string comparison semantics for lifecycle values.
6. Check idempotency-key collisions before restoring case-insensitive collation.
7. Account for MySQL non-transactional DDL and possible partial migration states.
8. Do not assume a migration has been applied merely because its file exists.

The actual migration version of a deployed database has not been verified as part of this review.

Deployment migration state must be checked independently before release.

## 9. Worker Implementation Implications

The database migrations provide schema foundations for a future persistent worker.

They do not implement:

- Pending-job discovery.
- Atomic job claiming.
- Lease acquisition or renewal.
- Lease-token fencing during completion.
- Handler dispatch.
- Job execution.
- Retry scheduling.
- Abandoned-job recovery.
- Worker heartbeat updates.
- Graceful shutdown.

The future worker must use the existing lifecycle and attempt-budget contracts rather than introducing conflicting semantics.

In particular:

- Marker jobs must retain their existing semantics.
- Executable jobs must use the lease fields rather than treating legacy `locked_at` and `locked_by` as executable ownership.
- Attempts must be consumed consistently with the database CHECK constraint.
- Idempotency behavior must remain compatible with binary collation.
- Job completion and failure persistence must preserve lifecycle validity.

## 10. Verification Scope

This document is based on inspection of the existing Alembic migration files and their declared revision dependencies.

Verified:

- Complete file-based 13-revision Alembic chain through head `c9d0e1f2a3b4`.
- Initial jobs table migration.
- Lifecycle foundation fields.
- Expand-contract deployment requirements.
- Attempt-budget constraint.
- Binary collation changes.
- Upgrade and downgrade safeguards.

Not verified:

- Actual migration version in a deployed database.
- Production migration execution history.
- Live deployment compatibility.
- Worker runtime behavior.

No migration execution or database modification is part of this documentation task.
