"""add installation lifecycle state

Revision ID: b7c9e1f4a2d8
Revises: a4d9e65c3b21
Create Date: 2026-12-12 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b7c9e1f4a2d8"
down_revision: Union[str, Sequence[str], None] = "a4d9e65c3b21"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add durable deleted/reinstalled state and a lifecycle generation."""
    op.add_column(
        "github_installations",
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "github_installations",
        sa.Column("reinstalled_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "github_installations",
        sa.Column(
            "lifecycle_version",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "github_installations",
        sa.Column("suspended_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    """Remove lifecycle state."""
    op.drop_column("github_installations", "suspended_at")
    op.drop_column("github_installations", "lifecycle_version")
    op.drop_column("github_installations", "reinstalled_at")
    op.drop_column("github_installations", "deleted_at")