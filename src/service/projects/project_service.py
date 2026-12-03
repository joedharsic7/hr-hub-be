import re
from typing import Any
from bson import ObjectId

from src.service.database import DBManager
from src.service.helpers import parse_object_id
from src.service.jwt_handler import is_admin_role

database = DBManager()


class ProjectService:
    @staticmethod
    def _get_users_map(user_ids: list[str]) -> dict[str, dict[str, Any]]:
        oids = [ObjectId(uid) for uid in set(user_ids) if ObjectId.is_valid(str(uid))]
        if not oids:
            return {}
        docs = database.get_collection("users").find({"_id": {"$in": oids}}).to_list(length=None)
        return {str(d["_id"]): d for d in docs}

    @staticmethod
    def _get_projects_map(project_ids: list[str]) -> dict[str, dict[str, Any]]:
        oids = [ObjectId(pid) for pid in set(project_ids) if ObjectId.is_valid(str(pid))]
        if not oids:
            return {}
        docs = database.get_collection("projects").find({"_id": {"$in": oids}}).to_list(length=None)
        return {str(d["_id"]): d for d in docs}

    @staticmethod
    def _format_project(project: dict[str, Any], owner_doc: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "id": str(project["_id"]),
            "name": project.get("name", ""),
            "description": project.get("description", ""),
            "owner": project.get("owner_id", ""),
            "owner_name": owner_doc.get("name") if owner_doc else None,
        }

    @staticmethod
    def _format_user_project(
        up: dict[str, Any],
        user_doc: dict[str, Any] | None = None,
        project_doc: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "id": str(up["_id"]),
            "user": up.get("user_id", ""),
            "project": up.get("project_id", ""),
            "user_name": user_doc.get("name") if user_doc else None,
            "project_name": project_doc.get("name") if project_doc else None,
            "role": up.get("role", "collaborator"),
        }

    @staticmethod
    def get_user_projects_list(
        current_user: dict[str, Any], target_user_id: str | None = None
    ) -> list[dict[str, Any]]:
        target_id = current_user["id"]
        if target_user_id:
            target_oid = parse_object_id(target_user_id, "User")
            target_doc = database.get_collection("users").find_one({"_id": target_oid})
            if not target_doc:
                raise ValueError("User not found")
            is_admin = is_admin_role(current_user)
            if not (is_admin or current_user["id"] == str(target_oid)):
                raise PermissionError("You don't have permission to view this user's projects")
            target_id = str(target_oid)

        ups = database.get_collection("user_projects").find({"user_id": target_id}).to_list(length=None)
        if not ups:
            return []

        projects_map = ProjectService._get_projects_map([up["project_id"] for up in ups])
        owner_ids = [p.get("owner_id", "") for p in projects_map.values()]
        users_map = ProjectService._get_users_map(owner_ids)

        results = []
        for up in ups:
            proj = projects_map.get(up["project_id"])
            if not proj:
                continue
            item = ProjectService._format_project(proj, users_map.get(proj.get("owner_id", "")))
            item["user_project_id"] = str(up["_id"])
            item["role"] = up.get("role", "collaborator")
            results.append(item)
        return results

    @staticmethod
    def create_or_update_project(data: dict[str, Any]) -> tuple[dict[str, Any], list[str], bool]:
        owner_id = str(data.get("owner", ""))
        if not ObjectId.is_valid(owner_id):
            raise ValueError("Owner not found")
        owner_doc = database.get_collection("users").find_one({"_id": ObjectId(owner_id)})
        if not owner_doc:
            raise ValueError("Owner not found")

        project_name = data.get("name", "").strip()
        projects_col = database.get_collection("projects")
        ups_col = database.get_collection("user_projects")
        user_projects_data = data.get("user_projects", []) or []

        existing_project = projects_col.find_one({"name": project_name})
        if existing_project:
            project_id = str(existing_project["_id"])
            added_users: list[str] = []
            for entry in user_projects_data:
                uid = str(entry.get("user", ""))
                role = entry.get("role", "collaborator")
                if not ObjectId.is_valid(uid) or role not in ("owner", "collaborator"):
                    continue
                target_user = database.get_collection("users").find_one({"_id": ObjectId(uid)})
                if target_user:
                    exists = ups_col.find_one({"user_id": uid, "project_id": project_id})
                    if not exists:
                        ups_col.insert_one(
                            {"user_id": uid, "project_id": project_id, "role": role}
                        )
                        added_users.append(uid)
            return ProjectService._format_project(existing_project, owner_doc), added_users, True

        new_project = {
            "name": project_name,
            "description": data.get("description", ""),
            "owner_id": owner_id,
        }
        res = projects_col.insert_one(new_project)
        new_project["_id"] = res.inserted_id
        project_id = str(res.inserted_id)

        ups_col.insert_one({"user_id": owner_id, "project_id": project_id, "role": "owner"})
        assigned_user_ids = {owner_id}

        for entry in user_projects_data:
            uid = str(entry.get("user", ""))
            role = entry.get("role", "collaborator")
            if not ObjectId.is_valid(uid) or role not in ("owner", "collaborator"):
                continue
            if uid in assigned_user_ids:
                continue
            target_user = database.get_collection("users").find_one({"_id": ObjectId(uid)})
            if target_user:
                ups_col.insert_one({"user_id": uid, "project_id": project_id, "role": role})
                assigned_user_ids.add(uid)

        return ProjectService._format_project(new_project, owner_doc), list(assigned_user_ids), False

    @staticmethod
    def get_project_for_user(pk: str, user: dict[str, Any]) -> dict[str, Any] | None:
        oid = parse_object_id(pk, "Project")
        project = database.get_collection("projects").find_one({"_id": oid})
        if not project:
            return None

        user_id = user["id"]
        if project.get("owner_id") != user_id:
            assigned = database.get_collection("user_projects").find_one(
                {"user_id": user_id, "project_id": str(oid)}
            )
            if not assigned:
                return None

        owner_doc = None
        if ObjectId.is_valid(str(project.get("owner_id", ""))):
            owner_doc = database.get_collection("users").find_one(
                {"_id": ObjectId(project["owner_id"])}
            )
        return ProjectService._format_project(project, owner_doc)

    @staticmethod
    def update_project(pk: str, user: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
        oid = parse_object_id(pk, "Project")
        projects_col = database.get_collection("projects")
        project = projects_col.find_one({"_id": oid})
        if not project:
            raise ValueError("Project not found or access denied")

        is_assigned = database.get_collection("user_projects").find_one(
            {"user_id": user["id"], "project_id": str(oid)}
        )
        if project.get("owner_id") != user["id"] and not is_assigned:
            raise ValueError("Project not found or access denied")

        if project.get("owner_id") != user["id"]:
            raise PermissionError("Only the project owner can update project details")

        updates: dict[str, Any] = {}
        if data.get("name") is not None:
            updates["name"] = data["name"]
        if data.get("description") is not None:
            updates["description"] = data["description"]
        if data.get("owner") is not None:
            if not ObjectId.is_valid(str(data["owner"])):
                raise ValueError("Owner not found")
            updates["owner_id"] = str(data["owner"])

        if updates:
            projects_col.update_one({"_id": oid}, {"$set": updates})
            project = projects_col.find_one({"_id": oid})

        owner_doc = None
        if ObjectId.is_valid(str(project.get("owner_id", ""))):
            owner_doc = database.get_collection("users").find_one(
                {"_id": ObjectId(project["owner_id"])}
            )
        return ProjectService._format_project(project, owner_doc)

    @staticmethod
    def delete_project(pk: str, user: dict[str, Any]) -> None:
        oid = parse_object_id(pk, "Project")
        projects_col = database.get_collection("projects")
        project = projects_col.find_one({"_id": oid})
        if not project:
            raise ValueError("Project not found or access denied")

        is_assigned = database.get_collection("user_projects").find_one(
            {"user_id": user["id"], "project_id": str(oid)}
        )
        if project.get("owner_id") != user["id"] and not is_assigned:
            raise ValueError("Project not found or access denied")

        if project.get("owner_id") != user["id"]:
            raise PermissionError("Only the project owner can delete the project")

        projects_col.delete_one({"_id": oid})
        database.get_collection("user_projects").delete_many({"project_id": str(oid)})

    @staticmethod
    def get_user_project_assignments(
        user: dict[str, Any], project_id: str | None = None, user_id: str | None = None
    ) -> list[dict[str, Any]]:
        owned_projects = (
            database.get_collection("projects")
            .find({"owner_id": user["id"]}, {"_id": 1})
            .to_list(length=None)
        )
        owned_pids = [str(p["_id"]) for p in owned_projects]

        query: dict[str, Any] = {
            "$or": [
                {"user_id": user["id"]},
                {"project_id": {"$in": owned_pids}},
            ]
        }
        and_filters: list[dict[str, Any]] = [query]
        if project_id:
            and_filters.append({"project_id": project_id})
        if user_id:
            and_filters.append({"user_id": user_id})

        final_query = {"$and": and_filters} if len(and_filters) > 1 else query
        ups = database.get_collection("user_projects").find(final_query).to_list(length=None)

        users_map = ProjectService._get_users_map([up["user_id"] for up in ups])
        projects_map = ProjectService._get_projects_map([up["project_id"] for up in ups])

        return [
            ProjectService._format_user_project(
                up,
                users_map.get(up["user_id"]),
                projects_map.get(up["project_id"]),
            )
            for up in ups
        ]

    @staticmethod
    def assign_user_to_project(
        user: dict[str, Any], project_id: str, target_user_id: str, role: str = "collaborator"
    ) -> dict[str, Any]:
        if not ObjectId.is_valid(str(project_id)):
            raise ValueError("Project not found")
        project = database.get_collection("projects").find_one({"_id": ObjectId(project_id)})
        if not project:
            raise ValueError("Project not found")

        is_admin = is_admin_role(user)
        if not is_admin and project.get("owner_id") != user["id"]:
            raise PermissionError("Only the project owner or an admin can add users to this project")

        ups_col = database.get_collection("user_projects")
        if ups_col.find_one({"user_id": str(target_user_id), "project_id": str(project_id)}):
            raise ValueError("This user is already assigned to this project")

        if not ObjectId.is_valid(str(target_user_id)):
            raise ValueError("Target user not found")
        target_user = database.get_collection("users").find_one({"_id": ObjectId(target_user_id)})
        if not target_user:
            raise ValueError("Target user not found")

        doc = {"user_id": str(target_user_id), "project_id": str(project_id), "role": role}
        res = ups_col.insert_one(doc)
        doc["_id"] = res.inserted_id
        return ProjectService._format_user_project(doc, target_user, project)

    @staticmethod
    def get_assignment_for_user(pk: str, user: dict[str, Any]) -> dict[str, Any] | None:
        oid = parse_object_id(pk, "User-Project assignment")
        up = database.get_collection("user_projects").find_one({"_id": oid})
        if not up:
            return None

        project = database.get_collection("projects").find_one({"_id": ObjectId(up["project_id"])})
        if not project:
            return None

        if up["user_id"] != user["id"] and project.get("owner_id") != user["id"]:
            return None

        target_user = database.get_collection("users").find_one({"_id": ObjectId(up["user_id"])})
        return ProjectService._format_user_project(up, target_user, project)

    @staticmethod
    def update_assignment(
        pk: str, user: dict[str, Any], data: dict[str, Any]
    ) -> dict[str, Any]:
        oid = parse_object_id(pk, "User-Project assignment")
        ups_col = database.get_collection("user_projects")
        up = ups_col.find_one({"_id": oid})
        if not up:
            raise ValueError("User-Project assignment not found or access denied")

        project = database.get_collection("projects").find_one({"_id": ObjectId(up["project_id"])})
        if not project or (up["user_id"] != user["id"] and project.get("owner_id") != user["id"]):
            raise ValueError("User-Project assignment not found or access denied")

        if project.get("owner_id") != user["id"]:
            raise PermissionError("Only the project owner can modify project assignments")

        if data.get("project") is not None and str(data["project"]) != up["project_id"]:
            raise ValueError("Cannot change project association for an existing assignment")

        updates: dict[str, Any] = {}
        if data.get("role") is not None:
            updates["role"] = data["role"]
        if data.get("user") is not None:
            if not ObjectId.is_valid(str(data["user"])):
                raise ValueError("Target user not found")
            updates["user_id"] = str(data["user"])

        if updates:
            ups_col.update_one({"_id": oid}, {"$set": updates})
            up = ups_col.find_one({"_id": oid})

        target_user = database.get_collection("users").find_one({"_id": ObjectId(up["user_id"])})
        return ProjectService._format_user_project(up, target_user, project)

    @staticmethod
    def remove_assignment(pk: str, user: dict[str, Any]) -> None:
        oid = parse_object_id(pk, "User-Project assignment")
        ups_col = database.get_collection("user_projects")
        up = ups_col.find_one({"_id": oid})
        if not up:
            raise ValueError("User-Project assignment not found or access denied")

        project = database.get_collection("projects").find_one({"_id": ObjectId(up["project_id"])})
        if not project or (up["user_id"] != user["id"] and project.get("owner_id") != user["id"]):
            raise ValueError("User-Project assignment not found or access denied")

        if project.get("owner_id") != user["id"]:
            raise PermissionError("Only the project owner can remove users from the project")

        ups_col.delete_one({"_id": oid})

    @staticmethod
    def get_project_user_roles(
        project_search: str, user_search: str, page: int, page_size: int
    ) -> dict[str, Any]:
        projects_col = database.get_collection("projects")
        query: dict[str, Any] = {}
        if project_search:
            query["name"] = {"$regex": re.escape(project_search), "$options": "i"}

        total_count = projects_col.count_documents(query)
        total_pages = max(1, (total_count + page_size - 1) // page_size)
        page = min(page, total_pages)
        offset = (page - 1) * page_size

        projects_page = (
            projects_col.find(query)
            .sort("name", 1)
            .skip(offset)
            .limit(page_size)
            .to_list(length=page_size)
        )

        project_ids = [str(p["_id"]) for p in projects_page]
        all_ups = (
            database.get_collection("user_projects")
            .find({"project_id": {"$in": project_ids}})
            .to_list(length=None)
        )
        users_map = ProjectService._get_users_map([up["user_id"] for up in all_ups])

        ups_by_project: dict[str, list[dict[str, Any]]] = {}
        for up in all_ups:
            ups_by_project.setdefault(up["project_id"], []).append(up)

        search_lower = user_search.lower()
        results = []
        for project in projects_page:
            pid = str(project["_id"])
            project_ups = ups_by_project.get(pid, [])
            total_project_users = len(project_ups)

            filtered_users = []
            for up in project_ups:
                u = users_map.get(up["user_id"])
                if not u:
                    continue
                if search_lower:
                    if not (
                        search_lower in u.get("name", "").lower()
                        or search_lower in u.get("email", "").lower()
                        or search_lower in up.get("role", "").lower()
                    ):
                        continue
                filtered_users.append(
                    {
                        "user_id": up["user_id"],
                        "user_name": u.get("name", ""),
                        "email": u.get("email", ""),
                        "role": up.get("role", "collaborator"),
                    }
                )
            filtered_users.sort(key=lambda x: (x["role"], x["user_name"]))
            results.append(
                {
                    "project_id": pid,
                    "project_name": project.get("name", ""),
                    "user_count": total_project_users,
                    "users": filtered_users,
                }
            )

        return {
            "count": total_count,
            "total_pages": total_pages,
            "current_page": page,
            "page_size": page_size,
            "results": results,
        }

    @staticmethod
    def get_project_users_detail(
        project_id: str, user_search: str, page: int, page_size: int
    ) -> dict[str, Any]:
        oid = parse_object_id(project_id, "Project")
        project = database.get_collection("projects").find_one({"_id": oid})
        if not project:
            raise ValueError("Project not found")

        pid = str(oid)
        ups = database.get_collection("user_projects").find({"project_id": pid}).to_list(length=None)
        users_map = ProjectService._get_users_map([up["user_id"] for up in ups])

        search_lower = user_search.lower()
        matched_users = []
        for up in ups:
            u = users_map.get(up["user_id"])
            if not u:
                continue
            if search_lower:
                if not (
                    search_lower in u.get("name", "").lower()
                    or search_lower in u.get("email", "").lower()
                    or search_lower in up.get("role", "").lower()
                ):
                    continue
            matched_users.append(
                {
                    "user_project_id": str(up["_id"]),
                    "user_id": up["user_id"],
                    "user_name": u.get("name", ""),
                    "email": u.get("email", ""),
                    "designation": u.get("designation", ""),
                    "role": up.get("role", "collaborator"),
                }
            )

        matched_users.sort(key=lambda x: (x["role"], x["user_name"]))
        total_count = len(matched_users)
        total_pages = max(1, (total_count + page_size - 1) // page_size)
        page = min(page, total_pages)
        offset = (page - 1) * page_size
        users_page = matched_users[offset : offset + page_size]

        # Aggregate total duration from timesheets linked to this project's user_projects
        up_ids = [str(up["_id"]) for up in ups]
        total_duration = 0.0
        if up_ids:
            pipeline = [
                {"$match": {"user_project_id": {"$in": up_ids}, "duration": {"$ne": None}}},
                {"$group": {"_id": None, "total": {"$sum": "$duration"}}},
            ]
            agg = database.get_collection("timesheets").aggregate(pipeline).to_list(length=1)
            if agg:
                total_duration = float(agg[0].get("total") or 0.0)

        return {
            "project_id": pid,
            "project_name": project.get("name", ""),
            "project_description": project.get("description", ""),
            "total_duration": total_duration,
            "count": total_count,
            "total_pages": total_pages,
            "current_page": page,
            "page_size": page_size,
            "users": users_page,
        }
