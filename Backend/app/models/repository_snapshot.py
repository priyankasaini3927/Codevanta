"""Durable, commit-pinned repository snapshot persistence."""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# Only commit_sha needs MySQL's binary collation, so hexadecimal SHA identity
# comparisons are case-sensitive. repository_id inherits the database default
# collation to match the repositories.id foreign-key parent.
_MYSQL_BINARY_COLLATION = "utf8mb4_bin"


def _binary_string(length: int):
    return String(length).with_variant(
        String(length, collation=_MYSQL_BINARY_COLLATION),
        "mysql",
    )


class RepositorySnapshot(Base):
    """One immutable snapshot for an exact (repository_id, commit_sha) pair."""

    __tablename__ = "repository_snapshots"

    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_repository_snapshots"),
        UniqueConstraint(
            "repository_id",
            "commit_sha",
            name="uq_repository_snapshots_identity",
        ),
        CheckConstraint(
            "LENGTH(repository_id) = 36",
            name="ck_repository_snapshots_repository_id_length",
        ),
        CheckConstraint(
            "LENGTH(commit_sha) IN (40, 64)",
            name="ck_repository_snapshots_commit_sha_length",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    repository_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "repositories.id",
            name="fk_repository_snapshots_repository_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )

    commit_sha: Mapped[str] = mapped_column(
        _binary_string(64),
        nullable=False,
    )

    snapshot_json: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False,
    )


__all__ = ["RepositorySnapshot"]
