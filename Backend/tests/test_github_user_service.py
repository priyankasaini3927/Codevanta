from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.exceptions import InstallationSetupError
from app.core.security import decrypt_token, encrypt_token
from app.models.github_oauth_token import GitHubOAuthToken
from app.models.user import User
from app.services.github_user_service import GitHubUserService


@pytest.fixture
def user_settings() -> Settings:
    return Settings(
        APP_ENV="development",
        GITHUB_CLIENT_ID="Iv1.test-client",
        GITHUB_CLIENT_SECRET="test-client-secret",
        GITHUB_API_BASE_URL="https://api.github.com",
        TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )


@pytest.fixture
def user_db() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (User.__table__, GitHubOAuthToken.__table__):
        table.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def make_user(
    db: Session, user_id: str = "user-a", github_id: int = 1, username: str = "alice"
) -> User:
    user = User(id=user_id, github_user_id=github_id, username=username)
    db.add(user)
    db.commit()
    return user


def make_token(
    db: Session,
    settings: Settings,
    user: User,
    *,
    access_token: str = "ghu_valid",
    expires_at: datetime | None = None,
    refresh_token: str | None = None,
    refresh_token_expires_at: datetime | None = None,
) -> GitHubOAuthToken:
    token = GitHubOAuthToken(
        id="token-a",
        user_id=user.id,
        access_token_encrypted=encrypt_token(
            access_token, settings.TOKEN_ENCRYPTION_KEY
        ),
        refresh_token_encrypted=(
            encrypt_token(refresh_token, settings.TOKEN_ENCRYPTION_KEY)
            if refresh_token is not None
            else None
        ),
        token_type="bearer",
        scope="read:user",
        expires_at=expires_at,
        refresh_token_expires_at=refresh_token_expires_at,
    )
    db.add(token)
    db.commit()
    return token


def make_service(db: Session, settings: Settings, handler) -> GitHubUserService:
    return GitHubUserService(
        db,
        settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def installations_page(
    total_count: int, ids: list[int], *, next_url: str | None = None
):
    headers = {}
    if next_url is not None:
        headers["Link"] = f'<{next_url}>; rel="next"'
    return httpx.Response(
        200,
        json={
            "total_count": total_count,
            "installations": [{"id": installation_id} for installation_id in ids],
        },
        headers=headers,
    )


# --- token acquisition ---


def test_missing_user_token_fails_closed(user_db, user_settings) -> None:
    user = make_user(user_db)
    service = make_service(
        user_db,
        user_settings,
        lambda _: pytest.fail("provider must not be called without a token"),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


def test_expired_token_without_refresh_token_fails_closed(
    user_db, user_settings
) -> None:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        expires_at=now() - timedelta(minutes=1),
    )
    service = make_service(
        user_db,
        user_settings,
        lambda _: pytest.fail("provider must not be called without a usable token"),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


def test_unreadable_token_fails_closed(user_db, user_settings) -> None:
    user = make_user(user_db)
    token = make_token(user_db, user_settings, user)
    token.access_token_encrypted = "not-a-fernet-token"
    user_db.commit()
    service = make_service(
        user_db,
        user_settings,
        lambda _: pytest.fail("provider must not be called with an unreadable token"),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


# --- provider verification / pagination ---


def test_valid_user_token_verifies_installation_across_all_pages(
    user_db, user_settings
) -> None:
    user = make_user(user_db)
    make_token(user_db, user_settings, user)
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        assert request.headers["authorization"] == "Bearer ghu_valid"
        if "page=2" in str(request.url):
            return installations_page(2, [777])
        return installations_page(
            2,
            [111],
            next_url="https://api.github.com/user/installations?per_page=100&page=2",
        )

    service = make_service(user_db, user_settings, handler)
    service.verify_installation_access(user, 777)

    assert len(seen_urls) == 2
    assert "per_page=100" in seen_urls[0]
    assert "page=2" in seen_urls[1]


def test_installation_not_on_first_page_is_still_found(user_db, user_settings) -> None:
    user = make_user(user_db)
    make_token(user_db, user_settings, user)

    def handler(request: httpx.Request) -> httpx.Response:
        if "page=2" in str(request.url):
            return installations_page(2, [777])
        return installations_page(
            2,
            [111],
            next_url="https://api.github.com/user/installations?per_page=100&page=2",
        )

    make_service(user_db, user_settings, handler).verify_installation_access(user, 777)


def test_inaccessible_installation_fails_closed(user_db, user_settings) -> None:
    user = make_user(user_db)
    make_token(user_db, user_settings, user)
    service = make_service(
        user_db,
        user_settings,
        lambda _: installations_page(2, [111, 222]),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"message": "Bad credentials"}),
        httpx.Response(403, json={"message": "Forbidden"}),
    ],
)
def test_provider_authorization_failure_fails_closed(
    user_db, user_settings, response
) -> None:
    user = make_user(user_db)
    make_token(user_db, user_settings, user)
    service = make_service(user_db, user_settings, lambda _: response)

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"total_count": -1, "installations": []},
        {"total_count": True, "installations": []},
        {"total_count": 1, "installations": "nope"},
        {"total_count": 1, "installations": [{"id": "777"}]},
        {"total_count": 1, "installations": [{"id": True}]},
        {"total_count": 1, "installations": [{"id": 0}]},
        {"total_count": 1, "installations": [{"id": 777}, {"id": 777}]},
        {"total_count": 2, "installations": [{"id": 777}]},
    ],
)
def test_malformed_provider_payload_fails_closed(
    user_db, user_settings, payload
) -> None:
    user = make_user(user_db)
    make_token(user_db, user_settings, user)
    service = make_service(
        user_db,
        user_settings,
        lambda _: httpx.Response(200, json=payload),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


@pytest.mark.parametrize(
    "link_header",
    [
        '<https://evil.example/user/installations?page=2>; rel="next"',
        '<https://api.github.com/user/installations?page=2>; rel="next", <bad>; rel="next"',
        "not-a-link",
    ],
)
def test_unsafe_or_malformed_pagination_links_fail_closed(
    user_db, user_settings, link_header
) -> None:
    user = make_user(user_db)
    make_token(user_db, user_settings, user)
    service = make_service(
        user_db,
        user_settings,
        lambda _: httpx.Response(
            200,
            json={"total_count": 1, "installations": [{"id": 777}]},
            headers={"Link": link_header},
        ),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


# --- token refresh ---


def test_expired_token_is_refreshed_with_user_authorization(
    user_db, user_settings
) -> None:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        access_token="ghu_expired",
        expires_at=now() - timedelta(minutes=1),
        refresh_token="ghr_refresh",
        refresh_token_expires_at=now() + timedelta(days=1),
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if str(request.url) == "https://github.com/login/oauth/access_token":
            assert request.method == "POST"
            body = request.content.decode()
            assert "grant_type=refresh_token" in body
            assert "refresh_token=ghr_refresh" in body
            return httpx.Response(
                200,
                json={
                    "access_token": "ghu_refreshed",
                    "expires_in": 28800,
                    "refresh_token": "ghr_rotated",
                    "refresh_token_expires_in": 15897600,
                    "token_type": "bearer",
                    "scope": "read:user",
                },
            )
        assert request.headers["authorization"] == "Bearer ghu_refreshed"
        return installations_page(1, [777])

    service = make_service(user_db, user_settings, handler)
    service.verify_installation_access(user, 777)

    token = user_db.scalar(select(GitHubOAuthToken))
    assert (
        decrypt_token(token.access_token_encrypted, user_settings.TOKEN_ENCRYPTION_KEY)
        == "ghu_refreshed"
    )
    assert (
        decrypt_token(token.refresh_token_encrypted, user_settings.TOKEN_ENCRYPTION_KEY)
        == "ghr_rotated"
    )
    assert token.expires_at > now()
    assert token.refresh_token_expires_at > now()
    assert len(requests) == 2


def test_refresh_releases_row_lock_before_http_call(user_db, user_settings) -> None:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        expires_at=now() - timedelta(minutes=1),
        refresh_token="ghr_refresh",
        refresh_token_expires_at=now() + timedelta(days=1),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://github.com/login/oauth/access_token":
            # The service must not hold a database transaction (or row lock)
            # while the external refresh request is in flight.
            assert not user_db.in_transaction()
            return httpx.Response(
                200,
                json={
                    "access_token": "ghu_refreshed",
                    "expires_in": 28800,
                    "refresh_token": "ghr_rotated",
                    "refresh_token_expires_in": 15897600,
                    "token_type": "bearer",
                    "scope": "read:user",
                },
            )
        return installations_page(1, [777])

    make_service(user_db, user_settings, handler).verify_installation_access(user, 777)


def test_stale_refresh_response_does_not_overwrite_concurrent_rotation(
    user_db, user_settings
) -> None:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        access_token="ghu_old",
        expires_at=now() - timedelta(minutes=1),
        refresh_token="ghr_old",
        refresh_token_expires_at=now() + timedelta(days=1),
    )
    seen_authorizations: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://github.com/login/oauth/access_token":
            # Simulate another request completing a refresh and rotating the
            # credentials before this (now stale) response is persisted.
            concurrent = user_db.scalar(select(GitHubOAuthToken))
            concurrent.access_token_encrypted = encrypt_token(
                "ghu_concurrent", user_settings.TOKEN_ENCRYPTION_KEY
            )
            concurrent.refresh_token_encrypted = encrypt_token(
                "ghr_new", user_settings.TOKEN_ENCRYPTION_KEY
            )
            concurrent.expires_at = now() + timedelta(hours=8)
            concurrent.refresh_token_expires_at = now() + timedelta(days=30)
            user_db.commit()
            return httpx.Response(
                200,
                json={
                    "access_token": "ghu_stale",
                    "expires_in": 28800,
                    "refresh_token": "ghr_stale",
                    "refresh_token_expires_in": 15897600,
                    "token_type": "bearer",
                    "scope": "read:user",
                },
            )
        seen_authorizations.append(request.headers["authorization"])
        return installations_page(1, [777])

    make_service(user_db, user_settings, handler).verify_installation_access(user, 777)

    token = user_db.scalar(select(GitHubOAuthToken))
    assert (
        decrypt_token(token.access_token_encrypted, user_settings.TOKEN_ENCRYPTION_KEY)
        == "ghu_concurrent"
    )
    assert (
        decrypt_token(token.refresh_token_encrypted, user_settings.TOKEN_ENCRYPTION_KEY)
        == "ghr_new"
    )
    assert seen_authorizations == ["Bearer ghu_concurrent"]


def test_concurrent_rotation_without_usable_token_fails_closed(
    user_db, user_settings
) -> None:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        access_token="ghu_old",
        expires_at=now() - timedelta(minutes=1),
        refresh_token="ghr_old",
        refresh_token_expires_at=now() + timedelta(days=1),
    )
    provider_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        provider_calls.append(str(request.url))
        if str(request.url) == "https://github.com/login/oauth/access_token":
            concurrent = user_db.scalar(select(GitHubOAuthToken))
            concurrent.access_token_encrypted = encrypt_token(
                "ghu_concurrent", user_settings.TOKEN_ENCRYPTION_KEY
            )
            concurrent.refresh_token_encrypted = encrypt_token(
                "ghr_new", user_settings.TOKEN_ENCRYPTION_KEY
            )
            concurrent.expires_at = now() - timedelta(minutes=1)
            user_db.commit()
            return httpx.Response(
                200,
                json={
                    "access_token": "ghu_stale",
                    "expires_in": 28800,
                    "refresh_token": "ghr_stale",
                    "refresh_token_expires_in": 15897600,
                    "token_type": "bearer",
                    "scope": "read:user",
                },
            )
        return installations_page(1, [777])

    with pytest.raises(InstallationSetupError):
        make_service(user_db, user_settings, handler).verify_installation_access(
            user, 777
        )

    token = user_db.scalar(select(GitHubOAuthToken))
    assert (
        decrypt_token(token.access_token_encrypted, user_settings.TOKEN_ENCRYPTION_KEY)
        == "ghu_concurrent"
    )
    assert (
        decrypt_token(token.refresh_token_encrypted, user_settings.TOKEN_ENCRYPTION_KEY)
        == "ghr_new"
    )
    assert provider_calls == ["https://github.com/login/oauth/access_token"]


def test_refresh_failure_fails_closed(user_db, user_settings) -> None:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        expires_at=now() - timedelta(minutes=1),
        refresh_token="ghr_refresh",
        refresh_token_expires_at=now() + timedelta(days=1),
    )
    service = make_service(
        user_db,
        user_settings,
        lambda _: httpx.Response(401, json={"error": "bad_refresh_token"}),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


def test_malformed_refresh_response_fails_closed(user_db, user_settings) -> None:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        expires_at=now() - timedelta(minutes=1),
        refresh_token="ghr_refresh",
        refresh_token_expires_at=now() + timedelta(days=1),
    )
    service = make_service(
        user_db,
        user_settings,
        lambda _: httpx.Response(
            200,
            json={"refresh_token": "ghr_rotated", "expires_in": 28800},
        ),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


def test_expired_refresh_token_fails_closed_without_provider_call(
    user_db, user_settings
) -> None:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        expires_at=now() - timedelta(minutes=1),
        refresh_token="ghr_refresh",
        refresh_token_expires_at=now() - timedelta(minutes=1),
    )
    service = make_service(
        user_db,
        user_settings,
        lambda _: pytest.fail("refresh must not be attempted with an expired token"),
    )

    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


# --- strict refresh response validation ---


def refresh_payload(**overrides):
    payload = {
        "access_token": "ghu_refreshed",
        "expires_in": 28800,
        "refresh_token": "ghr_rotated",
        "refresh_token_expires_in": 15897600,
        "token_type": "bearer",
        "scope": "read:user",
    }
    payload.update(overrides)
    return payload


def expired_refresh_user(user_db, user_settings) -> User:
    user = make_user(user_db)
    make_token(
        user_db,
        user_settings,
        user,
        expires_at=now() - timedelta(minutes=1),
        refresh_token="ghr_refresh",
        refresh_token_expires_at=now() + timedelta(days=1),
    )
    return user


def assert_refresh_rejected(user_db, user_settings, payload: dict) -> None:
    user = expired_refresh_user(user_db, user_settings)
    service = make_service(
        user_db,
        user_settings,
        lambda _: httpx.Response(200, json=payload),
    )
    with pytest.raises(InstallationSetupError):
        service.verify_installation_access(user, 777)


@pytest.mark.parametrize(
    "overrides",
    [
        {"access_token": ""},
        {"access_token": "   "},
        {"access_token": " ghu_refreshed "},
        {"access_token": 123},
        {"access_token": None},
        {"token_type": ""},
        {"token_type": "token"},
        {"token_type": " bearer"},
        {"token_type": "bearer "},
        {"token_type": 123},
        {"token_type": True},
        {"token_type": None},
        {"scope": 123},
        {"scope": None},
        {"scope": ["read:user"]},
        {"expires_in": 0},
        {"expires_in": -1},
        {"expires_in": True},
        {"expires_in": "28800"},
        {"expires_in": None},
        {"expires_in": 10**100},
        {"refresh_token": ""},
        {"refresh_token": "   "},
        {"refresh_token": " ghr_rotated "},
        {"refresh_token": 123},
        {"refresh_token": None},
        {"refresh_token_expires_in": 0},
        {"refresh_token_expires_in": -1},
        {"refresh_token_expires_in": True},
        {"refresh_token_expires_in": "15897600"},
        {"refresh_token_expires_in": None},
        {"refresh_token_expires_in": 10**100},
    ],
)
def test_refresh_response_with_invalid_field_fails_closed(
    user_db, user_settings, overrides
) -> None:
    assert_refresh_rejected(user_db, user_settings, refresh_payload(**overrides))


@pytest.mark.parametrize(
    "missing_key",
    [
        "access_token",
        "token_type",
        "expires_in",
        "refresh_token",
        "refresh_token_expires_in",
    ],
)
def test_refresh_response_missing_required_field_fails_closed(
    user_db, user_settings, missing_key
) -> None:
    payload = refresh_payload()
    payload.pop(missing_key)
    assert_refresh_rejected(user_db, user_settings, payload)


@pytest.mark.parametrize("token_type", ["bearer", "Bearer", "BEARER"])
@pytest.mark.parametrize("scope", ["", "read:user"])
def test_refresh_accepts_empty_scope_and_bearer_case_variants(
    user_db, user_settings, token_type, scope
) -> None:
    user = expired_refresh_user(user_db, user_settings)
    payload = refresh_payload(token_type=token_type, scope=scope)

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://github.com/login/oauth/access_token":
            return httpx.Response(200, json=payload)
        return installations_page(1, [777])

    make_service(user_db, user_settings, handler).verify_installation_access(user, 777)

    token = user_db.scalar(select(GitHubOAuthToken))
    assert token is not None
    assert token.token_type == token_type
    assert token.scope == scope


def test_refresh_without_scope_is_accepted(user_db, user_settings) -> None:
    user = expired_refresh_user(user_db, user_settings)
    payload = refresh_payload()
    payload.pop("scope")

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://github.com/login/oauth/access_token":
            return httpx.Response(200, json=payload)
        return installations_page(1, [777])

    make_service(user_db, user_settings, handler).verify_installation_access(user, 777)

    token = user_db.scalar(select(GitHubOAuthToken))
    assert token is not None
    assert token.scope is None
