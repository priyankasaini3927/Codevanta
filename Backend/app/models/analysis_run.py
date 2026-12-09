
from sqlalchemy import (
    String,
    DateTime,
    ForeignKey,
    Text,
    func,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"

    __table_args__ = (
        Index(
            "ix_analysis_runs_repository_started",
            "repository_id",
            "started_at"
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True
    )

    repository_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("repositories.id"),
        nullable=False
    )

    commit_sha: Mapped[str] = mapped_column(
        String(64),
        nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False
    )

    trigger_type: Mapped[str] = mapped_column(
        String(30),
        nullable=False
    )

    started_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    completed_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )
