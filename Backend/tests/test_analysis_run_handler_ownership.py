"""Focused Microtask 3 tests for the analysis-run M3 ownership boundary.

Uses the same in-memory SQLite and explicit-BEGIN pattern as the existing M3
ownership tests. Does not exercise M4 lifecycle, GitHub HTTP, snapshot
retrieval, code understanding, analysis execution, or persistence.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.schemas.job import AnalysisRunPayload
from app.worker import analysis_run_handler
from app.worker.errors import TerminalJobError
from app.worker.repo_snapshot_ownership import (
    REPO_SNAPSHOT_ACCESS_DENIED_CODE,
    REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE,
    validate_repo_snapshot_ownership_in_session,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER_ID = "44444444-4444-4444-8444-444444444444"
MISSING_USER_ID = "66666666-6666-4666-8666-666666666666"
MISSING_REPO_ID = "77777777-7777-4777-8777-777777777777"
INSTALLATION_A_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
INSTALLATION_B_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbbb"
ACCESS_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
ACCESS_ID_2 = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
COMMIT_SHA = "a" * 40
_FORBIDDEN_LEAK_FRAGMENTS = (
    REPO_ID,
    OTHER_REPO_ID,
    USER_ID,
    OTHER_USER_ID,
    MISSING_USER_ID,
    MISSING_REPO_ID,
    INSTALLATION_A_ID,
    INSTALLATION_B_ID,
    "octo-a",
    "octo-b",
    "demo",
    "alice",
    "bob",
    COMMIT_SHA,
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
    ):
        table.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def session_factory(engine) -> Iterator[sessionmaker[Session]]:
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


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


def _payload(
    repository_id: str = REPO_ID, user_id: str = USER_ID
) -> AnalysisRunPayload:
    return AnalysisRunPayload.model_validate(
        {
            "repository_id": repository_id,
            "user_id": user_id,
            "commit_sha": COMMIT_SHA,
        }
    )


def _assert_access_denied(exc_info: pytest.ExceptionInfo[TerminalJobError]) -> None:
    error = exc_info.value
    assert isinstance(error, TerminalJobError)
    assert error.code == REPO_SNAPSHOT_ACCESS_DENIED_CODE
    assert error.message == REPO_SNAPSHOT_ACCESS_DENIED_MESSAGE
    for fragment in _FORBIDDEN_LEAK_FRAGMENTS:
        assert fragment not in error.message
        assert fragment not in error.code
        assert fragment not in str(error)


def _forbid_external_and_downstream_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import (
        analysis_persistence_service,
        code_analysis_service,
        code_understanding_service,
        github_api_client,
        repository_snapshot_store,
    )

    def _unexpected(*_args, **_kwargs):
        raise AssertionError("ownership boundary must not trigger downstream work")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "get", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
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


def test_authorized_repository_ownership_passes_without_payload_mutation(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)
    payload = _payload()
    before = payload.model_dump()

    analysis_run_handler.validate_analysis_run_ownership(
        session_factory=session_factory, payload=payload
    )

    assert payload.model_dump() == before


def test_existing_m3_predicate_is_invoked_with_payload_identities(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        analysis_run_handler.validate_repo_snapshot_ownership_in_session
        is validate_repo_snapshot_ownership_in_session
    )
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)
    calls: list[tuple[str, str]] = []
    real_predicate = validate_repo_snapshot_ownership_in_session

    def _spy(session: Session, *, repository_id: str, user_id: str) -> None:
        calls.append((repository_id, user_id))
        real_predicate(session, repository_id=repository_id, user_id=user_id)

    monkeypatch.setattr(
        analysis_run_handler, "validate_repo_snapshot_ownership_in_session", _spy
    )

    analysis_run_handler.validate_analysis_run_ownership(
        session_factory=session_factory, payload=_payload()
    )

    assert calls == [(REPO_ID, USER_ID)]


def test_inactive_repository_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    with session_factory() as session, session.begin():
        repo = session.scalar(select(Repository).where(Repository.id == REPO_ID))
        assert repo is not None
        repo.is_active = False
    _forbid_external_and_downstream_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=session_factory, payload=_payload()
        )

    _assert_access_denied(exc_info)


def test_missing_repository_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=session_factory,
            payload=_payload(repository_id=MISSING_REPO_ID),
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
    _forbid_external_and_downstream_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=session_factory, payload=_payload(user_id=MISSING_USER_ID)
        )

    _assert_access_denied(exc_info)


def test_existing_user_without_access_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=session_factory, payload=_payload(user_id=OTHER_USER_ID)
        )

    _assert_access_denied(exc_info)


def test_denial_after_revoked_access_reflects_current_state(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)
    payload = _payload()

    analysis_run_handler.validate_analysis_run_ownership(
        session_factory=session_factory, payload=payload
    )

    with session_factory() as session, session.begin():
        access = session.scalar(
            select(UserInstallationAccess).where(UserInstallationAccess.id == ACCESS_ID)
        )
        assert access is not None
        session.delete(access)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=session_factory, payload=payload
        )

    _assert_access_denied(exc_info)


def test_boundary_uses_short_lived_read_only_session(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)
    real_factory = session_factory
    created: list[Session] = []
    closed: list[bool] = []

    def _tracking_factory() -> Session:
        session = real_factory()

        def _fail_commit() -> None:
            raise AssertionError("ownership boundary must not commit")

        real_close = session.close

        def _close() -> None:
            closed.append(True)
            real_close()

        session.commit = _fail_commit  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        created.append(session)
        return session

    analysis_run_handler.validate_analysis_run_ownership(
        session_factory=_tracking_factory, payload=_payload()
    )

    assert len(created) == 1
    assert closed == [True]
    assert created[0].get_transaction() is None


def test_different_installation_access_is_denied_safely(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=session_factory,
            payload=_payload(repository_id=OTHER_REPO_ID),
        )

    _assert_access_denied(exc_info)


def test_session_cleanup_occurs_when_ownership_is_denied(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_base_graph(session_factory)
    _forbid_external_and_downstream_work(monkeypatch)
    real_factory = session_factory
    created: list[Session] = []
    rollbacks: list[Session] = []
    closes: list[Session] = []
    commits: list[Session] = []

    def _tracking_factory() -> Session:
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
            raise AssertionError("ownership boundary must not commit")

        session.rollback = _rollback  # type: ignore[method-assign]
        session.close = _close  # type: ignore[method-assign]
        session.commit = _fail_commit  # type: ignore[method-assign]
        created.append(session)
        return session

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_ownership(
            session_factory=_tracking_factory,
            payload=_payload(user_id=OTHER_USER_ID),
        )

    _assert_access_denied(exc_info)
    assert len(created) == 1
    assert len(rollbacks) == 1
    assert len(closes) == 1
    assert len(commits) == 0
    assert rollbacks == created
    assert closes == created
    assert created[0].get_transaction() is None
