"""
Regression tests for stream loading speed optimizations and single-click browser playback.
"""

import asyncio
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.services import http_client, stream_service, youtube_service
from app.utils.cache import stream_l1_cache


ROOT_DIR = Path(__file__).resolve().parent.parent


class TestStreamSpeedAndSinglePlay(unittest.TestCase):
    def setUp(self):
        stream_l1_cache.clear()

    def tearDown(self):
        stream_l1_cache.clear()

    def test_stream_client_timeout_is_bounded(self):
        """Ensure streaming proxy client fails fast instead of hanging 60s on stalled CDN sockets."""
        client = http_client.get_stream_client()
        self.assertLessEqual(client.timeout.read, 15.0)
        self.assertLessEqual(client.timeout.connect, 6.0)

    def test_ytdlp_stream_opts_use_fast_socket_timeout(self):
        """Ensure yt-dlp extraction opts fail fast instead of burning 15s+ per client."""
        opts = youtube_service.get_stream_opts("opus")
        self.assertLessEqual(opts.get("socket_timeout", 99), 6)
        self.assertEqual(opts.get("extractor_args", {}).get("youtube", {}).get("player_client"), ["visionos"])

    def test_stream_l1_cache_hit_skips_mongodb_and_extraction(self):
        """Verify stream_l1_cache serves repeated stream info requests in RAM without re-extracting."""
        async def _run():
            await stream_service.update_stream_cache(
                "dQw4w9WgXcQ",
                {
                    "url": "https://rr1---sn-example.googlevideo.com/videoplayback?expire=9999999999",
                    "format": "251 - audio only",
                    "ext": "webm",
                    "acodec": "opus",
                    "abr": 128,
                    "asr": 48000,
                    "duration": 212,
                    "filesize": 3400000,
                },
                codec="opus",
            )
            with patch("app.services.stream_service.get_stream_url", new=AsyncMock()) as mock_extract:
                t0 = time.perf_counter()
                info = await stream_service.get_cached_stream_info("dQw4w9WgXcQ", codec="opus")
                elapsed = time.perf_counter() - t0
                self.assertIsNotNone(info)
                self.assertEqual(info["ext"], "webm")
                self.assertLess(elapsed, 0.05)
                mock_extract.assert_not_awaited()

        asyncio.run(_run())

    def test_stream_extraction_singleflight_timeout_enforced(self):
        """Verify hung extractions abort cleanly at EXTRACTION_TIMEOUT_SECONDS instead of hanging 60s."""
        async def _slow_extract(*args, **kwargs):
            await asyncio.sleep(2.0)
            return None

        async def _run():
            with patch.object(stream_service, "EXTRACTION_TIMEOUT_SECONDS", 0.1), \
                 patch("app.services.stream_service.get_stream_url", side_effect=_slow_extract):
                t0 = time.perf_counter()
                res = await stream_service.get_cached_stream_info("slowVid1234", force_refresh=True)
                elapsed = time.perf_counter() - t0
                self.assertIsNone(res)
                self.assertLess(elapsed, 0.5)

        asyncio.run(_run())

    def test_player_js_single_click_and_watchdog_guards(self):
        """Verify player.js has YTBridge ground-truth check, autoplay reset, 8s stream watchdog, and eager AudioDSP resume."""
        js_player = (ROOT_DIR / "frontend" / "js" / "player.js").read_text(encoding="utf-8")

        # 1. YTBridge ground-truth state check & autoplay blocked recovery
        self.assertIn("isActuallyPlaying()", js_player)
        self.assertIn("_scheduleAutoplayCheck()", js_player)
        toggle_body = js_player.split("togglePlay() {")[1].split("async next()")[0]
        toggle_yt = toggle_body.split("if (this.activeEngine === 'yt') {")[1].split("if (!this.audio.src")[0]
        self.assertIn("YTBridge.isActuallyPlaying()", toggle_yt)

        # 2. Native <audio> error/no-source retry and homeFeed fallback in togglePlay
        self.assertIn("this.audio.error || this.audio.networkState === 3", toggle_body)
        self.assertIn("AppState.homeFeed", toggle_body)

        # 3. 8-second stream-start watchdog timer and cleanup
        play_body = js_player.split("async play(track) {")[1].split("playViaYTBridge(track")[0]
        self.assertIn("_streamWatchdogTimer = setTimeout", play_body)
        self.assertIn("this._clearStreamWatchdog()", play_body)
        self.assertIn("canplay", js_player)

        # 4. Synchronous AudioDSP resume BEFORE await buildStreamUrl
        pre_await_section = play_body.split("const streamSrc = this.buildStreamUrlSync(track)")[0]
        self.assertIn("AudioDSP.attachDeck", pre_await_section)
        self.assertIn("AudioDSP.ctx.resume()", pre_await_section)

    def test_ui_visualizer_removed_player_spacing_and_card_clipping(self):
        """Verify visualizer canvas is removed/disabled, player bar spacing updated, and track cards enforce paint clipping."""
        index_html = (ROOT_DIR / "frontend" / "index.html").read_text(encoding="utf-8")
        index_css = (ROOT_DIR / "frontend" / "css" / "index.css").read_text(encoding="utf-8")
        player_css = (ROOT_DIR / "frontend" / "css" / "player.css").read_text(encoding="utf-8")
        visualizer_js = (ROOT_DIR / "frontend" / "js" / "visualizer.js").read_text(encoding="utf-8")

        # 1. Floating visualizer canvas removed/disabled
        self.assertNotIn('<canvas id="visualizer-canvas"', index_html)
        self.assertIn("display: none !important;", index_css.split(".visualizer-canvas {")[1].split("}")[0])
        self.assertNotIn("requestAnimationFrame", visualizer_js)

        # 2. Full-width song-name-to-like layout extending to controls & wider play/pause button spacing
        track_text_block = player_css.split(".player-track-text {")[1].split("}")[0]
        self.assertIn("flex: 1;", track_text_block)
        track_info_block = player_css.split(".player-track-info {")[1].split("}")[0]
        self.assertNotIn("width: fit-content;", track_info_block)
        self.assertIn("margin: 0 8px;", player_css)

        # 3. Track-card and art container paint containment to prevent scaled image overflow
        card_block = index_css.split(".track-card {")[1].split("}")[0]
        self.assertIn("contain: layout paint;", card_block)
        self.assertIn("overflow: clip;", card_block)
        art_block = index_css.split(".track-card-art {")[1].split("}")[0]
        self.assertIn("contain: paint;", art_block)
        self.assertIn("border-radius: inherit;", art_block)


if __name__ == "__main__":
    unittest.main()
