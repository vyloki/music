"""
Tests for per-device multi-session authentication, refresh rotation grace window,
token reuse detection, selective revocation, and cross-device invalidation.
Uses an isolated in-memory fake MongoDB (never mutates production data).
"""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from bson import ObjectId
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.utils.cache import revoked_jti_cache
from app.utils.security import (
    create_refresh_token,
    decode_token,
    hash_password,
    rate_limiter,
)


class _FakeResult:
    def __init__(self, inserted_id=None, matched_count=0, modified_count=0):
        self.inserted_id = inserted_id
        self.matched_count = matched_count
        self.modified_count = modified_count


class _FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, field, direction=-1):
        self._docs.sort(
            key=lambda d: d.get(field) or datetime.min.replace(tzinfo=timezone.utc),
            reverse=(direction == -1),
        )
        return self

    async def to_list(self, length=100):
        return self._docs[:length]


def _matches(doc, query):
    for k, v in (query or {}).items():
        if k == "$or":
            if not any(_matches(doc, clause) for clause in v):
                return False
            continue
        dv = doc.get(k)
        if isinstance(v, dict):
            if "$ne" in v and dv == v["$ne"]:
                return False
            if "$gt" in v:
                if dv is None:
                    return False
                dvt = dv if dv.tzinfo else dv.replace(tzinfo=timezone.utc)
                vt = v["$gt"] if v["$gt"].tzinfo else v["$gt"].replace(tzinfo=timezone.utc)
                if not (dvt > vt):
                    return False
            if "$exists" in v and ((k in doc) != bool(v["$exists"])):
                return False
        else:
            if dv != v:
                return False
    return True


def _apply_update(doc, update):
    changed = False
    for k, v in (update.get("$set") or {}).items():
        if doc.get(k) != v:
            changed = True
        doc[k] = v
    for k, v in (update.get("$inc") or {}).items():
        doc[k] = int(doc.get(k) or 0) + v
        changed = True
    return changed


class _FakeCollection:
    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        d = dict(doc)
        if "_id" not in d:
            d["_id"] = ObjectId()
        self.docs.append(d)
        return _FakeResult(inserted_id=d["_id"], matched_count=1, modified_count=1)

    async def find_one(self, query, projection=None):
        for d in self.docs:
            if _matches(d, query):
                if projection and projection.get("password_hash") == 0:
                    return {k: v for k, v in d.items() if k != "password_hash"}
                return dict(d)
        return None

    async def find_one_and_update(self, query, update, return_document=None):
        for d in self.docs:
            if _matches(d, query):
                _apply_update(d, update)
                return dict(d)
        return None

    async def update_one(self, query, update, upsert=False):
        for d in self.docs:
            if _matches(d, query):
                changed = _apply_update(d, update)
                return _FakeResult(matched_count=1, modified_count=1 if changed else 0)
        if upsert:
            new_doc = {}
            for k, v in query.items():
                if not isinstance(v, dict) and not k.startswith("$"):
                    new_doc[k] = v
            _apply_update(new_doc, update)
            if "_id" not in new_doc:
                new_doc["_id"] = ObjectId()
            self.docs.append(new_doc)
            return _FakeResult(inserted_id=new_doc["_id"], matched_count=1, modified_count=1)
        return _FakeResult(matched_count=0, modified_count=0)

    async def update_many(self, query, update):
        matched = 0
        modified = 0
        for d in self.docs:
            if _matches(d, query):
                matched += 1
                if _apply_update(d, update):
                    modified += 1
        return _FakeResult(matched_count=matched, modified_count=modified)

    async def delete_one(self, query):
        for idx, d in enumerate(self.docs):
            if _matches(d, query):
                self.docs.pop(idx)
                return _FakeResult(matched_count=1, modified_count=1)
        return _FakeResult()

    def find(self, query, projection=None):
        matched = [dict(d) for d in self.docs if _matches(d, query)]
        return _FakeCursor(matched)


class _FakeDB:
    def __init__(self):
        self.users = _FakeCollection()
        self.user_sessions = _FakeCollection()
        self.revoked_tokens = _FakeCollection()
        self.email_otps = _FakeCollection()


class TestMultiDeviceSessions(unittest.TestCase):
    def setUp(self):
        rate_limiter.clear()
        revoked_jti_cache.clear()
        self.fake_db = _FakeDB()
        self.user_id = ObjectId()
        self.password = "StrongPass123!"
        self.email = "multidevice@example.com"
        self.fake_db.users.docs.append({
            "_id": self.user_id,
            "username": "multiuser",
            "email": self.email,
            "password_hash": hash_password(self.password),
            "display_name": "Multi User",
            "pair_code": "123456",
            "token_version": 0,
            "liked_tracks": [],
            "settings": {"theme": "sand", "quality": "high", "language_preference": []},
            "created_at": datetime.now(timezone.utc),
        })

        async def _override_get_db():
            return self.fake_db

        app.dependency_overrides[get_db] = _override_get_db
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        revoked_jti_cache.clear()
        rate_limiter.clear()

    def _login(self, user_agent: str):
        r = self.client.post(
            "/api/auth/login",
            json={"email": self.email, "password": self.password},
            headers={"User-Agent": user_agent},
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_independent_multi_device_sessions_and_selective_logout(self):
        dev_a = self._login("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Safari/604.1")
        dev_b = self._login("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Chrome/120.0.0.0 Safari/537.36")

        sid_a = decode_token(dev_a["access_token"])["sid"]
        sid_b = decode_token(dev_b["access_token"])["sid"]
        self.assertNotEqual(sid_a, sid_b)

        # List sessions from Device A -> sees both, marks Device A as current
        list_res = self.client.get(
            "/api/auth/sessions",
            headers={"Authorization": f"Bearer {dev_a['access_token']}"},
        )
        self.assertEqual(list_res.status_code, 200)
        sessions = list_res.json()["sessions"]
        self.assertEqual(len(sessions), 2)
        by_id = {s["id"]: s for s in sessions}
        self.assertTrue(by_id[sid_a]["is_current"])
        self.assertFalse(by_id[sid_b]["is_current"])
        self.assertIn("iPhone", by_id[sid_a]["device_name"])
        self.assertIn("macOS", by_id[sid_b]["device_name"])

        # Logout Device A -> Device A revoked, Device B stays active
        out_res = self.client.post(
            "/api/auth/logout",
            json={"refresh_token": dev_a["refresh_token"]},
            headers={"Authorization": f"Bearer {dev_a['access_token']}"},
        )
        self.assertEqual(out_res.status_code, 200)

        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dev_a['access_token']}"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dev_b['access_token']}"}).status_code,
            200,
        )
        # Device B can still refresh normally
        ref_b = self.client.post("/api/auth/refresh", json={"refresh_token": dev_b["refresh_token"]})
        self.assertEqual(ref_b.status_code, 200)

    def test_refresh_rotation_grace_window_and_reuse_detection(self):
        dev_a = self._login("Mozilla/5.0 (Macintosh; Intel Mac OS X) Chrome/120.0.0.0")
        dev_b = self._login("Mozilla/5.0 (Linux; Android 14) Chrome/120.0.0.0")

        old_rt = dev_a["refresh_token"]
        sid_a = decode_token(old_rt)["sid"]

        # First rotation succeeds
        r1 = self.client.post("/api/auth/refresh", json={"refresh_token": old_rt})
        self.assertEqual(r1.status_code, 200)
        new_rt = r1.json()["refresh_token"]
        self.assertNotEqual(old_rt, new_rt)

        # Concurrent tab replays old_rt within 30s grace window -> succeeds & converges to new_rt's jti
        r2 = self.client.post("/api/auth/refresh", json={"refresh_token": old_rt})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(
            decode_token(r2.json()["refresh_token"])["jti"],
            decode_token(new_rt)["jti"],
        )

        # Simulate grace window expiry -> replaying old_rt now triggers reuse detection for ONLY Device A
        for doc in self.fake_db.user_sessions.docs:
            if doc["_id"] == sid_a:
                doc["rotated_at"] = datetime.now(timezone.utc) - timedelta(seconds=60)

        r3 = self.client.post("/api/auth/refresh", json={"refresh_token": old_rt})
        self.assertEqual(r3.status_code, 401)
        # Device A is revoked; Device B is untouched
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {r1.json()['access_token']}"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dev_b['access_token']}"}).status_code,
            200,
        )

    def test_revoke_others_and_single_session_delete(self):
        dev_a = self._login("iPhone Safari")
        dev_b = self._login("Windows Edge")
        dev_c = self._login("Linux Firefox")

        sid_b = decode_token(dev_b["access_token"])["sid"]
        del_res = self.client.delete(
            f"/api/auth/sessions/{sid_b}",
            headers={"Authorization": f"Bearer {dev_a['access_token']}"},
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dev_b['access_token']}"}).status_code,
            401,
        )

        rev_others = self.client.post(
            "/api/auth/sessions/revoke-others",
            headers={"Authorization": f"Bearer {dev_a['access_token']}"},
        )
        self.assertEqual(rev_others.status_code, 200)
        self.assertEqual(rev_others.json()["revoked_count"], 1)
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dev_a['access_token']}"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dev_c['access_token']}"}).status_code,
            401,
        )

    def test_password_reset_invalidates_all_devices(self):
        dev_a = self._login("iPhone Safari")
        dev_b = self._login("macOS Chrome")

        async def _fake_otp(*args, **kwargs):
            return {"purpose": "password_reset"}

        with patch("app.routes.auth._verify_and_consume_otp", side_effect=_fake_otp):
            res = self.client.post(
                "/api/auth/reset-password",
                json={
                    "email": self.email,
                    "otp_code": "123456",
                    "new_password": "NewStrongPassword456!",
                },
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dev_a['access_token']}"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {dev_b['access_token']}"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post("/api/auth/refresh", json={"refresh_token": dev_a["refresh_token"]}).status_code,
            401,
        )

    def test_legacy_refresh_token_migrates_to_session(self):
        legacy_rt = create_refresh_token(str(self.user_id))
        self.assertNotIn("sid", decode_token(legacy_rt))
        res = self.client.post("/api/auth/refresh", json={"refresh_token": legacy_rt})
        self.assertEqual(res.status_code, 200)
        new_payload = decode_token(res.json()["refresh_token"])
        self.assertIn("sid", new_payload)
        self.assertEqual(len(self.fake_db.user_sessions.docs), 1)


if __name__ == "__main__":
    unittest.main()
