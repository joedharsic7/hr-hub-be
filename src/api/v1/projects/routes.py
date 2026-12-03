from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import JSONResponse

from src.api_models.v1.projects.schemas import (
    ProjectCreateRequest,
    ProjectUpdateRequest,
    UserProjectCreateRequest,
    UserProjectUpdateRequest,
)
from src.service.jwt_dependency import CurrentUser, get_auth_dependency
from src.service.jwt_handler import is_admin_role
from src.service.projects.project_service import ProjectService

router = APIRouter(tags=["Projects"])
require_projects_access = get_auth_dependency("projects")
require_admin_projects_access = get_auth_dependency("admin_projects")


@router.get("/projects/")
def list_projects(current_user: CurrentUser = Depends(require_projects_access)):
    return ProjectService.get_user_projects_list(current_user)


@router.get("/users/{user_id}/projects/")
def list_user_projects(
    user_id: str,
    current_user: CurrentUser = Depends(require_projects_access),
):
    try:
        return ProjectService.get_user_projects_list(current_user, user_id)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})


@router.post("/projects/")
def create_project(
    payload: ProjectCreateRequest,
    current_user: CurrentUser = Depends(require_projects_access),
):
    if not is_admin_role(current_user):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"error": "Only admin can create or modify projects"},
        )
    try:
        project, added_users, is_existing = ProjectService.create_or_update_project(
            payload.model_dump()
        )
        if is_existing:
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={
                    "message": f"Users added to existing project '{project['name']}'",
                    "project_id": project["id"],
                    "added_user_ids": added_users,
                },
            )
        return JSONResponse(status_code=status.HTTP_201_CREATED, content=project)
    except Exception as exc:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": str(exc)})


@router.get("/projects/{pk}/")
def get_project_detail(
    pk: str,
    current_user: CurrentUser = Depends(require_projects_access),
):
    project = ProjectService.get_project_for_user(pk, current_user)
    if not project:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": "Project not found or access denied"},
        )
    return project


@router.patch("/projects/{pk}/")
def update_project_detail(
    pk: str,
    payload: ProjectUpdateRequest,
    current_user: CurrentUser = Depends(require_projects_access),
):
    try:
        return ProjectService.update_project(
            pk, current_user, payload.model_dump(exclude_unset=True)
        )
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})


@router.delete("/projects/{pk}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_project_detail(
    pk: str,
    current_user: CurrentUser = Depends(require_projects_access),
):
    try:
        ProjectService.delete_project(pk, current_user)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})


@router.get("/user-projects/")
def list_user_project_assignments(
    project_id: Optional[str] = Query(default=None),
    user_id: Optional[str] = Query(default=None),
    current_user: CurrentUser = Depends(require_projects_access),
):
    return ProjectService.get_user_project_assignments(current_user, project_id, user_id)


@router.post("/user-projects/", status_code=status.HTTP_201_CREATED)
def create_user_project_assignment(
    payload: UserProjectCreateRequest,
    current_user: CurrentUser = Depends(require_projects_access),
):
    try:
        assignment = ProjectService.assign_user_to_project(
            current_user, payload.project, payload.user, payload.role
        )
        return JSONResponse(status_code=status.HTTP_201_CREATED, content=assignment)
    except ValueError as ve:
        code = status.HTTP_404_NOT_FOUND if str(ve) == "Project not found" else status.HTTP_400_BAD_REQUEST
        return JSONResponse(status_code=code, content={"error": str(ve)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})


@router.get("/user-projects/{pk}/")
def get_user_project_detail(
    pk: str,
    current_user: CurrentUser = Depends(require_projects_access),
):
    assignment = ProjectService.get_assignment_for_user(pk, current_user)
    if not assignment:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": "User-Project assignment not found or access denied"},
        )
    return assignment


@router.patch("/user-projects/{pk}/")
def update_user_project_detail(
    pk: str,
    payload: UserProjectUpdateRequest,
    current_user: CurrentUser = Depends(require_projects_access),
):
    try:
        return ProjectService.update_assignment(
            pk, current_user, payload.model_dump(exclude_unset=True)
        )
    except ValueError as ve:
        code = (
            status.HTTP_404_NOT_FOUND
            if "not found" in str(ve).lower()
            else status.HTTP_400_BAD_REQUEST
        )
        return JSONResponse(status_code=code, content={"error": str(ve)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})


@router.delete("/user-projects/{pk}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_project_detail(
    pk: str,
    current_user: CurrentUser = Depends(require_projects_access),
):
    try:
        ProjectService.remove_assignment(pk, current_user)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})
    except PermissionError as pe:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"error": str(pe)})


@router.get("/project-user-roles/")
def project_user_roles(
    project_search: str = Query(default=""),
    user_search: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=50),
    current_user: CurrentUser = Depends(require_admin_projects_access),
):
    return ProjectService.get_project_user_roles(
        project_search.strip(), user_search.strip(), page, page_size
    )


@router.get("/project-user-roles/{project_id}/")
def project_users_detail(
    project_id: str,
    user_search: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=12, ge=1, le=50),
    current_user: CurrentUser = Depends(require_admin_projects_access),
):
    try:
        return ProjectService.get_project_users_detail(
            project_id, user_search.strip(), page, page_size
        )
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})
