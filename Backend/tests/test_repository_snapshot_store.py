from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.base import Base
from app.models.repository import Repository
from app.models.repository_snapshot import RepositorySnapshot
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    SkippedRepositoryFile,
)
from app.services.repository_snapshot_store import (
    AGGREGATED_SKIPPED_PATH,
    MAX_SKIPPED_FILES,
    load_snapshot,
    normalize_snapshot,
    save_if_absent,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    # Create only the tables required by these tests.
    # Avoid unrelated MySQL-specific column types in other models.
    Base.metadata.create_all(
        engine,
        tables=[
            Repository.__table__,
            RepositorySnapshot.__table__,
        ],
    )

    with Session(engine) as session:
        repository_id = str(uuid4())

        session.add(
            Repository(
                id=repository_id,
                installation_id=str(uuid4()),
                github_repo_id=123456,
                name="test-repo",
                full_name="test-user/test-repo",
                repo_url="https://github.com/test-user/test-repo",
                default_branch="main",
                is_active=True,
            )
        )

        session.commit()

        yield session, repository_id

    engine.dispose()


def make_snapshot(repository_id: str) -> RepositoryCodeSnapshot:
    return RepositoryCodeSnapshot(
        repository_id=repository_id,
        github_repo_id=123456,
        repository_name="test-repo",
        repository_full_name="test-user/test-repo",
        commit_sha="a" * 40,
        files=[],
        skipped_files=[],
        total_tree_entries=0,
        selected_file_count=0,
        retrieved_file_count=0,
    )


def test_normalize_snapshot_returns_json_compatible_dict(db):
    _, repository_id = db

    snapshot = make_snapshot(repository_id)
    data, serialized_size = normalize_snapshot(snapshot)

    assert isinstance(data, dict)
    assert isinstance(data["files"], list)
    assert isinstance(data["skipped_files"], list)
    assert serialized_size > 0


def test_skipped_files_are_bounded_with_aggregation_sentinel(db):
    _, repository_id = db

    snapshot = make_snapshot(repository_id)

    snapshot.skipped_files = [
        SkippedRepositoryFile(
            file_path=f"src/file_{index}.txt",
            reason="unsupported_extension",
        )
        for index in range(MAX_SKIPPED_FILES + 1)
    ]

    data, _ = normalize_snapshot(snapshot)

    assert len(data["skipped_files"]) == MAX_SKIPPED_FILES + 1
    assert data["skipped_files"][-1]["file_path"] == AGGREGATED_SKIPPED_PATH


def test_save_and_load_snapshot(db):
    session, repository_id = db

    snapshot = make_snapshot(repository_id)

    saved = save_if_absent(session, snapshot)
    session.commit()

    loaded = load_snapshot(
        session,
        repository_id,
        snapshot.commit_sha,
    )

    assert saved is not None
    assert loaded is not None
    assert loaded.repository_id == snapshot.repository_id
    assert loaded.commit_sha == snapshot.commit_sha


def test_save_if_absent_does_not_duplicate_same_commit(db):
    session, repository_id = db

    snapshot = make_snapshot(repository_id)

    first = save_if_absent(session, snapshot)
    session.commit()

    second = save_if_absent(session, snapshot)

    assert first.id == second.id

    rows = (
        session.query(RepositorySnapshot)
        .filter_by(
            repository_id=repository_id,
            commit_sha=snapshot.commit_sha,
        )
        .all()
    )

    assert len(rows) == 1
    assert isinstance(rows[0].snapshot_json, dict)
