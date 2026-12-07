"""
Wave - Self-Hosted Lossless Providers & Apple MusicKit Routes
Thin HTTP layer delegating all logic to lossless_provider_service.
"""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from app.database import get_db
from app.services.lossless_provider_service import (
    browse_provider_tracks,
    create_provider,
    delete_provider,
    fetch_provider_cover,
    get_musickit_developer_token,
    list_providers,
    mint_provider_stream_token,
    search_providers,
)
from app.utils.security import get_current_user, get_optional_user, validate_safe_id

router = APIRouter(prefix="/api/providers", tags=["Lossless Providers"])


def _extract_user_id(user: dict) -> str:
    """Safely read MongoDB user ID returned by get_current_user."""
    uid = user.get("_id") or user.get("user_id") or user.get("id")
    if not uid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user session",
        )
    return str(uid)


class ProviderCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    provider_type: str = Field(..., min_length=3, max_length=20)
    base_url: str = Field(..., min_length=8, max_length=500)
    username: str = Field(default="", max_length=120)
    secret: str = Field(..., min_length=1, max_length=500)


@router.get("", summary="List connected lossless media servers")
async def get_providers(
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    uid = _extract_user_id(user)
    providers = await list_providers(db, uid)
    return {
        "providers": providers,
        "stream_token": mint_provider_stream_token(uid),
    }


@router.post("", summary="Connect a Navidrome, Subsonic, Jellyfin, or Plex server")
async def add_provider(
    payload: ProviderCreateRequest,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    uid = _extract_user_id(user)
    provider = await create_provider(
        db=db,
        user_id=uid,
        name=payload.name,
        provider_type=payload.provider_type,
        base_url=payload.base_url,
        username=payload.username,
        secret=payload.secret,
    )
    return {
        "provider": provider,
        "stream_token": mint_provider_stream_token(uid),
    }


@router.delete("/{provider_id}", summary="Disconnect a media server")
async def remove_provider(
    provider_id: str,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    await delete_provider(db, _extract_user_id(user), provider_id)
    return {"status": "deleted", "id": provider_id}


@router.get("/stream-token", summary="Mint a signed playback token for HTML5 audio tags")
async def get_stream_token(user: dict = Depends(get_current_user)):
    return {"stream_token": mint_provider_stream_token(_extract_user_id(user))}


@router.get("/search", summary="Search tracks across user's connected lossless servers")
async def search_lossless_providers(
    q: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    results = await search_providers(db, _extract_user_id(user), q, limit=limit)
    return {"query": q, "results": results, "total": len(results)}


@router.get("/{provider_id}/tracks", summary="Browse lossless tracks from a connected server")
async def get_provider_tracks(
    provider_id: str,
    limit: int = Query(default=40, ge=1, le=100),
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    tracks = await browse_provider_tracks(db, _extract_user_id(user), provider_id, limit=limit)
    return {"tracks": tracks, "total": len(tracks)}


@router.get("/cover/{provider_id}/{cover_id}", summary="Proxy cover art from a connected server")
async def get_provider_cover(
    provider_id: str,
    cover_id: str,
    st: Optional[str] = Query(default=None),
    user: Optional[dict] = Depends(get_optional_user),
    db=Depends(get_db),
):
    validate_safe_id(provider_id, "provider_id")
    img_bytes, content_type = await fetch_provider_cover(
        db=db,
        provider_id=provider_id,
        cover_id=cover_id,
        user=user,
        stream_token=st,
    )
    return Response(
        content=img_bytes,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/musickit/token", summary="Get Apple MusicKit JS developer token if configured")
async def get_musickit_token():
    return get_musickit_developer_token()
