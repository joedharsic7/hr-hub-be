import csv
import io
from datetime import datetime
from typing import Any

import openpyxl
from reportlab.pdfgen import canvas

from src.service.attendance.attendance_service import AttendanceService
from src.service.leaves.leave_service import LeaveService


def _fmt_time(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    try:
        return datetime.fromisoformat(iso_str).strftime("%H:%M:%S")
    except ValueError:
        return iso_str


class ExportService:
    @staticmethod
    def export_attendance_excel(user: dict[str, Any]) -> io.BytesIO:
        logs = AttendanceService.get_logs(user)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Attendance"
        ws.append(["Employee", "Date", "Clock In", "Clock Out", "Total Hours", "Late Login", "Early Logout"])

        for log in logs:
            ws.append(
                [
                    log.get("employee_name") or "",
                    str(log.get("date", "")),
                    _fmt_time(log.get("clock_in")),
                    _fmt_time(log.get("clock_out")),
                    log.get("total_working_hours", 0.0),
                    "Yes" if log.get("is_late_login") else "No",
                    "Yes" if log.get("is_early_logout") else "No",
                ]
            )

        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        return buffer

    @staticmethod
    def export_attendance_pdf(user: dict[str, Any]) -> io.BytesIO:
        logs = AttendanceService.get_logs(user)
        buffer = io.BytesIO()
        p = canvas.Canvas(buffer)
        p.drawString(100, 800, "Attendance Report")
        y = 750

        for log in logs:
            p.drawString(
                100,
                y,
                f"{log.get('employee_name') or ''} | {log.get('date', '')} | {log.get('total_working_hours', 0.0)} hrs",
            )
            y -= 20
            if y < 50:
                p.showPage()
                y = 800

        p.showPage()
        p.save()
        buffer.seek(0)
        return buffer

    @staticmethod
    def export_attendance_csv(user: dict[str, Any]) -> io.StringIO:
        logs = AttendanceService.get_logs(user)
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["Employee", "Date", "Clock In", "Clock Out", "Total Hours", "Late Login", "Early Logout"])

        for log in logs:
            writer.writerow(
                [
                    log.get("employee_name") or "",
                    log.get("date", ""),
                    _fmt_time(log.get("clock_in")),
                    _fmt_time(log.get("clock_out")),
                    log.get("total_working_hours", 0.0),
                    bool(log.get("is_late_login")),
                    bool(log.get("is_early_logout")),
                ]
            )

        buffer.seek(0)
        return buffer

    @staticmethod
    def export_leaves_csv(user: dict[str, Any]) -> io.StringIO:
        leaves = LeaveService.get_leave_requests(user)
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["Employee", "Leave Type", "Start Date", "End Date", "Status"])

        for leave in leaves:
            writer.writerow(
                [
                    leave.get("employee_name") or "",
                    leave.get("leave_type", ""),
                    leave.get("start_date", ""),
                    leave.get("end_date", ""),
                    leave.get("status", ""),
                ]
            )

        buffer.seek(0)
        return buffer
