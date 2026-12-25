import threading
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.api.v1.installations import get_current_user, get_installation_service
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
from app.core.security import encrypt_token, hash_token
from app.database.session import get_db
from app.main import create_app
from app.models.audit_log import AuditLog
from app.models.github_installation import GitHubInstallation
from app.models.github_oauth_token import GitHubOAuthToken
from app.models.job import Job
from app.models.oauth_state import OAuthState
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.github_app_service import GitHubAppService, GitHubInstallationMetadata
from app.services.github_user_service import GitHubUserService
from app.services.github_webhook_service import GitHubWebhookService
from app.services.installation_service import (
    INSTALLATION_CLAIM_JOB_TYPE,
    InstallationService,
    installation_claim_key,
)


@pytest.fixture
def inst_db() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        User.__table__,
        OAuthState.__table__,
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        GitHubOAuthToken.__table__,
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
def inst_settings(tmp_path) -> Settings:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key_path = tmp_path / "app.pem"
    key_path.write_bytes(pem)
    return Settings(
        APP_ENV="development",
        GITHUB_APP_ID="12345",
        GITHUB_APP_SLUG="codevanta-test",
        GITHUB_APP_PRIVATE_KEY_PATH=str(key_path),
        GITHUB_API_BASE_URL="https://api.github.com",
        FRONTEND_URL="http://localhost:5173",
        TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )


def make_user(db: Session, user_id: str, github_id: int, username: str) -> User:
    user = User(id=user_id, github_user_id=github_id, username=username)
    db.add(user)
    db.commit()
    return user


class FakeAppService:
    """Stand-in for GitHubAppService.get_installation (metadata fetch)."""

    def __init__(self, metadata=None, error=None):
        self.metadata = metadata or GitHubInstallationMetadata(
            installation_id=777, account_login="octo-org", account_type="Organization"
        )
        self.error = error
        self.calls: list[int] = []

    def get_installation(self, installation_id: int) -> GitHubInstallationMetadata:
        self.calls.append(installation_id)
        if self.error is not None:
            raise self.error
        return self.metadata


class FakeUserService:
    """Stand-in for GitHubUserService.verify_installation_access."""

    def __init__(self, *, allowed=None, error=None, on_verify=None):
        self.allowed = None if allowed is None else set(allowed)
        self.error = error
        self.on_verify = on_verify
        self.calls: list[tuple[str, int]] = []

    def verify_installation_access(self, user: User, installation_id: int) -> None:
        self.calls.append((user.id, installation_id))

        if self.on_verify is not None:
            self.on_verify()

        if self.error is not None:
            raise self.error

        if self.allowed is not None and installation_id not in self.allowed:
            raise InstallationSetupError()


def make_service(db, settings, fake=None, user_service=None):
    return InstallationService(
        db,
        settings,
        app_service=fake or FakeAppService(),
        user_service=user_service or FakeUserService(),
    )


# --- Setup state / initiation ---


def test_begin_setup_creates_hashed_user_bound_expiring_state(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)

    url = service.begin_setup(user)

    parsed = urlsplit(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "github.com"
    assert parsed.path == "/apps/codevanta-test/installations/new"
    raw_state = parse_qs(parsed.query)["state"][0]
    assert raw_state
    rows = inst_db.scalars(select(OAuthState)).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.state_hash == hash_token(raw_state)
    assert row.state_hash != raw_state
    assert row.user_id == user.id
    assert row.pkce_verifier_encrypted is None
    assert row.consumed_at is None
    assert row.expires_at > service._now()
    assert row.expires_at <= service._now() + timedelta(minutes=10)


def test_begin_setup_requires_valid_slug(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    bad = inst_settings.model_copy(update={"GITHUB_APP_SLUG": "bad slug/with"})

    with pytest.raises(GitHubAppConfigurationError):
        make_service(inst_db, bad).begin_setup(user)
    assert inst_db.scalars(select(OAuthState)).all() == []


def start_setup_raw_state(service, user) -> str:
    return parse_qs(urlsplit(service.begin_setup(user)).query)["state"][0]


# --- Callback service behaviour ---


def test_callback_success_persists_installation_and_owner_access(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)

    installation = service.complete_setup(
        user, raw_state=raw_state, installation_id="777", setup_action="install"
    )

    assert installation.installation_id == 777
    assert installation.account_login == "octo-org"
    assert installation.account_type == "Organization"
    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert len(access) == 1
    assert access[0].user_id == user.id
    assert access[0].installation_id == installation.id
    assert access[0].access_role == "owner"
    state_row = inst_db.scalar(select(OAuthState))
    assert state_row is not None and state_row.consumed_at is not None

    claim = inst_db.scalar(
        select(Job).where(Job.idempotency_key == installation_claim_key(777))
    )
    assert claim is not None
    assert claim.job_kind == JOB_KIND_MARKER
    assert claim.job_type == MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM
    assert claim.status == JOB_STATUS_COMPLETED
    assert claim.idempotency_key == installation_claim_key(777)
    assert claim.completed_at is not None


def test_callback_replay_of_consumed_state_rejected(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)
    service.complete_setup(
        user, raw_state=raw_state, installation_id="777", setup_action="install"
    )

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user, raw_state=raw_state, installation_id="777", setup_action="install"
        )


def test_callback_wrong_user_state_rejected(inst_db, inst_settings) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    user_b = make_user(inst_db, "user-b", 2, "bob")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user_a)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user_b, raw_state=raw_state, installation_id="777", setup_action="install"
        )
    assert inst_db.scalars(select(GitHubInstallation)).all() == []


def test_callback_expired_state_rejected(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)
    row = inst_db.scalar(select(OAuthState))
    row.expires_at = service._now() - timedelta(minutes=1)
    inst_db.commit()

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user, raw_state=raw_state, installation_id="777", setup_action="install"
        )


def test_callback_invalid_or_missing_state_rejected(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    for bad_state in ("", "not-a-real-state"):
        with pytest.raises(InstallationSetupError):
            service.complete_setup(
                user, raw_state=bad_state, installation_id="777", setup_action="install"
            )


@pytest.mark.parametrize("bad_id", ["", "abc", "0", "-1", "1.5", " 777"])
def test_callback_invalid_installation_id_rejected(
    inst_db, inst_settings, bad_id
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user, raw_state=raw_state, installation_id=bad_id, setup_action="install"
        )


@pytest.mark.parametrize("bad_action", ["", "request", "removed", "delete"])
def test_callback_unsupported_setup_action_rejected(
    inst_db, inst_settings, bad_action
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user, raw_state=raw_state, installation_id="777", setup_action=bad_action
        )


def test_callback_provider_failure_persists_nothing(
    inst_db, inst_settings, caplog
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    fake = FakeAppService(error=GitHubAppProviderError())
    service = make_service(inst_db, inst_settings, fake)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(GitHubAppProviderError):
        service.complete_setup(
            user, raw_state=raw_state, installation_id="777", setup_action="install"
        )

    assert inst_db.scalars(select(GitHubInstallation)).all() == []
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []
    assert "777" not in caplog.text or "ghs" not in caplog.text


def test_callback_rejects_metadata_for_different_installation(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    fake = FakeAppService(metadata=GitHubInstallationMetadata(999, "other", "User"))
    service = make_service(inst_db, inst_settings, fake)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(GitHubAppProviderError):
        service.complete_setup(
            user, raw_state=raw_state, installation_id="777", setup_action="install"
        )


def test_repeated_valid_callbacks_are_idempotent(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)

    first_state = start_setup_raw_state(service, user)
    first = service.complete_setup(
        user, raw_state=first_state, installation_id="777", setup_action="install"
    )
    second_state = start_setup_raw_state(service, user)
    second = service.complete_setup(
        user, raw_state=second_state, installation_id="777", setup_action="update"
    )

    assert second.id == first.id
    assert len(inst_db.scalars(select(GitHubInstallation)).all()) == 1
    assert len(inst_db.scalars(select(UserInstallationAccess)).all()) == 1


def test_callback_cannot_transfer_installation_owned_by_another_user(
    inst_db, inst_settings
) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    user_b = make_user(inst_db, "user-b", 2, "bob")
    service = make_service(inst_db, inst_settings)
    service.complete_setup(
        user_a,
        raw_state=start_setup_raw_state(service, user_a),
        installation_id="777",
        setup_action="install",
    )

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user_b,
            raw_state=start_setup_raw_state(service, user_b),
            installation_id="777",
            setup_action="install",
        )

    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert [row.user_id for row in access] == ["user-a"]


# --- C-1: provider-side installation/user verification ---


def test_callback_rejects_user_without_provider_access(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    verifier = FakeUserService(allowed=set())
    service = make_service(inst_db, inst_settings, user_service=verifier)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=raw_state,
            installation_id="777",
            setup_action="install",
        )

    assert verifier.calls == [(user.id, 777)]
    assert inst_db.scalars(select(GitHubInstallation)).all() == []
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_provider_verification_error(inst_db, inst_settings) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    verifier = FakeUserService(error=InstallationSetupError())
    service = make_service(inst_db, inst_settings, user_service=verifier)
    raw_state = start_setup_raw_state(service, user)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=raw_state,
            installation_id="777",
            setup_action="install",
        )

    assert inst_db.scalars(select(GitHubInstallation)).all() == []
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_complete_setup_uses_real_user_token_for_provider_verification(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    inst_db.add(
        GitHubOAuthToken(
            id="token-a",
            user_id=user.id,
            access_token_encrypted=encrypt_token(
                "ghu_valid", inst_settings.TOKEN_ENCRYPTION_KEY
            ),
            token_type="bearer",
            scope="read:user",
        )
    )
    inst_db.commit()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"total_count": 1, "installations": [{"id": 777}]},
        )

    verifier = GitHubUserService(
        inst_db,
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )
    service = InstallationService(
        inst_db,
        inst_settings,
        app_service=FakeAppService(),
        user_service=verifier,
    )
    installation = service.complete_setup(
        user,
        raw_state=start_setup_raw_state(service, user),
        installation_id="777",
        setup_action="install",
    )

    assert installation.installation_id == 777
    assert len(seen) == 1
    assert seen[0].headers["authorization"] == "Bearer ghu_valid"
    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert [(row.user_id, row.access_role) for row in access] == [(user.id, "owner")]


def test_user_a_cannot_claim_installation_verified_only_for_user_b(
    inst_db, inst_settings
) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    user_b = make_user(inst_db, "user-b", 2, "bob")

    class OnlyUserBVerifier:
        def verify_installation_access(self, user, installation_id):
            if user.id != user_b.id or installation_id != 777:
                raise InstallationSetupError()

    service = make_service(
        inst_db,
        inst_settings,
        user_service=OnlyUserBVerifier(),
    )
    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user_a,
            raw_state=start_setup_raw_state(service, user_a),
            installation_id="777",
            setup_action="install",
        )

    assert inst_db.scalars(select(GitHubInstallation)).all() == []
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []

    installation = service.complete_setup(
        user_b,
        raw_state=start_setup_raw_state(service, user_b),
        installation_id="777",
        setup_action="install",
    )
    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert [(row.user_id, row.installation_id) for row in access] == [
        (user_b.id, installation.id)
    ]


# --- C-2: ownerless installation claim behaviour ---


def installation_created_payload(installation_id=777, *, action="created"):
    return {
        "action": action,
        "installation": {
            "id": installation_id,
            "account": {
                "id": 55,
                "login": "octo-org",
                "type": "Organization",
            },
            "suspended_at": None,
        },
    }


def test_callback_rejects_already_suspended_installation(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    webhook = GitHubWebhookService(inst_db, inst_settings)
    webhook.process(
        "installation",
        "delivery-suspend-before-setup",
        installation_created_payload(action="suspend"),
    )

    service = make_service(inst_db, inst_settings)
    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.suspended_at is not None
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_suspension_during_provider_verification(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    webhook = GitHubWebhookService(inst_db, inst_settings)
    webhook.process(
        "installation",
        "delivery-create-before-setup",
        installation_created_payload(),
    )

    def suspend_installation():
        webhook.process(
            "installation",
            "delivery-suspend-during-setup",
            installation_created_payload(action="suspend"),
        )

    verifier = FakeUserService(on_verify=suspend_installation)
    service = make_service(inst_db, inst_settings, user_service=verifier)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.suspended_at is not None
    assert installation.lifecycle_version == 1
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_suspension_during_verification_without_local_row(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    webhook = GitHubWebhookService(inst_db, inst_settings)

    def suspend_installation():
        webhook.process(
            "installation",
            "delivery-suspend-without-local-row",
            installation_created_payload(action="suspend"),
        )

    verifier = FakeUserService(on_verify=suspend_installation)
    service = make_service(inst_db, inst_settings, user_service=verifier)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.suspended_at is not None
    assert installation.lifecycle_version == 1
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_deletion_during_provider_verification(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    webhook = GitHubWebhookService(inst_db, inst_settings)
    webhook.process(
        "installation",
        "delivery-create-before-delete-race",
        installation_created_payload(),
    )

    def delete_installation():
        webhook.process(
            "installation",
            "delivery-delete-during-setup",
            installation_created_payload(action="deleted"),
        )

    verifier = FakeUserService(on_verify=delete_installation)
    service = make_service(inst_db, inst_settings, user_service=verifier)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.deleted_at is not None
    assert installation.lifecycle_version == 1
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_deletion_during_verification_without_local_row(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    webhook = GitHubWebhookService(inst_db, inst_settings)

    def delete_installation():
        webhook.process(
            "installation",
            "delivery-delete-without-local-row",
            installation_created_payload(action="deleted"),
        )

    verifier = FakeUserService(on_verify=delete_installation)
    service = make_service(inst_db, inst_settings, user_service=verifier)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.deleted_at is not None
    assert installation.lifecycle_version == 1
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_repeated_deletion_during_verification_of_tombstone(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    webhook = GitHubWebhookService(inst_db, inst_settings)
    webhook.process(
        "installation",
        "delivery-create-before-tombstone-race",
        installation_created_payload(),
    )
    webhook.process(
        "installation",
        "delivery-first-delete-before-tombstone-race",
        installation_created_payload(action="deleted"),
    )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.deleted_at is not None
    snapshot_version = installation.lifecycle_version
    assert snapshot_version == 1

    def delete_again():
        webhook.process(
            "installation",
            "delivery-second-delete-during-setup",
            installation_created_payload(action="deleted"),
        )

    verifier = FakeUserService(on_verify=delete_again)
    service = make_service(inst_db, inst_settings, user_service=verifier)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.deleted_at is not None
    assert installation.lifecycle_version == snapshot_version + 1
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_installation_disappearing_during_verification(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    webhook = GitHubWebhookService(inst_db, inst_settings)
    webhook.process(
        "installation",
        "delivery-create-before-disappearance",
        installation_created_payload(),
    )
    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None

    def remove_installation():
        inst_db.delete(installation)
        inst_db.commit()

    verifier = FakeUserService(on_verify=remove_installation)
    service = make_service(inst_db, inst_settings, user_service=verifier)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    assert inst_db.scalars(select(GitHubInstallation)).all() == []
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_unsuspension_during_verification(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    webhook = GitHubWebhookService(inst_db, inst_settings)
    webhook.process(
        "installation",
        "delivery-suspend-before-unsuspend-race",
        installation_created_payload(action="suspend"),
    )
    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.suspended_at is not None
    snapshot_version = installation.lifecycle_version
    assert snapshot_version == 1

    def unsuspend_installation():
        webhook.process(
            "installation",
            "delivery-unsuspend-during-setup",
            installation_created_payload(action="unsuspend"),
        )

    verifier = FakeUserService(on_verify=unsuspend_installation)
    service = make_service(inst_db, inst_settings, user_service=verifier)

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.suspended_at is None
    assert installation.lifecycle_version == snapshot_version + 1
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_callback_rejects_provider_reported_suspended_installation(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": 777,
                "account": {
                    "id": 55,
                    "login": "octo-org",
                    "type": "Organization",
                },
                "suspended_at": "2026-01-01T00:00:00Z",
            },
        )

    app_service = GitHubAppService(
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )
    service = InstallationService(
        inst_db,
        inst_settings,
        app_service=app_service,
        user_service=FakeUserService(),
    )

    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user,
            raw_state=start_setup_raw_state(service, user),
            installation_id="777",
            setup_action="install",
        )

    assert inst_db.scalars(select(GitHubInstallation)).all() == []
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []


def test_webhook_ownerless_installation_is_claimed_only_after_verified_setup(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    webhook = GitHubWebhookService(inst_db, inst_settings)
    assert (
        webhook.process(
            "installation",
            "delivery-ownerless",
            installation_created_payload(),
        )
        == "processed"
    )

    installation = inst_db.scalar(select(GitHubInstallation))
    assert installation is not None
    assert installation.installation_id == 777
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []

    denied = make_service(
        inst_db,
        inst_settings,
        user_service=FakeUserService(allowed=set()),
    )
    with pytest.raises(InstallationSetupError):
        denied.complete_setup(
            user,
            raw_state=start_setup_raw_state(denied, user),
            installation_id="777",
            setup_action="install",
        )
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []

    verified = make_service(inst_db, inst_settings)
    claimed = verified.complete_setup(
        user,
        raw_state=start_setup_raw_state(verified, user),
        installation_id="777",
        setup_action="install",
    )
    assert claimed.id == installation.id
    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert [(row.user_id, row.access_role) for row in access] == [(user.id, "owner")]


def test_different_user_cannot_claim_owned_installation_even_with_provider_access(
    inst_db, inst_settings
) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    user_b = make_user(inst_db, "user-b", 2, "bob")
    service = make_service(inst_db, inst_settings)
    service.complete_setup(
        user_a,
        raw_state=start_setup_raw_state(service, user_a),
        installation_id="777",
        setup_action="install",
    )

    # Both users are allowed by the provider (for example, two organization
    # owners), but local ownership must still never be transferred.
    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user_b,
            raw_state=start_setup_raw_state(service, user_b),
            installation_id="777",
            setup_action="install",
        )

    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert [row.user_id for row in access] == [user_a.id]


@pytest.mark.parametrize(
    "owner_ids",
    [
        ("user-a", "user-b"),
        ("user-a", "user-b", "user-c"),
    ],
)
def test_multiple_access_rows_fail_closed_as_inconsistent_ownership(
    inst_db, inst_settings, owner_ids
) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    make_user(inst_db, "user-b", 2, "bob")
    make_user(inst_db, "user-c", 3, "carol")
    installation = GitHubInstallation(
        id="local-installation",
        installation_id=777,
        account_login="octo-org",
        account_type="Organization",
    )
    inst_db.add(installation)
    inst_db.flush()
    inst_db.add_all(
        [
            UserInstallationAccess(
                id=f"access-{index}",
                user_id=owner_id,
                installation_id=installation.id,
                access_role="owner",
            )
            for index, owner_id in enumerate(owner_ids)
        ]
    )
    inst_db.commit()

    verifier = FakeUserService()
    service = make_service(inst_db, inst_settings, user_service=verifier)
    with pytest.raises(InstallationSetupError):
        service.complete_setup(
            user_a,
            raw_state=start_setup_raw_state(service, user_a),
            installation_id="777",
            setup_action="install",
        )

    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert sorted(row.user_id for row in access) == sorted(owner_ids)
    assert (
        inst_db.scalar(select(Job).where(Job.job_type == INSTALLATION_CLAIM_JOB_TYPE))
        is None
    )
    assert verifier.calls == [(user_a.id, 777)]


class _StopAfterAccessLock(Exception):
    pass


class _LockRecordingSession:
    """Stops once the access-row lock is requested, recording both statements."""

    def __init__(self, installation: GitHubInstallation) -> None:
        self.installation = installation
        self.statements = []

    def scalar(self, statement):
        self.statements.append(statement)
        return self.installation

    def scalars(self, statement):
        self.statements.append(statement)
        raise _StopAfterAccessLock


def _mysql_sql(statement) -> str:
    return str(statement.compile(dialect=mysql.dialect()))


def test_setup_and_deletion_lock_installation_then_access_rows(
    inst_settings,
) -> None:
    installation = GitHubInstallation(
        id="local-installation",
        installation_id=777,
        account_login="octo-org",
        account_type="Organization",
    )
    user = User(id="user-a", github_user_id=1, username="alice")

    setup_db = _LockRecordingSession(installation)
    setup_service = InstallationService(
        setup_db,
        inst_settings,
        app_service=FakeAppService(),
        user_service=FakeUserService(),
    )
    with pytest.raises(_StopAfterAccessLock):
        setup_service._persist_installation(user, FakeAppService().metadata)

    setup_installation_lock, setup_access_lock = setup_db.statements
    assert "FROM github_installations" in _mysql_sql(setup_installation_lock)
    assert "FOR UPDATE" in _mysql_sql(setup_installation_lock)
    assert "FROM user_installation_access" in _mysql_sql(setup_access_lock)
    assert "FOR UPDATE" in _mysql_sql(setup_access_lock)

    delete_db = _LockRecordingSession(installation)
    with pytest.raises(_StopAfterAccessLock):
        GitHubWebhookService(delete_db, inst_settings)._deactivate_installation(
            777, remove_access=True
        )

    delete_installation_lock, delete_access_lock = delete_db.statements
    assert "FROM github_installations" in _mysql_sql(delete_installation_lock)
    assert "FOR UPDATE" in _mysql_sql(delete_installation_lock)
    assert "FROM user_installation_access" in _mysql_sql(delete_access_lock)
    assert "FOR UPDATE" in _mysql_sql(delete_access_lock)


def test_previously_deleted_installation_can_be_reclaimed(
    inst_db, inst_settings
) -> None:
    user = make_user(inst_db, "user-a", 1, "alice")
    service = make_service(inst_db, inst_settings)
    service.complete_setup(
        user,
        raw_state=start_setup_raw_state(service, user),
        installation_id="777",
        setup_action="install",
    )
    local = inst_db.scalar(select(GitHubInstallation))
    assert (
        inst_db.scalar(
            select(Job).where(Job.idempotency_key == installation_claim_key(777))
        )
        is not None
    )

    webhook = GitHubWebhookService(inst_db, inst_settings)
    assert (
        webhook.process(
            "installation",
            "delivery-deleted",
            installation_created_payload(action="deleted"),
        )
        == "processed"
    )
    inst_db.refresh(local)
    assert local is not None
    assert local.deleted_at is not None
    assert local.lifecycle_version == 1
    deleted_version = local.lifecycle_version
    assert inst_db.scalars(select(UserInstallationAccess)).all() == []
    assert (
        inst_db.scalar(
            select(Job).where(Job.idempotency_key == installation_claim_key(777))
        )
        is None
    )

    reclaimed = service.complete_setup(
        user,
        raw_state=start_setup_raw_state(service, user),
        installation_id="777",
        setup_action="install",
    )
    inst_db.refresh(reclaimed)
    assert reclaimed.id == local.id
    assert reclaimed.deleted_at is None
    assert reclaimed.reinstalled_at is not None
    assert reclaimed.lifecycle_version == deleted_version + 1
    access = inst_db.scalars(select(UserInstallationAccess)).all()
    assert [(row.user_id, row.access_role) for row in access] == [(user.id, "owner")]


def test_concurrent_owner_claims_create_exactly_one_owner(
    tmp_path, inst_settings
) -> None:
    db_path = tmp_path / "concurrent-claims.sqlite3"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 10},
        poolclass=NullPool,
    )
    for table in (
        User.__table__,
        OAuthState.__table__,
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        GitHubOAuthToken.__table__,
        Repository.__table__,
        Job.__table__,
        AuditLog.__table__,
    ):
        table.create(engine)

    seed = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        user_a = make_user(seed, "user-a", 1, "alice")
        user_b = make_user(seed, "user-b", 2, "bob")
        seed_service = InstallationService(
            seed,
            inst_settings,
            app_service=FakeAppService(),
            user_service=FakeUserService(),
        )
        state_a = start_setup_raw_state(seed_service, user_a)
        state_b = start_setup_raw_state(seed_service, user_b)
    finally:
        seed.close()

    barrier = threading.Barrier(2)
    results: list[tuple[str, str]] = []

    def worker(user_id: str, raw_state: str) -> None:
        session = sessionmaker(bind=engine, expire_on_commit=False)()
        try:
            barrier.wait(timeout=10)
            service = InstallationService(
                session,
                inst_settings,
                app_service=FakeAppService(),
                user_service=FakeUserService(),
            )
            user = session.get(User, user_id)
            installation = service.complete_setup(
                user,
                raw_state=raw_state,
                installation_id="777",
                setup_action="install",
            )
            results.append(("ok", installation.id))
        except Exception as exc:  # noqa: BLE001 - assertion inspects the result
            results.append(("error", type(exc).__name__))
        finally:
            session.close()

    threads = [
        threading.Thread(target=worker, args=("user-a", state_a)),
        threading.Thread(target=worker, args=("user-b", state_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert all(not thread.is_alive() for thread in threads)

    verify = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        access = verify.scalars(select(UserInstallationAccess)).all()
        installations = verify.scalars(select(GitHubInstallation)).all()
        claims = verify.scalars(
            select(Job).where(Job.idempotency_key == installation_claim_key(777))
        ).all()
        assert len(installations) == 1
        assert len(access) == 1
        assert access[0].access_role == "owner"
        assert len(claims) == 1
        assert sum(1 for status, _ in results if status == "ok") == 1
    finally:
        verify.close()
        engine.dispose()


# --- Ownership-enforced reads ---


def test_list_and_get_installations_are_owner_scoped(inst_db, inst_settings) -> None:
    user_a = make_user(inst_db, "user-a", 1, "alice")
    user_b = make_user(inst_db, "user-b", 2, "bob")
    service = make_service(inst_db, inst_settings)
    service.complete_setup(
        user_a,
        raw_state=start_setup_raw_state(service, user_a),
        installation_id="777",
        setup_action="install",
    )

    mine = service.list_installations(user_a)
    assert [(row.installation_id, role) for row, role in mine] == [(777, "owner")]
    assert service.list_installations(user_b) == []
    assert service.get_installation_for_user(user_a, 777).installation_id == 777
    with pytest.raises(NotFoundError):
        service.get_installation_for_user(user_b, 777)
    with pytest.raises(NotFoundError):
        service.get_installation_for_user(user_a, 31337)


# --- GitHubAppService.get_installation (mocked HTTP, real signing) ---


def test_get_installation_validates_response_and_uses_app_jwt(inst_settings) -> None:
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "id": 777,
                "account": {"id": 55, "login": "octo-org", "type": "Organization"},
                "suspended_at": None,
            },
        )

    service = GitHubAppService(
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )
    metadata = service.get_installation(777)
    assert metadata == GitHubInstallationMetadata(777, "octo-org", "Organization")
    assert seen[0].url.path == "/app/installations/777"
    assert seen[0].headers["authorization"].startswith("Bearer ")
    assert len(seen[0].headers["authorization"].split(".")) == 3


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"id": "777", "account": {"login": "x", "type": "User"}},
        {"id": 888, "account": {"login": "x", "type": "User"}},
        {"id": 777, "account": {"login": "", "type": "User"}},
        {"id": 777, "account": {"login": "x"}},
    ],
)
def test_get_installation_rejects_invalid_provider_payloads(
    inst_settings, payload
) -> None:
    service = GitHubAppService(
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )
    with pytest.raises(GitHubAppProviderError):
        service.get_installation(777)


def test_get_installation_reports_suspension_as_setup_error(inst_settings) -> None:
    service = GitHubAppService(
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    json={
                        "id": 777,
                        "account": {"login": "x", "type": "User"},
                        "suspended_at": "2030-01-01T00:00:00Z",
                    },
                )
            ),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )
    with pytest.raises(InstallationSetupError) as error:
        service.get_installation(777)
    assert error.value.status_code == 400
    assert error.value.code == "installation_setup_invalid"


def test_get_installation_http_error_is_safe(inst_settings, caplog) -> None:
    def handler(request):
        return httpx.Response(404, text=f"nope {request.headers['authorization']}")

    service = GitHubAppService(
        inst_settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )
    with pytest.raises(GitHubAppProviderError) as exc:
        service.get_installation(777)
    assert "Bearer" not in str(exc.value)
    assert "Bearer" not in caplog.text


# --- API layer ---


@pytest.fixture
def inst_app(inst_db, inst_settings):
    application = create_app(inst_settings)
    fake = FakeAppService()
    service = InstallationService(
        inst_db,
        inst_settings,
        app_service=fake,
        user_service=FakeUserService(),
    )
    users = {
        "a": make_user(inst_db, "user-a", 1, "alice"),
        "b": make_user(inst_db, "user-b", 2, "bob"),
    }
    application.dependency_overrides[get_db] = lambda: inst_db
    application.dependency_overrides[get_installation_service] = lambda: service
    state = {"current": users["a"]}
    application.dependency_overrides[get_current_user] = lambda: state["current"]
    yield application, service, users, state, fake
    application.dependency_overrides.clear()


@pytest.fixture
def inst_client(inst_app):
    application, *_ = inst_app
    return TestClient(application, raise_server_exceptions=False)


def test_api_initiate_redirects_to_github_with_state(inst_client, inst_app) -> None:
    _, service, users, _, _ = inst_app
    response = inst_client.get(
        "/api/v1/installations/github/install", follow_redirects=False
    )
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(
        "https://github.com/apps/codevanta-test/installations/new?state="
    )
    raw_state = parse_qs(urlsplit(location).query)["state"][0]
    row = service.db.scalar(select(OAuthState))
    assert row.state_hash == hash_token(raw_state)
    assert row.user_id == users["a"].id


def test_api_setup_then_list_and_detail_happy_path(inst_client, inst_app) -> None:
    _, service, users, _, _ = inst_app
    raw_state = start_setup_raw_state(service, users["a"])

    callback = inst_client.get(
        "/api/v1/installations/github/setup",
        params={
            "installation_id": "777",
            "setup_action": "install",
            "state": raw_state,
        },
        follow_redirects=False,
    )
    assert callback.status_code == 303
    assert callback.headers["location"] == (
        "http://localhost:5173?github_app=connected"
    )

    listing = inst_client.get("/api/v1/installations")
    assert listing.status_code == 200
    assert [item["installation_id"] for item in listing.json()["data"]] == [777]
    assert listing.json()["data"][0]["access_role"] == "owner"

    detail = inst_client.get("/api/v1/installations/777")
    assert detail.status_code == 200
    assert detail.json()["data"]["account_type"] == "Organization"
    assert detail.json()["data"]["access_role"] == "owner"


def test_api_setup_claims_webhook_created_ownerless_installation(
    inst_client, inst_app
) -> None:
    _, service, users, _, _ = inst_app
    webhook = GitHubWebhookService(service.db, service.settings)
    assert (
        webhook.process(
            "installation",
            "delivery-api-ownerless",
            installation_created_payload(),
        )
        == "processed"
    )
    assert service.db.scalars(select(UserInstallationAccess)).all() == []

    raw_state = start_setup_raw_state(service, users["a"])
    callback = inst_client.get(
        "/api/v1/installations/github/setup",
        params={
            "installation_id": "777",
            "setup_action": "install",
            "state": raw_state,
        },
        follow_redirects=False,
    )

    assert callback.status_code == 303
    assert callback.headers["location"] == (
        "http://localhost:5173?github_app=connected"
    )

    access = service.db.scalars(select(UserInstallationAccess)).all()
    assert len(access) == 1
    assert access[0].user_id == users["a"].id
    assert access[0].access_role == "owner"


def test_api_empty_list_for_user_without_installations(inst_client) -> None:
    response = inst_client.get("/api/v1/installations")
    assert response.status_code == 200
    assert response.json()["data"] == []


def test_api_cross_user_access_returns_404(inst_client, inst_app) -> None:
    _, service, users, state, _ = inst_app
    service.complete_setup(
        users["a"],
        raw_state=start_setup_raw_state(service, users["a"]),
        installation_id="777",
        setup_action="install",
    )
    state["current"] = users["b"]

    detail = inst_client.get("/api/v1/installations/777")
    assert detail.status_code == 404
    assert detail.json()["error"]["code"] == "not_found"
    listing = inst_client.get("/api/v1/installations")
    assert listing.json()["data"] == []


def test_api_unknown_installation_id_returns_404(inst_client) -> None:
    response = inst_client.get("/api/v1/installations/424242")
    assert response.status_code == 404


def test_api_setup_rejects_bad_state_and_action(inst_client, inst_app) -> None:
    _, service, users, _, _ = inst_app
    bad_state = inst_client.get(
        "/api/v1/installations/github/setup",
        params={"installation_id": "777", "setup_action": "install", "state": "wrong"},
    )
    assert bad_state.status_code == 400
    assert bad_state.json()["error"]["code"] == "installation_setup_invalid"

    raw_state = start_setup_raw_state(service, users["a"])
    bad_action = inst_client.get(
        "/api/v1/installations/github/setup",
        params={
            "installation_id": "777",
            "setup_action": "uninstall",
            "state": raw_state,
        },
    )
    assert bad_action.status_code == 400


def test_api_unauthenticated_requests_rejected(inst_db, inst_settings) -> None:
    application = create_app(inst_settings)
    application.dependency_overrides[get_db] = lambda: inst_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        for url in (
            "/api/v1/installations",
            "/api/v1/installations/777",
            "/api/v1/installations/github/install",
        ):
            response = client.get(url, follow_redirects=False)
            assert response.status_code == 401, url
            assert response.json()["error"]["code"] == "unauthorized"
    finally:
        application.dependency_overrides.clear()
