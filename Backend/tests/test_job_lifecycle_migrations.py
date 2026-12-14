"""Regression tests for the job lifecycle migrations.

The offline DDL tests always run and verify the generated MySQL statements.
The integration test only runs when ``CODEVANTA_TEST_MYSQL_URL`` points at a
throw-away MySQL 8.0 scratch database; it refuses to run against the project's
``codevanta_db`` database. SQLite is deliberately not used as a substitute for
MySQL DDL/constraint evidence.
"""

import os
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"

PREVIOUS = "b7c9e1f4a2d8"  # add installation lifecycle state
EXPAND = "c1f2a3b4d5e6"  # add job lifecycle foundation fields
CONTRACT = "d2e3f4a5b6c7"  # drop job_kind temporary default

MYSQL_TEST_URL_ENV = "CODEVANTA_TEST_MYSQL_URL"


def _alembic_config() -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    return config


def _offline_sql(direction: str, revision_range: str) -> str:
    config = _alembic_config()
    output = StringIO()
    with redirect_stdout(output):
        if direction == "upgrade":
            command.upgrade(config, revision_range, sql=True)
        else:
            command.downgrade(config, revision_range, sql=True)
    return output.getvalue()


# --- always-on: history and generated MySQL DDL ---


def test_migration_history_remains_linear() -> None:
    script = ScriptDirectory.from_config(_alembic_config())
    assert script.get_heads() == [CONTRACT]

    expand = script.get_revision(EXPAND)
    contract = script.get_revision(CONTRACT)
    assert expand is not None and contract is not None
    assert expand.down_revision == PREVIOUS
    assert contract.down_revision == EXPAND
    # Single-parent chain: no merge/branch revisions were introduced.
    assert isinstance(contract.down_revision, str)
    assert isinstance(expand.down_revision, str)


def test_expand_migration_uses_atomic_default_backfill() -> None:
    sql = _offline_sql("upgrade", f"{PREVIOUS}:{CONTRACT}")

    assert (
        "ALTER TABLE jobs ADD COLUMN job_kind VARCHAR(20) "
        "NOT NULL DEFAULT 'marker'" in sql
    )
    # The expand step must not expose a nullable window or a separate UPDATE.
    assert "ADD COLUMN job_kind VARCHAR(20);" not in sql
    assert "UPDATE jobs SET job_kind" not in sql
    assert "MODIFY job_kind" not in sql

    assert "ADD CONSTRAINT ck_jobs_kind_type_status CHECK" in sql
    assert "job_kind = 'marker'" in sql
    assert "job_kind = 'executable'" in sql
    assert "status IN ('cancelled', 'exhausted', 'failed', 'queued', 'running', 'succeeded')" in sql


def test_contract_migration_drops_the_temporary_default() -> None:
    sql = _offline_sql("upgrade", f"{PREVIOUS}:{CONTRACT}")

    assert "ALTER TABLE jobs ALTER COLUMN job_kind DROP DEFAULT" in sql
    # NOT NULL must remain; only the default is removed.
    assert "MODIFY job_kind" not in sql


def test_downgrade_sql_drops_constraint_then_columns() -> None:
    sql = _offline_sql("downgrade", f"{CONTRACT}:{PREVIOUS}")

    assert "ALTER TABLE jobs ALTER COLUMN job_kind SET DEFAULT 'marker'" in sql
    check_position = sql.index("DROP CHECK ck_jobs_kind_type_status")
    job_kind_position = sql.index("DROP COLUMN job_kind")
    assert check_position < job_kind_position
    for column in (
        "error_code",
        "correlation_id",
        "worker_heartbeat_at",
        "started_at",
        "lease_token",
        "lease_expires_at",
        "job_kind",
    ):
        assert f"DROP COLUMN {column}" in sql


# --- opt-in: isolated MySQL 8.0 integration ---


def _sqlalchemy_url() -> str:
    raw = os.environ.get(MYSQL_TEST_URL_ENV)
    if not raw:
        pytest.skip(
            f"{MYSQL_TEST_URL_ENV} is not set; MySQL migration behaviour remains "
            "unverified by this run."
        )
    url = make_url(raw)
    if url.get_backend_name() != "mysql":
        pytest.skip(f"{MYSQL_TEST_URL_ENV} is not a MySQL URL")
    if not url.database or url.database in {"codevanta_db", "codevanta"}:
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} must point at an isolated scratch database, "
            "never the project database."
        )
    if not url.database.startswith("codevanta_migration_test_"):
        raise RuntimeError(
            f"{MYSQL_TEST_URL_ENV} must use a database name starting with "
            "'codevanta_migration_test_' so destructive test setup cannot "
            "target a real database."
        )
    return raw


def _reset_scratch_database(engine) -> None:
    """Drop all tables in the isolated scratch database for test isolation."""
    with engine.begin() as connection:
        connection.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for table in connection.execute(text("SHOW TABLES")).scalars().all():
            connection.execute(text(f"DROP TABLE `{table}`"))
        connection.execute(text("SET FOREIGN_KEY_CHECKS=1"))


def _run_alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _assert_alembic_ok(result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 0, (
        f"alembic failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def _column_info(engine, name: str):
    return {
        column["name"]: column
        for column in inspect(engine).get_columns("jobs")
    }[name]


_LEGACY_INSERT = text(
    "INSERT INTO jobs "
    "(id, job_type, payload, status, available_at, idempotency_key) "
    "VALUES (:id, :job_type, '{}', 'completed', '2026-12-14 00:00:00', :key)"
)


def test_mysql_expand_contract_and_downgrade_guard() -> None:
    url = _sqlalchemy_url()
    engine = create_engine(url)
    now = "2026-12-14 00:00:00"
    try:
        _reset_scratch_database(engine)
        with engine.connect() as connection:
            assert connection.execute(text("SHOW TABLES")).scalars().all() == []

        # 1. Migrate to the pre-Phase-1 revision and seed legacy marker rows.
        _assert_alembic_ok(_run_alembic(url, "upgrade", PREVIOUS))
        with engine.begin() as connection:
            connection.execute(
                _LEGACY_INSERT,
                {"id": "legacy-webhook", "job_type": "github_webhook_delivery", "key": "k1"},
            )
            connection.execute(
                _LEGACY_INSERT,
                {"id": "legacy-claim", "job_type": "github_installation_claim", "key": "k2"},
            )

        # 2. Expand: existing rows are classified as marker without a
        #    nullable/backfill/NOT NULL window.
        _assert_alembic_ok(_run_alembic(url, "upgrade", EXPAND))
        with engine.connect() as connection:
            rows = connection.execute(
                text("SELECT id, job_kind FROM jobs ORDER BY id")
            ).all()
        assert rows == [("legacy-claim", "marker"), ("legacy-webhook", "marker")]

        job_kind = _column_info(engine, "job_kind")
        assert job_kind["nullable"] is False
        assert "marker" in str(job_kind["default"])

        # 3. A pre-Phase-1 writer can still insert during the compatibility
        #    window and receives the conservative marker classification.
        with engine.begin() as connection:
            connection.execute(
                _LEGACY_INSERT,
                {"id": "legacy-during-expand", "job_type": "github_webhook_delivery", "key": "k3"},
            )
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT job_kind FROM jobs WHERE id='legacy-during-expand'")
            ).scalar_one() == "marker"

        # 4. Contract: the temporary default is removed but NOT NULL remains.
        _assert_alembic_ok(_run_alembic(url, "upgrade", CONTRACT))
        job_kind = _column_info(engine, "job_kind")
        assert job_kind["nullable"] is False
        assert job_kind["default"] is None

        with pytest.raises((IntegrityError, OperationalError)):
            with engine.begin() as connection:
                connection.execute(
                    _LEGACY_INSERT,
                    {"id": "no-kind-after-contract", "job_type": "github_webhook_delivery", "key": "k4"},
                )
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO jobs "
                        "(id, job_kind, job_type, payload, status, available_at, idempotency_key) "
                        "VALUES ('null-kind', NULL, 'github_webhook_delivery', '{}', "
                        "'completed', :now, 'k5')"
                    ),
                    {"now": now},
                )

        # 5. MySQL enforces the kind/type/status CHECK.
        for invalid in (
            ("marker-running", "marker", "github_webhook_delivery", "running"),
            ("exec-marker-type", "executable", "github_webhook_delivery", "queued"),
            ("unknown-kind", "unknown", "github_webhook_delivery", "completed"),
        ):
            with pytest.raises((IntegrityError, OperationalError)):
                with engine.begin() as connection:
                    connection.execute(
                        text(
                            "INSERT INTO jobs "
                            "(id, job_kind, job_type, payload, status, available_at, idempotency_key) "
                            "VALUES (:id, :kind, :job_type, '{}', :status, :now, :key)"
                        ),
                        {
                            "id": invalid[0],
                            "kind": invalid[1],
                            "job_type": invalid[2],
                            "status": invalid[3],
                            "now": now,
                            "key": invalid[0],
                        },
                    )

        # 6. Downgrade must refuse before dropping executable classification.
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO jobs "
                    "(id, job_kind, job_type, payload, status, available_at, idempotency_key) "
                    "VALUES ('executable-1', 'executable', 'repo_snapshot_sync', '{}', "
                    "'queued', :now, 'executable-1')"
                ),
                {"now": now},
            )
        refused = _run_alembic(url, "downgrade", PREVIOUS)
        assert refused.returncode != 0
        assert "Refusing to downgrade" in (refused.stdout + refused.stderr)

        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT job_kind FROM jobs WHERE id='executable-1'")
            ).scalar_one() == "executable"
            assert "job_kind" in {
                column["name"] for column in inspect(engine).get_columns("jobs")
            }

        # 7. With no executable rows, the downgrade drops the added fields.
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM jobs WHERE job_kind = 'executable'"))
        _assert_alembic_ok(_run_alembic(url, "downgrade", PREVIOUS))
        remaining = {
            column["name"] for column in inspect(engine).get_columns("jobs")
        }
        for column in (
            "job_kind",
            "lease_expires_at",
            "lease_token",
            "started_at",
            "worker_heartbeat_at",
            "correlation_id",
            "error_code",
        ):
            assert column not in remaining
    finally:
        engine.dispose()


def test_mysql_expand_recovers_from_partial_nullable_state() -> None:
    """A partially applied legacy migration can be safely re-run."""
    url = _sqlalchemy_url()
    engine = create_engine(url)
    try:
        _reset_scratch_database(engine)
        with engine.connect() as connection:
            assert connection.execute(text("SHOW TABLES")).scalars().all() == []

        _assert_alembic_ok(_run_alembic(url, "upgrade", PREVIOUS))

        # Simulate the earlier unsafe upgrade stopping after ADD COLUMN and
        # before its backfill/NOT NULL steps, with a row inserted meanwhile.
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE jobs ADD COLUMN job_kind VARCHAR(20)"))
            connection.execute(
                _LEGACY_INSERT,
                {"id": "partial-row", "job_type": "github_webhook_delivery", "key": "p1"},
            )

        job_kind = _column_info(engine, "job_kind")
        assert job_kind["nullable"] is True
        assert job_kind["default"] is None

        _assert_alembic_ok(_run_alembic(url, "upgrade", EXPAND))

        job_kind = _column_info(engine, "job_kind")
        assert job_kind["nullable"] is False
        assert "marker" in str(job_kind["default"])
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT job_kind FROM jobs WHERE id='partial-row'")
            ).scalar_one() == "marker"
        assert "ck_jobs_kind_type_status" in {
            constraint["name"]
            for constraint in inspect(engine).get_check_constraints("jobs")
        }
    finally:
        engine.dispose()
