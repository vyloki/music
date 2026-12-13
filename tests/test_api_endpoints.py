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

    def test_artist_portrait_rejects_movie_posters_and_low_fan_stubs(self):
        """Verify person-only verification rejects low-fan Deezer posters, album covers, and actor wiki pages."""
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch
        from app.services import artist_service

        artist_service.artist_l1_cache.clear()

        def _make_resp(status, payload):
            resp = MagicMock()
            resp.status_code = status
            resp.json.return_value = payload
            return resp

        async def _fake_get(url, **kwargs):
            params = kwargs.get("params") or {}
            if "api.deezer.com/search/artist" in url:
                q = params.get("q", "")
                if q == "Rokesh":
                    return _make_resp(200, {"data": [{"id": 1, "name": "Rokesh", "nb_fan": 5, "picture_big": "https://cdn-images.dzcdn.net/images/artist/poster123/500x500.jpg"}]})
                if q == "AlbumCoverArtist":
                    return _make_resp(200, {"data": [{"id": 22, "name": "AlbumCoverArtist", "nb_fan": 250, "picture_big": "https://cdn-images.dzcdn.net/images/artist/samehash123/500x500.jpg"}]})
                return _make_resp(200, {"data": []})
            if "api.deezer.com/artist/22/albums" in url:
                return _make_resp(200, {"data": [{"md5_image": "samehash123"}]})
            if "en.wikipedia.org/api/rest_v1/page/summary/" in url:
                if "Chandrabose_(lyricist)" in url:
                    return _make_resp(200, {
                        "title": "Chandrabose (lyricist)",
                        "description": "Lyricist in Telugu cinema",
                        "thumbnail": {"source": "https://thumb.wikimedia.org/wikipedia/commons/thumb/7/73/Chandrabose_with_Academy_Award_2023.jpg/330px-Chandrabose_with_Academy_Award_2023.jpg"},
                    })
                if "Nani" in url:
                    return _make_resp(200, {
                        "title": "Nani (actor)",
                        "description": "Indian actor and film producer",
                        "thumbnail": {"source": "https://thumb.wikimedia.org/wikipedia/commons/thumb/1/11/Nani.jpg/330px-Nani.jpg"},
                    })
                return _make_resp(404, {})
            if "en.wikipedia.org/w/api.php" in url:
                return _make_resp(200, {"query": {"pages": {}}})
            return _make_resp(404, {})

        mock_client = MagicMock()
        mock_client.get = AsyncMock(side_effect=_fake_get)

        async def _run():
            with patch.object(artist_service.database, "db", None), \
                 patch.object(artist_service, "get_http_client", return_value=mock_client):
                cb = await artist_service.resolve_artist_portrait("Chandra Bose", fallback_thumb="https://example.com/movie-poster.jpg")
                rokesh = await artist_service.resolve_artist_portrait("Rokesh", fallback_thumb="https://example.com/movie-poster.jpg")
                album_art = await artist_service.resolve_artist_portrait("AlbumCoverArtist", fallback_thumb="https://example.com/movie-poster.jpg")
                nani = await artist_service.resolve_artist_portrait("Nani", fallback_thumb="https://example.com/movie-poster.jpg")
                return cb, rokesh, album_art, nani

        cb, rokesh, album_art, nani = asyncio.run(_run())
        self.assertIn("Chandrabose_with_Academy_Award_2023.jpg", cb)
        self.assertEqual(rokesh, "")
        self.assertEqual(album_art, "")
        self.assertEqual(nani, "")

    def test_personalized_featured_artists_skips_unverified_posters_and_fills_slots(self):
        """Verify Popular Artists excludes artists without verified person portraits instead of showing movie posters."""
        from unittest.mock import patch
        from app.services import artist_service

        async def _fake_resolve(name, fallback_thumb=""):
            if "Sai" in name:
                return "https://cdn-images.dzcdn.net/images/artist/234646e93d6ab2923f3bdc363f53d330/500x500-000000-80-0-0.jpg"
            return ""

        with patch.object(artist_service.database, "db", None), \
             patch.object(artist_service, "resolve_artist_portrait", side_effect=_fake_resolve):
            with TestClient(app) as client:
                res = client.post("/api/artists/featured", json={
                    "recent_tracks": [
                        {"video_id": "v1", "title": "Track 1", "artist": "Sai Abhyankkar, Rokesh, Arun Kaundinya", "thumbnail": "https://i.ytimg.com/movie.jpg", "language": "Tamil"},
                    ],
                    "limit": 12,
                })
                self.assertEqual(res.status_code, 200)
                artists = res.json()
                self.assertEqual(len(artists), 12)
                names = [a["name"] for a in artists]
                self.assertIn("Sai Abhyankkar", names)
                self.assertNotIn("Rokesh", names)
                self.assertNotIn("Arun Kaundinya", names)
                self.assertTrue(all("i.ytimg.com/movie.jpg" not in a["image"] for a in artists))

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

    def test_search_history_endpoints_isolated(self):
        """Verify /api/search/history GET/POST/DELETE works for guests and authenticated users without touching real DB."""
        from datetime import datetime, timezone
        from app.database import get_db
        from app.utils.security import get_optional_user_or_401

        class _FakeSearchHistoryCursor:
            def __init__(self, docs):
                self._docs = list(docs)

            def sort(self, key, direction):
                self._docs.sort(key=lambda d: d.get(key) or datetime.min.replace(tzinfo=timezone.utc), reverse=(direction == -1))
                return self

            def limit(self, n):
                self._docs = self._docs[:n]
                return self

            def __aiter__(self):
                self._idx = 0
                return self

            async def __anext__(self):
                if self._idx >= len(self._docs):
                    raise StopAsyncIteration
                item = self._docs[self._idx]
                self._idx += 1
                return item

        class _FakeSearchHistoryColl:
            def __init__(self):
                self.docs = []

            def find(self, filt, projection=None):
                uid = filt.get("user_id")
                return _FakeSearchHistoryCursor([d for d in self.docs if d.get("user_id") == uid])

            async def update_one(self, filt, update, upsert=False):
                uid = filt.get("user_id")
                qn = filt.get("query_norm")
                existing = next((d for d in self.docs if d.get("user_id") == uid and d.get("query_norm") == qn), None)
                fields = dict(update.get("$set") or {})
                if existing is not None:
                    existing.update(fields)
                elif upsert:
                    doc = dict(update.get("$setOnInsert") or {})
                    doc.update(fields)
                    self.docs.append(doc)

            async def delete_one(self, filt):
                uid = filt.get("user_id")
                qn = filt.get("query_norm")
                for i, d in enumerate(self.docs):
                    if d.get("user_id") == uid and d.get("query_norm") == qn:
                        self.docs.pop(i)
                        break

            async def delete_many(self, filt):
                uid = filt.get("user_id")
                self.docs = [d for d in self.docs if d.get("user_id") != uid]

        class _FakeDb:
            def __init__(self):
                self.search_history = _FakeSearchHistoryColl()

        fake_db = _FakeDb()
        fake_user = {"_id": "user_search_test_1", "username": "search_tester"}

        with TestClient(app) as client:
            # Guest mode
            g_get = client.get("/api/search/history")
            self.assertEqual(g_get.status_code, 200)
            self.assertEqual(g_get.json()["history"], [])

            # Blank query rejected with 400
            bad_post = client.post("/api/search/history", json={"query": "   "})
            self.assertEqual(bad_post.status_code, 400)

            # Authenticated isolated mode
            app.dependency_overrides[get_db] = lambda: fake_db
            app.dependency_overrides[get_optional_user_or_401] = lambda: fake_user
            try:
                r1 = client.post("/api/search/history", json={"query": "  Arabic   Kuthu "})
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.json()["query"], "Arabic Kuthu")

                r2 = client.post("/api/search/history", json={"query": "Anirudh"})
                self.assertEqual(r2.status_code, 200)

                # Re-searching with different casing deduplicates and moves to top
                r3 = client.post("/api/search/history", json={"query": "arabic kuthu"})
                self.assertEqual(r3.status_code, 200)

                lst = client.get("/api/search/history")
                self.assertEqual(lst.status_code, 200)
                self.assertEqual(lst.headers.get("cache-control"), "no-store")
                queries = [item["query"] for item in lst.json()["history"]]
                self.assertEqual(queries, ["arabic kuthu", "Anirudh"])

                del_one = client.delete("/api/search/history?q=Anirudh")
                self.assertEqual(del_one.status_code, 200)
                lst_after_one = client.get("/api/search/history").json()["history"]
                self.assertEqual([i["query"] for i in lst_after_one], ["arabic kuthu"])

                del_all = client.delete("/api/search/history")
                self.assertEqual(del_all.status_code, 200)
                self.assertEqual(client.get("/api/search/history").json()["history"], [])
            finally:
                app.dependency_overrides.pop(get_db, None)
                app.dependency_overrides.pop(get_optional_user_or_401, None)

    def test_frontend_search_history_and_removed_browse_tags(self):
        """Verify browse category pills below search bar are removed and search history dropdown is wired."""
        with open("frontend/index.html", "r", encoding="utf-8") as f:
            html = f.read()
        with open("frontend/js/app.js", "r", encoding="utf-8") as f:
            app_js = f.read()

        self.assertNotIn('id="search-browse-tags"', html)
        self.assertNotIn("renderSearchBrowseTags", app_js)
        self.assertIn("wave_search_history_", app_js)
        self.assertIn("saveSearchHistory", app_js)
        self.assertIn("getMatchingSearchHistory", app_js)
        self.assertIn("renderSearchDropdown", app_js)
        self.assertIn("/api/search/history", app_js)



if __name__ == "__main__":
    unittest.main()

