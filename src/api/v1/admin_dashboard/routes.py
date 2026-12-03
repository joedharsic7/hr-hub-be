from typing import Any

from fastapi import APIRouter, Depends

from src.service.admin_dashboard.admin_dashboard_service import AdminDashboardService
from src.service.jwt_dependency import CurrentUser, get_auth_dependency

router = APIRouter(tags=["Admin Dashboard"])
require_admin_dashboard_access = get_auth_dependency("admin_dashboard")


@router.get("/admin-dashboard-stats/")
def admin_dashboard_stats(current_user: CurrentUser = Depends(require_admin_dashboard_access)):
    return AdminDashboardService.get_stats(current_user)


@router.get("/admin-recent-activity/")
def admin_recent_activity(current_user: CurrentUser = Depends(require_admin_dashboard_access)):
    return AdminDashboardService.get_recent_activities()


@router.get("/admin-upcoming-anniversaries/")
def admin_upcoming_anniversaries(
    current_user: CurrentUser = Depends(require_admin_dashboard_access),
):
    return AdminDashboardService.get_upcoming_anniversaries()
