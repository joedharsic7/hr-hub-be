import copy
from datetime import datetime, timedelta, timezone
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument

from src import settings
from src.service.database import DBManager
from src.service.jwt_handler import (
    generate_token_with_expiry,
    hash_token,
    resolve_user_org_id,
    resolve_user_role,
)

database = DBManager()

DEFAULT_ROLE_PERMISSIONS: dict[str, str | list[str]] = {
    "owner": "*",
    "super_admin": "*",
    "superadmin": "*",
    "admin": "*",
    "Admin": "*",
    "user": [
        "users:READ",
        "projects:ALL",
        "timesheets:ALL",
        "leaves:ALL",
        "attendance:ALL",
        "notifications:ALL",
        "exports:READ",
        "search:READ",
    ],
    "User": [
        "users:READ",
        "projects:ALL",
        "timesheets:ALL",
        "leaves:ALL",
        "attendance:ALL",
        "notifications:ALL",
        "exports:READ",
        "search:READ",
    ],
}


def get_org_token_lifetimes(org_id: str) -> tuple[timedelta, timedelta]:
    """Return `(access_delta, refresh_delta)` for an org, falling back to config defaults."""
    access_delta = timedelta(days=settings.ACCESS_TOKEN_EXPIRE_DAYS)
    refresh_delta = timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

    org_doc = database.get_collection(database.org_settings_collection).find_one({"org_id": org_id})
    if not org_doc:
        return access_delta, refresh_delta

    if org_doc.get("access_token_expire_seconds") is not None:
        access_delta = timedelta(seconds=int(org_doc["access_token_expire_seconds"]))
    elif org_doc.get("access_token_expire_minutes") is not None:
        access_delta = timedelta(minutes=int(org_doc["access_token_expire_minutes"]))
    elif org_doc.get("access_token_expire_days") is not None:
        access_delta = timedelta(days=int(org_doc["access_token_expire_days"]))

    if org_doc.get("refresh_token_expire_seconds") is not None:
        refresh_delta = timedelta(seconds=int(org_doc["refresh_token_expire_seconds"]))
    elif org_doc.get("refresh_token_expire_minutes") is not None:
        refresh_delta = timedelta(minutes=int(org_doc["refresh_token_expire_minutes"]))
    elif org_doc.get("refresh_token_expire_days") is not None:
        refresh_delta = timedelta(days=int(org_doc["refresh_token_expire_days"]))

    return access_delta, refresh_delta


def get_org_role_permissions(org_id: str) -> dict[str, Any]:
    """Fetch role-to-permission mapping for an org from DB, or return defaults."""
    doc = database.get_collection(database.role_permissions_collection).find_one({"org_id": org_id})
    if doc:
        mapping = doc.get("roles") or doc.get("permissions")
        if isinstance(mapping, dict):
            return mapping
    return copy.deepcopy(DEFAULT_ROLE_PERMISSIONS)


def ensure_org_role_permissions(org_id: str) -> dict[str, Any]:
    """Return org role permissions from DB, saving defaults on first login if missing."""
    col = database.get_collection(database.role_permissions_collection)
    existing = col.find_one({"org_id": org_id})
    if existing:
        mapping = existing.get("roles") or existing.get("permissions")
        if isinstance(mapping, dict):
            return mapping

    now = datetime.now(timezone.utc)
    default_roles = copy.deepcopy(DEFAULT_ROLE_PERMISSIONS)
    col.update_one(
        {"org_id": org_id},
        {
            "$setOnInsert": {
                "org_id": org_id,
                "roles": default_roles,
                "created": now,
                "updated": now,
            }
        },
        upsert=True,
    )
    saved = col.find_one({"org_id": org_id})
    if saved:
        mapping = saved.get("roles") or saved.get("permissions")
        if isinstance(mapping, dict):
            return mapping
    return default_roles


def record_audit_event(
    user_id: str,
    org_id: str,
    role: str,
    login_type: str,
    action: str,
    token_row_id: str,
    timestamp: datetime | None = None,
) -> None:
    """Create or append to the single session audit document linked by `token_row_id`."""
    now = timestamp or datetime.now(timezone.utc)
    audit_col = database.get_collection(database.audit_logs_collection)
    timelog_entry = {"action": action, "timestamp": now}

    if action == "login":
        audit_col.update_one(
            {"token_row_id": token_row_id},
            {
                "$set": {
                    "user_id": user_id,
                    "org_id": org_id,
                    "role": role,
                    "login_type": login_type,
                    "action": action,
                    "timestamp": now,
                    "token_row_id": token_row_id,
                },
                "$push": {"timelog": timelog_entry},
            },
            upsert=True,
        )
        return

    audit_col.update_one(
        {"token_row_id": token_row_id},
        {
            "$set": {
                "action": action,
                "timestamp": now,
                "role": role,
            },
            "$setOnInsert": {
                "user_id": user_id,
                "org_id": org_id,
                "login_type": login_type,
                "token_row_id": token_row_id,
            },
            "$push": {"timelog": timelog_entry},
        },
        upsert=True,
    )


def create_token_session(
    user_doc: dict[str, Any],
    login_type: str = "password",
) -> tuple[str, str, int, str]:
    """Issue a token pair, store only SHA-256 hashes in `user_tokens`, and write login audit."""
    user_id = str(user_doc.get("id") or user_doc.get("_id"))
    org_id = resolve_user_org_id(user_doc)
    role = resolve_user_role(user_doc)

    ensure_org_role_permissions(org_id)
    access_delta, refresh_delta = get_org_token_lifetimes(org_id)

    access_token, access_exp = generate_token_with_expiry(
        user_doc,
        "access_token",
        expires_delta=access_delta,
        org_id=org_id,
        role=role,
    )
    refresh_token, refresh_exp = generate_token_with_expiry(
        user_doc,
        "refresh_token",
        expires_delta=refresh_delta,
        org_id=org_id,
        role=role,
    )

    now = datetime.now(timezone.utc)
    token_doc = {
        "user_id": user_id,
        "org_id": org_id,
        "access_token_hash": hash_token(access_token),
        "refresh_token_hash": hash_token(refresh_token),
        "expires_at": access_exp,
        "refresh_expires_at": refresh_exp,
        "login_type": login_type,
        "created": now,
        "updated": now,
    }
    res = database.get_collection(database.user_tokens_collection).insert_one(token_doc)
    token_row_id = str(res.inserted_id)

    record_audit_event(
        user_id=user_id,
        org_id=org_id,
        role=role,
        login_type=login_type,
        action="login",
        token_row_id=token_row_id,
        timestamp=now,
    )
    return access_token, refresh_token, int(access_exp.timestamp()), token_row_id


def rotate_token_session(
    token_row: dict[str, Any],
    user_doc: dict[str, Any],
    old_refresh_hash: str,
) -> tuple[str, str, int] | None:
    """Rotate access & refresh tokens in place on an existing `user_tokens` row."""
    user_id = str(user_doc.get("id") or user_doc.get("_id"))
    org_id = resolve_user_org_id(user_doc)
    role = resolve_user_role(user_doc)
    access_delta, refresh_delta = get_org_token_lifetimes(org_id)

    new_access, access_exp = generate_token_with_expiry(
        user_doc,
        "access_token",
        expires_delta=access_delta,
        org_id=org_id,
        role=role,
    )
    new_refresh, refresh_exp = generate_token_with_expiry(
        user_doc,
        "refresh_token",
        expires_delta=refresh_delta,
        org_id=org_id,
        role=role,
    )

    now = datetime.now(timezone.utc)
    updated_row = database.get_collection(database.user_tokens_collection).find_one_and_update(
        {"_id": token_row["_id"], "refresh_token_hash": old_refresh_hash},
        {
            "$set": {
                "access_token_hash": hash_token(new_access),
                "refresh_token_hash": hash_token(new_refresh),
                "expires_at": access_exp,
                "refresh_expires_at": refresh_exp,
                "updated": now,
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if not updated_row:
        return None

    record_audit_event(
        user_id=user_id,
        org_id=org_id,
        role=role,
        login_type=str(token_row.get("login_type") or "password"),
        action="refresh_token",
        token_row_id=str(token_row["_id"]),
        timestamp=now,
    )
    return new_access, new_refresh, int(access_exp.timestamp())


def revoke_all_user_tokens(
    user_id: str,
    except_token_row_id: str | None = None,
) -> int:
    """Delete all `user_tokens` rows for a user, optionally keeping the current session."""
    query: dict[str, Any] = {"user_id": str(user_id)}
    if except_token_row_id and ObjectId.is_valid(except_token_row_id):
        query["_id"] = {"$ne": ObjectId(except_token_row_id)}
    res = database.get_collection(database.user_tokens_collection).delete_many(query)
    return res.deleted_count
