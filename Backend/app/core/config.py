import ipaddress
import json
import re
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
    FRONTEND_URL: str = "http://localhost:5173/dashboard"

    # GitHub App & User Authorization
    GITHUB_APP_ID: str = ""
    GITHUB_APP_SLUG: str = ""
    GITHUB_APP_PRIVATE_KEY_PATH: str = ""
    GITHUB_APP_WEBHOOK_SECRET: str = ""
    GITHUB_API_BASE_URL: str = "https://api.github.com"
    GITHUB_API_VERSION: str = "2022-11-28"
    GITHUB_INSTALLATION_TOKEN_REFRESH_SKEW_SECONDS: int = 300
    GITHUB_CLIENT_ID: str = ""
    GITHUB_CLIENT_SECRET: str = ""
    GITHUB_OAUTH_CALLBACK_URL: str = "http://localhost:8000/api/v1/auth/github/callback"
    GITHUB_OAUTH_SCOPE: str = "read:user"
    OAUTH_STATE_EXPIRE_MINUTES: int = 10
    GITHUB_SETUP_URL: str = "http://localhost:8000/api/v1/installations/github/setup"
    GITHUB_INSTALLATION_SETUP_STATE_EXPIRE_MINUTES: int = 10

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
            try:
                parsed = urlsplit(normalized)
                hostname = parsed.hostname
                port = parsed.port
            except ValueError as exc:
                raise ValueError("CORS_ORIGINS contains an invalid origin") from exc

            if (
                parsed.scheme.lower() not in {"http", "https"}
                or not parsed.netloc
                or not hostname
                or "*" in hostname
                or any(character.isspace() for character in parsed.netloc)
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or "?" in normalized
                or "#" in normalized
                or parsed.path not in {"", "/"}
                or (parsed.netloc.endswith(":") and port is None)
            ):
                raise ValueError("CORS_ORIGINS contains an invalid origin")

            try:
                ipaddress.ip_address(hostname)
            except ValueError:
                try:
                    ascii_hostname = hostname.encode("idna").decode("ascii")
                except UnicodeError as exc:
                    raise ValueError("CORS_ORIGINS contains an invalid origin") from exc
                labels = ascii_hostname.rstrip(".").split(".")
                if (
                    not ascii_hostname
                    or len(ascii_hostname) > 253
                    or any(
                        not re.fullmatch(
                            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",
                            label,
                        )
                        for label in labels
                    )
                ):
                    raise ValueError("CORS_ORIGINS contains an invalid origin")
            if port is not None and not 1 <= port <= 65535:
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
        if self.GITHUB_INSTALLATION_TOKEN_REFRESH_SKEW_SECONDS < 0:
            raise ValueError("GITHUB_INSTALLATION_TOKEN_REFRESH_SKEW_SECONDS must not be negative")
        if self.GITHUB_INSTALLATION_SETUP_STATE_EXPIRE_MINUTES <= 0:
            raise ValueError("GITHUB_INSTALLATION_SETUP_STATE_EXPIRE_MINUTES must be positive")
        return self

    model_config = SettingsConfigDict(
        env_file=ENV_FILE_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
