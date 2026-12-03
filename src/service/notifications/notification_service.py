import asyncio
from datetime import datetime, timezone
from typing import Any

from src.service.database import DBManager
from src.service.helpers import ensure_aware_utc, parse_object_id

database = DBManager()

# Registry of active SSE connections: user_id -> list of (event_loop, asyncio.Queue)
active_streams: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]]] = {}


def _notify_streams(user_id: str) -> None:
    for loop, q in active_streams.get(str(user_id), []):
        loop.call_soon_threadsafe(q.put_nowait, "update")


def _format_notification(doc: dict[str, Any]) -> dict[str, Any]:
    created_at = ensure_aware_utc(doc.get("created_at"))
    return {
        "id": str(doc["_id"]),
        "user": doc.get("user_id", ""),
        "notification_type": doc.get("notification_type", "system_announcement"),
        "title": doc.get("title", ""),
        "message": doc.get("message", ""),
        "is_read": bool(doc.get("is_read", False)),
        "created_at": created_at.isoformat() if created_at else "",
    }


class NotificationService:
    @staticmethod
    def create_notification(
        user_id: str, notification_type: str, title: str, message: str
    ) -> dict[str, Any]:
        doc = {
            "user_id": str(user_id),
            "notification_type": notification_type,
            "title": title,
            "message": message,
            "is_read": False,
            "created_at": datetime.now(timezone.utc),
        }
        res = database.get_collection("notifications").insert_one(doc)
        doc["_id"] = res.inserted_id
        _notify_streams(str(user_id))
        return _format_notification(doc)

    @staticmethod
    def get_notifications(user_id: str) -> list[dict[str, Any]]:
        docs = (
            database.get_collection("notifications")
            .find({"user_id": str(user_id)})
            .sort("created_at", -1)
            .to_list(length=None)
        )
        return [_format_notification(d) for d in docs]

    @staticmethod
    def mark_as_read(
        user_id: str, notification_id: str | None = None
    ) -> dict[str, Any] | None:
        col = database.get_collection("notifications")
        if notification_id:
            oid = parse_object_id(notification_id, "Notification")
            doc = col.find_one({"_id": oid, "user_id": str(user_id)})
            if not doc:
                raise ValueError("Notification not found")
            col.update_one({"_id": oid}, {"$set": {"is_read": True}})
            updated = col.find_one({"_id": oid})
            _notify_streams(str(user_id))
            return _format_notification(updated)

        col.update_many(
            {"user_id": str(user_id), "is_read": False},
            {"$set": {"is_read": True}},
        )
        _notify_streams(str(user_id))
        return None

    @staticmethod
    def delete_notification(user_id: str, notification_id: str) -> None:
        oid = parse_object_id(notification_id, "Notification")
        col = database.get_collection("notifications")
        doc = col.find_one({"_id": oid, "user_id": str(user_id)})
        if not doc:
            raise ValueError("Notification not found")
        col.delete_one({"_id": oid})
        _notify_streams(str(user_id))
