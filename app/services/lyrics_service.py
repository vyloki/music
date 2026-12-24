"""
Wave - Lyrics Service
Multi-tier lyrics search using LRCLIB API + Web verified lyrics scraper with:
- Strict cross-language separation (Telugu never receives Tamil lyrics; Tamil never receives Telugu)
- Wave Auto-Sync Engine: automatically compensates for channel intro bumpers & logo ads
  (e.g. Saregama 4.5s fanfare, Aditya Music 3.5s sting, Sun Pictures 5.0s, T-Series 3.0s, duration deltas)
- Automatic Indic-to-English (Romanized/English spelling) transliteration.
"""

import httpx
import logging
from typing import Optional, List, Dict
import re
import asyncio
from datetime import datetime, timezone, timedelta
from app.utils.transliterator import transliterate_indic_to_english
from app.services.http_client import get_http_client
from app.database import database

logger = logging.getLogger(__name__)
LRCLIB_BASE = "https://lrclib.net/api"

# Record labels / uploaders that should NOT be treated as song artists
RECORD_LABELS = {
    "think music telugu", "think music", "t-series", "tseries", "t-series telugu",
    "t-series regional", "sony music india", "sony music south", "zee music company",
    "zee music south", "aditya music", "saregama music", "saregama", "saregama telugu",
    "lahari music", "speed records", "yrf", "tips official", "geetha arts", "svcc",
    "mythri movie makers", "dvi", "sun nxt", "mangli official", "madhura audio",
    "vel records", "times music", "tips telugu", "aditya music telugu", "sun pictures",
}

# Channel bumper duration profiles (in seconds)
# Known signature intro bumpers / logo ads prepended to official YouTube music videos
CHANNEL_BUMPER_PROFILES = {
    "saregama": 4.5,
    "saregama telugu": 4.5,
    "saregama music": 4.5,
    "saregama south": 4.5,
    "aditya music": 3.5,
    "aditya music telugu": 3.5,
    "sun pictures": 5.0,
    "t-series": 3.0,
    "tseries": 3.0,
    "t-series telugu": 3.0,
    "sony music": 3.5,
    "sony music south": 3.5,
    "sony music india": 3.5,
    "lahari": 4.0,
    "lahari music": 4.0,
    "zee music": 3.5,
    "zee music south": 3.5,
    "geetha arts": 4.0,
    "mythri": 4.0,
    "mythri movie makers": 4.0,
}

LYRICS_CACHE_VERSION = 4
NEGATIVE_CACHE_TTL_HOURS = 1
YTMUSIC_LYRICS_TIMEOUT_SEC = 9.0

# Explicit instrumental / BGM / score indicators that have no vocal lyrics
_BGM_PATTERN = re.compile(
    r"\b("
    r"bgm|orchestral(?:\s+suite)?|instrumental|background\s+score|film\s+score|"
    r"original\s+score|motion\s+picture\s+score|soundtrack\s+suite|theme\s+music|"
    r"bgm\s+theme|main\s+title|end\s+credits|opening\s+credits|karaoke|"
    r"minus\s+one|off[\s-]+vocal|no\s+vocals|accompaniment|overture|interlude|"
    r"piano\s+cover|guitar\s+cover|violin\s+cover|flute\s+cover|saxophone\s+cover|"
    r"lofi\s+beats?|study\s+beats|beats\s+to\s+relax"
    r")\b",
    re.IGNORECASE,
)
_THEME_ONLY_PATTERN = re.compile(r"\btheme\b(?!\s+song)", re.IGNORECASE)
_SUITE_ONLY_PATTERN = re.compile(r"\bsuite\b", re.IGNORECASE)
_VOCAL_OVERRIDE_PATTERN = re.compile(r"\b(lyrical|lyrics|full\s+song|vocal\s+version)\b", re.IGNORECASE)


def is_instrumental_or_bgm_track(
    track_name: str = "",
    album_name: str = "",
    artist_name: str = "",
    track_type: str = "",
) -> bool:
    """Return True when track metadata clearly indicates an instrumental/BGM/score with no lyrics."""
    if (track_type or "").strip().lower() == "bgm":
        return True
    title_l = (track_name or "").strip()
    album_l = (album_name or "").strip()
    combined = f"{title_l} {album_l}".strip()
    if not combined:
        return False
    if _VOCAL_OVERRIDE_PATTERN.search(title_l):
        return False
    if _BGM_PATTERN.search(combined):
        return True
    if _SUITE_ONLY_PATTERN.search(album_l):
        return True
    return False


_STOP_META_WORDS = {
    "the", "and", "from", "original", "motion", "picture", "soundtrack", "ost",
    "official", "audio", "video", "song", "songs", "music", "records", "label",
    "feat", "featuring", "ft", "with", "various", "artists", "unknown", "artist",
}


def _meta_tokens(raw: str, exclude_labels: bool = False) -> set[str]:
    """Extract normalized meaningful words from artist/album strings for identity verification."""
    text = (raw or "").strip().lower()
    if not text:
        return set()
    if exclude_labels and text in RECORD_LABELS:
        return set()
    tokens = set(re.findall(r"[a-z0-9]{2,}", text))
    return {t for t in tokens if t not in _STOP_META_WORDS}


def is_candidate_metadata_mismatch(
    result: dict,
    track_name: str = "",
    artist_name: str = "",
    album_name: str = "",
    duration: int = 0,
    lang_score: int = 0,
) -> bool:
    """
    Reject LRCLIB false-positive matches on shared short titles (e.g. 'Dude' BGM or
    'Gudiya' single matching an unrelated Odia/Hindi song 'Sambalpuri Gudiya')
    when artist/album/duration do not corroborate the identity.
    """
    if result.get("instrumental"):
        return True

    r_artist = (result.get("artistName") or "").lower()
    r_album = (result.get("albumName") or "").lower()
    r_track = (result.get("trackName") or "").lower()
    r_meta_tokens = _meta_tokens(f"{r_artist} {r_album}")

    track_tokens = _meta_tokens(track_name)
    exp_artist = _meta_tokens(artist_name, exclude_labels=True)
    exp_album = _meta_tokens(album_name)
    # Single-release albums named identically to the track title (e.g. track='Gudiya', album='Gudiya')
    # must NOT count as independent album verification against unrelated songs containing that word.
    distinct_album = bool(exp_album and not exp_album.issubset(track_tokens))

    artist_match = bool(exp_artist and exp_artist.intersection(_meta_tokens(r_artist)))
    album_match = bool(distinct_album and exp_album.intersection(_meta_tokens(r_album)))

    if exp_artist and not artist_match:
        if exp_artist.intersection(r_meta_tokens):
            artist_match = True

    r_dur = float(result.get("duration") or 0)
    dur_diff = abs(r_dur - float(duration)) if (duration > 0 and r_dur > 0) else 0.0

    # Large duration divergence without matching artist indicates a completely different song
    if duration > 0 and r_dur > 0 and dur_diff > 45.0 and not artist_match:
        return True

    clean_t = re.sub(r"[\(\[\{].*?[\)\]\}]", "", track_name or "").strip()
    title_words = re.findall(r"[a-zA-Z0-9]{2,}", clean_t)

    # Vocal tracks with 'theme' in title require strict identity & duration parity
    # so instrumental themes never pick up unrelated vocal tracks.
    if _THEME_ONLY_PATTERN.search(track_name or ""):
        if not artist_match and not album_match:
            return True
        if duration > 0 and r_dur > 0 and dur_diff > 20.0:
            return True

    if not artist_match and not album_match:
        if exp_artist or distinct_album:
            if len(title_words) <= 2 or dur_diff > 10.0 or lang_score < 35:
                return True
        else:
            if len(title_words) <= 2 and duration > 0 and r_dur > 0 and dur_diff > 20.0:
                return True

    return False


# Unambiguous Tamil phonetic tokens that must never appear in Telugu lyrics
TAMIL_PHONETIC_MARKERS = {
    "thalaivan", "thalaivanthaan", "chonnaa", "sonnaa", "innaikkum", "ennennaikkum",
    "ungappan", "alumbu", "paarthavan", "mavanum", "peranum", "aattam", "veppan",
    "thodangidum", "irangidum", "parandhidum", "uyarndhidum", "por thodangidum",
    "padai irangidum", "or kodi", "or karam", "avan per", "oru thalaivan",
    "vanakkam", "nandri", "kadhale", "uyire", "anbe", "paattu", "kanmani",
    "enakenna", "unakenna", "thirumbi", "ippadi", "apdi", "solrathu",
}

# Unambiguous Telugu phonetic tokens indicating genuine Telugu lyrics
TELUGU_PHONETIC_MARKERS = {
    "gundelne", "paripalinche", "premikude", "premikudele", "mana dikku",
    "mokkai poda", "kavalante", "dherenaa", "ninnu", "chusi", "nenu", "unna",
    "ledu", "kaavali", "chusthu", "cheppave", "cheliya", "prema", "pilla",
    "raave", "chusthe", "cheppalenu", "manasulona", "evaru", "ippudu",
    "bagundi", "nuvvu", "chala", "ravoyi", "kalisi",
}

# Language hints for scoring LRCLIB results
LANG_LABEL_HINTS = {
    "Telugu": ["telugu", "think music telugu", "aditya music", "lahari", "madhura",
               "mango music", "saregama telugu", "aditya music telugu"],
    "Tamil": ["tamil", "think music india", "think music tamil", "sun pictures",
              "divo", "u1 records", "sony music south", "saregama tamil", "behindwoods"],
    "Hindi": ["hindi", "t-series", "zee music", "yrf", "eros now", "saregama music",
              "sony music india", "tips official"],
    "Malayalam": ["malayalam", "muzik247", "123musix", "goodwill", "saregama malayalam"],
    "Kannada": ["kannada", "anand audio", "jhankar", "a2 music"],
    "Punjabi": ["punjabi", "speed records", "apna punjab", "geet mp3"],
    "English": ["english"],
}

# Labels exclusively tied to a specific language — strong negative signal for others
LANG_EXCLUSIVE_LABELS = {
    "Tamil": ["think music tamil", "divo music", "u1 records", "sun pictures"],
    "Telugu": ["aditya music", "lahari music", "madhura audio", "mango music telugu"],
    "Hindi": ["t-series", "zee music company", "yrf"],
}


_INDIC_SCRIPT_RANGES = {
    "hindi": r"[\u0900-\u097F]",
    "marathi": r"[\u0900-\u097F]",
    "bhojpuri": r"[\u0900-\u097F]",
    "bengali": r"[\u0980-\u09FF]",
    "punjabi": r"[\u0A00-\u0A7F]",
    "gujarati": r"[\u0A80-\u0AFF]",
    "odia": r"[\u0B00-\u0B7F]",
    "tamil": r"[\u0B80-\u0BFF]",
    "telugu": r"[\u0C00-\u0C7F]",
    "kannada": r"[\u0C80-\u0CFF]",
    "malayalam": r"[\u0D00-\u0D7F]",
}


def is_unwanted_foreign_script(text: str, target_lang: str) -> bool:
    """Check if text contains foreign scripts unrelated to target language."""
    if not text:
        return False
    lang_lower = (target_lang or "").lower().strip()

    # Reject CJK ideographs, Hiragana, Katakana, Hangul for non-East-Asian
    if lang_lower not in ["chinese", "japanese", "korean", "mandarin", "cantonese"]:
        if re.search(r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u309f\u30a0-\u30ff\uac00-\ud7a3]", text):
            return True

    # Reject Cyrillic
    if lang_lower not in ["russian", "ukrainian", "bulgarian"]:
        if re.search(r"[\u0400-\u04ff]", text):
            return True

    # Reject Arabic script
    if lang_lower not in ["arabic", "persian", "urdu"]:
        if re.search(r"[\u0600-\u06ff]", text):
            return True

    # Reject Thai script
    if lang_lower != "thai":
        if re.search(r"[\u0e00-\u0e7f]", text):
            return True

    # Cross-Indic & English script isolation when target language is known
    if lang_lower == "english":
        if re.search(r"[\u0900-\u0D7F]", text):
            return True
    elif lang_lower in _INDIC_SCRIPT_RANGES:
        own_pat = _INDIC_SCRIPT_RANGES[lang_lower]
        for script_lang, pat in _INDIC_SCRIPT_RANGES.items():
            if pat == own_pat:
                continue
            if re.search(pat, text):
                return True

    return False


def _score_result_for_language(result: dict, language: str, album_name: str = "") -> int:
    """
    Score a LRCLIB result based on strict language verification.
    STRICT DISQUALIFICATION (-1000):
      - If Telugu requested and text has Tamil Unicode or Tamil phonetic keywords.
      - If Tamil requested and text has Telugu Unicode or Telugu phonetic keywords.
      - If Hindi requested and text has Tamil or Telugu Unicode.
    """
    artist_name = (result.get("artistName") or "").lower()
    track_name = (result.get("trackName") or "").lower()
    result_album = (result.get("albumName") or "").lower()
    plain = (result.get("plainLyrics") or "")
    combined = f"{artist_name} {track_name} {result_album} {plain[:400]}".lower()

    # Disqualify foreign non-target scripts (CJK, Cyrillic, Arabic, etc.)
    if is_unwanted_foreign_script(f"{artist_name} {track_name} {result_album} {plain[:500]}", language):
        return -1000

    if not language:
        return 0

    target = language.lower()

    # 1. STRICT Cross-Language Disqualification
    if target == "telugu":
        # Disqualify if Tamil Unicode is present
        if any('\u0B80' <= ch <= '\u0BFF' for ch in plain):
            return -1000
        # Disqualify if candidate contains explicit Tamil markers or words without Telugu script
        tamil_hits = sum(1 for m in TAMIL_PHONETIC_MARKERS if m in combined)
        telugu_script = any('\u0C00' <= ch <= '\u0C7F' for ch in plain)
        if tamil_hits >= 2 and not telugu_script:
            return -1000
        if "(tamil)" in track_name or "- tamil" in track_name or "tamil version" in track_name:
            return -1000

    elif target == "tamil":
        # Disqualify if Telugu Unicode is present
        if any('\u0C00' <= ch <= '\u0C7F' for ch in plain):
            return -1000
        telugu_hits = sum(1 for m in TELUGU_PHONETIC_MARKERS if m in combined)
        tamil_script = any('\u0B80' <= ch <= '\u0BFF' for ch in plain)
        if telugu_hits >= 2 and not tamil_script:
            return -1000
        if "(telugu)" in track_name or "- telugu" in track_name or "telugu version" in track_name:
            return -1000

    elif target == "hindi":
        if any('\u0B80' <= ch <= '\u0BFF' for ch in plain) or any('\u0C00' <= ch <= '\u0C7F' for ch in plain):
            return -1000
        if "(telugu)" in track_name or "(tamil)" in track_name:
            return -1000

    # 2. Positive Scoring
    score = 0
    hints = LANG_LABEL_HINTS.get(language, [])
    for hint in hints:
        if hint in combined:
            score += 15
            break

    # Album match boost
    if album_name:
        alb_clean = album_name.lower().strip()
        if alb_clean and (alb_clean in track_name or alb_clean in result_album):
            score += 35

    # Explicit language mention boost
    if target in track_name or target in result_album:
        score += 30

    # Authentic Script Boosts
    if target == "telugu":
        if any('\u0C00' <= ch <= '\u0C7F' for ch in plain):
            score += 80
        if any(m in combined for m in TELUGU_PHONETIC_MARKERS):
            score += 40

    elif target == "tamil":
        if any('\u0B80' <= ch <= '\u0BFF' for ch in plain):
            score += 80
        if any(m in combined for m in TAMIL_PHONETIC_MARKERS):
            score += 40

    elif target == "hindi":
        if any('\u0900' <= ch <= '\u097F' for ch in plain):
            score += 80

    return score


def calculate_auto_sync_offset(
    channel: str = "",
    uploader: str = "",
    title: str = "",
    video_dur: float = 0.0,
    lrc_dur: float = 0.0,
    first_line_time: float = 0.0,
    is_art_track: bool = False,
) -> float:
    """
    Wave Auto-Sync Model:
    Studio Art Tracks (YouTube Music / lossless masters) get 0.0s exact sync because they have
    no channel intro logo ads or movie dialogues.
    Fallback YouTube videos automatically detect channel intro bumpers and opening-scene deltas.
    """
    if is_art_track:
        return 0.0

    text = f"{uploader or ''} {channel or ''} {title or ''}".lower()

    # 1. Check duration delta if both durations are available
    delta = 0.0
    if video_dur > 0 and lrc_dur > 0:
        delta = round(video_dur - lrc_dur, 1)
        # If the YouTube video is 1.5s to 20s longer than the studio track,
        # but ONLY if vocals do not start immediately (< 4.0s). If vocals start in the first few seconds
        # or the delta is very large (> 20s, e.g. extended outro/credits), do not shift every line forward.
        if 1.5 <= delta <= 20.0 and first_line_time >= 4.0:
            logger.info(f"⏱️ Auto-Sync: Detected {delta}s intro scene/duration delta (video={video_dur}s vs studio={lrc_dur}s)")
            return delta

    # 2. Known Channel Bumper Profiles
    # These channels prepend an animated logo / audio fanfare before video uploads
    for ch_key, bumper_time in CHANNEL_BUMPER_PROFILES.items():
        if ch_key in text:
            # If the lyrics start very early (< 3.0s), they overlap with the logo ad
            if first_line_time < 3.0:
                logger.info(f"⏱️ Auto-Sync: Detected early lyric overlap with {ch_key.title()} bumper ad ({bumper_time}s offset applied)")
                return bumper_time
            if delta > 0:
                chosen = max(bumper_time, min(delta, 10.0))
                logger.info(f"⏱️ Auto-Sync: Applied {chosen}s bumper offset for {ch_key.title()}")
                return chosen
            # Do not blindly shift lyrics forward when video duration matches studio track
            return 0.0

    return 0.0


def clean_song_titles(raw_title: str, raw_artist: str = "", album_name: str = "", language: str = "") -> List[str]:
    """
    Generate clean candidate search queries from raw title, artist, movie/album, and language.
    Prioritizes specific language and album queries first before falling back to generic titles.
    """
    candidates = []

    # 1. Strip everything inside parentheses
    no_parens = re.sub(r'[\(\[\{].*?[\)\]\}]', '', raw_title)

    # 2. Split by delimiters
    parts = re.split(r'[\|\-:\/•~]', no_parens)
    parts = [p.strip() for p in parts if p.strip()]

    p0_clean = ""
    if parts:
        p0 = parts[0]
        p0_clean = re.sub(r'\b(song|video|audio|lyrical|lyrics|full)\b', '', p0, flags=re.IGNORECASE).strip()

    base_title = p0_clean or raw_title.strip()

    # Prioritize specific queries (critical for Indian movie songs e.g. "One Sun One Moon Jailer 2 Telugu")
    if album_name and album_name.strip():
        alb = album_name.strip()
        if language and language.strip():
            candidates.append(f"{base_title} {alb} {language.strip()}")
        candidates.append(f"{base_title} {alb}")

    # Add language candidate query
    if language and language.strip():
        candidates.append(f"{base_title} {language.strip()}")

    artist_clean = raw_artist.strip()
    if artist_clean and artist_clean.lower() not in RECORD_LABELS:
        candidates.append(f"{base_title} {artist_clean}")

    candidates.append(base_title)

    clean_all = re.sub(r'\b(song|video|audio|lyrical|lyrics|full|hd|4k|official|jukebox|telugu|hindi|tamil|english|punjabi|remix)\b', '', raw_title, flags=re.IGNORECASE)
    clean_all = re.sub(r'[\(\)\[\]\|\-@:\/~•]', ' ', clean_all)
    clean_all = ' '.join(clean_all.split()).strip()
    if clean_all:
        candidates.append(clean_all)

    seen = set()
    res = []
    for c in candidates:
        norm = ' '.join(c.split()).strip()
        if norm and norm.lower() not in seen:
            seen.add(norm.lower())
            res.append(norm)

    return res


async def fetch_ytmusic_lyrics(
    video_id: str = "",
    track_name: str = "",
    artist_name: str = "",
    album_name: str = "",
    duration: int = 0,
    language: str = "",
    channel: str = "",
    uploader: str = "",
    is_art_track: bool = False,
    diagnostics: Optional[dict] = None,
) -> Optional[dict]:
    """
    Retrieve official synced/plain lyrics directly from YouTube Music (LyricFind / Musixmatch)
    when LRCLIB has no verified match (e.g. regional tracks like Yamaho Yama from Chirutha).
    """
    if video_id and video_id.startswith(("ext_", "sub_", "jf_", "plex_", "am_")):
        return None

    from app.services.youtube_service import (
        _get_ytmusic,
        _ytdlp_executor,
        _normalize_lang_match_text,
        _artists_overlap,
        _movies_match,
        _parse_duration_str,
    )

    yt = _get_ytmusic()
    if yt is None:
        return None

    def _fetch_sync():
        browse_id = ""
        matched_title = track_name
        matched_artist = artist_name
        matched_dur = float(duration or 0)
        had_error = False

        # 1. Direct lookup on the playing video_id
        if video_id and len(video_id) == 11:
            try:
                wp = yt.get_watch_playlist(videoId=video_id, limit=1) or {}
                browse_id = wp.get("lyrics") or ""
            except Exception as e:
                had_error = True
                logger.debug(f"YTMusic watch playlist lyrics lookup failed for {video_id}: {e}")

        # 2. If playing video_id has no lyrics link (e.g. music video upload), resolve matching Art Track
        if not browse_id and track_name:
            clean_q = re.sub(r"[\(\[\{].*?[\)\]\}]", "", track_name)
            clean_q = re.sub(r"\b(song|video|audio|lyrical|lyrics|full)\b", "", clean_q, flags=re.IGNORECASE).strip()
            search_q = " ".join(p for p in [clean_q, album_name, artist_name.split(",")[0] if artist_name else ""] if p).strip()
            try:
                candidates = yt.search(search_q, filter="songs", limit=5) or []
                norm_target = _normalize_lang_match_text(clean_q or track_name)
                for cand in candidates:
                    cid = cand.get("videoId")
                    ctitle = cand.get("title") or ""
                    if not cid or not ctitle:
                        continue
                    norm_cand = _normalize_lang_match_text(ctitle)
                    if norm_cand != norm_target and norm_target not in norm_cand and norm_cand not in norm_target:
                        continue
                    cdur = int(cand.get("duration_seconds") or 0) or _parse_duration_str(cand.get("duration"))
                    if duration > 0 and cdur > 0 and abs(cdur - duration) > 18:
                        continue
                    c_artists = ", ".join(a.get("name", "") for a in (cand.get("artists") or []) if isinstance(a, dict))
                    c_alb_obj = cand.get("album")
                    c_album = c_alb_obj.get("name", "") if isinstance(c_alb_obj, dict) else ""
                    if artist_name and c_artists and not _artists_overlap(artist_name, c_artists):
                        if not (album_name and c_album and _movies_match(album_name, c_album)):
                            continue
                    wp = yt.get_watch_playlist(videoId=cid, limit=1) or {}
                    if wp.get("lyrics"):
                        browse_id = wp["lyrics"]
                        matched_title = ctitle
                        matched_artist = c_artists or artist_name
                        matched_dur = float(cdur or duration or 0)
                        break
            except Exception as e:
                had_error = True
                logger.debug(f"YTMusic song lyrics search failed for '{track_name}': {e}")

        if not browse_id:
            if diagnostics is not None and had_error:
                diagnostics["transient_error"] = True
            return None

        try:
            lyr = yt.get_lyrics(browse_id, timestamps=True)
        except TypeError:
            try:
                lyr = yt.get_lyrics(browse_id)
            except Exception as e:
                if diagnostics is not None:
                    diagnostics["transient_error"] = True
                logger.debug(f"YTMusic get_lyrics fallback failed for {browse_id}: {e}")
                return None
        except Exception as e:
            if diagnostics is not None:
                diagnostics["transient_error"] = True
            logger.debug(f"YTMusic get_lyrics failed for {browse_id}: {e}")
            return None

        if not lyr or not lyr.get("lyrics"):
            return None

        return {
            "has_ts": bool(lyr.get("hasTimestamps")),
            "raw_lyrics": lyr.get("lyrics"),
            "track_name": matched_title,
            "artist_name": matched_artist,
            "duration": matched_dur,
        }

    loop = asyncio.get_running_loop()
    try:
        raw_res = await asyncio.wait_for(
            loop.run_in_executor(_ytdlp_executor, _fetch_sync),
            timeout=YTMUSIC_LYRICS_TIMEOUT_SEC,
        )
    except Exception as e:
        if diagnostics is not None:
            diagnostics["transient_error"] = True
        logger.debug(f"YTMusic lyrics executor note for '{track_name}': {e}")
        return None

    if not raw_res:
        return None

    raw_lyrics = raw_res["raw_lyrics"]
    synced_lines: List[Dict] = []
    plain_raw_lines: List[str] = []

    if raw_res["has_ts"] and isinstance(raw_lyrics, list):
        for item in raw_lyrics:
            txt = (item.get("text") if isinstance(item, dict) else getattr(item, "text", "")) or ""
            start_ms = (item.get("start_time") if isinstance(item, dict) else getattr(item, "start_time", 0)) or 0
            txt = txt.strip()
            if not txt:
                continue
            plain_raw_lines.append(txt)
            synced_lines.append({
                "time": round(float(start_ms) / 1000.0, 2),
                "text": transliterate_indic_to_english(txt),
            })
        raw_text = "\n".join(plain_raw_lines)
    elif isinstance(raw_lyrics, str):
        raw_text = raw_lyrics.strip()
    else:
        return None

    if not raw_text:
        return None

    # Verify target language isolation before returning
    lang_score = _score_result_for_language(
        {
            "trackName": raw_res["track_name"],
            "artistName": raw_res["artist_name"],
            "albumName": album_name,
            "plainLyrics": raw_text,
        },
        language,
        album_name,
    )
    if lang_score <= -500:
        logger.info(f"🚫 Rejected YTMusic lyrics for '{track_name}' due to language mismatch ({language})")
        return None

    auto_offset = 0.0
    if synced_lines:
        first_line_t = synced_lines[0]["time"]
        auto_offset = calculate_auto_sync_offset(
            channel=channel,
            uploader=uploader,
            title=track_name,
            video_dur=float(duration),
            lrc_dur=float(raw_res.get("duration") or duration or 0),
            first_line_time=first_line_t,
            is_art_track=is_art_track,
        )
        if auto_offset > 0:
            for line in synced_lines:
                line["time"] = max(0.0, round(line["time"] + auto_offset, 2))

    plain_translit = transliterate_indic_to_english(raw_text)
    logger.info(
        f"🎶 Selected YouTube Music lyrics for '{track_name}' "
        f"(synced={len(synced_lines)}, auto_offset={auto_offset}s)"
    )
    return {
        "source": "ytmusic_synced" if synced_lines else "ytmusic",
        "synced_lyrics": synced_lines,
        "plain_lyrics": plain_translit,
        "track_name": raw_res["track_name"] or track_name,
        "artist_name": raw_res["artist_name"] or artist_name,
        "duration": raw_res["duration"] or float(duration or 0),
        "auto_offset": auto_offset,
    }


async def fetch_web_lyrics(
    title: str,
    album: str = "",
    language: str = "",
    duration: int = 0,
    channel: str = "",
    uploader: str = "",
    is_art_track: bool = False,
) -> Optional[dict]:
    """
    Multi-source fallback scraper for authentic localized lyrics (Paatly).
    Ensures that when LRCLIB only has Tamil lyrics for a multi-language film song, the authentic
    regional lyrics are retrieved and synchronized.
    """
    lang_lower = (language or "").lower().strip()
    if lang_lower not in ("telugu", "tamil", "hindi"):
        return None

    clean_title = re.sub(r"[\(\[\{].*?[\)\]\}]", "", title)
    clean_title = re.sub(r"\b(song|video|audio|lyrical|lyrics|full)\b", "", clean_title, flags=re.IGNORECASE).strip()
    slug_title = re.sub(r"[^a-zA-Z0-9]+", "-", clean_title.lower()).strip("-")
    slug_album = re.sub(r"[^a-zA-Z0-9]+", "-", album.lower()).strip("-") if album else ""

    urls = []
    if slug_album and slug_album != slug_title:
        urls.append(f"https://paatly.com/song/{slug_title}-{slug_album}-lyrics-{lang_lower}/")
        urls.append(f"https://paatly.com/song/{slug_title}-{slug_album}-lyrics/")
    urls.append(f"https://paatly.com/song/{slug_title}-lyrics-{lang_lower}/")
    urls.append(f"https://paatly.com/song/{slug_title}-lyrics/")

    client = get_http_client()
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

    for u in urls:
        try:
            r = await client.get(u, headers=headers, timeout=6.0)
            if r.status_code == 200:
                html = r.text
                romanized = re.findall(r"<div[^>]*class=\"[^\"]*paatly-romanized-line[^\"]*\"[^>]*>(.*?)</div>", html, re.DOTALL)
                native = re.findall(r"<div[^>]*class=\"[^\"]*paatly-native-line[^\"]*\"[^>]*>(.*?)</div>", html, re.DOTALL)

                lines = [transliterate_indic_to_english(re.sub(r"<[^>]+>", "", l).strip()) for l in (romanized or native)]
                lines = [l for l in lines if l]
                if not lines:
                    continue

                raw_joined = "\n".join(native or romanized)
                if is_unwanted_foreign_script(raw_joined, lang_lower):
                    continue

                lang_ok = False
                if lang_lower == "telugu":
                    has_telugu = any(any("\u0C00" <= c <= "\u0C7F" for c in l) for l in native) or "telugu" in u
                    if has_telugu and not any(any(tw in l.lower() for tw in ["thalaivanthaan", "chonnaa", "innaikkum"]) for l in lines):
                        lang_ok = True
                elif lang_lower == "tamil":
                    has_tamil = any(any("\u0B80" <= c <= "\u0BFF" for c in l) for l in native) or "tamil" in u
                    if has_tamil and not any(any(tw in l.lower() for tw in TELUGU_PHONETIC_MARKERS) for l in lines):
                        lang_ok = True
                elif lang_lower == "hindi":
                    has_hindi = any(any("\u0900" <= c <= "\u097F" for c in l) for l in native) or "hindi" in u
                    if has_hindi:
                        lang_ok = True

                if lang_ok:
                    logger.info(f"✅ Successfully extracted authentic {language} plain lyrics from: {u}")
                    dur_val = float(duration) if duration > 0 else 210.0
                    # Do NOT synthesize fake uniform timestamps — return real plain lyrics truthfully
                    return {
                        "source": f"web_{lang_lower}",
                        "synced_lyrics": [],
                        "plain_lyrics": "\n".join(lines),
                        "track_name": title,
                        "artist_name": album,
                        "duration": dur_val,
                        "auto_offset": 0.0,
                    }
        except Exception:
            pass

    return None


async def get_lyrics(
    track_name: str,
    artist_name: str = "",
    album_name: str = "",
    duration: int = 0,
    language: str = "",
    video_id: str = "",
    channel: str = "",
    uploader: str = "",
    is_art_track: bool = False,
    track_type: str = "",
) -> Optional[dict]:
    """
    Fetch lyrics using multi-tier query fallback:
    1. Reject instrumental / BGM / orchestral score tracks immediately without scraping.
    2. Query LRCLIB with strict language, artist, and album isolation.
    3. Apply Wave Auto-Sync Model to compensate for intro bumpers & logo ads.
    4. Fallback to the Web Lyrics Engine if LRCLIB had no verified target-language lyrics.
    """
    if is_instrumental_or_bgm_track(track_name, album_name, artist_name, track_type):
        logger.info(f"🎼 Skipping lyrics lookup for instrumental/BGM track '{track_name}' (album={album_name!r})")
        return None

    db = database.db
    cache_id = f"{video_id}_{language.lower()}" if (video_id and language) else (video_id or "")

    # Check negative cache in database (respect cache version so stale entries auto-heal)
    if db is not None and cache_id:
        try:
            cached = await db.lyrics_cache.find_one({"_id": cache_id})
            if cached and cached.get("found") is False and cached.get("cache_ver", 1) >= LYRICS_CACHE_VERSION:
                cached_at = cached.get("cached_at")
                if cached_at:
                    if cached_at.tzinfo is None:
                        cached_at = cached_at.replace(tzinfo=timezone.utc)
                    if datetime.now(timezone.utc) - cached_at < timedelta(hours=NEGATIVE_CACHE_TTL_HOURS):
                        logger.info(f"🛑 Negative cache hit for '{track_name}' ({cache_id}) — skipping scrape")
                        return None
        except Exception as e:
            logger.debug(f"Negative cache check error: {e}")

    queries = clean_song_titles(track_name, artist_name, album_name, language)
    logger.info(f"🔍 Searching lyrics for '{track_name}' (album={album_name!r}, dur={duration}s, lang={language!r}) with candidates: {queries}")

    client = get_http_client()
    all_scored = []

    had_transient_error = False

    async def _fetch_query(q: str):
        nonlocal had_transient_error
        try:
            resp = await client.get(
                f"{LRCLIB_BASE}/search",
                params={"q": q},
                timeout=6.0,
            )
            if resp.status_code == 200:
                results = resp.json()
                if results and isinstance(results, list):
                    return (q, results)
            elif resp.status_code >= 500 or resp.status_code == 429:
                had_transient_error = True
        except Exception as e:
            had_transient_error = True
            logger.debug(f"LRCLIB search error for query '{q}': {e}")
        return (q, [])

    lrclib_plain_fallback = None
    try:
        query_results = await asyncio.gather(
            *[_fetch_query(q) for q in queries],
            return_exceptions=True
        )

        for item in query_results:
            if isinstance(item, Exception):
                continue
            q, results = item
            for r in results:
                # Title overlap filter: avoid completely unrelated songs returned by broad LRCLIB search
                clean_search_title = re.sub(r'[\(\[\{].*?[\)\]\}]', '', track_name).strip().lower()
                clean_r_title = re.sub(r'[\(\[\{].*?[\)\]\}]', '', r.get("trackName") or "").strip().lower()
                search_words = set(re.findall(r'\b\w{3,}\b', clean_search_title))
                r_words = set(re.findall(r'\b\w{3,}\b', clean_r_title))
                overlap = search_words.intersection(r_words)
                if search_words and len(overlap) < min(2, len(search_words)) and (clean_search_title not in clean_r_title and clean_r_title not in clean_search_title):
                    continue

                lang_score = _score_result_for_language(r, language, album_name)
                if lang_score <= -500:
                    # Strictly disqualified due to language mismatch (e.g. Tamil for Telugu)
                    continue

                if is_candidate_metadata_mismatch(
                    r,
                    track_name=track_name,
                    artist_name=artist_name,
                    album_name=album_name,
                    duration=duration,
                    lang_score=lang_score,
                ):
                    continue

                exp_artist = _meta_tokens(artist_name, exclude_labels=True)
                artist_bonus = 45 if (exp_artist and exp_artist.intersection(_meta_tokens(r.get("artistName") or ""))) else 0

                has_synced = bool(r.get("syncedLyrics"))

                # Duration proximity score
                dur_score = 0
                r_dur = float(r.get("duration") or 0)
                if duration > 0 and r_dur > 0:
                    diff = abs(r_dur - float(duration))
                    if diff <= 4:
                        dur_score = 30
                    elif diff <= 12:
                        dur_score = 15
                    elif diff <= 25:
                        dur_score = 5
                    elif diff > 45:
                        dur_score = -25

                # Synced coverage score: penalize truncated / half-loaded upstream LRCLIB entries
                # (e.g. a 4:18 song whose last lyric timestamp stops at 1:37)
                coverage_score = 0
                if has_synced:
                    ref_dur = float(r_dur or duration or 0)
                    if ref_dur >= 90:
                        ts_matches = re.findall(r'\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]', r.get("syncedLyrics") or "")
                        if ts_matches:
                            last_m = ts_matches[-1]
                            last_ts = int(last_m[0]) * 60 + int(last_m[1]) + (int((last_m[2] or "0").ljust(3, "0")[:3]) / 1000.0)
                            coverage = last_ts / ref_dur
                            if coverage < 0.55:
                                coverage_score = -120
                            elif coverage < 0.72:
                                coverage_score = -40
                            elif coverage >= 0.80:
                                coverage_score = 20

                total_score = lang_score + artist_bonus + (25 if has_synced else 0) + dur_score + coverage_score
                all_scored.append((total_score, has_synced, dur_score, r, q))

        if all_scored:
            all_scored.sort(key=lambda x: x[0], reverse=True)
            for total_score, has_synced, dur_score, r, q in all_scored:
                parsed = _parse_lyrics_response(r)
                if parsed and (parsed["synced_lyrics"] or parsed["plain_lyrics"]):
                    # Calculate and apply Wave Auto-Sync offset
                    first_line_t = parsed["synced_lyrics"][0]["time"] if parsed["synced_lyrics"] else 0.0
                    auto_offset = calculate_auto_sync_offset(
                        channel=channel,
                        uploader=uploader,
                        title=track_name,
                        video_dur=float(duration),
                        lrc_dur=float(parsed.get("duration", 0)),
                        first_line_time=first_line_t,
                        is_art_track=is_art_track,
                    )
                    if auto_offset > 0 and parsed["synced_lyrics"]:
                        for line in parsed["synced_lyrics"]:
                            line["time"] = max(0.0, round(line["time"] + auto_offset, 2))
                    parsed["auto_offset"] = auto_offset

                    logger.info(
                        f"🎤 Selected lyrics for '{track_name}' (query='{q}', score={total_score}, dur_score={dur_score}, auto_offset={auto_offset}s): "
                        f"{r.get('trackName')} by {r.get('artistName')}"
                    )
                    if parsed["synced_lyrics"]:
                        return parsed
                    lrclib_plain_fallback = parsed
                    break

    except Exception as e:
        logger.warning(f"Lyrics search error for '{track_name}': {e}")

    # Fallback / upgrade to YouTube Music official lyrics (LyricFind/Musixmatch timed or plain)
    ytm_diagnostics: dict = {}
    try:
        ytm_res = await fetch_ytmusic_lyrics(
            video_id=video_id,
            track_name=track_name,
            artist_name=artist_name,
            album_name=album_name,
            duration=duration,
            language=language,
            channel=channel,
            uploader=uploader,
            is_art_track=is_art_track,
            diagnostics=ytm_diagnostics,
        )
        if ytm_diagnostics.get("transient_error"):
            had_transient_error = True
        if ytm_res and (ytm_res.get("synced_lyrics") or not lrclib_plain_fallback):
            return ytm_res
    except Exception as e:
        had_transient_error = True
        logger.debug(f"YTMusic lyrics fallback error: {e}")

    if lrclib_plain_fallback:
        return lrclib_plain_fallback

    # Fallback to Web Lyrics Engine if LRCLIB & YTMusic had no verified target-language lyrics
    try:
        web_res = await fetch_web_lyrics(
            title=track_name,
            album=album_name,
            language=language,
            duration=duration,
            channel=channel,
            uploader=uploader,
            is_art_track=is_art_track,
        )
        if web_res:
            return web_res
    except Exception as e:
        had_transient_error = True
        logger.debug(f"Web lyrics fallback error: {e}")

    # Negative Caching: Only record a miss when ALL sources completed cleanly with no transient errors/timeouts
    if db is not None and cache_id and not had_transient_error:
        try:
            await db.lyrics_cache.update_one(
                {"_id": cache_id},
                {
                    "$set": {
                        "lyrics": None,
                        "synced": False,
                        "found": False,
                        "cache_ver": LYRICS_CACHE_VERSION,
                        "cached_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True
            )
            logger.info(f"🛑 Negative cached (no lyrics found) for '{track_name}' ({cache_id}) with {NEGATIVE_CACHE_TTL_HOURS}-hr TTL")
        except Exception as e:
            logger.debug(f"Failed to record negative lyrics cache: {e}")
    elif had_transient_error:
        logger.info(f"⚠️ Skipping negative cache for '{track_name}' ({cache_id}) due to transient provider error/timeout")

    return None


def _parse_lyrics_response(data: dict) -> dict:
    """Parse LRCLIB response into standardized format with English transliteration."""
    result = {
        "source": "lrclib",
        "synced_lyrics": [],
        "plain_lyrics": "",
        "track_name": data.get("trackName", ""),
        "artist_name": data.get("artistName", ""),
        "duration": data.get("duration", 0),
        "auto_offset": 0.0,
    }

    synced_lrc = data.get("syncedLyrics", "")
    if synced_lrc:
        result["synced_lyrics"] = _parse_lrc(synced_lrc)

    plain = data.get("plainLyrics", "")
    if plain:
        # Transliterate Indic scripts to English spelling
        result["plain_lyrics"] = transliterate_indic_to_english(plain)

    return result


def _parse_lrc(lrc_text: str) -> List[Dict]:
    """Parse LRC timestamped strings into [{time, text}] with English transliteration."""
    lines = []
    pattern = re.compile(r'\[(\d+):(\d+)(?:\.(\d+))?\](.*)')

    for line in lrc_text.strip().split('\n'):
        match = pattern.match(line.strip())
        if match:
            minutes = int(match.group(1))
            seconds = int(match.group(2))
            frac_str = match.group(3)
            frac = 0.0
            if frac_str:
                if len(frac_str) == 1:
                    frac = int(frac_str) / 10.0
                elif len(frac_str) == 2:
                    frac = int(frac_str) / 100.0
                else:
                    frac = int(frac_str[:3]) / 1000.0

            text = match.group(4).strip()
            time_seconds = minutes * 60 + seconds + frac

            if text:
                # Transliterate Telugu/Indic words to English spelling
                romanized_text = transliterate_indic_to_english(text)
                lines.append({
                    "time": round(time_seconds, 2),
                    "text": romanized_text,
                })

    return lines


class LyricsService:
    """Service namespace for lyrics retrieval, normalization, and caching."""

    get_lyrics = staticmethod(get_lyrics)
    clean_song_titles = staticmethod(clean_song_titles)
    calculate_auto_sync_offset = staticmethod(calculate_auto_sync_offset)
    fetch_web_lyrics = staticmethod(fetch_web_lyrics)
