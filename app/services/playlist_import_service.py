"""
Wave - Playlist Import Service
==============================
Parses public playlist/album URLs (YouTube, YouTube Music, Spotify, Apple Music,
SoundCloud, and other yt-dlp-supported playlists), resolves tracks to playable
Wave tracks, and persists a new playlist in MongoDB.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import yt_dlp

from app.services.http_client import get_http_client
from app.services.youtube_service import (
    _base_ytdlp_js_opts,
    _extract_track_from_ytmusic,
    _get_ytmusic,
    _parse_duration_str,
    _parse_track_metadata,
)
from app.utils.db import to_object_id
from app.utils.security import validate_public_http_url
from app.utils.serializers import clean_spotify_title

logger = logging.getLogger(__name__)

_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_SPOTIFY_URL_RE = re.compile(
    r"open\.spotify\.com/(?:intl-[a-z-]+/)?(playlist|album)/([A-Za-z0-9]+)",
    re.IGNORECASE,
)
_APPLE_MUSIC_URL_RE = re.compile(
    r"music\.apple\.com/(?:[a-z]{2}/)?(playlist|album)/[^/?#]+/([^/?#]+)",
    re.IGNORECASE,
)

MAX_DIRECT_IMPORT_TRACKS = 200
MAX_RESOLVED_IMPORT_TRACKS = 100
_RESOLVE_CONCURRENCY = 4


class PlaylistImportError(Exception):
    """Domain error raised when a playlist link cannot be imported."""

    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _normalize_import_url(raw_url: str) -> str:
    """Validate and normalize a public HTTP(S) playlist URL against SSRF."""
    candidate = (raw_url or "").strip()
    if not candidate:
        raise PlaylistImportError("Please enter a playlist link", status_code=400)

    # Allow domain-only paste like "open.spotify.com/playlist/..." without breaking scheme checks
    if "://" not in candidate and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", candidate):
        candidate = f"https://{candidate}"

    try:
        return validate_public_http_url(candidate)
    except ValueError as exc:
        raise PlaylistImportError(str(exc), status_code=400) from exc


def _impersonate_opts() -> dict:
    """Return curl_cffi Chrome TLS impersonation options for yt-dlp when available."""
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        return {"impersonate": ImpersonateTarget.from_str("chrome")}
    except Exception:
        return {}


def _extract_yt_list_id(url: str) -> Optional[str]:
    """Extract YouTube / YouTube Music playlist or album browse ID from URL."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if host not in ("youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"):
            return None
        qs = parse_qs(parsed.query)
        list_id = (qs.get("list") or [None])[0]
        if list_id:
            return list_id.strip()
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "browse":
            bid = parts[1].strip()
            if bid.startswith("VL"):
                return bid[2:]
            return bid
    except Exception:
        pass
    return None


def _pick_best_thumbnail(thumbs: Any, fallback_vid: str = "") -> str:
    """Pick the highest-resolution usable square/cover thumbnail URL."""
    if isinstance(thumbs, list) and thumbs:
        for item in reversed(thumbs):
            if isinstance(item, dict) and item.get("url"):
                u = str(item["url"]).strip()
                if u.startswith(("http://", "https://")):
                    return re.sub(r"=w\d+-h\d+[^&]*", "=w544-h544-l90-rj", u)
    elif isinstance(thumbs, dict) and thumbs.get("url"):
        u = str(thumbs["url"]).strip()
        if u.startswith(("http://", "https://")):
            return u
    if fallback_vid and _YOUTUBE_ID_RE.match(fallback_vid):
        return f"https://i.ytimg.com/vi/{fallback_vid}/hqdefault.jpg"
    return ""


def _fetch_ytmusic_playlist_sync(list_id: str) -> Tuple[str, str, List[dict]]:
    """Fetch a YouTube Music playlist or album synchronously via ytmusicapi."""
    yt = _get_ytmusic()
    if yt is None or not list_id:
        return "", "", []

    tracks: List[dict] = []
    title = ""
    cover_url = ""

    try:
        if list_id.startswith("MPREb_"):
            data = yt.get_album(list_id) or {}
            title = (data.get("title") or "").strip()
            cover_url = _pick_best_thumbnail(data.get("thumbnails"))
            album_artists = ", ".join(
                a.get("name", "").strip()
                for a in (data.get("artists") or [])
                if isinstance(a, dict) and a.get("name")
            )
            for item in (data.get("tracks") or [])[:MAX_DIRECT_IMPORT_TRACKS]:
                if not isinstance(item, dict):
                    continue
                vid = (item.get("videoId") or "").strip()
                if not _YOUTUBE_ID_RE.match(vid):
                    continue
                t_artists = ", ".join(
                    a.get("name", "").strip()
                    for a in (item.get("artists") or [])
                    if isinstance(a, dict) and a.get("name")
                ) or album_artists
                dur = int(item.get("duration_seconds") or 0) or _parse_duration_str(item.get("duration"))
                raw_t = (item.get("title") or "").strip()
                if not raw_t:
                    continue
                tracks.append({
                    "video_id": vid,
                    "title": clean_spotify_title(raw_t),
                    "artist": t_artists,
                    "duration": dur,
                    "thumbnail": cover_url or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                })
            return title, cover_url, tracks

        data = yt.get_playlist(list_id, limit=MAX_DIRECT_IMPORT_TRACKS) or {}
        title = (data.get("title") or "").strip()
        cover_url = _pick_best_thumbnail(data.get("thumbnails"))
        for item in (data.get("tracks") or [])[:MAX_DIRECT_IMPORT_TRACKS]:
            if not isinstance(item, dict):
                continue
            if item.get("isAvailable") is False:
                continue
            normalized = _extract_track_from_ytmusic(item, source="ytmusic_import")
            if not normalized:
                continue
            vid = (normalized.get("video_id") or "").strip()
            if not _YOUTUBE_ID_RE.match(vid):
                continue
            tracks.append({
                "video_id": vid,
                "title": normalized.get("title") or "Song",
                "artist": normalized.get("artist") or "",
                "duration": int(normalized.get("duration") or 0),
                "thumbnail": normalized.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            })
        return title, cover_url, tracks
    except Exception as exc:
        logger.debug(f"YTMusic playlist lookup failed for {list_id}: {exc}")
        return "", "", []


def _extract_playlist_ytdlp_sync(url: str) -> Tuple[str, str, List[dict], List[dict]]:
    """
    Fallback flat playlist extraction via yt-dlp.
    Returns (title, cover_url, direct_tracks, unresolved_tracks).
    """
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": False,
        "extract_flat": "in_playlist",
        "playlistend": MAX_DIRECT_IMPORT_TRACKS,
        "ignoreerrors": True,
        "no_color": True,
        "socket_timeout": 12,
        "retries": 1,
        "extractor_retries": 1,
    }
    opts.update(_base_ytdlp_js_opts())
    opts.update(_impersonate_opts())

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if not isinstance(info, dict):
        return "", "", [], []

    entries = info.get("entries")
    if entries is None:
        return "", "", [], []

    entries_list = [e for e in list(entries) if isinstance(e, dict)][:MAX_DIRECT_IMPORT_TRACKS]
    title = (info.get("title") or "").strip()
    cover_url = _pick_best_thumbnail(info.get("thumbnails")) or (
        str(info.get("thumbnail") or "").strip()
        if str(info.get("thumbnail") or "").startswith(("http://", "https://"))
        else ""
    )

    direct_tracks: List[dict] = []
    unresolved_tracks: List[dict] = []

    for entry in entries_list:
        raw_id = str(entry.get("id") or "").strip()
        raw_url = str(entry.get("url") or "").strip()
        raw_title = str(entry.get("title") or "").strip()
        if not raw_title or raw_title in ("[Deleted video]", "[Private video]", "[Unavailable video]"):
            continue

        uploader = str(entry.get("uploader") or entry.get("channel") or entry.get("artist") or "").strip()
        duration = int(entry.get("duration") or 0)

        vid: Optional[str] = None
        if _YOUTUBE_ID_RE.match(raw_id):
            vid = raw_id
        elif "youtube.com" in raw_url or "youtu.be" in raw_url:
            m = re.search(r"(?:v=|/)([0-9A-Za-z_-]{11})", raw_url)
            if m:
                vid = m.group(1)

        if vid:
            meta = _parse_track_metadata(raw_title, uploader)
            thumb = _pick_best_thumbnail(entry.get("thumbnails"), fallback_vid=vid)
            direct_tracks.append({
                "video_id": vid,
                "title": meta.get("title") or clean_spotify_title(raw_title),
                "artist": meta.get("artist") or uploader,
                "duration": duration,
                "thumbnail": thumb,
            })
        else:
            thumb = _pick_best_thumbnail(entry.get("thumbnails"))
            unresolved_tracks.append({
                "title": clean_spotify_title(raw_title),
                "artist": uploader,
                "duration": duration,
                "thumbnail": thumb,
            })

    return title, cover_url, direct_tracks, unresolved_tracks


async def _fetch_spotify_playlist(kind: str, spotify_id: str) -> Tuple[str, str, List[dict]]:
    """Fetch track list and metadata from a public Spotify playlist or album."""
    client = get_http_client()
    embed_url = f"https://open.spotify.com/embed/{kind.lower()}/{spotify_id}"
    resp = await client.get(
        embed_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    if resp.status_code >= 400:
        raise PlaylistImportError(
            "Could not access this Spotify playlist. Make sure the playlist is public.",
            status_code=422,
        )

    match = re.search(
        r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        resp.text,
        re.DOTALL,
    )
    if not match:
        raise PlaylistImportError(
            "Could not parse Spotify playlist tracks. Make sure the link is a public playlist or album.",
            status_code=422,
        )

    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise PlaylistImportError("Failed to read Spotify playlist metadata", status_code=422) from exc

    entity = (
        payload.get("props", {})
        .get("pageProps", {})
        .get("state", {})
        .get("data", {})
        .get("entity", {})
    )
    if not isinstance(entity, dict):
        return "", "", []

    title = str(entity.get("name") or entity.get("title") or "").strip()
    cover_sources = (entity.get("coverArt") or {}).get("sources") or []
    cover_url = ""
    if isinstance(cover_sources, list) and cover_sources:
        best = max(
            (s for s in cover_sources if isinstance(s, dict) and s.get("url")),
            key=lambda s: int(s.get("width") or 0),
            default=None,
        )
        if best:
            cover_url = str(best["url"]).strip()

    tracks: List[dict] = []
    for item in (entity.get("trackList") or [])[:MAX_RESOLVED_IMPORT_TRACKS]:
        if not isinstance(item, dict):
            continue
        t_title = str(item.get("title") or "").strip()
        if not t_title:
            continue
        raw_artists = str(item.get("subtitle") or "").replace("\xa0", " ").strip()
        duration_ms = int(item.get("duration") or 0)
        tracks.append({
            "title": t_title,
            "artist": raw_artists,
            "duration": max(0, round(duration_ms / 1000)) if duration_ms else 0,
            "thumbnail": cover_url,
        })

    return title, cover_url, tracks


def _format_apple_artwork(artwork_obj: Any) -> str:
    """Format an Apple Music serialized artwork template into a 600x600 HTTPS image URL."""
    if not isinstance(artwork_obj, dict):
        return ""
    template = str(artwork_obj.get("url") or "").strip()
    if not template:
        return ""
    url = (
        template.replace("{w}", "600")
        .replace("{h}", "600")
        .replace("{c}", "cc")
        .replace("{f}", "jpg")
    )
    return url if url.startswith(("http://", "https://")) else ""


async def _fetch_apple_music_playlist(url: str, kind: str, apple_id: str) -> Tuple[str, str, List[dict]]:
    """Fetch track list and metadata from a public Apple Music playlist or album."""
    client = get_http_client()
    resp = await client.get(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        },
    )

    title = ""
    cover_url = ""
    tracks: List[dict] = []

    if resp.status_code < 400:
        match = re.search(
            r'<script[^>]*id=["\']serialized-server-data["\'][^>]*>(.*?)</script>',
            resp.text,
            re.DOTALL,
        )
        if match:
            try:
                raw_json = json.loads(match.group(1))
                data_list = raw_json.get("data", []) if isinstance(raw_json, dict) else raw_json
                if isinstance(data_list, list) and data_list:
                    sections = (data_list[0].get("data") or {}).get("sections") or []
                    for sec in sections:
                        if not isinstance(sec, dict):
                            continue
                        sec_kind = sec.get("itemKind") or ""
                        items = sec.get("items") or []
                        if sec_kind == "containerDetailHeaderLockup" and items:
                            hdr = items[0]
                            title = str(hdr.get("title") or "").strip() or title
                            cover_url = _format_apple_artwork(hdr.get("artwork")) or cover_url
                        elif sec_kind in ("trackLockup", "songLockup", "musicTrackLockup"):
                            for item in items:
                                if not isinstance(item, dict):
                                    continue
                                t_title = str(item.get("title") or "").strip()
                                if not t_title:
                                    continue
                                artist = str(item.get("artistName") or "").strip()
                                if not artist:
                                    sub_links = item.get("subtitleLinks") or []
                                    artist = ", ".join(
                                        sl.get("title", "").strip()
                                        for sl in sub_links
                                        if isinstance(sl, dict) and sl.get("title")
                                    )
                                dur_ms = int(item.get("duration") or 0)
                                t_art = _format_apple_artwork(item.get("artwork")) or cover_url
                                tracks.append({
                                    "title": t_title,
                                    "artist": artist,
                                    "duration": max(0, round(dur_ms / 1000)) if dur_ms else 0,
                                    "thumbnail": t_art,
                                })
                                if len(tracks) >= MAX_RESOLVED_IMPORT_TRACKS:
                                    break
            except Exception as exc:
                logger.debug(f"Apple Music serialized data parse error: {exc}")

    # Fallback for Apple Music albums via official iTunes lookup API
    if not tracks and kind.lower() == "album" and apple_id.isdigit():
        try:
            it_resp = await client.get(
                "https://itunes.apple.com/lookup",
                params={"id": apple_id, "entity": "song", "limit": MAX_RESOLVED_IMPORT_TRACKS},
            )
            if it_resp.status_code == 200:
                results = (it_resp.json() or {}).get("results") or []
                for row in results:
                    if not isinstance(row, dict):
                        continue
                    if row.get("wrapperType") == "collection":
                        title = title or str(row.get("collectionName") or "").strip()
                        art = str(row.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
                        if art:
                            cover_url = cover_url or art
                    elif row.get("wrapperType") == "track" and row.get("trackName"):
                        dur_ms = int(row.get("trackTimeMillis") or 0)
                        art = str(row.get("artworkUrl100") or "").replace("100x100bb", "600x600bb") or cover_url
                        tracks.append({
                            "title": str(row.get("trackName")).strip(),
                            "artist": str(row.get("artistName") or "").strip(),
                            "duration": max(0, round(dur_ms / 1000)) if dur_ms else 0,
                            "thumbnail": art,
                        })
        except Exception as exc:
            logger.debug(f"iTunes lookup fallback failed for {apple_id}: {exc}")

    return title, cover_url, tracks[:MAX_RESOLVED_IMPORT_TRACKS]


def _normalize_match_text(text: str) -> str:
    """Normalize track/artist text for fuzzy resolution scoring."""
    s = (text or "").lower()
    s = re.sub(r"\((?:feat|ft)\.?\s+[^)]+\)", " ", s)
    s = re.sub(r"\[[^\]]+\]", " ", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _score_yt_candidate(cand: dict, target_title: str, target_artist: str, target_dur: int) -> float:
    """Score a YouTube Music search candidate against imported track metadata."""
    c_title = _normalize_match_text(cand.get("title") or "")
    t_title = _normalize_match_text(target_title)
    c_artist = _normalize_match_text(cand.get("artist") or "")
    t_artist = _normalize_match_text(target_artist)

    score = 0.0
    if t_title and c_title:
        if c_title == t_title:
            score += 60.0
        elif t_title in c_title or c_title in t_title:
            score += 40.0
        else:
            t_words = set(t_title.split())
            c_words = set(c_title.split())
            if t_words and c_words:
                overlap = len(t_words & c_words) / max(len(t_words), 1)
                score += overlap * 35.0

    if t_artist and c_artist:
        t_parts = [p.strip() for p in re.split(r"[,&]", target_artist.lower()) if p.strip()]
        if any(p in c_artist or _normalize_match_text(p) in c_artist for p in t_parts):
            score += 25.0
        else:
            a_words = set(t_artist.split())
            ca_words = set(c_artist.split())
            if a_words and ca_words:
                score += (len(a_words & ca_words) / max(len(a_words), 1)) * 15.0

    c_dur = int(cand.get("duration") or 0)
    if target_dur > 0 and c_dur > 0:
        diff = abs(c_dur - target_dur)
        if diff <= 5:
            score += 20.0
        elif diff <= 15:
            score += 12.0
        elif diff > 90:
            score -= 20.0

    # Penalize unrequested remixes/covers/karaoke
    for tag in ("remix", "karaoke", "instrumental", "slowed", "reverb", "8d audio", "cover"):
        if tag in c_title and tag not in t_title:
            score -= 25.0

    if cand.get("is_art_track"):
        score += 8.0

    return score


def _resolve_track_to_youtube_sync(seed: dict) -> Optional[dict]:
    """Resolve an external track (title, artist, duration) to a playable Wave YouTube track."""
    title = str(seed.get("title") or "").strip()
    artist = str(seed.get("artist") or "").strip()
    target_dur = int(seed.get("duration") or 0)
    fallback_thumb = str(seed.get("thumbnail") or "").strip()

    if not title:
        return None

    clean_title = clean_spotify_title(title)
    primary_artist = re.split(r"[,&]", artist)[0].strip() if artist else ""
    query = f"{clean_title} {primary_artist}".strip() if primary_artist else clean_title

    yt = _get_ytmusic()
    if yt is None:
        return None

    candidates: List[dict] = []
    for search_filter in ("songs", "videos"):
        try:
            raw_items = yt.search(query, filter=search_filter, limit=5) or []
            for item in raw_items:
                norm = _extract_track_from_ytmusic(item, query=query, source="playlist_import")
                if norm and _YOUTUBE_ID_RE.match(norm.get("video_id") or ""):
                    candidates.append(norm)
            if candidates:
                break
        except Exception as exc:
            logger.debug(f"YTMusic resolve ({search_filter}) failed for '{query}': {exc}")

    if not candidates:
        return None

    best = max(
        candidates,
        key=lambda c: _score_yt_candidate(c, title, artist, target_dur),
    )

    thumb = best.get("thumbnail") or fallback_thumb or f"https://i.ytimg.com/vi/{best['video_id']}/hqdefault.jpg"
    return {
        "video_id": best["video_id"],
        "title": title,
        "artist": artist or best.get("artist") or "",
        "duration": int(best.get("duration") or target_dur or 0),
        "thumbnail": thumb,
    }


async def _resolve_tracks_batch(seeds: List[dict]) -> List[dict]:
    """Resolve a list of external track seeds concurrently with bounded parallelism."""
    if not seeds:
        return []
    sem = asyncio.Semaphore(_RESOLVE_CONCURRENCY)

    async def _worker(seed: dict) -> Optional[dict]:
        async with sem:
            return await asyncio.to_thread(_resolve_track_to_youtube_sync, seed)

    results = await asyncio.gather(*(_worker(s) for s in seeds), return_exceptions=True)
    resolved: List[dict] = []
    for item in results:
        if isinstance(item, dict) and item.get("video_id"):
            resolved.append(item)
    return resolved


def _dedupe_tracks(tracks: List[dict]) -> List[dict]:
    """Deduplicate tracks by video_id while preserving order."""
    seen: set[str] = set()
    unique: List[dict] = []
    for t in tracks:
        vid = str(t.get("video_id") or "").strip()
        if not vid or vid in seen:
            continue
        seen.add(vid)
        unique.append(t)
    return unique


async def import_playlist_from_url(
    *,
    url: str,
    custom_name: Optional[str],
    user_id: str,
    db: Any,
) -> Dict[str, Any]:
    """
    Import all songs from a public playlist link and create a new Wave playlist.
    """
    if db is None:
        raise PlaylistImportError("Database service unavailable", status_code=503)

    user_oid = to_object_id(user_id, "User")
    clean_url = _normalize_import_url(url)

    source_platform = "web"
    platform_label = "Web"
    source_title = ""
    source_cover = ""
    direct_tracks: List[dict] = []
    unresolved_tracks: List[dict] = []

    spotify_match = _SPOTIFY_URL_RE.search(clean_url)
    apple_match = _APPLE_MUSIC_URL_RE.search(clean_url)
    yt_list_id = _extract_yt_list_id(clean_url)

    if spotify_match:
        source_platform = "spotify"
        platform_label = "Spotify"
        sp_kind, sp_id = spotify_match.group(1), spotify_match.group(2)
        source_title, source_cover, unresolved_tracks = await _fetch_spotify_playlist(sp_kind, sp_id)
    elif apple_match:
        source_platform = "apple_music"
        platform_label = "Apple Music"
        am_kind, am_id = apple_match.group(1), apple_match.group(2)
        source_title, source_cover, unresolved_tracks = await _fetch_apple_music_playlist(clean_url, am_kind, am_id)
    elif yt_list_id:
        source_platform = "youtube"
        platform_label = "YouTube"
        source_title, source_cover, direct_tracks = await asyncio.to_thread(
            _fetch_ytmusic_playlist_sync, yt_list_id
        )
        if not direct_tracks:
            try:
                fb_title, fb_cover, direct_tracks, unresolved_tracks = await asyncio.to_thread(
                    _extract_playlist_ytdlp_sync, clean_url
                )
                source_title = source_title or fb_title
                source_cover = source_cover or fb_cover
            except Exception as exc:
                logger.warning(f"yt-dlp YouTube playlist fallback failed for {clean_url}: {exc}")
    else:
        parsed_host = (urlparse(clean_url).hostname or "").lower()
        if "soundcloud.com" in parsed_host:
            source_platform = "soundcloud"
            platform_label = "SoundCloud"
        try:
            source_title, source_cover, direct_tracks, unresolved_tracks = await asyncio.to_thread(
                _extract_playlist_ytdlp_sync, clean_url
            )
        except Exception as exc:
            logger.warning(f"yt-dlp playlist extraction failed for {clean_url}: {exc}")
            raise PlaylistImportError(
                "Could not extract songs from this playlist link. Make sure the link is a public playlist.",
                status_code=422,
            ) from exc

    total_found = len(direct_tracks) + len(unresolved_tracks)
    if total_found == 0:
        raise PlaylistImportError(
            "No songs found in this playlist link. Make sure it is a public playlist URL.",
            status_code=422,
        )

    resolved_tracks = await _resolve_tracks_batch(unresolved_tracks)
    merged_tracks = _dedupe_tracks(direct_tracks + resolved_tracks)

    if not merged_tracks:
        raise PlaylistImportError(
            "Could not match any playable songs from this playlist.",
            status_code=422,
        )

    now = datetime.now(timezone.utc)
    playlist_tracks = [
        {
            "video_id": t["video_id"],
            "title": str(t.get("title") or "Song")[:200],
            "artist": str(t.get("artist") or "")[:200],
            "duration": int(t.get("duration") or 0),
            "thumbnail": str(t.get("thumbnail") or ""),
            "added_at": now,
        }
        for t in merged_tracks
    ]

    chosen_name = (custom_name or "").strip()[:100]
    if not chosen_name:
        chosen_name = (source_title or "").strip()[:100] or "Imported Playlist"

    cover_url = source_cover if source_cover.startswith(("http://", "https://")) else ""
    if not cover_url:
        for t in playlist_tracks:
            if t["thumbnail"].startswith(("http://", "https://")):
                cover_url = t["thumbnail"]
                break

    description = f"Imported from {platform_label}"
    doc = {
        "user_id": user_oid,
        "name": chosen_name,
        "description": description,
        "tracks": playlist_tracks,
        "track_count": len(playlist_tracks),
        "cover_url": cover_url,
        "created_at": now,
        "updated_at": now,
    }
    result = await db.playlists.insert_one(doc)
    playlist_id = str(result.inserted_id)
    logger.info(
        f"✅ Imported playlist '{chosen_name}' ({len(playlist_tracks)}/{total_found} songs from {platform_label})"
    )

    return {
        "playlist": {
            "id": playlist_id,
            "name": chosen_name,
            "description": description,
            "track_count": len(playlist_tracks),
            "cover_url": cover_url,
            "created_at": now,
        },
        "source_platform": source_platform,
        "source_title": source_title or chosen_name,
        "imported_count": len(playlist_tracks),
        "total_found": total_found,
        "skipped_count": max(0, total_found - len(playlist_tracks)),
        "tracks": [
            {
                "video_id": t["video_id"],
                "title": t["title"],
                "artist": t["artist"],
                "duration": t["duration"],
                "thumbnail": t["thumbnail"],
            }
            for t in playlist_tracks
        ],
    }
