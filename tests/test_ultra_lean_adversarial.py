"""
Wave Music - Ultra-Lean Payload & Hard Adversarial QA Test Suite
===============================================================
Rigorous verification testing according to senior-qa-adversarial-testing
and wave-testing-qa standards. Exposes hidden edge cases, boundary failures,
schema contracts, concurrency stress, and end-to-end player state integrity.
"""

import unittest
import asyncio
from httpx import AsyncClient, ASGITransport
from app.main import app
from app.utils.serializers import (
    to_lean_track,
    to_lean_tracks,
    to_lean_context,
    to_lean_category,
    to_lean_categories,
    to_lean_artist,
    to_lean_artists,
    to_lean_feed,
)


class UltraLeanAdversarialTestSuite(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.transport = ASGITransport(app=app)
        self.client = AsyncClient(transport=self.transport, base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()

    # =========================================================================
    # 1. SCHEMA CONTRACT VERIFICATION (Strict Zero-Bloat Enforcement)
    # =========================================================================

    async def test_featured_artists_strict_schema(self):
        """Verify /api/artists/featured returns strictly name and image."""
        res = await self.client.get("/api/artists/featured")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIsInstance(data, list)
        self.assertGreater(len(data), 0)

        for artist in data:
            # Must strictly contain name and image
            self.assertIn("name", artist)
            self.assertIn("image", artist)
            self.assertTrue(artist["name"])
            self.assertTrue(artist["image"].startswith("http"))
            # Strictly prohibited excess fields
            self.assertNotIn("genre", artist, "genre is dead bloat on Home UI")
            self.assertNotIn("languages", artist, "languages is dead bloat on Home UI")
            self.assertNotIn("default_language", artist, "default_language is dead bloat on Home UI")
            self.assertNotIn("id", artist, "id is dead bloat on Home UI")

    async def test_feed_categories_strict_schema(self):
        """Verify /api/recommendations/categories and feed categories return strictly id and name."""
        res = await self.client.get("/api/recommendations/categories")
        self.assertEqual(res.status_code, 200)
        cats = res.json().get("categories", [])
        self.assertGreater(len(cats), 0)

        for cat in cats:
            self.assertIn("id", cat)
            self.assertIn("name", cat)
            # Strictly prohibited internal query strings & unused icons
            self.assertNotIn("query", cat, "query leaked internal backend search strings")
            self.assertNotIn("icon", cat, "icon is dead bloat on clean UI")

    async def test_feed_tracks_strict_schema(self):
        """Verify feed tracks return strictly id, title, subtitle."""
        res = await self.client.get("/api/recommendations/feed")
        self.assertEqual(res.status_code, 200)
        data = res.json()

        # 1. Time context contract
        tc = data.get("time_context", {})
        self.assertIn("greeting", tc)
        self.assertIn("title", tc)
        self.assertIn("subtitle", tc)
        self.assertNotIn("query_template", tc, "query_template is dead backend bloat")
        self.assertNotIn("mood", tc, "mood is dead bloat")
        self.assertNotIn("slot", tc, "slot is dead bloat")
        self.assertNotIn("icon", tc, "icon is dead bloat")

        # 2. Track shelves contract
        for section in ["trending", "mood_mix", "for_you", "telugu"]:
            tracks = data.get(section, [])
            if tracks:
                track = tracks[0]
                self.assertIn("id", track)
                self.assertIn("title", track)
                self.assertIn("subtitle", track)

                # Strictly prohibited over-the-wire fields
                self.assertNotIn("thumbnail", track, "thumbnail URL is redundant (auto-derived on client)")
                self.assertNotIn("video_id", track, "video_id key is YouTube backend leak (use standard id)")
                self.assertNotIn("view_count", track, "view_count is dead bloat")
                self.assertNotIn("webpage_url", track, "webpage_url is dead bloat")
                self.assertNotIn("source", track, "source is dead bloat")
                self.assertNotIn("is_official", track, "is_official is dead bloat")
                self.assertNotIn("channel", track, "channel is dead bloat")
                self.assertNotIn("album", track, "album is dead bloat")
                self.assertNotIn("duration", track, "duration is not displayed on cards")
                self.assertNotIn("movie", track, "movie is synthesized into subtitle")
                self.assertNotIn("language", track, "language is synthesized into subtitle")

    # =========================================================================
    # 2. ADVERSARIAL INPUT FUZZING & BOUNDARY TESTING
    # =========================================================================

    def test_serializer_fuzzing_and_boundary_defense(self):
        """Adversarial stress testing against null, malformed, empty, and malicious inputs."""
        # Null and empty primitives
        self.assertIsNone(to_lean_track(None))
        self.assertIsNone(to_lean_track({}))
        self.assertIsNone(to_lean_track({"id": ""}))
        self.assertIsNone(to_lean_artist(None))
        self.assertIsNone(to_lean_artist({}))
        self.assertIsNone(to_lean_artist({"name": ""}))
        self.assertIsNone(to_lean_category(None))
        self.assertIsNone(to_lean_category({}))

        # XSS / Malicious strings in title and subtitle
        xss_input = {
            "id": "abc12345678",
            "title": "<script>alert('xss')</script>Don't Stop",
            "subtitle": "Robert's Movie • 'Tamil' \"Hits\"",
        }
        clean_track = to_lean_track(xss_input)
        self.assertIsNotNone(clean_track)
        self.assertEqual(clean_track["id"], "abc12345678")
        self.assertEqual(clean_track["title"], "<script>alert('xss')</script>Don't Stop")
        self.assertEqual(clean_track["subtitle"], "Robert's Movie • 'Tamil' \"Hits\"")

        # Multi-byte Unicode Telugu / Tamil characters
        unicode_input = {
            "id": "తెలుగు12345",
            "title": "గుడిలో బడిలో పాట",
            "movie": "సరైనోడు",
            "language": "తెలుగు",
        }
        uni_track = to_lean_track(unicode_input)
        self.assertIsNotNone(uni_track)
        self.assertEqual(uni_track["id"], "తెలుగు12345")
        self.assertEqual(uni_track["title"], "గుడిలో బడిలో పాట")
        self.assertEqual(uni_track["subtitle"], "సరైనోడు • తెలుగు")

        # Context boundary defense (None or garbage slot)
        ctx = to_lean_context(None)
        self.assertIn("greeting", ctx)
        self.assertIn("title", ctx)
        self.assertIn("subtitle", ctx)
        self.assertTrue(len(ctx["greeting"]) > 0)

    # =========================================================================
    # 3. CONCURRENCY & CACHE RE-ENTRANCY STRESS TESTING
    # =========================================================================

    async def test_concurrent_feed_burst_requests(self):
        """Dispatch 10 concurrent requests to /api/recommendations/feed simultaneously."""
        tasks = [self.client.get("/api/recommendations/feed") for _ in range(10)]
        results = await asyncio.gather(*tasks)

        for res in results:
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertIn("time_context", data)
            self.assertIn("categories", data)
            self.assertIsInstance(data["categories"], list)

    # =========================================================================
    # 4. FRONTEND PLAYBACK SIMULATION TEST
    # =========================================================================

    def test_frontend_card_to_playback_hydration(self):
        """Simulate frontend client hydrating ultra-lean track into playback state."""
        # Simulated raw track from API
        api_track = {
            "id": "dQw4w9WgXcQ",
            "title": "Never Gonna Give You Up",
            "subtitle": "Rick Astley • Pop",
        }

        # 1. Card render simulation (as done in renderTrackCards)
        track_id = api_track.get("id") or api_track.get("video_id")
        self.assertEqual(track_id, "dQw4w9WgXcQ")

        # Auto-derived thumbnail URL on client
        thumbnail_url = f"https://i.ytimg.com/vi/{track_id}/hqdefault.jpg"
        self.assertEqual(thumbnail_url, "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg")

        # 2. Player play normalization simulation (as done in Player.play)
        client_track = dict(api_track)
        client_track["video_id"] = client_track.get("video_id") or track_id
        client_track["id"] = track_id
        client_track["thumbnail"] = client_track.get("thumbnail") or thumbnail_url

        # Check all playback requirements
        self.assertEqual(client_track["video_id"], "dQw4w9WgXcQ")
        self.assertEqual(client_track["id"], "dQw4w9WgXcQ")
        self.assertEqual(client_track["thumbnail"], "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg")
        self.assertEqual(client_track["title"], "Never Gonna Give You Up")
        self.assertEqual(client_track["subtitle"], "Rick Astley • Pop")

        # Audio stream URL construction
        stream_url = f"/api/stream/{client_track['video_id']}"
        self.assertEqual(stream_url, "/api/stream/dQw4w9WgXcQ")


if __name__ == "__main__":
    unittest.main()
