from fastapi import APIRouter

from src.api.v1.admin_dashboard.routes import router as admin_dashboard_router
from src.api.v1.analytics.routes import router as analytics_router
from src.api.v1.attendance.routes import router as attendance_router
from src.api.v1.auth.routes import router as auth_router
from src.api.v1.companies.routes import router as companies_router
from src.api.v1.exports.routes import router as exports_router
from src.api.v1.helathcheck import api_v1_router as healthcheck_router
from src.api.v1.leaves.routes import router as leaves_router
from src.api.v1.notifications.routes import router as notifications_router
from src.api.v1.projects.routes import router as projects_router
from src.api.v1.search.routes import router as search_router
from src.api.v1.timesheets.routes import router as timesheets_router
from src.api.v1.users.routes import router as users_router

api_v1_router = APIRouter()
api_v1_router.include_router(auth_router)
api_v1_router.include_router(companies_router)
api_v1_router.include_router(users_router)
api_v1_router.include_router(projects_router)
api_v1_router.include_router(timesheets_router)
api_v1_router.include_router(leaves_router)
api_v1_router.include_router(attendance_router)
api_v1_router.include_router(notifications_router)
api_v1_router.include_router(admin_dashboard_router)
api_v1_router.include_router(analytics_router)
api_v1_router.include_router(exports_router)
api_v1_router.include_router(healthcheck_router)
api_v1_router.include_router(search_router)
