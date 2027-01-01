from __future__ import annotations

from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.api.v1.installations import get_github_api_client
from app.core.exceptions import GitHubAppProviderError
from app.database.session import get_db
from app.main import create_app
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.models.user_session import UserSession

USER_ID = "11111111-1111-4111-8111-111111111111"
OTHER_USER_ID = "22222222-2222-4222-8222-222222222222"
INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REPO_ID = "33333333-3333-4333-8333-333333333333"

URL = "/api/v1/pull-requests"


class FakeGitHubApiClient:
    def __init__(self, pull_requests=None):
        self.pull_requests = pull_requests or []
        self.responses = {}
        self.fail_paths = set()
        self.calls = []

    def get_paginated_list(self, installation_id, path, params=None):
        self.calls.append((installation_id, path, params))

        if path in self.fail_paths:
            raise GitHubAppProviderError()

        return self.responses.get(path, self.pull_requests)


@pytest.fixture
def api_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _disable_pysqlite_implicit_begin(dbapi_connection, _connection_record):
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _emit_explicit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    for table in (
        User.__table__,
        UserSession.__table__,
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        Repository.__table__,
    ):
        table.create(engine)

    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def api_db(api_engine) -> Session:
    session = sessionmaker(
        bind=api_engine,
        autoflush=False,
        expire_on_commit=False,
    )()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def api_settings(test_settings):
    return test_settings.model_copy(
        update={"TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode("utf-8")}
    )


@pytest.fixture
def api_state(api_db):
    user = User(id=USER_ID, github_user_id=1, username="alice")
    other_user = User(id=OTHER_USER_ID, github_user_id=2, username="bob")

    installation = GitHubInstallation(
        id=INSTALLATION_ID,
        installation_id=777,
        account_login="octo",
        account_type="Organization",
    )

    access = UserInstallationAccess(
        id="access-1",
        user_id=USER_ID,
        installation_id=INSTALLATION_ID,
        access_role="owner",
    )

    repository = Repository(
        id=REPO_ID,
        installation_id=INSTALLATION_ID,
        github_repo_id=5001,
        name="demo",
        full_name="octo/demo",
        repo_url="https://github.com/octo/demo",
        default_branch="main",
    )

    api_db.add_all([user, other_user, installation, access, repository])
    api_db.commit()

    return {
        "user": user,
        "current": user,
        "other": other_user,
        "installation": installation,
        "repository": repository,
    }


@pytest.fixture
def fake_github():
    return FakeGitHubApiClient()


@pytest.fixture
def api_client(api_db, api_settings, api_state, fake_github):
    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db
    application.dependency_overrides[get_current_user] = lambda: api_state["current"]
    application.dependency_overrides[get_github_api_client] = lambda: fake_github

    with TestClient(application, raise_server_exceptions=False) as client:
        yield client

    application.dependency_overrides.clear()


def _pull_request(number, state, updated_at, merged_at=None):
    return {
        "id": number + 1000,
        "number": number,
        "title": f"Pull request {number}",
        "body": f"Description for PR {number}",
        "state": state,
        "draft": False,
        "html_url": f"https://github.com/octo/demo/pull/{number}",
        "user": {
            "login": "alice",
            "avatar_url": "https://avatars.githubusercontent.com/u/1",
            "html_url": "https://github.com/alice",
        },
        "head": {"ref": f"feature-{number}"},
        "base": {"ref": "main"},
        "created_at": "2026-12-30T10:00:00Z",
        "updated_at": updated_at,
        "closed_at": merged_at or (updated_at if state == "closed" else None),
        "merged_at": merged_at,
    }


def _add_repository(
    api_db,
    *,
    repository_id,
    installation_id,
    github_installation_id,
    full_name,
    user_id=USER_ID,
):
    installation = GitHubInstallation(
        id=installation_id,
        installation_id=github_installation_id,
        account_login=full_name.split("/")[0],
        account_type="Organization",
    )

    access = UserInstallationAccess(
        id=f"access-{installation_id}",
        user_id=user_id,
        installation_id=installation_id,
        access_role="owner",
    )

    repository = Repository(
        id=repository_id,
        installation_id=installation_id,
        github_repo_id=github_installation_id + 1000,
        name=full_name.split("/")[1],
        full_name=full_name,
        repo_url=f"https://github.com/{full_name}",
        default_branch="main",
    )

    api_db.add_all([installation, access, repository])
    api_db.commit()

    return installation, repository


def test_pull_requests_dashboard_returns_real_github_data(api_client, fake_github):
    fake_github.pull_requests = [
        _pull_request(10, "open", "2026-12-31T10:00:00Z"),
        _pull_request(
            11,
            "closed",
            "2026-12-30T10:00:00Z",
            merged_at="2026-12-30T10:00:00Z",
        ),
        _pull_request(12, "closed", "2026-12-29T10:00:00Z"),
    ]

    response = api_client.get(URL)

    assert response.status_code == 200, response.text
    envelope = response.json()

    assert envelope["success"] is True
    data = envelope["data"]
    assert data["has_partial_failures"] is False
    assert data["failed_repositories"] == []

    assert data["total"] == 3
    assert data["open"] == 1
    assert data["merged"] == 1
    assert data["closed"] == 1

    pull_requests = data["pull_requests"]
    assert [pr["number"] for pr in pull_requests] == [10, 11, 12]
    assert [pr["state"] for pr in pull_requests] == [
        "open",
        "merged",
        "closed",
    ]

    assert pull_requests[0]["author"]["login"] == "alice"
    assert pull_requests[0]["source_branch"] == "feature-10"
    assert pull_requests[0]["target_branch"] == "main"
    assert pull_requests[0]["repository"]["repository_full_name"] == "octo/demo"

    assert fake_github.calls == [
        (
            777,
            "/repos/octo/demo/pulls",
            {"state": "all", "per_page": 100},
        )
    ]


def test_pull_requests_dashboard_reports_malformed_individual_records(
    api_client, fake_github
):
    valid_pull_request = _pull_request(
        30,
        "open",
        "2026-12-31T10:00:00Z",
    )

    malformed_pull_request = _pull_request(
        31,
        "open",
        "2026-12-31T11:00:00Z",
    )
    malformed_pull_request["user"] = None

    fake_github.pull_requests = [
        valid_pull_request,
        malformed_pull_request,
        {"invalid": "record"},
    ]

    response = api_client.get(URL)

    assert response.status_code == 200, response.text
    data = response.json()["data"]

    assert data["has_partial_failures"] is True
    assert data["failed_repositories"] == ["octo/demo"]
    assert data["total"] == 1
    assert data["open"] == 1
    assert data["merged"] == 0
    assert data["closed"] == 0
    assert [pr["number"] for pr in data["pull_requests"]] == [30]


def test_pull_requests_dashboard_only_fetches_accessible_repositories(
    api_client, api_db, fake_github
):
    inaccessible_installation = GitHubInstallation(
        id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        installation_id=888,
        account_login="private-org",
        account_type="Organization",
    )

    inaccessible_repository = Repository(
        id="44444444-4444-4444-8444-444444444444",
        installation_id=inaccessible_installation.id,
        github_repo_id=5002,
        name="private",
        full_name="private-org/private",
        repo_url="https://github.com/private-org/private",
        default_branch="main",
    )

    api_db.add_all([inaccessible_installation, inaccessible_repository])
    api_db.commit()

    response = api_client.get(URL)

    assert response.status_code == 200, response.text
    assert len(fake_github.calls) == 1
    assert fake_github.calls[0][1] == "/repos/octo/demo/pulls"


def test_pull_requests_dashboard_requires_authentication(api_db, api_settings):
    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db

    try:
        with TestClient(
            application,
            raise_server_exceptions=False,
        ) as client:
            response = client.get(URL)
    finally:
        application.dependency_overrides.clear()

    assert response.status_code == 401
    assert response.json()["success"] is False


def test_pull_requests_dashboard_returns_empty_result_without_repositories(
    api_client, api_db
):
    access = api_db.query(UserInstallationAccess).filter_by(user_id=USER_ID).first()
    assert access is not None

    api_db.delete(access)
    api_db.commit()

    response = api_client.get(URL)

    assert response.status_code == 200, response.text
    data = response.json()["data"]

    assert data["total"] == 0
    assert data["open"] == 0
    assert data["merged"] == 0
    assert data["closed"] == 0
    assert data["pull_requests"] == []


def test_pull_requests_dashboard_continues_when_one_repository_fails(
    api_client, api_db, fake_github
):
    _add_repository(
        api_db,
        repository_id="55555555-5555-4555-8555-555555555555",
        installation_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        github_installation_id=999,
        full_name="octo/second",
    )

    fake_github.fail_paths.add("/repos/octo/demo/pulls")
    fake_github.responses["/repos/octo/second/pulls"] = [
        _pull_request(20, "open", "2026-12-31T12:00:00Z")
    ]

    response = api_client.get(URL)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["has_partial_failures"] is True
    assert data["failed_repositories"] == ["octo/demo"]

    assert data["total"] == 1
    assert data["open"] == 1
    assert data["merged"] == 0
    assert data["closed"] == 0
    assert [pr["number"] for pr in data["pull_requests"]] == [20]
    assert data["pull_requests"][0]["repository"]["repository_full_name"] == (
        "octo/second"
    )

    assert len(fake_github.calls) == 2


def test_pull_requests_dashboard_returns_empty_result_when_all_repositories_fail(
    api_client, api_db, fake_github
):
    _add_repository(
        api_db,
        repository_id="55555555-5555-4555-8555-555555555555",
        installation_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        github_installation_id=999,
        full_name="octo/second",
    )

    fake_github.fail_paths.update(
        {
            "/repos/octo/demo/pulls",
            "/repos/octo/second/pulls",
        }
    )

    response = api_client.get(URL)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["has_partial_failures"] is True
    assert set(data["failed_repositories"]) == {
        "octo/demo",
        "octo/second",
    }

    assert data["total"] == 0
    assert data["open"] == 0
    assert data["merged"] == 0
    assert data["closed"] == 0
    assert data["pull_requests"] == []

    assert len(fake_github.calls) == 2


def test_pull_requests_dashboard_skips_deleted_and_suspended_installations(
    api_client, api_db, fake_github
):
    deleted_installation, _ = _add_repository(
        api_db,
        repository_id="55555555-5555-4555-8555-555555555555",
        installation_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        github_installation_id=999,
        full_name="deleted-org/deleted-repo",
    )

    suspended_installation, _ = _add_repository(
        api_db,
        repository_id="66666666-6666-4666-8666-666666666666",
        installation_id="dddddddd-dddd-4ddd-8ddd-dddddddddddd",
        github_installation_id=1000,
        full_name="suspended-org/suspended-repo",
    )

    now = datetime.now(UTC)
    deleted_installation.deleted_at = now
    suspended_installation.suspended_at = now
    api_db.commit()

    response = api_client.get(URL)

    assert response.status_code == 200, response.text
    assert len(fake_github.calls) == 1
    assert fake_github.calls[0][1] == "/repos/octo/demo/pulls"
