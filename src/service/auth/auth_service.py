from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from bson import ObjectId
from fastapi import HTTPException, status
from google.auth.transport import requests as google_auth_requests
from google.oauth2 import id_token as google_id_token

from src import settings
from src.service.auth.token_store import (
    create_token_session,
    record_audit_event,
    revoke_all_user_tokens,
    rotate_token_session,
)
from src.service.companies.company_service import (
    allocate_employee_id_for_active_db,
    resolve_company_by_identifier,
)
from src.service.database import DBManager, reset_active_db, set_active_db
from src.service.email_service import EmailService
from src.service.helpers import ensure_aware_utc, serialize_doc
from src.service.jwt_handler import (
    generate_password_reset_token,
    hash_password,
    hash_token,
    is_user_active,
    resolve_user_org_id,
    resolve_user_role,
    verify_password,
    verify_password_reset_token_claims,
    verify_token,
)

database = DBManager()


@contextmanager
def _tenant_db_context(url_identifier: str | None):
    """Resolve and bind a company's isolated DB when `url_identifier` is supplied."""
    if not url_identifier or not url_identifier.strip():
        token = set_active_db(None)
        try:
            yield None
        finally:
            reset_active_db(token)
        return

    company = resolve_company_by_identifier(url_identifier)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Company not found for this URL identifier",
        )
    company_status = str(company.get("status", "active")).strip().lower()
    if company_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Company account is {company_status}",
        )

    token = set_active_db(company["db_name"])
    try:
        yield company
    finally:
        reset_active_db(token)


def format_user_response(user_doc: dict[str, Any] | Any) -> dict[str, Any]:
    """Build UserSerializer-compatible dictionary from a MongoDB user document or CurrentUser."""
    serialized = serialize_doc(user_doc) or {}
    return {
        "id": serialized.get("id") or serialized.get("user_id"),
        "user_id": serialized.get("user_id", ""),
        "employee_id": serialized.get("employee_id", ""),
        "org_id": resolve_user_org_id(serialized),
        "company_name": serialized.get("company_name", ""),
        "name": serialized.get("name", ""),
        "first_name": serialized.get("first_name", ""),
        "last_name": serialized.get("last_name", ""),
        "designation": serialized.get("designation", ""),
        "email": serialized.get("email", ""),
        "role": resolve_user_role(serialized),
        "is_active": bool(serialized.get("is_active", True)),
        "password_changed_at": serialized.get("password_changed_at"),
        "date_of_joining": serialized.get("date_of_joining"),
    }


def log_user_access(
    user_id: str,
    action: str,
    access_status: str,
    ip_address: str | None,
    user_agent: str,
) -> None:
    database.get_collection(database.user_access_logs_collection).insert_one(
        {
            "user_id": str(user_id),
            "action": action,
            "status": access_status,
            "ip_address": ip_address,
            "user_agent": user_agent or "",
            "timestamp": datetime.now(timezone.utc),
        }
    )


class AuthService:
    @staticmethod
    def register(
        name: str,
        email: str,
        password: str,
        confirm_password: str,
        date_of_joining: str | None = None,
        url_identifier: str | None = None,
    ) -> dict[str, Any]:
        if password != confirm_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "status": "error",
                    "code": "invalid_input",
                    "errors": {"password": ["Passwords do not match"]},
                },
            )

        with _tenant_db_context(url_identifier) as company:
            users_col = database.get_collection(database.users_collection)
            normalized_email = email.strip().lower()
            clean_name = name.strip()

            if users_col.find_one({"email": normalized_email}):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "status": "error",
                        "code": "invalid_input",
                        "errors": {"email": ["This email is already registered"]},
                    },
                )

            if users_col.find_one({"name": clean_name}):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "status": "error",
                        "code": "invalid_input",
                        "errors": {"name": ["This username is already taken"]},
                    },
                )

            parts = clean_name.split(" ", 1)
            first_name = parts[0]
            last_name = parts[1] if len(parts) > 1 else ""
            org_id = company["url_identifier"] if company else "default"
            employee_id = allocate_employee_id_for_active_db(org_id) if company else ""

            new_user = {
                "user_id": str(uuid4()),
                "employee_id": employee_id,
                "org_id": org_id,
                "company_name": company.get("name", "") if company else "",
                "name": clean_name,
                "first_name": first_name,
                "last_name": last_name,
                "designation": "",
                "email": normalized_email,
                "password": hash_password(password),
                "is_active": True,
                "status": "active",
                "role": "user",
                "password_expires_at": None,
                "password_changed_at": None,
                "date_of_joining": date_of_joining,
                "created_at": datetime.now(timezone.utc),
            }
            result = users_col.insert_one(new_user)
            new_user["_id"] = result.inserted_id
            return format_user_response(new_user)

    @staticmethod
    def login(
        email: str,
        password: str,
        ip_address: str | None,
        user_agent: str,
        login_type: str = "password",
        url_identifier: str | None = None,
    ) -> dict[str, Any]:
        with _tenant_db_context(url_identifier) as company:
            users_col = database.get_collection(database.users_collection)
            normalized_email = email.strip().lower()
            db_user = users_col.find_one({"email": normalized_email})

            if not db_user:
                return {
                    "status": "error",
                    "code": "user_not_found",
                    "message": "No user with this email exists",
                    "http_status": status.HTTP_404_NOT_FOUND,
                }

            user_id = str(db_user["_id"])

            if not verify_password(password, db_user.get("password", "")):
                log_user_access(user_id, "login", "failed", ip_address, user_agent)
                return {
                    "status": "error",
                    "code": "invalid_credentials",
                    "message": "Invalid password",
                    "http_status": status.HTTP_401_UNAUTHORIZED,
                }

            active, reason = is_user_active(db_user)
            if not active:
                return {
                    "status": "error",
                    "code": "account_inactive",
                    "message": reason,
                    "http_status": status.HTTP_403_FORBIDDEN,
                }

            expires_at = ensure_aware_utc(db_user.get("password_expires_at"))
            if expires_at and expires_at < datetime.now(timezone.utc):
                return {
                    "status": "error",
                    "code": "password_expired",
                    "message": "Your temporary password has expired. Please contact your administrator.",
                    "http_status": status.HTTP_401_UNAUTHORIZED,
                }

            if company and not db_user.get("org_id"):
                db_user["org_id"] = company["url_identifier"]

            formatted = format_user_response(db_user)
            access_token, refresh_token, expires_in, _token_row_id = create_token_session(
                {**db_user, "id": user_id},
                login_type=login_type,
            )

            log_user_access(user_id, "login", "success", ip_address, user_agent)

            return {
                "status": "success",
                "user": formatted,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_in": expires_in,
            }

    @staticmethod
    def google_login(
        credential: str,
        ip_address: str | None,
        user_agent: str,
        url_identifier: str | None = None,
    ) -> dict[str, Any]:
        idinfo = google_id_token.verify_oauth2_token(
            credential,
            google_auth_requests.Request(),
            settings.GOOGLE_CLIENT_ID,
        )
        email = idinfo.get("email")
        if not email:
            raise ValueError("Email not found in Google token")

        with _tenant_db_context(url_identifier) as company:
            db_user = database.get_collection(database.users_collection).find_one(
                {"email": email.strip().lower()}
            )
            if not db_user:
                return {
                    "status": "error",
                    "code": "user_not_found",
                    "message": "No account found for this Google email. Please contact your administrator.",
                    "http_status": status.HTTP_404_NOT_FOUND,
                }

            active, reason = is_user_active(db_user)
            if not active:
                return {
                    "status": "error",
                    "code": "account_inactive",
                    "message": reason,
                    "http_status": status.HTTP_403_FORBIDDEN,
                }

            if company and not db_user.get("org_id"):
                db_user["org_id"] = company["url_identifier"]

            user_id = str(db_user["_id"])
            access_token, refresh_token, expires_in, _token_row_id = create_token_session(
                {**db_user, "id": user_id},
                login_type="google",
            )
            log_user_access(user_id, "login", "success", ip_address, user_agent)

            return {
                "status": "success",
                "user": format_user_response(db_user),
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_in": expires_in,
            }

    @staticmethod
    def refresh_tokens(refresh_token_str: str) -> dict[str, Any]:
        try:
            payload = verify_token(refresh_token_str)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token revoked or already used",
            ) from exc

        if payload.get("token_type") != "refresh_token":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token type",
            )

        org_id = str(payload.get("org_id") or "default")
        url_identifier = None if org_id in ("default", "platform", "") else org_id

        with _tenant_db_context(url_identifier):
            refresh_hash = hash_token(refresh_token_str)
            token_row = database.get_collection(database.user_tokens_collection).find_one(
                {"refresh_token_hash": refresh_hash}
            )
            if not token_row:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token revoked or already used",
                )

            user_id = str(token_row.get("user_id") or "")
            users_col = database.get_collection(database.users_collection)
            db_user = (
                users_col.find_one({"_id": ObjectId(user_id)})
                if ObjectId.is_valid(user_id)
                else users_col.find_one({"user_id": user_id})
            )
            active, reason = is_user_active(db_user)
            if not active or not db_user:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=reason or "Account is inactive",
                )

            rotated = rotate_token_session(
                token_row,
                {**db_user, "id": str(db_user["_id"])},
                refresh_hash,
            )
            if not rotated:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token revoked or already used",
                )

            new_access, new_refresh, expires_in = rotated
            return {
                "status": "success",
                "access_token": new_access,
                "refresh_token": new_refresh,
                "expires_in": expires_in,
            }

    @staticmethod
    def logout(
        current_user: Any,
        access_token: str,
        refresh_token: str | None = None,
    ) -> dict[str, Any]:
        tokens_col = database.get_collection(database.user_tokens_collection)
        access_hash = hash_token(access_token)
        existing = tokens_col.find_one({"access_token_hash": access_hash})
        tokens_col.delete_one({"access_token_hash": access_hash})

        user_id = str(getattr(current_user, "user_id", None) or current_user["id"])
        org_id = str(getattr(current_user, "org_id", None) or resolve_user_org_id(current_user))
        role = str(getattr(current_user, "role", None) or resolve_user_role(current_user))

        if refresh_token:
            tokens_col.delete_one(
                {
                    "refresh_token_hash": hash_token(refresh_token),
                    "user_id": user_id,
                }
            )

        token_row_id = (
            str(existing["_id"])
            if existing
            else str(getattr(current_user, "token_row_id", "") or "")
        )
        login_type = str(existing.get("login_type") or "password") if existing else "password"
        if token_row_id:
            record_audit_event(
                user_id=user_id,
                org_id=org_id,
                role=role,
                login_type=login_type,
                action="logout_by_user",
                token_row_id=token_row_id,
            )

        return {"status": "success", "message": "Logged out successfully"}

    @staticmethod
    def request_password_reset(email: str, url_identifier: str | None = None) -> None:
        with _tenant_db_context(url_identifier) as company:
            db_user = database.get_collection(database.users_collection).find_one(
                {"email": email.strip().lower()}
            )
            if not db_user:
                return

            org_id = company["url_identifier"] if company else resolve_user_org_id(db_user)
            token = generate_password_reset_token(str(db_user["_id"]), org_id=org_id)
            reset_url = f"{settings.FRONTEND_BASE_URL}/reset-password?token={token}"
            display_name = db_user.get("name") or db_user.get("email")
            EmailService().send_password_reset_email(db_user["email"], display_name, reset_url)

    @staticmethod
    def confirm_password_reset(token: str, new_password: str) -> dict[str, Any]:
        user_id, org_id = verify_password_reset_token_claims(token)
        if not ObjectId.is_valid(user_id):
            return {"status": "error", "message": "User not found"}

        url_identifier = None if org_id in ("default", "platform", "") else org_id
        with _tenant_db_context(url_identifier):
            users_col = database.get_collection(database.users_collection)
            db_user = users_col.find_one({"_id": ObjectId(user_id)})
            if not db_user:
                return {"status": "error", "message": "User not found"}

            users_col.update_one(
                {"_id": ObjectId(user_id)},
                {
                    "$set": {
                        "password": hash_password(new_password),
                        "password_expires_at": None,
                        "password_changed_at": datetime.now(timezone.utc),
                    }
                },
            )
            revoke_all_user_tokens(str(db_user["_id"]))
            return {"status": "success", "message": "Password has been reset successfully"}

    @staticmethod
    def change_password(
        user: dict[str, Any] | Any, old_password: str, new_password: str
    ) -> dict[str, Any]:
        user_id = str(getattr(user, "user_id", None) or user["id"])
        users_col = database.get_collection(database.users_collection)
        db_user = (
            users_col.find_one({"_id": ObjectId(user_id)})
            if ObjectId.is_valid(user_id)
            else users_col.find_one({"user_id": user_id})
        )
        if not db_user:
            return {"status": "error", "message": "User not found"}

        if not verify_password(old_password, db_user.get("password", "")):
            return {"status": "error", "message": "Current password is incorrect"}

        if len(new_password) < 8:
            return {"status": "error", "message": "New password must be at least 8 characters"}

        users_col.update_one(
            {"_id": db_user["_id"]},
            {
                "$set": {
                    "password": hash_password(new_password),
                    "password_expires_at": None,
                    "password_changed_at": datetime.now(timezone.utc),
                }
            },
        )

        revoke_all_user_tokens(
            str(db_user["_id"]),
            except_token_row_id=getattr(user, "token_row_id", None),
        )

        name = db_user.get("name") or ""
        display_name = db_user.get("first_name") or (
            name.split()[0] if name else db_user["email"]
        )
        EmailService().send_password_changed_email(db_user["email"], display_name)

        return {"status": "success", "message": "Password changed successfully"}
