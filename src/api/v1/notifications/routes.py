import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse

from src.service.database import reset_active_db, set_active_db
from src.service.jwt_dependency import (
    CurrentUser,
    extract_bearer_token,
    get_auth_dependency,
    validate_access_token_and_user,
)
from src.service.notifications.notification_service import (
    NotificationService,
    active_streams,
)

router = APIRouter(tags=["Notifications"])
require_notifications_access = get_auth_dependency("notifications")


def _get_notifications_in_db(db_name: str | None, user_id: str):
    ctx = set_active_db(db_name)
    try:
        return NotificationService.get_notifications(user_id)
    finally:
        reset_active_db(ctx)


@router.get("/notifications/")
def list_notifications(current_user: CurrentUser = Depends(require_notifications_access)):
    return NotificationService.get_notifications(current_user["id"])


@router.get("/notifications/stream/")
async def notification_stream(request: Request):
    token = extract_bearer_token(request) or request.query_params.get("token")
    if not token:
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"error": "Token required"})

    try:
        user = await asyncio.to_thread(
            validate_access_token_and_user,
            token,
            "notifications",
            request,
        )
    except HTTPException as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})

    user_id = user["id"]
    tenant_db_name = user.db_name or None

    async def event_stream():
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[str] = asyncio.Queue()
        entry = (loop, q)
        active_streams.setdefault(user_id, []).append(entry)
        try:
            initial = await asyncio.to_thread(_get_notifications_in_db, tenant_db_name, user_id)
            yield f"data: {json.dumps(initial)}\n\n"

            while True:
                if await request.is_disconnected():
                    break
                try:
                    await asyncio.wait_for(q.get(), timeout=2.0)
                    fresh = await asyncio.to_thread(_get_notifications_in_db, tenant_db_name, user_id)
                    yield f"data: {json.dumps(fresh)}\n\n"
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            if user_id in active_streams:
                if entry in active_streams[user_id]:
                    active_streams[user_id].remove(entry)
                if not active_streams[user_id]:
                    del active_streams[user_id]

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/notifications/read/")
def mark_all_notifications_read(
    current_user: CurrentUser = Depends(require_notifications_access),
):
    NotificationService.mark_as_read(current_user["id"])
    return {"status": "All notifications marked as read."}


@router.post("/notifications/{pk}/read/")
def mark_single_notification_read(
    pk: str,
    current_user: CurrentUser = Depends(require_notifications_access),
):
    try:
        return NotificationService.mark_as_read(current_user["id"], pk)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})


@router.delete("/notifications/{pk}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_notification(
    pk: str,
    current_user: CurrentUser = Depends(require_notifications_access),
):
    try:
        NotificationService.delete_notification(current_user["id"], pk)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ValueError as ve:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": str(ve)})
