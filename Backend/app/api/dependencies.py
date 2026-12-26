"""Shared FastAPI dependencies for API endpoints."""

from fastapi import Depends, Request

from app.api.v1.auth import get_auth_service
from app.models.user import User
from app.services.auth_service import AuthService


def get_current_user(
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> User:
    """Resolve the authenticated Codevanta user from the session cookie."""
    session_token = request.cookies.get(service.settings.SESSION_COOKIE_NAME)
    return service.validate_session(session_token)


__all__ = ["get_current_user"]
