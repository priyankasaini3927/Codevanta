from typing import ClassVar

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger
from app.schemas.common import APIResponse

logger = get_logger(__name__)

_HTTP_STATUS_CODES: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "bad_request",
    status.HTTP_401_UNAUTHORIZED: "unauthorized",
    status.HTTP_403_FORBIDDEN: "forbidden",
    status.HTTP_404_NOT_FOUND: "not_found",
    status.HTTP_405_METHOD_NOT_ALLOWED: "method_not_allowed",
    status.HTTP_409_CONFLICT: "conflict",
    status.HTTP_422_UNPROCESSABLE_CONTENT: "validation_error",
    status.HTTP_429_TOO_MANY_REQUESTS: "rate_limited",
}


class AppException(Exception):
    """Base application exception with HTTP status and safe client message."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    code: str = "app_error"
    message: str = "An application error occurred."
    headers: dict[str, str] | None = None

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.message = message or self.message
        self.code = code or self.code
        self.status_code = status_code or self.status_code
        self.headers = headers if headers is not None else self.headers
        super().__init__(self.message)


class DatabaseError(AppException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "database_error"
    message = "Database service is temporarily unavailable."


class NotFoundError(AppException):
    status_code = status.HTTP_404_NOT_FOUND
    code = "not_found"
    message = "Requested resource was not found."


class UnauthorizedError(AppException):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "unauthorized"
    message = "Authentication is required."
    headers: ClassVar[dict[str, str] | None] = {"WWW-Authenticate": "Bearer"}


class ForbiddenError(AppException):
    status_code = status.HTTP_403_FORBIDDEN
    code = "forbidden"
    message = "You do not have permission to perform this action."


class OAuthStateError(AppException):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "oauth_state_invalid"
    message = "The authorization request is invalid, expired, or has already been used."


class OAuthProviderError(AppException):
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "oauth_provider_error"
    message = "GitHub authorization could not be completed."


class OAuthConfigurationError(AppException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "oauth_configuration_error"
    message = "GitHub authorization is not configured."


class GitHubAppConfigurationError(AppException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "github_app_configuration_error"
    message = "GitHub App authentication is not configured."


class GitHubAppProviderError(AppException):
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "github_app_provider_error"
    message = "GitHub App authorization could not be completed."


class GitHubResourceNotFoundError(GitHubAppProviderError):
    """A provider object is absent, allowing callers to skip only that object.

    This remains a provider error outwardly. Callers handling multiple GitHub
    objects may catch this subtype for a single missing object while still
    propagating authentication, rate-limit, transport and server failures.
    """

    code = "github_resource_not_found"
    message = "The requested GitHub resource was not found."


class InstallationSetupError(AppException):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "installation_setup_invalid"
    message = "The GitHub App installation setup request is invalid, expired, or has already been used."


class GitHubInstallationSuspendedError(InstallationSetupError):
    """Provider reports the installation as suspended; setup must fail closed."""


class WebhookConfigurationError(AppException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "github_webhook_configuration_error"
    message = "GitHub webhooks are not configured."


class WebhookSignatureError(AppException):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "webhook_signature_invalid"
    message = "GitHub webhook signature verification failed."


class WebhookValidationError(AppException):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "webhook_validation_failed"
    message = "GitHub webhook payload is invalid."


class CSRFError(AppException):
    status_code = status.HTTP_403_FORBIDDEN
    code = "csrf_validation_failed"
    message = "CSRF validation failed."


class JobEnqueueValidationError(AppException):
    """An executable-job enqueue request failed validation.

    Messages are deliberately generic: callers often handle user-influenced
    identifiers, and the service never echoes payload values or secrets.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    code = "job_enqueue_invalid"
    message = "The job enqueue request is invalid."


class JobIdempotencyConflictError(AppException):
    """An idempotency key was reused for a different job operation."""

    status_code = status.HTTP_409_CONFLICT
    code = "job_idempotency_conflict"
    message = (
        "The idempotency key is already associated with a different job operation."
    )


def _error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, object]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    payload = APIResponse.fail(
        code=code,
        message=message,
        details=details,
    ).model_dump()
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers=headers,
    )


async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
    if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        logger.error(
            "Application error on %s %s: code=%s status=%s",
            request.method,
            request.url.path,
            exc.code,
            exc.status_code,
        )
    return _error_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        headers=exc.headers,
    )


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        logger.error(
            "HTTP %s on %s %s",
            exc.status_code,
            request.method,
            request.url.path,
        )
        return _error_response(
            status_code=exc.status_code,
            code="internal_error",
            message="An internal server error occurred.",
            headers=exc.headers,
        )

    code = _HTTP_STATUS_CODES.get(exc.status_code, "http_error")
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    return _error_response(
        status_code=exc.status_code,
        code=code,
        message=message,
        headers=exc.headers,
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # Omit submitted input values and raw ctx objects to avoid leaking secrets.
    safe_details: list[dict[str, object]] = [
        {
            "field": ".".join(str(part) for part in err.get("loc", ())),
            "message": err.get("msg", "Invalid value."),
            "type": err.get("type", "value_error"),
        }
        for err in exc.errors()
    ]
    return _error_response(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        code="validation_error",
        message="Request validation failed.",
        details=safe_details,
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception(
        "Unhandled %s on %s %s",
        type(exc).__name__,
        request.method,
        request.url.path,
    )
    return _error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        code="internal_error",
        message="An unexpected internal error occurred.",
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register centralized exception handlers on the FastAPI application."""
    app.add_exception_handler(AppException, app_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)


class AnalysisRunEnqueueInvariantError(AppException):
    """Safe invariant failure for analysis-run enqueue/ensure operations."""

    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    code = "analysis_run_enqueue_invariant_failed"
    message = "Analysis run could not be enqueued safely."


