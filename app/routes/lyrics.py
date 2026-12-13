"""
Wave - Lyrics Routes
Fetch and serve song lyrics with sync timestamps.
"""

from typing import Optional
from fastapi import APIRouter, Depends, Query
from app.services.lyrics_service import (
    get_lyrics,
    is_instrumental_or_bgm_track,
    is_candidate_metadata_mismatch,
    is_unwanted_foreign_script,
    LYRICS_CACHE_VERSION,
)
from app.utils.security import get_optional_user
from app.utils.transliterator import transliterate_indic_to_english
from app.database import get_db
from datetime import datetime, timezone, timedelta
import logging

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/lyrics", tags=["Lyrics"])


@router.get(
    "/{video_id}",
    summary="Get lyrics for a track"
)
async def fetch_lyrics(
    video_id: str,
    title: str = Query("", description="Track title"),
    artist: str = Query("", description="Artist name"),
    movie: str = Query("", description="Movie / Album name"),
    duration: int = Query(0, description="Track duration in seconds"),
    language: str = Query("", description="Track language (Telugu, Tamil, Hindi, etc.)"),
    channel: str = Query("", description="Channel or record label name"),
    uploader: str = Query("", description="Video uploader"),
    art_track: Optional[bool] = Query(None, description="True if clean YouTube Music studio audio track"),
    track_type: str = Query("", description="Track classification (song or bgm)"),
    user=Depends(get_optional_user),
    db=Depends(get_db),
):
    """Fetch synced or plain lyrics for a track. Language-aware and movie-aware caching with Auto-Sync."""
    is_art_track = bool(art_track) if art_track is not None else False
    resolved_track_type = (track_type or "").strip().lower()
    if db is not None:
        try:
            track_cache = await db.song_cache.find_one({"_id": video_id})
            if track_cache:
                if not title:
                    title = track_cache.get("track_name") or track_cache.get("title", "")
                if not artist:
                    artist = track_cache.get("artist", "")
                if not movie:
                    movie = track_cache.get("movie") or movie
                if not duration:
                    duration = track_cache.get("duration", 0)
                if not language:
                    language = track_cache.get("language", "")
                if not channel:
                    channel = track_cache.get("channel") or track_cache.get("uploader", "")
                if not resolved_track_type:
                    resolved_track_type = (track_cache.get("track_type") or "").strip().lower()
                if art_track is None and (
                    track_cache.get("is_art_track")
                    or track_cache.get("source") in ("ytmusic", "ytmusic_related", "navidrome", "jellyfin", "plex")
                ):
                    is_art_track = True
        except Exception:
            pass

    # Language-keyed cache so Telugu and Tamil lyrics for the same video_id are stored separately
    cache_id = f"{video_id}_{language.lower()}" if language else video_id

    if is_instrumental_or_bgm_track(title, movie, artist, resolved_track_type):
        if db is not None:
            try:
                await db.lyrics_cache.delete_one({"_id": cache_id})
            except Exception:
                pass
        return {
            "video_id": video_id,
            "synced": [],
            "plain": "",
            "has_synced": False,
            "source": "instrumental",
            "auto_offset": 0.0,
        }

    # Check cache
    if db is not None:
        try:
            cached = await db.lyrics_cache.find_one({"_id": cache_id})
            if cached:
                if cached.get("cache_ver", 1) < LYRICS_CACHE_VERSION:
                    logger.info(f"🧹 Purging legacy v1 lyrics cache: {cache_id}")
                    await db.lyrics_cache.delete_one({"_id": cache_id})
                elif cached.get("found") is False:
                    # Negative cache hit within 24 hours
                    cached_at = cached.get("cached_at")
                    if cached_at:
                        if cached_at.tzinfo is None:
                            cached_at = cached_at.replace(tzinfo=timezone.utc)
                        if datetime.now(timezone.utc) - cached_at < timedelta(hours=24):
                            logger.info(f"📦 Lyrics negative cache hit: {cache_id}")
                            return {
                                "video_id": video_id,
                                "synced": [],
                                "plain": "",
                                "has_synced": False,
                                "source": "none",
                                "auto_offset": 0.0,
                            }
                elif cached.get("synced_lyrics") or cached.get("plain_lyrics"):
                    plain = cached.get("plain_lyrics", "")
                    synced_list = cached.get("synced_lyrics", [])
                    is_contaminated = is_unwanted_foreign_script(plain, language)
                    if language and language.lower() == "telugu":
                        if any('\u0B80' <= ch <= '\u0BFF' for ch in plain):
                            is_contaminated = True
                        elif any(w in plain.lower() for w in ["thalaivan", "chonnaa", "innaikkum", "ungappan", "alumbu", "irangkitum", "thotangkitum"]):
                            is_contaminated = True
                    elif language and language.lower() == "tamil":
                        if any('\u0C00' <= ch <= '\u0C7F' for ch in plain):
                            is_contaminated = True

                    if not is_contaminated and cached.get("source") == "lrclib":
                        cand_doc = {
                            "trackName": cached.get("track_name", ""),
                            "artistName": cached.get("artist_name", ""),
                            "albumName": cached.get("album_name", movie or ""),
                            "duration": cached.get("duration", 0),
                            "plainLyrics": plain,
                        }
                        if is_candidate_metadata_mismatch(
                            cand_doc,
                            track_name=title,
                            artist_name=artist,
                            album_name=movie,
                            duration=duration,
                            lang_score=50 if language else 0,
                        ):
                            is_contaminated = True

                    if is_contaminated or (is_art_track and float(cached.get("auto_offset") or 0.0) > 0.0):
                        logger.info(f"🧹 Purging stale/contaminated lyrics cache: {cache_id}")
                        await db.lyrics_cache.delete_one({"_id": cache_id})
                    else:
                        # Self-heal legacy cached entries that still contain stray Indic Unicode (e.g. 'ஜோ')
                        has_raw_indic = any('\u0900' <= ch <= '\u0D7F' for ch in plain) or any(
                            any('\u0900' <= ch <= '\u0D7F' for ch in (item.get("text") or ""))
                            for item in synced_list
                        )
                        if has_raw_indic:
                            plain = transliterate_indic_to_english(plain)
                            synced_list = [
                                {**item, "text": transliterate_indic_to_english(item.get("text") or "")}
                                for item in synced_list
                            ]
                            try:
                                await db.lyrics_cache.update_one(
                                    {"_id": cache_id},
                                    {"$set": {"plain_lyrics": plain, "synced_lyrics": synced_list}},
                                )
                            except Exception:
                                pass

                        logger.info(f"📦 Lyrics cache hit: {cache_id}")
                        return {
                            "video_id": video_id,
                            "synced": synced_list,
                            "plain": plain,
                            "has_synced": len(synced_list) > 0,
                            "source": cached.get("source", "cache"),
                            "auto_offset": cached.get("auto_offset", 0.0),
                        }
        except Exception:
            pass

    if not title:
        title = f"track {video_id}"

    # Fetch from lyrics service (language, movie, duration, and bumper-aware with Auto-Sync)
    result = await get_lyrics(
        track_name=title,
        artist_name=artist,
        album_name=movie,
        duration=duration,
        language=language,
        video_id=video_id,
        channel=channel,
        uploader=uploader,
        is_art_track=is_art_track,
        track_type=resolved_track_type,
    )

    if result:
        if db is not None:
            try:
                await db.lyrics_cache.update_one(
                    {"_id": cache_id},
                    {
                        "$set": {
                            **result,
                            "album_name": movie,
                            "cache_ver": LYRICS_CACHE_VERSION,
                            "found": True,
                            "cached_at": datetime.now(timezone.utc),
                        }
                    },
                    upsert=True,
                )
            except Exception:
                pass

        return {
            "video_id": video_id,
            "synced": result.get("synced_lyrics", []),
            "plain": result.get("plain_lyrics", ""),
            "has_synced": len(result.get("synced_lyrics", [])) > 0,
            "source": result.get("source", "lrclib"),
            "auto_offset": result.get("auto_offset", 0.0),
        }

    # Negative Caching: record that no lyrics were found so instrumentals don't re-trigger scraping
    if db is not None:
        try:
            await db.lyrics_cache.update_one(
                {"_id": cache_id},
                {
                    "$set": {
                        "lyrics": None,
                        "synced": False,
                        "found": False,
                        "cache_ver": LYRICS_CACHE_VERSION,
                        "cached_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )
        except Exception:
            pass

    return {
        "video_id": video_id,
        "synced": [],
        "plain": "",
        "has_synced": False,
        "source": "none",
        "auto_offset": 0.0,
    }
