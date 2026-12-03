from datetime import datetime, timedelta, timezone
import re
import secrets
import string
from typing import Any
from uuid import uuid4

from bson import ObjectId

from src.service.auth.auth_service import format_user_response
from src.service.auth.token_store import revoke_all_user_tokens
from src.service.companies.company_service import (
    allocate_employee_id_for_active_db,
    resolve_company_by_identifier,
)
from src.service.database import DBManager
from src.service.email_service import EmailService
from src.service.helpers import ensure_aware_utc, parse_object_id, parse_user_agent
from src.service.jwt_handler import hash_password, resolve_user_role

database = DBManager()


class UserService:
    @staticmethod
    def list_basic_users() -> list[dict[str, Any]]:
        cursor = database.get_collection("users").find(
            {}, {"name": 1, "email": 1, "employee_id": 1, "role": 1}
        ).sort("name", 1)
        docs = cursor.to_list(length=None)
        return [
            {
                "id": str(doc["_id"]),
                "employee_id": doc.get("employee_id", ""),
                "name": doc.get("name", ""),
                "email": doc.get("email", ""),
                "role": resolve_user_role(doc),
            }
            for doc in docs
        ]

    @staticmethod
    def get_user_profile(user: dict[str, Any]) -> dict[str, Any]:
        user_id = user["id"]
        ups = database.get_collection("user_projects").find({"user_id": user_id}).to_list(length=None)
        project_oids = [
            ObjectId(up["project_id"])
            for up in ups
            if ObjectId.is_valid(str(up.get("project_id", "")))
        ]
        projects_map: dict[str, dict[str, Any]] = {}
        if project_oids:
            projs = database.get_collection("projects").find({"_id": {"$in": project_oids}}).to_list(length=None)
            projects_map = {str(p["_id"]): p for p in projs}

        projects = [
            {
                "user_project_id": str(up["_id"]),
                "project_id": up["project_id"],
                "project_name": projects_map.get(up["project_id"], {}).get("name", ""),
                "role": up.get("role", "collaborator"),
            }
            for up in ups
            if up["project_id"] in projects_map
        ]

        return {
            "projects": projects,
            "projects_count": len(projects),
        }

    @staticmethod
    def update_profile(
        user: dict[str, Any],
        first_name: str | None,
        last_name: str | None,
        designation: str | None,
    ) -> dict[str, Any]:
        fn = first_name if first_name is not None else user.get("first_name", "")
        ln = last_name if last_name is not None else user.get("last_name", "")
        desig = designation if designation is not None else user.get("designation", "")
        full_name = f"{fn} {ln}".strip()

        users_col = database.get_collection("users")
        users_col.update_one(
            {"_id": ObjectId(user["id"])},
            {
                "$set": {
                    "first_name": fn,
                    "last_name": ln,
                    "name": full_name,
                    "designation": desig,
                }
            },
        )
        updated = users_col.find_one({"_id": ObjectId(user["id"])})
        return format_user_response(updated)

    @staticmethod
    def generate_temp_password(length: int = 12) -> str:
        alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
        return "".join(secrets.choice(alphabet) for _ in range(length))

    @staticmethod
    def create_user(
        email: str,
        first_name: str,
        last_name: str,
        role: str,
        designation: str,
        date_of_joining: str,
        org_id: str = "default",
        password: str | None = None,
    ) -> dict[str, Any]:
        users_col = database.get_collection("users")
        normalized_email = email.strip().lower()
        if users_col.find_one({"email": normalized_email}):
            raise ValueError("A user with this email already exists")

        raw_password = password if password else UserService.generate_temp_password()
        expires_at = None if password else (datetime.now(timezone.utc) + timedelta(hours=24))

        company = resolve_company_by_identifier(org_id)
        employee_id = allocate_employee_id_for_active_db(org_id) if company else ""
        company_name = (company.get("name") or company.get("org_name") or "") if company else ""
        urlidentifier = (
            (company.get("urlidentifier") or company.get("url_identifier") or "")
            if company
            else ""
        )

        new_user = {
            "user_id": str(uuid4()),
            "employee_id": employee_id,
            "org_id": org_id or "default",
            "company_name": company_name,
            "name": f"{first_name.strip()} {last_name.strip()}".strip(),
            "first_name": first_name.strip(),
            "last_name": last_name.strip(),
            "designation": designation.strip(),
            "email": normalized_email,
            "password": hash_password(raw_password),
            "is_active": True,
            "status": "active",
            "role": role,
            "password_expires_at": expires_at,
            "password_changed_at": None,
            "date_of_joining": date_of_joining.strip(),
            "created_at": datetime.now(timezone.utc),
        }
        result = users_col.insert_one(new_user)
        new_user["_id"] = result.inserted_id

        if company:
            database.upsert_master_org_user(
                {
                    "user_id": str(result.inserted_id),
                    "org_id": str(company["_id"]),
                    "email": normalized_email,
                    "urlidentifier": urlidentifier,
                    "db_name": str(company.get("db_name") or ""),
                    "role": role,
                    "status": "active",
                }
            )

        EmailService().send_welcome_email_with_temp_password(
            normalized_email, first_name.strip(), raw_password
        )
        return format_user_response(new_user)

    @staticmethod
    def get_users_list(
        search: str, page: int, page_size: int
    ) -> dict[str, Any]:
        users_col = database.get_collection("users")
        query: dict[str, Any] = {}
        if search:
            regex = {"$regex": re.escape(search), "$options": "i"}
            query = {"$or": [{"name": regex}, {"email": regex}, {"designation": regex}]}

        total = users_col.count_documents(query)
        total_pages = max(1, (total + page_size - 1) // page_size)
        offset = (page - 1) * page_size

        users = (
            users_col.find(query)
            .sort("name", 1)
            .skip(offset)
            .limit(page_size)
            .to_list(length=page_size)
        )

        user_ids = [str(u["_id"]) for u in users]
        ups = (
            database.get_collection("user_projects")
            .find({"user_id": {"$in": user_ids}})
            .to_list(length=None)
        )
        project_oids = [
            ObjectId(up["project_id"])
            for up in ups
            if ObjectId.is_valid(str(up.get("project_id", "")))
        ]
        projects_map: dict[str, dict[str, Any]] = {}
        if project_oids:
            projs = (
                database.get_collection("projects")
                .find({"_id": {"$in": project_oids}})
                .to_list(length=None)
            )
            projects_map = {str(p["_id"]): p for p in projs}

        projects_by_user: dict[str, list[dict[str, Any]]] = {}
        for up in ups:
            proj = projects_map.get(up["project_id"])
            if proj:
                projects_by_user.setdefault(up["user_id"], []).append(
                    {
                        "project_id": up["project_id"],
                        "project_name": proj.get("name", ""),
                        "role": up.get("role", "collaborator"),
                    }
                )

        active_count = users_col.count_documents({"is_active": True})
        roles_count = 2

        data = [
            {
                "id": str(u["_id"]),
                "user_id": str(u.get("user_id", "")),
                "employee_id": u.get("employee_id", ""),
                "name": u.get("name", ""),
                "first_name": u.get("first_name", ""),
                "last_name": u.get("last_name", ""),
                "email": u.get("email", ""),
                "designation": u.get("designation", ""),
                "role": resolve_user_role(u),
                "is_active": bool(u.get("is_active", True)),
                "status": u.get("status", "active"),
                "projects": projects_by_user.get(str(u["_id"]), []),
            }
            for u in users
        ]

        return {
            "count": total,
            "total_pages": total_pages,
            "current_page": page,
            "page_size": page_size,
            "active_count": active_count,
            "roles_count": roles_count,
            "users": data,
        }

    @staticmethod
    def update_user_admin(
        user_id: str, requesting_user_id: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        oid = parse_object_id(user_id, "User")
        users_col = database.get_collection("users")
        target = users_col.find_one({"_id": oid})
        if not target:
            raise ValueError("User not found")

        updates: dict[str, Any] = {}
        should_revoke_tokens = False
        if "is_active" in data and data["is_active"] is not None:
            if str(target["_id"]) == str(requesting_user_id):
                raise ValueError("You cannot deactivate your own account")
            is_active_val = bool(data["is_active"])
            updates["is_active"] = is_active_val
            if not is_active_val:
                updates["status"] = data.get("status") or "inactive"
                should_revoke_tokens = True
            elif "status" not in data:
                updates["status"] = "active"

        if "status" in data and data["status"] is not None:
            new_status = str(data["status"]).strip().lower()
            if new_status in ("inactive", "blocked", "suspended") and str(target["_id"]) == str(requesting_user_id):
                raise ValueError("You cannot deactivate your own account")
            updates["status"] = new_status
            if new_status in ("inactive", "blocked", "suspended"):
                updates["is_active"] = False
                should_revoke_tokens = True
            elif new_status == "active" and "is_active" not in data:
                updates["is_active"] = True

        if "first_name" in data or "last_name" in data:
            fn = data.get("first_name") if data.get("first_name") is not None else target.get("first_name", "")
            ln = data.get("last_name") if data.get("last_name") is not None else target.get("last_name", "")
            updates["first_name"] = fn
            updates["last_name"] = ln
            updates["name"] = f"{fn} {ln}".strip()

        if "designation" in data and data["designation"] is not None:
            updates["designation"] = data["designation"]

        if "role" in data and data["role"] is not None:
            updates["role"] = data["role"]

        if updates:
            users_col.update_one({"_id": oid}, {"$set": updates})
            target = users_col.find_one({"_id": oid})

        if should_revoke_tokens:
            revoke_all_user_tokens(str(oid))

        return {
            "id": str(target["_id"]),
            "is_active": bool(target.get("is_active", True)),
            "status": target.get("status", "active"),
            "message": "User updated successfully",
        }

    @staticmethod
    def delete_user(user_id: str, requesting_user_id: str) -> None:
        oid = parse_object_id(user_id, "User")
        users_col = database.get_collection("users")
        target = users_col.find_one({"_id": oid})
        if not target:
            raise ValueError("User not found")
        if str(target["_id"]) == str(requesting_user_id):
            raise ValueError("You cannot delete your own account")
        revoke_all_user_tokens(str(oid))
        users_col.delete_one({"_id": oid})
        database.delete_master_org_user(str(oid))

    @staticmethod
    def get_access_logs(user_id: str) -> list[dict[str, Any]]:
        logs = (
            database.get_collection("user_access_logs")
            .find({"user_id": user_id})
            .sort("timestamp", -1)
            .limit(50)
            .to_list(length=50)
        )
        return [
            {
                "id": str(log["_id"]),
                "action": log.get("action", ""),
                "status": log.get("status", ""),
                "ip_address": log.get("ip_address"),
                "device": parse_user_agent(log.get("user_agent", "")),
                "timestamp": ensure_aware_utc(log.get("timestamp")).isoformat()
                if log.get("timestamp")
                else "",
            }
            for log in logs
        ]

    @staticmethod
    def get_recent_activities(user_id: str) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        one_week_ago = now - timedelta(days=7)
        one_week_ago_date = (now.date() - timedelta(days=7)).isoformat()

        activities: list[dict[str, Any]] = []

        # 1. Access Logs
        access_logs = (
            database.get_collection("user_access_logs")
            .find({"user_id": user_id, "timestamp": {"$gte": one_week_ago}})
            .sort("timestamp", -1)
            .limit(10)
            .to_list(length=10)
        )
        for log in access_logs:
            ts_obj = ensure_aware_utc(log.get("timestamp"))
            if ts_obj:
                action = log.get("action", "login")
                activities.append(
                    {
                        "action": "Login" if action == "login" else action.replace("_", " ").title(),
                        "timestamp": ts_obj.isoformat(),
                        "status": log.get("status", "success"),
                        "timestamp_obj": ts_obj,
                    }
                )

        # 2. Timesheets
        ups = database.get_collection("user_projects").find({"user_id": user_id}).to_list(length=None)
        up_ids = [str(up["_id"]) for up in ups]
        if up_ids:
            timesheets = (
                database.get_collection("timesheets")
                .find({"user_project_id": {"$in": up_ids}, "updated_at": {"$gte": one_week_ago}})
                .sort("updated_at", -1)
                .limit(5)
                .to_list(length=5)
            )
            for ts in timesheets:
                ts_obj = ensure_aware_utc(ts.get("updated_at"))
                if ts_obj:
                    activities.append(
                        {
                            "action": "Timesheet Submitted",
                            "timestamp": ts_obj.isoformat(),
                            "status": "success",
                            "timestamp_obj": ts_obj,
                        }
                    )

        # 3. Leaves
        leaves = (
            database.get_collection("leave_requests")
            .find({"employee_id": user_id, "applied_on": {"$gte": one_week_ago}})
            .sort("applied_on", -1)
            .limit(5)
            .to_list(length=5)
        )
        for leave in leaves:
            ts_obj = ensure_aware_utc(leave.get("applied_on"))
            if ts_obj:
                activities.append(
                    {
                        "action": "Leave Applied",
                        "timestamp": ts_obj.isoformat(),
                        "status": "success" if leave.get("status") in ("pending", "approved") else "failed",
                        "timestamp_obj": ts_obj,
                    }
                )

        # 4. Attendance Logs
        att_logs = (
            database.get_collection("attendance_logs")
            .find({"employee_id": user_id, "date": {"$gte": one_week_ago_date}})
            .sort("date", -1)
            .limit(5)
            .to_list(length=5)
        )
        for att in att_logs:
            ts_obj = ensure_aware_utc(att.get("clock_in"))
            if not ts_obj and att.get("date"):
                ts_obj = datetime.fromisoformat(f"{att['date']}T00:00:00+00:00")
            if ts_obj:
                activities.append(
                    {
                        "action": "Clocked In",
                        "timestamp": ts_obj.isoformat(),
                        "status": "success",
                        "timestamp_obj": ts_obj,
                    }
                )

        activities.sort(key=lambda x: x["timestamp_obj"], reverse=True)
        top_activities = activities[:10]
        for act in top_activities:
            act.pop("timestamp_obj", None)
        return top_activities
