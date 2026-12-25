import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import (
    GitHubAppProviderError,
    GitHubResourceNotFoundError,
)
from app.services.github_api_client import GitHubApiClient
from app.services.github_app_service import (
    InstallationAccessToken,
    InstallationTokenCache,
)

BASE = "https://api.github.com"
FAR_FUTURE = "2030-01-01T00:00:00Z"


def make_settings(**overrides) -> Settings:
    values = {
        "GITHUB_API_BASE_URL": BASE,
        "GITHUB_API_VERSION": "2022-11-28",
        "DATABASE_URL": "mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    }
    values.update(overrides)
    return Settings(**values)


def token_value(installation_id: int = 1, expires_at=None) -> InstallationAccessToken:
    return InstallationAccessToken(
        access_token=f"ghs-installation-{installation_id}",
        expires_at=expires_at or (datetime.now(UTC) + timedelta(hours=1)),
    )


class FakeTokenService:
    def __init__(self, expires_at=None, error=None, delay=0.0):
        self.calls: list[int] = []
        self.expires_at = expires_at
        self.error = error
        self.delay = delay

    def create_installation_token(
        self, installation_id: int
    ) -> InstallationAccessToken:
        self.calls.append(installation_id)
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return token_value(installation_id, self.expires_at)


class FakeClock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


# --- Token cache ---


def test_token_cache_miss_then_hit_reuses_token() -> None:
    provider = FakeTokenService()
    cache = InstallationTokenCache(provider)
    first = cache.get_token(10)
    second = cache.get_token(10)
    assert first.access_token == second.access_token == "ghs-installation-10"
    assert provider.calls == [10]


def test_token_cache_isolates_installations() -> None:
    provider = FakeTokenService()
    cache = InstallationTokenCache(provider)
    assert cache.get_token(1).access_token == "ghs-installation-1"
    assert cache.get_token(2).access_token == "ghs-installation-2"
    assert cache.get_token(1).access_token == "ghs-installation-1"
    assert provider.calls == [1, 2]


def test_token_cache_refreshes_before_expiry_within_skew() -> None:
    start = datetime(2030, 1, 1, tzinfo=UTC)
    clock = FakeClock(start)
    provider = FakeTokenService(expires_at=start + timedelta(minutes=10))
    cache = InstallationTokenCache(provider, refresh_skew_seconds=300, now_fn=clock)
    cache.get_token(5)
    # 6 minutes remain (> 5 min skew): still cached.
    clock.now = start + timedelta(minutes=4)
    cache.get_token(5)
    assert provider.calls == [5]
    # 4 minutes remain (< skew): refresh.
    clock.now = start + timedelta(minutes=6)
    cache.get_token(5)
    assert provider.calls == [5, 5]


def test_token_cache_does_not_return_expired_token() -> None:
    start = datetime(2030, 1, 1, tzinfo=UTC)
    clock = FakeClock(start)
    provider = FakeTokenService(expires_at=start + timedelta(minutes=1))
    cache = InstallationTokenCache(provider, refresh_skew_seconds=0, now_fn=clock)
    cache.get_token(5)
    clock.now = start + timedelta(minutes=2)
    with pytest.raises(GitHubAppProviderError):
        # provider now returns an already-expired token on refresh
        provider.expires_at = start - timedelta(minutes=1)
        cache.get_token(5)


def test_token_cache_failed_exchange_is_not_cached_and_not_stale() -> None:
    provider = FakeTokenService(error=GitHubAppProviderError())
    cache = InstallationTokenCache(provider)
    with pytest.raises(GitHubAppProviderError):
        cache.get_token(7)
    provider.error = None
    assert cache.get_token(7).access_token == "ghs-installation-7"
    assert provider.calls == [7, 7]


def test_token_cache_single_flight_under_concurrency() -> None:
    provider = FakeTokenService(delay=0.05)
    cache = InstallationTokenCache(provider)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: cache.get_token(42).access_token, range(8)))
    assert results == ["ghs-installation-42"] * 8
    assert provider.calls == [42]


@pytest.mark.parametrize("bad_id", [0, -3, True, "12", 1.5])
def test_token_cache_rejects_invalid_installation_id(bad_id) -> None:
    cache = InstallationTokenCache(FakeTokenService())
    with pytest.raises(ValueError):
        cache.get_token(bad_id)


def test_token_cache_token_not_in_repr() -> None:
    assert "ghs-installation-1" not in repr(token_value(1))


# --- API client ---


def make_client(handler, token_provider=None, settings=None) -> GitHubApiClient:
    return GitHubApiClient(
        settings or make_settings(),
        token_provider=token_provider or (lambda iid: token_value(iid)),
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(1.0),
            follow_redirects=True,
        ),
    )


def test_api_client_sends_correct_headers_and_returns_json() -> None:
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"id": 1})

    client = make_client(handler)
    result = client.get_json(9, "/repos/o/r")
    assert result == {"id": 1}
    req = seen[0]
    assert req.method == "GET"
    assert str(req.url) == "https://api.github.com/repos/o/r"
    assert req.headers["authorization"] == "Bearer ghs-installation-9"
    assert req.headers["accept"] == "application/vnd.github+json"
    assert req.headers["x-github-api-version"] == "2022-11-28"
    assert req.headers["user-agent"] == "Codevanta"


def test_api_client_http_error_is_safe_and_does_not_leak_token_or_jwt(
    tmp_path, caplog
) -> None:
    marker = "ghs-installation-9"

    def handler(request):
        return httpx.Response(
            500, text=f"boom {request.headers['authorization']} {marker}"
        )

    client = make_client(handler)
    with pytest.raises(GitHubAppProviderError) as exc:
        client.get_json(9, "/repos/o/r")
    assert marker not in str(exc.value)
    assert marker not in caplog.text
    assert "Bearer" not in caplog.text


@pytest.mark.parametrize("status_code", [404, 410])
def test_api_client_missing_resource_is_distinguished_when_opted_in(
    status_code,
) -> None:
    def handler(request):
        return httpx.Response(status_code, text="resource is gone")

    client = make_client(handler)
    with pytest.raises(GitHubResourceNotFoundError) as exc:
        client.get_json(1, "/x", allow_missing=True)
    assert "resource is gone" not in str(exc.value)


@pytest.mark.parametrize("status_code", [401, 403, 429, 500])
def test_api_provider_failures_are_not_treated_as_missing_resources(
    status_code,
) -> None:
    def handler(request):
        return httpx.Response(status_code, text="provider failure")

    client = make_client(handler)
    with pytest.raises(GitHubAppProviderError) as exc:
        client.get_json(1, "/x", allow_missing=True)
    assert not isinstance(exc.value, GitHubResourceNotFoundError)


def test_api_client_missing_resource_stays_generic_without_opt_in() -> None:
    client = make_client(lambda r: httpx.Response(404, text="missing"))
    with pytest.raises(GitHubAppProviderError) as exc:
        client.get_json(1, "/x")
    assert not isinstance(exc.value, GitHubResourceNotFoundError)


def test_api_client_transport_failure_is_not_treated_as_missing_resource() -> None:
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    client = make_client(handler)
    with pytest.raises(GitHubAppProviderError) as exc:
        client.get_json(1, "/x", allow_missing=True)
    assert not isinstance(exc.value, GitHubResourceNotFoundError)


def test_api_client_timeout_is_safe_error() -> None:
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    client = make_client(handler)
    with pytest.raises(GitHubAppProviderError):
        client.get_json(1, "/x")


def test_api_client_invalid_json_is_provider_error() -> None:
    def handler(request):
        return httpx.Response(200, text="not-json")

    client = make_client(handler)
    with pytest.raises(GitHubAppProviderError):
        client.get_json(1, "/x")


def test_api_client_does_not_follow_redirect() -> None:
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.example/x"})

    client = make_client(handler)
    with pytest.raises(GitHubAppProviderError):
        client.get_json(1, "/x")
    assert len(calls) == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/x",
        "//evil.example/x",
        "https://api.github.com.evil.example/x",
    ],
)
def test_api_client_rejects_initial_url_to_unexpected_host(url) -> None:
    client = make_client(lambda r: httpx.Response(200, json={}))
    with pytest.raises(GitHubAppProviderError):
        client.get_json(1, url)


def test_api_client_rejects_invalid_installation_id() -> None:
    client = make_client(lambda r: httpx.Response(200, json={}))
    with pytest.raises(ValueError):
        client.get_json(0, "/x")


def test_api_client_post_json_body() -> None:
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(201, json={"created": True})

    client = make_client(handler)
    assert client.request_json(3, "POST", "/app/things", json_body={"a": 1}) == {
        "created": True
    }
    assert seen[0].method == "POST"
    assert seen[0].content == b'{"a":1}'


def test_api_client_no_content_returns_none() -> None:
    client = make_client(lambda r: httpx.Response(204))
    assert client.request_json(1, "DELETE", "/x") is None


# --- Pagination ---


def page_handler(pages):
    def handler(request):
        key = str(request.url)
        if key not in pages:
            return httpx.Response(404, json={"message": "nope"})
        status, payload, link = pages[key]
        headers = {"Link": link} if link else {}
        return httpx.Response(status, json=payload, headers=headers)

    return handler


def test_pagination_single_page_without_link_header() -> None:
    client = make_client(
        page_handler(
            {
                "https://api.github.com/items": (200, [{"n": 1}], None),
            }
        )
    )
    assert client.get_paginated_list(1, "/items") == [{"n": 1}]


def test_pagination_multiple_pages_follows_next_and_keeps_auth() -> None:
    seen_auth = []
    pages = {
        "https://api.github.com/items?per_page=2": (
            200,
            [{"n": 1}, {"n": 2}],
            '<https://api.github.com/items?per_page=2&page=2>; rel="next", <https://api.github.com/items?per_page=2&page=3>; rel="last"',
        ),
        "https://api.github.com/items?per_page=2&page=2": (
            200,
            [{"n": 3}],
            '<https://api.github.com/items?per_page=2&page=3>; rel="next"',
        ),
        "https://api.github.com/items?per_page=2&page=3": (200, [{"n": 4}], None),
    }

    def handler(request):
        seen_auth.append(request.headers.get("authorization"))
        return page_handler(pages)(request)

    client = make_client(handler)
    result = client.get_paginated_list(8, "/items", params={"per_page": 2})
    assert result == [{"n": 1}, {"n": 2}, {"n": 3}, {"n": 4}]
    assert seen_auth == ["Bearer ghs-installation-8"] * 3


def test_pagination_empty_result_set() -> None:
    client = make_client(
        page_handler(
            {
                "https://api.github.com/items": (200, [], None),
            }
        )
    )
    assert client.get_paginated_list(1, "/items") == []


@pytest.mark.parametrize(
    "link",
    [
        "not-a-link-header",
        "<https://api.github.com/items?page=2>; rel=next",  # unquoted rel
        "<https://api.github.com/items?page=2>",  # no rel
        '<>; rel="next"',
    ],
)
def test_pagination_malformed_link_header_rejected(link) -> None:
    client = make_client(
        page_handler(
            {
                "https://api.github.com/items": (200, [{"n": 1}], link),
            }
        )
    )
    with pytest.raises(GitHubAppProviderError):
        client.get_paginated_list(1, "/items")


def test_pagination_unexpected_host_rejected() -> None:
    client = make_client(
        page_handler(
            {
                "https://api.github.com/items": (
                    200,
                    [{"n": 1}],
                    '<https://evil.example/items?page=2>; rel="next"',
                ),
            }
        )
    )
    with pytest.raises(GitHubAppProviderError):
        client.get_paginated_list(1, "/items")


def test_pagination_http_error_on_subsequent_page() -> None:
    client = make_client(
        page_handler(
            {
                "https://api.github.com/items": (
                    200,
                    [{"n": 1}],
                    '<https://api.github.com/items?page=2>; rel="next"',
                ),
                "https://api.github.com/items?page=2": (
                    500,
                    {"message": "boom ghs-installation-1"},
                    None,
                ),
            }
        )
    )
    with pytest.raises(GitHubAppProviderError) as exc:
        client.get_paginated_list(1, "/items")
    assert "ghs-installation-1" not in str(exc.value)


def test_pagination_non_list_page_rejected() -> None:
    client = make_client(
        page_handler(
            {
                "https://api.github.com/items": (200, {"items": []}, None),
            }
        )
    )
    with pytest.raises(GitHubAppProviderError):
        client.get_paginated_list(1, "/items")


def test_pagination_cycle_rejected() -> None:
    client = make_client(
        page_handler(
            {
                "https://api.github.com/items": (
                    200,
                    [{"n": 1}],
                    '<https://api.github.com/items>; rel="next"',
                ),
            }
        )
    )
    with pytest.raises(GitHubAppProviderError):
        client.get_paginated_list(1, "/items")


def test_settings_token_refresh_skew_default_and_validation() -> None:
    assert make_settings().GITHUB_INSTALLATION_TOKEN_REFRESH_SKEW_SECONDS == 300
    with pytest.raises(ValidationError):
        make_settings(GITHUB_INSTALLATION_TOKEN_REFRESH_SKEW_SECONDS=-1)


def test_api_client_uses_cache_for_token(tmp_path) -> None:
    provider = FakeTokenService()
    cache = InstallationTokenCache(provider)
    seen = []

    def handler(request):
        seen.append(request.headers["authorization"])
        return httpx.Response(200, json={"ok": True})

    client = GitHubApiClient(
        make_settings(),
        token_provider=cache,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )
    client.get_json(11, "/a")
    client.get_json(11, "/b")
    assert provider.calls == [11]
    assert seen == ["Bearer ghs-installation-11"] * 2
