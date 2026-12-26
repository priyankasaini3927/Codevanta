"""Focused tests for the authenticated analysis-run enqueue endpoint (M7)."""

from __future__ import annotations

from datetime import datetime
from itertools import count

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.api.v1.analysis import (
    get_analysis_run_enqueue_key,
    get_analysis_run_max_attempts,
)
from app.core.security import generate_csrf_token
from app.database.session import get_db
from app.main import create_app
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.code_analysis_service import CodeAnalysisService
from app.worker.analysis_run_handler import AnalysisRunHandler
from app.worker.repo_snapshot_sync_handler import RepoSnapshotSyncHandler

USER_ID = "11111111-1111-4111-8111-111111111111"
OTHER_USER_ID = "22222222-2222-4222-8222-222222222222"
INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REPO_ID = "33333333-3333-4333-8333-333333333333"
UNKNOWN_REPO_ID = "44444444-4444-4444-8444-444444444444"
COMMIT_SHA = "a" * 40
UPPERCASE_SHA = "A" * 40
SHA256 = "b" * 64
UPPERCASE_SHA256 = "B" * 64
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
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        Repository.__table__,
        Job.__table__,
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
    return {"current": user, "other": other_user, "installation": installation}


@pytest.fixture
def api_app(api_db, api_settings, api_state):
    application = create_app(api_settings)
    keys = count(1)
    application.dependency_overrides[get_db] = lambda: api_db
    application.dependency_overrides[get_current_user] = lambda: api_state["current"]
    application.dependency_overrides[get_analysis_run_max_attempts] = lambda: 3
    application.dependency_overrides[get_analysis_run_enqueue_key] = lambda: (
        f"analysis-run:key-{next(keys)}"
    )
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
    assert job.idempotency_key == "analysis-run:key-1"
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


def test_unauthenticated_request_is_rejected(api_db, api_settings, api_state) -> None:
    application = create_app(api_settings)
    application.dependency_overrides[get_db] = lambda: api_db
    client = TestClient(application, raise_server_exceptions=False)
    try:
        response = client.post(URL, json=_body())
    finally:
        application.dependency_overrides.clear()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert _job_rows(api_db) == []


def test_csrf_is_enforced_when_session_cookie_is_present(
    api_client, api_settings
) -> None:
    session_token = "session-for-csrf"
    api_client.cookies.set(api_settings.SESSION_COOKIE_NAME, session_token)
    rejected = api_client.post(URL, json=_body())
    assert rejected.status_code == 403
    assert rejected.json()["error"]["code"] == "csrf_validation_failed"

    csrf = generate_csrf_token(session_token, api_settings.TOKEN_ENCRYPTION_KEY)
    api_client.cookies.set(api_settings.CSRF_COOKIE_NAME, csrf)
    accepted = api_client.post(URL, json=_body(), headers={"X-CSRF-Token": csrf})
    assert accepted.status_code == 200, accepted.text


def test_repository_ownership_rejection(api_client, api_db, api_state) -> None:
    api_state["current"] = api_state["other"]

    denied = api_client.post(URL, json=_body())
    unknown = api_client.post(URL, json=_body(repository_id=UNKNOWN_REPO_ID))

    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "not_found"
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "not_found"
    assert _job_rows(api_db) == []


@pytest.mark.parametrize("lifecycle_field", ["deleted_at", "suspended_at"])
def test_inactive_installation_rejection(
    api_client, api_db, api_state, lifecycle_field
) -> None:
    setattr(api_state["installation"], lifecycle_field, datetime(2026, 12, 26, 10, 0))
    api_db.commit()

    response = api_client.post(URL, json=_body())

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert _job_rows(api_db) == []


@pytest.mark.parametrize(
    "body",
    [
        _body(user_id=USER_ID),
        _body(commit_sha="main"),
        _body(commit_sha="refs/heads/main"),
        _body(commit_sha="HEAD"),
        _body(commit_sha="a" * 39),
        _body(commit_sha="a" * 41),
        _body(commit_sha="g" * 40),
        _body(commit_sha="G" * 64),
        _body(commit_sha=123),
        _body(commit_sha=None),
        {"repository_id": REPO_ID},
        _body(repository_id="11111111111141118111111111111111"),
    ],
)
def test_invalid_request_and_sha_rejection(api_client, api_db, body) -> None:
    response = api_client.post(URL, json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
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


def test_repeated_requests_enqueue_distinct_jobs_without_m8_idempotency(
    api_client, api_db
) -> None:
    first = api_client.post(URL, json=_body())
    second = api_client.post(URL, json=_body())

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["data"]["job_id"] != second.json()["data"]["job_id"]
    jobs = _job_rows(api_db)
    assert len(jobs) == 2
    assert {job.idempotency_key for job in jobs} == {
        "analysis-run:key-1",
        "analysis-run:key-2",
    }
