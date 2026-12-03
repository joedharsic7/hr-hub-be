from typing import Literal, Optional
from pydantic import BaseModel, EmailStr, Field


class CompanyCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    email: Optional[EmailStr] = None
    phone: str = ""
    address: str = ""
    industry: str = ""
    prefix: Optional[str] = Field(default=None, max_length=6)

    # Optional initial super_admin (company can be created standalone first)
    super_admin_email: Optional[EmailStr] = None
    super_admin_first_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    super_admin_last_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    super_admin_password: Optional[str] = Field(default=None, min_length=8)
    super_admin_designation: str = "Company Super Admin"


class CompanyUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    email: Optional[EmailStr] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    industry: Optional[str] = None
    status: Optional[Literal["active", "inactive", "suspended"]] = None


class CompanyMemberCreateRequest(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(default="", max_length=100)
    email: EmailStr
    designation: str = ""
    role: Literal["super_admin", "admin", "user"] = "user"
    date_of_joining: Optional[str] = None
    password: Optional[str] = Field(default=None, min_length=8)
