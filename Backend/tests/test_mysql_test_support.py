"""Unit tests for scratch MySQL URL validation, escaping, and cleanup safety."""

from __future__ import annotations

from typing import Self

import pytest

from tests.mysql_test_support import (
    MYSQL_TEST_URL_ENV,
    mysql_scratch_url,
    quote_mysql_identifier,
    reset_scratch_database,
)


class _StatementResult:
    """Minimal result stub exposing only ``scalars().all()``."""

    def __init__(self, values: list[str]) -> None:
        self._values = values

    def scalars(self) -> _StatementResult:
        return self

    def all(self) -> list[str]:
        return list(self._values)


class _FakeConnection:
    """Connection stub that records reset statements and injected failures."""

    def __init__(
        self,
        *,
        tables: tuple[str, ...] = ("jobs",),
        drop_error: Exception | None = None,
        restore_error: Exception | None = None,
    ) -> None:
        self._tables = tables
        self._drop_error = drop_error
        self._restore_error = restore_error
        self.executed: list[str] = []
        self.rollback_count = 0
        self.commit_count = 0
        self.invalidate_count = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def execute(self, statement, *args, **kwargs) -> _StatementResult:
        sql = str(statement)
        self.executed.append(sql)

        if sql == "SHOW TABLES":
            return _StatementResult(list(self._tables))
        if sql.startswith("DROP TABLE") and self._drop_error is not None:
            raise self._drop_error
        if sql == "SET FOREIGN_KEY_CHECKS=1" and self._restore_error is not None:
            raise self._restore_error
        return _StatementResult([])

    def rollback(self) -> None:
        self.rollback_count += 1

    def commit(self) -> None:
        self.commit_count += 1

    def invalidate(self) -> None:
        self.invalidate_count += 1


class _FakeEngine:
    """Engine stub that hands out one fake connection."""

    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection

    def connect(self) -> _FakeConnection:
        return self.connection


def test_reset_scratch_database_restores_fk_checks_when_drop_fails() -> None:
    drop_error = RuntimeError("drop failed")
    connection = _FakeConnection(drop_error=drop_error)
    engine = _FakeEngine(connection)

    with pytest.raises(RuntimeError) as exc_info:
        reset_scratch_database(engine)

    assert exc_info.value is drop_error
    assert connection.executed == [
        "SET FOREIGN_KEY_CHECKS=0",
        "SHOW TABLES",
        "DROP TABLE `jobs`",
        "SET FOREIGN_KEY_CHECKS=1",
    ]
    assert connection.rollback_count == 1
    assert connection.commit_count == 1
    assert connection.invalidate_count == 0
    assert not getattr(drop_error, "__notes__", [])


def test_reset_scratch_database_preserves_original_error_when_restore_fails() -> None:
    drop_error = RuntimeError("drop failed")
    restore_error = RuntimeError("restore failed")
    connection = _FakeConnection(
        drop_error=drop_error,
        restore_error=restore_error,
    )
    engine = _FakeEngine(connection)

    with pytest.raises(RuntimeError) as exc_info:
        reset_scratch_database(engine)

    assert exc_info.value is drop_error
    assert connection.executed == [
        "SET FOREIGN_KEY_CHECKS=0",
        "SHOW TABLES",
        "DROP TABLE `jobs`",
        "SET FOREIGN_KEY_CHECKS=1",
    ]
    assert connection.rollback_count == 1
    assert connection.commit_count == 0
    assert connection.invalidate_count == 1
    notes = list(getattr(drop_error, "__notes__", []))
    assert any(
        "Failed to restore FOREIGN_KEY_CHECKS=1" in note and "restore failed" in note
        for note in notes
    )


def test_reset_scratch_database_propagates_restore_error_without_drop_failure() -> None:
    restore_error = RuntimeError("restore failed")
    connection = _FakeConnection(restore_error=restore_error)
    engine = _FakeEngine(connection)

    with pytest.raises(RuntimeError) as exc_info:
        reset_scratch_database(engine)

    assert exc_info.value is restore_error
    assert connection.executed == [
        "SET FOREIGN_KEY_CHECKS=0",
        "SHOW TABLES",
        "DROP TABLE `jobs`",
        "SET FOREIGN_KEY_CHECKS=1",
    ]
    assert connection.rollback_count == 1
    assert connection.commit_count == 0
    assert connection.invalidate_count == 1


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_mysql_scratch_url_accepts_loopback_hosts(
    monkeypatch: pytest.MonkeyPatch,
    host: str,
) -> None:
    url = f"mysql+pymysql://tester:secret@{host}:3306/codevanta_enqueue_test_1"
    monkeypatch.setenv(MYSQL_TEST_URL_ENV, url)

    assert mysql_scratch_url() == url


@pytest.mark.parametrize(
    "bad_url",
    [
        "mysql+pymysql://tester:supersecret@prod-db.internal:3306/codevanta_enqueue_test_1",
        "mysql+pymysql://tester:supersecret@10.0.0.5:3306/codevanta_migration_test_1",
        "mysql+pymysql://tester:supersecret@localhost:3306/codevanta_db",
        "mysql+pymysql://tester:supersecret@localhost:3306/codevanta",
        "mysql+pymysql://tester:supersecret@localhost:3306/other_db",
        "mysql+pymysql://tester:supersecret@localhost:3306/",
        "mysql+pymysql://tester:supersecret@/codevanta_enqueue_test_1",
        "mysql+pymysql://tester:supersecret@localhost:3306/codevanta_enqueue_test_1?unix_socket=/tmp/mysql.sock",
        "not-a-valid-url",
    ],
)
def test_mysql_scratch_url_rejects_unsafe_or_malformed_urls_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch,
    bad_url: str,
) -> None:
    monkeypatch.setenv(MYSQL_TEST_URL_ENV, bad_url)

    with pytest.raises(RuntimeError) as exc_info:
        mysql_scratch_url()

    message = str(exc_info.value)
    assert "supersecret" not in message
    assert "tester:supersecret" not in message


def test_quote_mysql_identifier_escapes_embedded_backticks() -> None:
    assert quote_mysql_identifier("jobs") == "`jobs`"
    assert quote_mysql_identifier("weird`table") == "`weird``table`"
    assert quote_mysql_identifier("a``b") == "`a````b`"


@pytest.mark.parametrize(
    "bad_identifier",
    [
        "",
        "a" * 65,
        "bad\x00name",
        "bad\nname",
        "bad\rname",
    ],
)
def test_quote_mysql_identifier_rejects_invalid_identifiers(
    bad_identifier: str,
) -> None:
    with pytest.raises(ValueError):
        quote_mysql_identifier(bad_identifier)
