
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
from app.core.job_lifecycle import (
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
)
from app.core.logging import get_logger
from app.core.security import generate_oauth_state, hash_token
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.oauth_state import OAuthState
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.github_app_service import (
    GitHubAppService,
    GitHubInstallationMetadata,
)
from app.services.github_user_service import GitHubUserService

logger = get_logger(__name__)

_SLUG_PATTERN = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,98}[A-Za-z0-9])?"
)
_SUPPORTED_SETUP_ACTIONS = {"install", "update"}
OWNER_ROLE = "owner"
INSTALLATION_CLAIM_JOB_TYPE = MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM
INSTALLATION_CLAIM_KEY_PREFIX = "github-installation-claim:"


def installation_claim_key(installation_id: int) -> str:
    """Return the process/worker-independent ownership claim key."""
    return f"{INSTALLATION_CLAIM_KEY_PREFIX}{installation_id}"


class InstallationService:
    """GitHub App installation setup and owner-scoped installation access."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        app_service: GitHubAppService | None = None,
        user_service: GitHubUserService | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.app_service = app_service or GitHubAppService(settings)
        self.user_service = user_service or GitHubUserService(db, settings)

    @staticmethod
    def _now() -> datetime:
        """Return a UTC datetime compatible with the existing naive DB columns."""
        return datetime.now(UTC).replace(tzinfo=None)

    def discover_installations(
        self,
        user: User,
    ) -> list[GitHubInstallationMetadata]:
        """Discover installations accessible to the authenticated GitHub user."""
        installation_ids = self.user_service.list_user_installation_ids(user)

        discovered: list[GitHubInstallationMetadata] = []

        for installation_id in sorted(installation_ids):
            metadata = self.app_service.get_installation(installation_id)

            if metadata.installation_id != installation_id:
                raise GitHubAppProviderError()

            discovered.append(metadata)

        return discovered

    def link_existing_installation(
        self,
        user: User,
        installation_id: int,
    ) -> GitHubInstallation:
        """Verify and link an existing GitHub installation to the current user."""
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id <= 0
        ):
            raise InstallationSetupError()

        lifecycle = self._snapshot_lifecycle(installation_id)

        # GitHub user access must be verified before local ownership changes.
        self.user_service.verify_installation_access(user, installation_id)

        metadata = self.app_service.get_installation(installation_id)

        if metadata.installation_id != installation_id:
            raise GitHubAppProviderError()

        try:
            return self._persist_installation(user, metadata, lifecycle)

        except InstallationSetupError:
            self.db.rollback()
            raise

        except (IntegrityError, SQLAlchemyError) as exc:
            self.db.rollback()

            logger.error(
                "Unable to link existing GitHub installation: %s",
                type(exc).__name__,
            )

            # A concurrent request may have completed the same-owner claim.
            # Never accept an installation owned by another user.
            existing = self._owned_installation(user, installation_id)

            if existing is None:
                raise InstallationSetupError() from None

            return existing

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
                    expires_at=now + timedelta(
                        minutes=self.settings.GITHUB_INSTALLATION_SETUP_STATE_EXPIRE_MINUTES
                    ),
                )
            )
            self.db.commit()

        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error(
                "Unable to persist installation setup state: %s",
                type(exc).__name__,
            )
            raise InstallationSetupError() from None

        query = urlencode({"state": raw_state})
        url = f"https://github.com/apps/{slug}/installations/new?{query}"

        logger.info("GitHub installation redirect generated for app slug: %s", slug)
        logger.info("Installation state generated: %s", bool(raw_state))
        logger.info("GitHub installation target: %s", url.split("?")[0])
        logger.info("Installation state query included: %s", bool(query))
        logger.info("GitHub App installation redirect URL generated successfully.")

        return url

    # --- callback ---

    def complete_setup(
        self,
        user: User,
        *,
        raw_state: str,
        installation_id: str,
        setup_action: str,
    ) -> GitHubInstallation:
        """Validate state, provider metadata, and user access, then persist ownership."""
        parsed_installation_id = self._parse_installation_id(installation_id)

        if setup_action not in _SUPPORTED_SETUP_ACTIONS:
            raise InstallationSetupError()

        self._consume_setup_state(user, raw_state)

        # Capture lifecycle before contacting GitHub.
        lifecycle = self._snapshot_lifecycle(parsed_installation_id)

        self.user_service.verify_installation_access(
            user,
            parsed_installation_id,
        )

        metadata = self.app_service.get_installation(parsed_installation_id)

        if metadata.installation_id != parsed_installation_id:
            raise GitHubAppProviderError()

        try:
            installation = self._persist_installation(
                user,
                metadata,
                lifecycle,
            )

        except InstallationSetupError:
            self.db.rollback()
            raise

        except (IntegrityError, SQLAlchemyError) as exc:
            self.db.rollback()

            logger.error(
                "Unable to persist GitHub installation: %s",
                type(exc).__name__,
            )

            existing = self._owned_installation(
                user,
                parsed_installation_id,
            )

            if existing is None:
                raise InstallationSetupError() from None

            return existing

        return installation

    def _persist_installation(
        self,
        user: User,
        metadata: GitHubInstallationMetadata,
        lifecycle: tuple[bool, int] | None = None,
    ) -> GitHubInstallation:
        """Create or claim an installation exactly once."""
        installation = self.db.scalar(
            select(GitHubInstallation)
            .where(
                GitHubInstallation.installation_id == metadata.installation_id
            )
            .with_for_update()
        )

        if lifecycle is not None:
            self._require_unchanged_lifecycle(installation, lifecycle)

            if installation is not None and installation.suspended_at is not None:
                self.db.rollback()
                logger.warning(
                    "Refusing setup for suspended GitHub installation"
                )
                raise InstallationSetupError()

        if installation is None:
            installation = GitHubInstallation(
                id=str(uuid4()),
                installation_id=metadata.installation_id,
                account_login=metadata.account_login,
                account_type=metadata.account_type,
                lifecycle_version=0,
            )
            self.db.add(installation)
            self.db.flush()

        access_rows = self.db.scalars(
            select(UserInstallationAccess)
            .where(
                UserInstallationAccess.installation_id == installation.id
            )
            .with_for_update()
        ).all()

        if len(access_rows) > 1:
            self.db.rollback()
            logger.error(
                "Inconsistent GitHub installation ownership: %d access rows",
                len(access_rows),
            )
            raise InstallationSetupError()

        if access_rows:
            if installation.deleted_at is not None:
                self.db.rollback()
                logger.error(
                    "Refusing to reactivate deleted installation with existing access"
                )
                raise InstallationSetupError()

            access = access_rows[0]

            if access.user_id != user.id:
                self.db.rollback()
                raise InstallationSetupError()

            installation.account_login = metadata.account_login
            installation.account_type = metadata.account_type
            self.db.commit()

            return installation

        # Ownerless installation: use a database-level ownership claim.
        self.db.add(
            Job(
                id=str(uuid4()),
                job_kind=JOB_KIND_MARKER,
                job_type=INSTALLATION_CLAIM_JOB_TYPE,
                payload={"installation_id": metadata.installation_id},
                status=JOB_STATUS_COMPLETED,
                available_at=self._now(),
                completed_at=self._now(),
                idempotency_key=installation_claim_key(
                    metadata.installation_id
                ),
            )
        )

        self.db.flush()

        self.db.add(
            UserInstallationAccess(
                id=str(uuid4()),
                user_id=user.id,
                installation_id=installation.id,
                access_role=OWNER_ROLE,
            )
        )

        installation.account_login = metadata.account_login
        installation.account_type = metadata.account_type

        if installation.deleted_at is not None:
            installation.deleted_at = None
            installation.reinstalled_at = self._now()
            installation.lifecycle_version = (
                installation.lifecycle_version or 0
            ) + 1

        self.db.commit()

        return installation

    def _snapshot_lifecycle(
        self,
        installation_id: int,
    ) -> tuple[bool, int]:
        """Read lifecycle version before provider verification."""
        try:
            row = self.db.execute(
                select(GitHubInstallation.lifecycle_version).where(
                    GitHubInstallation.installation_id == installation_id
                )
            ).first()

        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error(
                "Unable to read GitHub installation lifecycle: %s",
                type(exc).__name__,
            )
            raise InstallationSetupError() from None

        self.db.rollback()

        if row is None:
            return (False, 0)

        return (True, int(row[0] or 0))

    def _require_unchanged_lifecycle(
        self,
        installation: GitHubInstallation | None,
        snapshot: tuple[bool, int],
    ) -> None:
        """Fail closed unless the locked row still matches the snapshot."""
        existed, version = snapshot

        if installation is None:
            if existed:
                self.db.rollback()
                logger.error(
                    "GitHub installation disappeared during setup verification"
                )
                raise InstallationSetupError()

            return

        current_version = installation.lifecycle_version or 0

        if existed:
            if current_version != version:
                self.db.rollback()
                logger.warning(
                    "GitHub installation lifecycle changed during setup verification"
                )
                raise InstallationSetupError()

            return

        if current_version != 0 or installation.deleted_at is not None:
            self.db.rollback()
            logger.warning(
                "GitHub installation was deleted during setup verification"
            )
            raise InstallationSetupError()

    def _consume_setup_state(
        self,
        user: User,
        raw_state: str,
    ) -> None:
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

            if (
                state is None
                or state.user_id != user.id
                or state.pkce_verifier_encrypted is not None
            ):
                self.db.rollback()
                raise InstallationSetupError()

            state.consumed_at = now
            self.db.commit()

        except InstallationSetupError:
            raise

        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error(
                "Unable to consume installation setup state: %s",
                type(exc).__name__,
            )
            raise InstallationSetupError() from None

    @staticmethod
    def _parse_installation_id(raw: object) -> int:
        if (
            not isinstance(raw, str)
            or not raw.isascii()
            or not raw.isdecimal()
        ):
            raise InstallationSetupError()

        value = int(raw)

        if value <= 0:
            raise InstallationSetupError()

        return value

    # --- owner-scoped reads ---

    def list_installations(
        self,
        user: User,
    ) -> list[tuple[GitHubInstallation, str]]:
        rows = self.db.execute(
            select(
                GitHubInstallation,
                UserInstallationAccess.access_role,
            )
            .join(
                UserInstallationAccess,
                UserInstallationAccess.installation_id == GitHubInstallation.id,
            )
            .where(
                UserInstallationAccess.user_id == user.id,
                GitHubInstallation.deleted_at.is_(None),
            )
            .order_by(GitHubInstallation.installation_id)
        ).all()

        return [
            (installation, role)
            for installation, role in rows
        ]

    def get_installation_for_user(
        self,
        user: User,
        installation_id: int,
    ) -> GitHubInstallation:
        installation = self._owned_installation(user, installation_id)

        if installation is None:
            raise NotFoundError()

        return installation

    def get_installation_with_role(
        self,
        user: User,
        installation_id: int,
    ) -> tuple[GitHubInstallation, str]:
        row = self.db.execute(
            select(
                GitHubInstallation,
                UserInstallationAccess.access_role,
            )
            .join(
                UserInstallationAccess,
                UserInstallationAccess.installation_id == GitHubInstallation.id,
            )
            .where(
                UserInstallationAccess.user_id == user.id,
                GitHubInstallation.installation_id == installation_id,
                GitHubInstallation.deleted_at.is_(None),
            )
        ).first()

        if row is None:
            raise NotFoundError()

        installation, role = row

        return installation, role

    def _owned_installation(
        self,
        user: User,
        installation_id: int,
    ) -> GitHubInstallation | None:
        return self.db.scalar(
            select(GitHubInstallation)
            .join(
                UserInstallationAccess,
                UserInstallationAccess.installation_id == GitHubInstallation.id,
            )
            .where(
                UserInstallationAccess.user_id == user.id,
                GitHubInstallation.installation_id == installation_id,
                GitHubInstallation.deleted_at.is_(None),
            )
        )
