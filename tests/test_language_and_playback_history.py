"""
Regression tests for strict multi-language version discovery and player previous/next history.
"""

import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app
from app.services import youtube_service
from app.utils.cache import songs_lang_l1_cache


ROOT_DIR = Path(__file__).resolve().parent.parent


class TestLanguageVersionValidation(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_unrelated_song_and_unlabeled_matches(self):
        """
        Shape of You must never return unrelated songs (e.g. Repeat It) or unlabeled tracks
        even if the search query contains 'Telugu'.
        """
        fake_yt_items = [
            {
                "videoId": "c6KPE901-LU",
                "title": "Repeat It",
                "album": {"id": "alb_rep", "name": "Repeat It"},
                "artists": [{"name": "Martin Garrix, Ed Sheeran"}],
                "duration_seconds": 192,
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
            },
            {
                "videoId": "ah4jxqEUekI",
                "title": "Shape of You",
                "album": {"id": "alb_div", "name": "÷ (Deluxe)"},
                "artists": [{"name": "Ed Sheeran"}],
                "duration_seconds": 234,
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
            },
            {
                "videoId": "g9PHTZLe4RY",
                "title": "Shape of You - Abheri - Carnatic Mix",
                "album": {"id": "alb_mix", "name": "Shape of You"},
                "artists": [{"name": "IndianRaga"}],
                "duration_seconds": 171,
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
            },
        ]

        class FakeYT:
            def get_song(self, vid):
                return {"videoDetails": {"title": "Shape of You", "author": "Ed Sheeran", "lengthSeconds": "234"}}

            def get_watch_playlist(self, videoId="", limit=1):
                return {"tracks": [{"album": {"id": "alb_soy"}}]}

            def get_album(self, aid):
                return {"title": "Shape of You", "artists": [{"name": "Ed Sheeran"}], "tracks": []}

            def search(self, q, filter="songs", limit=8):
                return fake_yt_items

        with patch.object(youtube_service, "_get_ytmusic", return_value=FakeYT()):
            versions = await youtube_service.get_language_versions(
                track_name="Shape of You",
                movie="Shape Of You",
                current_video_id="xTvyyoF_LZY",
                artist="Ed Sheeran",
                current_language="",
                duration=234,
            )

        self.assertEqual(versions, [])

    async def test_rejects_same_title_from_different_movie(self):
        """
        Subhanallah (Yeh Jawaani Hai Deewani) must not match unrelated Telugu/Malayalam songs
        that happen to share the title 'Subhanallah' (e.g. Tadakha, Ustad Hotel) or Lofi mixes.
        """
        fake_yt_items = [
            {
                "videoId": "pnJriqNxpcc",
                "title": "Subhanallah",
                "album": {"id": "alb_yjhd", "name": "Yeh Jawaani Hai Deewani"},
                "artists": [{"name": "Pritam"}, {"name": "Sreeram"}],
                "duration_seconds": 250,
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
            },
            {
                "videoId": "1ABa5Lkcszc",
                "title": "Subhanallah",
                "album": {"id": "alb_tadakha", "name": "Tadakha"},
                "artists": [{"name": "Karthik"}, {"name": "Priya Hemesh"}],
                "duration_seconds": 189,
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
            },
            {
                "videoId": "nSbb4-c6-c8",
                "title": "Subhanallah",
                "album": {"id": "alb_ustad", "name": "Ustad Hotel (Original Motion Picture Soundtrack)"},
                "artists": [{"name": "Gopi Sundar"}],
                "duration_seconds": 250,
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
            },
            {
                "videoId": "6rawmNCnMRM",
                "title": "Subhanallah Lofi Mix(Remix By Kedrock,Sd Style)",
                "album": {"id": "alb_lofi", "name": "Subhanallah Lofi Mix"},
                "artists": [{"name": "Sreeram"}],
                "duration_seconds": 200,
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
            },
        ]

        class FakeYT:
            def get_song(self, vid):
                return {"videoDetails": {"title": "Subhanallah", "author": "Pritam", "lengthSeconds": "250"}}

            def get_watch_playlist(self, videoId="", limit=1):
                return {"tracks": [{"album": {"id": "alb_yjhd"}}]}

            def get_album(self, aid):
                return {"title": "Yeh Jawaani Hai Deewani", "artists": [{"name": "Pritam"}], "tracks": []}

            def search(self, q, filter="songs", limit=8):
                return fake_yt_items

        with patch.object(youtube_service, "_get_ytmusic", return_value=FakeYT()):
            versions = await youtube_service.get_language_versions(
                track_name="Subhanallah",
                movie="Yeh Jawaani Hai Deewani",
                current_video_id="pnJriqNxpcc",
                artist="Pritam",
                current_language="",
                duration=250,
            )

        self.assertEqual(versions, [])

    async def test_accepts_verified_official_multilanguage_movie_versions(self):
        """
        Official dubbed movie tracks with explicit language metadata, matching movie, and close
        duration (e.g. Chuttamalle -> Dheere Dheere / Paththavaikkum) must be returned cleanly.
        """
        by_lang = {
            "Tamil": [
                {
                    "videoId": "okCsCQPJPuc",
                    "title": "Paththavaikkum",
                    "album": {"id": "alb_dev_tam", "name": "Devara Part 1 - Tamil"},
                    "artists": [{"name": "Deepthi Suresh"}],
                    "duration_seconds": 223,
                    "videoType": "MUSIC_VIDEO_TYPE_ATV",
                }
            ],
            "Hindi": [
                {
                    "videoId": "GwE0ILPMpug",
                    "title": "Dheere Dheere",
                    "album": {"id": "alb_dev_hin", "name": "Devara Part 1 - Hindi"},
                    "artists": [{"name": "Shilpa Rao"}],
                    "duration_seconds": 223,
                    "videoType": "MUSIC_VIDEO_TYPE_ATV",
                }
            ],
        }

        class FakeYT:
            def get_song(self, vid):
                return {"videoDetails": {"title": "Chuttamalle", "author": "Shilpa Rao", "lengthSeconds": "223"}}

            def get_watch_playlist(self, videoId="", limit=1):
                return {"tracks": [{"album": {"id": "alb_dev_tel"}}]}

            def get_album(self, aid):
                return {"title": "Devara Part 1 - Telugu", "artists": [{"name": "Anirudh Ravichander"}], "tracks": []}

            def search(self, q, filter="songs", limit=8):
                for lang, items in by_lang.items():
                    if lang.lower() in q.lower():
                        return items
                return []

        with patch.object(youtube_service, "_get_ytmusic", return_value=FakeYT()):
            versions = await youtube_service.get_language_versions(
                track_name="Chuttamalle",
                movie="Devara Part 1 - Telugu",
                current_video_id="nZiJTYiujUs",
                artist="Shilpa Rao",
                current_language="Telugu",
                duration=223,
            )

        langs = {v["language"]: v["video_id"] for v in versions}
        self.assertEqual(langs, {"Tamil": "okCsCQPJPuc", "Hindi": "GwE0ILPMpug"})


class TestSongsLanguageRoute(unittest.TestCase):
    def test_invalid_video_id_returns_400(self):
        with TestClient(app) as client:
            res = client.get("/api/songs/bad$id/languages")
            self.assertEqual(res.status_code, 400)

    def test_local_or_custom_prefix_returns_empty_versions(self):
        songs_lang_l1_cache.clear()
        with TestClient(app) as client:
            res = client.get("/api/songs/am_12345/languages?track_name=Test")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["versions"], [])


class TestFrontendPlaybackHistoryAndLanguageSwitcher(unittest.TestCase):
    def test_previous_plays_exact_prior_track_after_language_switch_and_queue_changes(self):
        """
        Execute frontend/js/player.js inside Node.js to verify:
        1. Switching language (A -> A_lang) records A in _playHistory so previous() returns to A.
        2. Switching to a new song with setQueue() preserves prior track in _playHistory so previous()
           plays the actual song played before it, not an unrelated queue neighbor.
        3. Stepping back via previous() then forward via next() replays exact forward track.
        4. Playing a new track immediately clears stale language pills from the previous track.
        """
        player_js = (ROOT_DIR / "frontend" / "js" / "player.js").read_text(encoding="utf-8")
        node_script = r"""
const vm = require('vm');
const fs = require('fs');

const elements = {};
function makeEl(id) {
    return {
        id,
        innerHTML: '',
        textContent: '',
        value: '0',
        style: {},
        classList: {
            _set: new Set(['hidden']),
            add(c) { this._set.add(c); },
            remove(c) { this._set.delete(c); },
            toggle(c, force) {
                if (force === undefined) {
                    if (this._set.has(c)) this._set.delete(c); else this._set.add(c);
                } else if (force) {
                    this._set.add(c);
                } else {
                    this._set.delete(c);
                }
            },
            contains(c) { return this._set.has(c); }
        },
        addEventListener() {},
        removeAttribute() {},
        setAttribute() {},
        play() { return Promise.resolve(); },
        pause() {},
        load() {},
        canPlayType() { return 'probably'; },
        paused: false,
        currentTime: 0,
        duration: 200,
        buffered: { length: 0 },
    };
}
['player-lang-switcher', 'lyrics-lang-switcher', 'lyrics-sheet-lang-switcher', 'lyrics-sheet-lang-section', 'queue-list', 'lyrics-overlay'].forEach(id => {
    elements[id] = makeEl(id);
});

const sandbox = {
    console,
    Date,
    Math,
    Map,
    Set,
    JSON,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Promise,
    encodeURIComponent,
    decodeURIComponent,
    setTimeout: () => 1,
    clearTimeout: () => {},
    requestAnimationFrame: () => 1,
    cancelAnimationFrame: () => {},
    localStorage: { getItem: () => null, setItem: () => {} },
    navigator: { userAgent: 'Chrome', platform: 'MacIntel', maxTouchPoints: 0 },
    window: { matchMedia: () => ({ matches: false }) },
    document: {
        getElementById: (id) => elements[id] || null,
        querySelectorAll: () => [],
        createElement: (tag) => makeEl(tag),
        addEventListener: () => {},
        body: { appendChild: () => {} },
    },
    API: {
        baseUrl: '',
        get: () => Promise.resolve({}),
        post: () => Promise.resolve({}),
    },
    escapeHtml: (s) => String(s || ''),
    formatDuration: () => '0:00',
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
sandbox.window = sandbox;

const code = fs.readFileSync(process.argv[1], 'utf8') + '\nthis.__Player = Player;';
vm.runInNewContext(code, sandbox);
const Player = sandbox.__Player;
Player.audio = makeEl('wave-native-audio');
Player._standbyAudio = makeEl('wave-standby-audio');
Player.elements = {};
Player.ensureYTBridge = () => {};

(async () => {
    const subhan = { video_id: 'pnJriqNxpcc', title: 'Subhanallah', artist: 'Pritam', movie: 'Yeh Jawaani Hai Deewani' };
    const shape = { video_id: 'xTvyyoF_LZY', title: 'Shape of You', artist: 'Ed Sheeran', movie: 'Shape Of You' };
    const srivalliTel = { video_id: 'RC5xuq-EPPM', title: 'Srivalli', artist: 'Sid Sriram', movie: 'Pushpa', language: 'Telugu' };
    const srivalliHin = { video_id: 'iks48tNYy6o', title: 'Srivalli', artist: 'Javed Ali', movie: 'Pushpa', language: 'Hindi' };
    const distractor = { video_id: 'DIST123', title: 'Random Other Song', artist: 'Other' };

    // Populate fake stale pills on Subhanallah
    Player.renderLangSwitcher([
        { language: 'Original', video_id: 'pnJriqNxpcc', title: 'Subhanallah' },
        { language: 'Telugu', video_id: 'FAKE', title: 'Fake' }
    ], 'Original', subhan);
    if (elements['player-lang-switcher'].classList.contains('hidden')) {
        throw new Error('Expected switcher visible before play');
    }

    // 1. Play Subhanallah
    await Player.play(subhan);

    // 2. User opens Home/Search queue where distractor is at index 0 and Shape of You is at index 1
    Player.setQueue([distractor, shape], 1);
    await Player.play(shape);

    // Language pills from Subhanallah must be cleared immediately when Shape of You starts!
    if (!elements['player-lang-switcher'].classList.contains('hidden')) {
        throw new Error('Stale language switcher was not cleared on new track play');
    }

    // 3. Click previous() within 3s -> MUST play Subhanallah, NOT distractor!
    Player.audio.currentTime = 1;
    Player.previous();
    if (Player.currentTrack.video_id !== 'pnJriqNxpcc') {
        throw new Error(`Expected previous() to play Subhanallah (pnJriqNxpcc), got ${Player.currentTrack.video_id}`);
    }

    // 4. Click next() -> MUST return forward to Shape of You
    await Player.next();
    if (Player.currentTrack.video_id !== 'xTvyyoF_LZY') {
        throw new Error(`Expected next() to return to Shape of You, got ${Player.currentTrack.video_id}`);
    }

    // 5. Play Srivalli (Telugu), switch to Srivalli (Hindi), then play distractor, then previous() x2
    Player.setQueue([srivalliTel, distractor], 0);
    await Player.play(srivalliTel);
    await Player.switchToLanguage('Hindi', encodeURIComponent(JSON.stringify(srivalliHin)));
    if (Player.currentTrack.video_id !== 'iks48tNYy6o') {
        throw new Error('switchToLanguage did not play Hindi track');
    }

    // Pressing previous() from Srivalli (Hindi) must play Srivalli (Telugu)
    Player.audio.currentTime = 0.5;
    Player.previous();
    if (Player.currentTrack.video_id !== 'RC5xuq-EPPM') {
        throw new Error(`Expected previous() after language switch to return to RC5xuq-EPPM, got ${Player.currentTrack.video_id}`);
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

    def test_bottom_player_track_info_does_not_navigate_to_artist(self):
        """
        Verify clicking on the bottom player track/artist area never navigates to an artist page
        or movie search, and simply displays plain text when available (or hides when absent).
        """
        player_js = (ROOT_DIR / "frontend" / "js" / "player.js").read_text(encoding="utf-8")
        track_info_block = player_js.split("this.elements.trackInfo?.addEventListener('click'")[1].split("});")[0]
        self.assertNotIn("openArtistPage", track_info_block)
        self.assertNotIn("#player-artist", track_info_block)

        update_ui_block = player_js.split("updateTrackUI(track) {")[1].split("this._syncArtElementSrc(this.elements.artImg")[0]
        self.assertNotIn("searchForCategory", update_ui_block)


if __name__ == "__main__":
    unittest.main()
