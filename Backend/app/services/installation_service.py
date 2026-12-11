from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    GitHubAppConfigurationError,
    GitHubAppProviderError,
    InstallationSetupError,
    NotFoundError,
)
from app.core.logging import get_logger
from app.core.security import generate_oauth_state, hash_token
from app.models.github_installation import GitHubInstallation
from app.models.oauth_state import OAuthState
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.github_app_service import GitHubAppService

logger = get_logger(__name__)

_SLUG_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,98}[A-Za-z0-9])?")
_SUPPORTED_SETUP_ACTIONS = {"install", "update"}
OWNER_ROLE = "owner"


class InstallationService:
    """GitHub App installation setup and owner-scoped installation access.

    Setup state reuses the existing OAuthState table (user-bound, hashed,
    expiring, single-use via consumed_at). Installation setup states carry
    no PKCE verifier, so AuthService can never consume them as OAuth login
    states. Only the initiating user receives access, with role "owner".
    """

    def __init__(
        self,
        db: Session,
        settings: Settings,
        app_service: GitHubAppService | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.app_service = app_service or GitHubAppService(settings)

    @staticmethod
    def _now() -> datetime:
        """Return a UTC datetime compatible with the existing naive DB columns."""
        return datetime.now(UTC).replace(tzinfo=None)

    # --- initiation ---

    def begin_setup(self, user: User) -> str:
        """Create a user-bound setup state and return the GitHub install URL."""
        slug = self.settings.GITHUB_APP_SLUG
        if not isinstance(slug, str) or not _SLUG_PATTERN.fullmatch(slug):
            raise GitHubAppConfigurationError()
        raw_state, state_hash = generate_oauth_state()
        now = self._now()
        try:
            self.db.add(
                OAuthState(
                    id=str(uuid4()),
                    state_hash=state_hash,
                    user_id=user.id,
                    expires_at=now + timedelta(minutes=self.settings.GITHUB_INSTALLATION_SETUP_STATE_EXPIRE_MINUTES),
                )
            )
            self.db.commit()
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Unable to persist installation setup state: %s", type(exc).__name__)
            raise InstallationSetupError() from None
        query = urlencode({"state": raw_state})
        return f"https://github.com/apps/{slug}/installations/new?{query}"

    # --- callback ---

    def complete_setup(
        self,
        user: User,
        *,
        raw_state: str,
        installation_id: str,
        setup_action: str,
    ) -> GitHubInstallation:
        """Validate state + provider metadata, then persist ownership.

        The state is consumed (single-use) before contacting GitHub. If the
        provider lookup or persistence fails, nothing is associated and the
        user must initiate setup again. Repeating setup for an installation
        the same user already owns is idempotent; an installation owned by
        a different user is never transferred.
        """
        parsed_installation_id = self._parse_installation_id(installation_id)
        if setup_action not in _SUPPORTED_SETUP_ACTIONS:
            raise InstallationSetupError()
        self._consume_setup_state(user, raw_state)

        metadata = self.app_service.get_installation(parsed_installation_id)
        if metadata.installation_id != parsed_installation_id:
            raise GitHubAppProviderError()

        try:
            installation = self._persist_installation(user, metadata)
        except InstallationSetupError:
            raise
        except (IntegrityError, SQLAlchemyError) as exc:
            self.db.rollback()
            logger.error("Unable to persist GitHub installation: %s", type(exc).__name__)
            # A concurrent setup may have won the race; only an idempotent
            # same-owner result may succeed.
            existing = self._owned_installation(user, parsed_installation_id)
            if existing is None:
                raise InstallationSetupError() from None
            return existing
        return installation

    def _persist_installation(self, user: User, metadata) -> GitHubInstallation:
        installation = self.db.scalar(
            select(GitHubInstallation).where(GitHubInstallation.installation_id == metadata.installation_id)
        )
        if installation is not None:
            access = self.db.scalar(
                select(UserInstallationAccess).where(
                    UserInstallationAccess.user_id == user.id,
                    UserInstallationAccess.installation_id == installation.id,
                )
            )
            if access is None:
                # Never silently transfer or share another user's installation.
                raise InstallationSetupError()
            installation.account_login = metadata.account_login
            installation.account_type = metadata.account_type
            self.db.commit()
            return installation

        installation = GitHubInstallation(
            id=str(uuid4()),
            installation_id=metadata.installation_id,
            account_login=metadata.account_login,
            account_type=metadata.account_type,
        )
        self.db.add(installation)
        self.db.flush()
        self.db.add(
            UserInstallationAccess(
                id=str(uuid4()),
                user_id=user.id,
                installation_id=installation.id,
                access_role=OWNER_ROLE,
            )
        )
        self.db.commit()
        return installation

    def _consume_setup_state(self, user: User, raw_state: str) -> None:
        if not isinstance(raw_state, str) or not raw_state:
            raise InstallationSetupError()
        now = self._now()
        try:
            state = self.db.scalar(
                select(OAuthState)
                .where(
                    OAuthState.state_hash == hash_token(raw_state),
                    OAuthState.consumed_at.is_(None),
                    OAuthState.expires_at > now,
                )
                .with_for_update()
            )
            if state is None or state.user_id != user.id or state.pkce_verifier_encrypted is not None:
                self.db.rollback()
                raise InstallationSetupError()
            state.consumed_at = now
            self.db.commit()
        except InstallationSetupError:
            raise
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Unable to consume installation setup state: %s", type(exc).__name__)
            raise InstallationSetupError() from None

    @staticmethod
    def _parse_installation_id(raw: object) -> int:
        if not isinstance(raw, str) or not raw.isascii() or not raw.isdecimal():
            raise InstallationSetupError()
        value = int(raw)
        if value <= 0:
            raise InstallationSetupError()
        return value

    # --- owner-scoped reads (authorization enforced in the query) ---

    def list_installations(self, user: User) -> list[tuple[GitHubInstallation, str]]:
        rows = self.db.execute(
            select(GitHubInstallation, UserInstallationAccess.access_role)
            .join(UserInstallationAccess, UserInstallationAccess.installation_id == GitHubInstallation.id)
            .where(UserInstallationAccess.user_id == user.id)
            .order_by(GitHubInstallation.installation_id)
        ).all()
        return [(installation, role) for installation, role in rows]

    def get_installation_for_user(self, user: User, installation_id: int) -> GitHubInstallation:
        installation = self._owned_installation(user, installation_id)
        if installation is None:
            # Same error for unknown and not-owned IDs: no existence leak.
            raise NotFoundError()
        return installation

    def get_installation_with_role(self, user: User, installation_id: int) -> tuple[GitHubInstallation, str]:
        row = self.db.execute(
            select(GitHubInstallation, UserInstallationAccess.access_role)
            .join(UserInstallationAccess, UserInstallationAccess.installation_id == GitHubInstallation.id)
            .where(
                UserInstallationAccess.user_id == user.id,
                GitHubInstallation.installation_id == installation_id,
            )
        ).first()
        if row is None:
            raise NotFoundError()
        installation, role = row
        return installation, role

    def _owned_installation(self, user: User, installation_id: int) -> GitHubInstallation | None:
        return self.db.scalar(
            select(GitHubInstallation)
            .join(UserInstallationAccess, UserInstallationAccess.installation_id == GitHubInstallation.id)
            .where(
                UserInstallationAccess.user_id == user.id,
                GitHubInstallation.installation_id == installation_id,
            )
        )
