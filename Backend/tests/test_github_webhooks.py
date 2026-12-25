import asyncio
import hashlib
import hmac
import inspect
import json
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.services.github_webhook_service as webhook_module
from app.api.v1.webhooks import (
    MAX_WEBHOOK_BODY_BYTES,
    get_github_webhook_body,
    github_webhook,
)
from app.core.config import Settings
from app.core.exceptions import (
    WebhookValidationError,
)
from app.core.job_lifecycle import (
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK,
    MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    marker_idempotency_key,
)
from app.core.security import verify_github_webhook_signature
from app.database.session import get_db
from app.main import create_app
from app.models.audit_log import AuditLog
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.github_webhook_service import GitHubWebhookService
from app.services.installation_service import installation_claim_key

SECRET = "test-webhook-secret"
DELIVERY = "11111111-2222-3333-4444-555555555555"


def sign(body: bytes, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


@pytest.fixture
def hook_db() -> Session:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for table in (
        User.__table__,
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        Repository.__table__,
        Job.__table__,
        AuditLog.__table__,
    ):
        table.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def hook_settings() -> Settings:
    return Settings(
        APP_ENV="development",
        GITHUB_APP_WEBHOOK_SECRET=SECRET,
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )


def make_service(db, settings=None):
    return GitHubWebhookService(
        db,
        settings
        or Settings(
            APP_ENV="development",
            GITHUB_APP_WEBHOOK_SECRET=SECRET,
            DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
        ),
    )


def seed_installation(db, *, with_access=True, with_repo=True):
    user = User(id="user-a", github_user_id=1, username="alice")
    installation = GitHubInstallation(
        id="local-installation",
        installation_id=777,
        account_login="octo",
        account_type="Organization",
    )
    db.add_all([user, installation])
    db.flush()
    if with_access:
        db.add(
            UserInstallationAccess(
                id="local-access",
                user_id="user-a",
                installation_id="local-installation",
                access_role="owner",
            )
        )
    if with_repo:
        db.add(
            Repository(
                id="local-repo",
                installation_id="local-installation",
                github_repo_id=5001,
                name="demo",
                full_name="octo/demo",
                repo_url="https://github.com/octo/demo",
                default_branch="main",
                language="Python",
                is_active=True,
            )
        )
    db.commit()
    return user, installation


def installation_payload(action="created", **overrides):
    payload = {
        "action": action,
        "installation": {
            "id": 777,
            "account": {"id": 55, "login": "octo", "type": "Organization"},
            "suspended_at": None,
        },
    }
    payload.update(overrides)
    return payload


def repo_payload(repo_id=5002, name="new-repo"):
    return {
        "id": repo_id,
        "name": name,
        "full_name": f"octo/{name}",
        "html_url": f"https://github.com/octo/{name}",
        "default_branch": "main",
        "language": "Python",
    }


# --- signature helper ---


def test_signature_verification_accepts_valid_and_rejects_tampered() -> None:
    body = b'{"action":"created"}'
    assert verify_github_webhook_signature(body, sign(body), SECRET)
    assert not verify_github_webhook_signature(body + b" ", sign(body), SECRET)
    assert not verify_github_webhook_signature(body, sign(body, "wrong-secret"), SECRET)
    assert not verify_github_webhook_signature(body, "sha256=xyz", SECRET)
    assert not verify_github_webhook_signature(body, "", SECRET)
    assert not verify_github_webhook_signature(body, sign(body), "")


# --- service lifecycle ---


def test_installation_created_creates_record_without_granting_access(hook_db) -> None:
    service = make_service(hook_db)
    outcome = service.process("installation", DELIVERY, installation_payload())
    assert outcome == "processed"
    row = hook_db.scalar(select(GitHubInstallation))
    assert row.installation_id == 777 and row.account_login == "octo"
    assert hook_db.scalars(select(UserInstallationAccess)).all() == []


def test_webhook_delivery_marker_is_explicitly_classified(hook_db) -> None:
    outcome = make_service(hook_db).process(
        "installation", DELIVERY, installation_payload()
    )
    assert outcome == "processed"

    marker = hook_db.scalar(
        select(Job).where(Job.idempotency_key == f"github-webhook:{DELIVERY}")
    )
    assert marker is not None
    assert marker.job_kind == JOB_KIND_MARKER
    assert marker.job_type == MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY
    assert marker.status == JOB_STATUS_COMPLETED
    assert marker.idempotency_key == f"github-webhook:{DELIVERY}"
    assert marker.completed_at is not None


def test_installation_updated_refreshes_account_metadata(hook_db) -> None:
    _, installation = seed_installation(hook_db)
    payload = installation_payload("updated")
    payload["installation"]["account"] = {
        "id": 55,
        "login": "octo-renamed",
        "type": "Organization",
    }
    outcome = make_service(hook_db).process("installation", DELIVERY, payload)
    assert outcome == "processed"
    hook_db.refresh(installation)
    assert installation.account_login == "octo-renamed"
    assert len(hook_db.scalars(select(UserInstallationAccess)).all()) == 1


def test_installation_suspended_deactivates_repositories_but_keeps_access(
    hook_db,
) -> None:
    _, installation = seed_installation(hook_db)

    make_service(hook_db).process(
        "installation",
        DELIVERY,
        installation_payload("suspend"),
    )

    hook_db.refresh(installation)
    repo = hook_db.scalar(select(Repository))

    assert repo.is_active is False
    assert len(hook_db.scalars(select(UserInstallationAccess)).all()) == 1

    assert installation.suspended_at is not None
    assert installation.deleted_at is None
    assert installation.lifecycle_version == 1


def test_installation_deleted_deactivates_and_removes_access_preserving_history(
    hook_db,
) -> None:
    seed_installation(hook_db)
    hook_db.add(
        Job(
            id="ownership-claim",
            job_kind=JOB_KIND_MARKER,
            job_type=MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
            payload={"installation_id": 777},
            status=JOB_STATUS_COMPLETED,
            available_at=datetime.now(UTC).replace(tzinfo=None),
            idempotency_key=installation_claim_key(777),
        )
    )
    hook_db.commit()

    make_service(hook_db).process(
        "installation", DELIVERY, installation_payload("deleted")
    )

    assert hook_db.scalar(select(GitHubInstallation)) is not None

    installation = hook_db.scalar(select(GitHubInstallation))
    assert installation.deleted_at is not None
    assert installation.suspended_at is None
    assert installation.lifecycle_version == 1

    assert hook_db.scalar(select(Repository)).is_active is False
    assert hook_db.scalars(select(UserInstallationAccess)).all() == []
    assert (
        hook_db.scalar(
            select(Job).where(Job.idempotency_key == installation_claim_key(777))
        )
        is None
    )

    audits = hook_db.scalars(select(AuditLog)).all()
    assert len(audits) == 1
    audit = audits[0]
    assert audit.user_id == "user-a"
    assert audit.action == "github_installation.deleted"
    assert audit.resource_type == "github_installation"
    assert audit.resource_id == "local-installation"
    details = json.loads(audit.details)
    assert details == {
        "github_installation_id": 777,
        "account_login": "octo",
        "account_type": "Organization",
        "user_id": "user-a",
        "access_role": "owner",
        "access_id": "local-access",
    }


def test_installation_deleted_after_suspension_clears_suspension(
    hook_db,
) -> None:
    _, installation = seed_installation(hook_db)
    service = make_service(hook_db)

    service.process(
        "installation",
        "delivery-suspend-then-delete",
        installation_payload("suspend"),
    )

    hook_db.refresh(installation)
    assert installation.suspended_at is not None
    assert installation.lifecycle_version == 1

    service.process(
        "installation",
        "delivery-delete-after-suspend",
        installation_payload("deleted"),
    )

    hook_db.refresh(installation)

    assert installation.deleted_at is not None
    assert installation.suspended_at is None
    assert installation.lifecycle_version == 2
    assert hook_db.scalars(select(UserInstallationAccess)).all() == []
    assert hook_db.scalar(select(Repository)).is_active is False


def test_repeated_deletion_with_new_delivery_bumps_lifecycle_version(
    hook_db,
) -> None:
    _, installation = seed_installation(hook_db)
    service = make_service(hook_db)

    assert (
        service.process(
            "installation",
            "delivery-delete-first",
            installation_payload("deleted"),
        )
        == "processed"
    )
    hook_db.refresh(installation)
    assert installation.deleted_at is not None
    assert installation.lifecycle_version == 1

    assert (
        service.process(
            "installation",
            "delivery-delete-second",
            installation_payload("deleted"),
        )
        == "processed"
    )
    hook_db.refresh(installation)
    assert installation.deleted_at is not None
    assert installation.lifecycle_version == 2
    assert hook_db.scalars(select(UserInstallationAccess)).all() == []


def test_repeated_deletion_with_same_delivery_is_idempotent(hook_db) -> None:
    _, installation = seed_installation(hook_db)
    service = make_service(hook_db)

    assert (
        service.process("installation", DELIVERY, installation_payload("deleted"))
        == "processed"
    )
    hook_db.refresh(installation)
    version = installation.lifecycle_version

    assert (
        service.process("installation", DELIVERY, installation_payload("deleted"))
        == "duplicate"
    )
    hook_db.refresh(installation)
    assert installation.lifecycle_version == version


@pytest.mark.parametrize(
    "action",
    ["created", "updated", "new_permissions_accepted", "unsuspend"],
)
def test_metadata_events_do_not_revive_deleted_tombstone(hook_db, action) -> None:
    seed_installation(hook_db, with_access=False, with_repo=False)
    service = make_service(hook_db)

    service.process(
        "installation",
        "delivery-delete-before-metadata",
        installation_payload("deleted"),
    )
    installation = hook_db.scalar(select(GitHubInstallation))
    deleted_at = installation.deleted_at
    version = installation.lifecycle_version
    assert deleted_at is not None

    service.process(
        "installation",
        f"delivery-metadata-after-delete-{action}",
        installation_payload(action),
    )
    hook_db.refresh(installation)
    assert installation.deleted_at == deleted_at
    assert installation.lifecycle_version == version
    assert hook_db.scalars(select(UserInstallationAccess)).all() == []


def test_installation_deleted_ownerless_releases_claim_without_audit(hook_db) -> None:
    seed_installation(hook_db, with_access=False, with_repo=False)
    hook_db.add(
        Job(
            id="ownership-claim",
            job_kind=JOB_KIND_MARKER,
            job_type=MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
            payload={"installation_id": 777},
            status=JOB_STATUS_COMPLETED,
            available_at=datetime.now(UTC).replace(tzinfo=None),
            idempotency_key=installation_claim_key(777),
        )
    )
    hook_db.commit()

    outcome = make_service(hook_db).process(
        "installation", DELIVERY, installation_payload("deleted")
    )

    assert outcome == "processed"
    assert hook_db.scalar(select(GitHubInstallation)) is not None
    assert hook_db.scalars(select(UserInstallationAccess)).all() == []
    assert hook_db.scalars(select(AuditLog)).all() == []
    assert (
        hook_db.scalar(
            select(Job).where(Job.idempotency_key == installation_claim_key(777))
        )
        is None
    )


def test_installation_unsuspended_clears_state_without_reactivating_repositories(
    hook_db,
) -> None:
    _, installation = seed_installation(hook_db)
    service = make_service(hook_db)

    service.process(
        "installation",
        DELIVERY,
        installation_payload("suspend"),
    )

    service.process(
        "installation",
        str(uuid.uuid4()),
        installation_payload("unsuspend"),
    )

    hook_db.refresh(installation)
    repo = hook_db.scalar(select(Repository))

    assert installation.suspended_at is None
    assert installation.deleted_at is None
    assert installation.lifecycle_version == 2

    assert repo.is_active is False
    assert len(hook_db.scalars(select(UserInstallationAccess)).all()) == 1


def test_repositories_added_upserts_active_and_removed_deactivates(hook_db) -> None:
    seed_installation(hook_db)
    payload = {
        "action": "added",
        "installation": {
            "id": 777,
            "account": {"login": "octo", "type": "Organization"},
        },
        "repositories_added": [repo_payload()],
        "repositories_removed": [repo_payload(5001, "demo")],
    }
    outcome = make_service(hook_db).process(
        "installation_repositories", DELIVERY, payload
    )
    assert outcome == "processed"
    repos = {r.github_repo_id: r for r in hook_db.scalars(select(Repository)).all()}
    assert repos[5002].is_active is True and repos[5002].full_name == "octo/new-repo"
    assert repos[5001].is_active is False


def test_repository_readded_reactivates(hook_db) -> None:
    seed_installation(hook_db)
    service = make_service(hook_db)
    service.process(
        "installation_repositories",
        str(uuid.uuid4()),
        {
            "action": "removed",
            "installation": {"id": 777},
            "repositories_added": [],
            "repositories_removed": [repo_payload(5001, "demo")],
        },
    )
    service.process(
        "installation_repositories",
        str(uuid.uuid4()),
        {
            "action": "added",
            "installation": {"id": 777},
            "repositories_added": [repo_payload(5001, "demo")],
            "repositories_removed": [],
        },
    )
    assert (
        hook_db.scalar(
            select(Repository).where(Repository.github_repo_id == 5001)
        ).is_active
        is True
    )


def test_delayed_repository_added_after_suspension_is_ignored(hook_db) -> None:
    seed_installation(hook_db, with_repo=False)
    service = make_service(hook_db)
    service.process(
        "installation",
        "delivery-suspend-before-repo-add",
        installation_payload("suspend"),
    )

    payload = {
        "action": "added",
        "installation": {"id": 777},
        "repositories_added": [repo_payload(5002, "late-repo")],
        "repositories_removed": [],
    }
    assert (
        service.process(
            "installation_repositories",
            "delivery-repo-add-after-suspend",
            payload,
        )
        == "processed"
    )
    assert hook_db.scalars(select(Repository)).all() == []


def test_delayed_repository_added_after_deletion_is_ignored(hook_db) -> None:
    seed_installation(hook_db)
    service = make_service(hook_db)
    service.process(
        "installation",
        "delivery-delete-before-repo-add",
        installation_payload("deleted"),
    )

    payload = {
        "action": "added",
        "installation": {"id": 777},
        "repositories_added": [
            repo_payload(5001, "demo"),
            repo_payload(5002, "late-repo"),
        ],
        "repositories_removed": [],
    }
    assert (
        service.process(
            "installation_repositories",
            "delivery-repo-add-after-delete",
            payload,
        )
        == "processed"
    )

    repos = {
        repo.github_repo_id: repo for repo in hook_db.scalars(select(Repository)).all()
    }
    assert repos[5001].is_active is False
    assert 5002 not in repos


def test_unknown_installation_event_is_acknowledged_noop(hook_db) -> None:
    outcome = make_service(hook_db).process(
        "installation_repositories",
        DELIVERY,
        {
            "action": "added",
            "installation": {"id": 999999},
            "repositories_added": [repo_payload()],
            "repositories_removed": [],
        },
    )
    assert outcome == "processed"
    assert hook_db.scalars(select(Repository)).all() == []


def test_duplicate_delivery_is_idempotent_noop(hook_db) -> None:
    service = make_service(hook_db)
    assert (
        service.process("installation", DELIVERY, installation_payload()) == "processed"
    )
    assert (
        service.process("installation", DELIVERY, installation_payload()) == "duplicate"
    )
    assert len(hook_db.scalars(select(GitHubInstallation)).all()) == 1
    assert (
        len(
            hook_db.scalars(
                select(Job).where(Job.idempotency_key == f"github-webhook:{DELIVERY}")
            ).all()
        )
        == 1
    )


def test_marker_key_preserves_exact_delivery_id_case_and_idempotency(hook_db) -> None:
    delivery = "Delivery-Mixed-Case-123"
    service = make_service(hook_db)

    assert (
        service.process("installation", delivery, installation_payload()) == "processed"
    )
    assert (
        service.process("installation", delivery, installation_payload()) == "duplicate"
    )

    expected = marker_idempotency_key(MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, delivery)
    keys = set(hook_db.scalars(select(Job.idempotency_key)).all())
    assert expected in keys
    assert (
        marker_idempotency_key(MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, delivery.lower())
        not in keys
    )
    assert len(hook_db.scalars(select(Job)).all()) == 1


def test_event_outside_allowlist_ignored_without_claim(hook_db) -> None:
    service = make_service(hook_db)
    assert service.process("push", DELIVERY, {"ref": "refs/heads/main"}) == "ignored"
    assert service.process("ping", str(uuid.uuid4()), {}) == "ignored"
    assert hook_db.scalars(select(Job)).all() == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"action": "created"},
        {
            "action": "created",
            "installation": {"id": "777", "account": {"login": "x", "type": "User"}},
        },
        {
            "action": "created",
            "installation": {"id": True, "account": {"login": "x", "type": "User"}},
        },
        {
            "action": "created",
            "installation": {"id": 0, "account": {"login": "x", "type": "User"}},
        },
        {
            "action": "created",
            "installation": {
                "id": 777,
                "account": {"login": "", "type": "Organization"},
            },
        },
        {
            "action": "created",
            "installation": {"id": 777, "account": {"login": "octo"}},
        },
        {
            "action": "frobnicate",
            "installation": {
                "id": 777,
                "account": {"login": "octo", "type": "Organization"},
            },
        },
    ],
)
def test_malformed_installation_payloads_rejected(hook_db, payload) -> None:
    with pytest.raises(WebhookValidationError):
        make_service(hook_db).process("installation", DELIVERY, payload)
    assert hook_db.scalars(select(GitHubInstallation)).all() == []


@pytest.mark.parametrize(
    "bad_repo",
    [
        {
            "id": "5001",
            "name": "x",
            "full_name": "o/x",
            "html_url": "https://github.com/o/x",
        },
        {
            "id": 0,
            "name": "x",
            "full_name": "o/x",
            "html_url": "https://github.com/o/x",
        },
        {
            "id": 5009,
            "name": "",
            "full_name": "o/x",
            "html_url": "https://github.com/o/x",
        },
        {"id": 5009, "name": "x", "full_name": "o/x", "html_url": ""},
        {
            "id": 5009,
            "name": "x" * 300,
            "full_name": "o/x",
            "html_url": "https://github.com/o/x",
        },
        {
            "id": 5009,
            "name": "x",
            "full_name": "o/x",
            "html_url": "https://github.com/o/x",
            "language": 42,
        },
        {
            "id": 5009,
            "name": "x",
            "full_name": "o/x",
            "html_url": "javascript:alert(1)",
        },
        {
            "id": 5009,
            "name": "x",
            "full_name": "o/x",
            "html_url": "http://github.com/o/x",
        },
        {
            "id": 5009,
            "name": "x",
            "full_name": "o/x",
            "html_url": "https://user:pass@github.com/o/x",
        },
        {
            "id": 5009,
            "name": "x",
            "full_name": "o/x",
            "html_url": "https://invalid hostname.com/o/x",
        },
    ],
)
def test_malformed_repository_payloads_rejected(hook_db, bad_repo) -> None:
    seed_installation(hook_db, with_repo=False)
    with pytest.raises(WebhookValidationError):
        make_service(hook_db).process(
            "installation_repositories",
            DELIVERY,
            {
                "action": "added",
                "installation": {"id": 777},
                "repositories_added": [bad_repo],
                "repositories_removed": [],
            },
        )
    assert hook_db.scalars(select(Repository)).all() == []


def test_webhook_rejects_duplicate_repositories_added_without_partial_mutation(
    hook_db,
) -> None:
    seed_installation(hook_db, with_repo=False)
    with pytest.raises(WebhookValidationError):
        make_service(hook_db).process(
            "installation_repositories",
            DELIVERY,
            {
                "action": "added",
                "installation": {"id": 777},
                "repositories_added": [
                    repo_payload(5002, "one"),
                    repo_payload(5002, "dup"),
                ],
                "repositories_removed": [],
            },
        )
    assert hook_db.scalars(select(Repository)).all() == []
    assert hook_db.scalars(select(Job)).all() == []


def test_webhook_accepts_github_enterprise_repository_html_url(hook_db) -> None:
    seed_installation(hook_db, with_repo=False)
    payload = {
        "action": "added",
        "installation": {"id": 777},
        "repositories_added": [
            {
                "id": 5002,
                "name": "enterprise",
                "full_name": "octo/enterprise",
                "html_url": "https://github.example.corp/octo/enterprise",
                "default_branch": "main",
                "language": "Go",
            }
        ],
        "repositories_removed": [],
    }
    assert (
        make_service(hook_db).process("installation_repositories", DELIVERY, payload)
        == "processed"
    )
    repo = hook_db.scalar(select(Repository).where(Repository.github_repo_id == 5002))
    assert repo is not None
    assert repo.repo_url == "https://github.example.corp/octo/enterprise"


@pytest.mark.parametrize("bad_delivery", ["", "has space", "x" * 300])
def test_invalid_delivery_id_rejected(hook_db, bad_delivery) -> None:
    with pytest.raises(WebhookValidationError):
        make_service(hook_db).process(
            "installation", bad_delivery, installation_payload()
        )


def test_lifecycle_integrity_failure_propagates_not_duplicate(
    hook_db, monkeypatch
) -> None:
    seed_installation(hook_db)
    service = make_service(hook_db)

    def explode(payload):
        raise IntegrityError("INSERT INTO repositories ...", {}, Exception("boom"))

    monkeypatch.setattr(service, "_apply_installation", explode)
    with pytest.raises(IntegrityError):
        service.process("installation", DELIVERY, installation_payload())
    # Claim rolled back with the lifecycle failure; access untouched.
    assert hook_db.scalars(select(Job)).all() == []
    assert len(hook_db.scalars(select(UserInstallationAccess)).all()) == 1


def test_audit_insertion_failure_rolls_back_deletion(hook_db, monkeypatch) -> None:
    seed_installation(hook_db)
    # Pre-seed an audit row whose ID the service will reuse for its audit
    # entry, forcing an IntegrityError at commit time.
    hook_db.add(
        AuditLog(
            id="audit-dup",
            user_id="user-a",
            action="github_installation.deleted",
            resource_type="github_installation",
            resource_id="local-installation",
            details="{}",
        )
    )
    hook_db.commit()

    class FakeUUID:
        def __init__(self, value):
            self.value = value

        def __str__(self):
            return self.value

    ids = iter(["claim-uuid", "audit-dup"])
    monkeypatch.setattr(webhook_module, "uuid4", lambda: FakeUUID(next(ids)))

    with pytest.raises(IntegrityError):
        make_service(hook_db).process(
            "installation", DELIVERY, installation_payload("deleted")
        )

    assert len(hook_db.scalars(select(UserInstallationAccess)).all()) == 1
    assert hook_db.scalar(select(Repository)).is_active is True
    assert hook_db.scalars(select(Job)).all() == []


def test_generic_sqlalchemy_failure_propagates_after_rollback(
    hook_db, monkeypatch
) -> None:
    seed_installation(hook_db)
    service = make_service(hook_db)

    def explode(payload):
        raise OperationalError("SELECT 1", {}, Exception("database unavailable"))

    monkeypatch.setattr(service, "_apply_installation", explode)
    with pytest.raises(OperationalError):
        service.process("installation", DELIVERY, installation_payload())
    # Rolled back (no delivery claim persisted), access untouched, and the
    # failure was NOT converted into a WebhookValidationError.
    assert hook_db.scalars(select(Job)).all() == []
    assert len(hook_db.scalars(select(UserInstallationAccess)).all()) == 1


def test_preexisting_delivery_key_returns_duplicate_without_applying(hook_db) -> None:
    seed_installation(hook_db)
    hook_db.add(
        Job(
            id="existing-claim",
            job_kind=JOB_KIND_MARKER,
            job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
            payload={},
            status=JOB_STATUS_COMPLETED,
            available_at=datetime.now(UTC).replace(tzinfo=None),
            idempotency_key=f"github-webhook:{DELIVERY}",
        )
    )
    hook_db.commit()

    outcome = make_service(hook_db).process(
        "installation", DELIVERY, installation_payload("deleted")
    )
    assert outcome == "duplicate"
    # Lifecycle was not applied: access and active repository remain.
    assert len(hook_db.scalars(select(UserInstallationAccess)).all()) == 1
    assert hook_db.scalar(select(Repository)).is_active is True
    assert hook_db.scalars(select(AuditLog)).all() == []


def test_unrelated_claim_integrity_failure_propagates(hook_db, monkeypatch) -> None:
    seed_installation(hook_db)
    service = make_service(hook_db)

    def explode(delivery_id, event_type, payload):
        raise IntegrityError(
            "INSERT INTO jobs ...", {}, Exception("unrelated constraint")
        )

    monkeypatch.setattr(service, "_claim", explode)
    with pytest.raises(IntegrityError):
        service.process("installation", DELIVERY, installation_payload())
    # Session remains usable after rollback; nothing persisted.
    assert hook_db.scalars(select(Job)).all() == []
    assert len(hook_db.scalars(select(UserInstallationAccess)).all()) == 1


def test_validation_failure_releases_delivery_claim_for_retry(hook_db) -> None:
    service = make_service(hook_db)
    with pytest.raises(WebhookValidationError):
        service.process("installation", DELIVERY, {"action": "created"})
    assert (
        service.process("installation", DELIVERY, installation_payload()) == "processed"
    )


# --- API layer ---


@pytest.fixture
def hook_client(hook_db, hook_settings):
    application = create_app(hook_settings)
    application.dependency_overrides[get_db] = lambda: hook_db
    client = TestClient(application, raise_server_exceptions=False)
    yield client
    application.dependency_overrides.clear()


def post_webhook(
    client,
    payload,
    *,
    event="installation",
    delivery=DELIVERY,
    secret=SECRET,
    signature=None,
    headers=None,
    raw=None,
):
    body = raw if raw is not None else json.dumps(payload).encode()
    hdrs = {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": signature
        if signature is not None
        else sign(body, secret),
        "Content-Type": "application/json",
    }
    if headers:
        hdrs.update(headers)
    return client.post("/api/v1/webhooks/github", content=body, headers=hdrs)


def test_api_valid_signed_webhook_processed(hook_client) -> None:
    response = post_webhook(hook_client, installation_payload())
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "processed"
    assert response.json()["data"]["event"] == "installation"


def test_api_duplicate_delivery_returns_200_duplicate(hook_client) -> None:
    assert post_webhook(hook_client, installation_payload()).status_code == 200
    second = post_webhook(hook_client, installation_payload())
    assert second.status_code == 200
    assert second.json()["data"]["status"] == "duplicate"


def test_api_invalid_signature_rejected_401(hook_client, caplog) -> None:
    response = post_webhook(hook_client, installation_payload(), secret="wrong-secret")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "webhook_signature_invalid"
    assert SECRET not in caplog.text and "sha256=" not in caplog.text


def test_api_tampered_body_rejected(hook_client) -> None:
    body = json.dumps(installation_payload()).encode()
    response = post_webhook(hook_client, None, raw=body + b" ", signature=sign(body))
    assert response.status_code == 401


@pytest.mark.parametrize(
    "missing", ["X-GitHub-Event", "X-GitHub-Delivery", "X-Hub-Signature-256"]
)
def test_api_missing_required_headers_rejected(hook_client, missing) -> None:
    body = json.dumps(installation_payload()).encode()
    headers = {
        "X-GitHub-Event": "installation",
        "X-GitHub-Delivery": DELIVERY,
        "X-Hub-Signature-256": sign(body),
    }
    del headers[missing]
    response = hook_client.post(
        "/api/v1/webhooks/github", content=body, headers=headers
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "webhook_validation_failed"


def test_api_missing_webhook_secret_config_fails_503(hook_db, caplog) -> None:
    settings = Settings(
        APP_ENV="development",
        GITHUB_APP_WEBHOOK_SECRET="",
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )
    application = create_app(settings)
    application.dependency_overrides[get_db] = lambda: hook_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        response = post_webhook(client, installation_payload())
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "github_webhook_configuration_error"
    finally:
        application.dependency_overrides.clear()


def test_api_malformed_json_rejected_400(hook_client) -> None:
    response = post_webhook(hook_client, None, raw=b"{not json")
    assert response.status_code == 400


def test_api_non_object_json_rejected_400(hook_client) -> None:
    response = post_webhook(hook_client, None, raw=b"[1,2,3]")
    assert response.status_code == 400


def test_api_ping_and_unsupported_events_ignored_200(hook_client) -> None:
    for event in ("ping", "push"):
        response = post_webhook(
            hook_client, {"zen": "ok"}, event=event, delivery=str(uuid.uuid4())
        )
        assert response.status_code == 200
        assert response.json()["data"]["status"] == "ignored"


def test_api_no_session_cookie_required(hook_client) -> None:
    # GitHub never sends Codevanta cookies; route must not require auth/CSRF.
    response = post_webhook(hook_client, installation_payload())
    assert response.status_code == 200


def test_webhook_endpoint_is_synchronous() -> None:
    assert not inspect.iscoroutinefunction(github_webhook)


class FakeStreamRequest:
    def __init__(self, chunks):
        self._chunks = chunks
        self.consumed = 0

    async def stream(self):
        for chunk in self._chunks:
            self.consumed += 1
            yield chunk


def test_body_dependency_accepts_body_exactly_at_limit() -> None:
    body = b"a" * MAX_WEBHOOK_BODY_BYTES
    request = FakeStreamRequest([body[:1024], body[1024:]])
    result = asyncio.run(get_github_webhook_body(request))
    assert result == body
    assert verify_github_webhook_signature(result, sign(result), SECRET)


def test_body_dependency_rejects_body_over_limit_and_stops_reading() -> None:
    request = FakeStreamRequest([b"a" * MAX_WEBHOOK_BODY_BYTES, b"b", b"c", b"d"])
    with pytest.raises(WebhookValidationError):
        asyncio.run(get_github_webhook_body(request))
    # Stopped as soon as the excess was detected: later chunks never pulled.
    assert request.consumed == 2


def test_api_oversized_body_rejected_400_even_when_signed(hook_client) -> None:
    pad = b" " * (5 * 1024 * 1024)
    body = b'{"action":"created"}' + pad
    response = post_webhook(hook_client, None, raw=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "webhook_validation_failed"


def test_api_raw_body_signature_verified_byte_for_byte(hook_client) -> None:
    # Non-canonical JSON whitespace must still verify against the raw bytes.
    body = b'{  "action" : "created",  "installation" : {"id": 777, "account": {"login": "octo", "type": "Organization"}, "suspended_at": null} }'
    response = post_webhook(hook_client, None, raw=body)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "processed"
