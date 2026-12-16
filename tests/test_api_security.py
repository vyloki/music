"""
Wave Music - API Security & Auth Session Regression Tests
Verifies auth isolation (401 on protected routes), IDOR prevention, SSRF blocking,
input validation, JWT uniqueness, security headers, and guest-safe frontend guards.
"""

import json
import subprocess
import unittest
from pathlib import Path
from bson import ObjectId
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.database import get_db
from app.main import app
from app.models.user import UserProfileUpdate
from app.utils.cache import revoked_jti_cache
from app.utils.security import (
    ACCESS_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    rate_limiter,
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
        """Responses include baseline security headers and no-store on SPA & private auth routes."""
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(res.headers.get("referrer-policy"), "strict-origin-when-cross-origin")
        self.assertEqual(res.headers.get("x-frame-options"), "SAMEORIGIN")

        for path in ("/", "/api/auth/me", "/api/providers", "/api/pair/overview"):
            r = self.client.get(path)
            cc = (r.headers.get("cache-control") or "").lower()
            self.assertIn("no-store", cc, f"{path} missing no-store Cache-Control: {cc}")
            self.assertIn("no-cache", cc, f"{path} missing no-cache Cache-Control: {cc}")

    def test_frontend_guest_auth_guards_and_safe_avatar_rendering(self):
        """Frontend must guard protected calls with session checks and avoid avatar innerHTML XSS."""
        app_js = (self.root_dir / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
        auth_js = (self.root_dir / "frontend" / "js" / "auth.js").read_text(encoding="utf-8")
        library_js = (self.root_dir / "frontend" / "js" / "library.js").read_text(encoding="utf-8")
        extract_js = (self.root_dir / "frontend" / "js" / "extract.js").read_text(encoding="utf-8")
        index_html = (self.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")

        self.assertIn("hasSession()", auth_js)
        self.assertIn("wasAuthenticated", auth_js)
        self.assertIn("createElement('img')", auth_js)
        self.assertNotIn("topAvatarCircleEl.innerHTML", auth_js)
        self.assertIn("hasSessionToken", app_js)
        self.assertIn("_hasAuthSession()", library_js)
        self.assertIn("hasAuthSession", extract_js)
        self.assertIn("clearSensitiveInputs", auth_js)
        self.assertIn("pageshow", auth_js)
        self.assertIn("pagehide", auth_js)
        self.assertIn('id="register-form" class="auth-form hidden" autocomplete="off"', index_html)
        self.assertIn('id="register-password" autocomplete="new-password"', index_html)

    def test_frontend_registration_clears_credentials_across_bfcache_navigation(self):
        """After register/login, credentials must be wiped from DOM and stay hidden/empty on pageshow/pagehide/showAuthModal."""
        auth_js_path = str(self.root_dir / "frontend" / "js" / "auth.js")
        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const store = {};
const localStorage = {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
};
const sessionStorage = {
    store: {},
    getItem(k) { return Object.prototype.hasOwnProperty.call(this.store, k) ? this.store[k] : null; },
    setItem(k, v) { this.store[k] = String(v); },
    removeItem(k) { delete this.store[k]; },
};

function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
        add: (...cls) => cls.forEach((c) => set.add(c)),
        remove: (...cls) => cls.forEach((c) => set.delete(c)),
        contains: (c) => set.has(c),
    };
}

function makeEl(id, extra = {}) {
    return {
        id,
        value: '',
        defaultValue: '',
        textContent: '',
        disabled: false,
        classList: makeClassList(extra.hidden ? ['hidden'] : []),
        listeners: {},
        addEventListener(ev, fn) { this.listeners[ev] = fn; },
        reset() {
            if (Array.isArray(extra.inputs)) {
                extra.inputs.forEach((inpId) => {
                    if (elements[inpId]) elements[inpId].value = '';
                });
            }
        },
        setAttribute() {},
        querySelector: () => null,
        replaceChildren() {},
    };
}

const elements = {
    'auth-overlay': makeEl('auth-overlay', { hidden: false }),
    'login-form': makeEl('login-form', { hidden: true, inputs: ['login-email', 'login-password'] }),
    'register-form': makeEl('register-form', { hidden: false, inputs: ['register-username', 'register-email', 'register-password'] }),
    'provider-add-form': makeEl('provider-add-form', { inputs: ['provider-username-input', 'provider-secret-input'] }),
    'login-email': makeEl('login-email'),
    'login-password': makeEl('login-password'),
    'login-error': makeEl('login-error', { hidden: true }),
    'login-btn': makeEl('login-btn'),
    'register-username': makeEl('register-username'),
    'register-email': makeEl('register-email'),
    'register-password': makeEl('register-password'),
    'register-error': makeEl('register-error', { hidden: true }),
    'register-btn': makeEl('register-btn'),
    'provider-username-input': makeEl('provider-username-input'),
    'provider-secret-input': makeEl('provider-secret-input'),
    'show-register': makeEl('show-register'),
    'show-login': makeEl('show-login'),
    'btn-logout': makeEl('btn-logout'),
    'user-display-name': makeEl('user-display-name'),
    'top-user-initial': makeEl('top-user-initial'),
    'profile-dropdown': makeEl('profile-dropdown', { hidden: true }),
    'top-user-avatar': makeEl('top-user-avatar'),
};

const windowListeners = {};
const sandbox = {
    console,
    Date,
    Math,
    JSON,
    Boolean,
    String,
    Array,
    Object,
    Promise,
    Error,
    setTimeout: (fn) => { fn(); return 1; },
    clearTimeout: () => {},
    localStorage,
    sessionStorage,
    AppState: { user: null, isAuthenticated: false, currentPage: 'home' },
    API: {
        baseUrl: '',
        post: async (url, body) => ({
            access_token: 'tok_new_user',
            refresh_token: 'ref_new_user',
            user: { id: 'u1', username: body.username || 'alice', email: body.email, display_name: body.username || 'alice' },
        }),
        get: async () => ({ id: 'u1', username: 'alice', email: 'alice@example.com', display_name: 'alice' }),
    },
    showToast: () => {},
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    history: { replaceState() {} },
    location: { hash: '' },
    document: {
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        createElement: () => ({ id: '', textContent: '' }),
    },
    addEventListener: (ev, fn) => {
        windowListeners[ev] = windowListeners[ev] || [];
        windowListeners[ev].push(fn);
    },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

(async () => {
    sandbox.Auth.init();
    // Simulate user switching to Create Account and entering credentials
    elements['show-register'].listeners.click({ preventDefault() {} });
    elements['register-username'].value = 'secretuser';
    elements['register-email'].value = 'secretuser@example.com';
    elements['register-password'].value = 'SuperSecretPass123!';

    await sandbox.Auth.register();

    // Immediately after registration: overlay hidden, register form hidden & cleared, login form reset
    assert.strictEqual(elements['auth-overlay'].classList.contains('hidden'), true);
    assert.strictEqual(elements['register-form'].classList.contains('hidden'), true);
    assert.strictEqual(elements['login-form'].classList.contains('hidden'), false);
    assert.strictEqual(elements['register-username'].value, '');
    assert.strictEqual(elements['register-email'].value, '');
    assert.strictEqual(elements['register-password'].value, '');

    // Simulate browser/trackpad back/forward bfcache events (even if browser tried to repopulate form inputs)
    elements['register-username'].value = 'stale_browser_restore';
    elements['register-email'].value = 'stale@example.com';
    elements['register-password'].value = 'stale_pass';
    (windowListeners.pagehide || []).forEach((fn) => fn({ persisted: true }));
    (windowListeners.pageshow || []).forEach((fn) => fn({ persisted: true }));

    assert.strictEqual(elements['auth-overlay'].classList.contains('hidden'), true);
    assert.strictEqual(elements['register-form'].classList.contains('hidden'), true);
    assert.strictEqual(elements['register-username'].value, '');
    assert.strictEqual(elements['register-email'].value, '');
    assert.strictEqual(elements['register-password'].value, '');

    // Simulate logout -> must show clean login form, never populated register form
    sandbox.Auth.logout();
    assert.strictEqual(elements['auth-overlay'].classList.contains('hidden'), false);
    assert.strictEqual(elements['register-form'].classList.contains('hidden'), true);
    assert.strictEqual(elements['login-form'].classList.contains('hidden'), false);
    assert.strictEqual(elements['register-username'].value, '');
    assert.strictEqual(elements['register-email'].value, '');
    assert.strictEqual(elements['register-password'].value, '');
    console.log('AUTH_BFCACHE_SCRUB_OK');
})().catch((err) => {
    console.error(err);
    process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, auth_js_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("AUTH_BFCACHE_SCRUB_OK", proc.stdout)

    def test_password_visibility_toggles_and_auto_remask(self):
        """Password hide/unhide toggles must switch input type & ARIA state and auto-remask on form switch/reset."""
        auth_js_path = str(self.root_dir / "frontend" / "js" / "auth.js")
        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
        add: (...cls) => cls.forEach((c) => set.add(c)),
        remove: (...cls) => cls.forEach((c) => set.delete(c)),
        contains: (c) => set.has(c),
    };
}

function makeToggle(id, targetId) {
    const eye = { classList: makeClassList([]) };
    const eyeOff = { classList: makeClassList(['hidden']) };
    const attrs = { 'data-password-target': targetId, 'aria-pressed': 'false', 'aria-label': 'Show password' };
    return {
        id,
        dataset: { passwordTarget: targetId },
        attrs,
        eye,
        eyeOff,
        listeners: {},
        addEventListener(ev, fn) { this.listeners[ev] = fn; },
        setAttribute(k, v) { attrs[k] = String(v); },
        getAttribute(k) { return attrs[k]; },
        querySelector(sel) {
            if (sel === '.icon-eye') return eye;
            if (sel === '.icon-eye-off') return eyeOff;
            return null;
        },
    };
}

function makeInput(id, type = 'text') {
    return {
        id,
        type,
        value: '',
        defaultValue: '',
        focused: false,
        focus() { this.focused = true; },
        setSelectionRange() {},
    };
}

function makeForm(id, hidden = false) {
    return {
        id,
        classList: makeClassList(hidden ? ['hidden'] : []),
        listeners: {},
        addEventListener(ev, fn) { this.listeners[ev] = fn; },
        reset() {},
    };
}

const elements = {
    'auth-overlay': makeForm('auth-overlay', false),
    'login-form': makeForm('login-form', false),
    'register-form': makeForm('register-form', true),
    'provider-add-form': makeForm('provider-add-form', false),
    'login-email': makeInput('login-email', 'email'),
    'login-password': makeInput('login-password', 'password'),
    'toggle-login-password': makeToggle('toggle-login-password', 'login-password'),
    'login-error': makeForm('login-error', true),
    'login-btn': makeForm('login-btn', false),
    'register-username': makeInput('register-username', 'text'),
    'register-email': makeInput('register-email', 'email'),
    'register-password': makeInput('register-password', 'password'),
    'toggle-register-password': makeToggle('toggle-register-password', 'register-password'),
    'register-error': makeForm('register-error', true),
    'register-btn': makeForm('register-btn', false),
    'provider-username-input': makeInput('provider-username-input', 'text'),
    'provider-secret-input': makeInput('provider-secret-input', 'password'),
    'toggle-provider-secret': makeToggle('toggle-provider-secret', 'provider-secret-input'),
    'show-register': makeForm('show-register'),
    'show-login': makeForm('show-login'),
    'btn-logout': makeForm('btn-logout'),
};

const sandbox = {
    console, Date, Math, JSON, Boolean, String, Array, Object, Promise, Error,
    setTimeout: (fn) => { fn(); return 1; },
    clearTimeout: () => {},
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    AppState: { user: null, isAuthenticated: false, currentPage: 'home' },
    API: { baseUrl: '' },
    showToast: () => {},
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    document: {
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        createElement: () => ({ id: '', textContent: '' }),
    },
    addEventListener: () => {},
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

sandbox.Auth.init();

// 1. Toggle login password: hidden -> visible -> hidden
elements['login-password'].value = 'MyPass123';
elements['toggle-login-password'].listeners.click({ preventDefault() {} });
assert.strictEqual(elements['login-password'].type, 'text');
assert.strictEqual(elements['toggle-login-password'].attrs['aria-pressed'], 'true');
assert.strictEqual(elements['toggle-login-password'].attrs['aria-label'], 'Hide password');
assert.strictEqual(elements['toggle-login-password'].eye.classList.contains('hidden'), true);
assert.strictEqual(elements['toggle-login-password'].eyeOff.classList.contains('hidden'), false);

elements['toggle-login-password'].listeners.click({ preventDefault() {} });
assert.strictEqual(elements['login-password'].type, 'password');
assert.strictEqual(elements['toggle-login-password'].attrs['aria-pressed'], 'false');
assert.strictEqual(elements['toggle-login-password'].attrs['aria-label'], 'Show password');
assert.strictEqual(elements['toggle-login-password'].eye.classList.contains('hidden'), false);
assert.strictEqual(elements['toggle-login-password'].eyeOff.classList.contains('hidden'), true);

// 2. Switching to register form re-masks login password; register toggle works and re-masks on switch back
elements['toggle-login-password'].listeners.click({ preventDefault() {} });
assert.strictEqual(elements['login-password'].type, 'text');
elements['show-register'].listeners.click({ preventDefault() {} });
assert.strictEqual(elements['login-password'].type, 'password');

elements['register-password'].value = 'SecretReg456';
elements['toggle-register-password'].listeners.click({ preventDefault() {} });
assert.strictEqual(elements['register-password'].type, 'text');
assert.strictEqual(elements['toggle-register-password'].attrs['aria-pressed'], 'true');

elements['show-login'].listeners.click({ preventDefault() {} });
assert.strictEqual(elements['register-password'].type, 'password');
assert.strictEqual(elements['register-password'].value, '');
assert.strictEqual(elements['toggle-register-password'].attrs['aria-pressed'], 'false');

// 3. Provider secret toggle works and resets cleanly
elements['toggle-provider-secret'].listeners.click({ preventDefault() {} });
assert.strictEqual(elements['provider-secret-input'].type, 'text');
assert.strictEqual(elements['toggle-provider-secret'].attrs['aria-label'], 'Hide password or token');
sandbox.Auth.resetPasswordVisibility(['provider-secret-input']);
assert.strictEqual(elements['provider-secret-input'].type, 'password');
assert.strictEqual(elements['toggle-provider-secret'].attrs['aria-label'], 'Show password or token');

console.log('PASSWORD_TOGGLE_OK');
"""
        proc = subprocess.run(
            ["node", "-e", node_script, auth_js_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("PASSWORD_TOGGLE_OK", proc.stdout)

    def test_jwt_secret_never_uses_placeholder_default(self):
        """Settings must reject placeholder/empty JWT secrets and generate a strong ephemeral secret."""
        s1 = Settings(JWT_SECRET_KEY="change-this-secret-key")
        s2 = Settings(JWT_SECRET_KEY="")
        self.assertTrue(s1.jwt_secret_is_ephemeral)
        self.assertTrue(s2.jwt_secret_is_ephemeral)
        self.assertNotEqual(s1.jwt_secret_key, "change-this-secret-key")
        self.assertGreaterEqual(len(s1.jwt_secret_key), 32)
        self.assertNotEqual(s1.jwt_secret_key, s2.jwt_secret_key)
        self.assertNotEqual(settings.jwt_secret_key, "change-this-secret-key")

    def test_httponly_cookie_auth_access_token_revocation_and_rate_limiting(self):
        """Verify HttpOnly cookie login/refresh/logout, immediate access-token revocation on logout, and 429 rate limits."""
        user_oid = ObjectId("507f1f77bcf86cd799439099")
        user_doc = {
            "_id": user_oid,
            "username": "secuser",
            "email": "secuser@example.com",
            "password_hash": hash_password("StrongPass123!"),
            "display_name": "Sec User",
            "pair_code": "654321",
            "liked_tracks": [],
            "settings": {"theme": "sand", "quality": "high", "language_preference": []},
        }

        class _FakeUsers:
            async def find_one(self, query, projection=None):
                if query.get("_id") == user_oid or query.get("email") == "secuser@example.com":
                    out = dict(user_doc)
                    if projection and projection.get("password_hash") == 0:
                        out.pop("password_hash", None)
                    return out
                return None

        class _FakeRevoked:
            def __init__(self):
                self.docs = []

            async def find_one(self, query, projection=None):
                for d in self.docs:
                    if "$or" in query:
                        for c in query["$or"]:
                            if all(d.get(k) == v for k, v in c.items()):
                                return d
                    elif all(d.get(k) == v for k, v in query.items()):
                        return d
                return None

            async def update_one(self, query, update, upsert=False):
                doc = dict(update.get("$set") or {})
                self.docs.append(doc)

        class _FakeDB:
            def __init__(self):
                self.users = _FakeUsers()
                self.revoked_tokens = _FakeRevoked()

        fake_db = _FakeDB()
        rate_limiter.clear()
        revoked_jti_cache.clear()
        app.dependency_overrides[get_db] = lambda: fake_db
        try:
            with TestClient(app) as client:
                # 1. Login sets HttpOnly cookies and cookie_auth=True
                login_res = client.post(
                    "/api/auth/login",
                    json={"email": "secuser@example.com", "password": "StrongPass123!"},
                )
                self.assertEqual(login_res.status_code, 200)
                body = login_res.json()
                self.assertTrue(body.get("cookie_auth"))
                access_tok = body["access_token"]
                self.assertIn(ACCESS_COOKIE_NAME, client.cookies)
                self.assertIn(REFRESH_COOKIE_NAME, client.cookies)

                # 2. Cookie-authenticated /api/auth/me succeeds without Authorization header
                me_res = client.get("/api/auth/me")
                self.assertEqual(me_res.status_code, 200)
                self.assertEqual(me_res.json()["username"], "secuser")

                # 3. Cookie-authenticated /api/auth/refresh rotates tokens cleanly with empty body
                ref_res = client.post("/api/auth/refresh", json={})
                self.assertEqual(ref_res.status_code, 200)
                new_access_tok = ref_res.json()["access_token"]
                self.assertNotEqual(new_access_tok, access_tok)

                # 4. Logout revokes BOTH access token and refresh token and clears cookies
                out_res = client.post("/api/auth/logout", json={})
                self.assertEqual(out_res.status_code, 200)
                self.assertEqual(client.get("/api/auth/me").status_code, 401)
                self.assertEqual(
                    client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_access_tok}"}).status_code,
                    401,
                )

                # 5. Rate limiting triggers 429 after repeated failed logins
                rate_limiter.clear()
                for _ in range(10):
                    r = client.post(
                        "/api/auth/login",
                        json={"email": "secuser@example.com", "password": "WrongPassword!"},
                    )
                    self.assertEqual(r.status_code, 401)
                blocked = client.post(
                    "/api/auth/login",
                    json={"email": "secuser@example.com", "password": "WrongPassword!"},
                )
                self.assertEqual(blocked.status_code, 429)
        finally:
            app.dependency_overrides.pop(get_db, None)
            rate_limiter.clear()
            revoked_jti_cache.clear()

    def test_frontend_cookie_mode_avoids_localstorage_tokens_and_email(self):
        """When backend returns cookie_auth=true, web frontend must not store JWTs or email in localStorage."""
        auth_js_path = str(self.root_dir / "frontend" / "js" / "auth.js")
        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const store = {};
const localStorage = {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
};
const sandbox = {
    console, Date, Math, JSON, Boolean, String, Array, Object, Promise, Error,
    setTimeout: (fn) => 1, clearTimeout: () => {},
    localStorage,
    AppState: { user: null, isAuthenticated: false, currentPage: 'home' },
    API: { baseUrl: '', getHeaders: () => ({ 'Content-Type': 'application/json' }) },
    location: { protocol: 'https:', hash: '' },
    document: { getElementById: () => null, querySelector: () => null },
    addEventListener: () => {},
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

sandbox.Auth.saveSession({
    access_token: 'jwt_access_secret',
    refresh_token: 'jwt_refresh_secret',
    cookie_auth: true,
    user: { id: 'u1', username: 'alice', email: 'alice@private.com', display_name: 'Alice' },
});

assert.strictEqual(store.wave_access_token, undefined);
assert.strictEqual(store.wave_refresh_token, undefined);
assert.strictEqual(store.wave_session_active, '1');
assert.strictEqual(JSON.parse(store.wave_user).email, undefined);
assert.strictEqual(sandbox.Auth.hasSession(), true);
console.log('COOKIE_STORAGE_ISOLATION_OK');
"""
        proc = subprocess.run(
            ["node", "-e", node_script, auth_js_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("COOKIE_STORAGE_ISOLATION_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
