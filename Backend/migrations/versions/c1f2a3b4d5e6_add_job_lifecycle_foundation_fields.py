"""expand: add job lifecycle foundation fields safely

Revision ID: c1f2a3b4d5e6
Revises: b7c9e1f4a2d8
Create Date: 2026-12-14 00:00:00.000000

Deployment contract (expand phase)
----------------------------------
This migration is additive and deliberately keeps a temporary server default
on ``jobs.job_kind`` so that pre-Phase-1 application instances can keep
inserting jobs during a rolling deploy. Those instances omit ``job_kind`` and
MySQL fills in ``'marker'``, which is the conservative, non-executable
classification.

Required order:

1. Apply this expand migration.
2. Deploy application code that supplies ``job_kind`` explicitly.
3. Once every pre-Phase-1 instance has stopped writing jobs, apply the
   contract migration ``d2e3f4a5b6c7`` to drop the temporary default.

Do not apply the contract migration while old writers remain: they rely on the
temporary default. Do not deploy the new application code before this expand
migration: it would query a column that does not exist yet.

MySQL DDL auto-commits (Alembic reports "non-transactional DDL"), so a failure
can leave a partially expanded schema. The online path inspects the current
schema and is re-runnable after a partial failure. The downgrade refuses to drop
job classification while executable jobs exist.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c1f2a3b4d5e6"
down_revision: str | Sequence[str] | None = "b7c9e1f4a2d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK_CONSTRAINT = "ck_jobs_kind_type_status"

# Keep in sync with app/core/job_lifecycle.py and app/models/job.py. This is
# intentionally literal so the migration remains reproducible even if the
# application registry later changes.
_CHECK_EXPRESSION = (
    "("
    "(job_kind = 'marker'"
    " AND job_type IN ('github_installation_claim', 'github_webhook_delivery')"
    " AND status IN ('completed'))"
    " OR "
    "(job_kind = 'executable'"
    " AND job_type IN ('analysis_run', 'repo_snapshot_sync')"
    " AND status IN ('cancelled', 'exhausted', 'failed', 'queued', 'running', 'succeeded'))"
    ")"
)

_ADDITIVE_COLUMNS = (
    ("lease_expires_at", sa.DateTime()),
    ("lease_token", sa.String(length=36)),
    ("started_at", sa.DateTime()),
    ("worker_heartbeat_at", sa.DateTime()),
    ("correlation_id", sa.String(length=100)),
    ("error_code", sa.String(length=100)),
)


def _is_offline() -> bool:
    return bool(op.get_context().as_sql)


def _columns(table: str) -> dict[str, dict] | None:
    if _is_offline():
        return None
    return {
        column["name"]: column
        for column in sa.inspect(op.get_bind()).get_columns(table)
    }


def _check_constraints(table: str) -> set[str] | None:
    if _is_offline():
        return None
    return {
        constraint["name"]
        for constraint in sa.inspect(op.get_bind()).get_check_constraints(table)
    }


def _guard_no_executable_jobs() -> None:
    """Fail before any destructive operation if classification would be lost."""
    if _is_offline():
        # Offline SQL generation cannot inspect data; the guard is documented
        # in the downgrade docstring instead.
        return
    columns = _columns("jobs")
    if columns is None or "job_kind" not in columns:
        return
    count = (
        op.get_bind()
        .execute(sa.text("SELECT COUNT(*) FROM jobs WHERE job_kind = 'executable'"))
        .scalar_one()
    )
    if count:
        raise RuntimeError(
            "Refusing to downgrade the job lifecycle foundation: "
            f"{count} executable job(s) exist and their classification cannot "
            "be reconstructed after dropping job_kind. Archive/delete those "
            "jobs or keep this migration applied."
        )


def upgrade() -> None:
    """Expand the jobs schema with lifecycle/fencing fields.

    A fresh apply adds ``job_kind`` as ``NOT NULL DEFAULT 'marker'`` in a single
    MySQL DDL statement. MySQL backfills existing rows as ``marker`` and keeps
    pre-Phase-1 writers working during the compatibility window. The temporary
    default is removed by the follow-up contract migration.
    """
    columns = _columns("jobs")

    if columns is None or "job_kind" not in columns:
        op.add_column(
            "jobs",
            sa.Column(
                "job_kind",
                sa.String(length=20),
                nullable=False,
                server_default=sa.text("'marker'"),
            ),
        )
    elif (
        columns["job_kind"].get("nullable")
        or columns["job_kind"].get("default") is None
    ):
        # Recovery from a partial apply of the earlier nullable/backfill form:
        # classify NULLs, then enforce NOT NULL with the temporary default so
        # old writers remain able to insert during the compatibility window.
        op.execute(
            sa.text("UPDATE jobs SET job_kind = 'marker' WHERE job_kind IS NULL")
        )
        op.alter_column(
            "jobs",
            "job_kind",
            existing_type=sa.String(length=20),
            nullable=False,
            server_default=sa.text("'marker'"),
        )

    for name, type_ in _ADDITIVE_COLUMNS:
        if columns is None or name not in columns:
            op.add_column("jobs", sa.Column(name, type_, nullable=True))

    constraints = _check_constraints("jobs")
    if constraints is None or _CHECK_CONSTRAINT not in constraints:
        op.create_check_constraint(
            _CHECK_CONSTRAINT,
            "jobs",
            sa.text(_CHECK_EXPRESSION),
        )


def downgrade() -> None:
    """Drop the lifecycle/fencing fields.

    This downgrade is destructive: once executable jobs exist, ``job_kind``
    cannot be reconstructed from the remaining columns. It therefore refuses to
    run while any executable job is present. On MySQL each DDL statement
    auto-commits, so a failure during the drop sequence can leave a partially
    downgraded schema; re-running after the failure is supported by the
    existence checks below.

    The contract migration (``d2e3f4a5b6c7``) must already have been downgraded
    first, which restores the temporary default. Because MySQL is
    non-transactional, the contract downgrade may remain applied if this guard
    then refuses: that is an expected partial rollback, not data loss.
    """
    _guard_no_executable_jobs()

    constraints = _check_constraints("jobs")
    if constraints is None or _CHECK_CONSTRAINT in constraints:
        op.drop_constraint(_CHECK_CONSTRAINT, "jobs", type_="check")

    columns = _columns("jobs")
    for name, _ in reversed(_ADDITIVE_COLUMNS):
        if columns is None or name in columns:
            op.drop_column("jobs", name)
    if columns is None or "job_kind" in columns:
        op.drop_column("jobs", "job_kind")
