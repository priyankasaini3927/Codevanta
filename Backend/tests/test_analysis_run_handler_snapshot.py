"""Focused Microtask 5 tests for the analysis-run Day 5 snapshot retrieval boundary.

Uses the in-memory SQLite and explicit-BEGIN pattern from the existing M3
ownership and P4 persistence tests. Does not exercise M4 lifecycle, GitHub HTTP,
ref resolution, snapshot writes, code understanding, analysis execution, or
analysis persistence.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import MappingProxyType
from typing import Any

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.repository_snapshot import RepositorySnapshot
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    RepositorySourceFile,
    SkippedRepositoryFile,
)
from app.services import repository_snapshot_store
from app.services.repository_snapshot_store import serialize_snapshot
from app.worker import analysis_run_handler
from app.worker.errors import (
    TerminalJobError,
    validate_error_code,
    validate_error_message,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ACCESS_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
SNAPSHOT_ROW_ID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
SOURCE_CONTENT = (
    "def secret_user_token():\n    return 'ghp_abcdefghijklmnopqrstuvwxyz123456'\n"
)
_FORBIDDEN_LEAK_FRAGMENTS = (
    REPO_ID,
    OTHER_REPO_ID,
    USER_ID,
    INSTALLATION_ID,
    COMMIT_SHA,
    OTHER_COMMIT_SHA,
    "octo-a",
    "demo",
    "alice",
    "secret_user_token",
    "ghp_abcdefghijklmnopqrstuvwxyz123456",
    "pydantic",
    "ValidationError",
    "Field required",
    "extra_forbidden",
    "snapshot_json",
    "repository_snapshots",
    "SELECT",
)


@pytest.fixture
def engine() -> Iterator[Any]:
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(db_engine, "connect")
    def _disable_pysqlite_implicit_begin(dbapi_connection, _connection_record):
        dbapi_connection.isolation_level = None

    @event.listens_for(db_engine, "begin")
    def _emit_explicit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    for table in (
        User.__table__,
        GitHubInstallation.__table__,
        Repository.__table__,
        UserInstallationAccess.__table__,
        RepositorySnapshot.__table__,
    ):
        table.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def session_factory(engine) -> Iterator[sessionmaker[Session]]:
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _make_source_file(
    *, repository_id: str = REPO_ID, commit_sha: str = COMMIT_SHA
) -> RepositorySourceFile:
    return RepositorySourceFile(
        repository_id=repository_id,
        github_repo_id=42,
        repository_name="demo",
        commit_sha=commit_sha,
        file_path="sample.py",
        file_name="sample.py",
        file_extension=".py",
        detected_language="python",
        file_size=len(SOURCE_CONTENT.encode("utf-8")),
        source_content=SOURCE_CONTENT,
        directory_hierarchy=[],
    )


def _make_snapshot(
    *, repository_id: str = REPO_ID, commit_sha: str = COMMIT_SHA
) -> RepositoryCodeSnapshot:
    files = [_make_source_file(repository_id=repository_id, commit_sha=commit_sha)]
    skipped = [
        SkippedRepositoryFile(file_path="notes.bin", reason="unsupported_extension")
    ]
    return RepositoryCodeSnapshot(
        repository_id=repository_id,
        github_repo_id=42,
        repository_name="demo",
        repository_full_name="octo-a/demo",
        commit_sha=commit_sha,
        files=files,
        skipped_files=skipped,
        total_tree_entries=len(files) + len(skipped),
        selected_file_count=len(files) + len(skipped),
        retrieved_file_count=len(files),
    )


def _seed_base_graph(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session, session.begin():
        session.add_all(
            [
                User(id=USER_ID, github_user_id=1001, username="alice"),
                GitHubInstallation(
                    id=INSTALLATION_ID,
                    installation_id=9001,
                    account_login="octo-a",
                    account_type="Organization",
                ),
                Repository(
                    id=REPO_ID,
                    installation_id=INSTALLATION_ID,
                    github_repo_id=42,
                    name="demo",
                    full_name="octo-a/demo",
                    repo_url="https://github.com/octo-a/demo",
                    default_branch="main",
                    is_active=True,
                ),
                UserInstallationAccess(
                    id=ACCESS_ID,
                    user_id=USER_ID,
                    installation_id=INSTALLATION_ID,
                    access_role="owner",
                ),
            ]
        )


def _store_snapshot(
    session_factory: sessionmaker[Session],
    snapshot: RepositoryCodeSnapshot,
    *,
    row_id: str = SNAPSHOT_ROW_ID,
    repository_id: str = REPO_ID,
    commit_sha: str = COMMIT_SHA,
) -> None:
    with session_factory() as session, session.begin():
        session.execute(
            RepositorySnapshot.__table__.insert().values(
                id=row_id,
                repository_id=repository_id,
                commit_sha=commit_sha,
                snapshot_json=serialize_snapshot(snapshot),
            )
        )


def _raw_snapshot_json(session_factory: sessionmaker[Session]) -> Any:
    with session_factory() as session:
        return session.scalar(select(RepositorySnapshot.__table__.c.snapshot_json))


def _update_raw_snapshot_json(
    session_factory: sessionmaker[Session], value: Any
) -> None:
    with session_factory() as session, session.begin():
        session.execute(
            RepositorySnapshot.__table__.update()
            .where(RepositorySnapshot.__table__.c.id == SNAPSHOT_ROW_ID)
            .values(snapshot_json=value)
        )


def _payload(
    commit_sha: str = COMMIT_SHA, repository_id: str = REPO_ID
) -> AnalysisRunPayload:
    return analysis_run_handler.validate_analysis_run_payload(
        MappingProxyType(
            {
                "repository_id": repository_id,
                "user_id": USER_ID,
                "commit_sha": commit_sha,
            }
        )
    )


def _forbid_external_and_downstream_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import (
        analysis_persistence_service,
        code_analysis_service,
        code_understanding_service,
        github_api_client,
    )
    from app.services import repository_snapshot_store as store
    from app.worker import (
        repo_snapshot_installation_lifecycle,
        repo_snapshot_ref_resolver,
    )

    def _unexpected(*_args, **_kwargs):
        raise AssertionError("snapshot retrieval boundary must not trigger this work")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(
        repo_snapshot_ref_resolver,
        "resolve_repository_default_branch_head",
        _unexpected,
    )
    monkeypatch.setattr(store, "save_if_absent", _unexpected)
    monkeypatch.setattr(
        repo_snapshot_installation_lifecycle,
        "validate_repo_snapshot_installation_lifecycle_in_session",
        _unexpected,
    )
    monkeypatch.setattr(
        code_understanding_service.CodeUnderstandingService,
        "understand_repository_code",
        _unexpected,
    )
    monkeypatch.setattr(
        code_analysis_service.CodeAnalysisService, "analyze", _unexpected
    )
    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_completed_result",
        _unexpected,
    )
    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_failed_result",
        _unexpected,
    )


def _assert_safe_snapshot_error(
    exc_info: pytest.ExceptionInfo[TerminalJobError], expected_code: str
) -> None:
    error = exc_info.value
    assert isinstance(error, TerminalJobError)
    assert error.code == expected_code
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__ is True
    assert validate_error_code(error.code) == expected_code
    assert validate_error_message(error.message) == (
        analysis_run_handler.ANALYSIS_SNAPSHOT_MESSAGE
    )
    for fragment in _FORBIDDEN_LEAK_FRAGMENTS:
        assert fragment not in error.message
        assert fragment not in error.code
        assert fragment not in str(error)


def _tracking_factory(
    real_factory: sessionmaker[Session],
    created: list[Session],
    rollbacks: list[Session],
    closes: list[Session],
    commits: list[Session],
):
    def _factory() -> Session:
        session = real_factory()
        real_rollback = session.rollback
        real_close = session.close

        def _rollback() -> None:
            rollbacks.append(session)
            real_rollback()

        def _close() -> None:
            closes.append(session)
            real_close()

        def _fail_commit() -> None:
            commits.append(session)
            raise AssertionError("snapshot retrieval boundary must not commit")

        session.rollback = _rollback  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        session.commit = _fail_commit  # type: ignore[method-assign]
        created.append(session)
        return session

    return _factory


def test_existing_persisted_snapshot_is_retrieved_by_exact_identity(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _make_snapshot()
    _seed_base_graph(session_factory)
    _store_snapshot(session_factory, expected)
    _forbid_external_and_downstream_work(monkeypatch)
    calls: list[tuple[str, str]] = []
    real_get = repository_snapshot_store.get

    def _spy(db: Session, repository_id: str, commit_sha: str):
        calls.append((repository_id, commit_sha))
        return real_get(db, repository_id, commit_sha)

    monkeypatch.setattr(repository_snapshot_store, "get", _spy)
    payload = _payload()

    loaded = analysis_run_handler.load_analysis_run_snapshot(
        session_factory=session_factory, payload=payload
    )

    assert loaded == expected
    assert calls == [(REPO_ID, COMMIT_SHA)]
    assert payload.model_dump() == {
        "repository_id": REPO_ID,
        "user_id": USER_ID,
        "commit_sha": COMMIT_SHA,
    }


def test_missing_snapshot_produces_safe_terminal_error(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.load_analysis_run_snapshot(
            session_factory=session_factory,
            payload=_payload(commit_sha=OTHER_COMMIT_SHA),
        )

    _assert_safe_snapshot_error(
        exc_info, analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE
    )


@pytest.mark.parametrize(
    "corrupt_value",
    [
        pytest.param({"unexpected": "field"}, id="extra_field_json"),
        pytest.param('"double-encoded"', id="double_encoded_json"),
    ],
)
def test_corrupt_snapshot_produces_safe_terminal_error_without_repair(
    corrupt_value: Any,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    _store_snapshot(session_factory, _make_snapshot())
    _update_raw_snapshot_json(session_factory, corrupt_value)
    _forbid_external_and_downstream_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.load_analysis_run_snapshot(
            session_factory=session_factory, payload=_payload()
        )

    _assert_safe_snapshot_error(
        exc_info, analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE
    )
    assert exc_info.value.__suppress_context__ is True
    assert _raw_snapshot_json(session_factory) == corrupt_value


@pytest.mark.parametrize(
    "mismatched_snapshot",
    [
        pytest.param(
            _make_snapshot(repository_id=OTHER_REPO_ID), id="different_repository_id"
        ),
        pytest.param(
            _make_snapshot(commit_sha=OTHER_COMMIT_SHA), id="different_commit_sha"
        ),
    ],
)
def test_snapshot_identity_mismatch_produces_safe_terminal_error_without_repair(
    mismatched_snapshot: RepositoryCodeSnapshot,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    _store_snapshot(session_factory, _make_snapshot())
    corrupted_json = serialize_snapshot(mismatched_snapshot)
    _update_raw_snapshot_json(session_factory, corrupted_json)
    _forbid_external_and_downstream_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.load_analysis_run_snapshot(
            session_factory=session_factory, payload=_payload()
        )

    _assert_safe_snapshot_error(
        exc_info, analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE
    )
    assert _raw_snapshot_json(session_factory) == corrupted_json


@pytest.mark.parametrize("scenario", ["success", "missing", "corrupt", "mismatch"])
def test_session_cleanup_and_no_commit_on_every_path(
    scenario: str,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_graph(session_factory)
    if scenario in {"success", "corrupt", "mismatch"}:
        _store_snapshot(session_factory, _make_snapshot())
    if scenario == "corrupt":
        _update_raw_snapshot_json(session_factory, {"unexpected": "field"})
    elif scenario == "mismatch":
        _update_raw_snapshot_json(
            session_factory,
            serialize_snapshot(_make_snapshot(commit_sha=OTHER_COMMIT_SHA)),
        )
    _forbid_external_and_downstream_work(monkeypatch)
    created: list[Session] = []
    rollbacks: list[Session] = []
    closes: list[Session] = []
    commits: list[Session] = []
    tracking_factory = _tracking_factory(
        session_factory, created, rollbacks, closes, commits
    )

    if scenario == "success":
        loaded = analysis_run_handler.load_analysis_run_snapshot(
            session_factory=tracking_factory, payload=_payload()
        )
        assert loaded == _make_snapshot()
    else:
        expected_code = (
            analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE
            if scenario == "missing"
            else analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE
        )
        with pytest.raises(TerminalJobError) as exc_info:
            analysis_run_handler.load_analysis_run_snapshot(
                session_factory=tracking_factory, payload=_payload()
            )
        _assert_safe_snapshot_error(exc_info, expected_code)

    assert len(created) == 1
    assert rollbacks == created
    assert closes == created
    assert commits == []
    assert created[0].get_transaction() is None


def test_uppercase_sha_input_follows_existing_canonicalization(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _make_snapshot()
    _seed_base_graph(session_factory)
    _store_snapshot(session_factory, expected)
    _forbid_external_and_downstream_work(monkeypatch)
    calls: list[tuple[str, str]] = []
    real_get = repository_snapshot_store.get

    def _spy(db: Session, repository_id: str, commit_sha: str):
        calls.append((repository_id, commit_sha))
        return real_get(db, repository_id, commit_sha)

    monkeypatch.setattr(repository_snapshot_store, "get", _spy)
    raw = MappingProxyType(
        {
            "repository_id": REPO_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA.upper(),
        }
    )
    payload = analysis_run_handler.validate_analysis_run_payload(raw)

    loaded = analysis_run_handler.load_analysis_run_snapshot(
        session_factory=session_factory, payload=payload
    )

    assert loaded == expected
    assert calls == [(REPO_ID, COMMIT_SHA)]
    assert raw["commit_sha"] == COMMIT_SHA.upper()


def test_m3_ownership_denial_precedes_snapshot_retrieval(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _store_snapshot(session_factory, _make_snapshot())
    _forbid_external_and_downstream_work(monkeypatch)
    get_calls: list[tuple[str, str]] = []
    real_get = repository_snapshot_store.get

    def _spy(db: Session, repository_id: str, commit_sha: str):
        get_calls.append((repository_id, commit_sha))
        return real_get(db, repository_id, commit_sha)

    monkeypatch.setattr(repository_snapshot_store, "get", _spy)
    payload = analysis_run_handler.validate_analysis_run_payload(
        MappingProxyType(
            {
                "repository_id": REPO_ID,
                "user_id": "66666666-6666-4666-8666-666666666666",
                "commit_sha": COMMIT_SHA,
            }
        )
    )

    # Documented sequence: M3 ownership validation before snapshot retrieval.
    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=session_factory, payload=payload
        )
        analysis_run_handler.load_analysis_run_snapshot(
            session_factory=session_factory, payload=payload
        )

    assert exc_info.value.code == "repo_snapshot_access_denied"
    assert get_calls == []
