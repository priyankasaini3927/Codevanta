"""add durable repository snapshots

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-24 00:00:00.000000

Creates the immutable, commit-pinned ``repository_snapshots`` table with a
surrogate UUID primary key, a unique ``(repository_id, commit_sha)`` identity
with binary ``commit_sha`` collation and a parent-compatible ``repository_id``
collation on live MySQL, portable ``LENGTH`` checks, a native JSON column, a
non-cascading repository foreign key, and a UTC ``created_at`` default. No
existing tables or ``jobs`` columns are altered.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7b8c9d0e1f2"
down_revision: str | Sequence[str] | None = "f6a7b8c9d0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MYSQL_BINARY_COLLATION = "utf8mb4_bin"


def _is_mysql() -> bool:
    return op.get_context().dialect.name in {"mysql", "mariadb"}


def _repository_id_collation() -> str | None:
    """Return the live MySQL collation required by the repositories.id foreign key.

    MySQL refuses (error 3780) a foreign key whose referencing and referenced
    string columns have different collations. ``repositories.id`` was created
    with the database default (``utf8mb4_0900_ai_ci`` on MySQL 8.0,
    ``utf8mb4_unicode_ci`` on older servers). On live MySQL, introspect that
    parent collation so the ``ON DELETE RESTRICT`` foreign key is valid without
    altering unrelated tables. In offline SQL generation (and in the ORM model),
    ``repository_id`` specifies no collation and inherits the database default,
    consistent with ``app/models/repository.py``. ``commit_sha`` keeps
    ``utf8mb4_bin`` for case-sensitive SHA comparisons, and canonical lowercase
    UUID validation in the store keeps every valid identity pair exact.
    """
    if not _is_mysql() or op.get_context().as_sql:
        return None
    return (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT COLLATION_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'repositories' AND COLUMN_NAME = 'id'"
            )
        )
        .scalar()
    )


def _mysql_string(length: int, collation: str | None = None):
    if _is_mysql() and collation is not None:
        return sa.String(length=length, collation=collation)
    return sa.String(length=length)


def upgrade() -> None:
    """Create the commit-pinned repository snapshot table."""

    op.create_table(
        "repository_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "repository_id",
            _mysql_string(36, _repository_id_collation()),
            nullable=False,
        ),
        sa.Column(
            "commit_sha", _mysql_string(64, _MYSQL_BINARY_COLLATION), nullable=False
        ),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name="fk_repository_snapshots_repository_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_repository_snapshots"),
        sa.UniqueConstraint(
            "repository_id",
            "commit_sha",
            name="uq_repository_snapshots_identity",
        ),
        # LENGTH is portable across MySQL and SQLite; SQLite lacks CHAR_LENGTH.
        # Canonical UUID/SHA identifiers are ASCII on both dialects.
        sa.CheckConstraint(
            "LENGTH(repository_id) = 36",
            name="ck_repository_snapshots_repository_id_length",
        ),
        sa.CheckConstraint(
            "LENGTH(commit_sha) IN (40, 64)",
            name="ck_repository_snapshots_commit_sha_length",
        ),
    )


def downgrade() -> None:
    """Drop the repository snapshot table."""

    op.drop_table("repository_snapshots")
