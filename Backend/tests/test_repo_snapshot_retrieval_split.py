from __future__ import annotations

import base64
from collections.abc import Iterator
from dataclasses import FrozenInstanceError, fields
from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.exceptions import GitHubAppProviderError, GitHubResourceNotFoundError
from app.database.base import Base
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.repository_code import RepositoryCodeSnapshot
from app.services.installation_service import InstallationService
from app.services.repository_code_service import (
    RepositoryCodeService,
    RepositoryFileFilterConfig,
    RepositoryRetrievalContext,
)
from app.worker import repo_snapshot_context
from app.worker.errors import TerminalJobError
from app.worker.repo_snapshot_context import capture_repository_retrieval_context

REPO_ID = "11111111-1111-4111-8111-111111111111"
INACTIVE_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER_ID = "44444444-4444-4444-8444-444444444444"
INSTALLATION_LOCAL_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
INSTALLATION_OTHER_LOCAL_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
INSTALLATION_API_ID = 4242
INSTALLATION_OTHER_API_ID = 9009
COMMIT_SHA = "a" * 40
TREE_SHA = "b" * 40
BLOB_A = "c" * 40
BLOB_B = "d" * 40
BLOB_C = "e" * 40
BLOB_SKIP = "f" * 40


@pytest.fixture
def engine():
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
        UserInstallationAccess.__table__,
        Repository.__table__,
    ):
        table.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def session_factory(engine) -> Iterator[sessionmaker[Session]]:
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        APP_ENV="development",
        GITHUB_APP_ID="12345",
        GITHUB_API_BASE_URL="https://api.github.com",
        TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )


def _seed(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session, session.begin():
        session.add_all(
            [
                User(id=USER_ID, github_user_id=1, username="alice"),
                User(id=OTHER_USER_ID, github_user_id=2, username="bob"),
                GitHubInstallation(
                    id=INSTALLATION_LOCAL_ID,
                    installation_id=INSTALLATION_API_ID,
                    account_login="octo",
                    account_type="Organization",
                ),
                GitHubInstallation(
                    id=INSTALLATION_OTHER_LOCAL_ID,
                    installation_id=INSTALLATION_OTHER_API_ID,
                    account_login="octo-other",
                    account_type="Organization",
                ),
                UserInstallationAccess(
                    id="access-a",
                    user_id=USER_ID,
                    installation_id=INSTALLATION_LOCAL_ID,
                    access_role="owner",
                ),
                Repository(
                    id=REPO_ID,
                    installation_id=INSTALLATION_LOCAL_ID,
                    github_repo_id=5001,
                    name="demo",
                    full_name="octo/demo",
                    repo_url="https://github.com/octo/demo",
                    default_branch="main",
                    is_active=True,
                ),
                Repository(
                    id=INACTIVE_REPO_ID,
                    installation_id=INSTALLATION_LOCAL_ID,
                    github_repo_id=5002,
                    name="gone",
                    full_name="octo/gone",
                    repo_url="https://github.com/octo/gone",
                    default_branch="main",
                    is_active=False,
                ),
            ]
        )


class FakeApiClient:
    def __init__(self, *, commit=None, tree=None, blobs=None):
        self.commit = (
            commit
            if commit is not None
            else {
                "sha": COMMIT_SHA,
                "commit": {"tree": {"sha": TREE_SHA}},
            }
        )
        self.tree = tree if tree is not None else {"tree": [], "truncated": False}
        self.blobs = blobs or {}
        self.calls: list[tuple[int, str, dict | None, bool]] = []

    def get_json(self, installation_id, path, *, params=None, allow_missing=False):
        self.calls.append((installation_id, path, params, allow_missing))
        if path.endswith(f"/commits/{COMMIT_SHA}"):
            if isinstance(self.commit, Exception):
                raise self.commit
            return self.commit
        if path.endswith(f"/git/trees/{TREE_SHA}"):
            if isinstance(self.tree, Exception):
                raise self.tree
            return self.tree
        if "/git/blobs/" in path:
            blob_sha = path.rsplit("/", 1)[-1]
            value = self.blobs.get(blob_sha)
            if isinstance(value, Exception):
                raise value
            if value is None:
                raise GitHubResourceNotFoundError()
            if isinstance(value, dict):
                payload = dict(value)
                payload.setdefault("sha", blob_sha)
                return payload
            return value
        raise AssertionError(f"unexpected path: {path}")


def _blob(content: bytes, *, sha: str | None = None) -> dict[str, Any]:
    payload = {
        "size": len(content),
        "encoding": "base64",
        "content": base64.b64encode(content).decode("ascii"),
    }
    if sha is not None:
        payload["sha"] = sha
    return payload


def _tree_entry(path: str, sha: str, size: int, **overrides) -> dict[str, Any]:
    entry = {"path": path, "type": "blob", "sha": sha, "size": size, "mode": "100644"}
    entry.update(overrides)
    return entry


def _context(
    session_factory: sessionmaker[Session],
    user_id: str = USER_ID,
    repository_id: str = REPO_ID,
):
    return capture_repository_retrieval_context(
        session_factory=session_factory,
        repository_id=repository_id,
        user_id=user_id,
    )


def _assert_access_denied(exc_info: pytest.ExceptionInfo[TerminalJobError]) -> None:
    error = exc_info.value
    assert isinstance(error, TerminalJobError)
    assert error.code == "repo_snapshot_access_denied"
    assert error.message == "Repository snapshot synchronization failed."


def _block_http(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from app.services import github_api_client

    calls: list[str] = []

    def _unexpected(*_args, **_kwargs):
        calls.append("http")
        raise AssertionError("GitHub HTTP must not be called")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    return calls


# --- Phase 1: context and capture ---


def test_context_is_frozen_slotted_and_primitive_only(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(session_factory)
    _block_http(monkeypatch)
    context = _context(session_factory)

    assert [f.name for f in fields(context)] == [
        "installation_api_id",
        "repository_id",
        "github_repo_id",
        "repository_name",
        "repository_full_name",
        "default_branch",
    ]
    with pytest.raises(FrozenInstanceError):
        context.repository_name = "mutated"  # type: ignore[misc]
    assert not hasattr(context, "__dict__")
    for name in (
        "installation_api_id",
        "repository_id",
        "github_repo_id",
        "repository_name",
        "repository_full_name",
        "default_branch",
    ):
        value = getattr(context, name)
        assert type(value) in (int, str, type(None))
        assert not isinstance(value, Base)


@pytest.mark.parametrize(
    "overrides",
    [
        {"installation_api_id": 0},
        {"installation_api_id": -1},
        {"installation_api_id": True},
        {"installation_api_id": "4242"},
        {"repository_id": "not-a-uuid"},
        {"repository_id": None},
        {"repository_id": 123},
        {"github_repo_id": 0},
        {"github_repo_id": True},
        {"github_repo_id": "5001"},
        {"repository_name": ""},
        {"repository_name": None},
        {"repository_full_name": ""},
        {"repository_full_name": 123},
    ],
)
def test_context_identity_validation(overrides: dict[str, Any]) -> None:
    values: dict[str, Any] = {
        "installation_api_id": INSTALLATION_API_ID,
        "repository_id": REPO_ID,
        "github_repo_id": 5001,
        "repository_name": "demo",
        "repository_full_name": "octo/demo",
        "default_branch": "main",
    }
    values.update(overrides)
    with pytest.raises(ValueError):
        RepositoryRetrievalContext(**values)


@pytest.mark.parametrize(
    "branch", [None, "", "refs/heads/main", "bad name", "feature.LOCK"]
)
def test_default_branch_is_deferred_to_p2(branch: str | None) -> None:
    context = RepositoryRetrievalContext(
        installation_api_id=INSTALLATION_API_ID,
        repository_id=REPO_ID,
        github_repo_id=5001,
        repository_name="demo",
        repository_full_name="octo/demo",
        default_branch=branch,
    )
    assert context.default_branch is branch


def test_phase1_order_m3_then_m4_then_capture(
    session_factory: sessionmaker[Session],
    engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    http_calls = _block_http(monkeypatch)
    events: list[str] = []

    real_m3 = repo_snapshot_context.validate_repo_snapshot_ownership_in_session
    real_m4 = (
        repo_snapshot_context.validate_repo_snapshot_installation_lifecycle_in_session
    )

    def _m3(session, **kwargs):
        events.append("m3")
        return real_m3(session, **kwargs)

    def _m4(session, **kwargs):
        events.append("m4")
        return real_m4(session, **kwargs)

    def _capture_sql(conn, cursor, statement, parameters, context, executemany):
        if "default_branch" in statement:
            events.append("capture")

    monkeypatch.setattr(
        repo_snapshot_context, "validate_repo_snapshot_ownership_in_session", _m3
    )
    monkeypatch.setattr(
        repo_snapshot_context,
        "validate_repo_snapshot_installation_lifecycle_in_session",
        _m4,
    )
    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        context = _context(session_factory)
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    assert events == ["m3", "m4", "capture"]
    assert context.installation_api_id == INSTALLATION_API_ID
    assert http_calls == []


@pytest.mark.parametrize(
    "user_id, repository_id",
    [
        (OTHER_USER_ID, REPO_ID),  # missing UserInstallationAccess
        (USER_ID, INACTIVE_REPO_ID),  # inactive repository
        (USER_ID, "99999999-9999-4999-8999-999999999999"),  # missing repository
    ],
)
def test_m3_denial_prevents_m4_capture_and_http(
    session_factory: sessionmaker[Session],
    engine,
    monkeypatch: pytest.MonkeyPatch,
    user_id: str,
    repository_id: str,
) -> None:
    _seed(session_factory)
    http_calls = _block_http(monkeypatch)
    capture_sql: list[str] = []

    def _capture_sql(conn, cursor, statement, parameters, context, executemany):
        if "default_branch" in statement:
            capture_sql.append(statement)

    def _m4_should_not_run(*_args, **_kwargs):
        raise AssertionError("M4 must not run after M3 denial")

    monkeypatch.setattr(
        repo_snapshot_context,
        "validate_repo_snapshot_installation_lifecycle_in_session",
        _m4_should_not_run,
    )
    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        with pytest.raises(TerminalJobError) as exc_info:
            _context(session_factory, user_id=user_id, repository_id=repository_id)
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    _assert_access_denied(exc_info)
    assert capture_sql == []
    assert http_calls == []


@pytest.mark.parametrize("lifecycle", ["deleted_at", "suspended_at"])
def test_m4_denial_prevents_capture_and_http(
    session_factory: sessionmaker[Session],
    engine,
    monkeypatch: pytest.MonkeyPatch,
    lifecycle: str,
) -> None:
    _seed(session_factory)
    with session_factory() as session, session.begin():
        installation = session.get(GitHubInstallation, INSTALLATION_LOCAL_ID)
        assert installation is not None
        setattr(installation, lifecycle, datetime.now(UTC))
    http_calls = _block_http(monkeypatch)
    capture_sql: list[str] = []

    def _capture_sql(conn, cursor, statement, parameters, context, executemany):
        if "default_branch" in statement:
            capture_sql.append(statement)

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        with pytest.raises(TerminalJobError) as exc_info:
            _context(session_factory)
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    _assert_access_denied(exc_info)
    assert capture_sql == []
    assert http_calls == []


def test_phase1_one_session_rollback_close_no_commit(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(session_factory)
    _block_http(monkeypatch)

    real_factory = session_factory
    created: list[Session] = []
    events: list[str] = []

    def _tracking_factory() -> Session:
        session = real_factory()
        real_commit = session.commit
        real_rollback = session.rollback
        real_close = session.close

        def _commit() -> None:
            events.append("commit")
            real_commit()

        def _rollback() -> None:
            events.append("rollback")
            real_rollback()

        def _close() -> None:
            events.append("close")
            real_close()

        session.commit = _commit  # type: ignore[method-assign]
        session.rollback = _rollback  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        created.append(session)
        return session

    context = capture_repository_retrieval_context(
        session_factory=_tracking_factory,
        repository_id=REPO_ID,
        user_id=USER_ID,
    )

    assert context.repository_id == REPO_ID
    assert len(created) == 1
    assert events == ["rollback", "close"]
    assert created[0].get_transaction() is None


def test_phase1_close_still_happens_if_rollback_raises(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(session_factory)
    _block_http(monkeypatch)

    real_factory = session_factory
    events: list[str] = []

    def _tracking_factory() -> Session:
        session = real_factory()
        real_close = session.close

        def _rollback() -> None:
            events.append("rollback")
            raise RuntimeError("rollback failed")

        def _close() -> None:
            events.append("close")
            real_close()

        session.rollback = _rollback  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        return session

    with pytest.raises(RuntimeError, match="rollback failed"):
        capture_repository_retrieval_context(
            session_factory=_tracking_factory,
            repository_id=REPO_ID,
            user_id=USER_ID,
        )
    assert events == ["rollback", "close"]


def test_phase1_distinguishes_local_installation_uuid_from_github_api_id(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(session_factory)
    _block_http(monkeypatch)
    context = _context(session_factory)

    assert context.installation_api_id == INSTALLATION_API_ID
    assert context.installation_api_id != INSTALLATION_LOCAL_ID
    assert context.installation_api_id != INSTALLATION_OTHER_API_ID

    # Reassociation to another installation the user can access changes the API id.
    with session_factory() as session, session.begin():
        repo = session.get(Repository, REPO_ID)
        assert repo is not None
        repo.installation_id = INSTALLATION_OTHER_LOCAL_ID
        session.add(
            UserInstallationAccess(
                id="access-b",
                user_id=USER_ID,
                installation_id=INSTALLATION_OTHER_LOCAL_ID,
                access_role="owner",
            )
        )

    reassociated = _context(session_factory)
    assert reassociated.installation_api_id == INSTALLATION_OTHER_API_ID


def test_phase1_single_transaction_no_explicit_commit(
    session_factory: sessionmaker[Session], engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(session_factory)
    _block_http(monkeypatch)
    begins: list[str] = []

    def _on_begin(conn):
        begins.append("BEGIN")

    event.listen(engine, "begin", _on_begin)
    try:
        context = _context(session_factory)
    finally:
        event.remove(engine, "begin", _on_begin)

    assert len(begins) == 1
    assert context.repository_id == REPO_ID


# --- Phase 2: DB-free retrieval ---


def _make_client(commit=None, tree=None, blobs=None) -> FakeApiClient:
    return FakeApiClient(commit=commit, tree=tree, blobs=blobs)


def test_db_free_retrieval_matches_orm_path_for_equivalent_responses(
    session_factory: sessionmaker[Session], settings: Settings
) -> None:
    _seed(session_factory)
    source = b"def add(a, b):\n    return a + b\n"
    tree = {
        "tree": [
            _tree_entry("pkg/app.py", BLOB_A, len(source)),
            _tree_entry("pkg/notes.txt", BLOB_SKIP, 3),
            _tree_entry("pkg/missing.py", BLOB_B, 3),
        ],
        "truncated": False,
    }
    blobs = {
        BLOB_A: _blob(source),
        BLOB_SKIP: _blob(b"txt"),
    }
    orm_client = _make_client(tree=tree, blobs=blobs)
    ctx_client = _make_client(tree=tree, blobs=blobs)

    with session_factory() as db:
        user = db.get(User, USER_ID)
        assert user is not None
        orm_snapshot = RepositoryCodeService(
            db,
            settings,
            api_client=orm_client,
            installation_service=InstallationService(db, settings),
        ).retrieve_repository_code(user, INSTALLATION_API_ID, REPO_ID, COMMIT_SHA)

    context = _context(session_factory)
    db_free_snapshot = RepositoryCodeService.retrieve_repository_code_for_context(
        context,
        COMMIT_SHA,
        api_client=ctx_client,
    )

    assert db_free_snapshot == orm_snapshot
    assert db_free_snapshot.commit_sha == COMMIT_SHA
    assert orm_client.calls == ctx_client.calls
    assert ctx_client.calls[0][0] == INSTALLATION_API_ID


def test_no_db_access_or_orm_access_during_phase2(
    session_factory: sessionmaker[Session],
    engine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    context = _context(session_factory)
    engine.dispose()  # No pooled connection remains available.

    sql_statements: list[str] = []

    def _on_sql(conn, cursor, statement, parameters, ctx, executemany):
        sql_statements.append(statement)

    event.listen(engine, "before_cursor_execute", _on_sql)
    sessions_created: list[object] = []
    real_session_init = Session.__init__

    def _count_session_init(self, *args, **kwargs):
        sessions_created.append(self)
        real_session_init(self, *args, **kwargs)

    monkeypatch.setattr(Session, "__init__", _count_session_init)
    try:
        snapshot = RepositoryCodeService.retrieve_repository_code_for_context(
            context,
            COMMIT_SHA,
            api_client=_make_client(),
        )
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)

    assert snapshot.repository_id == REPO_ID
    assert sessions_created == []
    assert sql_statements == []


def test_file_metadata_and_filtering_behavior_unchanged(
    session_factory: sessionmaker[Session], settings: Settings
) -> None:
    _seed(session_factory)
    source = b"x = 1\n"
    tree = {
        "tree": [
            _tree_entry("pkg/app.py", BLOB_A, len(source)),
            _tree_entry("typing/app.pyi", BLOB_B, 2),
            _tree_entry("node_modules/skip.py", BLOB_C, 2),
            _tree_entry("pkg/gen_pb2.py", BLOB_C, 2),
            _tree_entry("README.md", BLOB_C, 2),
            _tree_entry("docs/link.py", BLOB_C, 2, type="commit", mode="160000"),
            _tree_entry("pkg/huge.py", BLOB_C, 1024 * 1024),
            _tree_entry("pkg/missing.py", BLOB_C, 2),
        ],
        "truncated": False,
    }
    blobs = {
        BLOB_A: _blob(source),
        BLOB_B: _blob(b"y\n"),
    }
    custom_filter = RepositoryFileFilterConfig(
        language_by_extension={".py": "CustomPython", ".pyi": "CustomStub"}
    )
    client = _make_client(tree=tree, blobs=blobs)
    context = _context(session_factory)

    with session_factory() as db:
        user = db.get(User, USER_ID)
        assert user is not None
        orm_snapshot = RepositoryCodeService(
            db,
            settings,
            api_client=_make_client(tree=tree, blobs=blobs),
            installation_service=InstallationService(db, settings),
            file_filter=custom_filter,
        ).retrieve_repository_code(user, INSTALLATION_API_ID, REPO_ID, COMMIT_SHA)

    db_free_snapshot = RepositoryCodeService.retrieve_repository_code_for_context(
        context,
        COMMIT_SHA,
        api_client=client,
        file_filter=custom_filter,
    )

    assert db_free_snapshot == orm_snapshot
    assert [
        (f.file_path, f.detected_language, f.directory_hierarchy)
        for f in db_free_snapshot.files
    ] == [
        ("pkg/app.py", "CustomPython", ["pkg"]),
        ("typing/app.pyi", "CustomStub", ["typing"]),
    ]
    assert {s.file_path: s.reason for s in db_free_snapshot.skipped_files} == {
        "node_modules/skip.py": "excluded_directory",
        "pkg/gen_pb2.py": "generated_file",
        "README.md": "unsupported_file",
        "docs/link.py": "submodule",
        "pkg/huge.py": "oversized_file",
        "pkg/missing.py": "file_unavailable",
    }


def test_provider_errors_and_missing_blob_behavior_unchanged(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory)
    context = _context(session_factory)

    with pytest.raises(ValueError):
        RepositoryCodeService.retrieve_repository_code_for_context(
            context, "not-a-sha", api_client=_make_client()
        )

    with pytest.raises(TypeError):
        RepositoryCodeService.retrieve_repository_code_for_context(
            object(),
            COMMIT_SHA,
            api_client=_make_client(),  # type: ignore[arg-type]
        )

    default_tree = {
        "tree": [_tree_entry("a.py", BLOB_A, 2)],
        "truncated": False,
    }
    for overrides in (
        {"commit": GitHubAppProviderError()},
        {"commit": {"sha": "9" * 40, "commit": {"tree": {"sha": TREE_SHA}}}},
        {"tree": GitHubAppProviderError()},
        {"tree": {"tree": [], "truncated": True}},
        {"blobs": {BLOB_A: GitHubAppProviderError()}},
    ):
        client_kwargs = {"tree": default_tree}
        client_kwargs.update(overrides)
        client = FakeApiClient(**client_kwargs)
        with pytest.raises(GitHubAppProviderError):
            RepositoryCodeService.retrieve_repository_code_for_context(
                context, COMMIT_SHA, api_client=client
            )

    missing_blob_client = _make_client(
        tree={"tree": [_tree_entry("a.py", BLOB_A, 2)], "truncated": False},
        blobs={},
    )
    snapshot = RepositoryCodeService.retrieve_repository_code_for_context(
        context, COMMIT_SHA, api_client=missing_blob_client
    )
    assert snapshot.files == []
    assert [(s.file_path, s.reason) for s in snapshot.skipped_files] == [
        ("a.py", "file_unavailable")
    ]


def test_snapshot_satisfies_strict_existing_schema(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory)
    context = _context(session_factory)
    source = b"x = 1\n"
    client = _make_client(
        tree={"tree": [_tree_entry("a.py", BLOB_A, len(source))], "truncated": False},
        blobs={BLOB_A: _blob(source)},
    )

    snapshot = RepositoryCodeService.retrieve_repository_code_for_context(
        context, COMMIT_SHA, api_client=client
    )

    assert isinstance(snapshot, RepositoryCodeSnapshot)
    assert (
        RepositoryCodeSnapshot.model_validate(snapshot.model_dump(mode="json"))
        == snapshot
    )
    assert snapshot.model_config["extra"] == "forbid"
    assert snapshot.model_config["strict"] is True
    with pytest.raises(ValidationError):
        RepositoryCodeSnapshot(**{**snapshot.model_dump(mode="json"), "unexpected": 1})
