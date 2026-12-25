"""
Wave - Official Artwork Service
Fetches official, high-resolution square album artwork from official release catalogs
(Apple Music / iTunes, Deezer, and YouTube Music official Art Tracks) to ensure
only professional song covers are displayed, never YouTube video thumbnails.
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from app.database import database
from app.utils.cache import TTLCache
from app.services.http_client import get_http_client
from app.utils.serializers import clean_spotify_title

logger = logging.getLogger(__name__)

# L1 in-memory cache for official artwork (up to 4000 songs, 24-hour TTL)
artwork_l1_cache = TTLCache(maxsize=4000, default_ttl=86400.0)
_artwork_inflight: dict[str, asyncio.Task] = {}

_YT_THUMB_RE = re.compile(
    r"(?:^https?:)?//(?:[^/]*\.)?(?:ytimg\.com|img\.youtube\.com|youtube\.com/vi/|youtu\.be)\b",
    re.IGNORECASE,
)
_GENERIC_TITLE_RE = re.compile(
    r"^(?:playing\.{0,3}|liked\s+(?:song|audio)|unknown(?:\s+(?:song|track|artist))?|song|track)$",
    re.IGNORECASE,
)
_LANG_WORDS_RE = re.compile(
    r"\b(?:telugu|tamil|hindi|malayalam|kannada|punjabi|bengali|marathi|gujarati|english|spanish|korean|japanese|bhojpuri|urdu|odia|assamese)\b",
    re.IGNORECASE,
)
_LABEL_NOISE_RE = re.compile(
    r"\b(?:t-series|aditya\s*music|sony\s*music|saregama|zee\s*music|lahari|think\s*music|tips|eros|yrf|records|music|official|topic|vevo)\b",
    re.IGNORECASE,
)
_NON_OFFICIAL_RESULT_RE = re.compile(
    r"\b(?:karaoke|tribute|ringtone|8-bit|8\s*bit|lullaby|piano\s+cover|guitar\s+cover|instrumental\s+version)\b",
    re.IGNORECASE,
)
_SQUARE_GOOGLE_RE = re.compile(r"googleusercontent\.com|yt3\.ggpht\.com", re.IGNORECASE)


def is_youtube_thumbnail_url(url: Optional[str]) -> bool:
    """Return True if the URL points to a YouTube video thumbnail (ytimg / img.youtube)."""
    if not url or not isinstance(url, str):
        return False
    return bool(_YT_THUMB_RE.search(url.strip()))


def sanitize_artwork_url(url: Optional[str]) -> str:
    """Return the URL only if it is not a YouTube video thumbnail, else empty string."""
    if not url or not isinstance(url, str):
        return ""
    cleaned = url.strip()
    if not cleaned or is_youtube_thumbnail_url(cleaned):
        return ""
    return cleaned


def _norm_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


_SOUNDTRACK_SUFFIX_RE = re.compile(
    r"\s*[\(\[-]\s*(?:original\s+motion\s+picture\s+soundtrack|original\s+soundtrack|motion\s+picture\s+soundtrack|ost|from\s+[\"'].*?[\"']|deluxe|special\s+edition|remastered|telugu|tamil|hindi|kannada|malayalam)\s*[\)\]]?\s*$",
    re.IGNORECASE,
)

_SOUNDTRACK_BOILERPLATE_TOKENS = frozenset({
    "original", "motion", "picture", "soundtrack", "ost", "album", "single",
    "ep", "movie", "film", "from", "telugu", "tamil", "hindi", "kannada",
    "malayalam", "english", "version", "audio", "song", "songs", "official",
    "full", "new", "the", "a", "an", "of", "in", "to", "and",
})

_ARTWORK_CACHE_VERSION = "art_v3"


def _strip_soundtrack_suffix(movie: str) -> str:
    """Remove boilerplate soundtrack tags so cache keys & searches target the real movie name."""
    cleaned = (movie or "").strip()
    for _ in range(3):
        next_cleaned = _SOUNDTRACK_SUFFIX_RE.sub("", cleaned).strip(" -–—|")
        if next_cleaned == cleaned:
            break
        cleaned = next_cleaned
    return cleaned


def _distinctive_movie_tokens(text: str) -> set[str]:
    return {t for t in _norm_tokens(_strip_soundtrack_suffix(text)) if t not in _SOUNDTRACK_BOILERPLATE_TOKENS}


def _parse_subtitle_hint(subtitle: str) -> str:
    """Extract movie/artist context from a 'Movie • Language' or 'Artist • Language' subtitle."""
    if not subtitle:
        return ""
    parts = [p.strip() for p in re.split(r"[•|]", subtitle) if p.strip()]
    useful = [p for p in parts if not _LANG_WORDS_RE.fullmatch(p)]
    return useful[0] if useful else ""


def _score_catalog_candidate(
    cand_title: str,
    cand_artist: str,
    cand_album: str,
    target_title: str,
    target_artist: str,
    target_movie: str,
) -> float:
    score = 0.0
    t_lower = target_title.lower()
    ct_lower = (cand_title or "").lower()
    ca_lower = (cand_artist or "").lower()
    calb_lower = (cand_album or "").lower()

    # Reject karaoke/tribute/ringtone unless the user specifically asked for it
    if _NON_OFFICIAL_RESULT_RE.search(f"{ct_lower} {calb_lower}") and not _NON_OFFICIAL_RESULT_RE.search(t_lower):
        return -100.0

    t_tokens = _norm_tokens(target_title)
    ct_tokens = _norm_tokens(cand_title)
    if t_lower and ct_lower == t_lower:
        score += 50.0
    elif t_tokens and ct_tokens:
        overlap = len(t_tokens & ct_tokens) / max(len(t_tokens), 1)
        score += overlap * 35.0
        if overlap < 0.4:
            score -= 20.0

    if target_movie:
        m_tokens = _distinctive_movie_tokens(target_movie)
        alb_tokens = _distinctive_movie_tokens(cand_album)
        if m_tokens and alb_tokens:
            overlap = len(m_tokens & alb_tokens) / max(len(m_tokens), 1)
            if overlap > 0:
                score += overlap * 30.0
            else:
                # Strongly penalize unrelated movie/webseries covers (e.g. "90s" matching "Awaara")
                score -= 35.0
        elif m_tokens and not alb_tokens:
            score -= 10.0

    if target_artist:
        a_tokens = _norm_tokens(target_artist)
        ca_tokens = _norm_tokens(cand_artist)
        if a_tokens and ca_tokens:
            score += (len(a_tokens & ca_tokens) / max(len(a_tokens), 1)) * 20.0

    return score


async def _query_itunes_artwork(
    queries: list[str],
    clean_t: str,
    clean_a: str,
    clean_m: str,
) -> Optional[str]:
    client = get_http_client()
    for q in queries:
        try:
            resp = await client.get(
                "https://itunes.apple.com/search",
                params={"term": q, "entity": "song", "limit": 5},
                timeout=4.0,
            )
            if resp.status_code != 200:
                continue
            results = resp.json().get("results") or []
            best_url = ""
            best_score = -1.0
            for item in results:
                art_100 = (item.get("artworkUrl100") or "").strip()
                if not art_100:
                    continue
                s = _score_catalog_candidate(
                    item.get("trackName") or "",
                    item.get("artistName") or "",
                    item.get("collectionName") or "",
                    clean_t,
                    clean_a,
                    clean_m,
                )
                if s > best_score:
                    best_score = s
                    best_url = art_100
            if best_url and best_score >= 5.0:
                art_600 = best_url.replace("100x100bb", "600x600bb")
                if art_600.startswith("http://"):
                    art_600 = "https://" + art_600[len("http://"):]
                return art_600
        except Exception as e:
            logger.debug(f"iTunes artwork query error for '{q}': {e}")
    return None


async def _query_deezer_artwork(
    queries: list[str],
    clean_t: str,
    clean_a: str,
    clean_m: str,
) -> Optional[str]:
    client = get_http_client()
    for q in queries:
        try:
            resp = await client.get(
                "https://api.deezer.com/search/track",
                params={"q": q, "limit": 5},
                timeout=3.5,
            )
            if resp.status_code != 200:
                continue
            results = resp.json().get("data") or []
            best_url = ""
            best_score = -1.0
            for item in results:
                album = item.get("album") or {}
                cover = (
                    album.get("cover_xl")
                    or album.get("cover_big")
                    or album.get("cover_medium")
                    or ""
                ).strip()
                if not cover or "default" in cover.lower():
                    continue
                artist_name = (item.get("artist") or {}).get("name") or ""
                s = _score_catalog_candidate(
                    item.get("title") or "",
                    artist_name,
                    album.get("title") or "",
                    clean_t,
                    clean_a,
                    clean_m,
                )
                if s > best_score:
                    best_score = s
                    best_url = cover
            if best_url and best_score >= 5.0:
                if best_url.startswith("http://"):
                    best_url = "https://" + best_url[len("http://"):]
                return best_url
        except Exception as e:
            logger.debug(f"Deezer artwork query error for '{q}': {e}")
    return None


async def _query_ytmusic_square_art(video_id: str) -> Optional[str]:
    """Last-resort official square album art from YouTube Music Art Track (never ytimg)."""
    if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return None
    try:
        from app.services.youtube_service import _get_ytmusic
        yt = _get_ytmusic()
        if yt is None:
            return None

        def _fetch():
            wp = yt.get_watch_playlist(videoId=video_id, limit=1) or {}
            tracks = wp.get("tracks") or []
            if not tracks:
                return ""
            t0 = tracks[0]
            vtype = str(t0.get("videoType") or "").upper()
            if vtype == "MUSIC_VIDEO_TYPE_OMV":
                return ""
            thumbs = t0.get("thumbnail") or t0.get("thumbnails") or []
            if isinstance(thumbs, list) and thumbs:
                for th in reversed(thumbs):
                    if not isinstance(th, dict):
                        continue
                    url = (th.get("url") or "").strip()
                    w = int(th.get("width") or 0)
                    h = int(th.get("height") or 0)
                    if (
                        url
                        and not is_youtube_thumbnail_url(url)
                        and _SQUARE_GOOGLE_RE.search(url)
                        and (w == 0 or h == 0 or abs(w - h) <= 4)
                    ):
                        return re.sub(r"=w\d+-h\d+[^&]*", "=w544-h544-l90-rj", url)
            return ""

        url = await asyncio.wait_for(asyncio.to_thread(_fetch), timeout=3.5)
        return sanitize_artwork_url(url) or None
    except Exception as e:
        logger.debug(f"YTMusic square art lookup skipped for {video_id}: {e}")
        return None


async def _resolve_official_artwork_uncached(
    clean_t: str,
    clean_a: str,
    clean_m: str,
    hint: str,
    video_id: str,
) -> str:
    queries: list[str] = []
    if clean_m:
        queries.append(f"{clean_t} {clean_m}")
    if clean_a and not _LABEL_NOISE_RE.search(clean_a):
        queries.append(f"{clean_t} {clean_a}")
    if hint and hint.lower() not in {clean_m.lower(), clean_a.lower()} and not _LABEL_NOISE_RE.search(hint):
        queries.append(f"{clean_t} {hint}")
    if clean_t not in queries:
        queries.append(clean_t)

    # Deduplicate while preserving order
    seen_q: set[str] = set()
    uniq_queries: list[str] = []
    for q in queries:
        ql = q.strip().lower()
        if ql and ql not in seen_q:
            seen_q.add(ql)
            uniq_queries.append(q.strip())

    # 1. Official Apple Music / iTunes 600x600 artwork
    art = await _query_itunes_artwork(uniq_queries, clean_t, clean_a, clean_m or hint)
    if art:
        return art

    # 2. Official Deezer album cover fallback (great Indian/regional + global catalog coverage)
    art = await _query_deezer_artwork(uniq_queries, clean_t, clean_a, clean_m or hint)
    if art:
        return art

    # 3. Official YouTube Music square Art Track cover (never video thumbnails)
    if video_id:
        art = await _query_ytmusic_square_art(video_id)
        if art:
            return art

    return ""


async def get_official_artwork(
    title: str,
    artist: str = "",
    movie: str = "",
    subtitle: str = "",
    video_id: str = "",
) -> Optional[str]:
    """
    Query official music catalogs for authentic high-res square album artwork.
    Never returns YouTube video thumbnails.
    """
    raw_t = (title or "").strip()
    if not raw_t or _GENERIC_TITLE_RE.match(raw_t):
        return None

    clean_t = clean_spotify_title(raw_t).strip()
    clean_t = re.sub(r"\s*\((?:feat\.?|ft\.?)\s+[^)]+\)", "", clean_t, flags=re.IGNORECASE).strip()
    if not clean_t or _GENERIC_TITLE_RE.match(clean_t):
        return None

    clean_a = (artist or "").strip()
    if clean_a.lower() in ("unknown", "unknown artist", "wave music"):
        clean_a = ""
    clean_m = _strip_soundtrack_suffix((movie or "").strip())
    hint = _strip_soundtrack_suffix(_parse_subtitle_hint(subtitle))
    if not clean_m and hint and hint.lower() != clean_a.lower():
        clean_m = hint

    vid = (video_id or "").strip()
    cache_key = f"{_ARTWORK_CACHE_VERSION}:{clean_t.lower()}|{clean_a.lower()}|{clean_m.lower()}"
    cached = artwork_l1_cache.get(cache_key)
    if cached is not None:
        if cached:
            return cached
        # If cached miss and we now have a video_id, still allow YTMusic square art lookup
        if not vid:
            return None

    # L2 MongoDB cache check (survives restarts/deploys, eliminates cold iTunes/Deezer storms)
    db = database.db
    if db is not None:
        try:
            doc = await db.artwork_cache.find_one({"_id": cache_key})
            if doc:
                cached_at = doc.get("cached_at")
                art_val = sanitize_artwork_url(doc.get("artwork_url") or "")
                now_utc = datetime.now(timezone.utc)
                if isinstance(cached_at, datetime) and cached_at.tzinfo is None:
                    cached_at = cached_at.replace(tzinfo=timezone.utc)
                if art_val and (not isinstance(cached_at, datetime) or cached_at > now_utc - timedelta(days=30)):
                    artwork_l1_cache.set(cache_key, art_val, ttl=86400.0)
                    return art_val
                if not art_val and not vid and isinstance(cached_at, datetime) and cached_at > now_utc - timedelta(hours=6):
                    artwork_l1_cache.set(cache_key, "", ttl=300.0)
                    return None
        except Exception as e:
            logger.debug(f"Artwork L2 cache lookup skipped for '{cache_key}': {e}")

    inflight_key = cache_key if not vid else f"{cache_key}|{vid}"
    task = _artwork_inflight.get(cache_key) or _artwork_inflight.get(inflight_key)
    if task is None:
        task = asyncio.create_task(
            _resolve_official_artwork_uncached(clean_t, clean_a, clean_m, hint, vid)
        )
        _artwork_inflight[cache_key] = task
        if inflight_key != cache_key:
            _artwork_inflight[inflight_key] = task

    try:
        resolved = await task
    finally:
        if _artwork_inflight.get(cache_key) is task:
            _artwork_inflight.pop(cache_key, None)
        if _artwork_inflight.get(inflight_key) is task:
            _artwork_inflight.pop(inflight_key, None)

    if resolved:
        artwork_l1_cache.set(cache_key, resolved, ttl=86400.0)
        if db is not None:
            try:
                await db.artwork_cache.update_one(
                    {"_id": cache_key},
                    {"$set": {"artwork_url": resolved, "cached_at": datetime.now(timezone.utc)}},
                    upsert=True,
                )
            except Exception as e:
                logger.debug(f"Artwork L2 cache write skipped for '{cache_key}': {e}")
        return resolved

    artwork_l1_cache.set(cache_key, "", ttl=300.0)
    if db is not None:
        try:
            await db.artwork_cache.update_one(
                {"_id": cache_key},
                {"$set": {"artwork_url": "", "cached_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
        except Exception:
            pass
    return None
