
from sqlalchemy import (
    String,
    DateTime,
    ForeignKey,
    Text,
    func,
    Index,
)
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class FixProposal(Base):
    __tablename__ = "fix_proposals"

    __table_args__ = (
        Index(
            "ix_fix_proposals_finding_created",
            "finding_id",
            "created_at"
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True
    )

    finding_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("findings.id"),
        nullable=False
    )

    generated_by: Mapped[str] = mapped_column(
        String(50),
        nullable=False
    )

    explanation: Mapped[str] = mapped_column(
        Text,
        nullable=False
    )

    proposed_patch: Mapped[str] = mapped_column(
        LONGTEXT,
        nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False
    )

    approved_by: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id"),
        nullable=True
    )

    approved_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    rejected_by: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id"),
        nullable=True
    )

    rejected_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    patch_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True
    )

    source_commit_sha: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )
