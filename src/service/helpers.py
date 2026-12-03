from datetime import date, datetime, timezone
from typing import Any
from bson import ObjectId
from fastapi import HTTPException, Request, status


def parse_object_id(value: str, label: str = "ID") -> ObjectId:
    """Validate and convert a hex string into a MongoDB ObjectId."""
    if not value or not ObjectId.is_valid(str(value)):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{label} not found",
        )
    return ObjectId(str(value))


def serialize_doc(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    """Convert MongoDB document `_id` and nested ObjectIds/datetimes into JSON-safe values."""
    if doc is None:
        return None
    out: dict[str, Any] = {}
    for key, val in doc.items():
        if key == "_id":
            out["id"] = str(val)
        elif isinstance(val, ObjectId):
            out[key] = str(val)
        elif isinstance(val, datetime):
            if val.tzinfo is None:
                val = val.replace(tzinfo=timezone.utc)
            out[key] = val.isoformat()
        elif isinstance(val, date):
            out[key] = val.isoformat()
        else:
            out[key] = val
    return out


def ensure_aware_utc(dt: datetime | None) -> datetime | None:
    """Ensure a datetime object is timezone-aware (UTC)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def get_client_ip(request: Request) -> str | None:
    """Extract client IP address from FastAPI Request."""
    x_forwarded_for = request.headers.get("x-forwarded-for")
    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else None


def parse_user_agent(ua_string: str) -> str:
    """Return a friendly browser + OS string from User-Agent."""
    if not ua_string:
        return "Unknown device"
    ua = ua_string.lower()
    if "chrome" in ua and "edg" not in ua and "opr" not in ua:
        browser = "Chrome"
    elif "firefox" in ua:
        browser = "Firefox"
    elif "safari" in ua and "chrome" not in ua:
        browser = "Safari"
    elif "edg" in ua:
        browser = "Edge"
    elif "opr" in ua or "opera" in ua:
        browser = "Opera"
    else:
        browser = "Browser"

    if "windows" in ua:
        os_name = "Windows"
    elif "macintosh" in ua or "mac os" in ua:
        os_name = "macOS"
    elif "android" in ua:
        os_name = "Android"
    elif "iphone" in ua or "ipad" in ua:
        os_name = "iOS"
    elif "linux" in ua:
        os_name = "Linux"
    else:
        os_name = "Unknown OS"
    return f"{browser} on {os_name}"
