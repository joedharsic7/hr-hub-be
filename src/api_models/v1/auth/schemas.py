from typing import Optional
from pydantic import BaseModel, EmailStr, Field


class UserOut(BaseModel):
    id: str
    user_id: str
    employee_id: str = ""
    org_id: str = "default"
    company_name: str = ""
    name: str
    first_name: str = ""
    last_name: str = ""
    designation: str = ""
    email: EmailStr
    role: str
    is_active: bool = True
    password_changed_at: Optional[str] = None
    date_of_joining: Optional[str] = None


class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(..., min_length=8)
    confirm_password: str = Field(..., min_length=1)
    org_name: Optional[str] = None
    account_type: Optional[str] = None
    company_size: Optional[str] = None
    country: Optional[str] = None
    state: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    job_role: Optional[str] = None
    designation: Optional[str] = None
    industry: Optional[str] = None
    role: Optional[str] = None
    prefix: Optional[str] = Field(default=None, max_length=6)
    date_of_joining: Optional[str] = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1)
    org_id: Optional[str] = None
    url_identifier: Optional[str] = None
    urlidentifier: Optional[str] = None


class GoogleLoginRequest(BaseModel):
    credential: str = Field(..., min_length=1)
    org_id: Optional[str] = None
    url_identifier: Optional[str] = None
    urlidentifier: Optional[str] = None


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(..., min_length=1)


class LogoutRequest(BaseModel):
    refresh_token: Optional[str] = None


class PasswordResetRequest(BaseModel):
    email: EmailStr
    org_id: Optional[str] = None
    url_identifier: Optional[str] = None
    urlidentifier: Optional[str] = None


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8)


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=1)

class SignupResponse(BaseModel):
    name: str 
    email: EmailStr
    org_name: str
    country: str
    state: str
    phone: str
    password: str
    confirm_password: str
