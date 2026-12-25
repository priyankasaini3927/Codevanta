import hmac
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import CSRFError
from app.core.security import generate_csrf_token, verify_csrf_token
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


def _set_auth_cookies(
    response: Response, settings: Settings, session_token: str
) -> None:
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
        value=generate_csrf_token(session_token, settings.TOKEN_ENCRYPTION_KEY),
        max_age=settings.SESSION_EXPIRE_MINUTES * 60,
        httponly=False,
        secure=settings.effective_session_cookie_secure,
        samesite=settings.SESSION_COOKIE_SAMESITE,
        path="/",
    )


def _origin_components(value: str, *, allow_path: bool) -> tuple[str, str, int] | None:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None

    scheme = parsed.scheme.lower()
    if (
        scheme not in {"http", "https"}
        or not parsed.netloc
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(character.isspace() for character in parsed.netloc)
        or (parsed.netloc.endswith(":") and port is None)
        or (not allow_path and parsed.path not in {"", "/"})
        or (not allow_path and (parsed.query or parsed.fragment))
        or (not allow_path and ("?" in value or "#" in value))
    ):
        return None

    try:
        normalized_host = hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        return None
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    return scheme, normalized_host, effective_port


def validate_csrf_request(request: Request) -> None:
    """Require matching double-submit tokens and reject untrusted web origins."""
    settings: Settings = request.app.state.settings
    session_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    cookie_token = request.cookies.get(settings.CSRF_COOKIE_NAME)
    header_token = request.headers.get(CSRF_HEADER_NAME)

    trusted_origins = {
        _origin_components(origin, allow_path=False) for origin in settings.CORS_ORIGINS
    }
    origin_header = request.headers.get("Origin")
    referer_header = request.headers.get("Referer")
    request_origins: list[tuple[str, str, int]] = []

    if origin_header is not None:
        origin = _origin_components(origin_header, allow_path=False)
        if origin is None or origin not in trusted_origins:
            raise CSRFError()
        request_origins.append(origin)

    if referer_header is not None:
        referer_origin = _origin_components(referer_header, allow_path=True)
        if referer_origin is None or referer_origin not in trusted_origins:
            raise CSRFError()
        request_origins.append(referer_origin)

    if len(request_origins) == 2 and request_origins[0] != request_origins[1]:
        raise CSRFError()

    if not session_token or not cookie_token or not header_token:
        raise CSRFError()
    if not hmac.compare_digest(
        cookie_token.encode("utf-8"), header_token.encode("utf-8")
    ):
        raise CSRFError()
    if not verify_csrf_token(
        header_token, session_token, settings.TOKEN_ENCRYPTION_KEY
    ):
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
