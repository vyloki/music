"""
Wave - Link Audio Extractor Routes
Endpoints for extracting audio from links, streaming, downloading, and managing extraction history.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse, Response
from pydantic import BaseModel, Field
from typing import Optional, Literal
import asyncio
import re
import logging
from datetime import datetime, timezone

from app.services.extractor_service import (
    extract_from_url,
    get_extraction_history,
    delete_extraction_history,
    clear_extraction_history,
    resolve_extracted_stream,
)
from app.services.http_client import get_stream_client
from app.utils.db import to_object_id
from app.utils.security import (
    get_current_user,
    get_optional_user,
    validate_public_http_url,
    validate_safe_id,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/extract", tags=["Link Extraction"])

DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
STREAM_CHUNK_SIZE = 262144    # 256KB buffer for smooth audio streaming
DOWNLOAD_CHUNK_SIZE = 524288  # 512KB buffer for fast bulk downloads

EXTRACT_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Allow-Headers": "Range, Content-Type, Accept",
    "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length, Content-Type",
}

# Projection to retrieve only required fields and omit bulky format/raw metadata arrays
EXTRACTION_HISTORY_PROJECTION = {
    "_id": 1,
    "url": 1,
    "canonical_url": 1,
    "title": 1,
    "artist": 1,
    "movie": 1,
    "language": 1,
    "thumbnail": 1,
    "duration": 1,
    "platform": 1,
    "mode": 1,
    "track": 1,
    "extracted_at": 1,
}


class ExtractRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    mode: Literal["same", "original"] = "same"


@router.post("", summary="Extract audio or match full song from URL")
async def extract_audio_endpoint(
    req: ExtractRequest,
    user: Optional[dict] = Depends(get_optional_user),
):
    """
    Extract audio or match original full song from YouTube, Instagram, Twitter/X, TikTok, Reddit, etc.
    Modes:
      - 'same': Extracts exact audio clip of the link.
      - 'original': Searches and matches the full-length studio track.
    """
    user_id = str(user["_id"]) if user and "_id" in user else None
    result = await extract_from_url(req.url, req.mode, user_id)

    if not result.get("success"):
        raise HTTPException(
            status_code=400,
            detail=result.get("error", "Could not extract audio from this link.")
        )

    return result


@router.get("/history", summary="Get link extraction history")
async def get_history_endpoint(
    limit: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    """Get the authenticated user's past link extraction history with optimized field projection."""
    user_id = str(user["_id"])
    history = await get_extraction_history(user_id, limit, projection=EXTRACTION_HISTORY_PROJECTION)
    return {"history": history, "total": len(history)}


@router.delete("/history/{item_id}", summary="Delete single history item")
async def delete_history_endpoint(
    item_id: str,
    user: dict = Depends(get_current_user),
):
    """Delete a single extraction record owned by the authenticated user."""
    to_object_id(item_id, "History item")
    user_id = str(user["_id"])
    success = await delete_extraction_history(item_id, user_id)
    if not success:
        raise HTTPException(status_code=404, detail="History item not found")
    return {"status": "deleted", "id": item_id}


@router.delete("/history", summary="Clear all extraction history")
async def clear_history_endpoint(
    user: dict = Depends(get_current_user),
):
    """Clear all extraction history for the authenticated user."""
    user_id = str(user["_id"])
    await clear_extraction_history(user_id)
    return {"status": "cleared"}


@router.options("/stream/{extraction_id}", include_in_schema=False)
async def stream_extracted_options(extraction_id: str):
    return Response(status_code=204, headers=EXTRACT_CORS_HEADERS)


_EXT_MIME_MAP = {
    "webm": "audio/webm",
    "opus": "audio/webm",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "oga": "audio/ogg",
    "mp3": "audio/mpeg",
}


def _mime_for_ext(ext: str, fallback: str = "audio/mp4") -> str:
    return _EXT_MIME_MAP.get((ext or "").lower().strip(), fallback)


def _build_upstream_headers(stream_info: dict, range_header: Optional[str] = None, is_head: bool = False) -> dict:
    raw_hdrs = stream_info.get("http_headers") or {}
    safe_extra = {
        k: v for k, v in raw_hdrs.items()
        if k.lower() not in ("host", "range", "accept-encoding", "content-length")
    }
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        **safe_extra,
    }
    if range_header:
        headers["Range"] = range_header
    elif is_head:
        headers["Range"] = "bytes=0-1"
    return headers


def _parse_req_range(hdr: Optional[str]) -> tuple[int, Optional[int]]:
    if not hdr:
        return 0, None
    m = re.match(r"bytes=(\d+)-(\d*)", hdr.strip())
    if not m:
        return 0, None
    s = int(m.group(1))
    e = int(m.group(2)) if m.group(2) else None
    return s, e


def _needs_bounded_range(stream_info: dict, stream_url: str) -> bool:
    fmt = (stream_info.get("format") or "").strip()
    return (
        fmt.startswith("pytubefix-")
        or "c=ANDROID_VR" in stream_url
        or "c=IOS" in stream_url
        or "c=ANDROID" in stream_url
    )


async def _try_bounded_chunked_stream(
    client,
    stream_url: str,
    headers: dict,
    expected_ext: str,
    range_header: Optional[str] = None,
    is_head: bool = False,
    chunk_size: int = STREAM_CHUNK_SIZE,
    extra_response_headers: Optional[dict] = None,
    fallback_mime: str = "audio/mp4",
) -> Optional[Response]:
    """Bounded Range proxy fallback for CDN nodes (e.g. pytubefix ANDROID_VR/IOS) that reject open-ended Range with 403."""
    req_start, req_end = _parse_req_range(range_header)
    chunk_window = 1 if is_head else 524288
    probe_end = 1 if is_head else (
        min(req_end, req_start + chunk_window - 1) if req_end is not None else (req_start + chunk_window - 1)
    )
    probe_hdrs = {k: v for k, v in headers.items() if k.lower() != "range"}
    probe_hdrs["Range"] = f"bytes={req_start}-{probe_end}"
    probe_resp = await client.send(
        client.build_request("GET", stream_url, headers=probe_hdrs),
        stream=True,
    )
    if probe_resp.status_code == 403 and not is_head and chunk_window > 262144:
        await probe_resp.aclose()
        chunk_window = 262144
        probe_end = min(req_end, req_start + chunk_window - 1) if req_end is not None else (req_start + chunk_window - 1)
        probe_hdrs["Range"] = f"bytes={req_start}-{probe_end}"
        probe_resp = await client.send(
            client.build_request("GET", stream_url, headers=probe_hdrs),
            stream=True,
        )

    if probe_resp.status_code not in (200, 206):
        await probe_resp.aclose()
        return None

    c_type = probe_resp.headers.get("content-type", "")
    if c_type.startswith("video/"):
        c_type = c_type.replace("video/", "audio/")
    elif not c_type.startswith("audio/"):
        c_type = _mime_for_ext(expected_ext, fallback=fallback_mime)

    cr = probe_resp.headers.get("content-range", "")
    total_int: Optional[int] = None
    if "/" in cr:
        try:
            total_int = int(cr.split("/")[-1])
        except ValueError:
            total_int = None
    if total_int is None and probe_resp.status_code == 200 and "content-length" in probe_resp.headers:
        try:
            total_int = int(probe_resp.headers["content-length"])
        except ValueError:
            total_int = None

    final_end = min(req_end, total_int - 1) if (req_end is not None and total_int is not None) else (
        (total_int - 1) if total_int is not None else None
    )
    resp_hdrs = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-cache",
        **(extra_response_headers or {}),
    }
    if total_int is not None and final_end is not None and final_end >= req_start:
        resp_hdrs["Content-Length"] = str((final_end - req_start) + 1)
        if range_header:
            resp_hdrs["Content-Range"] = f"bytes {req_start}-{final_end}/{total_int}"

    if is_head:
        await probe_resp.aclose()
        return Response(
            status_code=206 if range_header else 200,
            headers=resp_hdrs,
            media_type=c_type,
        )

    async def _chunked_gen():
        offset = req_start
        first_bytes = 0
        try:
            async for piece in probe_resp.aiter_bytes(chunk_size=chunk_size):
                if piece:
                    first_bytes += len(piece)
                    yield piece
        except (asyncio.CancelledError, GeneratorExit):
            await probe_resp.aclose()
            return
        finally:
            await probe_resp.aclose()

        if first_bytes == 0:
            return
        offset += first_bytes
        if probe_resp.status_code == 200:
            return

        target_end = final_end if final_end is not None else (total_int - 1 if total_int is not None else None)
        while target_end is None or offset <= target_end:
            nxt_end = offset + chunk_window - 1
            if target_end is not None:
                nxt_end = min(nxt_end, target_end)
            chunk_hdrs = {k: v for k, v in headers.items() if k.lower() != "range"}
            chunk_hdrs["Range"] = f"bytes={offset}-{nxt_end}"
            r = await client.send(
                client.build_request("GET", stream_url, headers=chunk_hdrs),
                stream=True,
            )
            if r.status_code not in (200, 206):
                await r.aclose()
                break
            received = 0
            try:
                async for piece in r.aiter_bytes(chunk_size=chunk_size):
                    if piece:
                        received += len(piece)
                        yield piece
            except (asyncio.CancelledError, GeneratorExit):
                await r.aclose()
                return
            finally:
                await r.aclose()

            if received == 0:
                break
            expected_len = (nxt_end - offset) + 1
            offset += received
            if r.status_code == 200 or received < expected_len:
                break

    return StreamingResponse(
        _chunked_gen(),
        status_code=206 if range_header else 200,
        media_type=c_type,
        headers=resp_hdrs,
    )


async def _open_upstream_with_recovery(
    extraction_id: str,
    stream_info: dict,
    client,
    range_header: Optional[str] = None,
    is_head: bool = False,
    chunk_size: int = STREAM_CHUNK_SIZE,
    extra_response_headers: Optional[dict] = None,
    fallback_mime: str = "audio/mp4",
):
    """Open upstream stream with header forwarding, bounded Range fallback, and 403/404/410 refresh."""
    stream_url = validate_public_http_url(stream_info["url"])
    expected_ext = stream_info.get("ext") or "mp4"
    headers = _build_upstream_headers(stream_info, range_header=range_header, is_head=is_head)

    if _needs_bounded_range(stream_info, stream_url):
        bounded = await _try_bounded_chunked_stream(
            client, stream_url, headers, expected_ext,
            range_header=range_header, is_head=is_head,
            chunk_size=chunk_size, extra_response_headers=extra_response_headers,
            fallback_mime=fallback_mime,
        )
        if bounded is not None:
            return None, bounded, stream_info

    response = await client.send(
        client.build_request("GET", stream_url, headers=headers),
        stream=True,
    )

    if response.status_code == 403:
        await response.aclose()
        bounded = await _try_bounded_chunked_stream(
            client, stream_url, headers, expected_ext,
            range_header=range_header, is_head=is_head,
            chunk_size=chunk_size, extra_response_headers=extra_response_headers,
            fallback_mime=fallback_mime,
        )
        if bounded is not None:
            return None, bounded, stream_info

    if response.status_code in (403, 404, 410):
        await response.aclose()
        logger.info(f"🔄 Extracted stream rejected (HTTP {response.status_code}) for {extraction_id}, refreshing...")
        fresh_info = await resolve_extracted_stream(extraction_id, force_refresh=True)
        if not fresh_info or not fresh_info.get("url"):
            raise HTTPException(status_code=502, detail="Extracted stream source expired or unavailable")
        stream_info = fresh_info
        stream_url = validate_public_http_url(stream_info["url"])
        expected_ext = stream_info.get("ext") or "mp4"
        headers = _build_upstream_headers(stream_info, range_header=range_header, is_head=is_head)
        if _needs_bounded_range(stream_info, stream_url):
            bounded = await _try_bounded_chunked_stream(
                client, stream_url, headers, expected_ext,
                range_header=range_header, is_head=is_head,
                chunk_size=chunk_size, extra_response_headers=extra_response_headers,
                fallback_mime=fallback_mime,
            )
            if bounded is not None:
                return None, bounded, stream_info
        response = await client.send(
            client.build_request("GET", stream_url, headers=headers),
            stream=True,
        )
        if response.status_code == 403:
            await response.aclose()
            bounded = await _try_bounded_chunked_stream(
                client, stream_url, headers, expected_ext,
                range_header=range_header, is_head=is_head,
                chunk_size=chunk_size, extra_response_headers=extra_response_headers,
                fallback_mime=fallback_mime,
            )
            if bounded is not None:
                return None, bounded, stream_info
            raise HTTPException(status_code=502, detail="Extracted stream source temporarily unavailable")

    if response.status_code >= 400:
        status_code = response.status_code
        await response.aclose()
        raise HTTPException(status_code=status_code, detail="Extracted stream source error")

    return response, None, stream_info


@router.api_route("/stream/{extraction_id}", methods=["GET", "HEAD"], summary="Stream extracted audio")
async def stream_extracted_media(
    extraction_id: str,
    request: Request,
):
    """
    Proxy stream extracted audio using pooled HTTP client with Range, HEAD,
    bounded Range chunking, upstream header forwarding, and automatic refresh.
    """
    extraction_id = validate_safe_id(extraction_id, "extraction_id")
    stream_info = await resolve_extracted_stream(extraction_id)
    if not stream_info or not stream_info.get("url"):
        raise HTTPException(status_code=404, detail="Extracted audio stream not found or expired")

    try:
        validate_public_http_url(stream_info["url"])
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid upstream stream URL")

    range_header = request.headers.get("range")
    is_head = request.method == "HEAD"
    client = get_stream_client()
    try:
        response, direct_resp, stream_info = await _open_upstream_with_recovery(
            extraction_id=extraction_id,
            stream_info=stream_info,
            client=client,
            range_header=range_header,
            is_head=is_head,
            chunk_size=STREAM_CHUNK_SIZE,
            extra_response_headers=EXTRACT_CORS_HEADERS,
            fallback_mime="audio/mp4",
        )
        if direct_resp is not None:
            return direct_resp

        expected_ext = stream_info.get("ext") or "mp4"
        content_type = response.headers.get("content-type", "")
        if content_type.startswith("video/"):
            content_type = content_type.replace("video/", "audio/")
        elif not content_type.startswith("audio/"):
            content_type = _mime_for_ext(expected_ext, fallback="audio/mp4")

        response_headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-cache",
            **EXTRACT_CORS_HEADERS,
        }
        if "content-length" in response.headers:
            response_headers["Content-Length"] = response.headers["content-length"]
        if "content-range" in response.headers:
            response_headers["Content-Range"] = response.headers["content-range"]

        if is_head:
            content_range = response.headers.get("content-range")
            await response.aclose()
            if range_header:
                return Response(
                    status_code=206,
                    headers=response_headers,
                    media_type=content_type,
                )
            total_size = None
            if content_range:
                match = re.search(r"/(\d+)$", content_range)
                if match:
                    total_size = match.group(1)
            if not total_size and "content-length" in response.headers:
                total_size = response.headers["content-length"]
            if total_size:
                response_headers["Content-Length"] = total_size
            return Response(
                status_code=200,
                headers=response_headers,
                media_type=content_type,
            )

        async def stream_generator():
            try:
                async for chunk in response.aiter_bytes(chunk_size=STREAM_CHUNK_SIZE):
                    yield chunk
            except (asyncio.CancelledError, GeneratorExit):
                pass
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
        logger.error(f"Stream error for {extraction_id}: {e}")
        raise HTTPException(status_code=500, detail="Audio streaming failed")


# Backward compatibility alias
stream_extracted_audio = stream_extracted_media


@router.get("/download/{extraction_id}", summary="Download extracted audio")
async def download_extracted_media(
    extraction_id: str,
    title: str = "extracted_song",
    artist: str = "artist",
):
    """
    Download extracted audio file using pooled HTTP client with 512KB chunk buffer,
    upstream header forwarding, bounded Range fallback, and 403/404 refresh.
    """
    extraction_id = validate_safe_id(extraction_id, "extraction_id")
    stream_info = await resolve_extracted_stream(extraction_id)
    if not stream_info or not stream_info.get("url"):
        raise HTTPException(status_code=404, detail="Extracted audio not found for download")

    try:
        validate_public_http_url(stream_info["url"])
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid upstream stream URL")

    safe_name = "".join(c for c in f"{artist} - {title}" if c.isalnum() or c in " ._-").strip() or "extracted_song"
    ext = (stream_info.get("ext") or "mp3").lower().strip()
    if ext not in ("mp3", "m4a", "mp4", "webm", "opus", "aac", "ogg", "wav", "flac"):
        ext = "mp3"
    filename = f"{safe_name}.{ext}"
    dl_headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-cache",
    }

    client = get_stream_client()
    try:
        response, direct_resp, stream_info = await _open_upstream_with_recovery(
            extraction_id=extraction_id,
            stream_info=stream_info,
            client=client,
            range_header=None,
            is_head=False,
            chunk_size=DOWNLOAD_CHUNK_SIZE,
            extra_response_headers=dl_headers,
            fallback_mime=_mime_for_ext(ext, "audio/mpeg"),
        )
        if direct_resp is not None:
            return direct_resp

        content_type = response.headers.get("content-type", _mime_for_ext(ext, "audio/mpeg"))
        response_headers = dict(dl_headers)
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
            media_type=content_type,
            headers=response_headers,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Download error for {extraction_id}: {e}")
        raise HTTPException(status_code=500, detail="Download failed")


# Backward compatibility alias
download_extracted_audio = download_extracted_media
