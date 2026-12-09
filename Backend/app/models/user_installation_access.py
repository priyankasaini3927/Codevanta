from sqlalchemy import String, DateTime, ForeignKey, func, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class UserInstallationAccess(Base):
    __tablename__ = "user_installation_access"

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "installation_id",
            name="uq_user_installation_access"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id"),
        nullable=False
    )

    installation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("github_installations.id"),
        nullable=False
    )

    access_role: Mapped[str] = mapped_column(
        String(50),
        nullable=False
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )