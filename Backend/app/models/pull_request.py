
from sqlalchemy import (
    String,
    BigInteger,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class PullRequest(Base):
    __tablename__ = "pull_requests"

    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "github_pr_number",
            name="uq_repository_github_pr",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    fix_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("fix_proposals.id"),
        nullable=False,
    )

    repository_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("repositories.id"),
        nullable=False,
    )

    github_pr_number: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    github_pr_node_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    pr_url: Mapped[str] = mapped_column(
        String(2048),
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False,
    )
