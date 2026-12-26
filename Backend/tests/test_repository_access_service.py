"""Focused tests for database-only API repository ownership authorization."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.exceptions import NotFoundError
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.repository_access_service import require_repository_access


@pytest.fixture
def access_db() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        User.__table__,
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        Repository.__table__,
    ):
        table.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _add_user(db: Session, user_id: str, github_user_id: int, username: str) -> User:
    user = User(id=user_id, github_user_id=github_user_id, username=username)
    db.add(user)
    db.commit()
    return user


def _add_installation(db: Session, installation_id: int) -> GitHubInstallation:
    installation = GitHubInstallation(
        id=f"installation-{installation_id}",
        installation_id=installation_id,
        account_login="octo",
        account_type="Organization",
    )
    db.add(installation)
    db.commit()
    return installation


def _add_access(
    db: Session, user_id: str, installation: GitHubInstallation, *, role: str = "owner"
) -> UserInstallationAccess:
    access = UserInstallationAccess(
        id=f"access-{user_id}-{installation.installation_id}",
        user_id=user_id,
        installation_id=installation.id,
        access_role=role,
    )
    db.add(access)
    db.commit()
    return access


def _add_repository(
    db: Session, repository_id: str, installation: GitHubInstallation, github_id: int
) -> Repository:
    repo = Repository(
        id=repository_id,
        installation_id=installation.id,
        github_repo_id=github_id,
        name=f"repo-{github_id}",
        full_name=f"octo/repo-{github_id}",
        repo_url=f"https://github.com/octo/repo-{github_id}",
        default_branch="main",
    )
    db.add(repo)
    db.commit()
    return repo


def _seed_two_users(access_db: Session):
    alice = _add_user(access_db, "user-alice", 1, "alice")
    bob = _add_user(access_db, "user-bob", 2, "bob")
    inst_a = _add_installation(access_db, 1001)
    inst_b = _add_installation(access_db, 1002)
    repo_a = _add_repository(access_db, "repo-a", inst_a, 5001)
    repo_b = _add_repository(access_db, "repo-b", inst_b, 5002)
    return alice, bob, inst_a, inst_b, repo_a, repo_b


def test_user_with_installation_access_can_access_repository(
    access_db: Session,
) -> None:
    alice, _, inst_a, _, repo_a, _ = _seed_two_users(access_db)
    _add_access(access_db, alice.id, inst_a)

    assert (
        require_repository_access(access_db, user=alice, repository_id=repo_a.id)
        == repo_a.id
    )


def test_user_without_association_is_rejected(access_db: Session) -> None:
    alice, bob, inst_a, _, repo_a, _ = _seed_two_users(access_db)
    _add_access(access_db, alice.id, inst_a)

    with pytest.raises(NotFoundError):
        require_repository_access(access_db, user=bob, repository_id=repo_a.id)


def test_unknown_repository_is_rejected(access_db: Session) -> None:
    alice, _, inst_a, _, _, _ = _seed_two_users(access_db)
    _add_access(access_db, alice.id, inst_a)

    with pytest.raises(NotFoundError):
        require_repository_access(access_db, user=alice, repository_id="does-not-exist")


def test_two_users_cannot_access_each_others_repositories_without_association(
    access_db: Session,
) -> None:
    alice, bob, inst_a, inst_b, repo_a, repo_b = _seed_two_users(access_db)
    _add_access(access_db, alice.id, inst_a)
    _add_access(access_db, bob.id, inst_b)

    assert (
        require_repository_access(access_db, user=alice, repository_id=repo_a.id)
        == repo_a.id
    )
    assert (
        require_repository_access(access_db, user=bob, repository_id=repo_b.id)
        == repo_b.id
    )

    with pytest.raises(NotFoundError):
        require_repository_access(access_db, user=alice, repository_id=repo_b.id)
    with pytest.raises(NotFoundError):
        require_repository_access(access_db, user=bob, repository_id=repo_a.id)

    _add_access(access_db, bob.id, inst_a)
    assert (
        require_repository_access(access_db, user=bob, repository_id=repo_a.id)
        == repo_a.id
    )


def test_multiple_installation_access_associations_do_not_misauthorize(
    access_db: Session,
) -> None:
    alice, bob, inst_a, inst_b, repo_a, repo_b = _seed_two_users(access_db)
    inst_c = _add_installation(access_db, 1003)
    repo_c = _add_repository(access_db, "repo-c", inst_c, 5003)
    _add_access(access_db, alice.id, inst_a)
    _add_access(access_db, alice.id, inst_b, role="admin")
    _add_access(access_db, bob.id, inst_b)

    assert (
        require_repository_access(access_db, user=alice, repository_id=repo_a.id)
        == repo_a.id
    )
    assert (
        require_repository_access(access_db, user=alice, repository_id=repo_b.id)
        == repo_b.id
    )

    with pytest.raises(NotFoundError):
        require_repository_access(access_db, user=alice, repository_id=repo_c.id)
    with pytest.raises(NotFoundError):
        require_repository_access(access_db, user=bob, repository_id=repo_a.id)


def test_unknown_and_unauthorized_repository_are_indistinguishable(
    access_db: Session,
) -> None:
    alice, bob, inst_a, _, repo_a, _ = _seed_two_users(access_db)
    _add_access(access_db, alice.id, inst_a)

    with pytest.raises(NotFoundError) as unknown_exc:
        require_repository_access(access_db, user=bob, repository_id="unknown-repo")
    with pytest.raises(NotFoundError) as unauthorized_exc:
        require_repository_access(access_db, user=bob, repository_id=repo_a.id)

    unknown, unauthorized = unknown_exc.value, unauthorized_exc.value
    assert type(unknown) is NotFoundError
    assert type(unauthorized) is NotFoundError
    assert (unknown.status_code, unknown.code, unknown.message, unknown.headers) == (
        unauthorized.status_code,
        unauthorized.code,
        unauthorized.message,
        unauthorized.headers,
    )


def test_require_repository_access_makes_no_github_api_calls(
    access_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob, inst_a, _, repo_a, _ = _seed_two_users(access_db)
    _add_access(access_db, alice.id, inst_a)

    def _unexpected_http(*args, **kwargs):
        raise AssertionError("GitHub API call attempted")

    monkeypatch.setattr(httpx.Client, "send", _unexpected_http)

    assert (
        require_repository_access(access_db, user=alice, repository_id=repo_a.id)
        == repo_a.id
    )
    with pytest.raises(NotFoundError):
        require_repository_access(access_db, user=bob, repository_id=repo_a.id)


def test_authorization_query_is_bounded_and_selects_only_repository_id(
    access_db: Session,
) -> None:
    alice, _, inst_a, _, repo_a, _ = _seed_two_users(access_db)
    _add_access(access_db, alice.id, inst_a)
    statements: list[str] = []

    @event.listens_for(access_db.bind, "before_cursor_execute")
    def _record_sql(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    assert (
        require_repository_access(access_db, user=alice, repository_id=repo_a.id)
        == repo_a.id
    )

    assert len(statements) == 1
    sql = statements[0].lower()
    assert "select repositories.id" in sql
    assert "join user_installation_access" in sql
    assert "limit" in sql
