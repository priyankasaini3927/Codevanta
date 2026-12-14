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
from app.services.github_app_service import GitHubAppService
from app.services.github_user_service import GitHubUserService

logger = get_logger(__name__)

_SLUG_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,98}[A-Za-z0-9])?")
_SUPPORTED_SETUP_ACTIONS = {"install", "update"}
OWNER_ROLE = "owner"
INSTALLATION_CLAIM_JOB_TYPE = MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM
INSTALLATION_CLAIM_KEY_PREFIX = "github-installation-claim:"


def installation_claim_key(installation_id: int) -> str:
    """Return the process/worker-independent ownership claim key."""
    return f"{INSTALLATION_CLAIM_KEY_PREFIX}{installation_id}"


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
        """Validate state, provider metadata, and user access, then persist ownership.

        The state is consumed (single-use) before contacting GitHub. Provider
        metadata alone never authorizes ownership: GitHub must also confirm,
        through the authenticated user's GitHub App user access token, that the
        installation is accessible to that user. If the provider lookup,
        user-access verification, or persistence fails, nothing is associated
        and the user must initiate setup again. Repeating setup for an
        installation the same user already owns is idempotent; an installation
        owned by a different user is never transferred.
        """
        parsed_installation_id = self._parse_installation_id(installation_id)
        if setup_action not in _SUPPORTED_SETUP_ACTIONS:
            raise InstallationSetupError()
        self._consume_setup_state(user, raw_state)

        # Capture the durable lifecycle generation *before* the provider is
        # contacted. Setup is not allowed to persist if a deletion or
        # reactivation commits after this point: that would mean ownership
        # would be restored from verification that has since gone stale.
        lifecycle = self._snapshot_lifecycle(parsed_installation_id)

        # C-1: verify the installation/user relationship with GitHub itself
        # before any local ownership mutation. The user token is a GitHub App
        # user access token, never the App JWT or an installation token.
        #
        # This runs before the App JWT metadata lookup so a caller without
        # access receives the same generic error whether or not the supplied
        # installation ID exists.
        self.user_service.verify_installation_access(user, parsed_installation_id)

        metadata = self.app_service.get_installation(parsed_installation_id)
        if metadata.installation_id != parsed_installation_id:
            raise GitHubAppProviderError()

        try:
            installation = self._persist_installation(user, metadata, lifecycle)
        except InstallationSetupError:
            self.db.rollback()
            raise
        except (IntegrityError, SQLAlchemyError) as exc:
            self.db.rollback()
            logger.error("Unable to persist GitHub installation: %s", type(exc).__name__)
            # A concurrent setup may have won the race; only an idempotent
            # same-owner result may succeed. A competing owner is rejected.
            existing = self._owned_installation(user, parsed_installation_id)
            if existing is None:
                raise InstallationSetupError() from None
            return existing
        return installation

    def _persist_installation(
        self,
        user: User,
        metadata,
        lifecycle: tuple[bool, int] | None = None,
    ) -> GitHubInstallation:
        """Create or claim an installation exactly once.

        Three states are distinguished: no local installation (create it),
        an ownerless installation (created by a webhook, or left behind by a
        deletion — claim it for the verified user), and an installation that
        already has access rows (idempotent for the same user, rejected for a
        different user).

        When `lifecycle` is supplied it is the `(existed, version)` snapshot
        captured before provider verification. The installation row is locked
        and the snapshot compared before any ownership mutation. A mismatch
        means a deletion (or a reactivation) committed while verification was
        in flight, so the operation fails closed instead of restoring
        ownership from stale verification.
        """
        installation = self.db.scalar(
            select(GitHubInstallation)
            .where(GitHubInstallation.installation_id == metadata.installation_id)
            .with_for_update()
        )
        if lifecycle is not None:
            # Reject verification that went stale because a deletion,
            # suspension, or reinstall committed while the provider was being
            # contacted. This runs under the installation row lock and before
            # any local installation or ownership mutation.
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
            .where(UserInstallationAccess.installation_id == installation.id)
            .with_for_update()
        ).all()
        if len(access_rows) > 1:
            # Initial ownership is single-owner. Multiple rows indicate
            # inconsistent historical data; never guess or repair silently.
            self.db.rollback()
            logger.error(
                "Inconsistent GitHub installation ownership: %d access rows",
                len(access_rows),
            )
            raise InstallationSetupError()
        if access_rows:
            if installation.deleted_at is not None:
                # Deletion removes access. Access on a deleted installation is
                # inconsistent; never clear the deletion flag by reusing it.
                self.db.rollback()
                logger.error(
                    "Refusing to reactivate deleted installation with existing access"
                )
                raise InstallationSetupError()
            access = access_rows[0]
            if access.user_id != user.id:
                # Never silently transfer an installation owned by someone else.
                self.db.rollback()
                raise InstallationSetupError()
            installation.account_login = metadata.account_login
            installation.account_type = metadata.account_type
            self.db.commit()
            return installation

        # Ownerless installation: take a database-level claim so only one
        # concurrent callback can assign an owner, then grant ownership in the
        # same transaction. The unique idempotency key is the cross-process
        # mutex; row locks alone are not portable to every database backend.
        self.db.add(
            Job(
                id=str(uuid4()),
                job_kind=JOB_KIND_MARKER,
                job_type=INSTALLATION_CLAIM_JOB_TYPE,
                payload={"installation_id": metadata.installation_id},
                status=JOB_STATUS_COMPLETED,
                available_at=self._now(),
                completed_at=self._now(),
                idempotency_key=installation_claim_key(metadata.installation_id),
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
            # Provider verification happened after the last recorded deletion
            # (the lifecycle snapshot matched), so this is a legitimate
            # reinstall: reactivate the preserved row and bump the generation
            # so any other in-flight setup sees a stale snapshot.
            installation.deleted_at = None
            installation.reinstalled_at = self._now()
            installation.lifecycle_version = (installation.lifecycle_version or 0) + 1
        self.db.commit()
        return installation

    def _snapshot_lifecycle(self, installation_id: int) -> tuple[bool, int]:
        """Read `(existed, lifecycle_version)` before provider verification.

        The read transaction is ended immediately so no database transaction
        (and no lock) is held open across the external GitHub calls. The
        snapshot is only meaningful when compared under the row lock later.
        """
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
        """Fail closed unless the locked row still matches the snapshot.

        A row that appeared after a missing snapshot is allowed only when it
        is an unmodified, active installation row created by a webhook. Any
        deletion tombstone, reactivation, or unexpected disappearance means
        the provider verification may predate a completed lifecycle change.
        """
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
            .where(
                UserInstallationAccess.user_id == user.id,
                GitHubInstallation.deleted_at.is_(None),
            )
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
                GitHubInstallation.deleted_at.is_(None),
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
                GitHubInstallation.deleted_at.is_(None),
            )
        )
