from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.installations import (
    get_current_user,
    get_github_api_client,
    get_repository_service,
)
from app.core.config import Settings
from app.core.exceptions import GitHubAppProviderError, NotFoundError
from app.core.repository_metadata import (
    InvalidRepositoryMetadataError,
    is_valid_repository_html_url,
    parse_github_repository,
)
from app.core.security import generate_csrf_token
from app.database.session import get_db
from app.main import create_app
from app.models.github_installation import GitHubInstallation
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.github_api_client import GitHubApiClient
from app.services.github_app_service import InstallationAccessToken
from app.services.repository_service import RepositoryService


@pytest.fixture
def repo_db() -> Session:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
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


@pytest.fixture
def repo_settings() -> Settings:
    return Settings(
        APP_ENV="development",
        GITHUB_APP_ID="12345",
        GITHUB_APP_SLUG="codevanta-test",
        GITHUB_API_BASE_URL="https://api.github.com",
        TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        FRONTEND_URL="http://localhost:5173",
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )


def make_user(db, user_id, github_id, username):
    user = User(id=user_id, github_user_id=github_id, username=username)
    db.add(user)
    db.commit()
    return user


def seed_installation(db, *, installation_id=777, owner_id="user-a"):
    installation = GitHubInstallation(
        id=f"local-{installation_id}",
        installation_id=installation_id,
        account_login="octo",
        account_type="Organization",
    )
    db.add(installation)
    db.flush()
    if owner_id:
        db.add(
            UserInstallationAccess(
                id=f"access-{installation_id}",
                user_id=owner_id,
                installation_id=installation.id,
                access_role="owner",
            )
        )
    db.commit()
    return installation


def seed_repo(
    db,
    installation,
    github_id=5001,
    *,
    name="demo",
    is_active=True,
    last_analyzed_at=None,
):
    repo = Repository(
        id=f"local-repo-{github_id}",
        installation_id=installation.id,
        github_repo_id=github_id,
        name=name,
        full_name=f"octo/{name}",
        repo_url=f"https://github.com/octo/{name}",
        default_branch="main",
        language="Python",
        is_active=is_active,
        last_analyzed_at=last_analyzed_at,
    )
    db.add(repo)
    db.commit()
    return repo


def gh_repo(repo_id=5002, name="new-repo", **overrides):
    payload = {
        "id": repo_id,
        "name": name,
        "full_name": f"octo/{name}",
        "html_url": f"https://github.com/octo/{name}",
        "default_branch": "main",
        "language": "Python",
    }
    payload.update(overrides)
    return payload


class FakeGitHubClient:
    def __init__(self, items=None, error=None):
        self.items = items if items is not None else []
        self.error = error
        self.calls = []

    def get_paginated_list(self, installation_id, path, *, params=None, items_key=None):
        self.calls.append((installation_id, path, params, items_key))
        if self.error is not None:
            raise self.error
        return list(self.items)


def make_service(db, settings, fake=None):
    return RepositoryService(db, settings, api_client=fake or FakeGitHubClient())


# --- listing (service) ---


def test_list_repositories_returns_all_ordered_by_full_name(
    repo_db, repo_settings
) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    installation = seed_installation(repo_db)
    seed_repo(repo_db, installation, 5002, name="zeta")
    seed_repo(repo_db, installation, 5001, name="alpha", is_active=False)
    service = make_service(repo_db, repo_settings)

    rows = service.list_repositories(user_a, 777)
    assert [r.full_name for r in rows] == ["octo/alpha", "octo/zeta"]
    assert rows[0].is_active is False


def test_list_repositories_rejects_non_owner_and_unknown(
    repo_db, repo_settings
) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    user_b = make_user(repo_db, "user-b", 2, "bob")
    seed_installation(repo_db)
    service = make_service(repo_db, repo_settings)
    with pytest.raises(NotFoundError):
        service.list_repositories(user_b, 777)
    with pytest.raises(NotFoundError):
        service.list_repositories(user_a, 31337)


# --- sync (service) ---


def test_sync_inserts_updates_reactivates_and_deactivates(
    repo_db, repo_settings
) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    installation = seed_installation(repo_db)
    analyzed_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    seed_repo(
        repo_db,
        installation,
        5001,
        name="demo",
        is_active=False,
        last_analyzed_at=analyzed_at,
    )
    seed_repo(repo_db, installation, 5003, name="gone", is_active=True)
    fake = FakeGitHubClient(
        items=[
            gh_repo(5001, "demo-renamed", language="Go"),
            gh_repo(5002, "brand-new"),
        ]
    )
    service = make_service(repo_db, repo_settings, fake)

    summary = service.sync_repositories(user_a, 777)

    assert (
        summary.installation_id,
        summary.fetched,
        summary.created,
        summary.updated,
        summary.deactivated,
    ) == (777, 2, 1, 1, 1)
    assert fake.calls[0][0] == 777
    assert fake.calls[0][3] == "repositories"
    repos = {r.github_repo_id: r for r in repo_db.scalars(select(Repository)).all()}
    assert repos[5001].name == "demo-renamed" and repos[5001].language == "Go"
    assert repos[5001].is_active is True
    assert repos[5001].last_analyzed_at == analyzed_at
    assert repos[5002].is_active is True
    assert repos[5003].is_active is False


def test_sync_empty_valid_response_deactivates_all(repo_db, repo_settings) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    installation = seed_installation(repo_db)
    seed_repo(repo_db, installation, 5001)
    seed_repo(repo_db, installation, 5002, name="other")
    service = make_service(repo_db, repo_settings, FakeGitHubClient(items=[]))

    summary = service.sync_repositories(user_a, 777)
    assert (summary.fetched, summary.created, summary.updated, summary.deactivated) == (
        0,
        0,
        0,
        2,
    )
    assert all(r.is_active is False for r in repo_db.scalars(select(Repository)).all())


def test_sync_first_page_failure_leaves_catalog_unchanged(
    repo_db, repo_settings
) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    installation = seed_installation(repo_db)
    seed_repo(repo_db, installation, 5001)
    fake = FakeGitHubClient(error=GitHubAppProviderError())
    service = make_service(repo_db, repo_settings, fake)

    with pytest.raises(GitHubAppProviderError):
        service.sync_repositories(user_a, 777)
    assert repo_db.scalar(select(Repository)).is_active is True


def test_sync_rejects_non_owner_before_any_github_call(repo_db, repo_settings) -> None:
    make_user(repo_db, "user-a", 1, "alice")
    user_b = make_user(repo_db, "user-b", 2, "bob")
    seed_installation(repo_db)
    fake = FakeGitHubClient(items=[gh_repo()])
    service = make_service(repo_db, repo_settings, fake)
    with pytest.raises(NotFoundError):
        service.sync_repositories(user_b, 777)
    assert fake.calls == []


@pytest.mark.parametrize(
    "items",
    [
        [gh_repo(5002), gh_repo(5002, "dup")],
        [gh_repo(True)],
        [gh_repo(0)],
        [gh_repo("5002")],
        [gh_repo(5002, "")],
        [gh_repo(5002, "x" * 300)],
        [gh_repo(5002, full_name="")],
        [gh_repo(5002, html_url="")],
        [gh_repo(5002, html_url=None)],
        [gh_repo(5002, html_url="javascript:alert(1)")],
        [gh_repo(5002, html_url="http://github.com/octo/x")],
        [gh_repo(5002, html_url="https://user:pass@github.com/octo/x")],
        [gh_repo(5002, html_url="https://invalid hostname.com/octo/x")],
        [gh_repo(5002, default_branch=42)],
        [gh_repo(5002, language=42)],
        [gh_repo(5002, language="x" * 101)],
        ["not-an-object"],
    ],
)
def test_sync_invalid_responses_rejected_before_mutation(
    repo_db, repo_settings, items
) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    installation = seed_installation(repo_db)
    seed_repo(repo_db, installation, 5001)
    service = make_service(repo_db, repo_settings, FakeGitHubClient(items=items))

    with pytest.raises(GitHubAppProviderError):
        service.sync_repositories(user_a, 777)
    repos = repo_db.scalars(select(Repository)).all()
    assert len(repos) == 1 and repos[0].is_active is True and repos[0].name == "demo"


def test_sync_cross_installation_repo_id_rejected(repo_db, repo_settings) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    seed_installation(repo_db, installation_id=777)
    other = seed_installation(repo_db, installation_id=888)
    seed_repo(repo_db, other, 5009, name="foreign")
    service = make_service(
        repo_db, repo_settings, FakeGitHubClient(items=[gh_repo(5009, "foreign")])
    )

    with pytest.raises(GitHubAppProviderError):
        service.sync_repositories(user_a, 777)
    repo = repo_db.scalar(select(Repository).where(Repository.github_repo_id == 5009))
    assert repo.installation_id == other.id and repo.is_active is True


def test_sync_db_failure_rolls_back_entire_transaction(
    repo_db, repo_settings, monkeypatch
) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    installation = seed_installation(repo_db)
    seed_repo(repo_db, installation, 5001)
    seed_repo(repo_db, installation, 5003, name="gone")
    service = make_service(
        repo_db, repo_settings, FakeGitHubClient(items=[gh_repo(5002, "new-one")])
    )

    def fail_commit():
        raise OperationalError("COMMIT", {}, Exception("db down"))

    monkeypatch.setattr(repo_db, "commit", fail_commit)
    with pytest.raises(OperationalError):
        service.sync_repositories(user_a, 777)
    monkeypatch.undo()

    repos = {r.github_repo_id: r for r in repo_db.scalars(select(Repository)).all()}
    assert set(repos) == {5001, 5003}
    assert repos[5001].is_active is True and repos[5003].is_active is True


# --- client envelope / total_count ---


def make_http_client(handler, settings):
    return GitHubApiClient(
        settings,
        token_provider=lambda iid: InstallationAccessToken(
            f"ghs-{iid}", datetime.now(UTC) + timedelta(hours=1)
        ),
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )


def envelope_handler(pages):
    def handler(request):
        key = str(request.url)
        status, payload = pages[key]
        return httpx.Response(status, json=payload)

    return handler


def test_client_envelope_pagination_and_total_count(repo_settings) -> None:
    def handler(request):
        if "page=2" in str(request.url):
            return httpx.Response(
                200, json={"total_count": 3, "repositories": [gh_repo(5003, "third")]}
            )
        return httpx.Response(
            200,
            json={
                "total_count": 3,
                "repositories": [gh_repo(5001, "one"), gh_repo(5002, "two")],
            },
            headers={
                "Link": '<https://api.github.com/installation/repositories?per_page=100&page=2>; rel="next"'
            },
        )

    client = make_http_client(handler, repo_settings)
    items = client.get_paginated_list(
        777,
        "/installation/repositories",
        params={"per_page": 100},
        items_key="repositories",
    )
    assert [i["id"] for i in items] == [5001, 5002, 5003]


@pytest.mark.parametrize(
    "pages",
    [
        {
            "https://api.github.com/installation/repositories": (
                200,
                {"total_count": 5, "repositories": [gh_repo()]},
            )
        },
        {
            "https://api.github.com/installation/repositories": (
                200,
                {"repositories": [gh_repo()]},
            )
        },
        {
            "https://api.github.com/installation/repositories": (
                200,
                {"total_count": True, "repositories": [gh_repo()]},
            )
        },
        {
            "https://api.github.com/installation/repositories": (
                200,
                {"total_count": "1", "repositories": [gh_repo()]},
            )
        },
        {
            "https://api.github.com/installation/repositories": (
                200,
                {"total_count": 1, "repositories": {"id": 1}},
            )
        },
    ],
)
def test_client_envelope_validation(repo_settings, pages) -> None:
    client = make_http_client(envelope_handler(pages), repo_settings)
    with pytest.raises(GitHubAppProviderError):
        client.get_paginated_list(
            777, "/installation/repositories", items_key="repositories"
        )


def test_client_envelope_total_count_must_match_across_pages(repo_settings) -> None:
    def handler(request):
        if "page=2" in str(request.url):
            return httpx.Response(
                200, json={"total_count": 3, "repositories": [gh_repo(5003, "third")]}
            )
        return httpx.Response(
            200,
            json={"total_count": 2, "repositories": [gh_repo(5001), gh_repo(5002)]},
            headers={
                "Link": '<https://api.github.com/installation/repositories?page=2>; rel="next"'
            },
        )

    client = make_http_client(handler, repo_settings)
    with pytest.raises(GitHubAppProviderError):
        client.get_paginated_list(
            777, "/installation/repositories", items_key="repositories"
        )


def test_client_envelope_later_page_api_failure(repo_settings) -> None:
    def handler(request):
        if "page=2" in str(request.url):
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(
            200,
            json={"total_count": 2, "repositories": [gh_repo(5001)]},
            headers={
                "Link": '<https://api.github.com/installation/repositories?page=2>; rel="next"'
            },
        )

    client = make_http_client(handler, repo_settings)
    with pytest.raises(GitHubAppProviderError):
        client.get_paginated_list(
            777, "/installation/repositories", items_key="repositories"
        )


def test_shared_token_cache_dependency_reuses_single_client(repo_settings) -> None:
    from types import SimpleNamespace

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=repo_settings))
    )
    first = get_github_api_client(request)
    second = get_github_api_client(request)
    assert first is second
    assert first._token_provider is second._token_provider


def test_create_app_initializes_shared_github_api_client(repo_settings) -> None:
    from types import SimpleNamespace

    application = create_app(repo_settings)
    client = application.state.github_api_client
    assert isinstance(client, GitHubApiClient)
    request = SimpleNamespace(app=application)
    assert get_github_api_client(request) is client
    assert get_github_api_client(request)._token_provider is client._token_provider


# --- shared repository URL validation ---


@pytest.mark.parametrize(
    "html_url",
    [
        "javascript:alert(1)",
        "http://github.com/octo/demo",
        "https://invalid hostname.com/octo/demo",
        "https://user:secret@github.com/octo/demo",
        "https://github.com:pass@evil.example/octo/demo",
        "",
        None,
    ],
)
def test_repository_html_url_rejects_unsafe_values(html_url) -> None:
    assert is_valid_repository_html_url(html_url) is False
    with pytest.raises(InvalidRepositoryMetadataError):
        parse_github_repository(gh_repo(5002, html_url=html_url))


def test_repository_html_url_accepts_github_enterprise_https() -> None:
    html_url = "https://github.example.corp/octo/demo"
    assert is_valid_repository_html_url(html_url) is True
    parsed = parse_github_repository(gh_repo(5002, html_url=html_url))
    assert parsed["html_url"] == html_url


def test_sync_accepts_github_enterprise_html_url(repo_db, repo_settings) -> None:
    user_a = make_user(repo_db, "user-a", 1, "alice")
    seed_installation(repo_db)
    enterprise = gh_repo(5002, html_url="https://ghe.internal.example/octo/new-repo")
    service = make_service(repo_db, repo_settings, FakeGitHubClient(items=[enterprise]))

    summary = service.sync_repositories(user_a, 777)
    assert summary.created == 1
    repo = repo_db.scalar(select(Repository).where(Repository.github_repo_id == 5002))
    assert repo.repo_url == "https://ghe.internal.example/octo/new-repo"


# --- API layer ---


@pytest.fixture
def repo_app(repo_db, repo_settings):
    application = create_app(repo_settings)
    fake = FakeGitHubClient(items=[gh_repo(5001, "demo"), gh_repo(5002, "new-repo")])
    service = RepositoryService(repo_db, repo_settings, api_client=fake)
    users = {
        "a": make_user(repo_db, "user-a", 1, "alice"),
        "b": make_user(repo_db, "user-b", 2, "bob"),
    }
    installation = seed_installation(repo_db)
    seed_repo(repo_db, installation, 5001, name="demo", is_active=False)
    application.dependency_overrides[get_db] = lambda: repo_db
    application.dependency_overrides[get_repository_service] = lambda: service
    state = {"current": users["a"]}
    application.dependency_overrides[get_current_user] = lambda: state["current"]
    yield application, service, users, state, fake, repo_settings
    application.dependency_overrides.clear()


@pytest.fixture
def repo_client(repo_app):
    return TestClient(repo_app[0], raise_server_exceptions=False)


def test_api_list_repositories(repo_client) -> None:
    response = repo_client.get("/api/v1/installations/777/repositories")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert [r["github_repo_id"] for r in data] == [5001]
    assert data[0]["is_active"] is False
    assert data[0]["repo_url"] == "https://github.com/octo/demo"
    assert data[0]["default_branch"] == "main" and data[0]["language"] == "Python"


def test_api_sync_repositories(repo_client) -> None:
    response = repo_client.post("/api/v1/installations/777/repositories/sync")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data == {
        "installation_id": 777,
        "fetched": 2,
        "created": 1,
        "updated": 1,
        "deactivated": 0,
    }


def test_api_cross_user_and_unknown_return_404(repo_client, repo_app) -> None:
    _, _, _, state, _, _ = repo_app
    state["current"] = repo_app[2]["b"]
    assert repo_client.get("/api/v1/installations/777/repositories").status_code == 404
    assert (
        repo_client.post("/api/v1/installations/777/repositories/sync").status_code
        == 404
    )
    state["current"] = repo_app[2]["a"]
    assert (
        repo_client.get("/api/v1/installations/31337/repositories").status_code == 404
    )
    unknown_sync = repo_client.post("/api/v1/installations/31337/repositories/sync")
    assert unknown_sync.status_code == 404
    assert unknown_sync.json()["error"]["code"] == "not_found"


def test_api_sync_requires_csrf_when_session_cookie_present(
    repo_client, repo_app
) -> None:
    _, _, _, _, _, settings = repo_app
    session_token = "session-for-csrf"
    repo_client.cookies.set(settings.SESSION_COOKIE_NAME, session_token)
    rejected = repo_client.post("/api/v1/installations/777/repositories/sync")
    assert rejected.status_code == 403

    csrf = generate_csrf_token(session_token, settings.TOKEN_ENCRYPTION_KEY)
    repo_client.cookies.set(settings.CSRF_COOKIE_NAME, csrf)
    accepted = repo_client.post(
        "/api/v1/installations/777/repositories/sync",
        headers={"X-CSRF-Token": csrf},
    )
    repo_client.cookies.delete(settings.SESSION_COOKIE_NAME)
    repo_client.cookies.delete(settings.CSRF_COOKIE_NAME)
    assert accepted.status_code == 200, accepted.text


def test_api_unauthenticated_rejected(repo_db, repo_settings) -> None:
    application = create_app(repo_settings)
    application.dependency_overrides[get_db] = lambda: repo_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        assert client.get("/api/v1/installations/777/repositories").status_code == 401
        assert (
            client.post("/api/v1/installations/777/repositories/sync").status_code
            == 401
        )
    finally:
        application.dependency_overrides.clear()
