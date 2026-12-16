"""
Regression tests for persisting the current playing song across page refreshes
and reloading it cleanly from 0:00 (including queue, lyrics overlay, autoplay
blocking fallback, paused reload, unload teardown guard, and user scoping).
"""

import subprocess
import unittest
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent


class TestPlayerRefreshPersistence(unittest.TestCase):
    def test_playback_persists_and_restores_across_refresh_from_start(self):
        """
        Execute frontend/js/player.js across simulated browser refreshes to verify:
        1. Playing a track persists currentTrack, queue, queueIndex, shuffle, repeat, and lyricsOpen.
        2. Refreshing while playing restores the song, queue, and open lyrics overlay and starts from 0:00.
        3. Unload teardown pause events do not overwrite wasPlaying: true.
        4. Browser autoplay block (NotAllowedError) keeps song loaded at 0:00 ready for 1-click Play.
        5. Refreshing while paused restores song at 0:00 without auto-playing (even if stream errors).
        6. User-scoped storage isolates accounts and resetSessionState() clears active player UI.
        """
        node_script = r"""
const fs = require('fs');
const vm = require('vm');

function createDomEnv(sharedStorage, options = {}) {
    const elements = {};
    const makeEl = (id) => {
        const classes = new Set();
        if (id === 'lyrics-overlay' || id === 'player-lang-switcher' || id === 'lyrics-lang-switcher' || id === 'lyrics-sheet-lang-section' || id === 'player-bars-indicator' || id === 'auth-overlay') {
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
            duration: 280,
            paused: true,
            readyState: 4,
            networkState: 1,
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
            _listeners: listeners,
            _rawSrc: '',
            get src() { return this._rawSrc; },
            set src(v) { this._rawSrc = String(v || ''); this._src = this._rawSrc; },
            loadCalls: 0,
            load: function () { this.loadCalls += 1; },
            play: function () {
                if (options.blockAutoplay && !options.userClicked) {
                    this.paused = true;
                    const err = new Error('play() failed because the user did not interact with the document first');
                    err.name = 'NotAllowedError';
                    return Promise.reject(err);
                }
                this.paused = false;
                return Promise.resolve();
            },
            pause: function () {
                this.paused = true;
                this.dispatchEvent('pause');
            },
            canPlayType: () => 'probably',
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

    const windowListeners = {};
    const docListeners = {};
    let lyricsLoadCount = 0;
    let attachDeckCalls = 0;

    const sandbox = {
        console,
        setTimeout,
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
        AppState: {
            isAuthenticated: true,
            user: { id: options.userId || 'user_123', username: 'lokesh' },
        },
        localStorage: {
            getItem: (k) => (Object.prototype.hasOwnProperty.call(sharedStorage, k) ? sharedStorage[k] : null),
            setItem: (k, v) => { sharedStorage[k] = String(v); },
            removeItem: (k) => { delete sharedStorage[k]; },
        },
        navigator: { userAgent: 'Chrome', platform: 'MacIntel', maxTouchPoints: 0 },
        window: {
            matchMedia: () => ({ matches: false }),
            location: { origin: 'http://localhost:8000' },
            addEventListener: (ev, fn) => {
                windowListeners[ev] = windowListeners[ev] || [];
                windowListeners[ev].push(fn);
            },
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
            post: () => Promise.resolve({}),
        },
        Lyrics: {
            currentTrackId: null,
            init: () => {},
            applySelectedFont: () => {},
            loadLyrics: (t) => {
                lyricsLoadCount += 1;
                sandbox.Lyrics.currentTrackId = t.video_id;
            },
            syncToTime: () => {},
            closeFontDropdown: () => {},
        },
        AudioDSP: {
            isMobile: false,
            ctx: { state: options.dspRunning ? 'running' : 'suspended', resume: () => Promise.resolve() },
            siug: { enabled: false },
            resetTrackAnalysis: () => {},
            attachDeck: () => { attachDeckCalls += 1; return true; },
        },
        escapeHtml: (s) => String(s || ''),
        formatDuration: (s) => {
            if (!s || isNaN(s) || s <= 0) return '--:--';
            const m = Math.floor(s / 60);
            const sec = Math.floor(s % 60);
            return `${m}:${String(sec).padStart(2, '0')}`;
        },
        safeCreateIcons: () => {},
        showToast: () => {},
        getTrackMetadata: (t) => ({
            title: t.track_name || t.title || '',
            movie: t.movie || '',
            language: t.language || '',
            artist: t.artist || '',
            subtitle: t.subtitle || '',
        }),
    };
    sandbox.window.document = sandbox.document;
    sandbox.window.localStorage = sandbox.localStorage;
    sandbox.window.navigator = sandbox.navigator;

    const code = fs.readFileSync(process.argv[1], 'utf8') + '\nthis.__Player = Player; this.__YTBridge = YTBridge;';
    vm.runInNewContext(code, sandbox);

    return {
        sandbox,
        Player: sandbox.__Player,
        YTBridge: sandbox.__YTBridge,
        elements,
        windowListeners,
        docListeners,
        getLyricsLoadCount: () => lyricsLoadCount,
        getAttachDeckCalls: () => attachDeckCalls,
        triggerDomReady: () => (docListeners['DOMContentLoaded'] || []).forEach(fn => fn()),
        triggerUnload: () => (windowListeners['beforeunload'] || []).forEach(fn => fn()),
    };
}

(async () => {
    const sharedStorage = {};

    const track1 = {
        video_id: 'arabicKutthu01',
        title: 'Arabic Kutthu',
        track_name: 'Arabic Kutthu',
        artist: 'Anirudh Ravichander, Jonita Gandhi',
        movie: 'Beast',
        duration: 280,
        thumbnail: 'https://example.com/arabic.jpg',
    };
    const track2 = {
        video_id: 'manasilaayo02',
        title: 'Manasilaayo',
        track_name: 'Manasilaayo',
        artist: 'Anirudh Ravichander',
        movie: 'Vettaiyan',
        duration: 230,
        thumbnail: 'https://example.com/mana.jpg',
    };

    // --- Session 1: User plays Arabic Kutthu, opens lyrics, advances to 9s, refreshes ---
    const s1 = createDomEnv(sharedStorage, { userId: 'user_A', dspRunning: true });
    s1.triggerDomReady();
    s1.Player.setQueue([track1, track2], 0);
    await s1.Player.play(track1);
    s1.Player.audio.currentTime = 9;
    s1.Player.toggleLyrics(); // Opens #lyrics-overlay
    s1.Player.toggleShuffle();
    s1.Player.toggleRepeat(); // 'all'

    // Simulate browser unload (including teardown pause event after beforeunload)
    s1.triggerUnload();
    s1.Player.audio.pause();

    const rawSaved = sharedStorage['wave_playback_state_user_A'];
    if (!rawSaved) throw new Error('Expected wave_playback_state_user_A to be saved');
    const parsedSaved = JSON.parse(rawSaved);
    if (parsedSaved.currentTrack.video_id !== 'arabicKutthu01') throw new Error('Saved track mismatch');
    if (parsedSaved.wasPlaying !== true) throw new Error('Unload pause event clobbered wasPlaying=true');
    if (parsedSaved.lyricsOpen !== true) throw new Error('Expected lyricsOpen=true');
    if (parsedSaved.queue.length !== 2) throw new Error('Expected 2 queued tracks');
    if (parsedSaved.shuffleEnabled !== true || parsedSaved.repeatMode !== 'all') throw new Error('Expected shuffle/repeat saved');

    // --- Session 2: Fresh page load (autoplay allowed) -> loads & starts from 0:00 ---
    const s2 = createDomEnv(sharedStorage, { userId: 'user_A', dspRunning: true });
    s2.triggerDomReady();
    await new Promise(r => setTimeout(r, 30));

    if (!s2.Player.currentTrack || s2.Player.currentTrack.video_id !== 'arabicKutthu01') {
        throw new Error('Refresh did not restore currentTrack');
    }
    if (s2.Player.queue.length !== 2 || s2.Player.queueIndex !== 0) {
        throw new Error('Refresh did not restore queue and queueIndex');
    }
    if (s2.Player.shuffleEnabled !== true || s2.Player.repeatMode !== 'all') {
        throw new Error('Refresh did not restore shuffle/repeat');
    }
    if (s2.elements['lyrics-overlay'].classList.contains('hidden')) {
        throw new Error('Refresh did not restore open lyrics overlay');
    }
    if (s2.getLyricsLoadCount() !== 1) {
        throw new Error(`Expected lyrics to load once on restore, got ${s2.getLyricsLoadCount()}`);
    }
    if (s2.elements['player-track-name'].textContent !== 'Arabic Kutthu') {
        throw new Error(`Unexpected player bar title: ${s2.elements['player-track-name'].textContent}`);
    }
    if (s2.elements['time-current'].textContent !== '0:00' || s2.Player.audio.currentTime !== 0) {
        throw new Error('Restored song must start from 0:00');
    }
    if (!s2.Player.isPlaying) {
        throw new Error('Expected restored song to play when autoplay is allowed');
    }

    // --- Session 3: Refresh when browser blocks autoplay (NotAllowedError) ---
    const opts3 = { userId: 'user_A', blockAutoplay: true, userClicked: false, dspRunning: false };
    const s3 = createDomEnv(sharedStorage, opts3);
    s3.triggerDomReady();
    await new Promise(r => setTimeout(r, 30));

    if (!s3.Player.currentTrack || s3.Player.currentTrack.video_id !== 'arabicKutthu01') {
        throw new Error('Autoplay-blocked refresh lost currentTrack');
    }
    if (!s3.Player.audio.getAttribute('src') || !s3.Player.audio.getAttribute('src').includes('/api/stream/arabicKutthu01')) {
        throw new Error('Autoplay-blocked refresh did not load stream src from start');
    }
    if (s3.Player.isPlaying !== false || s3.Player.isLoading !== false) {
        throw new Error('Autoplay-blocked refresh must cleanly show paused Play state');
    }
    if (s3.getAttachDeckCalls() !== 0) {
        throw new Error('AudioDSP.attachDeck must wait for user gesture during fromRestore when ctx is suspended');
    }
    if (s3.getLyricsLoadCount() !== 1) {
        throw new Error('Lyrics should still load on autoplay-blocked refresh');
    }
    // User clicks Play -> starts playing immediately from 0:00 and attaches AudioDSP
    opts3.userClicked = true;
    s3.Player.togglePlay();
    await new Promise(r => setTimeout(r, 20));
    if (!s3.Player.isPlaying) {
        throw new Error('1-click Play after autoplay-blocked refresh did not start playback');
    }
    if (s3.getAttachDeckCalls() < 1) {
        throw new Error('AudioDSP.attachDeck was not attached on user Play click');
    }

    // --- Session 4: Refresh while song was paused -> stays loaded at 0:00 paused ---
    s3.Player.togglePlay(); // Pause
    await new Promise(r => setTimeout(r, 10));
    const s4 = createDomEnv(sharedStorage, { userId: 'user_A' });
    s4.triggerDomReady();
    await new Promise(r => setTimeout(r, 30));

    if (!s4.Player.currentTrack || s4.Player.currentTrack.video_id !== 'arabicKutthu01') {
        throw new Error('Paused refresh lost currentTrack');
    }
    if (s4.Player.isPlaying !== false) {
        throw new Error('Paused refresh should stay paused');
    }
    if (s4.Player.audio.loadCalls < 1 || !s4.Player.audio.getAttribute('src')) {
        throw new Error('Paused refresh should preload audio from start');
    }
    // Simulate stream error while paused -> must NOT auto-start YTBridge playback
    let ytPlayCalled = false;
    s4.YTBridge.play = () => { ytPlayCalled = true; };
    s4.Player.onError(new Error('403'));
    if (ytPlayCalled || s4.Player.isPlaying) {
        throw new Error('Paused preload error unexpectedly triggered playback');
    }

    // --- Session 5: User scoping & resetSessionState() ---
    s4.Player.resetSessionState();
    if (s4.Player.currentTrack !== null || s4.elements['player-track-name'].textContent !== 'Select a song to play') {
        throw new Error('resetSessionState did not clear player UI');
    }
    const sOtherUser = createDomEnv(sharedStorage, { userId: 'user_B' });
    sOtherUser.triggerDomReady();
    if (sOtherUser.Player.currentTrack !== null) {
        throw new Error('User B leaked User A playback state');
    }

    // --- Session 6: Broken CDN artwork recovers directly via /api/search/artwork (never ytimg.com) ---
    const sArt = createDomEnv({}, { userId: 'user_art' });
    sArt.sandbox.API.get = (url) => {
        if (url.startsWith('/api/search/artwork')) {
            return Promise.resolve({ artwork_url: 'https://is1-ssl.mzstatic.com/image/thumb/cover/600x600bb.jpg' });
        }
        return Promise.resolve({});
    };
    sArt.triggerDomReady();
    const pavazha = {
        video_id: '6RehQWyDYaQ',
        title: 'Pavazha Malli',
        track_name: 'Pavazha Malli',
        artist: 'Think Indie',
        thumbnail: 'https://lh3.googleusercontent.com/expired-broken-thumb',
        duration: 253,
    };
    await sArt.Player.play(pavazha);
    if (sArt.elements['player-art-img'].referrerPolicy !== 'no-referrer') {
        throw new Error('Expected player-art-img referrerPolicy=no-referrer');
    }
    // Simulate broken CDN image error on player-art-img
    sArt.elements['player-art-img'].onerror();
    if (!sArt.elements['player-art'].classList.contains('has-art')) {
        throw new Error('player-art lost has-art before official recovery completed');
    }
    if (sArt.elements['player-art-img'].src.includes('ytimg.com')) {
        throw new Error(`Expected no YouTube thumbnail fallback, got ${sArt.elements['player-art-img'].src}`);
    }
    await new Promise(r => setTimeout(r, 25));
    if (!sArt.elements['player-art-img'].src.includes('600x600bb.jpg')) {
        throw new Error(`Expected official 600x600 artwork recovery, got ${sArt.elements['player-art-img'].src}`);
    }

    // --- Session 7: YouTube thumbnail URLs are stripped and locked artwork does not change while loading/playing ---
    const sLock = createDomEnv({}, { userId: 'user_lock' });
    let artworkApiCalls = 0;
    sLock.sandbox.API.get = (url) => {
        if (url.startsWith('/api/search/artwork')) {
            artworkApiCalls += 1;
            return Promise.resolve({ artwork_url: 'https://is1-ssl.mzstatic.com/image/thumb/other/600x600bb.jpg' });
        }
        return Promise.resolve({});
    };
    sLock.triggerDomReady();
    const ytTrack = {
        video_id: 'dQw4w9WgXcQ',
        title: 'Never Gonna Give You Up',
        artist: 'Rick Astley',
        thumbnail: 'https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg',
        duration: 213,
    };
    await sLock.Player.play(ytTrack);
    const initialArtSrc = sLock.elements['player-art-img'].src;
    if (initialArtSrc.includes('ytimg.com') || !initialArtSrc.includes('/api/search/artwork/image')) {
        throw new Error(`Expected official /api/search/artwork/image URL instead of ytimg, got ${initialArtSrc}`);
    }
    let srcReassignedCount = 0;
    const origDesc = Object.getOwnPropertyDescriptor(sLock.elements['player-art-img'], 'src');
    let trackedSrc = initialArtSrc;
    Object.defineProperty(sLock.elements['player-art-img'], 'src', {
        configurable: true,
        get() { return trackedSrc; },
        set(v) { srcReassignedCount += 1; trackedSrc = v; sLock.elements['player-art-img'].attrs.src = v; },
    });
    // Re-calling updateTrackUI (e.g. toggling mobile lyrics sheet while loading/playing) must not reassign or change image
    sLock.Player.updateTrackUI(ytTrack);
    await new Promise(r => setTimeout(r, 25));
    if (srcReassignedCount !== 0 || trackedSrc !== initialArtSrc || artworkApiCalls !== 0) {
        throw new Error(`Expected locked artwork to stay unchanged without extra API calls, reassigns=${srcReassignedCount}, src=${trackedSrc}, calls=${artworkApiCalls}`);
    }

    console.log(JSON.stringify({ ok: true }));
})().catch(err => {
    console.error(err);
    process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(ROOT_DIR / "frontend" / "js" / "player.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"Node test failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn('"ok":true', proc.stdout.strip())


if __name__ == "__main__":
    unittest.main()
