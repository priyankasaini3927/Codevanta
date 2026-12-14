"""contract: remove the temporary job_kind server default

Revision ID: d2e3f4a5b6c7
Revises: c1f2a3b4d5e6
Create Date: 2026-12-14 00:00:00.000000

Deployment contract (contract phase)
------------------------------------
This migration removes the temporary ``DEFAULT 'marker'`` installed by
``c1f2a3b4d5e6``. It must only be applied after:

1. The expand migration has been applied.
2. Application code that supplies ``job_kind`` explicitly has been deployed.
3. Every pre-Phase-1 application instance has stopped writing ``jobs`` rows.

Pre-Phase-1 writers omit ``job_kind`` and rely on the temporary default. Once
this migration runs, those writers fail with "Field 'job_kind' doesn't have a
default value" (MySQL strict mode). ``NOT NULL`` remains enforced and the final
model has no server default.

Deploy this migration as a separate release step; it is intentionally not
combined with the expand migration.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d2e3f4a5b6c7"
down_revision: Union[str, Sequence[str], None] = "c1f2a3b4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_offline() -> bool:
    return bool(op.get_context().as_sql)


def _job_kind_column() -> dict | None:
    if _is_offline():
        return None
    columns = {
        column["name"]: column
        for column in sa.inspect(op.get_bind()).get_columns("jobs")
    }
    return columns.get("job_kind")


def _has_server_default(column: dict) -> bool:
    return column.get("default") is not None


def _has_temporary_default(column: dict) -> bool:
    default = column.get("default")
    return default is not None and "marker" in str(default)


def upgrade() -> None:
    """Drop the temporary server default while keeping NOT NULL."""
    column = _job_kind_column()
    if column is None and not _is_offline():
        raise RuntimeError(
            "jobs.job_kind does not exist; apply c1f2a3b4d5e6 before the "
            "contract migration."
        )
    if column is not None and column.get("nullable"):
        raise RuntimeError(
            "jobs.job_kind is nullable; the expand migration is incomplete."
        )
    if column is not None and not _has_server_default(column):
        # Already contracted (or manually changed): keep this migration
        # idempotent instead of issuing a redundant ALTER.
        return
    op.alter_column(
        "jobs",
        "job_kind",
        existing_type=sa.String(length=20),
        existing_nullable=False,
        server_default=None,
    )


def downgrade() -> None:
    """Restore the temporary default so pre-Phase-1 writers work again.

    This is only a schema compatibility step; it does not reclassify rows or
    make an executable-only schema backwards compatible. Downgrading the expand
    migration still requires that no executable jobs exist.
    """
    column = _job_kind_column()
    if column is not None and _has_temporary_default(column):
        return
    op.alter_column(
        "jobs",
        "job_kind",
        existing_type=sa.String(length=20),
        existing_nullable=False,
        server_default=sa.text("'marker'"),
    )
