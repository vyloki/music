"""
Wave - Stream Routes
Audio streaming endpoints that proxy YouTube & self-hosted lossless audio through our backend.
"""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse, Response
from app.services.stream_service import (
    format_quality_label,
    get_cached_stream_info,
    get_cached_stream_meta,
    get_cached_stream_url,
)
from app.services.lossless_provider_service import (
    is_provider_track_id,
    resolve_provider_stream,
)
from app.services.youtube_service import get_stream_url
from app.services.http_client import get_stream_client
from app.database import database
from app.utils.security import get_optional_user, validate_public_http_url, validate_safe_id
import re
import asyncio
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/stream", tags=["Streaming"])

DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# Optimized streaming buffer chunks
STREAM_CHUNK_SIZE = 262144    # 256KB: Reduces context switching and CPU load during audio playback
DOWNLOAD_CHUNK_SIZE = 524288  # 512KB: High-throughput chunk size for offline file downloads

EXT_MIME_MAP = {
    "webm": "audio/webm",
    "opus": "audio/webm",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "alac": "audio/mp4",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "oga": "audio/ogg",
    "mp3": "audio/mpeg",
}


def _mime_for_ext(ext: str, fallback: str = "audio/mp4") -> str:
    return EXT_MIME_MAP.get((ext or "").lower().strip(), fallback)


CAST_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Allow-Headers": "Range, Content-Type, Accept",
    "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length, Content-Type",
}


@router.options("/{video_id}", include_in_schema=False)
async def stream_audio_options(video_id: str):
    return Response(status_code=204, headers=CAST_CORS_HEADERS)


@router.api_route(
    "/{video_id}",
    methods=["GET", "HEAD"],
    summary="Stream audio for a video or lossless provider track"
)
async def stream_audio(
    video_id: str,
    request: Request,
    codec: str = Query(default="auto", description="Preferred codec: opus, aac, or auto"),
    alac: bool = Query(default=False, description="Client supports native ALAC playback"),
    st: Optional[str] = Query(default=None, description="Signed provider stream token"),
    user: Optional[dict] = Depends(get_optional_user),
):
    """
    Stream audio from YouTube or self-hosted lossless servers (Navidrome/Subsonic/Jellyfin/Plex)
    with byte-range seeking, accurate HEAD probing, and auto-token recovery.
    """
    video_id = validate_safe_id(video_id, "video_id")
    codec_norm = codec.lower().strip() if codec else "auto"
    if codec_norm not in ("opus", "aac", "auto"):
        codec_norm = "auto"

    is_head = request.method == "HEAD"
    range_header = request.headers.get("range")
    db = database.db
    is_provider = is_provider_track_id(video_id)
    upstream_headers: dict = {}
    expected_ext = "mp4"

    if is_provider:
        prov = await resolve_provider_stream(
            db=db,
            track_id=video_id,
            user=user,
            stream_token=st,
            supports_alac=alac,
        )
        stream_url = prov["url"]
        upstream_headers = dict(prov.get("headers") or {})
        expected_ext = prov.get("ext") or "flac"
    else:
        # In HEAD /api/stream/{video_id}:
        # If stream info is in cache and contains content_length, return 200 immediately.
        if is_head and db is not None:
            try:
                cached = await get_cached_stream_meta(video_id, codec=codec_norm)
                if cached:
                    content_length = cached.get("content_length") or cached.get("filesize")
                    if content_length:
                        content_type = _mime_for_ext(cached.get("ext", "mp4"))
                        return Response(
                            status_code=200,
                            headers={
                                "Accept-Ranges": "bytes",
                                "Cache-Control": "no-cache",
                                "Content-Length": str(content_length),
                                **CAST_CORS_HEADERS,
                            },
                            media_type=content_type,
                        )
            except Exception as e:
                logger.debug(f"Error checking cache for HEAD {video_id}: {e}")

        stream_url = await get_cached_stream_url(video_id, codec=codec_norm)
        if not stream_url:
            raise HTTPException(
                status_code=404,
                detail="Could not extract audio stream"
            )
        try:
            stream_url = validate_public_http_url(stream_url)
        except ValueError:
            raise HTTPException(status_code=502, detail="Invalid upstream stream URL")

    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        **upstream_headers,
    }

    if range_header:
        headers["Range"] = range_header
    elif is_head:
        headers["Range"] = "bytes=0-1"

    client = get_stream_client()
    try:
        response = await client.send(
            client.build_request("GET", stream_url, headers=headers),
            stream=True,
        )

        # If expired YouTube CDN token (403/404/410), refresh and update stream_cache in DB
        if not is_provider and response.status_code in (403, 404, 410):
            logger.info(f"🔄 Stream URL expired (HTTP {response.status_code}) for {video_id}, refreshing...")
            await response.aclose()
            fresh_url = await get_cached_stream_url(video_id, force_refresh=True, codec=codec_norm)
            if fresh_url:
                try:
                    stream_url = validate_public_http_url(fresh_url)
                except ValueError:
                    raise HTTPException(status_code=502, detail="Invalid upstream stream URL")
                response = await client.send(
                    client.build_request("GET", stream_url, headers=headers),
                    stream=True,
                )
            else:
                raise HTTPException(
                    status_code=502,
                    detail="Audio stream temporarily unavailable from upstream source"
                )

        if response.status_code >= 400:
            status_code = response.status_code
            await response.aclose()
            raise HTTPException(
                status_code=status_code,
                detail="Upstream streaming error"
            )

        # Determine accurate audio MIME type
        content_type = response.headers.get("content-type", "")
        if content_type.startswith("video/"):
            content_type = content_type.replace("video/", "audio/")
        elif not content_type.startswith("audio/"):
            content_type = _mime_for_ext(expected_ext, fallback="audio/mp4")

        response_headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-cache",
            **CAST_CORS_HEADERS,
        }

        content_range = response.headers.get("content-range")
        total_size = None
        if content_range:
            match = re.search(r"/(\d+)$", content_range)
            if match:
                total_size = match.group(1)
        if not total_size and "content-length" in response.headers:
            total_size = response.headers["content-length"]

        if not is_provider and total_size and db is not None:
            try:
                from app.services.stream_service import _stream_cache_key
                await db.stream_cache.update_one(
                    {"_id": _stream_cache_key(video_id, codec_norm)},
                    {"$set": {"content_length": int(total_size), "filesize": int(total_size)}}
                )
            except Exception:
                pass

        if is_head:
            await response.aclose()
            if range_header:
                if "content-length" in response.headers:
                    response_headers["Content-Length"] = response.headers["content-length"]
                if content_range:
                    response_headers["Content-Range"] = content_range
                return Response(
                    status_code=206,
                    headers=response_headers,
                    media_type=content_type,
                )
            else:
                if total_size:
                    response_headers["Content-Length"] = total_size
                return Response(
                    status_code=200,
                    headers=response_headers,
                    media_type=content_type,
                )

        if "content-length" in response.headers:
            response_headers["Content-Length"] = response.headers["content-length"]
        if content_range:
            response_headers["Content-Range"] = content_range

        async def stream_generator():
            """Yield audio data in chunks."""
            try:
                async for chunk in response.aiter_bytes(chunk_size=STREAM_CHUNK_SIZE):
                    yield chunk
            except (asyncio.CancelledError, GeneratorExit):
                logger.debug(f"Client disconnected during stream for {video_id}")
            except Exception as e:
                logger.debug(f"Stream iteration note for {video_id}: {e}")
            finally:
                await response.aclose()

        status_code = response.status_code if response.status_code in (200, 206) else (206 if range_header else 200)

        return StreamingResponse(
            stream_generator(),
            status_code=status_code,
            media_type=content_type,
            headers=response_headers,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Stream error for {video_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Audio streaming failed"
        )


@router.get(
    "/{video_id}/info",
    summary="Get stream metadata and audio quality profile"
)
async def stream_info(
    video_id: str,
    codec: str = Query(default="auto"),
    alac: bool = Query(default=False),
    st: Optional[str] = Query(default=None),
    user: Optional[dict] = Depends(get_optional_user),
):
    """Get metadata about the stream (codec, bitrate, sample rate, bit depth, duration)."""
    video_id = validate_safe_id(video_id, "video_id")
    db = database.db

    if is_provider_track_id(video_id):
        prov = await resolve_provider_stream(
            db=db,
            track_id=video_id,
            user=user,
            stream_token=st,
            supports_alac=alac,
        )
        return {
            "video_id": video_id,
            "available": True,
            "format": prov.get("acodec") or "flac",
            "ext": prov.get("ext") or "flac",
            "acodec": prov.get("acodec") or "flac",
            "abr": prov.get("abr") or 0,
            "asr": prov.get("asr") or 0,
            "bit_depth": prov.get("bit_depth") or 0,
            "is_lossless": bool(prov.get("is_lossless", True)),
            "quality_label": prov.get("quality_label") or "LOSSLESS",
        }

    codec_norm = codec.lower().strip() if codec else "auto"
    if codec_norm not in ("opus", "aac", "auto"):
        codec_norm = "auto"

    if db is not None:
        info = await get_cached_stream_info(video_id, codec=codec_norm)
    else:
        info = await get_stream_url(video_id, codec=codec_norm)

    if not info:
        raise HTTPException(
            status_code=404,
            detail="Could not get stream info"
        )

    acodec = info.get("acodec") or ""
    abr = int(info.get("abr") or 0)
    asr = int(info.get("asr") or 0)
    return {
        "video_id": video_id,
        "available": True,
        "format": info.get("format") or "audio only",
        "ext": info.get("ext") or "mp4",
        "acodec": acodec,
        "abr": abr,
        "asr": asr,
        "bit_depth": 0,
        "is_lossless": False,
        "quality_label": format_quality_label(acodec, abr, asr, ext=info.get("ext") or ""),
        "duration": info.get("duration", 0),
        "filesize": info.get("filesize") or info.get("content_length"),
    }


@router.get(
    "/{video_id}/download",
    summary="Download audio file"
)
async def download_audio(
    video_id: str,
    title: str = "song",
    artist: str = "artist",
    st: Optional[str] = Query(default=None),
    user: Optional[dict] = Depends(get_optional_user),
):
    """
    Stream audio with Content-Disposition header so the browser directly downloads it.
    """
    video_id = validate_safe_id(video_id, "video_id")
    db = database.db
    upstream_headers: dict = {}
    ext = "mp3"

    if is_provider_track_id(video_id):
        prov = await resolve_provider_stream(
            db=db,
            track_id=video_id,
            user=user,
            stream_token=st,
            supports_alac=True,
        )
        stream_url = prov["url"]
        upstream_headers = dict(prov.get("headers") or {})
        ext = prov.get("ext") or "flac"
    else:
        stream_url = await get_cached_stream_url(video_id)
        if not stream_url:
            raise HTTPException(
                status_code=404,
                detail="Could not extract audio stream for download"
            )
        try:
            stream_url = validate_public_http_url(stream_url)
        except ValueError:
            raise HTTPException(status_code=502, detail="Invalid upstream stream URL")

    safe_name = "".join(c for c in f"{artist} - {title}" if c.isalnum() or c in " ._-").strip() or "track"
    filename = f"{safe_name}.{ext}"

    client = get_stream_client()
    try:
        response = await client.send(
            client.build_request("GET", stream_url, headers=upstream_headers),
            stream=True,
        )

        if not is_provider_track_id(video_id) and response.status_code in (403, 404, 410):
            await response.aclose()
            fresh_url = await get_cached_stream_url(video_id, force_refresh=True)
            if fresh_url:
                stream_url = validate_public_http_url(fresh_url)
                response = await client.send(
                    client.build_request("GET", stream_url),
                    stream=True,
                )

        if response.status_code >= 400:
            await response.aclose()
            raise HTTPException(
                status_code=502,
                detail="Unable to fetch audio file from source"
            )

        content_type = response.headers.get("content-type", _mime_for_ext(ext, "audio/mpeg"))

        response_headers = {
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache",
        }
        if "content-length" in response.headers:
            response_headers["Content-Length"] = response.headers["content-length"]

        async def stream_generator():
            try:
                async for chunk in response.aiter_bytes(chunk_size=DOWNLOAD_CHUNK_SIZE):
                    yield chunk
            except (asyncio.CancelledError, GeneratorExit):
                pass
            finally:
                await response.aclose()

        return StreamingResponse(
            stream_generator(),
            status_code=200,
            media_type=content_type,
            headers=response_headers,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Download failed for {video_id}: {e}")
        raise HTTPException(status_code=500, detail="Download failed")
