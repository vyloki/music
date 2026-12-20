"""
Unit tests for Backblaze B2 S3-compatible Cloud Storage service and routes.
Purely isolated: mocks boto3 S3 client and MongoDB collections (no network or DB writes).
"""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app.main import app
from app.services import storage_service
from app.utils.security import get_current_user
from app.database import get_db


class _FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class _FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    def sort(self, *_args, **_kwargs):
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length=100):
        return self._docs[:length]


class _FakeCloudTracksCollection:
    def __init__(self):
        self.docs = {}

    async def insert_one(self, doc):
        oid = ObjectId()
        stored = dict(doc)
        stored["_id"] = oid
        self.docs[oid] = stored
        return _FakeInsertResult(oid)

    async def find_one(self, query, _projection=None):
        if "sha256" in query:
            target = query["sha256"]
            for doc in self.docs.values():
                if doc.get("sha256") == target:
                    return doc
            return None
        if "object_key" in query:
            target = query["object_key"]
            for doc in self.docs.values():
                if doc.get("object_key") == target:
                    return doc
            return None
        oid = query.get("_id")
        uid = query.get("user_id")
        doc = self.docs.get(oid)
        if doc and doc.get("user_id") == uid:
            return doc
        return None

    def find(self, query, _projection=None):
        uid = query.get("user_id")
        matched = [d for d in self.docs.values() if d.get("user_id") == uid]
        return _FakeCursor(matched)

    async def delete_one(self, query):
        oid = query.get("_id")
        uid = query.get("user_id")
        doc = self.docs.get(oid)
        if doc and doc.get("user_id") == uid:
            del self.docs[oid]


class _FakeAggCursor:
    def __init__(self, result):
        self._result = result

    async def to_list(self, length=1):
        return self._result[:length]


class _FakeB2TrackCacheCollection:
    def __init__(self):
        self.docs = {}

    async def find_one(self, query, _projection=None):
        return self.docs.get(query.get("_id"))

    async def update_one(self, query, update, upsert=False):
        vid = query.get("_id")
        doc = self.docs.get(vid)
        if doc is None and upsert:
            doc = {"_id": vid}
            doc.update(update.get("$setOnInsert", {}))
            self.docs[vid] = doc
        elif doc is not None:
            doc.update(update.get("$set", {}))

    async def count_documents(self, _query):
        return len(self.docs)

    def aggregate(self, _pipeline):
        total = sum(int(d.get("size_bytes", 0)) for d in self.docs.values())
        return _FakeAggCursor([{"_id": None, "total": total}] if total else [])


class _FakeB2CacheJobsCollection:
    def __init__(self):
        self.docs = {}

    async def update_one(self, query, update, upsert=False):
        vid = query.get("_id")
        doc = self.docs.get(vid)
        if doc is None and upsert:
            doc = {"_id": vid}
            doc.update(update.get("$setOnInsert", {}))
            self.docs[vid] = doc
        elif doc is not None:
            doc.update(update.get("$set", {}))

    async def delete_one(self, query):
        self.docs.pop(query.get("_id"), None)

    async def count_documents(self, query):
        status = query.get("status")
        if status is None:
            return len(self.docs)
        return sum(1 for d in self.docs.values() if d.get("status") == status)


class _FakeDB:
    def __init__(self):
        self.cloud_tracks = _FakeCloudTracksCollection()
        self.b2_track_cache = _FakeB2TrackCacheCollection()
        self.b2_cache_jobs = _FakeB2CacheJobsCollection()


def test_extract_b2_region():
    assert storage_service.extract_b2_region("https://s3.us-west-004.backblazeb2.com") == "us-west-004"
    assert storage_service.extract_b2_region("https://s3.eu-central-003.backblazeb2.com") == "eu-central-003"
    assert storage_service.extract_b2_region("s3.us-east-005.backblazeb2.com") == "us-east-005"
    assert storage_service.extract_b2_region("") == "us-west-004"


def test_sanitize_filename():
    assert storage_service.sanitize_filename("../../My Cool Song (Live)!.mp3") == "My_Cool_Song_Live.mp3"
    assert storage_service.sanitize_filename("track.exe") == "track.mp3"
    assert storage_service.sanitize_filename("hi-res.FLAC") == "hi-res.flac"


def test_validate_audio_upload():
    assert storage_service.validate_audio_upload("song.mp3", "audio/mpeg", 1024) == "audio/mpeg"
    assert storage_service.validate_audio_upload("song.m4a", "application/octet-stream", 2048) == "audio/mp4"
    assert storage_service.validate_audio_upload("song.flac", "audio/flac", 4096) == "audio/flac"

    with pytest.raises(storage_service.StorageValidationError):
        storage_service.validate_audio_upload("song.mp3", "audio/mpeg", 0)

    with pytest.raises(storage_service.StorageValidationError):
        storage_service.validate_audio_upload("script.sh", "text/plain", 512)

    with pytest.raises(storage_service.StorageValidationError):
        storage_service.validate_audio_upload("song.mp3", "text/html", 512)


def test_storage_status_unconfigured_does_not_leak_secrets():
    with patch.object(storage_service.settings, "b2_endpoint_url", ""), \
         patch.object(storage_service.settings, "b2_bucket_name", ""), \
         patch.object(storage_service.settings, "b2_key_id", ""), \
         patch.object(storage_service.settings, "b2_application_key", ""):
        client = TestClient(app)
        res = client.get("/api/storage/status")
        assert res.status_code == 200
        body = res.json()
        assert body["configured"] is False
        assert body["provider"] == "backblaze_b2"
        assert "b2_application_key" not in str(body).lower()
        assert "key_id" not in str(body).lower()


def test_upload_list_stream_url_delete_lifecycle():
    fake_db = _FakeDB()
    fake_user_id = ObjectId()
    fake_s3 = MagicMock()
    fake_s3.generate_presigned_url.return_value = "https://s3.us-west-004.backblazeb2.com/bucket/audio/signed"

    app.dependency_overrides[get_current_user] = lambda: {"_id": fake_user_id, "username": "tester"}
    app.dependency_overrides[get_db] = lambda: fake_db

    try:
        with patch.object(storage_service.settings, "b2_endpoint_url", "https://s3.us-west-004.backblazeb2.com"), \
             patch.object(storage_service.settings, "b2_bucket_name", "wave-test-bucket"), \
             patch.object(storage_service.settings, "b2_key_id", "test-key-id"), \
             patch.object(storage_service.settings, "b2_application_key", "test-app-key"), \
             patch.object(storage_service, "_get_s3_client", return_value=fake_s3):

            client = TestClient(app)

            # Upload
            up_res = client.post(
                "/api/storage/tracks",
                files={"file": ("demo.mp3", b"ID3fakeaudiobytes", "audio/mpeg")},
                data={"title": "Demo Track", "artist": "Wave Artist"},
            )
            assert up_res.status_code == 201
            track = up_res.json()
            assert track["title"] == "Demo Track"
            assert track["artist"] == "Wave Artist"
            assert track["stream_url"].startswith("https://")
            assert fake_s3.put_object.called

            # List
            list_res = client.get("/api/storage/tracks")
            assert list_res.status_code == 200
            assert list_res.json()["count"] == 1

            # Presigned stream URL
            url_res = client.get(f"/api/storage/tracks/{track['id']}/stream-url")
            assert url_res.status_code == 200
            assert url_res.json()["stream_url"] == "https://s3.us-west-004.backblazeb2.com/bucket/audio/signed"

            # Invalid ID -> 400
            bad_res = client.get("/api/storage/tracks/not-an-object-id/stream-url")
            assert bad_res.status_code == 400

            # Delete
            del_res = client.delete(f"/api/storage/tracks/{track['id']}")
            assert del_res.status_code == 200
            assert del_res.json()["deleted"] is True
            assert fake_s3.delete_object.called

            # Confirm empty after delete
            list_after = client.get("/api/storage/tracks")
            assert list_after.status_code == 200
            assert list_after.json()["count"] == 0
    finally:
        app.dependency_overrides.clear()


def test_manual_upload_sha256_deduplication_and_safe_delete():
    fake_db = _FakeDB()
    fake_user_id = ObjectId()
    fake_s3 = MagicMock()
    fake_s3.generate_presigned_url.return_value = "https://s3.us-east-005.backblazeb2.com/bucket/audio/signed"

    app.dependency_overrides[get_current_user] = lambda: {"_id": fake_user_id, "username": "tester"}
    app.dependency_overrides[get_db] = lambda: fake_db

    try:
        with patch.object(storage_service.settings, "b2_endpoint_url", "https://s3.us-east-005.backblazeb2.com"), \
             patch.object(storage_service.settings, "b2_bucket_name", "wave-test-bucket"), \
             patch.object(storage_service.settings, "b2_key_id", "test-key-id"), \
             patch.object(storage_service.settings, "b2_application_key", "test-app-key"), \
             patch.object(storage_service, "_get_s3_client", return_value=fake_s3):

            client = TestClient(app)
            audio = b"ID3identicalbytes123456"

            # First upload writes to B2
            r1 = client.post("/api/storage/tracks", files={"file": ("song1.mp3", audio, "audio/mpeg")})
            assert r1.status_code == 201
            t1 = r1.json()
            assert t1["deduplicated"] is False
            assert fake_s3.put_object.call_count == 1

            # Second identical upload reuses B2 object (no second put_object!)
            r2 = client.post("/api/storage/tracks", files={"file": ("song1_copy.mp3", audio, "audio/mpeg")})
            assert r2.status_code == 201
            t2 = r2.json()
            assert t2["deduplicated"] is True
            assert t2["sha256"] == t1["sha256"]
            assert fake_s3.put_object.call_count == 1

            # Deleting first record keeps physical B2 object because second still references it
            assert client.delete(f"/api/storage/tracks/{t1['id']}").status_code == 200
            assert fake_s3.delete_object.call_count == 0

            # Deleting last record deletes the physical B2 object
            assert client.delete(f"/api/storage/tracks/{t2['id']}").status_code == 200
            assert fake_s3.delete_object.call_count == 1
    finally:
        app.dependency_overrides.clear()


def test_b2_cache_lookup_and_enqueue_dedup():
    from app.services import b2_cache_service

    fake_db = _FakeDB()
    fake_db.b2_track_cache.docs["abc123def45"] = {
        "_id": "abc123def45",
        "object_key": "cache/tracks/abc123def45.m4a",
        "bucket": "wave-test-bucket",
        "content_type": "audio/mp4",
        "size_bytes": 3500000,
        "title": "Cached Song",
        "artist": "Test Artist",
    }

    fake_s3 = MagicMock()
    fake_s3.generate_presigned_url.return_value = "https://s3.us-east-005.backblazeb2.com/bucket/cache/signed"
    app.dependency_overrides[get_db] = lambda: fake_db

    async def _noop_bg(*_args, **_kwargs):
        return None

    try:
        with patch.object(storage_service.settings, "b2_endpoint_url", "https://s3.us-east-005.backblazeb2.com"), \
             patch.object(storage_service.settings, "b2_bucket_name", "wave-test-bucket"), \
             patch.object(storage_service.settings, "b2_key_id", "test-key-id"), \
             patch.object(storage_service.settings, "b2_application_key", "test-app-key"), \
             patch.object(storage_service, "_get_s3_client", return_value=fake_s3), \
             patch.object(b2_cache_service, "_get_s3_client", return_value=fake_s3), \
             patch.object(b2_cache_service, "run_background", side_effect=_noop_bg):

            b2_cache_service._in_flight_ids.clear()
            client = TestClient(app)

            # Cache hit
            hit = client.get("/api/storage/cache/abc123def45")
            assert hit.status_code == 200
            assert hit.json()["hit"] is True
            assert hit.json()["stream_url"].startswith("https://")

            # Cache miss + enqueue
            miss = client.get("/api/storage/cache/xyz987uvw65?enqueue=true&title=New+Song")
            assert miss.status_code == 200
            assert miss.json()["hit"] is False
            assert miss.json()["fallback"] == "/api/stream/xyz987uvw65"
            assert miss.json()["cache_task"]["queued"] is True

            # Batch enqueue deduplicates already_cached & in_flight
            enq = client.post(
                "/api/storage/cache/enqueue",
                json={"video_ids": ["abc123def45", "xyz987uvw65", "new11122233", "new11122233"]},
            )
            assert enq.status_code == 200
            body = enq.json()
            assert body["already_cached"] == ["abc123def45"]
            assert body["in_flight"] == ["xyz987uvw65"]
            assert body["queued"] == ["new11122233"]

            # Stats
            stats = client.get("/api/storage/cache-stats")
            assert stats.status_code == 200
            assert stats.json()["cached_tracks"] == 1
            assert stats.json()["cache_bytes"] == 3500000
    finally:
        b2_cache_service._in_flight_ids.clear()
        app.dependency_overrides.clear()


def test_presign_and_complete_client_cache_upload():
    from app.services import b2_cache_service

    fake_db = _FakeDB()
    fake_db.b2_track_cache.docs["already1111"] = {
        "_id": "already1111",
        "object_key": "cache/tracks/already1111.m4a",
        "bucket": "wave-test-bucket",
        "content_type": "audio/mp4",
        "size_bytes": 1200000,
    }
    fake_user = {"_id": ObjectId("507f1f77bcf86cd799439011"), "username": "tester"}
    fake_s3 = MagicMock()
    fake_s3.generate_presigned_url.side_effect = [
        "https://s3.us-east-005.backblazeb2.com/wave-test-bucket/cache/tracks/newvid12345.m4a?sig=put",
        "https://s3.us-east-005.backblazeb2.com/wave-test-bucket/cache/tracks/newvid12345.m4a?sig=get",
    ]
    fake_s3.head_object.return_value = {
        "ContentLength": 2400000,
        "ContentType": "audio/mp4",
    }

    app.dependency_overrides[get_db] = lambda: fake_db
    client = TestClient(app)

    try:
        # Unauthenticated requests rejected
        assert client.post("/api/storage/cache/presign-upload", json={"video_id": "newvid12345"}).status_code == 401
        assert client.post(
            "/api/storage/cache/complete",
            json={"video_id": "newvid12345", "object_key": "cache/tracks/newvid12345.m4a"},
        ).status_code == 401

        app.dependency_overrides[get_current_user] = lambda: fake_user

        with patch.object(storage_service.settings, "b2_endpoint_url", "https://s3.us-east-005.backblazeb2.com"), \
             patch.object(storage_service.settings, "b2_bucket_name", "wave-test-bucket"), \
             patch.object(storage_service.settings, "b2_key_id", "test-key-id"), \
             patch.object(storage_service.settings, "b2_application_key", "test-app-key"), \
             patch.object(storage_service, "_get_s3_client", return_value=fake_s3), \
             patch.object(b2_cache_service, "_get_s3_client", return_value=fake_s3):

            # Already cached skips upload
            already = client.post("/api/storage/cache/presign-upload", json={"video_id": "already1111"})
            assert already.status_code == 200
            assert already.json()["upload_required"] is False
            assert already.json()["already_cached"] is True

            # Oversized track rejected
            too_big = client.post(
                "/api/storage/cache/presign-upload",
                json={"video_id": "newvid12345", "expected_size_bytes": 30 * 1024 * 1024},
            )
            assert too_big.status_code == 400

            # Happy path presign PUT URL
            presign = client.post(
                "/api/storage/cache/presign-upload",
                json={
                    "video_id": "newvid12345",
                    "ext": "m4a",
                    "expected_size_bytes": 2400000,
                    "title": "Client Uploaded",
                    "artist": "Wave Artist",
                },
            )
            assert presign.status_code == 200
            pbody = presign.json()
            assert pbody["upload_required"] is True
            assert pbody["object_key"] == "cache/tracks/newvid12345.m4a"
            assert pbody["method"] == "PUT"
            assert "sig=put" in pbody["upload_url"]

            # Invalid object_key rejected (prevents overwriting user library / path traversal)
            bad_key = client.post(
                "/api/storage/cache/complete",
                json={"video_id": "newvid12345", "object_key": "audio/other-user/secret.mp3"},
            )
            assert bad_key.status_code == 400

            # Happy path complete registers doc in MongoDB and returns presigned GET URL
            done = client.post(
                "/api/storage/cache/complete",
                json={
                    "video_id": "newvid12345",
                    "object_key": "cache/tracks/newvid12345.m4a",
                    "title": "Client Uploaded",
                    "artist": "Wave Artist",
                },
            )
            assert done.status_code == 200
            dbody = done.json()
            assert dbody["cached"] is True
            assert dbody["size_bytes"] == 2400000
            assert "sig=get" in dbody["stream_url"]
            assert fake_db.b2_track_cache.docs["newvid12345"]["source"] == "client_presigned"
    finally:
        app.dependency_overrides.clear()


def test_b2_cache_worker_failure_visibility_and_retry():
    import asyncio
    from unittest.mock import AsyncMock
    from app.services import b2_cache_service

    fake_db = _FakeDB()
    b2_cache_service._in_flight_ids.clear()
    b2_cache_service._recent_failures = 0
    b2_cache_service._last_failure_reason = None
    b2_cache_service._last_failure_video_id = None

    async def _run():
        mock_get_stream = AsyncMock(return_value=None)
        with patch.object(b2_cache_service, "is_b2_configured", return_value=True), \
             patch.object(b2_cache_service.settings, "b2_auto_cache_enabled", True), \
             patch.object(b2_cache_service, "get_stream_url", mock_get_stream), \
             patch.object(b2_cache_service, "_get_total_b2_bytes", AsyncMock(return_value=(0, 0))):
            b2_cache_service._in_flight_ids.add("failvid001")
            await b2_cache_service._cache_single_track_task(fake_db, "failvid001", "New Song", "Artist")

            # Must retry once with prefer_alternate=True
            assert mock_get_stream.await_count == 2
            assert mock_get_stream.await_args_list[0].kwargs.get("prefer_alternate") is False
            assert mock_get_stream.await_args_list[1].kwargs.get("prefer_alternate") is True
            assert "failvid001" not in b2_cache_service._in_flight_ids

            stats = await b2_cache_service.get_cache_stats(fake_db)
            assert stats["recent_failures"] >= 1
            assert stats["last_failure_reason"] == "stream_unavailable"
            assert stats["last_failure_video_id"] == "failvid001"

    asyncio.run(_run())


def test_lyrics_auto_sync_no_blind_bumper_lag():
    from app.services.lyrics_service import calculate_auto_sync_offset

    # When video duration is <= studio duration (delta <= 0) and lyrics don't start < 3s,
    # NO blind bumper lag should be added
    assert calculate_auto_sync_offset(
        channel="Aditya Music",
        video_dur=226.0,
        lrc_dur=226.0,
        first_line_time=5.0,
    ) == 0.0

    # Early overlap (< 3s) still compensates for known channel bumper
    assert calculate_auto_sync_offset(
        channel="Aditya Music",
        video_dur=226.0,
        lrc_dur=226.0,
        first_line_time=1.2,
    ) == 3.5


def test_persistent_b2_cache_jobs_created_on_enqueue():
    import asyncio
    from app.services import b2_cache_service

    fake_db = _FakeDB()
    b2_cache_service._in_flight_ids.clear()

    async def _noop_bg(*_args, **_kwargs):
        return None

    async def _run():
        with patch.object(b2_cache_service, "is_b2_configured", return_value=True), \
             patch.object(b2_cache_service.settings, "b2_auto_cache_enabled", True), \
             patch.object(b2_cache_service, "run_background", side_effect=_noop_bg):
            res = await b2_cache_service.enqueue_track_cache(
                fake_db,
                "raghukula01",
                title="Raghukula Tilaka",
                artist="Test Singer",
            )
            assert res["queued"] is True
            assert "raghukula01" in fake_db.b2_cache_jobs.docs
            assert fake_db.b2_cache_jobs.docs["raghukula01"]["status"] == "pending"

            stats = await b2_cache_service.get_cache_stats(fake_db)
            assert stats["pending_jobs"] == 1

    try:
        asyncio.run(_run())
    finally:
        b2_cache_service._in_flight_ids.clear()
