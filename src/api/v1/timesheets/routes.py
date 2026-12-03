import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import JSONResponse

from src.api_models.v1.timesheets.schemas import (
    TimesheetCreateRequest,
    TimesheetReminderRequest,
    TimesheetUpdateRequest,
)
from src.service.jwt_dependency import CurrentUser, get_auth_dependency
from src.service.timesheets.timesheet_service import TimesheetService

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Timesheets"])
require_timesheets_access = get_auth_dependency("timesheets")
require_admin_timesheets_access = get_auth_dependency("admin_timesheets")


@router.get("/timesheets/")
def list_timesheets(
    month_year: Optional[str] = Query(default=None),
    month: Optional[int] = Query(default=None),
    year: Optional[int] = Query(default=None),
    user_project: Optional[str] = Query(default=None),
    user_project_id: Optional[str] = Query(default=None),
    project_id: Optional[str] = Query(default=None),
    work_type: Optional[str] = Query(default=None),
    current_user: CurrentUser = Depends(require_timesheets_access),
):
    return TimesheetService.get_timesheets(
        user=current_user,
        month_year=month_year,
        month=month,
        year=year,
        user_project=user_project or user_project_id,
        project_id=project_id,
        work_type=work_type,
    )


@router.post("/timesheets/", status_code=status.HTTP_201_CREATED)
def create_timesheet(
    payload: TimesheetCreateRequest,
    current_user: CurrentUser = Depends(require_timesheets_access),
):
    try:
        created = TimesheetService.create_timesheet(current_user, payload.model_dump())
        return JSONResponse(status_code=status.HTTP_201_CREATED, content=created)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})


@router.get("/timesheets/{pk}/")
def get_timesheet_detail(
    pk: str,
    current_user: CurrentUser = Depends(require_timesheets_access),
):
    ts = TimesheetService.get_timesheet_for_user(pk, current_user)
    if not ts:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": "Timesheet not found or access denied"},
        )
    return ts


@router.patch("/timesheets/{pk}/")
def update_timesheet_detail(
    pk: str,
    payload: TimesheetUpdateRequest,
    current_user: CurrentUser = Depends(require_timesheets_access),
):
    try:
        return TimesheetService.update_timesheet(
            pk, current_user, payload.model_dump(exclude_unset=True)
        )
    except (ValueError, LookupError) as exc:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(exc)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})


@router.delete("/timesheets/{pk}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_timesheet_detail(
    pk: str,
    current_user: CurrentUser = Depends(require_timesheets_access),
):
    try:
        TimesheetService.delete_timesheet(pk, current_user)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})


@router.get("/user-timesheets/")
def user_timesheet_list(current_user: CurrentUser = Depends(require_timesheets_access)):
    return TimesheetService.get_user_timesheet_list(current_user)


@router.post("/send-timesheet-reminders/")
def send_timesheet_reminders(
    payload: TimesheetReminderRequest = TimesheetReminderRequest(),
    current_user: CurrentUser = Depends(require_admin_timesheets_access),
):
    try:
        result = TimesheetService.trigger_reminders(dry_run=payload.dry_run)
        return {
            "status": "success",
            "message": (
                f"Reminder run complete — "
                f"sent: {result['emails_sent']}, "
                f"skipped (no missing days): {result['emails_skipped']}, "
                f"failed: {result['emails_failed']}"
            ),
            **result,
        }
    except Exception as exc:
        logger.error("Timesheet reminder trigger error: %s", str(exc))
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": str(exc)},
        )
