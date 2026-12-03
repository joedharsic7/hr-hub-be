from typing import Literal, Optional
from pydantic import BaseModel, EmailStr, Field


class UpdateProfileRequest(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    designation: Optional[str] = None


class CreateUserRequest(BaseModel):
    email: EmailStr
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(..., min_length=1, max_length=100)
    role: Literal["user", "admin", "super_admin"] = "user"
    designation: str = ""
    date_of_joining: str = Field(..., min_length=1)
    password: Optional[str] = Field(default=None, min_length=8)


class AdminUpdateUserRequest(BaseModel):
    is_active: Optional[bool] = None
    status: Optional[Literal["active", "inactive", "blocked", "suspended"]] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    designation: Optional[str] = None
    role: Optional[Literal["user", "admin", "super_admin"]] = None
