from datetime import date
from typing import Any
from bson import ObjectId

from src.service.database import DBManager
from src.service.helpers import ensure_aware_utc

database = DBManager()


class AdminDashboardService:
    @staticmethod
    def get_stats(user: dict[str, Any]) -> dict[str, int]:
        timesheets = database.get_collection("timesheets").find({}, {"user_project_id": 1, "date": 1}).to_list(length=None)
        up_ids = {t.get("user_project_id") for t in timesheets if t.get("user_project_id")}
        up_oids = [ObjectId(uid) for uid in up_ids if ObjectId.is_valid(str(uid))]
        ups = (
            database.get_collection("user_projects").find({"_id": {"$in": up_oids}}).to_list(length=None)
            if up_oids
            else []
        )
        up_to_user = {str(up["_id"]): up["user_id"] for up in ups}

        distinct_submissions: set[tuple[str, str]] = set()
        for t in timesheets:
            uid = up_to_user.get(t.get("user_project_id", ""))
            dt = str(t.get("date", ""))
            if uid and len(dt) >= 7:
                distinct_submissions.add((uid, dt[:7]))  # (user_id, YYYY-MM)

        user_ups = database.get_collection("user_projects").find({"user_id": user["id"]}).to_list(length=None)
        active_projects = len({up["project_id"] for up in user_ups if up.get("project_id")})

        return {
            "timesheets_submitted": len(distinct_submissions),
            "active_projects": active_projects,
        }

    @staticmethod
    def get_recent_activities() -> list[dict[str, Any]]:
        logs = (
            database.get_collection("user_access_logs")
            .find({})
            .sort("timestamp", -1)
            .limit(5)
            .to_list(length=5)
        )
        user_oids = [
            ObjectId(log["user_id"])
            for log in logs
            if ObjectId.is_valid(str(log.get("user_id", "")))
        ]
        users = (
            database.get_collection("users").find({"_id": {"$in": user_oids}}).to_list(length=None)
            if user_oids
            else []
        )
        user_map = {str(u["_id"]): u for u in users}

        activities = []
        for log in logs:
            u = user_map.get(log.get("user_id", ""), {})
            user_name = u.get("name", "Unknown")
            status_val = log.get("status", "success")
            action_val = log.get("action", "login")
            icon = (
                "bi bi-check-circle-fill"
                if status_val == "success"
                else "bi bi-exclamation-triangle-fill"
            )
            icon_class = "activity-icon--green" if status_val == "success" else "activity-icon--amber"
            action_text = "logged in" if action_val == "login" else action_val.replace("_", " ")
            ts = ensure_aware_utc(log.get("timestamp"))
            activities.append(
                {
                    "icon": icon,
                    "iconClass": icon_class,
                    "text": f"<strong>{user_name}</strong> {action_text} ({status_val})",
                    "time": ts.isoformat() if ts else "",
                    "type": "System Access",
                }
            )
        return activities

    @staticmethod
    def get_upcoming_anniversaries() -> list[dict[str, Any]]:
        today = date.today()
        users = (
            database.get_collection("users")
            .find({"is_active": True, "date_of_joining": {"$ne": None}})
            .to_list(length=None)
        )

        anniversaries = []
        for user in users:
            doj_raw = user.get("date_of_joining")
            if not doj_raw:
                continue
            try:
                doj = date.fromisoformat(str(doj_raw)[:10])
            except ValueError:
                continue

            if doj.month != today.month:
                continue

            years = today.year - doj.year
            if years > 0:
                full_name = f"{user.get('first_name', '')} {user.get('last_name', '')}".strip() or user.get("name", "")
                anniversaries.append(
                    {
                        "name": full_name,
                        "years": f"{years} Years",
                        "date": doj.strftime("%b %d"),
                        "day_of_month": doj.day,
                    }
                )

        anniversaries.sort(key=lambda x: x["day_of_month"])
        return anniversaries
