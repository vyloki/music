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
        self.assertIn("siug-countdown", self.lyrics_js)
        self.assertIn("is-past", self.lyrics_js)


if __name__ == "__main__":
    unittest.main()
