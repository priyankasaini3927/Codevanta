from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.worker.errors import TerminalJobError
from app.worker.repo_snapshot_ownership import (
    REPO_SNAPSHOT_ACCESS_DENIED_CODE,
    REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE,
    validate_repo_snapshot_ownership,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER_ID = "44444444-4444-4444-8444-444444444444"
THIRD_USER_ID = "55555555-5555-4555-8555-555555555555"
MISSING_USER_ID = "66666666-6666-4666-8666-666666666666"
MISSING_REPO_ID = "77777777-7777-4777-8777-777777777777"
INSTALLATION_A_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
INSTALLATION_B_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbbb"
ACCESS_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
ACCESS_ID_2 = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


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
                User(id=USER_ID, github_user_id=1001, username="alice"),
                User(id=OTHER_USER_ID, github_user_id=1002, username="bob"),
                GitHubInstallation(
                    id=INSTALLATION_A_ID,
                    installation_id=9001,
                    account_login="octo-a",
                    account_type="Organization",
                ),
                GitHubInstallation(
                    id=INSTALLATION_B_ID,
                    installation_id=9002,
                    account_login="octo-b",
                    account_type="Organization",
                ),
                Repository(
                    id=REPO_ID,
                    installation_id=INSTALLATION_A_ID,
                    github_repo_id=5001,
                    name="demo",
                    full_name="octo-a/demo",
                    repo_url="https://github.com/octo-a/demo",
                    default_branch="main",
                    is_active=True,
                ),
                Repository(
                    id=OTHER_REPO_ID,
                    installation_id=INSTALLATION_B_ID,
                    github_repo_id=5002,
                    name="other",
                    full_name="octo-b/other",
                    repo_url="https://github.com/octo-b/other",
                    default_branch="main",
                    is_active=True,
                ),
                UserInstallationAccess(
                    id=ACCESS_ID,
                    user_id=USER_ID,
                    installation_id=INSTALLATION_A_ID,
                    access_role="owner",
                ),
            ]
        )


def _assert_access_denied(exc_info: pytest.ExceptionInfo[TerminalJobError]) -> None:
    error = exc_info.value
    assert isinstance(error, TerminalJobError)
    assert error.code == REPO_SNAPSHOT_ACCESS_DENIED_CODE
    assert error.message == REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE
    assert error.code != "repo_snapshot_owner_unavailable"
    for leaked in (REPO_ID, OTHER_REPO_ID, USER_ID, OTHER_USER_ID, MISSING_USER_ID):
        assert leaked not in error.message
        assert leaked not in str(error.code)


def _assert_no_github_http(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import github_api_client

    def _unexpected(*_args, **_kwargs):
        raise AssertionError("GitHub HTTP must not be called during M3 validation")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)


def test_authorized_active_repository_passes(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_ownership(
        session_factory=session_factory,
        repository_id=REPO_ID,
        user_id=USER_ID,
    )


def test_missing_repository_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=MISSING_REPO_ID,
            user_id=USER_ID,
        )

    _assert_access_denied(exc_info)


def test_inactive_repository_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        repo = session.scalar(select(Repository).where(Repository.id == REPO_ID))
        assert repo is not None
        repo.is_active = False
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=REPO_ID,
            user_id=USER_ID,
        )

    _assert_access_denied(exc_info)


def test_missing_user_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        session.add(
            UserInstallationAccess(
                id=ACCESS_ID_2,
                user_id=MISSING_USER_ID,
                installation_id=INSTALLATION_A_ID,
                access_role="member",
            )
        )
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=REPO_ID,
            user_id=MISSING_USER_ID,
        )

    _assert_access_denied(exc_info)


def test_existing_user_without_access_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=REPO_ID,
            user_id=OTHER_USER_ID,
        )

    _assert_access_denied(exc_info)


def test_different_users_access_row_does_not_authorize_outsider(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=REPO_ID,
            user_id=OTHER_USER_ID,
        )

    _assert_access_denied(exc_info)

    # Authorized user still passes (same DB state).
    validate_repo_snapshot_ownership(
        session_factory=session_factory,
        repository_id=REPO_ID,
        user_id=USER_ID,
    )


def test_multiple_users_on_same_installation_each_authorized_user_passes(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        session.add(
            User(id=THIRD_USER_ID, github_user_id=1003, username="carol"),
        )
        session.add(
            UserInstallationAccess(
                id=ACCESS_ID_2,
                user_id=OTHER_USER_ID,
                installation_id=INSTALLATION_A_ID,
                access_role="member",
            )
        )
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_ownership(
        session_factory=session_factory,
        repository_id=REPO_ID,
        user_id=USER_ID,
    )
    validate_repo_snapshot_ownership(
        session_factory=session_factory,
        repository_id=REPO_ID,
        user_id=OTHER_USER_ID,
    )

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=REPO_ID,
            user_id=THIRD_USER_ID,
        )
    _assert_access_denied(exc_info)


def test_access_to_other_installation_does_not_authorize_repository(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        session.add(
            UserInstallationAccess(
                id=ACCESS_ID_2,
                user_id=OTHER_USER_ID,
                installation_id=INSTALLATION_B_ID,
                access_role="owner",
            )
        )
    _assert_no_github_http(monkeypatch)

    # OTHER_USER can access installation B repo, but not installation A repo.
    validate_repo_snapshot_ownership(
        session_factory=session_factory,
        repository_id=OTHER_REPO_ID,
        user_id=OTHER_USER_ID,
    )
    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=REPO_ID,
            user_id=OTHER_USER_ID,
        )
    _assert_access_denied(exc_info)


def test_repository_installation_change_before_validation_enforces_current_state(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_ownership(
        session_factory=session_factory,
        repository_id=REPO_ID,
        user_id=USER_ID,
    )

    # Simulate ownership/association change after enqueue but before execution.
    with session_factory() as session, session.begin():
        repo = session.scalar(select(Repository).where(Repository.id == REPO_ID))
        assert repo is not None
        repo.installation_id = INSTALLATION_B_ID

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=REPO_ID,
            user_id=USER_ID,
        )
    _assert_access_denied(exc_info)


def test_deleted_access_association_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    validate_repo_snapshot_ownership(
        session_factory=session_factory,
        repository_id=REPO_ID,
        user_id=USER_ID,
    )

    with session_factory() as session, session.begin():
        access = session.scalar(
            select(UserInstallationAccess).where(UserInstallationAccess.id == ACCESS_ID)
        )
        assert access is not None
        session.delete(access)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_repo_snapshot_ownership(
            session_factory=session_factory,
            repository_id=REPO_ID,
            user_id=USER_ID,
        )
    _assert_access_denied(exc_info)


def test_all_denial_cases_share_same_safe_code_and_message(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_no_github_http(monkeypatch)
    _seed_base_graph(session_factory)

    def _run_denial(repository_id: str, user_id: str) -> None:
        with pytest.raises(TerminalJobError) as exc_info:
            validate_repo_snapshot_ownership(
                session_factory=session_factory,
                repository_id=repository_id,
                user_id=user_id,
            )
        _assert_access_denied(exc_info)

    # Missing repo.
    _run_denial(MISSING_REPO_ID, USER_ID)
    # No access association for existing user.
    _run_denial(REPO_ID, OTHER_USER_ID)

    # Inactive repo.
    with session_factory() as session, session.begin():
        repo = session.scalar(select(Repository).where(Repository.id == REPO_ID))
        assert repo is not None
        repo.is_active = False
    _run_denial(REPO_ID, USER_ID)
    with session_factory() as session, session.begin():
        repo = session.scalar(select(Repository).where(Repository.id == REPO_ID))
        assert repo is not None
        repo.is_active = True

    # Missing user row for an access row.
    with session_factory() as session, session.begin():
        session.add(
            UserInstallationAccess(
                id=ACCESS_ID_2,
                user_id=MISSING_USER_ID,
                installation_id=INSTALLATION_A_ID,
                access_role="member",
            )
        )
    _run_denial(REPO_ID, MISSING_USER_ID)

    # Wrong installation access (user exists but only for different installation).
    with session_factory() as session, session.begin():
        session.add(User(id=THIRD_USER_ID, github_user_id=1003, username="carol"))
        session.add(
            UserInstallationAccess(
                id="eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
                user_id=THIRD_USER_ID,
                installation_id=INSTALLATION_B_ID,
                access_role="owner",
            )
        )
    _run_denial(REPO_ID, THIRD_USER_ID)


def test_validator_uses_short_lived_session_and_does_not_commit(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)

    real_factory = session_factory
    created: list[Session] = []
    closed: list[bool] = []

    def _tracking_factory() -> Session:
        session = real_factory()

        def _fail_commit() -> None:
            raise AssertionError("validator must not commit")

        real_close = session.close

        def _close() -> None:
            closed.append(True)
            real_close()

        session.commit = _fail_commit  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        created.append(session)
        return session

    validate_repo_snapshot_ownership(
        session_factory=_tracking_factory,
        repository_id=REPO_ID,
        user_id=USER_ID,
    )

    assert len(created) == 1
    assert closed == [True]
    assert created[0].get_transaction() is None

    # DB state unchanged (no mutations).
    with real_factory() as session:
        repo = session.scalar(select(Repository).where(Repository.id == REPO_ID))
        assert repo is not None
        assert repo.is_active is True


def test_validator_does_not_check_installation_lifecycle_m4_boundary(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """M3 must not enforce installation lifecycle; M4 owns deleted/suspended checks."""
    _seed_base_graph(session_factory)
    _assert_no_github_http(monkeypatch)
    with session_factory() as session, session.begin():
        installation = session.scalar(
            select(GitHubInstallation).where(GitHubInstallation.id == INSTALLATION_A_ID)
        )
        assert installation is not None
        installation.deleted_at = installation.created_at
        installation.suspended_at = installation.created_at

    # M3 ownership/eligibility is still satisfied; lifecycle is deferred to M4.
    validate_repo_snapshot_ownership(
        session_factory=session_factory,
        repository_id=REPO_ID,
        user_id=USER_ID,
    )
