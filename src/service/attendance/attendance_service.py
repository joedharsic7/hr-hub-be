from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from bson import ObjectId
from geopy.geocoders import Nominatim

from src.service.database import DBManager
from src.service.helpers import ensure_aware_utc
from src.service.jwt_handler import is_admin_role

database = DBManager()


def _reverse_geocode_sync(lat: float, lng: float) -> str | None:
    geolocator = Nominatim(user_agent="attendance_app")
    try:
        location = geolocator.reverse((lat, lng), exactly_one=True)
        return location.address if location else None
    except Exception:
        return None


def _local_now(utc_now: datetime) -> datetime:
    try:
        return utc_now.astimezone(ZoneInfo("Asia/Kolkata"))
    except Exception:
        return utc_now


class AttendanceService:
    @staticmethod
    def _enrich_logs(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not docs:
            return []
        emp_oids = [
            ObjectId(d["employee_id"])
            for d in docs
            if ObjectId.is_valid(str(d.get("employee_id", "")))
        ]
        users = (
            database.get_collection("users").find({"_id": {"$in": emp_oids}}).to_list(length=None)
            if emp_oids
            else []
        )
        user_map = {str(u["_id"]): u for u in users}

        results = []
        for d in docs:
            u = user_map.get(d.get("employee_id", ""), {})
            clock_in = ensure_aware_utc(d.get("clock_in"))
            clock_out = ensure_aware_utc(d.get("clock_out"))
            results.append(
                {
                    "id": str(d["_id"]),
                    "employee": d.get("employee_id", ""),
                    "employee_name": u.get("name"),
                    "date": d.get("date", ""),
                    "clock_in": clock_in.isoformat() if clock_in else None,
                    "clock_out": clock_out.isoformat() if clock_out else None,
                    "punch_in_latitude": d.get("punch_in_latitude"),
                    "punch_in_longitude": d.get("punch_in_longitude"),
                    "punch_in_address": d.get("punch_in_address"),
                    "punch_out_latitude": d.get("punch_out_latitude"),
                    "punch_out_longitude": d.get("punch_out_longitude"),
                    "punch_out_address": d.get("punch_out_address"),
                    "is_late_login": bool(d.get("is_late_login", False)),
                    "is_early_logout": bool(d.get("is_early_logout", False)),
                    "total_working_hours": float(d.get("total_working_hours", 0.0)),
                    "attendance_status": d.get("attendance_status", "Absent"),
                }
            )
        return results

    @staticmethod
    def get_logs(
        user: dict[str, Any], page: int | None = None, page_size: int | None = None
    ) -> list[dict[str, Any]] | dict[str, Any]:
        is_staff = is_admin_role(user)
        query = {} if is_staff else {"employee_id": user["id"]}
        col = database.get_collection("attendance_logs")

        if page is not None or page_size is not None:
            p = max(1, page or 1)
            ps = min(100, max(1, page_size or 10))
            total = col.count_documents(query)
            offset = (p - 1) * ps
            docs = col.find(query).sort("date", -1).skip(offset).limit(ps).to_list(length=ps)
            results = AttendanceService._enrich_logs(docs)
            return {
                "count": total,
                "next": None,
                "previous": None,
                "results": results,
            }

        docs = col.find(query).sort("date", -1).to_list(length=None)
        return AttendanceService._enrich_logs(docs)

    @staticmethod
    def clock_in(
        user: dict[str, Any], lat: float | None = None, lng: float | None = None
    ) -> dict[str, Any]:
        today_str = date.today().isoformat()
        col = database.get_collection("attendance_logs")
        existing = col.find_one({"employee_id": user["id"], "date": today_str})

        if existing and existing.get("clock_in"):
            raise ValueError("Already punched in today.")

        now = datetime.now(timezone.utc)
        local_dt = _local_now(now)
        is_late = local_dt.hour > 9 or (local_dt.hour == 9 and local_dt.minute > 30)

        address = None
        if lat is not None and lng is not None:
            address = _reverse_geocode_sync(lat, lng)

        if existing:
            updates: dict[str, Any] = {
                "clock_in": now,
                "is_late_login": is_late,
            }
            if lat is not None and lng is not None:
                updates["punch_in_latitude"] = lat
                updates["punch_in_longitude"] = lng
            if address:
                updates["punch_in_address"] = address
            col.update_one({"_id": existing["_id"]}, {"$set": updates})
            updated = col.find_one({"_id": existing["_id"]})
        else:
            doc = {
                "employee_id": user["id"],
                "date": today_str,
                "clock_in": now,
                "clock_out": None,
                "punch_in_latitude": lat,
                "punch_in_longitude": lng,
                "punch_in_address": address,
                "punch_out_latitude": None,
                "punch_out_longitude": None,
                "punch_out_address": None,
                "is_late_login": is_late,
                "is_early_logout": False,
                "total_working_hours": 0.0,
                "attendance_status": "Absent",
            }
            res = col.insert_one(doc)
            doc["_id"] = res.inserted_id
            updated = doc

        enriched = AttendanceService._enrich_logs([updated])
        return enriched[0]

    @staticmethod
    def clock_out(
        user: dict[str, Any], lat: float | None = None, lng: float | None = None
    ) -> dict[str, Any]:
        today_str = date.today().isoformat()
        col = database.get_collection("attendance_logs")
        log = col.find_one({"employee_id": user["id"], "date": today_str})
        if not log:
            raise ValueError("No punch in record found for today.")

        now = datetime.now(timezone.utc)
        local_dt = _local_now(now)

        updates: dict[str, Any] = {"clock_out": now}
        if lat is not None and lng is not None:
            updates["punch_out_latitude"] = lat
            updates["punch_out_longitude"] = lng
            address = _reverse_geocode_sync(lat, lng)
            if address:
                updates["punch_out_address"] = address

        clock_in = ensure_aware_utc(log.get("clock_in"))
        if clock_in:
            hours = (now - clock_in).total_seconds() / 3600
            updates["total_working_hours"] = round(hours, 2)
            if hours >= 8:
                updates["attendance_status"] = "Present"
            elif hours >= 4:
                updates["attendance_status"] = "Half Day"
            else:
                updates["attendance_status"] = "Absent"

            if local_dt.hour < 17:
                updates["is_early_logout"] = True

        col.update_one({"_id": log["_id"]}, {"$set": updates})
        updated = col.find_one({"_id": log["_id"]})
        enriched = AttendanceService._enrich_logs([updated])
        return enriched[0]
