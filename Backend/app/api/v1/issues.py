from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.api.v1.installations import get_github_api_client
from app.database.session import get_db
from app.models.user import User
from app.schemas.common import APIResponse
from app.schemas.issues import IssuesDashboardResponse
from app.services.github_api_client import GitHubApiClient
from app.services.issues_service import IssuesService

router = APIRouter(prefix="/issues")


def get_issues_service(
    request: Request,
    db: Session = Depends(get_db),
    api_client: GitHubApiClient = Depends(get_github_api_client),
) -> IssuesService:
    return IssuesService(
        db=db,
        settings=request.app.state.settings,
        api_client=api_client,
    )


@router.get(
    "",
    response_model=APIResponse[IssuesDashboardResponse],
)
def get_issues_dashboard(
    user: User = Depends(get_current_user),
    service: IssuesService = Depends(get_issues_service),
):
    """Return the authenticated user's AI findings and GitHub Issues."""

    dashboard = service.get_dashboard(user)

    return APIResponse.ok(
        data=dashboard,
        message="Issues dashboard retrieved successfully",
    )
