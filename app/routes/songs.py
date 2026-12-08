"""
Wave - Songs Routes
Per-song utilities: language version discovery.
"""

from fastapi import APIRouter, Query, Depends
from app.services.youtube_service import detect_language, get_language_versions, get_video_info
from app.database import get_db
from app.utils.cache import songs_lang_l1_cache
from app.utils.security import validate_safe_id
from datetime import datetime, timezone, timedelta
import logging

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/songs", tags=["Songs"])


@router.get("/{video_id}/languages", summary="Get available language versions of a song")
async def get_song_languages(
    video_id: str,
    track_name: str = Query("", description="Song title"),
    movie: str = Query("", description="Movie / album name"),
    artist: str = Query("", description="Artist name"),
    language: str = Query("", description="Detected language of current track"),
    duration: int = Query(0, ge=0, description="Duration in seconds"),
    db=Depends(get_db),
):
    """
    Discover genuine, official multi-language versions of a song (Telugu, Tamil, Hindi, Malayalam, Kannada).
    Returns verified official versions only, or an empty list if none exist.
    Results are dual-cached (in-memory L1 TTLCache + MongoDB Atlas cache).
    """
    validate_safe_id(video_id, "video_id")

    # Local/custom stream IDs (not YouTube catalog items) have no multi-language catalog lookup
    if video_id.startswith(("ext_", "sub_", "jf_", "plex_", "am_")):
        return {"video_id": video_id, "current_language": language, "versions": []}

    cache_key = f"langver_v2_{video_id}"

    # 1. Fast in-memory L1 cache check (< 0.1ms)
    l1_cached = songs_lang_l1_cache.get(cache_key)
    if l1_cached is not None:
        logger.debug(f"⚡ Language versions L1 cache hit: {video_id}")
        if isinstance(l1_cached, dict):
            return {
                "video_id": video_id,
                "current_language": l1_cached.get("current_language", language),
                "versions": l1_cached.get("versions", []),
            }
        return {"video_id": video_id, "current_language": language, "versions": l1_cached}

    # 2. Check MongoDB cache (30-day TTL for found versions, 24h TTL for verified-empty)
    if db is not None:
        try:
            cached = await db.song_cache.find_one({"_id": cache_key})
            if cached and cached.get("cached_at") is not None:
                cached_at = cached["cached_at"]
                if cached_at.tzinfo is None:
                    cached_at = cached_at.replace(tzinfo=timezone.utc)
                versions_list = cached.get("versions")
                if isinstance(versions_list, list):
                    ttl = timedelta(days=30) if len(versions_list) > 0 else timedelta(hours=24)
                    if datetime.now(timezone.utc) - cached_at < ttl:
                        logger.debug(f"📦 Language versions MongoDB cache hit: {video_id}")
                        cur_lang = cached.get("current_language") or language
                        songs_lang_l1_cache.set(
                            cache_key,
                            {"versions": versions_list, "current_language": cur_lang},
                            ttl=86400.0 * 7 if versions_list else 3600.0 * 12,
                        )
                        return {
                            "video_id": video_id,
                            "current_language": cur_lang,
                            "versions": versions_list,
                        }
        except Exception:
            pass

    # Look up missing metadata from song_cache
    if db is not None and (not track_name or not artist or not duration or not language):
        try:
            track_doc = await db.song_cache.find_one({"_id": video_id})
            if track_doc:
                track_name = track_name or track_doc.get("track_name") or track_doc.get("title", "")
                movie = movie or track_doc.get("movie", "")
                artist = artist or track_doc.get("artist", "")
                duration = duration or int(track_doc.get("duration") or 0)
                language = language or track_doc.get("language", "")
        except Exception:
            pass

    if not track_name:
        try:
            info = await get_video_info(video_id)
            if info:
                track_name = info.get("track_name") or info.get("title", "")
                movie = movie or info.get("movie", "")
                artist = artist or info.get("artist", "")
                duration = duration or int(info.get("duration") or 0)
                language = language or info.get("language", "")
        except Exception:
            pass

    if not track_name:
        return {"video_id": video_id, "current_language": language, "versions": []}

    detected_current_lang = language or detect_language(f"{track_name} {movie}", artist, query="")

    versions = await get_language_versions(
        track_name=track_name,
        movie=movie,
        current_video_id=video_id,
        artist=artist,
        current_language=detected_current_lang,
        duration=duration,
    )

    # Cache both positive and verified-empty results in L1 and MongoDB
    songs_lang_l1_cache.set(
        cache_key,
        {"versions": versions, "current_language": detected_current_lang},
        ttl=86400.0 * 7 if versions else 3600.0 * 12,
    )
    if db is not None:
        try:
            await db.song_cache.update_one(
                {"_id": cache_key},
                {
                    "$set": {
                        "versions": versions,
                        "current_language": detected_current_lang,
                        "cached_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )
        except Exception:
            pass

    return {
        "video_id": video_id,
        "current_language": detected_current_lang,
        "versions": versions,
    }
