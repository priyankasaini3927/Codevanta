"""Focused tests for the shared live lease-ownership SQL predicate."""

from __future__ import annotations

import ast
import inspect
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import (
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    create_engine,
    insert,
    select,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Connection

from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
)
from app.models.job import MYSQL_BINARY_COLLATION
from app.worker import lease_predicates as predicates_module
from app.worker.lease_predicates import build_live_lease_predicate

NOW = datetime(2026, 1, 1, 12, 0, 0)
JOB_ID = "11111111-1111-4111-8111-111111111111"
OTHER_JOB_ID = "22222222-2222-4222-8222-222222222222"
JOB_TYPE = "analysis_run"
OTHER_JOB_TYPE = "repo_snapshot_sync"
LEASE_TOKEN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_TOKEN = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
LEASE_EXPIRY = NOW + timedelta(seconds=300)


@pytest.fixture
def isolated_jobs() -> Iterator[tuple[Table, Connection]]:
    """Provide a minimal, isolated jobs table in in-memory SQLite."""
    table = Table(
        "jobs",
        MetaData(),
        Column("id", String(36), primary_key=True),
        Column("job_kind", String(20)),
        Column("job_type", String(100)),
        Column("status", String(30)),
        Column("lease_token", String(36)),
        Column("lease_expires_at", DateTime),
        Column("locked_at", DateTime, nullable=True),
        Column("locked_by", String(255), nullable=True),
        Column("worker_heartbeat_at", DateTime, nullable=True),
    )
    engine = create_engine("sqlite+pysqlite:///:memory:")
    table.create(engine)
    connection = engine.connect()
    try:
        yield table, connection
    finally:
        connection.close()
        engine.dispose()


def _insert_row(
    table: Table,
    connection: Connection,
    *,
    overrides: dict[str, object] | None = None,
) -> None:
    values: dict[str, object] = {
        "id": JOB_ID,
        "job_kind": JOB_KIND_EXECUTABLE,
        "job_type": JOB_TYPE,
        "status": JOB_STATUS_RUNNING,
        "lease_token": LEASE_TOKEN,
        "lease_expires_at": LEASE_EXPIRY,
        "locked_at": None,
        "locked_by": None,
        "worker_heartbeat_at": None,
    }
    if overrides:
        values.update(overrides)
    connection.execute(insert(table).values(**values))
    connection.commit()


def _matches(
    table: Table,
    connection: Connection,
    *,
    row_overrides: dict[str, object] | None = None,
    supplied_overrides: dict[str, object] | None = None,
) -> bool:
    _insert_row(table, connection, overrides=row_overrides)

    values: dict[str, object] = {
        "job_id": JOB_ID,
        "job_type": JOB_TYPE,
        "lease_token": LEASE_TOKEN,
        "now": NOW,
    }
    if supplied_overrides:
        values.update(supplied_overrides)

    predicate = build_live_lease_predicate(table, **values)  # type: ignore[arg-type]
    return (
        connection.execute(select(table.c.id).where(predicate)).scalar_one_or_none()
        is not None
    )


def test_predicate_contains_every_ownership_condition() -> None:
    table = Table(
        "jobs",
        MetaData(),
        Column("id", String(36)),
        Column("job_kind", String(20)),
        Column("job_type", String(100)),
        Column("status", String(30)),
        Column("lease_token", String(36)),
        Column("lease_expires_at", DateTime),
        Column("locked_at", DateTime),
        Column("locked_by", String(255)),
        Column("worker_heartbeat_at", DateTime),
    )
    predicate = build_live_lease_predicate(
        table,
        job_id=JOB_ID,
        job_type=JOB_TYPE,
        lease_token=LEASE_TOKEN,
        now=NOW,
    )
    sql = str(predicate.compile(compile_kwargs={"literal_binds": True})).lower()

    assert f"jobs.id = '{JOB_ID}'" in sql
    assert f"jobs.job_kind = '{JOB_KIND_EXECUTABLE}'" in sql
    assert f"jobs.job_type = '{JOB_TYPE}'" in sql
    assert f"jobs.status = '{JOB_STATUS_RUNNING}'" in sql
    assert f"jobs.lease_token = '{LEASE_TOKEN}'" in sql
    assert "jobs.lease_expires_at >" in sql

    for legacy_field in ("locked_at", "locked_by", "worker_heartbeat_at"):
        assert legacy_field not in sql
    assert "for update" not in sql
    assert "skip locked" not in sql


def test_mysql_compilation_enforces_exact_lease_token_match() -> None:
    table = Table(
        "jobs",
        MetaData(),
        Column("id", String(36)),
        Column("job_kind", String(20)),
        Column("job_type", String(100)),
        Column("status", String(30)),
        Column("lease_token", String(36)),
        Column("lease_expires_at", DateTime),
        Column("locked_at", DateTime),
        Column("locked_by", String(255)),
        Column("worker_heartbeat_at", DateTime),
    )
    predicate = build_live_lease_predicate(
        table,
        job_id=JOB_ID,
        job_type=JOB_TYPE,
        lease_token=LEASE_TOKEN,
        now=NOW,
    )
    sql = str(
        predicate.compile(
            dialect=mysql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()

    assert (
        f"jobs.lease_token collate {MYSQL_BINARY_COLLATION} "
        f"= '{LEASE_TOKEN}' collate {MYSQL_BINARY_COLLATION}"
    ) in sql
    assert f"jobs.id = '{JOB_ID}'" in sql
    assert f"jobs.job_kind = '{JOB_KIND_EXECUTABLE}'" in sql
    assert f"jobs.job_type = '{JOB_TYPE}'" in sql
    assert f"jobs.status = '{JOB_STATUS_RUNNING}'" in sql
    assert "jobs.lease_expires_at >" in sql
    for legacy_field in ("locked_at", "locked_by", "worker_heartbeat_at"):
        assert legacy_field not in sql


def test_live_lease_is_accepted(isolated_jobs: tuple[Table, Connection]) -> None:
    table, connection = isolated_jobs

    assert _matches(table, connection)


@pytest.mark.parametrize(
    "row_overrides",
    [
        {"id": OTHER_JOB_ID},
        {"job_kind": JOB_KIND_MARKER},
        {"job_type": OTHER_JOB_TYPE},
        {"status": JOB_STATUS_QUEUED},
        {"lease_token": OTHER_TOKEN},
        {"lease_expires_at": NOW},
    ],
)
def test_each_ownership_condition_independently_prevents_match(
    isolated_jobs: tuple[Table, Connection],
    row_overrides: dict[str, object],
) -> None:
    table, connection = isolated_jobs

    assert not _matches(table, connection, row_overrides=row_overrides)


def test_expired_lease_is_rejected(
    isolated_jobs: tuple[Table, Connection],
) -> None:
    table, connection = isolated_jobs

    assert not _matches(
        table,
        connection,
        row_overrides={"lease_expires_at": NOW - timedelta(seconds=1)},
    )


def test_lease_expiring_exactly_at_now_is_rejected(
    isolated_jobs: tuple[Table, Connection],
) -> None:
    table, connection = isolated_jobs

    assert not _matches(
        table,
        connection,
        row_overrides={"lease_expires_at": NOW},
    )


def test_marker_job_cannot_match(
    isolated_jobs: tuple[Table, Connection],
) -> None:
    table, connection = isolated_jobs

    assert not _matches(
        table,
        connection,
        row_overrides={
            "job_kind": JOB_KIND_MARKER,
            "job_type": "github_webhook_delivery",
            "status": JOB_STATUS_COMPLETED,
        },
    )


@pytest.mark.parametrize(
    ("row_overrides", "supplied_overrides"),
    [
        ({"job_type": OTHER_JOB_TYPE}, None),
        (None, {"job_type": OTHER_JOB_TYPE}),
        ({"lease_token": OTHER_TOKEN}, None),
        (None, {"lease_token": OTHER_TOKEN}),
    ],
)
def test_wrong_job_types_and_tokens_cannot_match(
    isolated_jobs: tuple[Table, Connection],
    row_overrides: dict[str, object] | None,
    supplied_overrides: dict[str, object] | None,
) -> None:
    table, connection = isolated_jobs

    assert not _matches(
        table,
        connection,
        row_overrides=row_overrides,
        supplied_overrides=supplied_overrides,
    )


@pytest.mark.parametrize(
    ("row_overrides", "supplied_overrides"),
    [
        ({"lease_token": LEASE_TOKEN.upper()}, None),
        (None, {"lease_token": LEASE_TOKEN.upper()}),
    ],
)
def test_differently_cased_lease_tokens_cannot_establish_ownership(
    isolated_jobs: tuple[Table, Connection],
    row_overrides: dict[str, object],
    supplied_overrides: dict[str, object],
) -> None:
    table, connection = isolated_jobs

    assert not _matches(
        table,
        connection,
        row_overrides=row_overrides,
        supplied_overrides=supplied_overrides,
    )


def test_legacy_lock_fields_do_not_establish_ownership(
    isolated_jobs: tuple[Table, Connection],
) -> None:
    table, connection = isolated_jobs

    assert not _matches(
        table,
        connection,
        row_overrides={
            "lease_token": OTHER_TOKEN,
            "lease_expires_at": NOW - timedelta(seconds=1),
            "locked_at": LEASE_EXPIRY,
            "locked_by": "worker-01",
            "worker_heartbeat_at": LEASE_EXPIRY,
        },
    )


def test_builder_is_pure_and_has_no_session_parameter() -> None:
    parameters = inspect.signature(build_live_lease_predicate).parameters
    assert set(parameters) == {
        "jobs_table",
        "job_id",
        "job_type",
        "lease_token",
        "now",
    }

    source = Path(predicates_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported == {"__future__", "datetime", "sqlalchemy", "app"}

    forbidden_calls = {
        "close",
        "commit",
        "execute",
        "flush",
        "rollback",
        "uuid4",
        "uuid5",
    }
    called: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            called.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            called.add(node.func.attr)
    assert not called & forbidden_calls
