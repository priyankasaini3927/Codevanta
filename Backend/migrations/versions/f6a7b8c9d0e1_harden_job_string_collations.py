"""harden job string comparisons with a binary collation

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-14 00:00:00.000000

This additive migration changes the MySQL collation of four ``jobs`` string
columns from the conventional ``utf8mb4_unicode_ci`` to ``utf8mb4_bin``:

- ``idempotency_key``: the unique index becomes case-sensitive, so keys that
  differ only by case are distinct operations.
- ``job_kind``, ``job_type``, ``status``: the existing lifecycle CHECK uses
  ``=`` and ``IN``, which are case-insensitive under a CI collation. A binary
  collation makes those comparisons agree with the Python validators.

No rows are inserted, updated, or deleted. An online preflight refuses an
upgrade if existing lifecycle values contain uppercase characters, and refuses
a downgrade if idempotency keys would collide under the legacy case-insensitive
collation. Those rows need a manual decision rather than silent repair.
Non-MySQL dialects are left alone.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: str | Sequence[str] | None = "e5f6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BINARY_COLLATION = "utf8mb4_bin"
_LEGACY_COLLATION = "utf8mb4_unicode_ci"

_COLUMNS = {
    "idempotency_key": (255, True),
    "job_kind": (20, False),
    "job_type": (100, False),
    "status": (30, False),
}
_LIFECYCLE_COLUMNS = ("job_kind", "job_type", "status")


def _is_offline() -> bool:
    return bool(op.get_context().as_sql)


def _is_mysql() -> bool:
    return op.get_context().dialect.name in {"mysql", "mariadb"}


def _columns() -> dict[str, dict] | None:
    if _is_offline():
        return None
    return {
        column["name"]: column
        for column in sa.inspect(op.get_bind()).get_columns("jobs")
    }


def _preflight_uppercase_lifecycle_values() -> None:
    if _is_offline():
        return
    columns = _columns() or {}
    missing = [name for name in _LIFECYCLE_COLUMNS if name not in columns]
    if missing:
        raise RuntimeError(
            "Cannot harden job string collations: jobs is missing "
            f"{missing}. Apply the lifecycle foundation migrations first."
        )
    invalid = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT COUNT(*) FROM jobs "
                "WHERE BINARY job_kind <> LOWER(job_kind) "
                "OR BINARY job_type <> LOWER(job_type) "
                "OR BINARY status <> LOWER(status)"
            )
        )
        .scalar_one()
    )
    if invalid:
        raise RuntimeError(
            f"Cannot harden job string collations: {invalid} existing job row(s) "
            "contain uppercase lifecycle values. Review them manually; this "
            "migration never repairs or deletes data."
        )


def _preflight_downgrade_collisions() -> None:
    """Refuse a downgrade that would make distinct keys collide.

    At head, ``idempotency_key`` is unique under a binary collation, so keys
    differing only by case (or by other characters the legacy collation treats
    as equivalent) are legal. Restoring ``utf8mb4_unicode_ci`` makes them
    compare equal and can break the existing unique index. The check groups by
    the *target* collation, which mirrors exactly what the index would enforce
    after the ALTER. No row is modified.
    """
    if _is_offline():
        return
    columns = _columns() or {}
    key_column = columns.get("idempotency_key")
    if key_column is None:
        raise RuntimeError(
            "Cannot restore job string collations: jobs.idempotency_key is "
            "missing. Apply the earlier job migrations first."
        )

    # Group with the collation being restored so every equivalence class that
    # the unique index would reject is detected, not just ASCII case variants.
    collisions = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT COUNT(*) FROM ("
                " SELECT 1 FROM jobs"
                " WHERE idempotency_key IS NOT NULL"
                f" GROUP BY idempotency_key COLLATE {_LEGACY_COLLATION}"
                " HAVING COUNT(*) > 1"
                ") AS colliding_keys"
            )
        )
        .scalar_one()
    )
    if collisions:
        raise RuntimeError(
            f"Cannot restore job string collations: {collisions} idempotency_key "
            f"group(s) would collide under {_LEGACY_COLLATION}. Review or remove "
            "the duplicate keys manually; this migration never repairs or "
            "deletes data."
        )


def _alter_collation(column: str, length: int, nullable: bool, collation: str) -> None:
    op.alter_column(
        "jobs",
        column,
        existing_type=sa.String(length=length),
        type_=sa.String(length=length, collation=collation),
        existing_nullable=nullable,
        nullable=nullable,
    )


def _apply(collation: str) -> None:
    columns = _columns()
    for name, (length, nullable) in _COLUMNS.items():
        if columns is not None:
            current = columns.get(name)
            if current is None:
                raise RuntimeError(
                    f"Cannot alter jobs.{name}: column does not exist. "
                    "Apply the earlier job migrations first."
                )
            current_collation = str(current.get("collation") or "").lower()
            if current_collation == collation:
                continue
        _alter_collation(name, length, nullable, collation)


def upgrade() -> None:
    """Switch MySQL job string columns to exact binary comparison semantics."""
    if not _is_mysql():
        return
    _preflight_uppercase_lifecycle_values()
    _apply(_BINARY_COLLATION)


def downgrade() -> None:
    """Restore the conventional case-insensitive collation on MySQL."""
    if not _is_mysql():
        return
    _preflight_downgrade_collisions()
    _apply(_LEGACY_COLLATION)
