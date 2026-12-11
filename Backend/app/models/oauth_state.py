
from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class OAuthState(Base):
    __tablename__ = "oauth_states"

    __table_args__ = (
        Index("ix_oauth_states_expires_at", "expires_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True
    )

    state_hash: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False
    )

    pkce_verifier_encrypted: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True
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
