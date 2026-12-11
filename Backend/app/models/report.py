
from sqlalchemy import (
    String,
    DateTime,
    ForeignKey,
    Text,
    Integer,
    Numeric,
    func,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class Report(Base):
    __tablename__ = "reports"

    __table_args__ = (
        Index(
            "ix_reports_repository_generated",
            "repository_id",
            "generated_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    repository_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("repositories.id"),
        nullable=False,
    )

    health_score: Mapped[float] = mapped_column(
        Numeric(5, 2),
        nullable=False,
    )

    total_findings: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    resolved_findings: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    summary: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    generated_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False,
    )
