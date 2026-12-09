from fastapi import APIRouter, Depends, Request

from app.schemas.common import APIResponse
from app.services.system_service import SystemService

router = APIRouter()


@router.get(
    "/health",
    response_model=APIResponse[dict[str, str]],
)
def health_check(
    request: Request,
    service: SystemService = Depends(SystemService),
) -> APIResponse[dict[str, str]]:
    app_settings = getattr(request.app.state, "settings", None)
    app_name = app_settings.APP_NAME if app_settings is not None else None
    resolved_name = app_name or "Codevanta"
    return APIResponse.ok(
        data=service.get_health_status(app_name=app_name),
        message=f"{resolved_name} backend is running",
    )
