"""
Wave - Metadata Service
Enrich tracks with album art, artist info from MusicBrainz and Last.fm.
Optimized for instant search response with graceful fallbacks.
"""

import httpx
import asyncio
import html
import logging
import re
from difflib import SequenceMatcher
from typing import Optional, Dict, List

from app.services.http_client import get_http_client
from app.utils.cache import track_lang_l1_cache

logger = logging.getLogger(__name__)

# JioSaavn public search endpoint (returns authoritative `language` field for Indian tracks)
JIOSAAVN_SEARCH_URL = "https://www.jiosaavn.com/api.php"
_JIOSAAVN_HEADERS = {"User-Agent": "Mozilla/5.0"}
_JIOSAAVN_KNOWN_LANGUAGES = {
    "telugu", "tamil", "hindi", "kannada", "malayalam",
    "punjabi", "bengali", "marathi", "gujarati", "bhojpuri", "english",
}


def _clean_lang_match_title(text: str) -> str:
    """Normalize a track title or album name for strict JioSaavn language matching."""
    if not text:
        return ""
    s = html.unescape(str(text))
    s = re.sub(r"\(\s*from\s+[\"']?[^)]*[\"']?\s*\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\[\s*from\s+[\"']?[^\]]*[\"']?\s*\]", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\(\s*(?:feat|ft|with)\.?[^)]*\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\[\s*(?:feat|ft|with)\.?[^\]]*\]", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\(\s*original\s+(?:motion\s+picture\s+)?soundtrack\s*\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\[\s*original\s+(?:motion\s+picture\s+)?soundtrack\s*\]", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\(\s*(?:telugu|tamil|hindi|kannada|malayalam|punjabi|english)\s*\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\[\s*(?:telugu|tamil|hindi|kannada|malayalam|punjabi|english)\s*\]", "", s, flags=re.IGNORECASE)
    s = re.sub(r"[^a-z0-9\s]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def _extract_artist_tokens(artist_str: str) -> set[str]:
    """Split an artist string into normalized comparison tokens."""
    if not artist_str:
        return set()
    decoded = html.unescape(str(artist_str)).lower()
    parts = re.split(r"[,&/|]+|\bfeat\.?\b|\bft\.?\b", decoded)
    return {re.sub(r"\s+", " ", p).strip() for p in parts if len(p.strip()) >= 2}


def _pick_jiosaavn_language(results: list, title: str, artist: str = "", album: str = "") -> str:
    """
    Pick the authoritative language from JioSaavn search results only when the
    title matches strictly and any cross-language ambiguity is resolved by artist/album.
    Returns capitalized language (e.g. 'Kannada', 'Telugu') or '' if uncertain.
    """
    norm_title = _clean_lang_match_title(title)
    if not norm_title or len(norm_title) < 3 or not results:
        return ""

    norm_album = _clean_lang_match_title(album)
    target_artists = _extract_artist_tokens(artist)

    matched: List[tuple[float, str]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        raw_lang = str(item.get("language") or "").strip().lower()
        if raw_lang not in _JIOSAAVN_KNOWN_LANGUAGES:
            continue

        item_title = _clean_lang_match_title(item.get("song") or item.get("title") or "")
        if not item_title:
            continue
        if item_title == norm_title:
            title_score = 1.0
        else:
            ratio = SequenceMatcher(None, item_title, norm_title).ratio()
            if ratio < 0.85:
                continue
            title_score = ratio

        item_artists = _extract_artist_tokens(
            f"{item.get('primary_artists') or ''}, {item.get('singers') or ''}"
        )
        artist_overlap = len(target_artists & item_artists) if (target_artists and item_artists) else 0

        item_album = _clean_lang_match_title(item.get("album") or "")
        album_match = 0.0
        if norm_album and item_album:
            if norm_album == item_album:
                album_match = 2.0
            elif norm_album in item_album or item_album in norm_album:
                album_match = 1.2
            else:
                alb_ratio = SequenceMatcher(None, norm_album, item_album).ratio()
                if alb_ratio >= 0.78:
                    album_match = 1.0

        total_score = title_score * 2.0 + min(artist_overlap, 2) * 1.5 + album_match
        matched.append((total_score, raw_lang))

    if not matched:
        return ""

    matched.sort(key=lambda x: x[0], reverse=True)
    best_score, best_lang = matched[0]

    # If conflicting languages appear among strict title matches, only trust the winner
    # when artist/album clearly distinguishes it from the runner-up.
    distinct_langs = {lang for _, lang in matched}
    if len(distinct_langs) > 1:
        runner_up_other = next((sc for sc, lg in matched if lg != best_lang), 0.0)
        if best_score - runner_up_other < 0.5:
            return ""

    return best_lang.capitalize()


async def resolve_track_language_jiosaavn(
    title: str,
    artist: str = "",
    album: str = "",
    timeout: float = 2.0,
) -> str:
    """
    Resolve authoritative track language via JioSaavn search metadata (cached in L1).
    Distinguishes dubbed regional singles (e.g. Kannada 'Niddayanu Maratidda' from
    'Aravinda Sametha Veera Raghava') that lack language tags on YouTube Music.
    Fails open (returns '') on network errors or ambiguous matches.
    """
    clean_t = _clean_lang_match_title(title)
    if not clean_t or len(clean_t) < 3:
        return ""

    primary_artist = next(iter(sorted(_extract_artist_tokens(artist))), "")
    clean_a = _clean_lang_match_title(album)
    cache_key = f"jslang:{clean_t}|{primary_artist}|{clean_a}"
    cached = track_lang_l1_cache.get(cache_key)
    if cached is not None:
        return str(cached)

    # Prefer title + album (when distinct from title) to catch dubbed soundtrack singles cleanly
    query = clean_t
    if clean_a and clean_a != clean_t and len(clean_a) >= 3:
        query = f"{clean_t} {clean_a[:30]}"
    elif primary_artist:
        query = f"{clean_t} {primary_artist[:25]}"

    try:
        client = get_http_client()
        resp = await client.get(
            JIOSAAVN_SEARCH_URL,
            params={
                "__call": "search.getResults",
                "_format": "json",
                "q": query,
                "n": 5,
            },
            headers=_JIOSAAVN_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return ""
        data = resp.json()
        results = data.get("results") if isinstance(data, dict) else []
        lang = _pick_jiosaavn_language(results, title=title, artist=artist, album=album)
        # Cache confident hits for 7 days; cache misses for 1 hour to avoid repeat calls
        track_lang_l1_cache.set(cache_key, lang, ttl=(86400.0 * 7 if lang else 3600.0))
        return lang
    except Exception as e:
        logger.debug(f"JioSaavn language lookup skipped for '{title}': {e}")
        return ""


async def verify_candidates_language(
    candidates: List[dict],
    target_lang: str,
    max_check: int = 24,
    total_timeout: float = 2.5,
) -> List[dict]:
    """
    Verify top regional candidate tracks against JioSaavn's authoritative language field.
    Drops tracks whose verified language conflicts with target_lang (e.g. Kannada dubbed
    songs appearing inside a Telugu queue). Fails open on timeout/network errors.
    """
    target_low = (target_lang or "").strip().lower()
    if not target_low or not candidates:
        return list(candidates)

    to_check = candidates[:max_check]
    sem = asyncio.Semaphore(6)

    async def _check_one(track: dict) -> str:
        async with sem:
            t_title = str(track.get("title") or track.get("track_name") or "")
            t_artist = str(track.get("artist") or track.get("channel") or "")
            t_album = str(track.get("album") or track.get("movie") or "")
            return await resolve_track_language_jiosaavn(t_title, t_artist, t_album, timeout=1.8)

    tasks = [asyncio.create_task(_check_one(t)) for t in to_check]
    done, pending = await asyncio.wait(tasks, timeout=total_timeout)
    for p in pending:
        p.cancel()

    verified_langs: List[str] = []
    for task in tasks:
        if task in done and not task.cancelled():
            try:
                verified_langs.append(task.result() or "")
            except Exception:
                verified_langs.append("")
        else:
            verified_langs.append("")

    kept: List[dict] = []
    for idx, track in enumerate(candidates):
        if idx < len(verified_langs):
            v_lang = verified_langs[idx]
            if v_lang and v_lang.lower() != target_low:
                logger.debug(
                    f"Dropped cross-language radio track '{track.get('title')}' "
                    f"(verified={v_lang}, target={target_lang})"
                )
                continue
            if v_lang and v_lang.lower() == target_low:
                track = dict(track)
                track["language"] = v_lang
        kept.append(track)

    return kept

# MusicBrainz API (free, no key needed, rate limit: 1 req/sec)
MUSICBRAINZ_BASE = "https://musicbrainz.org/ws/2"
MUSICBRAINZ_HEADERS = {
    "User-Agent": "Wave/1.0.0 (personal music app)",
    "Accept": "application/json",
}

# Cover Art Archive (free, no key)
COVERART_BASE = "https://coverartarchive.org"

# Rate limiting for MusicBrainz (1 request per second)
_last_mb_request = 0


async def _rate_limit_mb():
    """Ensure we don't exceed MusicBrainz rate limit."""
    global _last_mb_request
    import time
    now = time.time()
    elapsed = now - _last_mb_request
    if elapsed < 1.1:
        await asyncio.sleep(1.1 - elapsed)
    _last_mb_request = time.time()


async def search_musicbrainz(
    track_name: str,
    artist_name: str = ""
) -> Optional[dict]:
    """Search MusicBrainz for a track to get accurate metadata."""
    await _rate_limit_mb()

    query_parts = [f'recording:"{track_name}"']
    if artist_name:
        query_parts.append(f'artist:"{artist_name}"')
    query = " AND ".join(query_parts)

    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.get(
                f"{MUSICBRAINZ_BASE}/recording",
                params={"query": query, "limit": 2, "fmt": "json"},
                headers=MUSICBRAINZ_HEADERS,
            )

            if resp.status_code == 200:
                data = resp.json()
                recordings = data.get("recordings", [])

                if recordings:
                    rec = recordings[0]
                    artists = rec.get("artist-credit", [])
                    artist = artists[0]["name"] if artists else artist_name

                    releases = rec.get("releases", [])
                    album = ""
                    release_id = ""
                    release_date = ""
                    if releases:
                        album = releases[0].get("title", "")
                        release_id = releases[0].get("id", "")
                        release_date = releases[0].get("date", "")

                    return {
                        "musicbrainz_id": rec.get("id", ""),
                        "title": rec.get("title", track_name),
                        "artist": artist,
                        "album": album,
                        "release_id": release_id,
                        "release_date": release_date,
                    }
    except Exception as e:
        logger.debug(f"MusicBrainz search skipped: {e}")

    return None


async def enrich_track(track: dict) -> dict:
    """Enrich a track with official album art and metadata (never YouTube thumbnails)."""
    from app.services.artwork_service import get_official_artwork, sanitize_artwork_url

    clean_thumb = sanitize_artwork_url(track.get("thumbnail"))
    clean_art = sanitize_artwork_url(track.get("album_art"))
    resolved = clean_art or clean_thumb
    if not resolved:
        resolved = await get_official_artwork(
            title=track.get("track_name") or track.get("title") or "",
            artist=track.get("artist") or "",
            movie=track.get("movie") or "",
            subtitle=track.get("subtitle") or "",
            video_id=track.get("video_id") or track.get("id") or "",
        ) or ""
    track["thumbnail"] = resolved
    track["album_art"] = resolved
    return track


async def search_with_metadata(
    query: str,
    max_results: int = 20,
    filter_mode: str = "song",
) -> List[dict]:
    """Search YouTube and ensure every track has clean official artwork and metadata."""
    from app.services.youtube_service import search_youtube
    from app.services.artwork_service import get_official_artwork, sanitize_artwork_url

    # Get YouTube results immediately with official and duration filtering
    tracks = await search_youtube(query, max_results, filter_mode=filter_mode)

    missing_indices: list[int] = []
    for idx, track in enumerate(tracks):
        clean_art = sanitize_artwork_url(track.get("album_art")) or sanitize_artwork_url(track.get("thumbnail"))
        track["thumbnail"] = clean_art
        track["album_art"] = clean_art
        if not clean_art and len(missing_indices) < 8:
            missing_indices.append(idx)

    if missing_indices:
        async def _fill(idx: int) -> None:
            t = tracks[idx]
            art = await get_official_artwork(
                title=t.get("track_name") or t.get("title") or "",
                artist=t.get("artist") or "",
                movie=t.get("movie") or "",
                subtitle=t.get("subtitle") or "",
                video_id=t.get("video_id") or t.get("id") or "",
            )
            if art:
                t["thumbnail"] = art
                t["album_art"] = art

        try:
            await asyncio.wait_for(
                asyncio.gather(*[_fill(i) for i in missing_indices], return_exceptions=True),
                timeout=3.0,
            )
        except asyncio.TimeoutError:
            pass

    return tracks
