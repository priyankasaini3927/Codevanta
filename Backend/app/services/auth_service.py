from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    DatabaseError,
    OAuthConfigurationError,
    OAuthProviderError,
    OAuthStateError,
    UnauthorizedError,
)
from app.core.logging import get_logger
from app.core.security import (
    decrypt_token,
    encrypt_token,
    generate_oauth_state,
    generate_pkce_pair,
    generate_session_token,
    hash_token,
    validate_encryption_key,
)
from app.models.github_oauth_token import GitHubOAuthToken
from app.models.oauth_state import OAuthState
from app.models.user import User
from app.models.user_session import UserSession

logger = get_logger(__name__)

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"
HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


class AuthService:
    """GitHub OAuth and database-backed browser-session workflow."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        http_client_factory: Callable[[], httpx.Client] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._http_client_factory = http_client_factory or self._create_http_client

    @staticmethod
    def _now() -> datetime:
        """Return a UTC datetime compatible with the existing naive DB columns."""
        return datetime.now(UTC).replace(tzinfo=None)

    @staticmethod
    def _create_http_client() -> httpx.Client:
        return httpx.Client(
            timeout=HTTP_TIMEOUT,
            follow_redirects=False,
            trust_env=False,
        )

    def _validate_oauth_configuration(self) -> None:
        if not all(
            (
                self.settings.GITHUB_CLIENT_ID,
                self.settings.GITHUB_CLIENT_SECRET,
                self.settings.GITHUB_OAUTH_CALLBACK_URL,
                self.settings.TOKEN_ENCRYPTION_KEY,
            )
        ):
            raise OAuthConfigurationError()

        try:
            validate_encryption_key(self.settings.TOKEN_ENCRYPTION_KEY)
        except ValueError as exc:
            raise OAuthConfigurationError() from exc

        callback = urlsplit(self.settings.GITHUB_OAUTH_CALLBACK_URL)
        if callback.scheme not in {"http", "https"} or not callback.netloc:
            raise OAuthConfigurationError()
        if self.settings.APP_ENV == "production" and callback.scheme != "https":
            raise OAuthConfigurationError()

    def trusted_frontend_url(self) -> str:
        """Return the configured frontend URL after rejecting unsafe redirect targets."""
        parsed = urlsplit(self.settings.FRONTEND_URL)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise OAuthConfigurationError()
        if parsed.fragment or parsed.username or parsed.password:
            raise OAuthConfigurationError()
        if self.settings.APP_ENV == "production" and parsed.scheme != "https":
            raise OAuthConfigurationError()
        return self.settings.FRONTEND_URL

    def begin_github_login(self) -> str:
        """Persist a one-time OAuth state and return GitHub's authorization URL."""
        self._validate_oauth_configuration()
        raw_state, state_hash = generate_oauth_state()
        verifier, challenge = generate_pkce_pair()
        oauth_state = OAuthState(
            id=str(uuid4()),
            state_hash=state_hash,
            pkce_verifier_encrypted=encrypt_token(
                verifier,
                self.settings.TOKEN_ENCRYPTION_KEY,
            ),
            expires_at=self._now()
            + timedelta(minutes=self.settings.OAUTH_STATE_EXPIRE_MINUTES),
        )
        try:
            self.db.add(oauth_state)
            self.db.commit()
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Unable to persist GitHub OAuth state: %s", type(exc).__name__)
            raise DatabaseError() from exc

        params = urlencode(
            {
                "client_id": self.settings.GITHUB_CLIENT_ID,
                "redirect_uri": self.settings.GITHUB_OAUTH_CALLBACK_URL,
                "scope": self.settings.GITHUB_OAUTH_SCOPE,
                "state": raw_state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{GITHUB_AUTHORIZE_URL}?{params}"

    def _consume_state(self, raw_state: str) -> str:
        """Lock and consume an unexpired state exactly once before contacting GitHub."""
        if not raw_state:
            raise OAuthStateError()
        state_hash = hash_token(raw_state)
        now = self._now()
        try:
            oauth_state = self.db.scalar(
                select(OAuthState)
                .where(
                    OAuthState.state_hash == state_hash,
                    OAuthState.consumed_at.is_(None),
                    OAuthState.expires_at > now,
                )
                .with_for_update()
            )
            if oauth_state is None or not oauth_state.pkce_verifier_encrypted:
                self.db.rollback()
                raise OAuthStateError()

            oauth_state.consumed_at = now
            verifier = decrypt_token(
                oauth_state.pkce_verifier_encrypted,
                self.settings.TOKEN_ENCRYPTION_KEY,
            )
            self.db.commit()
            return verifier
        except OAuthStateError:
            raise
        except (SQLAlchemyError, ValueError) as exc:
            self.db.rollback()
            logger.error("Unable to consume GitHub OAuth state: %s", type(exc).__name__)
            raise OAuthStateError() from exc

    def _exchange_code(self, code: str, verifier: str) -> dict[str, Any]:
        if not code:
            raise OAuthProviderError()
        try:
            with self._http_client_factory() as client:
                response = client.post(
                    GITHUB_TOKEN_URL,
                    data={
                        "client_id": self.settings.GITHUB_CLIENT_ID,
                        "client_secret": self.settings.GITHUB_CLIENT_SECRET,
                        "code": code,
                        "redirect_uri": self.settings.GITHUB_OAUTH_CALLBACK_URL,
                        "code_verifier": verifier,
                    },
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("GitHub OAuth token exchange failed: %s", type(exc).__name__)
            raise OAuthProviderError() from exc

        self._validate_token_payload(payload)
        return payload

    def _fetch_github_user(self, access_token: str) -> dict[str, Any]:
        try:
            with self._http_client_factory() as client:
                response = client.get(
                    GITHUB_USER_URL,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {access_token}",
                        "X-GitHub-Api-Version": "2022-11-28",
                        "User-Agent": "Codevanta",
                    },
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("GitHub user lookup failed: %s", type(exc).__name__)
            raise OAuthProviderError() from exc

        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("id"), int)
            or isinstance(payload.get("id"), bool)
            or payload["id"] <= 0
            or not isinstance(payload.get("login"), str)
            or not payload["login"].strip()
        ):
            raise OAuthProviderError()
        return payload

    def _validate_token_payload(self, payload: object) -> None:
        if not isinstance(payload, dict):
            raise OAuthProviderError()

        access_token = payload.get("access_token")
        if (
            not isinstance(access_token, str)
            or not access_token.strip()
            or access_token != access_token.strip()
        ):
            raise OAuthProviderError()

        # GitHub always identifies user access tokens as ``bearer``. Accept
        # case variants but reject missing, empty, or non-bearer token types.
        token_type = payload.get("token_type")
        if (
            not isinstance(token_type, str)
            or not token_type
            or token_type.lower() != "bearer"
        ):
            raise OAuthProviderError()

        # ``scope`` may legitimately be an empty string when the app's user
        # authorization grants no scopes. Only non-string values are invalid.
        if "scope" in payload and not isinstance(payload["scope"], str):
            raise OAuthProviderError()

        expires_at = self._expiry_from_seconds(payload, "expires_in")
        refresh_token_present = "refresh_token" in payload
        if refresh_token_present:
            refresh_token = payload["refresh_token"]
            if (
                not isinstance(refresh_token, str)
                or not refresh_token.strip()
                or refresh_token != refresh_token.strip()
            ):
                raise OAuthProviderError()
            # A rotatable refresh token is only usable when both expiries are
            # present, matching GitHubUserService._parse_refresh_payload().
            if expires_at is None or "refresh_token_expires_in" not in payload:
                raise OAuthProviderError()
        elif "refresh_token_expires_in" in payload:
            raise OAuthProviderError()
        self._expiry_from_seconds(payload, "refresh_token_expires_in")

    @staticmethod
    def _optional_string(payload: dict[str, Any], key: str) -> str | None:
        value = payload.get(key)
        return value if isinstance(value, str) else None

    def _expiry_from_seconds(
        self, payload: dict[str, Any], key: str
    ) -> datetime | None:
        if key not in payload:
            return None
        seconds = payload[key]
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
            raise OAuthProviderError()
        try:
            return self._now() + timedelta(seconds=seconds)
        except OverflowError as exc:
            raise OAuthProviderError() from exc

    def _sync_user_and_token(
        self,
        github_user: dict[str, Any],
        token_payload: dict[str, Any],
    ) -> User:
        github_user_id = github_user["id"]
        username = github_user["login"]
        access_token = token_payload["access_token"]
        now = self._now()

        try:
            user = self.db.scalar(
                select(User)
                .where(User.github_user_id == github_user_id)
                .with_for_update()
            )
            if user is None:
                user = User(
                    id=str(uuid4()),
                    github_user_id=github_user_id,
                    username=username,
                    display_name=self._optional_string(github_user, "name"),
                    avatar_url=self._optional_string(github_user, "avatar_url"),
                )
                self.db.add(user)
                self.db.flush()
            else:
                user.username = username
                user.display_name = self._optional_string(github_user, "name")
                user.avatar_url = self._optional_string(github_user, "avatar_url")

            token = self.db.scalar(
                select(GitHubOAuthToken)
                .where(GitHubOAuthToken.user_id == user.id)
                .with_for_update()
            )
            refresh_token_encrypted = token.refresh_token_encrypted if token else None
            refresh_token_expires_at = token.refresh_token_expires_at if token else None
            if "refresh_token" in token_payload:
                replacement_refresh_token = self._encrypt_optional_token(
                    token_payload["refresh_token"]
                )
                if replacement_refresh_token is not None:
                    refresh_token_encrypted = replacement_refresh_token
                    refresh_token_expires_at = self._expiry_from_seconds(
                        token_payload, "refresh_token_expires_in"
                    )

            values = {
                "access_token_encrypted": encrypt_token(
                    access_token, self.settings.TOKEN_ENCRYPTION_KEY
                ),
                "refresh_token_encrypted": refresh_token_encrypted,
                "token_type": self._optional_string(token_payload, "token_type")
                or "bearer",
                "scope": self._optional_string(token_payload, "scope"),
                "expires_at": self._expiry_from_seconds(token_payload, "expires_in"),
                "refresh_token_expires_at": refresh_token_expires_at,
            }
            if token is None:
                self.db.add(
                    GitHubOAuthToken(id=str(uuid4()), user_id=user.id, **values)
                )
            else:
                for field, value in values.items():
                    setattr(token, field, value)
                token.updated_at = now

            self.db.flush()
            return user
        except (IntegrityError, SQLAlchemyError, ValueError) as exc:
            self.db.rollback()
            logger.error(
                "Unable to persist GitHub OAuth identity: %s", type(exc).__name__
            )
            raise DatabaseError() from exc

    def _encrypt_optional_token(self, token: object) -> str | None:
        if not isinstance(token, str) or not token:
            return None
        return encrypt_token(token, self.settings.TOKEN_ENCRYPTION_KEY)

    def _create_session(self, user: User) -> str:
        raw_token, token_hash = generate_session_token()
        session = UserSession(
            id=str(uuid4()),
            user_id=user.id,
            token_hash=token_hash,
            expires_at=self._now()
            + timedelta(minutes=self.settings.SESSION_EXPIRE_MINUTES),
        )
        try:
            self.db.add(session)
            self.db.commit()
        except (IntegrityError, SQLAlchemyError) as exc:
            self.db.rollback()
            logger.error("Unable to create browser session: %s", type(exc).__name__)
            raise DatabaseError() from exc
        return raw_token

    def complete_github_login(self, code: str, state: str) -> tuple[User, str]:
        """Consume the callback state, synchronize identity, and create a session."""
        self._validate_oauth_configuration()
        verifier = self._consume_state(state)
        token_payload = self._exchange_code(code, verifier)
        github_user = self._fetch_github_user(token_payload["access_token"])
        user = self._sync_user_and_token(github_user, token_payload)
        return user, self._create_session(user)

    def validate_session(self, raw_token: str | None) -> User:
        if not raw_token:
            raise UnauthorizedError()
        token_hash = hash_token(raw_token)
        now = self._now()
        try:
            result = self.db.execute(
                select(UserSession, User)
                .join(User, User.id == UserSession.user_id)
                .where(
                    UserSession.token_hash == token_hash,
                    UserSession.expires_at > now,
                    UserSession.revoked_at.is_(None),
                )
            ).first()
            if result is None:
                raise UnauthorizedError()
            session, user = result
            update_interval = timedelta(
                minutes=self.settings.SESSION_ACTIVITY_UPDATE_MINUTES
            )
            should_update_activity = (
                session.last_used_at is None
                or session.last_used_at + update_interval <= now
            )
            if should_update_activity:
                session.last_used_at = now
                self.db.commit()
            return user
        except UnauthorizedError:
            self.db.rollback()
            raise
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Unable to validate browser session: %s", type(exc).__name__)
            raise DatabaseError() from exc

    def logout(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        try:
            session = self.db.scalar(
                select(UserSession)
                .where(
                    UserSession.token_hash == hash_token(raw_token),
                    UserSession.revoked_at.is_(None),
                )
                .with_for_update()
            )
            if session is not None:
                session.revoked_at = self._now()
                self.db.commit()
            else:
                self.db.rollback()
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Unable to revoke browser session: %s", type(exc).__name__)
            raise DatabaseError() from exc
