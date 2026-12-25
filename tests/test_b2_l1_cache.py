"""Unit tests for Backblaze B2 L1 RAM index, negative caching, and presigned URL reuse."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import b2_cache_service
from app.utils.cache import b2_meta_l1_cache, b2_presign_l1_cache


class _FakeAsyncCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration

    async def to_list(self, length=None):
        return self._docs[:length] if length is not None else list(self._docs)


@pytest.fixture(autouse=True)
def _clear_b2_caches():
    b2_meta_l1_cache.clear()
    b2_presign_l1_cache.clear()
    yield
    b2_meta_l1_cache.clear()
    b2_presign_l1_cache.clear()


def test_l1_hit_skips_mongo_and_reuses_presigned_url():
    async def _run():
        db = MagicMock()
        db.b2_track_cache.find.return_value = _FakeAsyncCursor([
            {
                "_id": "vidHit12345",
                "object_key": "cache/tracks/vidHit12345.m4a",
                "content_type": "audio/mp4",
                "size_bytes": 3500000,
                "title": "Test Song",
                "artist": "Test Artist",
            }
        ])
        db.b2_track_cache.find_one = AsyncMock()
        db.b2_track_cache.update_one = AsyncMock()

        with (
            patch.object(b2_cache_service, "is_b2_configured", return_value=True),
            patch.object(
                b2_cache_service,
                "_generate_presigned_get_url",
                return_value="https://b2.example.com/signed/vidHit12345.m4a",
            ) as mock_sign,
            patch.object(b2_cache_service, "run_background", new_callable=AsyncMock) as mock_bg,
        ):
            loaded = await b2_cache_service.warm_b2_l1_index(db)
            assert loaded == 1

            first = await b2_cache_service.get_cached_track_url(db, "vidHit12345")
            second = await b2_cache_service.get_cached_track_url(db, "vidHit12345")

            assert first and second
            assert first["stream_url"] == second["stream_url"]
            assert db.b2_track_cache.find_one.call_count == 0
            assert mock_sign.call_count == 1
            assert mock_bg.call_count == 2
            # Foreground hot path must never await update_one
            assert db.b2_track_cache.update_one.call_count == 0

    asyncio.run(_run())


def test_negative_cache_skips_repeat_mongo_miss():
    async def _run():
        db = MagicMock()
        db.b2_track_cache.find_one = AsyncMock(return_value=None)

        with patch.object(b2_cache_service, "is_b2_configured", return_value=True):
            assert await b2_cache_service.get_cached_track_url(db, "missingTrack1") is None
            assert await b2_cache_service.get_cached_track_url(db, "missingTrack1") is None
            assert db.b2_track_cache.find_one.call_count == 1

    asyncio.run(_run())


def test_batch_queries_mongo_only_for_unknown_ids():
    async def _run():
        b2_meta_l1_cache.set(
            "knownHit",
            {
                "object_key": "cache/tracks/knownHit.m4a",
                "content_type": "audio/mp4",
                "size_bytes": 1024,
                "title": "Known",
                "artist": "Artist",
            },
            ttl=60.0,
        )
        b2_meta_l1_cache.set("knownMiss", False, ttl=60.0)

        db = MagicMock()
        db.b2_track_cache.find.return_value = _FakeAsyncCursor([
            {
                "_id": "unknownHit",
                "object_key": "cache/tracks/unknownHit.m4a",
                "content_type": "audio/mp4",
                "size_bytes": 2048,
                "title": "Unknown Hit",
                "artist": "Artist 2",
            }
        ])

        with (
            patch.object(b2_cache_service, "is_b2_configured", return_value=True),
            patch.object(
                b2_cache_service,
                "_generate_presigned_get_url",
                side_effect=lambda key, ttl: f"https://b2.example.com/{key}",
            ) as mock_sign,
        ):
            res = await b2_cache_service.get_cached_track_urls_batch(
                db, ["knownHit", "knownMiss", "unknownHit", "unknownMiss"]
            )
            assert set(res.keys()) == {"knownHit", "unknownHit"}
            query = db.b2_track_cache.find.call_args[0][0]
            assert set(query["_id"]["$in"]) == {"unknownHit", "unknownMiss"}
            assert mock_sign.call_count == 2
            assert b2_meta_l1_cache.get("unknownMiss") is False

            # Second batch call should hit L1 for ALL 4 IDs with zero extra Mongo or sign calls
            db.b2_track_cache.find.reset_mock()
            mock_sign.reset_mock()
            res2 = await b2_cache_service.get_cached_track_urls_batch(
                db, ["knownHit", "knownMiss", "unknownHit", "unknownMiss"]
            )
            assert set(res2.keys()) == {"knownHit", "unknownHit"}
            assert db.b2_track_cache.find.call_count == 0
            assert mock_sign.call_count == 0

    asyncio.run(_run())


def test_invalidate_evicts_both_l1_caches():
    b2_meta_l1_cache.set("vid1", {"object_key": "cache/tracks/vid1.m4a"})
    b2_presign_l1_cache.set("vid1", ("cache/tracks/vid1.m4a", "https://example.com/1"))
    b2_cache_service.invalidate_b2_l1_cache("vid1")
    assert b2_meta_l1_cache.get("vid1") is None
    assert b2_presign_l1_cache.get("vid1") is None
