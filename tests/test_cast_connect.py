"""
Unit & Integration Tests for Wave Cast & Connect (Chromecast, DLNA, Wave TV Receiver).
"""

import struct
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.services.cast_service import _encode_dns_name, _parse_mdns_response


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
        """Verify /api/cast/info, /tv receiver page, and CORS OPTIONS on /api/stream/{id}."""
        with TestClient(app) as client:
            info_res = client.get("/api/cast/info")
            self.assertEqual(info_res.status_code, 200)
            info = info_res.json()
            self.assertIn("lan_ip", info)
            self.assertIn("stream_origin", info)

            tv_res = client.get("/tv")
            self.assertEqual(tv_res.status_code, 200)
            self.assertIn("Wave TV", tv_res.text)

            opt_res = client.options("/api/stream/dQw4w9WgXcQ")
            self.assertEqual(opt_res.status_code, 204)
            self.assertEqual(opt_res.headers.get("access-control-allow-origin"), "*")

    def test_cast_devices_endpoint_merges_discovered_and_connect(self):
        """Verify /api/cast/devices returns discovered Cast devices cleanly."""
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
                res = client.get("/api/cast/devices")
                self.assertEqual(res.status_code, 200)
                data = res.json()
                self.assertGreaterEqual(data.get("total", 0), 1)
                names = [d["name"] for d in data["devices"]]
                self.assertIn("GoogleTV3904", names)

    def test_wave_connect_websocket_pairing_and_command_handoff(self):
        """Verify TV receiver registration, 4-digit code lookup, and remote playback handoff."""
        with TestClient(app) as client:
            with client.websocket_connect("/api/cast/ws?device_id=tv-test-1&name=Living%20Room%20TV&device_type=tv&role=receiver&room=testroom") as tv_ws:
                reg_msg = tv_ws.receive_json()
                self.assertEqual(reg_msg["type"], "registered")
                pair_code = reg_msg["device"]["pair_code"]
                self.assertTrue(pair_code.isdigit())

                # Verify /api/cast/pair/{code} resolves the TV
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

    def test_frontend_cast_ui_elements_present(self):
        """Verify Connect drawer, TV receiver assets, and CastManager wiring exist."""
        root = Path(__file__).resolve().parent.parent
        html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
        cast_js = (root / "frontend" / "js" / "cast.js").read_text(encoding="utf-8")
        player_js = (root / "frontend" / "js" / "player.js").read_text(encoding="utf-8")

        for dom_id in (
            "connect-drawer",
            "connect-local-device",
            "connect-devices-list",
            "btn-device",
            "device-indicator-bar",
            "btn-open-tv-receiver",
            "connect-pair-form",
            "lyrics-sheet-connect",
        ):
            self.assertIn(f'id="{dom_id}"', html)

        self.assertIn("/static/js/cast.js", html)
        self.assertIn("DEFAULT_MEDIA_RECEIVER_APP_ID", cast_js)
        self.assertIn("CastManager.isCasting()", player_js)


if __name__ == "__main__":
    unittest.main()
