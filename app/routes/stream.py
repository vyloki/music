"""
Wave - Stream Routes
Audio streaming endpoints that proxy YouTube & self-hosted lossless audio through our backend.
"""

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, StreamingResponse, Response
from pydantic import BaseModel, Field
from app.config import settings
from app.services.b2_cache_service import get_cached_track_url
from app.services.stream_service import (
    format_quality_label,
    get_cached_stream_info,
    get_cached_stream_meta,
    get_cached_stream_url,
    persist_stream_size,
    prewarm_stream_candidates,
    record_stream_proxy_failure,
    record_stream_proxy_success,
)
from app.tasks import run_background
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


class StreamPrewarmRequest(BaseModel):
    video_ids: List[str] = Field(default_factory=list, max_length=8)
    codec: str = Field(default="auto", max_length=16)


@router.post("/prewarm", summary="Pre-warm stream URLs for upcoming tracks")
async def prewarm_streams_endpoint(body: StreamPrewarmRequest):
    """Non-blocking endpoint to warm L1/MongoDB stream_cache before the user clicks play."""
    clean_ids: List[str] = []
    seen = set()
    for raw_id in body.video_ids[:8]:
        vid = (raw_id or "").strip()
        if not vid or vid in seen:
            continue
        if vid.startswith(("am_", "ext_", "sub_", "jf_", "plex_")):
            continue
        safe_id = validate_safe_id(vid, "video_id")
        seen.add(safe_id)
        clean_ids.append(safe_id)

    if not clean_ids:
        return {"cached": [], "queued": [], "proxy_degraded": False}
    return await prewarm_stream_candidates(clean_ids, codec=body.codec)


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

    stream_format = ""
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
        # Offload cached GET streams directly to Backblaze B2 presigned URL when enabled
        if not is_head and settings.b2_redirect_enabled and settings.b2_configured and db is not None:
            try:
                b2_hit = await get_cached_track_url(db, video_id)
                if b2_hit and b2_hit.get("stream_url"):
                    redirect_url = validate_public_http_url(b2_hit["stream_url"])
                    record_stream_proxy_success()
                    return RedirectResponse(
                        url=redirect_url,
                        status_code=302,
                        headers={
                            "Cache-Control": "private, max-age=300",
                            **CAST_CORS_HEADERS,
                        },
                    )
            except Exception as e:
                logger.debug(f"B2 redirect check skipped for {video_id}: {e}")

        # In HEAD /api/stream/{video_id}:
        # If stream info is in cache and contains content_length, return 200 immediately.
        if is_head:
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

        stream_info = await get_cached_stream_info(video_id, codec=codec_norm)
        stream_url = stream_info.get("url") if stream_info else None
        if not stream_url:
            raise HTTPException(
                status_code=404,
                detail="Could not extract audio stream"
            )
        stream_format = (stream_info.get("format") if stream_info else None) or ""
        expected_ext = (stream_info.get("ext") if stream_info else None) or "mp4"
        raw_hdrs = (stream_info.get("http_headers") if stream_info else None) or {}
        upstream_headers = {
            k: v for k, v in raw_hdrs.items()
            if k.lower() not in ("host", "range", "accept-encoding", "content-length")
        }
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

    def _parse_req_range(hdr: Optional[str]) -> tuple[int, Optional[int]]:
        if not hdr:
            return 0, None
        m = re.match(r"bytes=(\d+)-(\d*)", hdr.strip())
        if not m:
            return 0, None
        s = int(m.group(1))
        e = int(m.group(2)) if m.group(2) else None
        return s, e

    async def _try_bounded_chunked_stream() -> Optional[Response]:
        """Fast streaming fallback for YouTube CDN nodes that require bounded Range requests."""
        req_start, req_end = _parse_req_range(range_header)
        chunk_window = 1 if is_head else 524288  # 512 KB bounded range window (or 2B probe for HEAD)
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
            c_type = _mime_for_ext(expected_ext, fallback="audio/mp4")

        cr = probe_resp.headers.get("content-range", "")
        total_int: Optional[int] = None
        probe_actual_start = req_start
        probe_actual_end: Optional[int] = None
        if "/" in cr:
            try:
                range_part, total_part = cr.split("/", 1)
                total_int = int(total_part)
                if "-" in range_part:
                    _, span = range_part.strip().split(" ", 1) if " " in range_part.strip() else ("", range_part.strip())
                    s_p, e_p = span.split("-", 1)
                    probe_actual_start = int(s_p)
                    probe_actual_end = int(e_p)
            except ValueError:
                total_int = None
        if total_int is None and probe_resp.status_code == 200 and "content-length" in probe_resp.headers:
            try:
                total_int = int(probe_resp.headers["content-length"])
            except ValueError:
                total_int = None

        if not is_provider and total_int and db is not None:
            try:
                await run_background(persist_stream_size, video_id, codec_norm, int(total_int))
            except Exception:
                pass

        # When serving a Range request via bounded chunking, return the exact verified upstream
        # probe window so Content-Length always matches bytes streamed (never truncating mid-stream on 403).
        single_window_206 = bool(range_header and not is_head and probe_resp.status_code == 206 and probe_actual_end is not None)
        if single_window_206:
            final_end = min(probe_actual_end, req_end) if req_end is not None else probe_actual_end
        else:
            final_end = min(req_end, total_int - 1) if (req_end is not None and total_int is not None) else (
                (total_int - 1) if total_int is not None else None
            )
        resp_hdrs = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-cache",
            **CAST_CORS_HEADERS,
        }
        if total_int is not None and final_end is not None and final_end >= probe_actual_start:
            resp_hdrs["Content-Length"] = str((final_end - probe_actual_start) + 1)
            if range_header:
                resp_hdrs["Content-Range"] = f"bytes {probe_actual_start}-{final_end}/{total_int}"

        if is_head:
            await probe_resp.aclose()
            return Response(
                status_code=206 if range_header else 200,
                headers=resp_hdrs,
                media_type=c_type,
            )

        async def _chunked_gen():
            active_url = stream_url
            active_hdrs = dict(headers)
            refreshed_midstream = False
            offset = probe_actual_start
            first_bytes = 0
            try:
                async for piece in probe_resp.aiter_bytes(chunk_size=STREAM_CHUNK_SIZE):
                    if piece:
                        first_bytes += len(piece)
                        yield piece
            except (asyncio.CancelledError, GeneratorExit):
                await probe_resp.aclose()
                return
            finally:
                await probe_resp.aclose()

            if first_bytes == 0 or single_window_206:
                return
            offset += first_bytes
            if probe_resp.status_code == 200:
                return

            target_end = final_end if final_end is not None else (total_int - 1 if total_int is not None else None)
            while target_end is None or offset <= target_end:
                nxt_end = offset + chunk_window - 1
                if target_end is not None:
                    nxt_end = min(nxt_end, target_end)
                chunk_hdrs = {k: v for k, v in active_hdrs.items() if k.lower() != "range"}
                chunk_hdrs["Range"] = f"bytes={offset}-{nxt_end}"
                r = await client.send(
                    client.build_request("GET", active_url, headers=chunk_hdrs),
                    stream=True,
                )
                if r.status_code in (403, 404, 410) and not is_provider and not refreshed_midstream:
                    await r.aclose()
                    refreshed_midstream = True
                    fresh_info = await get_cached_stream_info(video_id, force_refresh=True, codec=codec_norm)
                    fresh_u = fresh_info.get("url") if fresh_info else None
                    if fresh_u:
                        try:
                            active_url = validate_public_http_url(fresh_u)
                            raw_h = (fresh_info.get("http_headers") if fresh_info else None) or {}
                            active_hdrs.update({
                                k: v for k, v in raw_h.items()
                                if k.lower() not in ("host", "range", "accept-encoding", "content-length")
                            })
                            chunk_hdrs = {k: v for k, v in active_hdrs.items() if k.lower() != "range"}
                            chunk_hdrs["Range"] = f"bytes={offset}-{nxt_end}"
                            r = await client.send(
                                client.build_request("GET", active_url, headers=chunk_hdrs),
                                stream=True,
                            )
                        except ValueError:
                            break
                    else:
                        break
                if r.status_code not in (200, 206):
                    await r.aclose()
                    break
                received = 0
                try:
                    async for piece in r.aiter_bytes(chunk_size=STREAM_CHUNK_SIZE):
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

    client = get_stream_client()
    try:
        # Clients like ANDROID_VR/IOS always reject open-ended Range with 403; use bounded streaming directly to avoid a wasted roundtrip
        needs_bounded_range = (
            not is_provider
            and (
                stream_format.startswith("pytubefix-")
                or "c=ANDROID_VR" in stream_url
                or "c=IOS" in stream_url
                or "c=ANDROID" in stream_url
            )
        )
        already_refreshed = False
        if needs_bounded_range:
            bounded_direct = await _try_bounded_chunked_stream()
            if bounded_direct is not None:
                record_stream_proxy_success()
                return bounded_direct
            # Bounded probe failed (e.g. 403 past 512KB on ANDROID_VR); force refresh directly to yt-dlp
            already_refreshed = True
            fresh_info = await get_cached_stream_info(video_id, force_refresh=True, codec=codec_norm)
            fresh_url = fresh_info.get("url") if fresh_info else None
            if fresh_url:
                try:
                    stream_url = validate_public_http_url(fresh_url)
                except ValueError:
                    raise HTTPException(status_code=502, detail="Invalid upstream stream URL")
                raw_hdrs = (fresh_info.get("http_headers") if fresh_info else None) or {}
                upstream_headers = {
                    k: v for k, v in raw_hdrs.items()
                    if k.lower() not in ("host", "range", "accept-encoding", "content-length")
                }
                headers.update(upstream_headers)
                stream_format = (fresh_info.get("format") if fresh_info else None) or ""
                if stream_format.startswith("pytubefix-") or "c=ANDROID_VR" in stream_url or "c=IOS" in stream_url:
                    bounded_retry = await _try_bounded_chunked_stream()
                    if bounded_retry is not None:
                        record_stream_proxy_success()
                        return bounded_retry
                    record_stream_proxy_failure()
                    raise HTTPException(
                        status_code=502,
                        detail="Audio stream temporarily unavailable from upstream source"
                    )
            else:
                record_stream_proxy_failure()
                raise HTTPException(
                    status_code=502,
                    detail="Audio stream temporarily unavailable from upstream source"
                )

        response = await client.send(
            client.build_request("GET", stream_url, headers=headers),
            stream=True,
        )

        # If upstream rejects open-ended/unranged request with 403, try bounded Range chunking first
        if not is_provider and response.status_code == 403:
            await response.aclose()
            bounded_resp = await _try_bounded_chunked_stream()
            if bounded_resp is not None:
                record_stream_proxy_success()
                return bounded_resp

            if already_refreshed:
                record_stream_proxy_failure()
                raise HTTPException(
                    status_code=502,
                    detail="Audio stream temporarily unavailable from upstream source"
                )

            # Otherwise treat as expired CDN URL and refresh once
            logger.info(f"🔄 Stream URL expired (HTTP 403) for {video_id}, refreshing...")
            fresh_info = await get_cached_stream_info(video_id, force_refresh=True, codec=codec_norm)
            fresh_url = fresh_info.get("url") if fresh_info else None
            if fresh_url:
                try:
                    stream_url = validate_public_http_url(fresh_url)
                except ValueError:
                    raise HTTPException(status_code=502, detail="Invalid upstream stream URL")
                raw_hdrs = (fresh_info.get("http_headers") if fresh_info else None) or {}
                upstream_headers = {
                    k: v for k, v in raw_hdrs.items()
                    if k.lower() not in ("host", "range", "accept-encoding", "content-length")
                }
                headers.update(upstream_headers)
                fresh_format = (fresh_info.get("format") if fresh_info else None) or ""
                if fresh_format.startswith("pytubefix-") or "c=ANDROID_VR" in stream_url or "c=IOS" in stream_url:
                    bounded_resp = await _try_bounded_chunked_stream()
                    if bounded_resp is not None:
                        return bounded_resp
                response = await client.send(
                    client.build_request("GET", stream_url, headers=headers),
                    stream=True,
                )
                if response.status_code == 403:
                    await response.aclose()
                    bounded_resp = await _try_bounded_chunked_stream()
                    if bounded_resp is not None:
                        record_stream_proxy_success()
                        return bounded_resp
                    record_stream_proxy_failure()
                    raise HTTPException(
                        status_code=502,
                        detail="Audio stream temporarily unavailable from upstream source"
                    )
            else:
                record_stream_proxy_failure()
                raise HTTPException(
                    status_code=502,
                    detail="Audio stream temporarily unavailable from upstream source"
                )
        elif not is_provider and response.status_code in (404, 410):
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
            if not is_provider:
                record_stream_proxy_failure()
            raise HTTPException(
                status_code=status_code,
                detail="Upstream streaming error"
            )

        if not is_provider:
            record_stream_proxy_success()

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
                await run_background(persist_stream_size, video_id, codec_norm, int(total_size))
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
