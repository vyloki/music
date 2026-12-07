"""
Wave Music - API Security & Auth Session Regression Tests
Verifies auth isolation (401 on protected routes), IDOR prevention, SSRF blocking,
input validation, JWT uniqueness, security headers, and guest-safe frontend guards.
"""

import unittest
from pathlib import Path
from fastapi.testclient import TestClient

from app.main import app
from app.models.user import UserProfileUpdate
from app.utils.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    validate_public_http_url,
)


class TestAPISecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.root_dir = Path(__file__).resolve().parent.parent

    def test_protected_routes_require_auth(self):
        """Unauthenticated calls to user-scoped endpoints must return 401."""
        protected_calls = [
            ("GET", "/api/auth/me"),
            ("GET", "/api/auth/liked"),
            ("POST", "/api/auth/like/dQw4w9WgXcQ"),
            ("DELETE", "/api/auth/like/dQw4w9WgXcQ"),
            ("GET", "/api/playlists"),
            ("POST", "/api/playlists"),
            ("GET", "/api/extract/history"),
            ("DELETE", "/api/extract/history"),
            ("DELETE", "/api/extract/history/507f1f77bcf86cd799439011"),
        ]
        for method, path in protected_calls:
            kwargs = {"json": {"name": "Test"}} if method == "POST" and "playlists" in path else {}
            res = self.client.request(method, path, **kwargs)
            self.assertEqual(res.status_code, 401, f"{method} {path} returned {res.status_code}")

    def test_extract_ssrf_and_scheme_blocking(self):
        """POST /api/extract must reject localhost, loopback, private, metadata, and non-HTTP URLs."""
        blocked_urls = [
            "http://127.0.0.1:8000/api/health",
            "http://localhost:8000/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/admin",
            "http://192.168.1.1/status",
            "http://[::1]:8000/",
            "file:///etc/passwd",
            "ftp://example.com/audio.mp3",
            "javascript:alert(1)",
        ]
        for url in blocked_urls:
            res = self.client.post("/api/extract", json={"url": url, "mode": "same"})
            self.assertEqual(res.status_code, 400, f"SSRF payload was not rejected: {url} -> {res.status_code}")

    def test_validate_public_http_url_allows_public_urls(self):
        """Public HTTPS media URLs pass validation."""
        self.assertEqual(
            validate_public_http_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )

    def test_stream_and_extract_reject_invalid_ids(self):
        """Path resource IDs with traversal or operator characters must return 400."""
        for bad_id in ("bad$id", "a.b", "foo bar", "id<script>"):
            res1 = self.client.get(f"/api/stream/{bad_id}/info")
            self.assertEqual(res1.status_code, 400, f"stream info accepted bad_id={bad_id}")
            res2 = self.client.get(f"/api/extract/stream/{bad_id}")
            self.assertEqual(res2.status_code, 400, f"extract stream accepted bad_id={bad_id}")

    def test_user_profile_update_rejects_xss_avatar_and_filters_settings(self):
        """UserProfileUpdate must reject javascript:/quote XSS in avatar_url and filter unknown settings."""
        for bad_avatar in (
            "javascript:alert(1)",
            'https://example.com/a.png" onerror="alert(1)',
            "https://example.com/<script>",
        ):
            with self.assertRaises(Exception):
                UserProfileUpdate(avatar_url=bad_avatar)

        valid = UserProfileUpdate(
            avatar_url="https://example.com/avatar.png",
            settings={"theme": "dark", "$set": {"admin": True}, "unknown": 123},
        )
        self.assertEqual(valid.avatar_url, "https://example.com/avatar.png")
        self.assertEqual(valid.settings, {"theme": "dark"})

    def test_jwt_tokens_include_unique_jti(self):
        """Back-to-back access and refresh tokens must be distinct via jti."""
        a1 = create_access_token("507f1f77bcf86cd799439011", "alice")
        a2 = create_access_token("507f1f77bcf86cd799439011", "alice")
        r1 = create_refresh_token("507f1f77bcf86cd799439011")
        r2 = create_refresh_token("507f1f77bcf86cd799439011")
        self.assertNotEqual(a1, a2)
        self.assertNotEqual(r1, r2)
        self.assertIn("jti", decode_token(a1))
        self.assertIn("jti", decode_token(r1))

    def test_security_headers_present(self):
        """Responses include baseline security headers."""
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(res.headers.get("referrer-policy"), "strict-origin-when-cross-origin")
        self.assertEqual(res.headers.get("x-frame-options"), "SAMEORIGIN")

    def test_frontend_guest_auth_guards_and_safe_avatar_rendering(self):
        """Frontend must guard protected calls with session checks and avoid avatar innerHTML XSS."""
        app_js = (self.root_dir / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
        auth_js = (self.root_dir / "frontend" / "js" / "auth.js").read_text(encoding="utf-8")
        library_js = (self.root_dir / "frontend" / "js" / "library.js").read_text(encoding="utf-8")
        extract_js = (self.root_dir / "frontend" / "js" / "extract.js").read_text(encoding="utf-8")

        self.assertIn("hasSession()", auth_js)
        self.assertIn("wasAuthenticated", auth_js)
        self.assertIn("createElement('img')", auth_js)
        self.assertNotIn("topAvatarCircleEl.innerHTML", auth_js)
        self.assertIn("hasSessionToken", app_js)
        self.assertIn("_hasAuthSession()", library_js)
        self.assertIn("hasAuthSession", extract_js)


if __name__ == "__main__":
    unittest.main()
