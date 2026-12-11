from datetime import datetime

from pydantic import BaseModel, ConfigDict


class GitHubInstallationResponse(BaseModel):
    """Installation summary visible only to a user authorized for it."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    installation_id: int
    account_login: str
    account_type: str
    access_role: str
    created_at: datetime


def to_response(installation, access_role: str) -> GitHubInstallationResponse:
    return GitHubInstallationResponse(
        id=installation.id,
        installation_id=installation.installation_id,
        account_login=installation.account_login,
        account_type=installation.account_type,
        access_role=access_role,
        created_at=installation.created_at,
    )
