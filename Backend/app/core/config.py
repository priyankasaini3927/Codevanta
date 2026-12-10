import json
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE_PATH = BACKEND_DIR / ".env"


class Settings(BaseSettings):
    APP_NAME: str = "Codevanta"
    APP_ENV: Literal["development", "staging", "production"] = "development"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False
    SQL_ECHO: bool = False
    API_V1_PREFIX: str = "/api/v1"
    CORS_ORIGINS: Annotated[list[str], NoDecode] = ["http://localhost:5173"]
    FRONTEND_URL: str = "http://localhost:5173"

    # GitHub App & User Authorization
    GITHUB_APP_ID: str = ""
    GITHUB_APP_SLUG: str = ""
    GITHUB_CLIENT_ID: str = ""
    GITHUB_CLIENT_SECRET: str = ""
    GITHUB_OAUTH_CALLBACK_URL: str = "http://localhost:8000/api/v1/auth/github/callback"
    GITHUB_OAUTH_SCOPE: str = "read:user"
    OAUTH_STATE_EXPIRE_MINUTES: int = 10
    GITHUB_SETUP_URL: str = "http://localhost:8000/api/v1/installations/github/setup"

    # Encryption & Session Cookies
    TOKEN_ENCRYPTION_KEY: str = ""
    SESSION_COOKIE_NAME: str = "codevanta_session"
    CSRF_COOKIE_NAME: str = "codevanta_csrf"
    SESSION_EXPIRE_MINUTES: int = 10080
    SESSION_ACTIVITY_UPDATE_MINUTES: int = 15
    SESSION_COOKIE_SECURE: bool = False
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"

    DATABASE_URL: str

    @property
    def effective_session_cookie_secure(self) -> bool:
        """Always enforce Secure cookies in production."""
        return self.SESSION_COOKIE_SECURE or self.APP_ENV == "production"

    @property
    def effective_session_cookie_httponly(self) -> bool:
        """Always enforce HttpOnly session cookies in production."""
        return self.SESSION_COOKIE_HTTPONLY or self.APP_ENV == "production"

    @field_validator("TOKEN_ENCRYPTION_KEY")
    @classmethod
    def validate_token_encryption_key(cls, value: str) -> str:
        """Reject malformed configured Fernet keys without exposing their value."""
        if not value:
            return value
        try:
            Fernet(value.encode("utf-8"))
        except (TypeError, ValueError) as exc:
            raise ValueError("TOKEN_ENCRYPTION_KEY must be a valid Fernet key") from exc
        return value

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ORIGINS JSON value must be a list")
                value = parsed
            else:
                value = [origin.strip() for origin in stripped.split(",") if origin.strip()]

        if not isinstance(value, list):
            raise ValueError("CORS_ORIGINS must be a list or comma-separated string")

        origins: list[str] = []
        for origin in value:
            if not isinstance(origin, str):
                raise ValueError("CORS_ORIGINS entries must be strings")
            normalized = origin.strip()
            if not normalized or normalized == "*":
                raise ValueError("CORS_ORIGINS must contain explicit origins")
            parsed = urlsplit(normalized)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
                or parsed.path not in {"", "/"}
            ):
                raise ValueError("CORS_ORIGINS contains an invalid origin")
            origins.append(normalized.rstrip("/"))
        return origins

    @model_validator(mode="after")
    def validate_cookie_security(self) -> "Settings":
        if (
            self.SESSION_COOKIE_SAMESITE == "none"
            and not self.effective_session_cookie_secure
        ):
            raise ValueError("SameSite=None requires Secure session cookies")
        if self.SESSION_ACTIVITY_UPDATE_MINUTES <= 0:
            raise ValueError("SESSION_ACTIVITY_UPDATE_MINUTES must be positive")
        return self

    model_config = SettingsConfigDict(
        env_file=ENV_FILE_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
