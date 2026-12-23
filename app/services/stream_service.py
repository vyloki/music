"""
Wave - Stream Service
Audio stream URL management with codec-aware caching, singleflight extraction
deduplication, URL expiry parsing, and recovery.
"""

import asyncio
import logging
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.database import database
from app.services.youtube_service import get_stream_url
from app.utils.cache import stream_l1_cache

logger = logging.getLogger(__name__)

DEFAULT_STREAM_TTL = timedelta(hours=4)
EXTRACTION_TIMEOUT_SECONDS = 12.0
PREWARM_CONCURRENCY = 4
PROXY_DEGRADED_WINDOW_SECONDS = 180.0
PROXY_FAILURE_THRESHOLD = 2

# In-flight extraction deduplication so concurrent /info and /stream requests
# share one yt-dlp extraction instead of running twice.
_inflight_extractions: Dict[str, asyncio.Task] = {}
_prewarm_semaphore: Optional[asyncio.Semaphore] = None
_proxy_failure_count: int = 0
_proxy_last_failure_ts: float = 0.0


def _get_prewarm_semaphore() -> asyncio.Semaphore:
    global _prewarm_semaphore
    if _prewarm_semaphore is None:
        _prewarm_semaphore = asyncio.Semaphore(PREWARM_CONCURRENCY)
    return _prewarm_semaphore


def record_stream_proxy_success() -> None:
    """Reset consecutive proxy failure tracking after a healthy upstream stream."""
    global _proxy_failure_count, _proxy_last_failure_ts
    _proxy_failure_count = 0
    _proxy_last_failure_ts = 0.0


def record_stream_proxy_failure() -> None:
    """Record an upstream extraction or streaming failure for cloud degradation telemetry."""
    global _proxy_failure_count, _proxy_last_failure_ts
    now = time.monotonic()
    if _proxy_last_failure_ts and (now - _proxy_last_failure_ts) > PROXY_DEGRADED_WINDOW_SECONDS:
        _proxy_failure_count = 0
    _proxy_failure_count += 1
    _proxy_last_failure_ts = now


def is_proxy_degraded() -> bool:
    """Return True when recent upstream extractions/streams repeatedly failed (e.g. datacenter IP block)."""
    if _proxy_failure_count < PROXY_FAILURE_THRESHOLD or not _proxy_last_failure_ts:
        return False
    if (time.monotonic() - _proxy_last_failure_ts) > PROXY_DEGRADED_WINDOW_SECONDS:
        return False
    return True


def _stream_cache_key(video_id: str, codec: str = "auto") -> str:
    """Build codec-partitioned cache key so Opus (desktop) and AAC (iOS) URLs never collide."""
    codec_norm = (codec or "auto").lower().strip()
    if codec_norm in ("opus", "aac"):
        return f"{video_id}:{codec_norm}"
    return video_id


def _extract_url_expiry(url: str) -> datetime:
    """Parse actual expiration timestamp from YouTube videoplayback URL query."""
    try:
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query)
        if "expire" in params and params["expire"][0].isdigit():
            expire_ts = int(params["expire"][0])
            # Return 5 minutes before actual expire time for safety margin
            return datetime.fromtimestamp(expire_ts - 300, tz=timezone.utc)
    except Exception:
        pass
    return datetime.now(timezone.utc) + DEFAULT_STREAM_TTL


def format_quality_label(
    acodec: str = "",
    abr: int = 0,
    asr: int = 0,
    bit_depth: int = 0,
    is_lossless: bool = False,
    ext: str = "",
) -> str:
    """Generate a concise, high-contrast typographic quality tag (e.g. 'FLAC 24/96', 'OPUS 160K')."""
    codec_u = (acodec or "").strip().upper()
    if codec_u in ("NONE", "UNKNOWN", "N/A", "NA", "NULL", "AUDIO"):
        codec_u = ""
    if not codec_u and ext:
        ext_u = ext.strip().upper().lstrip(".")
        if ext_u in ("WEBM", "OPUS"):
            codec_u = "OPUS"
        elif ext_u in ("M4A", "MP4", "AAC"):
            codec_u = "AAC"
        elif ext_u == "MP3":
            codec_u = "MP3"
        elif ext_u == "FLAC":
            codec_u = "FLAC"
    if "OPUS" in codec_u:
        codec_u = "OPUS"
    elif "MP4A" in codec_u or "AAC" in codec_u:
        codec_u = "AAC"
    elif "FLAC" in codec_u:
        codec_u = "FLAC"
    elif "ALAC" in codec_u:
        codec_u = "ALAC"
    elif "MP3" in codec_u or "MPEG" in codec_u:
        codec_u = "MP3"

    if is_lossless or codec_u in ("FLAC", "ALAC", "WAV", "PCM"):
        tag = codec_u or "LOSSLESS"
        if bit_depth and asr:
            khz = int(asr // 1000) if asr % 1000 == 0 else round(asr / 1000, 1)
            return f"{tag} {bit_depth}/{khz}"
        if asr:
            khz = int(asr // 1000) if asr % 1000 == 0 else round(asr / 1000, 1)
            return f"{tag} {khz}KHZ"
        return tag

    if codec_u and abr:
        return f"{codec_u} {abr}K"
    if abr:
        return f"{abr}K"
    return codec_u or "AUDIO"


async def invalidate_stream_cache(video_id: str, codec: str = "auto") -> None:
    """Evict a cached stream entry from L1 memory cache (and MongoDB if present)."""
    cache_id = _stream_cache_key(video_id, codec)
    stream_l1_cache.delete(cache_id)
    db = database.db
    if db is not None:
        try:
            await db.stream_cache.delete_one({"_id": cache_id})
        except Exception:
            pass


async def update_stream_cache(video_id: str, stream_info: dict, codec: str = "auto") -> None:
    """Helper to update stream cache in L1 memory and database."""
    if not stream_info or not stream_info.get("url"):
        return

    url = stream_info["url"]
    expires_at = _extract_url_expiry(url)
    cache_id = _stream_cache_key(video_id, codec)

    content_length = stream_info.get("content_length") or stream_info.get("filesize")
    set_data = {
        "video_id": video_id,
        "codec_family": stream_info.get("codec_family") or (codec if codec in ("opus", "aac") else "auto"),
        "stream_url": url,
        "format": stream_info.get("format", ""),
        "ext": stream_info.get("ext", "mp4"),
        "acodec": stream_info.get("acodec", ""),
        "abr": int(stream_info.get("abr") or 0),
        "asr": int(stream_info.get("asr") or 0),
        "duration": stream_info.get("duration", 0),
        "cached_at": datetime.now(timezone.utc),
        "expires_at": expires_at,
    }
    if content_length:
        set_data["content_length"] = int(content_length)
        set_data["filesize"] = int(content_length)
    if stream_info.get("http_headers"):
        set_data["http_headers"] = dict(stream_info["http_headers"])

    ttl_secs = max(60.0, min(1800.0, (expires_at - datetime.now(timezone.utc)).total_seconds()))
    stream_l1_cache.set(cache_id, dict(set_data), ttl=ttl_secs)

    db = database.db
    if db is None:
        return

    await db.stream_cache.update_one(
        {"_id": cache_id},
        {"$set": set_data},
        upsert=True,
    )
    logger.debug(f"🎵 Stream URL cached for {cache_id} (expires: {expires_at})")


async def get_cached_stream_meta(video_id: str, codec: str = "auto") -> Optional[dict]:
    """Return cached stream metadata dict if valid and unexpired (L1 RAM first, then MongoDB)."""
    cache_id = _stream_cache_key(video_id, codec)
    l1_hit = stream_l1_cache.get(cache_id)
    if l1_hit and l1_hit.get("stream_url"):
        exp = l1_hit.get("expires_at")
        if isinstance(exp, datetime):
            exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
            if exp_utc > datetime.now(timezone.utc):
                return l1_hit
        else:
            return l1_hit

    db = database.db
    if db is None:
        return None
    cached = await db.stream_cache.find_one({
        "_id": cache_id,
        "expires_at": {"$gt": datetime.now(timezone.utc)},
    })
    if cached and cached.get("stream_url"):
        exp = cached.get("expires_at")
        ttl_secs = 1800.0
        if isinstance(exp, datetime):
            exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
            ttl_secs = max(60.0, min(1800.0, (exp_utc - datetime.now(timezone.utc)).total_seconds()))
        stream_l1_cache.set(cache_id, dict(cached), ttl=ttl_secs)
        return cached
    return None


async def _extract_and_cache_singleflight(
    video_id: str,
    codec: str = "auto",
    prefer_alternate: bool = False,
) -> Optional[dict]:
    """Extract stream info via singleflight deduplication and persist to L1 + MongoDB stream_cache."""
    cache_id = _stream_cache_key(video_id, codec)
    existing_task = _inflight_extractions.get(cache_id)
    if existing_task is not None and not existing_task.done() and not prefer_alternate:
        return await asyncio.wait_for(asyncio.shield(existing_task), timeout=EXTRACTION_TIMEOUT_SECONDS)

    async def _worker() -> Optional[dict]:
        result = await get_stream_url(video_id, codec=codec, prefer_alternate=prefer_alternate)
        if result and result.get("url"):
            record_stream_proxy_success()
            try:
                await update_stream_cache(video_id, result, codec=codec)
            except Exception as e:
                logger.debug(f"Cache update skipped for {cache_id}: {e}")
        else:
            record_stream_proxy_failure()
        return result

    task = asyncio.create_task(_worker())
    _inflight_extractions[cache_id] = task
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=EXTRACTION_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning(f"⏱️ Stream extraction timed out after {EXTRACTION_TIMEOUT_SECONDS}s for {cache_id}")
        return None
    finally:
        if _inflight_extractions.get(cache_id) is task:
            _inflight_extractions.pop(cache_id, None)


async def get_cached_stream_info(
    video_id: str,
    force_refresh: bool = False,
    codec: str = "auto",
) -> Optional[dict]:
    """Return cached or freshly extracted stream info dict (deduplicated across concurrent callers)."""
    if force_refresh:
        stream_l1_cache.delete(_stream_cache_key(video_id, codec))
    else:
        cached = await get_cached_stream_meta(video_id, codec=codec)
        if cached and cached.get("stream_url"):
            logger.debug(f"📦 Stream cache hit: {video_id} ({codec})")
            return {
                "url": cached["stream_url"],
                "format": cached.get("format") or "audio only",
                "ext": cached.get("ext") or "mp4",
                "acodec": cached.get("acodec") or "",
                "abr": int(cached.get("abr") or 0),
                "asr": int(cached.get("asr") or 0),
                "duration": cached.get("duration", 0),
                "filesize": cached.get("filesize") or cached.get("content_length"),
                "http_headers": cached.get("http_headers") or {},
            }

    return await _extract_and_cache_singleflight(video_id, codec=codec, prefer_alternate=force_refresh)


async def get_cached_stream_url(video_id: str, force_refresh: bool = False, codec: str = "auto") -> str | None:
    """
    Get a stream URL, using codec-specific cache if available and not expired.
    If force_refresh is True, bypasses cache and updates with a freshly extracted URL.
    """
    info = await get_cached_stream_info(video_id, force_refresh=force_refresh, codec=codec)
    if not info or not info.get("url"):
        logger.error(f"❌ Failed to extract stream URL for {video_id} ({codec})")
        return None
    return info["url"]


async def persist_stream_size(video_id: str, codec: str, total_size: int) -> None:
    """Persist discovered upstream Content-Length in MongoDB without blocking stream response."""
    db = database.db
    if db is None or not total_size:
        return
    cache_id = _stream_cache_key(video_id, codec)
    cached = stream_l1_cache.get(cache_id)
    if isinstance(cached, dict):
        cached["content_length"] = int(total_size)
        cached["filesize"] = int(total_size)
    await db.stream_cache.update_one(
        {"_id": cache_id},
        {"$set": {"content_length": int(total_size), "filesize": int(total_size)}},
    )


async def prewarm_stream_candidates(video_ids: List[str], codec: str = "auto") -> Dict[str, object]:
    """Identify cached vs uncached tracks and pre-extract missing ones under bounded concurrency."""
    from app.tasks import run_background

    codec_norm = (codec or "auto").lower().strip()
    if codec_norm not in ("opus", "aac", "auto"):
        codec_norm = "auto"

    cached_ids: List[str] = []
    queued_ids: List[str] = []

    async def _warm_one(vid: str) -> None:
        async with _get_prewarm_semaphore():
            await get_cached_stream_info(vid, codec=codec_norm)

    for vid in video_ids:
        meta = await get_cached_stream_meta(vid, codec=codec_norm)
        if meta and meta.get("stream_url"):
            cached_ids.append(vid)
            continue
        cache_key = _stream_cache_key(vid, codec_norm)
        inflight = _inflight_extractions.get(cache_key)
        if inflight is not None and not inflight.done():
            queued_ids.append(vid)
            continue
        if len(queued_ids) < 5:
            queued_ids.append(vid)
            await run_background(_warm_one, vid)

    return {
        "cached": cached_ids,
        "queued": queued_ids,
        "proxy_degraded": is_proxy_degraded(),
    }
