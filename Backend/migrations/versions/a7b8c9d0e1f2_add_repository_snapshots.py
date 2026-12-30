
"""harden existing repository snapshots schema

Revision ID: a7b8c9d0e1f2
Revises: 9c432d0069fc
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7b8c9d0e1f2"
down_revision: str | Sequence[str] | None = "9c432d0069fc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MYSQL_BINARY_COLLATION = "utf8mb4_bin"


def upgrade() -> None:
    """Update the original snapshot table to the current schema."""

    op.drop_column(
        "repository_snapshots",
        "serialized_size_bytes",
    )

    op.alter_column(
        "repository_snapshots",
        "commit_sha",
        existing_type=sa.String(64),
        type_=sa.String(64, collation=_MYSQL_BINARY_COLLATION),
        existing_nullable=False,
    )

    op.drop_constraint(
        "uq_repository_snapshots_repository_commit",
        "repository_snapshots",
        type_="unique",
    )

    op.create_unique_constraint(
        "uq_repository_snapshots_identity",
        "repository_snapshots",
        ["repository_id", "commit_sha"],
    )

    op.drop_constraint(
        "repository_snapshots_ibfk_1",
        "repository_snapshots",
        type_="foreignkey",
    )

    op.create_foreign_key(
        "fk_repository_snapshots_repository_id",
        "repository_snapshots",
        "repositories",
        ["repository_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.create_check_constraint(
        "ck_repository_snapshots_repository_id_length",
        "repository_snapshots",
        "LENGTH(repository_id) = 36",
    )

    op.create_check_constraint(
        "ck_repository_snapshots_commit_sha_length",
        "repository_snapshots",
        "LENGTH(commit_sha) IN (40, 64)",
    )


def downgrade() -> None:
    """Restore the previous snapshot schema."""

    op.drop_constraint(
        "ck_repository_snapshots_commit_sha_length",
        "repository_snapshots",
        type_="check",
    )

    op.drop_constraint(
        "ck_repository_snapshots_repository_id_length",
        "repository_snapshots",
        type_="check",
    )

    op.drop_constraint(
        "fk_repository_snapshots_repository_id",
        "repository_snapshots",
        type_="foreignkey",
    )

    op.drop_constraint(
        "uq_repository_snapshots_identity",
        "repository_snapshots",
        type_="unique",
    )

    op.create_unique_constraint(
        "uq_repository_snapshots_repository_commit",
        "repository_snapshots",
        ["repository_id", "commit_sha"],
    )

    op.create_foreign_key(
        "repository_snapshots_ibfk_1",
        "repository_snapshots",
        "repositories",
        ["repository_id"],
        ["id"],
    )

    op.alter_column(
        "repository_snapshots",
        "commit_sha",
        existing_type=sa.String(64, collation=_MYSQL_BINARY_COLLATION),
        type_=sa.String(64),
        existing_nullable=False,
    )

    op.add_column(
        "repository_snapshots",
        sa.Column(
            "serialized_size_bytes",
            sa.BigInteger(),
            nullable=True,
        ),
    )
