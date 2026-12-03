from typing import Any

from fastapi import APIRouter, Depends

from src.service.analytics.analytics_service import AnalyticsService
from src.service.jwt_dependency import CurrentUser, get_auth_dependency

router = APIRouter(tags=["Analytics"])
require_analytics_access = get_auth_dependency("analytics")


@router.get("/analytics/dashboard/")
def analytics_dashboard(current_user: CurrentUser = Depends(require_analytics_access)):
    return AnalyticsService.get_dashboard_data()
