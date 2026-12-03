from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse

from src.api_models.v1.attendance.schemas import ClockActionRequest
from src.service.attendance.attendance_service import AttendanceService
from src.service.jwt_dependency import CurrentUser, get_auth_dependency

router = APIRouter(tags=["Attendance"])
require_attendance_access = get_auth_dependency("attendance")


@router.get("/attendance/")
def list_attendance(
    page: Optional[int] = Query(default=None, ge=1),
    page_size: Optional[int] = Query(default=None, ge=1, le=100),
    current_user: CurrentUser = Depends(require_attendance_access),
):
    return AttendanceService.get_logs(current_user, page=page, page_size=page_size)


@router.post("/attendance/clock-in/")
def clock_in(
    payload: ClockActionRequest = ClockActionRequest(),
    current_user: CurrentUser = Depends(require_attendance_access),
):
    try:
        return AttendanceService.clock_in(current_user, payload.latitude, payload.longitude)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": str(ve)})


@router.post("/attendance/clock-out/")
def clock_out(
    payload: ClockActionRequest = ClockActionRequest(),
    current_user: CurrentUser = Depends(require_attendance_access),
):
    try:
        return AttendanceService.clock_out(current_user, payload.latitude, payload.longitude)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": str(ve)})
