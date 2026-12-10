import hmac

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import CSRFError
from app.core.security import generate_csrf_token
from app.database.session import get_db
from app.schemas.auth import AuthenticatedUser
from app.schemas.common import APIResponse
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth")


def get_auth_service(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthService:
    return AuthService(db=db, settings=request.app.state.settings)


CSRF_HEADER_NAME = "X-CSRF-Token"


def _set_auth_cookies(response: Response, settings: Settings, session_token: str) -> None:
    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=session_token,
        max_age=settings.SESSION_EXPIRE_MINUTES * 60,
        httponly=settings.effective_session_cookie_httponly,
        secure=settings.effective_session_cookie_secure,
        samesite=settings.SESSION_COOKIE_SAMESITE,
        path="/",
    )
    response.set_cookie(
        key=settings.CSRF_COOKIE_NAME,
        value=generate_csrf_token(),
        max_age=settings.SESSION_EXPIRE_MINUTES * 60,
        httponly=False,
        secure=settings.effective_session_cookie_secure,
        samesite=settings.SESSION_COOKIE_SAMESITE,
        path="/",
    )


def validate_csrf_request(request: Request) -> None:
    """Require a double-submit CSRF token for unsafe cookie-authenticated routes."""
    settings: Settings = request.app.state.settings
    cookie_token = request.cookies.get(settings.CSRF_COOKIE_NAME)
    header_token = request.headers.get(CSRF_HEADER_NAME)
    if not cookie_token or not header_token:
        raise CSRFError()
    if not hmac.compare_digest(cookie_token, header_token):
        raise CSRFError()


@router.get("/github/login", include_in_schema=False)
def github_login(service: AuthService = Depends(get_auth_service)) -> RedirectResponse:
    return RedirectResponse(url=service.begin_github_login(), status_code=302)


@router.get("/github/callback", include_in_schema=False)
def github_callback(
    code: str,
    state: str,
    service: AuthService = Depends(get_auth_service),
) -> RedirectResponse:
    _, session_token = service.complete_github_login(code=code, state=state)
    response = RedirectResponse(url=service.trusted_frontend_url(), status_code=302)
    _set_auth_cookies(response, service.settings, session_token)
    return response


@router.get("/me", response_model=APIResponse[AuthenticatedUser])
def current_user(
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> APIResponse[AuthenticatedUser]:
    session_token = request.cookies.get(service.settings.SESSION_COOKIE_NAME)
    user = service.validate_session(session_token)
    return APIResponse.ok(data=AuthenticatedUser.model_validate(user))


@router.post("/logout", response_model=APIResponse[None])
def logout(
    request: Request,
    service: AuthService = Depends(get_auth_service),
    _: None = Depends(validate_csrf_request),
) -> JSONResponse:
    session_token = request.cookies.get(service.settings.SESSION_COOKIE_NAME)
    service.logout(session_token)
    response = JSONResponse(content=APIResponse.ok(message="Logged out.").model_dump())
    response.delete_cookie(
        key=service.settings.SESSION_COOKIE_NAME,
        path="/",
        httponly=service.settings.effective_session_cookie_httponly,
        secure=service.settings.effective_session_cookie_secure,
        samesite=service.settings.SESSION_COOKIE_SAMESITE,
    )
    response.delete_cookie(
        key=service.settings.CSRF_COOKIE_NAME,
        path="/",
        httponly=False,
        secure=service.settings.effective_session_cookie_secure,
        samesite=service.settings.SESSION_COOKIE_SAMESITE,
    )
    return response
