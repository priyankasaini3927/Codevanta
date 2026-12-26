"""Focused tests for database-only API installation lifecycle validation."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime

import httpx
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.exceptions import NotFoundError
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.services.repository_installation_service import (
    require_active_repository_installation,
)

ACTIVE_INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DELETED_INSTALLATION_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbbb"
SUSPENDED_INSTALLATION_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
BOTH_INSTALLATION_ID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
MISSING_INSTALLATION_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
REPO_ID = "11111111-1111-4111-8111-111111111111"
MISSING_REPO_ID = "77777777-7777-4777-8777-777777777777"


@pytest.fixture
def install_db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    GitHubInstallation.__table__.create(engine)
    Repository.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _add_installation(
    db: Session,
    installation_id: str,
    external_id: int,
    *,
    deleted: bool = False,
    suspended: bool = False,
) -> GitHubInstallation:
    installation = GitHubInstallation(
        id=installation_id,
        installation_id=external_id,
        account_login="octo",
        account_type="Organization",
        deleted_at=datetime(2026, 12, 26, 10, 0, 0) if deleted else None,
        suspended_at=datetime(2026, 12, 26, 11, 0, 0) if suspended else None,
    )
    db.add(installation)
    db.commit()
    return installation


def _add_repository(
    db: Session,
    repository_id: str,
    installation_id: str,
    github_repo_id: int,
) -> Repository:
    repo = Repository(
        id=repository_id,
        installation_id=installation_id,
        github_repo_id=github_repo_id,
        name=f"repo-{github_repo_id}",
        full_name=f"octo/repo-{github_repo_id}",
        repo_url=f"https://github.com/octo/repo-{github_repo_id}",
        default_branch="main",
    )
    db.add(repo)
    db.commit()
    return repo


def _seed_installations(db: Session) -> None:
    _add_installation(db, ACTIVE_INSTALLATION_ID, 9001)
    _add_installation(db, DELETED_INSTALLATION_ID, 9002, deleted=True)
    _add_installation(db, SUSPENDED_INSTALLATION_ID, 9003, suspended=True)
    _add_installation(db, BOTH_INSTALLATION_ID, 9004, deleted=True, suspended=True)


def _assert_same_not_found(error: NotFoundError, reference: NotFoundError) -> None:
    assert type(error) is NotFoundError
    assert (error.status_code, error.code, error.message, error.headers) == (
        reference.status_code,
        reference.code,
        reference.message,
        reference.headers,
    )


def test_active_installation_passes(install_db: Session) -> None:
    _seed_installations(install_db)
    _add_repository(install_db, REPO_ID, ACTIVE_INSTALLATION_ID, 5001)

    assert (
        require_active_repository_installation(install_db, repository_id=REPO_ID)
        == REPO_ID
    )


def test_deleted_installation_is_rejected(install_db: Session) -> None:
    _seed_installations(install_db)
    _add_repository(install_db, REPO_ID, DELETED_INSTALLATION_ID, 5001)

    with pytest.raises(NotFoundError):
        require_active_repository_installation(install_db, repository_id=REPO_ID)


def test_suspended_installation_is_rejected(install_db: Session) -> None:
    _seed_installations(install_db)
    _add_repository(install_db, REPO_ID, SUSPENDED_INSTALLATION_ID, 5001)

    with pytest.raises(NotFoundError):
        require_active_repository_installation(install_db, repository_id=REPO_ID)


def test_installation_with_both_lifecycle_timestamps_is_rejected(
    install_db: Session,
) -> None:
    _seed_installations(install_db)
    _add_repository(install_db, REPO_ID, BOTH_INSTALLATION_ID, 5001)

    with pytest.raises(NotFoundError):
        require_active_repository_installation(install_db, repository_id=REPO_ID)


def test_missing_repository_is_rejected(install_db: Session) -> None:
    _seed_installations(install_db)

    with pytest.raises(NotFoundError):
        require_active_repository_installation(
            install_db, repository_id=MISSING_REPO_ID
        )


def test_missing_associated_installation_is_rejected(install_db: Session) -> None:
    _add_repository(install_db, REPO_ID, MISSING_INSTALLATION_ID, 5001)

    with pytest.raises(NotFoundError):
        require_active_repository_installation(install_db, repository_id=REPO_ID)


def test_rejection_cases_produce_indistinguishable_safe_errors(
    install_db: Session,
) -> None:
    _seed_installations(install_db)
    _add_repository(install_db, REPO_ID, ACTIVE_INSTALLATION_ID, 5001)
    _add_repository(install_db, "repo-deleted", DELETED_INSTALLATION_ID, 5002)
    _add_repository(install_db, "repo-suspended", SUSPENDED_INSTALLATION_ID, 5003)
    _add_repository(install_db, "repo-both", BOTH_INSTALLATION_ID, 5004)
    _add_repository(install_db, "repo-missing-install", MISSING_INSTALLATION_ID, 5005)

    with pytest.raises(NotFoundError) as reference_exc:
        require_active_repository_installation(
            install_db, repository_id=MISSING_REPO_ID
        )
    reference = reference_exc.value

    for rejected_repository_id in (
        "repo-deleted",
        "repo-suspended",
        "repo-both",
        "repo-missing-install",
    ):
        with pytest.raises(NotFoundError) as exc_info:
            require_active_repository_installation(
                install_db, repository_id=rejected_repository_id
            )
        _assert_same_not_found(exc_info.value, reference)

    # The active installation of the same repository is unaffected by failures.
    assert (
        require_active_repository_installation(install_db, repository_id=REPO_ID)
        == REPO_ID
    )


def test_repository_reassociated_to_deleted_installation_is_rejected(
    install_db: Session,
) -> None:
    _seed_installations(install_db)
    repo = _add_repository(install_db, REPO_ID, ACTIVE_INSTALLATION_ID, 5001)
    assert (
        require_active_repository_installation(install_db, repository_id=REPO_ID)
        == REPO_ID
    )

    repo.installation_id = DELETED_INSTALLATION_ID
    install_db.commit()

    with pytest.raises(NotFoundError):
        require_active_repository_installation(install_db, repository_id=REPO_ID)


def test_repository_reassociated_to_active_installation_passes(
    install_db: Session,
) -> None:
    _seed_installations(install_db)
    repo = _add_repository(install_db, REPO_ID, SUSPENDED_INSTALLATION_ID, 5001)
    with pytest.raises(NotFoundError):
        require_active_repository_installation(install_db, repository_id=REPO_ID)

    repo.installation_id = ACTIVE_INSTALLATION_ID
    install_db.commit()

    assert (
        require_active_repository_installation(install_db, repository_id=REPO_ID)
        == REPO_ID
    )


def test_no_github_http_calls_during_validation(
    install_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_installations(install_db)
    _add_repository(install_db, REPO_ID, ACTIVE_INSTALLATION_ID, 5001)
    _add_repository(install_db, "repo-deleted", DELETED_INSTALLATION_ID, 5002)

    def _unexpected_http(*args, **kwargs):
        raise AssertionError("GitHub HTTP call attempted")

    monkeypatch.setattr(httpx.Client, "send", _unexpected_http)
    monkeypatch.setattr(httpx.AsyncClient, "send", _unexpected_http)

    assert (
        require_active_repository_installation(install_db, repository_id=REPO_ID)
        == REPO_ID
    )
    with pytest.raises(NotFoundError):
        require_active_repository_installation(install_db, repository_id="repo-deleted")


def test_query_is_bounded_and_selects_only_repository_id(
    install_db: Session,
) -> None:
    _seed_installations(install_db)
    _add_repository(install_db, REPO_ID, ACTIVE_INSTALLATION_ID, 5001)
    statements: list[str] = []

    @event.listens_for(install_db.bind, "before_cursor_execute")
    def _record_sql(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    assert (
        require_active_repository_installation(install_db, repository_id=REPO_ID)
        == REPO_ID
    )

    assert len(statements) == 1
    sql = statements[0].lower()
    assert "select repositories.id" in sql
    assert "join github_installations" in sql
    assert "deleted_at is null" in sql
    assert "suspended_at is null" in sql
    assert "limit" in sql


def test_caller_owned_session_remains_usable_after_validation(
    install_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_installations(install_db)
    _add_repository(install_db, REPO_ID, ACTIVE_INSTALLATION_ID, 5001)

    monkeypatch.setattr(
        install_db,
        "commit",
        lambda *args, **kwargs: pytest.fail("service committed caller session"),
    )
    monkeypatch.setattr(
        install_db,
        "rollback",
        lambda *args, **kwargs: pytest.fail("service rolled back caller session"),
    )
    monkeypatch.setattr(
        install_db,
        "close",
        lambda *args, **kwargs: pytest.fail("service closed caller session"),
    )

    assert (
        require_active_repository_installation(install_db, repository_id=REPO_ID)
        == REPO_ID
    )
    with pytest.raises(NotFoundError):
        require_active_repository_installation(
            install_db, repository_id=MISSING_REPO_ID
        )

    assert (
        install_db.scalar(select(Repository.id).where(Repository.id == REPO_ID))
        == REPO_ID
    )
