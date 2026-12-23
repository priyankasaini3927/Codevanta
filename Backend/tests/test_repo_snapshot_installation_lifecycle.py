from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user_installation_access import UserInstallationAccess
from app.worker.errors import TerminalJobError
from app.worker.repo_snapshot_installation_lifecycle import (
    REPO_SNAPSHOT_ACCESS_DENIED_CODE,
    REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE,
    validate_repo_snapshot_installation_lifecycle,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
MISSING_REPO_ID = "77777777-7777-4777-8777-777777777777"
INSTALLATION_ACTIVE_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
INSTALLATION_DELETED_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbbb"
INSTALLATION_SUSPENDED_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
INSTALLATION_MISSING_ID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
ACCESS_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"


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
        GitHubInstallation.__table__,
        Repository.__table__,
        UserInstallationAccess.__table__,
    ):
        table.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def session_factory(engine) -> Iterator[sessionmaker[Session]]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    yield factory


def _seed_base_graph(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session, session.begin():
        session.add_all(
            [
                GitHubInstallation(
                    id=INSTALLATION_ACTIVE_ID,
                    installation_id=9001,
                    account_login="octo-active",
                    account_type="Organization",
                ),
                GitHubInstallation(
                    id=INSTALLATION_DELETED_ID,
                    installation_id=9002,
                    account_login="octo-deleted",
                    account_type="Organization",
                ),
                GitHubInstallation(
                    id=INSTALLATION_SUSPENDED_ID,
                    installation_id=9003,
                    account_login="octo-suspended",
                    account_type="Organization",
                ),
                Repository(
                    id=REPO_ID,
                    installation_id=INSTALLATION_ACTIVE_ID,
                    github_repo_id=5001,
                    name="demo",
                    full_name="octo-active/demo",
                    repo_url="https://github.com/octo-active/demo",
                    default_branch="main",
                    is_active=True,
                ),
                # Boundary guard: access rows are irrelevant to M4 lifecycle checks.
                UserInstallationAccess(
                    id=ACCESS_ID,
                    user_id="33333333-3333-4333-8333-333333333333",
                    installation_id=INSTALLATION_ACTIVE_ID,
                    access_role="owner",
                ),
            ]
        )


def _assert_access_denied(exc_info: pytest.ExceptionInfo[TerminalJobError]) -> None:
    error = exc_info.value
    assert isinstance(error, TerminalJobError)
    assert error.code == REPO_SNAPSHOT_ACCESS_DENIED_CODE
    assert error.message == REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE
    for leaked in (
        REPO_ID,
        MISSING_REPO_ID,
        INSTALLATION_ACTIVE_ID,
        INSTALLATION_DELETED_ID,
        INSTALLATION_SUSPENDED_ID,
        "deleted_at",
        "suspended_at",
        "9001",
        "9002",
    ):
        assert leaked not in error.message
        assert leaked not in str(error.code)


def _assert_no_github_http(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import github_api_client

    def _unexpected(*_args, **_kwargs):
        raise AssertionError("GitHub HTTP must not be called during M4 validation")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)


def test_active_installation_passes(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_installation_lifecycle(
        session_factory=session_factory,
        repository_id=REPO_ID,
    )


def test_deleted_installation_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        installation = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        assert installation is not None
        installation.deleted_at = installation.created_at
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id=REPO_ID,
        )

    _assert_access_denied(exc_info)


def test_suspended_installation_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        installation = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        assert installation is not None
        installation.suspended_at = installation.created_at
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id=REPO_ID,
        )

    _assert_access_denied(exc_info)


def test_deleted_and_suspended_installation_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        installation = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        assert installation is not None
        installation.deleted_at = installation.created_at
        installation.suspended_at = installation.created_at
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id=REPO_ID,
        )

    _assert_access_denied(exc_info)


def test_missing_repository_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id=MISSING_REPO_ID,
        )

    _assert_access_denied(exc_info)


def test_missing_associated_installation_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        session.add(
            Repository(
                id="88888888-8888-4888-8888-888888888888",
                installation_id=INSTALLATION_MISSING_ID,
                github_repo_id=5999,
                name="orphan",
                full_name="octo-active/orphan",
                repo_url="https://github.com/octo-active/orphan",
                default_branch="main",
                is_active=True,
            )
        )
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id="88888888-8888-4888-8888-888888888888",
        )

    _assert_access_denied(exc_info)


def test_installation_becomes_deleted_before_validation_denied(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_installation_lifecycle(
        session_factory=session_factory,
        repository_id=REPO_ID,
    )

    with session_factory() as session, session.begin():
        installation = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        assert installation is not None
        installation.deleted_at = installation.created_at

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id=REPO_ID,
        )
    _assert_access_denied(exc_info)


def test_installation_becomes_suspended_before_validation_denied(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_installation_lifecycle(
        session_factory=session_factory,
        repository_id=REPO_ID,
    )

    with session_factory() as session, session.begin():
        installation = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        assert installation is not None
        installation.suspended_at = installation.created_at

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id=REPO_ID,
        )
    _assert_access_denied(exc_info)


def test_repository_reassociated_to_deleted_installation_denied(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        deleted = session.get(GitHubInstallation, INSTALLATION_DELETED_ID)
        assert deleted is not None
        deleted.deleted_at = deleted.created_at
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_installation_lifecycle(
        session_factory=session_factory,
        repository_id=REPO_ID,
    )

    with session_factory() as session, session.begin():
        repo = session.get(Repository, REPO_ID)
        assert repo is not None
        repo.installation_id = INSTALLATION_DELETED_ID

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id=REPO_ID,
        )
    _assert_access_denied(exc_info)


def test_repository_reassociated_to_active_installation_passes(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    with session_factory() as session, session.begin():
        # Start from suspended installation.
        repo = session.get(Repository, REPO_ID)
        assert repo is not None
        repo.installation_id = INSTALLATION_SUSPENDED_ID
        suspended = session.get(GitHubInstallation, INSTALLATION_SUSPENDED_ID)
        assert suspended is not None
        suspended.suspended_at = suspended.created_at

    with pytest.raises(TerminalJobError):
        validate_repo_snapshot_installation_lifecycle(
            session_factory=session_factory,
            repository_id=REPO_ID,
        )

    with session_factory() as session, session.begin():
        repo = session.get(Repository, REPO_ID)
        assert repo is not None
        repo.installation_id = INSTALLATION_ACTIVE_ID

    validate_repo_snapshot_installation_lifecycle(
        session_factory=session_factory,
        repository_id=REPO_ID,
    )


def test_m4_does_not_require_user_installation_access(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        access = session.get(UserInstallationAccess, ACCESS_ID)
        assert access is not None
        session.delete(access)
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_installation_lifecycle(
        session_factory=session_factory,
        repository_id=REPO_ID,
    )


def test_m4_does_not_check_repository_is_active(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        repo = session.get(Repository, REPO_ID)
        assert repo is not None
        repo.is_active = False
    _assert_no_github_http(monkeypatch)

    # is_active is M3's responsibility; M4 lifecycle check still passes.
    validate_repo_snapshot_installation_lifecycle(
        session_factory=session_factory,
        repository_id=REPO_ID,
    )


def test_no_lifecycle_mutation_or_commit(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    real_factory = session_factory
    commits: list[str] = []

    def _tracking_factory() -> Session:
        session = real_factory()
        real_commit = session.commit

        def _commit() -> None:
            commits.append("commit")
            real_commit()

        session.commit = _commit  # type: ignore[method-assign]
        return session

    validate_repo_snapshot_installation_lifecycle(
        session_factory=_tracking_factory,
        repository_id=REPO_ID,
    )

    assert commits == []
    with real_factory() as session:
        installation = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        repo = session.get(Repository, REPO_ID)
        assert installation is not None
        assert repo is not None
        assert installation.deleted_at is None
        assert installation.suspended_at is None
        assert installation.lifecycle_version == 0
        assert repo.is_active is True


def test_session_rollback_and_closure(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    real_factory = session_factory
    created: list[Session] = []
    events: list[str] = []

    def _tracking_factory() -> Session:
        session = real_factory()
        real_rollback = session.rollback
        real_close = session.close

        def _rollback() -> None:
            events.append("rollback")
            real_rollback()

        def _close() -> None:
            events.append("close")
            real_close()

        session.rollback = _rollback  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        created.append(session)
        return session

    validate_repo_snapshot_installation_lifecycle(
        session_factory=_tracking_factory,
        repository_id=REPO_ID,
    )

    assert len(created) == 1
    assert events == ["rollback", "close"]
    assert created[0].get_transaction() is None


def test_session_closure_when_query_execution_raises(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    real_factory = session_factory
    created: list[Session] = []
    events: list[str] = []

    def _tracking_factory() -> Session:
        session = real_factory()
        real_rollback = session.rollback
        real_close = session.close

        def _rollback() -> None:
            events.append("rollback")
            real_rollback()

        def _close() -> None:
            events.append("close")
            real_close()

        def _boom(*_args, **_kwargs):
            raise RuntimeError("db unavailable")

        session.rollback = _rollback  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        session.scalar = _boom  # type: ignore[method-assign]
        created.append(session)
        return session

    with pytest.raises(RuntimeError, match="db unavailable"):
        validate_repo_snapshot_installation_lifecycle(
            session_factory=_tracking_factory,
            repository_id=REPO_ID,
        )

    assert len(created) == 1
    assert events == ["rollback", "close"]


def test_session_closure_when_rollback_raises(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    real_factory = session_factory
    created: list[Session] = []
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
        created.append(session)
        return session

    with pytest.raises(RuntimeError, match="rollback failed"):
        validate_repo_snapshot_installation_lifecycle(
            session_factory=_tracking_factory,
            repository_id=REPO_ID,
        )

    assert len(created) == 1
    assert events == ["rollback", "close"]


def test_all_denial_cases_share_same_safe_code_and_message(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    def _deny(repository_id: str) -> None:
        with pytest.raises(TerminalJobError) as exc_info:
            validate_repo_snapshot_installation_lifecycle(
                session_factory=session_factory,
                repository_id=repository_id,
            )
        _assert_access_denied(exc_info)

    _deny(MISSING_REPO_ID)
    _deny("88888888-8888-4888-8888-888888888888")  # missing installation row case below

    # Add missing-installation repo for this denial case.
    with session_factory() as session, session.begin():
        session.add(
            Repository(
                id="88888888-8888-4888-8888-888888888888",
                installation_id=INSTALLATION_MISSING_ID,
                github_repo_id=5999,
                name="orphan",
                full_name="octo-active/orphan",
                repo_url="https://github.com/octo-active/orphan",
                default_branch="main",
                is_active=True,
            )
        )
    _deny("88888888-8888-4888-8888-888888888888")

    with session_factory() as session, session.begin():
        inst = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        assert inst is not None
        inst.deleted_at = inst.created_at
    _deny(REPO_ID)

    with session_factory() as session, session.begin():
        inst = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        assert inst is not None
        inst.deleted_at = None
        inst.suspended_at = inst.created_at
    _deny(REPO_ID)

    with session_factory() as session, session.begin():
        inst = session.get(GitHubInstallation, INSTALLATION_ACTIVE_ID)
        assert inst is not None
        inst.deleted_at = inst.created_at
        inst.suspended_at = inst.created_at
    _deny(REPO_ID)
