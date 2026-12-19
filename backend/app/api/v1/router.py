from fastapi import APIRouter

from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.documents import router as documents_router
from app.api.v1.endpoints.ingest import router as ingest_router
from app.api.v1.endpoints.monitoring import router as monitoring_router
from app.api.v1.endpoints.reports import router as reports_router
from app.api.v1.endpoints.runs import router as runs_router
from app.api.v1.endpoints.system import router as system_router
from app.api.v1.endpoints.tree import router as tree_router
from app.api.v1.endpoints.users import router as users_router

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(auth_router)
api_router.include_router(users_router)
api_router.include_router(tree_router)
api_router.include_router(documents_router)
api_router.include_router(ingest_router)
api_router.include_router(system_router)
api_router.include_router(reports_router)
api_router.include_router(runs_router)
api_router.include_router(monitoring_router)
