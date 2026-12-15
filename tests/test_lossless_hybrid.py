"""
Wave Music - Hybrid Lossless, Codec Negotiation & Provider Security Tests
"""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.routes.providers import _extract_user_id
from app.services.lossless_provider_service import (
    decode_provider_item_id,
    decrypt_secret,
    encode_provider_item_id,
    encrypt_secret,
    get_musickit_developer_token,
    mint_provider_stream_token,
    parse_provider_track_id,
    validate_provider_url,
    verify_provider_stream_token,
)
from app.services.stream_service import (
    _stream_cache_key,
    format_quality_label,
    get_cached_stream_info,
)
from app.services.youtube_service import (
    _extract_track_from_ytmusic,
    compute_track_quality_score,
    get_stream_opts,
)
from app.services.lyrics_service import calculate_auto_sync_offset
from app.utils.security import get_current_user, validate_safe_id


class TestLosslessHybrid(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_codec_specific_stream_opts_and_cache_keys(self):
        opus_opts = get_stream_opts("opus")
        aac_opts = get_stream_opts("aac")
        self.assertIn("acodec^=opus", opus_opts["format"])
        self.assertNotIn("ios", opus_opts["extractor_args"]["youtube"]["player_client"])
        self.assertTrue(opus_opts.get("ignore_no_formats_error"))
        self.assertIn("ext=m4a", aac_opts["format"])
        self.assertEqual(_stream_cache_key("abc123", "opus"), "abc123:opus")
        self.assertEqual(_stream_cache_key("abc123", "aac"), "abc123:aac")
        self.assertEqual(_stream_cache_key("abc123", "auto"), "abc123")

    def test_get_stream_url_retries_fallback_clients_on_format_error(self):
        """Regression test: if primary web/mweb/android clients raise format unavailable, retry with ios/tv fallback."""
        from app.services import youtube_service as yts

        calls = []

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                clients = (self.opts.get("extractor_args") or {}).get("youtube", {}).get("player_client", ["default"])
                calls.append(clients)
                if len(calls) == 1:
                    raise Exception("ERROR: [youtube] L70qHh3Vzdc: Requested format is not available")
                return {
                    "duration": 283,
                    "title": "Avunanavaa",
                    "formats": [
                        {"url": "https://cdn.example.com/audio.m4a", "ext": "m4a", "acodec": "mp4a.40.2", "vcodec": "none", "abr": 128},
                    ],
                }

        with patch.object(yts.yt_dlp, "YoutubeDL", FakeYDL):
            res = asyncio.run(yts.get_stream_url("L70qHh3Vzdc", codec="opus"))

        self.assertIsNotNone(res)
        self.assertEqual(res["url"], "https://cdn.example.com/audio.m4a")
        self.assertEqual(res["ext"], "m4a")
        self.assertEqual(len(calls), 2)

    def test_providers_route_reads_mongodb_underscore_id(self):
        self.assertEqual(_extract_user_id({"_id": "507f1f77bcf86cd799439011"}), "507f1f77bcf86cd799439011")
        app.dependency_overrides[get_current_user] = lambda: {
            "_id": "507f1f77bcf86cd799439011",
            "username": "alice",
        }
        try:
            res = self.client.get("/api/providers")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertIn("providers", data)
            self.assertIn("stream_token", data)
        finally:
            app.dependency_overrides.pop(get_current_user, None)

    def test_stream_singleflight_deduplicates_concurrent_extractions(self):
        async def _fake_extract(video_id: str, codec: str = "auto"):
            await asyncio.sleep(0.05)
            return {
                "url": "https://example.com/audio.webm",
                "ext": "webm",
                "acodec": "opus",
                "abr": 160,
                "asr": 48000,
                "duration": 200,
            }

        async def _run():
            with patch("app.services.stream_service.get_cached_stream_meta", AsyncMock(return_value=None)), \
                 patch("app.services.stream_service.get_stream_url", side_effect=_fake_extract) as mocked:
                r1, r2 = await asyncio.gather(
                    get_cached_stream_info("test_sf_1", codec="opus"),
                    get_cached_stream_info("test_sf_1", codec="opus"),
                )
                self.assertEqual(mocked.call_count, 1)
                self.assertEqual(r1["acodec"], "opus")
                self.assertEqual(r2["abr"], 160)

        asyncio.run(_run())

    def test_quality_label_formatting(self):
        self.assertEqual(format_quality_label("flac", 1411, 96000, 24, True), "FLAC 24/96")
        self.assertEqual(format_quality_label("alac", 1411, 44100, 16, True), "ALAC 16/44.1")
        self.assertEqual(format_quality_label("opus", 160, 48000, 0, False), "OPUS 160K")
        self.assertEqual(format_quality_label("mp4a.40.2", 128, 44100, 0, False), "AAC 128K")

    def test_provider_secret_encryption_roundtrip(self):
        plain = "super-secret-nas-token-99"
        enc = encrypt_secret(plain)
        self.assertNotEqual(enc, plain)
        self.assertEqual(decrypt_secret(enc), plain)

    def test_provider_url_validation_blocks_metadata_and_loopback_ssrf(self):
        self.assertEqual(validate_provider_url("https://music.example.com/"), "https://music.example.com")
        self.assertEqual(validate_provider_url("http://192.168.1.50:4533/"), "http://192.168.1.50:4533")
        for bad in (
            "http://169.254.169.254/latest",
            "http://127.0.0.1:8000/",
            "http://localhost:4533/",
            "http://[::1]:4533/",
            "http://user:pass@192.168.1.50:4533/",
            "ftp://nas.local/music",
            "javascript:alert(1)",
        ):
            with self.assertRaises(HTTPException):
                validate_provider_url(bad)

    def test_provider_item_id_encoding_and_safe_id(self):
        raw = "al/123:track.flac"
        enc = encode_provider_item_id(raw)
        full_id = f"sub_507f1f77bcf86cd799439011_{enc}"
        self.assertEqual(validate_safe_id(full_id, "video_id"), full_id)
        parsed = parse_provider_track_id(full_id)
        self.assertEqual(parsed, ("sub", "507f1f77bcf86cd799439011", raw))
        self.assertEqual(decode_provider_item_id(enc), raw)

    def test_provider_stream_token_roundtrip(self):
        tok = mint_provider_stream_token("507f1f77bcf86cd799439011")
        self.assertEqual(verify_provider_stream_token(tok), "507f1f77bcf86cd799439011")
        self.assertIsNone(verify_provider_stream_token("invalid.token.value"))

    def test_providers_endpoints_require_auth(self):
        for method, path in (
            ("GET", "/api/providers"),
            ("GET", "/api/providers/stream-token"),
            ("GET", "/api/providers/search?q=flac"),
            ("DELETE", "/api/providers/507f1f77bcf86cd799439011"),
            ("GET", "/api/stream/sub_507f1f77bcf86cd799439011_12345"),
        ):
            res = self.client.request(method, path)
            self.assertEqual(res.status_code, 401, f"{method} {path} returned {res.status_code}")

    def test_musickit_token_unconfigured_graceful(self):
        res = self.client.get("/api/providers/musickit/token")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("configured", data)
        token_info = get_musickit_developer_token()
        self.assertIn("configured", token_info)

    def test_ytmusic_art_track_normalization_and_ranking(self):
        art_item = {
            "resultType": "song",
            "videoId": "DsjRNPrvq6U",
            "videoType": "MUSIC_VIDEO_TYPE_ATV",
            "title": 'Hukum - Thalaivar Alappara - Tamil (From "Jailer")',
            "artists": [{"name": "Anirudh Ravichander"}],
            "album": {"name": "Jailer"},
            "duration_seconds": 208,
            "thumbnails": [{"url": "https://yt3.googleusercontent.com/test=w120-h120-l90-rj"}],
        }
        art_track = _extract_track_from_ytmusic(art_item, query="Hukum Jailer")
        self.assertIsNotNone(art_track)
        self.assertTrue(art_track["is_art_track"])
        self.assertEqual(art_track["source"], "ytmusic")
        self.assertIn("w544-h544", art_track["thumbnail"])

        video_track = {
            "video_id": "vid12345678",
            "title": "Hukum Video Song",
            "artist": "Sun Pictures",
            "channel": "Sun Pictures",
            "duration": 225,
            "is_art_track": False,
        }
        self.assertGreater(
            compute_track_quality_score(art_track, "Hukum"),
            compute_track_quality_score(video_track, "Hukum"),
        )

    def test_art_track_bypasses_channel_bumper_offset(self):
        # Studio Art Track under a label name must stay 0.0s (no artificial 4.5s/5.0s bumper shift)
        offset = calculate_auto_sync_offset(
            channel="Saregama Telugu",
            uploader="Saregama Music",
            title="Hit Song",
            video_dur=215.0,
            lrc_dur=215.0,
            first_line_time=0.8,
            is_art_track=True,
        )
        self.assertEqual(offset, 0.0)


if __name__ == "__main__":
    unittest.main()
