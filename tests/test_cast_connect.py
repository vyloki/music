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


if __name__ == "__main__":
    unittest.main()
