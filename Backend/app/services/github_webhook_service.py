from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import WebhookValidationError
from app.core.job_lifecycle import (
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    marker_idempotency_key,
)
from app.core.logging import get_logger
from app.core.repository_metadata import (
    InvalidRepositoryMetadataError,
    parse_github_repository,
)
from app.models.audit_log import AuditLog
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.user_installation_access import UserInstallationAccess
from app.services.installation_service import installation_claim_key

logger = get_logger(__name__)

ALLOWED_EVENTS = {"installation", "installation_repositories"}
_SUSPEND_ACTIONS = {"suspend", "suspended"}
_UNSUSPEND_ACTIONS = {"unsuspend", "unsuspended"}


class GitHubWebhookService:
    """Apply allowlisted GitHub App webhook deliveries exactly once.

    The delivery claim is a `jobs` row with a unique idempotency key,
    inserted (flushed) first inside the same transaction as the lifecycle
    changes. A duplicate or concurrent delivery loses the unique-key race
    and is acknowledged without re-applying; a validation failure rolls the
    claim back so a corrected redelivery can be processed. Historical
    installation/repository rows are preserved — suspension, deletion, and
    repository removal only deactivate.
    """

    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    def process(self, event_type: str, delivery_id: str, payload: object) -> str:
        """Process one verified delivery. Returns processed/duplicate/ignored."""
        if event_type not in ALLOWED_EVENTS:
            return "ignored"
        self._validate_delivery_id(delivery_id)
        if not isinstance(payload, dict):
            raise WebhookValidationError()
        try:
            try:
                self._claim(delivery_id, event_type, payload)
            except IntegrityError:
                # Roll back, then return "duplicate" only if this exact
                # delivery key is already recorded; any other integrity
                # failure from the claim is genuine and must propagate.
                self.db.rollback()
                exists = self.db.scalar(
                    select(Job.id).where(
                        Job.idempotency_key
                        == marker_idempotency_key(
                            MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK,
                            delivery_id,
                        )
                    )
                )
                # End the read transaction so the session is left clean.
                self.db.rollback()
                if exists is None:
                    raise
                logger.info("Duplicate GitHub webhook delivery ignored: %s", event_type)
                return "duplicate"
            self._apply(event_type, payload)
            self.db.commit()
        except WebhookValidationError:
            self.db.rollback()
            raise
        except IntegrityError as exc:
            # Lifecycle integrity failures are genuine processing failures:
            # roll back and propagate so the caller returns a server error
            # and GitHub retries, never a swallowed 200 "duplicate".
            self.db.rollback()
            logger.error(
                "GitHub webhook lifecycle integrity failure: %s", type(exc).__name__
            )
            raise
        except SQLAlchemyError as exc:
            # Generic database failures are server errors, not client
            # validation failures: roll back, log only the type, and let
            # the original exception reach the generic 500 handler so
            # GitHub retries the delivery.
            self.db.rollback()
            logger.error("Unable to process GitHub webhook: %s", type(exc).__name__)
            raise
        return "processed"

    # --- delivery claim ---

    @staticmethod
    def _validate_delivery_id(delivery_id: object) -> None:
        if (
            not isinstance(delivery_id, str)
            or not delivery_id
            or len(delivery_id) > 200
            or any(c.isspace() or ord(c) < 32 for c in delivery_id)
        ):
            raise WebhookValidationError()

    def _claim(self, delivery_id: str, event_type: str, payload: dict) -> None:
        now = self._now()
        self.db.add(
            Job(
                id=str(uuid4()),
                job_kind=JOB_KIND_MARKER,
                job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
                payload={
                    "event": event_type,
                    "action": str(payload.get("action", ""))[:50],
                },
                status=JOB_STATUS_COMPLETED,
                available_at=now,
                completed_at=now,
                idempotency_key=marker_idempotency_key(
                    MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK,
                    delivery_id,
                ),
            )
        )
        self.db.flush()

    # --- dispatch ---

    def _apply(self, event_type: str, payload: dict) -> None:
        if event_type == "installation":
            self._apply_installation(payload)
        else:
            self._apply_installation_repositories(payload)

    # --- installation lifecycle ---

    def _apply_installation(self, payload: dict) -> None:
        action = payload.get("action")
        installation_data, account_login, account_type = self._parse_installation(
            payload
        )
        installation_id = installation_data["id"]

        if action in _SUSPEND_ACTIONS:
            self._suspend_installation(
                installation_id,
                account_login,
                account_type,
            )

        elif action == "deleted":
            self._deactivate_installation(
                installation_id,
                remove_access=True,
                account_login=account_login,
                account_type=account_type,
            )

        elif action in _UNSUSPEND_ACTIONS:
            self._upsert_installation(
                installation_id,
                account_login,
                account_type,
                clear_suspension=True,
            )

        elif action in {"created", "updated", "new_permissions_accepted"}:
            self._upsert_installation(
                installation_id,
                account_login,
                account_type,
            )

        else:
            raise WebhookValidationError()

    def _suspend_installation(
        self,
        installation_id: int,
        account_login: str,
        account_type: str,
    ) -> None:
        installation = self._find_installation(
            installation_id,
            for_update=True,
        )

        if installation is None:
            # Persist suspension even when no local installation exists.
            # This prevents an in-flight setup callback from using stale
            # lifecycle verification to create and claim this installation.
            now = self._now()
            installation = GitHubInstallation(
                id=str(uuid4()),
                installation_id=installation_id,
                account_login=account_login,
                account_type=account_type,
                suspended_at=now,
                lifecycle_version=1,
            )
            self.db.add(installation)
            self.db.flush()
            return

        if installation.deleted_at is not None:
            return

        if installation.suspended_at is not None:
            return

        now = self._now()

        repositories = self.db.scalars(
            select(Repository).where(Repository.installation_id == installation.id)
        ).all()

        for repo in repositories:
            repo.is_active = False

        installation.account_login = account_login
        installation.account_type = account_type
        installation.suspended_at = now
        installation.lifecycle_version = (installation.lifecycle_version or 0) + 1

    def _deactivate_installation(
        self,
        installation_id: int,
        *,
        remove_access: bool,
        account_login: str = "",
        account_type: str = "",
    ) -> None:
        # Lock the installation row first. Setup ownership mutation acquires
        # the same row lock before touching access rows or the claim marker,
        # so deletion and setup serialize instead of interleaving.
        now = self._now()
        installation = self._find_installation(installation_id, for_update=True)
        created_tombstone = False
        if installation is None:
            if not remove_access:
                return
            # Durable tombstone: a deletion for an installation that has no
            # local row must still be remembered. Otherwise a setup that was
            # verified before this deletion could later create a fresh row
            # and restore ownership from stale verification.
            installation = GitHubInstallation(
                id=str(uuid4()),
                installation_id=installation_id,
                account_login=account_login,
                account_type=account_type,
                deleted_at=now,
                lifecycle_version=1,
            )
            self.db.add(installation)
            self.db.flush()
            created_tombstone = True

        access_rows = []
        if remove_access:
            # Same lock order as setup: installation row, access rows, claim.
            access_rows = self.db.scalars(
                select(UserInstallationAccess)
                .where(UserInstallationAccess.installation_id == installation.id)
                .with_for_update()
            ).all()

        for repo in self.db.scalars(
            select(Repository).where(Repository.installation_id == installation.id)
        ).all():
            repo.is_active = False

        if remove_access:
            for access in access_rows:
                # Audit before revoking, in the same transaction: if this
                # insert fails, the whole lifecycle operation rolls back and
                # access is not silently lost without a record.
                self.db.add(
                    AuditLog(
                        id=str(uuid4()),
                        user_id=access.user_id,
                        action="github_installation.deleted",
                        resource_type="github_installation",
                        resource_id=installation.id,
                        details=json.dumps(
                            {
                                "github_installation_id": installation.installation_id,
                                "account_login": installation.account_login,
                                "account_type": installation.account_type,
                                "user_id": access.user_id,
                                "access_role": access.access_role,
                                "access_id": access.id,
                            },
                            sort_keys=True,
                        ),
                    )
                )
                self.db.delete(access)

            # A deleted installation may be reinstalled with the same GitHub
            # installation ID. Release the ownership claim so the verified
            # installing user can claim the preserved local row again.
            claim = self.db.scalar(
                select(Job)
                .where(
                    Job.idempotency_key
                    == installation_claim_key(installation.installation_id)
                )
                .with_for_update()
            )

            if claim is not None:
                self.db.delete(claim)

            # Every newly applied deletion delivery invalidates any in-flight
            # setup snapshot, even when the row is already a tombstone. A
            # same-delivery retry never reaches here because the webhook
            # delivery claim rejects it first, so idempotency is preserved.
            if not created_tombstone:
                installation.deleted_at = now
                installation.suspended_at = None
                installation.lifecycle_version = (
                    installation.lifecycle_version or 0
                ) + 1

    def _upsert_installation(
        self,
        installation_id: int,
        account_login: str,
        account_type: str,
        *,
        clear_suspension: bool = False,
    ) -> GitHubInstallation:
        installation = self._find_installation(
            installation_id,
            for_update=True,
        )
        if installation is None:
            installation = GitHubInstallation(
                id=str(uuid4()),
                installation_id=installation_id,
                account_login=account_login,
                account_type=account_type,
            )
            self.db.add(installation)
            self.db.flush()
            return installation

        installation.account_login = account_login
        installation.account_type = account_type

        # A metadata event must never revive a deleted installation.
        if (
            clear_suspension
            and installation.deleted_at is None
            and installation.suspended_at is not None
        ):
            installation.suspended_at = None
            installation.lifecycle_version = (installation.lifecycle_version or 0) + 1

        return installation

    def _find_installation(
        self, installation_id: int, *, for_update: bool = False
    ) -> GitHubInstallation | None:
        statement = select(GitHubInstallation).where(
            GitHubInstallation.installation_id == installation_id
        )
        if for_update:
            statement = statement.with_for_update()
        return self.db.scalar(statement)

    # --- repository lifecycle ---

    def _apply_installation_repositories(self, payload: dict) -> None:
        action = payload.get("action")
        if action not in {"added", "removed"}:
            raise WebhookValidationError()

        installation_data, _, _ = self._parse_installation(
            payload,
            account_optional=True,
        )

        added = payload.get("repositories_added")
        removed = payload.get("repositories_removed")

        if not isinstance(added, list) or not isinstance(removed, list):
            raise WebhookValidationError()

        # Validate the complete payload before touching database records.
        parsed_added = self._parse_repository_list(
            added,
            reject_duplicate_ids=True,
        )
        parsed_removed_ids = [
            repo["id"]
            for repo in self._parse_repository_list(
                removed,
                reject_duplicate_ids=False,
            )
        ]

        # Lock installation first, matching setup/deletion lock ordering.
        installation = self._find_installation(
            installation_data["id"],
            for_update=True,
        )

        if installation is None:
            return
        # Ignore delayed events for deleted or suspended installations.
        if installation.deleted_at is not None or installation.suspended_at is not None:
            return
        for repo in parsed_added:
            self._upsert_repository(installation, repo)
        for repo_id in parsed_removed_ids:
            existing = self.db.scalar(
                select(Repository)
                .where(Repository.github_repo_id == repo_id)
                .with_for_update()
            )
            if existing is not None and existing.installation_id == installation.id:
                existing.is_active = False

    def _upsert_repository(self, installation: GitHubInstallation, repo: dict) -> None:
        existing = self.db.scalar(
            select(Repository).where(Repository.github_repo_id == repo["id"])
        )
        if existing is not None and existing.installation_id != installation.id:
            raise WebhookValidationError()
        if existing is None:
            self.db.add(
                Repository(
                    id=str(uuid4()),
                    installation_id=installation.id,
                    github_repo_id=repo["id"],
                    name=repo["name"],
                    full_name=repo["full_name"],
                    repo_url=repo["html_url"],
                    default_branch=repo["default_branch"],
                    language=repo["language"],
                    is_active=True,
                )
            )
        else:
            existing.name = repo["name"]
            existing.full_name = repo["full_name"]
            existing.repo_url = repo["html_url"]
            existing.default_branch = repo["default_branch"]
            existing.language = repo["language"]
            existing.is_active = True

    # --- payload validation ---

    @staticmethod
    def _parse_installation(payload: dict, *, account_optional: bool = False):
        data = payload.get("installation")
        if not isinstance(data, dict):
            raise WebhookValidationError()
        installation_id = data.get("id")
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id <= 0
        ):
            raise WebhookValidationError()
        account = data.get("account")
        if account_optional and account is None:
            # installation_repositories may omit account details; require
            # them only when present-and-malformed is not checked here.
            account = {}
        if not isinstance(account, dict):
            raise WebhookValidationError()
        login = account.get("login")
        account_type = account.get("type")
        if account_optional and account == {}:
            return data, "", ""
        if (
            not isinstance(login, str)
            or not login.strip()
            or len(login) > 255
            or not isinstance(account_type, str)
            or not account_type.strip()
            or len(account_type) > 50
        ):
            raise WebhookValidationError()
        return data, login, account_type

    @classmethod
    def _parse_repository_list(
        cls,
        items: list,
        *,
        reject_duplicate_ids: bool,
    ) -> list[dict]:
        parsed: list[dict] = []
        seen_ids: set[int] = set()
        for item in items:
            repo = cls._parse_repository(item)
            repo_id = repo["id"]
            if reject_duplicate_ids and repo_id in seen_ids:
                raise WebhookValidationError()
            seen_ids.add(repo_id)
            parsed.append(repo)
        return parsed

    @staticmethod
    def _parse_repository(item: object) -> dict:
        try:
            return parse_github_repository(item)
        except InvalidRepositoryMetadataError:
            raise WebhookValidationError() from None
