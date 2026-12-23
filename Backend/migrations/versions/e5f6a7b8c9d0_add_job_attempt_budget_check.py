"""add the executable job attempt-budget CHECK constraint

Revision ID: e5f6a7b8c9d0
Revises: d2e3f4a5b6c7
Create Date: 2026-12-14 00:00:00.000000

Attempt-contract contract
-------------------------
``jobs.attempts`` counts execution starts/claims already consumed, not
completed runs. ``jobs.max_attempts`` is the total starts allowed, including
the first. The constraint added here rejects:

- negative ``attempts``;
- ``max_attempts`` below 1 or above the signed 32-bit MySQL ``INT`` maximum;
- ``attempts`` greater than ``max_attempts``.

A future claiming implementation must increment ``attempts`` atomically and
must not increment again on lease/reaper recovery. This migration only adds a
constraint; it performs no data backfill or row modification.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5f6a7b8c9d0"
down_revision: str | Sequence[str] | None = "d2e3f4a5b6c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK_NAME = "ck_jobs_attempt_budget"

# Keep literal in the migration so it remains reproducible even if the
# application's lifecycle constants change later. Mirrors
# ``app.models.job._ATTEMPT_BUDGET_CHECK``.
_CHECK_EXPRESSION = (
    "(attempts >= 0"
    " AND max_attempts >= 1"
    " AND max_attempts <= 2147483647"
    " AND attempts <= max_attempts)"
)


def _is_offline() -> bool:
    return bool(op.get_context().as_sql)


def _check_constraints() -> set[str] | None:
    if _is_offline():
        return None
    return {
        constraint["name"]
        for constraint in sa.inspect(op.get_bind()).get_check_constraints("jobs")
    }


def _preflight_legacy_rows() -> None:
    """Fail clearly before DDL if legacy rows cannot satisfy the CHECK."""
    if _is_offline():
        return
    columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("jobs")
    }
    missing = {"attempts", "max_attempts"} - columns
    if missing:
        raise RuntimeError(
            "Cannot add ck_jobs_attempt_budget: jobs is missing "
            f"{sorted(missing)}. Apply c1f2a3b4d5e6 first."
        )
    invalid = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT COUNT(*) FROM jobs "
                "WHERE attempts IS NULL OR attempts < 0 "
                "OR max_attempts IS NULL OR max_attempts < 1 "
                "OR max_attempts > 2147483647 "
                "OR attempts > max_attempts"
            )
        )
        .scalar_one()
    )
    if invalid:
        raise RuntimeError(
            f"Cannot add ck_jobs_attempt_budget: {invalid} existing job row(s) "
            "violate attempts >= 0, 1 <= max_attempts <= 2147483647, or "
            "attempts <= max_attempts. Review and correct them manually; "
            "this migration never repairs or deletes data."
        )


def upgrade() -> None:
    """Add the attempt-budget CHECK, remaining idempotent on partial applies."""
    constraints = _check_constraints()
    if constraints is not None and _CHECK_NAME in constraints:
        return
    _preflight_legacy_rows()
    op.create_check_constraint(
        _CHECK_NAME,
        "jobs",
        sa.text(_CHECK_EXPRESSION),
    )


def downgrade() -> None:
    """Drop only this constraint; the lifecycle check is owned by c1f2a3b4d5e6."""
    constraints = _check_constraints()
    if constraints is not None and _CHECK_NAME not in constraints:
        return
    op.drop_constraint(_CHECK_NAME, "jobs", type_="check")
