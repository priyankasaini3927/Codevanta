import base64
import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1.auth import CSRF_HEADER_NAME, get_auth_service
from app.core.config import Settings
from app.core.exceptions import (
    OAuthConfigurationError,
    OAuthProviderError,
    OAuthStateError,
    UnauthorizedError,
)
from app.core.security import (
    decrypt_token,
    encrypt_token,
    generate_csrf_token,
    hash_token,
    verify_csrf_token,
)
from app.models.github_oauth_token import GitHubOAuthToken
from app.models.oauth_state import OAuthState
from app.models.user import User
from app.models.user_session import UserSession
from app.services.auth_service import AuthService


@pytest.fixture
def auth_db() -> Session:
    engine = create_engine("sqlite://")
    User.__table__.create(engine)
    OAuthState.__table__.create(engine)
    GitHubOAuthToken.__table__.create(engine)
    UserSession.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def auth_settings() -> Settings:
    return Settings(
        APP_ENV="development",
        GITHUB_CLIENT_ID="test-client-id",
        GITHUB_CLIENT_SECRET="test-client-secret",
        GITHUB_OAUTH_CALLBACK_URL="http://localhost:8000/api/v1/auth/github/callback",
        TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        FRONTEND_URL="http://localhost:5173",
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )


def github_client(handler):
    transport = httpx.MockTransport(handler)
    return lambda: httpx.Client(transport=transport, timeout=httpx.Timeout(1.0))


def make_service(
    auth_db: Session,
    auth_settings: Settings,
    handler=None,
) -> AuthService:
    factory = github_client(handler) if handler else None
    return AuthService(auth_db, auth_settings, http_client_factory=factory)


def create_state(service: AuthService) -> tuple[str, OAuthState]:
    authorization_url = service.begin_github_login()
    raw_state = parse_qs(urlsplit(authorization_url).query)["state"][0]
    state = service.db.scalar(
        select(OAuthState).where(OAuthState.state_hash == hash_token(raw_state))
    )
    assert state is not None
    return raw_state, state


def test_login_persists_hashed_state_and_encrypted_pkce_verifier(
    auth_db: Session, auth_settings: Settings
) -> None:
    service = make_service(auth_db, auth_settings)
    authorization_url = service.begin_github_login()
    query = parse_qs(urlsplit(authorization_url).query)
    raw_state = query["state"][0]
    state = auth_db.scalar(select(OAuthState))

    assert state is not None
    assert state.state_hash != raw_state
    assert state.pkce_verifier_encrypted is not None
    assert raw_state not in state.pkce_verifier_encrypted
    verifier = decrypt_token(
        state.pkce_verifier_encrypted, auth_settings.TOKEN_ENCRYPTION_KEY
    )
    assert query["code_challenge_method"] == ["S256"]
    assert len(verifier) >= 43
    expected_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert query["code_challenge"] == [expected_challenge]


def test_state_rejects_invalid_expired_and_reused_values(
    auth_db: Session, auth_settings: Settings
) -> None:
    service = make_service(auth_db, auth_settings)
    with pytest.raises(OAuthStateError):
        service._consume_state("unknown-state")

    expired_raw_state = "expired-state"
    expired = OAuthState(
        id="expired-state-id",
        state_hash=hash_token(expired_raw_state),
        pkce_verifier_encrypted=encrypt_token(
            "verifier", auth_settings.TOKEN_ENCRYPTION_KEY
        ),
        expires_at=service._now() - timedelta(seconds=1),
    )
    auth_db.add(expired)
    auth_db.commit()
    with pytest.raises(OAuthStateError):
        service._consume_state(expired_raw_state)

    raw_state, state = create_state(service)
    assert service._consume_state(raw_state)
    auth_db.refresh(state)
    assert state.consumed_at is not None
    with pytest.raises(OAuthStateError):
        service._consume_state(raw_state)


def test_token_exchange_and_identity_failures_are_safe(
    auth_db: Session, auth_settings: Settings
) -> None:
    def failed_exchange(_: httpx.Request) -> httpx.Response:
        return httpx.Response(502)

    exchange_service = make_service(auth_db, auth_settings, failed_exchange)
    raw_state, _ = create_state(exchange_service)
    with pytest.raises(OAuthProviderError):
        exchange_service.complete_github_login("test-code", raw_state)

    def failed_profile(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "test-token"})
        return httpx.Response(503)

    profile_service = make_service(auth_db, auth_settings, failed_profile)
    raw_state, _ = create_state(profile_service)
    with pytest.raises(OAuthProviderError):
        profile_service.complete_github_login("test-code", raw_state)


def test_successful_login_creates_then_updates_user_token_and_session(
    auth_db: Session, auth_settings: Settings
) -> None:
    profile = {
        "id": 42,
        "login": "octo-user",
        "name": "Octo User",
        "avatar_url": "https://avatar",
    }

    def successful_github(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(
                200,
                json={
                    "access_token": "first-test-token",
                    "refresh_token": "first-refresh-token",
                    "token_type": "bearer",
                    "scope": "read:user",
                    "expires_in": 3600,
                    "refresh_token_expires_in": 15897600,
                },
            )
        return httpx.Response(200, json=profile)

    service = make_service(auth_db, auth_settings, successful_github)
    raw_state, _ = create_state(service)
    user, raw_session = service.complete_github_login("test-code", raw_state)

    assert user.github_user_id == 42
    assert raw_session
    token = auth_db.scalar(
        select(GitHubOAuthToken).where(GitHubOAuthToken.user_id == user.id)
    )
    assert token is not None
    assert token.access_token_encrypted != "first-test-token"
    assert (
        decrypt_token(token.access_token_encrypted, auth_settings.TOKEN_ENCRYPTION_KEY)
        == "first-test-token"
    )
    stored_session = auth_db.scalar(
        select(UserSession).where(UserSession.user_id == user.id)
    )
    assert stored_session is not None
    assert stored_session.token_hash != raw_session
    assert service.validate_session(raw_session).id == user.id

    profile["login"] = "renamed-user"
    raw_state, _ = create_state(service)
    second_user, _ = service.complete_github_login("test-code", raw_state)
    assert second_user.id == user.id
    assert auth_db.scalars(select(User)).all() == [user]
    assert user.username == "renamed-user"


def test_refresh_token_is_preserved_or_replaced_as_directed(
    auth_db: Session, auth_settings: Settings
) -> None:
    service = make_service(auth_db, auth_settings)
    user = User(id="refresh-user", github_user_id=123, username="refresh-user")
    original_expiry = service._now() + timedelta(days=30)
    original_refresh = encrypt_token(
        "original-refresh", auth_settings.TOKEN_ENCRYPTION_KEY
    )
    auth_db.add(user)
    auth_db.add(
        GitHubOAuthToken(
            id="refresh-token",
            user_id=user.id,
            access_token_encrypted=encrypt_token(
                "original-access", auth_settings.TOKEN_ENCRYPTION_KEY
            ),
            refresh_token_encrypted=original_refresh,
            refresh_token_expires_at=original_expiry,
            token_type="bearer",
        )
    )
    auth_db.commit()

    identity = {"id": 123, "login": "refresh-user"}
    service._sync_user_and_token(identity, {"access_token": "replacement-access"})
    auth_db.commit()
    stored = auth_db.scalar(
        select(GitHubOAuthToken).where(GitHubOAuthToken.user_id == user.id)
    )
    assert stored is not None
    assert stored.refresh_token_encrypted == original_refresh
    assert stored.refresh_token_expires_at == original_expiry

    service._sync_user_and_token(
        identity,
        {
            "access_token": "replacement-access",
            "refresh_token": "replacement-refresh-without-expiry",
        },
    )
    auth_db.commit()
    assert (
        decrypt_token(
            stored.refresh_token_encrypted, auth_settings.TOKEN_ENCRYPTION_KEY
        )
        == "replacement-refresh-without-expiry"
    )
    assert stored.refresh_token_expires_at is None

    service._sync_user_and_token(
        identity,
        {
            "access_token": "replacement-access",
            "refresh_token": "replacement-refresh",
            "refresh_token_expires_in": 3600,
        },
    )
    auth_db.commit()
    assert stored.refresh_token_encrypted != original_refresh
    assert (
        decrypt_token(
            stored.refresh_token_encrypted, auth_settings.TOKEN_ENCRYPTION_KEY
        )
        == "replacement-refresh"
    )
    assert stored.refresh_token_expires_at is not None

    second_user = User(id="no-refresh-user", github_user_id=124, username="no-refresh")
    auth_db.add(second_user)
    auth_db.commit()
    service._sync_user_and_token(
        {"id": 124, "login": "no-refresh"},
        {"access_token": "access-without-refresh"},
    )
    auth_db.commit()
    no_refresh = auth_db.scalar(
        select(GitHubOAuthToken).where(GitHubOAuthToken.user_id == second_user.id)
    )
    assert no_refresh is not None
    assert no_refresh.refresh_token_encrypted is None
    assert no_refresh.refresh_token_expires_at is None


def test_invalid_fernet_key_fails_oauth_before_database_work(
    auth_db: Session, auth_settings: Settings
) -> None:
    secret_value = "invalid-encryption-key-secret"
    bad_settings = auth_settings.model_copy(
        update={"TOKEN_ENCRYPTION_KEY": secret_value}
    )
    service = make_service(auth_db, bad_settings)

    with pytest.raises(OAuthConfigurationError) as error:
        service.begin_github_login()

    assert secret_value not in str(error.value)
    assert auth_db.scalars(select(OAuthState)).all() == []


@pytest.mark.parametrize(
    "token_type",
    ["bearer", "Bearer", "BEARER"],
)
def test_token_payload_accepts_empty_scope_and_bearer_case_variants(
    auth_db: Session, auth_settings: Settings, token_type: str
) -> None:
    def valid(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": "valid",
                "token_type": token_type,
                "scope": "",
            },
        )

    make_service(auth_db, auth_settings, valid)._exchange_code(
        "test-code", "test-verifier"
    )


def test_successful_login_persists_empty_scope(
    auth_db: Session, auth_settings: Settings
) -> None:
    def github(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(
                200,
                json={
                    "access_token": "empty-scope-token",
                    "token_type": "bearer",
                    "scope": "",
                    "expires_in": 3600,
                },
            )
        return httpx.Response(200, json={"id": 77, "login": "empty-scope"})

    service = make_service(auth_db, auth_settings, github)
    raw_state, _ = create_state(service)
    user, _ = service.complete_github_login("test-code", raw_state)

    token = auth_db.scalar(
        select(GitHubOAuthToken).where(GitHubOAuthToken.user_id == user.id)
    )
    assert token is not None
    assert token.scope == ""


def test_login_persists_complete_rotatable_token_payload(
    auth_db: Session, auth_settings: Settings
) -> None:
    def github(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(
                200,
                json={
                    "access_token": "rotatable-access",
                    "token_type": "bearer",
                    "scope": "read:user",
                    "expires_in": 28800,
                    "refresh_token": "rotatable-refresh",
                    "refresh_token_expires_in": 15897600,
                },
            )
        return httpx.Response(200, json={"id": 78, "login": "rotatable"})

    service = make_service(auth_db, auth_settings, github)
    raw_state, _ = create_state(service)
    user, _ = service.complete_github_login("test-code", raw_state)

    token = auth_db.scalar(
        select(GitHubOAuthToken).where(GitHubOAuthToken.user_id == user.id)
    )
    assert token is not None
    assert (
        decrypt_token(token.access_token_encrypted, auth_settings.TOKEN_ENCRYPTION_KEY)
        == "rotatable-access"
    )
    assert (
        decrypt_token(token.refresh_token_encrypted, auth_settings.TOKEN_ENCRYPTION_KEY)
        == "rotatable-refresh"
    )
    assert token.expires_at is not None
    assert token.refresh_token_expires_at is not None


@pytest.mark.parametrize(
    "token_payload",
    [
        {},
        {"token_type": "bearer"},
        {"access_token": "", "token_type": "bearer"},
        {"access_token": "  ", "token_type": "bearer"},
        {"access_token": " valid ", "token_type": "bearer"},
        {"access_token": "valid"},
        {"access_token": "valid", "token_type": ""},
        {"access_token": "valid", "token_type": "token"},
        {"access_token": "valid", "token_type": "bearer "},
        {"access_token": "valid", "token_type": 123},
        {"access_token": "valid", "token_type": True},
        {"access_token": "valid", "token_type": "bearer", "scope": 123},
        {"access_token": "valid", "token_type": "bearer", "scope": None},
        {"access_token": "valid", "token_type": "bearer", "scope": ["read:user"]},
        {"access_token": "valid", "token_type": "bearer", "expires_in": True},
        {"access_token": "valid", "token_type": "bearer", "expires_in": 0},
        {"access_token": "valid", "token_type": "bearer", "expires_in": -1},
        {"access_token": "valid", "token_type": "bearer", "expires_in": "3600"},
        {"access_token": "valid", "token_type": "bearer", "expires_in": 10**100},
        {"access_token": "valid", "token_type": "bearer", "refresh_token": ""},
        {"access_token": "valid", "token_type": "bearer", "refresh_token": "   "},
        {"access_token": "valid", "token_type": "bearer", "refresh_token": " refresh "},
        {"access_token": "valid", "token_type": "bearer", "refresh_token": 123},
        {"access_token": "valid", "token_type": "bearer", "refresh_token": "refresh"},
        {
            "access_token": "valid",
            "token_type": "bearer",
            "refresh_token": "refresh",
            "expires_in": 3600,
        },
        {
            "access_token": "valid",
            "token_type": "bearer",
            "refresh_token": "refresh",
            "refresh_token_expires_in": 3600,
        },
        {
            "access_token": "valid",
            "token_type": "bearer",
            "refresh_token_expires_in": 3600,
        },
        {
            "access_token": "valid",
            "token_type": "bearer",
            "refresh_token": "refresh",
            "refresh_token_expires_in": 0,
        },
        {
            "access_token": "valid",
            "token_type": "bearer",
            "refresh_token": "refresh",
            "refresh_token_expires_in": True,
        },
        {
            "access_token": "valid",
            "token_type": "bearer",
            "refresh_token": "refresh",
            "refresh_token_expires_in": 10**100,
        },
    ],
)
def test_malformed_token_payloads_are_provider_errors(
    auth_db: Session, auth_settings: Settings, token_payload: dict
) -> None:
    def malformed(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=token_payload)

    service = make_service(auth_db, auth_settings, malformed)
    with pytest.raises(OAuthProviderError):
        service._exchange_code("test-code", "test-verifier")


@pytest.mark.parametrize(
    "identity",
    [
        {"id": True, "login": "octo"},
        {"id": 1.0, "login": "octo"},
        {"id": "1", "login": "octo"},
        {"id": 0, "login": "octo"},
        {"id": 1, "login": ""},
        {"id": 1, "login": "   "},
        [],
    ],
)
def test_malformed_github_identity_is_rejected(
    auth_db: Session, auth_settings: Settings, identity: dict
) -> None:
    def malformed(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=identity)

    service = make_service(auth_db, auth_settings, malformed)
    with pytest.raises(OAuthProviderError):
        service._fetch_github_user("test-access-token")


def test_expired_revoked_sessions_and_logout_are_rejected(
    auth_db: Session, auth_settings: Settings
) -> None:
    service = make_service(auth_db, auth_settings)
    user = User(id="session-user", github_user_id=99, username="session-user")
    auth_db.add(user)
    auth_db.commit()

    expired_raw = service._create_session(user)
    expired = auth_db.scalar(select(UserSession).where(UserSession.user_id == user.id))
    assert expired is not None
    expired.expires_at = service._now() - timedelta(seconds=1)
    auth_db.commit()
    with pytest.raises(UnauthorizedError):
        service.validate_session(expired_raw)

    valid_raw = service._create_session(user)
    service.logout(valid_raw)
    with pytest.raises(UnauthorizedError):
        service.validate_session(valid_raw)


def test_session_activity_updates_only_after_configured_interval(
    auth_db: Session, auth_settings: Settings
) -> None:
    service = make_service(auth_db, auth_settings)
    user = User(id="activity-user", github_user_id=100, username="activity-user")
    auth_db.add(user)
    auth_db.commit()
    raw_session = service._create_session(user)
    session = auth_db.scalar(select(UserSession).where(UserSession.user_id == user.id))
    assert session is not None

    updates: list[str] = []
    commits: list[object] = []

    @event.listens_for(auth_db.bind, "before_cursor_execute")
    def record_session_update(
        connection, cursor, statement, parameters, context, executemany
    ):
        if statement.lstrip().lower().startswith("update user_sessions"):
            updates.append(statement)

    @event.listens_for(auth_db, "after_commit")
    def record_commit(session):
        commits.append(session)

    recent_activity = service._now() - timedelta(minutes=5)
    session.last_used_at = recent_activity
    auth_db.commit()
    updates.clear()
    commits.clear()
    service.validate_session(raw_session)
    auth_db.refresh(session)
    assert session.last_used_at == recent_activity
    assert updates == []
    assert commits == []

    stale_activity = service._now() - timedelta(minutes=16)
    session.last_used_at = stale_activity
    auth_db.commit()
    updates.clear()
    commits.clear()
    service.validate_session(raw_session)
    auth_db.refresh(session)
    assert session.last_used_at > stale_activity
    assert len(updates) == 1
    assert commits == [auth_db]


def test_callback_sets_secure_cookie_attributes(app, auth_settings: Settings) -> None:
    class CallbackService:
        settings = auth_settings

        def complete_github_login(self, code: str, state: str):
            assert code == "test-code"
            assert state == "test-state"
            return object(), "test-session-cookie"

        def trusted_frontend_url(self) -> str:
            return auth_settings.FRONTEND_URL

    app.state.settings = auth_settings
    app.dependency_overrides[get_auth_service] = lambda: CallbackService()
    client = TestClient(app, follow_redirects=False)
    response = client.get(
        "/api/v1/auth/github/callback?code=test-code&state=test-state"
    )

    assert response.status_code == 302
    assert response.headers["location"] == "http://localhost:5173"
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "secure" not in cookie
    assert auth_settings.CSRF_COOKIE_NAME in cookie
    set_cookie_headers = response.headers.get_list("set-cookie")
    session_cookie = next(
        value.lower()
        for value in set_cookie_headers
        if value.startswith(f"{auth_settings.SESSION_COOKIE_NAME}=")
    )
    csrf_cookie_header = next(
        value.lower()
        for value in set_cookie_headers
        if value.startswith(f"{auth_settings.CSRF_COOKIE_NAME}=")
    )
    assert "httponly" in session_cookie
    assert "httponly" not in csrf_cookie_header
    csrf_token = response.cookies.get(auth_settings.CSRF_COOKIE_NAME)
    assert csrf_token is not None
    assert "test-session-cookie" not in csrf_token
    assert verify_csrf_token(
        csrf_token, "test-session-cookie", auth_settings.TOKEN_ENCRYPTION_KEY
    )
    assert not verify_csrf_token(
        csrf_token, "different-session", auth_settings.TOKEN_ENCRYPTION_KEY
    )


def test_callback_rotates_csrf_token_for_each_new_session(
    app, auth_settings: Settings
) -> None:
    session_tokens = iter(("session-one", "session-two"))

    class CallbackService:
        settings = auth_settings

        def complete_github_login(self, code: str, state: str):
            return object(), next(session_tokens)

        def trusted_frontend_url(self) -> str:
            return auth_settings.FRONTEND_URL

    app.state.settings = auth_settings
    app.dependency_overrides[get_auth_service] = lambda: CallbackService()
    client = TestClient(app, follow_redirects=False)

    first = client.get("/api/v1/auth/github/callback?code=code&state=state")
    second = client.get("/api/v1/auth/github/callback?code=code&state=state")
    first_csrf = first.cookies.get(auth_settings.CSRF_COOKIE_NAME)
    second_csrf = second.cookies.get(auth_settings.CSRF_COOKIE_NAME)

    assert first_csrf and second_csrf and first_csrf != second_csrf
    assert verify_csrf_token(
        first_csrf, "session-one", auth_settings.TOKEN_ENCRYPTION_KEY
    )
    assert verify_csrf_token(
        second_csrf, "session-two", auth_settings.TOKEN_ENCRYPTION_KEY
    )
    assert not verify_csrf_token(
        first_csrf, "session-two", auth_settings.TOKEN_ENCRYPTION_KEY
    )


def test_production_callback_cookie_is_secure_and_httponly(app) -> None:
    production_settings = Settings(
        APP_ENV="production",
        GITHUB_CLIENT_ID="test-client-id",
        GITHUB_CLIENT_SECRET="test-client-secret",
        GITHUB_OAUTH_CALLBACK_URL="https://api.example.test/api/v1/auth/github/callback",
        TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        FRONTEND_URL="https://app.example.test",
        SESSION_COOKIE_SECURE=False,
        SESSION_COOKIE_HTTPONLY=False,
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )

    class CallbackService:
        settings = production_settings

        def complete_github_login(self, code: str, state: str):
            return object(), "test-session-cookie"

        def trusted_frontend_url(self) -> str:
            return production_settings.FRONTEND_URL

    app.state.settings = production_settings
    app.dependency_overrides[get_auth_service] = lambda: CallbackService()
    response = TestClient(app, follow_redirects=False).get(
        "/api/v1/auth/github/callback?code=test-code&state=test-state"
    )

    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "secure" in cookie


def test_logout_requires_matching_csrf_double_submit_token(
    app, auth_settings: Settings
) -> None:
    class LogoutService:
        settings = auth_settings
        logged_out_token: str | None = None

        def logout(self, session_token: str | None) -> None:
            self.logged_out_token = session_token

    logout_service = LogoutService()
    app.state.settings = auth_settings
    app.dependency_overrides[get_auth_service] = lambda: logout_service
    client = TestClient(app)
    session_token = "session-token"
    csrf_token = generate_csrf_token(session_token, auth_settings.TOKEN_ENCRYPTION_KEY)
    cookies = {
        auth_settings.SESSION_COOKIE_NAME: session_token,
        auth_settings.CSRF_COOKIE_NAME: csrf_token,
    }

    missing = client.post(
        "/api/v1/auth/logout",
        cookies=cookies,
    )
    assert missing.status_code == 403
    assert missing.json()["error"]["code"] == "csrf_validation_failed"

    mismatch = client.post(
        "/api/v1/auth/logout",
        cookies=cookies,
        headers={CSRF_HEADER_NAME: "wrong-token"},
    )
    assert mismatch.status_code == 403
    assert mismatch.json()["error"]["code"] == "csrf_validation_failed"

    missing_cookie = client.post(
        "/api/v1/auth/logout",
        cookies={auth_settings.SESSION_COOKIE_NAME: session_token},
        headers={CSRF_HEADER_NAME: csrf_token},
    )
    assert missing_cookie.status_code == 403

    valid = client.post(
        "/api/v1/auth/logout",
        cookies=cookies,
        headers={CSRF_HEADER_NAME: csrf_token},
    )
    assert valid.status_code == 200
    assert logout_service.logged_out_token == session_token

    set_cookie_headers = valid.headers.get_list("set-cookie")
    assert len(set_cookie_headers) == 2
    session_cookie = next(
        value.lower()
        for value in set_cookie_headers
        if value.startswith(f"{auth_settings.SESSION_COOKIE_NAME}=")
    )
    csrf_cookie = next(
        value.lower()
        for value in set_cookie_headers
        if value.startswith(f"{auth_settings.CSRF_COOKIE_NAME}=")
    )
    for cookie in (session_cookie, csrf_cookie):
        assert "max-age=0" in cookie
        assert "path=/" in cookie
        assert "samesite=lax" in cookie
    assert "httponly" in session_cookie
    assert "httponly" not in csrf_cookie
    assert "secure" not in session_cookie
    assert "secure" not in csrf_cookie
