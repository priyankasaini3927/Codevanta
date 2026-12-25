"""add nullable unique job_id to analysis_runs

Revision ID: c9d0e1f2a3b4
Revises: a7b8c9d0e1f2
Create Date: 2026-12-25 00:00:00.000000

Associates terminal analysis runs with their originating worker job through a
nullable ``job_id`` column guarded by a unique constraint. Existing rows keep
``job_id = NULL``; SQL unique constraints permit multiple NULLs, so legacy rows
remain valid. On MySQL, ``utf8mb4_bin`` gives exact case-sensitive job identity
semantics for the uniqueness check.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9d0e1f2a3b4"
down_revision: str | Sequence[str] | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UNIQUE_NAME = "uq_analysis_runs_job_id"
_MYSQL_BINARY_COLLATION = "utf8mb4_bin"


def _job_id_column():
    if op.get_context().dialect.name in {"mysql", "mariadb"}:
        return sa.Column(
            "job_id",
            sa.String(length=36, collation=_MYSQL_BINARY_COLLATION),
            nullable=True,
        )
    return sa.Column("job_id", sa.String(length=36), nullable=True)


def upgrade() -> None:
    """Add the nullable, unique job association column."""

    op.add_column("analysis_runs", _job_id_column())
    op.create_unique_constraint(_UNIQUE_NAME, "analysis_runs", ["job_id"])


def downgrade() -> None:
    """Drop the unique constraint and the job association column."""

    op.drop_constraint(_UNIQUE_NAME, "analysis_runs", type_="unique")
    op.drop_column("analysis_runs", "job_id")
