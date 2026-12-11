import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.installations import get_current_user, get_installation_service
from app.core.config import Settings
from app.core.exceptions import (
    GitHubAppConfigurationError,
    GitHubAppProviderError,
    InstallationSetupError,
    NotFoundError,
    UnauthorizedError,
)
from app.core.security import hash_token
from app.database.session import get_db
from app.main import create_app
from app.models.github_installation import GitHubInstallation
from app.models.oauth_state import OAuthState
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.github_app_service import GitHubAppService, GitHubInstallationMetadata
from app.services.installation_service import InstallationService


@pytest.fixture
def inst_db() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (User.__table__, OAuthState.__table__, GitHubInstallation.__table__, UserInstallationAccess.__table__):
        table.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def inst_settings(tmp_path) -> Settings:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key_path = tmp_path / "app.pem"
    key_path.write_bytes(pem)
    return Settings(
        APP_ENV="development",
        GITHUB_APP_ID="12345",
        GITHUB_APP_SLUG="codevanta-test",
        GITHUB_APP_PRIVATE_KEY_PATH=str(key_path),
        GITHUB_API_BASE_URL="https://api.github.com",
        FRONTEND_URL="http://localhost:5173",
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )


def make_user(db: Session, user_id: str, github_id: int, username: str) -> User:
    user = User(id=user_id, github_user_id=github_id, username=username)
    db.add(user)
    db.commit()
    return user


class FakeAppService:
    """Stand-in for GitHubAppService.get_installation (metadata fetch)."""

    def __init__(self, metadata=None, error=None):
        self.metadata = metadata or GitHubInstallationMetadata(
            installation_id=777, account_login="octo-org", account_type="Organization"
        )
        self.error = error
        self.calls: list[int] = []

    def get_installation(self, installation_id: int) -> GitHubInstallationMetadata:
        self.calls.append(installation_id)
        if self.error is not None:
            raise self.error
        return self.metadata


def make_service(db, settings, fake=None):
    return InstallationService(db, settings, app_service=fake or FakeAppService())


# --- Setup state / initiation ---

def test_begin_setup_creates_hashed_user_bound_expiring_state(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)

    url = service.begin_setup(user)

    parsed = urlsplit(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "github.com"
    assert parsed.path == "/apps/codevanta-test/installations/new"
    raw_state = parse_qs(parsed.query)["state"][0]
    assert raw_state
    rows = inst_db.scalars(select(OAuthState)).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.state_hash == hash_token(raw_state)
    assert row.state_hash != raw_state
    assert row.user_id == user.id
    assert row.pkce_verifier_encrypted is None
    assert row.consumed_at is None
    assert row.expires_at > service._now()
    assert row.expires_at <= service._now() + timedelta(minutes=10)


def test_begin_setup_requires_valid_slug(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    bad = inst_settings.model_copy(update={"GITHUB_APP_SLUG": "bad slug/with"})

    with pytest.raises(GitHubAppConfigurationError):
        make_service(inst_db, bad).begin_setup(user)
    assert inst_db.scalars(select(OAuthState)).all() == []


def start_setup_raw_state(service, user) -> str:
    return parse_qs(urlsplit(service.begin_setup(user)).query)["state"][0]


# --- Callback service behaviour ---

def test_callback_success_persists_installation_and_owner_access(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)

    installation = service.complete_setup(user, raw_state=raw_state, installation_id="777", setup_action="install")

    assert installation.installation_id == 777
    assert installation.account_login == "octo-org"
    assert installation.account_type == "Organization"
    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert len(access) == 1
    assert access[0].user_id == user.id
    assert access[0].installation_id == installation.id
    assert access[0].access_role == "owner"
    state_row = inst_db.scalar(select(OAuthState))
    assert state_row is not None and state_row.consumed_at is not None


def test_callback_replay_of_consumed_state_rejected(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)
    service.complete_setup(user, raw_state=raw_state, installation_id="777", setup_action="install")

    with pytest.raises(InstallationSetupError):
        service.complete_setup(user, raw_state=raw_state, installation_id="777", setup_action="install")


def test_callback_wrong_user_state_rejected(inst_db, inst_settings) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    user_b = make_user(inst_db, "user-b", 2, "bob")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user_a)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(user_b, raw_state=raw_state, installation_id="777", setup_action="install")
    assert inst_db.scalars(select(GitHubInstallation)).all() == []


def test_callback_expired_state_rejected(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)
    row = inst_db.scalar(select(OAuthState))
    row.expires_at = service._now() - timedelta(minutes=1)
    inst_db.commit()

    with pytest.raises(InstallationSetupError):
        service.complete_setup(user, raw_state=raw_state, installation_id="777", setup_action="install")


def test_callback_invalid_or_missing_state_rejected(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    for bad_state in ("", "not-a-real-state"):
        with pytest.raises(InstallationSetupError):
            service.complete_setup(user, raw_state=bad_state, installation_id="777", setup_action="install")


@pytest.mark.parametrize("bad_id", ["", "abc", "0", "-1", "1.5", " 777"])
def test_callback_invalid_installation_id_rejected(inst_db, inst_settings, bad_id) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(user, raw_state=raw_state, installation_id=bad_id, setup_action="install")


@pytest.mark.parametrize("bad_action", ["", "request", "removed", "delete"])
def test_callback_unsupported_setup_action_rejected(inst_db, inst_settings, bad_action) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(user, raw_state=raw_state, installation_id="777", setup_action=bad_action)


def test_callback_provider_failure_persists_nothing(inst_db, inst_settings, caplog) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    fake = FakeAppService(error=GitHubAppProviderError())
    service = make_service(inst_db, inst_settings, fake)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(GitHubAppProviderError):
        service.complete_setup(user, raw_state=raw_state, installation_id="777", setup_action="install")

    assert inst_db.scalars(select(GitHubInstallation)).all() == []
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []
    assert "777" not in caplog.text or "ghs" not in caplog.text


def test_callback_rejects_metadata_for_different_installation(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    fake = FakeAppService(metadata=GitHubInstallationMetadata(999, "other", "User"))
    service = make_service(inst_db, inst_settings, fake)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(GitHubAppProviderError):
        service.complete_setup(user, raw_state=raw_state, installation_id="777", setup_action="install")


def test_repeated_valid_callbacks_are_idempotent(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)

    first_state = start_setup_raw_state(service, user)
    first = service.complete_setup(user, raw_state=first_state, installation_id="777", setup_action="install")
    second_state = start_setup_raw_state(service, user)
    second = service.complete_setup(user, raw_state=second_state, installation_id="777", setup_action="update")

    assert second.id == first.id
    assert len(inst_db.scalars(select(GitHubInstallation)).all()) == 1
    assert len(inst_db.scalars(select(UserInstallationAccess)).all()) == 1


def test_callback_cannot_transfer_installation_owned_by_another_user(inst_db, inst_settings) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    user_b = make_user(inst_db, "user-b", 2, "bob")
    service = make_service(inst_db, inst_settings)
    service.complete_setup(user_a, raw_state=start_setup_raw_state(service, user_a), installation_id="777", setup_action="install")

    with pytest.raises(InstallationSetupError):
        service.complete_setup(user_b, raw_state=start_setup_raw_state(service, user_b), installation_id="777", setup_action="install")

    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert [row.user_id for row in access] == ["user-a"]


# --- Ownership-enforced reads ---

def test_list_and_get_installations_are_owner_scoped(inst_db, inst_settings) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    user_b = make_user(inst_db, "user-b", 2, "bob")
    service = make_service(inst_db, inst_settings)
    service.complete_setup(user_a, raw_state=start_setup_raw_state(service, user_a), installation_id="777", setup_action="install")

    mine = service.list_installations(user_a)
    assert [(row.installation_id, role) for row, role in mine] == [(777, "owner")]
    assert service.list_installations(user_b) == []
    assert service.get_installation_for_user(user_a, 777).installation_id == 777
    with pytest.raises(NotFoundError):
        service.get_installation_for_user(user_b, 777)
    with pytest.raises(NotFoundError):
        service.get_installation_for_user(user_a, 31337)


# --- GitHubAppService.get_installation (mocked HTTP, real signing) ---

def test_get_installation_validates_response_and_uses_app_jwt(inst_settings) -> None:
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={
            "id": 777,
            "account": {"id": 55, "login": "octo-org", "type": "Organization"},
            "suspended_at": None,
        })

    service = GitHubAppService(
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler), timeout=httpx.Timeout(1.0), follow_redirects=False
        ),
    )
    metadata = service.get_installation(777)
    assert metadata == GitHubInstallationMetadata(777, "octo-org", "Organization")
    assert seen[0].url.path == "/app/installations/777"
    assert seen[0].headers["authorization"].startswith("Bearer ")
    assert len(seen[0].headers["authorization"].split(".")) == 3


@pytest.mark.parametrize("payload", [
    [],
    {"id": "777", "account": {"login": "x", "type": "User"}},
    {"id": 888, "account": {"login": "x", "type": "User"}},
    {"id": 777, "account": {"login": "", "type": "User"}},
    {"id": 777, "account": {"login": "x"}},
    {"id": 777, "account": {"login": "x", "type": "User"}, "suspended_at": "2030-01-01T00:00:00Z"},
])
def test_get_installation_rejects_invalid_provider_payloads(inst_settings, payload) -> None:
    service = GitHubAppService(
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
            timeout=httpx.Timeout(1.0), follow_redirects=False,
        ),
    )
    with pytest.raises(GitHubAppProviderError):
        service.get_installation(777)


def test_get_installation_http_error_is_safe(inst_settings, caplog) -> None:
    def handler(request):
        return httpx.Response(404, text=f"nope {request.headers['authorization']}")

    service = GitHubAppService(
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler), timeout=httpx.Timeout(1.0), follow_redirects=False
        ),
    )
    with pytest.raises(GitHubAppProviderError) as exc:
        service.get_installation(777)
    assert "Bearer" not in str(exc.value)
    assert "Bearer" not in caplog.text


# --- API layer ---

@pytest.fixture
def inst_app(inst_db, inst_settings):
    application = create_app(inst_settings)
    fake = FakeAppService()
    service = InstallationService(inst_db, inst_settings, app_service=fake)
    users = {
        "a": make_user(inst_db, "user-a", 1, "alice"),
        "b": make_user(inst_db, "user-b", 2, "bob"),
    }
    application.dependency_overrides[get_db] = lambda: inst_db
    application.dependency_overrides[get_installation_service] = lambda: service
    state = {"current": users["a"]}
    application.dependency_overrides[get_current_user] = lambda: state["current"]
    yield application, service, users, state, fake
    application.dependency_overrides.clear()


@pytest.fixture
def inst_client(inst_app):
    application, *_ = inst_app
    return TestClient(application, raise_server_exceptions=False)


def test_api_initiate_redirects_to_github_with_state(inst_client, inst_app) -> None:
    _, service, users, _, _ = inst_app
    response = inst_client.get("/api/v1/installations/github/install", follow_redirects=False)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("https://github.com/apps/codevanta-test/installations/new?state=")
    raw_state = parse_qs(urlsplit(location).query)["state"][0]
    row = service.db.scalar(select(OAuthState))
    assert row.state_hash == hash_token(raw_state)
    assert row.user_id == users["a"].id


def test_api_setup_then_list_and_detail_happy_path(inst_client, inst_app) -> None:
    _, service, users, _, _ = inst_app
    raw_state = start_setup_raw_state(service, users["a"])

    callback = inst_client.get(
        "/api/v1/installations/github/setup",
        params={"installation_id": "777", "setup_action": "install", "state": raw_state},
    )
    assert callback.status_code == 200, callback.text
    body = callback.json()
    assert body["data"]["installation_id"] == 777
    assert body["data"]["account_login"] == "octo-org"
    assert body["data"]["access_role"] == "owner"

    listing = inst_client.get("/api/v1/installations")
    assert listing.status_code == 200
    assert [item["installation_id"] for item in listing.json()["data"]] == [777]

    detail = inst_client.get("/api/v1/installations/777")
    assert detail.status_code == 200
    assert detail.json()["data"]["account_type"] == "Organization"


def test_api_empty_list_for_user_without_installations(inst_client) -> None:
    response = inst_client.get("/api/v1/installations")
    assert response.status_code == 200
    assert response.json()["data"] == []


def test_api_cross_user_access_returns_404(inst_client, inst_app) -> None:
    _, service, users, state, _ = inst_app
    service.complete_setup(users["a"], raw_state=start_setup_raw_state(service, users["a"]), installation_id="777", setup_action="install")
    state["current"] = users["b"]

    detail = inst_client.get("/api/v1/installations/777")
    assert detail.status_code == 404
    assert detail.json()["error"]["code"] == "not_found"
    listing = inst_client.get("/api/v1/installations")
    assert listing.json()["data"] == []


def test_api_unknown_installation_id_returns_404(inst_client) -> None:
    response = inst_client.get("/api/v1/installations/424242")
    assert response.status_code == 404


def test_api_setup_rejects_bad_state_and_action(inst_client, inst_app) -> None:
    _, service, users, _, _ = inst_app
    bad_state = inst_client.get(
        "/api/v1/installations/github/setup",
        params={"installation_id": "777", "setup_action": "install", "state": "wrong"},
    )
    assert bad_state.status_code == 400
    assert bad_state.json()["error"]["code"] == "installation_setup_invalid"

    raw_state = start_setup_raw_state(service, users["a"])
    bad_action = inst_client.get(
        "/api/v1/installations/github/setup",
        params={"installation_id": "777", "setup_action": "uninstall", "state": raw_state},
    )
    assert bad_action.status_code == 400


def test_api_unauthenticated_requests_rejected(inst_db, inst_settings) -> None:
    application = create_app(inst_settings)
    application.dependency_overrides[get_db] = lambda: inst_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        for url in ("/api/v1/installations", "/api/v1/installations/777", "/api/v1/installations/github/install"):
            response = client.get(url, follow_redirects=False)
            assert response.status_code == 401, url
            assert response.json()["error"]["code"] == "unauthorized"
    finally:
        application.dependency_overrides.clear()
