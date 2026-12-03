from contextvars import ContextVar, Token
import logging
from typing import Any, Callable
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.collection import Collection
from pymongo.database import Database

from src.settings import MONGODB_URI, MONGODB_DB_NAME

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


class DBManager:
    """Class-based MongoDB client and multi-database manager."""

    _instance: "DBManager | None" = None

    def __new__(
        cls,
        uri: str = MONGODB_URI,
        db_name: str = MONGODB_DB_NAME,
    ) -> "DBManager":
        if uri == MONGODB_URI and db_name == MONGODB_DB_NAME:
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
        db_name: str = MONGODB_DB_NAME,
    ) -> None:
        if self._initialized:
            return
        self.db_name = db_name
        self.client: MongoClient = MongoClient(
            uri,
            tz_aware=True,
        )
        self.db: Any = self.client[db_name]
        self._custom_dbs: dict[str, Any] = {}
        self._custom_db_factory: Callable[[str], Any] | None = None
        self._initialized = True
        logger.info("Initialized MongoDB client for master database '%s'.", db_name)
        self.companies_collection = "companies"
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
        return self.db

    def get_master_collection(self, name: str) -> Collection | Any:
        """Return a collection from the central master database."""
        return self.db[name]

    def get_database_by_name(self, db_name: str | None) -> Database | Any:
        """Return a specific MongoDB database by name, or the master DB if empty."""
        if not db_name or db_name == self.db_name:
            return self.db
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
        return self.db

    def get_collection(self, name: str) -> Collection | Any:
        """Return a collection from the active tenant or master database."""
        return self.get_database()[name]

    def __getitem__(self, name: str) -> Collection | Any:
        """Allow subscript access to active database collections."""
        return self.get_collection(name)

    def close(self) -> None:
        """Close MongoDB client connection."""
        self.client.close()
        logger.info("Closed MongoDB connection.")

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

        # Users
        target_db[self.users_collection].create_index([("email", ASCENDING)], unique=True)
        target_db[self.users_collection].create_index([("user_id", ASCENDING)], unique=True)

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
            [("user_id", ASCENDING), ("created_at", DESCENDING)]
        )

    def create_indexes(self) -> None:
        """Create required indexes on the master database."""
        self.create_indexes_for_db(self.db, include_master=True)
