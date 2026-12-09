"""
Wave - Stream Service
Audio stream URL management with codec-aware caching, singleflight extraction
deduplication, URL expiry parsing, and recovery.
"""

import asyncio
import logging
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

from app.database import database
from app.services.youtube_service import get_stream_url

logger = logging.getLogger(__name__)

DEFAULT_STREAM_TTL = timedelta(hours=4)

# In-flight extraction deduplication so concurrent /info and /stream requests
# share one yt-dlp extraction instead of running twice.
_inflight_extractions: Dict[str, asyncio.Task] = {}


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


async def update_stream_cache(video_id: str, stream_info: dict, codec: str = "auto") -> None:
    """Helper to update stream cache in database."""
    db = database.db
    if db is None or not stream_info or not stream_info.get("url"):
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

    await db.stream_cache.update_one(
        {"_id": cache_id},
        {"$set": set_data},
        upsert=True,
    )
    logger.debug(f"🎵 Stream URL cached for {cache_id} (expires: {expires_at})")


async def get_cached_stream_meta(video_id: str, codec: str = "auto") -> Optional[dict]:
    """Return cached stream metadata dict if valid and unexpired."""
    db = database.db
    if db is None:
        return None
    cache_id = _stream_cache_key(video_id, codec)
    cached = await db.stream_cache.find_one({
        "_id": cache_id,
        "expires_at": {"$gt": datetime.now(timezone.utc)},
    })
    if cached and cached.get("stream_url"):
        return cached
    return None


async def _extract_and_cache_singleflight(video_id: str, codec: str = "auto") -> Optional[dict]:
    """Extract stream info via singleflight deduplication and persist to MongoDB stream_cache."""
    cache_id = _stream_cache_key(video_id, codec)
    existing_task = _inflight_extractions.get(cache_id)
    if existing_task is not None and not existing_task.done():
        return await asyncio.shield(existing_task)

    async def _worker() -> Optional[dict]:
        result = await get_stream_url(video_id, codec=codec)
        if result and result.get("url") and database.db is not None:
            try:
                await update_stream_cache(video_id, result, codec=codec)
            except Exception as e:
                logger.debug(f"Cache update skipped for {cache_id}: {e}")
        return result

    task = asyncio.create_task(_worker())
    _inflight_extractions[cache_id] = task
    try:
        return await asyncio.shield(task)
    finally:
        if _inflight_extractions.get(cache_id) is task:
            _inflight_extractions.pop(cache_id, None)


async def get_cached_stream_info(
    video_id: str,
    force_refresh: bool = False,
    codec: str = "auto",
) -> Optional[dict]:
    """Return cached or freshly extracted stream info dict (deduplicated across concurrent callers)."""
    if not force_refresh:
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

    return await _extract_and_cache_singleflight(video_id, codec=codec)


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
