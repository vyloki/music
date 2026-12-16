"""
Wave Music - Ultra-Lean UI Serializers
======================================
Strictly returns ONLY what the UI directly renders on the screen:
- to_lean_track: id, title, subtitle (no thumbnail url, no video_id key, no duration/language/view_count)
- to_lean_context: greeting, title, subtitle (strictly the 3 fields rendered in the DOM)
- to_lean_category: id, name (strictly the category pill text and click target)
- to_lean_artist: name, image (strictly the avatar image and name label)
- to_lean_feed: Composites the complete ultra-lean home feed.
"""

from typing import Optional, Dict, Any, List, Iterable
import re

DEFAULT_ARTIST_AVATAR = (
    "https://cdn-images.dzcdn.net/images/artist/"
    "fbe3e1d17fc6958e047f011f74233f82/500x500-000000-80-0-0.jpg"
)


def clean_spotify_title(raw_title: str) -> str:
    """Clean video noise tags and delimiters to yield crisp Spotify-style track names."""
    if not raw_title:
        return "Song"
    t = raw_title.strip()

    # 1. Strip brackets and parentheses containing non-title info
    t = re.sub(r'\(from\s+[\"\'\“\‘](.*?)[\"\'\”\’]\)', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\[from\s+[\"\'\“\‘](.*?)[\"\'\”\’]\]', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\((?:official|video|lyric|lyrical|audio|full|4k|hd|remastered|remix|acoustic|live|version|visualizer|teaser|trailer|telugu|tamil|hindi|english|punjabi|kannada|malayalam).*?\)', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\[(?:official|video|lyric|lyrical|audio|full|4k|hd|remastered|remix|acoustic|live|version|visualizer|teaser|trailer|telugu|tamil|hindi|english|punjabi|kannada|malayalam).*?\]', '', t, flags=re.IGNORECASE)

    # 2. Split on major separators like |, ||, •, ~, //
    for sep in ['||', '|', '•', '~', '//']:
        if sep in t:
            parts = [p.strip() for p in t.split(sep) if p.strip()]
            if parts:
                t = parts[0]
            break

    # 3. Check for 'Artist - Title' or 'Title - Movie'
    if ' - ' in t:
        subparts = [p.strip() for p in t.split(' - ') if p.strip()]
        if len(subparts) >= 2:
            t = subparts[0]

    # 4. Remove common phrase noise
    noise_phrases = [
        r'\bfull\s*video\s*song\b', r'\bvideo\s*song\b', r'\blyrical\s*video\b',
        r'\blyric\s*video\b', r'\bofficial\s*video\b', r'\bofficial\s*song\b',
        r'\bofficial\s*audio\b', r'\bfull\s*song\b', r'\bfull\s*video\b',
        r'\bmusic\s*video\b', r'4k\s*ultra\s*hd', r'\b4k\b', r'\b8k\b', r'\bhd\b',
        r'\bwith\s*lyrics\b', r'\blyrics\b'
    ]
    for np in noise_phrases:
        t = re.sub(np, '', t, flags=re.IGNORECASE)

    t = re.sub(r'^[\s|\-:]+|[\s|\-:]+$', '', t).strip()
    t = re.sub(r'\s{2,}', ' ', t).strip()
    return t or raw_title


def to_lean_track(raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """
    Project a track into strictly what the Home card renders:
    id, title, subtitle.
    Official album artwork is resolved cleanly on client via /api/search/artwork/image.
    All backend bloat (view_count, webpage_url, source, duration, etc.) is stripped.
    """
    if not isinstance(raw, dict):
        return None

    track_id = str(raw.get("id") or raw.get("video_id") or "").strip()
    if not track_id:
        return None

    raw_t = str(raw.get("title") or raw.get("track_name") or "Song").strip()
    title = clean_spotify_title(raw_t)

    # Subtitle: use provided subtitle or synthesize a clean "Movie • Language" / "Artist" label
    subtitle = str(raw.get("subtitle") or "").strip()
    if not subtitle:
        movie = str(raw.get("movie") or "").strip()
        lang = str(raw.get("language") or "").strip()
        artist = str(raw.get("artist") or raw.get("channel") or "Wave Music").strip()
        if movie and lang:
            subtitle = f"{movie} • {lang}"
        elif movie:
            subtitle = movie
        elif artist and lang:
            subtitle = f"{artist} • {lang}"
        else:
            subtitle = artist

    return {
        "id": track_id,
        "title": title,
        "subtitle": subtitle,
    }


def to_lean_tracks(items: Optional[Iterable[Any]], limit: Optional[int] = None) -> List[Dict[str, str]]:
    """Batch convert raw tracks into ultra-lean dictionaries."""
    if not items:
        return []
    result: List[Dict[str, str]] = []
    for item in items:
        lean = to_lean_track(item)
        if lean is not None:
            result.append(lean)
            if limit is not None and len(result) >= limit:
                break
    return result


def to_lean_context(raw: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Retain strictly the 3 fields rendered by greeting-time, mood-title, mood-subtitle."""
    if not isinstance(raw, dict):
        return {
            "greeting": "Good evening",
            "title": "Evening Vibes",
            "subtitle": "Top trending chartbusters & hits",
        }
    return {
        "greeting": str(raw.get("greeting") or "Good evening").strip(),
        "title": str(raw.get("title") or "Today's Vibe").strip(),
        "subtitle": str(raw.get("subtitle") or "Curated for right now").strip(),
    }


def to_lean_category(raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """Retain strictly id and name (strip query and icon)."""
    if not isinstance(raw, dict):
        return None
    cat_id = str(raw.get("id") or "").strip()
    name = str(raw.get("name") or "").strip()
    if not cat_id and not name:
        return None
    return {
        "id": cat_id or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"),
        "name": name or cat_id.replace("-", " ").title(),
    }


def to_lean_categories(categories: Optional[Iterable[Any]]) -> List[Dict[str, str]]:
    """Batch convert browse categories into lean representations."""
    if not categories:
        return []
    result: List[Dict[str, str]] = []
    for cat in categories:
        lean = to_lean_category(cat)
        if lean is not None:
            result.append(lean)
    return result


def to_lean_artist(raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """Retain strictly what the Home UI renders: name and image."""
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    if not name:
        return None
    image = str(raw.get("image") or DEFAULT_ARTIST_AVATAR).strip()
    return {
        "name": name,
        "image": image,
    }


def to_lean_artists(artists: Optional[Iterable[Any]]) -> List[Dict[str, str]]:
    """Batch convert artist entries into lean representations."""
    if not artists:
        return []
    result: List[Dict[str, str]] = []
    for artist in artists:
        lean = to_lean_artist(artist)
        if lean is not None:
            result.append(lean)
    return result


def to_lean_feed(feed_data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Serialize entire composite home feed into ultra-lean format."""
    if not isinstance(feed_data, dict):
        feed_data = {}

    track_sections = [
        "mood_mix", "for_you", "trending", "telugu", "hindi", "english", "lofi"
    ]

    lean_feed: Dict[str, Any] = {
        "time_context": to_lean_context(feed_data.get("time_context")),
        "categories": to_lean_categories(feed_data.get("categories")),
    }

    for section in track_sections:
        lean_feed[section] = to_lean_tracks(feed_data.get(section, []))

    return lean_feed
