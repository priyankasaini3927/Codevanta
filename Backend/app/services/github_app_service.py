from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.core.config import Settings
from app.core.exceptions import (
    GitHubAppConfigurationError,
    GitHubAppProviderError,
    GitHubInstallationSuspendedError,
)
from app.core.logging import get_logger

logger = get_logger(__name__)

GITHUB_APP_TOKEN_MAX_AGE_SECONDS = 600
GITHUB_APP_IAT_SKEW_SECONDS = 60
GITHUB_HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


@dataclass(frozen=True)
class InstallationAccessToken:
    """Short-lived token returned by GitHub for a single App installation."""

    access_token: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class GitHubInstallationMetadata:
    """Validated account metadata for one GitHub App installation."""

    installation_id: int
    account_login: str
    account_type: str


class GitHubAppService:
    """Create GitHub App JWTs and exchange them for installation tokens.

    This service is intentionally separate from AuthService: OAuth user tokens
    are not App credentials and are never used for installation API access.
    Installation tokens are returned to the caller only and are not persisted.
    """

    def __init__(
        self,
        settings: Settings,
        http_client_factory: Callable[[], httpx.Client] | None = None,
    ) -> None:
        self.settings = settings
        self._http_client_factory = http_client_factory or self._create_http_client

    @staticmethod
    def _create_http_client() -> httpx.Client:
        return httpx.Client(timeout=GITHUB_HTTP_TIMEOUT, follow_redirects=False)

    def _load_private_key(self) -> rsa.RSAPrivateKey:
        app_id = self.settings.GITHUB_APP_ID
        key_path = self.settings.GITHUB_APP_PRIVATE_KEY_PATH

        if (
            not isinstance(app_id, str)
            or not app_id.isascii()
            or not app_id.isdecimal()
            or not app_id.lstrip("0")
            or not isinstance(key_path, str)
            or not key_path.strip()
        ):
            raise GitHubAppConfigurationError()

        try:
            key_bytes = Path(key_path).expanduser().read_bytes()
            private_key = serialization.load_pem_private_key(
                key_bytes,
                password=None,
            )
        except (OSError, TypeError, ValueError, UnsupportedAlgorithm):
            raise GitHubAppConfigurationError() from None

        if not isinstance(private_key, rsa.RSAPrivateKey):
            raise GitHubAppConfigurationError()

        return private_key

    def create_app_jwt(self) -> str:
        """Create an RS256 App JWT with GitHub's maximum supported lifetime."""

        private_key = self._load_private_key()
        now = int(time.time())
        issued_at = now - GITHUB_APP_IAT_SKEW_SECONDS
        expires_at = issued_at + GITHUB_APP_TOKEN_MAX_AGE_SECONDS

        claims = {
            "iat": issued_at,
            "exp": expires_at,
            "iss": self.settings.GITHUB_APP_ID,
        }
        header = {"alg": "RS256", "typ": "JWT"}

        signing_input = ".".join(
            (
                self._base64url(
                    json.dumps(header, separators=(",", ":")).encode("utf-8")
                ),
                self._base64url(
                    json.dumps(claims, separators=(",", ":")).encode("utf-8")
                ),
            )
        )

        try:
            signature = private_key.sign(
                signing_input.encode("ascii"),
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
        except (TypeError, ValueError, UnsupportedAlgorithm):
            raise GitHubAppConfigurationError() from None

        return f"{signing_input}.{self._base64url(signature)}"

    @staticmethod
    def _base64url(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    def get_api_base_url(self) -> str:
        """Return the validated GitHub API base URL (no credentials/query)."""

        return self._api_base_url()

    def _api_base_url(self) -> str:
        base_url = self.settings.GITHUB_API_BASE_URL

        if not isinstance(base_url, str) or not base_url:
            raise GitHubAppConfigurationError()

        try:
            parsed = urlsplit(base_url)
            _ = parsed.port
            hostname = parsed.hostname
        except ValueError:
            raise GitHubAppConfigurationError() from None

        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
            or not hostname
            or any(character.isspace() for character in parsed.netloc)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or "?" in base_url
            or "#" in base_url
            or (
                self.settings.APP_ENV == "production"
                and parsed.scheme.lower() != "https"
            )
            or not isinstance(self.settings.GITHUB_API_VERSION, str)
            or not self.settings.GITHUB_API_VERSION.strip()
            or any(char in self.settings.GITHUB_API_VERSION for char in "\r\n")
        ):
            raise GitHubAppConfigurationError()

        return base_url.rstrip("/")

    def create_installation_token(
        self,
        installation_id: int,
    ) -> InstallationAccessToken:
        """Exchange an App JWT for an ephemeral installation-scoped token."""

        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id <= 0
        ):
            raise ValueError("Installation ID must be a positive integer.")

        base_url = self._api_base_url()
        app_jwt = self.create_app_jwt()
        url = f"{base_url}/app/installations/{installation_id}/access_tokens"

        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {app_jwt}",
            "X-GitHub-Api-Version": self.settings.GITHUB_API_VERSION,
            "User-Agent": "Codevanta",
        }

        try:
            with self._http_client_factory() as client:
                response = client.post(
                    url,
                    headers=headers,
                    timeout=GITHUB_HTTP_TIMEOUT,
                    follow_redirects=False,
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "GitHub App installation token request failed: %s",
                type(exc).__name__,
            )
            raise GitHubAppProviderError() from None

        return self._parse_installation_token(payload)

    def get_installation(
        self,
        installation_id: int,
    ) -> GitHubInstallationMetadata:
        """Fetch and validate installation metadata using an App JWT.

        Uses App authentication (not an installation token and never an OAuth
        user token). Raises GitHubAppProviderError on any provider, transport,
        or malformed payload problem without exposing credentials. A suspended
        installation raises GitHubInstallationSuspendedError (a setup error)
        so the API returns the same generic 400 as local suspension.
        """

        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id <= 0
        ):
            raise ValueError("Installation ID must be a positive integer.")

        base_url = self._api_base_url()
        app_jwt = self.create_app_jwt()
        url = f"{base_url}/app/installations/{installation_id}"

        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {app_jwt}",
            "X-GitHub-Api-Version": self.settings.GITHUB_API_VERSION,
            "User-Agent": "Codevanta",
        }

        try:
            with self._http_client_factory() as client:
                response = client.get(
                    url,
                    headers=headers,
                    timeout=GITHUB_HTTP_TIMEOUT,
                    follow_redirects=False,
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "GitHub App installation lookup failed: %s",
                type(exc).__name__,
            )
            raise GitHubAppProviderError() from None

        return self._parse_installation_metadata(payload, installation_id)

    @staticmethod
    def _parse_installation_metadata(
        payload: object,
        installation_id: int,
    ) -> GitHubInstallationMetadata:
        if not isinstance(payload, dict):
            raise GitHubAppProviderError()

        remote_id = payload.get("id")
        account = payload.get("account")

        if (
            isinstance(remote_id, bool)
            or not isinstance(remote_id, int)
            or remote_id != installation_id
            or not isinstance(account, dict)
        ):
            raise GitHubAppProviderError()

        if payload.get("suspended_at") is not None:
            # A suspended installation is a setup failure, not a provider
            # outage: surface the same generic 400 used for local suspension.
            raise GitHubInstallationSuspendedError()

        login = account.get("login")
        account_type = account.get("type")

        if (
            not isinstance(login, str)
            or not login.strip()
            or login != login.strip()
            or not isinstance(account_type, str)
            or not account_type.strip()
            or account_type != account_type.strip()
        ):
            raise GitHubAppProviderError()

        return GitHubInstallationMetadata(
            installation_id=installation_id,
            account_login=login,
            account_type=account_type,
        )

    @staticmethod
    def _parse_installation_token(
        payload: object,
    ) -> InstallationAccessToken:
        if not isinstance(payload, dict):
            raise GitHubAppProviderError()

        access_token = payload.get("token")
        raw_expiry = payload.get("expires_at")

        if (
            not isinstance(access_token, str)
            or not access_token.strip()
            or access_token != access_token.strip()
            or not isinstance(raw_expiry, str)
        ):
            raise GitHubAppProviderError()

        try:
            parsed_expiry = datetime.fromisoformat(raw_expiry)
        except ValueError:
            raise GitHubAppProviderError() from None

        if parsed_expiry.tzinfo is None or parsed_expiry.utcoffset() is None:
            raise GitHubAppProviderError()

        expires_at = parsed_expiry.astimezone(UTC)

        if expires_at <= datetime.now(UTC):
            raise GitHubAppProviderError()

        return InstallationAccessToken(
            access_token=access_token,
            expires_at=expires_at,
        )


class InstallationTokenCache:
    """Thread-safe in-memory cache of installation access tokens.

    Tokens are held only in this process's memory, never persisted. A token
    is reused only while it remains valid beyond the refresh safety window;
    otherwise it is exchanged again. Concurrent requests for the same
    installation share a single exchange (single-flight). Failed exchanges
    are never cached and never fall back to a stale token.
    """

    def __init__(
        self,
        token_service: GitHubAppService,
        refresh_skew_seconds: int = 300,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if (
            isinstance(refresh_skew_seconds, bool)
            or not isinstance(refresh_skew_seconds, int)
            or refresh_skew_seconds < 0
        ):
            raise ValueError("refresh_skew_seconds must be a non-negative integer.")

        self._token_service = token_service
        self._refresh_skew = timedelta(seconds=refresh_skew_seconds)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._tokens: dict[int, InstallationAccessToken] = {}
        self._locks: dict[int, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def get_token(self, installation_id: int) -> InstallationAccessToken:
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id <= 0
        ):
            raise ValueError("Installation ID must be a positive integer.")

        cached = self._valid_cached_token(installation_id)
        if cached is not None:
            return cached

        with self._lock_for(installation_id):
            cached = self._valid_cached_token(installation_id)
            if cached is not None:
                return cached

            # Drop any stale entry before exchanging; a failed exchange
            # therefore cannot resurrect it.
            self._tokens.pop(installation_id, None)

            fresh = self._token_service.create_installation_token(installation_id)

            if fresh.expires_at <= self._now_fn():
                raise GitHubAppProviderError()

            self._tokens[installation_id] = fresh
            return fresh

    def __call__(self, installation_id: int) -> InstallationAccessToken:
        return self.get_token(installation_id)

    def _valid_cached_token(
        self,
        installation_id: int,
    ) -> InstallationAccessToken | None:
        cached = self._tokens.get(installation_id)

        if (
            cached is not None
            and cached.expires_at - self._refresh_skew > self._now_fn()
        ):
            return cached

        return None

    def _lock_for(self, installation_id: int) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(installation_id)

            if lock is None:
                lock = threading.Lock()
                self._locks[installation_id] = lock

            return lock
