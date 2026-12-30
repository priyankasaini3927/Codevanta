
"""add immutable repository snapshots

Revision ID: 9c432d0069fc
Revises: f6a7b8c9d0e1
Create Date: 2026-12-24 11:14:31.627792
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9c432d0069fc"
down_revision: str | Sequence[str] | None = "f6a7b8c9d0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "repository_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("repository_id", sa.String(length=36), nullable=False),
        sa.Column("commit_sha", sa.String(length=64), nullable=False),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column("serialized_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "repository_id",
            "commit_sha",
            name="uq_repository_snapshots_repository_commit",
        ),
    )
    op.create_index(
        "ix_repository_snapshots_repository_created",
        "repository_snapshots",
        ["repository_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_repository_snapshots_repository_created",
        table_name="repository_snapshots",
    )
    op.drop_table("repository_snapshots")
