from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.auth import validate_csrf_request
from app.api.v1.router import api_router
from app.core.config import Settings, settings
from app.core.exceptions import CSRFError, register_exception_handlers
from app.core.logging import configure_logging
from app.schemas.common import APIResponse
from app.services.github_api_client import GitHubApiClient


def create_app(app_settings: Settings = settings) -> FastAPI:
    """Create and configure the FastAPI application."""
    configure_logging(debug=app_settings.DEBUG)

    is_production = app_settings.APP_ENV == "production"

    application = FastAPI(
        title=f"{app_settings.APP_NAME} API",
        description="AI-powered Continuous Repository Maintenance Assistant",
        version=app_settings.APP_VERSION,
        debug=app_settings.DEBUG,
        docs_url=None if is_production else "/docs",
        redoc_url=None if is_production else "/redoc",
        openapi_url=None if is_production else "/openapi.json",
    )
    application.state.settings = app_settings
    # One shared client (and InstallationTokenCache) for the process lifetime.
    application.state.github_api_client = GitHubApiClient(app_settings)

    @application.middleware("http")
    async def enforce_cookie_csrf(request: Request, call_next):
        safe_methods = {"GET", "HEAD", "OPTIONS", "TRACE"}
        api_prefix = app_settings.API_V1_PREFIX.rstrip("/")
        request_path = request.url.path
        is_api_request = request_path == api_prefix or request_path.startswith(
            f"{api_prefix}/"
        )
        has_session_cookie = bool(request.cookies.get(app_settings.SESSION_COOKIE_NAME))
        if (
            is_api_request
            and request.method.upper() not in safe_methods
            and has_session_cookie
        ):
            try:
                validate_csrf_request(request)
            except CSRFError as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content=APIResponse.fail(
                        code=exc.code, message=exc.message
                    ).model_dump(),
                )
        return await call_next(request)

    register_exception_handlers(application)

    application.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
    )

    application.include_router(api_router, prefix=app_settings.API_V1_PREFIX)

    @application.get(
        "/",
        response_model=APIResponse[dict[str, str]],
        tags=["System"],
    )
    def root() -> APIResponse[dict[str, str]]:
        return APIResponse.ok(
            data={
                "service": f"{app_settings.APP_NAME} API",
                "version": app_settings.APP_VERSION,
            },
            message=f"Welcome to {app_settings.APP_NAME} API",
        )

    return application


app = create_app()
