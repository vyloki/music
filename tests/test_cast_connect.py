"""
Unit & Integration Tests for Wave Cast & Connect (Chromecast, DLNA, Wave TV Receiver).
"""

import struct
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.utils.security import get_current_user
from app.services.cast_service import (
    GoogleCastClient,
    _encode_dns_name,
    _parse_mdns_response,
    _validate_cast_lan_host,
    send_googlecast_command,
)


def _build_mock_googlecast_mdns_packet() -> bytes:
    """Build a synthetic mDNS response advertising GoogleTV3904._googlecast._tcp.local."""
    instance = "GoogleTV3904._googlecast._tcp.local"
    host = "googletv3904.local"

    header = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 3)

    # Answer: PTR _googlecast._tcp.local -> GoogleTV3904._googlecast._tcp.local
    ptr_rdata = _encode_dns_name(instance)
    ptr_rr = _encode_dns_name("_googlecast._tcp.local") + struct.pack(">HHIH", 12, 1, 120, len(ptr_rdata)) + ptr_rdata

    # Additional 1: SRV -> port 8009, googletv3904.local
    srv_rdata = struct.pack(">HHH", 0, 0, 8009) + _encode_dns_name(host)
    srv_rr = _encode_dns_name(instance) + struct.pack(">HHIH", 33, 1, 120, len(srv_rdata)) + srv_rdata

    # Additional 2: TXT -> fn=GoogleTV3904, md=Google TV Streamer, id=abc12345
    txt_items = [b"fn=GoogleTV3904", b"md=Google TV Streamer", b"id=abc12345"]
    txt_rdata = b"".join(bytes([len(x)]) + x for x in txt_items)
    txt_rr = _encode_dns_name(instance) + struct.pack(">HHIH", 16, 1, 120, len(txt_rdata)) + txt_rdata

    # Additional 3: A -> 192.168.1.42
    a_rdata = bytes([192, 168, 1, 42])
    a_rr = _encode_dns_name(host) + struct.pack(">HHIH", 1, 1, 120, 4) + a_rdata

    return header + ptr_rr + srv_rr + txt_rr + a_rr


class TestCastAndConnect(unittest.TestCase):
    def test_mdns_googlecast_packet_parser(self):
        """Verify pure-Python mDNS parser extracts GoogleTV3904 name, model, port, and IP."""
        packet = _build_mock_googlecast_mdns_packet()
        records = {"ptrs": set(), "srvs": {}, "txts": {}, "addrs": {}}
        _parse_mdns_response(packet, records)

        inst_key = "googletv3904._googlecast._tcp.local"
        self.assertIn("GoogleTV3904._googlecast._tcp.local", records["ptrs"])
        self.assertEqual(records["srvs"][inst_key]["port"], 8009)
        self.assertEqual(records["txts"][inst_key]["fn"], "GoogleTV3904")
        self.assertEqual(records["addrs"]["googletv3904.local"], "192.168.1.42")

    def test_cast_info_and_tv_route(self):
        """Verify /api/cast/info (auth), /tv receiver page, and CORS OPTIONS on /api/stream/{id}."""
        with TestClient(app) as client:
            unauth_info = client.get("/api/cast/info")
            self.assertEqual(unauth_info.status_code, 401)

            app.dependency_overrides[get_current_user] = lambda: {"_id": "507f1f77bcf86cd799439011", "username": "alice"}
            try:
                info_res = client.get("/api/cast/info")
                self.assertEqual(info_res.status_code, 200)
                info = info_res.json()
                self.assertIn("lan_ip", info)
                self.assertIn("stream_origin", info)
            finally:
                app.dependency_overrides.pop(get_current_user, None)

            tv_res = client.get("/tv")
            self.assertEqual(tv_res.status_code, 200)
            self.assertIn("Wave TV", tv_res.text)

            opt_res = client.options("/api/stream/dQw4w9WgXcQ")
            self.assertEqual(opt_res.status_code, 204)
            self.assertEqual(opt_res.headers.get("access-control-allow-origin"), "*")

    def test_cast_devices_endpoint_merges_discovered_and_connect(self):
        """Verify /api/cast/devices requires auth and returns discovered Cast devices cleanly."""
        mock_lan = [
            {
                "id": "gcast:abc12345",
                "name": "GoogleTV3904",
                "type": "tv",
                "protocol": "googlecast",
                "protocol_label": "Google Cast",
                "host": "192.168.1.42",
                "port": 8009,
                "model": "Google TV",
                "status": "available",
                "is_playing": False,
            }
        ]
        with patch("app.routes.cast.discover_lan_devices", new=AsyncMock(return_value=mock_lan)):
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/cast/devices").status_code, 401)
                app.dependency_overrides[get_current_user] = lambda: {"_id": "507f1f77bcf86cd799439011", "username": "alice"}
                try:
                    res = client.get("/api/cast/devices")
                    self.assertEqual(res.status_code, 200)
                    data = res.json()
                    self.assertGreaterEqual(data.get("total", 0), 1)
                    names = [d["name"] for d in data["devices"]]
                    self.assertIn("GoogleTV3904", names)
                finally:
                    app.dependency_overrides.pop(get_current_user, None)

    def test_wave_connect_websocket_pairing_and_command_handoff(self):
        """Verify TV receiver registration, auth-guarded lookup/command handoff, and receiver command block."""
        with TestClient(app) as client:
            with client.websocket_connect("/api/cast/ws?device_id=tv-test-1&name=Living%20Room%20TV&device_type=tv&role=receiver&room=testroom") as tv_ws:
                reg_msg = tv_ws.receive_json()
                self.assertEqual(reg_msg["type"], "registered")
                pair_code = reg_msg["device"]["pair_code"]
                self.assertTrue(pair_code.isdigit())

                # Passive TV receiver cannot send commands to other devices
                tv_ws.send_json({"type": "command", "target_device_id": "tv-test-1", "command": "pause"})
                err_msg = tv_ws.receive_json()
                self.assertEqual(err_msg["type"], "error")

                # Unauthenticated /api/cast/pair and /api/cast/command are rejected
                self.assertEqual(client.get(f"/api/cast/pair/{pair_code}").status_code, 401)
                self.assertEqual(
                    client.post(
                        "/api/cast/command",
                        json={"device_id": "tv-test-1", "protocol": "wave_connect", "command": "pause"},
                    ).status_code,
                    401,
                )

                app.dependency_overrides[get_current_user] = lambda: {"_id": "507f1f77bcf86cd799439011", "username": "alice"}
                try:
                    # Verify /api/cast/pair/{code} resolves the TV when authenticated
                    pair_res = client.get(f"/api/cast/pair/{pair_code}")
                    self.assertEqual(pair_res.status_code, 200)
                    self.assertEqual(pair_res.json()["device"]["id"], "tv-test-1")

                    # Verify REST command forwards play_track to the TV WebSocket
                    cmd_res = client.post(
                        "/api/cast/command",
                        json={
                            "device_id": "tv-test-1",
                            "protocol": "wave_connect",
                            "command": "play_track",
                            "payload": {
                                "track": {"video_id": "abc123", "title": "Veezha Veera", "artist": "Sai Abhyankkar"},
                                "position": 25,
                            },
                        },
                    )
                    self.assertEqual(cmd_res.status_code, 200)

                    forwarded = tv_ws.receive_json()
                    self.assertEqual(forwarded["type"], "command")
                    self.assertEqual(forwarded["command"], "play_track")
                    self.assertEqual(forwarded["payload"]["track"]["video_id"], "abc123")
                    self.assertEqual(forwarded["payload"]["position"], 25)
                finally:
                    app.dependency_overrides.pop(get_current_user, None)

    def test_frontend_cast_ui_elements_present(self):
        """Verify Connect drawer, TV receiver assets, and CastManager wiring exist."""
        root = Path(__file__).resolve().parent.parent
        html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
        cast_js = (root / "frontend" / "js" / "cast.js").read_text(encoding="utf-8")
        player_js = (root / "frontend" / "js" / "player.js").read_text(encoding="utf-8")

        for dom_id in (
            "connect-drawer",
            "connect-local-device",
            "connect-favorites-section",
            "connect-favorites-list",
            "connect-recent-section",
            "connect-recent-list",
            "btn-clear-recent-devices",
            "connect-devices-list",
            "btn-device",
            "device-indicator-bar",
            "btn-disconnect-device",
            "btn-open-tv-receiver",
            "connect-pair-form",
            "lyrics-sheet-connect",
        ):
            self.assertIn(f'id="{dom_id}"', html)

        self.assertIn("/static/js/cast.js", html)
        self.assertIn("DEFAULT_MEDIA_RECEIVER_APP_ID", cast_js)
        self.assertIn("wave_cast_favorites", cast_js)
        self.assertIn("wave_cast_recent", cast_js)
        self.assertIn("wave_cast_active_target", cast_js)
        self.assertIn("?codec=aac", cast_js)
        self.assertIn("this._isBrowserSdkCast()", cast_js)
        self.assertIn("CastManager.isCasting()", player_js)

    def test_validate_cast_lan_host_ssrf_guard(self):
        """Verify fallback LAN host validation allows private LAN IPs and blocks loopback/link-local/public IPs."""
        self.assertEqual(_validate_cast_lan_host("192.168.1.42", 8009), ("192.168.1.42", 8009))
        self.assertEqual(_validate_cast_lan_host("10.0.0.15", 8009), ("10.0.0.15", 8009))
        self.assertIsNone(_validate_cast_lan_host("127.0.0.1", 8009))
        self.assertIsNone(_validate_cast_lan_host("169.254.169.254", 8009))
        self.assertIsNone(_validate_cast_lan_host("8.8.8.8", 8009))
        self.assertIsNone(_validate_cast_lan_host("224.0.0.251", 8009))
        self.assertIsNone(_validate_cast_lan_host("192.168.1.42", 80))

    def test_googlecast_client_lifecycle_and_saved_device_reconnect(self):
        """Verify GoogleCastClient single-click connect, LOAD retry, self-heal status, and clean disconnect."""
        import asyncio

        async def _run():
            client = GoogleCastClient(
                device_id="gcast:test-tv",
                name="Living Room TV",
                host="192.168.1.99",
                port=8009,
            )

            # Simulate live socket + receiver handshake
            sent_messages = []
            client.writer = type("W", (), {
                "is_closing": lambda self: False,
                "write": lambda self, d: None,
                "drain": AsyncMock(),
                "close": lambda self: None,
            })()
            client._reader_task = asyncio.create_task(asyncio.sleep(10))

            async def fake_send(dest, ns, payload):
                sent_messages.append((dest, ns, payload))

            async def fake_send_and_wait(dest, ns, payload, timeout=5.0):
                sent_messages.append((dest, ns, payload))
                msg_type = payload.get("type")
                if msg_type == "GET_STATUS" and dest == "receiver-0":
                    return {"type": "RECEIVER_STATUS", "status": {}}
                if msg_type == "LAUNCH":
                    client.transport_id = "transport-xyz"
                    client.session_id = "session-xyz"
                    return {"type": "RECEIVER_STATUS", "status": {"applications": [{"appId": "CC1AD845", "transportId": "transport-xyz", "sessionId": "session-xyz"}]}}
                if msg_type == "LOAD":
                    # First attempt fails transiently right after launch; second succeeds
                    load_calls = [m for m in sent_messages if m[2].get("type") == "LOAD"]
                    if len(load_calls) == 1:
                        return {"type": "INVALID_REQUEST", "reason": "NOT_READY"}
                    client.media_session_id = 42
                    client.player_state = "PLAYING"
                    return {"type": "MEDIA_STATUS", "status": [{"mediaSessionId": 42, "playerState": "PLAYING"}]}
                if msg_type == "GET_STATUS" and dest == "transport-xyz":
                    return {"type": "MEDIA_STATUS", "status": [{"mediaSessionId": 42, "playerState": "PLAYING"}]}
                return {"type": "OK"}

            client._send = fake_send
            client._send_and_wait = fake_send_and_wait

            conn_res = await client.execute("connect", {})
            self.assertTrue(conn_res["ok"])
            self.assertTrue(conn_res["receiver_active"])

            play_res = await client.execute("play_track", {
                "stream_url": "http://192.168.1.10:8000/api/stream/abc?codec=aac",
                "title": "Arabic Kuthu",
            })
            self.assertTrue(play_res["ok"])
            self.assertEqual(play_res["media_session_id"], 42)
            self.assertEqual(len([m for m in sent_messages if m[2].get("type") == "LOAD"]), 2)

            disc_res = await client.execute("disconnect", {})
            self.assertTrue(disc_res["ok"])
            self.assertTrue(client._user_disconnected)
            self.assertEqual(client.player_state, "IDLE")
            self.assertTrue(any(m[2].get("type") == "STOP" for m in sent_messages))

        asyncio.run(_run())

    def test_send_googlecast_command_uses_saved_lan_hint_without_mdns(self):
        """Verify saved favorite/recent Cast devices bypass mDNS wait via validated LAN host hint."""
        import asyncio

        async def _run():
            with patch("app.services.cast_service.googlecast_registry", {}):
                with patch("app.services.cast_service.discover_googlecast_mdns", new=AsyncMock(return_value=[])) as mdns_mock:
                    with patch.object(GoogleCastClient, "execute", new=AsyncMock(return_value={"ok": True, "action": "connect"})):
                        res = await send_googlecast_command(
                            "gcast:saved-tv-1",
                            "connect",
                            {"device": {"host": "192.168.1.77", "port": 8009, "name": "GoogleTV3904"}},
                        )
                        self.assertTrue(res["ok"])
                        mdns_mock.assert_not_awaited()

        asyncio.run(_run())

    def test_googlecast_multi_track_resets_state_and_reports_idle_reason(self):
        """Verify transitioning track 1 -> track 2 resets stale IDLE state and surfaces idle_reason."""
        import asyncio

        async def _run():
            client = GoogleCastClient(
                device_id="gcast:multi-tv",
                name="Living Room TV",
                host="192.168.1.99",
                port=8009,
            )
            client.writer = type("W", (), {
                "is_closing": lambda self: False,
                "write": lambda self, d: None,
                "drain": AsyncMock(),
                "close": lambda self: None,
            })()
            client._reader_task = asyncio.create_task(asyncio.sleep(10))
            client.transport_id = "t-1"
            client.session_id = "s-1"
            client._connected_transport_id = "t-1"

            # Track 1 finishes with idleReason=FINISHED
            client._handle_message({
                "namespace": "urn:x-cast:com.google.cast.media",
                "payload": {
                    "type": "MEDIA_STATUS",
                    "status": [{"mediaSessionId": 1, "playerState": "IDLE", "idleReason": "FINISHED"}],
                },
            })
            self.assertEqual(client.player_state, "IDLE")
            self.assertEqual(client.idle_reason, "FINISHED")

            # Starting Track 2 must immediately clear FINISHED and report BUFFERING even before LOAD responds
            state_seen_during_load = {}

            async def fake_send_and_wait(dest, ns, payload, timeout=5.0):
                if payload.get("type") == "LOAD":
                    state_seen_during_load["state"] = client.player_state
                    state_seen_during_load["idle_reason"] = client.idle_reason
                    client.media_session_id = 2
                    client.player_state = "PLAYING"
                    return {"type": "MEDIA_STATUS", "status": [{"mediaSessionId": 2, "playerState": "PLAYING"}]}
                return {"type": "RECEIVER_STATUS", "status": {"applications": [{"appId": "CC1AD845", "transportId": "t-1", "sessionId": "s-1"}]}}

            client._send_and_wait = fake_send_and_wait
            res = await client.execute("play_track", {"stream_url": "http://192.168.1.10:8000/api/stream/t2?codec=aac"})
            self.assertTrue(res["ok"])
            self.assertEqual(state_seen_during_load["state"], "BUFFERING")
            self.assertIsNone(state_seen_during_load["idle_reason"])

            st = await client.execute("status", {})
            self.assertIn("idle_reason", st)
            client._reader_task.cancel()

        asyncio.run(_run())

    def test_wave_connect_reconnect_preserves_pair_code_and_forwards_track_ended(self):
        """Verify /tv WS reconnect keeps its pair_code, stale socket unregister is ignored, and track_ended broadcasts."""
        from app.database import get_db
        from app.utils.security import create_access_token

        class _FakeUsers:
            async def find_one(self, query, projection=None):
                return {"_id": "507f1f77bcf86cd799439101"}

        class _FakeDB:
            users = _FakeUsers()

        app.dependency_overrides[get_db] = lambda: _FakeDB()
        try:
            with TestClient(app) as client:
                with client.websocket_connect("/api/cast/ws?device_id=tv-persist-1&name=Test%20TV&device_type=tv&role=receiver&room=persistroom") as tv1:
                    reg1 = tv1.receive_json()
                    code1 = reg1["device"]["pair_code"]

                    with client.websocket_connect("/api/cast/ws?device_id=tv-persist-1&name=Test%20TV&device_type=tv&role=receiver&room=persistroom") as tv2:
                        reg2 = tv2.receive_json()
                        self.assertEqual(reg2["device"]["pair_code"], code1)

                        with client.websocket_connect("/api/cast/ws?device_id=ctrl-persist-1&name=Laptop&device_type=computer&role=both&room=persistroom") as ctrl:
                            ctrl_token = create_access_token("507f1f77bcf86cd799439101", "alice")
                            ctrl.send_json({"type": "auth", "token": ctrl_token})
                            ctrl.receive_json()  # registered

                            # tv2 emits track_ended at the end of its queue
                            tv2.send_json({
                                "type": "state_update",
                                "state": {
                                    "is_playing": False,
                                    "event": "track_ended",
                                    "finished_track_id": "song-1",
                                    "queue_index": 1,
                                },
                            })
                            evt = ctrl.receive_json()
                            while evt.get("type") != "device_state":
                                evt = ctrl.receive_json()
                            self.assertEqual(evt.get("event"), "track_ended")
                            self.assertEqual(evt.get("finished_track_id"), "song-1")
                            self.assertEqual(evt.get("queue_index"), 1)
        finally:
            app.dependency_overrides.pop(get_db, None)

    def test_frontend_continuous_cast_tv_and_pair_fixes(self):
        """Verify continuous playback fixes exist in cast.js, tv.js, pair.js, and player.js."""
        root = Path(__file__).resolve().parent.parent
        cast_js = (root / "frontend" / "js" / "cast.js").read_text(encoding="utf-8")
        tv_js = (root / "frontend" / "js" / "tv.js").read_text(encoding="utf-8")
        pair_js = (root / "frontend" / "js" / "pair.js").read_text(encoding="utf-8")
        player_js = (root / "frontend" / "js" / "player.js").read_text(encoding="utf-8")

        # Cast SDK no longer requires mediaInfo == null to auto-advance
        self.assertNotIn("this.remotePlayer.mediaInfo == null", cast_js)
        self.assertIn("_serverCastLoading", cast_js)
        self.assertIn("syncQueue()", cast_js)
        self.assertIn("_wsPingTimer", cast_js)
        self.assertIn("event === 'track_ended'", cast_js)

        # TV receiver sends keepalive ping, preserves pairCode, and emits track_ended
        self.assertIn("startPingLoop", tv_js)
        self.assertIn("event: 'track_ended'", tv_js)
        self.assertIn("err.name === 'AbortError'", tv_js)

        # Player triggers radio prefetch + queue sync while casting, and notifies Pair on standby swap
        self.assertIn("CastManager.syncQueue()", player_js)
        self.assertIn("PairManager.notifySenderStateChange(nextTrack, true, 0", player_js)

        # Pair Mode uses re-entrant sync depth guard, dead-WS watchdog, and auto-resume retry
        self.assertIn("_applyingSyncDepth", pair_js)
        self.assertIn("_lastAutoResumeAt", pair_js)
        self.assertIn("_lastWsRxAt", pair_js)

    def test_wave_connect_hub_drops_stale_track_state(self):
        """Delayed state_update frames from a previous song must never clobber the new song's timeline."""
        import asyncio
        from app.services.cast_service import WaveConnectHub

        async def _run():
            hub = WaveConnectHub()
            tv_ws = AsyncMock()
            ctrl_ws = AsyncMock()

            tv = await hub.register(tv_ws, "tv-stale-test", "Test TV", device_type="tv", role="receiver", room="room-stale")
            await hub.register(ctrl_ws, "ctrl-stale-test", "Controller", device_type="computer", role="both", room="room-stale")
            ctrl_ws.send_json.reset_mock()

            # Controller starts Song B at position 0 -> hub bumps state_seq and sets track_id = song-b
            res = await hub.send_command(
                "tv-stale-test",
                "play_track",
                {"track": {"video_id": "song-b", "title": "Song B", "duration": 210}, "position": 0},
                sender_device_id="ctrl-stale-test",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(tv.track_id, "song-b")
            self.assertEqual(tv.position, 0.0)
            self.assertEqual(tv.state_seq, 1)

            # Delayed frame from Song A stuck in the middle (pos=115s, old seq=0) must be dropped
            await hub.update_state("tv-stale-test", {
                "track_id": "song-a",
                "current_track": {"video_id": "song-a", "title": "Song A"},
                "state_seq": 0,
                "position": 115.0,
                "duration": 200.0,
                "is_playing": True,
            })
            self.assertEqual(tv.track_id, "song-b")
            self.assertEqual(tv.position, 0.0)
            ctrl_ws.send_json.assert_not_awaited()

            # Fresh frame from Song B with matching track_id and seq >= current is accepted
            await hub.update_state("tv-stale-test", {
                "track_id": "song-b",
                "current_track": {"video_id": "song-b", "title": "Song B"},
                "state_seq": 2,
                "position": 4.5,
                "duration": 210.0,
                "is_playing": True,
            })
            self.assertEqual(tv.position, 4.5)
            self.assertEqual(tv.state_seq, 2)
            ctrl_ws.send_json.assert_awaited()

        asyncio.run(_run())

    def test_tv_side_by_side_lyrics_and_sync_contracts(self):
        """Ensure /tv reads exact /api/lyrics contract keys, uses rAF zero-delay sync, and prevents race conditions."""
        root = Path(__file__).resolve().parent.parent
        tv_html = (root / "frontend" / "tv.html").read_text(encoding="utf-8")
        tv_js = (root / "frontend" / "js" / "tv.js").read_text(encoding="utf-8")
        cast_js = (root / "frontend" / "js" / "cast.js").read_text(encoding="utf-8")
        player_js = (root / "frontend" / "js" / "player.js").read_text(encoding="utf-8")

        # Side-by-side TV layout: artwork + metadata left, synced lyrics panel right
        self.assertIn('class="tv-left-col"', tv_html)
        self.assertIn('class="tv-lyrics-panel"', tv_html)
        self.assertIn('id="tv-lyrics-box"', tv_html)
        self.assertIn('id="tv-lyrics-badge"', tv_html)

        # /api/lyrics/{video_id} contract keys (`synced` and `plain`) must be read by tv.js
        self.assertIn("data.synced", tv_js)
        self.assertIn("data.plain", tv_js)
        self.assertIn("lyricsRequestToken", tv_js)
        self.assertIn("playbackToken", tv_js)
        self.assertIn("requestAnimationFrame", tv_js)
        self.assertIn("resetProgressUI", tv_js)
        self.assertIn("prebufferNextTrack", tv_js)
        self.assertIn("state_seq", tv_js)

        # Controller reloads lyrics and guards timeline against stale previous-track frames
        self.assertIn("_pollGeneration", cast_js)
        self.assertIn("_activeTrackId", cast_js)
        self.assertIn("_stateSeq", cast_js)
        self.assertIn("Lyrics.loadLyrics(remoteTrack)", cast_js)
        self.assertIn("Lyrics.loadLyrics(track)", player_js)

    def test_controller_disconnect_stops_tv_receiver_and_clears_queue(self):
        """When the sharing device disconnects or closes the tab/app, /tv must immediately stop and clear its queue."""
        import asyncio
        from app.services.cast_service import WaveConnectHub

        async def _run():
            hub = WaveConnectHub()
            tv_ws = AsyncMock()
            ctrl_ws = AsyncMock()

            tv = await hub.register(tv_ws, "tv-orphan", "Living Room TV", device_type="tv", role="receiver", room="room-orphan")
            await hub.register(ctrl_ws, "ctrl-orphan", "Phone", device_type="mobile", role="both", room="room-orphan")

            # Controller starts playback on /tv
            res = await hub.send_command(
                "tv-orphan",
                "play_track",
                {"track": {"video_id": "song-1", "title": "Song 1", "duration": 180}, "position": 0},
                sender_device_id="ctrl-orphan",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(tv.controller_device_id, "ctrl-orphan")
            self.assertTrue(tv.is_playing)
            tv_ws.send_json.reset_mock()

            # Controller closes tab / app -> unregister fires
            await hub.unregister("ctrl-orphan")

            # /tv MUST receive controller_disconnected with clear_queue=True and stop playing
            self.assertIsNone(tv.controller_device_id)
            self.assertFalse(tv.is_playing)
            sent_cmds = [call.args[0] for call in tv_ws.send_json.await_args_list if isinstance(call.args[0], dict)]
            dc = next((m for m in sent_cmds if m.get("command") == "controller_disconnected"), None)
            self.assertIsNotNone(dc, f"Expected controller_disconnected command, got: {sent_cmds}")
            self.assertTrue(dc["payload"].get("clear_queue"))

        asyncio.run(_run())

    def test_multisong_drift_reconciliation_and_auto_paced_lyrics(self):
        """Controller must self-heal when /tv jumps 3 songs ahead, and plain lyrics must auto-pace instead of freezing."""
        import asyncio
        from app.services.cast_service import WaveConnectHub

        # 1. Backend Hub accepts /tv advancing from song-1 to song-4 with higher state_seq
        async def _run():
            hub = WaveConnectHub()
            tv_ws = AsyncMock()
            ctrl_ws = AsyncMock()
            tv = await hub.register(tv_ws, "tv-drift", "Living Room TV", device_type="tv", role="receiver", room="room-drift")
            await hub.register(ctrl_ws, "ctrl-drift", "Laptop", device_type="computer", role="both", room="room-drift")

            await hub.send_command(
                "tv-drift",
                "play_track",
                {"track": {"video_id": "song-1", "title": "Song 1", "duration": 200}, "position": 0},
                sender_device_id="ctrl-drift",
            )
            ctrl_ws.send_json.reset_mock()

            # /tv advances locally 3 songs ahead without controller receiving intermediate track_changed
            await hub.update_state("tv-drift", {
                "track_id": "song-4",
                "current_track": {"video_id": "song-4", "title": "Song 4", "duration": 240},
                "state_seq": 5,
                "position": 12.0,
                "duration": 240.0,
                "is_playing": True,
                "queue_index": 3,
            })
            self.assertEqual(tv.track_id, "song-4")
            self.assertEqual(tv.state_seq, 5)
            ctrl_ws.send_json.assert_awaited()
            payload = ctrl_ws.send_json.await_args.args[0]
            self.assertEqual(payload["device"]["track_id"], "song-4")
            self.assertEqual(payload["queue_index"], 3)

        asyncio.run(_run())

        # 2. Frontend code-level contracts for all 5 fixes
        root = Path(__file__).resolve().parent.parent
        cast_js = (root / "frontend" / "js" / "cast.js").read_text(encoding="utf-8")
        tv_js = (root / "frontend" / "js" / "tv.js").read_text(encoding="utf-8")
        lyrics_js = (root / "frontend" / "js" / "lyrics.js").read_text(encoding="utf-8")
        player_css = (root / "frontend" / "css" / "player.css").read_text(encoding="utf-8")
        tv_html = (root / "frontend" / "tv.html").read_text(encoding="utf-8")

        # Self-healing reconciliation & pagehide/beforeunload stop
        self.assertIn("_reconcileRemoteDeviceState", cast_js)
        self.assertIn("pagehide", cast_js)
        self.assertIn("beforeunload", cast_js)
        self.assertIn("clear_queue: true", cast_js)
        self.assertIn("safePos > 0 ? formatDuration(safePos) : '0:00'", cast_js)

        # /tv stop & controller_disconnected handlers + auto-paced plain lyrics
        self.assertIn("controller_disconnected", tv_js)
        self.assertIn("stopPlayback", tv_js)
        self.assertIn("buildAutoPacedLyrics", tv_js)
        self.assertIn("_buildAutoPacedLines", lyrics_js)
        self.assertIn("isAutoPaced", lyrics_js)

        # Desktop lyrics body clears floating #player-bar + timeline cleanly
        self.assertIn("padding: 8px var(--space-2xl) calc(var(--player-height) + 46px)", player_css)
        self.assertIn("grid-template-rows: auto minmax(0, 1fr) auto;", tv_html)

    def test_tv_remote_dpad_and_media_key_contracts(self):
        """Ensure /tv supports D-pad navigation, TV focus rings, and hardware remote media keys."""
        root = Path(__file__).resolve().parent.parent
        tv_html = (root / "frontend" / "tv.html").read_text(encoding="utf-8")
        tv_js = (root / "frontend" / "js" / "tv.js").read_text(encoding="utf-8")

        self.assertIn('id="tv-progress-track" tabindex="0" role="slider"', tv_html)
        self.assertIn(".tv-btn:focus,", tv_html)
        self.assertIn(".tv-progress-track:focus,", tv_html)
        self.assertIn(".tv-lyric-line:focus,", tv_html)
        self.assertIn("handleTvRemoteKeydown", tv_js)
        self.assertIn("MediaPlayPause", tv_js)
        self.assertIn("MediaTrackNext", tv_js)
        self.assertIn("MediaTrackPrevious", tv_js)
        self.assertIn("10252", tv_js)
        self.assertIn("GoBack", tv_js)
        self.assertIn('tabindex="0" role="button"', tv_js)


if __name__ == "__main__":
    unittest.main()
