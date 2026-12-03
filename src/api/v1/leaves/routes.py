from typing import Any

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse

from src.api_models.v1.leaves.schemas import LeaveRequestCreate, LeaveRequestUpdate
from src.service.jwt_dependency import CurrentUser, get_auth_dependency
from src.service.leaves.leave_service import LeaveService

router = APIRouter(tags=["Leaves"])
require_leaves_access = get_auth_dependency("leaves")


@router.get("/leaves/")
def list_leaves(current_user: CurrentUser = Depends(require_leaves_access)):
    return LeaveService.get_leave_requests(current_user)


@router.post("/leaves/", status_code=status.HTTP_201_CREATED)
def create_leave(
    payload: LeaveRequestCreate,
    current_user: CurrentUser = Depends(require_leaves_access),
):
    created = LeaveService.create_leave_request(current_user, payload.model_dump())
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=created)


@router.get("/leaves/balances/")
def list_leave_balances(current_user: CurrentUser = Depends(require_leaves_access)):
    return LeaveService.ensure_balances_exist(current_user)


@router.get("/leaves/{pk}/")
def get_leave_detail(
    pk: str,
    current_user: CurrentUser = Depends(require_leaves_access),
):
    try:
        return LeaveService.get_leave_request_by_id(pk)
    except LookupError as le:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(le)})


@router.put("/leaves/{pk}/")
@router.patch("/leaves/{pk}/")
def update_leave_detail(
    pk: str,
    payload: LeaveRequestUpdate,
    current_user: CurrentUser = Depends(require_leaves_access),
):
    try:
        return LeaveService.update_leave_request(
            pk, current_user, payload.model_dump(exclude_unset=True)
        )
    except LookupError as le:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(le)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": str(ve)})
