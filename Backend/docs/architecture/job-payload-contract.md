# Executable Job Payload Contract

## Purpose

Executable job payload schemas define the accepted JSON input for background job types.

They are implemented in `app/schemas/job.py` and are the source of truth consumed by `app/services/job_enqueue_service.py`.

The schemas are intentionally strict, flat and closed. Unknown fields and implicit type coercion are rejected.

## Registered payload models

| Job type | Pydantic model |
|---|---|
| `repo_snapshot_sync` | `RepoSnapshotSyncPayload` |
| `analysis_run` | `AnalysisRunPayload` |

The enqueue service maintains the mapping between executable job types and their payload models.

## Repository snapshot synchronization payload

Model: `RepoSnapshotSyncPayload`

Required fields:

| Field | Type | Validation |
|---|---|---|
| `repository_id` | `str` | Exactly 36 characters; canonical lowercase UUID. |
| `user_id` | `str` | Exactly 36 characters; canonical lowercase UUID. |

The repository identifier targets an existing `repositories` row through its `String(36)` primary key.

The user identifier selects the requesting user identity (`User.id`) for worker-side authorization checks. It is an identity selector only, never an authorization grant; database ownership, installation lifecycle, and repository active checks remain authoritative.

Validation parses each UUID value and verifies that its string representation exactly matches the supplied value.

Uppercase UUIDs and non-canonical UUID representations are rejected for both fields.

## Analysis run payload

Model: `AnalysisRunPayload`

This model inherits `RepoSnapshotSyncPayload`, including mandatory `user_id`.

Required fields:

| Field | Type | Validation |
|---|---|---|
| `repository_id` | `str` | Inherited canonical lowercase UUID validation. |
| `user_id` | `str` | Inherited canonical lowercase UUID validation. |
| `commit_sha` | `str` | Exactly 40 or 64 hexadecimal characters. |

The commit SHA supports:

- 40-character SHA-1 identifiers.
- 64-character SHA-256 identifiers.

Both uppercase and lowercase hexadecimal input are accepted.

The validator normalizes the SHA to lowercase so equivalent commit identifiers have consistent payload representations.

The payload targets a repository at a specific commit, matching the `analysis_runs.repository_id` and `analysis_runs.commit_sha` persistence columns.

## Strict validation

Both models use:

`ConfigDict(extra="forbid", strict=True)`

Consequences:

1. Unknown fields are rejected.
2. Implicit type coercion is disabled.
3. Repository and user identifiers must be supplied as strings.
4. Invalid commit SHA formats are rejected.
5. Invalid repository and user UUID representations are rejected.
6. Missing `user_id` is rejected for both executable job types.

Validation failures must not be bypassed by callers or worker handlers.

## Credential and secret boundary

Payloads must never contain:

- GitHub access tokens.
- GitHub App private keys.
- Bearer tokens.
- API credentials.
- Other authentication secrets.

Workers resolve credentials from the relevant GitHub installation at execution time.

Credential retrieval must remain outside the enqueue transaction.

The payload contains operation identifiers, not authentication material.

## Enqueue integration

`enqueue_executable_job()` selects the payload schema using the registered job type.

The validated model is converted into a normalized dictionary before persistence.

The enqueue service additionally performs:

- Secret-material checks.
- JSON serialization validation.
- Payload size enforcement.
- Deterministic serialization for idempotency comparison.

The payload schema and enqueue service therefore provide complementary validation layers.

## Worker implementation boundaries

Worker handlers must consume the validated payload contract.

They must not:

- Accept arbitrary additional payload fields.
- Depend on implicit type conversion.
- Expect credentials inside persisted job payloads.
- Treat repository IDs or commit SHAs as unvalidated input.
- Change payload semantics without coordinating schema and producer changes.

## Change requirements

Changes to executable payload contracts require:

1. Updating the corresponding Pydantic model.
2. Updating enqueue validation where applicable.
3. Updating producer-side payload construction.
4. Adding positive and negative validation tests.
5. Reviewing compatibility with persisted queued jobs.
6. Updating this document when the contract changes.

Existing persisted jobs must remain processable when introducing payload schema changes, or an explicit compatibility/migration strategy must be provided.

For the M2 addition of mandatory `user_id`, `ClaimedJob` revalidates payloads through the registered model on claim, so any persisted executable row without `user_id` fails closed and must be resolved by an explicit operator-approved cleanup or backfill before deployment. Request identity is carried in the producer-owned `idempotency_key` (`repo-snapshot:<repository_id>:<request_id>`), never in the payload: retries of one logical request reuse the key and payload, while genuinely new sync requests use a fresh `request_id`.