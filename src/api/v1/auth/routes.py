import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse

from src.api_models.v1.auth.schemas import (
    ChangePasswordRequest,
    GoogleLoginRequest,
    LoginRequest,
    LogoutRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RefreshTokenRequest,
    RegisterRequest,
    SignupResponse
)
from src.service.auth.auth_service import AuthService
from src.service.helpers import get_client_ip
from src.service.jwt_dependency import CurrentUser, auth_user, extract_bearer_token

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Auth"])
auth_service = AuthService()


@router.post("/register/", status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest):
    user = auth_service.register(
        name=payload.name,
        email=payload.email,
        password=payload.password,
        confirm_password=payload.confirm_password,
        org_name=payload.org_name,
        account_type=payload.account_type,
        company_size=payload.company_size,
        country=payload.country,
        state=payload.state,
        phone=payload.phone,
        address=payload.address,
        job_role=payload.job_role,
        designation=payload.designation,
        industry=payload.industry,
        role=payload.role,
        prefix=payload.prefix,
        date_of_joining=payload.date_of_joining,
    )
    return {
        "status": "success",
        "message": "Organization and user registered successfully. Please log in to continue.",
        "user": user,
    }

@router.post("/signup", status_code=status.HTTP_201_CREATED)
def signup(payload: SignupResponse):
    return auth_service.signup(
        name=payload.name,
        email=payload.email,
        org_name=payload.org_name,
        country=payload.country,
        state=payload.state,
        phone=payload.phone,
        password=payload.password,
        confirm_password=payload.confirm_password,
    )
    


@router.post("/login/")
def login(payload: LoginRequest, request: Request):
    ip_address = get_client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    url_identifier = (
        payload.url_identifier
        or payload.urlidentifier
        or request.headers.get("X-Org-Identifier")
    )
    result = auth_service.login(
        payload.email,
        payload.password,
        ip_address,
        user_agent,
        url_identifier=url_identifier,
        org_id=payload.org_id,
    )

    if result["status"] == "error":
        http_status = result.pop("http_status", status.HTTP_401_UNAUTHORIZED)
        return JSONResponse(status_code=http_status, content=result)

    return result


@router.post("/token/")
def token_obtain_pair(payload: LoginRequest, request: Request):
    ip_address = get_client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    url_identifier = (
        payload.url_identifier
        or payload.urlidentifier
        or request.headers.get("X-Org-Identifier")
    )
    result = auth_service.login(
        payload.email,
        payload.password,
        ip_address,
        user_agent,
        url_identifier=url_identifier,
        org_id=payload.org_id,
    )

    if result["status"] == "error":
        http_status = result.pop("http_status", status.HTTP_401_UNAUTHORIZED)
        return JSONResponse(status_code=http_status, content=result)

    return {
        "access_token": result["access_token"],
        "refresh_token": result["refresh_token"],
        "expires_in": result["expires_in"],
        "access": result["access_token"],
        "refresh": result["refresh_token"],
    }


@router.post("/google-login/")
def google_login(payload: GoogleLoginRequest, request: Request):
    ip_address = get_client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    url_identifier = (
        payload.url_identifier
        or payload.urlidentifier
        or request.headers.get("X-Org-Identifier")
    )
    try:
        result = auth_service.google_login(
            payload.credential,
            ip_address,
            user_agent,
            url_identifier=url_identifier,
            org_id=payload.org_id,
        )
    except HTTPException:
        raise
    except ValueError:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"status": "error", "code": "invalid_token", "message": "Invalid Google token"},
        )
    except Exception as exc:
        logger.error("Google login error: %s", str(exc))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"status": "error", "code": "server_error", "message": "Internal server error"},
        )

    if result["status"] == "error":
        http_status = result.pop("http_status", status.HTTP_404_NOT_FOUND)
        return JSONResponse(status_code=http_status, content=result)

    return result


@router.post("/auth/refresh")
@router.post("/refresh-token/")
def refresh_token(payload: RefreshTokenRequest):
    return auth_service.refresh_tokens(payload.refresh_token)


@router.post("/auth/logout")
def logout(
    request: Request,
    payload: LogoutRequest | None = Body(default=None),
    current_user: CurrentUser = Depends(auth_user),
):
    access_token = extract_bearer_token(request) or ""
    refresh_token_val = payload.refresh_token if payload else None
    return auth_service.logout(current_user, access_token, refresh_token_val)


@router.post("/request-password-reset/")
def request_password_reset(payload: PasswordResetRequest, request: Request):
    url_identifier = (
        payload.url_identifier
        or payload.urlidentifier
        or request.headers.get("X-Org-Identifier")
    )
    try:
        auth_service.request_password_reset(
            payload.email,
            url_identifier=url_identifier,
            org_id=payload.org_id,
        )
        return {
            "status": "success",
            "message": "If that email exists, you will receive a reset link.",
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[RESET_EMAIL_ERROR] %s", str(exc))
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": "error", "message": "Something went wrong. Please try again later."},
        )


@router.post("/confirm-password-reset/")
def confirm_password_reset(payload: PasswordResetConfirmRequest):
    try:
        result = auth_service.confirm_password_reset(payload.token, payload.new_password)
        if result.get("status") == "error":
            return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content=result)
        return result
    except ValueError as ve:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"status": "error", "message": str(ve)},
        )


@router.post("/change-password/")
def change_password(
    payload: ChangePasswordRequest,
    current_user: CurrentUser = Depends(auth_user),
):
    result = auth_service.change_password(
        current_user, payload.old_password, payload.new_password
    )
    if result["status"] == "error":
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": result["message"]},
        )
    return result
