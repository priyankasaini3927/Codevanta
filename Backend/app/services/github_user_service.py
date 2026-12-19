from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import InstallationSetupError
from app.core.logging import get_logger
from app.core.security import decrypt_token, encrypt_token
from app.models.github_oauth_token import GitHubOAuthToken
from app.models.user import User
from app.services.github_app_service import GITHUB_HTTP_TIMEOUT, GitHubAppService

logger = get_logger(__name__)

GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_INSTALLATIONS_PATH = "/user/installations"
USER_INSTALLATIONS_PER_PAGE = 100
MAX_USER_INSTALLATION_PAGES = 100
USER_TOKEN_REFRESH_SKEW = timedelta(seconds=60)
_LINK_SEGMENT = re.compile(r'<([^<>]*)>\s*;\s*rel="([^"]+)"')


class GitHubUserService:
    """GitHub App user authorization: token lifecycle and installation access.

    The OAuth client configured for this application is the GitHub App's own
    client (verified against ``GET /app``), so the stored OAuth token is a
    GitHub App **user access token** (user-to-server). That is the only token
    type accepted by ``GET /user/installations``; an App JWT or an installation
    access token must never be substituted here.

    Provider verification is deliberately fail-closed: a missing, expired,
    unrefreshable, or malformed user token and every provider/payload failure
    surface as the generic ``InstallationSetupError``.
    """

    def __init__(
        self,
        db: Session,
        settings: Settings,
        http_client_factory: Callable[[], httpx.Client] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._app_service = GitHubAppService(settings)
        self._http_client_factory = http_client_factory or self._create_http_client

    @staticmethod
    def _create_http_client() -> httpx.Client:
        return httpx.Client(timeout=GITHUB_HTTP_TIMEOUT, follow_redirects=False)

    @staticmethod
    def _now() -> datetime:
        """Return a UTC datetime compatible with the existing naive DB columns."""
        return datetime.now(UTC).replace(tzinfo=None)

    # --- public API ---


    def list_user_installation_ids(self, user: User) -> set[int]:
        """Return all GitHub App installations accessible to this user."""
        try:
            access_token = self._user_access_token(user)
            return self._fetch_user_installation_ids(access_token)
        except InstallationSetupError:
            raise
        except (httpx.HTTPError, SQLAlchemyError, ValueError, TypeError) as exc:
            logger.warning(
                "GitHub user installation discovery failed: %s",
                type(exc).__name__,
            )
            raise InstallationSetupError() from None

    def verify_installation_access(
        self,
        user: User,
        installation_id: int,
    ) -> None:
        """Raise unless GitHub confirms the user can access this installation."""
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id <= 0
        ):
            raise InstallationSetupError()

        installation_ids = self.list_user_installation_ids(user)

        if installation_id not in installation_ids:
            raise InstallationSetupError()
    def _user_access_token(self, user: User) -> str:
        token = self.db.scalar(
            select(GitHubOAuthToken)
            .where(GitHubOAuthToken.user_id == user.id)
            .with_for_update()
        )
        if token is None:
            self.db.rollback()
            raise InstallationSetupError()

        now = self._now()
        if token.expires_at is None or token.expires_at > now + USER_TOKEN_REFRESH_SKEW:
            try:
                access_token = decrypt_token(
                    token.access_token_encrypted,
                    self.settings.TOKEN_ENCRYPTION_KEY,
                )
            finally:
                # Release the row lock before doing any network I/O.
                self.db.rollback()
            return access_token

        # Snapshot the refresh material while the row is locked, then release
        # the lock. The external refresh call must never run inside the
        # database transaction, otherwise a slow GitHub response holds a row
        # lock and connection open.
        refresh_token_encrypted = token.refresh_token_encrypted
        refresh_token_expires_at = token.refresh_token_expires_at
        self.db.rollback()

        if not refresh_token_encrypted:
            raise InstallationSetupError()
        if (
            refresh_token_expires_at is not None
            and refresh_token_expires_at <= now
        ):
            raise InstallationSetupError()

        try:
            refresh_token = decrypt_token(
                refresh_token_encrypted,
                self.settings.TOKEN_ENCRYPTION_KEY,
            )
        except ValueError:
            raise InstallationSetupError() from None

        return self._refresh_user_access_token(
            user,
            refresh_token_encrypted,
            refresh_token,
        )

    def _refresh_user_access_token(
        self,
        user: User,
        expected_refresh_token_encrypted: str,
        refresh_token: str,
    ) -> str:
        try:
            with self._http_client_factory() as client:
                response = client.post(
                    GITHUB_TOKEN_URL,
                    data={
                        "client_id": self.settings.GITHUB_CLIENT_ID,
                        "client_secret": self.settings.GITHUB_CLIENT_SECRET,
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_token,
                    },
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            self.db.rollback()
            logger.warning(
                "GitHub user token refresh failed: %s", type(exc).__name__
            )
            raise InstallationSetupError() from None

        try:
            (
                access_token,
                expires_at,
                refresh_expires_at,
                new_refresh_token,
                token_type,
                scope,
            ) = self._parse_refresh_payload(payload)
        except InstallationSetupError:
            self.db.rollback()
            raise

        try:
            # Reacquire the row only after the external call. If another
            # request rotated the credentials while this refresh was in
            # flight, never overwrite the newer values with this response.
            token = self.db.scalar(
                select(GitHubOAuthToken)
                .where(GitHubOAuthToken.user_id == user.id)
                .with_for_update()
            )
            if token is None:
                raise InstallationSetupError()
            if token.refresh_token_encrypted != expected_refresh_token_encrypted:
                concurrent_access_token = None
                if (
                    token.expires_at is None
                    or token.expires_at > self._now() + USER_TOKEN_REFRESH_SKEW
                ):
                    concurrent_access_token = decrypt_token(
                        token.access_token_encrypted,
                        self.settings.TOKEN_ENCRYPTION_KEY,
                    )
                self.db.rollback()
                if concurrent_access_token is None:
                    # The concurrent rotation did not leave a usable access
                    # token; fail closed rather than reuse this stale one.
                    raise InstallationSetupError()
                return concurrent_access_token

            persist_now = self._now()
            token.access_token_encrypted = encrypt_token(
                access_token, self.settings.TOKEN_ENCRYPTION_KEY
            )
            token.refresh_token_encrypted = encrypt_token(
                new_refresh_token, self.settings.TOKEN_ENCRYPTION_KEY
            )
            token.refresh_token_expires_at = refresh_expires_at
            token.token_type = token_type
            token.scope = scope
            token.expires_at = expires_at
            token.updated_at = persist_now
            self.db.commit()
        except InstallationSetupError:
            self.db.rollback()
            raise
        except (SQLAlchemyError, ValueError) as exc:
            self.db.rollback()
            logger.error(
                "Unable to persist refreshed GitHub user token: %s",
                type(exc).__name__,
            )
            raise InstallationSetupError() from None
        return access_token

    def _parse_refresh_payload(
        self, payload: object
    ) -> tuple[str, datetime, datetime, str, str, str | None]:
        """Validate a refresh response; every required field must be present."""
        if not isinstance(payload, dict):
            raise InstallationSetupError()

        access_token = self._required_token_string(payload, "access_token")
        new_refresh_token = self._required_token_string(payload, "refresh_token")
        token_type = self._bearer_token_type(payload)
        scope = self._scope(payload)

        expires_at = self._expiry_from_seconds(payload, "expires_in", required=True)
        refresh_expires_at = self._expiry_from_seconds(
            payload, "refresh_token_expires_in", required=True
        )
        if expires_at is None or refresh_expires_at is None:
            raise InstallationSetupError()
        return (
            access_token,
            expires_at,
            refresh_expires_at,
            new_refresh_token,
            token_type,
            scope,
        )

    @staticmethod
    def _required_token_string(payload: dict[str, Any], key: str) -> str:
        value = payload.get(key)
        if (
            not isinstance(value, str)
            or not value.strip()
            or value != value.strip()
        ):
            raise InstallationSetupError()
        return value

    @staticmethod
    def _bearer_token_type(payload: dict[str, Any]) -> str:
        token_type = payload.get("token_type")
        if (
            not isinstance(token_type, str)
            or not token_type
            or token_type.lower() != "bearer"
        ):
            raise InstallationSetupError()
        return token_type

    @staticmethod
    def _scope(payload: dict[str, Any]) -> str | None:
        # ``scope`` may legitimately be empty; only non-string values fail.
        if "scope" not in payload:
            return None
        scope = payload["scope"]
        if not isinstance(scope, str):
            raise InstallationSetupError()
        return scope

    def _expiry_from_seconds(
        self, payload: dict[str, Any], key: str, *, required: bool = False
    ) -> datetime | None:
        if key not in payload:
            if required:
                raise InstallationSetupError()
            return None
        seconds = payload[key]
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
            raise InstallationSetupError()
        try:
            return self._now() + timedelta(seconds=seconds)
        except OverflowError:
            raise InstallationSetupError() from None

    # --- provider lookup ---

    def _fetch_user_installation_ids(self, access_token: str) -> set[int]:
        if not isinstance(access_token, str) or not access_token.strip():
            raise InstallationSetupError()

        base_url = httpx.URL(self._app_service.get_api_base_url())
        # Preserve any API path prefix configured for GitHub Enterprise.
        url: httpx.URL | None = httpx.URL(
            f"{str(base_url).rstrip('/')}{USER_INSTALLATIONS_PATH}"
        ).copy_merge_params({"per_page": USER_INSTALLATIONS_PER_PAGE})
        installation_ids: set[int] = set()
        visited: set[str] = set()
        expected_total: int | None = None
        pages = 0

        try:
            with self._http_client_factory() as client:
                while url is not None:
                    if str(url) in visited:
                        raise InstallationSetupError()
                    visited.add(str(url))
                    pages += 1
                    if pages > MAX_USER_INSTALLATION_PAGES:
                        raise InstallationSetupError()

                    response = client.get(
                        url,
                        headers={
                            "Accept": "application/vnd.github+json",
                            "Authorization": f"Bearer {access_token}",
                            "X-GitHub-Api-Version": self.settings.GITHUB_API_VERSION,
                            "User-Agent": "Codevanta",
                        },
                        timeout=GITHUB_HTTP_TIMEOUT,
                        follow_redirects=False,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    page_ids, page_total = self._parse_installations_page(payload)
                    if expected_total is None:
                        expected_total = page_total
                    elif page_total != expected_total:
                        raise InstallationSetupError()
                    if installation_ids.intersection(page_ids):
                        raise InstallationSetupError()
                    installation_ids.update(page_ids)
                    url = self._next_page_url(response.headers.get("Link"), base_url)
        except InstallationSetupError:
            raise
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            logger.warning(
                "GitHub user installations lookup failed: %s", type(exc).__name__
            )
            raise InstallationSetupError() from None

        if expected_total is None or len(installation_ids) != expected_total:
            raise InstallationSetupError()
        return installation_ids

    @staticmethod
    def _parse_installations_page(payload: object) -> tuple[set[int], int]:
        if not isinstance(payload, dict):
            raise InstallationSetupError()
        total_count = payload.get("total_count")
        if (
            isinstance(total_count, bool)
            or not isinstance(total_count, int)
            or total_count < 0
        ):
            raise InstallationSetupError()
        installations = payload.get("installations")
        if not isinstance(installations, list):
            raise InstallationSetupError()

        page_ids: set[int] = set()
        for item in installations:
            if not isinstance(item, dict):
                raise InstallationSetupError()
            installation_id = item.get("id")
            if (
                isinstance(installation_id, bool)
                or not isinstance(installation_id, int)
                or installation_id <= 0
                or installation_id in page_ids
            ):
                raise InstallationSetupError()
            page_ids.add(installation_id)
        return page_ids, total_count

    def _next_page_url(
        self, link_header: str | None, base_url: httpx.URL
    ) -> httpx.URL | None:
        if link_header is None or not link_header.strip():
            return None
        segments = [segment.strip() for segment in link_header.split(",") if segment.strip()]
        if not segments:
            raise InstallationSetupError()

        next_url: httpx.URL | None = None
        for segment in segments:
            match = _LINK_SEGMENT.fullmatch(segment)
            if match is None:
                raise InstallationSetupError()
            target, rel = match.group(1).strip(), match.group(2).strip()
            if rel != "next":
                continue
            if next_url is not None or not target:
                raise InstallationSetupError()
            try:
                candidate = httpx.URL(target)
                _ = candidate.port
            except (httpx.InvalidURL, ValueError):
                raise InstallationSetupError() from None
            if not self._same_origin(candidate, base_url):
                raise InstallationSetupError()
            next_url = candidate
        return next_url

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
