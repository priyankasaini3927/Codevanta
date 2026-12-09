
from sqlalchemy import (
    String,
    DateTime,
    ForeignKey,
    Text,
    Integer,
    func,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class Finding(Base):
    __tablename__ = "findings"

    __table_args__ = (
        Index("ix_findings_analysis_severity", "analysis_id", "severity"),
        Index("ix_findings_repository_fingerprint", "repository_id", "fingerprint"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    analysis_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("analysis_runs.id"),
        nullable=False
    )

    repository_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("repositories.id"),
        nullable=False
    )

    rule_id: Mapped[str] = mapped_column(String(100), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(30), nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    file_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    line_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False)

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )