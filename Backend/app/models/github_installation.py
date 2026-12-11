
from sqlalchemy import BigInteger, String, DateTime, func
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

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )
