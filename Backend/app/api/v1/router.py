from fastapi import APIRouter

from app.api.v1.analysis import router as analysis_router
from app.api.v1.auth import router as auth_router
from app.api.v1.database import router as database_router
from app.api.v1.health import router as health_router
from app.api.v1.installations import router as installations_router
from app.api.v1.issues import router as issues_router
from app.api.v1.pull_requests import router as pull_requests_router
from app.api.v1.webhooks import router as webhooks_router

api_router = APIRouter()

api_router.include_router(auth_router, tags=["Authentication"])
api_router.include_router(analysis_router, tags=["Analysis"])
api_router.include_router(installations_router, tags=["GitHub App Installations"])
api_router.include_router(issues_router, tags=["Issues"])
api_router.include_router(pull_requests_router, tags=["Pull Requests"])
api_router.include_router(webhooks_router, tags=["GitHub Webhooks"])
api_router.include_router(health_router, tags=["Health"])
api_router.include_router(database_router, tags=["Database"])
