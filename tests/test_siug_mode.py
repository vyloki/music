"""
Unit tests for Siug (Sing-Along / Karaoke) Mode UI, Web Audio Mid-Side DSP,
and teleprompter lyric cue integration.
"""

import unittest
from pathlib import Path


class TestSiugMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root_dir = Path(__file__).resolve().parent.parent
        cls.index_html = (cls.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        cls.player_css = (cls.root_dir / "frontend" / "css" / "player.css").read_text(encoding="utf-8")
        cls.audio_dsp_js = (cls.root_dir / "frontend" / "js" / "audio_dsp.js").read_text(encoding="utf-8")
        cls.player_js = (cls.root_dir / "frontend" / "js" / "player.js").read_text(encoding="utf-8")
        cls.lyrics_js = (cls.root_dir / "frontend" / "js" / "lyrics.js").read_text(encoding="utf-8")

    def test_siug_html_controls_present(self):
        """Verify all Siug entry points and control bar elements exist in index.html."""
        required_ids = [
            "btn-siug",
            "btn-siug-mode",
            "siug-control-bar",
            "siug-status-label",
            "siug-countdown",
            "btn-siug-play",
            "siug-vocal-guide",
            "siug-vocal-guide-val",
            "btn-siug-deep",
            "btn-siug-sync-minus",
            "btn-siug-sync-plus",
            "btn-siug-exit",
            "lyrics-sheet-siug",
            "lyrics-sheet-siug-text",
        ]
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', self.index_html, f"Missing Siug element: #{dom_id}")

    def test_siug_css_rules_and_mobile_targets(self):
        """Verify Siug fullscreen teleprompter styles and mobile >=44px tap targets."""
        self.assertIn(".lyrics-overlay.siug-active", self.player_css)
        self.assertIn(".lyrics-overlay.siug-active .lyrics-line.is-past", self.player_css)
        self.assertIn(".siug-control-bar", self.player_css)
        self.assertIn("min-height: 44px;", self.player_css)

    def test_audio_dsp_mid_side_and_mono_fallback(self):
        """Verify AudioDSP implements phase-coherent Mid-Side matrix, bass/air keep, and mono notch fallback."""
        self.assertIn("createChannelSplitter(2)", self.audio_dsp_js)
        self.assertIn("createChannelMerger(2)", self.audio_dsp_js)
        self.assertIn("bassLp1.frequency.value = 175", self.audio_dsp_js)
        self.assertIn("airHp.frequency.value = 6800", self.audio_dsp_js)
        self.assertIn("setSiugMode", self.audio_dsp_js)
        self.assertIn("setSiugVocalGuide", self.audio_dsp_js)
        self.assertIn("setSiugDeepIsolation", self.audio_dsp_js)
        self.assertIn("_startMonoDetector", self.audio_dsp_js)
        self.assertIn("midMonoNotchGain", self.audio_dsp_js)

    def test_player_and_lyrics_siug_wiring(self):
        """Verify Player and Lyrics wire Siug mode, wake lock, DRM notices, and countdown cues."""
        self.assertIn("setSiugMode(enabled)", self.player_js)
        self.assertIn("toggleSiugMode()", self.player_js)
        self.assertIn("updateSiugStatusUI()", self.player_js)
        self.assertIn("resetTrackAnalysis()", self.player_js)
        self.assertIn("startSiugPreparation(", self.player_js)
        self.assertIn("_activateSiugStems(", self.player_js)
        self.assertIn("_teardownSiugStems(", self.player_js)
        self.assertIn("setSiugStemBypass", self.audio_dsp_js)
        self.assertIn("attachVocalGuideDeck", self.audio_dsp_js)
        self.assertIn("siug-countdown", self.lyrics_js)
        self.assertIn("is-past", self.lyrics_js)

    def test_youtube_service_modern_extractors(self):
        """Verify youtube_service configures Node.js JS runtime, visionos client, and pytubefix fallback."""
        from app.services.youtube_service import get_stream_opts, _get_node_binary
        node_bin = _get_node_binary()
        self.assertTrue(node_bin, "Node.js binary should be detected for yt-dlp EJS runtime")
        opts = get_stream_opts("opus")
        self.assertIn("js_runtimes", opts)
        self.assertIn("visionos", opts["extractor_args"]["youtube"]["player_client"])

    def test_siug_routes_and_range_streaming(self):
        """Verify /api/siug/status, invalid ID 400 validation, and 206 Partial Content stem streaming."""
        import shutil
        from fastapi.testclient import TestClient
        from app.main import app
        from app.services.siug_separator_service import _track_cache_dir

        test_id = "__test_siug_route_001__"
        cache_dir = _track_cache_dir(test_id)
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            (cache_dir / "inst.m4a").write_bytes(b"0123456789ABCDEF" * 4)
            (cache_dir / "vocals.m4a").write_bytes(b"FEDCBA9876543210" * 4)

            with TestClient(app) as client:
                bad_res = client.get("/api/siug/status/bad$id!")
                self.assertEqual(bad_res.status_code, 400)

                st_res = client.get(f"/api/siug/status/{test_id}")
                self.assertEqual(st_res.status_code, 200)
                st_data = st_res.json()
                self.assertEqual(st_data["status"], "ready")
                self.assertEqual(st_data["phase"], "ready")
                self.assertEqual(st_data["inst_url"], f"/api/siug/stem/{test_id}/inst")

                range_res = client.get(
                    f"/api/siug/stem/{test_id}/inst",
                    headers={"Range": "bytes=0-15"},
                )
                self.assertEqual(range_res.status_code, 206)
                self.assertEqual(len(range_res.content), 16)
                self.assertEqual(range_res.headers.get("accept-ranges"), "bytes")
        finally:
            shutil.rmtree(cache_dir, ignore_errors=True)

    def test_siug_onnx_separation_math(self):
        """Verify inbuilt MDX-Net ONNX separator runs cleanly on synthetic stereo audio without NaNs."""
        import numpy as np
        from app.services.siug_separator_service import (
            MODEL_FILENAME,
            MODELS_DIR,
            SAMPLE_RATE,
            _get_onnx_session,
            _mdx_separate_array,
        )

        model_path = MODELS_DIR / MODEL_FILENAME
        self.assertTrue(model_path.exists(), f"Missing Siug ONNX model at {model_path}")

        t = np.linspace(0, 2.0, SAMPLE_RATE * 2, endpoint=False, dtype=np.float32)
        stereo = np.vstack([0.3 * np.sin(2 * np.pi * 440 * t), 0.3 * np.sin(2 * np.pi * 440 * t)])
        sess = _get_onnx_session(model_path)
        inst, vocals = _mdx_separate_array(stereo, sess)

        self.assertEqual(inst.shape, stereo.shape)
        self.assertEqual(vocals.shape, stereo.shape)
        self.assertFalse(np.isnan(inst).any())
        self.assertFalse(np.isnan(vocals).any())

    def test_high_quality_format_scoring_and_siug_source_fixes(self):
        """Verify high-bitrate formats beat low-bitrate streams, Apple Music Siug uses filter_mode, and bounded 256KB Range fallback exists."""
        yt_src = (self.root_dir / "app" / "services" / "youtube_service.py").read_text(encoding="utf-8")
        siug_src = (self.root_dir / "app" / "services" / "siug_separator_service.py").read_text(encoding="utf-8")
        stream_src = (self.root_dir / "app" / "routes" / "stream.py").read_text(encoding="utf-8")
        extract_src = (self.root_dir / "app" / "routes" / "extract.py").read_text(encoding="utf-8")

        self.assertIn("quality_tier = 500.0 if abr >= 96", yt_src)
        self.assertIn("_is_direct_progressive", yt_src)
        self.assertIn('filter_mode="song"', siug_src)
        self.assertNotIn('filter_type="song"', siug_src)
        self.assertIn("_ytdlp_download_audio_sync", siug_src)
        self.assertIn("_try_bounded_chunked_stream", stream_src)
        self.assertIn("Access-Control-Allow-Origin", extract_src)
        self.assertIn("this.ensureGraph(true);", self.audio_dsp_js)
        self.assertIn("_siugVocalAudio.src = silentWav;", self.player_js)


if __name__ == "__main__":
    unittest.main()
