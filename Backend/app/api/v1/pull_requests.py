from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.api.v1.installations import get_github_api_client
from app.database.session import get_db
from app.models.user import User
from app.schemas.common import APIResponse
from app.schemas.pull_requests import PullRequestsDashboardResponse
from app.services.github_api_client import GitHubApiClient
from app.services.pull_request_service import PullRequestService

router = APIRouter(prefix="/pull-requests")


def get_pull_request_service(
    request: Request,
    db: Session = Depends(get_db),
    api_client: GitHubApiClient = Depends(get_github_api_client),
) -> PullRequestService:
    return PullRequestService(
        db=db,
        settings=request.app.state.settings,
        api_client=api_client,
    )


@router.get(
    "",
    response_model=APIResponse[PullRequestsDashboardResponse],
)
def get_pull_requests_dashboard(
    user: User = Depends(get_current_user),
    service: PullRequestService = Depends(get_pull_request_service),
):
    """Return the authenticated user's GitHub pull requests."""

    dashboard = service.get_dashboard(user)

    return APIResponse.ok(
        data=dashboard,
        message="Pull requests dashboard retrieved successfully",
    )
