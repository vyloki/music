"""
Wave - Cloud Storage Routes (Backblaze B2 S3-compatible)

Thin HTTP handlers delegating all S3 and MongoDB operations to
app.services.storage_service.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from botocore.exceptions import BotoCoreError, ClientError

from app.database import get_db
from app.services.b2_cache_service import (
    enqueue_batch_cache,
    enqueue_track_cache,
    get_cache_stats,
    get_cached_track_url,
    get_cached_track_urls_batch,
)
from app.services.storage_service import (
    StorageNotConfiguredError,
    StorageNotFoundError,
    StorageValidationError,
    check_storage_health,
    delete_user_track,
    get_track_stream_url,
    list_user_tracks,
    upload_user_track,
)
from app.utils.security import get_current_user, validate_safe_id

router = APIRouter(prefix="/api/storage", tags=["Cloud Storage"])


class CacheQueueItem(BaseModel):
    video_id: str = Field(..., max_length=64)
    title: str = Field(default="", max_length=200)
    artist: str = Field(default="", max_length=200)


class CacheEnqueueRequest(BaseModel):
    video_ids: List[str] = Field(default_factory=list, max_length=25)
    items: List[CacheQueueItem] = Field(default_factory=list, max_length=25)


class CacheResolveBatchRequest(BaseModel):
    video_ids: List[str] = Field(default_factory=list, max_length=50)


@router.get("/status", summary="Check Backblaze B2 configuration status")
async def storage_status(
    verify: bool = Query(False, description="Perform a live head_bucket check against Backblaze B2"),
):
    """Return non-secret Backblaze B2 status for setup verification."""
    return await check_storage_health(verify=verify)


@router.post("/tracks", status_code=status.HTTP_201_CREATED, summary="Upload an audio track to Backblaze B2")
async def upload_cloud_track(
    file: UploadFile = File(...),
    title: str = Form(""),
    artist: str = Form(""),
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Upload a user-owned audio file to Backblaze B2 and return metadata + stream URL."""
    user_id = str(current_user["_id"])
    try:
        data = await file.read()
        return await upload_user_track(
            db=db,
            user_id=user_id,
            filename=file.filename or "track.mp3",
            content_type=file.content_type,
            data=data,
            title=title,
            artist=artist,
        )
    except StorageNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    except StorageValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except (ClientError, BotoCoreError):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to upload audio file to Backblaze B2.",
        )


@router.get("/tracks", summary="List user's cloud audio tracks")
async def get_cloud_tracks(
    limit: int = Query(100, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """List summary metadata for audio tracks stored in Backblaze B2."""
    user_id = str(current_user["_id"])
    tracks = await list_user_tracks(db=db, user_id=user_id, limit=limit)
    return {"tracks": tracks, "count": len(tracks)}


@router.get("/tracks/{track_id}/stream-url", summary="Get presigned HTTPS stream URL for a cloud track")
async def get_cloud_track_stream_url(
    track_id: str,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Return a short-lived presigned HTTPS URL supporting byte-range seeking and lock-screen playback."""
    user_id = str(current_user["_id"])
    try:
        return await get_track_stream_url(db=db, user_id=user_id, track_id=track_id)
    except StorageNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    except StorageNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except (ClientError, BotoCoreError):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to generate Backblaze B2 stream URL.",
        )


@router.delete("/tracks/{track_id}", summary="Delete a cloud audio track from Backblaze B2")
async def delete_cloud_track(
    track_id: str,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Delete a user's cloud track from both Backblaze B2 and MongoDB."""
    user_id = str(current_user["_id"])
    try:
        await delete_user_track(db=db, user_id=user_id, track_id=track_id)
        return {"deleted": True, "id": track_id}
    except StorageNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    except StorageNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except (ClientError, BotoCoreError):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to delete audio file from Backblaze B2.",
        )


@router.get("/cache-stats", summary="Get Backblaze B2 cache usage and free-tier cap status")
async def storage_cache_stats(db=Depends(get_db)):
    """Return non-secret B2 cache counts and bytes against the configured safety cap."""
    return await get_cache_stats(db)


@router.get("/cache/{video_id}", summary="Look up a cached track stream URL in Backblaze B2")
async def lookup_cached_track(
    video_id: str,
    enqueue: bool = Query(False, description="Trigger background B2 caching on cache miss"),
    title: str = Query("", max_length=200),
    artist: str = Query("", max_length=200),
    db=Depends(get_db),
):
    """Return a presigned B2 stream URL on cache hit, or optionally enqueue background caching."""
    safe_id = validate_safe_id(video_id, "video_id")
    hit = await get_cached_track_url(db=db, video_id=safe_id)
    if hit:
        return hit
    enqueued_info = None
    if enqueue:
        enqueued_info = await enqueue_track_cache(db=db, video_id=safe_id, title=title, artist=artist)
    return {
        "hit": False,
        "video_id": safe_id,
        "fallback": f"/api/stream/{safe_id}",
        "cache_task": enqueued_info,
    }


@router.post("/cache/resolve", summary="Batch-resolve presigned Backblaze B2 URLs for cached tracks")
async def resolve_cache_tracks_batch(
    body: CacheResolveBatchRequest,
    db=Depends(get_db),
):
    """Return presigned B2 URLs for any of the requested video_ids currently cached in B2."""
    safe_ids = [validate_safe_id(vid, "video_id") for vid in body.video_ids[:50] if (vid or "").strip()]
    urls = await get_cached_track_urls_batch(db=db, video_ids=safe_ids)
    return {"urls": urls, "count": len(urls)}


@router.post("/cache/enqueue", summary="Enqueue active queue or playlist tracks for background B2 caching")
async def enqueue_cache_tracks(
    body: CacheEnqueueRequest,
    db=Depends(get_db),
):
    """Deduplicate and enqueue missing tracks for background caching into Backblaze B2."""
    combined = []
    for item in body.items[:25]:
        combined.append({
            "video_id": validate_safe_id(item.video_id, "video_id"),
            "title": item.title,
            "artist": item.artist,
        })
    for vid in body.video_ids[:25]:
        combined.append({"video_id": validate_safe_id(vid, "video_id"), "title": "", "artist": ""})
    return await enqueue_batch_cache(db=db, items=combined, max_items=25)
