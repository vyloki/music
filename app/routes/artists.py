"""
Wave - Artists API Routes
Provides personalized featured artists, artist profiles, and top tracks.
"""

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.services.artist_service import (
    CURATED_ARTISTS,
    get_artist_profile_data,
    get_personalized_featured_artists,
)
from app.utils.security import get_optional_user

router = APIRouter(prefix="/api/artists", tags=["Artists"])

# Preserved export for backward-compatible imports/tests
FEATURED_ARTISTS = CURATED_ARTISTS


class FeaturedArtistsContextRequest(BaseModel):
    recent_tracks: List[dict] = Field(default_factory=list, max_length=30)
    limit: int = Field(default=12, ge=1, le=24)


@router.get("/featured", response_model=List[dict])
async def get_featured_artists(
    limit: int = Query(default=12, ge=1, le=24),
    user: Optional[dict] = Depends(get_optional_user),
):
    """Get personalized Popular Artists ordered by user listening affinity and taste vectors."""
    return await get_personalized_featured_artists(user=user, limit=limit)


@router.post("/featured", response_model=List[dict])
async def get_featured_artists_with_context(
    body: Optional[FeaturedArtistsContextRequest] = None,
    user: Optional[dict] = Depends(get_optional_user),
):
    """Get personalized Popular Artists incorporating client recent playback context (guest & live updates)."""
    payload = body or FeaturedArtistsContextRequest()
    return await get_personalized_featured_artists(
        user=user,
        recent_tracks=payload.recent_tracks,
        limit=payload.limit,
    )


@router.get("/{artist_name}")
async def get_artist_profile(
    artist_name: str,
    language: Optional[str] = Query(default=None, description="Filter songs by language"),
    limit: int = Query(default=30, ge=5, le=50),
):
    """Get artist profile metadata, portrait, and filtered official single songs."""
    if not artist_name or len(artist_name.strip()) == 0:
        raise HTTPException(status_code=400, detail="Artist name is required")
    return await get_artist_profile_data(artist_name=artist_name, language=language, limit=limit)
