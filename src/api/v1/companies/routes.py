from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse

from src.api_models.v1.companies.schemas import (
    CompanyCreateRequest,
    CompanyMemberCreateRequest,
    CompanyUpdateRequest,
)
from src.service.companies.company_service import CompanyService, resolve_company_by_identifier
from src.service.jwt_dependency import CurrentUser, require_owner

router = APIRouter(tags=["Companies & Owner"])


@router.get("/companies/resolve/{url_identifier}")
def resolve_company(url_identifier: str):
    company = resolve_company_by_identifier(url_identifier)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Company not found for this URL identifier",
        )
    return {
        "id": str(company["_id"]),
        "name": company.get("name", ""),
        "prefix": company.get("prefix", ""),
        "url_identifier": company.get("url_identifier", ""),
        "status": company.get("status", "active"),
    }


@router.get("/owner/dashboard/")
def owner_dashboard(current_user: CurrentUser = Depends(require_owner)):
    return CompanyService.get_owner_dashboard()


@router.get("/owner/companies/")
def list_companies(current_user: CurrentUser = Depends(require_owner)):
    return CompanyService.list_companies(include_users=True)


@router.post("/owner/companies/", status_code=status.HTTP_201_CREATED)
def create_company(
    payload: CompanyCreateRequest,
    current_user: CurrentUser = Depends(require_owner),
):
    return CompanyService.create_company(current_user.user_id, payload.model_dump())


@router.get("/owner/companies/{company_id}/")
def get_company(
    company_id: str,
    current_user: CurrentUser = Depends(require_owner),
):
    try:
        return CompanyService.get_company(company_id)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})


@router.patch("/owner/companies/{company_id}/")
def update_company(
    company_id: str,
    payload: CompanyUpdateRequest,
    current_user: CurrentUser = Depends(require_owner),
):
    try:
        return CompanyService.update_company(company_id, payload.model_dump(exclude_unset=True))
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})


@router.delete("/owner/companies/{company_id}/")
def delete_company(
    company_id: str,
    current_user: CurrentUser = Depends(require_owner),
):
    try:
        CompanyService.delete_company(company_id)
        return {"status": "success", "message": "Company and its database deleted"}
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})


@router.post("/owner/companies/{company_id}/users/", status_code=status.HTTP_201_CREATED)
def add_company_member(
    company_id: str,
    payload: CompanyMemberCreateRequest,
    current_user: CurrentUser = Depends(require_owner),
):
    try:
        member = CompanyService.add_company_member(company_id, payload.model_dump())
        return {
            "status": "success",
            "message": f"Added {member['name']} ({member['employee_id']}) as {member['role']}",
            "user": member,
        }
    except ValueError as ve:
        code = status.HTTP_404_NOT_FOUND if str(ve) == "Company not found" else status.HTTP_400_BAD_REQUEST
        return JSONResponse(status_code=code, content={"error": str(ve)})
