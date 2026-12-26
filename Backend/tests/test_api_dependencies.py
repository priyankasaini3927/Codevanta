"""Focused tests for the shared authenticated-user API dependency.

Covers session-cookie resolution, missing/invalid/expired session rejection,
AuthService dependency injection, and backward-compatible function identity.
"""

from __future__ import annotations

from datetime import timedelta
from inspect import signature
from unittest.mock import MagicMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import dependencies
from app.api.dependencies import get_current_user
from app.api.v1 import installations as v1_installations
from app.api.v1 import issues as v1_issues
from app.api.v1.auth import get_auth_service
from app.core.config import Settings
from app.core.exceptions import register_exception_handlers
from app.models.user import User
from app.models.user_session import UserSession
from app.services.auth_service import AuthService


@pytest.fixture
def dep_db() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    User.__table__.create(engine)
    UserSession.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def dep_service(dep_db: Session, test_settings: Settings) -> AuthService:
    return AuthService(db=dep_db, settings=test_settings)


def _make_app(service: AuthService) -> FastAPI:
    application = FastAPI()
    register_exception_handlers(application)
    application.dependency_overrides[get_auth_service] = lambda: service

    @application.get("/whoami")
    def whoami(user: User = Depends(get_current_user)) -> dict[str, str]:
        return {"id": user.id, "username": user.username}

    return application


def _create_user(db: Session, *, user_id: str, username: str) -> User:
    user = User(id=user_id, github_user_id=42, username=username)
    db.add(user)
    db.commit()
    return user


def test_shared_dependency_is_single_canonical_function() -> None:
    assert get_current_user.__module__ == "app.api.dependencies"
    assert v1_installations.get_current_user is get_current_user
    assert v1_issues.get_current_user is get_current_user
    assert dependencies.get_current_user is get_current_user

    params = signature(get_current_user).parameters
    assert set(params) == {"request", "service"}
    assert params["service"].default.dependency is get_auth_service


def test_valid_session_cookie_resolves_authenticated_user(
    dep_db: Session, dep_service: AuthService, test_settings: Settings
) -> None:
    user = _create_user(dep_db, user_id="session-user", username="alice")
    raw_token = dep_service._create_session(user)

    with TestClient(_make_app(dep_service), raise_server_exceptions=False) as client:
        client.cookies.set(test_settings.SESSION_COOKIE_NAME, raw_token)
        response = client.get("/whoami")

    assert response.status_code == 200
    assert response.json() == {"id": user.id, "username": "alice"}


def test_missing_session_cookie_is_rejected(dep_service: AuthService) -> None:
    with TestClient(_make_app(dep_service), raise_server_exceptions=False) as client:
        response = client.get("/whoami")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_invalid_session_cookie_is_rejected(dep_service: AuthService) -> None:
    with TestClient(_make_app(dep_service), raise_server_exceptions=False) as client:
        client.cookies.set("codevanta_session", "not-a-real-session-token")
        response = client.get("/whoami")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_expired_session_is_rejected(
    dep_db: Session, dep_service: AuthService, test_settings: Settings
) -> None:
    user = _create_user(dep_db, user_id="expired-user", username="expired")
    raw_token = dep_service._create_session(user)
    stored = dep_db.scalar(select(UserSession).where(UserSession.user_id == user.id))
    assert stored is not None
    stored.expires_at = dep_service._now() - timedelta(seconds=1)
    dep_db.commit()

    with TestClient(_make_app(dep_service), raise_server_exceptions=False) as client:
        client.cookies.set(test_settings.SESSION_COOKIE_NAME, raw_token)
        response = client.get("/whoami")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_revoked_session_is_rejected(
    dep_db: Session, dep_service: AuthService, test_settings: Settings
) -> None:
    user = _create_user(dep_db, user_id="revoked-user", username="revoked")
    raw_token = dep_service._create_session(user)
    dep_service.logout(raw_token)

    with TestClient(_make_app(dep_service), raise_server_exceptions=False) as client:
        client.cookies.set(test_settings.SESSION_COOKIE_NAME, raw_token)
        response = client.get("/whoami")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_auth_service_dependency_injection_works_correctly(
    test_settings: Settings,
) -> None:
    injected_user = User(id="injected-user", github_user_id=7, username="injected")
    fake_service = MagicMock(spec=AuthService)
    fake_service.settings = test_settings.model_copy(
        update={"SESSION_COOKIE_NAME": "injected_session"}
    )
    fake_service.validate_session.return_value = injected_user

    with TestClient(_make_app(fake_service), raise_server_exceptions=False) as client:
        client.cookies.set("injected_session", "injected-token")
        response = client.get("/whoami")

    assert response.status_code == 200
    assert response.json() == {"id": injected_user.id, "username": "injected"}
    fake_service.validate_session.assert_called_once_with("injected-token")


def test_dependency_override_via_legacy_import_path_works(
    test_settings: Settings,
) -> None:
    override_user = User(id="override-user", github_user_id=8, username="override")
    application = FastAPI()
    register_exception_handlers(application)

    @application.get("/legacy")
    def legacy(
        user: User = Depends(v1_installations.get_current_user),
    ) -> dict[str, str]:
        return {"id": user.id, "username": user.username}

    application.dependency_overrides[v1_installations.get_current_user] = lambda: (
        override_user
    )

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/legacy")

    assert response.status_code == 200
    assert response.json() == {"id": override_user.id, "username": "override"}
