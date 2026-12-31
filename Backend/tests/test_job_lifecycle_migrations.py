"""Regression tests for the job lifecycle migrations.

The offline DDL tests always run and verify the generated MySQL statements.
The integration test only runs when ``CODEVANTA_TEST_MYSQL_URL`` points at a
throw-away MySQL 8.0 scratch database; it refuses to run against the project's
``codevanta_db`` database. SQLite is deliberately not used as a substitute for
MySQL DDL/constraint evidence.
"""

import importlib
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.job_lifecycle import MAX_ATTEMPTS
from tests.mysql_test_support import (
    assert_alembic_ok,
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
    run_alembic,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"

PREVIOUS = "b7c9e1f4a2d8"  # add installation lifecycle state
EXPAND = "c1f2a3b4d5e6"  # add job lifecycle foundation fields
CONTRACT = "d2e3f4a5b6c7"  # drop job_kind temporary default
ATTEMPT_CHECK = "e5f6a7b8c9d0"  # add job attempt-budget CHECK
COLLATION = "f6a7b8c9d0e1"  # binary collation for keys/state columns
SNAPSHOTS_INITIAL = "9c432d0069fc"  # initial immutable repository snapshots
SNAPSHOTS = "a7b8c9d0e1f2"  # durable repository snapshots
ANALYSIS_JOB_ID = "c9d0e1f2a3b4"  # nullable unique analysis_runs.job_id
HEAD = ANALYSIS_JOB_ID
MIGRATION_DB_PREFIX = "codevanta_migration_test_"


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
    assert script.get_heads() == [HEAD]

    expand = script.get_revision(EXPAND)
    contract = script.get_revision(CONTRACT)
    attempt_check = script.get_revision(ATTEMPT_CHECK)
    collation = script.get_revision(COLLATION)
    snapshots_initial = script.get_revision(SNAPSHOTS_INITIAL)
    snapshots = script.get_revision(SNAPSHOTS)
    analysis_job_id = script.get_revision(ANALYSIS_JOB_ID)
    assert all(
        revision is not None
        for revision in (
            expand,
            contract,
            attempt_check,
            collation,
            snapshots_initial,
            snapshots,
            analysis_job_id,
        )
    )
    assert expand.down_revision == PREVIOUS
    assert contract.down_revision == EXPAND
    assert attempt_check.down_revision == CONTRACT
    assert collation.down_revision == ATTEMPT_CHECK
    assert snapshots_initial.down_revision == COLLATION
    assert snapshots.down_revision == SNAPSHOTS_INITIAL
    assert analysis_job_id.down_revision == SNAPSHOTS
    # Single-parent chain: no merge/branch revisions were introduced.
    assert isinstance(expand.down_revision, str)
    assert isinstance(contract.down_revision, str)
    assert isinstance(attempt_check.down_revision, str)
    assert isinstance(collation.down_revision, str)
    assert isinstance(snapshots_initial.down_revision, str)
    assert isinstance(snapshots.down_revision, str)
    assert isinstance(analysis_job_id.down_revision, str)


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
    assert (
        "status IN ('cancelled', 'exhausted', 'failed', 'queued', 'running', 'succeeded')"
        in sql
    )


def test_contract_migration_drops_the_temporary_default() -> None:
    sql = _offline_sql("upgrade", f"{PREVIOUS}:{CONTRACT}")

    assert "ALTER TABLE jobs ALTER COLUMN job_kind DROP DEFAULT" in sql
    # NOT NULL must remain; only the default is removed.
    assert "MODIFY job_kind" not in sql


def test_attempt_budget_check_is_added_and_dropped() -> None:
    upgrade_sql = _offline_sql("upgrade", f"{PREVIOUS}:{HEAD}")

    assert "ALTER TABLE jobs ADD CONSTRAINT ck_jobs_attempt_budget CHECK" in upgrade_sql
    assert "attempts >= 0" in upgrade_sql
    assert "max_attempts >= 1" in upgrade_sql
    assert "max_attempts <= 2147483647" in upgrade_sql
    assert "attempts <= max_attempts" in upgrade_sql

    downgrade_sql = _offline_sql("downgrade", f"{HEAD}:{PREVIOUS}")
    assert "ALTER TABLE jobs DROP CHECK ck_jobs_attempt_budget" in downgrade_sql
    # The attempt-budget check is dropped before the lifecycle check/columns.
    assert downgrade_sql.index(
        "DROP CHECK ck_jobs_attempt_budget"
    ) < downgrade_sql.index("DROP CHECK ck_jobs_kind_type_status")


def test_binary_collation_ddl_is_generated_for_job_strings() -> None:
    upgrade_sql = _offline_sql("upgrade", f"{PREVIOUS}:{HEAD}")

    for column, length, nullability in (
        ("idempotency_key", 255, "NULL"),
        ("job_kind", 20, "NOT NULL"),
        ("job_type", 100, "NOT NULL"),
        ("status", 30, "NOT NULL"),
    ):
        assert (
            f"ALTER TABLE jobs MODIFY {column} VARCHAR({length}) "
            f"COLLATE utf8mb4_bin {nullability}"
        ) in upgrade_sql

    downgrade_sql = _offline_sql("downgrade", f"{HEAD}:{ATTEMPT_CHECK}")
    for column, length, nullability in (
        ("idempotency_key", 255, "NULL"),
        ("job_kind", 20, "NOT NULL"),
        ("job_type", 100, "NOT NULL"),
        ("status", 30, "NOT NULL"),
    ):
        assert (
            f"ALTER TABLE jobs MODIFY {column} VARCHAR({length}) "
            f"COLLATE utf8mb4_unicode_ci {nullability}"
        ) in downgrade_sql


def test_repository_snapshots_migration_ddl_is_generated() -> None:
    upgrade_sql = _offline_sql("upgrade", f"{COLLATION}:{SNAPSHOTS}")

    assert "CREATE TABLE repository_snapshots" in upgrade_sql
    assert "id VARCHAR(36) NOT NULL" in upgrade_sql
    assert "repository_id VARCHAR(36) NOT NULL" in upgrade_sql
    assert "commit_sha VARCHAR(64) COLLATE utf8mb4_bin NOT NULL" in upgrade_sql
    assert "snapshot_json JSON NOT NULL" in upgrade_sql
    assert "created_at DATETIME NOT NULL DEFAULT (now())" in upgrade_sql
    assert "CONSTRAINT pk_repository_snapshots PRIMARY KEY (id)" in upgrade_sql
    assert (
        "CONSTRAINT fk_repository_snapshots_repository_id "
        "FOREIGN KEY(repository_id) REFERENCES repositories (id) ON DELETE RESTRICT"
        in upgrade_sql
    )
    assert (
        "CONSTRAINT uq_repository_snapshots_identity "
        "UNIQUE (repository_id, commit_sha)" in upgrade_sql
    )
    assert (
        "CONSTRAINT ck_repository_snapshots_repository_id_length "
        "CHECK (LENGTH(repository_id) = 36)" in upgrade_sql
    )
    assert (
        "CONSTRAINT ck_repository_snapshots_commit_sha_length "
        "CHECK (LENGTH(commit_sha) IN (40, 64))" in upgrade_sql
    )
    assert "UPDATE alembic_version SET version_num='a7b8c9d0e1f2'" in upgrade_sql

    downgrade_sql = _offline_sql("downgrade", f"{SNAPSHOTS}:{COLLATION}")
    assert "DROP TABLE repository_snapshots" in downgrade_sql
    assert "UPDATE alembic_version SET version_num='f6a7b8c9d0e1'" in downgrade_sql


def test_downgrade_sql_drops_constraint_then_columns() -> None:
    sql = _offline_sql("downgrade", f"{HEAD}:{PREVIOUS}")

    assert "ALTER TABLE jobs ALTER COLUMN job_kind SET DEFAULT 'marker'" in sql
    assert "DROP CHECK ck_jobs_attempt_budget" in sql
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


def test_e5_preflight_checks_max_attempts_upper_bound_and_agrees_with_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-7: e5 preflight validates max_attempts <= 2147483647 and matches CHECK."""
    e5_mod = importlib.import_module(
        "migrations.versions.e5f6a7b8c9d0_add_job_attempt_budget_check"
    )
    assert f"max_attempts <= {MAX_ATTEMPTS}" in e5_mod._CHECK_EXPRESSION

    executed_sql: list[str] = []
    fake_bind = MagicMock()
    fake_bind.execute.side_effect = lambda stmt: (
        executed_sql.append(str(stmt)) or MagicMock(scalar_one=lambda: 1)
    )

    monkeypatch.setattr(e5_mod.op, "get_context", lambda: SimpleNamespace(as_sql=False))
    monkeypatch.setattr(e5_mod.op, "get_bind", lambda: fake_bind)
    monkeypatch.setattr(
        e5_mod.sa,
        "inspect",
        lambda _bind: SimpleNamespace(
            get_columns=lambda _tbl: [
                {"name": "attempts"},
                {"name": "max_attempts"},
            ]
        ),
    )

    with pytest.raises(RuntimeError, match="max_attempts <= 2147483647"):
        e5_mod._preflight_legacy_rows()

    assert len(executed_sql) == 1
    assert f"max_attempts > {MAX_ATTEMPTS}" in executed_sql[0]


def test_f6_downgrade_preflight_blocks_collisions_before_alter_and_allows_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-2: f6 downgrade checks target-collation collisions before any ALTER."""
    f6_mod = importlib.import_module(
        "migrations.versions.f6a7b8c9d0e1_harden_job_string_collations"
    )

    altered_columns: list[str] = []
    executed_sql: list[str] = []

    fake_context = SimpleNamespace(
        as_sql=False,
        dialect=SimpleNamespace(name="mysql"),
    )
    fake_columns = [
        {"name": "idempotency_key", "collation": "utf8mb4_bin"},
        {"name": "job_kind", "collation": "utf8mb4_bin"},
        {"name": "job_type", "collation": "utf8mb4_bin"},
        {"name": "status", "collation": "utf8mb4_bin"},
    ]

    monkeypatch.setattr(f6_mod.op, "get_context", lambda: fake_context)
    monkeypatch.setattr(
        f6_mod.op,
        "alter_column",
        lambda _tbl, col, **_kw: altered_columns.append(col),
    )
    monkeypatch.setattr(
        f6_mod.sa,
        "inspect",
        lambda _bind: SimpleNamespace(get_columns=lambda _tbl: fake_columns),
    )

    # 1. Collision path: must fail before any alter_column is called.
    collision_bind = MagicMock()
    collision_bind.execute.side_effect = lambda stmt: (
        executed_sql.append(str(stmt)) or MagicMock(scalar_one=lambda: 1)
    )
    monkeypatch.setattr(f6_mod.op, "get_bind", lambda: collision_bind)

    with pytest.raises(RuntimeError, match="would collide under utf8mb4_unicode_ci"):
        f6_mod.downgrade()

    assert altered_columns == []
    assert "COLLATE utf8mb4_unicode_ci" in executed_sql[0]

    # 2. No-collision path: restores utf8mb4_unicode_ci on all four columns.
    clean_bind = MagicMock()
    clean_bind.execute.return_value = MagicMock(scalar_one=lambda: 0)
    monkeypatch.setattr(f6_mod.op, "get_bind", lambda: clean_bind)

    f6_mod.downgrade()
    assert altered_columns == ["idempotency_key", "job_kind", "job_type", "status"]


# --- opt-in: isolated MySQL 8.0 integration ---


def _migration_scratch_url() -> str:
    return mysql_scratch_url(allowed_prefixes=(MIGRATION_DB_PREFIX,))


def _column_info(engine, name: str):
    return {column["name"]: column for column in inspect(engine).get_columns("jobs")}[
        name
    ]


_LEGACY_INSERT = text(
    "INSERT INTO jobs "
    "(id, job_type, payload, status, available_at, idempotency_key) "
    "VALUES (:id, :job_type, '{}', 'completed', '2026-12-14 00:00:00', :key)"
)


def test_mysql_expand_contract_and_downgrade_guard() -> None:
    url = _migration_scratch_url()
    engine = create_scratch_engine(url)
    now = "2026-12-14 00:00:00"
    try:
        reset_scratch_database(engine)
        with engine.connect() as connection:
            assert connection.execute(text("SHOW TABLES")).scalars().all() == []

        # 1. Migrate to the pre-Phase-1 revision and seed legacy marker rows.
        assert_alembic_ok(run_alembic(url, "upgrade", PREVIOUS))
        with engine.begin() as connection:
            connection.execute(
                _LEGACY_INSERT,
                {
                    "id": "legacy-webhook",
                    "job_type": "github_webhook_delivery",
                    "key": "k1",
                },
            )
            connection.execute(
                _LEGACY_INSERT,
                {
                    "id": "legacy-claim",
                    "job_type": "github_installation_claim",
                    "key": "k2",
                },
            )

        # 2. Expand: existing rows are classified as marker without a
        #    nullable/backfill/NOT NULL window.
        assert_alembic_ok(run_alembic(url, "upgrade", EXPAND))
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
                {
                    "id": "legacy-during-expand",
                    "job_type": "github_webhook_delivery",
                    "key": "k3",
                },
            )
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT job_kind FROM jobs WHERE id='legacy-during-expand'")
                ).scalar_one()
                == "marker"
            )

        # 4. Contract: the temporary default is removed but NOT NULL remains,
        #    the attempt-budget CHECK is present, and f6 binary collations are
        #    applied in information_schema.COLUMNS at head (F-5).
        assert_alembic_ok(run_alembic(url, "upgrade", HEAD))
        job_kind = _column_info(engine, "job_kind")
        assert job_kind["nullable"] is False
        assert job_kind["default"] is None

        with engine.connect() as connection:
            collation_rows = dict(
                connection.execute(
                    text(
                        "SELECT COLUMN_NAME, COLLATION_NAME "
                        "FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() "
                        "AND TABLE_NAME = 'jobs' "
                        "AND COLUMN_NAME IN ('idempotency_key', 'job_kind', 'job_type', 'status')"
                    )
                ).all()
            )
        assert collation_rows == {
            "idempotency_key": "utf8mb4_bin",
            "job_kind": "utf8mb4_bin",
            "job_type": "utf8mb4_bin",
            "status": "utf8mb4_bin",
        }

        with (
            pytest.raises((IntegrityError, OperationalError)),
            engine.begin() as connection,
        ):
            connection.execute(
                _LEGACY_INSERT,
                {
                    "id": "no-kind-after-contract",
                    "job_type": "github_webhook_delivery",
                    "key": "k4",
                },
            )
        with pytest.raises(IntegrityError), engine.begin() as connection:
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
            with (
                pytest.raises((IntegrityError, OperationalError)),
                engine.begin() as connection,
            ):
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

        # MySQL enforces the attempt-budget CHECK. The signed INT upper bound
        # is proven separately with a BIGINT probe: writing 2147483648 to the
        # real INT column would only prove integer overflow, not the CHECK.
        for invalid_attempts, invalid_max in (
            (-1, 3),
            (2, 1),
            (0, 0),
        ):
            with (
                pytest.raises((IntegrityError, OperationalError)),
                engine.begin() as connection,
            ):
                connection.execute(
                    text(
                        "INSERT INTO jobs "
                        "(id, job_kind, job_type, payload, status, available_at, "
                        "attempts, max_attempts, idempotency_key) "
                        "VALUES (:id, 'executable', 'repo_snapshot_sync', '{}', "
                        "'queued', :now, :attempts, :max_attempts, :key)"
                    ),
                    {
                        "id": f"bad-budget-{invalid_attempts}-{invalid_max}",
                        "now": now,
                        "attempts": invalid_attempts,
                        "max_attempts": invalid_max,
                        "key": f"bad-budget-{invalid_attempts}-{invalid_max}",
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
        refused = run_alembic(url, "downgrade", PREVIOUS)
        assert refused.returncode != 0
        assert "Refusing to downgrade" in (refused.stdout + refused.stderr)

        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT job_kind FROM jobs WHERE id='executable-1'")
                ).scalar_one()
                == "executable"
            )
            assert "job_kind" in {
                column["name"] for column in inspect(engine).get_columns("jobs")
            }

        # 7. With no executable rows, the downgrade drops the added fields.
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM jobs WHERE job_kind = 'executable'"))
        assert_alembic_ok(run_alembic(url, "downgrade", PREVIOUS))
        remaining = {column["name"] for column in inspect(engine).get_columns("jobs")}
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
    url = _migration_scratch_url()
    engine = create_scratch_engine(url)
    try:
        reset_scratch_database(engine)
        with engine.connect() as connection:
            assert connection.execute(text("SHOW TABLES")).scalars().all() == []

        assert_alembic_ok(run_alembic(url, "upgrade", PREVIOUS))

        # Simulate the earlier unsafe upgrade stopping after ADD COLUMN and
        # before its backfill/NOT NULL steps, with a row inserted meanwhile.
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE jobs ADD COLUMN job_kind VARCHAR(20)"))
            connection.execute(
                _LEGACY_INSERT,
                {
                    "id": "partial-row",
                    "job_type": "github_webhook_delivery",
                    "key": "p1",
                },
            )

        job_kind = _column_info(engine, "job_kind")
        assert job_kind["nullable"] is True
        assert job_kind["default"] is None

        assert_alembic_ok(run_alembic(url, "upgrade", EXPAND))

        job_kind = _column_info(engine, "job_kind")
        assert job_kind["nullable"] is False
        assert "marker" in str(job_kind["default"])
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT job_kind FROM jobs WHERE id='partial-row'")
                ).scalar_one()
                == "marker"
            )
        assert "ck_jobs_kind_type_status" in {
            constraint["name"]
            for constraint in inspect(engine).get_check_constraints("jobs")
        }
    finally:
        engine.dispose()


def test_mysql_bigint_probe_proves_check_upper_bound() -> None:
    """Prove the CHECK bound without relying on MySQL INT overflow."""
    url = _migration_scratch_url()
    engine = create_scratch_engine(url)
    try:
        reset_scratch_database(engine)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE job_attempt_budget_probe ("
                    "id INT PRIMARY KEY, "
                    "attempts BIGINT NOT NULL, "
                    "max_attempts BIGINT NOT NULL, "
                    "CONSTRAINT ck_jobs_attempt_budget CHECK ("
                    "attempts >= 0 AND max_attempts >= 1 "
                    "AND max_attempts <= 2147483647 "
                    "AND attempts <= max_attempts)"
                    ")"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO job_attempt_budget_probe "
                    "(id, attempts, max_attempts) VALUES (1, 0, 2147483647)"
                )
            )

        with (
            pytest.raises((IntegrityError, OperationalError)) as exc_info,
            engine.begin() as connection,
        ):
            connection.execute(
                text(
                    "INSERT INTO job_attempt_budget_probe "
                    "(id, attempts, max_attempts) VALUES (2, 0, 2147483648)"
                )
            )
        assert getattr(exc_info.value.orig, "args", (None,))[0] == 3819

        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT COUNT(*) FROM job_attempt_budget_probe")
                ).scalar_one()
                == 1
            )
    finally:
        engine.dispose()


def test_mysql_attempt_budget_preflight_refuses_invalid_legacy_rows() -> None:
    """Invalid legacy data fails with an actionable error and is not repaired."""
    url = _migration_scratch_url()
    engine = create_scratch_engine(url)
    try:
        reset_scratch_database(engine)
        assert_alembic_ok(run_alembic(url, "upgrade", CONTRACT))
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO jobs "
                    "(id, job_kind, job_type, payload, status, available_at, "
                    "attempts, max_attempts, idempotency_key) "
                    "VALUES ('invalid-legacy', 'executable', 'repo_snapshot_sync', "
                    "'{}', 'queued', '2026-12-14 00:00:00', -1, 3, 'invalid-legacy')"
                )
            )

        refused = run_alembic(url, "upgrade", ATTEMPT_CHECK)
        assert refused.returncode != 0
        combined = refused.stdout + refused.stderr
        assert "ck_jobs_attempt_budget" in combined
        assert "violate attempts >= 0" in combined
        assert "never repairs or deletes data" in combined

        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                == CONTRACT
            )
            assert connection.execute(
                text(
                    "SELECT attempts, max_attempts FROM jobs "
                    "WHERE id = 'invalid-legacy'"
                )
            ).one() == (-1, 3)
    finally:
        engine.dispose()


def test_mysql_f6_downgrade_collision_guard_and_clean_downgrade() -> None:
    """F-2 / F-5: real MySQL verifies f6 downgrade collision guard and collation restore."""
    url = _migration_scratch_url()
    engine = create_scratch_engine(url)
    now = "2026-12-14 00:00:00"
    try:
        reset_scratch_database(engine)
        assert_alembic_ok(run_alembic(url, "upgrade", HEAD))

        with engine.begin() as connection:
            for row_id, key in (
                ("coll-lower", "repo-snapshot:collide"),
                ("coll-upper", "repo-snapshot:COLLIDE"),
            ):
                connection.execute(
                    text(
                        "INSERT INTO jobs "
                        "(id, job_kind, job_type, payload, status, available_at, idempotency_key) "
                        "VALUES (:id, 'executable', 'repo_snapshot_sync', '{}', 'queued', :now, :key)"
                    ),
                    {"id": row_id, "now": now, "key": key},
                )

        refused = run_alembic(url, "downgrade", ATTEMPT_CHECK)
        assert refused.returncode != 0
        assert "would collide under utf8mb4_unicode_ci" in (
            refused.stdout + refused.stderr
        )

        with engine.begin() as connection:
            connection.execute(text("DELETE FROM jobs WHERE id = 'coll-upper'"))

        assert_alembic_ok(run_alembic(url, "downgrade", ATTEMPT_CHECK))
        with engine.connect() as connection:
            collation_rows = dict(
                connection.execute(
                    text(
                        "SELECT COLUMN_NAME, COLLATION_NAME "
                        "FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() "
                        "AND TABLE_NAME = 'jobs' "
                        "AND COLUMN_NAME IN ('idempotency_key', 'job_kind', 'job_type', 'status')"
                    )
                ).all()
            )
        assert collation_rows == {
            "idempotency_key": "utf8mb4_unicode_ci",
            "job_kind": "utf8mb4_unicode_ci",
            "job_type": "utf8mb4_unicode_ci",
            "status": "utf8mb4_unicode_ci",
        }
    finally:
        engine.dispose()
