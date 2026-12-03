"""
Wave - Official Artwork Service
Fetches official, high-resolution (600x600) album artwork from official release catalogs
(Apple Music / iTunes / Deezer) to replace YouTube video thumbnails that contain
watermarks, text overlays, or clickbait graphics.
"""

import httpx
import logging
from typing import Optional
from app.utils.cache import TTLCache
from app.services.http_client import get_http_client
from app.utils.serializers import clean_spotify_title

logger = logging.getLogger(__name__)

# L1 in-memory cache for official artwork (up to 2000 songs, 24-hour TTL)
artwork_l1_cache = TTLCache(maxsize=2000, default_ttl=86400.0)


async def get_official_artwork(title: str, artist: str = "", movie: str = "") -> Optional[str]:
    """
    Query official music catalog for authentic 600x600 square album artwork.
    """
    clean_t = clean_spotify_title(title).strip()
    clean_a = artist.strip()
    clean_m = movie.strip()

    if not clean_t:
        return None

    cache_key = f"{clean_t.lower()}|{clean_a.lower()}|{clean_m.lower()}"
    cached = artwork_l1_cache.get(cache_key)
    if cached is not None:
        return cached

    client = get_http_client()

    # Search candidates
    queries = []
    if clean_m:
        queries.append(f"{clean_t} {clean_m}")
    if clean_a and not any(kw in clean_a.lower() for kw in ["t-series", "aditya music", "sony music", "saregama", "records", "music", "official"]):
        queries.append(f"{clean_t} {clean_a}")
    queries.append(clean_t)

    for q in queries:
        try:
            resp = await client.get(
                "https://itunes.apple.com/search",
                params={"term": q, "entity": "song", "limit": 1},
                timeout=4.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("resultCount", 0) > 0:
                    item = data["results"][0]
                    art_100 = item.get("artworkUrl100", "")
                    if art_100:
                        art_600 = art_100.replace("100x100bb", "600x600bb")
                        artwork_l1_cache.set(cache_key, art_600)
                        logger.info(f"🎨 Found official album art for '{clean_t}': {art_600}")
                        return art_600
        except Exception as e:
            logger.debug(f"Official artwork query error for '{q}': {e}")

    # Fallback: cache empty string to prevent hammering
    artwork_l1_cache.set(cache_key, "")
    return None
