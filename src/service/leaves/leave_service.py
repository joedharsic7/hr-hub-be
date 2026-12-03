from datetime import date, datetime, timezone
from typing import Any
from bson import ObjectId

from src.service.database import DBManager
from src.service.helpers import ensure_aware_utc, parse_object_id
from src.service.jwt_handler import is_admin_role
from src.service.notifications.notification_service import NotificationService

database = DBManager()

LEAVE_TYPES = ["CASUAL", "SICK", "EARNED", "WFH", "COMP_OFF"]


class LeaveService:
    @staticmethod
    def _enrich_requests(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not docs:
            return []
        user_ids: set[str] = set()
        for d in docs:
            if d.get("employee_id"):
                user_ids.add(d["employee_id"])
            if d.get("approver_id"):
                user_ids.add(d["approver_id"])
        oids = [ObjectId(uid) for uid in user_ids if ObjectId.is_valid(uid)]
        users = (
            database.get_collection("users").find({"_id": {"$in": oids}}).to_list(length=None)
            if oids
            else []
        )
        user_map = {str(u["_id"]): u for u in users}

        results = []
        for d in docs:
            emp = user_map.get(d.get("employee_id", ""), {})
            app = user_map.get(d.get("approver_id", ""), {})
            applied = ensure_aware_utc(d.get("applied_on"))
            updated = ensure_aware_utc(d.get("updated_at"))
            results.append(
                {
                    "id": str(d["_id"]),
                    "employee": d.get("employee_id", ""),
                    "employee_name": emp.get("name"),
                    "leave_type": d.get("leave_type", ""),
                    "start_date": d.get("start_date", ""),
                    "end_date": d.get("end_date", ""),
                    "reason": d.get("reason", ""),
                    "status": d.get("status", "pending"),
                    "approver": d.get("approver_id"),
                    "approver_name": app.get("name") if app else None,
                    "applied_on": applied.isoformat() if applied else None,
                    "updated_at": updated.isoformat() if updated else None,
                    "rejection_reason": d.get("rejection_reason"),
                }
            )
        return results

    @staticmethod
    def get_leave_requests(user: dict[str, Any]) -> list[dict[str, Any]]:
        is_staff = is_admin_role(user)
        query = {} if is_staff else {"employee_id": user["id"]}
        docs = (
            database.get_collection("leave_requests")
            .find(query)
            .sort("applied_on", -1)
            .to_list(length=None)
        )
        return LeaveService._enrich_requests(docs)

    @staticmethod
    def create_leave_request(user: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        doc = {
            "employee_id": user["id"],
            "leave_type": data["leave_type"],
            "start_date": data["start_date"],
            "end_date": data["end_date"],
            "reason": data["reason"],
            "status": "pending",
            "approver_id": None,
            "applied_on": now,
            "updated_at": now,
            "rejection_reason": None,
        }
        res = database.get_collection("leave_requests").insert_one(doc)
        doc["_id"] = res.inserted_id
        enriched = LeaveService._enrich_requests([doc])
        return enriched[0]

    @staticmethod
    def get_leave_request_by_id(pk: str) -> dict[str, Any]:
        oid = parse_object_id(pk, "Leave request")
        doc = database.get_collection("leave_requests").find_one({"_id": oid})
        if not doc:
            raise LookupError("Leave request not found")
        enriched = LeaveService._enrich_requests([doc])
        return enriched[0]

    @staticmethod
    def update_leave_request(
        pk: str, user: dict[str, Any], data: dict[str, Any]
    ) -> dict[str, Any]:
        oid = parse_object_id(pk, "Leave request")
        col = database.get_collection("leave_requests")
        instance = col.find_one({"_id": oid})
        if not instance:
            raise LookupError("Leave request not found")

        is_staff = is_admin_role(user)
        new_status = data.get("status")

        if new_status and instance.get("status") != "approved":
            if not is_staff:
                raise PermissionError("Only admins can change leave status.")

            if new_status == "approved":
                start_d = date.fromisoformat(instance["start_date"])
                end_d = date.fromisoformat(instance["end_date"])
                days = (end_d - start_d).days + 1

                balances_col = database.get_collection("leave_balances")
                balance = balances_col.find_one(
                    {
                        "employee_id": instance["employee_id"],
                        "leave_type": instance["leave_type"],
                    }
                )
                if not balance:
                    balance = {
                        "employee_id": instance["employee_id"],
                        "leave_type": instance["leave_type"],
                        "total_days": 0.0,
                        "used_days": 0.0,
                    }
                    b_res = balances_col.insert_one(balance)
                    balance["_id"] = b_res.inserted_id

                remaining = float(balance.get("total_days", 0.0)) - float(
                    balance.get("used_days", 0.0)
                )
                if remaining < days:
                    raise ValueError("Insufficient leave balance")

                balances_col.update_one(
                    {"_id": balance["_id"]},
                    {"$set": {"used_days": float(balance.get("used_days", 0.0)) + days}},
                )

            rejection_reason = data.get("rejection_reason", instance.get("rejection_reason"))
            updates = {
                "status": new_status,
                "approver_id": user["id"],
                "rejection_reason": rejection_reason,
                "updated_at": datetime.now(timezone.utc),
            }
            for field in ("leave_type", "start_date", "end_date", "reason"):
                if field in data and data[field] is not None:
                    updates[field] = data[field]

            col.update_one({"_id": oid}, {"$set": updates})
            updated = col.find_one({"_id": oid})

            if new_status == "approved":
                NotificationService.create_notification(
                    user_id=instance["employee_id"],
                    notification_type="leave_approved",
                    title="Leave Approved",
                    message=(
                        f"Your {instance['leave_type']} leave from "
                        f"{instance['start_date']} to {instance['end_date']} has been approved."
                    ),
                )
            elif new_status == "rejected":
                NotificationService.create_notification(
                    user_id=instance["employee_id"],
                    notification_type="leave_rejected",
                    title="Leave Rejected",
                    message=f"Your {instance['leave_type']} leave has been rejected. Reason: {rejection_reason}",
                )

            enriched = LeaveService._enrich_requests([updated])
            return enriched[0]

        # Normal field updates
        updates = {"updated_at": datetime.now(timezone.utc)}
        for field in ("leave_type", "start_date", "end_date", "reason", "rejection_reason"):
            if field in data and data[field] is not None:
                updates[field] = data[field]

        col.update_one({"_id": oid}, {"$set": updates})
        updated = col.find_one({"_id": oid})
        enriched = LeaveService._enrich_requests([updated])
        return enriched[0]

    @staticmethod
    def ensure_balances_exist(user: dict[str, Any]) -> list[dict[str, Any]]:
        col = database.get_collection("leave_balances")
        emp_id = user["id"]
        for l_type in LEAVE_TYPES:
            existing = col.find_one({"employee_id": emp_id, "leave_type": l_type})
            if not existing:
                col.insert_one(
                    {
                        "employee_id": emp_id,
                        "leave_type": l_type,
                        "total_days": 0.0,
                        "used_days": 0.0,
                    }
                )
        docs = col.find({"employee_id": emp_id}).to_list(length=None)
        return [
            {
                "id": str(d["_id"]),
                "employee": d["employee_id"],
                "leave_type": d["leave_type"],
                "total_days": float(d.get("total_days", 0.0)),
                "used_days": float(d.get("used_days", 0.0)),
                "remaining_days": float(d.get("total_days", 0.0)) - float(d.get("used_days", 0.0)),
            }
            for d in docs
        ]
