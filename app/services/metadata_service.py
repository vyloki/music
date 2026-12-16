"""
Wave - Metadata Service
Enrich tracks with album art, artist info from MusicBrainz and Last.fm.
Optimized for instant search response with graceful fallbacks.
"""

import httpx
import asyncio
import logging
from typing import Optional, Dict, List

logger = logging.getLogger(__name__)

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
