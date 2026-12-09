
from sqlalchemy import (
    String,
    DateTime,
    ForeignKey,
    Text,
    JSON,
    func,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class VerificationRun(Base):
    __tablename__ = "verification_runs"

    __table_args__ = (
        Index(
            "ix_verification_runs_fix_started",
            "fix_id",
            "started_at"
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True
    )

    fix_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("fix_proposals.id"),
        nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False
    )

    test_summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True
    )

    test_counts: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True
    )

    logs_location: Mapped[str | None] = mapped_column(
        String(2048),
        nullable=True
    )

    failure_reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True
    )

    started_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    completed_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )
