from contextlib import contextmanager
from datetime import datetime, timezone
import re
from typing import Any

from bson import ObjectId
from fastapi import HTTPException, status
from google.auth.transport import requests as google_auth_requests
from google.oauth2 import id_token as google_id_token
from pymongo.errors import DuplicateKeyError

from src import settings
from src.service.auth.token_store import (
    DEFAULT_ROLE_PERMISSIONS,
    create_token_session,
    record_audit_event,
    revoke_all_user_tokens,
    rotate_token_session,
)
from src.service.companies.company_service import (
    derive_company_prefix,
    resolve_company_by_identifier,
)
from src.service.database import DBManager, UserDBManager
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
import logging

logger = logging.getLogger(__name__)
database = DBManager()


@contextmanager
def _tenant_db_context(
    identifier: str | None = None,
    email: str | None = None,
):
    """Resolve and bind an organization's UserDBManager (by org_id/urlidentifier or email mapping)."""
    clean_identifier = (identifier or "").strip()
    company: dict[str, Any] | None = None

    if clean_identifier:
        company = resolve_company_by_identifier(clean_identifier)
        if not company:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Company not found for this URL identifier",
            )
    elif email and email.strip():
        normalized_email = email.strip().lower()
        master_users = (
            database.get_master_collection(database.users_collection)
            .find({"email": normalized_email})
            .to_list(length=None)
        )
        # If there are master users without urlidentifier (e.g. platform owner or master-DB fixtures),
        # keep them on Master DB unless org_users mappings point to tenant orgs.
        has_plain_master_user = any(
            not (u.get("urlidentifier") or u.get("url_identifier"))
            for u in master_users
        )
        if not has_plain_master_user:
            orgs = database.get_org_mappings_by_email(normalized_email)
            if not orgs and master_users:
                seen_ids: set[str] = set()
                for mu in master_users:
                    ident = str(mu.get("urlidentifier") or mu.get("url_identifier") or mu.get("org_id") or "")
                    if not ident or ident in seen_ids:
                        continue
                    resolved = resolve_company_by_identifier(ident)
                    if resolved:
                        seen_ids.add(ident)
                        orgs.append(resolved)
            if len(orgs) == 1:
                company = orgs[0]
            elif len(orgs) > 1:
                active_orgs = [
                    o for o in orgs
                    if str(o.get("status", "active")).strip().lower() == "active"
                ]
                if len(active_orgs) == 1:
                    company = active_orgs[0]
                elif len(active_orgs) > 1:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={
                            "status": "error",
                            "code": "org_selection_required",
                            "message": "Multiple organizations found for this email. Please provide org_id or url_identifier.",
                        },
                    )
                else:
                    company = orgs[0]

    if not company:
        user_db = UserDBManager()
        with user_db.bind_context():
            yield None, user_db
        return

    company_status = str(company.get("status", "active")).strip().lower()
    if company_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Company account is {company_status}",
        )

    urlidentifier = str(company.get("urlidentifier") or company.get("url_identifier") or "")
    org_id = str(company["_id"])
    user_db = UserDBManager(urlidentifier=urlidentifier, org_id=org_id)
    with user_db.bind_context():
        yield company, user_db


def format_user_response(user_doc: dict[str, Any] | Any) -> dict[str, Any]:
    """Build UserSerializer-compatible dictionary from a MongoDB user document or CurrentUser."""
    serialized = serialize_doc(user_doc) or {}
    return {
        "id": serialized.get("id") or serialized.get("user_id"),
        "user_id": serialized.get("user_id", ""),
        "employee_id": serialized.get("employee_id", ""),
        "org_id": resolve_user_org_id(serialized),
        "company_name": serialized.get("company_name") or serialized.get("org_name") or "",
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
    user_db: UserDBManager | None = None,
) -> None:
    target_db = user_db or database
    target_db.get_collection(target_db.user_access_logs_collection).insert_one(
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
    def register(
        self,
        name: str,
        email: str,
        password: str,
        confirm_password: str,
        org_name: str | None = None,
        account_type: str | None = None,
        company_size: str | None = None,
        country: str | None = None,
        state: str | None = None,
        phone: str | None = None,
        address: str | None = None,
        job_role: str | None = None,
        designation: str | None = None,
        industry: str | None = None,
        role: str | None = None,
        prefix: str | None = None,
        date_of_joining: str | None = None,
    ) -> dict[str, Any]:
        """Self-service organization signup: create org in Master DB and super_admin in User DB."""
        if password != confirm_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "status": "error",
                    "code": "invalid_input",
                    "errors": {"password": ["Passwords do not match"]},
                },
            )

        normalized_email = email.strip().lower()
        clean_name = name.strip()
        clean_org_name = (org_name or "").strip() or clean_name
        clean_account_type = (account_type or "").strip().lower()
        raw_prefix = (prefix or "").strip().upper()
        resolved_prefix = re.sub(r"[^A-Z0-9]", "", raw_prefix) or derive_company_prefix(clean_org_name)
        now = datetime.now(timezone.utc)

        db = DBManager()
        created_org = db.create_organization(
            {
                "name": clean_org_name,
                "org_name": clean_org_name,
                "prefix": resolved_prefix,
                "email": normalized_email,
                "phone": (phone or "").strip(),
                "address": (address or "").strip(),
                "industry": (industry or "").strip(),
                "company_size": (company_size or "").strip(),
                "country": (country or "").strip(),
                "state": (state or "").strip(),
                "account_type": clean_account_type,
                "industry_role": (role or "").strip(),
                "status": "active",
            }
        )

        org_id = str(created_org["_id"])
        urlidentifier = str(created_org.get("urlidentifier") or db.generate_unique_urlidentifier(org_id))

        user_db = UserDBManager(urlidentifier=urlidentifier, org_id=org_id)
        user_db.create_indexes()
        user_db.ensure_role_permissions(org_id, dict(DEFAULT_ROLE_PERMISSIONS))

        parts = clean_name.split(" ", 1)
        first_name = parts[0]
        last_name = parts[1] if len(parts) > 1 else ""
        employee_id = user_db.allocate_employee_id(resolved_prefix)
        doj = (date_of_joining or "").strip() or now.date().isoformat()
        resolved_designation = (designation or job_role or "Company Super Admin").strip()

        new_user_payload = {
            "user_id": str(ObjectId()),
            "employee_id": employee_id,
            "org_id": org_id,
            "company_name": clean_org_name,
            "org_name": clean_org_name,
            "name": clean_name,
            "first_name": first_name,
            "last_name": last_name,
            "designation": resolved_designation,
            "job_role": (job_role or "").strip(),
            "phone": (phone or "").strip(),
            "industry": (industry or "").strip(),
            "industry_role": (role or "").strip(),
            "account_type": clean_account_type,
            "email": normalized_email,
            "password": hash_password(password),
            "is_active": True,
            "status": "active",
            "role": "super_admin",
            "password_expires_at": None,
            "password_changed_at": None,
            "date_of_joining": doj,
            "created": now,
        }

        try:
            created_user = user_db.create_user(new_user_payload)
            master_user_data = {
                key: val for key, val in created_user.items() if key not in ("_id", "id")
            }
            master_user_data["urlidentifier"] = urlidentifier
            db.create_user(master_user_data)
        except DuplicateKeyError as exc:
            try:
                db.drop_database_by_name(user_db.db_name)
            except Exception:
                pass
            db.get_master_collection(db.companies_collection).delete_one({"_id": created_org["_id"]})
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "status": "error",
                    "code": "invalid_input",
                    "errors": {"email": ["This email is already registered"]},
                },
            ) from exc
        except Exception:
            # Clean up created org if initial user creation fails
            try:
                db.drop_database_by_name(user_db.db_name)
            except Exception:
                pass
            db.get_master_collection(db.companies_collection).delete_one({"_id": created_org["_id"]})
            raise

        db.update_organization(org_id, {"created_by": str(created_user["_id"])})
        created_org["created_by"] = str(created_user["_id"])

        db.upsert_master_org_user(
            {
                "user_id": str(created_user["_id"]),
                "org_id": org_id,
                "email": normalized_email,
                "urlidentifier": urlidentifier,
                "db_name": user_db.db_name,
                "role": "super_admin",
                "status": "active",
            }
        )

        return format_user_response(created_user)
    
    def signup(
        self,
        name: str,
        email: str,
        org_name: str,
        country: str,
        state: str,
        phone: str,
        password: str,
        confirm_password: str,
    ) -> dict[str, Any]:
        try:
            db = DBManager()

            if password != confirm_password:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "status": "error",
                        "code": "invalid_input",
                        "errors": {"password": ["Passwords do not match"]},
                    },
                )
            hashed_password = hash_password(password)
            clean_name = name.strip()
            clean_org_name = (org_name or "").strip() or clean_name
            normalized_email = email.strip().lower()
            prefix = derive_company_prefix(clean_org_name)

            created_org = db.create_organization(
                {
                    "name": clean_org_name,
                    "org_name": clean_org_name,
                    "prefix": prefix,
                    "email": normalized_email,
                    "country": country.strip(),
                    "state": state.strip(),
                    "phone": phone.strip(),
                    "status": "active",
                }
            )
            if not created_org:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail={
                        "status": "error",
                        "code": "internal_error",
                        "message": "Failed to create organization",
                    },
                )
            org_id = created_org.get("id")
            urlidentifier = created_org.get("urlidentifier")
            db_name = created_org.get("db_name")
            if not org_id or not urlidentifier or not db_name:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail={
                        "status": "error",
                        "code": "internal_error",
                        "message": "Failed to create organization",
                    },
                )
            user_db = UserDBManager(urlidentifier, org_id=org_id)
            user_db.create_indexes()
            user_db.ensure_role_permissions(org_id, dict(DEFAULT_ROLE_PERMISSIONS))

            parts = clean_name.split(" ", 1)
            user = {
                "user_id": str(ObjectId()),
                "employee_id": user_db.allocate_employee_id(prefix),
                "org_id": org_id,
                "name": clean_name,
                "first_name": parts[0],
                "last_name": parts[1] if len(parts) > 1 else "",
                "email": normalized_email,
                "password": hashed_password,
                "phone": phone.strip(),
                "role": "super_admin",
                "is_active": True,
                "status": "active",
            }
            try:
                created_user = user_db.create_user(user)
                if not created_user:
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail={
                            "status": "error",
                            "code": "internal_error",
                            "message": "Failed to create user",
                        },
                    )
                master_user_data = {
                    key: val for key, val in created_user.items() if key not in ("_id", "id")
                }
                master_user_data["urlidentifier"] = urlidentifier
                db.create_user(master_user_data)
            except DuplicateKeyError as exc:
                try:
                    db.drop_database_by_name(user_db.db_name)
                except Exception:
                    pass
                db.get_master_collection(db.companies_collection).delete_one({"_id": created_org["_id"]})
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "status": "error",
                        "code": "invalid_input",
                        "errors": {"email": ["This email is already registered"]},
                    },
                ) from exc
            except Exception:
                try:
                    db.drop_database_by_name(user_db.db_name)
                except Exception:
                    pass
                db.get_master_collection(db.companies_collection).delete_one({"_id": created_org["_id"]})
                raise

            db.update_organization(org_id, {"created_by": str(created_user["_id"])})

            db.upsert_master_org_user(
                {
                    "user_id": str(created_user["_id"]),
                    "org_id": org_id,
                    "email": normalized_email,
                    "urlidentifier": urlidentifier,
                    "db_name": db_name,
                    "role": "super_admin",
                    "status": "active",
                }
            )
            return {
                "message": "Account created successfully",
                "status": "success",
                "data":{
                    "user_id": created_user["user_id"],
                    "employee_id": created_user["employee_id"],
                    "org_id": created_user["org_id"],
                    "company_name": clean_org_name,
                    "name": clean_name,
                    "first_name": parts[0],
                    "last_name": parts[1] if len(parts) > 1 else "",
                    "email": normalized_email,
                    "phone": phone.strip(),
                    "role": created_user["role"]
                }
            }
        except Exception as e:
            logger.debug(f"Failed to sign up: {e}", extra={"org_name": org_name})
            raise

    def login(
        self,
        email: str,
        password: str,
        ip_address: str | None,
        user_agent: str,
        login_type: str = "password",
        url_identifier: str | None = None,
        org_id: str | None = None,
    ) -> dict[str, Any]:
        identifier = org_id or url_identifier
        with _tenant_db_context(identifier, email=email) as (company, user_db):
            normalized_email = email.strip().lower()
            db_user = user_db.get_user_by_email(normalized_email)

            if not db_user:
                return {
                    "status": "error",
                    "code": "user_not_found",
                    "message": "No user with this email exists",
                    "http_status": status.HTTP_404_NOT_FOUND,
                }

            user_id = str(db_user["_id"])

            if not verify_password(password, db_user.get("password", "")):
                log_user_access(user_id, "login", "failed", ip_address, user_agent, user_db=user_db)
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
                db_user["org_id"] = str(company["_id"])

            formatted = format_user_response(db_user)
            access_token, refresh_token, expires_in, _token_row_id = create_token_session(
                {**db_user, "id": user_id},
                login_type=login_type,
            )

            log_user_access(user_id, "login", "success", ip_address, user_agent, user_db=user_db)

            return {
                "status": "success",
                "user": formatted,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_in": expires_in,
            }

    def google_login(
        self,
        credential: str,
        ip_address: str | None,
        user_agent: str,
        url_identifier: str | None = None,
        org_id: str | None = None,
    ) -> dict[str, Any]:
        idinfo = google_id_token.verify_oauth2_token(
            credential,
            google_auth_requests.Request(),
            settings.GOOGLE_CLIENT_ID,
        )
        email = idinfo.get("email")
        if not email:
            raise ValueError("Email not found in Google token")

        identifier = org_id or url_identifier
        with _tenant_db_context(identifier, email=email) as (company, user_db):
            db_user = user_db.get_user_by_email(email.strip().lower())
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
                db_user["org_id"] = str(company["_id"])

            user_id = str(db_user["_id"])
            access_token, refresh_token, expires_in, _token_row_id = create_token_session(
                {**db_user, "id": user_id},
                login_type="google",
            )
            log_user_access(user_id, "login", "success", ip_address, user_agent, user_db=user_db)

            return {
                "status": "success",
                "user": format_user_response(db_user),
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_in": expires_in,
            }

    def refresh_tokens(self, refresh_token_str: str) -> dict[str, Any]:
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
        identifier = None if org_id in ("default", "platform", "") else org_id
        if not identifier and payload.get("urlidentifier"):
            identifier = str(payload["urlidentifier"])

        with _tenant_db_context(identifier) as (_company, user_db):
            refresh_hash = hash_token(refresh_token_str)
            token_row = user_db.get_collection(user_db.user_tokens_collection).find_one(
                {"refresh_token_hash": refresh_hash}
            )
            if not token_row:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token revoked or already used",
                )

            user_id = str(token_row.get("user_id") or "")
            db_user = user_db.get_user_by_id(user_id)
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

    def logout(
        self,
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

    def request_password_reset(
        self,
        email: str,
        url_identifier: str | None = None,
        org_id: str | None = None,
    ) -> None:
        identifier = org_id or url_identifier
        with _tenant_db_context(identifier, email=email) as (company, user_db):
            db_user = user_db.get_user_by_email(email.strip().lower())
            if not db_user:
                return

            resolved_org_id = resolve_user_org_id(db_user)
            if resolved_org_id == "default" and company:
                resolved_org_id = str(company["_id"])
            token = generate_password_reset_token(str(db_user["_id"]), org_id=resolved_org_id)
            reset_url = f"{settings.FRONTEND_BASE_URL}/reset-password?token={token}"
            display_name = db_user.get("name") or db_user.get("email")
            EmailService().send_password_reset_email(db_user["email"], display_name, reset_url)

    def confirm_password_reset(self, token: str, new_password: str) -> dict[str, Any]:
        user_id, org_id = verify_password_reset_token_claims(token)
        if not ObjectId.is_valid(user_id):
            return {"status": "error", "message": "User not found"}

        identifier = None if org_id in ("default", "platform", "") else org_id
        with _tenant_db_context(identifier) as (_company, user_db):
            db_user = user_db.get_user_by_id(user_id)
            if not db_user:
                return {"status": "error", "message": "User not found"}

            user_db.update_user(
                str(db_user["_id"]),
                {
                    "password": hash_password(new_password),
                    "password_expires_at": None,
                    "password_changed_at": datetime.now(timezone.utc),
                },
            )
            revoke_all_user_tokens(str(db_user["_id"]))
            return {"status": "success", "message": "Password has been reset successfully"}

    def change_password(
        self,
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
