from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings
from app.core.exceptions import GitHubAppProviderError, GitHubResourceNotFoundError
from app.core.logging import get_logger
from app.services.github_app_service import (
    GITHUB_HTTP_TIMEOUT,
    GitHubAppService,
    InstallationAccessToken,
    InstallationTokenCache,
)

logger = get_logger(__name__)

MAX_PAGINATION_PAGES = 1000
_PROTECTED_HEADERS = {"authorization", "accept", "x-github-api-version", "user-agent"}
_LINK_SEGMENT = re.compile(r'<([^<>]*)>\s*;\s*rel="([^"]+)"')


class GitHubApiClient:
    """Authenticated GitHub API client using installation access tokens.

    OAuth user tokens are never used here. Tokens come from an
    InstallationTokenCache (or an injected provider) and are sent only in
    the Authorization header, which is never logged.
    """

    def __init__(
        self,
        settings: Settings,
        token_provider: Callable[[int], InstallationAccessToken]
        | InstallationTokenCache
        | None = None,
        http_client_factory: Callable[[], httpx.Client] | None = None,
        _app_service: GitHubAppService | None = None,
    ) -> None:
        self.settings = settings
        self._app_service = _app_service or GitHubAppService(settings)
        if token_provider is None:
            skew = settings.GITHUB_INSTALLATION_TOKEN_REFRESH_SKEW_SECONDS
            token_provider = InstallationTokenCache(
                self._app_service, refresh_skew_seconds=skew
            )
        self._token_provider = token_provider
        self._http_client_factory = http_client_factory or self._create_http_client

    @staticmethod
    def _create_http_client() -> httpx.Client:
        return httpx.Client(timeout=GITHUB_HTTP_TIMEOUT, follow_redirects=False)

    # --- public API ---

    def get_json(
        self,
        installation_id: int,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        allow_missing: bool = False,
    ) -> Any:
        """Fetch JSON, optionally distinguishing absent resources.

        ``allow_missing=True`` maps only GitHub 404/410 responses to
        ``GitHubResourceNotFoundError``. Every other failure keeps the
        existing generic ``GitHubAppProviderError`` behavior.
        """
        token = self._token_for(installation_id)
        url = self._resolve_url(path)
        response = self._send(
            token, "GET", url, params=params, allow_missing=allow_missing
        )
        return self._json_body(response)

    def request_json(
        self,
        installation_id: int,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        if not isinstance(method, str) or not method.strip():
            raise ValueError("HTTP method must not be empty.")
        token = self._token_for(installation_id)
        url = self._resolve_url(path)
        response = self._send(
            token,
            method.upper(),
            url,
            params=params,
            json_body=json_body,
            headers=headers,
        )
        return self._json_body(response)

    def get_paginated_list(
        self,
        installation_id: int,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        items_key: str | None = None,
    ) -> list[Any]:
        """Fetch every page of a GitHub list endpoint.

        When ``items_key`` is omitted the response body must be a JSON array
        (existing callers). When ``items_key`` is set the body must be an
        envelope object containing that key plus a consistent ``total_count``;
        the final collected length must match ``total_count``.
        """
        token = self._token_for(installation_id)
        url: httpx.URL | None = self._resolve_url(path, params=params)
        items: list[Any] = []
        visited: set[str] = set()
        pages = 0
        expected_total: int | None = None
        while url is not None:
            if str(url) in visited:
                raise GitHubAppProviderError()
            visited.add(str(url))
            pages += 1
            if pages > MAX_PAGINATION_PAGES:
                raise GitHubAppProviderError()
            response = self._send(token, "GET", url)
            payload = self._json_body(response)
            if items_key is None:
                if not isinstance(payload, list):
                    raise GitHubAppProviderError()
                items.extend(payload)
            else:
                page_items, page_total = self._extract_paginated_envelope(
                    payload, items_key
                )
                if expected_total is None:
                    expected_total = page_total
                elif page_total != expected_total:
                    raise GitHubAppProviderError()
                items.extend(page_items)
            url = self._next_page_url(response.headers.get("Link"))
        if items_key is not None and (
            expected_total is None or len(items) != expected_total
        ):
            raise GitHubAppProviderError()
        return items

    @staticmethod
    def _extract_paginated_envelope(
        payload: Any, items_key: str
    ) -> tuple[list[Any], int]:
        if not isinstance(items_key, str) or not items_key:
            raise GitHubAppProviderError()
        if not isinstance(payload, dict):
            raise GitHubAppProviderError()
        total_count = payload.get("total_count")
        if (
            isinstance(total_count, bool)
            or not isinstance(total_count, int)
            or total_count < 0
        ):
            raise GitHubAppProviderError()
        page_items = payload.get(items_key)
        if not isinstance(page_items, list):
            raise GitHubAppProviderError()
        return page_items, total_count

    # --- internals ---

    def _token_for(self, installation_id: int) -> InstallationAccessToken:
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id <= 0
        ):
            raise ValueError("Installation ID must be a positive integer.")
        token = self._token_provider(installation_id)
        if (
            not isinstance(token, InstallationAccessToken)
            or not token.access_token.strip()
        ):
            raise GitHubAppProviderError()
        return token

    def _base_url(self) -> str:
        return self._app_service.get_api_base_url()

    def _resolve_url(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> httpx.URL:
        if (
            not isinstance(path, str)
            or not path.strip()
            or any(c in path for c in "\r\n")
        ):
            raise GitHubAppProviderError()
        base = httpx.URL(self._base_url())
        candidate = path.strip()
        parts = urlsplit(candidate)
        if parts.netloc or parts.scheme:
            url = httpx.URL(candidate)
            if not self._same_origin(url, base):
                raise GitHubAppProviderError()
        else:
            # Reject protocol-relative and backslash tricks before joining.
            if candidate.startswith(("//", "\\\\")):
                raise GitHubAppProviderError()
            url = base.join(candidate if candidate.startswith("/") else f"/{candidate}")
            # httpx join on a base without trailing slash drops the last
            # segment; rebuild if the path is absolute.
            if candidate.startswith("/"):
                url = httpx.URL(f"{str(base).rstrip('/')}{candidate}")
        if params:
            url = url.copy_merge_params(params)
        if not self._same_origin(url, base):
            raise GitHubAppProviderError()
        return url

    @staticmethod
    def _same_origin(url: httpx.URL, base: httpx.URL) -> bool:
        try:
            _ = url.port
        except ValueError:
            return False
        return (
            url.scheme.lower() == base.scheme.lower()
            and bool(url.host)
            and url.host.lower() == base.host.lower()
            and (url.port or (443 if url.scheme.lower() == "https" else 80))
            == (base.port or (443 if base.scheme.lower() == "https" else 80))
            and not url.username
            and not url.password
        )

    def _headers(
        self, token: InstallationAccessToken, extra: dict[str, str] | None
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token.access_token}",
            "X-GitHub-Api-Version": self.settings.GITHUB_API_VERSION,
            "User-Agent": "Codevanta",
        }
        if extra:
            for key, value in extra.items():
                if key.lower() in _PROTECTED_HEADERS:
                    continue
                if "\r" in key or "\n" in key or "\r" in value or "\n" in value:
                    raise ValueError("Invalid header value.")
                headers[key] = value
        return headers

    def _send(
        self,
        token: InstallationAccessToken,
        method: str,
        url: httpx.URL,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        allow_missing: bool = False,
    ) -> httpx.Response:
        try:
            with self._http_client_factory() as client:
                response = client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=self._headers(token, headers),
                    timeout=GITHUB_HTTP_TIMEOUT,
                    follow_redirects=False,
                )
                response.raise_for_status()
                return response
        except httpx.HTTPStatusError as exc:
            if allow_missing and exc.response.status_code in (404, 410):
                raise GitHubResourceNotFoundError() from None
            logger.warning("GitHub API request failed: %s", type(exc).__name__)
            raise GitHubAppProviderError() from None
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("GitHub API request failed: %s", type(exc).__name__)
            raise GitHubAppProviderError() from None

    @staticmethod
    def _json_body(response: httpx.Response) -> Any:
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            logger.warning("GitHub API returned invalid JSON: %s", type(exc).__name__)
            raise GitHubAppProviderError() from None

    def _next_page_url(self, link_header: str | None) -> httpx.URL | None:
        if link_header is None or not link_header.strip():
            return None
        base = httpx.URL(self._base_url())
        segments = [seg.strip() for seg in link_header.split(",") if seg.strip()]
        if not segments:
            raise GitHubAppProviderError()
        next_url: httpx.URL | None = None
        for segment in segments:
            match = _LINK_SEGMENT.fullmatch(segment)
            if match is None:
                raise GitHubAppProviderError()
            target, rel = match.group(1).strip(), match.group(2).strip()
            if rel != "next":
                continue
            if next_url is not None or not target:
                raise GitHubAppProviderError()
            try:
                candidate = httpx.URL(target)
                _ = candidate.port
            except (httpx.InvalidURL, ValueError):
                raise GitHubAppProviderError() from None
            if not self._same_origin(candidate, base):
                raise GitHubAppProviderError()
            next_url = candidate
        return next_url
