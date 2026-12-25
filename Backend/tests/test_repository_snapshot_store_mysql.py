"""Opt-in real-MySQL tests for P4 repository snapshot persistence.

Run with ``CODEVANTA_TEST_MYSQL_URL`` pointing at an isolated loopback scratch
database whose name starts with one of the approved scratch prefixes in
``tests.mysql_test_support``. Those helpers refuse project databases and
remote hosts.
"""

from __future__ import annotations

import threading

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.models.repository_snapshot import RepositorySnapshot
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    RepositorySourceFile,
    SkippedRepositoryFile,
)
from app.services.analysis_input_service import validate_snapshot_accounting
from app.services.repository_snapshot_store import (
    RepositorySnapshotTooLargeError,
    get,
    save_if_absent,
)
from tests.mysql_test_support import (
    assert_alembic_ok,
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
    run_alembic,
)

REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
INSTALLATION_ID = "22222222-2222-2222-2222-222222222222"
COMMIT_SHA = "a" * 40


def _source_file(content: str, commit_sha: str = COMMIT_SHA) -> RepositorySourceFile:
    return RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=42,
        repository_name="repo",
        commit_sha=commit_sha,
        file_path="sample.py",
        file_name="sample.py",
        file_extension=".py",
        detected_language="python",
        file_size=len(content.encode("utf-8")),
        source_content=content,
        directory_hierarchy=[],
    )


def _make_snapshot(
    *,
    files: list[RepositorySourceFile] | None = None,
    skipped: list[SkippedRepositoryFile] | None = None,
    commit_sha: str = COMMIT_SHA,
) -> RepositoryCodeSnapshot:
    selected_files = files or []
    skipped_files = skipped or []
    return RepositoryCodeSnapshot(
        repository_id=REPOSITORY_ID,
        github_repo_id=42,
        repository_name="repo",
        repository_full_name="org/repo",
        commit_sha=commit_sha,
        files=selected_files,
        skipped_files=skipped_files,
        total_tree_entries=len(selected_files) + len(skipped_files),
        selected_file_count=len(selected_files) + len(skipped_files),
        retrieved_file_count=len(selected_files),
    )


@pytest.fixture
def mysql_snapshot_engine():
    url = mysql_scratch_url()
    engine = create_scratch_engine(url)
    reset_scratch_database(engine)
    assert_alembic_ok(run_alembic(url, "upgrade", "head"))
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO github_installations "
                "(id, installation_id, account_login, account_type) "
                "VALUES (:id, 99, 'org', 'Organization')"
            ),
            {"id": INSTALLATION_ID},
        )
        connection.execute(
            text(
                "INSERT INTO repositories "
                "(id, installation_id, github_repo_id, name, full_name, repo_url, is_active) "
                "VALUES (:id, :installation_id, 42, 'repo', 'org/repo', "
                "'https://github.com/org/repo', 1)"
            ),
            {"id": REPOSITORY_ID, "installation_id": INSTALLATION_ID},
        )
    try:
        yield engine
    finally:
        engine.dispose()


def test_mysql_snapshot_schema_collations_fk_and_checks(mysql_snapshot_engine) -> None:
    with mysql_snapshot_engine.connect() as connection:
        collations = {
            row[0]: row[1]
            for row in connection.execute(
                text(
                    "SELECT COLUMN_NAME, COLLATION_NAME FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'repository_snapshots'"
                )
            )
        }
        parent_collation = connection.execute(
            text(
                "SELECT COLLATION_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'repositories' "
                "AND COLUMN_NAME = 'id'"
            )
        ).scalar_one()
        # MySQL requires the FK column's collation to match repositories.id;
        # commit_sha keeps the contract's binary collation for exact SHA identity.
        assert collations["repository_id"] == parent_collation
        assert collations["commit_sha"] == "utf8mb4_bin"

        pk_rows = connection.execute(
            text(
                "SELECT COLUMN_NAME, ORDINAL_POSITION "
                "FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'repository_snapshots' "
                "AND CONSTRAINT_NAME = 'PRIMARY' "
                "ORDER BY ORDINAL_POSITION"
            )
        ).all()
        assert [(row[0], row[1]) for row in pk_rows] == [("id", 1)]

        pk_constraint_rows = (
            connection.execute(
                text(
                    "SELECT CONSTRAINT_NAME "
                    "FROM information_schema.TABLE_CONSTRAINTS "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'repository_snapshots' "
                    "AND CONSTRAINT_TYPE = 'PRIMARY KEY'"
                )
            )
            .scalars()
            .all()
        )
        assert pk_constraint_rows == ["PRIMARY"]

        id_column = connection.execute(
            text(
                "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY, EXTRA "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'repository_snapshots' "
                "AND COLUMN_NAME = 'id'"
            )
        ).one()
        assert id_column[0] == "id"
        assert str(id_column[1]).lower() == "varchar(36)"
        assert id_column[2] == "NO"
        assert id_column[3] == "PRI"

        delete_rules = (
            connection.execute(
                text(
                    "SELECT DELETE_RULE FROM information_schema.REFERENTIAL_CONSTRAINTS "
                    "WHERE CONSTRAINT_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'repository_snapshots' "
                    "AND CONSTRAINT_NAME = 'fk_repository_snapshots_repository_id'"
                )
            )
            .scalars()
            .all()
        )
        assert delete_rules == ["RESTRICT"]

        check_names = set(
            connection.execute(
                text(
                    "SELECT CONSTRAINT_NAME FROM information_schema.CHECK_CONSTRAINTS "
                    "WHERE CONSTRAINT_SCHEMA = DATABASE() "
                    "AND CONSTRAINT_NAME LIKE 'ck_repository_snapshots_%'"
                )
            )
            .scalars()
            .all()
        )
        assert {
            "ck_repository_snapshots_repository_id_length",
            "ck_repository_snapshots_commit_sha_length",
        } <= check_names


def test_mysql_save_get_no_overwrite_native_json_and_utc(mysql_snapshot_engine) -> None:
    original = _make_snapshot()
    duplicate = _make_snapshot()
    with Session(mysql_snapshot_engine) as db, db.begin():
        assert save_if_absent(db, original) is True
    with Session(mysql_snapshot_engine) as db, db.begin():
        assert save_if_absent(db, duplicate) is False

    with Session(mysql_snapshot_engine) as db:
        assert get(db, REPOSITORY_ID, COMMIT_SHA) == original
        assert get(db, REPOSITORY_ID, "b" * 40) is None
        table = RepositorySnapshot.__table__
        # Typed SQLAlchemy column deserializes the native MySQL JSON column
        # into dict; raw text() SQL returns a JSON string instead.
        decoded_json, created_at = db.execute(
            select(table.c.snapshot_json, table.c.created_at).where(
                table.c.repository_id == REPOSITORY_ID,
                table.c.commit_sha == COMMIT_SHA,
            )
        ).one()
        assert isinstance(decoded_json, dict)
        assert decoded_json == original.model_dump(mode="json")
        data_type = db.execute(
            text(
                "SELECT DATA_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'repository_snapshots' "
                "AND COLUMN_NAME = 'snapshot_json'"
            )
        ).scalar_one()
        assert data_type == "json"
        now_delta = db.execute(
            text("SELECT TIMESTAMPDIFF(SECOND, :created, UTC_TIMESTAMP())"),
            {"created": created_at},
        ).scalar_one()
        assert -5 <= now_delta <= 60


def test_mysql_binary_collation_makes_case_variant_shas_distinct(
    mysql_snapshot_engine,
) -> None:
    with Session(mysql_snapshot_engine) as db, db.begin():
        assert save_if_absent(db, _make_snapshot()) is True
        db.execute(
            text(
                "INSERT INTO repository_snapshots "
                "(id, repository_id, commit_sha, snapshot_json) "
                "VALUES ('33333333-3333-3333-3333-333333333333', :rid, :sha, '{}')"
            ),
            {"rid": REPOSITORY_ID, "sha": COMMIT_SHA.upper()},
        )
        count = db.execute(
            text("SELECT COUNT(*) FROM repository_snapshots")
        ).scalar_one()
        assert count == 2


def test_mysql_restrict_fk_protects_historical_snapshots(mysql_snapshot_engine) -> None:
    with Session(mysql_snapshot_engine) as db, db.begin():
        assert save_if_absent(db, _make_snapshot()) is True
    with pytest.raises(IntegrityError), mysql_snapshot_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM repositories WHERE id = :rid"),
            {"rid": REPOSITORY_ID},
        )
    with Session(mysql_snapshot_engine) as db:
        assert get(db, REPOSITORY_ID, COMMIT_SHA) is not None


def _assert_length_check_rejected(
    mysql_snapshot_engine,
    *,
    repository_id: str,
    commit_sha: str,
    constraint_name: str,
) -> None:
    snapshot_id = "44444444-4444-4444-4444-444444444444"
    with (
        pytest.raises((IntegrityError, OperationalError)) as exc_info,
        mysql_snapshot_engine.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO repository_snapshots "
                "(id, repository_id, commit_sha, snapshot_json) "
                "VALUES (:id, :repository_id, :commit_sha, CAST('{}' AS JSON))"
            ),
            {
                "id": snapshot_id,
                "repository_id": repository_id,
                "commit_sha": commit_sha,
            },
        )

    err = exc_info.value.orig
    err_args = getattr(err, "args", ())
    # MySQL 8.0.16+ CHECK violations are raised as errno 3819 (HY000).
    assert err_args and err_args[0] == 3819
    message = " ".join(str(arg) for arg in err_args)
    assert constraint_name in message

    with mysql_snapshot_engine.connect() as connection:
        count = connection.execute(
            text("SELECT COUNT(*) FROM repository_snapshots WHERE id = :id"),
            {"id": snapshot_id},
        ).scalar_one()
        assert count == 0


def test_mysql_length_constraints_reject_invalid_values(mysql_snapshot_engine) -> None:
    """Real MySQL rejects invalid identifier lengths and leaves no partial row."""
    _assert_length_check_rejected(
        mysql_snapshot_engine,
        repository_id="1" * 35,
        commit_sha=COMMIT_SHA,
        constraint_name="ck_repository_snapshots_repository_id_length",
    )
    _assert_length_check_rejected(
        mysql_snapshot_engine,
        repository_id=REPOSITORY_ID,
        commit_sha="a" * 39,
        constraint_name="ck_repository_snapshots_commit_sha_length",
    )

    with mysql_snapshot_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT COUNT(*) FROM repository_snapshots")
            ).scalar_one()
            == 0
        )


def test_mysql_skipped_file_limit_and_corrupt_json(mysql_snapshot_engine) -> None:
    at_limit = _make_snapshot(
        skipped=[
            SkippedRepositoryFile(file_path=f"skip_{index}.bin", reason="unsupported")
            for index in range(1_000)
        ]
    )
    validate_snapshot_accounting(at_limit)
    with Session(mysql_snapshot_engine) as db, db.begin():
        assert save_if_absent(db, at_limit) is True

    over_limit = _make_snapshot(
        skipped=[
            SkippedRepositoryFile(file_path=f"skip_{index}.bin", reason="unsupported")
            for index in range(1_001)
        ]
    )
    validate_snapshot_accounting(over_limit)
    with Session(mysql_snapshot_engine) as db, db.begin():
        with pytest.raises(RepositorySnapshotTooLargeError) as exc_info:
            save_if_absent(db, over_limit)
        assert exc_info.value.code == "repo_snapshot_too_large"

    with Session(mysql_snapshot_engine) as db, db.begin():
        db.execute(
            text(
                "UPDATE repository_snapshots SET snapshot_json = :corrupt "
                "WHERE commit_sha = :sha"
            ),
            {"corrupt": '"double-encoded"', "sha": COMMIT_SHA},
        )
    with Session(mysql_snapshot_engine) as db, pytest.raises(ValidationError):
        get(db, REPOSITORY_ID, COMMIT_SHA)


def test_mysql_repeatable_read_stale_snapshot_detects_competing_insert(
    mysql_snapshot_engine,
) -> None:
    """A stale REPEATABLE READ snapshot must still report False on duplicate.

    The earlier session establishes its consistent read before the competitor
    commits; an ordinary consistent SELECT in that transaction would still see
    an empty table, so duplicate detection must use the current/locking read
    after the atomic insert.
    """

    original = _make_snapshot(files=[_source_file("original content\n")])
    competing = _make_snapshot(files=[_source_file("competing content\n")])

    with Session(mysql_snapshot_engine) as earlier, earlier.begin():
        assert (
            earlier.execute(text("SELECT @@transaction_isolation")).scalar_one()
            == "REPEATABLE-READ"
        )
        assert (
            earlier.execute(
                text("SELECT COUNT(*) FROM repository_snapshots")
            ).scalar_one()
            == 0
        )

        with Session(mysql_snapshot_engine) as competitor, competitor.begin():
            assert save_if_absent(competitor, original) is True
            winner_id, winner_created_at = competitor.execute(
                select(
                    RepositorySnapshot.__table__.c.id,
                    RepositorySnapshot.__table__.c.created_at,
                )
            ).one()

        # Confirm the earlier transaction's consistent snapshot predates
        # the competitor's committed insert.
        assert (
            earlier.execute(
                text("SELECT COUNT(*) FROM repository_snapshots")
            ).scalar_one()
            == 0
        )
        assert save_if_absent(earlier, competing) is False

    with Session(mysql_snapshot_engine) as db:
        assert get(db, REPOSITORY_ID, COMMIT_SHA) == original
        row_id, created_at, decoded = db.execute(
            select(
                RepositorySnapshot.__table__.c.id,
                RepositorySnapshot.__table__.c.created_at,
                RepositorySnapshot.__table__.c.snapshot_json,
            )
        ).one()
        assert (row_id, created_at, decoded) == (
            winner_id,
            winner_created_at,
            original.model_dump(mode="json"),
        )
        assert (
            db.execute(text("SELECT COUNT(*) FROM repository_snapshots")).scalar_one()
            == 1
        )


def test_mysql_concurrent_saves_insert_once_without_overwriting(
    mysql_snapshot_engine,
) -> None:
    """Two separate sessions racing on one identity: exactly one True, no overwrite."""

    first = _make_snapshot(files=[_source_file("first writer\n")])
    second = _make_snapshot(files=[_source_file("second writer\n")])
    barrier = threading.Barrier(2)
    outcomes: dict[str, bool | BaseException] = {}

    def _run(name: str, snapshot: RepositoryCodeSnapshot) -> None:
        try:
            with Session(mysql_snapshot_engine) as db, db.begin():
                barrier.wait(timeout=10)
                outcomes[name] = save_if_absent(db, snapshot)
        except (OperationalError, IntegrityError) as exc:
            outcomes[name] = exc

    threads = [
        threading.Thread(target=_run, args=("first", first)),
        threading.Thread(target=_run, args=("second", second)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert all(not thread.is_alive() for thread in threads)
    assert set(outcomes) == {"first", "second"}
    assert all(not isinstance(value, BaseException) for value in outcomes.values())
    assert sorted(outcomes.values()) == [False, True]  # type: ignore[type-var]

    winner_name = next(name for name, inserted in outcomes.items() if inserted)
    expected = first if winner_name == "first" else second
    with Session(mysql_snapshot_engine) as db:
        assert get(db, REPOSITORY_ID, COMMIT_SHA) == expected
        assert (
            db.execute(text("SELECT COUNT(*) FROM repository_snapshots")).scalar_one()
            == 1
        )
