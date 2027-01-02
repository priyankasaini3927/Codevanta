import ipaddress
import json
import math
import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE_PATH = BACKEND_DIR / ".env"
MAX_ANALYSIS_TOOL_CONCURRENCY = 8
# PyMySQL rejects connect_timeout values outside this range.
PYMYSQL_MAX_CONNECT_TIMEOUT_SECONDS = 31_536_000
# Configuration heuristic: heartbeat attempt budgets stay at most half of the
# shutdown grace and lease windows. These are not hard real-time deadlines.
_WORKER_DB_TIMEOUT_HEURISTIC_FACTOR = 2
# Hard upper bound on retries after the initial Groq inference request.
MAX_ANALYSIS_PROVIDER_RETRIES = 5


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

    # Analysis Engine
    ANALYSIS_PROVIDER: Literal["noop", "groq"] = "noop"
    ANALYSIS_GROQ_API_KEY: SecretStr = SecretStr("")
    ANALYSIS_GROQ_MODEL: str = "openai/gpt-oss-120b"
    ANALYSIS_PROVIDER_TIMEOUT_SECONDS: int = 20
    ANALYSIS_PROVIDER_MAX_RETRIES: int = 2
    ANALYSIS_MAX_FILES: int = 250
    ANALYSIS_MAX_RAW_FINDINGS: int = 1_000
    ANALYSIS_MAX_PERSISTED_FINDINGS: int = 500
    ANALYSIS_RUFF_EXECUTABLE: str = "ruff"
    ANALYSIS_BANDIT_EXECUTABLE: str = "bandit"
    ANALYSIS_RUFF_SELECT: str = "E4,E7,E9,F,B,S"
    ANALYSIS_TOOL_TIMEOUT_SECONDS: int = 30
    ANALYSIS_TOTAL_STATIC_TIMEOUT_SECONDS: int = 300
    ANALYSIS_TOOL_OUTPUT_LIMIT_BYTES: int = 2_097_152
    ANALYSIS_TOOL_CONCURRENCY: int = 2

    # Worker
    WORKER_POLL_INTERVAL_SECONDS: float = 5
    WORKER_LEASE_SECONDS: int = 300
    WORKER_SHUTDOWN_GRACE_SECONDS: int = 30
    WORKER_ID: str = ""

    # Worker-owned database engine (recovery, claim, handlers, terminal persistence)
    WORKER_DB_CONNECT_TIMEOUT_SECONDS: float = 10
    WORKER_DB_READ_TIMEOUT_SECONDS: float = 60
    WORKER_DB_WRITE_TIMEOUT_SECONDS: float = 60
    WORKER_DB_POOL_TIMEOUT_SECONDS: float = 10
    WORKER_DB_POOL_SIZE: int = 3
    WORKER_DB_MAX_OVERFLOW: int = 5

    # Isolated heartbeat engine (tight driver I/O timeouts and dedicated small pool)
    WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS: float = 2
    WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS: float = 2
    WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS: float = 2
    WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS: float = 1
    WORKER_HEARTBEAT_POOL_SIZE: int = 1
    WORKER_HEARTBEAT_MAX_OVERFLOW: int = 0

    DATABASE_URL: str

    @property
    def effective_session_cookie_secure(self) -> bool:
        """Always enforce Secure cookies in production."""
        return self.SESSION_COOKIE_SECURE or self.APP_ENV == "production"

    @property
    def effective_session_cookie_httponly(self) -> bool:
        """Always enforce HttpOnly session cookies in production."""
        return self.SESSION_COOKIE_HTTPONLY or self.APP_ENV == "production"

    @field_validator("ANALYSIS_TOOL_CONCURRENCY", mode="before")
    @classmethod
    def validate_analysis_tool_concurrency(cls, value: object) -> object:
        """Reject booleans before integer coercion."""

        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004
                "ANALYSIS_TOOL_CONCURRENCY must be an integer"
            )

        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())

        return value

    @field_validator(
        "ANALYSIS_PROVIDER_TIMEOUT_SECONDS",
        "ANALYSIS_PROVIDER_MAX_RETRIES",
        mode="before",
    )
    @classmethod
    def validate_analysis_provider_int_fields(cls, value: object, info) -> object:
        """Reject booleans and accept integer strings for provider settings."""

        field_name = info.field_name

        if isinstance(value, bool):
            raise TypeError(f"{field_name} must be an integer")

        if isinstance(value, str):
            stripped = value.strip()
            if re.fullmatch(r"[+-]?\d+", stripped):
                return int(stripped)

        return value

    @field_validator("ANALYSIS_GROQ_MODEL")
    @classmethod
    def validate_analysis_groq_model(cls, value: str) -> str:
        """Validate model identifiers without echoing the supplied value."""

        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", value):
            raise ValueError("ANALYSIS_GROQ_MODEL must be a valid model identifier")

        return value

    @field_validator(
        "WORKER_POLL_INTERVAL_SECONDS",
        "WORKER_LEASE_SECONDS",
        "WORKER_SHUTDOWN_GRACE_SECONDS",
        "WORKER_DB_CONNECT_TIMEOUT_SECONDS",
        "WORKER_DB_READ_TIMEOUT_SECONDS",
        "WORKER_DB_WRITE_TIMEOUT_SECONDS",
        "WORKER_DB_POOL_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS",
        mode="before",
    )
    @classmethod
    def validate_worker_numeric_fields(cls, value: object, info) -> object:
        """Reject booleans and invalid numeric strings."""

        field_name = info.field_name

        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004
                f"{field_name} must be a number"
            )

        if isinstance(value, str):
            stripped = value.strip()

            if not stripped:
                raise ValueError(f"{field_name} must be a valid number")

            if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", stripped):
                if "." in stripped:
                    return float(stripped)
                return int(stripped)

            raise ValueError(f"{field_name} must be a valid number")

        return value

    @field_validator(
        "WORKER_DB_POOL_SIZE",
        "WORKER_DB_MAX_OVERFLOW",
        "WORKER_HEARTBEAT_POOL_SIZE",
        "WORKER_HEARTBEAT_MAX_OVERFLOW",
        mode="before",
    )
    @classmethod
    def validate_worker_pool_int_fields(cls, value: object, info) -> object:
        """Reject booleans and accept integer strings for pool sizing fields."""

        field_name = info.field_name

        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004
                f"{field_name} must be an integer"
            )

        if isinstance(value, str):
            stripped = value.strip()
            if re.fullmatch(r"[+-]?\d+", stripped):
                return int(stripped)
            raise ValueError(f"{field_name} must be an integer")

        return value

    @field_validator("WORKER_ID", mode="before")
    @classmethod
    def normalize_worker_id(cls, value: object) -> object:
        """Normalize worker ID without exposing the provided value."""

        if value is None:
            return ""

        if not isinstance(value, str):
            raise TypeError("WORKER_ID must be a string")

        return value.strip()

    @field_validator("TOKEN_ENCRYPTION_KEY")
    @classmethod
    def validate_token_encryption_key(cls, value: str) -> str:
        """Reject malformed Fernet keys without exposing their value."""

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
        """Parse and validate explicit CORS origins."""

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
                value = [
                    origin.strip() for origin in stripped.split(",") if origin.strip()
                ]

        if not isinstance(value, list):
            raise TypeError("CORS_ORIGINS must be a list or comma-separated string")

        origins: list[str] = []

        for origin in value:
            if not isinstance(origin, str):
                raise TypeError("CORS_ORIGINS entries must be strings")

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
            raise ValueError(
                "GITHUB_INSTALLATION_TOKEN_REFRESH_SKEW_SECONDS must not be negative"
            )

        if self.GITHUB_INSTALLATION_SETUP_STATE_EXPIRE_MINUTES <= 0:
            raise ValueError(
                "GITHUB_INSTALLATION_SETUP_STATE_EXPIRE_MINUTES must be positive"
            )

        for name in (
            "ANALYSIS_MAX_FILES",
            "ANALYSIS_MAX_RAW_FINDINGS",
            "ANALYSIS_MAX_PERSISTED_FINDINGS",
            "ANALYSIS_TOOL_TIMEOUT_SECONDS",
            "ANALYSIS_TOTAL_STATIC_TIMEOUT_SECONDS",
            "ANALYSIS_TOOL_OUTPUT_LIMIT_BYTES",
            "ANALYSIS_TOOL_CONCURRENCY",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")

        if self.ANALYSIS_TOOL_CONCURRENCY > MAX_ANALYSIS_TOOL_CONCURRENCY:
            raise ValueError(
                "ANALYSIS_TOOL_CONCURRENCY cannot exceed "
                f"{MAX_ANALYSIS_TOOL_CONCURRENCY}"
            )

        if self.ANALYSIS_MAX_PERSISTED_FINDINGS > self.ANALYSIS_MAX_RAW_FINDINGS:
            raise ValueError(
                "ANALYSIS_MAX_PERSISTED_FINDINGS cannot exceed "
                "ANALYSIS_MAX_RAW_FINDINGS"
            )

        if self.ANALYSIS_RUFF_SELECT != "E4,E7,E9,F,B,S":
            raise ValueError("ANALYSIS_RUFF_SELECT must be E4,E7,E9,F,B,S")

        if not self.ANALYSIS_RUFF_EXECUTABLE or not self.ANALYSIS_BANDIT_EXECUTABLE:
            raise ValueError("analysis tool executables must be non-empty")

        if self.WORKER_POLL_INTERVAL_SECONDS <= 0:
            raise ValueError("WORKER_POLL_INTERVAL_SECONDS must be greater than zero")

        if self.WORKER_POLL_INTERVAL_SECONDS > 60:
            raise ValueError("WORKER_POLL_INTERVAL_SECONDS cannot exceed 60 seconds")

        if self.WORKER_LEASE_SECONDS <= 0:
            raise ValueError("WORKER_LEASE_SECONDS must be greater than zero")

        if self.WORKER_LEASE_SECONDS > 3600:
            raise ValueError("WORKER_LEASE_SECONDS cannot exceed 3600 seconds")

        if self.WORKER_LEASE_SECONDS <= self.WORKER_POLL_INTERVAL_SECONDS:
            raise ValueError(
                "WORKER_LEASE_SECONDS must be greater than WORKER_POLL_INTERVAL_SECONDS"
            )

        if self.WORKER_SHUTDOWN_GRACE_SECONDS < 0:
            raise ValueError(
                "WORKER_SHUTDOWN_GRACE_SECONDS must be between 0 and 300 seconds"
            )

        if self.WORKER_SHUTDOWN_GRACE_SECONDS > 300:
            raise ValueError(
                "WORKER_SHUTDOWN_GRACE_SECONDS must be between 0 and 300 seconds"
            )

        if self.WORKER_ID:
            if len(self.WORKER_ID) > 64:
                raise ValueError("WORKER_ID must be 64 characters or fewer")

            if not re.fullmatch(r"[A-Za-z0-9._:-]+", self.WORKER_ID):
                raise ValueError("WORKER_ID contains invalid characters")

        return self

    @model_validator(mode="after")
    def validate_worker_database_timeouts(self) -> "Settings":
        """Validate isolated worker/heartbeat engine timeouts and pool sizing.

        PyMySQL socket timeouts are per socket operation, not end-to-end thread
        deadlines; the budget checks below are conservative configuration
        heuristics only.
        """

        timeout_fields = (
            "WORKER_DB_CONNECT_TIMEOUT_SECONDS",
            "WORKER_DB_READ_TIMEOUT_SECONDS",
            "WORKER_DB_WRITE_TIMEOUT_SECONDS",
            "WORKER_DB_POOL_TIMEOUT_SECONDS",
            "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS",
            "WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS",
            "WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS",
            "WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS",
        )
        for field_name in timeout_fields:
            value = getattr(self, field_name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{field_name} must be finite and positive")

        for field_name in (
            "WORKER_DB_CONNECT_TIMEOUT_SECONDS",
            "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS",
        ):
            if getattr(self, field_name) > PYMYSQL_MAX_CONNECT_TIMEOUT_SECONDS:
                raise ValueError(
                    f"{field_name} cannot exceed {PYMYSQL_MAX_CONNECT_TIMEOUT_SECONDS} seconds"
                )

        for field_name in (
            "WORKER_DB_POOL_SIZE",
            "WORKER_HEARTBEAT_POOL_SIZE",
        ):
            if getattr(self, field_name) < 1:
                raise ValueError(f"{field_name} must be at least 1")

        for field_name in (
            "WORKER_DB_MAX_OVERFLOW",
            "WORKER_HEARTBEAT_MAX_OVERFLOW",
        ):
            if getattr(self, field_name) < 0:
                raise ValueError(f"{field_name} must be nonnegative")

        # connect_args supply these PyMySQL timeouts; URL query duplicates
        # would silently collide or raise TypeError inside pymysql.connect.
        query_keys = set(parse_qs(urlsplit(self.DATABASE_URL).query))
        duplicate_timeout_args = query_keys.intersection(
            {"connect_timeout", "read_timeout", "write_timeout"}
        )
        if duplicate_timeout_args:
            raise ValueError(
                "DATABASE_URL must not specify "
                + ", ".join(sorted(duplicate_timeout_args))
                + " when worker connect_args configure PyMySQL timeouts"
            )

        heartbeat_budget = (
            self.WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS
            + self.WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS
            + self.WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS
            + self.WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS
        )
        if (
            heartbeat_budget * _WORKER_DB_TIMEOUT_HEURISTIC_FACTOR
            > self.WORKER_LEASE_SECONDS
        ):
            raise ValueError(
                "WORKER_HEARTBEAT timeout values are too large for WORKER_LEASE_SECONDS"
            )
        # WORKER_SHUTDOWN_GRACE_SECONDS == 0 disables graceful draining entirely.
        if self.WORKER_SHUTDOWN_GRACE_SECONDS > 0:
            if (
                heartbeat_budget * _WORKER_DB_TIMEOUT_HEURISTIC_FACTOR
                > self.WORKER_SHUTDOWN_GRACE_SECONDS
            ):
                raise ValueError(
                    "WORKER_HEARTBEAT timeout values are too large for "
                    "WORKER_SHUTDOWN_GRACE_SECONDS"
                )
            if (
                self.WORKER_DB_POOL_TIMEOUT_SECONDS
                >= self.WORKER_SHUTDOWN_GRACE_SECONDS
            ):
                raise ValueError(
                    "WORKER_DB_POOL_TIMEOUT_SECONDS must be smaller than "
                    "WORKER_SHUTDOWN_GRACE_SECONDS"
                )

        return self

    @model_validator(mode="after")
    def validate_analysis_provider_settings(self) -> "Settings":
        if self.ANALYSIS_PROVIDER_TIMEOUT_SECONDS <= 0:
            raise ValueError("ANALYSIS_PROVIDER_TIMEOUT_SECONDS must be positive")

        if self.ANALYSIS_PROVIDER_MAX_RETRIES < 0:
            raise ValueError("ANALYSIS_PROVIDER_MAX_RETRIES must not be negative")

        if self.ANALYSIS_PROVIDER_MAX_RETRIES > MAX_ANALYSIS_PROVIDER_RETRIES:
            raise ValueError(
                "ANALYSIS_PROVIDER_MAX_RETRIES cannot exceed "
                f"{MAX_ANALYSIS_PROVIDER_RETRIES}"
            )

        if self.ANALYSIS_PROVIDER == "groq" and (
            not isinstance(self.ANALYSIS_GROQ_API_KEY, SecretStr)
            or not self.ANALYSIS_GROQ_API_KEY.get_secret_value().strip()
        ):
            raise ValueError(
                "ANALYSIS_GROQ_API_KEY is required when ANALYSIS_PROVIDER is groq"
            )

        return self

    model_config = SettingsConfigDict(
        env_file=ENV_FILE_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
