
from sqlalchemy import String, DateTime, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class OAuthState(Base):
    __tablename__ = "oauth_states"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True
    )

    state_hash: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False
    )

    user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id"),
        nullable=True
    )

    expires_at: Mapped[DateTime] = mapped_column(
        DateTime,
        nullable=False
    )

    consumed_at: Mapped[DateTime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False
    )