"""
Comprehensive tests for the Wave Pair Listening feature:
- Pure-Python ISO QR SVG generation
- Unique 6-digit Pair ID creation & backfill
- Pair request validation, notifications, accept/decline bidirectional linking
- QR code automatic pairing
- WebSocket online/offline presence & sorted pairs list
- Pair Mode invite (Join/Decline), synced playback state, Receiver remote commands
  (play/pause/next/previous), Sender role swap request/accept/decline, and Exit
- Frontend DOM, CSS, and JS integration checks
"""

import asyncio
import copy
import json
import re
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.services.pair_service import pair_hub
from app.utils.qr import generate_qr_matrix, generate_qr_svg
from app.utils.security import create_access_token, get_current_user


class _InMemoryCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, field, direction=1):
        reverse = direction == -1
        self._docs.sort(key=lambda d: str(d.get(field) or ""), reverse=reverse)
        return self

    async def to_list(self, length=100):
        return [copy.deepcopy(d) for d in self._docs[:length]]


def _match_query(doc, query):
    for key, val in query.items():
        if key == "$or":
            if not any(_match_query(doc, clause) for clause in val):
                return False
            continue
        doc_val = doc.get(key)
        if isinstance(val, dict):
            if "$in" in val:
                if doc_val not in val["$in"]:
                    return False
            elif "$exists" in val:
                exists = key in doc
                if exists != bool(val["$exists"]):
                    return False
        else:
            if doc_val != val:
                return False
    return True


class _InMemoryCollection:
    def __init__(self, initial=None):
        self.docs = list(initial or [])

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if _match_query(doc, query):
                return self._project(doc, projection)
        return None

    def find(self, query, projection=None):
        matched = [self._project(doc, projection) for doc in self.docs if _match_query(doc, query)]
        return _InMemoryCursor(matched)

    async def insert_one(self, doc):
        new_doc = copy.deepcopy(doc)
        if "_id" not in new_doc:
            new_doc["_id"] = ObjectId()
        self.docs.append(new_doc)

        class _Res:
            inserted_id = new_doc["_id"]

        return _Res()

    async def update_one(self, query, update, upsert=False):
        for doc in self.docs:
            if _match_query(doc, query):
                self._apply_update(doc, update)
                return
        if upsert:
            new_doc = {}
            self._apply_update(new_doc, update)
            self.docs.append(new_doc)

    async def find_one_and_update(self, query, update, return_document=None):
        for doc in self.docs:
            if _match_query(doc, query):
                self._apply_update(doc, update)
                return copy.deepcopy(doc)
        return None

    async def find_one_and_delete(self, query):
        for idx, doc in enumerate(self.docs):
            if _match_query(doc, query):
                return copy.deepcopy(self.docs.pop(idx))
        return None

    async def delete_many(self, query):
        self.docs = [d for d in self.docs if not _match_query(d, query)]

    def _apply_update(self, doc, update):
        for k, v in (update.get("$set") or {}).items():
            doc[k] = v
        for k, v in (update.get("$addToSet") or {}).items():
            arr = doc.setdefault(k, [])
            if v not in arr:
                arr.append(v)

    def _project(self, doc, projection):
        out = copy.deepcopy(doc)
        if not projection:
            return out
        includes = {k for k, v in projection.items() if v}
        excludes = {k for k, v in projection.items() if not v}
        if includes:
            filtered = {"_id": out["_id"]}
            for k in includes:
                if k in out:
                    filtered[k] = out[k]
            return filtered
        for k in excludes:
            out.pop(k, None)
        return out


class _FakeDB:
    def __init__(self, users_list):
        self.users = _InMemoryCollection(users_list)
        self.pair_requests = _InMemoryCollection([])


class TestPairFeature(unittest.TestCase):
    def setUp(self):
        pair_hub.reset()
        self.user_a_id = ObjectId("507f1f77bcf86cd799439101")
        self.user_b_id = ObjectId("507f1f77bcf86cd799439102")
        self.user_c_id = ObjectId("507f1f77bcf86cd799439103")
        self.fake_db = _FakeDB([
            {
                "_id": self.user_a_id,
                "username": "alice",
                "email": "alice@example.com",
                "display_name": "Alice",
                "pair_code": "111222",
                "pairs": [],
                "settings": {"theme": "sand", "quality": "high", "language_preference": []},
                "liked_tracks": [],
            },
            {
                "_id": self.user_b_id,
                "username": "bob",
                "email": "bob@example.com",
                "display_name": "Bob",
                "pair_code": "333444",
                "pairs": [],
                "settings": {"theme": "sand", "quality": "high", "language_preference": []},
                "liked_tracks": [],
            },
            {
                "_id": self.user_c_id,
                "username": "charlie",
                "email": "charlie@example.com",
                "display_name": "Charlie",
                "pair_code": "555666",
                "pairs": [],
                "settings": {"theme": "sand", "quality": "high", "language_preference": []},
                "liked_tracks": [],
            },
        ])
        self.active_user_id = str(self.user_a_id)

    def tearDown(self):
        app.dependency_overrides.clear()
        pair_hub.reset()

    def _override_auth_and_db(self):
        async def _fake_user():
            u = await self.fake_db.users.find_one({"_id": ObjectId(self.active_user_id)})
            u["_id"] = str(u["_id"])
            return u

        app.dependency_overrides[get_db] = lambda: self.fake_db
        app.dependency_overrides[get_current_user] = _fake_user

    def test_qr_generator_outputs_valid_matrix_and_svg(self):
        matrix = generate_qr_matrix("http://localhost:8000/#pair-scan?code=111222")
        size = len(matrix)
        self.assertGreaterEqual(size, 21)
        self.assertTrue(all(len(row) == size for row in matrix))
        # Top-left 7x7 finder outer ring check
        self.assertEqual(matrix[0][:7], [1, 1, 1, 1, 1, 1, 1])
        self.assertEqual(matrix[6][:7], [1, 1, 1, 1, 1, 1, 1])
        self.assertEqual(matrix[3][3], 1)

        svg = generate_qr_svg("http://localhost:8000/#pair-scan?code=111222", size_px=152)
        self.assertTrue(svg.startswith("<svg "))
        self.assertIn("</svg>", svg)
        self.assertIn("<rect ", svg)

    def test_pair_request_notifications_accept_and_decline(self):
        self._override_auth_and_db()
        with TestClient(app) as client:
            # 1. Invalid or missing 6-digit code
            res_bad = client.post("/api/pair/request", json={"pair_code": "12ab"})
            self.assertEqual(res_bad.status_code, 400)

            res_missing = client.post("/api/pair/request", json={"pair_code": "999999"})
            self.assertEqual(res_missing.status_code, 404)

            res_self = client.post("/api/pair/request", json={"pair_code": "111222"})
            self.assertEqual(res_self.status_code, 400)

            # 2. Alice sends request to Bob (333444) and Charlie (555666)
            res_ab = client.post("/api/pair/request", json={"pair_code": "333444"})
            self.assertEqual(res_ab.status_code, 200)
            self.assertFalse(res_ab.json()["auto_connected"])

            res_ac = client.post("/api/pair/request", json={"pair_code": "555666"})
            self.assertEqual(res_ac.status_code, 200)

            # 3. Bob checks notifications -> sees Alice's request -> Accepts
            self.active_user_id = str(self.user_b_id)
            notifs_b = client.get("/api/pair/notifications").json()
            self.assertEqual(len(notifs_b["pair_requests"]), 1)
            req_id_ab = notifs_b["pair_requests"][0]["id"]
            self.assertEqual(notifs_b["pair_requests"][0]["from_user"]["pair_code"], "111222")

            accept_res = client.post(f"/api/pair/notifications/{req_id_ab}/respond", json={"accept": True})
            self.assertEqual(accept_res.status_code, 200)
            self.assertTrue(accept_res.json()["accepted"])

            # Notification disappeared for Bob & both added to pairs list
            self.assertEqual(client.get("/api/pair/notifications").json()["pair_requests"], [])
            overview_b = client.get("/api/pair/overview").json()
            self.assertEqual([p["username"] for p in overview_b["pairs"]], ["alice"])

            self.active_user_id = str(self.user_a_id)
            overview_a = client.get("/api/pair/overview").json()
            self.assertEqual([p["username"] for p in overview_a["pairs"]], ["bob"])

            # 4. Charlie declines Alice's request -> notification disappears & not added
            self.active_user_id = str(self.user_c_id)
            notifs_c = client.get("/api/pair/notifications").json()
            self.assertEqual(len(notifs_c["pair_requests"]), 1)
            req_id_ac = notifs_c["pair_requests"][0]["id"]

            decline_res = client.post(f"/api/pair/notifications/{req_id_ac}/respond", json={"accept": False})
            self.assertEqual(decline_res.status_code, 200)
            self.assertFalse(decline_res.json()["accepted"])
            self.assertEqual(client.get("/api/pair/notifications").json()["pair_requests"], [])
            self.assertEqual(client.get("/api/pair/overview").json()["pairs"], [])

    def test_qr_auto_connect_adds_both_users_immediately(self):
        self._override_auth_and_db()
        with TestClient(app) as client:
            res = client.post("/api/pair/qr-connect", json={"pair_code": "555666"})
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.json()["ok"])
            self.assertEqual(res.json()["friend"]["username"], "charlie")

            overview_a = client.get("/api/pair/overview").json()
            self.assertEqual([p["username"] for p in overview_a["pairs"]], ["charlie"])

            self.active_user_id = str(self.user_c_id)
            overview_c = client.get("/api/pair/overview").json()
            self.assertEqual([p["username"] for p in overview_c["pairs"]], ["alice"])

    def test_websocket_presence_sorting_pair_mode_sync_and_role_swap(self):
        self._override_auth_and_db()
        # Pre-link Alice <-> Bob and Alice <-> Charlie
        asyncio.run(self.fake_db.users.update_one({"_id": self.user_a_id}, {"$addToSet": {"pairs": str(self.user_b_id)}}))
        asyncio.run(self.fake_db.users.update_one({"_id": self.user_a_id}, {"$addToSet": {"pairs": str(self.user_c_id)}}))
        asyncio.run(self.fake_db.users.update_one({"_id": self.user_b_id}, {"$addToSet": {"pairs": str(self.user_a_id)}}))
        asyncio.run(self.fake_db.users.update_one({"_id": self.user_c_id}, {"$addToSet": {"pairs": str(self.user_a_id)}}))

        token_a = create_access_token(str(self.user_a_id), "alice")
        token_c = create_access_token(str(self.user_c_id), "charlie")

        with TestClient(app) as client:
            # Query-string ?token= must be rejected so JWTs never leak into URLs
            with self.assertRaises(Exception):
                with client.websocket_connect(f"/api/pair/ws?token={token_a}") as rejected_ws:
                    rejected_ws.receive_json()

            with client.websocket_connect("/api/pair/ws") as ws_a:
                    ws_a.send_json({"type": "auth", "token": token_a})
                    ready_a = ws_a.receive_json()
                    self.assertEqual(ready_a["type"], "pair_ws_ready")

                    # Connect Charlie (online) using first-frame auth, while Bob remains offline
                    with client.websocket_connect("/api/pair/ws") as ws_c:
                        ws_c.send_json({"type": "auth", "token": token_c})
                        ready_c = ws_c.receive_json()
                        self.assertEqual(ready_c["type"], "pair_ws_ready")

                        # Alice receives pair_presence online for Charlie
                        pres = ws_a.receive_json()
                        self.assertEqual(pres["type"], "pair_presence")
                        self.assertEqual(pres["user_id"], str(self.user_c_id))
                        self.assertTrue(pres["online"])

                        # Alice's overview puts online Charlie at top, offline Bob below
                        self.active_user_id = str(self.user_a_id)
                        overview_a = client.get("/api/pair/overview").json()
                        self.assertEqual([p["username"] for p in overview_a["pairs"]], ["charlie", "bob"])
                        self.assertTrue(overview_a["pairs"][0]["online"])
                        self.assertFalse(overview_a["pairs"][1]["online"])

                        # Cannot invite offline Bob
                        offline_inv = client.post("/api/pair/mode/invite", json={"target_user_id": str(self.user_b_id)})
                        self.assertEqual(offline_inv.status_code, 409)

                        # Alice invites online Charlie to Pair Mode
                        inv_res = client.post("/api/pair/mode/invite", json={"target_user_id": str(self.user_c_id)})
                        self.assertEqual(inv_res.status_code, 200)
                        invite_id = inv_res.json()["invite"]["invite_id"]

                        ws_inv = ws_c.receive_json()
                        self.assertEqual(ws_inv["type"], "pair_mode_invite")

                        # Charlie sees Pair Mode invite in notifications above pair_requests
                        self.active_user_id = str(self.user_c_id)
                        notifs_c = client.get("/api/pair/notifications").json()
                        self.assertEqual(len(notifs_c["pair_mode_invites"]), 1)

                        # Charlie joins Pair Mode -> Charlie is receiver, Alice is sender
                        join_res = client.post(f"/api/pair/mode/invites/{invite_id}/respond", json={"accept": True})
                        self.assertEqual(join_res.status_code, 200)
                        self.assertTrue(join_res.json()["joined"])
                        self.assertEqual(join_res.json()["session"]["role"], "receiver")

                        msg_a = ws_a.receive_json()
                        msg_c = ws_c.receive_json()
                        self.assertEqual(msg_a["type"], "pair_session_started")
                        self.assertEqual(msg_a["session"]["role"], "sender")
                        self.assertEqual(msg_c["type"], "pair_session_started")
                        self.assertEqual(msg_c["session"]["role"], "receiver")

                        # Alice syncs a track -> Charlie receives exact track
                        self.active_user_id = str(self.user_a_id)
                        sync_res = client.post("/api/pair/session/sync", json={
                            "track": {"video_id": "dQw4w9WgXcQ", "title": "Bindaas", "artist": "Anirudh", "duration": 250},
                            "is_playing": True,
                            "position": 12.5,
                        })
                        self.assertEqual(sync_res.status_code, 200)
                        sync_msg = ws_c.receive_json()
                        self.assertEqual(sync_msg["type"], "pair_sync_state")
                        self.assertEqual(sync_msg["session"]["current_track"]["title"], "Bindaas")
                        self.assertTrue(sync_msg["session"]["is_playing"])

                        # Receiver Charlie sends remote commands: toggle_play, next, previous
                        self.active_user_id = str(self.user_c_id)
                        for cmd in ("toggle_play", "next", "previous"):
                            cmd_res = client.post("/api/pair/session/command", json={"command": cmd})
                            self.assertEqual(cmd_res.status_code, 200)
                            fwd = ws_a.receive_json()
                            self.assertEqual(fwd["type"], "pair_remote_command")
                            self.assertEqual(fwd["command"], cmd)

                        # Receiver Charlie requests Sender role -> Sender Alice accepts -> positions swap!
                        swap_req = client.post("/api/pair/session/swap-request")
                        self.assertEqual(swap_req.status_code, 200)
                        swap_ws = ws_a.receive_json()
                        self.assertEqual(swap_ws["type"], "pair_swap_request")

                        self.active_user_id = str(self.user_a_id)
                        swap_acc = client.post("/api/pair/session/swap-respond", json={"accept": True})
                        self.assertEqual(swap_acc.status_code, 200)
                        self.assertTrue(swap_acc.json()["swapped"])

                        swapped_a = ws_a.receive_json()
                        swapped_c = ws_c.receive_json()
                        self.assertEqual(swapped_a["type"], "pair_role_swapped")
                        self.assertEqual(swapped_a["session"]["role"], "receiver")
                        self.assertEqual(swapped_c["type"], "pair_role_swapped")
                        self.assertEqual(swapped_c["session"]["role"], "sender")

                        # Receiver Alice exits Pair Mode -> both leave session
                        leave_res = client.post("/api/pair/session/leave")
                        self.assertEqual(leave_res.status_code, 200)
                        ended_c = ws_c.receive_json()
                        self.assertEqual(ended_c["type"], "pair_session_ended")

    def test_pair_clock_calibration_buffering_and_transit_compensation(self):
        self._override_auth_and_db()
        asyncio.run(self.fake_db.users.update_one({"_id": self.user_a_id}, {"$addToSet": {"pairs": str(self.user_b_id)}}))
        asyncio.run(self.fake_db.users.update_one({"_id": self.user_b_id}, {"$addToSet": {"pairs": str(self.user_a_id)}}))

        token_a = create_access_token(str(self.user_a_id), "alice")
        token_b = create_access_token(str(self.user_b_id), "bob")

        with TestClient(app) as client:
            with client.websocket_connect("/api/pair/ws") as ws_a, client.websocket_connect("/api/pair/ws") as ws_b:
                ws_a.send_json({"type": "auth", "token": token_a})
                ws_b.send_json({"type": "auth", "token": token_b})
                self.assertEqual(ws_a.receive_json()["type"], "pair_ws_ready")
                self.assertEqual(ws_b.receive_json()["type"], "pair_ws_ready")
                self.assertEqual(ws_a.receive_json()["type"], "pair_presence")

                # Ping echoes client timestamps + server_time for NTP-style RTT/offset calibration
                ws_b.send_json({"type": "ping", "client_ts": 1000.25, "client_perf": 420.5})
                pong = ws_b.receive_json()
                self.assertEqual(pong["type"], "pong")
                self.assertEqual(pong["client_ts"], 1000.25)
                self.assertEqual(pong["client_perf"], 420.5)
                self.assertIsInstance(pong["server_time"], float)

                # Start Pair Mode session (Alice=sender, Bob=receiver)
                self.active_user_id = str(self.user_a_id)
                inv = client.post("/api/pair/mode/invite", json={"target_user_id": str(self.user_b_id)}).json()
                invite_id = inv["invite"]["invite_id"]
                self.assertEqual(ws_b.receive_json()["type"], "pair_mode_invite")

                self.active_user_id = str(self.user_b_id)
                join = client.post(f"/api/pair/mode/invites/{invite_id}/respond", json={"accept": True}).json()
                self.assertTrue(join["joined"])
                self.assertEqual(ws_a.receive_json()["type"], "pair_session_started")
                self.assertEqual(ws_b.receive_json()["type"], "pair_session_started")

                # 1. Sender sends buffering pre-load state -> position must stay frozen at 0 while buffering
                ws_a.send_json({
                    "type": "sync_state",
                    "payload": {
                        "track": {"video_id": "dQw4w9WgXcQ", "title": "Track 1", "duration": 200},
                        "next_track": {"video_id": "9bZkp7q19f0", "title": "Next Track", "duration": 250},
                        "is_playing": True,  # Backend clamps to False while is_buffering=True
                        "is_buffering": True,
                        "position": 0.0,
                        "sent_at": time.time() - 0.5,
                    },
                })
                buf_msg = ws_b.receive_json()
                self.assertEqual(buf_msg["type"], "pair_sync_state")
                self.assertTrue(buf_msg["session"]["is_buffering"])
                self.assertFalse(buf_msg["session"]["is_playing"])
                self.assertEqual(buf_msg["session"]["position"], 0.0)
                self.assertEqual(buf_msg["session"]["sync_seq"], 1)
                self.assertEqual(buf_msg["session"]["next_track"]["video_id"], "9bZkp7q19f0")

                # 2. Sender starts playing -> sent_at transit lag (0.4s ago) is compensated into position
                ws_a.send_json({
                    "type": "sync_state",
                    "payload": {
                        "track": {"video_id": "dQw4w9WgXcQ", "title": "Track 1", "duration": 200},
                        "is_playing": True,
                        "is_buffering": False,
                        "position": 10.0,
                        "sent_at": time.time() - 0.4,
                    },
                })
                play_msg = ws_b.receive_json()
                self.assertEqual(play_msg["type"], "pair_sync_state")
                self.assertFalse(play_msg["session"]["is_buffering"])
                self.assertTrue(play_msg["session"]["is_playing"])
                self.assertEqual(play_msg["session"]["sync_seq"], 2)
                self.assertGreaterEqual(play_msg["session"]["position"], 10.35)
                self.assertLess(play_msg["session"]["position"], 11.5)

    def test_frontend_pair_sync_pll_and_clock_calibration_logic(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        root = Path(__file__).resolve().parent.parent
        pair_js_path = root / "frontend" / "js" / "pair.js"
        script = f"""
const assert = require('assert');
let nowPerf = 10000;
global.performance = {{ now: () => nowPerf }};
global.window = {{}};
global.document = {{
  getElementById: () => null,
  addEventListener: () => {{}},
  querySelectorAll: () => [],
}};
global.Player = {{
  activeEngine: 'audio',
  currentTrack: {{ video_id: 'abc123', duration: 200 }},
  isPlaying: true,
  audio: {{
    paused: false,
    seeking: false,
    readyState: 4,
    currentTime: 10.0,
    duration: 200,
    playbackRate: 1.0,
    preservesPitch: true,
    buffered: {{
      length: 1,
      start: () => 0,
      end: () => 25,
    }},
  }},
}};
require({json.dumps(str(pair_js_path))});
const pm = global.window.PairManager;

// 1. Minimum-RTT sample selection for server clock offset
pm._clockSamples = [];
pm._serverPerfOffsetMs = null;
nowPerf = 10200;
pm._handleClockPong({{ client_perf: 10000, server_time: 5000.0 }}); // RTT = 200ms
nowPerf = 10540;
pm._handleClockPong({{ client_perf: 10500, server_time: 5000.5 }}); // RTT = 40ms (best)
assert.strictEqual(pm._rttMs, 40);
assert.ok(Math.abs(pm._serverPerfOffsetMs - ((5000.52 * 1000) - 10540)) < 1e-6);

// 2. Live expected target position advances with server clock when playing, freezes when buffering
pm.activeSession = {{ session_id: 'ps_1', role: 'receiver' }};
const serverNow = pm._getServerNowSeconds();
pm._syncTarget = {{
  sessionId: 'ps_1',
  syncSeq: 5,
  trackId: 'abc123',
  track: {{ video_id: 'abc123', duration: 200 }},
  isPlaying: true,
  isBuffering: false,
  basePosition: 10.0,
  anchorServerTime: serverNow - 1.0,
}};
assert.ok(Math.abs(pm._getExpectedTargetPosition() - 11.0) < 0.01);

// 3. Buffered snap when drift > 0.35s and target is in buffered range
global.Player.audio.currentTime = 10.0;
pm._reconcileReceiverDrift(false);
assert.ok(Math.abs(global.Player.audio.currentTime - 11.0) < 0.01);
assert.strictEqual(global.Player.audio.playbackRate, 1.0);

// 4. Smooth playbackRate PLL when drift is small (0.2s behind) without hard-seeking
global.Player.audio.currentTime = 10.8;
pm._reconcileReceiverDrift(false);
assert.strictEqual(global.Player.audio.currentTime, 10.8);
assert.ok(global.Player.audio.playbackRate > 1.0 && global.Player.audio.playbackRate <= 1.18);

// 5. Locked at 1.0x when within 50ms
global.Player.audio.currentTime = 10.98;
pm._reconcileReceiverDrift(false);
assert.strictEqual(global.Player.audio.playbackRate, 1.0);

// 6. Buffering freezes expected position and resets playbackRate
pm._syncTarget.isBuffering = true;
pm._syncTarget.isPlaying = false;
pm._syncTarget.basePosition = 12.0;
assert.strictEqual(pm._getExpectedTargetPosition(), 12.0);
pm._reconcileReceiverDrift(false);
assert.strictEqual(global.Player.audio.playbackRate, 1.0);
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"Node sync check failed:\n{proc.stderr}\n{proc.stdout}")

    def test_frontend_pair_ui_elements_and_placement(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
        pair_js = (root / "frontend" / "js" / "pair.js").read_text(encoding="utf-8")

        # Pair button inside .lyrics-header-actions right next to Lyrics Fonts
        header_actions_block = html.split('class="lyrics-header-actions"')[1].split("</div>\n        </div>")[0]
        self.assertIn('id="btn-pair-open"', header_actions_block)
        self.assertIn('id="btn-lyrics-fonts"', header_actions_block)
        self.assertLess(header_actions_block.index('id="btn-pair-open"'), header_actions_block.index('id="btn-lyrics-fonts"'))

        # Right-side Pair drawer with + toggle, friends list, 6-digit user ID, QR code, and input
        self.assertIn('id="pair-drawer"', html)
        self.assertIn('id="btn-pair-add-toggle"', html)
        self.assertIn('id="pair-friends-list"', html)
        self.assertIn('id="pair-my-code"', html)
        self.assertIn('id="pair-identity-scroll"', html)
        self.assertIn('id="pair-my-qr-container"', html)
        self.assertIn('id="pair-code-input"', html)

        # Separate Pairs card and Your 6-Digit Pair ID card with visible internal scrollbars
        index_css = (root / "frontend" / "css" / "index.css").read_text(encoding="utf-8")
        friends_section_css = index_css.split(".pair-friends-section {", 1)[1].split("}", 1)[0]
        self.assertIn("background: var(--card-surface);", friends_section_css)
        self.assertIn("border: 1px solid var(--border-subtle);", friends_section_css)
        self.assertIn("overflow: hidden;", friends_section_css)
        identity_scroll_css = index_css.split(".pair-identity-scroll {", 1)[1].split("}", 1)[0]
        self.assertIn("overflow-y: auto;", identity_scroll_css)
        self.assertIn(".pair-friends-list::-webkit-scrollbar", index_css)
        self.assertIn(".pair-identity-scroll::-webkit-scrollbar", index_css)

        # Profile dropdown has Pair Mode invite option above Notifications and Pair Listening item
        dropdown_block = html.split('id="profile-dropdown"')[1].split('id="btn-dropdown-theme"')[0]
        self.assertIn('id="btn-dropdown-pair-invite"', dropdown_block)
        self.assertIn('id="btn-dropdown-notifications"', dropdown_block)
        self.assertIn('id="btn-dropdown-pair"', dropdown_block)
        self.assertLess(
            dropdown_block.index('id="btn-dropdown-pair-invite"'),
            dropdown_block.index('id="btn-dropdown-notifications"'),
        )

        # Notifications modal shows Pair Mode invites above Pair Requests
        notif_block = html.split('id="notifications-modal-body"')[1].split('id="notif-empty-state"')[0]
        self.assertLess(
            notif_block.index('id="notif-pair-mode-section"'),
            notif_block.index('id="notif-pair-requests-section"'),
        )

        # Receiver Mode screen has only current song info, prev/play/next, Sender, and Exit
        rx_block = html.split('id="pair-receiver-overlay"')[1].split('id="toast-container"')[0]
        for required_id in (
            'id="btn-pair-request-sender"',
            'id="btn-pair-exit-receiver"',
            'id="btn-pair-rx-prev"',
            'id="btn-pair-rx-play"',
            'id="btn-pair-rx-next"',
        ):
            self.assertIn(required_id, rx_block)

        self.assertIn("PairManager.init", (root / "frontend" / "js" / "app.js").read_text(encoding="utf-8"))
        self.assertIn("window.PairManager = PairManager", pair_js)


if __name__ == "__main__":
    unittest.main()
