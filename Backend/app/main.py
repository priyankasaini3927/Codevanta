from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.v1.router import api_router
from app.core.config import Settings, settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.schemas.common import APIResponse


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
