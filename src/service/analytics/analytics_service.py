from datetime import date, timedelta
from typing import Any

from src.service.database import DBManager

database = DBManager()


class AnalyticsService:
    @staticmethod
    def get_dashboard_data() -> dict[str, Any]:
        today = date.today()
        first_day_of_month = today.replace(day=1).isoformat()

        attendance_col = database.get_collection("attendance_logs")
        attendance_trend = []
        for i in range(6, -1, -1):
            d = today - timedelta(days=i)
            d_str = d.isoformat()
            count = attendance_col.count_documents({"date": d_str})
            attendance_trend.append({"date": d_str, "present": count})

        leave_pipeline = [
            {"$match": {"start_date": {"$gte": first_day_of_month}, "status": "approved"}},
            {"$group": {"_id": "$leave_type", "count": {"$sum": 1}}},
        ]
        leave_agg = database.get_collection("leave_requests").aggregate(leave_pipeline).to_list(length=None)
        leave_summary = [{"leave_type": item["_id"], "count": item["count"]} for item in leave_agg]

        projects = database.get_collection("projects").find({}).to_list(length=None)
        ups_agg = (
            database.get_collection("user_projects")
            .aggregate([{"$group": {"_id": "$project_id", "member_count": {"$sum": 1}}}])
            .to_list(length=None)
        )
        counts_by_proj = {item["_id"]: item["member_count"] for item in ups_agg}
        project_distribution = [
            {
                "name": proj.get("name", ""),
                "member_count": counts_by_proj.get(str(proj["_id"]), 0),
            }
            for proj in projects
        ]

        active_employees = database.get_collection("users").count_documents({"is_active": True})
        missing_timesheets = 12

        return {
            "attendance_trend": attendance_trend,
            "leave_summary": leave_summary,
            "project_distribution": project_distribution,
            "active_employees": active_employees,
            "missing_timesheets": missing_timesheets,
        }
