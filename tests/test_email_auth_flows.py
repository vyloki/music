"""
Wave Music - Email Templates, Account Confirmation OTP & Forgot Password Tests
Verifies Wave-themed HTML/text email rendering, XSS escaping, async SMTP dispatch,
registration OTP confirmation flow, forgot/reset password flow, and frontend markup.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi.testclient import TestClient

from app.config import settings
from app.database import get_db
from app.main import app
from app.services.email_service import (
    _build_email_message,
    mask_email,
    render_password_reset_otp_email,
    render_verification_otp_email,
)
from app.utils.security import hash_password, rate_limiter


class _FakeUsersCollection:
    def __init__(self, initial=None):
        self.docs = list(initial or [])

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if "_id" in query and doc.get("_id") != query["_id"]:
                continue
            if "email" in query and doc.get("email") != query["email"]:
                continue
            if "username" in query and doc.get("username") != query["username"]:
                continue
            if "pair_code" in query and doc.get("pair_code") != query["pair_code"]:
                continue
            out = dict(doc)
            if projection and projection.get("password_hash") == 0:
                out.pop("password_hash", None)
            return out
        return None

    async def insert_one(self, doc):
        new_doc = dict(doc)
        new_doc["_id"] = new_doc.get("_id") or ObjectId()
        self.docs.append(new_doc)

        class _Result:
            inserted_id = new_doc["_id"]

        return _Result()

    async def update_one(self, query, update):
        for doc in self.docs:
            if "_id" in query and doc.get("_id") != query["_id"]:
                continue
            if "$set" in update:
                doc.update(update["$set"])
            return


class _FakeEmailOtpsCollection:
    def __init__(self):
        self.docs = []

    def _matches(self, doc, query):
        for k, v in query.items():
            if doc.get(k) != v:
                return False
        return True

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    async def update_one(self, query, update, upsert=False):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])
                if "$inc" in update:
                    for k, inc in update["$inc"].items():
                        doc[k] = doc.get(k, 0) + inc
                return
        if upsert:
            new_doc = dict(query)
            new_doc["_id"] = ObjectId()
            if "$set" in update:
                new_doc.update(update["$set"])
            self.docs.append(new_doc)

    async def find_one_and_update(self, query, update, return_document=None):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$inc" in update:
                    for k, inc in update["$inc"].items():
                        doc[k] = doc.get(k, 0) + inc
                return dict(doc)
        return None

    async def find_one_and_delete(self, query):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                return dict(self.docs.pop(idx))
        return None

    async def delete_one(self, query):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                self.docs.pop(idx)
                return


class _FakeDB:
    def __init__(self, users=None):
        self.users = _FakeUsersCollection(users)
        self.email_otps = _FakeEmailOtpsCollection()


class TestEmailTemplatesAndAuthFlows(unittest.TestCase):
    def setUp(self):
        rate_limiter.clear()

    def tearDown(self):
        rate_limiter.clear()
        app.dependency_overrides.pop(get_db, None)

    def test_email_templates_match_wave_theme_and_escape_html(self):
        """Templates render Slice Pink Wave theme, dark mode rules, text fallback, and escape untrusted names."""
        subject, html_body, text_body = render_verification_otp_email(
            recipient_email="listener@example.com",
            otp_code="482910",
            recipient_name="<script>alert(1)</script>",
            expires_minutes=10,
        )
        self.assertIn("482910", subject)
        self.assertIn("482910", html_body)
        self.assertIn("482910", text_body)
        self.assertIn("#ff2e93", html_body)
        self.assertIn("#e11d89", html_body)
        self.assertIn("#fff9fc", html_body)
        self.assertIn("prefers-color-scheme: dark", html_body)
        self.assertIn("Account Confirmation", html_body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_body)
        self.assertNotIn("<script>alert(1)</script>", html_body)

        reset_subj, reset_html, reset_text = render_password_reset_otp_email(
            recipient_email="listener@example.com",
            otp_code="931044",
            recipient_name="Loki",
            expires_minutes=15,
            reset_url="https://wave.example.com/#reset?code=931044",
        )
        self.assertEqual(reset_subj, "Reset your Wave password")
        self.assertIn("931044", reset_html)
        self.assertIn("931044", reset_text)
        self.assertIn("Password Reset", reset_html)
        self.assertIn("Open Reset Password", reset_html)
        self.assertIn("https://wave.example.com/#reset?code=931044", reset_text)

    def test_build_email_message_multipart_and_mask_email(self):
        """EmailMessage builds multipart/alternative with plain + html parts and privacy-safe email masking."""
        self.assertEqual(mask_email("vyloki2008@gmail.com"), "vy****@gmail.com")
        self.assertEqual(mask_email("ab@example.com"), "a*@example.com")
        with patch.object(settings, "email_address", "sender@example.com"), \
             patch.object(settings, "email_from_name", "Wave"):
            msg = _build_email_message(
                to_email="user@example.com",
                subject="Test Subject",
                html_body="<p>Hello</p>",
                text_body="Hello",
            )
            self.assertEqual(msg["To"], "user@example.com")
            self.assertIn("Wave <sender@example.com>", msg["From"])
            payloads = msg.get_payload()
            self.assertEqual(len(payloads), 2)
            self.assertEqual(payloads[0].get_content_type(), "text/plain")
            self.assertEqual(payloads[1].get_content_type(), "text/html")

    def test_registration_email_otp_send_verify_and_attempt_limit(self):
        """Full registration OTP flow: send OTP, reject wrong OTP, enforce max attempts, verify & create account."""
        fake_db = _FakeDB()
        app.dependency_overrides[get_db] = lambda: fake_db
        sent_otps = []

        async def _fake_send_verify(recipient_email, otp_code, recipient_name=None, expires_minutes=None):
            sent_otps.append((recipient_email, otp_code, recipient_name))

        with patch.object(settings, "email_address", "sender@example.com"), \
             patch.object(settings, "email_password", "app_password_test"), \
             patch("app.routes.auth.send_verification_otp_email", new=AsyncMock(side_effect=_fake_send_verify)):
            with TestClient(app) as client:
                # 1. Request OTP
                res = client.post(
                    "/api/auth/register/send-otp",
                    json={
                        "username": "wave_new_user",
                        "email": "NewListener@Example.com",
                        "password": "StrongPassword123!",
                    },
                )
                self.assertEqual(res.status_code, 200)
                body = res.json()
                self.assertTrue(body["otp_required"])
                self.assertEqual(body["email"], "newlistener@example.com")
                self.assertEqual(len(sent_otps), 1)
                otp_code = sent_otps[0][1]
                self.assertRegex(otp_code, r"^\d{6}$")

                # Ensure plaintext OTP is not stored in MongoDB
                stored = fake_db.email_otps.docs[0]
                self.assertNotIn("otp_code", stored)
                self.assertNotEqual(stored["otp_hash"], otp_code)

                # 2. Wrong OTP is rejected and increments attempts
                bad_otp = "000000" if otp_code != "000000" else "999999"
                bad_res = client.post(
                    "/api/auth/register/verify-otp",
                    json={"email": "newlistener@example.com", "otp_code": bad_otp},
                )
                self.assertEqual(bad_res.status_code, 400)
                self.assertEqual(fake_db.email_otps.docs[0]["attempts"], 1)

                # 3. Direct /api/auth/register without OTP is blocked when email verification is configured
                bypass_res = client.post(
                    "/api/auth/register",
                    json={
                        "username": "bypass_user",
                        "email": "bypass@example.com",
                        "password": "StrongPassword123!",
                    },
                )
                self.assertEqual(bypass_res.status_code, 400)

                # 4. Correct OTP verifies email, creates account, sets cookies, and deletes OTP
                ok_res = client.post(
                    "/api/auth/register/verify-otp",
                    json={"email": "newlistener@example.com", "otp_code": otp_code},
                )
                self.assertEqual(ok_res.status_code, 201)
                token_data = ok_res.json()
                self.assertIn("access_token", token_data)
                self.assertEqual(token_data["user"]["username"], "wave_new_user")
                self.assertEqual(len(fake_db.email_otps.docs), 0)
                self.assertTrue(fake_db.users.docs[0]["email_verified"])

                # 5. Replaying same OTP fails
                replay_res = client.post(
                    "/api/auth/register/verify-otp",
                    json={"email": "newlistener@example.com", "otp_code": otp_code},
                )
                self.assertEqual(replay_res.status_code, 400)

    def test_forgot_and_reset_password_flow(self):
        """Forgot password prevents enumeration, sends OTP for existing user, and updates password cleanly."""
        user_doc = {
            "_id": ObjectId("507f1f77bcf86cd799439088"),
            "username": "resetuser",
            "email": "resetuser@example.com",
            "password_hash": hash_password("OldPassword123!"),
            "display_name": "Reset User",
            "pair_code": "123456",
            "liked_tracks": [],
            "settings": {"theme": "sand", "quality": "high", "language_preference": []},
        }
        fake_db = _FakeDB(users=[user_doc])
        app.dependency_overrides[get_db] = lambda: fake_db
        sent_resets = []

        async def _fake_send_reset(recipient_email, otp_code, recipient_name=None, expires_minutes=None, reset_url=None):
            sent_resets.append((recipient_email, otp_code, recipient_name))

        with patch.object(settings, "email_address", "sender@example.com"), \
             patch.object(settings, "email_password", "app_password_test"), \
             patch("app.routes.auth.send_password_reset_otp_email", new=AsyncMock(side_effect=_fake_send_reset)):
            with TestClient(app) as client:
                # 1. Unknown email still returns 200 generic message without sending email
                unknown_res = client.post(
                    "/api/auth/forgot-password",
                    json={"email": "nobody@example.com"},
                )
                self.assertEqual(unknown_res.status_code, 200)
                self.assertEqual(len(sent_resets), 0)

                # 2. Known email triggers OTP email
                known_res = client.post(
                    "/api/auth/forgot-password",
                    json={"email": "ResetUser@Example.com"},
                )
                self.assertEqual(known_res.status_code, 200)
                self.assertEqual(len(sent_resets), 1)
                reset_otp = sent_resets[0][1]

                # 3. Reset password with OTP
                reset_res = client.post(
                    "/api/auth/reset-password",
                    json={
                        "email": "resetuser@example.com",
                        "otp_code": reset_otp,
                        "new_password": "NewStrongPassword456!",
                    },
                )
                self.assertEqual(reset_res.status_code, 200)
                self.assertEqual(len(fake_db.email_otps.docs), 0)

                # 4. Old password fails, new password succeeds
                old_login = client.post(
                    "/api/auth/login",
                    json={"email": "resetuser@example.com", "password": "OldPassword123!"},
                )
                self.assertEqual(old_login.status_code, 401)

                new_login = client.post(
                    "/api/auth/login",
                    json={"email": "resetuser@example.com", "password": "NewStrongPassword456!"},
                )
                self.assertEqual(new_login.status_code, 200)
                self.assertIn("access_token", new_login.json())

    def test_expired_otp_is_rejected(self):
        """Expired OTP documents are rejected and purged."""
        fake_db = _FakeDB()
        app.dependency_overrides[get_db] = lambda: fake_db
        with patch.object(settings, "email_address", "sender@example.com"), \
             patch.object(settings, "email_password", "app_password_test"), \
             patch("app.routes.auth.send_verification_otp_email", new=AsyncMock()):
            with TestClient(app) as client:
                client.post(
                    "/api/auth/register/send-otp",
                    json={
                        "username": "exp_user",
                        "email": "exp@example.com",
                        "password": "StrongPassword123!",
                    },
                )
                fake_db.email_otps.docs[0]["expires_at"] = datetime.now(timezone.utc) - timedelta(minutes=1)
                res = client.post(
                    "/api/auth/register/verify-otp",
                    json={"email": "exp@example.com", "otp_code": "123456"},
                )
                self.assertEqual(res.status_code, 400)
                self.assertIn("expired", res.json()["detail"].lower())

    def test_frontend_otp_and_forgot_password_markup(self):
        """Verify frontend HTML/JS wires OTP confirmation, forgot password, and reset password forms."""
        root_dir = Path(__file__).resolve().parent.parent
        index_html = (root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        auth_js = (root_dir / "frontend" / "js" / "auth.js").read_text(encoding="utf-8")

        for dom_id in (
            "show-forgot-password",
            "register-otp-form",
            "register-otp-code",
            "register-otp-btn",
            "resend-register-otp-btn",
            "forgot-password-form",
            "forgot-email",
            "forgot-submit-btn",
            "reset-password-form",
            "reset-otp-code",
            "reset-new-password",
            "toggle-reset-password",
            "reset-submit-btn",
        ):
            self.assertIn(f'id="{dom_id}"', index_html)

        self.assertIn("/api/auth/register/send-otp", auth_js)
        self.assertIn("/api/auth/register/verify-otp", auth_js)
        self.assertIn("/api/auth/forgot-password", auth_js)
        self.assertIn("/api/auth/reset-password", auth_js)


if __name__ == "__main__":
    unittest.main()
