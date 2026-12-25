"""UTC session-contract tests for database connection setup.

Always-on tests verify helper wiring without connecting to a database. The
opt-in MySQL tests use an isolated scratch database and verify pooled session
state plus real ``NOW()``/``UTC_TIMESTAMP()`` and SQLAlchemy default behaviour.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import (
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    create_engine,
    event,
    func,
    text,
)
from sqlalchemy.engine import Engine

from app.database.connection import (
    MYSQL_UTC_TIME_ZONE,
    create_configured_engine,
    register_mysql_utc,
    set_mysql_session_utc,
)
from tests.mysql_test_support import create_scratch_engine, mysql_scratch_url

BACKEND_DIR = Path(__file__).resolve().parents[1]


class _FakeCursor:
    def __init__(self) -> None:
        self.executed: list[str] = []
        self.closed = False

    def execute(self, statement: str) -> None:
        self.executed.append(statement)

    def close(self) -> None:
        self.closed = True


class _FakeConnection:
    def __init__(self) -> None:
        self.cursor_obj = _FakeCursor()

    def cursor(self) -> _FakeCursor:
        return self.cursor_obj


def test_mysql_connect_helper_sets_utc_session_time_zone() -> None:
    connection = _FakeConnection()

    set_mysql_session_utc(connection, None)

    assert connection.cursor_obj.executed == [
        f"SET time_zone = '{MYSQL_UTC_TIME_ZONE}'"
    ]
    assert connection.cursor_obj.closed is True


def test_non_mysql_engines_are_not_configured() -> None:
    engine = create_engine("sqlite://")
    try:
        assert register_mysql_utc(engine) is False
        assert not event.contains(engine, "connect", set_mysql_session_utc)
    finally:
        engine.dispose()


def test_mysql_registration_is_idempotent() -> None:
    from app.database import connection as connection_module

    engine = create_configured_engine(
        "mysql+pymysql://scratch_user:scratch_pass@localhost:3306/scratch"
    )
    try:
        assert event.contains(engine, "connect", set_mysql_session_utc)
        # A second registration must be a no-op, not a second listener that
        # would execute SET time_zone twice on every pooled connection.
        with patch.object(
            connection_module.event,
            "listen",
            wraps=connection_module.event.listen,
        ) as listen_mock:
            assert register_mysql_utc(engine) is True
            assert listen_mock.call_count == 0
    finally:
        engine.dispose()


def test_runtime_engine_uses_the_shared_factory() -> None:
    from app.database import connection as connection_module

    assert isinstance(connection_module.engine, Engine)
    assert event.contains(connection_module.engine, "connect", set_mysql_session_utc)


def test_alembic_engine_uses_the_shared_factory() -> None:
    env_source = (BACKEND_DIR / "migrations" / "env.py").read_text(encoding="utf-8")
    assert "create_configured_engine" in env_source
    assert "engine_from_config" not in env_source


def test_mysql_sessions_use_utc_for_now_and_onupdate_defaults() -> None:
    """MySQL NOW() must agree with UTC_TIMESTAMP() on every pooled connect."""
    engine = create_scratch_engine(mysql_scratch_url(), pool_size=2, max_overflow=0)
    try:
        with engine.connect() as first, engine.connect() as second:
            assert first.connection.dbapi_connection is not (
                second.connection.dbapi_connection
            )
            for connection in (first, second):
                time_zone, now, utc_now = connection.execute(
                    text("SELECT @@session.time_zone, NOW(), UTC_TIMESTAMP()")
                ).one()
                assert time_zone == MYSQL_UTC_TIME_ZONE
                assert isinstance(now, datetime) and isinstance(utc_now, datetime)
                assert abs((now - utc_now).total_seconds()) <= 5

        # A recycled connection must receive the same listener configuration.
        engine.dispose()
        with engine.connect() as recycled:
            time_zone, now, utc_now = recycled.execute(
                text("SELECT @@session.time_zone, NOW(), UTC_TIMESTAMP()")
            ).one()
            assert time_zone == MYSQL_UTC_TIME_ZONE
            assert abs((now - utc_now).total_seconds()) <= 5
    finally:
        engine.dispose()


def test_sqlalchemy_now_and_onupdate_use_utc_in_mysql() -> None:
    """Server defaults and onupdate values must stay in naive UTC."""
    engine = create_scratch_engine(mysql_scratch_url())
    metadata = MetaData()
    table = Table(
        f"utc_probe_{uuid4().hex}",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("value", String(20), nullable=False),
        Column("created_at", DateTime, server_default=func.now(), nullable=False),
        Column(
            "updated_at",
            DateTime,
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        ),
    )
    try:
        metadata.create_all(engine)
        row_id = str(uuid4())
        with engine.begin() as connection:
            connection.execute(table.insert().values(id=row_id, value="before"))
            created_at, updated_at, utc_now = connection.execute(
                text(
                    "SELECT created_at, updated_at, UTC_TIMESTAMP() "
                    f"FROM `{table.name}` WHERE id = :id"
                ),
                {"id": row_id},
            ).one()
            assert created_at.tzinfo is None and updated_at.tzinfo is None
            assert abs((created_at - utc_now).total_seconds()) <= 5
            assert abs((updated_at - utc_now).total_seconds()) <= 5

            connection.execute(
                table.update().where(table.c.id == row_id).values(value="after")
            )
            updated_at, utc_now = connection.execute(
                text(
                    "SELECT updated_at, UTC_TIMESTAMP() "
                    f"FROM `{table.name}` WHERE id = :id"
                ),
                {"id": row_id},
            ).one()
            assert updated_at.tzinfo is None
            assert abs((updated_at - utc_now).total_seconds()) <= 5
    finally:
        metadata.drop_all(engine)
        engine.dispose()
