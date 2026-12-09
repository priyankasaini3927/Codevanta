from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.common import APIResponse
from app.services.system_service import SystemService

router = APIRouter()


@router.get(
    "/database",
    response_model=APIResponse[dict[str, str]],
)
def database_status(
    db: Session = Depends(get_db),
    service: SystemService = Depends(SystemService),
) -> APIResponse[dict[str, str]]:
    return APIResponse.ok(
        data=service.check_database(db),
        message="Database connection is healthy",
    )
