"""Safety helpers for opt-in MySQL integration tests.

Every helper refuses the project database, requires an explicitly isolated
scratch database name, and only accepts a loopback host. These tests drop every
table in the target database, so a remote/shared server is never a valid
target. The URL is never logged or included in assertion text.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

MYSQL_TEST_URL_ENV = "CODEVANTA_TEST_MYSQL_URL"
BACKEND_DIR = Path(__file__).resolve().parents[1]

# Only throw-away databases with these prefixes may be touched.
ALLOWED_DATABASE_PREFIXES = (
    "codevanta_enqueue_test_",
    "codevanta_migration_test_",
)
FORBIDDEN_DATABASES = frozenset({"codevanta_db", "codevanta"})

# Destructive scratch tests may only reach a loopback server. Allowing a
# remote host would let a scratch-named database on a shared/production server
# pass validation and then have all of its tables dropped.
ALLOWED_TEST_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def quote_mysql_identifier(identifier: str) -> str:
    """Validate and backtick-quote a MySQL identifier, escaping embedded backticks."""
    if not isinstance(identifier, str) or not identifier or len(identifier) > 64:
        raise ValueError(
            "MySQL identifier must be a non-empty string up to 64 characters."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in identifier):
        raise ValueError("MySQL identifier contains invalid control characters.")
    escaped = identifier.replace("`", "``")
    return f"`{escaped}`"


def mysql_scratch_url(*, allowed_prefixes=ALLOWED_DATABASE_PREFIXES) -> str:
    """Return a validated scratch URL, or skip when none was configured."""
    raw = os.environ.get(MYSQL_TEST_URL_ENV)
    if not raw:
        pytest.skip(
            f"{MYSQL_TEST_URL_ENV} is not set; real MySQL behaviour remains "
            "unverified by this run."
        )
    try:
        url = make_url(raw)
    except SQLAlchemyError as exc:
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} is not a valid database URL."
        ) from exc

    if url.get_backend_name() != "mysql":
        pytest.skip(f"{MYSQL_TEST_URL_ENV} is not a MySQL URL")

    if "unix_socket" in url.query:
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} must not use unix_socket; use an approved loopback host."
        )

    raw_host = url.host
    normalized_host = (raw_host or "").strip().lower()
    if normalized_host.startswith("[") and normalized_host.endswith("]"):
        normalized_host = normalized_host[1:-1]
    if not normalized_host or normalized_host not in ALLOWED_TEST_HOSTS:
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} must target an explicitly approved loopback host "
            f"({sorted(ALLOWED_TEST_HOSTS)})."
        )

    if not url.database:
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} must name an isolated scratch database."
        )
    try:
        quote_mysql_identifier(url.database)
    except ValueError as exc:
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} contains an invalid database identifier."
        ) from exc

    database = url.database.lower()
    if database in FORBIDDEN_DATABASES:
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} must never target a project database."
        )
    if not any(database.startswith(prefix) for prefix in allowed_prefixes):
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} must use an isolated scratch database name "
            f"starting with one of {list(allowed_prefixes)}."
        )
    return raw


def create_scratch_engine(url: str, **kwargs):
    """Create a scratch engine with the shared UTC-session listener."""
    # Imported lazily so the helper module can be collected without requiring
    # application settings for unrelated tests.
    from app.database.connection import create_configured_engine

    return create_configured_engine(url, **kwargs)


def reset_scratch_database(engine) -> None:
    """Drop all tables in the already-validated scratch database."""
    original_error: BaseException | None = None
    with engine.connect() as connection:
        connection.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        try:
            for table in connection.execute(text("SHOW TABLES")).scalars().all():
                quoted_table = quote_mysql_identifier(table)
                connection.execute(text(f"DROP TABLE {quoted_table}"))
        except BaseException as exc:
            original_error = exc
            raise
        finally:
            try:
                # A failed statement can deactivate the SQLAlchemy transaction,
                # so clear that state before restoring the session variable.
                connection.rollback()
                connection.execute(text("SET FOREIGN_KEY_CHECKS=1"))
                connection.commit()
            except BaseException as restore_error:
                invalidation_error: BaseException | None = None
                try:
                    connection.invalidate()
                except Exception as exc:  # noqa: BLE001
                    invalidation_error = exc

                if original_error is None:
                    if invalidation_error is not None:
                        restore_error.add_note(
                            f"Connection invalidation also failed: {invalidation_error}"
                        )
                    raise

                message = f"Failed to restore FOREIGN_KEY_CHECKS=1: {restore_error}"
                if invalidation_error is not None:
                    message += (
                        f"; connection invalidation also failed: {invalidation_error}"
                    )
                original_error.add_note(message)


def run_alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def assert_alembic_ok(result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 0, (
        f"alembic failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
