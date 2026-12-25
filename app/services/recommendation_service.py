"""
Wave - Advanced Hybrid Recommendation Engine
=============================================
Features:
1. Time-of-Day & Mood-Based Context Engine (Morning, Afternoon, Evening, Late Night).
2. Multi-Vector Hybrid Song Radio (Related tracks, Artist clusters, Graph Markov transitions, User affinity).
3. Collaborative Transition Learning.
4. Language-Consistent & Personalized Home Feed.
"""

from typing import List, Dict, Optional, Any, Iterable
import hashlib
import random
from datetime import datetime, timezone, timedelta
from app.database import database
from app.services.youtube_service import (
    search_youtube,
    get_related_videos,
    get_radio_cluster,
    get_artist_top_songs,
    detect_language,
    normalize_song_identity,
    is_same_song_or_version,
    _is_non_original_version,
    _artists_overlap,
    _extract_year_int,
    _normalize_lang_match_text,
    is_compilation_album,
    is_dubbed_album_marker,
    is_official_music_source,
    is_unofficial_source,
    is_compilation_or_junk,
    is_valid_single_song,
    MAX_SONG_DURATION,
    MIN_SONG_DURATION,
    IDEAL_SONG_DURATION_MAX,
)
from app.utils.cache import b2_meta_l1_cache, home_feed_cache, trending_l1_cache
from app.utils.serializers import to_lean_feed, to_lean_tracks, to_lean_context
from app.services.metadata_service import verify_candidates_language
import logging
import asyncio
import re

logger = logging.getLogger(__name__)

# Predefined categories for quick browsing with clean language-focused audio queries
# Avoid record-label names (e.g. "Aditya Music", "T-Series") in YTMusic song queries so they
# never match unrelated artists/albums sharing a token (e.g. "Aditya Rikhari").
CATEGORIES = [
    {"id": "trending", "name": "Trending Hits", "query": "top indian hit songs", "icon": "flame"},
    {"id": "telugu", "name": "Telugu Hits", "query": "telugu hit songs", "icon": "music-2"},
    {"id": "hindi", "name": "Bollywood Top", "query": "bollywood hindi hit songs", "icon": "sparkles"},
    {"id": "english", "name": "Global Pop", "query": "english pop hit songs", "icon": "globe"},
    {"id": "punjabi", "name": "Punjabi Beats", "query": "punjabi hit songs", "icon": "zap"},
    {"id": "tamil", "name": "Tamil Hits", "query": "tamil hit songs", "icon": "disc"},
    {"id": "lofi", "name": "Acoustic & Chill", "query": "sid sriram arijit singh acoustic songs", "icon": "coffee"},
    {"id": "rock", "name": "Rock & Indie", "query": "indie pop rock hit songs", "icon": "guitar"},
]

CATEGORY_TARGET_LANGUAGE = {
    "telugu": "telugu",
    "hindi": "hindi",
    "tamil": "tamil",
    "punjabi": "punjabi",
    "english": "english",
}

_CATEGORY_NON_SCRIPT_RANGES = {
    "telugu": re.compile(r"[\u0900-\u0BFF\u0C80-\u0D7F\u4e00-\u9fff\u0400-\u04ff\u0600-\u06ff]"),
    "hindi": re.compile(r"[\u0B80-\u0D7F\u0A00-\u0A7F\u4e00-\u9fff\u0400-\u04ff]"),
    "tamil": re.compile(r"[\u0900-\u0B7F\u0C00-\u0D7F\u4e00-\u9fff\u0400-\u04ff\u0600-\u06ff]"),
    "punjabi": re.compile(r"[\u0900-\u09FF\u0B80-\u0D7F\u4e00-\u9fff\u0400-\u04ff]"),
    "english": re.compile(r"[\u0900-\u0D7F\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7a3\u0400-\u04ff\u0600-\u06ff\u0e00-\u0e7f]"),
}

_NON_TELUGU_ARTIST_OR_ALBUM_MARKERS = re.compile(
    r"\b(aditya\s+rikhari|aditya\s+narayan|aditya\s+roy|aditya['’]s\s+song|"
    r"foreversongs|best\s+of\s+aditya|bollywood|bhojpuri|haryanvi|punjabi|"
    r"apna\s+punjab|speed\s+records|zee\s+music\s+company|yrf|think\s+indie|"
    r"saindhavi|dhibu\s+ninan\s+thomas|mayakkam\s+enna|polladhavan|"
    r"ok\s+jaanu|jawan\s*-\s*hindi|naacho\s+naacho|kabir\s+singh|ramayana|"
    r"vishal\s+mishra|arijit\s+singh|jubin\s+nautiyal|mohit\s+chauhan)\b",
    re.IGNORECASE,
)

# Classic/golden-era singers & composers used as an era guard when a candidate lacks release year
# so 1950s-1980s tracks never disrupt a modern listener's mood/flow (and vice versa).
_CLASSIC_ERA_ARTISTS_RE = re.compile(
    r"\b("
    r"ghantasala|p\.?\s*susheela|s\.?\s*janaki|k\.?\s*v\.?\s*mahadevan|"
    r"s\.?\s*rajeswara\s*rao|pendyala|a\.?\s*m\.?\s*rajah|jikki|l\.?\s*r\.?\s*eswari|"
    r"t\.?\s*m\.?\s*soundararajan|p\.?\s*b\.?\s*sreenivas|mohammed\s+rafi|"
    r"kishore\s+kumar|lata\s+mangeshkar|asha\s+bhosle|manna\s+dey|mukesh|"
    r"talat\s+mahmood|geeta\s+dutt|hemant\s+kumar|s\.?\s*d\.?\s*burman|"
    r"o\.?\s*p\.?\s*nayyar|naushad|shankar\s*-?\s*jaikishan"
    r")\b",
    re.IGNORECASE,
)

_REGIONAL_INDIAN_LANGUAGES = {
    "telugu", "tamil", "hindi", "malayalam", "kannada", "punjabi",
    "bengali", "marathi", "gujarati", "bhojpuri",
}

_ENGLISH_ROCK_ARTISTS = ("coldplay", "imagine dragons", "onerepublic", "linkin park", "the 1975", "maroon 5")
_ENGLISH_RNB_HIPHOP_ARTISTS = ("drake", "post malone", "eminem", "the weeknd", "khalid", "sza", "kendrick lamar", "doja cat", "travis scott")
_ENGLISH_EDM_ARTISTS = ("alan walker", "avicii", "marshmello", "david guetta", "calvin harris", "the chainsmokers", "martin garrix", "kygo")


_EXPLICIT_NON_TELUGU_TRACK_MARKERS = re.compile(
    r"\b(naacho\s+naacho|jawan\s*-\s*hindi|ok\s+jaanu|kabir\s+singh|ramayana)\b",
    re.IGNORECASE,
)


def _matches_category_language(track: Any, category: str) -> bool:
    """
    Verify a candidate track does not conflict with the target category language.
    Prevents Hindi/English/Tamil tracks (e.g. Aditya Rikhari, Malang, ForeverSongs)
    from leaking into Telugu Hits or other language-specific shelves.
    """
    if not isinstance(track, dict):
        return False

    target_lang = CATEGORY_TARGET_LANGUAGE.get((category or "").lower())
    if not target_lang:
        return True

    title = str(track.get("title") or track.get("track_name") or "")
    album = str(track.get("album") or track.get("movie") or "")
    artist = str(track.get("artist") or track.get("channel") or "")
    subtitle = str(track.get("subtitle") or "")
    combined = f"{title} {album} {artist} {subtitle}".strip()

    # Reject non-target scripts (e.g. Devanagari/Tamil/CJK in Telugu shelf)
    bad_script = _CATEGORY_NON_SCRIPT_RANGES.get(target_lang)
    if bad_script and bad_script.search(combined):
        return False

    # Check own-metadata language without query poisoning
    own_lang = detect_language(f"{title} {album}", artist, query="").lower()
    if own_lang and own_lang != target_lang:
        return False

    # Reject explicit non-target language tokens in lean cached subtitles (e.g. "• Hindi")
    if subtitle:
        sub_lang = detect_language(subtitle, "", query="").lower()
        if sub_lang and sub_lang != target_lang:
            return False

    if target_lang == "telugu":
        if _EXPLICIT_NON_TELUGU_TRACK_MARKERS.search(combined):
            return False
        if own_lang != "telugu" and _NON_TELUGU_ARTIST_OR_ALBUM_MARKERS.search(combined):
            return False

    return True


# =====================================================================
# 1. TIME-OF-DAY & MOOD INTELLIGENCE
# =====================================================================

def get_time_of_day_context(hour: Optional[int] = None) -> dict:
    """
    Determine the current time-of-day slot and corresponding mood profile.
    Uses client local hour when provided; falls back to server hour.
    Time slots:
      - Morning (05:00 - 11:59): Fresh, energetic, acoustic, melodic.
      - Afternoon (12:00 - 16:59): Focus, upbeat, feel-good, pop.
      - Evening (17:00 - 21:59): Party, trending, chartbusters, high energy.
      - Late Night (22:00 - 04:59): Soulful, acoustic, lofi, romantic, soothing.
    """
    if hour is None:
        hour = datetime.now().hour
    else:
        hour = int(hour) % 24

    if 5 <= hour < 12:
        return {
            "slot": "morning",
            "greeting": "Good Morning",
            "title": "Morning Melodies",
            "subtitle": "Start your day with fresh acoustic & melodic vibes",
            "icon": "sunrise",
            "mood": "fresh_acoustic",
            "query_template": "{lang} morning pleasant melody songs official audio",
        }
    elif 12 <= hour < 17:
        return {
            "slot": "afternoon",
            "greeting": "Good Afternoon",
            "title": "Afternoon Energy",
            "subtitle": "Keep your rhythm going with feel-good hits",
            "icon": "sun",
            "mood": "upbeat_focus",
            "query_template": "{lang} super hit upbeat songs official audio",
        }
    elif 17 <= hour < 22:
        return {
            "slot": "evening",
            "greeting": "Good Evening",
            "title": "Evening Vibes",
            "subtitle": "Top trending chartbusters & sunset melodies",
            "icon": "sunset",
            "mood": "trending_party",
            "query_template": "{lang} top trending blockbuster songs official audio",
        }
    else:
        return {
            "slot": "night",
            "greeting": "Late Night",
            "title": "Late Night Soul",
            "subtitle": "Unwind with soulful melodies & chill acoustic vibes",
            "icon": "moon",
            "mood": "chill_lofi",
            "query_template": "{lang} soulful late night romantic melody songs official audio",
        }


# =====================================================================
# 2. MULTI-VECTOR HYBRID SONG RADIO ALGORITHM
# =====================================================================

def _primary_artist_key(artist_str: str) -> str:
    """Normalize the primary artist name for artist-separation diversity."""
    if not artist_str:
        return ""
    first = re.split(r"[,&|/]+|\bfeat\.?\b|\bft\.?\b", str(artist_str), maxsplit=1, flags=re.IGNORECASE)[0]
    return re.sub(r"\s+", " ", first).strip().lower()


def _infer_vibe_query(language: str, artist: str, movie: str, track_name: str) -> str:
    """Build a genre/vibe-aware discovery query tailored to the seed song's language & style."""
    lang = (language or "").strip()
    if not lang:
        return ""
    lang_low = lang.lower()
    artist_low = (artist or "").lower()
    title_low = (track_name or "").lower()

    if lang_low == "english":
        if any(a in artist_low for a in _ENGLISH_EDM_ARTISTS):
            return "english edm dance pop hit songs"
        if any(a in artist_low for a in _ENGLISH_RNB_HIPHOP_ARTISTS):
            return "english r&b pop hip hop hit songs"
        if any(a in artist_low for a in _ENGLISH_ROCK_ARTISTS):
            return "english pop rock indie hit songs"
        if "acoustic" in title_low or "lofi" in title_low or "chill" in title_low:
            return "english chill acoustic pop songs"
        return "english pop hit songs"
    if lang_low == "telugu":
        if any(k in title_low for k in ("mass", "dj", "item", "party", "kurchi", "oo antava")):
            return "telugu mass party hit songs"
        return "telugu melody hit songs"
    if lang_low == "hindi":
        return "bollywood hindi romantic hit songs"
    if lang_low == "tamil":
        return "tamil melody hit songs"
    if lang_low == "punjabi":
        return "punjabi pop hit songs"
    return f"{lang_low} hit songs"


async def _resolve_seed_language(current_track: dict, db) -> str:
    """Resolve the seed track's true language without ever defaulting Western tracks to Telugu."""
    explicit = str(current_track.get("language") or "").strip()
    if explicit:
        return explicit

    title = str(current_track.get("track_name") or current_track.get("title") or "")
    artist = str(current_track.get("artist") or current_track.get("channel") or "")
    movie = str(current_track.get("movie") or current_track.get("album") or "")
    subtitle = str(current_track.get("subtitle") or "")

    detected = detect_language(f"{title} {movie} {subtitle}", artist, query="")
    if detected:
        return detected

    video_id = str(current_track.get("video_id") or "").strip()
    if db is not None and video_id:
        try:
            cached_song = await db.song_cache.find_one(
                {"_id": video_id},
                {"language": 1, "title": 1, "artist": 1, "movie": 1, "album": 1},
            )
            if cached_song:
                if cached_song.get("language"):
                    return str(cached_song["language"]).strip()
                c_det = detect_language(
                    f"{cached_song.get('title', '')} {cached_song.get('movie', '')} {cached_song.get('album', '')}",
                    cached_song.get("artist", ""),
                    query="",
                )
                if c_det:
                    return c_det
        except Exception:
            pass

    return ""


def _select_diverse_tracks(
    scored_candidates: List[tuple[float, dict]],
    limit: int,
    seed_artist: str = "",
) -> List[dict]:
    """
    Industry-level MMR-style diversity re-ranker:
      - Enforces canonical song-identity uniqueness (no duplicate songs/remixes/versions).
      - Caps each primary artist to at most 2 tracks per batch (unless pool is small).
      - Avoids placing the exact same primary artist or movie back-to-back.
      - Prefers a complementary peer artist for position #0 so the very next track feels fresh.
    """
    seed_primary = _primary_artist_key(seed_artist)
    pool = list(scored_candidates)
    selected: List[dict] = []
    selected_identities: List[str] = []
    artist_counts: Dict[str, int] = {}
    movie_counts: Dict[str, int] = {}

    def _pick_pass(enforce_caps: bool) -> None:
        nonlocal pool
        while len(selected) < limit and pool:
            best_idx = -1
            best_eff_score = -1e9
            prev_artist = _primary_artist_key(selected[-1].get("artist", "")) if selected else ""
            prev_movie = (selected[-1].get("movie") or selected[-1].get("album") or "").strip().lower() if selected else ""

            for idx, (base_s, cand) in enumerate(pool):
                c_title = cand.get("title") or cand.get("track_name") or ""
                c_artist = cand.get("artist") or cand.get("channel") or ""
                if any(is_same_song_or_version(c_title, st, c_artist) for st in selected_identities):
                    continue

                p_art = _primary_artist_key(c_artist)
                c_mov = (cand.get("movie") or cand.get("album") or "").strip().lower()
                if c_mov == c_title.strip().lower():
                    c_mov = ""

                if enforce_caps:
                    if p_art and artist_counts.get(p_art, 0) >= 2:
                        continue
                    if c_mov and movie_counts.get(c_mov, 0) >= 2:
                        continue

                eff = base_s
                if len(selected) == 0 and seed_primary and p_art == seed_primary:
                    eff -= 45.0  # Prefer a complementary peer artist for the immediate next track
                if p_art and prev_artist and p_art == prev_artist:
                    eff -= 60.0  # Separate identical artists
                elif p_art and artist_counts.get(p_art, 0) >= 1:
                    eff -= 20.0
                if c_mov and prev_movie and c_mov == prev_movie:
                    eff -= 30.0

                if eff > best_eff_score:
                    best_eff_score = eff
                    best_idx = idx

            if best_idx == -1:
                break

            _, chosen = pool.pop(best_idx)
            c_title = chosen.get("title") or chosen.get("track_name") or ""
            c_artist = chosen.get("artist") or chosen.get("channel") or ""
            p_art = _primary_artist_key(c_artist)
            c_mov = (chosen.get("movie") or chosen.get("album") or "").strip().lower()

            selected.append(chosen)
            selected_identities.append(c_title)
            if p_art:
                artist_counts[p_art] = artist_counts.get(p_art, 0) + 1
            if c_mov and c_mov != c_title.strip().lower():
                movie_counts[c_mov] = movie_counts.get(c_mov, 0) + 1

    _pick_pass(enforce_caps=True)
    if len(selected) < limit and pool:
        _pick_pass(enforce_caps=False)

    return selected[:limit]


def _is_b2_cached_id(vid: str) -> bool:
    """Fast O(1) L1 RAM check whether a track is already cached in Backblaze B2."""
    if not vid:
        return False
    val = b2_meta_l1_cache.get(vid)
    return bool(val and isinstance(val, dict))


def _seeded_jitter(seed_key: str, item_id: str, amplitude: float = 8.0) -> float:
    """Deterministic rotation jitter so queues/shelves rotate hourly/daily instead of repeating forever."""
    digest = hashlib.blake2b(f"{seed_key}:{item_id}".encode("utf-8"), digest_size=4).digest()
    raw = int.from_bytes(digest, "big") / 0xFFFFFFFF  # 0.0 .. 1.0
    return (raw * 2.0 - 1.0) * amplitude


def _filter_radio_pool(
    pool: List[dict],
    seed_video_id: str,
    seed_title: str,
    seed_artist: str,
    target_lang: str,
    exclude_ids: set[str],
    excluded_titles: List[str],
    limit: int,
) -> List[dict]:
    """Filter a cached or freshly scored pool against session exclusions, same-song rules, B2 preference, and language lock."""
    allow_non_orig = _is_non_original_version(seed_title)
    target_low = (target_lang or "").strip().lower()
    day_bucket = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H")
    scored_pairs: List[tuple[float, dict]] = []

    for idx, raw_t in enumerate(pool):
        if not isinstance(raw_t, dict):
            continue
        vid = raw_t.get("video_id")
        if not vid or vid == seed_video_id or vid in exclude_ids:
            continue
        c_title = raw_t.get("title") or raw_t.get("track_name") or ""
        c_artist = raw_t.get("artist") or raw_t.get("channel") or ""
        c_album = raw_t.get("album") or raw_t.get("movie") or ""
        if not allow_non_orig and _is_non_original_version(c_title, c_album):
            continue
        if seed_title and is_same_song_or_version(c_title, seed_title, c_artist, seed_artist):
            continue
        if any(is_same_song_or_version(c_title, ex_t, c_artist) for ex_t in excluded_titles):
            continue
        if target_low:
            if not _matches_category_language(raw_t, target_low):
                continue
            c_lang = detect_language(f"{c_title} {c_album}", c_artist, query="").lower()
            if c_lang and c_lang != target_low:
                continue
        score = float(raw_t.get("_radio_score", max(100.0 - idx * 2.0, 10.0)))
        # Prefer instant-playing Backblaze B2 cached tracks & rotate order across hours/days
        if _is_b2_cached_id(vid):
            score += 12.0
        score += _seeded_jitter(f"{seed_video_id}:{day_bucket}", vid, amplitude=9.0)
        cleaned = {k: v for k, v in raw_t.items() if k != "_radio_score"}
        scored_pairs.append((score, cleaned))

    return _select_diverse_tracks(scored_pairs, limit=limit, seed_artist=seed_artist)


async def get_song_radio(
    current_track: dict,
    user_id: Optional[str] = None,
    limit: int = 15,
    exclude_ids: Optional[Iterable[str]] = None,
    exclude_titles: Optional[Iterable[str]] = None,
) -> List[dict]:
    """
    Generate an industry-grade, continuous radio playlist based on the currently playing track.
    Combines:
      1. YTMusic Watch Radio + 'You might also like' + 'Similar artists' top songs.
      2. Peer / Complementary Artist Hits (for Spotify-like discovery & separation).
      3. Language-Locked Vibe / Genre / Movie Soundtrack Clusters.
      4. Collaborative Transition Markov Graph + User Affinity.
    Enforces strict song-identity deduplication, strict language consistency, and MMR diversity.
    """
    video_id = str(current_track.get("video_id") or "").strip()
    track_name = str(current_track.get("track_name") or current_track.get("title") or "").strip()
    artist = str(current_track.get("artist") or "").strip()
    movie = str(current_track.get("movie") or "").strip()

    db = database.db
    resolved_lang = await _resolve_seed_language(current_track, db)
    target_lang = resolved_lang.lower()

    excl_id_set = {str(x).strip() for x in (exclude_ids or []) if x and str(x).strip()}
    excl_title_list = [str(x).strip() for x in (exclude_titles or []) if x and str(x).strip()]

    # Softly exclude user's recently played tracks so the same songs stop repeating in every Queue
    if user_id and db is not None:
        try:
            from bson import ObjectId
            if ObjectId.is_valid(user_id):
                recent_cursor = db.listening_history.find(
                    {"user_id": ObjectId(user_id)},
                    {"video_id": 1},
                ).sort("played_at", -1).limit(25)
                recent_docs = await recent_cursor.to_list(length=25)
                for rdoc in recent_docs:
                    rv = str(rdoc.get("video_id") or "").strip()
                    if rv and rv != video_id:
                        excl_id_set.add(rv)
        except Exception:
            pass

    # Check v5 cache (stores up to 30 scored candidates; filtered dynamically per session).
    # v5 adds authoritative JioSaavn regional-language verification so dubbed singles lacking
    # language markers on YTMusic (e.g. Kannada 'Niddayanu Maratidda') never leak into Telugu queues.
    cache_key = f"radio_v5:{video_id}:{target_lang or 'auto'}"
    if db is not None and video_id:
        try:
            cached = await db.recommendation_cache.find_one({
                "_id": cache_key,
                "cached_at": {"$gt": datetime.now(timezone.utc) - timedelta(hours=2)}
            })
            if cached and cached.get("tracks") and len(cached["tracks"]) >= 6:
                eff_lang = target_lang or str(cached.get("language") or "").lower()
                filtered_cached = _filter_radio_pool(
                    cached["tracks"],
                    seed_video_id=video_id,
                    seed_title=track_name,
                    seed_artist=artist,
                    target_lang=eff_lang,
                    exclude_ids=excl_id_set,
                    excluded_titles=excl_title_list,
                    limit=limit,
                )
                if len(filtered_cached) >= min(limit, 5):
                    return filtered_cached
        except Exception:
            pass

    # Clean artist name to remove record labels
    clean_artist = artist if artist.lower() not in [
        "think music", "aditya music", "t-series", "sony music", "saregama", "lahari music", "wave music"
    ] else ""

    async def _safe_cluster():
        if not video_id:
            return {"watch_tracks": [], "you_might_like": [], "similar_artists": []}
        try:
            return await asyncio.wait_for(get_radio_cluster(video_id, max_results=25), timeout=8.0)
        except Exception as e:
            logger.warning(f"Radio cluster timeout/error for {video_id}: {e}")
            return {"watch_tracks": [], "you_might_like": [], "similar_artists": []}

    async def _safe_yt_search(q: str, max_res: int) -> List[dict]:
        if not q:
            return []
        try:
            return await asyncio.wait_for(
                search_youtube(q, max_results=max_res, filter_mode="song", expand_albums=False),
                timeout=6.0,
            )
        except Exception as e:
            logger.debug(f"Radio search timeout/error for '{q}': {e}")
            return []

    async def _get_graph_candidates() -> List[dict]:
        if db is None or not video_id:
            return []
        try:
            node = await db.recommendation_graph.find_one({"track_id": video_id})
            if node and node.get("edges"):
                edges = sorted(node["edges"], key=lambda x: x.get("weight", 0), reverse=True)[:8]
                target_ids = [e["target"] for e in edges]
                tracks = []
                cursor = db.song_cache.find({"_id": {"$in": target_ids}})
                docs = await cursor.to_list(length=len(target_ids))
                for doc in docs:
                    tid = doc.pop("_id", None)
                    doc["video_id"] = tid
                    if is_valid_single_song(doc):
                        tracks.append(doc)
                return tracks
        except Exception:
            pass
        return []

    async def _get_user_affinity_candidates() -> List[dict]:
        if db is None or not user_id:
            return []
        try:
            from bson import ObjectId
            if not ObjectId.is_valid(user_id):
                return []
            u_oid = ObjectId(user_id)
            liked_cursor = db.liked_songs.find({"user_id": u_oid}).sort("liked_at", -1).limit(15)
            liked_docs = await liked_cursor.to_list(length=15)
            out: List[dict] = []
            for doc in liked_docs:
                vid = doc.get("video_id")
                if not vid or vid == video_id:
                    continue
                t_obj = {
                    "video_id": vid,
                    "title": doc.get("title") or "",
                    "track_name": doc.get("title") or "",
                    "artist": doc.get("artist") or "",
                    "movie": doc.get("movie") or "",
                    "language": doc.get("language") or "",
                    "subtitle": doc.get("subtitle") or "",
                    "duration": doc.get("duration") or 0,
                    "thumbnail": "" if ("ytimg.com" in (doc.get("thumbnail") or "").lower() or "img.youtube.com" in (doc.get("thumbnail") or "").lower()) else (doc.get("thumbnail") or ""),
                    "is_official": True,
                }
                if is_valid_single_song(t_obj):
                    out.append(t_obj)
            return out
        except Exception:
            return []

    artist_q = f"{clean_artist} {resolved_lang} hit songs".strip() if clean_artist else ""
    movie_q = f"{movie} {resolved_lang} songs".strip() if (movie and movie.lower() != track_name.lower()) else ""
    vibe_q = _infer_vibe_query(resolved_lang, clean_artist, movie, track_name)

    # === FAN OUT PRIMARY CANDIDATE GENERATORS IN PARALLEL ===
    tasks = [
        _safe_cluster(),
        _safe_yt_search(artist_q, 8),
        _safe_yt_search(movie_q, 6),
        _safe_yt_search(vibe_q, 12),
        get_trending_tracks(target_lang, 12) if target_lang in CATEGORY_TARGET_LANGUAGE else asyncio.sleep(0, result=[]),
        _get_graph_candidates(),
        _get_user_affinity_candidates(),
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    cluster = results[0] if isinstance(results[0], dict) else {"watch_tracks": [], "you_might_like": [], "similar_artists": [], "seed_year": None}
    watch_tracks = cluster.get("watch_tracks") or []
    you_might_like = cluster.get("you_might_like") or []
    similar_artists = cluster.get("similar_artists") or []

    # Resolve seed release year for era coherence (prefer explicit -> cluster seed -> median of watch radio)
    seed_year = _extract_year_int(current_track.get("year")) or _extract_year_int(cluster.get("seed_year"))
    if seed_year is None and watch_tracks:
        sample_years = sorted(
            yr for yr in (_extract_year_int(wt.get("year")) for wt in watch_tracks[:6]) if yr is not None
        )
        if sample_years:
            seed_year = sample_years[len(sample_years) // 2]

    seed_is_classic = bool((seed_year is not None and seed_year < 1995) or _CLASSIC_ERA_ARTISTS_RE.search(artist))
    seed_is_dubbed = bool(target_lang and is_dubbed_album_marker(movie, target_lang))
    norm_seed_movie = _normalize_lang_match_text(movie, strip_languages=True) if (movie and movie.lower() != track_name.lower()) else ""

    artist_tracks = results[1] if isinstance(results[1], list) else []
    movie_tracks = results[2] if isinstance(results[2], list) else []
    vibe_tracks = results[3] if isinstance(results[3], list) else []
    trending_shelf = results[4] if isinstance(results[4], list) else []
    graph_tracks = results[5] if isinstance(results[5], list) else []
    affinity_tracks = results[6] if isinstance(results[6], list) else []

    # If seed language was completely unknown, infer consensus language from watch/you_might_like tracks
    if not target_lang:
        lang_votes: Dict[str, int] = {}
        for sample in (you_might_like + watch_tracks)[:10]:
            s_title = sample.get("title") or ""
            s_art = sample.get("artist") or ""
            s_alb = sample.get("album") or sample.get("movie") or ""
            d_lang = detect_language(f"{s_title} {s_alb}", s_art, query="")
            if d_lang:
                lang_votes[d_lang.lower()] = lang_votes.get(d_lang.lower(), 0) + 1
        if lang_votes:
            top_l, top_cnt = max(lang_votes.items(), key=lambda x: x[1])
            if top_cnt >= 2:
                target_lang = top_l
                resolved_lang = top_l.capitalize()

    # Fetch top songs from top 2 complementary similar artists (if available) for Spotify-like variety
    peer_artist_tracks: List[dict] = []
    if similar_artists:
        peer_tasks = []
        for sa in similar_artists:
            sa_name = sa.get("name") or ""
            sa_bid = sa.get("browse_id") or ""
            if not sa_bid or (clean_artist and _artists_overlap(clean_artist, sa_name)):
                continue
            peer_tasks.append(asyncio.wait_for(get_artist_top_songs(sa_bid, max_results=5), timeout=2.5))
            if len(peer_tasks) >= 2:
                break
        if peer_tasks:
            peer_res = await asyncio.gather(*peer_tasks, return_exceptions=True)
            for pr in peer_res:
                if isinstance(pr, list):
                    peer_artist_tracks.extend(pr)

    # Normalize lean trending shelf tracks (they have id, title, subtitle)
    normalized_trending: List[dict] = []
    for lt in trending_shelf:
        if not isinstance(lt, dict):
            continue
        vid = lt.get("video_id") or lt.get("id")
        if not vid:
            continue
        sub = str(lt.get("subtitle") or "")
        sub_parts = [p.strip() for p in sub.split("•")] if "•" in sub else [sub]
        raw_artist = str(lt.get("artist") or "").strip()
        if not raw_artist and len(sub_parts) == 1:
            raw_artist = sub_parts[0]
        normalized_trending.append({
            "video_id": vid,
            "title": lt.get("title") or "",
            "track_name": lt.get("title") or "",
            "movie": lt.get("movie") or (sub_parts[0] if len(sub_parts) > 1 else ""),
            "language": resolved_lang or (sub_parts[1] if len(sub_parts) > 1 else ""),
            "artist": raw_artist,
            "subtitle": sub,
            "thumbnail": "" if ("ytimg.com" in (lt.get("thumbnail") or "").lower() or "img.youtube.com" in (lt.get("thumbnail") or "").lower()) else (lt.get("thumbnail") or ""),
            "is_official": True,
            "is_art_track": True,
        })

    # === SCORE & FILTER CANDIDATES ===
    candidates: Dict[str, dict] = {}
    scores: Dict[str, float] = {}
    lang_confirmed: Dict[str, bool] = {}
    has_song_specific_signal: Dict[str, bool] = {}

    allow_non_orig_seed = _is_non_original_version(track_name)
    is_regional_indian = target_lang in _REGIONAL_INDIAN_LANGUAGES

    def _rotate_for_seed(items: List[dict]) -> List[dict]:
        """Deterministically rotate fallback pools per seed song so different songs never get identical order."""
        if not items or len(items) <= 1 or not video_id:
            return list(items)
        import hashlib
        digest = hashlib.blake2b(video_id.encode("utf-8", errors="ignore"), digest_size=4).digest()
        offset = int.from_bytes(digest, "big") % len(items)
        return list(items[offset:]) + list(items[:offset])

    def _process_track(
        t: dict,
        base_score: float,
        reason: str,
        language_corroborated: bool = False,
        rank_bonus: float = 0.0,
        is_generic_fallback: bool = False,
    ) -> None:
        if not t or not isinstance(t, dict):
            return
        vid = t.get("video_id") or t.get("id")
        if not vid or vid == video_id:
            return

        duration = int(t.get("duration") or 0)
        if duration > MAX_SONG_DURATION or (0 < duration < MIN_SONG_DURATION):
            return
        if t.get("track_type") == "playlist":
            return

        title = t.get("title") or t.get("track_name") or ""
        uploader = t.get("artist") or t.get("uploader") or t.get("channel") or ""
        album = t.get("album") or t.get("movie") or ""

        if is_compilation_or_junk(title, duration):
            return
        if is_compilation_album(album):
            return
        if is_unofficial_source(uploader):
            return
        if not allow_non_orig_seed and _is_non_original_version(title, album):
            return
        if track_name and is_same_song_or_version(title, track_name, uploader, artist):
            return

        # Era / Release Year Coherence Gate: prevent classic oldies from disrupting modern queues (and vice versa)
        cand_year = _extract_year_int(t.get("year"))
        era_adj = 0.0
        if not seed_is_classic:
            if cand_year is not None:
                if seed_year is not None and seed_year >= 2000:
                    delta = cand_year - seed_year
                    if cand_year < 1995 or delta < -18:
                        return
                    if abs(delta) <= 5:
                        era_adj = 18.0
                    elif abs(delta) <= 10:
                        era_adj = 10.0
                    elif delta < -10:
                        era_adj = -18.0
                elif cand_year < 1995:
                    return
            elif _CLASSIC_ERA_ARTISTS_RE.search(uploader):
                return
        elif seed_year is not None and seed_year < 1995 and cand_year is not None:
            if cand_year >= 2008 or abs(cand_year - seed_year) > 20:
                return
            if abs(cand_year - seed_year) <= 10:
                era_adj = 18.0

        # Strict Language Consistency Gate
        own_lang = detect_language(f"{title} {album}", uploader, query="").lower()
        sub_lang = detect_language(str(t.get("subtitle") or ""), "", query="").lower()
        explicit_t_lang = str(t.get("language") or "").strip().lower()
        cand_lang = own_lang or sub_lang or explicit_t_lang

        if target_lang:
            if not _matches_category_language(t, target_lang):
                return
            if cand_lang and cand_lang != target_lang:
                return

        is_confirmed = False
        if not target_lang:
            is_confirmed = True
        elif cand_lang == target_lang:
            is_confirmed = True
        elif language_corroborated:
            is_confirmed = True
        elif target_lang == "english" and not _CATEGORY_NON_SCRIPT_RANGES["english"].search(f"{title} {uploader} {album}"):
            is_confirmed = True

        # Check corroboration / upgrade existing candidate
        if vid not in candidates:
            entry = dict(t)
            entry["video_id"] = vid
            entry["vibe_reason"] = reason
            if target_lang and not entry.get("language") and is_confirmed:
                entry["language"] = resolved_lang
            candidates[vid] = entry
            scores[vid] = base_score + rank_bonus
            lang_confirmed[vid] = is_confirmed
            has_song_specific_signal[vid] = not is_generic_fallback
        else:
            # Never double-score generic fallback sources (vibe + trending) against each other
            # or let them inflate themselves above song-specific tracks.
            if not is_generic_fallback and has_song_specific_signal.get(vid):
                scores[vid] += base_score * 0.65 + 15.0  # Consensus boost across song-specific signals
            elif not is_generic_fallback and not has_song_specific_signal.get(vid):
                # Promote previously generic candidate to song-specific
                scores[vid] = max(scores[vid], base_score + rank_bonus) + 12.0
                candidates[vid]["vibe_reason"] = reason
                has_song_specific_signal[vid] = True
            if is_confirmed:
                lang_confirmed[vid] = True
                if target_lang and not candidates[vid].get("language"):
                    candidates[vid]["language"] = resolved_lang
            return  # Don't double-count static metadata bonuses

        if t.get("is_art_track") or t.get("source") in ("ytmusic", "ytmusic_watch", "ytmusic_you_might_like", "ytmusic_similar_artist"):
            scores[vid] += 25.0
        if is_official_music_source(uploader, title) or t.get("is_official"):
            scores[vid] += 30.0
        if MIN_SONG_DURATION <= duration <= IDEAL_SONG_DURATION_MAX:
            scores[vid] += 15.0

        if target_lang:
            if cand_lang == target_lang:
                scores[vid] += 55.0
            elif is_confirmed:
                scores[vid] += 30.0
            elif is_regional_indian:
                scores[vid] -= 35.0  # Uncorroborated cross-lingual candidate

        if clean_artist and _artists_overlap(clean_artist, uploader):
            scores[vid] += 8.0
        if movie and movie.lower() != track_name.lower() and movie.lower() in f"{album} {title}".lower():
            scores[vid] += 12.0
        if era_adj:
            scores[vid] += era_adj
        if target_lang and not seed_is_dubbed and is_dubbed_album_marker(album, target_lang):
            scores[vid] -= 22.0  # Prefer native originals over dubbed soundtracks

    # --- Tier 1: Song-specific signals (always preferred) ---
    # watch_tracks is YTMusic's true acoustic/mood/era radio continuation — rank it highest.
    for idx, t in enumerate(watch_tracks):
        _process_track(t, 66.0, "Similar Vibe", language_corroborated=False, rank_bonus=max(0.0, 14.0 - idx * 0.6))

    # you_might_like can mix regional trending/folk/mass tracks — demote below watch_tracks.
    for idx, t in enumerate(you_might_like):
        _process_track(t, 38.0, "You Might Also Like", language_corroborated=False, rank_bonus=max(0.0, 8.0 - idx * 0.5))

    for idx, t in enumerate(peer_artist_tracks):
        _process_track(t, 46.0, "Similar Artist", language_corroborated=(target_lang == "english"), rank_bonus=max(0.0, 6.0 - idx * 0.5))

    for t in graph_tracks:
        _process_track(t, 44.0, "Listeners Also Played", language_corroborated=False)

    for t in artist_tracks:
        _process_track(t, 38.0, f"More by {clean_artist or 'Artist'}", language_corroborated=bool(resolved_lang))

    # Only keep movie search tracks whose album/movie actually matches the seed movie
    # (prevents unrelated movies/devotionals sharing partial words like 'Tholi Prema Katha' or 'Sita Kalyana').
    for t in movie_tracks:
        if norm_seed_movie:
            c_alb = t.get("album") or t.get("movie") or ""
            norm_c_alb = _normalize_lang_match_text(c_alb, strip_languages=True)
            if not norm_c_alb or norm_c_alb != norm_seed_movie:
                continue
        _process_track(t, 36.0, f"From {movie}", language_corroborated=bool(resolved_lang))

    for t in affinity_tracks:
        _process_track(t, 28.0, "From Your Likes", language_corroborated=False)

    # --- Tier 2: Generic fallback pools (demoted & seed-rotated so they never replicate identically) ---
    song_specific_count = sum(1 for ok in has_song_specific_signal.values() if ok)
    min_desired_pool = max(limit, 12)

    if song_specific_count < min_desired_pool:
        for idx, t in enumerate(_rotate_for_seed(vibe_tracks)):
            _process_track(
                t,
                16.0,
                f"{resolved_lang or 'Top'} Vibe Mix",
                language_corroborated=True,
                rank_bonus=max(0.0, 5.0 - idx * 0.4),
                is_generic_fallback=True,
            )

    if len(candidates) < min_desired_pool:
        for idx, t in enumerate(_rotate_for_seed(normalized_trending)):
            _process_track(
                t,
                8.0,
                f"Trending in {resolved_lang or 'Music'}",
                language_corroborated=True,
                rank_bonus=max(0.0, 4.0 - idx * 0.3),
                is_generic_fallback=True,
            )

    # Keep song-specific candidates strictly ahead of generic fallbacks unless confirmed filtering requires fallback
    confirmed_vids = [vid for vid, ok in lang_confirmed.items() if ok]
    if is_regional_indian and len(confirmed_vids) >= min(limit, 6):
        eligible_vids = confirmed_vids
    else:
        eligible_vids = list(scores.keys())

    # Sort by (is_song_specific desc, score desc) so generic trending/vibe tracks never overtake song-specific picks
    pool_pairs = sorted(
        [(scores[vid], candidates[vid]) for vid in eligible_vids],
        key=lambda x: (1 if has_song_specific_signal.get(x[1]["video_id"]) else 0, x[0]),
        reverse=True,
    )

    # Authoritative regional-language verification (catches Kannada/Tamil/Hindi dubbed singles
    # that share a Telugu composer like Thaman S / DSP or movie title like Aravinda Sametha).
    raw_pool_tracks = [trk for _, trk in pool_pairs[:30]]
    score_by_vid = {trk["video_id"]: sc for sc, trk in pool_pairs[:30] if trk.get("video_id")}
    if is_regional_indian and raw_pool_tracks:
        raw_pool_tracks = await verify_candidates_language(
            raw_pool_tracks,
            target_lang=resolved_lang or target_lang.capitalize(),
            max_check=min(len(raw_pool_tracks), max(limit * 2, 24)),
            total_timeout=2.5,
        )

    # Save enriched candidate pool (up to 30 tracks) to MongoDB cache ONLY when healthy song-specific radio data exists
    cached_pool: List[dict] = []
    for trk in raw_pool_tracks:
        entry = dict(trk)
        entry["_radio_score"] = round(score_by_vid.get(trk.get("video_id"), 0.0), 2)
        cached_pool.append(entry)

    cluster_source_count = len(watch_tracks) + len(you_might_like) + len(peer_artist_tracks) + len(graph_tracks)
    is_cacheable_radio = cluster_source_count >= 4 and len(cached_pool) >= 6

    if db is not None and video_id and is_cacheable_radio:
        try:
            await db.recommendation_cache.update_one(
                {"_id": cache_key},
                {
                    "$set": {
                        "video_id": video_id,
                        "language": resolved_lang,
                        "tracks": cached_pool,
                        "cached_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True
            )
        except Exception:
            pass

    return _filter_radio_pool(
        cached_pool,
        seed_video_id=video_id,
        seed_title=track_name,
        seed_artist=artist,
        target_lang=target_lang,
        exclude_ids=excl_id_set,
        excluded_titles=excl_title_list,
        limit=limit,
    )


CORE_FEED_SECTIONS = ("trending", "telugu", "hindi", "english", "lofi")


def _is_valid_feed_track(track: Any) -> bool:
    """Validate both raw YouTube track dicts and already-serialized lean tracks."""
    if not isinstance(track, dict):
        return False
    # Lean tracks ({id, title, subtitle}) were already vetted by strict_official before serialization.
    if "id" in track and "title" in track and not any(
        k in track for k in ("artist", "uploader", "channel", "video_id", "is_official")
    ):
        return bool(track.get("id")) and not is_compilation_or_junk(str(track.get("title") or ""), 0)
    return is_valid_single_song(track, strict_official=True)


def _split_artists(artist: str) -> List[str]:
    """Split a multi-artist credit string into clean individual artist names."""
    if not artist:
        return []
    cleaned = str(artist).strip()
    if cleaned.lower() in ("unknown", "unknown artist", "wave music", "various artists", ""):
        return []
    parts = re.split(r"\s*(?:,|&|\bfeat\.?|\bft\.?|\bx\b|\|)\s*", cleaned, flags=re.IGNORECASE)
    return [p.strip() for p in parts if len(p.strip()) >= 2 and p.strip().lower() not in ("unknown", "unknown artist", "wave music", "various artists")]


def _extract_primary_artist(artist: str) -> str:
    """Extract the clean primary artist name from multi-artist strings."""
    artists = _split_artists(artist)
    return artists[0] if artists else ""


def _track_id(track: Any) -> str:
    if not isinstance(track, dict):
        return ""
    return str(track.get("id") or track.get("video_id") or "").strip()


def _is_duplicate_of_trending(for_you: Any, trending: Any) -> bool:
    """Return True if for_you is a copy or heavy overlap of trending hits."""
    if not isinstance(for_you, list) or not isinstance(trending, list):
        return False
    fy_ids = [_track_id(t) for t in for_you if _track_id(t)]
    tr_ids = [_track_id(t) for t in trending if _track_id(t)]
    if not fy_ids or not tr_ids:
        return False
    prefix_len = min(len(fy_ids), len(tr_ids), 4)
    if prefix_len >= 2 and fy_ids[:prefix_len] == tr_ids[:prefix_len]:
        return True
    tr_set = set(tr_ids[:10])
    overlap = sum(1 for tid in fy_ids if tid in tr_set)
    return len(fy_ids) >= 3 and (overlap / len(fy_ids)) >= 0.7


def _is_complete_home_feed(feed_data: Optional[Dict[str, Any]]) -> bool:
    """Return True only when all core home feed shelves are populated and for_you is distinct from trending."""
    if not isinstance(feed_data, dict):
        return False
    if not all(bool(feed_data.get(sec)) for sec in CORE_FEED_SECTIONS):
        return False
    if _is_duplicate_of_trending(feed_data.get("for_you"), feed_data.get("trending")):
        return False
    return True


# =====================================================================
# 3. PERSONALIZED CONTEXTUAL HOME FEED
# =====================================================================

async def get_personalized_home_feed(user_id: Optional[str] = None, hour: Optional[int] = None) -> dict:
    """
    Generate dynamic, contextual home feed sections:
      - time_context: Morning/Afternoon/Evening/Night greeting & mood.
      - mood_mix: Tracks curated for the current time slot.
      - for_you: Personalized tracks based on user's top played artists/languages.
      - trending: Global trending hits.
      - categories: Browse categories.
    """
    time_ctx = get_time_of_day_context(hour=hour)
    slot = time_ctx["slot"]
    now_bucket = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H")
    cache_key = f"home_feed:{user_id or 'anon'}:{slot}:{now_bucket}"
    cached = home_feed_cache.get(cache_key)
    if cached is not None and _is_complete_home_feed(cached):
        refreshed = dict(cached)
        refreshed["time_context"] = to_lean_context(time_ctx)
        return refreshed

    db = database.db

    preferred_lang = "Telugu"

    # Analyze user's history if authenticated (larger window to avoid repeating recent plays)
    top_artist = ""
    top_artists: List[str] = []
    recent_played_ids: set[str] = set()
    if user_id and db is not None:
        try:
            from bson import ObjectId
            user_obj_id = ObjectId(user_id) if ObjectId.is_valid(user_id) else None
            if user_obj_id:
                user_doc = await db.users.find_one({"_id": user_obj_id})
                if user_doc and user_doc.get("settings", {}).get("language_preference"):
                    prefs = user_doc["settings"]["language_preference"]
                    if prefs and isinstance(prefs, list):
                        preferred_lang = prefs[0]

                # Query listening_history collection with user ObjectId
                cursor = db.listening_history.find(
                    {"user_id": user_obj_id},
                    {"video_id": 1, "language": 1, "artist": 1, "played_at": 1},
                ).sort("played_at", -1).limit(60)
                history = await cursor.to_list(length=60)
                if history:
                    lang_counts = {}
                    artist_counts = {}
                    for h in history:
                        hv = str(h.get("video_id") or "").strip()
                        if hv:
                            recent_played_ids.add(hv)
                        l = h.get("language")
                        if l:
                            lang_counts[l] = lang_counts.get(l, 0) + 1
                        a = h.get("artist")
                        for single_artist in _split_artists(a):
                            artist_counts[single_artist] = artist_counts.get(single_artist, 0) + 1

                    if lang_counts:
                        preferred_lang = max(lang_counts.keys(), key=lambda k: lang_counts[k])
                    if artist_counts:
                        top_artists = [
                            k for k, _ in sorted(artist_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
                        ]
                        # Rotate among top 5 artists per hour/day bucket so Made For You stays fresh
                        seed_digest = hashlib.blake2b(
                            f"{user_id}:{now_bucket}:{slot}".encode("utf-8"),
                            digest_size=2,
                        ).digest()
                        top_artist = top_artists[int.from_bytes(seed_digest, "big") % len(top_artists)]
        except Exception as e:
            logger.debug(f"User profile inference error: {e}")

    # Build clean, label-free queries so YTMusic song search never matches unrelated
    # artists/albums sharing a label token (e.g. "Aditya Music" -> "Aditya Rikhari").
    slot_keyword_map = {
        "morning": "melody",
        "afternoon": "hit",
        "evening": "trending",
        "night": "melody",
    }
    mood_kw = slot_keyword_map.get(slot, "hit")
    if preferred_lang == "Telugu":
        mood_query = f"telugu {mood_kw} songs"
        for_you_query = f"{top_artist} telugu songs" if top_artist else "telugu hit songs"
    elif preferred_lang == "Tamil":
        mood_query = f"tamil {mood_kw} songs"
        for_you_query = f"{top_artist} tamil songs" if top_artist else "tamil hit songs"
    elif preferred_lang == "Hindi":
        mood_query = f"hindi bollywood {mood_kw} songs"
        for_you_query = f"{top_artist} hindi songs" if top_artist else "bollywood hindi hit songs"
    else:
        mood_query = f"{preferred_lang.lower()} {mood_kw} songs"
        for_you_query = f"{top_artist} songs" if top_artist else f"{preferred_lang.lower()} hit songs"

    async def _safe_search(query: str, max_results: int = 12) -> List[dict]:
        try:
            return await asyncio.wait_for(
                search_youtube(query, max_results=max_results, filter_mode="song", expand_albums=False),
                timeout=6.5
            )
        except Exception as e:
            logger.debug(f"Home feed section search timeout/error for '{query}': {e}")
            return []

    mood_task = _safe_search(mood_query, 12)
    for_you_task = _safe_search(for_you_query, 12)
    trending_task = get_trending_tracks("trending", 10)
    telugu_task = get_trending_tracks("telugu", 10)
    hindi_task = get_trending_tracks("hindi", 10)
    english_task = get_trending_tracks("english", 10)
    lofi_task = get_trending_tracks("lofi", 10)

    results = await asyncio.gather(
        mood_task, for_you_task, trending_task, telugu_task, hindi_task, english_task, lofi_task,
        return_exceptions=True
    )

    pref_cat = preferred_lang.lower() if preferred_lang else ""
    mood_tracks = [
        t for t in results[0]
        if is_valid_single_song(t, strict_official=True) and _matches_category_language(t, pref_cat)
    ] if isinstance(results[0], list) else []
    for_you_tracks = [
        t for t in results[1]
        if is_valid_single_song(t, strict_official=True) and _matches_category_language(t, pref_cat)
    ] if isinstance(results[1], list) else []
    # Note: get_trending_tracks() already enforces _matches_category_language() per category.
    trending_tracks = [t for t in results[2] if _is_valid_feed_track(t)] if isinstance(results[2], list) else []
    telugu_tracks = [t for t in results[3] if _is_valid_feed_track(t)] if isinstance(results[3], list) else []
    hindi_tracks = [t for t in results[4] if _is_valid_feed_track(t)] if isinstance(results[4], list) else []
    english_tracks = [t for t in results[5] if _is_valid_feed_track(t)] if isinstance(results[5], list) else []
    lofi_tracks = [t for t in results[6] if _is_valid_feed_track(t)] if isinstance(results[6], list) else []

    # Build a distinct, fresh Made For You mix:
    # - Exclude recently played tracks (so songs like Cheliya Cheliya / Chiru Chiru rotate out)
    # - Prefer instant-playing Backblaze B2 cached tracks from our 2,435+ catalog
    # - Shuffle/rotate deterministically per hour/day bucket for continuous freshness
    for_you_is_fallback = False
    trending_head_ids = {_track_id(t) for t in trending_tracks[:6] if _track_id(t)}
    seen_fy_ids = set()
    distinct_for_you = []
    artist_cap = 4 if top_artist else 10
    rng = random.Random(f"{user_id or 'anon'}:{now_bucket}:{slot}")

    def _is_eligible_fy(t: dict, allow_recent: bool = False) -> bool:
        tid = _track_id(t)
        if not tid or tid in seen_fy_ids or tid in trending_head_ids:
            return False
        if not allow_recent and tid in recent_played_ids:
            return False
        return True

    # 1. Fresh artist-matched tracks (preferring B2-cached first)
    fy_sorted = sorted(
        list(for_you_tracks),
        key=lambda t: (1 if _is_b2_cached_id(_track_id(t)) else 0, rng.random()),
        reverse=True,
    )
    for t in fy_sorted:
        if _is_eligible_fy(t):
            seen_fy_ids.add(_track_id(t))
            distinct_for_you.append(t)
            if len(distinct_for_you) >= artist_cap:
                break

    # 2. Sample up to 6 fresh instant-playing B2-cached songs matching user's language
    if db is not None and len(distinct_for_you) < 10:
        try:
            lang_q = {"language": pref_cat} if pref_cat in ("telugu", "hindi", "tamil", "english", "kannada", "malayalam") else {}
            b2_match = {"object_key": {"$exists": True, "$ne": ""}, **lang_q}
            b2_sample = await db.b2_track_cache.aggregate([
                {"$match": b2_match},
                {"$sample": {"size": 45}},
                {"$project": {"_id": 1, "title": 1, "artist": 1, "content_type": 1, "language": 1}},
            ]).to_list(length=45)
            for doc in b2_sample:
                vid = str(doc.get("_id") or "").strip()
                if not vid or vid in seen_fy_ids or vid in trending_head_ids or vid in recent_played_ids:
                    continue
                d_title = str(doc.get("title") or "Unknown").strip()
                d_artist = str(doc.get("artist") or "").strip()
                d_lang_raw = str(doc.get("language") or preferred_lang).strip()
                # Reject cross-language tracks from pan-India YouTube Music playlists (e.g. Hindi "Ranjha" in Telugu)
                candidate = {
                    "video_id": vid,
                    "title": d_title,
                    "artist": d_artist,
                    "movie": "",
                    "language": d_lang_raw.title(),
                    "is_b2_cached": True,
                }
                if pref_cat:
                    detected = detect_language(d_title, d_artist, query="").lower()
                    if detected and detected != pref_cat:
                        continue
                    if not _matches_category_language(candidate, pref_cat):
                        continue
                seen_fy_ids.add(vid)
                distinct_for_you.append(candidate)
                if len(distinct_for_you) >= 10:
                    break
        except Exception as e:
            logger.debug(f"B2 Made For You sample skipped: {e}")

    # 3. Fill remaining slots from category pools (excluding recently played)
    if len(distinct_for_you) < 12:
        for_you_is_fallback = len(distinct_for_you) == 0
        lang_pool_map = {
            "telugu": [telugu_tracks, mood_tracks, lofi_tracks, hindi_tracks, english_tracks],
            "hindi": [hindi_tracks, mood_tracks, lofi_tracks, telugu_tracks, english_tracks],
            "english": [english_tracks, lofi_tracks, mood_tracks, hindi_tracks, telugu_tracks],
            "tamil": [mood_tracks, lofi_tracks, telugu_tracks, hindi_tracks, english_tracks],
        }
        pools = lang_pool_map.get(
            pref_cat,
            [mood_tracks, telugu_tracks, lofi_tracks, hindi_tracks, english_tracks],
        )
        for pool in pools:
            shuffled_pool = sorted(
                list(pool),
                key=lambda t: (1 if _is_b2_cached_id(_track_id(t)) else 0, rng.random()),
                reverse=True,
            )
            for t in shuffled_pool:
                if _is_eligible_fy(t):
                    seen_fy_ids.add(_track_id(t))
                    distinct_for_you.append(t)
                if len(distinct_for_you) >= 12:
                    break
            if len(distinct_for_you) >= 12:
                break

    # 4. Last-resort fallback: allow recently played only if shelf is still sparse
    if len(distinct_for_you) < 6:
        for t in for_you_tracks + telugu_tracks + trending_tracks:
            if _is_eligible_fy(t, allow_recent=True):
                seen_fy_ids.add(_track_id(t))
                distinct_for_you.append(t)
            if len(distinct_for_you) >= 12:
                break

    for_you_tracks = distinct_for_you[:12]

    # Fallback for mood_mix if personalized mood query timed out
    if not mood_tracks:
        mood_tracks = telugu_tracks[:10] or lofi_tracks[:10] or trending_tracks[:10]
    if not for_you_tracks:
        for_you_is_fallback = True
        for_you_tracks = telugu_tracks[:10] or hindi_tracks[:10] or trending_tracks[6:10] or trending_tracks[:6]

    feed_data = to_lean_feed({
        "time_context": time_ctx,
        "mood_mix": mood_tracks,
        "for_you": for_you_tracks,
        "trending": trending_tracks,
        "telugu": telugu_tracks,
        "hindi": hindi_tracks,
        "english": english_tracks,
        "lofi": lofi_tracks,
        "categories": CATEGORIES,
        "preferred_language": preferred_lang,
    })
    cacheable = _is_complete_home_feed(feed_data) and not for_you_is_fallback
    ttl = 1800.0 if cacheable else 60.0
    home_feed_cache.set(cache_key, feed_data, ttl=ttl)
    return feed_data


# =====================================================================
# 4. TRENDING TRACKS & GRAPH CO-LISTEN RECORDING
# =====================================================================

async def get_trending_tracks(category: str = "trending", limit: int = 15) -> List[dict]:
    """Get trending tracks for a given category with dual L1 RAM and MongoDB caching."""
    cache_key = f"feed_v2:{category}:{limit}"

    # 1. Fast in-memory L1 check (< 0.01ms)
    l1_cached = trending_l1_cache.get(cache_key)
    if l1_cached is not None:
        return [dict(t) for t in l1_cached]

    db = database.db

    # 2. Fast MongoDB cache check (24 hour TTL)
    if db is not None:
        try:
            cached = await db.recommendation_cache.find_one({
                "_id": cache_key,
                "cached_at": {"$gt": datetime.now(timezone.utc) - timedelta(hours=24)}
            })
            if cached and cached.get("tracks"):
                valid_cached = [
                    t for t in cached["tracks"]
                    if _is_valid_feed_track(t) and _matches_category_language(t, category)
                ]
                if len(valid_cached) >= min(limit, 5):
                    res = to_lean_tracks(valid_cached, limit=limit)
                    trending_l1_cache.set(cache_key, res, ttl=3600.0)
                    return [dict(t) for t in res]
        except Exception:
            pass

    cat_info = next((c for c in CATEGORIES if c["id"] == category), CATEGORIES[0])
    query = cat_info["query"]
    try:
        raw_tracks = await asyncio.wait_for(
            search_youtube(query, max_results=max(limit * 2, 20), filter_mode="song", expand_albums=False),
            timeout=5.0
        )
    except Exception as e:
        logger.debug(f"Trending tracks search timeout/error for '{category}': {e}")
        raw_tracks = []

    filtered = [
        t for t in raw_tracks
        if is_valid_single_song(t, strict_official=True) and _matches_category_language(t, category)
    ]
    tracks = to_lean_tracks(filtered[:limit])

    if tracks:
        trending_l1_cache.set(cache_key, tracks, ttl=3600.0)
        if db is not None:
            try:
                await db.recommendation_cache.update_one(
                    {"_id": cache_key},
                    {
                        "$set": {
                            "category": category,
                            "tracks": tracks,
                            "cached_at": datetime.now(timezone.utc),
                        }
                    },
                    upsert=True
                )
            except Exception:
                pass

    return tracks


async def get_home_feed(user_id: Optional[str] = None, hour: Optional[int] = None) -> Dict[str, Any]:
    """
    Fetch sections for the home feed with dual-layer caching (L1 RAM + L2 MongoDB),
    partitioned by the client's local time-of-day slot so stale greetings/moods never leak across slots.
    """
    time_ctx = get_time_of_day_context(hour=hour)
    slot = time_ctx["slot"]
    lean_ctx = to_lean_context(time_ctx)
    cache_key = f"home_feed:{user_id or 'anon'}:{slot}"
    # 1. Fast L1 RAM cache check (< 0.1ms)
    cached = home_feed_cache.get(cache_key)
    if cached is not None and _is_complete_home_feed(cached):
        refreshed = dict(cached)
        refreshed["time_context"] = lean_ctx
        return refreshed

    db = database.db
    # 2. Check persistent MongoDB cache (< 15ms) — v4 skips any poisoned/single-artist v2/v3 entries
    doc_key = f"feed_doc_v4_{user_id or 'anon'}_{slot}"
    if db is not None:
        try:
            cached_doc = await db.recommendation_cache.find_one({
                "_id": doc_key,
                "cached_at": {"$gt": datetime.now(timezone.utc) - timedelta(hours=12)}
            })
            if cached_doc and cached_doc.get("feed_data"):
                feed_data = to_lean_feed(cached_doc["feed_data"])
                if _is_complete_home_feed(feed_data):
                    feed_data["time_context"] = lean_ctx
                    home_feed_cache.set(cache_key, feed_data, ttl=1800.0)
                    return feed_data
        except Exception:
            pass

    feed_data = await get_personalized_home_feed(user_id, hour=hour)
    if feed_data:
        feed_data["time_context"] = lean_ctx
        is_complete = _is_complete_home_feed(feed_data)
        home_feed_cache.set(cache_key, feed_data, ttl=1800.0 if is_complete else 60.0)
        if db is not None and is_complete:
            try:
                await db.recommendation_cache.update_one(
                    {"_id": doc_key},
                    {"$set": {"feed_data": feed_data, "cached_at": datetime.now(timezone.utc)}},
                    upsert=True
                )
            except Exception:
                pass
    return feed_data


async def record_co_listen(track_a_id: str, track_b_id: str) -> None:
    """Update the recommendation Markov graph when tracks are played in sequence."""
    if not track_a_id or not track_b_id or track_a_id == track_b_id:
        return

    db = database.db
    if db is None:
        return

    try:
        now = datetime.now(timezone.utc)
        # 1. Update existing edge weight
        res = await db.recommendation_graph.update_one(
            {"track_id": track_a_id, "edges.target": track_b_id},
            {"$inc": {"edges.$.weight": 1.0}, "$set": {"updated_at": now}},
        )
        # 2. If edge didn't exist, push new edge
        if res.matched_count == 0:
            await db.recommendation_graph.update_one(
                {"track_id": track_a_id},
                {
                    "$push": {"edges": {"target": track_b_id, "weight": 1.0, "type": "co-listen"}},
                    "$set": {"updated_at": now}
                },
                upsert=True
            )
    except Exception as e:
        logger.debug(f"Graph update error: {e}")


async def get_next_recommendation(current_video_id: str) -> Optional[dict]:
    """Get single top next song for legacy compatibility."""
    tracks = await get_song_radio({"video_id": current_video_id}, limit=3)
    if tracks:
        return tracks[0]
    return None


class RecommendationService:
    """Service namespace for recommendation algorithms and feeds."""

    get_time_of_day_context = staticmethod(get_time_of_day_context)
    get_song_radio = staticmethod(get_song_radio)
    get_personalized_home_feed = staticmethod(get_personalized_home_feed)
    get_trending_tracks = staticmethod(get_trending_tracks)
    get_home_feed = staticmethod(get_home_feed)
    record_co_listen = staticmethod(record_co_listen)
    get_next_recommendation = staticmethod(get_next_recommendation)

