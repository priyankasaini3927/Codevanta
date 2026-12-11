
from sqlalchemy import (
    String,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    func,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class Repository(Base):
    __tablename__ = "repositories"

    __table_args__ = (
        Index(
            "ix_repositories_installation_active",
            "installation_id",
            "is_active"
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True
    )

    installation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("github_installations.id"),
        nullable=False
    )

    github_repo_id: Mapped[int] = mapped_column(
        BigInteger,
        unique=True,
        nullable=False
    )

    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False
    )

    full_name: Mapped[str] = mapped_column(
        String(512),
        nullable=False
    )

    repo_url: Mapped[str] = mapped_column(
        String(2048),
        nullable=False
    )

    default_branch: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True
    )

    language: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False
    )

    last_analyzed_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )
