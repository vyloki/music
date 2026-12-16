"""
Wave - Link Audio Extractor Service
Extracts exact audio from URLs (YouTube, Instagram, Twitter/X, TikTok, Reddit, etc.)
and matches full-length original songs via smart search.
"""

import yt_dlp
import asyncio
import logging
import re
import hashlib
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime, timezone, timedelta
from app.services.youtube_service import (
    _base_ytdlp_js_opts,
    _parse_track_metadata,
    _ytdlp_executor,
    get_stream_url,
    get_video_info,
    search_youtube,
)
from app.services.http_client import get_http_client
from app.services.stream_service import _extract_url_expiry, get_cached_stream_info
from app.database import database
from app.utils.cache import stream_l1_cache
from app.utils.security import validate_public_http_url

logger = logging.getLogger(__name__)

EXTRACT_FORMAT = "ba[acodec^=opus]/ba[ext=m4a][acodec^=mp4a]/ba[acodec!=none]/bestaudio/ba/b/18/best"
_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

# yt-dlp base configuration for link audio extraction
EXTRACT_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "noplaylist": True,
    "format": EXTRACT_FORMAT,
    "extractor_args": {
        "youtube": {
            "player_client": ["visionos"],
        },
    },
    "ignoreerrors": False,
    "ignore_no_formats_error": True,
    "no_color": True,
    "socket_timeout": 15,
    "retries": 1,
    "extractor_retries": 2,
}


def _impersonate_opts() -> dict:
    """Return curl_cffi Chrome TLS impersonation options for yt-dlp when available."""
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        return {"impersonate": ImpersonateTarget.from_str("chrome")}
    except Exception:
        return {}


def _build_extract_opts(
    *,
    is_youtube: bool = False,
    player_clients: Optional[List[str]] = None,
    impersonate_chrome: bool = False,
    flat: bool = False,
) -> dict:
    """Build resilient yt-dlp extraction options with Node.js EJS runtime."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "ignoreerrors": False,
        "ignore_no_formats_error": True,
        "no_color": True,
        "socket_timeout": 12 if is_youtube else 18,
        "retries": 1,
        "extractor_retries": 2,
    }
    if flat:
        opts["extract_flat"] = True
    else:
        opts["format"] = EXTRACT_FORMAT if is_youtube else "ba[acodec!=none]/bestaudio/ba/b/best"

    if is_youtube:
        opts["extractor_args"] = {
            "youtube": {
                "player_client": player_clients or ["visionos"],
            }
        }
    opts.update(_base_ytdlp_js_opts())
    if impersonate_chrome:
        opts.update(_impersonate_opts())
    return opts


def _extract_youtube_id(url: str) -> Optional[str]:
    """Extract a canonical 11-char YouTube video ID from any standard YouTube URL."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        path_parts = [p for p in parsed.path.split("/") if p]
        candidate = None
        if host == "youtu.be" and path_parts:
            candidate = path_parts[0]
        elif host in ("youtube.com", "m.youtube.com", "music.youtube.com", "youtube-nocookie.com"):
            if parsed.path == "/watch":
                candidate = (parse_qs(parsed.query).get("v") or [None])[0]
            elif len(path_parts) >= 2 and path_parts[0] in ("shorts", "embed", "live", "v"):
                candidate = path_parts[1]
        if candidate and _YOUTUBE_ID_RE.match(candidate):
            return candidate
    except Exception:
        pass
    return None


_TRACKING_QUERY_PARAMS = {
    "si", "igsh", "igshid", "fbclid", "gclid", "s", "t", "ref", "ref_src",
    "_r", "sender_device", "is_from_webapp", "feature", "pp",
}


def _canonicalize_extract_url(url: str) -> str:
    """Normalize a source URL so tracking params or YouTube host variants map to one canonical link."""
    raw = (url or "").strip()
    if not raw:
        return ""
    yt_id = _extract_youtube_id(raw)
    if yt_id:
        return f"yt:{yt_id}"
    try:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "https").lower()
        host = (parsed.hostname or "").lower().removeprefix("www.")
        port = f":{parsed.port}" if parsed.port else ""
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query, keep_blank_values=False)
        clean_qs = {
            k: v for k, v in qs.items()
            if k.lower() not in _TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
        }
        sorted_query = urlencode(sorted(clean_qs.items()), doseq=True)
        return urlunparse((scheme, f"{host}{port}", path, "", sorted_query, ""))
    except Exception:
        return raw


def _is_permanent_ytdlp_error(msg: str) -> bool:
    """Identify definitive private/deleted/404 errors that retries will not fix."""
    low = (msg or "").lower()
    return any(tok in low for tok in (
        "private video",
        "video unavailable",
        "has been removed",
        "account associated with this video has been terminated",
        "this post is private",
        "not found",
        "http error 404",
        "404",
    ))


def _classify_ytdlp_error(msg: str) -> str:
    """Map raw yt-dlp error strings to user-friendly messages."""
    low = (msg or "").lower()
    if "private" in low:
        return "This post/video is private or restricted."
    if "not found" in low or "404" in low:
        return "The media was not found or has been deleted."
    if "login" in low or "cookies" in low or "sign in" in low:
        return "This content requires login or was rate-limited by the source platform."
    return "Could not extract audio from this link. Make sure the link is public and valid."


def _is_direct_progressive_format(f: dict) -> bool:
    """Return True if a yt-dlp format entry is a direct progressive media URL (not mhtml/HLS/DASH)."""
    u = (f.get("url") or "").lower()
    proto = (f.get("protocol") or "").lower()
    ext = (f.get("ext") or "").lower()
    if not u or ext == "mhtml" or "mhtml" in proto:
        return False
    if "m3u8" in proto or ".m3u8" in u or "manifest" in u or "http_dash_segments" in proto:
        return False
    return True


def _pick_extract_stream(info: dict) -> Tuple[Optional[str], dict]:
    """Select the highest-quality direct progressive audio stream and metadata from yt-dlp info."""
    formats = info.get("formats") or []
    selected_fmt: dict = {}
    stream_url: Optional[str] = None

    if formats:
        progressive_audio = [
            f for f in formats
            if _is_direct_progressive_format(f)
            and (f.get("vcodec") == "none" or (f.get("acodec") and f.get("acodec") != "none"))
        ]
        candidates = progressive_audio
        if not candidates:
            candidates = [
                f for f in formats
                if _is_direct_progressive_format(f)
            ]
        if not candidates:
            candidates = [
                f for f in formats
                if f.get("url")
                and (f.get("ext") or "").lower() != "mhtml"
                and (f.get("vcodec") == "none" or (f.get("acodec") and f.get("acodec") != "none"))
            ]

        if candidates:
            def _perceptual_score(f: dict) -> float:
                abr = float(f.get("abr") or f.get("tbr") or 0)
                acodec = (f.get("acodec") or "").lower()
                ext = (f.get("ext") or "").lower()
                mult = 1.25 if "opus" in acodec else (1.1 if ("mp4a" in acodec or ext == "m4a") else 1.0)
                audio_only = 1000.0 if f.get("vcodec") == "none" else 0.0
                prog_bonus = 500.0 if _is_direct_progressive_format(f) else 0.0
                return prog_bonus + audio_only + abr * mult

            candidates.sort(key=_perceptual_score, reverse=True)
            selected_fmt = candidates[0]
            stream_url = selected_fmt.get("url")

    if not stream_url and info.get("url") and _is_direct_progressive_format(info):
        selected_fmt = info
        stream_url = info.get("url")

    if not stream_url:
        return None, {}

    acodec = (selected_fmt.get("acodec") or info.get("acodec") or "").lower().strip()
    ext = (selected_fmt.get("ext") or info.get("ext") or "mp4").lower().strip()
    if acodec in ("", "none", "unknown"):
        if ext in ("webm", "opus"):
            acodec = "opus"
        elif ext in ("m4a", "mp4", "aac"):
            acodec = "aac"
        elif ext == "mp3":
            acodec = "mp3"
    duration_sec = int(info.get("duration") or 0)
    filesize = selected_fmt.get("filesize") or selected_fmt.get("filesize_approx") or info.get("filesize")
    abr = int(round(float(selected_fmt.get("abr") or selected_fmt.get("tbr") or info.get("abr") or 0)))
    asr = int(selected_fmt.get("asr") or info.get("asr") or 0)
    http_headers = dict(selected_fmt.get("http_headers") or info.get("http_headers") or {})
    codec_family = "opus" if ("opus" in acodec or ext == "webm") else ("mp3" if ext == "mp3" else "aac")

    return stream_url, {
        "url": stream_url,
        "format": selected_fmt.get("format") or info.get("format", ""),
        "ext": ext,
        "acodec": acodec,
        "abr": abr,
        "asr": asr,
        "codec_family": codec_family,
        "filesize": filesize,
        "duration": duration_sec,
        "http_headers": http_headers,
    }


async def _fetch_youtube_oembed(yt_id: str) -> Optional[dict]:
    """Lightweight metadata fallback via YouTube oEmbed when cloud IPs block full yt-dlp scrapes."""
    try:
        client = get_http_client()
        resp = await client.get(
            "https://www.youtube.com/oembed",
            params={"url": f"https://www.youtube.com/watch?v={yt_id}", "format": "json"},
            timeout=5.0,
        )
        if resp.status_code == 200:
            return resp.json()
    except Exception as e:
        logger.debug(f"YouTube oEmbed lookup skipped for {yt_id}: {e}")
    return None


def _run_ytdlp_with_fallbacks_sync(clean_url: str, yt_id: Optional[str] = None) -> Tuple[Optional[dict], Optional[str]]:
    """Run yt-dlp synchronously with client and TLS impersonation fallbacks."""
    if yt_id:
        attempts = [
            _build_extract_opts(is_youtube=True, player_clients=["visionos"]),
            _build_extract_opts(is_youtube=True, player_clients=["android_vr", "tv_simply", "web"]),
            _build_extract_opts(is_youtube=True, flat=True),
        ]
    else:
        attempts = [
            _build_extract_opts(is_youtube=False, impersonate_chrome=False),
            _build_extract_opts(is_youtube=False, impersonate_chrome=True),
        ]

    last_err: Optional[str] = None
    best_info: Optional[dict] = None

    for opts in attempts:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(clean_url, download=False)
            if not info:
                continue
            if "entries" in info and isinstance(info["entries"], list):
                entries = [e for e in info["entries"] if e]
                if entries:
                    info = entries[0]
            if best_info is None:
                best_info = info
            stream_url, _ = _pick_extract_stream(info)
            if stream_url:
                return info, None
            # Keep metadata-rich info if no playable URL yet, and continue trying fallback opts
            if info.get("title"):
                best_info = info
        except yt_dlp.utils.DownloadError as de:
            msg = str(de)
            logger.warning(f"yt-dlp download error for {clean_url}: {de}")
            last_err = _classify_ytdlp_error(msg)
            if _is_permanent_ytdlp_error(msg):
                break
        except Exception as e:
            logger.warning(f"Extraction error for {clean_url}: {e}")
            last_err = "Could not extract audio from this link. Make sure the link is public and valid."

    return best_info, last_err


async def _cache_extracted_stream(
    cache_ids: List[str],
    stream_data: dict,
    source_url: str,
    title: str,
    artist: str,
    duration: int,
) -> None:
    """Store extracted stream metadata in L1 RAM cache and MongoDB stream_cache."""
    stream_url = stream_data.get("url")
    if not stream_url:
        return

    expires_at = _extract_url_expiry(stream_url)
    now = datetime.now(timezone.utc)
    if expires_at <= now:
        expires_at = now + timedelta(hours=6)

    content_length = stream_data.get("filesize") or stream_data.get("content_length")
    stream_doc = {
        "stream_url": stream_url,
        "format": stream_data.get("format", ""),
        "ext": stream_data.get("ext", "mp4"),
        "acodec": stream_data.get("acodec", ""),
        "abr": int(stream_data.get("abr") or 0),
        "asr": int(stream_data.get("asr") or 0),
        "codec_family": stream_data.get("codec_family") or "aac",
        "duration": duration,
        "title": title,
        "artist": artist,
        "source_url": source_url,
        "cached_at": now,
        "expires_at": expires_at,
    }
    if content_length:
        stream_doc["content_length"] = int(content_length)
        stream_doc["filesize"] = int(content_length)
    if stream_data.get("http_headers"):
        stream_doc["http_headers"] = dict(stream_data["http_headers"])

    ttl_secs = max(60.0, min(1800.0, (expires_at - now).total_seconds()))
    unique_ids = [cid for cid in dict.fromkeys(cache_ids) if cid]

    for cid in unique_ids:
        doc_copy = dict(stream_doc)
        doc_copy["video_id"] = cid
        stream_l1_cache.set(cid, doc_copy, ttl=ttl_secs)

    db = database.db
    if db is not None:
        for cid in unique_ids:
            doc_copy = dict(stream_doc)
            doc_copy["video_id"] = cid
            await db.stream_cache.update_one(
                {"_id": cid},
                {"$set": doc_copy},
                upsert=True,
            )


async def _extract_youtube_bundled(
    clean_url: str,
    yt_id: str,
) -> Tuple[Optional[dict], Optional[dict], Optional[str]]:
    """
    Extract YouTube link metadata + stream URL by racing yt-dlp fallbacks and
    youtube_service.get_stream_url (visionos + pytubefix ANDROID_VR/IOS/ANDROID) in parallel.
    """
    loop = asyncio.get_running_loop()
    ytdlp_task = loop.run_in_executor(_ytdlp_executor, _run_ytdlp_with_fallbacks_sync, clean_url, yt_id)
    stream_task = asyncio.create_task(get_stream_url(yt_id, codec="auto"))

    info: Optional[dict] = None
    last_err: Optional[str] = None
    stream_res: Optional[dict] = None

    try:
        done_ytdlp, done_stream = await asyncio.gather(
            asyncio.wait_for(ytdlp_task, timeout=16.0),
            asyncio.wait_for(stream_task, timeout=14.0),
            return_exceptions=True,
        )
        if isinstance(done_ytdlp, tuple):
            info, last_err = done_ytdlp
        if isinstance(done_stream, dict) and done_stream.get("url"):
            stream_res = done_stream
    except Exception as e:
        logger.debug(f"Parallel YouTube link extraction note for {yt_id}: {e}")

    # Synthesize metadata if yt-dlp was blocked on cloud IP but pytubefix/oEmbed succeeded
    if not info or not info.get("title"):
        oembed_task = _fetch_youtube_oembed(yt_id)
        vid_info_task = get_video_info(yt_id)
        oembed, vid_info = await asyncio.gather(oembed_task, vid_info_task, return_exceptions=True)
        synth: dict = dict(info) if isinstance(info, dict) else {"id": yt_id, "extractor": "youtube"}
        if isinstance(vid_info, dict) and vid_info.get("title"):
            synth.setdefault("title", vid_info.get("title"))
            synth.setdefault("uploader", vid_info.get("artist") or vid_info.get("channel") or "")
            synth.setdefault("duration", vid_info.get("duration") or 0)
            synth.setdefault("thumbnail", vid_info.get("thumbnail") or "")
        if isinstance(oembed, dict) and oembed.get("title"):
            synth.setdefault("title", oembed.get("title"))
            synth.setdefault("uploader", oembed.get("author_name") or "")
            synth.setdefault("thumbnail", oembed.get("thumbnail_url") or "")
        if stream_res and stream_res.get("title"):
            synth.setdefault("title", stream_res.get("title"))
        if stream_res and stream_res.get("duration") and not synth.get("duration"):
            synth["duration"] = stream_res.get("duration")
        synth.setdefault("id", yt_id)
        synth.setdefault("extractor", "youtube")
        synth["thumbnail"] = "" if ("ytimg.com" in str(synth.get("thumbnail") or "").lower() or "img.youtube.com" in str(synth.get("thumbnail") or "").lower()) else (synth.get("thumbnail") or "")
        if synth.get("title") or stream_res:
            info = synth
            last_err = None

    return info, stream_res, last_err


def _detect_platform(url: str, extractor_name: str = "") -> str:
    """Identify the platform name from URL or yt-dlp extractor."""
    url_lower = url.lower()
    ext_lower = extractor_name.lower()

    if "youtube.com/shorts" in url_lower or "youtu.be" in url_lower and "shorts" in url_lower:
        return "YouTube Short"
    elif "youtube.com" in url_lower or "youtu.be" in url_lower:
        return "YouTube"
    elif "instagram.com/reel" in url_lower:
        return "Instagram Reel"
    elif "instagram.com" in url_lower:
        return "Instagram"
    elif "twitter.com" in url_lower or "x.com" in url_lower:
        return "Twitter / X"
    elif "tiktok.com" in url_lower:
        return "TikTok"
    elif "reddit.com" in url_lower:
        return "Reddit"
    elif "facebook.com" in url_lower or "fb.watch" in url_lower:
        return "Facebook"
    elif "soundcloud.com" in url_lower:
        return "SoundCloud"
    elif "vimeo.com" in url_lower:
        return "Vimeo"
    
    if ext_lower:
        return ext_lower.capitalize()
    return "Web Link"


def _generate_extraction_id(url: str) -> str:
    """Generate a clean unique extraction ID from URL."""
    h = hashlib.md5(url.encode("utf-8")).hexdigest()[:12]
    return f"ext_{h}"


async def extract_from_url(
    url: str,
    mode: str = "same",
    user_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Extract audio information from a URL.
    Modes:
      - 'same': Extracts the exact clip audio and duration from the given link.
      - 'original': Identifies the song in the clip and finds the full-length studio track on YouTube.
    """
    if not url or not url.strip():
        return {
            "success": False,
            "error": "Please provide a valid URL."
        }

    clean_url = url.strip()
    # Reject explicit non-HTTP(S) schemes before normalizing bare domains
    if "://" in clean_url and not re.match(r"^https?://", clean_url, flags=re.IGNORECASE):
        return {
            "success": False,
            "error": "Only public http/https links are supported."
        }
    if not re.match(r"^https?://", clean_url, flags=re.IGNORECASE):
        clean_url = f"https://{clean_url}"

    try:
        clean_url = validate_public_http_url(clean_url)
    except ValueError as ve:
        return {
            "success": False,
            "error": str(ve)
        }

    extraction_id = _generate_extraction_id(clean_url)
    db = database.db
    yt_id_from_url = _extract_youtube_id(clean_url)

    # === STEP 1: EXTRACT INFO & STREAM ===
    info: Optional[dict] = None
    stream_data: dict = {}
    last_err: Optional[str] = None

    if yt_id_from_url:
        info, stream_res, last_err = await _extract_youtube_bundled(clean_url, yt_id_from_url)
        if stream_res and stream_res.get("url"):
            stream_data = stream_res
        elif info:
            _, picked = _pick_extract_stream(info)
            if picked:
                stream_data = picked
    else:
        loop = asyncio.get_running_loop()
        try:
            info, last_err = await asyncio.wait_for(
                loop.run_in_executor(_ytdlp_executor, _run_ytdlp_with_fallbacks_sync, clean_url, None),
                timeout=25.0,
            )
        except asyncio.TimeoutError:
            last_err = "Extraction timed out while reaching the source link."
            info = None
        if info:
            _, picked = _pick_extract_stream(info)
            if picked:
                stream_data = picked

    if not info:
        return {
            "success": False,
            "error": last_err or "Could not extract audio from this link. Make sure the link is public and valid.",
        }

    # Handle playlist or multiple entries if returned
    if "entries" in info and isinstance(info["entries"], list):
        entries = [e for e in info["entries"] if e]
        if entries:
            info = entries[0]
            if not stream_data:
                _, picked = _pick_extract_stream(info)
                if picked:
                    stream_data = picked

    stream_url = stream_data.get("url")
    raw_title = info.get("title") or stream_data.get("title") or "Extracted Audio"
    uploader = info.get("uploader") or info.get("channel") or info.get("creator") or ""
    duration = int(info.get("duration") or stream_data.get("duration") or 0)
    extractor = info.get("extractor") or ("youtube" if yt_id_from_url else "")
    platform = _detect_platform(clean_url, extractor)

    # Resolve thumbnail (never use YouTube video frame thumbnails)
    thumbnail = info.get("thumbnail") or ""
    if not thumbnail and info.get("thumbnails"):
        thumbs = info["thumbnails"]
        if isinstance(thumbs, list) and len(thumbs) > 0:
            thumbnail = thumbs[-1].get("url") or ""
    if "ytimg.com" in thumbnail.lower() or "img.youtube.com" in thumbnail.lower():
        thumbnail = ""

    # Parse clean metadata
    meta = _parse_track_metadata(raw_title, uploader)
    clean_title = meta.get("title") or raw_title
    movie = meta.get("movie") or ""
    language = meta.get("language") or ""
    artist = meta.get("artist") or uploader or "Unknown Artist"

    # === STEP 2: MODE PROCESSING ===
    raw_info_id = info.get("id")
    yt_id = (
        yt_id_from_url
        or (raw_info_id if (platform in ["YouTube", "YouTube Short"] and raw_info_id and _YOUTUBE_ID_RE.match(str(raw_info_id))) else None)
    )
    chosen_video_id = yt_id or extraction_id

    if mode == "original":
        # Check if the extracted media is already a full-length song (>= 150s)
        if duration >= 150 and platform in ["YouTube", "YouTube Short"]:
            if not stream_url:
                return {
                    "success": False,
                    "error": last_err or "Could not extract playable audio stream from this link.",
                }
            final_track = {
                "video_id": chosen_video_id,
                "title": clean_title,
                "track_name": clean_title,
                "artist": artist,
                "movie": movie,
                "language": language,
                "thumbnail": thumbnail,
                "album_art": thumbnail,
                "duration": duration,
                "platform": platform,
                "source_url": clean_url,
                "mode": "original",
                "matched_original": False,
                "is_extracted": True,
            }
        else:
            # Short clip / Instagram / Twitter / TikTok -> Search for full-length song
            search_query = f"{clean_title} {movie} {artist} full song".strip()
            # Clean noise from search query
            search_query = re.sub(r"[#@][\w_]+", "", search_query).strip()
            search_query = re.sub(r"\s{2,}", " ", search_query)

            matched_tracks = await search_youtube(search_query, max_results=5)
            full_match = None
            if matched_tracks:
                # Prefer matches with duration >= 100s
                for t in matched_tracks:
                    if t.get("duration", 0) >= 100:
                        full_match = t
                        break
                if not full_match:
                    full_match = matched_tracks[0]

            if full_match:
                final_track = {
                    "video_id": full_match.get("video_id"),
                    "title": full_match.get("title") or clean_title,
                    "track_name": full_match.get("title") or clean_title,
                    "artist": full_match.get("artist") or artist,
                    "movie": full_match.get("movie") or movie,
                    "language": full_match.get("language") or language,
                    "thumbnail": full_match.get("thumbnail") or thumbnail,
                    "album_art": full_match.get("thumbnail") or thumbnail,
                    "duration": full_match.get("duration") or duration,
                    "platform": platform,
                    "source_url": clean_url,
                    "mode": "original",
                    "matched_original": True,
                    "matched_query": search_query,
                    "is_extracted": False,
                }
            elif stream_url:
                # Fallback to same audio if no full song match was found
                final_track = {
                    "video_id": chosen_video_id,
                    "title": clean_title,
                    "track_name": clean_title,
                    "artist": artist,
                    "movie": movie,
                    "language": language,
                    "thumbnail": thumbnail,
                    "album_art": thumbnail,
                    "duration": duration,
                    "platform": platform,
                    "source_url": clean_url,
                    "mode": "same",
                    "matched_original": False,
                    "is_extracted": True,
                }
            else:
                return {
                    "success": False,
                    "error": last_err or "Could not extract audio or match an original song for this link.",
                }
    else:
        # Mode is "same" (exact audio duration)
        if not stream_url:
            return {
                "success": False,
                "error": last_err or "Could not extract playable audio stream from this link.",
            }
        final_track = {
            "video_id": chosen_video_id,
            "title": clean_title,
            "track_name": clean_title,
            "artist": artist,
            "movie": movie,
            "language": language,
            "thumbnail": thumbnail,
            "album_art": thumbnail,
            "duration": duration,
            "platform": platform,
            "source_url": clean_url,
            "mode": "same",
            "matched_original": False,
            "is_extracted": True,
        }

    # === STEP 3: CACHE STREAM URL AND SONG METADATA ===
    try:
        if stream_url:
            if final_track.get("is_extracted"):
                cache_ids = [final_track["video_id"], extraction_id]
            else:
                # Never overwrite a matched full song's stream_cache with the short source clip URL
                cache_ids = [extraction_id]
            await _cache_extracted_stream(
                cache_ids=cache_ids,
                stream_data=stream_data,
                source_url=clean_url,
                title=clean_title,
                artist=artist,
                duration=duration,
            )

        if db is not None:
            await db.song_cache.update_one(
                {"_id": final_track["video_id"]},
                {"$set": {**final_track, "cached_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
    except Exception as e:
        logger.debug(f"Stream/song cache save error: {e}")

    # === STEP 4: PERSIST EXTRACTION HISTORY (authenticated users only) ===
    if user_id:
        await save_extraction_history(user_id, clean_url, final_track, mode)

    return {
        "success": True,
        "track": final_track,
        "mode": mode,
        "platform": platform,
    }


def _is_unexpired_cache(doc: Optional[dict]) -> bool:
    """Return True if a stream cache entry contains a URL and has not expired."""
    if not doc or not doc.get("stream_url"):
        return False
    exp = doc.get("expires_at")
    if isinstance(exp, datetime):
        exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
        return exp_utc > datetime.now(timezone.utc)
    return True


async def resolve_extracted_stream(
    extraction_id: str,
    force_refresh: bool = False,
) -> Optional[dict]:
    """
    Resolve a fresh or cached stream dict for an extracted track ID (YouTube ID or ext_<hash>).
    Automatically refreshes expired or upstream-rejected (403) URLs using YouTube services or source_url.
    """
    db = database.db
    source_url: Optional[str] = None
    cached_title = "Extracted Audio"
    cached_artist = ""
    cached_duration = 0

    if not force_refresh:
        l1_hit = stream_l1_cache.get(extraction_id)
        if _is_unexpired_cache(l1_hit):
            return {
                "url": l1_hit["stream_url"],
                "format": l1_hit.get("format") or "",
                "ext": l1_hit.get("ext") or "mp4",
                "acodec": l1_hit.get("acodec") or "",
                "abr": int(l1_hit.get("abr") or 0),
                "asr": int(l1_hit.get("asr") or 0),
                "codec_family": l1_hit.get("codec_family") or "aac",
                "filesize": l1_hit.get("filesize") or l1_hit.get("content_length"),
                "http_headers": l1_hit.get("http_headers") or {},
                "source_url": l1_hit.get("source_url") or "",
            }
        elif isinstance(l1_hit, dict):
            source_url = l1_hit.get("source_url") or source_url
            cached_title = l1_hit.get("title") or cached_title
            cached_artist = l1_hit.get("artist") or cached_artist
            cached_duration = int(l1_hit.get("duration") or 0)
    else:
        existing_l1 = stream_l1_cache.get(extraction_id)
        if isinstance(existing_l1, dict):
            source_url = existing_l1.get("source_url") or source_url
            cached_title = existing_l1.get("title") or cached_title
            cached_artist = existing_l1.get("artist") or cached_artist
            cached_duration = int(existing_l1.get("duration") or 0)
        stream_l1_cache.delete(extraction_id)

    if db is not None:
        cached = await db.stream_cache.find_one({"_id": extraction_id})
        if cached:
            source_url = cached.get("source_url") or source_url
            cached_title = cached.get("title") or cached_title
            cached_artist = cached.get("artist") or cached_artist
            cached_duration = int(cached.get("duration") or cached_duration or 0)
            if not force_refresh and _is_unexpired_cache(cached):
                exp = cached.get("expires_at")
                now = datetime.now(timezone.utc)
                ttl_secs = 1800.0
                if isinstance(exp, datetime):
                    exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
                    ttl_secs = max(60.0, min(1800.0, (exp_utc - now).total_seconds()))
                stream_l1_cache.set(extraction_id, dict(cached), ttl=ttl_secs)
                return {
                    "url": cached["stream_url"],
                    "format": cached.get("format") or "",
                    "ext": cached.get("ext") or "mp4",
                    "acodec": cached.get("acodec") or "",
                    "abr": int(cached.get("abr") or 0),
                    "asr": int(cached.get("asr") or 0),
                    "codec_family": cached.get("codec_family") or "aac",
                    "filesize": cached.get("filesize") or cached.get("content_length"),
                    "http_headers": cached.get("http_headers") or {},
                    "source_url": source_url or "",
                }

    # YouTube IDs (11 chars, not ext_*) can refresh directly via YouTube stream service
    if not extraction_id.startswith("ext_") and _YOUTUBE_ID_RE.match(extraction_id):
        yt_stream = await get_cached_stream_info(extraction_id, force_refresh=force_refresh, codec="auto")
        if yt_stream and yt_stream.get("url"):
            await _cache_extracted_stream(
                cache_ids=[extraction_id],
                stream_data=yt_stream,
                source_url=source_url or f"https://www.youtube.com/watch?v={extraction_id}",
                title=yt_stream.get("title") or cached_title,
                artist=cached_artist,
                duration=int(yt_stream.get("duration") or cached_duration or 0),
            )
            return {**yt_stream, "source_url": source_url or ""}

    # Non-YouTube ext_* entries: locate source_url from link_history if stream_cache was evicted
    if not source_url and db is not None:
        hist = await db.link_history.find_one(
            {"track.video_id": extraction_id},
            {"url": 1, "title": 1, "artist": 1, "duration": 1},
            sort=[("extracted_at", -1)],
        )
        if hist:
            source_url = hist.get("url")
            cached_title = hist.get("title") or cached_title
            cached_artist = hist.get("artist") or cached_artist
            cached_duration = int(hist.get("duration") or cached_duration or 0)

    if not source_url:
        return None

    try:
        clean_source = validate_public_http_url(source_url)
    except ValueError:
        return None

    yt_id = _extract_youtube_id(clean_source)
    fresh_stream: dict = {}
    if yt_id:
        _, yt_res, _ = await _extract_youtube_bundled(clean_source, yt_id)
        if yt_res and yt_res.get("url"):
            fresh_stream = yt_res
    else:
        loop = asyncio.get_running_loop()
        try:
            info, _ = await asyncio.wait_for(
                loop.run_in_executor(_ytdlp_executor, _run_ytdlp_with_fallbacks_sync, clean_source, None),
                timeout=20.0,
            )
            if info:
                _, picked = _pick_extract_stream(info)
                if picked:
                    fresh_stream = picked
        except Exception as e:
            logger.debug(f"Extracted stream refresh failed for {extraction_id}: {e}")

    if not fresh_stream or not fresh_stream.get("url"):
        return None

    await _cache_extracted_stream(
        cache_ids=[extraction_id],
        stream_data=fresh_stream,
        source_url=clean_source,
        title=cached_title,
        artist=cached_artist,
        duration=cached_duration,
    )
    return {**fresh_stream, "source_url": clean_source}


async def save_extraction_history(
    user_id: Optional[str],
    url: str,
    track: dict,
    mode: str
) -> None:
    """Save extraction to user history in MongoDB, updating in place instead of creating duplicates."""
    db = database.db
    if db is None:
        return

    try:
        canon_url = _canonicalize_extract_url(url)
        track_vid = str(track.get("video_id") or "").strip()
        duration = int(track.get("duration") or 0)
        entry = {
            "url": url,
            "canonical_url": canon_url,
            "title": track.get("title") or "Extracted Audio",
            "artist": track.get("artist") or "",
            "movie": track.get("movie") or "",
            "language": track.get("language") or "",
            "thumbnail": track.get("thumbnail") or "",
            "duration": duration,
            "platform": track.get("platform") or "Web Link",
            "mode": mode,
            "track": track,
            "extracted_at": datetime.now(timezone.utc),
        }

        or_clauses: List[dict] = [
            {"canonical_url": canon_url, "duration": duration},
            {"url": url, "duration": duration},
        ]
        if track_vid:
            or_clauses.append({"track.video_id": track_vid, "duration": duration})

        scope_filter = {"user_id": user_id} if user_id else {"session_id": "guest"}
        if user_id:
            entry["user_id"] = user_id
        else:
            entry["session_id"] = "guest"

        existing = await db.link_history.find(
            {**scope_filter, "$or": or_clauses},
            {"_id": 1},
        ).sort("extracted_at", -1).to_list(20)

        if existing:
            keep_id = existing[0]["_id"]
            await db.link_history.update_one({"_id": keep_id}, {"$set": entry})
            dup_ids = [doc["_id"] for doc in existing[1:]]
            if dup_ids:
                await db.link_history.delete_many({"_id": {"$in": dup_ids}})
        else:
            await db.link_history.insert_one(entry)
    except Exception as e:
        logger.debug(f"Failed to save link history: {e}")


async def get_extraction_history(
    user_id: Optional[str] = None,
    limit: int = 20,
    projection: Optional[dict] = None,
) -> List[dict]:
    """Retrieve deduplicated extraction history for an authenticated user."""
    db = database.db
    if db is None or not user_id:
        return []

    try:
        query = {"user_id": user_id}
        fetch_limit = min(max(limit * 3, limit), 200)
        cursor = db.link_history.find(query, projection).sort("extracted_at", -1).limit(fetch_limit)
        items = await cursor.to_list(fetch_limit)

        result = []
        seen_vid_dur = set()
        seen_url_dur = set()
        for item in items:
            track = item.get("track")
            if isinstance(track, dict):
                # Omit any large format metadata or raw payloads from history listing
                track = {k: v for k, v in track.items() if k not in ("formats", "raw_info", "thumbnails")}
            dur = int(item.get("duration") or (track.get("duration") if isinstance(track, dict) else 0) or 0)
            vid = str(track.get("video_id") or "").strip() if isinstance(track, dict) else ""
            canon = item.get("canonical_url") or _canonicalize_extract_url(item.get("url") or "")

            vid_key = (vid, dur) if (vid and not vid.startswith(("http://", "https://"))) else None
            url_key = (canon, dur) if canon else None
            if (vid_key and vid_key in seen_vid_dur) or (url_key and url_key in seen_url_dur):
                continue
            if vid_key:
                seen_vid_dur.add(vid_key)
            if url_key:
                seen_url_dur.add(url_key)

            result.append({
                "id": str(item.get("_id")),
                "url": item.get("url"),
                "title": item.get("title"),
                "artist": item.get("artist"),
                "movie": item.get("movie"),
                "language": item.get("language"),
                "thumbnail": item.get("thumbnail"),
                "duration": dur,
                "platform": item.get("platform", "Web Link"),
                "mode": item.get("mode", "same"),
                "track": track,
                "extracted_at": item.get("extracted_at").isoformat() if item.get("extracted_at") else "",
            })
            if len(result) >= limit:
                break
        return result
    except Exception as e:
        logger.debug(f"Failed to get link history: {e}")
        return []


async def delete_extraction_history(
    item_id: str,
    user_id: Optional[str] = None
) -> bool:
    """Delete a single extraction history item owned by user_id."""
    from bson import ObjectId
    db = database.db
    if db is None or not user_id or not ObjectId.is_valid(item_id):
        return False

    try:
        query = {"_id": ObjectId(item_id), "user_id": user_id}
        res = await db.link_history.delete_one(query)
        return res.deleted_count > 0
    except Exception as e:
        logger.debug(f"Failed to delete history item: {e}")
        return False


async def clear_extraction_history(
    user_id: Optional[str] = None
) -> bool:
    """Clear all extraction history for an authenticated user."""
    db = database.db
    if db is None or not user_id:
        return False

    try:
        await db.link_history.delete_many({"user_id": user_id})
        return True
    except Exception as e:
        logger.debug(f"Failed to clear history: {e}")
        return False
