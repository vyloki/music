"""
Wave Music - Backend Ops Monitoring, Single-Admin Auth & Telemetry Test Suite
Verifies single-admin isolation, JWT domain separation, hidden UI boundary,
live activity telemetry, feature liking analytics, falling points, and cache tools.
"""

import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.services.telemetry_service import normalize_route, telemetry
from app.utils.cache import revoked_jti_cache, search_l1_cache
from app.utils.security import (
    ADMIN_ACCESS_COOKIE_NAME,
    create_access_token,
    create_admin_access_token,
    hash_password,
    rate_limiter,
)


class TestOpsMonitoring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root_dir = Path(__file__).resolve().parent.parent
        cls.client = TestClient(app)

    def setUp(self):
        rate_limiter.clear()
        revoked_jti_cache.clear()

    def test_ops_endpoints_require_admin_auth(self):
        """All /api/ops/* monitoring endpoints must reject unauthenticated requests with 401."""
        protected = [
            ("GET", "/api/ops/session"),
            ("GET", "/api/ops/overview"),
            ("GET", "/api/ops/activity"),
            ("GET", "/api/ops/users"),
            ("GET", "/api/ops/features"),
            ("GET", "/api/ops/falling-points"),
            ("GET", "/api/ops/system"),
            ("GET", "/api/ops/export"),
            ("POST", "/api/ops/caches/clear"),
        ]
        for method, path in protected:
            kwargs = {"json": {"cache_name": "search_l1_cache"}} if method == "POST" else {}
            res = self.client.request(method, path, **kwargs)
            self.assertEqual(res.status_code, 401, f"{method} {path} returned {res.status_code}")

    def test_token_domain_separation_user_vs_admin(self):
        """Regular user JWTs cannot access /api/ops/* and admin JWTs cannot access /api/auth/me."""
        user_tok = create_access_token("507f1f77bcf86cd799439011", "regular_user")
        res_ops = self.client.get("/api/ops/overview", headers={"Authorization": f"Bearer {user_tok}"})
        self.assertIn(res_ops.status_code, (401, 403))

        admin_tok = create_admin_access_token(settings.admin_username or "wave_admin")
        res_user = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {admin_tok}"})
        self.assertEqual(res_user.status_code, 401)

    def test_ops_console_is_hidden_from_user_ui_and_openapi(self):
        """User frontend contains zero references to /monitor; /monitor sets noindex, DENY, and no-store."""
        index_html = (self.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        app_js = (self.root_dir / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
        auth_js = (self.root_dir / "frontend" / "js" / "auth.js").read_text(encoding="utf-8")
        self.assertNotIn("/api/ops", index_html)
        self.assertNotIn("/ops", app_js)
        self.assertNotIn("/monitor", app_js)
        self.assertNotIn("/api/ops", auth_js)

        ops_res = self.client.get("/monitor")
        self.assertEqual(ops_res.status_code, 200)
        self.assertEqual(ops_res.headers.get("x-frame-options"), "DENY")
        self.assertIn("noindex", (ops_res.headers.get("x-robots-tag") or "").lower())
        self.assertIn("no-store", (ops_res.headers.get("cache-control") or "").lower())

        openapi_paths = app.openapi().get("paths", {})
        for p in openapi_paths:
            self.assertFalse(p.startswith("/api/ops"), f"Ops path leaked into OpenAPI: {p}")
            self.assertNotEqual(p, "/monitor")

    def test_single_admin_login_monitoring_and_logout_revocation(self):
        """Single admin login works, serves all ops data, and logout revokes the session token."""
        test_pwd = "TestAdminPass!2026"
        test_hash = hash_password(test_pwd)

        with patch.object(settings, "admin_username", "wave_admin"), \
             patch.object(settings, "admin_password_hash", test_hash):
            # Wrong password fails
            bad_res = self.client.post("/api/ops/login", json={"username": "wave_admin", "password": "wrong"})
            self.assertEqual(bad_res.status_code, 401)

            # Wrong username fails
            bad_user = self.client.post("/api/ops/login", json={"username": "other_admin", "password": test_pwd})
            self.assertEqual(bad_user.status_code, 401)

            # Valid single-admin login succeeds
            ok_res = self.client.post("/api/ops/login", json={"username": "wave_admin", "password": test_pwd})
            self.assertEqual(ok_res.status_code, 200)
            data = ok_res.json()
            self.assertTrue(data["authenticated"])
            self.assertEqual(data["role"], "ops_admin")
            token = data["access_token"]
            self.assertIn(ADMIN_ACCESS_COOKIE_NAME, ok_res.cookies)

            headers = {"Authorization": f"Bearer {token}"}

            # Trigger some user-facing activity & client beacon first
            self.client.get("/api/health")
            self.client.get("/api/stream/bad$id/info")  # generates a 400 falling point / error
            beacon_ok = self.client.post("/api/telemetry/event", json={"event": "siug_toggle", "detail": "dQw4w9WgXcQ"})
            self.assertEqual(beacon_ok.status_code, 202)
            beacon_bad = self.client.post("/api/telemetry/event", json={"event": "evil_unknown_event"})
            self.assertEqual(beacon_bad.status_code, 400)

            # Verify all ops endpoints return structured telemetry
            for ep in (
                "/api/ops/session",
                "/api/ops/overview?window=1h",
                "/api/ops/activity?filter=all&limit=50",
                "/api/ops/users?window=24h",
                "/api/ops/features?window=24h",
                "/api/ops/falling-points?window=24h",
                "/api/ops/system",
                "/api/ops/export?window=1h",
            ):
                r = self.client.get(ep, headers=headers)
                self.assertEqual(r.status_code, 200, f"{ep} failed: {r.status_code} {r.text}")

            # Verify feature liking leaderboard includes Siug Mode with >= 1 event
            feat_json = self.client.get("/api/ops/features?window=24h", headers=headers).json()
            siug_rows = [f for f in feat_json["features"] if f["feature_key"] == "siug_karaoke"]
            self.assertTrue(siug_rows and siug_rows[0]["events"] >= 1)

            # Verify cache flush tool works
            search_l1_cache.set("ops_test_key", {"ok": True}, ttl=60.0)
            self.assertIsNotNone(search_l1_cache.get("ops_test_key"))
            clr = self.client.post("/api/ops/caches/clear", json={"cache_name": "search_l1_cache"}, headers=headers)
            self.assertEqual(clr.status_code, 200)
            self.assertIsNone(search_l1_cache.get("ops_test_key"))

            # Logout revokes token
            out_res = self.client.post("/api/ops/logout", headers=headers)
            self.assertEqual(out_res.status_code, 200)
            after_out = self.client.get("/api/ops/overview", headers=headers)
            self.assertEqual(after_out.status_code, 401)

    def test_route_normalization_and_falling_points_detection(self):
        """Route normalization collapses dynamic IDs and falling-point engine flags 5xx routes."""
        self.assertEqual(normalize_route("/api/stream/dQw4w9WgXcQ"), "/api/stream/{video_id}")
        self.assertEqual(normalize_route("/api/stream/dQw4w9WgXcQ/info"), "/api/stream/{video_id}/info")
        self.assertEqual(normalize_route("/api/siug/prepare/abc_123"), "/api/siug/prepare/{track_id}")

        telemetry.record_http_request(
            method="GET",
            path="/api/extract/stream/test_id_99",
            status_code=502,
            duration_ms=1450.0,
            error_detail="Upstream CDN 502 Bad Gateway",
            user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)",
        )
        snap = telemetry._snapshot_window_metrics(minutes=60)
        self.assertTrue(any(s["route"] == "/api/extract/stream/{extract_id}" and s["status"] == 502 for s in snap["error_signatures"]))


if __name__ == "__main__":
    unittest.main()
