from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timezone
import hashlib
import logging
import re
from typing import Any, Callable, Iterator

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.collection import Collection
from pymongo.database import Database

from src.settings import MONGODB_MASTER_DB, MONGODB_URI, MONGODB_USER_DB_PREFIX

logger = logging.getLogger(__name__)

_active_db_name: ContextVar[str | None] = ContextVar("_active_db_name", default=None)


def set_active_db(db_name: str | None) -> Token[str | None]:
    """Bind a tenant database name to the current execution context."""
    return _active_db_name.set(db_name)


def reset_active_db(token: Token[str | None]) -> None:
    """Restore the previous active database context."""
    _active_db_name.reset(token)


def get_active_db_name() -> str | None:
    """Return the currently active tenant database name, or None for master DB."""
    return _active_db_name.get()


def derive_user_db_name(urlidentifier: str) -> str:
    """Create a valid MongoDB database name derived from urlidentifier."""
    cleaned = re.sub(r"[^a-z0-9_]", "_", str(urlidentifier or "").strip().lower())
    return f"{MONGODB_USER_DB_PREFIX}{cleaned}"[:60]


class DBManager:
    """Class-based MongoDB client and Master database manager."""

    _instance: "DBManager | None" = None

    def __new__(
        cls,
        uri: str = MONGODB_URI,
        db_name: str = MONGODB_MASTER_DB,
    ) -> "DBManager":
        if uri == MONGODB_URI and db_name == MONGODB_MASTER_DB:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance
        instance = super().__new__(cls)
        instance._initialized = False
        return instance

    def __init__(
        self,
        uri: str = MONGODB_URI,
        db_name: str = MONGODB_MASTER_DB,
    ) -> None:
        if self._initialized:
            return
        self._uri = uri
        self.db_name = db_name
        self._client: MongoClient | None = None
        self.db: Any = None
        self._custom_dbs: dict[str, Any] = {}
        self._custom_db_factory: Callable[[str], Any] | None = None
        self._initialized = True

        self.companies_collection = "organization"
        self.org_users_collection = "org_users"
        self.counters_collection = "counters"
        self.users_collection = "users"
        self.user_tokens_collection = "user_tokens"
        self.audit_logs_collection = "audit_logs"
        self.role_permissions_collection = "role_permissions"
        self.org_settings_collection = "org_settings"
        self.user_access_logs_collection = "user_access_logs"
        self.projects_collection = "projects"
        self.user_projects_collection = "user_projects"
        self.timesheets_collection = "timesheets"
        self.leave_requests_collection = "leave_requests"
        self.leave_balances_collection = "leave_balances"
        self.attendance_logs_collection = "attendance_logs"
        self.notifications_collection = "notifications"
        logger.info("Configured DBManager for master database '%s'.", db_name)

    @property
    def client(self) -> MongoClient:
        if self._client is None:
            self._client = MongoClient(self._uri, tz_aware=True)
        return self._client

    def configure_custom_dbs(
        self,
        master_db: Any,
        factory: Callable[[str], Any] | None = None,
    ) -> None:
        """Override master and tenant database objects (used by unit tests)."""
        self.db = master_db
        self._custom_dbs = {}
        self._custom_db_factory = factory

    def get_master_database(self) -> Database | Any:
        """Return the central master database holding platform users and companies."""
        if self.db is None:
            self.db = self.client[self.db_name]
        return self.db

    def get_master_collection(self, name: str) -> Collection | Any:
        """Return a collection from the central master database."""
        return self.get_master_database()[name]

    def get_database_by_name(self, db_name: str | None) -> Database | Any:
        """Return a specific MongoDB database by name, or the master DB if empty."""
        if not db_name or db_name == self.db_name:
            return self.get_master_database()
        if self._custom_db_factory is not None:
            if db_name not in self._custom_dbs:
                self._custom_dbs[db_name] = self._custom_db_factory(db_name)
            return self._custom_dbs[db_name]
        return self.client[db_name]

    def drop_database_by_name(self, db_name: str) -> None:
        """Drop a company's isolated database (refusing to drop the master database)."""
        if not db_name or db_name == self.db_name:
            raise ValueError("Cannot drop master database")
        if self._custom_db_factory is not None:
            self._custom_dbs.pop(db_name, None)
            return
        self.client.drop_database(db_name)

    def get_database(self) -> Database | Any:
        """Return the active tenant database for the current request, or master DB."""
        active = _active_db_name.get()
        if active:
            return self.get_database_by_name(active)
        return self.get_master_database()

    def get_collection(self, name: str) -> Collection | Any:
        """Return a collection from the active tenant or master database."""
        return self.get_database()[name]

    def __getitem__(self, name: str) -> Collection | Any:
        """Allow subscript access to active database collections."""
        return self.get_collection(name)

    def close(self) -> None:
        """Close MongoDB client connection."""
        if self._client is not None:
            self._client.close()
            self._client = None
            logger.info("Closed MongoDB connection.")

    @staticmethod
    def generate_unique_urlidentifier(org_id: str) -> str:
        """Generate a unique 16-character alphabetic URL identifier from org_id."""
        hashed = hashlib.sha256(str(org_id).encode()).hexdigest()
        return "".join(filter(str.isalpha, hashed))[:16]

    def create_organization(self, data: dict[str, Any]) -> dict[str, Any]:
        """Insert a new organization in Master DB and generate its urlidentifier from _id."""
        now = datetime.now(timezone.utc)
        doc = {
            **data,
            "created": data.get("created") or now,
            "updated": data.get("updated") or now,
        }
        col = self.get_master_collection(self.companies_collection)
        result = col.insert_one(doc)
        org_id = str(result.inserted_id)

        urlidentifier = (
            doc.get("urlidentifier")
            or doc.get("url_identifier")
            or self.generate_unique_urlidentifier(org_id)
        )
        db_name = doc.get("db_name") or derive_user_db_name(urlidentifier)

        col.update_one(
            {"_id": result.inserted_id},
            {
                "$set": {
                    "urlidentifier": urlidentifier,
                    "url_identifier": urlidentifier,
                    "db_name": db_name,
                    "updated": datetime.now(timezone.utc),
                }
            },
        )
        created = col.find_one({"_id": result.inserted_id}) or {
            **doc,
            "_id": result.inserted_id,
            "urlidentifier": urlidentifier,
            "url_identifier": urlidentifier,
            "db_name": db_name,
        }
        created["id"] = org_id
        return created

    def get_organization_by_id(self, org_id: str) -> dict[str, Any] | None:
        """Look up an organization record in Master DB by its ObjectId string."""
        if not org_id or not ObjectId.is_valid(str(org_id).strip()):
            return None
        return self.get_master_collection(self.companies_collection).find_one(
            {"_id": ObjectId(str(org_id).strip())}
        )

    def get_organization_by_identifier(self, identifier: str) -> dict[str, Any] | None:
        """Look up an organization in Master DB by ObjectId, url_identifier, or urlidentifier."""
        if not identifier or not str(identifier).strip():
            return None
        clean = str(identifier).strip()
        col = self.get_master_collection(self.companies_collection)
        if ObjectId.is_valid(clean):
            doc = col.find_one({"_id": ObjectId(clean)})
            if doc:
                return doc
        lowered = clean.lower()
        return col.find_one(
            {"$or": [{"url_identifier": lowered}, {"urlidentifier": lowered}]}
        )

    def update_organization(self, org_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        """Update an organization record in Master DB."""
        if not org_id or not ObjectId.is_valid(str(org_id).strip()):
            return None
        oid = ObjectId(str(org_id).strip())
        col = self.get_master_collection(self.companies_collection)
        col.update_one(
            {"_id": oid},
            {"$set": {**data, "updated": datetime.now(timezone.utc)}},
        )
        return col.find_one({"_id": oid})

    def create_user(self, data: dict[str, Any]) -> dict[str, Any]:
        """Insert a user record into Master DB `users` collection."""
        now = datetime.now(timezone.utc)
        doc = {k: v for k, v in data.items() if k not in ("_id", "id")}
        doc.setdefault("user_id", str(ObjectId()))
        doc.setdefault("created", now)
        doc["updated"] = now
        col = self.get_master_collection(self.users_collection)
        res = col.insert_one(doc)
        doc["_id"] = res.inserted_id
        doc["id"] = str(res.inserted_id)
        return doc

    def upsert_master_org_user(self, data: dict[str, Any]) -> dict[str, Any] | None:
        """Persist a lightweight user-to-org mapping in Master DB `org_users` collection."""
        user_id = str(data.get("user_id") or "")
        org_id = str(data.get("org_id") or "")
        if not user_id or not org_id:
            return None
        now = datetime.now(timezone.utc)
        col = self.get_master_collection(self.org_users_collection)
        payload = {
            "user_id": user_id,
            "org_id": org_id,
            "email": str(data.get("email") or "").strip().lower(),
            "urlidentifier": str(data.get("urlidentifier") or data.get("url_identifier") or "").strip(),
            "db_name": str(data.get("db_name") or "").strip(),
            "role": str(data.get("role") or "user"),
            "status": str(data.get("status") or "active"),
            "updated": now,
        }
        col.update_one(
            {"user_id": user_id, "org_id": org_id},
            {"$set": payload, "$setOnInsert": {"created": now}},
            upsert=True,
        )
        return col.find_one({"user_id": user_id, "org_id": org_id})

    def get_org_mappings_by_email(self, email: str) -> list[dict[str, Any]]:
        """Return active organization records from Master DB that an email belongs to."""
        normalized_email = str(email or "").strip().lower()
        if not normalized_email:
            return []
        mappings = (
            self.get_master_collection(self.org_users_collection)
            .find({"email": normalized_email})
            .to_list(length=None)
        )
        orgs: list[dict[str, Any]] = []
        seen_org_ids: set[str] = set()
        for mapping in mappings:
            org_id = str(mapping.get("org_id") or "")
            if not org_id or org_id in seen_org_ids:
                continue
            org = self.get_organization_by_identifier(org_id)
            if not org:
                continue
            seen_org_ids.add(org_id)
            orgs.append(org)
        return orgs

    def delete_master_org_user(self, user_id: str, org_id: str | None = None) -> None:
        """Remove a user's org mapping(s) from Master DB."""
        query: dict[str, Any] = {"user_id": str(user_id)}
        if org_id:
            query["org_id"] = str(org_id)
        self.get_master_collection(self.org_users_collection).delete_many(query)

    def delete_master_org_users_for_org(self, org_id: str) -> None:
        """Remove all org_users mappings belonging to an organization."""
        self.get_master_collection(self.org_users_collection).delete_many({"org_id": str(org_id)})

    def create_indexes_for_db(self, target_db: Database | Any, include_master: bool = False) -> None:
        """Create required indexes on a given database (master or company tenant DB)."""
        if include_master:
            target_db[self.companies_collection].create_index(
                [("url_identifier", ASCENDING)], unique=True
            )
            target_db[self.companies_collection].create_index(
                [("db_name", ASCENDING)], unique=True
            )
            target_db[self.companies_collection].create_index([("name", ASCENDING)])
            target_db[self.org_users_collection].create_index(
                [("user_id", ASCENDING), ("org_id", ASCENDING)], unique=True
            )
            target_db[self.org_users_collection].create_index([("email", ASCENDING)])

        # Users
        users_col = target_db[self.users_collection]
        if include_master:
            if hasattr(users_col, "index_information") and "email_1" in users_col.index_information():
                users_col.drop_index("email_1")
            users_col.create_index([("email", ASCENDING), ("org_id", ASCENDING)], unique=True)
        else:
            users_col.create_index([("email", ASCENDING)], unique=True)
        users_col.create_index([("user_id", ASCENDING)], unique=True)

        # User tokens (stateful JWT store)
        target_db[self.user_tokens_collection].create_index(
            [("access_token_hash", ASCENDING)], unique=True
        )
        target_db[self.user_tokens_collection].create_index(
            [("refresh_token_hash", ASCENDING)], unique=True
        )
        target_db[self.user_tokens_collection].create_index([("user_id", ASCENDING)])
        target_db[self.user_tokens_collection].create_index(
            [("refresh_expires_at", ASCENDING)], expireAfterSeconds=0
        )

        # Audit logs (one document per session linked by token_row_id)
        target_db[self.audit_logs_collection].create_index(
            [("token_row_id", ASCENDING)], unique=True
        )
        target_db[self.audit_logs_collection].create_index(
            [("user_id", ASCENDING), ("timestamp", DESCENDING)]
        )

        # Role permissions & org settings
        target_db[self.role_permissions_collection].create_index(
            [("org_id", ASCENDING)], unique=True
        )
        target_db[self.org_settings_collection].create_index(
            [("org_id", ASCENDING)], unique=True
        )

        # User access logs
        target_db[self.user_access_logs_collection].create_index(
            [("user_id", ASCENDING), ("timestamp", DESCENDING)]
        )

        # Projects & UserProjects
        target_db[self.projects_collection].create_index([("name", ASCENDING)])
        target_db[self.user_projects_collection].create_index(
            [("user_id", ASCENDING), ("project_id", ASCENDING)], unique=True
        )

        # Timesheets
        target_db[self.timesheets_collection].create_index(
            [("user_project_id", ASCENDING), ("date", DESCENDING)]
        )

        # Leaves
        target_db[self.leave_requests_collection].create_index(
            [("employee_id", ASCENDING), ("applied_on", DESCENDING)]
        )
        target_db[self.leave_balances_collection].create_index(
            [("employee_id", ASCENDING), ("leave_type", ASCENDING)], unique=True
        )

        # Attendance
        target_db[self.attendance_logs_collection].create_index(
            [("employee_id", ASCENDING), ("date", ASCENDING)], unique=True
        )

        # Notifications
        target_db[self.notifications_collection].create_index(
            [("user_id", ASCENDING), ("created", DESCENDING)]
        )

    def create_indexes(self) -> None:
        """Create required indexes on the master database."""
        self.create_indexes_for_db(self.get_master_database(), include_master=True)


class UserDBManager:
    """Class-based MongoDB manager for an organization's isolated user database."""

    def __init__(
        self,
        urlidentifier: str | None = None,
        org_id: str | None = None,
    ) -> None:
        self.master = DBManager()
        self.urlidentifier = (urlidentifier or "").strip()
        self.org_id = (org_id or "").strip()

        self.counters_collection = self.master.counters_collection
        self.users_collection = self.master.users_collection
        self.user_tokens_collection = self.master.user_tokens_collection
        self.audit_logs_collection = self.master.audit_logs_collection
        self.role_permissions_collection = self.master.role_permissions_collection
        self.org_settings_collection = self.master.org_settings_collection
        self.user_access_logs_collection = self.master.user_access_logs_collection
        self.projects_collection = self.master.projects_collection
        self.user_projects_collection = self.master.user_projects_collection
        self.timesheets_collection = self.master.timesheets_collection
        self.leave_requests_collection = self.master.leave_requests_collection
        self.leave_balances_collection = self.master.leave_balances_collection
        self.attendance_logs_collection = self.master.attendance_logs_collection
        self.notifications_collection = self.master.notifications_collection

        resolved_db_name: str | None = None
        if self.org_id and self.org_id.lower() not in ("default", "platform"):
            org_doc = self.master.get_organization_by_identifier(self.org_id)
            if org_doc:
                resolved_url = org_doc.get("urlidentifier") or org_doc.get("url_identifier")
                if not self.urlidentifier and resolved_url:
                    self.urlidentifier = str(resolved_url).strip()
                resolved_db_name = org_doc.get("db_name") or (
                    derive_user_db_name(resolved_url) if resolved_url else None
                )
        if not resolved_db_name and self.urlidentifier and self.urlidentifier.lower() not in ("default", "platform"):
            org_doc = self.master.get_organization_by_identifier(self.urlidentifier)
            if org_doc and org_doc.get("db_name"):
                resolved_db_name = org_doc["db_name"]
            else:
                resolved_db_name = derive_user_db_name(self.urlidentifier)

        self._is_master_fallback = not resolved_db_name or resolved_db_name == self.master.db_name
        self.db_name: str = resolved_db_name or self.master.db_name
        self.db: Any = self.master.get_database_by_name(resolved_db_name)

    def get_collection(self, name: str) -> Collection | Any:
        """Return a collection from this user/tenant database."""
        return self.db[name]

    def __getitem__(self, name: str) -> Collection | Any:
        return self.get_collection(name)

    def create_indexes(self) -> None:
        """Create required tenant indexes on this user database."""
        self.master.create_indexes_for_db(self.db, include_master=False)

    @contextmanager
    def bind_context(self) -> Iterator["UserDBManager"]:
        """Temporarily bind this user database as the active context database."""
        token = set_active_db(None if self._is_master_fallback else self.db_name)
        try:
            yield self
        finally:
            reset_active_db(token)

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        return self.db[self.users_collection].find_one({"email": email.strip().lower()})

    def get_user_by_email_and_org(self, email: str, org_id: str) -> dict[str, Any] | None:
        return self.db[self.users_collection].find_one(
            {"email": email.strip().lower(), "org_id": str(org_id)}
        )

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        uid = str(user_id or "")
        col = self.db[self.users_collection]
        if ObjectId.is_valid(uid):
            doc = col.find_one({"_id": ObjectId(uid)})
            if doc:
                return doc
        return col.find_one({"user_id": uid})

    def create_user(self, data: dict[str, Any]) -> dict[str, Any]:
        """Insert a user document into this user DB, mapped to org_id if set."""
        now = datetime.now(timezone.utc)
        doc = {**data}
        if self.org_id and not doc.get("org_id"):
            doc["org_id"] = self.org_id
        doc.pop("urlidentifier", None)
        doc.pop("url_identifier", None)
        doc.setdefault("user_id", str(ObjectId()))
        doc.setdefault("created", now)
        doc.setdefault("updated", now)
        res = self.db[self.users_collection].insert_one(doc)
        doc["_id"] = res.inserted_id
        doc["id"] = str(res.inserted_id)
        return doc

    def update_user(self, user_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        uid = str(user_id or "")
        col = self.db[self.users_collection]
        query = {"_id": ObjectId(uid)} if ObjectId.is_valid(uid) else {"user_id": uid}
        col.update_one(query, {"$set": data})
        return col.find_one(query)

    def allocate_employee_id(self, prefix: str) -> str:
        """Atomically increment employee counter in this user DB and return e.g. 'ZT0001'."""
        counters_col = self.db[self.counters_collection]
        doc = counters_col.find_one_and_update(
            {"_id": "employee_seq"},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        seq = int(doc["seq"])
        return f"{prefix}{seq:04d}"

    def ensure_role_permissions(self, org_id: str, roles: dict[str, Any]) -> None:
        """Seed default role_permissions for org_id in this user DB if missing."""
        now = datetime.now(timezone.utc)
        self.db[self.role_permissions_collection].update_one(
            {"org_id": str(org_id)},
            {
                "$setOnInsert": {
                    "org_id": str(org_id),
                    "roles": dict(roles),
                    "created": now,
                    "updated": now,
                }
            },
            upsert=True,
        )
