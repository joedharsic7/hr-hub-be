from collections.abc import AsyncGenerator, Callable, Sequence
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from bson import ObjectId
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict

from src import settings
from src.service.auth.token_store import get_org_role_permissions
from src.service.companies.company_service import resolve_company_by_identifier
from src.service.database import DBManager, UserDBManager, reset_active_db, set_active_db
from src.service.helpers import ensure_aware_utc, serialize_doc
from src.service.jwt_handler import (
    hash_token,
    is_admin_role,
    is_owner_role,
    is_super_admin_role,
    is_user_active,
    resolve_user_org_id,
    resolve_user_role,
    verify_token,
)

database = DBManager()
bearer_scheme = HTTPBearer(auto_error=False)

_EXEMPT_DEVICE_TYPES = {"mobile", "chromeplugin"}
_ORIGIN_SKIP_PATHS = {"/docs", "/openapi.json", "/redoc", "/api/v1/docs", "/api/v1/openapi.json", "/api/v1/redoc"}


class CurrentUser(BaseModel):
    """Typed current-user representation with dict-style compatibility for existing services."""

    model_config = ConfigDict(extra="allow")

    user_id: str
    org_id: str
    role: str
    urlidentifier: str = ""
    id: str = ""
    employee_id: str = ""
    company_name: str = ""
    db_name: str = ""
    email: str = ""
    name: str = ""
    first_name: str = ""
    last_name: str = ""
    designation: str = ""
    is_active: bool = True
    status: str = "active"
    token_row_id: str = ""
    date_of_joining: str | None = None
    password_changed_at: str | None = None

    def _as_dict(self) -> dict[str, Any]:
        return self.model_dump()

    def __getitem__(self, key: str) -> Any:
        data = self._as_dict()
        if key in data:
            return data[key]
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        return self._as_dict().get(key, default)

    def items(self):
        return self._as_dict().items()

    def keys(self):
        return self._as_dict().keys()

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._as_dict()


def _is_exempt_client(request: Request) -> bool:
    device_type = (request.headers.get("devicetype") or "").strip().lower()
    return device_type in _EXEMPT_DEVICE_TYPES


def _extract_bearer_strict(request: Request) -> str:
    """Step 1: Read Authorization: Bearer <token>; raise 401 if missing or malformed."""
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    parts = auth_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization header",
        )
    token = parts[1].strip()
    if not token or " " in token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization header",
        )
    return token


def _get_allowed_domains() -> set[str]:
    raw = settings.ALLOWED_DOMAINS
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _check_origin(request: Request) -> None:
    """Validate Origin/Referer host against allowed domains when ENABLE_CORS_CHECK is enabled."""
    if not settings.ENABLE_CORS_CHECK:
        return
    if _is_exempt_client(request):
        return
    if request.url.path in _ORIGIN_SKIP_PATHS:
        return

    raw_origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not raw_origin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin or Referer header required",
        )

    parsed = urlparse(raw_origin.strip())
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid Origin header",
        )

    allowed = _get_allowed_domains()
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    if host not in allowed and netloc not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin not allowed",
        )


def resolve_tenant_db_for_org_id(org_id: str | None) -> str | None:
    """Resolve the MongoDB database name for a verified JWT's org_id (None = master DB)."""
    if not org_id or org_id in ("default", "platform"):
        return None
    company = resolve_company_by_identifier(org_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Company not found",
        )
    company_status = str(company.get("status", "active")).strip().lower()
    if company_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Company is {company_status}",
        )
    return str(company["db_name"])


def _lookup_role_permissions(org_id: str, role: str) -> str | list[str] | None:
    mapping = get_org_role_permissions(org_id)
    if role in mapping:
        return mapping[role]
    role_lower = role.lower()
    for key, val in mapping.items():
        if str(key).lower() == role_lower:
            return val
    return None


def _check_permissions(
    request: Request,
    org_id: str,
    role: str,
    resources: str | Sequence[str],
) -> None:
    """Enforce <resource>:READ / <resource>:ALL / '*' role permissions."""
    role_perms = _lookup_role_permissions(org_id, role)
    if role_perms == "*" or role_perms == ["*"]:
        return
    if not isinstance(role_perms, list):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )

    method = request.method.upper()
    needed = "READ" if (method == "GET" or (method == "POST" and "/list" in request.url.path)) else "ALL"

    resource_list = [resources] if isinstance(resources, str) else list(resources)
    perm_set = {str(p) for p in role_perms}

    for resource in resource_list:
        if f"{resource}:ALL" in perm_set:
            return
        if needed == "READ" and f"{resource}:READ" in perm_set:
            return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Insufficient permissions",
    )


def _validate_token_in_resolved_db(
    token: str,
    resources: str | Sequence[str] | None = None,
    request: Request | None = None,
) -> tuple[CurrentUser, Any]:
    """Verify HS256 JWT, bind tenant DB from org_id, validate user_tokens + user + RBAC."""
    try:
        payload = verify_token(token)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token",
        ) from exc

    if payload.get("token_type") != "access_token":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
        )

    token_org_id = str(payload.get("org_id") or "default")
    db_name = resolve_tenant_db_for_org_id(token_org_id)
    user_db = UserDBManager(
        urlidentifier=str(payload.get("urlidentifier") or ""),
        org_id=token_org_id,
        db_name=db_name,
        master_db=database,
    )
    db_ctx = set_active_db(db_name)

    try:
        token_hash = hash_token(token)
        token_row = user_db.get_collection(user_db.user_tokens_collection).find_one(
            {"access_token_hash": token_hash}
        )
        if not token_row:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token",
            )

        expires_at = ensure_aware_utc(token_row.get("expires_at"))
        if expires_at and expires_at <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token",
            )

        user_id = str(token_row.get("user_id") or payload.get("sub") or payload.get("user_id") or "")
        user_doc = user_db.get_user_by_id(user_id)

        active, reason = is_user_active(user_doc)
        if not active or not user_doc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=reason or "Account is inactive",
            )

        serialized = serialize_doc(user_doc) or {}
        serialized.pop("password", None)
        db_user_id = str(user_doc["_id"])
        org_id = resolve_user_org_id(user_doc)
        role = resolve_user_role(user_doc)

        if resources is not None and request is not None:
            _check_permissions(request, org_id, role, resources)

        serialized.update(
            {
                "user_id": db_user_id,
                "id": db_user_id,
                "org_id": org_id,
                "urlidentifier": str(
                    serialized.get("urlidentifier")
                    or serialized.get("url_identifier")
                    or payload.get("urlidentifier")
                    or ""
                ),
                "role": role,
                "db_name": db_name or database.db_name,
                "token_row_id": str(token_row["_id"]),
            }
        )
        return CurrentUser(**serialized), db_ctx
    except Exception:
        reset_active_db(db_ctx)
        raise


def validate_access_token_and_user(
    token: str,
    resources: str | Sequence[str] | None = None,
    request: Request | None = None,
) -> CurrentUser:
    """Validate an access token standalone (cleans up DB context before returning)."""
    user, db_ctx = _validate_token_in_resolved_db(token, resources=resources, request=request)
    reset_active_db(db_ctx)
    return user


def _authenticate_request(
    request: Request,
    resources: str | Sequence[str] | None = None,
) -> tuple[CurrentUser, Any]:
    """Execute full ordered auth pipeline and keep tenant DB context active for the request."""
    token = _extract_bearer_strict(request)
    _check_origin(request)
    return _validate_token_in_resolved_db(token, resources=resources, request=request)


async def auth_user(
    request: Request,
    _credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AsyncGenerator[CurrentUser, None]:
    """Reusable FastAPI auth dependency (binds tenant DB for the request lifetime)."""
    current_user, db_ctx = _authenticate_request(request, resources=None)
    try:
        yield current_user
    finally:
        reset_active_db(db_ctx)


def get_auth_dependency(
    resources: str | Sequence[str] | None = None,
) -> Callable[..., AsyncGenerator[CurrentUser, None]]:
    """Build a FastAPI dependency enforcing auth, tenant DB binding, and resource permissions."""

    async def _dependency(
        request: Request,
        _credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    ) -> AsyncGenerator[CurrentUser, None]:
        current_user, db_ctx = _authenticate_request(request, resources=resources)
        try:
            yield current_user
        finally:
            reset_active_db(db_ctx)

    return _dependency


def _fetch_user_from_token(token: str) -> CurrentUser | None:
    """Validate a bearer token through steps 4-7, returning CurrentUser or None."""
    try:
        return validate_access_token_and_user(token)
    except HTTPException:
        return None


def get_current_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> CurrentUser | None:
    """Return CurrentUser if a valid stateful Bearer access token is provided, else None."""
    if not credentials or credentials.scheme.lower() != "bearer":
        return None
    return _fetch_user_from_token(credentials.credentials)


def get_current_user(
    current_user: CurrentUser = Depends(auth_user),
) -> CurrentUser:
    """Backward-compatible alias for `auth_user`."""
    return current_user


def require_owner(
    current_user: CurrentUser = Depends(auth_user),
) -> CurrentUser:
    """Require platform owner privileges (master DB only)."""
    if not is_owner_role(current_user) or current_user.org_id not in ("default", "platform"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform owner access required",
        )
    return current_user


def require_admin(
    current_user: CurrentUser = Depends(auth_user),
) -> CurrentUser:
    """Require admin or super_admin privileges."""
    if not is_admin_role(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return current_user


def require_superadmin(
    current_user: CurrentUser = Depends(auth_user),
) -> CurrentUser:
    """Require super_admin privileges."""
    if not is_super_admin_role(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super admin access required",
        )
    return current_user


def extract_bearer_token(request: Request) -> str | None:
    """Extract raw Bearer token from Request headers."""
    auth_header = request.headers.get("Authorization", "")
    parts = auth_header.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1].strip()
        return token if token and " " not in token else None
    return None
