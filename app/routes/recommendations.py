"""
Wave - Recommendations & Trending Routes
"""

from typing import Optional
from fastapi import APIRouter, Depends, Query, BackgroundTasks
from app.services.recommendation_service import (
    get_trending_tracks,
    get_personalized_home_feed,
    get_home_feed,
    get_song_radio,
    get_next_recommendation,
    record_co_listen,
    get_time_of_day_context,
    CATEGORIES,
)
from app.utils.security import get_optional_user
from app.utils.serializers import to_lean_categories
import logging

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/recommendations", tags=["Recommendations"])


@router.get("/categories", summary="Get music categories")
async def list_categories():
    """Get browse categories."""
    return {"categories": to_lean_categories(CATEGORIES)}


@router.get("/trending", summary="Get trending tracks")
async def trending(
    category: str = Query("trending", description="Category ID"),
    limit: int = Query(15, ge=1, le=30),
    user=Depends(get_optional_user),
):
    """Get trending tracks for a category."""
    tracks = await get_trending_tracks(category, limit)
    return {"category": category, "tracks": tracks, "total": len(tracks)}


@router.get("/feed", summary="Get dynamic personalized home feed")
async def feed(
    hour: Optional[int] = Query(None, ge=0, le=23, description="Client browser local hour (0-23)"),
    user=Depends(get_optional_user),
):
    """Get multi-section home feed with time-of-day intelligence."""
    user_id = str(user["_id"]) if user and "_id" in user else None
    return await get_home_feed(user_id, hour=hour)


@router.get("/contextual", summary="Get current time-of-day and mood context")
async def contextual(
    hour: Optional[int] = Query(None, ge=0, le=23, description="Client browser local hour (0-23)"),
    user=Depends(get_optional_user),
):
    """Get time-of-day greeting, mood profile, and contextual tracks."""
    user_id = str(user["_id"]) if user and "_id" in user else None
    return await get_home_feed(user_id, hour=hour)


@router.get("/radio", summary="Get endless smart song radio recommendations")
async def radio(
    video_id: str = Query(..., description="Currently playing video ID"),
    title: str = Query("", description="Track title"),
    artist: str = Query("", description="Artist name"),
    movie: str = Query("", description="Movie name"),
    language: str = Query("", description="Language of current song (auto-detected if omitted)"),
    exclude_ids: str = Query("", description="Comma-separated video IDs already in queue or played"),
    exclude_titles: str = Query("", description="Pipe-separated song titles already in queue or played"),
    limit: int = Query(12, ge=1, le=30, description="Number of candidate tracks"),
    user=Depends(get_optional_user),
):
    """
    Get a continuous, scored stream of similar songs for infinite auto-play.
    Combines YouTube Music radio cluster, peer-artist hits, transition graph, and strict language consistency.
    """
    user_id = str(user["_id"]) if user and "_id" in user else None
    current_track = {
        "video_id": video_id,
        "track_name": title,
        "title": title,
        "artist": artist,
        "movie": movie,
        "language": language,
    }
    excl_ids = [x.strip() for x in exclude_ids.split(",") if x.strip()] if exclude_ids else []
    excl_titles = [x.strip() for x in exclude_titles.split("||") if x.strip()] if exclude_titles else []
    tracks = await get_song_radio(
        current_track,
        user_id=user_id,
        limit=limit,
        exclude_ids=excl_ids,
        exclude_titles=excl_titles,
    )
    resolved_lang = language or (tracks[0].get("language") if tracks else "") or ""
    return {
        "video_id": video_id,
        "language": resolved_lang,
        "tracks": tracks,
        "total": len(tracks),
    }


@router.get("/next", summary="Get next recommended song")
async def next_song(
    current_id: str = Query(..., description="Currently playing video ID"),
    user=Depends(get_optional_user),
):
    """Get the next recommended song based on the current track."""
    track = await get_next_recommendation(current_id)
    return {"track": track}


@router.post("/transition", summary="Record track transition")
async def transition(
    background_tasks: BackgroundTasks,
    from_id: str = Query(..., description="Previous track video ID"),
    to_id: str = Query(..., description="Next track video ID"),
    user=Depends(get_optional_user),
):
    """Record that a user transitioned from track A to track B to build the graph."""
    background_tasks.add_task(record_co_listen, from_id, to_id)
    return {"status": "recorded"}
