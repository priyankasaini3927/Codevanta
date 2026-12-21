"""Shared SQL predicates for live executable-job lease ownership.

This module only constructs SQLAlchemy Core expressions. It never executes SQL,
accepts a Session, manages transactions, generates tokens, or reads a clock.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Table, and_, literal
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import BinaryExpression, ColumnElement

from app.core.job_lifecycle import JOB_KIND_EXECUTABLE, JOB_STATUS_RUNNING
from app.models.job import MYSQL_BINARY_COLLATION


class _ExactLeaseTokenMatch(BinaryExpression):
    """Core equality compiled with exact token semantics on MySQL."""

    inherit_cache = True


@compiles(_ExactLeaseTokenMatch, "mysql")
def _compile_exact_lease_token_match_mysql(
    element: _ExactLeaseTokenMatch,
    compiler: object,
    **kw: object,
) -> str:
    left = compiler.process(element.left, **kw)  # type: ignore[attr-defined]
    right = compiler.process(element.right, **kw)  # type: ignore[attr-defined]
    return (
        f"{left} COLLATE {MYSQL_BINARY_COLLATION} "
        f"= {right} COLLATE {MYSQL_BINARY_COLLATION}"
    )


@compiles(_ExactLeaseTokenMatch)
def _compile_exact_lease_token_match_default(
    element: _ExactLeaseTokenMatch,
    compiler: object,
    **kw: object,
) -> str:
    left = compiler.process(element.left, **kw)  # type: ignore[attr-defined]
    right = compiler.process(element.right, **kw)  # type: ignore[attr-defined]
    return f"{left} = {right}"


def build_live_lease_predicate(
    jobs_table: Table,
    *,
    job_id: str,
    job_type: str,
    lease_token: str,
    now: datetime,
) -> ColumnElement[bool]:
    """Build the current-row predicate for a live executable lease.

    The returned expression is suitable for a conditional Core ``UPDATE`` or a
    focused test query. It is the single source of truth for live ownership:
    executable kind and running status, the supplied job identity, the exact
    lease token, and an expiry strictly later than ``now``. A lease expiring at
    exactly ``now`` is already expired and must not match.

    ``lease_token`` is a fencing credential, so its comparison is compiled with
    ``utf8mb4_bin`` on MySQL. Other dialects keep their native exact ``=``
    comparison, which preserves SQLite compatibility.
    """
    token_column = jobs_table.c.lease_token
    exact_token_match = _ExactLeaseTokenMatch(
        token_column,
        literal(lease_token, type_=token_column.type),
        operators.custom_op("="),
        type_=Boolean(),
    )
    return and_(
        jobs_table.c.id == job_id,
        jobs_table.c.job_kind == JOB_KIND_EXECUTABLE,
        jobs_table.c.job_type == job_type,
        jobs_table.c.status == JOB_STATUS_RUNNING,
        exact_token_match,
        jobs_table.c.lease_expires_at > now,
    )


__all__ = ["build_live_lease_predicate"]
