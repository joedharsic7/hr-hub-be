import hashlib
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import bcrypt
import jwt

from src import settings


def _get_secret_key() -> str:
    secret = settings.SECRET_KEY or os.getenv("SECRET_KEY", "")
    if not secret:
        raise RuntimeError("SECRET_KEY is not configured")
    return secret


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    if not hashed_password:
        return False
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except Exception:
        return False


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest of a JWT or opaque token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def resolve_user_org_id(user_doc: dict[str, Any]) -> str:
    """Return the user's organization ID, defaulting to 'default' for single-tenant records."""
    org_id = user_doc.get("org_id")
    if org_id is None or not str(org_id).strip():
        return "default"
    return str(org_id).strip()


ADMIN_ROLES = {"super_admin", "superadmin", "admin"}
SUPER_ADMIN_ROLES = {"super_admin", "superadmin"}


def resolve_user_role(user_doc: dict[str, Any] | Any) -> str:
    """Resolve the role string for a user document (e.g. 'super_admin', 'admin', 'user')."""
    explicit_role = user_doc.get("role") if hasattr(user_doc, "get") else getattr(user_doc, "role", None)
    if isinstance(explicit_role, str) and explicit_role.strip():
        return explicit_role.strip()
    if user_doc.get("is_superuser"):
        return "super_admin"
    if user_doc.get("is_staff"):
        return "admin"
    return "user"


def is_admin_role(user_doc: dict[str, Any] | Any) -> bool:
    """Return True if the user holds an admin or super_admin role."""
    return resolve_user_role(user_doc).lower() in ADMIN_ROLES or bool(
        user_doc.get("is_staff") or user_doc.get("is_superuser")
    )


def is_super_admin_role(user_doc: dict[str, Any] | Any) -> bool:
    """Return True if the user holds a super_admin role."""
    return resolve_user_role(user_doc).lower() in SUPER_ADMIN_ROLES or bool(
        user_doc.get("is_superuser")
    )


def is_owner_role(user_doc: dict[str, Any] | Any) -> bool:
    """Return True if the user holds the platform owner role."""
    return resolve_user_role(user_doc).lower() == "owner"


def is_user_active(user_doc: dict[str, Any] | None) -> tuple[bool, str]:
    """Check whether a user exists and is neither inactive, blocked, nor suspended."""
    if not user_doc:
        return False, "User not found"
    if not user_doc.get("is_active", True):
        return False, "Account is inactive"
    user_status = str(user_doc.get("status", "active") or "active").strip().lower()
    if user_status in ("inactive", "blocked", "suspended"):
        return False, f"Account is {user_status}"
    return True, ""


def _normalize_token_type(token_type: str) -> str:
    if token_type in ("access", "access_token"):
        return "access_token"
    if token_type in ("refresh", "refresh_token"):
        return "refresh_token"
    raise ValueError(f"Unsupported token_type: {token_type}")


def generate_token_with_expiry(
    user: dict[str, Any] | str,
    token_type: str,
    expires_delta: timedelta | None = None,
    org_id: str | None = None,
    role: str | None = None,
    urlidentifier: str | None = None,
) -> tuple[str, datetime]:
    """Generate a signed HS256 JWT token and return `(token, expires_at)`."""
    normalized_type = _normalize_token_type(token_type)
    if isinstance(user, dict):
        user_id = str(user.get("id") or user.get("_id"))
        resolved_org_id = org_id or resolve_user_org_id(user)
        resolved_role = role or resolve_user_role(user)
        resolved_urlidentifier = (
            urlidentifier
            or user.get("urlidentifier")
            or user.get("url_identifier")
            or ""
        )
    else:
        user_id = str(user)
        resolved_org_id = org_id or "default"
        resolved_role = role or "user"
        resolved_urlidentifier = urlidentifier or ""

    now = datetime.now(timezone.utc)
    if expires_delta is None:
        days = (
            settings.ACCESS_TOKEN_EXPIRE_DAYS
            if normalized_type == "access_token"
            else settings.REFRESH_TOKEN_EXPIRE_DAYS
        )
        expires_delta = timedelta(days=days)
    expiry = now + expires_delta

    payload: dict[str, Any] = {
        "sub": user_id,
        "user_id": user_id,
        "org_id": resolved_org_id,
        "role": resolved_role,
        "token_type": normalized_type,
        "jti": str(uuid4()),
        "iat": now,
        "exp": expiry,
        "iss": settings.JWT_ISSUER,
    }
    if resolved_urlidentifier:
        payload["urlidentifier"] = str(resolved_urlidentifier)
    token = jwt.encode(payload, _get_secret_key(), algorithm="HS256")
    return token, expiry


def generate_token(user: dict[str, Any] | str, token_type: str) -> str:
    """Generate a signed HS256 JWT token ('access_token' or 'refresh_token')."""
    token, _ = generate_token_with_expiry(user, token_type)
    return token


def verify_token(token: str) -> dict[str, Any]:
    """Verify and decode an HS256 JWT token with signature and expiry enforcement."""
    return jwt.decode(
        token,
        _get_secret_key(),
        algorithms=["HS256"],
        options={
            "verify_exp": True,
            "require": ["sub", "user_id", "token_type", "exp", "iat"],
        },
    )


def generate_password_reset_token(user_id: str, org_id: str = "default") -> str:
    """Generate a 1-hour JWT token for password resets."""
    now = datetime.now(timezone.utc)
    payload = {
        "user_id": str(user_id),
        "org_id": org_id,
        "type": "password_reset",
        "exp": now + timedelta(hours=1),
        "iat": now,
    }
    return jwt.encode(payload, _get_secret_key(), algorithm="HS256")


def verify_password_reset_token_claims(token: str) -> tuple[str, str]:
    """Verify a password reset token and return `(user_id, org_id)`."""
    try:
        payload = jwt.decode(
            token,
            _get_secret_key(),
            algorithms=["HS256"],
            options={"verify_exp": True, "require": ["user_id", "exp", "iat"]},
        )
        if payload.get("type") != "password_reset":
            raise jwt.InvalidTokenError("Incorrect token type")
        return str(payload["user_id"]), str(payload.get("org_id") or "default")
    except (jwt.ExpiredSignatureError, jwt.DecodeError, jwt.InvalidTokenError, KeyError, RuntimeError) as exc:
        raise ValueError("Invalid or expired token") from exc


def verify_password_reset_token(token: str) -> str:
    """Verify a password reset token and return its user_id."""
    user_id, _ = verify_password_reset_token_claims(token)
    return user_id
