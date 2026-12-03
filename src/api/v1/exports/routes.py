from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from src.service.exports.export_service import ExportService
from src.service.jwt_dependency import CurrentUser, get_auth_dependency

router = APIRouter(tags=["Exports"])
require_exports_access = get_auth_dependency("exports")


@router.get("/exports/attendance/")
def export_attendance(
    format: str = Query(default="csv"),
    current_user: CurrentUser = Depends(require_exports_access),
):
    format_type = format.lower()

    if format_type == "excel":
        buffer = ExportService.export_attendance_excel(current_user)
        return Response(
            content=buffer.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="attendance.xlsx"'},
        )

    if format_type == "pdf":
        buffer = ExportService.export_attendance_pdf(current_user)
        return Response(
            content=buffer.getvalue(),
            media_type="application/pdf",
        )

    buffer = ExportService.export_attendance_csv(current_user)
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="attendance.csv"'},
    )


@router.get("/exports/leaves/")
def export_leaves(current_user: CurrentUser = Depends(require_exports_access)):
    buffer = ExportService.export_leaves_csv(current_user)
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="leaves.csv"'},
    )
