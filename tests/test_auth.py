import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
import os
import re
from typing import Any
import unittest
from unittest.mock import patch

from bson import ObjectId
from fastapi import Depends
import jwt
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

os.environ.setdefault("SECRET_KEY", "test-secret-key-for-unit-tests-only-32bytes")

from src import settings  # noqa: E402
from src.main import app  # noqa: E402
from src.service.database import DBManager  # noqa: E402
from src.service.jwt_dependency import CurrentUser, auth_user, get_auth_dependency  # noqa: E402
from src.service.jwt_handler import generate_password_reset_token, hash_password, hash_token  # noqa: E402

TEST_PASSWORD = "Password123!"
TEST_PASSWORD_HASH = hash_password(TEST_PASSWORD)


class _InsertResult:
    def __init__(self, inserted_id: ObjectId) -> None:
        self.inserted_id = inserted_id


class _UpdateResult:
    def __init__(self, matched_count: int, modified_count: int) -> None:
        self.matched_count = matched_count
        self.modified_count = modified_count


class _DeleteResult:
    def __init__(self, deleted_count: int) -> None:
        self.deleted_count = deleted_count


def _matches_query(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for key, expected in query.items():
        if key == "$or":
            if not any(_matches_query(doc, branch) for branch in expected):
                return False
            continue
        actual = doc.get(key)
        if isinstance(expected, dict):
            for op, val in expected.items():
                if op == "$ne" and actual == val:
                    return False
                if op == "$gt" and (actual is None or not (actual > val)):
                    return False
                if op == "$gte" and (actual is None or not (actual >= val)):
                    return False
                if op == "$lte" and (actual is None or not (actual <= val)):
                    return False
                if op == "$in" and actual not in val:
                    return False
                if op == "$regex":
                    flags = re.IGNORECASE if expected.get("$options") == "i" else 0
                    if not re.search(val, str(actual or ""), flags):
                        return False
        else:
            if actual != expected:
                return False
    return True


def _apply_update(doc: dict[str, Any], update: dict[str, Any], is_insert: bool = False) -> None:
    if "$set" in update:
        for k, v in update["$set"].items():
            doc[k] = copy.deepcopy(v)
    if is_insert and "$setOnInsert" in update:
        for k, v in update["$setOnInsert"].items():
            doc[k] = copy.deepcopy(v)
    if not is_insert and "$inc" in update:
        for k, v in update["$inc"].items():
            doc[k] = (doc.get(k) or 0) + v
    if "$push" in update:
        for k, v in update["$push"].items():
            doc.setdefault(k, []).append(copy.deepcopy(v))


class FakeCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, field: str, direction: int = 1) -> "FakeCursor":
        self._docs.sort(
            key=lambda d: (d.get(field) is None, d.get(field) if d.get(field) is not None else 0),
            reverse=(direction < 0),
        )
        return self

    def skip(self, count: int) -> "FakeCursor":
        self._docs = self._docs[count:]
        return self

    def limit(self, count: int) -> "FakeCursor":
        self._docs = self._docs[:count]
        return self

    def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        docs = self._docs if length is None else self._docs[:length]
        return [copy.deepcopy(d) for d in docs]


class FakeCollection:
    def __init__(self, name: str) -> None:
        self.name = name
        self.docs: list[dict[str, Any]] = []
        self.indexes: list[dict[str, Any]] = []

    def create_index(self, keys: list[tuple[str, int]], **kwargs: Any) -> str:
        self.indexes.append({"keys": list(keys), **kwargs})
        return "_".join(f"{k}_{d}" for k, d in keys)

    def _check_unique(self, candidate: dict[str, Any], skip_id: ObjectId | None = None) -> None:
        for idx in self.indexes:
            if not idx.get("unique"):
                continue
            fields = [k for k, _ in idx["keys"]]
            for existing in self.docs:
                if skip_id is not None and existing["_id"] == skip_id:
                    continue
                if all(existing.get(f) == candidate.get(f) for f in fields):
                    raise DuplicateKeyError(f"Duplicate key on {self.name}: {fields}")

    def find_one(self, query: dict[str, Any] | None = None) -> dict[str, Any] | None:
        query = query or {}
        for doc in self.docs:
            if _matches_query(doc, query):
                return copy.deepcopy(doc)
        return None

    def find(self, query: dict[str, Any] | None = None, _projection: dict[str, int] | None = None) -> FakeCursor:
        query = query or {}
        matched = [copy.deepcopy(d) for d in self.docs if _matches_query(d, query)]
        return FakeCursor(matched)

    def count_documents(self, query: dict[str, Any] | None = None) -> int:
        query = query or {}
        return sum(1 for d in self.docs if _matches_query(d, query))

    def insert_one(self, doc: dict[str, Any]) -> _InsertResult:
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", ObjectId())
        self._check_unique(stored)
        self.docs.append(stored)
        return _InsertResult(stored["_id"])

    def update_one(self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False) -> _UpdateResult:
        for idx, doc in enumerate(self.docs):
            if _matches_query(doc, query):
                updated = copy.deepcopy(doc)
                _apply_update(updated, update, is_insert=False)
                self._check_unique(updated, skip_id=doc["_id"])
                self.docs[idx] = updated
                return _UpdateResult(1, 1)
        if upsert:
            new_doc: dict[str, Any] = {"_id": ObjectId()}
            for k, v in query.items():
                if not k.startswith("$") and not isinstance(v, dict):
                    new_doc[k] = copy.deepcopy(v)
            _apply_update(new_doc, update, is_insert=True)
            self._check_unique(new_doc)
            self.docs.append(new_doc)
            return _UpdateResult(0, 1)
        return _UpdateResult(0, 0)

    def find_one_and_update(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
        return_document: ReturnDocument = ReturnDocument.BEFORE,
    ) -> dict[str, Any] | None:
        for idx, doc in enumerate(self.docs):
            if _matches_query(doc, query):
                before = copy.deepcopy(doc)
                after = copy.deepcopy(doc)
                _apply_update(after, update, is_insert=False)
                self._check_unique(after, skip_id=doc["_id"])
                self.docs[idx] = after
                return after if return_document == ReturnDocument.AFTER else before
        if upsert:
            new_doc: dict[str, Any] = {"_id": ObjectId()}
            for k, v in query.items():
                if not k.startswith("$") and not isinstance(v, dict):
                    new_doc[k] = copy.deepcopy(v)
            if "$inc" in update:
                for k, v in update["$inc"].items():
                    new_doc[k] = v
            _apply_update(new_doc, update, is_insert=True)
            self._check_unique(new_doc)
            self.docs.append(new_doc)
            return copy.deepcopy(new_doc) if return_document == ReturnDocument.AFTER else None
        return None

    def delete_one(self, query: dict[str, Any]) -> _DeleteResult:
        for idx, doc in enumerate(self.docs):
            if _matches_query(doc, query):
                del self.docs[idx]
                return _DeleteResult(1)
        return _DeleteResult(0)

    def delete_many(self, query: dict[str, Any]) -> _DeleteResult:
        before = len(self.docs)
        self.docs = [d for d in self.docs if not _matches_query(d, query)]
        return _DeleteResult(before - len(self.docs))


class FakeDatabase:
    def __init__(self) -> None:
        self._collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        if name not in self._collections:
            self._collections[name] = FakeCollection(name)
        return self._collections[name]


class ASGIResponse:
    def __init__(self, status_code: int, headers: dict[str, str], body: bytes) -> None:
        self.status_code = status_code
        self.headers = headers
        self.body = body

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


async def asgi_request(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    query_string: str = "",
) -> ASGIResponse:
    body_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
    raw_headers: list[tuple[bytes, bytes]] = []
    if json_body is not None:
        raw_headers.append((b"content-type", b"application/json"))
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": query_string.encode("latin-1"),
        "headers": raw_headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }

    sent_body = False
    status_code = 500
    resp_headers: dict[str, str] = {}
    chunks: list[bytes] = []

    async def receive() -> dict[str, Any]:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code, resp_headers
        if message["type"] == "http.response.start":
            status_code = message["status"]
            resp_headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in message.get("headers", [])
            }
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return ASGIResponse(status_code=status_code, headers=resp_headers, body=b"".join(chunks))


# Test routes for verifying POST .../list READ semantics and multi-resource get_auth_dependency
@app.post("/api/v1/_test/projects/list")
def _test_post_list(current_user: CurrentUser = Depends(get_auth_dependency("projects"))):
    return {"ok": True, "user_id": current_user.user_id}


@app.get("/api/v1/_test/multi-resource")
def _test_multi_resource(
    current_user: CurrentUser = Depends(get_auth_dependency(["reports", "projects"])),
):
    return {"ok": True, "role": current_user.role}


@app.get("/api/v1/_test/auth-user-only")
def _test_auth_user_only(current_user: CurrentUser = Depends(auth_user)):
    return {
        "user_id": current_user.user_id,
        "org_id": current_user.org_id,
        "role": current_user.role,
    }


class StatefulJWTAuthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.db_manager = DBManager()
        self.orig_db = self.db_manager.db
        self.orig_custom_dbs = self.db_manager._custom_dbs
        self.orig_custom_factory = self.db_manager._custom_db_factory
        self.fake_db = FakeDatabase()
        self.tenant_dbs: dict[str, FakeDatabase] = {}

        def _tenant_factory(name: str) -> FakeDatabase:
            if name not in self.tenant_dbs:
                self.tenant_dbs[name] = FakeDatabase()
            return self.tenant_dbs[name]

        self.db_manager.configure_custom_dbs(self.fake_db, factory=_tenant_factory)
        self.db_manager.create_indexes()

        # Register fixture orgs for single-DB auth tests (unique db_names)
        self.fake_db["organization"].insert_one(
            {
                "name": "Fixture org-1",
                "prefix": "FX",
                "url_identifier": "org-1",
                "db_name": self.db_manager.db_name,
                "status": "active",
            }
        )
        self.tenant_dbs["hr_hub_org_rbac"] = self.fake_db
        self.fake_db["organization"].insert_one(
            {
                "name": "Fixture org-rbac",
                "prefix": "RB",
                "url_identifier": "org-rbac",
                "db_name": "hr_hub_org_rbac",
                "status": "active",
            }
        )

        self.orig_secret = settings.SECRET_KEY
        settings.SECRET_KEY = "test-secret-key-for-unit-tests-only-32bytes"
        self.orig_cors_check = settings.ENABLE_CORS_CHECK
        settings.ENABLE_CORS_CHECK = False
        self.orig_allowed = settings.ALLOWED_DOMAINS
        settings.ALLOWED_DOMAINS = "localhost,127.0.0.1"

        self.email_patcher = patch("src.service.auth.auth_service.EmailService")
        self.user_email_patcher = patch("src.service.users.user_service.EmailService")
        self.email_patcher.start()
        self.user_email_patcher.start()

        self.user_id = self._insert_user(
            email="alice@example.com",
            password="Password123!",
            name="Alice Dev",
            role="user",
            org_id="org-1",
        )
        self.other_user_id = self._insert_user(
            email="bob@example.com",
            password="Password123!",
            name="Bob Dev",
            role="user",
            org_id="org-1",
        )
        self.admin_id = self._insert_user(
            email="admin@example.com",
            password="Password123!",
            name="Admin User",
            role="super_admin",
            org_id="org-1",
        )

        self.owner_id = self._insert_user(
            email="owner@platform.com",
            password="Password123!",
            name="Platform Owner",
            role="owner",
            org_id="platform",
        )

    def tearDown(self) -> None:
        self.email_patcher.stop()
        self.user_email_patcher.stop()
        settings.SECRET_KEY = self.orig_secret
        settings.ENABLE_CORS_CHECK = self.orig_cors_check
        settings.ALLOWED_DOMAINS = self.orig_allowed
        self.db_manager.db = self.orig_db
        self.db_manager._custom_dbs = self.orig_custom_dbs
        self.db_manager._custom_db_factory = self.orig_custom_factory

    def _insert_user(
        self,
        email: str,
        password: str,
        name: str,
        role: str = "user",
        org_id: str = "default",
        is_active: bool = True,
        status_val: str = "active",
    ) -> str:
        pw_hash = TEST_PASSWORD_HASH if password == TEST_PASSWORD else hash_password(password)
        res = self.fake_db["users"].insert_one(
            {
                "user_id": f"uuid-{email}",
                "org_id": org_id,
                "name": name,
                "first_name": name.split()[0],
                "last_name": name.split()[-1],
                "email": email,
                "password": pw_hash,
                "role": role,
                "is_active": is_active,
                "status": status_val,
                "created": datetime.now(timezone.utc),
            }
        )
        return str(res.inserted_id)

    async def _login(
        self,
        email: str = "alice@example.com",
        password: str = "Password123!",
        url_identifier: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"email": email, "password": password}
        if url_identifier:
            body["url_identifier"] = url_identifier
        resp = await asgi_request(
            "POST",
            "/api/v1/login/",
            json_body=body,
        )
        self.assertEqual(resp.status_code, 200, resp.body.decode("utf-8"))
        return resp.json()

    async def test_login_returns_token_that_works_and_db_stores_only_hashes(self) -> None:
        login_data = await self._login()
        access_token = login_data["access_token"]
        refresh_token = login_data["refresh_token"]
        self.assertIsInstance(login_data["expires_in"], int)

        # DB stores only SHA-256 hashes, never raw JWTs
        token_rows = self.fake_db["user_tokens"].find().to_list()
        self.assertEqual(len(token_rows), 1)
        row = token_rows[0]
        self.assertEqual(row["access_token_hash"], hash_token(access_token))
        self.assertEqual(row["refresh_token_hash"], hash_token(refresh_token))
        self.assertNotIn(access_token, json.dumps(row, default=str))
        self.assertNotIn(refresh_token, json.dumps(row, default=str))

        # Audit log created with action "login" and timelog list
        audit_doc = self.fake_db["audit_logs"].find_one({"token_row_id": str(row["_id"])})
        self.assertIsNotNone(audit_doc)
        self.assertEqual(audit_doc["action"], "login")
        self.assertEqual(audit_doc["user_id"], self.user_id)
        self.assertEqual(audit_doc["org_id"], "org-1")
        self.assertEqual(len(audit_doc["timelog"]), 1)

        # Protected route works with access token and returns typed current-user fields
        me_resp = await asgi_request(
            "GET",
            "/api/v1/_test/auth-user-only",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        self.assertEqual(me_resp.status_code, 200)
        self.assertEqual(
            me_resp.json(),
            {"user_id": self.user_id, "org_id": "org-1", "role": "user"},
        )

    async def test_tampered_unsigned_and_wrong_secret_tokens_rejected(self) -> None:
        login_data = await self._login()
        access_token = login_data["access_token"]

        # Tampered token
        parts = access_token.split(".")
        tampered = f"{parts[0]}.{parts[1]}.tampered_sig"
        resp_tampered = await asgi_request(
            "GET", "/api/v1/me/", headers={"Authorization": f"Bearer {tampered}"}
        )
        self.assertEqual(resp_tampered.status_code, 401)

        # Unsigned token (alg=none)
        unsigned = jwt.encode(
            {
                "sub": self.user_id,
                "user_id": self.user_id,
                "org_id": "org-1",
                "role": "user",
                "token_type": "access_token",
                "iat": datetime.now(timezone.utc),
                "exp": datetime.now(timezone.utc) + timedelta(days=1),
            },
            key="",
            algorithm="none",
        )
        resp_unsigned = await asgi_request(
            "GET", "/api/v1/me/", headers={"Authorization": f"Bearer {unsigned}"}
        )
        self.assertEqual(resp_unsigned.status_code, 401)

        # Wrong secret
        wrong_secret = jwt.encode(
            {
                "sub": self.user_id,
                "user_id": self.user_id,
                "org_id": "org-1",
                "role": "user",
                "token_type": "access_token",
                "iat": datetime.now(timezone.utc),
                "exp": datetime.now(timezone.utc) + timedelta(days=1),
            },
            key="wrong-secret-key-minimum-32-bytes-long",
            algorithm="HS256",
        )
        resp_wrong = await asgi_request(
            "GET", "/api/v1/me/", headers={"Authorization": f"Bearer {wrong_secret}"}
        )
        self.assertEqual(resp_wrong.status_code, 401)

    async def test_expired_token_is_rejected(self) -> None:
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        expired_jwt = jwt.encode(
            {
                "sub": self.user_id,
                "user_id": self.user_id,
                "org_id": "org-1",
                "role": "user",
                "token_type": "access_token",
                "iat": past - timedelta(hours=1),
                "exp": past,
            },
            settings.SECRET_KEY,
            algorithm="HS256",
        )
        self.fake_db["user_tokens"].insert_one(
            {
                "user_id": self.user_id,
                "org_id": "org-1",
                "access_token_hash": hash_token(expired_jwt),
                "refresh_token_hash": hash_token("dummy-refresh"),
                "expires_at": past,
                "refresh_expires_at": datetime.now(timezone.utc) + timedelta(days=1),
                "login_type": "password",
                "created": past,
                "updated": past,
            }
        )
        resp = await asgi_request(
            "GET", "/api/v1/me/", headers={"Authorization": f"Bearer {expired_jwt}"}
        )
        self.assertEqual(resp.status_code, 401)

    async def test_refresh_token_as_access_token_is_rejected(self) -> None:
        login_data = await self._login()
        resp = await asgi_request(
            "GET",
            "/api/v1/me/",
            headers={"Authorization": f"Bearer {login_data['refresh_token']}"},
        )
        self.assertEqual(resp.status_code, 401)

    async def test_logout_revokes_access_and_refresh_tokens(self) -> None:
        login_data = await self._login()
        access_token = login_data["access_token"]
        refresh_token = login_data["refresh_token"]

        logout_resp = await asgi_request(
            "POST",
            "/api/v1/auth/logout",
            json_body={"refresh_token": refresh_token},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        self.assertEqual(logout_resp.status_code, 200)

        # Same access token rejected
        me_resp = await asgi_request(
            "GET", "/api/v1/me/", headers={"Authorization": f"Bearer {access_token}"}
        )
        self.assertEqual(me_resp.status_code, 401)
        self.assertEqual(me_resp.json()["detail"], "Invalid token")

        # Same refresh token rejected
        ref_resp = await asgi_request(
            "POST", "/api/v1/auth/refresh", json_body={"refresh_token": refresh_token}
        )
        self.assertEqual(ref_resp.status_code, 401)

        # Audit log appended logout_by_user
        audit_doc = self.fake_db["audit_logs"].find_one({"user_id": self.user_id})
        self.assertEqual(audit_doc["action"], "logout_by_user")
        self.assertEqual([e["action"] for e in audit_doc["timelog"]], ["login", "logout_by_user"])

    async def test_refresh_rotates_in_place_and_invalidates_old_tokens(self) -> None:
        login_data = await self._login()
        old_access = login_data["access_token"]
        old_refresh = login_data["refresh_token"]

        ref_resp = await asgi_request(
            "POST", "/api/v1/auth/refresh", json_body={"refresh_token": old_refresh}
        )
        self.assertEqual(ref_resp.status_code, 200)
        new_data = ref_resp.json()
        new_access = new_data["access_token"]
        new_refresh = new_data["refresh_token"]

        # Still only one token row in DB
        self.assertEqual(self.fake_db["user_tokens"].count_documents({"user_id": self.user_id}), 1)

        # Old access and refresh tokens rejected
        self.assertEqual(
            (await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {old_access}"})).status_code,
            401,
        )
        self.assertEqual(
            (await asgi_request("POST", "/api/v1/auth/refresh", json_body={"refresh_token": old_refresh})).status_code,
            401,
        )

        # New access token works
        self.assertEqual(
            (await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {new_access}"})).status_code,
            200,
        )

    async def test_password_reset_revokes_all_earlier_tokens(self) -> None:
        session1 = await self._login()
        session2 = await self._login()

        reset_token = generate_password_reset_token(self.user_id)
        reset_resp = await asgi_request(
            "POST",
            "/api/v1/confirm-password-reset/",
            json_body={"token": reset_token, "new_password": "NewPassword123!"},
        )
        self.assertEqual(reset_resp.status_code, 200)

        for tok in (session1["access_token"], session2["access_token"]):
            resp = await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {tok}"})
            self.assertEqual(resp.status_code, 401)

    async def test_password_change_keeps_current_session_and_revokes_others(self) -> None:
        session1 = await self._login()
        session2 = await self._login()

        chg_resp = await asgi_request(
            "POST",
            "/api/v1/change-password/",
            json_body={"old_password": "Password123!", "new_password": "ChangedPass123!"},
            headers={"Authorization": f"Bearer {session1['access_token']}"},
        )
        self.assertEqual(chg_resp.status_code, 200)

        self.assertEqual(
            (await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {session1['access_token']}"})).status_code,
            200,
        )
        self.assertEqual(
            (await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {session2['access_token']}"})).status_code,
            401,
        )

    async def test_blocked_user_valid_token_is_rejected(self) -> None:
        login_data = await self._login()
        access_token = login_data["access_token"]

        # Simulate user being blocked directly in DB
        self.fake_db["users"].update_one(
            {"_id": ObjectId(self.user_id)},
            {"$set": {"status": "blocked"}},
        )
        resp = await asgi_request(
            "GET", "/api/v1/me/", headers={"Authorization": f"Bearer {access_token}"}
        )
        self.assertEqual(resp.status_code, 403)

    async def test_admin_deactivate_blocks_and_revokes_tokens(self) -> None:
        alice = await self._login("alice@example.com")
        admin = await self._login("admin@example.com")

        patch_resp = await asgi_request(
            "PATCH",
            f"/api/v1/admin-users/{self.user_id}/",
            json_body={"status": "blocked"},
            headers={"Authorization": f"Bearer {admin['access_token']}"},
        )
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(self.fake_db["user_tokens"].count_documents({"user_id": self.user_id}), 0)
        self.assertEqual(
            (await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {alice['access_token']}"})).status_code,
            401,
        )

    async def test_logout_with_other_users_refresh_token_does_not_end_other_session(self) -> None:
        alice = await self._login("alice@example.com")
        bob = await self._login("bob@example.com")

        logout_resp = await asgi_request(
            "POST",
            "/api/v1/auth/logout",
            json_body={"refresh_token": bob["refresh_token"]},
            headers={"Authorization": f"Bearer {alice['access_token']}"},
        )
        self.assertEqual(logout_resp.status_code, 200)

        # Bob's session and refresh token still work
        self.assertEqual(
            (await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {bob['access_token']}"})).status_code,
            200,
        )
        self.assertEqual(
            (await asgi_request("POST", "/api/v1/auth/refresh", json_body={"refresh_token": bob["refresh_token"]})).status_code,
            200,
        )

    async def test_origin_check_when_enabled(self) -> None:
        alice = await self._login()
        settings.ENABLE_CORS_CHECK = True
        settings.ALLOWED_DOMAINS = "app.example.com"

        # Missing Origin & Referer rejected
        no_origin = await asgi_request(
            "GET",
            "/api/v1/me/",
            headers={"Authorization": f"Bearer {alice['access_token']}"},
        )
        self.assertEqual(no_origin.status_code, 403)

        # Disallowed Origin rejected
        bad_origin = await asgi_request(
            "GET",
            "/api/v1/me/",
            headers={
                "Authorization": f"Bearer {alice['access_token']}",
                "Origin": "https://evil.example.com",
            },
        )
        self.assertEqual(bad_origin.status_code, 403)

        # Allowed Referer succeeds
        good_referer = await asgi_request(
            "GET",
            "/api/v1/me/",
            headers={
                "Authorization": f"Bearer {alice['access_token']}",
                "Referer": "https://app.example.com/dashboard",
            },
        )
        self.assertEqual(good_referer.status_code, 200)

        # Mobile exempt from origin check
        mobile_resp = await asgi_request(
            "GET",
            "/api/v1/me/",
            headers={
                "Authorization": f"Bearer {alice['access_token']}",
                "devicetype": "mobile",
            },
        )
        self.assertEqual(mobile_resp.status_code, 200)

    async def test_read_vs_all_and_wildcard_permissions(self) -> None:
        viewer_id = self._insert_user(
            email="viewer@example.com",
            password="Password123!",
            name="Viewer User",
            role="viewer",
            org_id="org-rbac",
        )
        self.fake_db["role_permissions"].insert_one(
            {
                "org_id": "org-rbac",
                "roles": {
                    "viewer": ["projects:READ"],
                    "editor": ["projects:ALL"],
                    "admin": "*",
                },
            }
        )
        viewer = await self._login("viewer@example.com")

        # GET needs READ -> allowed
        self.assertEqual(
            (await asgi_request("GET", "/api/v1/projects/", headers={"Authorization": f"Bearer {viewer['access_token']}"})).status_code,
            200,
        )
        # POST with /list in path needs READ -> allowed
        self.assertEqual(
            (
                await asgi_request(
                    "POST",
                    "/api/v1/_test/projects/list",
                    headers={"Authorization": f"Bearer {viewer['access_token']}"},
                )
            ).status_code,
            200,
        )
        # Multi-resource dependency succeeds when any resource grants access
        self.assertEqual(
            (
                await asgi_request(
                    "GET",
                    "/api/v1/_test/multi-resource",
                    headers={"Authorization": f"Bearer {viewer['access_token']}"},
                )
            ).status_code,
            200,
        )
        # Other POST/PATCH/DELETE need ALL -> 403 for READ-only role
        self.assertEqual(
            (
                await asgi_request(
                    "POST",
                    "/api/v1/user-projects/",
                    json_body={"project": str(ObjectId()), "user": viewer_id, "role": "collaborator"},
                    headers={"Authorization": f"Bearer {viewer['access_token']}"},
                )
            ).status_code,
            403,
        )

        # Admin wildcard "*" allows admin dashboard
        admin = await self._login("admin@example.com")
        self.assertEqual(
            (
                await asgi_request(
                    "GET",
                    "/api/v1/admin-dashboard-stats/",
                    headers={"Authorization": f"Bearer {admin['access_token']}"},
                )
            ).status_code,
            200,
        )
        # Regular user without admin_dashboard permission is rejected
        alice = await self._login("alice@example.com")
        self.assertEqual(
            (
                await asgi_request(
                    "GET",
                    "/api/v1/admin-dashboard-stats/",
                    headers={"Authorization": f"Bearer {alice['access_token']}"},
                )
            ).status_code,
            403,
        )

    async def test_alternate_bearer_path_rejects_logged_out_token(self) -> None:
        alice = await self._login()
        access_token = alice["access_token"]

        # Logout invalidates the session
        await asgi_request(
            "POST",
            "/api/v1/auth/logout",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        # Alternate stream path via Bearer header rejects logged-out token
        stream_bearer = await asgi_request(
            "GET",
            "/api/v1/notifications/stream/",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        self.assertEqual(stream_bearer.status_code, 401)

        # Alternate stream path via query ?token= rejects logged-out token
        stream_query = await asgi_request(
            "GET",
            "/api/v1/notifications/stream/",
            query_string=f"token={access_token}",
        )
        self.assertEqual(stream_query.status_code, 401)

    async def test_per_org_lifetimes_and_default_role_permissions_saved_on_first_login(self) -> None:
        self._insert_user(
            email="org2user@example.com",
            password=TEST_PASSWORD,
            name="Org2 User",
            role="user",
            org_id="org-custom",
        )
        self.fake_db["org_settings"].insert_one(
            {
                "org_id": "org-custom",
                "access_token_expire_minutes": 30,
                "refresh_token_expire_days": 5,
            }
        )
        self.assertIsNone(self.fake_db["role_permissions"].find_one({"org_id": "org-custom"}))

        login_data = await self._login("org2user@example.com")
        payload = jwt.decode(
            login_data["access_token"],
            settings.SECRET_KEY,
            algorithms=["HS256"],
        )
        self.assertEqual(payload["org_id"], "org-custom")
        self.assertLessEqual(payload["exp"] - payload["iat"], 30 * 60 + 5)

        saved_perms = self.fake_db["role_permissions"].find_one({"org_id": "org-custom"})
        self.assertIsNotNone(saved_perms)
        self.assertIn("user", saved_perms["roles"])

    async def test_admin_delete_user_revokes_tokens(self) -> None:
        bob = await self._login("bob@example.com")
        admin = await self._login("admin@example.com")

        del_resp = await asgi_request(
            "DELETE",
            f"/api/v1/admin-users/{self.other_user_id}/",
            headers={"Authorization": f"Bearer {admin['access_token']}"},
        )
        self.assertEqual(del_resp.status_code, 200)
        self.assertEqual(self.fake_db["user_tokens"].count_documents({"user_id": self.other_user_id}), 0)
        self.assertEqual(
            (await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {bob['access_token']}"})).status_code,
            401,
        )

    async def test_owner_company_lifecycle_separate_db_and_employee_ids(self) -> None:
        owner = await self._login("owner@platform.com")

        # Non-owner cannot access owner endpoints
        non_owner = await self._login("admin@example.com")
        self.assertEqual(
            (
                await asgi_request(
                    "GET",
                    "/api/v1/owner/dashboard/",
                    headers={"Authorization": f"Bearer {non_owner['access_token']}"},
                )
            ).status_code,
            403,
        )

        # Owner creates Zoho Technologies standalone first -> prefix ZT, random url_identifier, separate DB
        create_resp = await asgi_request(
            "POST",
            "/api/v1/owner/companies/",
            json_body={
                "name": "Zoho Technologies",
                "email": "hr@zohotech.example",
                "industry": "Software",
            },
            headers={"Authorization": f"Bearer {owner['access_token']}"},
        )
        self.assertEqual(create_resp.status_code, 201, create_resp.body.decode("utf-8"))
        company = create_resp.json()
        url_id = company["url_identifier"]
        db_name = company["db_name"]
        self.assertTrue(url_id.startswith("zoho-technologies-"))
        self.assertEqual(company["prefix"], "ZT")
        self.assertEqual(company["total_users"], 0)
        self.assertIn(db_name, self.tenant_dbs)

        # Owner adds initial super_admin member via Add Member endpoint -> ZT0001
        add_sa_resp = await asgi_request(
            "POST",
            f"/api/v1/owner/companies/{company['id']}/users/",
            json_body={
                "first_name": "Zoho",
                "last_name": "Admin",
                "email": "sadmin@zohotech.example",
                "designation": "Company Super Admin",
                "role": "super_admin",
                "password": "Password123!",
            },
            headers={"Authorization": f"Bearer {owner['access_token']}"},
        )
        self.assertEqual(add_sa_resp.status_code, 201, add_sa_resp.body.decode("utf-8"))
        self.assertEqual(add_sa_resp.json()["user"]["employee_id"], "ZT0001")
        self.assertEqual(add_sa_resp.json()["user"]["role"], "super_admin")

        # Public resolve endpoint finds company by url_identifier
        resolve_resp = await asgi_request("GET", f"/api/v1/companies/resolve/{url_id}")
        self.assertEqual(resolve_resp.status_code, 200)
        self.assertEqual(resolve_resp.json()["name"], "Zoho Technologies")

        # Company super_admin logs in with url_identifier and creates employees -> ZT0002, ZT0003
        sa_login = await self._login("sadmin@zohotech.example", "Password123!", url_identifier=url_id)
        self.assertEqual(sa_login["user"]["employee_id"], "ZT0001")
        self.assertEqual(sa_login["user"]["org_id"], url_id)

        emp2 = await asgi_request(
            "POST",
            "/api/v1/create-user/",
            json_body={
                "email": "dev1@zohotech.example",
                "first_name": "Dev",
                "last_name": "One",
                "role": "user",
                "designation": "Engineer",
                "date_of_joining": "2026-12-01",
                "password": "Password123!",
            },
            headers={"Authorization": f"Bearer {sa_login['access_token']}"},
        )
        self.assertEqual(emp2.status_code, 201, emp2.body.decode("utf-8"))
        self.assertEqual(emp2.json()["user"]["employee_id"], "ZT0002")

        emp3 = await asgi_request(
            "POST",
            "/api/v1/create-user/",
            json_body={
                "email": "dev2@zohotech.example",
                "first_name": "Dev",
                "last_name": "Two",
                "role": "user",
                "designation": "Engineer",
                "date_of_joining": "2026-12-01",
                "password": "Password123!",
            },
            headers={"Authorization": f"Bearer {sa_login['access_token']}"},
        )
        self.assertEqual(emp3.status_code, 201, emp3.body.decode("utf-8"))
        self.assertEqual(emp3.json()["user"]["employee_id"], "ZT0003")

        # Master DB does NOT contain Zoho's employees (strict separate DB isolation)
        self.assertIsNone(self.fake_db["users"].find_one({"email": "dev1@zohotech.example"}))
        self.assertIsNotNone(self.tenant_dbs[db_name]["users"].find_one({"email": "dev1@zohotech.example"}))

        # Employee logs in via url_identifier and clocks in inside Zoho's DB
        dev_login = await self._login("dev1@zohotech.example", "Password123!", url_identifier=url_id)
        clock_resp = await asgi_request(
            "POST",
            "/api/v1/attendance/clock-in/",
            json_body={},
            headers={"Authorization": f"Bearer {dev_login['access_token']}"},
        )
        self.assertEqual(clock_resp.status_code, 200)
        self.assertEqual(self.tenant_dbs[db_name]["attendance_logs"].count_documents({}), 1)
        self.assertEqual(self.fake_db["attendance_logs"].count_documents({}), 0)

        # Owner dashboard reports company user counts and role breakdown
        dash_resp = await asgi_request(
            "GET",
            "/api/v1/owner/dashboard/",
            headers={"Authorization": f"Bearer {owner['access_token']}"},
        )
        self.assertEqual(dash_resp.status_code, 200)
        dash = dash_resp.json()
        zoho_row = next(c for c in dash["companies"] if c["url_identifier"] == url_id)
        self.assertEqual(zoho_row["total_users"], 3)
        self.assertEqual(zoho_row["role_counts"], {"super_admin": 1, "user": 2})

        # Owner suspends company -> active company tokens immediately rejected
        upd_resp = await asgi_request(
            "PATCH",
            f"/api/v1/owner/companies/{company['id']}/",
            json_body={"status": "suspended"},
            headers={"Authorization": f"Bearer {owner['access_token']}"},
        )
        self.assertEqual(upd_resp.status_code, 200)
        self.assertEqual(
            (await asgi_request("GET", "/api/v1/me/", headers={"Authorization": f"Bearer {dev_login['access_token']}"})).status_code,
            403,
        )

        # Owner deletes company -> company removed and tenant DB dropped
        del_co = await asgi_request(
            "DELETE",
            f"/api/v1/owner/companies/{company['id']}/",
            headers={"Authorization": f"Bearer {owner['access_token']}"},
        )
        self.assertEqual(del_co.status_code, 200)
        self.assertNotIn(db_name, self.db_manager._custom_dbs)
        self.assertEqual(
            (await asgi_request("GET", f"/api/v1/companies/resolve/{url_id}")).status_code,
            404,
        )

    async def test_register_creates_organization_with_urlidentifier_and_maps_user_with_org_object_id(self) -> None:
        reg_resp = await asgi_request(
            "POST",
            "/api/v1/register/",
            json_body={
                "name": "Jane Founder",
                "email": "jane@acme.example",
                "password": "Password123!",
                "confirm_password": "Password123!",
                "org_name": "Acme Corp",
                "account_type": "business",
                "company_size": "50-100",
                "country": "US",
                "state": "CA",
                "phone": "+15551234567",
                "job_role": "CTO",
                "industry": "SaaS",
            },
        )
        self.assertEqual(reg_resp.status_code, 201, reg_resp.body.decode("utf-8"))
        reg_data = reg_resp.json()
        self.assertNotIn("organization", reg_data)
        user = reg_data["user"]
        self.assertNotIn("urlidentifier", user)

        org_id = user["org_id"]
        expected_url_id = DBManager.generate_unique_urlidentifier(org_id)

        # Org saved in Master DB with urlidentifier
        master_org = self.fake_db["organization"].find_one({"_id": ObjectId(org_id)})
        self.assertIsNotNone(master_org)
        self.assertEqual(master_org["urlidentifier"], expected_url_id)
        self.assertEqual(master_org["url_identifier"], expected_url_id)
        self.assertEqual(self.db_manager.db_name, "hrhubmaster")
        self.assertEqual(master_org["db_name"], f"hrhub{expected_url_id}")
        self.assertEqual(master_org["name"], "Acme Corp")
        self.assertEqual(master_org["prefix"], "AC")
        self.assertEqual(master_org["industry"], "SaaS")
        self.assertEqual(master_org["company_size"], "50-100")

        # Master DB users collection stores user data with urlidentifier and org_id
        master_user = self.fake_db["users"].find_one({"email": "jane@acme.example"})
        self.assertIsNotNone(master_user)
        self.assertEqual(master_user["urlidentifier"], expected_url_id)
        self.assertEqual(master_user["org_id"], org_id)
        self.assertEqual(master_user["role"], "super_admin")
        self.assertEqual(master_user["employee_id"], "AC0001")

        # User stored in User DB mapped with ObjectId string of org data (without urlidentifier)
        self.assertIn(master_org["db_name"], self.tenant_dbs)
        tenant_user = self.tenant_dbs[master_org["db_name"]]["users"].find_one({"email": "jane@acme.example"})
        self.assertIsNotNone(tenant_user)
        self.assertEqual(tenant_user["org_id"], org_id)
        self.assertNotIn("urlidentifier", tenant_user)
        self.assertNotIn("url_identifier", tenant_user)
        self.assertEqual(tenant_user["role"], "super_admin")
        self.assertEqual(tenant_user["employee_id"], "AC0001")
        self.assertEqual(user["org_id"], org_id)
        self.assertEqual(user["role"], "super_admin")
        self.assertTrue(ObjectId.is_valid(user["user_id"]))
        self.assertNotEqual(user["user_id"], user["id"])
        self.assertEqual(master_user["user_id"], tenant_user["user_id"])
        self.assertNotEqual(str(tenant_user["_id"]), tenant_user["user_id"])

        # Login works with org_id (ObjectId), with urlidentifier, and with email+password alone
        login_by_org_id = await asgi_request(
            "POST",
            "/api/v1/login/",
            json_body={"email": "jane@acme.example", "password": "Password123!", "org_id": org_id},
        )
        self.assertEqual(login_by_org_id.status_code, 200, login_by_org_id.body.decode("utf-8"))
        self.assertEqual(login_by_org_id.json()["user"]["org_id"], org_id)

        login_by_url_id = await self._login("jane@acme.example", "Password123!", url_identifier=expected_url_id)
        self.assertEqual(login_by_url_id["user"]["org_id"], org_id)

        login_auto = await self._login("jane@acme.example", "Password123!")
        self.assertEqual(login_auto["user"]["org_id"], org_id)

        # Authenticated /me/ and /create-user/ resolve the tenant User DB via org ObjectId
        me_resp = await asgi_request(
            "GET",
            "/api/v1/me/",
            headers={"Authorization": f"Bearer {login_auto['access_token']}"},
        )
        self.assertEqual(me_resp.status_code, 200, me_resp.body.decode("utf-8"))
        self.assertEqual(me_resp.json()["org_id"], org_id)

        emp_resp = await asgi_request(
            "POST",
            "/api/v1/create-user/",
            json_body={
                "email": "eng@acme.example",
                "first_name": "Bob",
                "last_name": "Builder",
                "role": "user",
                "designation": "Engineer",
                "date_of_joining": "2026-12-03",
                "password": "Password123!",
            },
            headers={"Authorization": f"Bearer {login_auto['access_token']}"},
        )
        self.assertEqual(emp_resp.status_code, 201, emp_resp.body.decode("utf-8"))
        self.assertEqual(emp_resp.json()["user"]["employee_id"], "AC0002")
        self.assertEqual(emp_resp.json()["user"]["org_id"], org_id)

        # Refresh token works for org ObjectId-mapped user
        ref_resp = await asgi_request(
            "POST",
            "/api/v1/auth/refresh",
            json_body={"refresh_token": login_auto["refresh_token"]},
        )
        self.assertEqual(ref_resp.status_code, 200, ref_resp.body.decode("utf-8"))

    async def test_register_password_mismatch_rejected(self) -> None:
        before_count = self.fake_db["organization"].count_documents({})
        resp = await asgi_request(
            "POST",
            "/api/v1/register/",
            json_body={
                "name": "Bad Pass",
                "email": "bad@acme.example",
                "password": "Password123!",
                "confirm_password": "DifferentPassword!",
                "org_name": "Bad Org",
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.fake_db["organization"].count_documents({}), before_count)

    async def test_signup_allows_multiple_orgs_for_same_email(self) -> None:
        payload_1 = {
            "name": "Jane Founder",
            "email": "multi@acme.example",
            "org_name": "Acme One",
            "country": "India",
            "state": "TN",
            "phone": "+919876543210",
            "password": "Password123!",
            "confirm_password": "Password123!",
        }
        payload_2 = {
            **payload_1,
            "org_name": "Acme Two",
        }
        r1 = await asgi_request("POST", "/api/v1/signup", json_body=payload_1)
        r2 = await asgi_request("POST", "/api/v1/signup", json_body=payload_2)
        self.assertEqual(r1.status_code, 201, r1.body.decode("utf-8"))
        self.assertEqual(r2.status_code, 201, r2.body.decode("utf-8"))
        self.assertNotEqual(r1.json()["org_id"], r2.json()["org_id"])
        self.assertEqual(self.fake_db["users"].count_documents({"email": "multi@acme.example"}), 2)


if __name__ == "__main__":
    unittest.main()
