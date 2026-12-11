from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.api.v1.auth import get_auth_service
from app.core.config import Settings
from app.database.session import get_db
from app.models.user import User
from app.schemas.common import APIResponse
from app.schemas.installation import GitHubInstallationResponse, to_response
from app.services.auth_service import AuthService
from app.services.installation_service import InstallationService

router = APIRouter(prefix="/installations")


def get_current_user(
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> User:
    """Resolve the authenticated Codevanta user from the session cookie."""
    session_token = request.cookies.get(service.settings.SESSION_COOKIE_NAME)
    return service.validate_session(session_token)


def get_installation_service(
    request: Request,
    db: Session = Depends(get_db),
) -> InstallationService:
    return InstallationService(db=db, settings=request.app.state.settings)


@router.get("/github/install", include_in_schema=False)
def begin_github_app_installation(
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> RedirectResponse:
    return RedirectResponse(url=service.begin_setup(user), status_code=302)


@router.get("/github/setup", response_model=APIResponse[GitHubInstallationResponse])
def github_app_setup_callback(
    installation_id: str,
    setup_action: str,
    state: str,
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> APIResponse[GitHubInstallationResponse]:
    installation = service.complete_setup(
        user,
        raw_state=state,
        installation_id=installation_id,
        setup_action=setup_action,
    )
    _, role = service.get_installation_with_role(user, installation.installation_id)
    return APIResponse.ok(data=to_response(installation, role), message="GitHub App installation connected.")


@router.get("", response_model=APIResponse[list[GitHubInstallationResponse]])
def list_installations(
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> APIResponse[list[GitHubInstallationResponse]]:
    rows = service.list_installations(user)
    return APIResponse.ok(data=[to_response(installation, role) for installation, role in rows])


@router.get("/{installation_id}", response_model=APIResponse[GitHubInstallationResponse])
def get_installation(
    installation_id: int,
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> APIResponse[GitHubInstallationResponse]:
    installation, role = service.get_installation_with_role(user, installation_id)
    return APIResponse.ok(data=to_response(installation, role))
