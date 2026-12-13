
from sqlalchemy import BigInteger, String, DateTime, Integer, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class GitHubInstallation(Base):
    __tablename__ = "github_installations"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True
    )

    installation_id: Mapped[int] = mapped_column(
        BigInteger,
        unique=True,
        nullable=False
    )

    account_login: Mapped[str] = mapped_column(
        String(255),
        nullable=False
    )

    account_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False
    )

    # Durable installation lifecycle. `deleted_at` is set by a completed
    # `installation.deleted` webhook and is cleared only by a setup callback
    # whose provider verification is newer than that deletion.
    deleted_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )
    # Tracks temporary GitHub App suspension independently of deletion.
    # Suspension preserves ownership but prevents repository operations.
    suspended_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    # Set when a previously deleted installation is reactivated by a verified
    # reinstall. Kept as history after later deletions.
    reinstalled_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    # Monotonic lifecycle generation, bumped on deletion and reactivation.
    # Setup captures this before provider verification and compares it under
    # the installation row lock to detect verification that went stale.
    lifecycle_version: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )
