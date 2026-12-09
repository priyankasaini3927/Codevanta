from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import DatabaseError
from app.core.logging import get_logger

logger = get_logger(__name__)


class SystemService:
    """Service for system health and database connectivity checks."""

    def get_health_status(self, app_name: str | None = None) -> dict[str, str]:
        resolved_name = app_name or settings.APP_NAME
        return {
            "status": "healthy",
            "service": f"{resolved_name} API",
        }

    def check_database(self, db: Session) -> dict[str, str]:
        try:
            result = db.execute(text("SELECT DATABASE()"))
            database_name = result.scalar() or "unknown"
        except SQLAlchemyError as exc:
            logger.error(
                "Database connectivity check failed: %s",
                type(exc).__name__,
            )
            raise DatabaseError() from exc

        return {
            "database": str(database_name),
            "status": "connected",
        }
