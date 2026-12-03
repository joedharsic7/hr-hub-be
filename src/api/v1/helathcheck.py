from fastapi import APIRouter, Depends

api_v1_router = APIRouter()
@api_v1_router.get("/healthcheck", tags=["Health"])
def health_check():
    return {"status": "ok"}

