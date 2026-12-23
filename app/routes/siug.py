"""
Wave - Siug AI Karaoke Stem Routes
Endpoints for preparing, polling, uploading, and range-streaming AI-separated
instrumental & vocal guide stems.
"""

import logging
import os
import re
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.services.siug_separator_service import (
    MAX_UPLOAD_BYTES,
    get_cached_stem_path,
    get_siug_status,
    prepare_siug_stems,
    save_uploaded_audio_for_siug,
)
from app.utils.security import get_optional_user, validate_safe_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/siug", tags=["Siug AI Karaoke"])

STEM_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Allow-Headers": "Range, Content-Type, Accept",
    "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length, Content-Type",
}


class SiugPrepareRequest(BaseModel):
    title: str = Field(default="", max_length=200)
    artist: str = Field(default="", max_length=200)
    start_sec: float = Field(default=0.0, ge=0.0, le=3600.0)


@router.post("/prepare/{track_id}", summary="Prepare AI-separated Siug stems for a track")
async def prepare_siug_endpoint(
    track_id: str,
    body: Optional[SiugPrepareRequest] = None,
    user: Optional[dict] = Depends(get_optional_user),
):
    """Start or query progressive AI vocal/instrumental stem separation for any Wave track."""
    if not settings.siug_enabled:
        raise HTTPException(
            status_code=503,
            detail="Siug AI vocal separation is disabled on this server",
        )
    track_id = validate_safe_id(track_id, "track_id")
    payload = body or SiugPrepareRequest()
    return await prepare_siug_stems(
        track_id=track_id,
        title=payload.title,
        artist=payload.artist,
        start_sec=payload.start_sec,
        user=user,
    )


@router.post("/separate-upload", summary="Upload local audio file for Siug AI separation")
async def separate_upload_endpoint(
    file: UploadFile = File(...),
    start_sec: float = Form(default=0.0),
    user: Optional[dict] = Depends(get_optional_user),
):
    """Persist an uploaded local audio file by content hash and start Siug AI separation."""
    if not settings.siug_enabled:
        raise HTTPException(
            status_code=503,
            detail="Siug AI vocal separation is disabled on this server",
        )
    chunks = []
    total = 0
    while True:
        chunk = await file.read(524288)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Audio file exceeds 80 MB limit")
        chunks.append(chunk)
    raw_bytes = b"".join(chunks)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty audio upload")

    upload_id = await save_uploaded_audio_for_siug(raw_bytes)
    safe_start = max(0.0, min(3600.0, float(start_sec or 0.0)))
    return await prepare_siug_stems(track_id=upload_id, start_sec=safe_start, user=user)


@router.get("/status/{track_id}", summary="Poll Siug AI separation progress")
async def siug_status_endpoint(track_id: str):
    """Return current AI stem separation status and stem URLs for a track."""
    track_id = validate_safe_id(track_id, "track_id")
    return await get_siug_status(track_id)


@router.options("/stem/{track_id}/{stem_type}", include_in_schema=False)
async def siug_stem_options(track_id: str, stem_type: str):
    return Response(status_code=204, headers=STEM_CORS_HEADERS)


@router.api_route(
    "/stem/{track_id}/{stem_type}",
    methods=["GET", "HEAD"],
    summary="Stream AI-separated Siug stem with byte-range seeking",
)
async def stream_siug_stem(track_id: str, stem_type: str, request: Request):
    """Serve cached instrumental or vocal guide .m4a stem with HTTP 206 Partial Content support."""
    track_id = validate_safe_id(track_id, "track_id")
    if stem_type not in ("inst", "vocals", "preview_inst", "preview_vocals"):
        raise HTTPException(status_code=400, detail="Invalid stem type")

    stem_path = get_cached_stem_path(track_id, stem_type)
    if stem_path is None:
        raise HTTPException(status_code=404, detail="Siug stem not ready yet")

    file_size = stem_path.stat().st_size
    range_header = request.headers.get("range")
    start = 0
    end = file_size - 1
    status_code = 200

    if range_header:
        m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not m:
            raise HTTPException(status_code=416, detail="Invalid Range header")
        s_str, e_str = m.groups()
        if s_str:
            start = int(s_str)
            end = int(e_str) if e_str else file_size - 1
        elif e_str:
            suffix = int(e_str)
            start = max(0, file_size - suffix)
            end = file_size - 1
        if start >= file_size or end < start:
            return Response(
                status_code=416,
                headers={"Content-Range": f"bytes */{file_size}", **STEM_CORS_HEADERS},
            )
        end = min(end, file_size - 1)
        status_code = 206

    content_length = (end - start) + 1
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "public, max-age=86400",
        "Content-Length": str(content_length),
        **STEM_CORS_HEADERS,
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    if request.method == "HEAD":
        return Response(status_code=status_code, headers=headers, media_type="audio/mp4")

    def _iter_file():
        chunk_size = 262144
        remaining = content_length
        with open(stem_path, "rb") as fh:
            fh.seek(start)
            while remaining > 0:
                data = fh.read(min(chunk_size, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    return StreamingResponse(
        _iter_file(),
        status_code=status_code,
        media_type="audio/mp4",
        headers=headers,
    )
