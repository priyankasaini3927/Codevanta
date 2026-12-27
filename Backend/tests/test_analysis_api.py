"""Focused tests for the authenticated analysis-run enqueue endpoint (M7)."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.api.v1 import analysis as analysis_api
from app.api.v1.analysis import (
    build_analysis_run_idempotency_key,
    get_analysis_run_max_attempts,
)
from app.core.security import generate_csrf_token
from app.database.session import get_db
from app.main import create_app
from app.models.analysis_run import AnalysisRun
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.models.user_session import UserSession
from app.schemas.analysis import canonical_json
from app.schemas.job import AnalysisRunPayload
from app.services.auth_service import AuthService
from app.services.code_analysis_service import CodeAnalysisService
from app.services.job_enqueue_service import (
    MAX_IDEMPOTENCY_KEY_LENGTH,
    enqueue_executable_job,
)
from app.worker.analysis_run_handler import (
    AnalysisRunHandler,
    validate_analysis_run_payload,
)
from app.worker.bootstrap import build_worker_registry
from app.worker.discovery import discover_executable_jobs
from app.worker.repo_snapshot_sync_handler import RepoSnapshotSyncHandler

USER_ID = "11111111-1111-4111-8111-111111111111"
OTHER_USER_ID = "22222222-2222-4222-8222-222222222222"
INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REPO_ID = "33333333-3333-4333-8333-333333333333"
UNKNOWN_REPO_ID = "44444444-4444-4444-8444-444444444444"
MISSING_INSTALL_REPO_ID = "55555555-5555-4555-8555-555555555555"
MISSING_INSTALLATION_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
COMMIT_SHA = "a" * 40
UPPERCASE_SHA = "A" * 40
SHA256 = "b" * 64
UPPERCASE_SHA256 = "B" * 64
UPPERCASE_UUID = "33333333-3333-4333-8333-33333333333A"
SECRET_LIKE_VALUE = "ghp_abcdefghijklmnopqrstuvwxyz123456"
URL = "/api/v1/analysis/runs"


@pytest.fixture
def api_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _disable_pysqlite_implicit_begin(dbapi_connection, _connection_record):
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _emit_explicit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    for table in (
        User.__table__,
        UserSession.__table__,
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        Repository.__table__,
        Job.__table__,
        AnalysisRun.__table__,
    ):
        table.create(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def api_db(api_engine) -> Session:
    session = sessionmaker(
        bind=api_engine,
        autoflush=False,
        expire_on_commit=False,
    )()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def api_settings(test_settings):
    return test_settings.model_copy(
        update={"TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode("utf-8")}
    )


@pytest.fixture
def api_state(api_db):
    user = User(id=USER_ID, github_user_id=1, username="alice")
    other_user = User(id=OTHER_USER_ID, github_user_id=2, username="bob")
    installation = GitHubInstallation(
        id=INSTALLATION_ID,
        installation_id=777,
        account_login="octo",
        account_type="Organization",
    )
    access = UserInstallationAccess(
        id="access-1",
        user_id=USER_ID,
        installation_id=INSTALLATION_ID,
        access_role="owner",
    )
    repository = Repository(
        id=REPO_ID,
        installation_id=INSTALLATION_ID,
        github_repo_id=5001,
        name="demo",
        full_name="octo/demo",
        repo_url="https://github.com/octo/demo",
        default_branch="main",
    )
    api_db.add_all([user, other_user, installation, access, repository])
    api_db.commit()
    return {
        "user": user,
        "current": user,
        "other": other_user,
        "installation": installation,
    }


@pytest.fixture
def api_app(api_db, api_settings, api_state):
    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db
    application.dependency_overrides[get_current_user] = lambda: api_state["current"]
    application.dependency_overrides[get_analysis_run_max_attempts] = lambda: 3
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
def api_client(api_app) -> TestClient:
    return TestClient(api_app, raise_server_exceptions=False)


def _body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "repository_id": REPO_ID,
        "commit_sha": UPPERCASE_SHA,
    }
    body.update(overrides)
    return body


def _job_rows(api_db: Session) -> list[Job]:
    return list(api_db.scalars(select(Job)).all())


def _analysis_run_rows(api_db: Session) -> list[AnalysisRun]:
    return list(api_db.scalars(select(AnalysisRun)).all())


def test_enqueue_analysis_run_succeeds_and_persists_queued_job(
    api_client, api_db
) -> None:
    response = api_client.post(URL, json=_body())

    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["success"] is True
    assert envelope["error"] is None
    data = envelope["data"]
    assert set(data) == {
        "job_id",
        "job_kind",
        "job_type",
        "repository_id",
        "commit_sha",
        "status",
        "attempts",
        "max_attempts",
        "available_at",
        "created_at",
        "updated_at",
    }
    rows = _job_rows(api_db)
    assert len(rows) == 1
    job = rows[0]
    assert data["job_id"] == job.id
    assert data["job_kind"] == "executable"
    assert data["job_type"] == "analysis_run"
    assert data["repository_id"] == REPO_ID
    assert data["commit_sha"] == COMMIT_SHA
    assert data["status"] == "queued"
    assert data["attempts"] == 0
    assert data["max_attempts"] == 3
    assert datetime.fromisoformat(data["available_at"]).tzinfo is None
    assert datetime.fromisoformat(data["created_at"]).tzinfo is None
    assert datetime.fromisoformat(data["updated_at"]).tzinfo is None
    assert job.payload == {
        "repository_id": REPO_ID,
        "user_id": USER_ID,
        "commit_sha": COMMIT_SHA,
    }
    assert job.idempotency_key == build_analysis_run_idempotency_key(
        user_id=USER_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
    )
    assert job.status == "queued"
    assert job.attempts == 0
    assert job.max_attempts == 3


@pytest.mark.parametrize(
    ("commit_sha", "expected"),
    [
        (COMMIT_SHA, COMMIT_SHA),
        (UPPERCASE_SHA, COMMIT_SHA),
        (SHA256, SHA256),
        (UPPERCASE_SHA256, SHA256),
    ],
)
def test_canonical_40_and_64_hex_sha_are_normalized(
    api_client, api_db, commit_sha, expected
) -> None:
    response = api_client.post(URL, json=_body(commit_sha=commit_sha))

    assert response.status_code == 200, response.text
    assert response.json()["data"]["commit_sha"] == expected
    assert _job_rows(api_db)[0].payload["commit_sha"] == expected


def test_unauthenticated_request_is_rejected(
    api_db, api_settings, api_state, monkeypatch
) -> None:
    def _forbid(*args, **kwargs):
        pytest.fail("Enqueue or GitHub call attempted without authentication")

    monkeypatch.setattr(analysis_api, "enqueue_analysis_run_service", _forbid)
    monkeypatch.setattr(httpx.Client, "send", _forbid)
    monkeypatch.setattr(httpx.AsyncClient, "send", _forbid)

    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        response = client.post(URL, json=_body(user_id=OTHER_USER_ID))
    finally:
        application.dependency_overrides.clear()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert _job_rows(api_db) == []


@pytest.mark.parametrize(
    "session_state",
    ["missing", "invalid", "expired", "revoked"],
)
def test_real_session_authentication_rejections_do_not_enqueue(
    api_db, api_settings, api_state, monkeypatch, session_state
) -> None:
    def _forbid(*args, **kwargs):
        pytest.fail("Enqueue or GitHub call attempted without valid auth")

    monkeypatch.setattr(analysis_api, "enqueue_analysis_run_service", _forbid)
    monkeypatch.setattr(httpx.Client, "send", _forbid)
    monkeypatch.setattr(httpx.AsyncClient, "send", _forbid)

    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        service = AuthService(db=api_db, settings=api_settings)
        raw_token = service._create_session(api_state["user"])
        cookie_value = raw_token
        headers: dict[str, str] = {}

        if session_state == "missing":
            cookie_value = None
        elif session_state == "invalid":
            cookie_value = "not-a-real-session-token"
        elif session_state == "expired":
            stored = api_db.scalar(
                select(UserSession).where(UserSession.user_id == api_state["user"].id)
            )
            assert stored is not None
            stored.expires_at = service._now() - timedelta(seconds=1)
            api_db.commit()
        elif session_state == "revoked":
            service.logout(raw_token)

        if cookie_value is not None:
            client.cookies.set(api_settings.SESSION_COOKIE_NAME, cookie_value)
            # Provide matching CSRF so the request reaches session validation and
            # the rejection is 401 (not 403) for the invalid/expired/revoked cases.
            csrf = generate_csrf_token(cookie_value, api_settings.TOKEN_ENCRYPTION_KEY)
            client.cookies.set(api_settings.CSRF_COOKIE_NAME, csrf)
            headers["X-CSRF-Token"] = csrf

        response = client.post(URL, json=_body(), headers=headers)
    finally:
        application.dependency_overrides.clear()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert _job_rows(api_db) == []


def test_csrf_is_enforced_when_session_cookie_is_present(
    api_client, api_db, api_settings, monkeypatch
) -> None:
    def _forbid(*args, **kwargs):
        pytest.fail("GitHub call attempted during DB-only authorization")

    real_enqueue = analysis_api.enqueue_analysis_run_service
    reject_enqueue = True

    def _guard_enqueue(*args, **kwargs):
        if reject_enqueue:
            pytest.fail("Enqueue attempted after CSRF rejection")
        return real_enqueue(*args, **kwargs)

    monkeypatch.setattr(analysis_api, "enqueue_analysis_run_service", _guard_enqueue)
    monkeypatch.setattr(httpx.Client, "send", _forbid)
    monkeypatch.setattr(httpx.AsyncClient, "send", _forbid)

    session_token = "session-for-csrf"
    api_client.cookies.set(api_settings.SESSION_COOKIE_NAME, session_token)
    rejected = api_client.post(URL, json=_body())
    assert rejected.status_code == 403
    assert rejected.json()["error"]["code"] == "csrf_validation_failed"
    assert _job_rows(api_db) == []

    reject_enqueue = False
    csrf = generate_csrf_token(session_token, api_settings.TOKEN_ENCRYPTION_KEY)
    api_client.cookies.set(api_settings.CSRF_COOKIE_NAME, csrf)
    accepted = api_client.post(URL, json=_body(), headers={"X-CSRF-Token": csrf})
    assert accepted.status_code == 200, accepted.text


def test_repository_ownership_rejection(
    api_client, api_db, api_state, monkeypatch
) -> None:
    calls = {"count": 0}
    real_enqueue = analysis_api.enqueue_analysis_run_service

    def _counting_enqueue(*args, **kwargs):
        calls["count"] += 1
        return real_enqueue(*args, **kwargs)

    monkeypatch.setattr(analysis_api, "enqueue_analysis_run_service", _counting_enqueue)
    monkeypatch.setattr(
        httpx.Client,
        "send",
        lambda *args, **kwargs: pytest.fail("GitHub HTTP call attempted"),
    )
    monkeypatch.setattr(
        httpx.AsyncClient,
        "send",
        lambda *args, **kwargs: pytest.fail("GitHub HTTP call attempted"),
    )

    api_state["current"] = api_state["other"]

    denied = api_client.post(URL, json=_body())
    unknown = api_client.post(URL, json=_body(repository_id=UNKNOWN_REPO_ID))

    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "not_found"
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "not_found"
    assert denied.json() == unknown.json()
    assert calls["count"] == 0
    assert _job_rows(api_db) == []


@pytest.mark.parametrize("lifecycle_field", ["deleted_at", "suspended_at"])
def test_inactive_installation_rejection(
    api_client, api_db, api_state, lifecycle_field, monkeypatch
) -> None:
    monkeypatch.setattr(
        analysis_api,
        "enqueue_analysis_run_service",
        lambda *args, **kwargs: pytest.fail("Enqueue attempted for inactive install"),
    )
    monkeypatch.setattr(
        httpx.Client,
        "send",
        lambda *args, **kwargs: pytest.fail("GitHub HTTP call attempted"),
    )
    monkeypatch.setattr(
        httpx.AsyncClient,
        "send",
        lambda *args, **kwargs: pytest.fail("GitHub HTTP call attempted"),
    )
    setattr(api_state["installation"], lifecycle_field, datetime(2026, 12, 26, 10, 0))
    api_db.commit()

    response = api_client.post(URL, json=_body())

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert _job_rows(api_db) == []


def test_missing_installation_association_is_rejected_without_enqueue(
    api_client, api_db, api_state, monkeypatch
) -> None:
    api_db.add(
        Repository(
            id=MISSING_INSTALL_REPO_ID,
            installation_id=MISSING_INSTALLATION_ID,
            github_repo_id=5099,
            name="orphan",
            full_name="octo/orphan",
            repo_url="https://github.com/octo/orphan",
            default_branch="main",
        )
    )
    api_db.add(
        UserInstallationAccess(
            id="access-orphan",
            user_id=api_state["user"].id,
            installation_id=MISSING_INSTALLATION_ID,
            access_role="owner",
        )
    )
    api_db.commit()

    monkeypatch.setattr(
        analysis_api,
        "enqueue_analysis_run_service",
        lambda *args, **kwargs: pytest.fail("Enqueue attempted for missing install"),
    )
    monkeypatch.setattr(
        httpx.Client,
        "send",
        lambda *args, **kwargs: pytest.fail("GitHub HTTP call attempted"),
    )
    monkeypatch.setattr(
        httpx.AsyncClient,
        "send",
        lambda *args, **kwargs: pytest.fail("GitHub HTTP call attempted"),
    )

    response = api_client.post(URL, json=_body(repository_id=MISSING_INSTALL_REPO_ID))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert _job_rows(api_db) == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_body(user_id=USER_ID), id="extra_user_id"),
        pytest.param(_body(token=SECRET_LIKE_VALUE), id="extra_secret_token"),
        pytest.param(
            _body(idempotency_key="analysis-run:1"), id="extra_idempotency_key"
        ),
        pytest.param(_body(trigger_type="manual"), id="extra_trigger_type"),
        pytest.param(_body(commit_sha="main"), id="branch_ref"),
        pytest.param(_body(commit_sha="refs/heads/main"), id="ref_path"),
        pytest.param(_body(commit_sha="HEAD"), id="floating_ref"),
        pytest.param(_body(commit_sha="a" * 39), id="short_sha1"),
        pytest.param(_body(commit_sha="a" * 41), id="long_sha1"),
        pytest.param(_body(commit_sha="b" * 63), id="short_sha256"),
        pytest.param(_body(commit_sha="b" * 65), id="long_sha256"),
        pytest.param(_body(commit_sha="g" * 40), id="non_hex_sha1"),
        pytest.param(_body(commit_sha="G" * 64), id="non_hex_sha256"),
        pytest.param(_body(commit_sha="a" * 39 + "\n"), id="sha_with_whitespace"),
        pytest.param(_body(commit_sha=123), id="integer_sha"),
        pytest.param(_body(commit_sha=True), id="bool_sha"),
        pytest.param(_body(commit_sha=["a" * 40]), id="list_sha"),
        pytest.param(_body(commit_sha=None), id="null_sha"),
        pytest.param({"commit_sha": UPPERCASE_SHA}, id="missing_repository_id"),
        pytest.param({"repository_id": REPO_ID}, id="missing_commit_sha"),
        pytest.param({}, id="empty_body"),
        pytest.param(
            _body(repository_id="11111111111141118111111111111111"),
            id="non_canonical_uuid",
        ),
        pytest.param(_body(repository_id=UPPERCASE_UUID), id="uppercase_uuid"),
        pytest.param(_body(repository_id="not-a-uuid"), id="invalid_uuid"),
        pytest.param(_body(repository_id=""), id="empty_repository_id"),
        pytest.param(_body(repository_id=None), id="null_repository_id"),
        pytest.param(_body(repository_id=123), id="integer_repository_id"),
        pytest.param(_body(repository_id=True), id="bool_repository_id"),
        pytest.param(_body(repository_id=1.5), id="float_repository_id"),
    ],
)
def test_invalid_request_and_sha_rejection(api_client, api_db, body) -> None:
    response = api_client.post(URL, json=body)

    assert response.status_code == 422, response.text
    envelope = response.json()
    assert envelope["success"] is False
    assert envelope["data"] is None
    assert envelope["error"]["code"] == "validation_error"
    assert envelope["error"]["message"] == "Request validation failed."
    details = envelope["error"]["details"]
    assert isinstance(details, list) and details
    assert all(set(detail) == {"field", "message", "type"} for detail in details)
    assert SECRET_LIKE_VALUE not in response.text
    assert _job_rows(api_db) == []


@pytest.mark.parametrize(
    "raw_body",
    [
        pytest.param(b"{not valid json", id="malformed_json"),
        pytest.param(b"", id="empty_payload"),
        pytest.param(b"[]", id="json_array"),
        pytest.param(b"null", id="json_null"),
        pytest.param(b"42", id="json_number"),
        pytest.param(b'"a string"', id="json_string"),
    ],
)
def test_malformed_json_and_non_object_payloads_are_rejected(
    api_client, api_db, raw_body
) -> None:
    response = api_client.post(
        URL,
        content=raw_body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422, response.text
    envelope = response.json()
    assert envelope["success"] is False
    assert envelope["data"] is None
    assert envelope["error"]["code"] == "validation_error"
    assert isinstance(envelope["error"]["details"], list)
    assert _job_rows(api_db) == []


def test_no_analysis_execution_or_github_calls_during_enqueue(
    api_client, api_db, monkeypatch
) -> None:
    def _forbid(*args, **kwargs):
        pytest.fail("Direct analysis execution or GitHub HTTP call attempted")

    monkeypatch.setattr(httpx.Client, "send", _forbid)
    monkeypatch.setattr(httpx.AsyncClient, "send", _forbid)
    monkeypatch.setattr(CodeAnalysisService, "analyze", _forbid)
    monkeypatch.setattr(AnalysisRunHandler, "run", _forbid)
    monkeypatch.setattr(RepoSnapshotSyncHandler, "run", _forbid)

    response = api_client.post(URL, json=_body())

    assert response.status_code == 200, response.text
    jobs = _job_rows(api_db)
    assert len(jobs) == 1
    assert jobs[0].job_type == "analysis_run"
    assert jobs[0].status == "queued"
    assert jobs[0].payload["user_id"] == USER_ID
    assert jobs[0].payload["user_id"] != OTHER_USER_ID


def test_repeated_equivalent_requests_resolve_to_one_job(api_client, api_db) -> None:
    first = api_client.post(URL, json=_body(commit_sha=UPPERCASE_SHA))
    second = api_client.post(URL, json=_body(commit_sha=COMMIT_SHA))

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["data"]["job_id"] == second.json()["data"]["job_id"]
    assert len(_job_rows(api_db)) == 1


# --- M8: deterministic idempotency ---


def test_idempotency_key_is_stable_lowercase_and_bounded() -> None:
    expected_digest = hashlib.sha256(
        canonical_json([USER_ID, REPO_ID, COMMIT_SHA]).encode("utf-8")
    ).hexdigest()
    expected = f"analysis-run:{expected_digest}"

    first = build_analysis_run_idempotency_key(
        user_id=USER_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
    )
    second = build_analysis_run_idempotency_key(
        user_id=USER_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
    )

    assert first == second == expected
    assert first == first.lower()
    assert 1 <= len(first) <= MAX_IDEMPOTENCY_KEY_LENGTH
    assert first.startswith("analysis-run:")


@pytest.mark.parametrize(
    ("user_id", "repository_id", "commit_sha"),
    [
        (OTHER_USER_ID, REPO_ID, COMMIT_SHA),
        (USER_ID, UNKNOWN_REPO_ID, COMMIT_SHA),
        (USER_ID, REPO_ID, SHA256),
        (USER_ID, REPO_ID, "c" * 40),
    ],
)
def test_idempotency_key_differs_for_each_identity_field(
    user_id, repository_id, commit_sha
) -> None:
    baseline = build_analysis_run_idempotency_key(
        user_id=USER_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
    )
    candidate = build_analysis_run_idempotency_key(
        user_id=user_id,
        repository_id=repository_id,
        commit_sha=commit_sha,
    )

    assert candidate != baseline


def test_repeated_identical_api_requests_return_same_persisted_job(
    api_client, api_db, api_engine
) -> None:
    first = api_client.post(URL, json=_body())
    second = api_client.post(URL, json=_body())

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json() == second.json()

    # Read from an independent session to prove the endpoint committed.
    with sessionmaker(bind=api_engine, expire_on_commit=False)() as fresh:
        jobs = list(fresh.scalars(select(Job)).all())
    assert len(jobs) == 1
    assert jobs[0].id == first.json()["data"]["job_id"]
    assert jobs[0].idempotency_key == build_analysis_run_idempotency_key(
        user_id=USER_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
    )


def test_key_and_job_are_stable_across_application_restarts(
    api_db, api_settings, api_state
) -> None:
    def _client_for_restart() -> TestClient:
        application = create_app(api_settings)
        application.dependency_overrides[get_db] = lambda: api_db
        application.dependency_overrides[get_current_user] = lambda: api_state[
            "current"
        ]
        return TestClient(application, raise_server_exceptions=False)

    first_client = _client_for_restart()
    try:
        first = first_client.post(URL, json=_body(commit_sha=UPPERCASE_SHA))
    finally:
        first_client.close()
    second_client = _client_for_restart()
    try:
        second = second_client.post(URL, json=_body(commit_sha=COMMIT_SHA))
    finally:
        second_client.close()

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["data"]["job_id"] == second.json()["data"]["job_id"]
    assert len(_job_rows(api_db)) == 1


def test_different_identities_enqueue_independently(
    api_client, api_db, api_state
) -> None:
    api_db.add_all(
        [
            UserInstallationAccess(
                id="access-2",
                user_id=OTHER_USER_ID,
                installation_id=INSTALLATION_ID,
                access_role="owner",
            ),
            Repository(
                id=UNKNOWN_REPO_ID,
                installation_id=INSTALLATION_ID,
                github_repo_id=5002,
                name="second",
                full_name="octo/second",
                repo_url="https://github.com/octo/second",
                default_branch="main",
            ),
        ]
    )
    api_db.commit()

    baseline = api_client.post(URL, json=_body())
    api_state["current"] = api_state["other"]
    other_user = api_client.post(URL, json=_body())
    api_state["current"] = api_state["user"]
    other_repo = api_client.post(URL, json=_body(repository_id=UNKNOWN_REPO_ID))
    other_sha = api_client.post(URL, json=_body(commit_sha=SHA256))

    for response in (baseline, other_user, other_repo, other_sha):
        assert response.status_code == 200, response.text
    job_ids = [
        response.json()["data"]["job_id"]
        for response in (
            baseline,
            other_user,
            other_repo,
            other_sha,
        )
    ]
    assert len(set(job_ids)) == 4

    jobs = _job_rows(api_db)
    assert len(jobs) == 4
    assert {job.idempotency_key for job in jobs} == {
        build_analysis_run_idempotency_key(
            user_id=USER_ID,
            repository_id=REPO_ID,
            commit_sha=COMMIT_SHA,
        ),
        build_analysis_run_idempotency_key(
            user_id=OTHER_USER_ID,
            repository_id=REPO_ID,
            commit_sha=COMMIT_SHA,
        ),
        build_analysis_run_idempotency_key(
            user_id=USER_ID,
            repository_id=UNKNOWN_REPO_ID,
            commit_sha=COMMIT_SHA,
        ),
        build_analysis_run_idempotency_key(
            user_id=USER_ID,
            repository_id=REPO_ID,
            commit_sha=SHA256,
        ),
    }
    assert {tuple(sorted(job.payload.items())) for job in jobs} == {
        tuple(
            sorted(
                {
                    "repository_id": REPO_ID,
                    "user_id": USER_ID,
                    "commit_sha": COMMIT_SHA,
                }.items()
            )
        ),
        tuple(
            sorted(
                {
                    "repository_id": REPO_ID,
                    "user_id": OTHER_USER_ID,
                    "commit_sha": COMMIT_SHA,
                }.items()
            )
        ),
        tuple(
            sorted(
                {
                    "repository_id": UNKNOWN_REPO_ID,
                    "user_id": USER_ID,
                    "commit_sha": COMMIT_SHA,
                }.items()
            )
        ),
        tuple(
            sorted(
                {
                    "repository_id": REPO_ID,
                    "user_id": USER_ID,
                    "commit_sha": SHA256,
                }.items()
            )
        ),
    }


# --- M11: API-to-worker enqueue integration boundary ---


def test_enqueued_job_is_discoverable_and_compatible_with_worker_contract(
    api_client, api_db, api_engine, monkeypatch
) -> None:
    def _forbid(*args, **kwargs):
        pytest.fail("API must not execute analysis or call GitHub during enqueue")

    monkeypatch.setattr(httpx.Client, "send", _forbid)
    monkeypatch.setattr(httpx.AsyncClient, "send", _forbid)
    monkeypatch.setattr(CodeAnalysisService, "analyze", _forbid)
    monkeypatch.setattr(AnalysisRunHandler, "run", _forbid)
    monkeypatch.setattr(RepoSnapshotSyncHandler, "run", _forbid)

    response = api_client.post(URL, json=_body(commit_sha=UPPERCASE_SHA))

    assert response.status_code == 200, response.text
    data = response.json()["data"]

    # Read from an independent session to prove the endpoint transaction committed.
    with sessionmaker(bind=api_engine, expire_on_commit=False)() as fresh:
        jobs = list(fresh.scalars(select(Job)).all())
        assert len(jobs) == 1
        job = jobs[0]

        assert data["job_id"] == job.id
        assert job.job_kind == "executable"
        assert job.job_type == "analysis_run"
        assert job.status == "queued"
        assert job.attempts == 0
        assert job.payload == {
            "repository_id": REPO_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA,
        }

        discovered = discover_executable_jobs(
            fresh, now=job.available_at, job_type="analysis_run"
        )
        assert [item.id for item in discovered] == [job.id]
        assert discovered[0].job_type == "analysis_run"

        validated_payload = validate_analysis_run_payload(job.payload)
        assert isinstance(validated_payload, AnalysisRunPayload)
        assert validated_payload.repository_id == REPO_ID
        assert validated_payload.user_id == USER_ID
        assert validated_payload.commit_sha == COMMIT_SHA

    handler = build_worker_registry().get_handler("analysis_run")
    assert isinstance(handler, AnalysisRunHandler)
    assert handler.job_type == "analysis_run"
    # The persisted response remains the job contract only (no analysis result).
    assert set(data) == {
        "job_id",
        "job_kind",
        "job_type",
        "repository_id",
        "commit_sha",
        "status",
        "attempts",
        "max_attempts",
        "available_at",
        "created_at",
        "updated_at",
    }


def test_same_key_different_payload_conflict_returns_409_and_rolls_back(
    api_client, api_db
) -> None:
    conflicting_key = build_analysis_run_idempotency_key(
        user_id=USER_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
    )
    enqueue_executable_job(
        api_db,
        "analysis_run",
        {
            "repository_id": REPO_ID,
            "user_id": OTHER_USER_ID,
            "commit_sha": COMMIT_SHA,
        },
        conflicting_key,
        3,
    )
    api_db.commit()
    original_job_id = _job_rows(api_db)[0].id

    # Pending, uncommitted state in the caller's session must be rolled back
    # when the endpoint's enqueue fails.
    api_db.add(
        Repository(
            id="99999999-9999-4999-8999-999999999999",
            installation_id=INSTALLATION_ID,
            github_repo_id=5003,
            name="rolled-back",
            full_name="octo/rolled-back",
            repo_url="https://github.com/octo/rolled-back",
            default_branch="main",
        )
    )

    response = api_client.post(URL, json=_body())

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "job_idempotency_conflict"
    jobs = _job_rows(api_db)
    assert len(jobs) == 1
    assert jobs[0].id == original_job_id
    assert (
        api_db.scalar(select(Repository).where(Repository.name == "rolled-back"))
        is None
    )


# --- M8: AnalysisRun atomicity and API-to-orchestration transaction boundary ---


def _committed_rows(api_engine):
    """Read committed rows through an independent session."""
    with sessionmaker(bind=api_engine, expire_on_commit=False)() as fresh:
        return (
            list(fresh.scalars(select(Job)).all()),
            list(fresh.scalars(select(AnalysisRun)).all()),
        )


def test_successful_request_commits_one_job_and_one_queued_analysis_run(
    api_client, api_db, api_engine
) -> None:
    response = api_client.post(URL, json=_body())

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    # Job-only response contract: no analysis_run_id or run metadata leaked.
    assert set(data) == {
        "job_id",
        "job_kind",
        "job_type",
        "repository_id",
        "commit_sha",
        "status",
        "attempts",
        "max_attempts",
        "available_at",
        "created_at",
        "updated_at",
    }
    assert "analysis_run_id" not in response.text

    jobs, runs = _committed_rows(api_engine)
    assert len(jobs) == 1
    assert len(runs) == 1
    job, run = jobs[0], runs[0]
    assert data["job_id"] == job.id == run.job_id
    assert job.payload == {
        "repository_id": REPO_ID,
        "user_id": USER_ID,
        "commit_sha": COMMIT_SHA,
    }
    assert job.idempotency_key == build_analysis_run_idempotency_key(
        user_id=USER_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
    )
    assert run.repository_id == REPO_ID
    assert run.commit_sha == COMMIT_SHA
    assert run.status == "queued"
    assert run.trigger_type == "manual"
    assert run.started_at is None
    assert run.completed_at is None
    assert run.error_message is None
    assert len(_job_rows(api_db)) == 1
    assert len(_analysis_run_rows(api_db)) == 1


def test_duplicate_request_returns_existing_job_without_duplicate_analysis_run(
    api_client, api_engine
) -> None:
    first = api_client.post(URL, json=_body())
    second = api_client.post(URL, json=_body())

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert second.json() == first.json()

    jobs, runs = _committed_rows(api_engine)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert runs[0].job_id == jobs[0].id == first.json()["data"]["job_id"]
    assert runs[0].status == "queued"


def test_idempotency_conflict_preserves_existing_job_and_analysis_run(
    api_client, api_db, api_engine
) -> None:
    conflicting_key = build_analysis_run_idempotency_key(
        user_id=USER_ID,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
    )
    existing_job = enqueue_executable_job(
        api_db,
        "analysis_run",
        {
            "repository_id": REPO_ID,
            "user_id": OTHER_USER_ID,
            "commit_sha": COMMIT_SHA,
        },
        conflicting_key,
        3,
    )
    existing_run = AnalysisRun(
        id="66666666-6666-4666-8666-666666666666",
        job_id=existing_job.id,
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
        status="queued",
        trigger_type="manual",
    )
    api_db.add(existing_run)
    api_db.commit()

    response = api_client.post(URL, json=_body())

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "job_idempotency_conflict"
    jobs, runs = _committed_rows(api_engine)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert jobs[0].id == existing_job.id
    assert runs[0].id == existing_run.id
    assert runs[0].job_id == existing_job.id
    assert runs[0].status == "queued"


def test_orchestration_failure_rolls_back_job_and_analysis_run(
    api_client, api_db, api_engine, monkeypatch
) -> None:
    real_service = analysis_api.enqueue_analysis_run_service

    def _failing_service(db, **kwargs):
        real_service(db, **kwargs)
        # Prove both rows were created in the caller's transaction before failure.
        assert len(list(db.scalars(select(Job)).all())) == 1
        assert len(list(db.scalars(select(AnalysisRun)).all())) == 1
        assert db.in_transaction()
        raise RuntimeError("controlled orchestration failure after row creation")

    monkeypatch.setattr(analysis_api, "enqueue_analysis_run_service", _failing_service)

    response = api_client.post(URL, json=_body())

    assert response.status_code == 500
    jobs, runs = _committed_rows(api_engine)
    assert jobs == []
    assert runs == []


def test_outer_commit_failure_rolls_back_job_and_analysis_run(
    api_client, api_db, api_engine
) -> None:
    def _fail_commit(conn):
        raise RuntimeError("controlled outer commit failure")

    event.listen(api_engine, "commit", _fail_commit)
    try:
        response = api_client.post(URL, json=_body())
    finally:
        event.remove(api_engine, "commit", _fail_commit)

    assert response.status_code == 500
    assert not api_db.in_transaction()
    jobs, runs = _committed_rows(api_engine)
    assert jobs == []
    assert runs == []


def test_api_owns_outer_transaction_and_orchestration_does_not_control_it(
    api_client, api_db, api_engine, monkeypatch
) -> None:
    real_service = analysis_api.enqueue_analysis_run_service
    observed: dict[str, object] = {}

    def _boundary_service(db, **kwargs):
        observed["same_session"] = db is api_db
        observed["in_transaction"] = db.in_transaction()
        with (
            patch.object(db, "commit", side_effect=AssertionError("service committed")),
            patch.object(
                db, "rollback", side_effect=AssertionError("service rolled back")
            ),
            patch.object(db, "close", side_effect=AssertionError("service closed db")),
        ):
            job = real_service(db, **kwargs)
        observed["still_in_transaction"] = db.in_transaction()
        return job

    monkeypatch.setattr(analysis_api, "enqueue_analysis_run_service", _boundary_service)

    with (
        patch.object(api_db, "commit", wraps=api_db.commit) as commit_spy,
        patch.object(api_db, "rollback", wraps=api_db.rollback) as rollback_spy,
    ):
        response = api_client.post(URL, json=_body())

    assert response.status_code == 200, response.text
    assert observed == {
        "same_session": True,
        "in_transaction": True,
        "still_in_transaction": True,
    }
    assert commit_spy.call_count == 1
    assert rollback_spy.call_count == 0
    jobs, runs = _committed_rows(api_engine)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert runs[0].job_id == jobs[0].id == response.json()["data"]["job_id"]


# --- Day 9 / M4: analysis status endpoint wiring ---


def test_get_analysis_run_status_returns_queued_initial_state(
    api_client, api_db
) -> None:
    enqueue = api_client.post(URL, json=_body(commit_sha=UPPERCASE_SHA))
    assert enqueue.status_code == 200, enqueue.text

    jobs = _job_rows(api_db)
    runs = _analysis_run_rows(api_db)
    assert len(jobs) == 1
    assert len(runs) == 1
    job_id = jobs[0].id
    assert job_id == enqueue.json()["data"]["job_id"] == runs[0].job_id

    response = api_client.get(f"{URL}/{job_id}")

    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["success"] is True
    assert envelope["error"] is None
    data = envelope["data"]
    assert set(data) == {
        "job_id",
        "repository_id",
        "commit_sha",
        "job_status",
        "analysis_status",
        "attempts",
        "max_attempts",
        "created_at",
        "started_at",
        "completed_at",
    }
    assert data["job_id"] == job_id
    assert data["repository_id"] == REPO_ID
    assert data["commit_sha"] == COMMIT_SHA == COMMIT_SHA.lower()
    assert data["job_status"] == "queued"
    assert data["analysis_status"] == "queued"
    assert data["attempts"] == 0
    assert data["max_attempts"] == 3
    assert data["created_at"] == runs[0].created_at.isoformat()
    assert datetime.fromisoformat(data["created_at"]).tzinfo is None
    assert data["started_at"] is None
    assert data["completed_at"] is None


# --- Day 9 / M8: missing-record handling ---


def test_missing_and_inaccessible_analysis_run_status_are_indistinguishable(
    api_client, api_db, api_state
) -> None:
    enqueue = api_client.post(URL, json=_body(commit_sha=UPPERCASE_SHA))
    assert enqueue.status_code == 200, enqueue.text
    jobs = _job_rows(api_db)
    assert len(jobs) == 1
    job_id = jobs[0].id

    missing = api_client.get(f"{URL}/66666666-6666-4666-8666-666666666666")

    api_state["current"] = api_state["other"]
    inaccessible = api_client.get(f"{URL}/{job_id}")

    for response in (missing, inaccessible):
        assert response.status_code == 404
        envelope = response.json()
        assert envelope["success"] is False
        assert envelope["data"] is None
        assert envelope["message"] == "Requested resource was not found."
        assert envelope["error"]["code"] == "not_found"
        assert envelope["error"]["message"] == "Requested resource was not found."
        assert envelope["error"]["details"] is None

    assert missing.json() == inaccessible.json()


# --- Day 9 / M9: GET status authorization ---


def test_get_analysis_run_status_requires_authentication(
    api_client, api_db, api_settings, monkeypatch
) -> None:
    def _forbid(*args, **kwargs):
        pytest.fail("Status lookup attempted without authentication")

    enqueued = api_client.post(URL, json=_body())
    assert enqueued.status_code == 200, enqueued.text
    job_id = _job_rows(api_db)[0].id

    monkeypatch.setattr(analysis_api, "get_accessible_analysis_run_and_job", _forbid)

    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        response = client.get(f"{URL}/{job_id}")
    finally:
        application.dependency_overrides.clear()

    assert response.status_code == 401
    envelope = response.json()
    assert envelope["success"] is False
    assert envelope["data"] is None
    assert envelope["message"] == "Authentication is required."
    assert envelope["error"]["code"] == "unauthorized"
    assert envelope["error"]["message"] == "Authentication is required."
    assert envelope["error"]["details"] is None


@pytest.mark.parametrize(
    "session_state",
    ["missing", "invalid", "expired", "revoked"],
)
def test_real_session_authentication_rejections_on_get_status(
    api_client, api_db, api_settings, api_state, monkeypatch, session_state
) -> None:
    def _forbid(*args, **kwargs):
        pytest.fail("Status lookup attempted without a valid session")

    enqueued = api_client.post(URL, json=_body())
    assert enqueued.status_code == 200, enqueued.text
    job_id = _job_rows(api_db)[0].id

    monkeypatch.setattr(analysis_api, "get_accessible_analysis_run_and_job", _forbid)

    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        service = AuthService(db=api_db, settings=api_settings)
        raw_token = service._create_session(api_state["user"])
        cookie_value = raw_token
        headers: dict[str, str] = {}

        if session_state == "missing":
            cookie_value = None
        elif session_state == "invalid":
            cookie_value = "not-a-real-session-token"
        elif session_state == "expired":
            stored = api_db.scalar(
                select(UserSession).where(UserSession.user_id == api_state["user"].id)
            )
            assert stored is not None
            stored.expires_at = service._now() - timedelta(seconds=1)
            api_db.commit()
        elif session_state == "revoked":
            service.logout(raw_token)

        if cookie_value is not None:
            client.cookies.set(api_settings.SESSION_COOKIE_NAME, cookie_value)
            csrf = generate_csrf_token(cookie_value, api_settings.TOKEN_ENCRYPTION_KEY)
            client.cookies.set(api_settings.CSRF_COOKIE_NAME, csrf)
            headers["X-CSRF-Token"] = csrf

        response = client.get(f"{URL}/{job_id}", headers=headers)
    finally:
        application.dependency_overrides.clear()

    assert response.status_code == 401
    envelope = response.json()
    assert envelope["success"] is False
    assert envelope["data"] is None
    assert envelope["error"]["code"] == "unauthorized"
    assert envelope["error"]["message"] == "Authentication is required."


def test_get_analysis_run_status_authorizes_via_installation_access_not_job_payload(
    api_client, api_db, api_state
) -> None:
    enqueued = api_client.post(URL, json=_body())
    assert enqueued.status_code == 200, enqueued.text
    jobs = _job_rows(api_db)
    assert len(jobs) == 1
    job_id = jobs[0].id
    assert jobs[0].payload["user_id"] == USER_ID

    # Grant the second user access to the same installation while the job's
    # payload still names the first user as its enqueuer.
    api_db.add(
        UserInstallationAccess(
            id="access-other-same-installation",
            user_id=OTHER_USER_ID,
            installation_id=INSTALLATION_ID,
            access_role="member",
        )
    )
    api_db.commit()
    api_state["current"] = api_state["other"]

    response = api_client.get(f"{URL}/{job_id}")

    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["success"] is True
    assert envelope["error"] is None
    assert envelope["data"]["job_id"] == job_id


def test_revoked_installation_access_hides_existing_status(
    api_client, api_db, api_state
) -> None:
    enqueued = api_client.post(URL, json=_body())
    assert enqueued.status_code == 200, enqueued.text
    job_id = _job_rows(api_db)[0].id

    before = api_client.get(f"{URL}/{job_id}")
    assert before.status_code == 200, before.text

    access = api_db.scalar(
        select(UserInstallationAccess).where(
            UserInstallationAccess.user_id == USER_ID,
            UserInstallationAccess.installation_id == INSTALLATION_ID,
        )
    )
    assert access is not None
    api_db.delete(access)
    api_db.commit()

    response = api_client.get(f"{URL}/{job_id}")

    assert response.status_code == 404
    envelope = response.json()
    assert envelope["success"] is False
    assert envelope["data"] is None
    assert envelope["message"] == "Requested resource was not found."
    assert envelope["error"]["code"] == "not_found"
    assert envelope["error"]["message"] == "Requested resource was not found."
    assert envelope["error"]["details"] is None


def test_get_analysis_run_status_accepts_valid_session_cookie_without_csrf(
    api_client, api_db, api_settings, api_state
) -> None:
    enqueued = api_client.post(URL, json=_body())
    assert enqueued.status_code == 200, enqueued.text
    job_id = _job_rows(api_db)[0].id

    service = AuthService(db=api_db, settings=api_settings)
    raw_token = service._create_session(api_state["user"])

    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        client.cookies.set(api_settings.SESSION_COOKIE_NAME, raw_token)
        response = client.get(f"{URL}/{job_id}")
    finally:
        application.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["success"] is True
    assert envelope["error"] is None
    assert envelope["data"]["job_id"] == job_id


# --- Day 9 / M10: API lifecycle integration ---


def test_get_analysis_run_status_reflects_running_retryable_failed_and_requeued_states(
    api_client, api_db, api_engine
) -> None:
    started_at = datetime(2026, 1, 1, 10, 1, 0)
    enqueued = api_client.post(URL, json=_body())
    assert enqueued.status_code == 200, enqueued.text
    job_id = enqueued.json()["data"]["job_id"]
    jobs = _job_rows(api_db)
    runs = _analysis_run_rows(api_db)
    assert len(jobs) == 1
    assert len(runs) == 1
    job, run = jobs[0], runs[0]
    assert job.id == run.job_id == job_id

    expected_fields = {
        "job_id",
        "repository_id",
        "commit_sha",
        "job_status",
        "analysis_status",
        "attempts",
        "max_attempts",
        "created_at",
        "started_at",
        "completed_at",
    }

    # Claimed/running: the public analysis status remains queued while work runs.
    job.status = "running"
    job.attempts = 1
    job.started_at = started_at
    run.status = "queued"
    run.started_at = started_at
    run.completed_at = None
    api_db.commit()

    committed_jobs, committed_runs = _committed_rows(api_engine)
    assert committed_jobs[0].status == "running"
    assert committed_jobs[0].attempts == 1
    assert committed_runs[0].status == "queued"
    assert committed_runs[0].started_at == started_at

    running = api_client.get(f"{URL}/{job_id}")
    assert running.status_code == 200, running.text
    envelope = running.json()
    assert envelope["success"] is True
    assert envelope["error"] is None
    data = envelope["data"]
    assert set(data) == expected_fields
    assert data == {
        "job_id": job_id,
        "repository_id": REPO_ID,
        "commit_sha": COMMIT_SHA,
        "job_status": "running",
        "analysis_status": "queued",
        "attempts": 1,
        "max_attempts": 3,
        "created_at": run.created_at.isoformat(),
        "started_at": started_at.isoformat(),
        "completed_at": None,
    }

    # Retryable failure (attempts < max_attempts) must not surface as terminal.
    job.status = "failed"
    job.attempts = 1
    run.status = "queued"
    run.started_at = started_at
    run.completed_at = None
    api_db.commit()

    failed = api_client.get(f"{URL}/{job_id}")
    assert failed.status_code == 200, failed.text
    data = failed.json()["data"]
    assert set(data) == expected_fields
    assert data["job_status"] == "failed"
    assert data["analysis_status"] == "queued"
    assert data["attempts"] == 1
    assert data["max_attempts"] == 3
    assert data["started_at"] == started_at.isoformat()
    assert data["completed_at"] is None
    assert data["created_at"] == run.created_at.isoformat()

    # Conditional retry back to queued with an incremented attempt counter.
    job.status = "queued"
    job.attempts = 2
    run.status = "queued"
    run.started_at = started_at
    run.completed_at = None
    api_db.commit()

    committed_jobs, committed_runs = _committed_rows(api_engine)
    assert committed_jobs[0].status == "queued"
    assert committed_jobs[0].attempts == 2
    assert committed_runs[0].status == "queued"

    requeued = api_client.get(f"{URL}/{job_id}")
    assert requeued.status_code == 200, requeued.text
    data = requeued.json()["data"]
    assert set(data) == expected_fields
    assert data["job_status"] == "queued"
    assert data["analysis_status"] == "queued"
    assert data["attempts"] == 2
    assert data["max_attempts"] == 3
    assert data["created_at"] == run.created_at.isoformat()
    assert data["started_at"] == started_at.isoformat()
    assert data["completed_at"] is None


@pytest.mark.parametrize(
    ("job_status", "expected_analysis_status", "attempts"),
    [
        ("succeeded", "succeeded", 1),
        ("cancelled", "failed", 1),
        ("exhausted", "failed", 3),
    ],
)
def test_get_analysis_run_status_reflects_persisted_terminal_states(
    api_client, api_db, api_engine, job_status, expected_analysis_status, attempts
) -> None:
    started_at = datetime(2026, 2, 1, 9, 0, 0)
    completed_at = datetime(2026, 2, 1, 9, 5, 0)

    enqueued = api_client.post(URL, json=_body())
    assert enqueued.status_code == 200, enqueued.text
    job_id = enqueued.json()["data"]["job_id"]
    jobs = _job_rows(api_db)
    runs = _analysis_run_rows(api_db)
    assert len(jobs) == 1
    assert len(runs) == 1
    job, run = jobs[0], runs[0]
    assert job.id == run.job_id == job_id

    job.status = job_status
    job.attempts = attempts
    job.started_at = started_at
    job.completed_at = completed_at
    run.status = expected_analysis_status
    run.started_at = started_at
    run.completed_at = completed_at
    api_db.commit()

    committed_jobs, committed_runs = _committed_rows(api_engine)
    assert len(committed_jobs) == 1
    assert len(committed_runs) == 1
    assert committed_jobs[0].status == job_status
    assert committed_jobs[0].attempts == attempts
    assert committed_runs[0].status == expected_analysis_status
    assert committed_runs[0].started_at == started_at
    assert committed_runs[0].completed_at == completed_at

    response = api_client.get(f"{URL}/{job_id}")

    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["success"] is True
    assert envelope["error"] is None
    data = envelope["data"]
    assert set(data) == {
        "job_id",
        "repository_id",
        "commit_sha",
        "job_status",
        "analysis_status",
        "attempts",
        "max_attempts",
        "created_at",
        "started_at",
        "completed_at",
    }
    assert data == {
        "job_id": job_id,
        "repository_id": REPO_ID,
        "commit_sha": COMMIT_SHA,
        "job_status": job_status,
        "analysis_status": expected_analysis_status,
        "attempts": attempts,
        "max_attempts": 3,
        "created_at": run.created_at.isoformat(),
        "started_at": started_at.isoformat(),
        "completed_at": completed_at.isoformat(),
    }


def test_get_analysis_run_status_timestamps_follow_analysis_run_not_job_columns(
    api_client, api_db, api_engine
) -> None:
    run_created_at = datetime(2025, 3, 1, 8, 0, 0)
    run_started_at = datetime(2025, 3, 1, 8, 1, 0)
    run_completed_at = datetime(2025, 3, 1, 8, 2, 0)
    job_created_at = datetime(2025, 4, 1, 12, 0, 0)
    job_started_at = datetime(2025, 4, 1, 12, 1, 0)
    job_completed_at = datetime(2025, 4, 1, 12, 2, 0)

    enqueued = api_client.post(URL, json=_body())
    assert enqueued.status_code == 200, enqueued.text
    job_id = enqueued.json()["data"]["job_id"]
    job, run = _job_rows(api_db)[0], _analysis_run_rows(api_db)[0]
    assert job.id == run.job_id == job_id

    job.status = "succeeded"
    job.attempts = 1
    job.created_at = job_created_at
    job.started_at = job_started_at
    job.completed_at = job_completed_at
    run.status = "succeeded"
    run.created_at = run_created_at
    run.started_at = run_started_at
    run.completed_at = run_completed_at
    api_db.commit()

    committed_jobs, committed_runs = _committed_rows(api_engine)
    assert committed_runs[0].created_at == run_created_at
    assert committed_runs[0].started_at == run_started_at
    assert committed_runs[0].completed_at == run_completed_at
    job_timestamps = {
        value.isoformat()
        for value in (
            committed_jobs[0].created_at,
            committed_jobs[0].started_at,
            committed_jobs[0].completed_at,
        )
        if value is not None
    }
    assert job_timestamps == {
        job_created_at.isoformat(),
        job_started_at.isoformat(),
        job_completed_at.isoformat(),
    }

    response = api_client.get(f"{URL}/{job_id}")

    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["success"] is True
    assert envelope["error"] is None
    data = envelope["data"]
    assert data["created_at"] == run_created_at.isoformat()
    assert data["started_at"] == run_started_at.isoformat()
    assert data["completed_at"] == run_completed_at.isoformat()
    for field in ("created_at", "started_at", "completed_at"):
        assert datetime.fromisoformat(data[field]).tzinfo is None
        assert data[field] not in job_timestamps
