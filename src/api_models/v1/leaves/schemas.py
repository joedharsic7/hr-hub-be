from typing import Literal, Optional
from pydantic import BaseModel, Field

LeaveTypeEnum = Literal["CASUAL", "SICK", "EARNED", "WFH", "COMP_OFF"]
LeaveStatusEnum = Literal["pending", "approved", "rejected", "cancelled"]


class LeaveRequestCreate(BaseModel):
    leave_type: LeaveTypeEnum
    start_date: str = Field(..., description="YYYY-MM-DD")
    end_date: str = Field(..., description="YYYY-MM-DD")
    reason: str = Field(..., min_length=1)


class LeaveRequestUpdate(BaseModel):
    leave_type: Optional[LeaveTypeEnum] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    reason: Optional[str] = None
    status: Optional[LeaveStatusEnum] = None
    rejection_reason: Optional[str] = None
