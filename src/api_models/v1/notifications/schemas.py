from typing import Literal
from pydantic import BaseModel


NotificationType = Literal[
    "leave_approved",
    "leave_rejected",
    "project_assigned",
    "timesheet_reminder",
    "new_employee",
    "password_expiry",
    "work_anniversary",
    "birthday",
    "system_announcement",
]


class NotificationOut(BaseModel):
    id: str
    user: str
    notification_type: NotificationType
    title: str
    message: str
    is_read: bool
    created_at: str
