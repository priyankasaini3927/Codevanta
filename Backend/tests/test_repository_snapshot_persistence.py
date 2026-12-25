"""Focused unit tests for P4 repository snapshot persistence."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy import JSON, create_engine, func, select
from sqlalchemy.dialects import mysql, sqlite
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.repository_snapshot_limits import RepositorySnapshotPersistenceLimits
from app.database.base import Base
from app.models.job import Job
from app.models.repository import Repository
from app.models.repository_snapshot import RepositorySnapshot
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    RepositorySourceFile,
    SkippedRepositoryFile,
)
from app.services.analysis_input_service import validate_snapshot_accounting
from app.services.repository_snapshot_store import (
    RepositorySnapshotTooLargeError,
    _insert_if_absent_statement,
    canonical_snapshot_json_bytes,
    get,
    save_if_absent,
    serialize_snapshot,
    validate_snapshot_for_persistence,
)

REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
INSTALLATION_ID = "22222222-2222-2222-2222-222222222222"
COMMIT_SHA = "a" * 40


def _make_source_file(index: int, content: str = "x", *, file_size: int | None = None):
    path = f"file_{index}.py"
    return RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=42,
        repository_name="repo",
        commit_sha=COMMIT_SHA,
        file_path=path,
        file_name=path.rsplit("/", 1)[-1],
        file_extension=".py",
        detected_language="python",
        file_size=len(content.encode("utf-8")) if file_size is None else file_size,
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
def snapshot_engine():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[Repository.__table__, RepositorySnapshot.__table__, Job.__table__],
    )
    with Session(engine) as db, db.begin():
        db.execute(
            Repository.__table__.insert().values(
                id=REPOSITORY_ID,
                installation_id=INSTALLATION_ID,
                github_repo_id=42,
                name="repo",
                full_name="org/repo",
                repo_url="https://github.com/org/repo",
                is_active=True,
            )
        )
    yield engine
    engine.dispose()


def _stored_row(db: Session):
    return db.execute(select(RepositorySnapshot.__table__)).one()


def test_model_defines_surrogate_pk_binary_sha_restrict_fk_and_checks() -> None:
    table = RepositorySnapshot.__table__
    assert table.name == "repository_snapshots"
    assert {column.name for column in table.primary_key.columns} == {"id"}
    assert table.c.repository_id.type.compile(dialect=mysql.dialect()) == "VARCHAR(36)"
    assert table.c.commit_sha.type.compile(dialect=mysql.dialect()) == (
        "VARCHAR(64) COLLATE utf8mb4_bin"
    )
    assert isinstance(table.c.snapshot_json.type, JSON)
    assert table.c.created_at.server_default is not None

    constraints = {constraint.name: constraint for constraint in table.constraints}
    assert "pk_repository_snapshots" in constraints
    assert "uq_repository_snapshots_identity" in constraints
    assert "ck_repository_snapshots_repository_id_length" in constraints
    assert "ck_repository_snapshots_commit_sha_length" in constraints
    fk = constraints["fk_repository_snapshots_repository_id"]
    assert fk.ondelete == "RESTRICT"
    assert [(element.parent.name, element.column.name) for element in fk.elements] == [
        ("repository_id", "id")
    ]


def test_limits_defaults_and_positive_validation() -> None:
    limits = RepositorySnapshotPersistenceLimits()
    assert limits.max_files == 250
    assert limits.max_file_bytes == 524_288
    assert limits.max_source_lines == 50_000
    assert limits.max_total_source_bytes == 8_388_608
    assert limits.max_serialized_snapshot_bytes == 16_777_216
    assert limits.max_skipped_files == 1_000
    for field in (
        "max_files",
        "max_file_bytes",
        "max_source_lines",
        "max_total_source_bytes",
        "max_serialized_snapshot_bytes",
        "max_skipped_files",
    ):
        with pytest.raises(ValueError, match=field):
            RepositorySnapshotPersistenceLimits(**{field: 0})
        with pytest.raises(ValueError, match=field):
            RepositorySnapshotPersistenceLimits(**{field: True})


def test_canonical_serialization_returns_native_dict_and_bytes() -> None:
    snapshot = _make_snapshot(files=[_make_source_file(0, "print('ok')\n")])
    data = serialize_snapshot(snapshot)
    assert isinstance(data, dict)
    assert data["commit_sha"] == COMMIT_SHA
    assert data["files"][0]["source_content"] == "print('ok')\n"
    assert isinstance(canonical_snapshot_json_bytes(data), bytes)
    assert validate_snapshot_for_persistence(snapshot) == data


def test_atomic_insert_statements_have_no_check_then_insert() -> None:
    snapshot = _make_snapshot()
    data = serialize_snapshot(snapshot)

    mysql_sql = str(
        _insert_if_absent_statement("mysql", REPOSITORY_ID, COMMIT_SHA, data).compile(
            dialect=mysql.dialect()
        )
    )
    assert "INSERT INTO repository_snapshots" in mysql_sql
    assert (
        "ON DUPLICATE KEY UPDATE repository_id = repository_snapshots.repository_id"
        in mysql_sql
    )
    assert "SELECT" not in mysql_sql

    sqlite_sql = str(
        _insert_if_absent_statement("sqlite", REPOSITORY_ID, COMMIT_SHA, data).compile(
            dialect=sqlite.dialect()
        )
    )
    assert "INSERT INTO repository_snapshots" in sqlite_sql
    assert "ON CONFLICT (repository_id, commit_sha) DO NOTHING" in sqlite_sql
    assert "SELECT" not in sqlite_sql


def test_save_if_absent_inserts_once_and_never_overwrites(snapshot_engine) -> None:
    original = _make_snapshot(files=[_make_source_file(0, "first\n")])
    duplicate = _make_snapshot(files=[_make_source_file(0, "second\n")])

    with Session(snapshot_engine) as db, db.begin():
        assert save_if_absent(db, original) is True
    with Session(snapshot_engine) as db, db.begin():
        assert save_if_absent(db, duplicate) is False

    with Session(snapshot_engine) as db:
        row = _stored_row(db)
        assert row.snapshot_json == serialize_snapshot(original)
        assert get(db, REPOSITORY_ID, COMMIT_SHA) == original
        assert get(db, REPOSITORY_ID, "b" * 40) is None
        assert db.scalar(select(func.count()).select_from(Job.__table__)) == 0


def test_get_strictly_validates_corrupt_json_without_repair(snapshot_engine) -> None:
    snapshot = _make_snapshot(files=[_make_source_file(0, "x")])
    with Session(snapshot_engine) as db, db.begin():
        assert save_if_absent(db, snapshot) is True

    with Session(snapshot_engine) as db, db.begin():
        db.execute(
            RepositorySnapshot.__table__.update()
            .where(RepositorySnapshot.__table__.c.commit_sha == COMMIT_SHA)
            .values(snapshot_json={"unexpected": "field"})
        )
    with Session(snapshot_engine) as db:
        with pytest.raises(ValidationError):
            get(db, REPOSITORY_ID, COMMIT_SHA)
        assert _stored_row(db).snapshot_json == {"unexpected": "field"}


def test_boundary_limits_pass_and_preserve_day6_accounting(snapshot_engine) -> None:
    files = [_make_source_file(index, "x") for index in range(250)]
    skipped = [
        SkippedRepositoryFile(
            file_path=f"skip_{index}.bin", reason="unsupported_extension"
        )
        for index in range(1_000)
    ]
    snapshot = _make_snapshot(files=files, skipped=skipped)
    validate_snapshot_accounting(snapshot)
    with Session(snapshot_engine) as db, db.begin():
        assert save_if_absent(db, snapshot) is True
    with Session(snapshot_engine) as db:
        assert get(db, REPOSITORY_ID, COMMIT_SHA) == snapshot


def test_file_count_and_skipped_overflow_are_terminal_too_large(
    snapshot_engine,
) -> None:
    too_many_files = _make_snapshot(
        files=[_make_source_file(index, "x") for index in range(251)]
    )
    with pytest.raises(RepositorySnapshotTooLargeError) as files_exc:
        validate_snapshot_for_persistence(too_many_files)
    assert files_exc.value.code == "repo_snapshot_too_large"

    skipped = [
        SkippedRepositoryFile(
            file_path=f"skip_{index}.bin", reason="unsupported_extension"
        )
        for index in range(1_001)
    ]
    too_many_skips = _make_snapshot(skipped=skipped)
    validate_snapshot_accounting(too_many_skips)
    with pytest.raises(RepositorySnapshotTooLargeError) as skips_exc:
        validate_snapshot_for_persistence(too_many_skips)
    assert skips_exc.value.code == "repo_snapshot_too_large"
    # No sentinel and no accounting change.
    assert too_many_skips.selected_file_count == len(too_many_skips.files) + len(
        too_many_skips.skipped_files
    )
    assert all(item.file_path != "skipped_files_aggregated" for item in skipped)


def test_file_byte_line_total_and_serialized_limits() -> None:
    limits = RepositorySnapshotPersistenceLimits()
    valid_content = "a" * limits.max_file_bytes
    assert validate_snapshot_for_persistence(
        _make_snapshot(files=[_make_source_file(0, valid_content)])
    )

    with pytest.raises(RepositorySnapshotTooLargeError):
        validate_snapshot_for_persistence(
            _make_snapshot(
                files=[_make_source_file(0, "a" * (limits.max_file_bytes + 1))]
            )
        )

    many_lines = "\n" * limits.max_source_lines
    with pytest.raises(RepositorySnapshotTooLargeError):
        validate_snapshot_for_persistence(
            _make_snapshot(files=[_make_source_file(0, many_lines)])
        )

    # 17 x 512 KiB = 8,912,896 bytes, above the 8 MiB total cap.
    total_files = [
        _make_source_file(index, "a" * limits.max_file_bytes) for index in range(17)
    ]
    with pytest.raises(RepositorySnapshotTooLargeError):
        validate_snapshot_for_persistence(_make_snapshot(files=total_files))

    small_serialized_limits = RepositorySnapshotPersistenceLimits(
        max_serialized_snapshot_bytes=100
    )
    with pytest.raises(RepositorySnapshotTooLargeError):
        validate_snapshot_for_persistence(
            _make_snapshot(files=[_make_source_file(0, "x")]),
            limits=small_serialized_limits,
        )


def test_mysql_1153_is_terminal_too_large_before_generic_operational_error() -> None:
    snapshot = _make_snapshot(files=[_make_source_file(0, "x")])

    class _FailingConnection:
        def __init__(self, exc: Exception) -> None:
            self.exc = exc

        def execute(self, _statement):
            raise self.exc

    class _FailingSession:
        def __init__(self, exc: Exception) -> None:
            self.exc = exc

        def get_bind(self):
            return MagicMock(dialect=mysql.dialect())

        def connection(self):
            return _FailingConnection(self.exc)

    packet_error = OperationalError(
        "INSERT INTO repository_snapshots",
        {},
        MagicMock(args=(1153, "Got a packet bigger than 'max_allowed_packet' bytes")),
    )
    with pytest.raises(RepositorySnapshotTooLargeError) as exc_info:
        save_if_absent(_FailingSession(packet_error), snapshot)
    assert exc_info.value.code == "repo_snapshot_too_large"
    assert exc_info.value.message == "Repository snapshot exceeds persistence limits."
    assert "max_allowed_packet" not in exc_info.value.message
    assert exc_info.value.__suppress_context__ is True

    generic_operational = OperationalError("INSERT", {}, MagicMock(args=(2003,)))
    with pytest.raises(OperationalError) as generic_exc:
        save_if_absent(_FailingSession(generic_operational), snapshot)
    assert generic_exc.value is generic_operational

    integrity_error = IntegrityError("INSERT", {}, Exception("duplicate"))
    with pytest.raises(IntegrityError) as integrity_exc:
        save_if_absent(_FailingSession(integrity_error), snapshot)
    assert integrity_exc.value is integrity_error
