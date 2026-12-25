from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class GitHubInstallationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    installation_id: int
    account_login: str
    account_type: str
    access_role: str
    created_at: datetime


class GitHubInstallationDiscoveryResponse(BaseModel):
    """GitHub installation discovered for the authenticated user."""

    installation_id: int
    account_login: str
    account_type: str


class GitHubInstallationLinkRequest(BaseModel):
    """Request to link an existing GitHub installation."""

    installation_id: int = Field(gt=0, strict=True)


def to_response(
    installation,
    access_role: str,
) -> GitHubInstallationResponse:
    return GitHubInstallationResponse(
        id=str(installation.id),
        installation_id=installation.installation_id,
        account_login=installation.account_login,
        account_type=installation.account_type,
        access_role=access_role,
        created_at=installation.created_at,
    )


def to_discovery_response(
    metadata,
) -> GitHubInstallationDiscoveryResponse:
    return GitHubInstallationDiscoveryResponse(
        installation_id=metadata.installation_id,
        account_login=metadata.account_login,
        account_type=metadata.account_type,
    )
