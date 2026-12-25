"""
Wave - Background Backblaze B2 Track Cache Service

Deduplicated, low-concurrency background caching of YouTube/queue/playlist
audio tracks into Backblaze B2 under `cache/tracks/{video_id}.{ext}` so:
  - Repeat plays and queued next tracks load directly from B2.
  - Identical `video_id` tracks are NEVER downloaded or uploaded twice.
  - Total auto-cached + uploaded storage respects `B2_AUTO_CACHE_MAX_GB` (default 8.5 GB)
    to stay safely inside the 10 GB Backblaze B2 free tier.
  - User-uploaded tracks under `audio/` are never evicted by cache guards.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings
from app.services.http_client import get_stream_client
from app.utils.cache import b2_meta_l1_cache, b2_presign_l1_cache
from app.services.storage_service import (
    ALLOWED_AUDIO_MIME_BY_EXT,
    StorageNotConfiguredError,
    StorageNotFoundError,
    StorageValidationError,
    _generate_presigned_get_url,
    _generate_presigned_put_url,
    _get_s3_client,
    _head_object_metadata,
    is_b2_configured,
)
from app.services.youtube_service import get_stream_url
from app.tasks import run_background

logger = logging.getLogger(__name__)

# Concurrency cap so background caching never starves CPU/network/event loop
_CACHE_SEMAPHORE = asyncio.Semaphore(2)
_MAX_SINGLE_CACHE_BYTES = 25 * 1024 * 1024  # 25 MB safety limit per cached track
_SKIP_ID_PREFIXES = ("am_", "ext_", "sub_", "jf_", "plex_")

# Negative-cache sentinel so non-B2 tracks skip MongoDB immediately
_B2_MISS_SENTINEL = False
_B2_POS_META_TTL = 1800.0   # 30 min positive metadata TTL
_B2_NEG_META_TTL = 120.0    # 2 min negative miss TTL (new uploads appear quickly)
_B2_PRESIGN_MARGIN = 300    # Refresh presigned URL 5 min before signature expires

_in_flight_ids: set[str] = set()
_in_flight_lock = asyncio.Lock()
_recent_failures = 0
_last_failure_reason: Optional[str] = None
_last_failure_video_id: Optional[str] = None


def _presign_cache_ttl(expires_in: int) -> float:
    return float(max(60, min(expires_in - _B2_PRESIGN_MARGIN, 2700)))


def invalidate_b2_l1_cache(video_id: str) -> None:
    """Evict a track from both B2 L1 metadata and presigned URL caches."""
    vid = (video_id or "").strip()
    if not vid:
        return
    b2_meta_l1_cache.delete(vid)
    b2_presign_l1_cache.delete(vid)


def _set_b2_meta_l1(video_id: str, doc: Dict[str, Any]) -> Dict[str, Any]:
    meta = {
        "object_key": doc["object_key"],
        "content_type": doc.get("content_type", "audio/mp4"),
        "size_bytes": int(doc.get("size_bytes", 0)),
        "title": doc.get("title", ""),
        "artist": doc.get("artist", ""),
    }
    b2_meta_l1_cache.set(video_id, meta, ttl=_B2_POS_META_TTL)
    return meta


async def _touch_last_accessed(db, video_id: str) -> None:
    """Background LRU timestamp update (never blocks the playback hot path)."""
    if db is None:
        return
    try:
        await db.b2_track_cache.update_one(
            {"_id": video_id},
            {"$set": {"last_accessed_at": datetime.now(timezone.utc)}},
        )
    except Exception:
        pass


async def _get_or_sign_presigned_url(video_id: str, object_key: str, expires_in: int) -> str:
    """Return a cached presigned B2 GET URL or sign a new one in a worker thread."""
    cached = b2_presign_l1_cache.get(video_id)
    if cached and cached[0] == object_key:
        return cached[1]
    url = await asyncio.to_thread(_generate_presigned_get_url, object_key, expires_in)
    b2_presign_l1_cache.set(video_id, (object_key, url), ttl=_presign_cache_ttl(expires_in))
    return url


async def warm_b2_l1_index(db) -> int:
    """
    Preload all `b2_track_cache` metadata into `b2_meta_l1_cache` on server startup.
    Makes every B2 hit/miss check <0.01 ms with zero MongoDB network round trips.
    """
    if not is_b2_configured() or db is None:
        return 0
    try:
        cursor = db.b2_track_cache.find(
            {"object_key": {"$exists": True, "$ne": ""}},
            {"_id": 1, "object_key": 1, "content_type": 1, "size_bytes": 1, "title": 1, "artist": 1},
        )
        loaded = 0
        async for doc in cursor:
            vid = str(doc.get("_id") or "").strip()
            if not vid or not doc.get("object_key"):
                continue
            _set_b2_meta_l1(vid, doc)
            loaded += 1
            if loaded >= b2_meta_l1_cache.maxsize:
                break
        logger.info(f"Pre-warmed B2 L1 index with {loaded} cached track(s).")
        return loaded
    except Exception as exc:
        logger.debug(f"B2 L1 index warmup skipped: {exc}")
        return 0


def _record_cache_failure(video_id: str, reason: str) -> None:
    global _recent_failures, _last_failure_reason, _last_failure_video_id
    _recent_failures += 1
    _last_failure_reason = reason
    _last_failure_video_id = video_id


def _normalize_ext(raw_ext: Optional[str]) -> str:
    ext = (raw_ext or "m4a").strip().lower().lstrip(".")
    dot_ext = f".{ext}"
    if dot_ext in ALLOWED_AUDIO_MIME_BY_EXT:
        return dot_ext
    return ".m4a"


def _mime_for_dot_ext(dot_ext: str) -> str:
    return ALLOWED_AUDIO_MIME_BY_EXT.get(dot_ext, "audio/mp4")


def is_cacheable_video_id(video_id: str) -> bool:
    vid = (video_id or "").strip()
    if not vid or len(vid) > 64:
        return False
    if vid.startswith(_SKIP_ID_PREFIXES):
        return False
    return True


async def _get_total_b2_bytes(db) -> tuple[int, int]:
    """Return (cloud_tracks_bytes, cache_tracks_bytes) from MongoDB."""
    if db is None:
        return 0, 0
    cloud_bytes = 0
    cache_bytes = 0
    try:
        agg_cloud = await db.cloud_tracks.aggregate([
            {"$group": {"_id": "$object_key", "size": {"$first": "$size_bytes"}}},
            {"$group": {"_id": None, "total": {"$sum": "$size"}}},
        ]).to_list(length=1)
        if agg_cloud:
            cloud_bytes = int(agg_cloud[0].get("total") or 0)
    except Exception as exc:
        logger.debug(f"cloud_tracks byte aggregate failed: {exc}")

    try:
        agg_cache = await db.b2_track_cache.aggregate([
            {"$group": {"_id": None, "total": {"$sum": "$size_bytes"}}},
        ]).to_list(length=1)
        if agg_cache:
            cache_bytes = int(agg_cache[0].get("total") or 0)
    except Exception as exc:
        logger.debug(f"b2_track_cache byte aggregate failed: {exc}")

    return cloud_bytes, cache_bytes


def _auto_cache_cap_bytes() -> int:
    gb = max(0.1, float(settings.b2_auto_cache_max_gb))
    return int(gb * 1024 * 1024 * 1024)


async def get_cache_stats(db) -> Dict[str, Any]:
    """Return non-secret Backblaze B2 cache usage and capacity stats."""
    cloud_bytes, cache_bytes = await _get_total_b2_bytes(db)
    cap_bytes = _auto_cache_cap_bytes()
    total_bytes = cloud_bytes + cache_bytes
    cached_count = 0
    pending_jobs = 0
    if db is not None:
        try:
            cached_count = int(await db.b2_track_cache.count_documents({}))
        except Exception:
            cached_count = 0
        try:
            pending_jobs = int(await db.b2_cache_jobs.count_documents({"status": "pending"}))
        except Exception:
            pending_jobs = 0

    async with _in_flight_lock:
        in_flight_count = len(_in_flight_ids)

    return {
        "configured": is_b2_configured(),
        "auto_cache_enabled": bool(settings.b2_auto_cache_enabled),
        "cached_tracks": cached_count,
        "cache_bytes": cache_bytes,
        "cloud_library_bytes": cloud_bytes,
        "total_used_bytes": total_bytes,
        "cap_bytes": cap_bytes,
        "cap_gb": float(settings.b2_auto_cache_max_gb),
        "remaining_bytes": max(0, cap_bytes - total_bytes),
        "in_flight": in_flight_count,
        "pending_jobs": pending_jobs,
        "recent_failures": _recent_failures,
        "last_failure_reason": _last_failure_reason,
        "last_failure_video_id": _last_failure_video_id,
    }


async def get_cached_track_url(db, video_id: str) -> Optional[Dict[str, Any]]:
    """
    Look up a cached track by `video_id` using L1 RAM index + presign cache first,
    falling back to MongoDB only on L1 miss. Updates `last_accessed_at` in the
    background so playback resolution adds 0 ms of DB write latency.
    """
    if not is_b2_configured() or not is_cacheable_video_id(video_id):
        return None

    meta = b2_meta_l1_cache.get(video_id)
    if meta is _B2_MISS_SENTINEL:
        return None

    if meta is None:
        if db is None:
            return None
        doc = await db.b2_track_cache.find_one(
            {"_id": video_id},
            {"_id": 1, "object_key": 1, "bucket": 1, "content_type": 1, "size_bytes": 1, "title": 1, "artist": 1},
        )
        if not doc or not doc.get("object_key"):
            b2_meta_l1_cache.set(video_id, _B2_MISS_SENTINEL, ttl=_B2_NEG_META_TTL)
            return None
        meta = _set_b2_meta_l1(video_id, doc)

    expires_in = max(60, min(int(settings.b2_presign_ttl_seconds), 86400))
    stream_url = await _get_or_sign_presigned_url(video_id, meta["object_key"], expires_in)

    # Fire-and-forget LRU timestamp update (never blocks the response)
    if db is not None:
        await run_background(_touch_last_accessed, db, video_id)

    return {
        "hit": True,
        "video_id": video_id,
        "title": meta.get("title", ""),
        "artist": meta.get("artist", ""),
        "content_type": meta.get("content_type", "audio/mp4"),
        "size_bytes": int(meta.get("size_bytes", 0)),
        "stream_url": stream_url,
        "expires_in": expires_in,
        "storage_provider": "backblaze_b2",
    }


async def get_cached_track_urls_batch(db, video_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """
    Resolve presigned Backblaze B2 HTTPS URLs for up to 50 tracks using L1 RAM
    metadata + presigned URL caches, querying MongoDB ONLY for unknown IDs.
    """
    if not is_b2_configured():
        return {}

    clean_ids: List[str] = []
    seen = set()
    for raw in video_ids:
        vid = (raw or "").strip()
        if not vid or vid in seen or not is_cacheable_video_id(vid):
            continue
        seen.add(vid)
        clean_ids.append(vid)
        if len(clean_ids) >= 50:
            break

    if not clean_ids:
        return {}

    expires_in = max(60, min(int(settings.b2_presign_ttl_seconds), 86400))
    presign_ttl = _presign_cache_ttl(expires_in)

    resolved_meta: Dict[str, Dict[str, Any]] = {}
    unknown_ids: List[str] = []

    for vid in clean_ids:
        meta = b2_meta_l1_cache.get(vid)
        if meta is _B2_MISS_SENTINEL:
            continue
        if meta is not None:
            resolved_meta[vid] = meta
        else:
            unknown_ids.append(vid)

    if unknown_ids and db is not None:
        cursor = db.b2_track_cache.find(
            {"_id": {"$in": unknown_ids}},
            {"_id": 1, "object_key": 1, "content_type": 1, "size_bytes": 1, "title": 1, "artist": 1},
        )
        docs = await cursor.to_list(length=len(unknown_ids))
        found_ids = set()
        for d in docs:
            key = d.get("object_key")
            if not key:
                continue
            vid = str(d["_id"])
            found_ids.add(vid)
            resolved_meta[vid] = _set_b2_meta_l1(vid, d)
        for vid in unknown_ids:
            if vid not in found_ids:
                b2_meta_l1_cache.set(vid, _B2_MISS_SENTINEL, ttl=_B2_NEG_META_TTL)

    if not resolved_meta:
        return {}

    out: Dict[str, Dict[str, Any]] = {}
    to_sign: List[tuple[str, Dict[str, Any]]] = []

    for vid, meta in resolved_meta.items():
        cached_url = b2_presign_l1_cache.get(vid)
        if cached_url and cached_url[0] == meta["object_key"]:
            out[vid] = {
                "stream_url": cached_url[1],
                "expires_in": expires_in,
                "content_type": meta.get("content_type", "audio/mp4"),
                "size_bytes": int(meta.get("size_bytes", 0)),
            }
        else:
            to_sign.append((vid, meta))

    if to_sign:
        def _sign_missing() -> Dict[str, Dict[str, Any]]:
            signed: Dict[str, Dict[str, Any]] = {}
            for vid, meta in to_sign:
                key = meta["object_key"]
                url = _generate_presigned_get_url(key, expires_in)
                b2_presign_l1_cache.set(vid, (key, url), ttl=presign_ttl)
                signed[vid] = {
                    "stream_url": url,
                    "expires_in": expires_in,
                    "content_type": meta.get("content_type", "audio/mp4"),
                    "size_bytes": int(meta.get("size_bytes", 0)),
                }
            return signed

        out.update(await asyncio.to_thread(_sign_missing))

    return out


async def _download_audio_bytes(video_id: str, prefer_alternate: bool = False) -> Optional[tuple[bytes, str, str]]:
    """
    Resolve stream URL via existing YouTube service and download bytes using
    bounded streaming HTTP Range chunks (1 MB each). This bypasses YouTube's real-time
    CDN throttling, prevents RAM over-buffering on HTTP 200, and avoids 403s.
    """
    stream_info = await get_stream_url(video_id, codec="auto", prefer_alternate=prefer_alternate)
    if not stream_info or not stream_info.get("url"):
        logger.warning(f"B2 cache download skipped for {video_id}: stream URL unavailable (prefer_alternate={prefer_alternate})")
        _record_cache_failure(video_id, "stream_unavailable")
        return None

    url = stream_info["url"]
    base_headers = dict(stream_info.get("http_headers") or {})
    dot_ext = _normalize_ext(stream_info.get("ext"))
    mime = _mime_for_dot_ext(dot_ext)

    client = get_stream_client()
    chunk_size = 1024 * 1024  # 1 MB bounded range requests
    offset = 0
    total_size: Optional[int] = None
    if stream_info.get("filesize"):
        try:
            fs = int(stream_info["filesize"])
            if fs > 0:
                total_size = fs
        except (TypeError, ValueError):
            pass

    if total_size and total_size > _MAX_SINGLE_CACHE_BYTES:
        logger.info(f"Skipping B2 cache for {video_id}: exceeds 25 MB limit ({total_size} bytes)")
        _record_cache_failure(video_id, "exceeds_25mb")
        return None

    buf = bytearray()
    while True:
        end = offset + chunk_size - 1
        if total_size is not None:
            end = min(end, total_size - 1)
        if offset > end:
            break

        headers = dict(base_headers)
        headers["Range"] = f"bytes={offset}-{end}"

        async with client.stream("GET", url, headers=headers, timeout=25.0) as resp:
            if resp.status_code not in (200, 206):
                logger.warning(
                    f"B2 cache download HTTP {resp.status_code} for {video_id} "
                    f"at offset {offset} (prefer_alternate={prefer_alternate})"
                )
                if offset == 0:
                    _record_cache_failure(video_id, f"http_{resp.status_code}")
                    return None
                break

            # Parse authoritative total size from Content-Range: bytes start-end/total
            cr = resp.headers.get("content-range", "")
            if "/" in cr:
                total_part = cr.rsplit("/", 1)[-1].strip()
                if total_part.isdigit():
                    total_size = int(total_part)
                    if total_size > _MAX_SINGLE_CACHE_BYTES:
                        logger.info(f"Skipping B2 cache for {video_id}: total {total_size} > 25 MB")
                        _record_cache_failure(video_id, "exceeds_25mb")
                        return None

            chunk_bytes = 0
            async for part in resp.aiter_bytes(chunk_size=65536):
                if not part:
                    continue
                if len(buf) + len(part) > _MAX_SINGLE_CACHE_BYTES:
                    logger.warning(f"Aborting B2 cache for {video_id}: stream exceeded 25 MB")
                    _record_cache_failure(video_id, "exceeds_25mb")
                    return None
                buf.extend(part)
                chunk_bytes += len(part)

            if chunk_bytes == 0:
                break

            expected_len = end - offset + 1
            offset += chunk_bytes

            if resp.status_code == 200:
                break
            if total_size is not None and offset >= total_size:
                break
            if chunk_bytes < expected_len:
                break

    if not buf:
        _record_cache_failure(video_id, "empty_body")
        return None
    return bytes(buf), dot_ext, mime


async def _cache_single_track_task(db, video_id: str, title: str = "", artist: str = "") -> None:
    """Background worker that downloads and uploads one track to B2 if missing and under cap."""
    try:
        async with _CACHE_SEMAPHORE:
            if not is_b2_configured() or not settings.b2_auto_cache_enabled or db is None:
                return

            # Re-check deduplication right before downloading
            existing = await db.b2_track_cache.find_one({"_id": video_id}, {"_id": 1})
            if existing:
                return

            # Free-tier safety cap check
            cloud_bytes, cache_bytes = await _get_total_b2_bytes(db)
            if (cloud_bytes + cache_bytes) >= _auto_cache_cap_bytes():
                logger.warning("B2 auto-cache skipped: reached configured free-tier safety cap.")
                _record_cache_failure(video_id, "cap_reached")
                return

            downloaded = await _download_audio_bytes(video_id, prefer_alternate=False)
            if not downloaded:
                # Single retry with alternate extractor profile on transient 403 / empty extraction
                downloaded = await _download_audio_bytes(video_id, prefer_alternate=True)
            if not downloaded:
                return
            data, dot_ext, mime = downloaded

            if (cloud_bytes + cache_bytes + len(data)) > _auto_cache_cap_bytes():
                logger.warning(f"B2 auto-cache skipped for {video_id}: would exceed safety cap.")
                _record_cache_failure(video_id, "cap_reached")
                return

            bucket = settings.b2_bucket_name.strip()
            object_key = f"cache/tracks/{video_id}{dot_ext}"

            def _put_object() -> None:
                client = _get_s3_client()
                client.put_object(
                    Bucket=bucket,
                    Key=object_key,
                    Body=data,
                    ContentType=mime,
                    CacheControl="private, max-age=604800",
                )

            await asyncio.to_thread(_put_object)

            now = datetime.now(timezone.utc)
            await db.b2_track_cache.update_one(
                {"_id": video_id},
                {
                    "$setOnInsert": {
                        "object_key": object_key,
                        "bucket": bucket,
                        "content_type": mime,
                        "size_bytes": len(data),
                        "title": (title or "")[:200],
                        "artist": (artist or "")[:200],
                        "cached_at": now,
                        "last_accessed_at": now,
                    }
                },
                upsert=True,
            )
            invalidate_b2_l1_cache(video_id)
            _set_b2_meta_l1(video_id, {
                "object_key": object_key,
                "content_type": mime,
                "size_bytes": len(data),
                "title": (title or "")[:200],
                "artist": (artist or "")[:200],
            })
            try:
                await db.b2_cache_jobs.delete_one({"_id": video_id})
            except Exception:
                pass
            logger.info(f"Cached track {video_id} to B2 ({len(data) / (1024 * 1024):.2f} MB)")
    except (ClientError, BotoCoreError) as exc:
        logger.warning(f"B2 background upload failed for {video_id}: {type(exc).__name__}")
        _record_cache_failure(video_id, f"b2_error:{type(exc).__name__}")
    except Exception as exc:
        logger.warning(f"B2 background cache error for {video_id}: {type(exc).__name__}: {exc}")
        _record_cache_failure(video_id, f"error:{type(exc).__name__}")
    finally:
        async with _in_flight_lock:
            _in_flight_ids.discard(video_id)


async def _enqueue_persistent_job(db, video_id: str, title: str = "", artist: str = "") -> None:
    """Persist a pending B2 cache job in MongoDB so external non-blocked workers can fulfill it."""
    if db is None:
        return
    now = datetime.now(timezone.utc)
    try:
        await db.b2_cache_jobs.update_one(
            {"_id": video_id},
            {
                "$setOnInsert": {
                    "video_id": video_id,
                    "title": (title or "")[:200],
                    "artist": (artist or "")[:200],
                    "status": "pending",
                    "attempts": 0,
                    "last_error": None,
                    "created_at": now,
                    "updated_at": now,
                }
            },
            upsert=True,
        )
    except Exception as exc:
        logger.debug(f"Failed to persist b2_cache_job for {video_id}: {exc}")


async def enqueue_track_cache(
    db,
    video_id: str,
    title: str = "",
    artist: str = "",
) -> Dict[str, Any]:
    """Queue a single track for non-blocking background caching in Backblaze B2."""
    vid = (video_id or "").strip()
    if not is_b2_configured():
        return {"queued": False, "reason": "b2_not_configured", "video_id": vid}
    if not settings.b2_auto_cache_enabled:
        return {"queued": False, "reason": "auto_cache_disabled", "video_id": vid}
    if not is_cacheable_video_id(vid):
        return {"queued": False, "reason": "not_cacheable", "video_id": vid}
    if db is None:
        return {"queued": False, "reason": "db_unavailable", "video_id": vid}

    # Check MongoDB dedup first
    existing = await db.b2_track_cache.find_one({"_id": vid}, {"_id": 1})
    if existing:
        return {"queued": False, "reason": "already_cached", "video_id": vid}

    # Always persist job so external non-blocked worker can upload even if Render IP is blocked
    await _enqueue_persistent_job(db, vid, title=title, artist=artist)

    async with _in_flight_lock:
        if vid in _in_flight_ids:
            return {"queued": False, "reason": "in_flight", "video_id": vid}
        _in_flight_ids.add(vid)

    await run_background(_cache_single_track_task, db, vid, title, artist)
    return {"queued": True, "reason": "enqueued", "video_id": vid}


async def enqueue_batch_cache(
    db,
    items: Iterable[Dict[str, str]],
    max_items: int = 25,
) -> Dict[str, Any]:
    """
    Deduplicate and enqueue missing queue or playlist tracks for background B2 caching.
    Returns counts of queued, already_cached, in_flight, and skipped items.
    """
    queued: List[str] = []
    skipped_cached: List[str] = []
    skipped_inflight: List[str] = []
    skipped_other = 0
    seen = set()

    for item in items:
        if len(queued) >= max_items:
            break
        vid = (item.get("video_id") or "").strip()
        if not vid or vid in seen:
            continue
        seen.add(vid)
        res = await enqueue_track_cache(
            db=db,
            video_id=vid,
            title=item.get("title", ""),
            artist=item.get("artist", ""),
        )
        if res["queued"]:
            queued.append(vid)
        elif res["reason"] == "already_cached":
            skipped_cached.append(vid)
        elif res["reason"] == "in_flight":
            skipped_inflight.append(vid)
        else:
            skipped_other += 1

    return {
        "queued": queued,
        "already_cached": skipped_cached,
        "in_flight": skipped_inflight,
        "skipped": skipped_other,
    }


def _is_valid_cache_object_key(video_id: str, object_key: str) -> bool:
    """Strictly verify a client-supplied object key belongs to cache/tracks/{video_id}.{ext}."""
    key = (object_key or "").strip()
    pattern = rf"^cache/tracks/{re.escape(video_id)}\.[a-z0-9]{{2,5}}$"
    return bool(re.match(pattern, key))


async def presign_cache_upload(
    db,
    video_id: str,
    ext: str = "m4a",
    content_type: Optional[str] = None,
    expected_size_bytes: int = 0,
    title: str = "",
    artist: str = "",
) -> Dict[str, Any]:
    """
    Generate a short-lived presigned Backblaze B2 PUT URL so non-blocked clients
    (e.g., iOS native extractor or external cache workers) can upload missing audio
    tracks directly to B2 without streaming bytes through the Render server.
    """
    vid = (video_id or "").strip()
    if not is_b2_configured():
        raise StorageNotConfiguredError(
            "Backblaze B2 is not configured. Set B2_ENDPOINT_URL, B2_BUCKET_NAME, "
            "B2_KEY_ID, and B2_APPLICATION_KEY."
        )
    if not settings.b2_auto_cache_enabled:
        return {"upload_required": False, "reason": "auto_cache_disabled", "video_id": vid}
    if not is_cacheable_video_id(vid):
        raise StorageValidationError("Track ID is not eligible for B2 caching.")
    if db is None:
        raise RuntimeError("Database is unavailable.")

    size_int = int(expected_size_bytes or 0)
    if size_int < 0:
        raise StorageValidationError("expected_size_bytes cannot be negative.")
    if size_int > _MAX_SINGLE_CACHE_BYTES:
        raise StorageValidationError(
            f"Track exceeds maximum cache size of {_MAX_SINGLE_CACHE_BYTES // (1024 * 1024)} MB."
        )

    existing = await db.b2_track_cache.find_one(
        {"_id": vid},
        {"_id": 1, "object_key": 1},
    )
    if existing and existing.get("object_key"):
        return {
            "upload_required": False,
            "already_cached": True,
            "reason": "already_cached",
            "video_id": vid,
            "object_key": existing["object_key"],
        }

    cloud_bytes, cache_bytes = await _get_total_b2_bytes(db)
    cap_bytes = _auto_cache_cap_bytes()
    if (cloud_bytes + cache_bytes + size_int) > cap_bytes:
        return {
            "upload_required": False,
            "already_cached": False,
            "reason": "cap_reached",
            "video_id": vid,
        }

    dot_ext = _normalize_ext(ext)
    canonical_mime = _mime_for_dot_ext(dot_ext)
    provided_mime = (content_type or "").split(";")[0].strip().lower()
    if provided_mime and provided_mime not in ("application/octet-stream", canonical_mime) and not provided_mime.startswith("audio/"):
        raise StorageValidationError(f"Invalid content type '{provided_mime}' for cache upload.")

    object_key = f"cache/tracks/{vid}{dot_ext}"
    bucket = settings.b2_bucket_name.strip()
    expires_in = max(60, min(int(settings.b2_presign_ttl_seconds), 300))

    upload_url = await asyncio.to_thread(
        _generate_presigned_put_url,
        object_key,
        canonical_mime,
        expires_in,
    )

    return {
        "upload_required": True,
        "already_cached": False,
        "video_id": vid,
        "object_key": object_key,
        "bucket": bucket,
        "content_type": canonical_mime,
        "method": "PUT",
        "upload_url": upload_url,
        "headers": {"Content-Type": canonical_mime},
        "expires_in": expires_in,
        "max_bytes": _MAX_SINGLE_CACHE_BYTES,
        "title": (title or "")[:200],
        "artist": (artist or "")[:200],
    }


async def complete_cache_upload(
    db,
    video_id: str,
    object_key: str,
    title: str = "",
    artist: str = "",
) -> Dict[str, Any]:
    """
    Verify a client-uploaded B2 cache object via head_object and atomically
    register it in MongoDB `b2_track_cache`.
    """
    vid = (video_id or "").strip()
    key = (object_key or "").strip()
    if not is_b2_configured():
        raise StorageNotConfiguredError(
            "Backblaze B2 is not configured. Set B2_ENDPOINT_URL, B2_BUCKET_NAME, "
            "B2_KEY_ID, and B2_APPLICATION_KEY."
        )
    if not settings.b2_auto_cache_enabled:
        raise StorageValidationError("B2 auto-cache is disabled.")
    if not is_cacheable_video_id(vid):
        raise StorageValidationError("Track ID is not eligible for B2 caching.")
    if not _is_valid_cache_object_key(vid, key):
        raise StorageValidationError("Invalid object_key for cache track.")
    if db is None:
        raise RuntimeError("Database is unavailable.")

    meta = await asyncio.to_thread(_head_object_metadata, key)
    if not meta:
        raise StorageNotFoundError("Uploaded object not found in Backblaze B2.")

    size_bytes = int(meta.get("content_length") or 0)
    if size_bytes <= 0:
        raise StorageValidationError("Uploaded object is empty.")
    if size_bytes > _MAX_SINGLE_CACHE_BYTES:
        raise StorageValidationError(
            f"Uploaded object exceeds maximum cache size of {_MAX_SINGLE_CACHE_BYTES // (1024 * 1024)} MB."
        )

    existing = await db.b2_track_cache.find_one({"_id": vid}, {"_id": 1, "object_key": 1, "size_bytes": 1, "content_type": 1})
    if not existing:
        cloud_bytes, cache_bytes = await _get_total_b2_bytes(db)
        if (cloud_bytes + cache_bytes + size_bytes) > _auto_cache_cap_bytes():
            logger.warning(f"B2 client cache finalize skipped for {vid}: would exceed safety cap.")
            raise StorageValidationError("B2 cache safety cap reached.")

    dot_ext = _normalize_ext(key.rsplit(".", 1)[-1] if "." in key else "m4a")
    mime = meta.get("content_type") or ""
    if not mime or mime == "application/octet-stream" or not mime.startswith("audio/"):
        mime = _mime_for_dot_ext(dot_ext)

    bucket = settings.b2_bucket_name.strip()
    now = datetime.now(timezone.utc)
    await db.b2_track_cache.update_one(
        {"_id": vid},
        {
            "$setOnInsert": {
                "object_key": key,
                "bucket": bucket,
                "content_type": mime,
                "size_bytes": size_bytes,
                "title": (title or "")[:200],
                "artist": (artist or "")[:200],
                "cached_at": now,
                "last_accessed_at": now,
                "source": "client_presigned",
            }
        },
        upsert=True,
    )
    invalidate_b2_l1_cache(vid)
    _set_b2_meta_l1(vid, {
        "object_key": key,
        "content_type": mime,
        "size_bytes": size_bytes,
        "title": (title or "")[:200],
        "artist": (artist or "")[:200],
    })
    try:
        await db.b2_cache_jobs.delete_one({"_id": vid})
    except Exception:
        pass

    expires_in = max(60, min(int(settings.b2_presign_ttl_seconds), 86400))
    stream_url = await _get_or_sign_presigned_url(vid, key, expires_in)
    logger.info(f"Registered client-uploaded B2 cache track {vid} ({size_bytes / (1024 * 1024):.2f} MB)")

    return {
        "cached": True,
        "video_id": vid,
        "object_key": key,
        "content_type": mime,
        "size_bytes": size_bytes,
        "stream_url": stream_url,
        "expires_in": expires_in,
        "storage_provider": "backblaze_b2",
    }
