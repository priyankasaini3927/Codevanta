
import threading

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.api.v1.auth import get_auth_service
from app.database.session import get_db
from app.models.user import User
from app.schemas.common import APIResponse
from app.schemas.installation import (
    GitHubInstallationDiscoveryResponse,
    GitHubInstallationLinkRequest,
    GitHubInstallationResponse,
    to_discovery_response,
    to_response,
)
from app.schemas.repository import (
    RepositoryResponse,
    RepositorySyncSummary,
    to_repository_response,
)
from app.services.auth_service import AuthService
from app.services.github_api_client import GitHubApiClient
from app.services.installation_service import InstallationService
from app.services.repository_service import RepositoryService

router = APIRouter(prefix="/installations")

_github_api_client_lock = threading.Lock()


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


def get_github_api_client(request: Request) -> GitHubApiClient:
    """Return the app-scoped GitHub API client (shared installation token cache).

    ``create_app`` initializes the client on ``app.state``. A lock-guarded lazy
    fallback remains for incomplete test fixtures; production requests always
    hit the instance created during application construction.
    """
    state = request.app.state
    client = getattr(state, "github_api_client", None)
    if client is not None:
        return client

    with _github_api_client_lock:
        client = getattr(state, "github_api_client", None)
        if client is None:
            client = GitHubApiClient(state.settings)
            state.github_api_client = client
        return client


def get_repository_service(
    request: Request,
    db: Session = Depends(get_db),
    api_client: GitHubApiClient = Depends(get_github_api_client),
) -> RepositoryService:
    return RepositoryService(
        db=db,
        settings=request.app.state.settings,
        api_client=api_client,
    )


@router.get("/github/install", include_in_schema=False)
def begin_github_app_installation(
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> RedirectResponse:
    return RedirectResponse(url=service.begin_setup(user), status_code=302)


@router.get("/github/setup")
def github_app_setup_callback(
    installation_id: str,
    setup_action: str,
    state: str,
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> RedirectResponse:
    installation = service.complete_setup(
        user,
        raw_state=state,
        installation_id=installation_id,
        setup_action=setup_action,
    )
    service.get_installation_with_role(user, installation.installation_id)

    return RedirectResponse(
        url=f"{service.settings.FRONTEND_URL}?github_app=connected",
        status_code=303,
    )


@router.get("", response_model=APIResponse[list[GitHubInstallationResponse]])
def list_installations(
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> APIResponse[list[GitHubInstallationResponse]]:
    rows = service.list_installations(user)
    return APIResponse.ok(
        data=[to_response(installation, role) for installation, role in rows]
    )


@router.get(
    "/github/discover",
    response_model=APIResponse[list[GitHubInstallationDiscoveryResponse]],
)
def discover_github_installations(
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> APIResponse[list[GitHubInstallationDiscoveryResponse]]:
    installations = service.discover_installations(user)

    return APIResponse.ok(
        data=[to_discovery_response(item) for item in installations]
    )


@router.post(
    "/github/link",
    response_model=APIResponse[GitHubInstallationResponse],
)
def link_github_installation(
    payload: GitHubInstallationLinkRequest,
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> APIResponse[GitHubInstallationResponse]:
    installation = service.link_existing_installation(
        user,
        payload.installation_id,
    )

    _, role = service.get_installation_with_role(
        user,
        installation.installation_id,
    )

    return APIResponse.ok(data=to_response(installation, role))


@router.get(
    "/{installation_id}",
    response_model=APIResponse[GitHubInstallationResponse],
)
def get_installation(
    installation_id: int,
    user: User = Depends(get_current_user),
    service: InstallationService = Depends(get_installation_service),
) -> APIResponse[GitHubInstallationResponse]:
    installation, role = service.get_installation_with_role(user, installation_id)
    return APIResponse.ok(data=to_response(installation, role))


@router.get(
    "/{installation_id}/repositories",
    response_model=APIResponse[list[RepositoryResponse]],
)
def list_installation_repositories(
    installation_id: int,
    user: User = Depends(get_current_user),
    service: RepositoryService = Depends(get_repository_service),
) -> APIResponse[list[RepositoryResponse]]:
    rows = service.list_repositories(user, installation_id)
    return APIResponse.ok(data=[to_repository_response(row) for row in rows])


@router.post(
    "/{installation_id}/repositories/sync",
    response_model=APIResponse[RepositorySyncSummary],
)
def sync_installation_repositories(
    installation_id: int,
    user: User = Depends(get_current_user),
    service: RepositoryService = Depends(get_repository_service),
) -> APIResponse[RepositorySyncSummary]:
    summary = service.sync_repositories(user, installation_id)
    return APIResponse.ok(data=summary)
