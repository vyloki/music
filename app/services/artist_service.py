"""
Wave - Personalized Artist Affinity & Discovery Service
Combines time-decayed engagement, NumPy cosine similarity across language and style vectors,
collaborative co-listen transition graph signals, and dynamic Deezer portrait resolution.
"""

import asyncio
import logging
import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from app.database import database
from app.services import youtube_service
from app.services.http_client import get_http_client
from app.utils.cache import artist_l1_cache

logger = logging.getLogger(__name__)

LANG_DIMS = ["telugu", "tamil", "hindi", "english", "punjabi", "malayalam", "kannada", "bengali"]
STYLE_DIMS = ["melody", "romantic", "high_energy", "electronic", "classical", "pop", "folk", "acoustic", "indie"]

_LANG_IDX = {k: i for i, k in enumerate(LANG_DIMS)}
_STYLE_IDX = {k: i for i, k in enumerate(STYLE_DIMS)}

# Minimum Deezer fan count required to trust a Deezer avatar (stubs with 4-19 fans are usually movie posters)
_MIN_DEEZER_FANS_FOR_PORTRAIT = 60

_MUSIC_PERSON_DESC_TERMS = (
    "singer", "composer", "lyricist", "musician", "songwriter", "rapper",
    "playback", "music director", "vocalist", "music producer", "record producer",
    "dj", "band", "artist",
)
_NON_PERSON_OR_NON_MUSIC_DESC_TERMS = (
    "album", "soundtrack", "film", "movie", "song", "award", "list",
    "season", "television", "series", "disambiguation", "topics referred",
    "actor", "actress", "politician", "cricketer", "footballer", "novel", "book",
)
_BAD_WIKI_IMAGE_TERMS = (
    ".svg", "flag_of", "no_image", "question_book", "commons-logo", "ambox", "edit-clear", "dialects",
)
# Known Deezer placeholder hashes / broken URL fragments to reject
_BLOCKED_IMAGE_HASHES = {
    "abd95cd3882021d0f16006cc391f993c",
    "48490c2042dce9df82b036aca6bda232",
    "8b1cb6dd371bf47574e8af73276bbced",
}

# Canonical aliases so variant spellings merge cleanly into one artist profile
_ARTIST_ALIASES = {
    "ar rahman": "A.R. Rahman",
    "a r rahman": "A.R. Rahman",
    "a.r.rahman": "A.R. Rahman",
    "spb": "S.P. Balasubrahmanyam",
    "s p balasubrahmanyam": "S.P. Balasubrahmanyam",
    "s.p.balasubrahmanyam": "S.P. Balasubrahmanyam",
    "dsp": "Devi Sri Prasad",
    "devi sriprasad": "Devi Sri Prasad",
    "s thaman": "Thaman S",
    "s. thaman": "Thaman S",
    "thaman": "Thaman S",
    "thaman s.": "Thaman S",
    "anirudh": "Anirudh Ravichander",
    "ks chithra": "K.S. Chithra",
    "k s chithra": "K.S. Chithra",
    "k.s.chithra": "K.S. Chithra",
}

_NON_ARTIST_NAMES = {
    "unknown", "unknown artist", "wave music", "various artists", "various",
    "t-series", "tseries", "t-series telugu", "t-series tamil", "aditya music",
    "aditya music telugu", "sony music", "sony music south", "sony music india",
    "saregama", "saregama music", "saregama telugu", "saregama tamil",
    "think music", "think music india", "think music telugu", "lahari music",
    "zee music", "zee music company", "zee music south", "yrf", "tips official",
    "sun pictures", "sun tv", "madhura audio", "mango music", "speed records",
    "geetha arts", "mythri movie makers", "vevo",
}

# Curated catalog baseline with verified 500x500 portraits and feature vectors
CURATED_ARTISTS: List[dict] = [
    {
        "id": "arijit-singh",
        "name": "Arijit Singh",
        "genre": "Bollywood / Romantic",
        "image": "https://cdn-images.dzcdn.net/images/artist/ac5350cff290edd5b69fa584b8b1bd4f/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Hindi", "Telugu", "Bengali", "Tamil"],
        "default_language": "Hindi",
        "styles": ["melody", "romantic", "acoustic"],
    },
    {
        "id": "sid-sriram",
        "name": "Sid Sriram",
        "genre": "Telugu / Tamil Melodies",
        "image": "https://cdn-images.dzcdn.net/images/artist/fbe3e1d17fc6958e047f011f74233f82/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Telugu", "Tamil", "Malayalam", "Hindi", "Kannada"],
        "default_language": "Telugu",
        "styles": ["melody", "romantic", "indie", "acoustic"],
    },
    {
        "id": "anirudh-ravichander",
        "name": "Anirudh Ravichander",
        "genre": "Rock / Electronic / Tamil",
        "image": "https://cdn-images.dzcdn.net/images/artist/9da0a547b39e99bc35c6a9724aef91bf/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Tamil", "Telugu", "Hindi"],
        "default_language": "Tamil",
        "styles": ["high_energy", "electronic", "pop", "melody"],
    },
    {
        "id": "ar-rahman",
        "name": "A.R. Rahman",
        "genre": "World / Classical / Film",
        "image": "https://cdn-images.dzcdn.net/images/artist/bd34315ef977a62a9e28c1ab19bb8ac4/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Tamil", "Hindi", "Telugu", "English"],
        "default_language": "Tamil",
        "styles": ["classical", "melody", "indie", "electronic"],
    },
    {
        "id": "shreya-ghoshal",
        "name": "Shreya Ghoshal",
        "genre": "Melody / Classical",
        "image": "https://cdn-images.dzcdn.net/images/artist/3bb832d37d10ff2affcfa9afdc7c68a0/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Hindi", "Telugu", "Tamil", "Bengali", "Kannada", "Malayalam"],
        "default_language": "Hindi",
        "styles": ["melody", "classical", "romantic"],
    },
    {
        "id": "taylor-swift",
        "name": "Taylor Swift",
        "genre": "Pop / Country",
        "image": "https://cdn-images.dzcdn.net/images/artist/cc2495870fe1a792ad0cdb05501ad5ec/500x500-000000-80-0-0.jpg",
        "languages": ["All", "English"],
        "default_language": "English",
        "styles": ["pop", "acoustic", "indie", "romantic"],
    },
    {
        "id": "spb",
        "name": "S.P. Balasubrahmanyam",
        "genre": "Legendary Classics",
        "image": "https://cdn-images.dzcdn.net/images/artist/7a91e898679cfff367e54d71a1f88f1a/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Telugu", "Tamil", "Kannada", "Hindi", "Malayalam"],
        "default_language": "Telugu",
        "styles": ["classical", "melody", "romantic"],
    },
    {
        "id": "diljit-dosanjh",
        "name": "Diljit Dosanjh",
        "genre": "Punjabi Pop / Folk",
        "image": "https://cdn-images.dzcdn.net/images/artist/79b85e695e0ca6529e56bf3b628e92bd/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Punjabi", "Hindi"],
        "default_language": "Punjabi",
        "styles": ["pop", "folk", "high_energy"],
    },
    {
        "id": "devi-sri-prasad",
        "name": "Devi Sri Prasad",
        "genre": "High Voltage Beats / Telugu",
        "image": "https://cdn-images.dzcdn.net/images/artist/a904f8ee6cc4dcb472f75bd8ae1a21da/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Telugu", "Tamil", "Hindi"],
        "default_language": "Telugu",
        "styles": ["high_energy", "folk", "electronic", "melody"],
    },
    {
        "id": "thaman-s",
        "name": "Thaman S",
        "genre": "Telugu / Tamil Blockbusters",
        "image": "https://cdn-images.dzcdn.net/images/artist/fe520c37ba48ea96638cf2f52f1bbc08/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Telugu", "Tamil", "Hindi"],
        "default_language": "Telugu",
        "styles": ["high_energy", "electronic", "melody"],
    },
    {
        "id": "sonu-nigam",
        "name": "Sonu Nigam",
        "genre": "Bollywood / Melodies",
        "image": "https://cdn-images.dzcdn.net/images/artist/812220125c4f0db57050438b65afcf78/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Hindi", "Kannada", "Telugu", "Bengali"],
        "default_language": "Hindi",
        "styles": ["melody", "romantic", "classical"],
    },
    {
        "id": "ks-chithra",
        "name": "K.S. Chithra",
        "genre": "Nightingale of South / Melody",
        "image": "https://cdn-images.dzcdn.net/images/artist/be49097501022690d1dce5b9d3c864e4/500x500-000000-80-0-0.jpg",
        "languages": ["All", "Telugu", "Tamil", "Malayalam", "Kannada", "Hindi"],
        "default_language": "Telugu",
        "styles": ["classical", "melody", "romantic"],
    },
]

_CURATED_BY_KEY: Dict[str, dict] = {a["name"].lower(): a for a in CURATED_ARTISTS}
for _alias, _canon in _ARTIST_ALIASES.items():
    if _canon.lower() in _CURATED_BY_KEY:
        _CURATED_BY_KEY[_alias] = _CURATED_BY_KEY[_canon.lower()]

_DEEZER_SEMAPHORE: Optional[asyncio.Semaphore] = None


def _get_deezer_semaphore() -> asyncio.Semaphore:
    global _DEEZER_SEMAPHORE
    if _DEEZER_SEMAPHORE is None:
        _DEEZER_SEMAPHORE = asyncio.Semaphore(4)
    return _DEEZER_SEMAPHORE


def _canonicalize_artist_name(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", (raw or "").strip())
    if not cleaned:
        return ""
    low = cleaned.lower()
    if low in _NON_ARTIST_NAMES or low.endswith(" - topic"):
        cleaned = re.sub(r"\s*-\s*topic$", "", cleaned, flags=re.IGNORECASE).strip()
        low = cleaned.lower()
        if not cleaned or low in _NON_ARTIST_NAMES:
            return ""
    if low in _ARTIST_ALIASES:
        return _ARTIST_ALIASES[low]
    if low in _CURATED_BY_KEY:
        return _CURATED_BY_KEY[low]["name"]
    return cleaned


def extract_artists_from_track(track: dict) -> List[str]:
    """Extract clean individual artist names from track metadata, ignoring record labels and movie names."""
    if not track or not isinstance(track, dict):
        return []
    raw_artist = (track.get("artist") or "").strip()
    movie_low = (track.get("movie") or "").strip().lower()
    if not raw_artist:
        # Only fall back to subtitle prefix when artist is absent and subtitle isn't just the movie name
        sub = (track.get("subtitle") or "").strip()
        if sub and "•" in sub:
            candidate = sub.split("•", 1)[0].strip()
            if candidate.lower() != movie_low:
                raw_artist = candidate
    if not raw_artist or raw_artist.lower() in _NON_ARTIST_NAMES:
        return []

    parts = re.split(r"\s*(?:,|&|/|\bfeat\.|\bfeat\b|\bft\.|\bft\b|\band\b)\s*", raw_artist, flags=re.IGNORECASE)
    artists: List[str] = []
    seen = set()
    for p in parts:
        canon = _canonicalize_artist_name(p)
        if not canon or len(canon) < 2:
            continue
        key = canon.lower()
        if key not in seen:
            seen.add(key)
            artists.append(canon)
    return artists


def _infer_track_styles(track: dict) -> List[str]:
    """Infer lightweight acoustic/mood style tags from track metadata."""
    text = " ".join([
        str(track.get("title") or track.get("track_name") or ""),
        str(track.get("movie") or ""),
        str(track.get("subtitle") or ""),
        str(track.get("vibe_reason") or ""),
    ]).lower()
    styles: List[str] = []
    if any(k in text for k in ("love", "romantic", "prema", "kadhale", "ishq", "heart", "soul")):
        styles.append("romantic")
    if any(k in text for k in ("mass", "beat", "party", "dance", "rap", "rock", "kuthu", "bgm", "suite", "remix")):
        styles.append("high_energy")
    if any(k in text for k in ("acoustic", "unplugged", "lofi", "lo-fi", "chill", "flute", "piano")):
        styles.append("acoustic")
    if any(k in text for k in ("classical", "carnatic", "devotional", "bhakti")):
        styles.append("classical")
    if any(k in text for k in ("folk", "punjabi", "bhangra")):
        styles.append("folk")
    if any(k in text for k in ("pop", "indie", "electro", "synth")):
        styles.append("pop")
    if not styles:
        styles.append("melody")
    return styles


def _build_feature_vectors(languages: List[str], styles: List[str]) -> Tuple[np.ndarray, np.ndarray]:
    l_vec = np.zeros(len(LANG_DIMS), dtype=np.float32)
    for lang in languages:
        idx = _LANG_IDX.get((lang or "").strip().lower())
        if idx is not None:
            l_vec[idx] += 1.0
    s_vec = np.zeros(len(STYLE_DIMS), dtype=np.float32)
    for st in styles:
        idx = _STYLE_IDX.get((st or "").strip().lower())
        if idx is not None:
            s_vec[idx] += 1.0
    return l_vec, s_vec


def _cosine_sim(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 1e-8 or nb <= 1e-8:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _recency_decay(played_at: Any, now: datetime) -> float:
    """7-day exponential decay: recent plays carry ~1.0, older plays decay smoothly."""
    if not isinstance(played_at, datetime):
        return 0.75
    ts = played_at if played_at.tzinfo else played_at.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (now - ts).total_seconds() / 86400.0)
    return math.exp(-(math.log(2.0) / 7.0) * age_days)


def _is_valid_portrait_url(url: str) -> bool:
    if not url or not url.startswith("https://"):
        return False
    low = url.lower()
    if any(h in low for h in _BLOCKED_IMAGE_HASHES):
        return False
    if any(b in low for b in _BAD_WIKI_IMAGE_TERMS):
        return False
    return True


def _normalize_person_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _is_music_person_wiki_page(title: str, description: str, target_name: str) -> bool:
    if not title or not description:
        return False
    base_title = re.sub(r"\s*\([^)]*\)\s*", " ", title).strip()
    target_norm = _normalize_person_key(target_name)
    title_norm = _normalize_person_key(base_title)
    if not target_norm or not title_norm:
        return False
    if title_norm != target_norm:
        t_tokens = set(re.findall(r"[a-z0-9]{2,}", target_name.lower()))
        p_tokens = set(re.findall(r"[a-z0-9]{2,}", base_title.lower()))
        if not t_tokens or not p_tokens or t_tokens != p_tokens:
            return False

    desc_low = description.lower()
    if any(bad in desc_low for bad in _NON_PERSON_OR_NON_MUSIC_DESC_TERMS):
        # Allow "Indian actor and playback singer" only if explicitly singer/composer/lyricist, reject pure actors
        if not any(k in desc_low for k in ("singer", "composer", "lyricist", "musician")):
            return False
        if any(bad in desc_low for bad in ("album", "soundtrack", "film", "movie", "song", "award", "list", "season")):
            return False
    return any(m in desc_low for m in _MUSIC_PERSON_DESC_TERMS)


def _score_wiki_music_desc(desc: str) -> int:
    low = (desc or "").lower()
    if "lyricist" in low:
        return 10
    if "playback" in low or "composer" in low:
        return 8
    return 5


async def _lookup_wikipedia_person_portrait(canon: str) -> str:
    """Resolve an authentic musician/lyricist/composer person photo from Wikipedia."""
    client = get_http_client()
    collapsed = re.sub(r"\s+", "", canon)
    forms: List[str] = [canon]
    if collapsed.lower() != canon.lower():
        cap_collapsed = collapsed.capitalize()
        for variant in (cap_collapsed, collapsed):
            if variant not in forms:
                forms.append(variant)

    # Prefer disambiguated lyricist/singer/composer pages over generic disambiguation pages
    raw_candidates: List[str] = []
    for suffix in ("(lyricist)", "(singer)", "(composer)", ""):
        for base in forms:
            title = f"{base} {suffix}".strip()
            if title not in raw_candidates:
                raw_candidates.append(title)

    # 1. Check direct REST summary for exact disambiguated musician/lyricist pages first
    async def _check_summary(page_title: str) -> Optional[Tuple[int, str]]:
        try:
            slug = page_title.replace(" ", "_")
            r = await client.get(
                f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}",
                headers={"User-Agent": "WaveMusicApp/1.0"},
                timeout=3.5,
            )
            if r.status_code != 200:
                return None
            data = r.json()
            desc = data.get("description") or ""
            title = data.get("title") or page_title
            thumb = (data.get("thumbnail") or {}).get("source") or ""
            if thumb and _is_valid_portrait_url(thumb) and _is_music_person_wiki_page(title, desc, canon):
                return (_score_wiki_music_desc(desc), thumb)
        except Exception:
            pass
        return None

    summary_hits = await asyncio.gather(*[_check_summary(t) for t in raw_candidates[:10]], return_exceptions=True)
    valid_hits = [h for h in summary_hits if isinstance(h, tuple)]
    if valid_hits:
        valid_hits.sort(key=lambda x: x[0], reverse=True)
        return valid_hits[0][1]

    # 2. Fallback to Wikipedia search query for musician/singer/lyricist/composer
    try:
        r = await client.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f'"{canon}" (singer OR composer OR lyricist OR musician)',
                "gsrlimit": 5,
                "prop": "pageimages|description",
                "piprop": "thumbnail",
                "pithumbsize": 500,
                "format": "json",
            },
            headers={"User-Agent": "WaveMusicApp/1.0"},
            timeout=2.5,
        )
        if r.status_code == 200:
            pages = list((r.json().get("query") or {}).get("pages", {}).values())
            scored_pages: List[Tuple[int, str]] = []
            for p in pages:
                title = p.get("title") or ""
                desc = p.get("description") or ""
                thumb = (p.get("thumbnail") or {}).get("source") or ""
                if thumb and _is_valid_portrait_url(thumb) and _is_music_person_wiki_page(title, desc, canon):
                    scored_pages.append((_score_wiki_music_desc(desc), thumb))
            if scored_pages:
                scored_pages.sort(key=lambda x: x[0], reverse=True)
                return scored_pages[0][1]
    except Exception as e:
        logger.debug(f"Wikipedia artist lookup skipped for '{canon}': {e}")
    return ""


async def _lookup_deezer_person_portrait(canon: str) -> str:
    """Resolve a real Deezer artist portrait while rejecting low-fan stubs and album-cover avatars."""
    client = get_http_client()
    try:
        resp = await client.get(
            "https://api.deezer.com/search/artist",
            params={"q": canon, "limit": 5},
            timeout=2.5,
        )
        if resp.status_code != 200:
            return ""
        candidates = resp.json().get("data") or []
        canon_low = canon.lower()
        canon_norm = _normalize_person_key(canon)
        canon_tokens = set(re.findall(r"[a-z0-9]+", canon_low))

        best_item = None
        best_score = -1.0
        for item in candidates:
            d_name = (item.get("name") or "").strip()
            d_low = d_name.lower()
            pic = item.get("picture_big") or item.get("picture_xl") or item.get("picture_medium") or ""
            if not _is_valid_portrait_url(pic):
                continue
            fans = float(item.get("nb_fan") or 0)
            # Low-fan Deezer entries (< 60 fans) overwhelmingly use movie/album posters instead of person photos
            if fans < _MIN_DEEZER_FANS_FOR_PORTRAIT:
                continue
            d_tokens = set(re.findall(r"[a-z0-9]+", d_low))
            if not d_tokens or not canon_tokens:
                continue
            overlap = len(canon_tokens & d_tokens) / max(len(canon_tokens), len(d_tokens))
            if _normalize_person_key(d_name) != canon_norm and overlap < 0.75:
                continue
            score = (100.0 if _normalize_person_key(d_name) == canon_norm else overlap * 60.0) + math.log1p(fans) * 4.0
            if score > best_score:
                best_score = score
                best_item = (item.get("id"), pic)

        if not best_item:
            return ""

        aid, pic = best_item
        ahash = pic.split("/artist/")[-1].split("/")[0] if "/artist/" in pic else ""
        if aid and ahash:
            try:
                alb_resp = await client.get(f"https://api.deezer.com/artist/{aid}/albums", params={"limit": 10}, timeout=2.0)
                if alb_resp.status_code == 200:
                    alb_hashes = {al.get("md5_image") for al in (alb_resp.json().get("data") or []) if al.get("md5_image")}
                    if ahash in alb_hashes:
                        return ""
            except Exception:
                pass
        return pic
    except Exception as e:
        logger.debug(f"Deezer artist portrait lookup skipped for '{canon}': {e}")
    return ""


async def resolve_artist_portrait(artist_name: str, fallback_thumb: str = "") -> str:
    """
    Resolve and cache a verified PERSON portrait via L1 RAM -> MongoDB -> Wikipedia / Deezer.
    Never returns movie posters, album covers, or song thumbnails for Popular Artists.
    """
    canon = _canonicalize_artist_name(artist_name) or artist_name.strip()
    if not canon:
        return ""

    curated = _CURATED_BY_KEY.get(canon.lower())
    if curated:
        return curated["image"]

    cache_key = f"artist_person_v2:{canon.lower()}"
    l1 = artist_l1_cache.get(cache_key)
    if isinstance(l1, str):
        return l1

    db = database.db
    if db is not None:
        try:
            doc = await db.artist_image_cache.find_one({"_id": cache_key})
            if doc:
                cached_img = doc.get("image") or ""
                if not cached_img:
                    artist_l1_cache.set(cache_key, "", ttl=1800.0)
                    return ""
                if _is_valid_portrait_url(cached_img):
                    artist_l1_cache.set(cache_key, cached_img, ttl=3600.0)
                    return cached_img
        except Exception:
            pass

    resolved = ""
    async with _get_deezer_semaphore():
        # Prefer high-fan verified Deezer artist photo first; fallback to Wikipedia musician/lyricist portrait
        deezer_pic, wiki_pic = await asyncio.gather(
            _lookup_deezer_person_portrait(canon),
            _lookup_wikipedia_person_portrait(canon),
        )
        resolved = wiki_pic if ("lyricist" in (wiki_pic or "").lower() or not deezer_pic) else (deezer_pic or wiki_pic)

    # Cache both positive person portraits and negative misses (so unphotographed lyricists don't re-query)
    artist_l1_cache.set(cache_key, resolved, ttl=3600.0 if resolved else 1800.0)
    if db is not None:
        try:
            await db.artist_image_cache.update_one(
                {"_id": cache_key},
                {"$set": {"name": canon, "image": resolved, "cached_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
        except Exception:
            pass
    return resolved


async def get_personalized_featured_artists(
    user: Optional[dict] = None,
    recent_tracks: Optional[List[dict]] = None,
    limit: int = 12,
) -> List[dict]:
    """
    Dynamically rank and discover Popular Artists for the user based on listening history,
    likes, playlists, collaborative co-listen graph, and NumPy vector similarity.
    Returns strictly lean [{name, image}] entries.
    """
    now = datetime.now(timezone.utc)
    db = database.db
    user_id = user.get("_id") if user and "_id" in user else None

    history_docs: List[dict] = []
    liked_docs: List[dict] = []
    playlist_tracks: List[dict] = []

    if db is not None and user_id is not None:
        try:
            hist_cur = db.listening_history.find(
                {"user_id": user_id},
                {"video_id": 1, "artist": 1, "subtitle": 1, "language": 1, "title": 1, "movie": 1, "thumbnail": 1, "played_at": 1},
            ).sort("played_at", -1).limit(80)
            liked_cur = db.liked_songs.find(
                {"user_id": user_id},
                {"video_id": 1, "artist": 1, "subtitle": 1, "language": 1, "title": 1, "movie": 1, "thumbnail": 1},
            ).sort("liked_at", -1).limit(50)
            pl_cur = db.playlists.find(
                {"user_id": user_id},
                {"tracks.video_id": 1, "tracks.artist": 1, "tracks.language": 1, "tracks.title": 1, "tracks.thumbnail": 1},
            ).limit(10)
            history_docs, liked_docs, pl_docs = await asyncio.gather(
                hist_cur.to_list(length=80),
                liked_cur.to_list(length=50),
                pl_cur.to_list(length=10),
            )
            for pl in pl_docs:
                playlist_tracks.extend((pl.get("tracks") or [])[:25])
        except Exception as e:
            logger.debug(f"Artist personalization DB fetch note: {e}")

    # Merge client-supplied recent tracks (enables instant guest personalization & zero-lag updates)
    seen_vids = {d.get("video_id") for d in history_docs if d.get("video_id")}
    merged_history: List[dict] = list(history_docs)
    for idx, t in enumerate(recent_tracks or []):
        if not isinstance(t, dict):
            continue
        vid = t.get("video_id") or t.get("id") or ""
        if vid and vid in seen_vids:
            continue
        if vid:
            seen_vids.add(vid)
        merged_history.append({
            **t,
            "video_id": vid,
            "played_at": now,
            "_client_order_idx": idx,
        })

    # Cold start: no user activity at all -> return curated list immediately
    if not merged_history and not liked_docs and not playlist_tracks:
        return [{"name": a["name"], "image": a["image"]} for a in CURATED_ARTISTS[:limit]]

    # Build user preference vectors and per-artist engagement accumulators
    user_lang_vec = np.zeros(len(LANG_DIMS), dtype=np.float32)
    user_style_vec = np.zeros(len(STYLE_DIMS), dtype=np.float32)

    artist_engagement: Dict[str, float] = {}
    artist_recency: Dict[str, float] = {}
    artist_display_name: Dict[str, str] = {}
    artist_langs: Dict[str, List[str]] = {}
    artist_styles: Dict[str, List[str]] = {}
    artist_fallback_thumb: Dict[str, str] = {}

    def _accumulate(track: dict, base_weight: float, recency_boost: float = 0.0) -> None:
        lang = (track.get("language") or "").strip().lower()
        styles = _infer_track_styles(track)
        if lang in _LANG_IDX:
            user_lang_vec[_LANG_IDX[lang]] += base_weight
        for st in styles:
            if st in _STYLE_IDX:
                user_style_vec[_STYLE_IDX[st]] += base_weight

        thumb = (track.get("thumbnail") or track.get("album_art") or "").strip()
        for a_name in extract_artists_from_track(track):
            key = a_name.lower()
            artist_display_name.setdefault(key, a_name)
            artist_engagement[key] = artist_engagement.get(key, 0.0) + base_weight
            if recency_boost > artist_recency.get(key, 0.0):
                artist_recency[key] = recency_boost
            if lang:
                artist_langs.setdefault(key, []).append(lang)
            artist_styles.setdefault(key, []).extend(styles)
            if thumb and key not in artist_fallback_thumb:
                artist_fallback_thumb[key] = thumb

    # Recent session boost for the newest 6 plays so positions shift immediately as user listens
    session_boosts = [1.6, 1.25, 0.95, 0.7, 0.5, 0.3]
    for idx, doc in enumerate(merged_history):
        decay = _recency_decay(doc.get("played_at"), now)
        rec_b = session_boosts[idx] if idx < len(session_boosts) else 0.0
        _accumulate(doc, base_weight=decay, recency_boost=rec_b)

    for doc in liked_docs:
        _accumulate(doc, base_weight=2.5, recency_boost=0.4)

    for doc in playlist_tracks:
        _accumulate(doc, base_weight=1.2, recency_boost=0.15)

    # Collaborative Co-Listen Graph signal from recent tracks
    graph_artist_boost: Dict[str, float] = {}
    recent_vids = [d.get("video_id") for d in merged_history[:5] if d.get("video_id")]
    if db is not None and recent_vids:
        try:
            nodes = await db.recommendation_graph.find(
                {"track_id": {"$in": recent_vids}},
                {"edges": 1},
            ).to_list(length=5)
            edge_weights: Dict[str, float] = {}
            for node in nodes:
                for edge in sorted(node.get("edges") or [], key=lambda e: e.get("weight", 0), reverse=True)[:4]:
                    tid = edge.get("target")
                    if tid:
                        edge_weights[tid] = edge_weights.get(tid, 0.0) + float(edge.get("weight") or 1.0)
            if edge_weights:
                target_docs = await db.song_cache.find(
                    {"_id": {"$in": list(edge_weights.keys())[:15]}},
                    {"artist": 1, "language": 1, "subtitle": 1},
                ).to_list(length=15)
                for td in target_docs:
                    w = edge_weights.get(td.get("_id"), 1.0)
                    for a_name in extract_artists_from_track(td):
                        k = a_name.lower()
                        artist_display_name.setdefault(k, a_name)
                        graph_artist_boost[k] = graph_artist_boost.get(k, 0.0) + w
        except Exception:
            pass

    # Candidate pool: all curated artists + top discovered user artists
    candidates: Dict[str, dict] = {}
    for idx, ca in enumerate(CURATED_ARTISTS):
        key = ca["name"].lower()
        candidates[key] = {
            "name": ca["name"],
            "image": ca["image"],
            "languages": ca["languages"],
            "styles": ca["styles"],
            "curated_rank": idx,
        }

    # Add up to 6 top discovered non-curated artists from user listening/likes/graph
    discovered_keys = [
        k for k in set(list(artist_engagement.keys()) + list(graph_artist_boost.keys()))
        if k not in candidates
    ]
    discovered_keys.sort(
        key=lambda k: artist_engagement.get(k, 0.0) + artist_recency.get(k, 0.0) + graph_artist_boost.get(k, 0.0) * 0.5,
        reverse=True,
    )
    top_discovered = discovered_keys[:10]

    # Resolve portraits concurrently for discovered artists
    if top_discovered:
        resolved_imgs = await asyncio.gather(
            *[
                resolve_artist_portrait(artist_display_name[k])
                for k in top_discovered
            ],
            return_exceptions=True,
        )
        for k, img_res in zip(top_discovered, resolved_imgs):
            img_url = img_res if isinstance(img_res, str) and img_res else ""
            if not img_url:
                continue
            candidates[k] = {
                "name": artist_display_name[k],
                "image": img_url,
                "languages": artist_langs.get(k, []),
                "styles": artist_styles.get(k, ["melody"]),
                "curated_rank": 99,
            }

    # Score every candidate using the hybrid ML affinity + cosine similarity model
    scored: List[Tuple[float, dict]] = []
    for key, cand in candidates.items():
        eng = artist_engagement.get(key, 0.0)
        rec = artist_recency.get(key, 0.0)
        g_boost = graph_artist_boost.get(key, 0.0)

        a_lang_vec, a_style_vec = _build_feature_vectors(cand["languages"], cand["styles"])
        lang_sim = _cosine_sim(user_lang_vec, a_lang_vec)
        style_sim = _cosine_sim(user_style_vec, a_style_vec)

        direct_score = 35.0 * math.log1p(eng) + 14.0 * rec
        vector_score = 22.0 * lang_sim + 14.0 * style_sim
        collab_score = 10.0 * math.log1p(g_boost)
        # Mild novelty exploration bonus for taste-aligned curated artists not yet heavily played
        explore_bonus = 4.0 if (eng == 0.0 and lang_sim >= 0.4) else 0.0
        curated_tiebreak = max(0.0, (12 - cand["curated_rank"]) * 0.05)

        total = direct_score + vector_score + collab_score + explore_bonus + curated_tiebreak
        scored.append((total, cand))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [{"name": item["name"], "image": item["image"]} for _, item in scored[:limit]]


async def get_artist_profile_data(
    artist_name: str,
    language: Optional[str] = None,
    limit: int = 30,
) -> dict:
    """Fetch artist profile metadata, resolved portrait, and filtered single songs."""
    artist_clean = _canonicalize_artist_name(artist_name) or artist_name.strip()
    matched_image = ""
    matched_genre = "Popular Artist"
    available_languages = ["All", "Telugu", "Tamil", "Hindi", "English"]

    curated = _CURATED_BY_KEY.get(artist_clean.lower())
    if curated:
        matched_image = curated["image"]
        matched_genre = curated["genre"]
        artist_clean = curated["name"]
        available_languages = curated.get("languages", available_languages)
    else:
        matched_image = await resolve_artist_portrait(artist_clean)

    lang_filter = (language or "").strip()
    if lang_filter.lower() == "all":
        lang_filter = ""

    cache_key = f"artist_tracks_{artist_clean.lower()}_{lang_filter.lower()}"
    if database.db is not None:
        cached = await database.db.cache.find_one({"key": cache_key})
        if cached and cached.get("tracks"):
            return {
                "artist": artist_clean,
                "genre": matched_genre,
                "image": matched_image or (cached["tracks"][0].get("thumbnail") if cached["tracks"] else ""),
                "languages": available_languages,
                "selected_language": language or "All",
                "total_tracks": len(cached["tracks"]),
                "tracks": cached["tracks"],
            }

    if lang_filter:
        search_queries = [
            f"{artist_clean} {lang_filter} hit songs official audio",
            f"{artist_clean} {lang_filter} latest songs official audio",
            f"{artist_clean} {lang_filter} song official",
        ]
    else:
        search_queries = [
            f"{artist_clean} top hit songs official audio",
            f"{artist_clean} latest songs official audio",
            f"{artist_clean} hit song official",
        ]

    tracks = []
    seen = set()

    for q in search_queries:
        results = await youtube_service.search_youtube(q, max_results=20, filter_mode="song")
        for r in results:
            vid = r.get("video_id")
            if not vid or vid in seen:
                continue
            if not youtube_service.is_valid_single_song(r):
                continue
            seen.add(vid)
            if not r.get("artist") or r["artist"] == "Unknown Artist":
                r["artist"] = artist_clean
            tracks.append(r)
            if len(tracks) >= limit:
                break
        if len(tracks) >= limit:
            break

    tracks.sort(
        key=lambda t: youtube_service.is_official_music_source(
            t.get("artist", "") or t.get("channel", ""), t.get("title", "")
        ),
        reverse=True,
    )

    if not matched_image and tracks:
        matched_image = tracks[0].get("thumbnail", "")

    if database.db is not None and tracks:
        try:
            await database.db.cache.update_one(
                {"key": cache_key},
                {"$set": {"key": cache_key, "tracks": tracks}},
                upsert=True,
            )
        except Exception:
            pass

    return {
        "artist": artist_clean,
        "genre": matched_genre,
        "image": matched_image,
        "languages": available_languages,
        "selected_language": language or "All",
        "total_tracks": len(tracks),
        "tracks": tracks,
    }
