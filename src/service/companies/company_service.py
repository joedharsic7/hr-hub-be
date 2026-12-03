from datetime import datetime, timedelta, timezone
import re
import secrets
from typing import Any
from uuid import uuid4

from bson import ObjectId
from pymongo import ReturnDocument

from src.service.auth.token_store import DEFAULT_ROLE_PERMISSIONS
from src.service.database import DBManager, UserDBManager, derive_user_db_name
from src.service.helpers import ensure_aware_utc, parse_object_id
from src.service.jwt_handler import hash_password, resolve_user_role

database = DBManager()


def derive_company_prefix(company_name: str) -> str:
    """Derive uppercase prefix from company name (e.g. 'Zoho Technologies' -> 'ZT')."""
    words = re.findall(r"[A-Za-z0-9]+", company_name or "")
    if len(words) >= 2:
        return "".join(w[0].upper() for w in words[:2])
    if len(words) == 1:
        word = words[0].upper()
        return word[:2] if len(word) >= 2 else word
    return "CO"


def generate_url_identifier(company_name: str) -> str:
    """Generate a unique random URL-safe identifier for a company."""
    slug_parts = re.findall(r"[a-z0-9]+", (company_name or "").lower())
    slug = "-".join(slug_parts)[:24].strip("-") or "org"
    companies_col = database.get_master_collection(database.companies_collection)
    for _ in range(10):
        candidate = f"{slug}-{secrets.token_hex(3)}"
        if not companies_col.find_one({"url_identifier": candidate}):
            return candidate
    return f"{slug}-{secrets.token_hex(5)}"


def derive_db_name(url_identifier: str) -> str:
    """Create a valid MongoDB database name derived from url_identifier."""
    return derive_user_db_name(url_identifier)


def generate_next_employee_id(target_db: Any, prefix: str) -> str:
    """Atomically increment employee counter in target_db and return e.g. 'ZT0001'."""
    counters_col = target_db[database.counters_collection]
    doc = counters_col.find_one_and_update(
        {"_id": "employee_seq"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    seq = int(doc["seq"])
    return f"{prefix}{seq:04d}"


def resolve_company_by_identifier(url_identifier: str) -> dict[str, Any] | None:
    """Look up a company record in Master DB by ObjectId, url_identifier, or urlidentifier."""
    return database.get_organization_by_identifier(url_identifier)


def allocate_employee_id_for_active_db(org_id: str) -> str:
    """Generate the next employee ID for the currently active DB (company or default)."""
    company = resolve_company_by_identifier(org_id)
    prefix = (company.get("prefix") if company else None) or "EMP"
    return generate_next_employee_id(database.get_database(), prefix)


class CompanyService:
    @staticmethod
    def _serialize_company(
        doc: dict[str, Any],
        users_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        created_at = ensure_aware_utc(doc.get("created_at"))
        updated_at = ensure_aware_utc(doc.get("updated_at"))
        url_val = doc.get("url_identifier") or doc.get("urlidentifier") or ""
        out: dict[str, Any] = {
            "id": str(doc["_id"]),
            "name": doc.get("name") or doc.get("org_name") or "",
            "org_name": doc.get("org_name") or doc.get("name") or "",
            "prefix": doc.get("prefix", ""),
            "url_identifier": url_val,
            "urlidentifier": url_val,
            "db_name": doc.get("db_name", ""),
            "email": doc.get("email") or "",
            "phone": doc.get("phone") or "",
            "address": doc.get("address") or "",
            "industry": doc.get("industry") or "",
            "company_size": doc.get("company_size") or "",
            "country": doc.get("country") or "",
            "state": doc.get("state") or "",
            "account_type": doc.get("account_type") or "",
            "status": doc.get("status", "active"),
            "created_at": created_at.isoformat() if created_at else None,
            "updated_at": updated_at.isoformat() if updated_at else None,
        }
        if users_summary is not None:
            out.update(users_summary)
        return out

    @staticmethod
    def _summarize_company_users(company_doc: dict[str, Any], include_users: bool = True) -> dict[str, Any]:
        company_db = UserDBManager(
            urlidentifier=company_doc.get("urlidentifier") or company_doc.get("url_identifier"),
            org_id=str(company_doc["_id"]),
            db_name=company_doc["db_name"],
            master_db=database,
        )
        docs = company_db.get_collection(company_db.users_collection).find({}).to_list(length=None)
        role_counts: dict[str, int] = {}
        active_users = 0
        users_list: list[dict[str, Any]] = []

        for u in docs:
            role = resolve_user_role(u)
            role_counts[role] = role_counts.get(role, 0) + 1
            if u.get("is_active", True) and str(u.get("status", "active")).lower() == "active":
                active_users += 1
            if include_users:
                users_list.append(
                    {
                        "id": str(u["_id"]),
                        "employee_id": u.get("employee_id", ""),
                        "name": u.get("name", ""),
                        "email": u.get("email", ""),
                        "role": role,
                        "designation": u.get("designation", ""),
                        "is_active": bool(u.get("is_active", True)),
                        "status": u.get("status", "active"),
                    }
                )

        summary: dict[str, Any] = {
            "total_users": len(docs),
            "active_users": active_users,
            "role_counts": role_counts,
        }
        if include_users:
            summary["users"] = users_list
        return summary

    @staticmethod
    def create_company(owner_user_id: str, data: dict[str, Any]) -> dict[str, Any]:
        name = data["name"].strip()
        raw_prefix = (data.get("prefix") or "").strip().upper()
        prefix = re.sub(r"[^A-Z0-9]", "", raw_prefix) or derive_company_prefix(name)

        url_identifier = generate_url_identifier(name)
        db_name = derive_db_name(url_identifier)
        now = datetime.now(timezone.utc)

        company_doc = {
            "name": name,
            "org_name": name,
            "prefix": prefix,
            "url_identifier": url_identifier,
            "urlidentifier": url_identifier,
            "db_name": db_name,
            "email": (data.get("email") or "").strip().lower() if data.get("email") else "",
            "phone": (data.get("phone") or "").strip(),
            "address": (data.get("address") or "").strip(),
            "industry": (data.get("industry") or "").strip(),
            "status": "active",
            "created_by": owner_user_id,
            "created_at": now,
            "updated_at": now,
        }
        companies_col = database.get_master_collection(database.companies_collection)
        res = companies_col.insert_one(company_doc)
        company_doc["_id"] = res.inserted_id

        # Initialize isolated tenant DB via UserDBManager
        company_db = UserDBManager(
            urlidentifier=url_identifier,
            org_id=str(company_doc["_id"]),
            db_name=db_name,
            master_db=database,
        )
        company_db.create_indexes()
        company_db.ensure_role_permissions(url_identifier, dict(DEFAULT_ROLE_PERMISSIONS))

        first_name = (data.get("super_admin_first_name") or "").strip()
        last_name = (data.get("super_admin_last_name") or "").strip()
        admin_email = (data.get("super_admin_email") or "").strip().lower()
        admin_password = data.get("super_admin_password")

        created_super_admin = None
        if admin_email and first_name and admin_password:
            emp_id = company_db.allocate_employee_id(prefix)
            super_admin_doc = {
                "user_id": str(uuid4()),
                "employee_id": emp_id,
                "org_id": url_identifier,
                "company_name": name,
                "name": f"{first_name} {last_name}".strip(),
                "first_name": first_name,
                "last_name": last_name,
                "designation": (data.get("super_admin_designation") or "Company Super Admin").strip(),
                "email": admin_email,
                "password": hash_password(admin_password),
                "role": "super_admin",
                "is_active": True,
                "status": "active",
                "password_expires_at": None,
                "password_changed_at": None,
                "date_of_joining": now.date().isoformat(),
                "created_at": now,
            }
            admin_res = company_db.create_user(super_admin_doc)
            created_super_admin = {
                "id": str(admin_res["_id"]),
                "employee_id": emp_id,
                "email": admin_email,
                "name": super_admin_doc["name"],
                "role": "super_admin",
            }

        summary = CompanyService._summarize_company_users(company_doc, include_users=True)
        out = CompanyService._serialize_company(company_doc, summary)
        if created_super_admin:
            out["super_admin"] = created_super_admin
        return out

    @staticmethod
    def add_company_member(company_id: str, data: dict[str, Any]) -> dict[str, Any]:
        oid = parse_object_id(company_id, "Company")
        company_doc = database.get_master_collection(database.companies_collection).find_one({"_id": oid})
        if not company_doc:
            raise ValueError("Company not found")

        company_db = UserDBManager(
            urlidentifier=company_doc.get("urlidentifier") or company_doc.get("url_identifier"),
            org_id=str(company_doc["_id"]),
            db_name=company_doc["db_name"],
            master_db=database,
        )
        users_col = company_db.get_collection(company_db.users_collection)
        normalized_email = data["email"].strip().lower()
        if users_col.find_one({"email": normalized_email}):
            raise ValueError("A user with this email already exists in this company")

        now = datetime.now(timezone.utc)
        prefix = company_doc.get("prefix") or derive_company_prefix(company_doc.get("name", ""))
        emp_id = company_db.allocate_employee_id(prefix)

        first_name = data["first_name"].strip()
        last_name = (data.get("last_name") or "").strip()
        full_name = f"{first_name} {last_name}".strip()
        raw_password = data.get("password") or secrets.token_urlsafe(10)
        expires_at = None if data.get("password") else (now + timedelta(hours=24))
        doj = (data.get("date_of_joining") or "").strip() or now.date().isoformat()
        role = data.get("role") or "user"

        new_user = {
            "user_id": str(uuid4()),
            "employee_id": emp_id,
            "org_id": company_doc["url_identifier"],
            "company_name": company_doc.get("name", ""),
            "name": full_name,
            "first_name": first_name,
            "last_name": last_name,
            "designation": (data.get("designation") or "").strip(),
            "email": normalized_email,
            "password": hash_password(raw_password),
            "role": role,
            "is_active": True,
            "status": "active",
            "password_expires_at": expires_at,
            "password_changed_at": None,
            "date_of_joining": doj,
            "created_at": now,
        }
        res = users_col.insert_one(new_user)
        return {
            "id": str(res.inserted_id),
            "user_id": new_user["user_id"],
            "employee_id": emp_id,
            "org_id": new_user["org_id"],
            "company_name": new_user["company_name"],
            "name": full_name,
            "first_name": first_name,
            "last_name": last_name,
            "email": normalized_email,
            "designation": new_user["designation"],
            "role": role,
            "is_active": True,
            "status": "active",
        }

    @staticmethod
    def list_companies(include_users: bool = True) -> list[dict[str, Any]]:
        docs = (
            database.get_master_collection(database.companies_collection)
            .find({})
            .sort("created_at", -1)
            .to_list(length=None)
        )
        results = []
        for doc in docs:
            summary = CompanyService._summarize_company_users(doc, include_users=include_users)
            results.append(CompanyService._serialize_company(doc, summary))
        return results

    @staticmethod
    def get_owner_dashboard() -> dict[str, Any]:
        companies = CompanyService.list_companies(include_users=True)
        total_companies = len(companies)
        active_companies = sum(1 for c in companies if c.get("status") == "active")
        total_users = sum(int(c.get("total_users", 0)) for c in companies)
        return {
            "summary": {
                "total_companies": total_companies,
                "active_companies": active_companies,
                "total_users": total_users,
            },
            "companies": companies,
        }

    @staticmethod
    def get_company(company_id: str) -> dict[str, Any]:
        oid = parse_object_id(company_id, "Company")
        doc = database.get_master_collection(database.companies_collection).find_one({"_id": oid})
        if not doc:
            raise ValueError("Company not found")
        summary = CompanyService._summarize_company_users(doc, include_users=True)
        return CompanyService._serialize_company(doc, summary)

    @staticmethod
    def update_company(company_id: str, data: dict[str, Any]) -> dict[str, Any]:
        oid = parse_object_id(company_id, "Company")
        col = database.get_master_collection(database.companies_collection)
        doc = col.find_one({"_id": oid})
        if not doc:
            raise ValueError("Company not found")

        updates: dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
        for field in ("name", "phone", "address", "industry", "status"):
            if field in data and data[field] is not None:
                updates[field] = str(data[field]).strip()
        if "email" in data and data["email"] is not None:
            updates["email"] = str(data["email"]).strip().lower()

        col.update_one({"_id": oid}, {"$set": updates})
        updated = col.find_one({"_id": oid})

        if updates.get("status") in ("inactive", "suspended"):
            company_db = UserDBManager(db_name=doc["db_name"], master_db=database)
            company_db.get_collection(company_db.user_tokens_collection).delete_many({})

        summary = CompanyService._summarize_company_users(updated, include_users=True)
        return CompanyService._serialize_company(updated, summary)

    @staticmethod
    def delete_company(company_id: str) -> None:
        oid = parse_object_id(company_id, "Company")
        col = database.get_master_collection(database.companies_collection)
        doc = col.find_one({"_id": oid})
        if not doc:
            raise ValueError("Company not found")

        database.drop_database_by_name(doc["db_name"])
        database.delete_master_org_users_for_org(str(oid))
        if doc.get("url_identifier"):
            database.delete_master_org_users_for_org(str(doc["url_identifier"]))
        col.delete_one({"_id": oid})
