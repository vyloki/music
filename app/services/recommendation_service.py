"""
Wave - Advanced Hybrid Recommendation Engine
=============================================
Features:
1. Time-of-Day & Mood-Based Context Engine (Morning, Afternoon, Evening, Late Night).
2. Multi-Vector Hybrid Song Radio (Related tracks, Artist clusters, Graph Markov transitions, User affinity).
3. Collaborative Transition Learning.
4. Language-Consistent & Personalized Home Feed.
"""

from typing import List, Dict, Optional, Any
from datetime import datetime, timezone, timedelta
from app.database import database
from app.services.youtube_service import (
    search_youtube,
    get_related_videos,
    detect_language,
    is_official_music_source,
    is_unofficial_source,
    is_compilation_or_junk,
    is_valid_single_song,
    MAX_SONG_DURATION,
    MIN_SONG_DURATION,
    IDEAL_SONG_DURATION_MAX,
)
from app.utils.cache import home_feed_cache, trending_l1_cache
from app.utils.serializers import to_lean_feed, to_lean_tracks, to_lean_context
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
    r"apna\s+punjab|speed\s+records|zee\s+music\s+company|yrf|think\s+indie)\b",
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

    if target_lang == "telugu" and own_lang != "telugu":
        if _NON_TELUGU_ARTIST_OR_ALBUM_MARKERS.search(combined):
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

async def get_song_radio(
    current_track: dict,
    user_id: Optional[str] = None,
    limit: int = 15
) -> List[dict]:
    """
    Generate an intelligent, continuous radio playlist based on the currently playing track.
    Combines:
      1. YouTube Related Graph (audio continuity).
      2. Artist Cluster (same/complementary artist hits).
      3. Album / Movie Soundtrack Cluster.
      4. Collaborative Transition Markov Graph.
      5. User Favorite Affinity (injected for familiarity).
    Ranks tracks using a multi-factor scoring algorithm with strict language consistency.
    """
    video_id = current_track.get("video_id", "")
    track_name = current_track.get("track_name") or current_track.get("title", "")
    artist = current_track.get("artist", "")
    movie = current_track.get("movie", "")
    language = current_track.get("language") or "Telugu"

    db = database.db
    cache_key = f"radio:{video_id}:{language.lower()}:{limit}"

    # Check cache first (valid for 2 hours)
    if db is not None:
        try:
            cached = await db.recommendation_cache.find_one({
                "_id": cache_key,
                "cached_at": {"$gt": datetime.now(timezone.utc) - timedelta(hours=2)}
            })
            if cached and cached.get("tracks") and len(cached["tracks"]) >= 5:
                return cached["tracks"]
        except Exception:
            pass

    # Clean artist name to remove record labels
    clean_artist = artist if artist.lower() not in [
        "think music", "aditya music", "t-series", "sony music", "saregama", "lahari music"
    ] else ""

    # === FAN OUT MULTI-SOURCE SEARCHES IN PARALLEL ===
    tasks = []

    # 1. YouTube related videos (strictly filtered for authentic single songs)
    if video_id:
        tasks.append(get_related_videos(video_id, max_results=12))
    else:
        tasks.append(asyncio.sleep(0, result=[]))

    # 2. Artist hit songs cluster (official audio)
    if clean_artist:
        artist_q = f"{clean_artist} {language} hit songs official audio"
        tasks.append(search_youtube(artist_q, max_results=8, filter_mode="song"))
    else:
        tasks.append(asyncio.sleep(0, result=[]))

    # 3. Movie soundtrack / Same vibe cluster (official audio)
    if movie and movie.lower() != track_name.lower():
        movie_q = f"{movie} {language} songs official audio"
        tasks.append(search_youtube(movie_q, max_results=6, filter_mode="song"))
    else:
        genre_q = f"{language} latest hit melody songs official audio"
        tasks.append(search_youtube(genre_q, max_results=6, filter_mode="song"))

    # 4. Collaborative Transition Graph lookups
    async def _get_graph_candidates():
        if db is None or not video_id:
            return []
        try:
            node = await db.recommendation_graph.find_one({"track_id": video_id})
            if node and node.get("edges"):
                edges = sorted(node["edges"], key=lambda x: x.get("weight", 0), reverse=True)[:5]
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

    tasks.append(_get_graph_candidates())

    # Execute all candidate generators concurrently
    results = await asyncio.gather(*tasks, return_exceptions=True)

    related_tracks = results[0] if isinstance(results[0], list) else []
    artist_tracks = results[1] if isinstance(results[1], list) else []
    vibe_tracks = results[2] if isinstance(results[2], list) else []
    graph_tracks = results[3] if isinstance(results[3], list) else []

    # === SCORE & RANK CANDIDATES ===
    candidates: Dict[str, dict] = {}
    scores: Dict[str, float] = {}

    target_lang = language.lower()

    def _process_track(t: dict, base_score: float, reason: str):
        if not t or not isinstance(t, dict):
            return
        vid = t.get("video_id")
        if not vid or vid == video_id:
            return  # Don't recommend the currently playing track

        # Strict Single-Song Guardrails:
        # 1. Ignore compilations / jukeboxes (> 360s / 6 mins) or < 45s clips
        duration = t.get("duration", 0)
        if duration > MAX_SONG_DURATION or (0 < duration < MIN_SONG_DURATION):
            return
        if t.get("track_type") == "playlist":
            return

        title = t.get("title") or t.get("track_name") or ""
        uploader = t.get("artist") or t.get("uploader") or t.get("channel") or ""

        # 2. Reject compilation titles, full movies, and fan-edited audio
        if is_compilation_or_junk(title, duration):
            return

        # 3. Reject unofficial fan-made channels (editz, status, slowed, fanclub, etc.)
        if is_unofficial_source(uploader):
            return

        if vid not in candidates:
            candidates[vid] = t
            candidates[vid]["vibe_reason"] = reason
            scores[vid] = base_score
        else:
            scores[vid] += base_score  # Boost if returned by multiple sources

        # Boost verified official music channels and celebrity artists heavily
        if is_official_music_source(uploader, title) or t.get("is_official"):
            scores[vid] += 50.0

        # Ideal song duration bonus (+15.0) for standard 2-5 min songs
        if MIN_SONG_DURATION <= duration <= IDEAL_SONG_DURATION_MAX:
            scores[vid] += 15.0

        # Language affinity scoring
        track_lang = (t.get("language") or "").lower()
        title_sub = (t.get("title", "") + " " + t.get("subtitle", "")).lower()

        if track_lang == target_lang or target_lang in title_sub:
            scores[vid] += 30.0
        elif track_lang and track_lang != target_lang:
            scores[vid] -= 25.0  # Penalize mismatched language

        # Artist affinity scoring
        if clean_artist and clean_artist.lower() in (t.get("artist", "") + " " + t.get("title", "")).lower():
            scores[vid] += 20.0

        # Movie / Album affinity scoring
        if movie and movie.lower() in (t.get("movie", "") + " " + t.get("title", "")).lower():
            scores[vid] += 20.0

    for t in related_tracks:
        _process_track(t, 25.0, "Similar Vibe")

    for t in artist_tracks:
        _process_track(t, 25.0, f"More by {clean_artist or 'Artist'}")

    for t in vibe_tracks:
        _process_track(t, 18.0, "Trending in " + language)

    for t in graph_tracks:
        _process_track(t, 35.0, "Listeners Also Played")

    # Sort candidates by score descending
    sorted_vids = sorted(scores.keys(), key=lambda k: scores[k], reverse=True)
    ranked_tracks = [candidates[vid] for vid in sorted_vids[:limit]]

    # If too few candidates found, fallback to official single-song search in target language
    if len(ranked_tracks) < 6:
        fallback_query = f"{language} top hit songs official audio"
        extras = await search_youtube(fallback_query, max_results=8, filter_mode="song")
        seen_ids = set(t["video_id"] for t in ranked_tracks)
        seen_ids.add(video_id)
        for e in extras:
            if e.get("video_id") and e["video_id"] not in seen_ids and is_valid_single_song(e):
                seen_ids.add(e["video_id"])
                e["vibe_reason"] = f"Top {language} Hit"
                ranked_tracks.append(e)

    final_list = ranked_tracks[:limit]

    # Cache the result in MongoDB
    if db is not None and final_list:
        try:
            await db.recommendation_cache.update_one(
                {"_id": cache_key},
                {
                    "$set": {
                        "video_id": video_id,
                        "language": language,
                        "tracks": final_list,
                        "cached_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True
            )
        except Exception:
            pass

    return final_list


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


def _is_complete_home_feed(feed_data: Optional[Dict[str, Any]]) -> bool:
    """Return True only when all core home feed shelves contain at least one track."""
    if not isinstance(feed_data, dict):
        return False
    return all(bool(feed_data.get(sec)) for sec in CORE_FEED_SECTIONS)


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
    cache_key = f"home_feed:{user_id or 'anon'}:{slot}"
    cached = home_feed_cache.get(cache_key)
    if cached is not None and _is_complete_home_feed(cached):
        refreshed = dict(cached)
        refreshed["time_context"] = to_lean_context(time_ctx)
        return refreshed

    db = database.db

    preferred_lang = "Telugu"

    # Analyze user's history if authenticated
    top_artist = ""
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
                    {"user_id": user_obj_id}
                ).sort("played_at", -1).limit(20)
                history = await cursor.to_list(length=20)
                if history:
                    lang_counts = {}
                    artist_counts = {}
                    for h in history:
                        l = h.get("language")
                        if l:
                            lang_counts[l] = lang_counts.get(l, 0) + 1
                        a = h.get("artist")
                        if a and a.lower() not in ["unknown", "wave music", ""]:
                            artist_counts[a] = artist_counts.get(a, 0) + 1

                    if lang_counts:
                        preferred_lang = max(lang_counts.keys(), key=lambda k: lang_counts[k])
                    if artist_counts:
                        top_artist = max(artist_counts.keys(), key=lambda k: artist_counts[k])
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
                timeout=4.5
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

    # Fallback to regional hits if personalized mood/for_you query timed out
    if not mood_tracks:
        mood_tracks = telugu_tracks[:6] or trending_tracks[:6]
    if not for_you_tracks:
        for_you_tracks = trending_tracks[:6] or telugu_tracks[:6]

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
    ttl = 1800.0 if _is_complete_home_feed(feed_data) else 60.0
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
    # 2. Check persistent MongoDB cache (< 15ms)
    doc_key = f"feed_doc_v2_{user_id or 'anon'}_{slot}"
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

