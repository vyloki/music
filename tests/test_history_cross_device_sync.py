"""
Regression tests for cross-browser / cross-device recently played & listening history sync.
Verifies:
1. Backend `/api/history*` returns 401 on expired/invalid Bearer tokens (allowing silent JWT refresh),
   while guest calls without Authorization still succeed with 200.
2. Backend `POST /api/history/batch` preserves chronological entry order (`entries[0]` newest)
   and `GET /api/history` sets `Cache-Control: no-store`.
3. Frontend (`app.js`, `auth.js`, `player.js`, `library.js`) executed in isolated Node.js VMs
   simulating Browser A and Browser B for the same login:
   - Browser A shows the exact same cloud order after Browser B plays new songs (no local-first override).
   - Reloading / `Auth.init()` does NOT re-upload user-scoped cache to `/api/history/batch`.
   - Guest plays in `wave_recently_played_guest` upload once on login and are cleared afterward.
   - Logging out / switching accounts never leaks User A's recently played into User B's UI or DB.
   - Clearing history on one browser causes the other browser to render empty state, not stale local cache.
"""

import json
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.routes import history as history_routes
from app.utils.security import create_access_token


ROOT_DIR = Path(__file__).resolve().parent.parent


class _FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)
        self._idx = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._idx >= len(self._docs):
            raise StopAsyncIteration
        item = self._docs[self._idx]
        self._idx += 1
        return item


class _FakeCollection:
    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        self.docs.append(dict(doc))

    async def insert_many(self, docs, ordered=False):
        for d in docs:
            self.docs.append(dict(d))

    async def update_one(self, filt, update, upsert=False):
        return None

    async def delete_many(self, filt):
        uid = filt.get("user_id")
        self.docs = [d for d in self.docs if d.get("user_id") != uid]

    async def find_one(self, filt, projection=None):
        return None

    def aggregate(self, pipeline):
        user_id = pipeline[0]["$match"]["user_id"]
        matching = [d for d in self.docs if d.get("user_id") == user_id]
        matching.sort(key=lambda d: d.get("played_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        seen = {}
        for d in matching:
            vid = d["video_id"]
            if vid not in seen:
                seen[vid] = {
                    "_id": vid,
                    "played_at": d.get("played_at"),
                    "title": d.get("title", ""),
                    "artist": d.get("artist", ""),
                    "thumbnail": d.get("thumbnail", ""),
                    "duration": d.get("duration", 0),
                    "movie": d.get("movie", ""),
                    "language": d.get("language", ""),
                    "subtitle": d.get("subtitle", ""),
                }
        grouped = sorted(
            seen.values(),
            key=lambda d: d.get("played_at") or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        limit = next((s["$limit"] for s in pipeline if "$limit" in s), 30)
        return _FakeCursor(grouped[:limit])


class _FakeUsersCollection:
    def __init__(self, user_doc):
        self.user_doc = user_doc

    async def find_one(self, filt, projection=None):
        if filt.get("_id") == self.user_doc["_id"]:
            return dict(self.user_doc)
        return None


class _FakeDB:
    def __init__(self, user_doc):
        self.users = _FakeUsersCollection(user_doc)
        self.listening_history = _FakeCollection()
        self.daily_tracking = _FakeCollection()


class TestBackendHistorySyncContracts(unittest.TestCase):
    def test_expired_or_invalid_token_returns_401_while_guest_succeeds(self):
        with TestClient(app) as client:
            # Guest request without Authorization still returns 200
            guest_get = client.get("/api/history")
            self.assertEqual(guest_get.status_code, 200)
            self.assertEqual(guest_get.json(), {"history": []})
            self.assertEqual(guest_get.headers.get("cache-control"), "no-store")

            guest_post = client.post(
                "/api/history",
                json={"video_id": "abc123", "title": "Test Song"},
            )
            self.assertEqual(guest_post.status_code, 200)

            # Expired/invalid Bearer token must return 401 so client triggers refreshToken()
            expired = create_access_token(
                str(ObjectId()),
                "alice",
                expires_delta=timedelta(minutes=-5),
            )
            auth_headers = {"Authorization": f"Bearer {expired}"}
            self.assertEqual(client.get("/api/history", headers=auth_headers).status_code, 401)
            self.assertEqual(
                client.post(
                    "/api/history",
                    json={"video_id": "abc123", "title": "Test Song"},
                    headers=auth_headers,
                ).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/history/batch",
                    json={"entries": [{"video_id": "abc123", "title": "Test Song"}]},
                    headers=auth_headers,
                ).status_code,
                401,
            )

    def test_batch_preserves_order_and_get_returns_no_store(self):
        user_oid = ObjectId()
        user_doc = {"_id": user_oid, "username": "alice", "email": "alice@example.com"}
        fake_db = _FakeDB(user_doc)
        token = create_access_token(str(user_oid), "alice")

        app.dependency_overrides[get_db] = lambda: fake_db
        try:
            with TestClient(app) as client:
                headers = {"Authorization": f"Bearer {token}"}
                res = client.post(
                    "/api/history/batch",
                    headers=headers,
                    json={
                        "entries": [
                            {"video_id": "newest_vid", "title": "Newest"},
                            {"video_id": "middle_vid", "title": "Middle"},
                            {"video_id": "oldest_vid", "title": "Oldest"},
                        ]
                    },
                )
                self.assertEqual(res.status_code, 200)

                hist = client.get("/api/history?limit=15", headers=headers)
                self.assertEqual(hist.status_code, 200)
                self.assertEqual(hist.headers.get("cache-control"), "no-store")
                vids = [item["video_id"] for item in hist.json()["history"]]
                self.assertEqual(vids, ["newest_vid", "middle_vid", "oldest_vid"])
        finally:
            app.dependency_overrides.pop(get_db, None)


class TestFrontendCrossBrowserRecentlyPlayedSync(unittest.TestCase):
    def test_two_browsers_same_login_and_account_switching_converge(self):
        app_js = (ROOT_DIR / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
        auth_js = (ROOT_DIR / "frontend" / "js" / "auth.js").read_text(encoding="utf-8")
        player_js = (ROOT_DIR / "frontend" / "js" / "player.js").read_text(encoding="utf-8")
        library_js = (ROOT_DIR / "frontend" / "js" / "library.js").read_text(encoding="utf-8")

        node_script = r"""
const vm = require('vm');
const fs = require('fs');
const assert = require('assert');

// Shared cloud backend state (MongoDB simulation)
const cloudHistoryByUser = {
    userA: [
        { video_id: 'song_a1', title: 'Song A1', artist: 'Artist A1', thumbnail: 't1.jpg', duration: 200, movie: '', language: '', subtitle: '', played_at: '2026-12-10T10:00:00Z' },
        { video_id: 'song_a2', title: 'Song A2', artist: 'Artist A2', thumbnail: 't2.jpg', duration: 210, movie: '', language: '', subtitle: '', played_at: '2026-12-10T09:00:00Z' },
    ],
    userB: [
        { video_id: 'song_b1', title: 'Song B1', artist: 'Artist B1', thumbnail: 'b1.jpg', duration: 180, movie: '', language: '', subtitle: '', played_at: '2026-12-10T08:00:00Z' },
    ],
};
const batchUploads = [];

function createBrowserEnv(name, initialStorage = {}) {
    const store = { ...initialStorage };
    const localStorage = {
        getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
        setItem: (k, v) => { store[k] = String(v); },
        removeItem: (k) => { delete store[k]; },
    };
    const sessionStorage = {
        getItem: () => null,
        setItem: () => {},
        removeItem: () => {},
    };

    const renderedCards = {};
    const elements = {
        'recent-scroll': { id: 'recent-scroll', innerHTML: '' },
        'library-content': { id: 'library-content', innerHTML: '', classList: { add() {}, remove() {} } },
        'auth-overlay': { id: 'auth-overlay', classList: { add() {}, remove() {} } },
        'login-email': { value: 'userA@example.com' },
        'login-password': { value: 'Secret123!' },
        'login-error': { textContent: '', classList: { add() {}, remove() {} } },
        'login-btn': { textContent: '', disabled: false },
        'profile-dropdown': { classList: { add() {}, remove() {} } },
        'top-user-avatar': { setAttribute() {}, querySelector: () => null },
        'user-display-name': { textContent: '' },
        'top-user-initial': { textContent: '' },
    };

    function currentUserFromToken() {
        const tok = localStorage.getItem('wave_access_token');
        if (!tok) return null;
        return tok.replace('tok_', '');
    }

    const sandbox = {
        console,
        Date,
        Math,
        Map,
        Set,
        JSON,
        Array,
        Object,
        String,
        Number,
        Boolean,
        Promise,
        Error,
        encodeURIComponent,
        decodeURIComponent,
        setTimeout: () => 1,
        clearTimeout: () => {},
        requestAnimationFrame: () => 1,
        cancelAnimationFrame: () => {},
        localStorage,
        sessionStorage,
        navigator: { userAgent: 'Chrome', platform: 'MacIntel', maxTouchPoints: 0 },
        location: { protocol: 'https:', hash: '' },
        document: {
            visibilityState: 'visible',
            documentElement: { setAttribute() {}, getAttribute() { return 'light'; }, style: { setProperty() {}, removeProperty() {} } },
            getElementById: (id) => elements[id] || null,
            querySelector: () => null,
            querySelectorAll: () => [],
            createElement: () => ({ className: '', textContent: '', style: {}, appendChild() {}, remove() {} }),
            addEventListener: () => {},
            body: { appendChild: () => {} },
        },
        confirm: () => true,
        lucide: undefined,
        fetch: async (url, options = {}) => {
            const method = (options.method || 'GET').toUpperCase();
            const authHeader = (options.headers && options.headers.Authorization) || '';
            const uid = authHeader.replace('Bearer tok_', '');

            if (url === '/api/auth/login' && method === 'POST') {
                const body = JSON.parse(options.body || '{}');
                const loginUid = body.email === 'userB@example.com' ? 'userB' : 'userA';
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        access_token: 'tok_' + loginUid,
                        refresh_token: 'ref_' + loginUid,
                        user: { id: loginUid, username: loginUid, display_name: loginUid },
                    }),
                };
            }
            if (url.startsWith('/api/history?')) {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ history: (cloudHistoryByUser[uid] || []).slice() }),
                };
            }
            if (url === '/api/history/batch' && method === 'POST') {
                const body = JSON.parse(options.body || '{}');
                batchUploads.push({ browser: name, uid, entries: body.entries });
                if (uid) {
                    const existing = cloudHistoryByUser[uid] || [];
                    const additions = body.entries.map((e, i) => ({
                        ...e,
                        played_at: new Date(Date.now() - i).toISOString(),
                    }));
                    const seen = new Set();
                    cloudHistoryByUser[uid] = [...additions, ...existing].filter(t => {
                        if (seen.has(t.video_id)) return false;
                        seen.add(t.video_id);
                        return true;
                    });
                }
                return { ok: true, status: 200, json: async () => ({ status: 'recorded', count: body.entries.length }) };
            }
            if (url === '/api/history' && method === 'POST') {
                const body = JSON.parse(options.body || '{}');
                if (uid) {
                    const existing = (cloudHistoryByUser[uid] || []).filter(t => t.video_id !== body.video_id);
                    cloudHistoryByUser[uid] = [{ ...body, played_at: new Date().toISOString() }, ...existing];
                }
                return { ok: true, status: 200, json: async () => ({ status: 'recorded' }) };
            }
            if (url === '/api/history' && method === 'DELETE') {
                if (uid) cloudHistoryByUser[uid] = [];
                return { ok: true, status: 200, json: async () => ({ message: 'History cleared' }) };
            }
            if (url === '/api/auth/me') {
                return { ok: true, status: 200, json: async () => ({ id: uid, username: uid, display_name: uid }) };
            }
            if (url === '/api/playlists') {
                return { ok: true, status: 200, json: async () => ({ playlists: [] }) };
            }
            return { ok: true, status: 200, json: async () => ({}) };
        },
        matchMedia: () => ({ matches: false }),
    };
    sandbox.window = sandbox;
    sandbox.addEventListener = () => {};
    vm.createContext(sandbox);

    // Load app.js, auth.js, player.js, library.js in exact browser order
    for (const file of process.argv.slice(1)) {
        vm.runInContext(fs.readFileSync(file, 'utf8'), sandbox);
    }
    vm.runInContext('this.API = API; this.AppState = AppState;', sandbox);

    // Stub renderTrackCards after app.js defines it so we capture rendered order cleanly
    sandbox.renderTrackCards = (tracks, containerId) => {
        renderedCards[containerId] = Array.from(tracks || [], t => t.video_id);
    };
    sandbox.getTrackMetadata = (t) => ({
        title: t.track_name || t.title || '',
        movie: t.movie || '',
        language: t.language || '',
        artist: t.artist || '',
        subtitle: t.subtitle || '',
    });

    return { sandbox, store, renderedCards, elements };
}

(async () => {
    // 1. Browser A already has stale local userA history + a legacy unscoped wave_recently_played key
    const browserA = createBrowserEnv('BrowserA', {
        wave_access_token: 'tok_userA',
        wave_refresh_token: 'ref_userA',
        wave_user: JSON.stringify({ id: 'userA', username: 'userA', display_name: 'userA' }),
        wave_recently_played: JSON.stringify([{ video_id: 'legacy_stale', title: 'Legacy Stale' }]),
        wave_recently_played_userA: JSON.stringify([
            { video_id: 'song_a2', title: 'Song A2' },
            { video_id: 'song_a1', title: 'Song A1' },
        ]),
    });

    // Browser B is freshly logged into userA and plays a brand-new song_new1
    const browserB = createBrowserEnv('BrowserB', {
        wave_access_token: 'tok_userA',
        wave_refresh_token: 'ref_userA',
        wave_user: JSON.stringify({ id: 'userA', username: 'userA', display_name: 'userA' }),
    });

    browserB.sandbox.Auth.init();
    await browserB.sandbox.loadHomeRecentlyPlayed(true);
    assert.deepStrictEqual(browserB.renderedCards['recent-scroll'], ['song_a1', 'song_a2']);

    // Simulate Browser B playing song_new1 (records to cloud + local)
    await browserB.sandbox.API.post('/api/history', { video_id: 'song_new1', title: 'New Song 1', artist: 'Artist' });
    browserB.sandbox.addRecentlyPlayedOptimistic({ video_id: 'song_new1', title: 'New Song 1', artist: 'Artist' });
    assert.deepStrictEqual(browserB.renderedCards['recent-scroll'], ['song_new1', 'song_a1', 'song_a2']);

    // Now Browser A initializes (page load / refresh).
    // Crucially:
    // - Browser A must NOT upload its stale wave_recently_played_userA or legacy wave_recently_played to /api/history/batch!
    // - Browser A must display ['song_new1', 'song_a1', 'song_a2'] (matching Browser B!), NOT local-first ['song_a2', 'song_a1', 'song_new1']!
    browserA.sandbox.Auth.init();
    await browserA.sandbox.loadHomeRecentlyPlayed(true);
    assert.strictEqual(batchUploads.length, 0, 'Reloading logged-in Browser A must NOT batch-upload cached history');
    assert.deepStrictEqual(
        browserA.renderedCards['recent-scroll'],
        browserB.renderedCards['recent-scroll'],
        'Browser A and Browser B must show the exact same recently played list for userA'
    );

    // 2. Also verify Library History tab matches Browser B
    await browserA.sandbox.Library.renderHistoryTab(browserA.elements['library-content']);
    assert.deepStrictEqual(
        browserA.sandbox.Library.historyTracks.map(t => t.video_id),
        ['song_new1', 'song_a1', 'song_a2']
    );

    // 3. Test guest play -> login uploads guest tracks once and removes wave_recently_played_guest
    const browserC = createBrowserEnv('BrowserC');
    browserC.sandbox.addRecentlyPlayedOptimistic({ video_id: 'guest_song', title: 'Guest Song', artist: 'Guest' });
    assert.ok(browserC.store['wave_recently_played_guest']);
    browserC.elements['login-email'].value = 'userB@example.com';
    await browserC.sandbox.Auth.login();
    assert.strictEqual(batchUploads.length, 1);
    assert.strictEqual(batchUploads[0].uid, 'userB');
    assert.deepStrictEqual(batchUploads[0].entries.map(e => e.video_id), ['guest_song']);
    assert.strictEqual(browserC.store['wave_recently_played_guest'], undefined);
    assert.deepStrictEqual(browserC.renderedCards['recent-scroll'], ['guest_song', 'song_b1']);

    // 4. Test logout + login as userA on Browser C does NOT leak userB's songs
    browserC.sandbox.Auth.logout();
    assert.ok(browserC.elements['recent-scroll'].innerHTML.includes('Play a song to see it here'));
    browserC.elements['login-email'].value = 'userA@example.com';
    await browserC.sandbox.Auth.login();
    assert.deepStrictEqual(browserC.renderedCards['recent-scroll'], ['song_new1', 'song_a1', 'song_a2']);

    // 5. Test clearing history on Browser B reflects as empty on Browser A (not resurrected from localStorage)
    await browserB.sandbox.Library.clearHistory();
    await browserA.sandbox.loadHomeRecentlyPlayed(true);
    assert.ok(browserA.elements['recent-scroll'].innerHTML.includes('Play a song to see it here'));
    await browserA.sandbox.Library.renderHistoryTab(browserA.elements['library-content']);
    assert.deepStrictEqual(Array.from(browserA.sandbox.Library.historyTracks), []);

    console.log('CROSS_BROWSER_HISTORY_SYNC_OK');
})().catch((err) => {
    console.error(err);
    process.exit(1);
});
"""

        proc = subprocess.run(
            [
                "node",
                "-e",
                node_script,
                str(ROOT_DIR / "frontend" / "js" / "app.js"),
                str(ROOT_DIR / "frontend" / "js" / "auth.js"),
                str(ROOT_DIR / "frontend" / "js" / "player.js"),
                str(ROOT_DIR / "frontend" / "js" / "library.js"),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("CROSS_BROWSER_HISTORY_SYNC_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
