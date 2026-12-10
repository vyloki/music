"""
Wave Music - Extract Song Resilience & Proxy Recovery Regression Tests
Verifies YouTube fallback extraction (pytubefix + oEmbed when yt-dlp fails with
'Requested format is not available'), non-YouTube curl_cffi/format filtering,
stream_cache isolation in 'original' mode, L1 cache fallback, and /api/extract/stream
bounded Range + 403 auto-refresh recovery.
"""

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.services import extractor_service
from app.utils.cache import stream_l1_cache


class TestExtractSongResilience(unittest.TestCase):
    def setUp(self):
        stream_l1_cache.clear()

    def tearDown(self):
        stream_l1_cache.clear()

    def test_extract_youtube_id_variants(self):
        self.assertEqual(
            extractor_service._extract_youtube_id("https://youtu.be/POgI73j8W48?si=H71Vg8ayzLqNavn0"),
            "POgI73j8W48",
        )
        self.assertEqual(
            extractor_service._extract_youtube_id("https://www.youtube.com/watch?v=POgI73j8W48&list=RDPOgI73j8W48"),
            "POgI73j8W48",
        )
        self.assertEqual(
            extractor_service._extract_youtube_id("https://www.youtube.com/shorts/dQw4w9WgXcQ"),
            "dQw4w9WgXcQ",
        )
        self.assertEqual(
            extractor_service._extract_youtube_id("https://music.youtube.com/watch?v=dQw4w9WgXcQ"),
            "dQw4w9WgXcQ",
        )
        self.assertIsNone(
            extractor_service._extract_youtube_id("https://www.instagram.com/reel/Cx123456789/")
        )

    def test_extract_opts_have_modern_runtime_and_noplaylist(self):
        yt_opts = extractor_service._build_extract_opts(is_youtube=True)
        self.assertTrue(yt_opts.get("noplaylist"))
        self.assertTrue(yt_opts.get("ignore_no_formats_error"))
        self.assertIn("js_runtimes", yt_opts)
        self.assertEqual(yt_opts["extractor_args"]["youtube"]["player_client"], ["visionos"])

        social_opts = extractor_service._build_extract_opts(is_youtube=False, impersonate_chrome=True)
        self.assertTrue(social_opts.get("noplaylist"))
        self.assertTrue(social_opts.get("ignore_no_formats_error"))
        self.assertIn("impersonate", social_opts)

    def test_pick_extract_stream_prefers_progressive_and_filters_manifests(self):
        info = {
            "duration": 210,
            "formats": [
                {
                    "url": "https://example.com/sb.mhtml",
                    "ext": "mhtml",
                    "protocol": "mhtml",
                    "vcodec": "images",
                    "acodec": "none",
                },
                {
                    "url": "https://example.com/master.m3u8",
                    "ext": "mp4",
                    "protocol": "m3u8_native",
                    "vcodec": "none",
                    "acodec": "mp4a.40.2",
                    "abr": 256,
                },
                {
                    "url": "https://cdn.example.com/audio.webm",
                    "ext": "webm",
                    "protocol": "https",
                    "vcodec": "none",
                    "acodec": "opus",
                    "abr": 160,
                    "http_headers": {"Referer": "https://www.instagram.com/"},
                },
            ],
        }
        url, data = extractor_service._pick_extract_stream(info)
        self.assertEqual(url, "https://cdn.example.com/audio.webm")
        self.assertEqual(data["ext"], "webm")
        self.assertEqual(data["acodec"], "opus")
        self.assertEqual(data["http_headers"], {"Referer": "https://www.instagram.com/"})

    def test_youtube_extract_recovers_when_ytdlp_fails_format_unavailable(self):
        """When yt-dlp throws 'Requested format is not available', pytubefix/oEmbed fallback must succeed."""
        async def _run():
            yt_url = "https://youtu.be/POgI73j8W48?si=H71Vg8ayzLqNavn0"
            fake_stream = {
                "url": "https://rr1---sn-example.googlevideo.com/videoplayback?expire=9999999999&c=ANDROID_VR",
                "format": "pytubefix-ANDROID_VR-m4a",
                "ext": "m4a",
                "acodec": "aac",
                "abr": 128,
                "asr": 44100,
                "codec_family": "aac",
                "filesize": 4000000,
                "duration": 250,
                "title": "Bindaas (From Jailer 2)",
                "http_headers": {},
            }
            with patch.object(
                extractor_service,
                "_run_ytdlp_with_fallbacks_sync",
                return_value=(None, "Could not extract audio from this link. Make sure the link is public and valid."),
            ), patch.object(
                extractor_service,
                "get_stream_url",
                new=AsyncMock(return_value=fake_stream),
            ), patch.object(
                extractor_service,
                "_fetch_youtube_oembed",
                new=AsyncMock(return_value={"title": "Bindaas", "author_name": "Superstar Rajinikanth"}),
            ), patch.object(
                extractor_service,
                "get_video_info",
                new=AsyncMock(return_value=None),
            ), patch.object(extractor_service.database, "db", None):
                res = await extractor_service.extract_from_url(yt_url, mode="same", user_id=None)

            self.assertTrue(res["success"])
            self.assertEqual(res["track"]["video_id"], "POgI73j8W48")
            self.assertTrue(res["track"]["is_extracted"])
            self.assertEqual(res["track"]["duration"], 250)
            cached = stream_l1_cache.get("POgI73j8W48")
            self.assertIsNotNone(cached)
            self.assertEqual(cached["format"], "pytubefix-ANDROID_VR-m4a")

        asyncio.run(_run())

    def test_original_mode_does_not_overwrite_matched_song_stream_cache(self):
        """Matching a short Reel to an official YouTube track must not overwrite the full track's stream_cache."""
        async def _run():
            reel_url = "https://www.instagram.com/reel/Cx999999999/"
            fake_info = {
                "id": "Cx999999999",
                "title": "Bindaas Reel Clip",
                "uploader": "fan_reel",
                "duration": 22,
                "extractor": "Instagram",
                "formats": [
                    {
                        "url": "https://scontent.cdninstagram.com/reel_clip.mp4",
                        "ext": "mp4",
                        "protocol": "https",
                        "vcodec": "h264",
                        "acodec": "mp4a.40.2",
                        "abr": 96,
                    }
                ],
            }
            fake_match = [
                {
                    "video_id": "FULL_SONG_11",
                    "title": "Bindaas Full Song",
                    "artist": "Anirudh",
                    "movie": "Jailer 2",
                    "language": "Telugu",
                    "thumbnail": "https://i.ytimg.com/vi/FULL_SONG_11/hqdefault.jpg",
                    "duration": 250,
                }
            ]
            with patch.object(
                extractor_service,
                "_run_ytdlp_with_fallbacks_sync",
                return_value=(fake_info, None),
            ), patch.object(
                extractor_service,
                "search_youtube",
                new=AsyncMock(return_value=fake_match),
            ), patch.object(extractor_service.database, "db", None):
                res = await extractor_service.extract_from_url(reel_url, mode="original", user_id=None)

            self.assertTrue(res["success"])
            self.assertEqual(res["track"]["video_id"], "FULL_SONG_11")
            self.assertFalse(res["track"]["is_extracted"])
            self.assertTrue(res["track"]["matched_original"])
            # The matched full song's cache slot must remain untouched!
            self.assertIsNone(stream_l1_cache.get("FULL_SONG_11"))
            ext_id = extractor_service._generate_extraction_id(reel_url)
            self.assertIsNotNone(stream_l1_cache.get(ext_id))

        asyncio.run(_run())

    def test_extract_stream_route_bounded_range_and_403_refresh(self):
        """GET /api/extract/stream/{id} must forward headers, support bounded Range, and refresh on 403."""
        ext_id = "ext_test123456"
        stream_l1_cache.set(
            ext_id,
            {
                "stream_url": "https://cdn.example.com/expired.mp4",
                "format": "mp4",
                "ext": "mp4",
                "http_headers": {"Referer": "https://www.instagram.com/"},
                "source_url": "https://www.instagram.com/reel/Cx999999999/",
                "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
            },
            ttl=300,
        )

        fresh_stream = {
            "url": "https://cdn.example.com/fresh.mp4?c=ANDROID_VR",
            "format": "pytubefix-ANDROID_VR-m4a",
            "ext": "m4a",
            "http_headers": {"Referer": "https://www.instagram.com/"},
            "source_url": "https://www.instagram.com/reel/Cx999999999/",
        }

        class _FakeResp:
            def __init__(self, status_code, headers=None, body=b""):
                self.status_code = status_code
                self.headers = headers or {}
                self._body = body

            async def aiter_bytes(self, chunk_size=262144):
                if self._body:
                    yield self._body

            async def aclose(self):
                pass

        sent_requests = []

        class _FakeClient:
            def build_request(self, method, url, headers=None):
                return (method, url, headers or {})

            async def send(self, req, stream=True):
                sent_requests.append(req)
                _, url, hdrs = req
                if "expired.mp4" in url:
                    return _FakeResp(403)
                # Fresh pytubefix URL gets bounded Range header
                return _FakeResp(
                    206,
                    headers={"content-type": "audio/mp4", "content-range": "bytes 0-15/16"},
                    body=b"0123456789ABCDEF",
                )

        with patch("app.routes.extract.get_stream_client", return_value=_FakeClient()), \
             patch(
                 "app.routes.extract.resolve_extracted_stream",
                 side_effect=[
                     {
                         "url": "https://cdn.example.com/expired.mp4",
                         "format": "mp4",
                         "ext": "mp4",
                         "http_headers": {"Referer": "https://www.instagram.com/"},
                     },
                     fresh_stream,
                 ],
             ):
            client = TestClient(app)
            res = client.get(f"/api/extract/stream/{ext_id}", headers={"Range": "bytes=0-15"})

        self.assertEqual(res.status_code, 206)
        self.assertEqual(res.content, b"0123456789ABCDEF")
        # Verify Referer header forwarded and bounded Range sent to fresh URL
        self.assertTrue(any(r[2].get("Referer") == "https://www.instagram.com/" for r in sent_requests))
        self.assertTrue(any("fresh.mp4" in r[1] and r[2].get("Range") == "bytes=0-15" for r in sent_requests))

    def test_canonical_url_and_history_deduplication(self):
        """Same link/audio with same duration must deduplicate; different durations (clip vs full song) stay separate."""
        self.assertEqual(
            extractor_service._canonicalize_extract_url("https://youtu.be/POgI73j8W48?si=AAA"),
            extractor_service._canonicalize_extract_url("https://www.youtube.com/watch?v=POgI73j8W48&list=RD123"),
        )
        self.assertEqual(
            extractor_service._canonicalize_extract_url("https://www.instagram.com/reel/Cx123/?igsh=abc&utm_source=ig_web"),
            "https://instagram.com/reel/Cx123",
        )

        async def _run():
            fake_rows = [
                {
                    "_id": "id_newest",
                    "url": "https://youtu.be/POgI73j8W48?si=NEW",
                    "title": "Bindaas",
                    "artist": "Superstar Rajinikanth",
                    "movie": "Jailer 2",
                    "duration": 250,
                    "platform": "YouTube",
                    "mode": "original",
                    "track": {"video_id": "POgI73j8W48", "duration": 250},
                    "extracted_at": datetime.now(timezone.utc),
                },
                {
                    "_id": "id_dup_old",
                    "url": "https://youtu.be/POgI73j8W48?si=OLD",
                    "title": "Bindaas",
                    "artist": "Superstar Rajinikanth",
                    "movie": "Jailer 2",
                    "duration": 250,
                    "platform": "YouTube",
                    "mode": "same",
                    "track": {"video_id": "POgI73j8W48", "duration": 250},
                    "extracted_at": datetime.now(timezone.utc) - timedelta(minutes=5),
                },
                {
                    "_id": "id_clip_22s",
                    "url": "https://www.instagram.com/reel/Cx123/?igsh=1",
                    "title": "Bindaas Reel",
                    "duration": 22,
                    "platform": "Instagram Reel",
                    "mode": "same",
                    "track": {"video_id": "ext_reel123", "duration": 22},
                    "extracted_at": datetime.now(timezone.utc) - timedelta(minutes=10),
                },
                {
                    "_id": "id_full_from_reel",
                    "url": "https://www.instagram.com/reel/Cx123/?igsh=2",
                    "title": "Bindaas Full",
                    "duration": 250,
                    "platform": "Instagram Reel",
                    "mode": "original",
                    "track": {"video_id": "POgI73j8W48", "duration": 250},
                    "extracted_at": datetime.now(timezone.utc) - timedelta(minutes=11),
                },
            ]

            class _FakeCursor:
                def sort(self, *args, **kwargs):
                    return self

                def limit(self, *args, **kwargs):
                    return self

                async def to_list(self, *args, **kwargs):
                    return fake_rows

            fake_db = MagicMock()
            fake_db.link_history.find.return_value = _FakeCursor()

            with patch.object(extractor_service.database, "db", fake_db):
                history = await extractor_service.get_extraction_history("user_1", limit=15)

            self.assertEqual([h["id"] for h in history], ["id_newest", "id_clip_22s"])

            # Verify save_extraction_history updates existing record and cleans up duplicates
            fake_save_cursor = MagicMock()
            fake_save_cursor.sort.return_value = fake_save_cursor
            fake_save_cursor.to_list = AsyncMock(return_value=[{"_id": "keep_1"}, {"_id": "dup_2"}])
            fake_db.link_history.find.return_value = fake_save_cursor
            fake_db.link_history.update_one = AsyncMock()
            fake_db.link_history.delete_many = AsyncMock()

            with patch.object(extractor_service.database, "db", fake_db):
                await extractor_service.save_extraction_history(
                    "user_1",
                    "https://youtu.be/POgI73j8W48?si=XYZ",
                    {"video_id": "POgI73j8W48", "title": "Bindaas", "duration": 250},
                    "original",
                )
            fake_db.link_history.update_one.assert_awaited_once()
            fake_db.link_history.delete_many.assert_awaited_once_with({"_id": {"$in": ["dup_2"]}})

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
