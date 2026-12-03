from typing import Any

from fastapi import APIRouter, Depends, Query

from src.service.jwt_dependency import CurrentUser, get_auth_dependency
from src.service.search.search_service import SearchService

router = APIRouter(tags=["Search"])
require_search_access = get_auth_dependency("search")


@router.get("/search/")
def global_search(
    q: str = Query(default=""),
    current_user: CurrentUser = Depends(require_search_access),
):
    results = SearchService.global_search(q.strip())
    return {"results": results}
