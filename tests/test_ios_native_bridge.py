"""
Regression checks for the Capacitor iOS native YouTube extractor, loopback proxy,
and lock-screen AVPlayer bridge.
"""

import json
import plistlib
import unittest
from pathlib import Path


class TestIOSNativeBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parent.parent
        cls.cap_root = json.loads((cls.root / "capacitor.config.json").read_text(encoding="utf-8"))
        cls.cap_ios = json.loads((cls.root / "ios" / "App" / "App" / "capacitor.config.json").read_text(encoding="utf-8"))
        cls.swift_bridge = (cls.root / "ios" / "App" / "App" / "WaveNativeAudio.swift").read_text(encoding="utf-8")
        cls.storyboard = (cls.root / "ios" / "App" / "App" / "Base.lproj" / "Main.storyboard").read_text(encoding="utf-8")
        cls.pbxproj = (cls.root / "ios" / "App" / "App.xcodeproj" / "project.pbxproj").read_text(encoding="utf-8")
        cls.player_js = (cls.root / "frontend" / "js" / "player.js").read_text(encoding="utf-8")
        with (cls.root / "ios" / "App" / "App" / "Info.plist").open("rb") as f:
            cls.info_plist = plistlib.load(f)

    def test_capacitor_points_to_render_deployment(self):
        self.assertEqual(self.cap_root.get("server", {}).get("url"), "https://waveorigin.onrender.com")
        self.assertEqual(self.cap_ios.get("server", {}).get("url"), "https://waveorigin.onrender.com")

    def test_info_plist_enables_background_audio(self):
        self.assertIn("audio", self.info_plist.get("UIBackgroundModes", []))

    def test_storyboard_and_pbxproj_wire_native_bridge(self):
        self.assertIn('customClass="WaveBridgeViewController"', self.storyboard)
        self.assertIn('customModule="App"', self.storyboard)
        self.assertIn("WaveNativeAudio.swift in Sources", self.pbxproj)

    def test_swift_bridge_contains_extractor_proxy_and_remote_controls(self):
        for symbol in (
            "class WaveYouTubeExtractor",
            "class WaveLoopbackProxy",
            "class WaveNativeAudioController",
            "class WaveBridgeViewController",
            "AVPlayer",
            "MPNowPlayingInfoCenter",
            "nextTrackCommand.isEnabled = true",
            "previousTrackCommand.isEnabled = true",
            "skipForwardCommand.isEnabled = false",
            "skipBackwardCommand.isEnabled = false",
            "window.WaveNativePlayer",
        ):
            self.assertIn(symbol, self.swift_bridge)

    def test_player_js_supports_native_ios_bridge_cleanly(self):
        for symbol in (
            "_hasNativePlayer()",
            "_shouldUseNativePlayer(track)",
            "_bindNativePlayerEvents()",
            "window.__waveNativeOnEvent",
            "window.WaveNativePlayer.play(",
            "window.WaveNativePlayer.prewarm(ids)",
            "window.WaveNativePlayer.updateMetadata(",
        ):
            self.assertIn(symbol, self.player_js)
        self.assertIn("player.js?v=15.9", (self.root / "frontend" / "index.html").read_text(encoding="utf-8"))
