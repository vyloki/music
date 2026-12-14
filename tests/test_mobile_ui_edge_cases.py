"""
Unit tests for Mobile UI Touch Responsiveness, Hover Trap Prevention,
Audio Gesture Session Unlocking, and Playback State Machine Ground Truth.
"""

import unittest
import re
from pathlib import Path
from scripts.mobile_ui_edge_tester import MobileUIEdgeTester


class TestMobileUIEdgeCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root_dir = Path(__file__).resolve().parent.parent
        cls.tester = MobileUIEdgeTester(cls.root_dir)
        cls.index_css = (cls.root_dir / "frontend" / "css" / "index.css").read_text(encoding="utf-8")
        cls.player_css = (cls.root_dir / "frontend" / "css" / "player.css").read_text(encoding="utf-8")
        cls.js_player = (cls.root_dir / "frontend" / "js" / "player.js").read_text(encoding="utf-8")
        cls.js_app = (cls.root_dir / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
        cls.index_html = (cls.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")

    def test_automated_scanner_zero_critical_issues(self):
        """Verify the automated edge tester detects 0 critical or warning issues."""
        issues = self.tester.run_all_checks()
        critical_or_warnings = [i for i in issues if i.severity in ("CRITICAL", "WARNING")]
        self.assertEqual(len(critical_or_warnings), 0, f"Unexpected UI edge issues: {critical_or_warnings}")

    def test_hover_trap_safeguards_for_touchscreens(self):
        """Ensure .track-card-play is not hidden behind un-gated :hover on mobile touchscreens."""
        self.assertIn("@media (hover: hover) and (pointer: fine)", self.index_css)
        self.assertIn("@media (hover: none)", self.index_css)
        
        # In touchscreens, track-card-play must have opacity: 0.95 or 1 and pointer-events: auto
        touch_block_idx = self.index_css.find("@media (hover: none)")
        self.assertNotEqual(touch_block_idx, -1)
        touch_block = self.index_css[touch_block_idx:touch_block_idx + 600]
        self.assertIn(".track-card-play", touch_block)
        self.assertIn("opacity: 0.95", touch_block)
        self.assertIn("pointer-events: auto", touch_block)

    def test_touch_action_manipulation_applied(self):
        """Ensure touch-action: manipulation is applied to eliminate the 300ms mobile click delay."""
        self.assertIn("touch-action: manipulation", self.index_css)
        self.assertIn("touch-action: manipulation", self.player_css)

    def test_cursor_pointer_on_cards_for_ios_webkit(self):
        """Verify .track-card and .track-card-art have cursor: pointer for iOS Safari click delivery."""
        card_start = self.index_css.find(".track-card {")
        self.assertNotEqual(card_start, -1)
        card_block = self.index_css[card_start:card_start + 400]
        self.assertIn("cursor: pointer;", card_block)
        self.assertIn("touch-action: manipulation;", card_block)

    def test_audio_unlock_primes_native_audio(self):
        """Verify unlockAudio in player.js actually primes the audio element and removes event listeners."""
        self.assertIn("const unlockAudio = () => {", self.js_player)
        unlock_body = self.js_player.split("const unlockAudio = () => {")[1].split("window.addEventListener('click'")[0]
        self.assertIn("data:audio/wav;base64", unlock_body)
        self.assertIn("this.audio.play()", unlock_body)
        self.assertIn("this.audio.pause()", unlock_body)
        self.assertIn("window.removeEventListener", unlock_body)

    def test_toggle_play_uses_audio_paused_ground_truth(self):
        """Verify togglePlay inspects this.audio.paused rather than synthetic state to avoid double-tap bugs."""
        toggle_body = self.js_player.split("togglePlay() {")[1].split("async next()")[0]
        self.assertIn("const isPaused = this.audio.paused;", toggle_body)
        self.assertIn("if (isPaused)", toggle_body)

    def test_play_track_pauses_before_src_assignment(self):
        """Verify play(track) calls audio.pause() prior to audio.src assignment to eliminate WebKit AbortError."""
        pre_src = self.js_player.split("this.audio.src = streamSrc;")[0][-200:]
        self.assertIn("this.audio.pause();", pre_src)

    def test_loading_lockout_cleared_on_rejection(self):
        """Verify _currentLoadingId is reset to null when playback is rejected or fails."""
        play_body = self.js_player.split("async play(track) {")[1].split("playViaYTBridge(track")[0]
        self.assertIn("this._currentLoadingId = null;", play_body)

    def test_single_click_playback_and_fallback_race_guards(self):
        """Verify synchronous stream URL resolution, unlockAudio src guard, and onError YTBridge guard."""
        self.assertIn("buildStreamUrlSync(track)", self.js_player)
        self.assertIn("this.buildStreamUrlSync(track) || await this.buildStreamUrl(track)", self.js_player)
        unlock_body = self.js_player.split("const unlockAudio = () => {")[1].split("window.addEventListener('click'")[0]
        self.assertIn("this.audio.src === silentWav", unlock_body)
        self.assertIn("this.ensureYTBridge()", unlock_body)
        on_error_body = self.js_player.split("onError(e) {")[1].split("updateTrackUI(track)")[0]
        self.assertIn("this.activeEngine === 'yt'", on_error_body)
        self.assertIn("!this.audio?.getAttribute('src')", on_error_body)

    def test_track_cards_have_aria_role_button(self):
        """Verify track cards rendered in app.js declare role='button' and keyboard event handlers."""
        render_block = self.js_app.split("function renderTrackCards")[1].split("function playSingleTrack")[0]
        self.assertIn('role="button"', render_block)
        self.assertIn('tabindex="0"', render_block)
        self.assertIn('onkeydown=', render_block)

    def test_viewport_meta_fit_cover(self):
        """Verify viewport-fit=cover is configured for safe area insets on mobile notch devices."""
        self.assertIn('viewport-fit=cover', self.index_html)

    def test_unlock_audio_does_not_race_direct_song_taps(self):
        """Verify unlockAudio uses bubble-phase click/touchend (not touchstart/pointerdown) and skips direct play triggers."""
        unlock_section = self.js_player.split("const unlockAudio = () => {")[1].split("// Background audio recovery")[0]
        self.assertNotIn("addEventListener('touchstart'", unlock_section)
        self.assertNotIn("addEventListener('pointerdown'", unlock_section)
        self.assertIn("isDirectPlayTrigger", unlock_section)
        self.assertIn("capture: false", unlock_section)

    def test_hover_rules_gated_for_touch_single_tap(self):
        """Verify .track-row and .track-card hover effects are gated behind @media (hover: hover) and (pointer: fine)."""
        self.assertIn("@media (hover: hover) and (pointer: fine) {\n    .track-row:hover", self.index_css)
        self.assertIn("@media (hover: hover) and (pointer: fine) {\n    .track-card:hover", self.index_css)
        self.assertIn('class="track-row" role="button" tabindex="0"', self.js_app)

    def test_mobile_page_opening_and_pair_drawer_layering(self):
        """Verify mobile profile tap does not blank pages and Pair/Connect drawers layer above lyrics overlay."""
        # 1. Mobile nav-item listener skips 'profile' and navigateTo guards missing/non-page targets
        self.assertIn("if (item.dataset.page === 'profile') return;", self.js_app)
        self.assertIn("if (!page || page === 'profile') return;", self.js_app)
        self.assertIn("const targetPage = document.getElementById(`page-${page}`);", self.js_app)
        self.assertIn("if (!targetPage) return;", self.js_app)
        self.assertIn("mainContent.scrollTop = 0;", self.js_app)
        self.assertIn("hash.startsWith('#playlist')", self.js_app)

        # 2. Mobile drawers layer above .lyrics-overlay (z-index 150/160) with top: auto
        mobile_css = self.index_css.split("@media (max-width: 768px)", 1)[1]
        self.assertIn("top: auto;", mobile_css)
        self.assertIn("z-index: 185;", mobile_css)
        pair_receiver_css = self.index_css.split(".pair-receiver-overlay {", 1)[1]
        self.assertIn("z-index: 240;", pair_receiver_css)
        pair_mobile_css = self.index_css.rsplit("@media (max-width: 768px)", 1)[1]
        self.assertIn("z-index: 185;", pair_mobile_css)
        self.assertIn(".pair-modal-card", pair_mobile_css)

    def test_mediasession_enforces_prev_next_song_over_10s_skip(self):
        """Verify MediaSession registers previoustrack/nexttrack and clears seekto/seekbackward/seekforward."""
        ms_block = self.js_player.split("setupMediaSession() {")[1].split("updateMediaSession(track)")[0]
        self.assertIn("setActionHandler('previoustrack'", ms_block)
        self.assertIn("setActionHandler('nexttrack'", ms_block)
        self.assertIn("setActionHandler('seekto', null)", ms_block)
        self.assertIn("setActionHandler('seekbackward', null)", ms_block)
        self.assertIn("setActionHandler('seekforward', null)", ms_block)
        self.assertIn('id="btn-lyrics-prev" title="Previous Song"', self.index_html)
        self.assertIn('id="btn-lyrics-next" title="Next Song"', self.index_html)

    def test_mobile_background_lockscreen_continuity_guards(self):
        """Verify mobile keeps single unlocked audio deck, wider watchdog, and flicker-free track switch."""
        prebuf_body = self.js_player.split("async prebufferNextTrack() {")[1].split("_activatePrebufferedDeck(")[0]
        self.assertIn("if (this._isMobile || this.activeEngine !== 'audio')", prebuf_body)
        activate_body = self.js_player.split("_activatePrebufferedDeck(nextIdx, nextTrack) {")[1].split("async updateQualityBadge")[0]
        self.assertIn("if (this._isMobile) return false;", activate_body)
        play_body = self.js_player.split("async play(track) {")[1].split("playViaYTBridge(track")[0]
        self.assertIn("this._isMobile", play_body)
        self.assertIn("this._recordProxyFailure(!this._isMobile)", play_body)
        pause_ev = self.js_player.split("deck.addEventListener('pause'")[1].split("deck.addEventListener('error'")[0]
        self.assertIn("if (!this._currentLoadingId)", pause_ev)
        self.assertIn("this.onPlayState(false);", pause_ev.split("if (!this._currentLoadingId)")[1])


if __name__ == '__main__':
    unittest.main()
