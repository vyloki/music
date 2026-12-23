"""
Wave Music - Lyrics Accuracy & Auto-Sync Engine Test Suite
Adversarial tests validating:
1. Strict cross-language separation (Telugu never receives Tamil lyrics; Tamil never receives Telugu).
2. Wave Auto-Sync Engine bumper and duration-delta calculations (Saregama, Aditya Music, Sun Pictures, T-Series).
3. End-to-end API integration for multi-language tracks (e.g. One Sun One Moon / Jailer 2).
4. Automated cache contamination detection and purge.
"""

import unittest
import asyncio
from starlette.testclient import TestClient
from app.main import app
from app.services.lyrics_service import (
    _score_result_for_language,
    calculate_auto_sync_offset,
    get_lyrics,
    clean_song_titles,
    is_instrumental_or_bgm_track,
    is_candidate_metadata_mismatch,
    is_unwanted_foreign_script,
    fetch_ytmusic_lyrics,
    LYRICS_CACHE_VERSION,
)
from app.utils.transliterator import transliterate_indic_to_english


class TestLyricsAutoSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_telugu_strictly_disqualifies_tamil_unicode(self):
        """Verify Telugu requests reject Tamil Unicode with -1000 score."""
        candidate = {
            "trackName": "One Sun One Moon (From Jailer 2)",
            "artistName": "Anirudh Ravichander",
            "albumName": "Jailer 2",
            "plainLyrics": "போர் தொடங்கிடும் ஓர் படை இறங்கிடும்\nஓர் கொடி பறந்திடும்",
        }
        score = _score_result_for_language(candidate, "Telugu", "Jailer 2")
        self.assertEqual(score, -1000, "Candidate with Tamil Unicode must be disqualified for Telugu")

    def test_telugu_strictly_disqualifies_tamil_phonetic_keywords(self):
        """Verify Telugu requests reject Romanized Tamil lyrics without Telugu script."""
        candidate = {
            "trackName": "Hukum Reloaded",
            "artistName": "Anirudh Ravichander",
            "albumName": "Jailer",
            "plainLyrics": "Innaikkum ennennaikkum oru thalaivanthaan\nPatthikkum ettutthikkum avan per chonnaa",
        }
        score = _score_result_for_language(candidate, "Telugu", "Jailer")
        self.assertEqual(score, -1000, "Romanized Tamil words must be disqualified for Telugu")

    def test_telugu_accepts_authentic_telugu_script(self):
        """Verify Telugu requests award high positive score to authentic Telugu Unicode."""
        candidate = {
            "trackName": "Chali Gaali Chuudduu",
            "artistName": "Haricharan",
            "albumName": "Mirai",
            "plainLyrics": "చలిగాలి చూద్దూ తెగ తుంటరి\nగిలిగింత పెడుతున్నది",
        }
        score = _score_result_for_language(candidate, "Telugu", "Mirai")
        self.assertGreater(score, 50, "Authentic Telugu script should receive high positive score")

    def test_tamil_strictly_disqualifies_telugu_unicode(self):
        """Verify Tamil requests reject Telugu Unicode with -1000 score."""
        candidate = {
            "trackName": "Samajavaragamana",
            "artistName": "Sid Sriram",
            "albumName": "Ala Vaikunthapurramuloo",
            "plainLyrics": "సామజవరగమనా నిను చూసి ఆగగలనా",
        }
        score = _score_result_for_language(candidate, "Tamil", "Ala Vaikunthapurramuloo")
        self.assertEqual(score, -1000, "Candidate with Telugu Unicode must be disqualified for Tamil")

    def test_tamil_accepts_authentic_tamil_script(self):
        """Verify Tamil requests award high positive score to authentic Tamil script."""
        candidate = {
            "trackName": "One Sun One Moon",
            "artistName": "Anirudh Ravichander",
            "albumName": "Jailer 2",
            "plainLyrics": "போர் தொடங்கிடும் ஓர் படை இறங்கிடும்",
        }
        score = _score_result_for_language(candidate, "Tamil", "Jailer 2")
        self.assertGreater(score, 50, "Authentic Tamil script should receive high score for Tamil request")

    def test_auto_sync_saregama_bumper_offset(self):
        """Verify Saregama channel intro bumper is detected and compensated."""
        # Saregama video with early vocal timestamp (<3s)
        offset = calculate_auto_sync_offset(
            channel="Saregama Telugu",
            uploader="Saregama Music",
            title="Super Hit Song",
            video_dur=215.0,
            lrc_dur=215.0,
            first_line_time=0.8,
        )
        self.assertEqual(offset, 4.5, "Saregama logo bumper must be offset by 4.5s")

    def test_auto_sync_aditya_music_bumper_offset(self):
        """Verify Aditya Music logo sting is detected and compensated."""
        offset = calculate_auto_sync_offset(
            channel="Aditya Music",
            uploader="",
            title="Aditya Music Hit Song",
            video_dur=220.0,
            lrc_dur=220.0,
            first_line_time=1.2,
        )
        self.assertEqual(offset, 3.5, "Aditya Music logo sting must be offset by 3.5s")

    def test_auto_sync_sun_pictures_bumper_offset(self):
        """Verify Sun Pictures fanfare bumper is detected and compensated."""
        offset = calculate_auto_sync_offset(
            channel="Sun Pictures",
            uploader="Sun Pictures",
            title="Jailer 2 Lyric Video",
            video_dur=218.0,
            lrc_dur=218.0,
            first_line_time=1.5,
        )
        self.assertEqual(offset, 5.0, "Sun Pictures bumper must be offset by 5.0s")

    def test_auto_sync_duration_delta_detection(self):
        """Verify duration discrepancies between YouTube video and studio track are offset."""
        # YouTube video has an 18s opening scene
        offset = calculate_auto_sync_offset(
            channel="Official Channel",
            uploader="",
            title="Movie Video Song",
            video_dur=247.0,
            lrc_dur=229.0,
            first_line_time=5.0,
        )
        self.assertEqual(offset, 18.0, "18s opening scene duration delta must be detected")

    def test_clean_track_zero_offset(self):
        """Verify studio track with matching duration and natural vocal onset receives 0.0s offset."""
        offset = calculate_auto_sync_offset(
            channel="Anirudh Official",
            uploader="",
            title="Clean Song",
            video_dur=218.0,
            lrc_dur=218.0,
            first_line_time=15.0,
        )
        self.assertEqual(offset, 0.0, "Clean matching track should have 0.0s offset")

    def test_get_lyrics_telugu_never_returns_tamil_lines(self):
        """End-to-End: Requesting Telugu lyrics for One Sun One Moon must NOT return Tamil lines."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            res = loop.run_until_complete(get_lyrics(
                track_name="One Sun One Moon",
                artist_name="Anirudh Ravichander",
                album_name="Jailer 2",
                duration=218,
                language="Telugu",
                video_id="test_telugu_onesun",
                channel="Sun Pictures",
            ))
            if res and res.get("synced_lyrics"):
                # Must NOT contain Tamil punchline
                for line in res["synced_lyrics"]:
                    t = line["text"].lower()
                    self.assertNotIn("thalaivanthaan", t, "Tamil phrase 'thalaivanthaan' found in Telugu lyrics!")
                    self.assertNotIn("chonnaa", t, "Tamil phrase 'chonnaa' found in Telugu lyrics!")
                    self.assertNotIn("innaikkum", t, "Tamil phrase 'innaikkum' found in Telugu lyrics!")
                    self.assertNotIn("போர்", line["text"], "Tamil script found in Telugu lyrics!")
        finally:
            loop.close()

    def test_api_lyrics_endpoint_telugu(self):
        """API Test: /api/lyrics/{video_id} with language=Telugu returns valid response with auto_offset."""
        res = self.client.get(
            "/api/lyrics/-xoVniQbg1Q",
            params={
                "title": "One Sun One Moon",
                "artist": "Anirudh Ravichander",
                "movie": "Jailer 2",
                "duration": 218,
                "language": "Telugu",
                "channel": "Sun Pictures",
            }
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("video_id", data)
        self.assertIn("synced", data)
        self.assertIn("has_synced", data)
        self.assertIn("auto_offset", data)
        # Verify no Tamil text in synced lines
        for item in data.get("synced", []):
            txt = item["text"].lower()
            self.assertNotIn("thalaivanthaan", txt)
            self.assertNotIn("chonnaa", txt)

    def test_tamil_grantha_ja_and_indic_scripts_fully_romanized(self):
        """Verify Tamil Grantha 'ஜ' (ஜோ/ஜி/ஜ) and mixed Indic words leave zero Indic Unicode characters."""
        samples = [
            "Molaicham cheeஜோ peஜோ ketaikkum raw-vaa",
            "Oru petthanaiya paatthukkalaam maஜிli chovaa",
            "Katthura ஜnangka kai ongkanum",
            "ஜெயம் ராஜா ரோஜா ஃபேன்",
        ]
        for s in samples:
            out = transliterate_indic_to_english(s)
            self.assertFalse(
                any("\u0900" <= ch <= "\u0D7F" for ch in out),
                f"Stray Indic character left in transliteration: {out!r}",
            )
        self.assertIn("cheejo", transliterate_indic_to_english(samples[0]).lower())
        self.assertIn("majili", transliterate_indic_to_english(samples[1]).lower())
        self.assertIn("janangka", transliterate_indic_to_english(samples[2]).lower())

    def test_bgm_and_orchestral_tracks_return_no_lyrics(self):
        """Verify instrumental/BGM/Orchestral Suite tracks skip lyrics and return source='instrumental'."""
        self.assertTrue(is_instrumental_or_bgm_track("Dude", "Orchestral Suite", "Sai Abhyankkar", ""))
        self.assertTrue(is_instrumental_or_bgm_track("Rolex BGM", "", "Anirudh", ""))
        self.assertTrue(is_instrumental_or_bgm_track("Random Title", "", "", "bgm"))
        self.assertFalse(is_instrumental_or_bgm_track("Alaakaa Loova", "O.M: Operation Mole", "Sai Abhyankkar", "song"))

        res = self.client.get(
            "/api/lyrics/CdwNrYUVs9Q",
            params={
                "title": "Dude",
                "artist": "Sai Abhyankkar",
                "movie": "Orchestral Suite",
                "duration": 126,
            },
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertFalse(data["has_synced"])
        self.assertEqual(data["synced"], [])
        self.assertEqual(data["plain"], "")
        self.assertEqual(data["source"], "instrumental")

    def test_unrelated_short_title_candidate_disqualified(self):
        """Verify LRCLIB candidate with zero artist/album overlap on a short title is rejected."""
        unrelated = {
            "trackName": "Dude",
            "artistName": "Some Western Rapper",
            "albumName": "East Side Mixtape",
            "duration": 190,
            "instrumental": False,
            "plainLyrics": "She was living on the East Side",
        }
        self.assertTrue(
            is_candidate_metadata_mismatch(
                unrelated,
                track_name="Dude",
                artist_name="Sai Abhyankkar",
                album_name="Dude",
                duration=126,
                lang_score=0,
            )
        )

    def test_single_release_album_does_not_bypass_mismatch_for_gudiya(self):
        """Regression: single-release 'Gudiya' (50s, Anirudh) must reject 'Sambalpuri Gudiya' (203s, Odia/Hindi)."""
        sambalpuri = {
            "trackName": "Sambalpuri Gudiya",
            "artistName": "Binod Majhi feat. Bijay Anand Sahu",
            "albumName": "Sambalpuri Gudiya",
            "duration": 203.0,
            "instrumental": False,
            "plainLyrics": "Baby tor ishara karidesi lo pagala\nCuty lovely baby dila kee chidiyaa",
        }
        self.assertTrue(
            is_candidate_metadata_mismatch(
                sambalpuri,
                track_name="Gudiya",
                artist_name="Anirudh Ravichander, Ritesh G Rao, Shruthika Samudhrala",
                album_name="Gudiya",
                duration=50,
                lang_score=0,
            )
        )
        # Also verify cross-Indic script rejection (Odia/Devanagari rejected for Telugu/Tamil)
        self.assertTrue(is_unwanted_foreign_script("Baby ତୋର୍ ଇଶାରା", "Telugu"))
        self.assertTrue(is_unwanted_foreign_script("सोजा मेरी गुड़िया", "Telugu"))
        self.assertTrue(is_unwanted_foreign_script("సన్నజాజి", "English"))

    def test_vocal_theme_songs_not_blocked_as_instrumental(self):
        """Regression: vocal songs with 'Theme' in title (e.g. 'The Karma Theme') must search lyrics."""
        self.assertFalse(
            is_instrumental_or_bgm_track(
                "The Karma Theme",
                "U Turn",
                "Anirudh Ravichander, Sri Sai Kiran",
                "song",
            )
        )
        # Unrelated vocal song without artist/album match still rejected for 'Theme' tracks
        self.assertTrue(
            is_candidate_metadata_mismatch(
                {
                    "trackName": "Karma Theme",
                    "artistName": "Unrelated Artist",
                    "albumName": "Unrelated Album",
                    "duration": 200,
                    "instrumental": False,
                },
                track_name="The Karma Theme",
                artist_name="Anirudh Ravichander, Sri Sai Kiran",
                album_name="U Turn",
                duration=215,
                lang_score=0,
            )
        )
        # Authentic artist + album + duration passes cleanly
        self.assertFalse(
            is_candidate_metadata_mismatch(
                {
                    "trackName": "The Karma Theme - Telugu (From \"U Turn\")",
                    "artistName": "Anirudh Ravichander",
                    "albumName": "The Karma Theme [Telugu (From \"U Turn\")]",
                    "duration": 215,
                    "instrumental": False,
                },
                track_name="The Karma Theme",
                artist_name="Anirudh Ravichander, Sri Sai Kiran",
                album_name="U Turn",
                duration=215,
                lang_score=145,
            )
        )

    def test_ytmusic_lyrics_fallback_transliterates_and_validates_language(self):
        """Regression: tracks missing from LRCLIB (e.g. Yamaho Yama) resolve synced YTMusic lyrics."""
        from unittest.mock import MagicMock, patch
        from app.services import youtube_service

        fake_yt = MagicMock()
        fake_yt.get_watch_playlist.return_value = {"lyrics": "MPLYt_test_yamaho"}
        fake_yt.get_lyrics.return_value = {
            "hasTimestamps": True,
            "lyrics": [
                {"text": "యమహో యమ్మ ఏం ఫిగరు", "start_time": 35070},
                {"text": "దమ్ములుంటే కమ్ముకొచ్చి దుమ్ములేపమందిరో", "start_time": 39360},
            ],
        }

        with patch.object(youtube_service, "_get_ytmusic", return_value=fake_yt):
            loop = asyncio.new_event_loop()
            try:
                res = loop.run_until_complete(
                    fetch_ytmusic_lyrics(
                        video_id="EejouLMiivM",
                        track_name="Yamaho Yama",
                        artist_name="Tippu",
                        album_name="Chirutha",
                        duration=298,
                        language="Telugu",
                        is_art_track=True,
                    )
                )
                self.assertIsNotNone(res)
                self.assertEqual(res["source"], "ytmusic_synced")
                self.assertEqual(len(res["synced_lyrics"]), 2)
                self.assertIn("yamaho", res["synced_lyrics"][0]["text"].lower())
                self.assertFalse(any("\u0C00" <= ch <= "\u0C7F" for ch in res["plain_lyrics"]))

                # Requesting Tamil for Telugu-script lyrics must reject
                res_tamil = loop.run_until_complete(
                    fetch_ytmusic_lyrics(
                        video_id="EejouLMiivM",
                        track_name="Yamaho Yama",
                        artist_name="Tippu",
                        album_name="Chirutha",
                        duration=298,
                        language="Tamil",
                        is_art_track=True,
                    )
                )
                self.assertIsNone(res_tamil)
            finally:
                loop.close()

    def test_lyrics_cache_version_check_purges_stale_entries(self):
        """Verify LYRICS_CACHE_VERSION >= 3 so legacy v1/v2 poisoned entries are purged cleanly."""
        self.assertGreaterEqual(LYRICS_CACHE_VERSION, 3)

    def test_auto_sync_ignores_large_outro_delta(self):
        """Regression: >20s duration delta (e.g. 35s credits/outro) must NOT shift lyrics forward."""
        offset = calculate_auto_sync_offset(
            channel="Official Channel",
            uploader="",
            title="Baagundu Po",
            video_dur=272.0,
            lrc_dur=237.0,
            first_line_time=6.0,
        )
        self.assertEqual(offset, 0.0, "Large 35s duration delta must not blindly shift all lyrics forward")

    def test_transient_ytmusic_error_skips_negative_cache(self):
        """Regression: transient timeout/error in YTMusic must set diagnostics and skip negative caching."""
        from unittest.mock import MagicMock, patch
        from app.services import youtube_service, lyrics_service

        fake_yt = MagicMock()
        fake_yt.get_watch_playlist.side_effect = RuntimeError("timeout")
        fake_yt.search.side_effect = RuntimeError("timeout")

        fake_db = MagicMock()
        fake_lyrics_cache = MagicMock()
        async def _find_one(*args, **kwargs):
            return None
        async def _update_one(*args, **kwargs):
            return None
        fake_lyrics_cache.find_one = MagicMock(side_effect=_find_one)
        fake_lyrics_cache.update_one = MagicMock(side_effect=_update_one)
        fake_db.lyrics_cache = fake_lyrics_cache

        diag = {}
        with patch.object(youtube_service, "_get_ytmusic", return_value=fake_yt):
            loop = asyncio.new_event_loop()
            try:
                res = loop.run_until_complete(
                    fetch_ytmusic_lyrics(
                        video_id="EpOjV_Q3okg",
                        track_name="Mattilo Thema Undhi",
                        artist_name="Sean Roldan",
                        album_name="Jai Bhim (Telugu)",
                        duration=142,
                        language="Telugu",
                        diagnostics=diag,
                    )
                )
                self.assertIsNone(res)
                self.assertTrue(diag.get("transient_error"))

                # Ensure get_lyrics does not write found=False on transient error
                with patch.object(lyrics_service.database, "db", fake_db):
                    with patch.object(lyrics_service, "fetch_web_lyrics", return_value=None):
                        fake_client = MagicMock()
                        async def _get_404(*args, **kwargs):
                            r = MagicMock()
                            r.status_code = 200
                            r.json.return_value = []
                            return r
                        fake_client.get = _get_404
                        with patch.object(lyrics_service, "get_http_client", return_value=fake_client):
                            out = loop.run_until_complete(
                                get_lyrics(
                                    track_name="Mattilo Thema Undhi",
                                    artist_name="Sean Roldan",
                                    album_name="Jai Bhim (Telugu)",
                                    duration=142,
                                    language="Telugu",
                                    video_id="EpOjV_Q3okg",
                                )
                            )
                            self.assertIsNone(out)
                            fake_lyrics_cache.update_one.assert_not_called()
            finally:
                loop.close()


if __name__ == "__main__":
    unittest.main()

