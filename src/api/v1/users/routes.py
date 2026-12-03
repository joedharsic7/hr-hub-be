import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse

from src.api_models.v1.users.schemas import (
    AdminUpdateUserRequest,
    CreateUserRequest,
    UpdateProfileRequest,
)
from src.service.auth.auth_service import format_user_response
from src.service.jwt_dependency import (
    CurrentUser,
    auth_user,
    get_auth_dependency,
)
from src.service.users.user_service import UserService

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Users"])
require_users_access = get_auth_dependency("users")
require_admin_users_access = get_auth_dependency("admin_users")


@router.get("/users/")
def list_users(current_user: CurrentUser = Depends(require_users_access)):
    return UserService.list_basic_users()


@router.get("/me/")
def get_me(current_user: CurrentUser = Depends(auth_user)):
    data = format_user_response(current_user)
    profile_data = UserService.get_user_profile(current_user)
    data.update(profile_data)
    return data


@router.put("/me/")
def update_me(
    payload: UpdateProfileRequest,
    current_user: CurrentUser = Depends(auth_user),
):
    updated_user = UserService.update_profile(
        current_user,
        payload.first_name,
        payload.last_name,
        payload.designation,
    )
    return {
        "status": "success",
        "message": "Profile updated successfully.",
        "user": updated_user,
    }


@router.post("/create-user/", status_code=status.HTTP_201_CREATED)
def create_user(
    payload: CreateUserRequest,
    requesting_user: CurrentUser = Depends(require_users_access),
):
    try:
        created = UserService.create_user(
            email=payload.email,
            first_name=payload.first_name,
            last_name=payload.last_name,
            role=payload.role,
            designation=payload.designation,
            date_of_joining=payload.date_of_joining,
            org_id=requesting_user.org_id,
            password=payload.password,
        )
        return {
            "status": "success",
            "message": f"User created ({created.get('employee_id') or 'ID pending'}) and credentials sent to {payload.email.strip().lower()}",
            "user": created,
        }
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": str(ve)})
    except Exception as exc:
        logger.error("Create user error: %s", str(exc))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create user",
        )


@router.get("/admin-users/")
def admin_users_list(
    search: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=15, ge=1, le=50),
    requesting_user: CurrentUser = Depends(require_admin_users_access),
):
    return UserService.get_users_list(search.strip(), page, page_size)


@router.patch("/admin-users/{user_id}/")
def admin_update_user(
    user_id: str,
    payload: AdminUpdateUserRequest,
    requesting_user: CurrentUser = Depends(require_admin_users_access),
):
    try:
        return UserService.update_user_admin(
            user_id, requesting_user["id"], payload.model_dump(exclude_unset=True)
        )
    except ValueError as ve:
        code = status.HTTP_404_NOT_FOUND if str(ve) == "User not found" else status.HTTP_400_BAD_REQUEST
        return JSONResponse(status_code=code, content={"error": str(ve)})


@router.delete("/admin-users/{user_id}/")
def admin_delete_user(
    user_id: str,
    requesting_user: CurrentUser = Depends(require_admin_users_access),
):
    try:
        UserService.delete_user(user_id, requesting_user["id"])
        return {"message": "User deleted successfully"}
    except ValueError as ve:
        code = status.HTTP_404_NOT_FOUND if str(ve) == "User not found" else status.HTTP_400_BAD_REQUEST
        return JSONResponse(status_code=code, content={"error": str(ve)})


@router.get("/access-logs/")
def get_access_logs(current_user: CurrentUser = Depends(auth_user)):
    return UserService.get_access_logs(current_user["id"])


@router.get("/user-recent-activities/")
def get_user_recent_activities(
    current_user: CurrentUser = Depends(auth_user),
):
    return UserService.get_recent_activities(current_user["id"])
