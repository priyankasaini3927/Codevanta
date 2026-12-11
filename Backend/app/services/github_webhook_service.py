from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import WebhookValidationError
from app.core.logging import get_logger
from app.models.audit_log import AuditLog
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.user_installation_access import UserInstallationAccess

logger = get_logger(__name__)

ALLOWED_EVENTS = {"installation", "installation_repositories"}
_SUSPEND_ACTIONS = {"suspend", "suspended"}
_UNSUSPEND_ACTIONS = {"unsuspend", "unsuspended"}
_METADATA_ACTIONS = {"created", "updated", "new_permissions_accepted"} | _UNSUSPEND_ACTIONS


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
                        Job.idempotency_key == f"github-webhook:{delivery_id}"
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
                job_type="github_webhook_delivery",
                payload={"event": event_type, "action": str(payload.get("action", ""))[:50]},
                status="completed",
                available_at=now,
                completed_at=now,
                idempotency_key=f"github-webhook:{delivery_id}",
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
        installation_data, account_login, account_type = self._parse_installation(payload)
        installation_id = installation_data["id"]
        if action in _SUSPEND_ACTIONS:
            self._deactivate_installation(installation_id, remove_access=False)
        elif action == "deleted":
            self._deactivate_installation(installation_id, remove_access=True)
        elif action in _METADATA_ACTIONS:
            self._upsert_installation(installation_id, account_login, account_type)
        else:
            raise WebhookValidationError()

    def _deactivate_installation(self, installation_id: int, *, remove_access: bool) -> None:
        installation = self._find_installation(installation_id)
        if installation is None:
            return
        for repo in self.db.scalars(
            select(Repository).where(Repository.installation_id == installation.id)
        ).all():
            repo.is_active = False
        if remove_access:
            for access in self.db.scalars(
                select(UserInstallationAccess).where(
                    UserInstallationAccess.installation_id == installation.id
                )
            ).all():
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

    def _upsert_installation(self, installation_id: int, account_login: str, account_type: str) -> GitHubInstallation:
        installation = self._find_installation(installation_id)
        if installation is None:
            installation = GitHubInstallation(
                id=str(uuid4()),
                installation_id=installation_id,
                account_login=account_login,
                account_type=account_type,
            )
            self.db.add(installation)
            self.db.flush()
        else:
            installation.account_login = account_login
            installation.account_type = account_type
        return installation

    def _find_installation(self, installation_id: int) -> GitHubInstallation | None:
        return self.db.scalar(
            select(GitHubInstallation).where(GitHubInstallation.installation_id == installation_id)
        )

    # --- repository lifecycle ---

    def _apply_installation_repositories(self, payload: dict) -> None:
        action = payload.get("action")
        if action not in {"added", "removed"}:
            raise WebhookValidationError()
        installation_data, _, _ = self._parse_installation(payload, account_optional=True)
        installation = self._find_installation(installation_data["id"])
        added = payload.get("repositories_added")
        removed = payload.get("repositories_removed")
        if not isinstance(added, list) or not isinstance(removed, list):
            raise WebhookValidationError()
        parsed_added = [self._parse_repository(item) for item in added]
        parsed_removed_ids = [self._parse_repository(item)["id"] for item in removed]
        if installation is None:
            # Webhooks never grant ownership; nothing to apply yet.
            return
        for repo in parsed_added:
            self._upsert_repository(installation, repo)
        for repo_id in parsed_removed_ids:
            existing = self.db.scalar(select(Repository).where(Repository.github_repo_id == repo_id))
            if existing is not None and existing.installation_id == installation.id:
                existing.is_active = False

    def _upsert_repository(self, installation: GitHubInstallation, repo: dict) -> None:
        existing = self.db.scalar(select(Repository).where(Repository.github_repo_id == repo["id"]))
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
        if isinstance(installation_id, bool) or not isinstance(installation_id, int) or installation_id <= 0:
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
            not isinstance(login, str) or not login.strip() or len(login) > 255
            or not isinstance(account_type, str) or not account_type.strip() or len(account_type) > 50
        ):
            raise WebhookValidationError()
        return data, login, account_type

    @staticmethod
    def _parse_repository(item: object) -> dict:
        if not isinstance(item, dict):
            raise WebhookValidationError()
        repo_id = item.get("id")
        name = item.get("name")
        full_name = item.get("full_name")
        html_url = item.get("html_url")
        default_branch = item.get("default_branch")
        language = item.get("language")
        if (
            isinstance(repo_id, bool) or not isinstance(repo_id, int) or repo_id <= 0
            or not isinstance(name, str) or not name.strip() or len(name) > 255
            or not isinstance(full_name, str) or not full_name.strip() or len(full_name) > 512
            or not isinstance(html_url, str) or not html_url.strip() or len(html_url) > 2048
            or (default_branch is not None and (not isinstance(default_branch, str) or len(default_branch) > 255))
            or (language is not None and (not isinstance(language, str) or len(language) > 100))
        ):
            raise WebhookValidationError()
        return {
            "id": repo_id, "name": name, "full_name": full_name,
            "html_url": html_url, "default_branch": default_branch, "language": language,
        }
