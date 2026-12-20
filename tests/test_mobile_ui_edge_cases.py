"""
Unit tests for Mobile UI Touch Responsiveness, Hover Trap Prevention,
Audio Gesture Session Unlocking, and Playback State Machine Ground Truth.
"""

import subprocess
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

    def test_mobile_first_play_prewarm_and_two_stage_watchdog_recovery(self):
        """Execute player.js on a simulated mobile Safari/iOS device to verify reload prewarm, Stage-1 native retry, and Stage-2 YTBridge fallback."""
        node_script = r"""
const fs = require('fs');
const vm = require('vm');

function createMobileEnv(sharedStorage, options = {}) {
    const elements = {};
    const makeEl = (id) => {
        const classes = new Set();
        if (['lyrics-overlay', 'player-lang-switcher', 'lyrics-lang-switcher', 'lyrics-sheet-lang-section', 'player-bars-indicator', 'auth-overlay'].includes(id)) {
            classes.add('hidden');
        }
        const attrs = {};
        const listeners = {};
        return {
            id,
            textContent: '',
            innerHTML: '',
            style: {},
            dataset: {},
            value: '80',
            volume: 0.8,
            currentTime: 0,
            duration: 210,
            paused: true,
            readyState: options.initialReadyState ?? 0,
            networkState: 2,
            error: null,
            classList: {
                add: (...c) => c.forEach(x => classes.add(x)),
                remove: (...c) => c.forEach(x => classes.delete(x)),
                toggle: (c, force) => {
                    if (force === undefined) {
                        if (classes.has(c)) { classes.delete(c); return false; }
                        classes.add(c); return true;
                    }
                    if (force) classes.add(c); else classes.delete(c);
                    return force;
                },
                contains: (c) => classes.has(c),
            },
            setAttribute: (k, v) => {
                attrs[k] = String(v);
                if (k === 'src') elements[id]._src = String(v);
            },
            getAttribute: (k) => (k === 'src' ? (elements[id]._src || null) : (attrs[k] || null)),
            removeAttribute: (k) => {
                delete attrs[k];
                if (k === 'src') {
                    elements[id]._src = null;
                    elements[id]._rawSrc = '';
                }
            },
            addEventListener: (ev, fn) => {
                listeners[ev] = listeners[ev] || [];
                listeners[ev].push(fn);
            },
            dispatchEvent: (evName, payload = {}) => {
                (listeners[evName] || []).forEach(fn => fn(payload));
            },
            querySelector: () => null,
            querySelectorAll: () => [],
            closest: () => null,
            _rawSrc: '',
            get src() { return this._rawSrc; },
            set src(v) { this._rawSrc = String(v || ''); this._src = this._rawSrc; },
            loadCalls: 0,
            playCalls: [],
            load: function () { this.loadCalls += 1; },
            play: function () {
                const srcNow = this._rawSrc;
                this.playCalls.push(srcNow);
                if (options.blockAutoplay && !options.userClicked) {
                    this.paused = true;
                    const err = new Error('NotAllowedError');
                    err.name = 'NotAllowedError';
                    return Promise.reject(err);
                }
                this.paused = false;
                if (options.succeedOnRetry && srcNow.includes('_r=')) {
                    this.readyState = 4;
                    return Promise.resolve();
                }
                if (options.stallAlways || (options.stallFirst && !srcNow.includes('_r='))) {
                    this.readyState = 0;
                    return new Promise(() => {}); // stays pending until pause/src switch or timeout
                }
                this.readyState = 4;
                return Promise.resolve();
            },
            pause: function () {
                this.paused = true;
                this.dispatchEvent('pause');
            },
            canPlayType: (t) => (t.includes('mp4') ? 'probably' : ''),
        };
    };

    const ids = [
        'wave-native-audio', 'wave-standby-audio', 'wave-siug-vocal-audio',
        'btn-play', 'btn-prev', 'btn-next', 'btn-shuffle', 'btn-repeat',
        'btn-like', 'btn-lyrics', 'progress-container', 'progress-fill',
        'progress-thumb', 'time-current', 'time-duration', 'player-track-name',
        'player-artist', 'player-art-img', 'player-art', 'player-track-info',
        'player-bars-indicator', 'player-quality-badge', 'player-lang-switcher',
        'lyrics-overlay', 'lyrics-lang-switcher', 'lyrics-sheet-lang-switcher',
        'lyrics-sheet-lang-section', 'lyrics-artist', 'lyrics-art-img',
        'lyrics-art-frame', 'lyrics-progress-fill', 'lyrics-time-current',
        'lyrics-time-duration', 'btn-lyrics-play', 'btn-siug-play',
        'auth-overlay', 'queue-list', 'drawer-track-name', 'drawer-track-artist',
        'drawer-art-img', 'drawer-art-placeholder', 'drawer-title',
    ];
    ids.forEach(id => { elements[id] = makeEl(id); });

    const prewarmPayloads = [];
    const timerDelays = [];
    const docListeners = {};

    const scaledSetTimeout = (fn, ms, ...args) => {
        timerDelays.push(ms);
        const scaled = ms >= 1000 ? Math.max(10, Math.round(ms / 100)) : ms;
        return setTimeout(fn, scaled, ...args);
    };

    const sandbox = {
        console,
        setTimeout: scaledSetTimeout,
        clearTimeout,
        setInterval,
        clearInterval,
        requestAnimationFrame: () => 1,
        cancelAnimationFrame: () => {},
        URLSearchParams,
        encodeURIComponent,
        decodeURIComponent,
        Date,
        Math,
        Set,
        Map,
        Array,
        Object,
        JSON,
        Number,
        Boolean,
        String,
        isFinite,
        isNaN,
        parseInt,
        parseFloat,
        AppState: { isAuthenticated: true, user: { id: 'mob_user' } },
        localStorage: {
            getItem: (k) => (Object.prototype.hasOwnProperty.call(sharedStorage, k) ? sharedStorage[k] : null),
            setItem: (k, v) => { sharedStorage[k] = String(v); },
            removeItem: (k) => { delete sharedStorage[k]; },
        },
        navigator: {
            userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1',
            platform: 'iPhone',
            maxTouchPoints: 5,
        },
        window: {
            matchMedia: (q) => ({ matches: q.includes('coarse') }),
            location: { origin: 'https://wave.example.com' },
            addEventListener: () => {},
            removeEventListener: () => {},
        },
        document: {
            title: 'Wave — Music',
            visibilityState: 'visible',
            getElementById: (id) => elements[id] || null,
            querySelectorAll: () => [],
            createElement: (tag) => makeEl(tag),
            addEventListener: (ev, fn) => {
                docListeners[ev] = docListeners[ev] || [];
                docListeners[ev].push(fn);
            },
            body: { appendChild: () => {} },
            head: { appendChild: () => {} },
        },
        API: {
            baseUrl: '',
            get: () => Promise.resolve({}),
            post: (path, body) => {
                if (path === '/api/stream/prewarm') prewarmPayloads.push(body);
                return Promise.resolve({ cached: [], queued: body?.video_ids || [], proxy_degraded: false });
            },
        },
        AudioDSP: {
            isMobile: true,
            ctx: { state: 'suspended', resume: () => Promise.resolve() },
            siug: { enabled: false },
            resetTrackAnalysis: () => {},
            attachDeck: () => true,
        },
        escapeHtml: (s) => String(s || ''),
        formatDuration: (s) => `${Math.floor((s || 0) / 60)}:${String(Math.floor((s || 0) % 60)).padStart(2, '0')}`,
        safeCreateIcons: () => {},
        showToast: () => {},
        getTrackMetadata: (t) => ({ title: t.title || '', movie: '', language: '', artist: t.artist || '', subtitle: '' }),
    };
    sandbox.window.document = sandbox.document;
    sandbox.window.localStorage = sandbox.localStorage;
    sandbox.window.navigator = sandbox.navigator;

    const code = fs.readFileSync(process.argv[1], 'utf8') + '\nthis.__Player = Player; this.__YTBridge = YTBridge;';
    vm.runInNewContext(code, sandbox);

    return {
        Player: sandbox.__Player,
        YTBridge: sandbox.__YTBridge,
        elements,
        prewarmPayloads,
        timerDelays,
        triggerDomReady: () => (docListeners['DOMContentLoaded'] || []).forEach(fn => fn()),
    };
}

(async () => {
    const track1 = { video_id: 'mobTrack001', id: 'mobTrack001', title: 'First Song', artist: 'Artist', duration: 210 };
    const track2 = { video_id: 'mobTrack002', id: 'mobTrack002', title: 'Second Song', artist: 'Artist', duration: 200 };
    const storage = {
        wave_playback_state_mob_user: JSON.stringify({
            currentTrack: track1,
            queue: [track1, track2],
            queueIndex: 0,
            wasPlaying: false,
            shuffleEnabled: false,
            repeatMode: 'off',
            lyricsOpen: false,
        }),
    };

    // Case 1: Reload on mobile -> prewarms restored + next track immediately, skips premature audio.load(),
    // and tapping Play recovers via Stage-1 native audio retry without needing YTBridge.
    const env1 = createMobileEnv(storage, { stallFirst: true, succeedOnRetry: true });
    env1.triggerDomReady();
    await new Promise(r => setTimeout(r, 15));

    if (!env1.Player._isMobile) throw new Error('Expected _isMobile=true for iPhone UA');
    if (env1.prewarmPayloads.length < 1 || !env1.prewarmPayloads[0].video_ids.includes('mobTrack001')) {
        throw new Error('Expected restorePlaybackState to prewarm restored track immediately');
    }
    if (env1.prewarmPayloads[0].codec !== 'aac') {
        throw new Error(`Expected iOS mobile prewarm codec=aac, got ${env1.prewarmPayloads[0].codec}`);
    }
    if (env1.elements['wave-native-audio'].loadCalls !== 0) {
        throw new Error(`Expected mobile loadTrackFromStart to skip premature audio.load(), got ${env1.elements['wave-native-audio'].loadCalls}`);
    }

    // User taps Play -> Stage-1 retry fires at 6000ms and succeeds on native audio
    env1.Player.togglePlay();
    await new Promise(r => setTimeout(r, 80));

    if (env1.Player.activeEngine !== 'audio' || !env1.Player.isPlaying) {
        throw new Error('Expected Stage-1 mobile retry to succeed on native audio without switching to YTBridge');
    }
    const playCalls1 = env1.elements['wave-native-audio'].playCalls;
    if (playCalls1.length < 2 || !playCalls1[1].includes('_r=')) {
        throw new Error(`Expected Stage-1 cache-busted _r= retry, got ${JSON.stringify(playCalls1)}`);
    }
    if (!env1.timerDelays.includes(6000)) {
        throw new Error(`Expected 6000ms mobile Stage-1 watchdog delay, got ${JSON.stringify(env1.timerDelays)}`);
    }

    // Case 2: If both initial and Stage-1 retry stall on mobile, Stage-2 (7500ms) falls back to YTBridge automatically
    const env2 = createMobileEnv({}, { stallAlways: true });
    let ytStartedId = null;
    env2.YTBridge.play = (id) => { ytStartedId = id; env2.YTBridge.active = true; };
    env2.triggerDomReady();
    env2.Player.play(track1);
    await new Promise(r => setTimeout(r, 200));

    if (env2.Player.activeEngine !== 'yt' || ytStartedId !== 'mobTrack001') {
        throw new Error(`Expected Stage-2 fallback to YTBridge for mobTrack001, got engine=${env2.Player.activeEngine}, yt=${ytStartedId}`);
    }
    if (!env2.timerDelays.includes(6000) || !env2.timerDelays.includes(7500)) {
        throw new Error(`Expected 6000ms Stage-1 and 7500ms Stage-2 delays, got ${JSON.stringify(env2.timerDelays)}`);
    }

    console.log(JSON.stringify({ ok: true }));
})().catch(err => {
    console.error(err);
    process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(self.root_dir / "frontend" / "js" / "player.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"Mobile Node test failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn('"ok":true', proc.stdout.strip())

    def test_no_song_image_hover_expand_or_ytimg_fallbacks(self):
        """Verify song artwork never expands on hover and frontend never constructs YouTube thumbnail URLs."""
        css_index = (self.root_dir / "frontend" / "css" / "index.css").read_text(encoding="utf-8")
        css_player = (self.root_dir / "frontend" / "css" / "player.css").read_text(encoding="utf-8")

        for forbidden_css in (
            ".track-card:hover .track-card-art img {\n        transform: scale(",
            ".album-card:hover .album-card-art img {\n    transform: scale(",
            ".playlist-card:hover .playlist-card-cover img {\n        transform: scale(",
            ".player-track-info:hover .player-art {\n    transform: scale(",
        ):
            self.assertNotIn(forbidden_css, css_index)
            self.assertNotIn(forbidden_css, css_player)

        for js_name in ("app.js", "player.js", "lyrics.js", "library.js", "extract.js", "pair.js"):
            js_text = (self.root_dir / "frontend" / "js" / js_name).read_text(encoding="utf-8")
            self.assertNotIn("https://i.ytimg.com/", js_text, f"{js_name} must not construct YouTube thumbnails")
            self.assertNotIn("img.youtube.com", js_text, f"{js_name} must not construct YouTube thumbnails")

    def test_artwork_image_endpoint_and_ytimg_sanitization(self):
        """Verify /api/search/artwork/image redirects to official art (never ytimg) and returns 404 on miss."""
        from unittest.mock import AsyncMock, patch
        from fastapi.testclient import TestClient
        from app.main import app
        from app.services.artwork_service import is_youtube_thumbnail_url, sanitize_artwork_url

        self.assertTrue(is_youtube_thumbnail_url("https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"))
        self.assertTrue(is_youtube_thumbnail_url("https://img.youtube.com/vi/dQw4w9WgXcQ/mqdefault.jpg"))
        self.assertEqual(sanitize_artwork_url("https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"), "")
        self.assertEqual(
            sanitize_artwork_url("https://is1-ssl.mzstatic.com/image/thumb/600x600bb.jpg"),
            "https://is1-ssl.mzstatic.com/image/thumb/600x600bb.jpg",
        )

        with patch("app.routes.search.get_official_artwork", new=AsyncMock(return_value="https://is1-ssl.mzstatic.com/image/thumb/600x600bb.jpg")):
            with TestClient(app) as client:
                res = client.get("/api/search/artwork/image?title=Coolie&subtitle=Coolie%20%E2%80%A2%20Tamil", follow_redirects=False)
                self.assertEqual(res.status_code, 302)
                self.assertEqual(res.headers.get("location"), "https://is1-ssl.mzstatic.com/image/thumb/600x600bb.jpg")

        with patch("app.routes.search.get_official_artwork", new=AsyncMock(return_value=None)):
            with TestClient(app) as client:
                res_miss = client.get("/api/search/artwork/image?title=UnknownSongXYZ", follow_redirects=False)
                self.assertEqual(res_miss.status_code, 404)


if __name__ == '__main__':
    unittest.main()
