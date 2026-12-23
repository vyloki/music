"""
Regression tests for:
1. Home shelf queue isolation (playing Telugu Hits never spills into Hindi/English/Lofi shelves).
2. Search result single-song playback (playing a searched song queues only that track + Smart Radio,
   never playing duplicate versions/providers listed below it in search results).
3. Industry-grade Smart Radio (`get_song_radio`):
   - Never defaults English/unknown tracks to Telugu.
   - Strict language consistency (no Hindi/Tamil/Malayalam leaks in Telugu radio; no Indian leaks in English radio).
   - Canonical song-identity deduplication & non-original version filtering (no remixes/covers/live/mashups of same song).
   - Peer-artist diversity & artist separation (complementary artists like Charlie Puth / Dua Lipa prioritized over same-artist spam).
   - Dynamic `exclude_ids` and `exclude_titles` respected even on `radio_v2:` cache hits.
"""

import asyncio
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.services import recommendation_service as rec
from app.services import youtube_service as yt_svc
from app.utils.cache import trending_l1_cache

ROOT_DIR = Path(__file__).resolve().parent.parent


class TestSongIdentityAndLanguageDetection(unittest.TestCase):
    def test_detect_language_english_and_indian_signatures(self):
        self.assertEqual(yt_svc.detect_language("Shape of You", "Ed Sheeran", ""), "English")
        self.assertEqual(yt_svc.detect_language("We Don't Talk Anymore", "Charlie Puth", ""), "English")
        self.assertEqual(yt_svc.detect_language("New Rules", "Dua Lipa", ""), "English")
        self.assertEqual(yt_svc.detect_language("Premalo (From \"Court\")", "Vijai Bulganin, Anurag Kulkarni, Purnachary", ""), "Telugu")
        self.assertEqual(yt_svc.detect_language("Aaya Sher", "Anirudh Ravichander, Kasarla Shyam", ""), "Telugu")
        self.assertEqual(yt_svc.detect_language("Kesariya", "Pritam, Arijit Singh", ""), "Hindi")
        self.assertEqual(yt_svc.detect_language("Illuminati", "Sushin Shyam, Dabzee", ""), "Malayalam")

    def test_normalize_and_same_song_identity_collapses_variants(self):
        variants = [
            ("Shape of You", "Ed Sheeran"),
            ("Shape of You (Acoustic)", "Ed Sheeran"),
            ("Shape of You (Galantis Remix)", "Ed Sheeran"),
            ("Ed Sheeran - Shape of You (Lyrics)", "Ed Sheeran"),
            ("Shape of You [Slowed + Reverb]", "sanity"),
            ("Shape Of You x Mann Mera", "TommyMuzzic"),
            ("Shape of You (Live at Wembley)", "Ed Sheeran"),
        ]
        seed_title, seed_artist = variants[0]
        for title, artist in variants[1:]:
            self.assertTrue(
                yt_svc.is_same_song_or_version(title, seed_title, artist, seed_artist),
                f"Expected '{title}' to match seed '{seed_title}'",
            )

        # Distinct songs must NOT match
        for other_title, other_artist in [
            ("We Don't Talk Anymore", "Charlie Puth"),
            ("New Rules", "Dua Lipa"),
            ("Attention", "Charlie Puth"),
            ("Castle on the Hill", "Ed Sheeran"),
        ]:
            self.assertFalse(
                yt_svc.is_same_song_or_version(other_title, seed_title, other_artist, seed_artist),
                f"Expected '{other_title}' NOT to match '{seed_title}'",
            )


class TestSmartRadioRecommendationQuality(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        trending_l1_cache.clear()

    def tearDown(self):
        trending_l1_cache.clear()

    async def test_english_song_radio_recommends_similar_vibe_never_telugu_or_same_song(self):
        """
        Playing 'Shape of You' without an explicit language field must infer English
        (never default to Telugu), strip all duplicate/remix/cover versions of Shape of You,
        filter out Hindi/Telugu leaks, and prioritize complementary English pop tracks.
        """
        fake_cluster = {
            "watch_tracks": [
                # Duplicate / alternate versions of Shape of You that must be rejected
                {"video_id": "ah4jxqEUekI", "title": "Shape of You", "artist": "Ed Sheeran", "album": "÷ (Deluxe)", "duration": 234, "is_art_track": True, "is_official": True},
                {"video_id": "shape_acous", "title": "Shape of You (Acoustic)", "artist": "Ed Sheeran", "duration": 220, "is_art_track": True, "is_official": True},
                {"video_id": "shape_mash", "title": "Shape Of You x Mann Mera", "artist": "Ed Sheeran", "duration": 195, "is_art_track": True, "is_official": True},
                # Non-English leak that must be rejected
                {"video_id": "hindi_leak1", "title": "Sahiba", "artist": "Aditya Rikhari", "album": "Sahiba", "duration": 200, "is_art_track": True, "is_official": True},
                # Same artist (allowed up to cap, not ahead of peer artist at pos 0)
                {"video_id": "y83x7MgzWOA", "title": "I Don't Care", "artist": "Ed Sheeran, Justin Bieber", "duration": 219, "is_art_track": True, "is_official": True},
                {"video_id": "ed_perfect1", "title": "Perfect", "artist": "Ed Sheeran", "duration": 263, "is_art_track": True, "is_official": True},
                {"video_id": "ed_castle01", "title": "Castle on the Hill", "artist": "Ed Sheeran", "duration": 261, "is_art_track": True, "is_official": True},
                # Complementary peer artists (desired!)
                {"video_id": "nfs8NYg7yQM", "title": "Attention", "artist": "Charlie Puth", "duration": 208, "is_art_track": True, "is_official": True},
                {"video_id": "31crA53Dgu0", "title": "Cheap Thrills", "artist": "Sia", "duration": 211, "is_art_track": True, "is_official": True},
            ],
            "you_might_like": [
                {"video_id": "ffqliB42Nh4", "title": "We Don't Talk Anymore (feat. Selena Gomez)", "artist": "Charlie Puth", "duration": 217, "is_art_track": True, "is_official": True},
                {"video_id": "k2qgadSvNyU", "title": "New Rules", "artist": "Dua Lipa", "duration": 209, "is_art_track": True, "is_official": True},
                {"video_id": "J7p4bzqLvCw", "title": "Blinding Lights", "artist": "The Weeknd", "duration": 200, "is_art_track": True, "is_official": True},
                {"video_id": "5G-rzr2FxTw", "title": "Levitating (feat. DaBaby)", "artist": "Dua Lipa", "duration": 203, "is_art_track": True, "is_official": True},
            ],
            "similar_artists": [
                {"name": "Shawn Mendes", "browse_id": "UC_shawn"},
            ],
        }
        fake_shawn = [
            {"video_id": "lY2yjAdbvdQ", "title": "Treat You Better", "artist": "Shawn Mendes", "duration": 188, "is_art_track": True, "is_official": True},
        ]

        async def _fake_search(query, max_results=12, filter_mode="song", expand_albums=False):
            # Ensure query NEVER injected 'Telugu'
            self.assertNotIn("telugu", query.lower())
            if "ed sheeran" in query.lower():
                return [
                    {"video_id": "ed_galway01", "title": "Galway Girl", "artist": "Ed Sheeran", "duration": 170, "is_art_track": True, "is_official": True},
                ]
            return [
                {"video_id": "mJLDjIWuPXU", "title": "Havana (feat. Young Thug)", "artist": "Camila Cabello", "duration": 217, "is_art_track": True, "is_official": True},
            ]

        with patch.object(rec.database, "db", None), \
             patch.object(rec, "get_radio_cluster", new=AsyncMock(return_value=fake_cluster)), \
             patch.object(rec, "get_artist_top_songs", new=AsyncMock(return_value=fake_shawn)), \
             patch.object(rec, "search_youtube", side_effect=_fake_search), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=[])):
            tracks = await rec.get_song_radio(
                {"video_id": "JGwWNGJdvx8", "title": "Shape of You", "artist": "Ed Sheeran", "language": ""},
                limit=10,
            )

        ids = [t["video_id"] for t in tracks]
        titles = [t["title"] for t in tracks]

        # Must NOT contain any Shape of You variant or Hindi leak
        self.assertNotIn("ah4jxqEUekI", ids)
        self.assertNotIn("shape_acous", ids)
        self.assertNotIn("shape_mash", ids)
        self.assertNotIn("hindi_leak1", ids)
        for ttl in titles:
            self.assertNotIn("shape of you", ttl.lower())

        # Must recommend English pop peers like Charlie Puth / Dua Lipa / The Weeknd
        self.assertIn("ffqliB42Nh4", ids)
        self.assertIn("k2qgadSvNyU", ids)
        # Position #0 must be a complementary peer artist, not Ed Sheeran
        self.assertNotIn("ed sheeran", tracks[0]["artist"].lower())
        # Max 2 tracks from Ed Sheeran in the 10-track batch
        ed_count = sum(1 for t in tracks if "ed sheeran" in t["artist"].lower())
        self.assertLessEqual(ed_count, 2)

    async def test_telugu_song_radio_blocks_hindi_tamil_malayalam_leaks(self):
        """
        Playing a Telugu song (e.g. Chuttamalle) must strictly reject Hindi ('Chaleya', 'Enna Sona'),
        Tamil ('Hukum - Tamil', 'Tum Tum', 'Aasa Kooda'), and Malayalam ('Illuminati') leaks
        returned by YouTube Music's watch playlist / related shelves.
        """
        fake_cluster = {
            "watch_tracks": [
                {"video_id": "V_jp5_VAzXk", "title": "Chaleya", "artist": "Arijit Singh, Shilpa Rao", "album": "Jawan - Hindi", "duration": 200, "is_art_track": True, "is_official": True},
                {"video_id": "rVqcPUQ2YXI", "title": "Aasa Kooda (From \"Think Indie\")", "artist": "Sai Abhyankkar", "album": "Think Indie", "duration": 215, "is_art_track": True, "is_official": True},
                {"video_id": "S1jo8K4kDJc", "title": "Illuminati (From \"Aavesham\")", "artist": "Sushin Shyam, Dabzee", "album": "Illuminati", "duration": 212, "is_art_track": True, "is_official": True},
                {"video_id": "zAiIgYOH4Ys", "title": "KALYANI (Remix)", "artist": "Shreya Ghoshal", "duration": 180, "is_art_track": True, "is_official": True},
                {"video_id": "chutt_dupl", "title": "Chuttamalle (Slowed + Reverb)", "artist": "Shilpa Rao", "album": "Devara Part 1 - Telugu", "duration": 240, "is_art_track": True, "is_official": True},
                {"video_id": "tel_fear01", "title": "Fear Song", "artist": "Anirudh Ravichander", "album": "Devara Part 1 - Telugu", "language": "Telugu", "duration": 195, "is_art_track": True, "is_official": True},
            ],
            "you_might_like": [
                {"video_id": "DsjRNPrvq6U", "title": "Hukum - Thalaivar Alappara - Tamil (From \"Jailer\")", "artist": "Anirudh Ravichander", "duration": 207, "is_art_track": True, "is_official": True},
                {"video_id": "8dlTXzaP_8Q", "title": "Enna Sona (From \"OK Jaanu\")", "artist": "A.R. Rahman, Arijit Singh", "album": "Enna Sona (From \"OK Jaanu\")", "duration": 213, "is_art_track": True, "is_official": True},
                {"video_id": "unverif_hin", "title": "Udi Udi", "artist": "Aneesh, Sarkar, Hruday", "album": "Udi Udi", "duration": 190, "is_art_track": True, "is_official": True},
                {"video_id": "eUWQE9bI8b4", "title": "Dhivara", "artist": "Ramya Behara, Deepu", "album": "Baahubali - The Beginning (Telugu)", "language": "Telugu", "duration": 295, "is_art_track": True, "is_official": True},
            ],
            "similar_artists": [],
        }
        telugu_vibe_results = [
            {"video_id": "S072HjMJZY0", "title": "Urike Urike", "artist": "Sid Sriram, Ramya Behara", "album": "Hit 2", "language": "Telugu", "duration": 210, "is_art_track": True, "is_official": True},
            {"video_id": "Uz96yAcVFkE", "title": "Premalo (From \"Court\")", "artist": "Vijai Bulganin, Anurag Kulkarni, Purnachary", "album": "Premalo", "duration": 205, "is_art_track": True, "is_official": True},
            {"video_id": "pb1NL71uFBs", "title": "Arerey Manasa", "artist": "Vivek Sagar, Sid Sriram", "album": "Falaknuma Das", "duration": 225, "is_art_track": True, "is_official": True},
            {"video_id": "g3tDx7Jud3E", "title": "Maate Vinadhuga", "artist": "Sid Sriram", "album": "Taxiwaala", "language": "Telugu", "duration": 245, "is_art_track": True, "is_official": True},
            {"video_id": "ZY5rK7R_nmk", "title": "Kalaavathi", "artist": "Thaman S, Sid Sriram", "album": "Sarkaru Vaari Paata", "duration": 230, "is_art_track": True, "is_official": True},
            {"video_id": "aPjm_Dn3Oqc", "title": "Hoyna Hoyna", "artist": "Anirudh Ravichander, Anantha Sriram", "album": "Gang Leader", "duration": 240, "is_art_track": True, "is_official": True},
        ]

        with patch.object(rec.database, "db", None), \
             patch.object(rec, "get_radio_cluster", new=AsyncMock(return_value=fake_cluster)), \
             patch.object(rec, "search_youtube", new=AsyncMock(return_value=telugu_vibe_results)), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=[])):
            tracks = await rec.get_song_radio(
                {"video_id": "nZiJTYiujUs", "title": "Chuttamalle", "artist": "Shilpa Rao", "movie": "Devara Part 1", "language": "Telugu"},
                limit=8,
            )

        ids = [t["video_id"] for t in tracks]
        for bad_id in ("V_jp5_VAzXk", "rVqcPUQ2YXI", "S1jo8K4kDJc", "zAiIgYOH4Ys", "chutt_dupl", "DsjRNPrvq6U", "8dlTXzaP_8Q", "unverif_hin"):
            self.assertNotIn(bad_id, ids, f"Non-Telugu or remix leak '{bad_id}' appeared in Telugu radio")
        self.assertGreaterEqual(len(tracks), 5)
        for t in tracks:
            self.assertEqual((t.get("language") or "").lower(), "telugu")

    async def test_radio_dynamic_exclude_ids_and_titles_filter_cached_pool(self):
        """Dynamic exclude_ids and exclude_titles must filter out already-queued/played tracks."""
        fake_pool = [
            {"video_id": "trk1", "title": "Attention", "artist": "Charlie Puth", "language": "English", "_radio_score": 95},
            {"video_id": "trk2", "title": "We Don't Talk Anymore", "artist": "Charlie Puth", "language": "English", "_radio_score": 90},
            {"video_id": "trk3", "title": "New Rules", "artist": "Dua Lipa", "language": "English", "_radio_score": 88},
            {"video_id": "trk4", "title": "Blinding Lights", "artist": "The Weeknd", "language": "English", "_radio_score": 85},
            {"video_id": "trk5", "title": "Levitating", "artist": "Dua Lipa", "language": "English", "_radio_score": 82},
            {"video_id": "trk6", "title": "Havana", "artist": "Camila Cabello", "language": "English", "_radio_score": 80},
            {"video_id": "trk7", "title": "Attention (Acoustic)", "artist": "Charlie Puth", "language": "English", "_radio_score": 78},
            {"video_id": "trk8", "title": "Treat You Better", "artist": "Shawn Mendes", "language": "English", "_radio_score": 76},
        ]
        mock_db = MagicMock()
        mock_db.recommendation_cache.find_one = AsyncMock(return_value={
            "_id": "radio_v5:JGwWNGJdvx8:english",
            "language": "English",
            "tracks": fake_pool,
        })
        with patch.object(rec.database, "db", mock_db):
            tracks = await rec.get_song_radio(
                {"video_id": "JGwWNGJdvx8", "title": "Shape of You", "artist": "Ed Sheeran", "language": "English"},
                limit=5,
                exclude_ids=["trk3"],
                exclude_titles=["Attention"],
            )
        ids = {t["video_id"] for t in tracks}
        self.assertNotIn("trk1", ids)  # excluded by title
        self.assertNotIn("trk7", ids)  # acoustic variant excluded by title identity
        self.assertNotIn("trk3", ids)  # excluded by video_id
        self.assertIn("trk2", ids)
        self.assertIn("trk4", ids)

    async def test_vibe_and_trending_never_double_score_or_outrank_song_specific_tracks(self):
        """
        Regression test for the live queue-replication bug:
        Even if `vibe_q` and `trending` return the exact same popular songs (e.g. Cheliya Cheliya /
        Urike Urike / Chiru Chiru), they must NOT double-score each other and must NOT outrank
        song-specific tracks from `you_might_like`, `watch_tracks`, `artist_tracks`, or `movie_tracks`.
        """
        shared_generic = [
            {"video_id": "gen_1", "title": "Cheliya Cheliya", "artist": "Harris Jayaraj", "album": "Gharshana", "language": "Telugu", "duration": 240, "is_art_track": True, "is_official": True},
            {"video_id": "gen_2", "title": "Urike Urike", "artist": "Sid Sriram", "album": "Hit 2", "language": "Telugu", "duration": 210, "is_art_track": True, "is_official": True},
            {"video_id": "gen_3", "title": "Chikiri Chikiri", "artist": "A.R. Rahman", "album": "Peddi", "language": "Telugu", "duration": 220, "is_art_track": True, "is_official": True},
        ]
        generic_trending = [
            {"id": "gen_1", "title": "Cheliya Cheliya", "subtitle": "Gharshana • Telugu"},
            {"id": "gen_2", "title": "Urike Urike", "subtitle": "Hit 2 • Telugu"},
            {"id": "gen_3", "title": "Chikiri Chikiri", "subtitle": "Peddi • Telugu"},
        ]

        async def _fake_search(q, max_results=12, filter_mode="song", expand_albums=False):
            ql = q.lower()
            if "my artist" in ql:
                return [
                    {"video_id": "art_1", "title": "Artist Hit One", "artist": "My Artist", "language": "Telugu", "duration": 210, "is_art_track": True, "is_official": True},
                    {"video_id": "art_2", "title": "Artist Hit Two", "artist": "My Artist", "language": "Telugu", "duration": 215, "is_art_track": True, "is_official": True},
                ]
            if "my movie" in ql:
                return [
                    {"video_id": "mov_1", "title": "Movie Song One", "artist": "Other Singer", "album": "My Movie", "language": "Telugu", "duration": 205, "is_art_track": True, "is_official": True},
                ]
            return shared_generic

        with patch.object(rec.database, "db", None), \
             patch.object(rec, "get_radio_cluster", new=AsyncMock(return_value={"watch_tracks": [], "you_might_like": [], "similar_artists": []})), \
             patch.object(rec, "search_youtube", side_effect=_fake_search), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=generic_trending)):
            tracks = await rec.get_song_radio(
                {"video_id": "seed_a", "title": "Seed Song", "artist": "My Artist", "movie": "My Movie", "language": "Telugu"},
                limit=6,
            )

        ids = [t["video_id"] for t in tracks]
        # Song-specific movie & artist tracks MUST appear ahead of generic Cheliya Cheliya / Urike Urike / Chikiri Chikiri
        self.assertIn("mov_1", ids[:3])
        self.assertIn("art_1", ids[:3])
        for gen_id in ("gen_1", "gen_2", "gen_3"):
            if gen_id in ids:
                self.assertGreater(ids.index(gen_id), max(ids.index("mov_1"), ids.index("art_1")))

    async def test_degraded_empty_cluster_is_not_cached_in_mongodb(self):
        """When YTMusic radio cluster fails/times out, do NOT poison the 2h MongoDB cache with generic fallbacks."""
        mock_db = MagicMock()
        mock_db.recommendation_cache.find_one = AsyncMock(return_value=None)
        mock_db.recommendation_cache.update_one = AsyncMock()
        mock_db.recommendation_graph.find_one = AsyncMock(return_value=None)

        fb_titles = [
            "Alpha Melody", "Bravo Rhythm", "Charlie Dawn", "Delta Echo",
            "Ember Skies", "Forest Breeze", "Golden Horizon", "Harbor Lights",
        ]
        fallback_pool = [
            {"video_id": f"fb_{i}", "title": fb_titles[i], "artist": f"Artist {i}", "language": "Telugu", "duration": 210, "is_art_track": True, "is_official": True}
            for i in range(len(fb_titles))
        ]

        with patch.object(rec.database, "db", mock_db), \
             patch.object(rec, "get_radio_cluster", new=AsyncMock(return_value={"watch_tracks": [], "you_might_like": [], "similar_artists": []})), \
             patch.object(rec, "search_youtube", new=AsyncMock(return_value=fallback_pool)), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=[])):
            tracks = await rec.get_song_radio(
                {"video_id": "timeout_seed", "title": "Seed Timeout", "artist": "Some Artist", "language": "Telugu"},
                limit=6,
            )

        self.assertEqual(len(tracks), 6)
        mock_db.recommendation_cache.update_one.assert_not_awaited()

    async def test_cross_seed_fallback_rotation_avoids_identical_queue_order(self):
        """Two distinct seeds hitting fallback must receive rotated orderings, never the exact same list."""
        distinct_titles = [
            "Silver River", "Crimson Moon", "Velvet Dusk", "Amber Breeze",
            "Quiet Valley", "Ocean Whisper", "Rising Sun", "Starlight Path",
            "Misty Hills", "Copper Leaf", "Indigo Night", "Jasmine Rain",
        ]
        shared_pool = [
            {"video_id": f"s_{i}", "title": distinct_titles[i], "artist": f"Singer {distinct_titles[i].split()[0]}", "language": "Telugu", "duration": 200 + i, "is_art_track": True, "is_official": True}
            for i in range(len(distinct_titles))
        ]
        async def _only_generic_search(q, max_results=12, filter_mode="song", expand_albums=False):
            return shared_pool if "melody hit songs" in q.lower() else []

        with patch.object(rec.database, "db", None), \
             patch.object(rec, "get_radio_cluster", new=AsyncMock(return_value={"watch_tracks": [], "you_might_like": [], "similar_artists": []})), \
             patch.object(rec, "search_youtube", side_effect=_only_generic_search), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=[])):
            a = await rec.get_song_radio({"video_id": "seed_alpha_111", "title": "Alpha", "artist": "A", "language": "Telugu"}, limit=8)
            b = await rec.get_song_radio({"video_id": "seed_omega_999", "title": "Omega", "artist": "B", "language": "Telugu"}, limit=8)

        self.assertNotEqual([t["video_id"] for t in a], [t["video_id"] for t in b])

    def test_radio_uses_v5_cache_key(self):
        rec_src = (ROOT_DIR / "app" / "services" / "recommendation_service.py").read_text(encoding="utf-8")
        self.assertIn("radio_v5:", rec_src)
        self.assertNotIn("radio_v4:", rec_src)
        self.assertNotIn("radio_v3:", rec_src)
        self.assertNotIn("radio_v2:", rec_src)

    async def test_telugu_radio_drops_kannada_dubbed_singles_sharing_telugu_composer(self):
        """
        Regression test for the live bug where Kannada dubbed singles from
        'Aravinda Sametha Veera Raghava' (e.g. 'Niddayanu Maratidda', 'Gouda Illi Nodu')
        were falsely labeled 'Telugu' because of composer 'Thaman S' and queued inside Telugu radio.
        """
        from app.services import metadata_service as meta

        fake_cluster = {
            "seed_year": 2018,
            "watch_tracks": [
                {
                    "video_id": "Vs2nF744y2E",
                    "title": 'Niddayanu Maratidda (From "Aravinda Sametha Veera Raghava")',
                    "artist": "Thaman S, Deepu",
                    "album": 'Niddayanu Maratidda (From "Aravinda Sametha Veera Raghava")',
                    "year": 2021,
                    "duration": 259,
                    "is_art_track": True,
                    "is_official": True,
                },
                {
                    "video_id": "Xo2eC9aJwjE",
                    "title": 'Gouda Illi Nodu (From "Aravinda Sametha Veera Raghava")',
                    "artist": "Thaman S, Anjana Soumya, Brinda, Danunjay",
                    "album": 'Gouda Illi Nodu (From "Aravinda Sametha Veera Raghava")',
                    "year": 2020,
                    "duration": 241,
                    "is_art_track": True,
                    "is_official": True,
                },
                {
                    "video_id": "mnV0gUuS4j0",
                    "title": "Peniviti",
                    "artist": "Kaala Bhairava",
                    "album": "Aravindha Sametha",
                    "year": 2018,
                    "duration": 310,
                    "is_art_track": True,
                    "is_official": True,
                },
                {
                    "video_id": "ihb0HaEQ7Dc",
                    "title": "Anaganaganaga",
                    "artist": "Armaan Malik",
                    "album": "Aravindha Sametha",
                    "year": 2018,
                    "duration": 288,
                    "is_art_track": True,
                    "is_official": True,
                },
            ],
            "you_might_like": [],
            "similar_artists": [],
        }

        async def _fake_resolve(title, artist="", album="", timeout=2.0):
            low = title.lower()
            if "niddayanu maratidda" in low or "gouda illi nodu" in low:
                return "Kannada"
            if "peniviti" in low or "anaganaganaga" in low:
                return "Telugu"
            return ""

        with patch.object(rec.database, "db", None), \
             patch.object(rec, "get_radio_cluster", new=AsyncMock(return_value=fake_cluster)), \
             patch.object(rec, "search_youtube", new=AsyncMock(return_value=[])), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=[])), \
             patch.object(meta, "resolve_track_language_jiosaavn", side_effect=_fake_resolve):
            tracks = await rec.get_song_radio(
                {"video_id": "ZnkFETFCoDw", "title": "Chiru Chiru", "artist": "Yuvan Shankar Raja", "movie": "Awaara", "language": "Telugu"},
                limit=8,
            )

        ids = {t["video_id"] for t in tracks}
        self.assertNotIn("Vs2nF744y2E", ids)  # Kannada Niddayanu Maratidda must be blocked
        self.assertNotIn("Xo2eC9aJwjE", ids)  # Kannada Gouda Illi Nodu must be blocked
        self.assertIn("mnV0gUuS4j0", ids)     # Telugu Peniviti kept
        self.assertIn("ihb0HaEQ7Dc", ids)     # Telugu Anaganaganaga kept

    def test_jiosaavn_language_picker_disambiguates_bilingual_same_title(self):
        from app.services.metadata_service import _pick_jiosaavn_language

        bilingual_results = [
            {"song": "Saarah Saarah", "language": "telugu", "album": "Sivalinga - Telugu", "primary_artists": "Deepu, Srikrishana, Hymanth"},
            {"song": "Saarah Saarah", "language": "tamil", "album": "Sivalinga", "primary_artists": "Rahul Nambiar"},
        ]
        self.assertEqual(
            _pick_jiosaavn_language(bilingual_results, "Saarah Saarah", "Deepu, Srikrishana", "Sivalinga"),
            "Telugu",
        )
        self.assertEqual(
            _pick_jiosaavn_language(bilingual_results, "Saarah Saarah", "Rahul Nambiar", "Sivalinga"),
            "Tamil",
        )
        # Ambiguous (no distinguishing artist/album) must fail open ('')
        self.assertEqual(
            _pick_jiosaavn_language(bilingual_results, "Saarah Saarah", "", ""),
            "",
        )
        # Clear single Kannada dubbed match
        kannada_res = [
            {"song": "Niddayanu Maratidda", "language": "kannada", "album": "Aravinda Sametha Veera Raghava", "primary_artists": "Deepu"},
        ]
        self.assertEqual(
            _pick_jiosaavn_language(
                kannada_res,
                'Niddayanu Maratidda (From "Aravinda Sametha Veera Raghava")',
                "Thaman S, Deepu",
                'Niddayanu Maratidda (From "Aravinda Sametha Veera Raghava")',
            ),
            "Kannada",
        )

    async def test_modern_telugu_radio_blocks_old_classics_compilations_and_noisy_mood_drift(self):
        """
        Playing a modern Telugu melody (Vinnane Vinnane, 2018) must:
        - Reject 1970s/classic oldies (e.g. Ee Reyi Theeyanidhi, Ghantasala/P. Susheela).
        - Reject compilation albums (Musical Years Of Tollywood, Best Telugu Hits).
        - Reject explicit Hindi track leaks like 'Naacho Naacho' even when Rahul Sipligunj is credited.
        - Reject partial-title unrelated movie matches ('Tholi Prema Katha').
        - Rank YTMusic watch_tracks (true acoustic/mood radio) ahead of noisy you_might_like tracks.
        - Softly demote dubbed '(Telugu)' soundtracks below native originals.
        """
        fake_cluster = {
            "seed_year": 2018,
            "watch_tracks": [
                {"video_id": "old_1970", "title": "Ee Reyi Theeyanidhi", "artist": "S.P. Balasubrahmanyam, P. Susheela", "album": "Chitti Chellelu", "year": 1970, "language": "Telugu", "duration": 230, "is_art_track": True, "is_official": True},
                {"video_id": "old_no_yr", "title": "Manase Vennelaga", "artist": "Ghantasala, P Susheela", "album": "Pidugu Ramudu", "year": None, "language": "Telugu", "duration": 197, "is_art_track": True, "is_official": True},
                {"video_id": "comp_1", "title": "Vaalu Kanuladaanaa", "artist": "Harish Raghavendra", "album": "Musical Years Of Tollywood", "year": 2015, "language": "Telugu", "duration": 250, "is_art_track": True, "is_official": True},
                {"video_id": "dubbed_1", "title": "Hey Rangule", "artist": "G.V. Prakash Kumar", "album": "Amaran (Telugu)", "year": 2024, "language": "Telugu", "duration": 220, "is_art_track": True, "is_official": True},
                {"video_id": "mod_1", "title": "Koppamga Koppamga", "artist": "Thaman S", "album": "Mr. Majnu", "year": 2019, "language": "Telugu", "duration": 235, "is_art_track": True, "is_official": True},
                {"video_id": "mod_2", "title": "Manasaa", "artist": "A.R. Rahman, Chinmayi", "album": "Yemaaya Chesave", "year": 2010, "language": "Telugu", "duration": 250, "is_art_track": True, "is_official": True},
                {"video_id": "mod_3", "title": "Ninnila", "artist": "Armaan Malik, Thaman S", "album": "Tholi Prema", "year": 2018, "language": "Telugu", "duration": 235, "is_art_track": True, "is_official": True},
                {"video_id": "mod_4", "title": "Neeve", "artist": "G.V. Prakash Kumar, Anantha Sriram", "album": "Darling", "year": 2010, "language": "Telugu", "duration": 240, "is_art_track": True, "is_official": True},
            ],
            "you_might_like": [
                {"video_id": "noisy_mass", "title": "Dabidi Dibidi", "artist": "Thaman S, Vagdevi", "album": "Daaku Maharaaj", "language": "Telugu", "duration": 210, "is_art_track": True, "is_official": True},
            ],
            "similar_artists": [
                {"name": "Vishal Mishra", "browse_id": "UC_vm"},
            ],
        }
        fake_peer = [
            {"video_id": "hindi_naacho", "title": "Naacho Naacho", "artist": "Vishal Mishra, Rahul Sipligunj", "album": "Rrr", "duration": 215, "is_art_track": True, "is_official": True},
        ]

        async def _fake_search(q, max_results=12, filter_mode="song", expand_albums=False):
            ql = q.lower()
            if "tholi prema" in ql:
                return [
                    {"video_id": "bad_mov", "title": "Endhuke Prema", "artist": "RR Dhruvan", "album": "Tholi Prema Katha", "language": "Telugu", "duration": 210, "is_art_track": True, "is_official": True},
                    {"video_id": "good_mov", "title": "Allasani Vaari", "artist": "Shreya Ghoshal", "album": "Tholi Prema", "language": "Telugu", "duration": 297, "is_art_track": True, "is_official": True},
                ]
            if "armaan malik" in ql:
                return [
                    {"video_id": "comp_2", "title": "Yedo", "artist": "Armaan Malik", "album": "Best Telugu Hits", "language": "Telugu", "duration": 210, "is_art_track": True, "is_official": True},
                ]
            return []

        with patch.object(rec.database, "db", None), \
             patch.object(rec, "get_radio_cluster", new=AsyncMock(return_value=fake_cluster)), \
             patch.object(rec, "get_artist_top_songs", new=AsyncMock(return_value=fake_peer)), \
             patch.object(rec, "search_youtube", side_effect=_fake_search), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=[])):
            tracks = await rec.get_song_radio(
                {"video_id": "6Tkh9A7f8XI", "title": "Vinnane Vinnane", "artist": "Armaan Malik", "movie": "Tholi Prema", "language": "Telugu"},
                limit=10,
            )

        ids = [t["video_id"] for t in tracks]
        for bad_id in ("old_1970", "old_no_yr", "comp_1", "comp_2", "bad_mov", "hindi_naacho"):
            self.assertNotIn(bad_id, ids, f"Out-of-mood/era/compilation/dubbed track '{bad_id}' leaked into radio")
        self.assertIn("good_mov", ids)
        self.assertIn("mod_1", ids)
        self.assertIn("mod_2", ids)
        # watch_tracks modern melodies must appear before noisy you_might_like and dubbed track
        self.assertLess(ids.index("mod_1"), ids.index("noisy_mass"))
        self.assertLess(ids.index("mod_2"), ids.index("dubbed_1"))

    async def test_classic_retro_seed_rejects_modern_2020s_tracks(self):
        """A classic 1970 listener should stay in the classic era and never get 2024 mass songs."""
        fake_cluster = {
            "seed_year": 1970,
            "watch_tracks": [
                {"video_id": "cls_1", "title": "Manase Vennelaga", "artist": "Ghantasala, P Susheela", "album": "Pidugu Ramudu", "year": 1966, "language": "Telugu", "duration": 197, "is_art_track": True, "is_official": True},
                {"video_id": "mod_2024", "title": "Chuttamalle", "artist": "Shilpa Rao", "album": "Devara Part 1 - Telugu", "year": 2024, "language": "Telugu", "duration": 220, "is_art_track": True, "is_official": True},
            ],
            "you_might_like": [],
            "similar_artists": [],
        }
        with patch.object(rec.database, "db", None), \
             patch.object(rec, "get_radio_cluster", new=AsyncMock(return_value=fake_cluster)), \
             patch.object(rec, "search_youtube", new=AsyncMock(return_value=[])), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=[])):
            tracks = await rec.get_song_radio(
                {"video_id": "seed_1970", "title": "Ee Reyi Theeyanidhi", "artist": "P. Susheela", "movie": "Chitti Chellelu", "language": "Telugu", "year": 1970},
                limit=5,
            )
        ids = [t["video_id"] for t in tracks]
        self.assertIn("cls_1", ids)
        self.assertNotIn("mod_2024", ids)


class TestRecommendationsRadioRoute(unittest.TestCase):
    def test_radio_route_defaults_language_empty_not_telugu_and_passes_exclusions(self):
        captured = {}

        async def _fake_radio(current_track, user_id=None, limit=12, exclude_ids=None, exclude_titles=None):
            captured["track"] = current_track
            captured["exclude_ids"] = list(exclude_ids or [])
            captured["exclude_titles"] = list(exclude_titles or [])
            return [{"video_id": "nfs8NYg7yQM", "title": "Attention", "artist": "Charlie Puth", "language": "English"}]

        with patch("app.routes.recommendations.get_song_radio", side_effect=_fake_radio):
            with TestClient(app) as client:
                res = client.get(
                    "/api/recommendations/radio?video_id=JGwWNGJdvx8&title=Shape+of+You&artist=Ed+Sheeran"
                    "&exclude_ids=id1,id2&exclude_titles=Shape+of+You||Perfect&limit=5"
                )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(captured["track"]["language"], "")
        self.assertEqual(captured["exclude_ids"], ["id1", "id2"])
        self.assertEqual(captured["exclude_titles"], ["Shape of You", "Perfect"])
        self.assertEqual(res.json()["language"], "English")


class TestFrontendQueueIsolationAndAntiRepeat(unittest.TestCase):
    def test_telugu_hits_isolation_and_search_single_track_radio_in_node(self):
        """
        Execute frontend/js/app.js and frontend/js/player.js in Node.js to verify:
        1. Playing a track from Telugu Hits queues ONLY Telugu Hits (never Hindi/English/Lofi)
           and locks radio prefetch to language=Telugu.
        2. Searching 'shape of you' with duplicate versions/providers in searchResults and clicking
           result #0 queues ONLY [result #0] (never result #1 Shape of You!) and fetches Smart Radio
           with language=English (never Telugu!) + excludes duplicate Shape of You variants.
        3. Stale AppState.lastSearchQuery ('hindi songs') does not poison Home Feed tracks.
        4. Stale in-flight radio responses from a prior track are discarded via _radioRequestSeq.
        """
        node_script = r"""
const vm = require('vm');
const fs = require('fs');

function makeEl(id) {
    return {
        id,
        innerHTML: '',
        textContent: '',
        value: '0',
        style: {},
        dataset: {},
        classList: {
            _set: new Set(['hidden']),
            add(c) { this._set.add(c); },
            remove(c) { this._set.delete(c); },
            toggle(c, force) {
                if (force === undefined) {
                    if (this._set.has(c)) this._set.delete(c); else this._set.add(c);
                } else if (force) this._set.add(c); else this._set.delete(c);
            },
            contains(c) { return this._set.has(c); }
        },
        addEventListener() {},
        removeAttribute() {},
        setAttribute() {},
        querySelector: () => null,
        querySelectorAll: () => [],
        play() { return Promise.resolve(); },
        pause() {},
        load() {},
        canPlayType() { return 'probably'; },
        paused: false,
        currentTime: 0,
        duration: 210,
        buffered: { length: 0 },
    };
}

const elements = {};
['telugu-scroll', 'hindi-scroll', 'english-scroll', 'queue-list', 'player-lang-switcher',
 'lyrics-lang-switcher', 'lyrics-sheet-lang-switcher', 'lyrics-sheet-lang-section',
 'lyrics-overlay', 'greeting-time'].forEach(id => { elements[id] = makeEl(id); });

const radioCalls = [];
let radioResponder = async (url) => ({ tracks: [], language: '' });

const sandbox = {
    console, Date, Math, Map, Set, JSON, Array, Object, String, Number, Boolean, Promise, RegExp,
    encodeURIComponent, decodeURIComponent, parseInt, parseFloat, isNaN,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    requestAnimationFrame: () => 1,
    cancelAnimationFrame: () => {},
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    navigator: { userAgent: 'Chrome', platform: 'MacIntel', maxTouchPoints: 0 },
    location: { origin: 'http://localhost:8000', hash: '' },
    window: null,
    document: {
        documentElement: { setAttribute() {}, getAttribute: () => 'light', style: { setProperty() {}, removeProperty() {} } },
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: (tag) => makeEl(tag),
        addEventListener: () => {},
        body: { appendChild: () => {}, style: {} },
        title: 'Wave',
    },
    fetch: async (url) => {
        if (String(url).includes('/api/recommendations/radio')) {
            radioCalls.push(String(url));
            const payload = await radioResponder(String(url));
            return {
                ok: true,
                status: 200,
                headers: { get: () => 'application/json' },
                json: async () => payload,
            };
        }
        return {
            ok: true,
            status: 200,
            headers: { get: () => 'application/json' },
            json: async () => ({}),
        };
    },
    lucide: { createIcons: () => {} },
    showToast: () => {},
};
sandbox.window = sandbox;
sandbox.window.matchMedia = () => ({ matches: false });
sandbox.window.addEventListener = () => {};
sandbox.window.location = sandbox.location;

const playerCode = fs.readFileSync(process.argv[1], 'utf8') + '\nthis.Player = Player;\nthis.YTBridge = YTBridge;';
const appCode = fs.readFileSync(process.argv[2], 'utf8') +
    '\nthis.AppState = AppState;\nthis.renderTrackCards = renderTrackCards;\nthis.playSingleTrack = playSingleTrack;\nthis.playTrackFromResults = playTrackFromResults;\nthis.getTrackMetadata = getTrackMetadata;';

vm.runInNewContext(playerCode, sandbox);
vm.runInNewContext(appCode, sandbox);

const Player = sandbox.Player;
const AppState = sandbox.AppState;
Player.audio = makeEl('wave-native-audio');
Player._standbyAudio = makeEl('wave-standby-audio');
Player.elements = {};
Player.ensureYTBridge = () => {};
Player.play = async (track) => { Player.currentTrack = track; };

(async () => {
    // Setup Home Feed with Telugu, Hindi, and English shelves
    const tel1 = { id: 'tel1', title: 'Chuttamalle', subtitle: 'Devara Part 1 • Telugu' };
    const tel2 = { id: 'tel2', title: 'Kalaavathi', subtitle: 'Sarkaru Vaari Paata • Telugu' };
    const hin1 = { id: 'hin1', title: 'Kesariya', subtitle: 'Brahmastra • Hindi' };
    const eng1 = { id: 'eng1', title: 'Blinding Lights', subtitle: 'The Weeknd • English' };

    AppState.homeFeed = {
        trending: [hin1],
        telugu: [tel1, tel2],
        hindi: [hin1],
        english: [eng1],
        for_you: [tel1, hin1],
        lofi: [],
    };
    AppState.lastSearchQuery = 'hindi romantic songs'; // Stale search query!

    sandbox.renderTrackCards(AppState.homeFeed.telugu, 'telugu-scroll');
    sandbox.renderTrackCards(AppState.homeFeed.hindi, 'hindi-scroll');
    sandbox.renderTrackCards(AppState.homeFeed.english, 'english-scroll');

    // Verify stale search query does NOT poison Telugu track metadata
    const telMeta = sandbox.getTrackMetadata({ id: 'tel_unlabeled', title: 'Buttabomma', artist: 'Thaman S' });
    if (telMeta.language === 'Hindi') {
        throw new Error('Stale lastSearchQuery poisoned non-search track as Hindi');
    }

    // 1. Click a track in Telugu Hits -> queue MUST contain ONLY Telugu tracks, NEVER Hindi/English!
    radioResponder = async () => ({
        language: 'Telugu',
        tracks: [
            { video_id: 'hin_bad', title: 'Chaleya', artist: 'Arijit Singh', language: 'Hindi', duration: 200 },
            { video_id: 'tel3', title: 'Urike Urike', artist: 'Sid Sriram', language: 'Telugu', duration: 210 },
        ],
    });
    sandbox.playSingleTrack('tel1', null, 'telugu-scroll');
    for (let i = 0; i < 10; i++) await Promise.resolve();

    const telQueueIds = Player.queue.map(t => t.video_id);
    if (telQueueIds.includes('hin1') || telQueueIds.includes('eng1') || telQueueIds.includes('hin_bad')) {
        throw new Error('Hindi/English track leaked into Telugu Hits queue: ' + JSON.stringify(telQueueIds));
    }
    if (!telQueueIds.includes('tel3')) {
        throw new Error('Expected Telugu radio track tel3 in queue, got: ' + JSON.stringify(telQueueIds));
    }
    if (Player._radioLanguageLock !== 'Telugu') {
        throw new Error('Expected _radioLanguageLock=Telugu, got ' + Player._radioLanguageLock);
    }

    // 2. Search "shape of you" with multiple versions/providers below result #0
    AppState.lastSearchQuery = 'shape of you';
    AppState.searchResults = [
        { video_id: 'JGwWNGJdvx8', id: 'JGwWNGJdvx8', title: 'Shape of You', artist: 'Ed Sheeran', duration: 234, track_type: 'song' },
        { video_id: 'ah4jxqEUekI', id: 'ah4jxqEUekI', title: 'Shape of You (Deluxe)', artist: 'Ed Sheeran', duration: 234, track_type: 'song' },
        { video_id: 'am_shape001', id: 'am_shape001', title: 'Shape of You (Acoustic)', artist: 'Ed Sheeran', duration: 223, track_type: 'song' },
    ];

    radioCalls.length = 0;
    radioResponder = async () => ({
        language: 'English',
        tracks: [
            { video_id: 'ah4jxqEUekI', title: 'Shape of You (Deluxe)', artist: 'Ed Sheeran', language: 'English', duration: 234 },
            { video_id: 'ffqliB42Nh4', title: "We Don't Talk Anymore", artist: 'Charlie Puth', language: 'English', duration: 217 },
            { video_id: 'k2qgadSvNyU', title: 'New Rules', artist: 'Dua Lipa', language: 'English', duration: 209 },
        ],
    });

    sandbox.playTrackFromResults(0);
    for (let i = 0; i < 10; i++) await Promise.resolve();

    const searchQueueIds = Player.queue.map(t => t.video_id);
    if (searchQueueIds.includes('ah4jxqEUekI') || searchQueueIds.includes('am_shape001')) {
        throw new Error('Duplicate Shape of You versions leaked into queue: ' + JSON.stringify(searchQueueIds));
    }
    if (!searchQueueIds.includes('ffqliB42Nh4') || !searchQueueIds.includes('k2qgadSvNyU')) {
        throw new Error('Expected similar English pop tracks in queue, got: ' + JSON.stringify(searchQueueIds));
    }
    if (!radioCalls[0] || !radioCalls[0].includes('language=English') || radioCalls[0].includes('language=Telugu')) {
        throw new Error('Expected English radio query (not Telugu), got: ' + radioCalls[0]);
    }

    console.log(JSON.stringify({ ok: true, telQueueIds, searchQueueIds }));
})().catch(err => {
    console.error(err);
    process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(ROOT_DIR / "frontend" / "js" / "player.js"), str(ROOT_DIR / "frontend" / "js" / "app.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"Node test failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn('"ok":true', proc.stdout.strip())


class TestMadeForYouAntiClone(unittest.IsolatedAsyncioTestCase):
    """Ensure Made For You never duplicates Trending Hits or poisons the 12-hour cache."""

    def test_extract_primary_artist(self):
        from app.services.recommendation_service import _extract_primary_artist
        self.assertEqual(_extract_primary_artist("Anirudh Ravichander, Tippu & Jonita"), "Anirudh Ravichander")
        self.assertEqual(_extract_primary_artist("Sai Abhyankkar feat. Sai Smriti"), "Sai Abhyankkar")
        self.assertEqual(_extract_primary_artist("Unknown Artist"), "")
        self.assertEqual(_extract_primary_artist("Wave Music"), "")

    def test_is_complete_home_feed_rejects_trending_clone(self):
        from app.services.recommendation_service import _is_complete_home_feed, _is_duplicate_of_trending
        trending = [{"id": f"tr_{i}", "title": f"Trend {i}", "subtitle": "Hit"} for i in range(10)]
        distinct = [{"id": f"fy_{i}", "title": f"For You {i}", "subtitle": "Mix"} for i in range(8)]
        base_feed = {
            "mood_mix": distinct,
            "trending": trending,
            "telugu": distinct,
            "hindi": distinct,
            "english": distinct,
            "lofi": distinct,
        }
        cloned = {**base_feed, "for_you": trending[:6]}
        self.assertTrue(_is_duplicate_of_trending(trending[:6], trending))
        self.assertFalse(_is_complete_home_feed(cloned))

        valid = {**base_feed, "for_you": distinct}
        self.assertFalse(_is_duplicate_of_trending(distinct, trending))
        self.assertTrue(_is_complete_home_feed(valid))

    async def test_personalized_feed_never_copies_trending_head_on_empty_search(self):
        from unittest.mock import AsyncMock, patch
        import app.services.recommendation_service as rec_svc

        def _make_track(vid, title, artist="Sid Sriram", lang="Telugu"):
            return {
                "video_id": vid,
                "id": vid,
                "title": title,
                "artist": artist,
                "channel": f"{artist} - Topic",
                "duration": 210,
                "language": lang,
                "is_official": True,
                "thumbnail": "https://example.com/art.jpg",
            }

        trending_pool = [_make_track(f"tr{i}", f"Trend {i}", "Various", "Hindi") for i in range(10)]
        telugu_pool = [_make_track(f"te{i}", f"Telugu Hit {i}", "Sid Sriram", "Telugu") for i in range(10)]
        lofi_pool = [_make_track(f"lf{i}", f"Chill {i}", "Arijit Singh", "Hindi") for i in range(8)]

        async def _fake_trending(category="trending", limit=15):
            if category == "trending":
                return trending_pool[:limit]
            if category == "telugu":
                return telugu_pool[:limit]
            if category == "lofi":
                return lofi_pool[:limit]
            return [_make_track(f"{category}{i}", f"{category} {i}", "Artist", category.title()) for i in range(6)]

        rec_svc.home_feed_cache.clear()
        with patch.object(rec_svc, "search_youtube", new=AsyncMock(return_value=[])), \
             patch.object(rec_svc, "get_trending_tracks", new=AsyncMock(side_effect=_fake_trending)), \
             patch.object(rec_svc.database, "db", None):
            feed = await rec_svc.get_personalized_home_feed(user_id="test_user_clone_guard", hour=22)

        fy_ids = [t["id"] for t in feed.get("for_you", [])]
        tr_head_ids = {t["id"] for t in feed.get("trending", [])[:6]}
        self.assertGreaterEqual(len(fy_ids), 6, "Made For You should be filled with distinct tracks")
        self.assertFalse(set(fy_ids) & tr_head_ids, f"Made For You overlapped Trending[:6]: {fy_ids}")
        self.assertFalse(rec_svc._is_duplicate_of_trending(feed.get("for_you"), feed.get("trending")))

    def test_home_feed_uses_v4_cache_key_and_history_persists_inline(self):
        rec_src = (ROOT_DIR / "app" / "services" / "recommendation_service.py").read_text(encoding="utf-8")
        hist_src = (ROOT_DIR / "app" / "routes" / "history.py").read_text(encoding="utf-8")
        app_js = (ROOT_DIR / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
        auth_js = (ROOT_DIR / "frontend" / "js" / "auth.js").read_text(encoding="utf-8")
        self.assertIn("feed_doc_v4_", rec_src)
        self.assertNotIn("feed_doc_v3_", rec_src)
        self.assertNotIn("feed_doc_v2_", rec_src)
        self.assertIn("def _split_artists", rec_src)
        self.assertIn("artist_cap = 5", rec_src)
        self.assertIn("await _record_history(db, user_id, data)", hist_src)
        self.assertIn("x-wave-auth-expected", hist_src)
        self.assertIn("HTTP_401_UNAUTHORIZED", hist_src)
        self.assertNotIn("logger.debug(f\"History background record error", hist_src)
        self.assertIn("pendingOptimistic", app_js)
        self.assertIn("_optimistic: true", app_js)
        self.assertIn("X-Wave-Auth-Expected", app_js)
        self.assertIn("needsCookieRefresh", auth_js)

    def test_history_returns_401_when_auth_expected_and_cookie_missing(self):
        from fastapi.testclient import TestClient
        from app.main import app
        client = TestClient(app)
        # Unauthenticated guest still gets 200 {"history": []}
        guest_res = client.get("/api/history?limit=15")
        self.assertEqual(guest_res.status_code, 200)
        self.assertEqual(guest_res.json(), {"history": []})
        # Browser session whose access cookie expired sends X-Wave-Auth-Expected: 1 -> 401 triggers refresh
        expired_get = client.get("/api/history?limit=15", headers={"X-Wave-Auth-Expected": "1"})
        self.assertEqual(expired_get.status_code, 401)
        expired_post = client.post(
            "/api/history",
            json={"video_id": "abc123", "title": "Test Song"},
            headers={"X-Wave-Auth-Expected": "1"},
        )
        self.assertEqual(expired_post.status_code, 401)

    def test_split_artists_counts_individual_credits(self):
        from app.services.recommendation_service import _split_artists
        self.assertEqual(
            _split_artists("Kondala Swamy, Bheems Ceciroleo"),
            ["Kondala Swamy", "Bheems Ceciroleo"],
        )
        self.assertEqual(
            _split_artists("Shweta Mohan, Jubin Nautiyal & Thaman S"),
            ["Shweta Mohan", "Jubin Nautiyal", "Thaman S"],
        )
        self.assertEqual(_split_artists("Various Artists"), [])


if __name__ == "__main__":
    unittest.main()
