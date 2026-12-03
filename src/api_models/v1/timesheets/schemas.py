from typing import Literal, Optional
from pydantic import BaseModel, Field, model_validator


WorkType = Literal[
    "working",
    "weekend",
    "holiday",
    "half_day_leave",
    "full_day_leave",
]


class TimesheetCreateRequest(BaseModel):
    user_project: str
    date: str = Field(..., description="ISO date YYYY-MM-DD")
    task_name: Optional[str] = Field(default=None, max_length=100)
    description: str = ""
    duration: Optional[float] = None
    work_type: WorkType = "working"

    @model_validator(mode="after")
    def check_work_fields(self):
        if self.work_type not in ("full_day_leave", "half_day_leave"):
            if not self.task_name:
                raise ValueError("task_name is required for work entries.")
            if self.duration is None:
                raise ValueError("duration is required for work entries.")
        return self


class TimesheetUpdateRequest(BaseModel):
    user_project: Optional[str] = None
    date: Optional[str] = None
    task_name: Optional[str] = Field(default=None, max_length=100)
    description: Optional[str] = None
    duration: Optional[float] = None
    work_type: Optional[WorkType] = None


class TimesheetReminderRequest(BaseModel):
    dry_run: bool = False
