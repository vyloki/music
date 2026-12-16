"""
Wave - Search Routes
Music search endpoints with YouTube + MusicBrainz enrichment, L1 cache, and DB caching.
"""

from typing import Optional, List, Dict
from fastapi import APIRouter, Depends, Query, HTTPException, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from bson import ObjectId
from app.utils.security import get_optional_user, get_optional_user_or_401
from app.utils.cache import search_l1_cache
from app.services.youtube_service import (
    search_youtube,
    get_video_info,
    get_youtube_suggestions,
    is_valid_single_song,
)
from app.services.metadata_service import search_with_metadata, enrich_track
from app.services.artwork_service import get_official_artwork, sanitize_artwork_url
from app.database import get_db
from datetime import datetime, timezone
import logging

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/search", tags=["Search"])

# Predefined static mood categories
MOOD_CATEGORIES = [
    {"id": "chill", "name": "Chill & Lo-Fi", "query": "chill lofi hip hop beats to relax", "icon": "coffee"},
    {"id": "workout", "name": "Workout & Gym", "query": "workout gym motivation energetic songs", "icon": "zap"},
    {"id": "party", "name": "Party & Dance", "query": "party dance club hit songs", "icon": "flame"},
    {"id": "focus", "name": "Focus & Study", "query": "deep focus instrumental study beats", "icon": "book-open"},
    {"id": "romantic", "name": "Romantic Melodies", "query": "romantic love songs acoustic melody", "icon": "heart"},
    {"id": "sleep", "name": "Deep Sleep", "query": "calm soothing sleep ambient music", "icon": "moon"},
    {"id": "feelgood", "name": "Feel Good", "query": "feel good happy upbeat pop songs", "icon": "sun"},
    {"id": "sad", "name": "Soulful & Melancholy", "query": "sad emotional acoustic heartbreak songs", "icon": "cloud-rain"},
]


@router.get("", summary="Search for songs")
async def search(
    q: str = Query(..., min_length=1, max_length=200, description="Search query"),
    limit: int = Query(default=20, ge=1, le=50, description="Max results"),
    type: str = Query(default="song", description="Search type (song, album, artist, all)"),
    language: str = Query(default="", description="Language filter"),
    enrich: bool = Query(default=True, description="Enrich metadata"),
    user: dict = Depends(get_optional_user),
    db=Depends(get_db),
):
    """
    Search for songs by query.
    Uses L1 in-memory TTL caching and MongoDB persistent caching, with bulk writes for song cache.
    """
    cache_key = f"search_v2:{q.lower().strip()}:{type}:{language}:{limit}"

    # 1. Check in-memory L1 cache (instant O(1))
    cached_l1 = search_l1_cache.get(cache_key)
    if cached_l1 is not None:
        c_tracks = cached_l1.get("results") if isinstance(cached_l1, dict) else cached_l1
        if isinstance(c_tracks, list) and type == "song":
            c_tracks = [t for t in c_tracks if is_valid_single_song(t)]
        if c_tracks:
            for t in c_tracks:
                if isinstance(t, dict):
                    t["thumbnail"] = sanitize_artwork_url(t.get("thumbnail"))
                    if "album_art" in t:
                        t["album_art"] = sanitize_artwork_url(t.get("album_art"))
            return {
                "query": q,
                "results": c_tracks,
                "total": len(c_tracks),
                "cached": True,
            }

    # 2. Check MongoDB persistent cache
    if db is not None:
        try:
            cached = await db.search_cache.find_one({
                "_id": cache_key,
                "cached_at": {"$gt": datetime.now(timezone.utc).replace(hour=0, minute=0)}
            })
            if cached and cached.get("results"):
                c_tracks = cached["results"]
                if type == "song":
                    c_tracks = [t for t in c_tracks if is_valid_single_song(t)]
                if c_tracks:
                    for t in c_tracks:
                        if isinstance(t, dict):
                            t["thumbnail"] = sanitize_artwork_url(t.get("thumbnail"))
                            if "album_art" in t:
                                t["album_art"] = sanitize_artwork_url(t.get("album_art"))
                    search_l1_cache.set(cache_key, c_tracks, ttl=300.0)
                    return {
                        "query": q,
                        "results": c_tracks,
                        "total": len(c_tracks),
                        "cached": True,
                    }
        except Exception as e:
            logger.debug(f"Search cache lookup skipped: {e}")

    # 3. Perform search with official & duration filtering
    search_q = f"{q} {language}".strip() if language and language.lower() not in q.lower() else q
    if enrich:
        results = await search_with_metadata(search_q, limit, filter_mode=type)
    else:
        results = await search_youtube(search_q, limit, filter_mode=type)

    tracks = results
    for t in tracks:
        vid = t.get("video_id") or t.get("id")
        if vid:
            t["id"] = vid
            t["video_id"] = vid

    # 4. Cache results if DB is available (using single bulk write for song cache)
    if db is not None and tracks:
        try:
            await db.search_cache.update_one(
                {"_id": cache_key},
                {
                    "$set": {
                        "results": tracks,
                        "cached_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )

            from pymongo import UpdateOne
            now_utc = datetime.now(timezone.utc)
            ops = [
                UpdateOne(
                    {"video_id": t["id"]},
                    {
                        "$set": {**t, "cached_at": now_utc},
                        "$setOnInsert": {"_id": t["id"]},
                    },
                    upsert=True,
                )
                for t in tracks
                if t.get("id")
            ]
            if ops:
                await db.song_cache.bulk_write(ops, ordered=False)
        except Exception as e:
            logger.debug(f"Search cache save skipped: {e}")

    # Store results in L1 cache
    search_l1_cache.set(cache_key, results, ttl=300.0)

    return {
        "query": q,
        "results": results,
        "total": len(results),
        "cached": False,
    }


@router.get("/trending", summary="Get trending search tracks")
async def trending(
    category: str = Query(default="trending", description="Category ID"),
    limit: int = Query(default=20, ge=1, le=50, description="Max results"),
    language: str = Query(default="", description="Language filter"),
    db=Depends(get_db),
):
    """
    Get trending tracks with L1 caching (TTL: 600s).
    Static categories don't repeatedly query YouTube or database.
    """
    cache_key = f"search:trending:{category}:{limit}:{language}"
    cached = search_l1_cache.get(cache_key)
    if cached is not None:
        return cached

    from app.services.recommendation_service import get_trending_tracks
    target_category = f"{category}_{language}" if language and language.lower() not in category.lower() else category
    tracks = await get_trending_tracks(target_category, limit)
    if not tracks and category != "trending":
        tracks = await get_trending_tracks("trending", limit)

    for t in tracks:
        vid = t.get("video_id") or t.get("id")
        if vid:
            t["id"] = vid
            t["video_id"] = vid

    result = {
        "category": category,
        "tracks": tracks,
        "total": len(tracks),
    }
    search_l1_cache.set(cache_key, result, ttl=600.0)
    return result


@router.get("/moods", summary="Get mood categories and tracks")
async def moods(
    mood: Optional[str] = Query(default=None, description="Mood identifier"),
    limit: int = Query(default=20, ge=1, le=50, description="Max results"),
    db=Depends(get_db),
):
    """
    Get mood categories or mood tracks with L1 caching (TTL: 3600s).
    Static categories don't repeatedly query YouTube or database.
    """
    cache_key = f"search:moods:{mood or 'all'}:{limit}"
    cached = search_l1_cache.get(cache_key)
    if cached is not None:
        return cached

    if not mood:
        result = {
            "moods": MOOD_CATEGORIES,
            "total": len(MOOD_CATEGORIES),
        }
        search_l1_cache.set(cache_key, result, ttl=3600.0)
        return result

    target = next((m for m in MOOD_CATEGORIES if m["id"] == mood.lower()), None)
    query = target["query"] if target else f"{mood} songs official audio"

    raw_tracks = await search_youtube(query, max_results=limit, filter_mode="song")
    tracks = [t for t in raw_tracks if is_valid_single_song(t)]
    for t in tracks:
        vid = t.get("video_id") or t.get("id")
        if vid:
            t["id"] = vid
            t["video_id"] = vid

    # Bulk cache tracks to database if available
    if db is not None and tracks:
        try:
            from pymongo import UpdateOne
            now_utc = datetime.now(timezone.utc)
            ops = [
                UpdateOne(
                    {"video_id": t["id"]},
                    {
                        "$set": {**t, "cached_at": now_utc},
                        "$setOnInsert": {"_id": t["id"]},
                    },
                    upsert=True,
                )
                for t in tracks
                if t.get("id")
            ]
            if ops:
                await db.song_cache.bulk_write(ops, ordered=False)
        except Exception as e:
            logger.debug(f"Moods song cache bulk write skipped: {e}")

    result = {
        "mood": mood,
        "name": target["name"] if target else mood.capitalize(),
        "tracks": tracks,
        "total": len(tracks),
    }
    search_l1_cache.set(cache_key, result, ttl=3600.0)
    return result


@router.get("/suggestions", summary="Get autocomplete suggestions")
async def suggestions(
    q: str = Query(..., min_length=1, max_length=100, description="Query"),
):
    """Get clean music-focused autocomplete suggestions."""
    from app.services.youtube_service import get_youtube_suggestions
    results = await get_youtube_suggestions(q)
    return {"query": q, "suggestions": results}


class SearchHistoryEntry(BaseModel):
    query: str = Field(..., min_length=1, max_length=200)


def _normalize_search_query(raw: str) -> str:
    return " ".join((raw or "").split())


def _resolve_user_id(user: dict):
    raw_id = user.get("_id")
    return ObjectId(raw_id) if ObjectId.is_valid(raw_id) else raw_id


@router.get("/history", summary="Get user's saved search history")
async def get_search_history(
    response: Response,
    limit: int = Query(default=15, ge=1, le=30),
    user: dict = Depends(get_optional_user_or_401),
    db=Depends(get_db),
):
    """Return the authenticated user's most recent search queries (lean projection)."""
    response.headers["Cache-Control"] = "no-store"
    if not user or db is None:
        return {"history": []}

    try:
        user_id = _resolve_user_id(user)
        cursor = db.search_history.find(
            {"user_id": user_id},
            {"_id": 0, "query": 1, "searched_at": 1},
        ).sort("searched_at", -1).limit(limit)
        history = [
            {
                "query": doc.get("query", ""),
                "searched_at": doc.get("searched_at"),
            }
            async for doc in cursor
            if doc.get("query")
        ]
        return {"history": history}
    except Exception as e:
        logger.debug(f"Search history fetch skipped: {e}")
        return {"history": []}


@router.post("/history", summary="Save a search query to history")
async def save_search_history(
    body: SearchHistoryEntry,
    user: dict = Depends(get_optional_user_or_401),
    db=Depends(get_db),
):
    """Persist a search query for the authenticated user (atomic deduplicated upsert)."""
    clean_query = _normalize_search_query(body.query)
    if not clean_query:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Search query cannot be empty",
        )

    if user and db is not None:
        try:
            user_id = _resolve_user_id(user)
            now = datetime.now(timezone.utc)
            await db.search_history.update_one(
                {"user_id": user_id, "query_norm": clean_query.lower()},
                {
                    "$set": {
                        "query": clean_query,
                        "searched_at": now,
                    },
                    "$setOnInsert": {
                        "user_id": user_id,
                        "query_norm": clean_query.lower(),
                    },
                },
                upsert=True,
            )
        except Exception as e:
            logger.debug(f"Search history save skipped: {e}")

    return {"status": "recorded", "query": clean_query}


@router.delete("/history", summary="Delete one or all search history entries")
async def delete_search_history(
    q: Optional[str] = Query(default=None, max_length=200),
    user: dict = Depends(get_optional_user_or_401),
    db=Depends(get_db),
):
    """Delete a specific query (when q is set) or clear all search history for the user."""
    if user and db is not None:
        try:
            user_id = _resolve_user_id(user)
            clean_query = _normalize_search_query(q or "")
            if clean_query:
                await db.search_history.delete_one(
                    {"user_id": user_id, "query_norm": clean_query.lower()}
                )
            else:
                await db.search_history.delete_many({"user_id": user_id})
        except Exception as e:
            logger.debug(f"Search history delete skipped: {e}")

    return {"status": "cleared"}


@router.get("/track/{video_id}", summary="Get track details")
async def get_track(
    video_id: str,
    user: dict = Depends(get_optional_user),
    db=Depends(get_db),
):
    """Get detailed information for a track."""
    if db is not None:
        try:
            cached = await db.song_cache.find_one({"_id": video_id})
            if cached:
                if user:
                    cached["is_liked"] = video_id in user.get("liked_tracks", [])
                cached.pop("_id", None)
                cached["video_id"] = video_id
                cached["thumbnail"] = sanitize_artwork_url(cached.get("thumbnail"))
                cached["album_art"] = sanitize_artwork_url(cached.get("album_art")) or cached["thumbnail"]
                return cached
        except Exception as e:
            logger.debug(f"Track cache lookup skipped: {e}")

    track = await get_video_info(video_id)
    if not track:
        raise HTTPException(status_code=404, detail="Track not found")

    track = await enrich_track(track)

    if db is not None:
        try:
            await db.song_cache.update_one(
                {"_id": video_id},
                {
                    "$set": {
                        **track,
                        "cached_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )
        except Exception:
            pass

    if user:
        track["is_liked"] = video_id in user.get("liked_tracks", [])

    return track


@router.get("/artwork", summary="Resolve official album artwork")
async def resolve_artwork(
    title: str = Query(..., min_length=1, max_length=200),
    artist: str = Query(default=""),
    movie: str = Query(default=""),
    subtitle: str = Query(default=""),
    video_id: str = Query(default=""),
):
    """
    Returns authentic high-res official album artwork from Apple Music / iTunes, Deezer,
    or official Art Tracks, completely replacing YouTube video thumbnails.
    """
    art_url = await get_official_artwork(
        title=title,
        artist=artist,
        movie=movie,
        subtitle=subtitle,
        video_id=video_id,
    )
    return {"artwork_url": art_url or ""}


@router.get("/artwork/image", summary="Redirect to official album artwork image")
async def resolve_artwork_image(
    title: str = Query(..., min_length=1, max_length=200),
    artist: str = Query(default=""),
    movie: str = Query(default=""),
    subtitle: str = Query(default=""),
    video_id: str = Query(default=""),
):
    """
    Resolves official square album artwork and redirects directly to the CDN image
    so <img> tags load professional song pictures directly with zero mid-playback swap.
    """
    art_url = await get_official_artwork(
        title=title,
        artist=artist,
        movie=movie,
        subtitle=subtitle,
        video_id=video_id,
    )
    if art_url:
        return RedirectResponse(
            url=art_url,
            status_code=status.HTTP_302_FOUND,
            headers={"Cache-Control": "public, max-age=86400"},
        )
    return Response(
        status_code=status.HTTP_404_NOT_FOUND,
        headers={"Cache-Control": "public, max-age=300"},
    )
