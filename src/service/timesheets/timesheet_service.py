from datetime import date, datetime, timedelta, timezone
import logging
from typing import Any
from bson import ObjectId

from src.service.database import DBManager
from src.service.email_service import EmailService
from src.service.helpers import parse_object_id
from src.service.jwt_handler import is_admin_role

database = DBManager()
logger = logging.getLogger(__name__)


def _leave_day_value(work_type: str) -> float:
    if work_type == "full_day_leave":
        return 1.0
    if work_type == "half_day_leave":
        return 0.5
    return 0.0


def get_salary_period(reference_date: date | None = None) -> tuple[date, date]:
    """Salary period: 20th of previous month -> 20th of current month, capped at today."""
    today = reference_date or date.today()
    if today.day >= 20:
        period_start = date(today.year, today.month, 20)
        if today.month == 12:
            period_end_deadline = date(today.year + 1, 1, 20)
        else:
            period_end_deadline = date(today.year, today.month + 1, 20)
    else:
        if today.month == 1:
            period_start = date(today.year - 1, 12, 20)
        else:
            period_start = date(today.year, today.month - 1, 20)
        period_end_deadline = date(today.year, today.month, 20)

    period_end = min(period_end_deadline, today)
    return period_start, period_end


def get_working_days(start: date, end: date) -> list[date]:
    days: list[date] = []
    current = start
    while current <= end:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


class TimesheetService:
    @staticmethod
    def _enrich_timesheets(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not docs:
            return []
        up_oids = [
            ObjectId(d["user_project_id"])
            for d in docs
            if ObjectId.is_valid(str(d.get("user_project_id", "")))
        ]
        ups = (
            database.get_collection("user_projects").find({"_id": {"$in": up_oids}}).to_list(length=None)
            if up_oids
            else []
        )
        up_map = {str(up["_id"]): up for up in ups}

        user_oids = [
            ObjectId(up["user_id"])
            for up in ups
            if ObjectId.is_valid(str(up.get("user_id", "")))
        ]
        proj_oids = [
            ObjectId(up["project_id"])
            for up in ups
            if ObjectId.is_valid(str(up.get("project_id", "")))
        ]
        users = (
            database.get_collection("users").find({"_id": {"$in": user_oids}}).to_list(length=None)
            if user_oids
            else []
        )
        projs = (
            database.get_collection("projects").find({"_id": {"$in": proj_oids}}).to_list(length=None)
            if proj_oids
            else []
        )
        user_map = {str(u["_id"]): u for u in users}
        proj_map = {str(p["_id"]): p for p in projs}

        results = []
        for d in docs:
            up = up_map.get(d.get("user_project_id", ""), {})
            u = user_map.get(up.get("user_id", ""), {})
            p = proj_map.get(up.get("project_id", ""), {})
            wt = d.get("work_type", "working")
            results.append(
                {
                    "id": str(d["_id"]),
                    "user_project": d.get("user_project_id", ""),
                    "date": d.get("date", ""),
                    "task_name": d.get("task_name"),
                    "description": d.get("description", ""),
                    "duration": float(d["duration"]) if d.get("duration") is not None else None,
                    "work_type": wt,
                    "user_name": u.get("name"),
                    "project_name": p.get("name"),
                    "leave_day_value": _leave_day_value(wt),
                }
            )
        return results

    @staticmethod
    def get_timesheets(
        user: dict[str, Any],
        month_year: str | None = None,
        month: int | None = None,
        year: int | None = None,
        user_project: str | None = None,
        project_id: str | None = None,
        work_type: str | None = None,
    ) -> dict[str, Any]:
        is_admin = is_admin_role(user)
        query: dict[str, Any] = {}

        if not is_admin:
            ups = database.get_collection("user_projects").find({"user_id": user["id"]}).to_list(length=None)
            up_ids = [str(up["_id"]) for up in ups]
            query["user_project_id"] = {"$in": up_ids}

        parsed_month: int | None = None
        parsed_year: int | None = None
        if month_year:
            try:
                m_str, y_str = month_year.split("/")
                parsed_month, parsed_year = int(m_str), int(y_str)
            except (ValueError, AttributeError):
                pass
        elif month is not None and year is not None:
            parsed_month, parsed_year = month, year

        if parsed_month and parsed_year:
            prefix = f"{parsed_year:04d}-{parsed_month:02d}-"
            query["date"] = {"$regex": f"^{prefix}"}

        if user_project:
            if "user_project_id" in query and isinstance(query["user_project_id"], dict):
                allowed = set(query["user_project_id"]["$in"])
                query["user_project_id"] = user_project if user_project in allowed else "__none__"
            else:
                query["user_project_id"] = user_project

        if project_id:
            proj_ups = (
                database.get_collection("user_projects")
                .find({"project_id": project_id}, {"_id": 1})
                .to_list(length=None)
            )
            proj_up_ids = [str(up["_id"]) for up in proj_ups]
            if "user_project_id" in query:
                existing = query["user_project_id"]
                if isinstance(existing, dict):
                    proj_up_ids = [uid for uid in proj_up_ids if uid in existing["$in"]]
                elif isinstance(existing, str):
                    proj_up_ids = [existing] if existing in proj_up_ids else []
            query["user_project_id"] = {"$in": proj_up_ids}

        if work_type:
            query["work_type"] = work_type

        docs = database.get_collection("timesheets").find(query).sort("date", -1).to_list(length=None)
        enriched = TimesheetService._enrich_timesheets(docs)

        total_duration = sum(float(d.get("duration") or 0.0) for d in docs)
        leave_days = sum(_leave_day_value(d.get("work_type", "working")) for d in docs)

        return {
            "timesheets": enriched,
            "statistics": {
                "total_duration": total_duration,
                "leave_days": leave_days,
            },
        }

    @staticmethod
    def create_timesheet(user: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
        up_id = str(data.get("user_project", ""))
        if not ObjectId.is_valid(up_id):
            raise ValueError("User-Project assignment not found")

        up = database.get_collection("user_projects").find_one({"_id": ObjectId(up_id)})
        if not up:
            raise ValueError("User-Project assignment not found")

        is_admin = is_admin_role(user)
        if up["user_id"] != user["id"] and not is_admin:
            raise PermissionError("You can only create timesheets for your own project assignments")

        doc = {
            "user_project_id": up_id,
            "date": data["date"],
            "task_name": data.get("task_name"),
            "description": data.get("description", ""),
            "duration": data.get("duration"),
            "work_type": data.get("work_type", "working"),
            "updated_at": datetime.now(timezone.utc),
        }
        res = database.get_collection("timesheets").insert_one(doc)
        doc["_id"] = res.inserted_id
        enriched = TimesheetService._enrich_timesheets([doc])
        return enriched[0]

    @staticmethod
    def get_timesheet_for_user(pk: str, user: dict[str, Any]) -> dict[str, Any] | None:
        oid = parse_object_id(pk, "Timesheet")
        doc = database.get_collection("timesheets").find_one({"_id": oid})
        if not doc:
            return None

        up = None
        if ObjectId.is_valid(str(doc.get("user_project_id", ""))):
            up = database.get_collection("user_projects").find_one(
                {"_id": ObjectId(doc["user_project_id"])}
            )
        is_admin = is_admin_role(user)
        if not is_admin and (not up or up["user_id"] != user["id"]):
            return None

        enriched = TimesheetService._enrich_timesheets([doc])
        return enriched[0]

    @staticmethod
    def update_timesheet(
        pk: str, user: dict[str, Any], data: dict[str, Any]
    ) -> dict[str, Any]:
        oid = parse_object_id(pk, "Timesheet")
        col = database.get_collection("timesheets")
        doc = col.find_one({"_id": oid})
        if not doc:
            raise ValueError("Timesheet not found or access denied")

        up = None
        if ObjectId.is_valid(str(doc.get("user_project_id", ""))):
            up = database.get_collection("user_projects").find_one(
                {"_id": ObjectId(doc["user_project_id"])}
            )
        is_admin = is_admin_role(user)
        if not is_admin and (not up or up["user_id"] != user["id"]):
            raise ValueError("Timesheet not found or access denied")

        updates: dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
        if data.get("user_project") is not None:
            new_up_id = str(data["user_project"])
            if not ObjectId.is_valid(new_up_id):
                raise LookupError("User-Project assignment not found")
            new_up = database.get_collection("user_projects").find_one({"_id": ObjectId(new_up_id)})
            if not new_up:
                raise LookupError("User-Project assignment not found")
            if not is_admin and new_up["user_id"] != user["id"]:
                raise PermissionError(
                    "You can only assign timesheets to your own project assignments"
                )
            updates["user_project_id"] = new_up_id

        for field in ("date", "task_name", "description", "duration", "work_type"):
            if field in data and data[field] is not None:
                updates[field] = data[field]

        col.update_one({"_id": oid}, {"$set": updates})
        updated = col.find_one({"_id": oid})
        enriched = TimesheetService._enrich_timesheets([updated])
        return enriched[0]

    @staticmethod
    def delete_timesheet(pk: str, user: dict[str, Any]) -> None:
        oid = parse_object_id(pk, "Timesheet")
        col = database.get_collection("timesheets")
        doc = col.find_one({"_id": oid})
        if not doc:
            raise ValueError("Timesheet not found or access denied")

        up = None
        if ObjectId.is_valid(str(doc.get("user_project_id", ""))):
            up = database.get_collection("user_projects").find_one(
                {"_id": ObjectId(doc["user_project_id"])}
            )
        is_admin = is_admin_role(user)
        if not is_admin and (not up or up["user_id"] != user["id"]):
            raise ValueError("Timesheet not found or access denied")

        col.delete_one({"_id": oid})

    @staticmethod
    def get_user_timesheet_list(user: dict[str, Any]) -> list[dict[str, Any]] | dict[str, Any]:
        is_staff = is_admin_role(user)
        if is_staff:
            users = database.get_collection("users").find({"is_active": True}).to_list(length=None)
            ups = database.get_collection("user_projects").find({}).to_list(length=None)
        else:
            users = [database.get_collection("users").find_one({"_id": ObjectId(user["id"])})]
            users = [u for u in users if u is not None]
            ups = database.get_collection("user_projects").find({"user_id": user["id"]}).to_list(length=None)

        proj_oids = [
            ObjectId(up["project_id"])
            for up in ups
            if ObjectId.is_valid(str(up.get("project_id", "")))
        ]
        projs = (
            database.get_collection("projects").find({"_id": {"$in": proj_oids}}).to_list(length=None)
            if proj_oids
            else []
        )
        proj_map = {str(p["_id"]): p for p in projs}

        ups_by_user: dict[str, list[dict[str, Any]]] = {}
        for up in ups:
            ups_by_user.setdefault(up["user_id"], []).append(up)

        response_data = []
        for u in users:
            uid = str(u["_id"])
            user_entry: dict[str, Any] = {
                "user_id": uid,
                "user_name": u.get("name", ""),
                "user_email": u.get("email", ""),
                "projects": [],
            }
            for up in ups_by_user.get(uid, []):
                proj = proj_map.get(up["project_id"])
                if not proj:
                    continue
                user_entry["projects"].append(
                    {
                        "user_project_id": str(up["_id"]),
                        "project_id": up["project_id"],
                        "project_name": proj.get("name", ""),
                        "role": up.get("role", "collaborator"),
                        "timesheets_link": f"user-timesheet/{up['_id']}/{up['project_id']}",
                    }
                )
            response_data.append(user_entry)

        if not is_staff and response_data:
            return response_data[0]
        return response_data

    @staticmethod
    def trigger_reminders(dry_run: bool = False) -> dict[str, Any]:
        period_start, period_end = get_salary_period()
        working_days = get_working_days(period_start, period_end)

        if not working_days:
            return {
                "period_start": str(period_start),
                "period_end": str(period_end),
                "working_days": 0,
                "emails_sent": 0,
                "emails_skipped": 0,
                "emails_failed": 0,
            }

        email_service = EmailService()
        sent = skipped = failed = 0

        ups = database.get_collection("user_projects").find({}).to_list(length=None)
        ups_by_user: dict[str, list[dict[str, Any]]] = {}
        for up in ups:
            ups_by_user.setdefault(up["user_id"], []).append(up)

        if not ups_by_user:
            return {
                "period_start": str(period_start),
                "period_end": str(period_end),
                "working_days": len(working_days),
                "emails_sent": 0,
                "emails_skipped": 0,
                "emails_failed": 0,
            }

        user_oids = [ObjectId(uid) for uid in ups_by_user if ObjectId.is_valid(uid)]
        users = (
            database.get_collection("users")
            .find({"_id": {"$in": user_oids}, "is_active": True})
            .to_list(length=None)
        )

        proj_oids = [
            ObjectId(up["project_id"])
            for up in ups
            if ObjectId.is_valid(str(up.get("project_id", "")))
        ]
        projs = (
            database.get_collection("projects").find({"_id": {"$in": proj_oids}}).to_list(length=None)
            if proj_oids
            else []
        )
        proj_map = {str(p["_id"]): p for p in projs}

        start_str = period_start.isoformat()
        end_str = period_end.isoformat()

        for user in users:
            uid = str(user["_id"])
            missing_by_project: dict[str, list[date]] = {}

            for up in ups_by_user.get(uid, []):
                proj = proj_map.get(up["project_id"])
                if not proj:
                    continue
                entries = (
                    database.get_collection("timesheets")
                    .find(
                        {
                            "user_project_id": str(up["_id"]),
                            "date": {"$gte": start_str, "$lte": end_str},
                            "work_type": {"$nin": ["weekend", "holiday"]},
                        },
                        {"date": 1},
                    )
                    .to_list(length=None)
                )
                filled_dates = {e["date"] for e in entries if e.get("date")}
                missing = [d for d in working_days if d.isoformat() not in filled_dates]
                if missing:
                    missing_by_project[proj.get("name", "Project")] = sorted(missing)

            if not missing_by_project:
                skipped += 1
                continue

            if dry_run:
                sent += 1
                continue

            name = user.get("name") or ""
            first_name = user.get("first_name") or (name.split()[0] if name else user["email"])
            success = email_service.send_timesheet_reminder(
                to_email=user["email"],
                first_name=first_name,
                missing_by_project=missing_by_project,
                period_start=period_start,
                period_end=period_end,
            )
            if success:
                sent += 1
            else:
                failed += 1

        return {
            "period_start": str(period_start),
            "period_end": str(period_end),
            "working_days": len(working_days),
            "emails_sent": sent,
            "emails_skipped": skipped,
            "emails_failed": failed,
        }
