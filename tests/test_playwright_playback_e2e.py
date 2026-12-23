"""
Real-browser Playwright E2E regression tests for Wave Music playback & /tv receiver.

Covers the production Render failure mode where /api/stream/{video_id} returns HTTP 404
while Backblaze B2 (/api/storage/cache/resolve) serves playable audio (HTTP 206):
  1. Device player (/) resolves B2 BEFORE requesting /api/stream/*, advances currentTime
     monotonically without resetting to 0:00, and forwards non-zero currentTime to YTBridge
     on any fallback.
  2. /tv receiver resolves B2 BEFORE requesting /api/stream/*, advances currentTime
     monotonically without resetting to 0:00, and forwards non-zero currentTime to YT.Player
     on audio error fallback.
"""

import io
import json
import math
import struct
import threading
import time
import unittest
import wave
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "frontend"

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False


def _generate_silent_wav_bytes(duration_sec: float = 8.0, sample_rate: int = 8000) -> bytes:
    """Generate a valid playable 8-second PCM WAV file for real <audio> progression tests."""
    buf = io.BytesIO()
    n_frames = int(duration_sec * sample_rate)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        # Quiet 440Hz tone so Chromium treats it as valid audio samples
        frames = bytearray()
        for i in range(n_frames):
            val = int(120 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


TEST_WAV_BYTES = _generate_silent_wav_bytes(8.0, 8000)


class _WaveStaticHandler(SimpleHTTPRequestHandler):
    def translate_path(self, path: str) -> str:
        parsed = urlparse(path).path
        if parsed in ("/", "/index.html"):
            return str(FRONTEND_DIR / "index.html")
        if parsed in ("/tv", "/tv/"):
            return str(FRONTEND_DIR / "tv.html")
        if parsed.startswith("/static/"):
            rel = parsed[len("/static/"):]
            return str(FRONTEND_DIR / rel)
        return str(FRONTEND_DIR / parsed.lstrip("/"))

    def do_GET(self):
        parsed = urlparse(self.path).path
        if parsed == "/__test_audio__/b2_track.m4a":
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(TEST_WAV_BYTES)))
            self.end_headers()
            self.wfile.write(TEST_WAV_BYTES)
            return
        if parsed.startswith("/api/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")
            return
        return super().do_GET()

    def log_message(self, format, *args):
        pass


@unittest.skipUnless(HAS_PLAYWRIGHT, "playwright is not installed")
class TestPlaywrightPlaybackE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _WaveStaticHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(
            headless=True,
            args=["--autoplay-policy=no-user-gesture-required"],
        )

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "browser"):
            cls.browser.close()
        if hasattr(cls, "pw"):
            cls.pw.stop()
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()

    def _install_common_routes(self, page, b2_url: str, stream_requests: list, b2_requests: list):
        def handle_api(route):
            url = route.request.url
            parsed = urlparse(url).path
            if parsed.startswith("/api/stream/"):
                stream_requests.append(url)
                route.fulfill(status=404, content_type="application/json", body='{"detail":"blocked"}')
                return
            if parsed == "/api/storage/cache/resolve":
                try:
                    payload = json.loads(route.request.post_data or "{}")
                except Exception:
                    payload = {}
                ids = payload.get("video_ids") or []
                b2_requests.append(ids)
                urls = {
                    vid: {
                        "stream_url": b2_url,
                        "expires_in": 3600,
                        "content_type": "audio/wav",
                        "size_bytes": len(TEST_WAV_BYTES),
                    }
                    for vid in ids
                }
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"urls": urls, "count": len(urls)}))
                return
            if parsed.startswith("/api/storage/cache/") and parsed not in ("/api/storage/cache/enqueue", "/api/storage/cache/resolve"):
                vid = parsed.rsplit("/", 1)[-1]
                b2_requests.append([vid])
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({
                        "hit": True,
                        "stream_url": b2_url,
                        "expires_in": 3600,
                        "content_type": "audio/wav",
                        "size_bytes": len(TEST_WAV_BYTES),
                    }),
                )
                return
            if parsed == "/api/storage/cache/enqueue":
                route.fulfill(status=200, content_type="application/json", body='{"queued":0}')
                return
            if parsed.startswith("/api/lyrics/"):
                route.fulfill(status=200, content_type="application/json", body='{"synced":[],"plain":""}')
                return
            if parsed == "/api/auth/me":
                route.fulfill(status=401, content_type="application/json", body='{"detail":"guest"}')
                return
            if parsed.startswith("/api/"):
                route.fulfill(status=200, content_type="application/json", body="{}")
                return
            route.continue_()

        page.route("**/*", handle_api)

    def test_device_player_prefers_b2_and_never_resets_to_zero(self):
        ctx = self.browser.new_context()
        page = ctx.new_page()
        stream_requests = []
        b2_requests = []
        b2_url = f"{self.base_url}/__test_audio__/b2_track.m4a"
        self._install_common_routes(page, b2_url, stream_requests, b2_requests)

        page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        page.wait_for_function("() => typeof Player !== 'undefined' && Boolean(Player.audio)")

        page.evaluate(
            """() => {
                Player._isProxyDegraded = () => false;
                Player._proxyFailureCount = 0;
                Player.play({
                    video_id: 'lI_q7M98SyQ',
                    title: 'Mallika Gandha',
                    artist: 'Sid Sriram',
                    duration: 8,
                    thumbnail: '',
                });
            }"""
        )

        # Wait until audio progresses past 3.2s and confirm ZERO backward jump and ZERO /api/stream 404 calls
        samples = []
        for _ in range(18):
            time.sleep(0.25)
            cur = page.evaluate("() => Player.audio ? Player.audio.currentTime : -1")
            samples.append(cur)
            if cur >= 3.2:
                break

        self.assertTrue(len(b2_requests) >= 1, "Device player must resolve B2 cache before hitting /api/stream")
        self.assertEqual(stream_requests, [], f"Device player must NOT hit 404 /api/stream when B2 cache hit exists: {stream_requests}")
        self.assertGreaterEqual(max(samples), 3.0, f"Audio currentTime did not advance to >=3.0s: {samples}")
        for prev, curr in zip(samples, samples[1:]):
            self.assertGreaterEqual(curr + 0.05, prev, f"Playback jumped backward from {prev} to {curr}: {samples}")

        # Verify onError fallback forwards the real elapsed time (not 0) to YTBridge
        fallback_args = page.evaluate(
            """() => {
                let captured = null;
                Player.playViaYTBridge = (track, prevId, startSec) => {
                    captured = { id: track?.video_id, startSec };
                };
                Player.onError(new Event('error'));
                return captured;
            }"""
        )
        self.assertIsNotNone(fallback_args)
        self.assertGreaterEqual(fallback_args["startSec"], 2.5, f"onError reset YTBridge startSec to {fallback_args}")
        ctx.close()

    def test_tv_receiver_prefers_b2_and_never_resets_to_zero(self):
        ctx = self.browser.new_context()
        page = ctx.new_page()
        stream_requests = []
        b2_requests = []
        b2_url = f"{self.base_url}/__test_audio__/b2_track.m4a"
        self._install_common_routes(page, b2_url, stream_requests, b2_requests)

        # Stub WebSocket on /tv so we can dispatch play_track directly and inspect real <audio> + YT fallback
        page.add_init_script(
            """
            window.__mockWs = null;
            window.__ytLoadCalls = [];
            class MockWS {
                constructor(url) {
                    this.url = url;
                    this.readyState = 1;
                    window.__mockWs = this;
                    setTimeout(() => {
                        if (this.onopen) this.onopen();
                        if (this.onmessage) {
                            this.onmessage({
                                data: JSON.stringify({
                                    type: 'registered',
                                    device: { pair_code: '1234', id: 'tv-test' }
                                })
                            });
                        }
                    }, 20);
                }
                send() {}
                close() {}
            }
            MockWS.OPEN = 1;
            window.WebSocket = MockWS;
            window.YT = {
                Player: function(id, opts) {
                    window.__ytLoadCalls.push({ videoId: opts.videoId, start: opts.playerVars?.start || 0 });
                    this.stopVideo = () => {};
                    this.setVolume = () => {};
                    this.playVideo = () => {};
                    this.loadVideoById = (arg) => {
                        window.__ytLoadCalls.push({ videoId: arg.videoId, start: arg.startSeconds || 0 });
                    };
                }
            };
            """
        )

        page.goto(f"{self.base_url}/tv", wait_until="domcontentloaded")
        page.wait_for_function("() => Boolean(window.__mockWs)")

        page.evaluate(
            """() => {
                window.__mockWs.onmessage({
                    data: JSON.stringify({
                        type: 'command',
                        command: 'play_track',
                        payload: {
                            track: {
                                video_id: 'ee4Oc9mhaoY',
                                title: 'Sittharala Sirapadu',
                                artist: 'Sooranna',
                                duration: 8,
                            },
                            position: 0,
                            queue: [],
                            queue_index: 0,
                        }
                    })
                });
            }"""
        )

        samples = []
        for _ in range(20):
            time.sleep(0.25)
            txt = page.locator("#tv-time-current").text_content() or "0:00"
            parts = txt.strip().split(":")
            sec = int(parts[0]) * 60 + int(parts[1]) if len(parts) == 2 and all(p.isdigit() for p in parts) else -1
            samples.append(sec)
            if sec >= 3:
                break

        self.assertTrue(len(b2_requests) >= 1, "/tv must resolve B2 cache before hitting /api/stream")
        self.assertEqual(stream_requests, [], f"/tv must NOT hit 404 /api/stream when B2 cache hit exists: {stream_requests}")
        self.assertGreaterEqual(max(samples), 3, f"/tv timer did not advance to >=3s: {samples}")
        for prev, curr in zip(samples, samples[1:]):
            self.assertGreaterEqual(curr, prev, f"/tv timer jumped backward from {prev}s to {curr}s: {samples}")
        self.assertEqual(page.evaluate("() => window.__ytLoadCalls"), [], "/tv should not fall back to YT when B2 plays")
        ctx.close()

    def test_tv_track_switch_never_leaks_previous_position_or_lyrics(self):
        ctx = self.browser.new_context()
        page = ctx.new_page()
        b2_url = f"{self.base_url}/__test_audio__/b2_track.m4a"

        def handle_api(route):
            parsed = urlparse(route.request.url).path
            if parsed == "/api/storage/cache/resolve":
                body = json.loads(route.request.post_data or "{}")
                vids = body.get("video_ids") or []
                urls = {v: {"stream_url": b2_url, "expires_in": 3600} for v in vids}
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"urls": urls}),
                )
                return
            if parsed.startswith("/api/lyrics/"):
                lines = [{"time": i * 2.0, "text": f"Lyric at {i * 2}s"} for i in range(5)]
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"has_synced": True, "synced": lines, "plain": ""}),
                )
                return
            route.fulfill(status=200, content_type="application/json", body="{}")

        page.route("**/api/**", handle_api)
        page.add_init_script(
            """
            window.__wsSent = [];
            window.__mockWs = null;
            class MockWS {
                constructor(url) {
                    this.url = url;
                    this.readyState = 1;
                    window.__mockWs = this;
                    setTimeout(() => {
                        if (this.onopen) this.onopen();
                        if (this.onmessage) {
                            this.onmessage({
                                data: JSON.stringify({
                                    type: 'registered',
                                    device: { pair_code: '5678', id: 'tv-switch-test' }
                                })
                            });
                        }
                    }, 20);
                }
                send(data) {
                    try { window.__wsSent.push(JSON.parse(data)); } catch (e) {}
                }
                close() {}
            }
            MockWS.OPEN = 1;
            window.WebSocket = MockWS;
            """
        )

        page.goto(f"{self.base_url}/tv", wait_until="domcontentloaded")
        page.wait_for_function("() => Boolean(window.__mockWs)")

        # Start Song A at 4 seconds (within 8s WAV)
        page.evaluate(
            """() => {
                window.__mockWs.onmessage({
                    data: JSON.stringify({
                        type: 'command',
                        command: 'play_track',
                        payload: {
                            track: { video_id: 'track_a', title: 'Song A', artist: 'Artist A', duration: 8 },
                            position: 4,
                            state_seq: 1,
                        }
                    })
                });
            }"""
        )
        page.wait_for_timeout(600)
        self.assertGreaterEqual(
            int((page.locator("#tv-time-current").text_content() or "0:00").split(":")[1]),
            4,
        )

        # Clear sent log and switch to Song B at 0s
        page.evaluate("() => { window.__wsSent = []; }")
        page.evaluate(
            """() => {
                window.__mockWs.onmessage({
                    data: JSON.stringify({
                        type: 'command',
                        command: 'play_track',
                        payload: {
                            track: { video_id: 'track_b', title: 'Song B', artist: 'Artist B', duration: 8 },
                            position: 0,
                            state_seq: 5,
                        }
                    })
                });
            }"""
        )
        # Immediately sample UI & WS state updates; none may report Song A's ~4s position for Song B
        sampled_times = []
        for _ in range(5):
            time.sleep(0.1)
            sampled_times.append(page.locator("#tv-time-current").text_content() or "0:00")
        ws_positions = page.evaluate(
            """() => window.__wsSent
                .filter(m => m.type === 'state_update' && m.state && m.state.track_id === 'track_b')
                .map(m => Number(m.state.position || 0))"""
        )
        for t in sampled_times:
            sec = int(t.split(":")[0]) * 60 + int(t.split(":")[1])
            self.assertLess(sec, 2, f"/tv leaked previous song position '{t}' on Song B: {sampled_times}")
        for pos in ws_positions:
            self.assertLess(pos, 2.0, f"/tv sent stale WS position {pos}s for Song B: {ws_positions}")
        ctx.close()


if __name__ == "__main__":
    unittest.main()
