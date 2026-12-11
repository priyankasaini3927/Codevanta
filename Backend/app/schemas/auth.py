from pydantic import BaseModel, ConfigDict


class AuthenticatedUser(BaseModel):
    """Safe user details returned for an authenticated browser session."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    github_user_id: int
    username: str
    display_name: str | None
    avatar_url: str | None
