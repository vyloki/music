"""
Wave Music - API Pre-flight & Search Endpoint Tests
Verifies endpoint compilation, router health, moods, trending, and radio contracts.
"""

import unittest
from fastapi.testclient import TestClient
from app.main import app
from app.utils.cache import search_l1_cache


class TestApiEndpoints(unittest.TestCase):

    def setUp(self):
        search_l1_cache.clear()

    def test_health_check(self):
        """Pre-flight check: /api/health returns 200 OK for GET and HEAD."""
        with TestClient(app) as client:
            res = client.get("/api/health")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data.get("status"), "healthy")

            head_res = client.head("/api/health")
            self.assertEqual(head_res.status_code, 200)
            self.assertEqual(head_res.content, b"")

    def test_production_debug_defaults(self):
        """Verify Settings.debug defaults safely to False for production deploys."""
        from app.config import Settings

        self.assertIs(Settings.model_fields["debug"].default, False)
        self.assertIs(Settings.parse_debug("INFO"), False)
        self.assertIs(Settings.parse_debug("false"), False)
        self.assertIs(Settings.parse_debug("true"), True)

    def test_search_moods(self):
        """Pre-flight check: /api/search/moods returns 200 OK with categories."""
        with TestClient(app) as client:
            res = client.get("/api/search/moods")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertIn("moods", data)
            self.assertGreater(data.get("total", 0), 0)

    def test_search_trending(self):
        """Pre-flight check: /api/search/trending returns 200 OK."""
        with TestClient(app) as client:
            res = client.get("/api/search/trending?limit=5")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertIn("tracks", data)

    def test_categories_endpoint(self):
        """Check: /api/recommendations/categories returns official browse categories."""
        with TestClient(app) as client:
            res = client.get("/api/recommendations/categories")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertIn("categories", data)

    def test_search_suggestions(self):
        """Check: /api/search/suggestions returns 200 OK."""
        with TestClient(app) as client:
            res = client.get("/api/search/suggestions?q=anirudh")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertIn("suggestions", data)

    def test_featured_artists_have_updated_non_placeholder_portraits(self):
        """Verify /api/artists/featured returns updated portrait URLs without known gray placeholder hashes."""
        with TestClient(app) as client:
            res = client.get("/api/artists/featured")
            self.assertEqual(res.status_code, 200)
            artists = res.json()
            self.assertGreaterEqual(len(artists), 12)
            stale_hashes = {
                "abd95cd3882021d0f16006cc391f993c",  # Devi Sri Prasad gray placeholder
                "f42d76b5c7e4e5dcb1afb373321f16c4",  # Thaman S movie poster
                "e1ae356e308e1baad481b84dfe9d05fe",  # SPB YouTube banner
                "b955b3207b61e722cf4d63ee0c762b12",  # K.S. Chithra album cover
            }
            for a in artists:
                self.assertTrue(a.get("name"))
                img = a.get("image", "")
                self.assertTrue(img.startswith("https://"))
                self.assertFalse(any(h in img for h in stale_hashes), f"Stale image for {a['name']}: {img}")

    def test_personalized_featured_artists_reorders_and_discovers_by_listening(self):
        """Verify POST /api/artists/featured dynamically reorders positions and discovers artists from user history."""
        from unittest.mock import AsyncMock, patch
        from app.services import artist_service

        with patch.object(artist_service.database, "db", None), \
             patch.object(
                 artist_service,
                 "resolve_artist_portrait",
                 new=AsyncMock(return_value="https://cdn-images.dzcdn.net/images/artist/234646e93d6ab2923f3bdc363f53d330/500x500-000000-80-0-0.jpg"),
             ):
            with TestClient(app) as client:
                payload = {
                    "recent_tracks": [
                        {"video_id": "sVgnd4w315g", "title": "Alaakaa Loova", "artist": "Sai Abhyankkar, Rokesh", "language": "Tamil"},
                        {"video_id": "lPXl1__XtFI", "title": "Verappa", "artist": "Sai Abhyankkar, Arivu", "language": "Tamil"},
                        {"video_id": "abc12345678", "title": "Chuttamalle", "artist": "Thaman S", "language": "Telugu"},
                        {"video_id": "def12345678", "title": "Srivalli", "artist": "Devi Sri Prasad", "language": "Telugu"},
                    ],
                    "limit": 12,
                }
                res = client.post("/api/artists/featured", json=payload)
                self.assertEqual(res.status_code, 200)
                artists = res.json()
                self.assertEqual(len(artists), 12)
                names = [a["name"] for a in artists]
                # Discovered artist Sai Abhyankkar and listened artists Thaman S / DSP must rank in top 5
                # while unrelated English-only artists like Taylor Swift drop out of top positions
                self.assertEqual(names[0], "Sai Abhyankkar")
                self.assertIn("Thaman S", names[:5])
                self.assertIn("Devi Sri Prasad", names[:5])
                self.assertNotIn("Taylor Swift", names[:6])
                # Strict lean contract: only name and image keys
                for a in artists:
                    self.assertEqual(set(a.keys()), {"name", "image"})
                    self.assertTrue(a["image"].startswith("https://"))

    def test_artist_name_extraction_and_alias_canonicalization(self):
        """Verify record labels are stripped and artist aliases normalize cleanly."""
        from app.services.artist_service import extract_artists_from_track

        extracted = extract_artists_from_track({
            "artist": "AR Rahman, DSP & Anirudh feat. Rokesh",
            "subtitle": "Movie • Tamil",
        })
        self.assertEqual(extracted, ["A.R. Rahman", "Devi Sri Prasad", "Anirudh Ravichander", "Rokesh"])
        self.assertEqual(extract_artists_from_track({"artist": "T-Series Telugu", "subtitle": "Movie • Telugu"}), [])

    def test_history_batch_endpoint(self):
        """Check: POST /api/history/batch accepts multiple entries cleanly."""
        with TestClient(app) as client:
            payload = {
                "entries": [
                    {
                        "video_id": "test_batch_1",
                        "title": "Hukum Reloaded",
                        "artist": "Anirudh Ravichander",
                        "thumbnail": "https://img.youtube.com/vi/test_batch_1/hqdefault.jpg",
                        "duration": 210,
                        "movie": "Jailer",
                        "language": "Telugu"
                    },
                    {
                        "video_id": "test_batch_2",
                        "title": "Chaleya",
                        "artist": "Anirudh Ravichander",
                        "thumbnail": "https://img.youtube.com/vi/test_batch_2/hqdefault.jpg",
                        "duration": 195,
                        "movie": "Jawan",
                        "language": "Hindi"
                    }
                ]
            }
            res = client.post("/api/history/batch", json=payload)
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data.get("status"), "recorded")
            self.assertEqual(data.get("count"), 2)

    def test_frontend_search_deduplication_guards(self):
        """Verify that frontend/js/app.js implements in-flight deduplication and replaceState."""
        with open("frontend/js/app.js", "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("currentSearchAbortController", content)
        self.assertIn("currentSearchPromise", content)
        self.assertIn("activeSearchQuery === trimmed", content)
        self.assertIn("history.replaceState", content)
        self.assertIn("currentSuggestionAbortController", content)
        self.assertIn("suggestionMemoryCache", content)

    def test_frontend_auth_batch_sync(self):
        """Verify that frontend/js/auth.js uses atomic batch sync instead of a 10x loop."""
        with open("frontend/js/auth.js", "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("/api/history/batch", content)
        self.assertNotIn("for (const t of list.slice(0, 10)) {\n                    API.post('/api/history'", content)



if __name__ == "__main__":
    unittest.main()

