"""
Regression tests for the per-user Lyrics Fonts dropdown feature:
- Backend UserProfileUpdate validation for lyrics_font and lyrics_favorite_fonts
- Backend per-user persistence and isolation across different users via /api/auth/profile
- Frontend HTML, CSS, and JS integration (top-right dropdown, search, favourite heart pins,
  CSS variable application to current/future lyrics, and strict user-scoped storage isolation).
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from bson import ObjectId
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.models.user import UserProfileUpdate
from app.utils.security import get_current_user


class _InMemoryUsersCollection:
    def __init__(self, users_by_id):
        self.users_by_id = users_by_id

    async def find_one_and_update(self, query, update, return_document=None):
        oid = query.get("_id")
        doc = self.users_by_id.get(str(oid))
        if not doc:
            return None
        set_ops = update.get("$set", {})
        for key, val in set_ops.items():
            if key.startswith("settings."):
                subkey = key.split(".", 1)[1]
                if not isinstance(doc.get("settings"), dict):
                    doc["settings"] = {}
                doc["settings"][subkey] = val
            else:
                doc[key] = val
        return dict(doc)


class TestLyricsFonts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root_dir = Path(__file__).resolve().parent.parent
        cls.index_html = (cls.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        cls.player_css = (cls.root_dir / "frontend" / "css" / "player.css").read_text(encoding="utf-8")
        cls.lyrics_js = (cls.root_dir / "frontend" / "js" / "lyrics.js").read_text(encoding="utf-8")
        cls.auth_js = (cls.root_dir / "frontend" / "js" / "auth.js").read_text(encoding="utf-8")
        cls.player_js = (cls.root_dir / "frontend" / "js" / "player.js").read_text(encoding="utf-8")

    def test_profile_update_validates_lyrics_font_settings(self):
        """UserProfileUpdate accepts valid font IDs & deduplicated favorites, and rejects unsafe values."""
        valid = UserProfileUpdate(
            settings={
                "lyrics_font": "playfair-display",
                "lyrics_favorite_fonts": ["caveat", "lora", "caveat"],
                "unknown_key": "ignored",
            }
        )
        self.assertEqual(
            valid.settings,
            {
                "lyrics_font": "playfair-display",
                "lyrics_favorite_fonts": ["caveat", "lora"],
            },
        )

        with self.assertRaises(Exception):
            UserProfileUpdate(settings={"lyrics_font": "Arial; background:url(javascript:alert(1))"})

        with self.assertRaises(Exception):
            UserProfileUpdate(settings={"lyrics_favorite_fonts": "not-a-list"})

        with self.assertRaises(Exception):
            UserProfileUpdate(settings={"lyrics_favorite_fonts": ["<script>"]})

    def test_backend_per_user_font_and_favorite_isolation(self):
        """Updating lyrics_font and lyrics_favorite_fonts for User A must never affect User B."""
        user_a_id = ObjectId("507f1f77bcf86cd799439011")
        user_b_id = ObjectId("507f1f77bcf86cd799439022")

        users_store = {
            str(user_a_id): {
                "_id": user_a_id,
                "username": "alice",
                "email": "alice@example.com",
                "display_name": "Alice",
                "settings": {"theme": "sand", "quality": "high", "language_preference": []},
                "liked_tracks": [],
            },
            str(user_b_id): {
                "_id": user_b_id,
                "username": "bob",
                "email": "bob@example.com",
                "display_name": "Bob",
                "settings": {"theme": "sand", "quality": "high", "language_preference": []},
                "liked_tracks": [],
            },
        }
        mock_db = MagicMock()
        mock_db.users = _InMemoryUsersCollection(users_store)

        active_user_id = str(user_a_id)

        async def _fake_current_user():
            return users_store[active_user_id]

        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = _fake_current_user
        try:
            with TestClient(app) as client:
                # User A selects Playfair Display and favourites Caveat + Lora
                res_a = client.put(
                    "/api/auth/profile",
                    json={
                        "settings": {
                            "lyrics_font": "playfair-display",
                            "lyrics_favorite_fonts": ["caveat", "lora"],
                        }
                    },
                )
                self.assertEqual(res_a.status_code, 200)
                self.assertEqual(res_a.json()["settings"]["lyrics_font"], "playfair-display")
                self.assertEqual(res_a.json()["settings"]["lyrics_favorite_fonts"], ["caveat", "lora"])

                # Switch to User B: User B must NOT see User A's font or favourites
                active_user_id = str(user_b_id)
                me_b = client.get("/api/auth/me")
                self.assertEqual(me_b.status_code, 200)
                self.assertNotIn("lyrics_font", me_b.json()["settings"])
                self.assertNotIn("lyrics_favorite_fonts", me_b.json()["settings"])

                # User B selects JetBrains Mono and favourites Space Mono
                res_b = client.put(
                    "/api/auth/profile",
                    json={
                        "settings": {
                            "lyrics_font": "jetbrains-mono",
                            "lyrics_favorite_fonts": ["space-mono"],
                        }
                    },
                )
                self.assertEqual(res_b.status_code, 200)
                self.assertEqual(res_b.json()["settings"]["lyrics_font"], "jetbrains-mono")
                self.assertEqual(res_b.json()["settings"]["lyrics_favorite_fonts"], ["space-mono"])

                # Verify User A's preferences remained untouched
                active_user_id = str(user_a_id)
                me_a = client.get("/api/auth/me")
                self.assertEqual(me_a.status_code, 200)
                self.assertEqual(me_a.json()["settings"]["lyrics_font"], "playfair-display")
                self.assertEqual(me_a.json()["settings"]["lyrics_favorite_fonts"], ["caveat", "lora"])
        finally:
            app.dependency_overrides.clear()

    def test_frontend_markup_and_css_bindings(self):
        """Verify top-right Lyrics Fonts dropdown markup, search bar, and CSS custom property usage."""
        required_ids = [
            "lyrics-fonts-wrapper",
            "btn-lyrics-fonts",
            "lyrics-fonts-dropdown",
            "lyrics-fonts-search",
            "lyrics-fonts-list",
        ]
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', self.index_html, f"Missing element #{dom_id}")

        self.assertIn("Lyrics Fonts", self.index_html)
        self.assertIn("var(--lyrics-font-family, var(--font-heading))", self.player_css)
        self.assertIn(".lyrics-fonts-dropdown", self.player_css)
        self.assertIn(".lyrics-font-like-btn.liked", self.player_css)
        self.assertIn("syncWithCurrentUser", self.auth_js)
        self.assertIn("closeFontDropdown", self.player_js)

    def test_frontend_js_font_dropdown_behavior_and_user_isolation(self):
        """Execute lyrics.js font logic under Node.js to verify search, favourites-on-top, and user isolation."""
        if not shutil.which("node"):
            self.skipTest("node runtime unavailable")

        script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const store = {};
const elements = {};
function makeEl(id) {
    return {
        id,
        value: '',
        innerHTML: '',
        title: '',
        classList: {
            _set: new Set(id === 'lyrics-fonts-dropdown' ? ['hidden'] : []),
            add(c) { this._set.add(c); },
            remove(c) { this._set.delete(c); },
            toggle(c, force) {
                if (force === undefined) {
                    if (this._set.has(c)) this._set.delete(c);
                    else this._set.add(c);
                } else if (force) this._set.add(c);
                else this._set.delete(c);
            },
            contains(c) { return this._set.has(c); }
        },
        style: {
            props: {},
            setProperty(k, v) { this.props[k] = v; },
            getPropertyValue(k) { return this.props[k] || ''; }
        },
        attrs: {},
        setAttribute(k, v) { this.attrs[k] = String(v); },
        getAttribute(k) { return this.attrs[k]; },
        addEventListener() {},
        contains() { return false; },
        focus() {}
    };
}
['lyrics-overlay', 'lyrics-content', 'btn-lyrics-fonts', 'lyrics-fonts-dropdown', 'lyrics-fonts-wrapper', 'lyrics-fonts-search', 'lyrics-fonts-list'].forEach(id => {
    elements[id] = makeEl(id);
});

const sandbox = {
    window: { innerWidth: 1280 },
    document: {
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        addEventListener: () => {}
    },
    localStorage: {
        getItem: (k) => (k in store ? store[k] : null),
        setItem: (k, v) => { store[k] = String(v); },
        removeItem: (k) => { delete store[k]; }
    },
    AppState: { isAuthenticated: false, user: null },
    Auth: { hasSession: () => Boolean(sandbox.AppState.isAuthenticated && sandbox.AppState.user) },
    API: { put: async (_url, body) => ({ ...sandbox.AppState.user, settings: { ...sandbox.AppState.user.settings, ...body.settings } }) },
    escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;'),
    setTimeout,
    clearTimeout,
    console
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync('frontend/js/lyrics.js', 'utf8'), sandbox);

const Lyrics = sandbox.window.Lyrics;

// 1. User A logs in
sandbox.AppState.isAuthenticated = true;
sandbox.AppState.user = { id: 'user_a', settings: {} };
Lyrics.init();
assert.strictEqual(Lyrics.selectedFontId, 'default');
assert.deepStrictEqual(Array.from(Lyrics.favoriteFontIds), []);

// 2. User A likes Caveat & Lora, and selects Playfair Display
Lyrics.toggleFavoriteFont('caveat');
Lyrics.toggleFavoriteFont('lora');
Lyrics.selectFont('playfair-display');
assert.strictEqual(Lyrics.selectedFontId, 'playfair-display');
assert.ok(elements['lyrics-overlay'].style.getPropertyValue('--lyrics-font-family').includes('Playfair Display'));

// Favourites must appear at top of rendered list before All Fonts
const htmlA = elements['lyrics-fonts-list'].innerHTML;
assert.ok(htmlA.indexOf('Favourites') !== -1);
assert.ok(htmlA.indexOf('All Fonts') !== -1);
assert.ok(htmlA.indexOf('Favourites') < htmlA.indexOf('All Fonts'));
assert.ok(htmlA.indexOf('data-font-id="lora"') < htmlA.indexOf('All Fonts'));
assert.ok(htmlA.indexOf('data-font-id="caveat"') < htmlA.indexOf('All Fonts'));

// 3. Search filters fonts cleanly
Lyrics.fontSearchQuery = 'mono';
Lyrics.renderFontDropdown();
const htmlSearch = elements['lyrics-fonts-list'].innerHTML;
assert.ok(htmlSearch.includes('JetBrains Mono'));
assert.ok(htmlSearch.includes('Space Mono'));
assert.ok(!htmlSearch.includes('Playfair Display'));
Lyrics.fontSearchQuery = '';

// 4. Switch to User B: must NOT inherit User A's font or favourites
sandbox.AppState.user = { id: 'user_b', settings: {} };
Lyrics.syncWithCurrentUser();
assert.strictEqual(Lyrics.selectedFontId, 'default');
assert.deepStrictEqual(Array.from(Lyrics.favoriteFontIds), []);
assert.strictEqual(elements['lyrics-overlay'].style.getPropertyValue('--lyrics-font-family'), 'var(--font-heading)');
const htmlB = elements['lyrics-fonts-list'].innerHTML;
assert.ok(!htmlB.includes('Favourites'));

// 5. Switch back to User A: User A's font & favourites are preserved
sandbox.AppState.user = { id: 'user_a', settings: { lyrics_font: 'playfair-display', lyrics_favorite_fonts: ['lora', 'caveat'] } };
Lyrics.syncWithCurrentUser();
assert.strictEqual(Lyrics.selectedFontId, 'playfair-display');
assert.deepStrictEqual(Array.from(Lyrics.favoriteFontIds), ['lora', 'caveat']);
assert.ok(elements['lyrics-overlay'].style.getPropertyValue('--lyrics-font-family').includes('Playfair Display'));
"""
        proc = subprocess.run(
            ["node", "-e", script],
            cwd=str(self.root_dir),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")


if __name__ == "__main__":
    unittest.main()
