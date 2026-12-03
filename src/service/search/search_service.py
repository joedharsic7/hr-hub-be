import re
from typing import Any

from src.service.database import DBManager

database = DBManager()


class SearchService:
    @staticmethod
    def global_search(query: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        if not query:
            return results

        regex = {"$regex": re.escape(query), "$options": "i"}

        employees = (
            database.get_collection("users")
            .find({"$or": [{"name": regex}, {"email": regex}]})
            .limit(5)
            .to_list(length=5)
        )
        for emp in employees:
            results.append(
                {
                    "type": "employee",
                    "id": str(emp["_id"]),
                    "title": emp.get("name", ""),
                    "subtitle": emp.get("designation") or "Employee",
                }
            )

        projects = (
            database.get_collection("projects")
            .find({"name": regex})
            .limit(5)
            .to_list(length=5)
        )
        for proj in projects:
            results.append(
                {
                    "type": "project",
                    "id": str(proj["_id"]),
                    "title": proj.get("name", ""),
                    "subtitle": "Project",
                }
            )

        matching_users = (
            database.get_collection("users")
            .find({"name": regex}, {"name": 1})
            .to_list(length=None)
        )
        matching_user_map = {str(u["_id"]): u.get("name", "") for u in matching_users}
        if matching_user_map:
            leaves = (
                database.get_collection("leave_requests")
                .find({"employee_id": {"$in": list(matching_user_map.keys())}})
                .limit(5)
                .to_list(length=5)
            )
            for leave in leaves:
                emp_name = matching_user_map.get(leave.get("employee_id", ""), "Unknown")
                results.append(
                    {
                        "type": "leave",
                        "id": str(leave["_id"]),
                        "title": f"Leave Request - {emp_name}",
                        "subtitle": f"{leave.get('leave_type', '')} ({leave.get('start_date', '')})",
                    }
                )

        return results
