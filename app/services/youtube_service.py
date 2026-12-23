"""
Wave - YouTube Service
Search YouTube for songs and extract audio metadata & stream URLs using yt-dlp.
"""

import yt_dlp
import asyncio
from concurrent.futures import ThreadPoolExecutor
import glob
import logging
import os
import shutil
import threading
from typing import Optional, List, Dict
from datetime import datetime, timezone, timedelta
import re
import json

from difflib import SequenceMatcher
from app.config import settings
from app.database import database
from app.services.http_client import get_http_client
from app.utils.serializers import clean_spotify_title
from app.utils.cache import TTLCache

logger = logging.getLogger(__name__)

# Dedicated bounded thread pool for yt-dlp / ytmusicapi worker threads
_ytdlp_workers = max(10, int(getattr(settings, "ytdlp_max_workers", 16)))
_ytdlp_executor = ThreadPoolExecutor(max_workers=_ytdlp_workers, thread_name_prefix="ytdlp_worker")

# Lazy thread-safe YTMusic singleton (official audio Art Tracks without movie dialogues/ads)
_ytmusic_client = None
_ytmusic_lock = threading.Lock()


def _get_ytmusic():
    """Return a shared YTMusic client instance, or None if unavailable."""
    global _ytmusic_client
    if _ytmusic_client is not None:
        return _ytmusic_client
    with _ytmusic_lock:
        if _ytmusic_client is not None:
            return _ytmusic_client
        try:
            from ytmusicapi import YTMusic
            _ytmusic_client = YTMusic()
        except Exception as e:
            logger.debug(f"YTMusic init skipped: {e}")
            _ytmusic_client = None
        return _ytmusic_client

# Duration thresholds (in seconds)
# Typical individual songs are between 90s and 300s (under 5 minutes).
# Hard ceiling: 360s (6 minutes). Anything > 360s is considered a playlist/compilation.
MAX_SONG_DURATION = 360
MIN_SONG_DURATION = 45
IDEAL_SONG_DURATION_MAX = 300

# Verified Major Record Labels & Production Studios
OFFICIAL_RECORD_LABELS = [
    # T-Series (National & Regional)
    "t-series", "tseries", "t series", "t-series telugu", "t-series tamil",
    "t-series kannada", "t-series malayalam", "t-series apna punjab", "t-series bhakti sagar",
    "t-series bangla", "t-series pop chartbusters", "t-series regional", "t-series stage",
    # Aditya Music
    "aditya music", "adityamusic", "aditya movies", "aditya devotional",
    "aditya music telugu", "aditya music tamil",
    # Saregama (National & Regional)
    "saregama", "saregama music", "saregama telugu", "saregama tamil", "saregama south",
    "saregama malayalam", "saregama kannada", "saregama hum bhojpuri", "saregama bengali",
    "saregama classical", "saregama punjabi", "saregama ghazal",
    # Sony Music
    "sony music", "sonymusic", "sony music south", "sonymusicsouthvevo", "sony music india",
    "sonymusicindiavevo", "sony music entertainment",
    # Zee Music
    "zee music", "zeemusic", "zee music company", "zee music south", "zee music telugu",
    "zee music tamil", "zee music kannada", "zee music bhojpuri", "zee music classics",
    # Think Music
    "think music", "think music india", "think music telugu", "think music tamil",
    "think music malayalam", "think music kannada",
    # Lahari Music
    "lahari music", "lahari", "lahari music | t-series", "lahari telugu", "lahari tamil", "lahari kannada",
    # Tips
    "tips official", "tips telugu", "tips tamil", "tips industries", "tips punjabi",
    "tips bhojpuri", "tips music", "tips films",
    # Sun Pictures / Network
    "sun pictures", "sun tv", "sun music", "sun nxt",
    # YRF & Eros
    "yrf", "yash raj films", "yrf music", "eros now", "eros now music",
    # Malayalam / Tamil / Kannada / Punjabi specialists
    "muzik247", "divo music", "divo movies", "divo", "u1 records", "u1 music",
    "speed records", "white hill music", "saga hits", "saga music", "geet mp3", "jass records",
    "anand audio", "jhankar music", "a2 music", "ashwini recording company",
    "times music", "junglee music", "venus", "venus worldwide",
    # Global Majors & VEVO
    "universal music", "warner music", "warner records", "vevo", "columbia records",
    "atlantic records", "interscope", "republic records", "def jam", "rca records",
    # Regional film production houses releasing official soundtracks
    "mango music", "madhura audio", "madhura music", "svf music", "svf", "amara muzik",
    "satyam videos", "satyam audios", "manorama music", "goodwill entertainments",
    "behindwoods", "behindwoods air", "kvn productions", "kvn", "mythri movie makers",
    "geetha arts", "sri venkateswara creations", "svc", "hombale films",
    "vyjayanthi network", "vyjayanthi movies", "lyca productions", "red giant movies",
    "dharma productions", "nadiadwala grandson",
]

# Verified Celebrity Artists, Music Directors & Professional Singers
OFFICIAL_CELEBRITY_ARTISTS = [
    # Top Composers & Music Directors
    "anirudh", "anirudh ravichander", "a.r. rahman", "ar rahman", "a r rahman",
    "devi sri prasad", "dsp", "thaman s", "s. thaman", "thaman", "santhosh narayanan",
    "harris jayaraj", "yuvan shankar raja", "ilaiyaraaja", "ilayaraja", "m.m. keeravaani",
    "m m keeravaani", "keeravaani", "m m kreem", "g.v. prakash", "gv prakash",
    "g v prakash kumar", "d. imman", "d imman", "hiphop tamizha", "sushin shyam",
    "hesham abdul wahab", "sam c.s.", "sam cs", "mickey j meyer", "mickey j. meyer",
    "vivek-mervin", "vivek mervin", "vidyasagar", "sachin-jigar", "sachin jigar",
    "pritam", "amit trivedi", "vishal-shekhar", "vishal shekhar", "shankar-ehsaan-loy",
    "ajay-atul", "mithoon", "amaal mallik", "tanishk bagchi", "bheems ceciroleo",
    "bheems cecirolio", "bheems", "chaitan bharadwaj", "sai abhyankkar", "radhan",
    # Top Celebrity Singers
    "arijit singh", "sid sriram", "shreya ghoshal", "s.p. balasubrahmanyam", "spb",
    "s p balasubrahmanyam", "k.j. yesudas", "kj yesudas", "k.s. chithra", "ks chithra",
    "s. janaki", "s janaki", "hariharan", "shankar mahadevan", "sonu nigam",
    "shaan", "mohit chauhan", "armaan malik", "vishal mishra", "darshan raval",
    "jubin nautiyal", "atif aslam", "neha kakkar", "diljit dosanjh", "badshah",
    "guru randhawa", "ap dhillon", "karan aujla", "pradeep kumar", "anurag kulkarni",
    "ram miriyala", "rahul sipligunj", "mangli", "jasleen royal", "jonita gandhi",
    "sunidhi chauhan", "chinmayi", "shakthisree gopalan", "dhee", "andrea jeremiah",
    "vijay prakash", "karthik", "unni menon", "sujatha mohan", "sujatha", "mano",
    "swarnalatha", "haricharan", "naresh iyer", "lucky ali", "kk", "udit narayan",
    "kumar sanu", "alka yagnik", "kavita krishnamurthy", "lata mangeshkar",
    "mohammed rafi", "kishore kumar", "asha bhosle", "mukesh",
    # Global Icons
    "taylor swift", "ed sheeran", "the weeknd", "bruno mars", "dua lipa", "billie eilish",
    "justin bieber", "adele", "drake", "coldplay", "imagine dragons", "eminem",
    "post malone", "charlie puth", "shawn mendes", "alan walker", "avicii",
    "rihanna", "beyonce", "katy perry", "maroon 5", "selena gomez", "david guetta", "marshmello"
]

# Unofficial channel indicators to reject
UNOFFICIAL_CHANNELS = [
    "editz", "edits", "editor", "status", "whatsapp", "slowed", "reverb", "nightcore",
    "bass boosted", "bassboosted", "8d audio", "3d audio", "fan club", "fanclub",
    "fan made", "fan page", "dance floor", "dance cover", "choreography", "talkies",
    "movies", "cinema", "infinitum", "filmy", "film review", "reaction", "reviews",
    "public talk", "vlog", "vlogs", "troll", "comedy", "scenes", "clips", "shorts",
    "night vibe", "lofi zone", "lofi", "chill vibe", "vibes only", "song lyrics", "musical bytes",
    "musical haven", "jukebox world", "playlist hub", "playlist", "mix labs", "audio hub",
    "lyric video", "lyrics video", "romantic songs", "top trending", "top playlist", "non stop",
    "top bollywood", "top pop", "billboard top", "chill lofi", "lofi girl", "chilli music",
    "the paradise", "part-1", "part-2", "hit official", "trending hits daily", "timeflow rhythm",
    "grow music", "jsvibes music", "top hits"
]

# Patterns for compilation, jukebox, playlist, or movie videos
COMPILATION_PATTERNS = [
    r"\bjukebox\b", r"\baudio jukebox\b", r"\bvideo jukebox\b", r"\bmega jukebox\b",
    r"\ball songs\b", r"\bfull album\b", r"\bsuper hits collection\b", r"\bhit songs collection\b",
    r"\bsuperhit songs\b", r"\bsuper hit songs\b", r"\bpower packed hits\b", r"\bblockbuster hits\b",
    r"\btop\s*\d+\b", r"\bback to back\b", r"\bnon\s*stop\b", r"\bnonstop\b",
    r"\bcompilation\b", r"\bbest of\b", r"\baudio playlist\b", r"\bvideo playlist\b",
    r"\bevergreen hits\b", r"\bsuperhits collection\b", r"\bvol\.\s*\d+", r"\bvolume\s*\d+",
    r"\bpart[\s-]*\d+\s*full\b", r"\bpart[\s-]*\d+\b",
    r"\bfull movie\b", r"\bmovie scenes\b", r"\bfull hd movie\b", r"\bmovie online\b",
    r"\bpress meet\b", r"\bpublic talk\b", r"\bsuccess meet\b",
    r"\bslowed\s*(\+|\&)?\s*reverb\b", r"\bbass boosted\b", r"\b8d audio\b", r"\b3d audio\b",
    r"\bwhatsapp status\b", r"\bstatus video\b", r"\bdance cover\b", r"\breaction\b",
    r"\bfan made\b", r"\bedit audio\b", r"\b1 hour loop\b", r"\b10 hours\b",
    r"\b1 hour version\b", r"\bloop\b", r"\bdj remix\b", r"\bmashup\b",
    r"\b\d+\s*trending\s*songs\b", r"\bpop\s*music\s*\d{4}\b", r"\btop\s*hits\s*\d{4}\b",
    r"\bpopular\s*songs\s*\d{4}\b", r"\bbollywood\s*songs\s*\d{4}\b", r"\bspotify\s*\d{4}\b",
    r"\bspotify\s*hits\b", r"\bno\s*ads\b", r"\bthis\s*week\b", r"\bultimate\s*playlist\b",
    r"\bchill\s*lofi\b", r"\blofi\s*beats\b", r"\blofi\s*mix\b", r"\bbeats\s*to\s*relax\b",
    r"\bstress\s*relief\b", r"\bmeditation\s*music\b", r"\bbest\s*romantic\s*songs\b",
    r"\blatest\s*romantic\s*songs\b", r"\btop\s*playlist\s*songs\b", r"\bbollywood\s*romance\b",
    r"\btop\s*\d+\s*hits\b", r"\btop\s*\d+\s*bollywood\b", r"\btop\s*\d+\s*telugu\b",
    r"\btop\s*\d+\s*tamil\b"
]


def is_official_music_source(uploader: str, title: str = "") -> bool:
    """
    Check if the uploader is an official record label (e.g. T-Series, Aditya Music, Saregama),
    an Official Artist Channel ending with ' - Topic', a VEVO channel, or a verified celebrity singer/composer.
    """
    if not uploader:
        return False
    u = uploader.lower().strip()

    # 1. YouTube Official Artist Channel (OAC)
    if u.endswith(" - topic"):
        return True

    # 2. VEVO official channel
    if "vevo" in u:
        return True

    # 3. Major Record Labels & Production Studios
    if any(label in u for label in OFFICIAL_RECORD_LABELS):
        return True

    # 4. Celebrity Artists / Composers / Singers
    if any(artist in u for artist in OFFICIAL_CELEBRITY_ARTISTS):
        return True

    # 5. Title mentions official production with studio tag
    t = (title or "").lower()
    if any(label in t for label in ["t-series", "aditya music", "saregama", "sony music", "zee music"]):
        return True

    # 6. Channel has explicit official indicators and is not blacklisted
    if any(w in u for w in ["records", "studios", "pictures", "films", "entertainment"]):
        if not is_unofficial_source(uploader):
            return True

    return False


def is_unofficial_source(uploader: str) -> bool:
    """
    Check if uploader is an amateur/fan-made channel (editz, status, slowed, fanclub, etc.).
    """
    if not uploader:
        return False
    u = uploader.lower().strip()

    # Don't flag official labels even if they have "music" or "movies" (e.g. Aditya Movies)
    if any(label in u for label in OFFICIAL_RECORD_LABELS):
        return False
    if u.endswith(" - topic") or "vevo" in u:
        return False

    return any(pattern in u for pattern in UNOFFICIAL_CHANNELS)


_COMPILATION_ALBUM_RE = re.compile(
    r"\b("
    r"best\s+of|musical\s+years|years\s+of\s+tollywood|years\s+of\s+bollywood|"
    r"best\s+(?:telugu|tamil|hindi|malayalam|kannada|punjabi|english)\s+hits|"
    r"evergreen|golden\s+(?:hits|classics|oldies|memories)|old\s+is\s+gold|"
    r"greatest\s+hits|super\s+hits|all\s+time\s+hits|top\s+\d+|"
    r"100\s+hits|50\s+hits|non\s*stop|jukebox|anthology|retro\s+hits|"
    r"classic\s+hits|vintage\s+hits|hits\s+of\s+\d{4}|ultimate\s+(?:hits|collection)|"
    r"essential\s+collection|compilation|mega\s+hits|timeless\s+classics"
    r")\b",
    re.IGNORECASE,
)


def _extract_year_int(val: object) -> Optional[int]:
    """Parse a valid 4-digit release year (1930-2030) from YTMusic metadata."""
    if val is None or val == "":
        return None
    m = re.search(r"\b(19[3-9]\d|20[0-3]\d)\b", str(val))
    if not m:
        return None
    yr = int(m.group(1))
    return yr if 1930 <= yr <= 2030 else None


def is_compilation_album(album_name: str) -> bool:
    """Detect compilation / anthology / throwback collection album names."""
    if not album_name:
        return False
    return bool(_COMPILATION_ALBUM_RE.search(str(album_name)))


def is_dubbed_album_marker(album_name: str, target_lang: str) -> bool:
    """
    Detect explicit dubbed-language album markers such as 'Movie (Telugu)' or 'Movie - Telugu'.
    Native regional soundtracks rarely append their own language name to the album title.
    """
    if not album_name or not target_lang:
        return False
    lang_low = target_lang.strip().lower()
    if lang_low not in ("telugu", "tamil", "hindi", "malayalam", "kannada"):
        return False
    alb = str(album_name).strip()
    pattern = rf"(\(\s*{re.escape(lang_low)}(?:\s+version|\s+ost|\s+soundtrack)?\s*\)|\[\s*{re.escape(lang_low)}(?:\s+version|\s+ost|\s+soundtrack)?\s*\]|-\s*{re.escape(lang_low)}\s*$)"
    return bool(re.search(pattern, alb, re.IGNORECASE))


def is_compilation_or_junk(title: str, duration: int = 0) -> bool:
    """
    Check if title or duration indicates a compilation, jukebox, full album, movie, or fan-modified audio.
    """
    if duration > MAX_SONG_DURATION:
        return True
    t = (title or "").lower()
    for p in COMPILATION_PATTERNS:
        if re.search(p, t):
            return True
    return False


def is_valid_single_song(track: dict, strict_official: bool = False) -> bool:
    """
    Validates that a track is a genuine single song:
    - Duration between MIN_SONG_DURATION (45s) and MAX_SONG_DURATION (360s)
    - Not a compilation, jukebox, full album, or movie
    - Not from an unofficial channel (editz, status, slowed, fan made, etc.)
    - track_type is 'song' or 'bgm' (not 'playlist')
    - If strict_official=True: MUST be from an official record label, Topic channel,
      VEVO, or verified celebrity artist.
    """
    if not track or not isinstance(track, dict):
        return False
    dur = int(track.get("duration") or 0)
    if dur > MAX_SONG_DURATION:
        return False
    if 0 < dur < MIN_SONG_DURATION:
        return False
    title = track.get("title") or track.get("track_name") or ""
    if is_compilation_or_junk(title, dur):
        return False
    uploader = track.get("artist") or track.get("uploader") or track.get("channel") or ""
    if is_unofficial_source(uploader):
        return False
    if track.get("track_type") == "playlist":
        return False
    if strict_official:
        is_official = track.get("is_official") or is_official_music_source(uploader, title)
        if not is_official:
            return False
    return True


_SEARCH_STOPWORDS = {
    "song", "songs", "audio", "video", "music", "album", "albums", "full", "all",
    "hits", "hit", "ost", "soundtrack", "mp3", "lyrics", "lyrical", "4k", "8k",
    "hd", "official", "jukebox", "track", "tracks", "movie",
    "latest", "new", "top", "best", "trending", "popular", "super", "blockbuster",
    "chartbuster", "chartbusters", "global", "melody", "melodies", "pleasant",
    "soulful", "upbeat", "feel", "good", "fresh", "energetic", "morning",
    "afternoon", "evening", "night", "playlist", "collection", "mix",
}

_SEARCH_LANG_WORDS = {
    "telugu": "Telugu", "tamil": "Tamil", "hindi": "Hindi",
    "malayalam": "Malayalam", "kannada": "Kannada", "punjabi": "Punjabi",
    "english": "English", "bengali": "Bengali", "bangla": "Bengali",
    "marathi": "Marathi", "gujarati": "Gujarati", "bhojpuri": "Bhojpuri",
}

_album_search_cache = TTLCache(maxsize=200, default_ttl=3600.0)


def _extract_core_search_query(query: str) -> str:
    """Strip generic search noise & language modifiers to extract the core song/movie/artist query."""
    if not query:
        return ""
    tokens = re.findall(r"[a-zA-Z0-9\u0900-\u0D7F]+", query.strip())
    core = [
        t for t in tokens
        if t.lower() not in _SEARCH_STOPWORDS and t.lower() not in _SEARCH_LANG_WORDS
    ]
    return " ".join(core).strip()


def _extract_query_languages(query: str) -> set[str]:
    """Return explicit language names mentioned in the user's search query."""
    if not query:
        return set()
    langs = set()
    for word in re.findall(r"[a-zA-Z]+", query.lower()):
        if word in _SEARCH_LANG_WORDS:
            langs.add(_SEARCH_LANG_WORDS[word].lower())
    return langs


def compute_track_quality_score(track: dict, query: str = "") -> float:
    """
    Computes ranking score for YouTube search results combining source quality,
    duration validity, query relevance (title/album/movie/artist), and language parity.
    """
    score = 0.0
    dur = int(track.get("duration") or 0)
    upl = track.get("artist") or track.get("uploader") or track.get("channel") or ""
    title = track.get("title") or track.get("track_name") or ""
    album = track.get("album") or ""
    movie = track.get("movie") or ""
    track_lang = (track.get("language") or "").strip().lower()

    if is_official_music_source(upl, title):
        score += 100.0
    elif any(w in upl.lower() for w in ["music", "records", "audio", "studios"]):
        score += 35.0

    # Prioritize clean YouTube Music studio audio Art Tracks over video uploads
    if track.get("is_art_track") or track.get("source") in ("ytmusic", "ytmusic_related"):
        score += 140.0

    if track.get("from_album_match"):
        score += 70.0

    if is_unofficial_source(upl):
        score -= 150.0

    if dur > MAX_SONG_DURATION:
        score -= 300.0
    elif 90 <= dur <= IDEAL_SONG_DURATION_MAX:
        score += 30.0
    elif MIN_SONG_DURATION <= dur <= MAX_SONG_DURATION:
        score += 15.0

    # Query relevance matching across title, movie/album, and artist
    if query:
        core_q = _extract_core_search_query(query) or query.strip()
        core_words = [w.lower() for w in re.findall(r"[a-zA-Z0-9]{2,}", core_q)]
        norm_core = _normalize_lang_match_text(core_q)
        norm_title = _normalize_lang_match_text(title)
        norm_movie = _normalize_movie_name(movie)
        norm_album = _normalize_movie_name(album)
        title_l = title.lower()
        movie_l = f"{movie} {album}".lower()
        artist_l = upl.lower()

        any_match = False

        if norm_core:
            if norm_movie == norm_core or norm_album == norm_core:
                score += 260.0
                any_match = True
            elif (movie and _movies_match(core_q, movie)) or (album and _movies_match(core_q, album)):
                score += 150.0
                any_match = True
            elif re.search(rf"\b{re.escape(norm_core)}\b", f"{norm_movie} {norm_album}"):
                score += 140.0
                any_match = True

            if norm_title == norm_core:
                score += 240.0
                any_match = True
            elif re.search(rf"\b{re.escape(norm_core)}\b", norm_title):
                score += 110.0
                any_match = True

        for w in core_words:
            w_pat = rf"\b{re.escape(w)}\b"
            if re.search(w_pat, title_l) or w in title_l:
                score += 45.0
                any_match = True
            if re.search(w_pat, movie_l) or w in movie_l:
                score += 40.0
                any_match = True
            if re.search(w_pat, artist_l) or w in artist_l:
                score += 35.0
                any_match = True

        query_langs = _extract_query_languages(query)
        if query_langs and track_lang:
            if track_lang in query_langs:
                score += 80.0
            else:
                score -= 250.0

        if core_words and not any_match:
            score -= 180.0

    return score

# yt-dlp options for fast flat search
SEARCH_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": True,
    "skip_download": True,
    "ignoreerrors": True,
    "no_color": True,
    "socket_timeout": 15,
}

def _get_node_binary() -> Optional[str]:
    """Locate a Node.js binary (system PATH or bundled nodejs_wheel) for yt-dlp EJS challenge solving."""
    found = shutil.which("node")
    if found:
        return found
    try:
        import nodejs_wheel  # type: ignore
        pkg_dir = os.path.dirname(nodejs_wheel.__file__)
        candidate = os.path.join(pkg_dir, "bin", "node")
        if os.path.exists(candidate):
            return candidate
    except Exception:
        pass
    site_matches = glob.glob(os.path.join(os.path.dirname(os.path.dirname(yt_dlp.__file__)), "nodejs_wheel", "bin", "node"))
    if site_matches and os.path.exists(site_matches[0]):
        return site_matches[0]
    return None


_cookies_file_cache: Optional[str] = None


def _get_youtube_cookies_file() -> Optional[str]:
    """Locate or materialize an optional Netscape YouTube cookies.txt file from env."""
    global _cookies_file_cache
    if _cookies_file_cache and os.path.exists(_cookies_file_cache):
        return _cookies_file_cache
    path_env = (os.environ.get("YOUTUBE_COOKIES_FILE") or "").strip()
    if path_env and os.path.exists(path_env):
        _cookies_file_cache = path_env
        return _cookies_file_cache
    raw_txt = (os.environ.get("YOUTUBE_COOKIES_TXT") or "").strip()
    if raw_txt:
        import tempfile
        try:
            dest = os.path.join(tempfile.gettempdir(), "wave_yt_cookies.txt")
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(raw_txt.replace("\\n", "\n"))
            _cookies_file_cache = dest
            return _cookies_file_cache
        except Exception:
            pass
    return None


def _base_ytdlp_js_opts() -> dict:
    """Return js_runtimes and optional cookiefile config for yt-dlp."""
    opts: dict = {}
    node_bin = _get_node_binary()
    if node_bin:
        opts["js_runtimes"] = {"node": {"path": node_bin}}
    cookiefile = _get_youtube_cookies_file()
    if cookiefile:
        opts["cookiefile"] = cookiefile
    return opts


# yt-dlp options for stream URL extraction (default prefers highest perceptual quality Opus/AAC)
STREAM_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "format": "ba[acodec^=opus]/ba[ext=m4a][acodec^=mp4a]/ba[acodec!=none]/bestaudio/ba/b/18/best",
    "extractor_args": {
        "youtube": {
            "player_client": ["visionos"],
        }
    },
    "ignoreerrors": False,
    "ignore_no_formats_error": True,
    "no_color": True,
    "socket_timeout": 5,
    "retries": 0,
    "extractor_retries": 1,
}


def get_stream_opts(codec: str = "auto") -> dict:
    """Return yt-dlp extraction options tuned for device codec support."""
    codec_norm = (codec or "auto").lower().strip()
    if codec_norm == "opus":
        fmt = "ba[acodec^=opus]/ba[ext=webm]/ba[acodec!=none]/bestaudio/ba/b/18/best"
        clients = ["visionos"]
    elif codec_norm == "aac":
        fmt = "ba[ext=m4a][acodec^=mp4a]/ba[ext=m4a]/ba[acodec!=none]/bestaudio/ba/b/18/best"
        clients = ["visionos"]
    else:
        fmt = STREAM_OPTS["format"]
        clients = ["visionos"]
    opts = dict(STREAM_OPTS)
    opts["format"] = fmt
    opts["extractor_args"] = {"youtube": {"player_client": clients}}
    opts.update(_base_ytdlp_js_opts())
    return opts


_TELUGU_EXCLUSIVE_ARTISTS = [
    "devi sri prasad", "thaman s", "s. thaman", "mickey j meyer", "mickey j. meyer",
    "bheems ceciroleo", "bheems cecirolio", "chaitan bharadwaj", "ram miriyala",
    "rahul sipligunj", "anurag kulkarni", "anurag kulakarni", "kaala bhairava",
    "kasarla shyam", "ramajogayya sastry", "anantha sriram", "anantha sreeram",
    "bhaskarabhatla", "sirivennela", "chandrabose", "chandra bose", "veturi",
    "krishna kanth", "kalyan chakravarthy", "kittu vissapragada", "vivek sagar",
    "vijai bulganin", "mangli", "geetha arts", "mythri movie makers",
    "sri venkateswara creations", "vyjayanthi movies", "vyjayanthi network",
]
_TAMIL_EXCLUSIVE_ARTISTS = [
    "yugabharathi", "arun raja kamraj", "madhan karky", "na. muthukumar",
    "vairamuthu", "dhibu ninan thomas", "sai abhyankkar", "think indie",
    "lyca productions", "red giant movies",
]
_HINDI_EXCLUSIVE_ARTISTS = [
    "pritam", "mithoon", "sachin-jigar", "sachin jigar", "vishal-shekhar",
    "vishal shekhar", "tanishk bagchi", "amaal mallik", "atif aslam",
    "jubin nautiyal", "darshan raval", "aditya rikhari", "vishal mishra",
    "sachet-parampara", "irshad kamil", "amitabh bhattacharya", "ankit tiwari",
    "tulsi kumar", "stebin ben", "anuv jain", "prateek kuhad", "dharma productions",
]
_PUNJABI_EXCLUSIVE_ARTISTS = [
    "diljit dosanjh", "ap dhillon", "karan aujla", "sidhu moose wala",
    "guru randhawa", "harrdy sandhu", "ammy virk",
]
_MALAYALAM_EXCLUSIVE_ARTISTS = [
    "sushin shyam", "dabzee", "rex vijayan", "vineeth sreenivasan", "vinayak sasikumar",
]
_ENGLISH_EXCLUSIVE_ARTISTS = [
    "ed sheeran", "taylor swift", "charlie puth", "dua lipa", "the weeknd",
    "bruno mars", "justin bieber", "billie eilish", "shawn mendes", "maroon 5",
    "coldplay", "imagine dragons", "post malone", "adele", "drake", "eminem",
    "rihanna", "katy perry", "selena gomez", "one direction", "camila cabello",
    "alan walker", "avicii", "david guetta", "marshmello", "ariana grande",
    "harry styles", "olivia rodrigo", "sabrina carpenter", "sam smith",
    "lewis capaldi", "onerepublic", "the chainsmokers", "miley cyrus", "khalid",
    "doja cat", "kendrick lamar", "travis scott", "calvin harris", "martin garrix",
    "kygo", "niall horan", "backstreet boys", "linkin park", "sia", "zayn",
    "vevo", "atlantic records", "republic records", "columbia records",
    "warner records", "interscope", "def jam", "rca records",
]


def _has_artist_token(text_lower: str, names: List[str]) -> bool:
    for name in names:
        if re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", text_lower):
            return True
    return False


def detect_language(raw_title: str, uploader: str, query: str = "") -> str:
    """Detect language of a song from title, uploader, or query."""
    combined = f"{raw_title} {uploader} {query}".lower()
    lang_map = {
        "telugu": "Telugu", "tollywood": "Telugu",
        "tamil": "Tamil", "kollywood": "Tamil",
        "hindi": "Hindi", "bollywood": "Hindi",
        "malayalam": "Malayalam", "mollywood": "Malayalam",
        "kannada": "Kannada", "sandalwood": "Kannada",
        "punjabi": "Punjabi",
        "english": "English", "bengali": "Bengali", "bangla": "Bengali",
        "marathi": "Marathi", "gujarati": "Gujarati", "bhojpuri": "Bhojpuri",
        "korean": "Korean", "spanish": "Spanish", "japanese": "Japanese"
    }
    for k, v in lang_map.items():
        if re.search(r"\b" + k + r"\b", combined):
            return v

    # Native script detection on title/uploader text
    title_upl = f"{raw_title} {uploader}"
    if any("\u0C00" <= ch <= "\u0C7F" for ch in title_upl):
        return "Telugu"
    if any("\u0B80" <= ch <= "\u0BFF" for ch in title_upl):
        return "Tamil"
    if any("\u0D00" <= ch <= "\u0D7F" for ch in title_upl):
        return "Malayalam"
    if any("\u0C80" <= ch <= "\u0CFF" for ch in title_upl):
        return "Kannada"
    if any("\u0900" <= ch <= "\u097F" for ch in title_upl):
        return "Hindi"
    if any("\u0A00" <= ch <= "\u0A7F" for ch in title_upl):
        return "Punjabi"
    if any("\u0980" <= ch <= "\u09FF" for ch in title_upl):
        return "Bengali"

    upl_lower = uploader.lower()
    if any(k in upl_lower for k in ["think music telugu", "aditya music", "mango music", "lahari", "saregama telugu", "zee music telugu", "madhura", "t-series telugu"]):
        return "Telugu"
    if any(k in upl_lower for k in ["think music india", "think music tamil", "sun pictures", "divo", "u1 records", "sony music south", "saregama tamil", "behindwoods", "sony music tamil", "zee music tamil", "tips tamil"]):
        return "Tamil"
    if any(k in upl_lower for k in ["t-series", "zee music", "yrf", "sony music india", "tips official", "eros now", "saregama music"]):
        return "Hindi"
    if any(k in upl_lower for k in ["muzik247", "123musix", "goodwill", "saregama malayalam"]):
        return "Malayalam"
    if any(k in upl_lower for k in ["anand audio", "jhankar", "a2 music"]):
        return "Kannada"
    if any(k in upl_lower for k in ["speed records", "apna punjab", "geet mp3"]):
        return "Punjabi"

    # Unambiguous artist / lyricist / label signatures on track's own metadata (never query)
    own_lower = title_upl.lower()
    if _has_artist_token(own_lower, _TELUGU_EXCLUSIVE_ARTISTS):
        return "Telugu"
    if _has_artist_token(own_lower, _TAMIL_EXCLUSIVE_ARTISTS):
        return "Tamil"
    if _has_artist_token(own_lower, _HINDI_EXCLUSIVE_ARTISTS):
        return "Hindi"
    if _has_artist_token(own_lower, _PUNJABI_EXCLUSIVE_ARTISTS):
        return "Punjabi"
    if _has_artist_token(own_lower, _MALAYALAM_EXCLUSIVE_ARTISTS):
        return "Malayalam"
    if _has_artist_token(own_lower, _ENGLISH_EXCLUSIVE_ARTISTS):
        return "English"

    return ""


def _clean_part(text: str) -> str:
    """Clean video noise tags from an individual title segment."""
    s = text
    noise_patterns = [
        # Official tags
        r'\(Official\s*(Music\s*)?Video\)',
        r'\[Official\s*(Music\s*)?Video\]',
        r'\(Official\s*Audio\)',
        r'\[Official\s*Audio\]',
        r'\(Official\s*Song\)',
        r'\[Official\s*Song\]',
        r'\(Official\s*Lyric\s*Video\)',
        r'\[Official\s*Lyric\s*Video\]',
        r'\(Official\)',
        r'\[Official\]',
        r'\(Lyric\s*Video\)',
        r'\[Lyric\s*Video\]',
        r'\(Lyrical\s*Video\)',
        r'\[Lyrical\s*Video\]',
        r'\bLyrical\s*Video\b',
        r'\bLyric\s*Video\b',
        r'\(Audio\)',
        r'\[Audio\]',
        r'\(Visualizer\)',
        r'\[Visualizer\]',
        r'\(Video\)',
        r'\[Video\]',
        r'4K\s*Ultra\s*HD\s*Video\s*Song',
        r'4K\s*Video\s*Song',
        r'4K\s*Full\s*Video',
        r'4K\s*Video',
        r'4K\s*Song',
        r'\b4K\b',
        r'\b8K\b',
        r'Full\s*HD\s*Video\s*Song',
        r'Full\s*HD\s*Video',
        r'\bFull\s*Video\s*Song\b',
        r'\bVideo\s*Song\b',
        r'\bFull\s*Song\b',
        r'\bFull\s*Video\b',
        r'\bHD\s*Video\b',
        r'\bHD\s*Song\b',
        r'\bHD\b',
        r'Official\s*Video',
        r'Official\s*Song',
        r'Music\s*Video',
        r'Promotional\s*Video',
        r'Promo\s*Video',
        r'Promo\s*Song',
        r'\(Unplugged\)',
        r'\[Unplugged\]',
        r'\bUnplugged\s*Version\b',
        r'\bUnplugged\b',
        r'\(Remastered\)',
        r'\[Remastered\]',
        r'\bRemastered\b',
        r'\(Movie\s*Version\)',
        r'\[Movie\s*Version\]',
        r'\bMovie\s*Version\b',
        r'\(Film\s*Version\)',
        r'\[Film\s*Version\]',
        r'\bFilm\s*Version\b',
        r'\(8D\s*Audio\)',
        r'\[8D\s*Audio\]',
        r'\b8D\s*Audio\b',
        r'\(Bass\s*Boosted\)',
        r'\[Bass\s*Boosted\]',
        r'\bBass\s*Boosted\b',
        r'\(Slowed\s*\+?\s*Reverb\)',
        r'\[Slowed\s*\+?\s*Reverb\]',
        r'\bSlowed\s*\+?\s*Reverb\b',
        r'\(Slowed\)',
        r'\[Slowed\]',
        r'\(Reverb\)',
        r'\[Reverb\]',
        r'\(Live\)',
        r'\[Live\]',
        r'\bLive\s*Version\b',
        r'\(Acoustic\)',
        r'\[Acoustic\]',
        r'\bAcoustic\s*Version\b',
        r'\(Cover\)',
        r'\[Cover\]',
        r'\bCover\s*Version\b',
        r'\(Lyrics\)',
        r'\[Lyrics\]',
        r'\(With\s*Lyrics\)',
        r'\[With\s*Lyrics\]',
        r'\(Full\)',
        r'\[Full\]',
        r'\(Audio\s*Jukebox\)',
        r'\[Audio\s*Jukebox\]',
    ]
    for p in noise_patterns:
        s = re.sub(p, "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\(.*?Official.*?\)", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\[.*?Official.*?\]", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"^[\s|\-:]+|[\s|\-:]+$", "", s).strip()
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def _parse_track_metadata(raw_title: str, uploader: str, query: str = "") -> dict:
    """
    Parse Spotify/Apple Music-style metadata:
    - Clean Title
    - Movie Name
    - Language
    - Artist
    - Subtitle (e.g. 'Dude • Telugu')
    """
    # Detect language strictly from the track's own metadata so search query words
    # (e.g. "telugu") never falsely stamp unrelated Hindi/English songs as Telugu.
    language = detect_language(raw_title, uploader, query="")

    # Check for (From "Movie")
    from_match = re.search(r"""(?:(?:\(|\[)?(?:From|from)\s*["\x27]([^"\x27]+)["\x27](?:\)|\])?)""", raw_title, re.IGNORECASE)
    movie_from_tag = from_match.group(1).strip() if from_match else ""

    cleaned_full = raw_title
    if from_match:
        cleaned_full = raw_title[:from_match.start()] + raw_title[from_match.end():]

    delims = ["||", "|", " - ", " – ", " — "]
    parts = []
    for d in delims:
        if d in cleaned_full:
            parts = [_clean_part(p) for p in cleaned_full.split(d) if p.strip()]
            break
    if not parts:
        parts = [_clean_part(cleaned_full)]

    parts = [p for p in parts if p]

    title = parts[0] if parts else raw_title
    title = re.sub(r"\((?:Telugu|Tamil|Hindi|Malayalam|Kannada|Punjabi|English)\)", "", title, flags=re.IGNORECASE).strip()
    title = re.sub(r"\[(?:Telugu|Tamil|Hindi|Malayalam|Kannada|Punjabi|English)\]", "", title, flags=re.IGNORECASE).strip()

    movie = movie_from_tag
    artist = uploader or ""
    if artist.strip().lower() in ("unknown", "unknown artist"):
        artist = ""
    is_artist_track = False

    # Check if format is "Artist - Song" (e.g. "Ed Sheeran - Shape of You")
    if " - " in cleaned_full and not movie_from_tag and len(parts) >= 2:
        if uploader.lower() in parts[0].lower() or parts[0].lower() in uploader.lower():
            artist = parts[0]
            title = parts[1]
            is_artist_track = True

    if not movie and not is_artist_track and len(parts) > 1:
        candidate_movie = parts[1]
        candidate_movie = re.sub(r"\b(?:Telugu|Tamil|Hindi|Malayalam|Kannada|Punjabi|English)\b", "", candidate_movie, flags=re.IGNORECASE).strip()
        candidate_movie = re.sub(r"^[\s|\-:]+|[\s|\-:]+$", "", candidate_movie).strip()
        if candidate_movie and not any(kw in candidate_movie.lower() for kw in ["t-series", "music", "channel", "records", "video", "subscribe", "audio"]):
            movie = candidate_movie
            if len(parts) > 2:
                candidate_artist = parts[2]
                if candidate_artist and not any(kw in candidate_artist.lower() for kw in ["t-series", "channel", "video", "subscribe"]):
                    artist = candidate_artist

    clean_title = clean_spotify_title(title or raw_title)

    if not movie and not is_artist_track and query:
        has_real_artist = bool(artist and artist.strip().lower() not in ("unknown", "unknown artist", "wave music"))
        q_words = [w for w in query.split() if w.lower() not in ["songs", "song", "video", "audio", "telugu", "tamil", "hindi", "malayalam", "kannada", "punjabi", "english", "mp3", "all", "best", "hits"]]
        q_clean = " ".join(w.capitalize() for w in q_words)
        if not has_real_artist and q_clean and q_clean.lower() != clean_title.lower():
            movie = q_clean

    if movie and movie.strip().lower() == clean_title.lower() and artist and artist.strip().lower() not in ("unknown", "unknown artist", "wave music"):
        movie = ""

    if artist.endswith(" - Topic"):
        artist = artist.replace(" - Topic", "")
    if "VEVO" in artist:
        artist = re.sub(r"VEVO", "", artist, flags=re.IGNORECASE).strip()

    if movie:
        subtitle = f"{movie} • {language}" if language else movie
    else:
        subtitle = f"{artist} • {language}" if language else artist

    return {
        "title": clean_title,
        "movie": movie,
        "language": language,
        "artist": artist,
        "subtitle": subtitle,
    }


def _classify_track_type(raw_title: str, duration: int) -> str:
    """
    Classify a track as 'song', 'bgm', or 'playlist' based on title keywords and duration.
    - playlist: duration > MAX_SONG_DURATION (360s / 6 min), OR title has compilation/jukebox/playlist keywords
    - bgm: title has bgm/background/instrumental/theme keywords AND duration <= MAX_SONG_DURATION
    - song: everything else (individual songs under 6 minutes)
    """
    title_lower = raw_title.lower()

    if duration > MAX_SONG_DURATION or is_compilation_or_junk(raw_title, duration):
        return 'playlist'

    # BGM / instrumental indicators
    bgm_keywords = [
        'bgm', 'background music', 'background score', 'instrumental',
        'theme music', 'ost', 'score', 'ringtone', 'background',
    ]
    if any(kw in title_lower for kw in bgm_keywords):
        return 'bgm'

    return 'song'


# Public alias
classify_track_type = _classify_track_type



def _extract_track_from_entry(entry: dict, query: str = "") -> Optional[dict]:
    """Extract standard track dictionary from a flat or detailed yt-dlp entry."""
    if not entry:
        return None

    video_id = entry.get("id") or entry.get("url")
    if not video_id:
        return None

    # Strip full URL if id is a url
    if "youtube.com" in video_id or "youtu.be" in video_id:
        match = re.search(r'(?:v=|/)([0-9A-Za-z_-]{11})', video_id)
        if match:
            video_id = match.group(1)
        else:
            return None

    raw_title = entry.get("title") or "Unknown Song"
    uploader = entry.get("uploader") or entry.get("channel") or ""

    meta = _parse_track_metadata(raw_title, uploader, query)

    # Do not emit YouTube video frame thumbnails (official catalog artwork is resolved separately)
    thumbnail = ""

    duration = int(entry.get("duration") or 0)
    track_type = _classify_track_type(raw_title, duration)
    official = is_official_music_source(uploader or meta["artist"], raw_title)

    return {
        "video_id": video_id,
        "title": meta["title"] or raw_title,
        "track_name": meta["title"] or raw_title,
        "movie": meta["movie"],
        "language": meta["language"],
        "artist": meta["artist"],
        "subtitle": meta["subtitle"],
        "album": entry.get("album") or meta["movie"] or "",
        "duration": duration,
        "thumbnail": thumbnail,
        "channel": uploader,
        "track_type": track_type,
    }


def _parse_duration_str(val) -> int:
    """Parse integer seconds or 'M:SS' / 'H:MM:SS' duration string."""
    if isinstance(val, (int, float)):
        return int(val)
    if not val or not isinstance(val, str):
        return 0
    parts = [p.strip() for p in val.split(":") if p.strip().isdigit()]
    if len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    return 0


def _extract_track_from_ytmusic(item: dict, query: str = "", source: str = "ytmusic") -> Optional[dict]:
    """Normalize a YouTube Music song / Art Track result into a Wave track dictionary."""
    if not item or not isinstance(item, dict):
        return None

    video_id = item.get("videoId")
    if not video_id or not isinstance(video_id, str):
        return None

    raw_title = (item.get("title") or "").strip()
    if not raw_title:
        return None

    artists_list = [
        a.get("name", "").strip()
        for a in (item.get("artists") or [])
        if isinstance(a, dict) and a.get("name")
    ]
    artist_str = ", ".join(artists_list) if artists_list else ""

    album_obj = item.get("album")
    album_name = album_obj.get("name", "").strip() if isinstance(album_obj, dict) else ""

    meta = _parse_track_metadata(raw_title, artist_str, query="")
    clean_title = meta["title"] or clean_spotify_title(raw_title)
    movie = meta["movie"] or (clean_spotify_title(album_name) if album_name else "")
    if movie and movie.strip().lower() == clean_title.lower() and artist_str:
        movie = ""
    language = meta["language"] or detect_language(f"{raw_title} {album_name}", artist_str, query="")
    subtitle = f"{movie} • {language}" if movie and language else (movie or (f"{artist_str} • {language}" if language else artist_str))

    duration = int(item.get("duration_seconds") or 0) or _parse_duration_str(item.get("duration") or item.get("length"))
    year_int = _extract_year_int(item.get("year"))

    video_type = (item.get("videoType") or "").upper()
    is_art_track = (video_type == "MUSIC_VIDEO_TYPE_ATV") or (item.get("resultType") == "song" and video_type != "MUSIC_VIDEO_TYPE_OMV")

    # Prefer square YouTube Music Art Track album artwork only (never YouTube video thumbnails)
    thumbs = item.get("thumbnails") or item.get("thumbnail") or []
    thumb_url = ""
    if is_art_track and isinstance(thumbs, list) and thumbs:
        last_t = thumbs[-1]
        if isinstance(last_t, dict) and last_t.get("url"):
            candidate_url = re.sub(r"=w\d+-h\d+[^&]*", "=w544-h544-l90-rj", last_t["url"])
            if "ytimg.com" not in candidate_url.lower() and "img.youtube.com" not in candidate_url.lower():
                thumb_url = candidate_url
    track_type = _classify_track_type(raw_title, duration)

    return {
        "video_id": video_id,
        "title": meta["title"] or clean_spotify_title(raw_title),
        "track_name": meta["title"] or clean_spotify_title(raw_title),
        "movie": movie,
        "language": language,
        "artist": artist_str,
        "subtitle": subtitle,
        "album": album_name or movie or "",
        "year": year_int,
        "duration": duration,
        "thumbnail": thumb_url,
        "channel": artist_str,
        "track_type": track_type,
        "source": source,
        "is_art_track": is_art_track,
        "is_official": True,
    }


def _search_ytmusic_songs_sync(query: str, limit: int = 20) -> List[dict]:
    """Synchronously query YouTube Music official Audio Songs ('filter=songs')."""
    yt = _get_ytmusic()
    if yt is None:
        return []
    try:
        raw_items = yt.search(query, filter="songs", limit=max(limit, 15)) or []
        tracks: List[dict] = []
        for item in raw_items:
            t = _extract_track_from_ytmusic(item, query=query, source="ytmusic")
            if t and t.get("video_id"):
                tracks.append(t)
        return tracks
    except Exception as e:
        logger.debug(f"YTMusic song search fallback triggered for '{query}': {e}")
        return []


def _search_ytmusic_matching_album_tracks_sync(query: str) -> List[dict]:
    """
    Search YouTube Music albums when the query matches a movie/album name (e.g. 'pokiri songs')
    so the complete official soundtrack is returned cleanly at the top without remix/remake noise.
    """
    yt = _get_ytmusic()
    if yt is None:
        return []
    core_q = _extract_core_search_query(query)
    norm_core = _normalize_movie_name(core_q)
    if not norm_core or len(norm_core) < 2:
        return []

    query_langs = _extract_query_languages(query)
    cache_key = f"{norm_core}:{','.join(sorted(query_langs))}"
    cached = _album_search_cache.get(cache_key)
    if cached is not None:
        return [dict(t) for t in cached]

    try:
        alb_items = yt.search(core_q, filter="albums", limit=5) or []
    except Exception as e:
        logger.debug(f"YTMusic album search skipped for '{core_q}': {e}")
        return []

    if not isinstance(alb_items, list) or not alb_items:
        return []

    matched_albums = []
    for item in alb_items:
        if not isinstance(item, dict):
            continue
        bid = item.get("browseId")
        alb_title = (item.get("title") or "").strip()
        if not bid or not alb_title:
            continue
        norm_alb = _normalize_movie_name(alb_title)
        if not norm_alb:
            continue
        if query_langs:
            alb_lang = detect_language(alb_title, "", query="").lower()
            if alb_lang and alb_lang not in query_langs:
                continue

        if norm_alb == norm_core:
            matched_albums.append((2, bid, alb_title, item))
        elif norm_alb.startswith(norm_core + " ") or _movies_match(core_q, alb_title):
            matched_albums.append((1, bid, alb_title, item))

    if not matched_albums:
        _album_search_cache.set(cache_key, [])
        return []

    matched_albums.sort(key=lambda x: x[0], reverse=True)
    # If we found an exact album title match (e.g. 'Pokiri'), expand only exact matches;
    # otherwise expand at most the top matching album.
    has_exact = matched_albums[0][0] == 2
    selected = [m for m in matched_albums if (m[0] == 2 if has_exact else True)][:2 if not has_exact else 1]

    album_tracks: List[dict] = []
    for _, bid, _, _ in selected:
        try:
            alb = yt.get_album(bid) or {}
        except Exception as e:
            logger.debug(f"YTMusic get_album failed for {bid}: {e}")
            continue

        alb_title = (alb.get("title") or "").strip()
        alb_year = str(alb.get("year") or "").strip()
        movie_clean = clean_spotify_title(alb_title)
        alb_thumbs = alb.get("thumbnails") or []
        alb_thumb_url = ""
        if isinstance(alb_thumbs, list) and alb_thumbs:
            last_t = alb_thumbs[-1]
            if isinstance(last_t, dict) and last_t.get("url"):
                alb_thumb_url = re.sub(r"=w\d+-h\d+[^&]*", "=w544-h544-l90-rj", last_t["url"])

        alb_artists = ", ".join(
            a.get("name", "").strip()
            for a in (alb.get("artists") or [])
            if isinstance(a, dict) and a.get("name")
        )
        alb_lang = detect_language(alb_title, alb_artists, query="")

        for idx, t_item in enumerate(alb.get("tracks") or []):
            if not isinstance(t_item, dict):
                continue
            vid = t_item.get("videoId")
            t_title = (t_item.get("title") or "").strip()
            if not vid or not t_title:
                continue
            t_artists = ", ".join(
                a.get("name", "").strip()
                for a in (t_item.get("artists") or [])
                if isinstance(a, dict) and a.get("name")
            ) or alb_artists
            t_dur = int(t_item.get("duration_seconds") or 0) or _parse_duration_str(t_item.get("duration"))
            t_num = int(t_item.get("trackNumber") or (idx + 1))
            t_lang = alb_lang or detect_language(f"{t_title} {alb_title}", t_artists, query="")
            if not t_lang and len(query_langs) == 1:
                t_lang = next(iter(query_langs)).capitalize()
            clean_t = clean_spotify_title(t_title)
            subtitle = f"{movie_clean} • {t_lang}" if movie_clean and t_lang else (movie_clean or t_artists)
            vtype = (t_item.get("videoType") or "").upper()
            thumb = alb_thumb_url if (alb_thumb_url and "ytimg.com" not in alb_thumb_url.lower() and "img.youtube.com" not in alb_thumb_url.lower()) else ""

            album_tracks.append({
                "video_id": vid,
                "title": clean_t,
                "track_name": clean_t,
                "movie": movie_clean,
                "language": t_lang,
                "artist": t_artists,
                "subtitle": subtitle,
                "album": alb_title or movie_clean,
                "duration": t_dur,
                "thumbnail": thumb,
                "channel": t_artists,
                "track_type": _classify_track_type(t_title, t_dur),
                "source": "ytmusic",
                "is_art_track": vtype == "MUSIC_VIDEO_TYPE_ATV",
                "is_official": True,
                "from_album_match": True,
                "track_number": t_num,
                "year": alb_year,
            })

    _album_search_cache.set(cache_key, [dict(t) for t in album_tracks])
    return album_tracks


def _is_better_square_thumb(url: str) -> bool:
    return bool(url and ("yt3.googleusercontent.com" in url or "lh3.googleusercontent.com" in url))


def _deduplicate_tracks(tracks: List[dict]) -> List[dict]:
    """
    Collapse duplicate uploads of the exact same song (same normalized title, non-conflicting
    language, same duration within 4s, and overlapping artist or movie) while preserving distinct
    language versions and merging richer album/artwork/art-track metadata onto the kept entry.
    """
    kept: List[dict] = []
    for cand in tracks:
        c_title = cand.get("title") or cand.get("track_name") or ""
        nt_c = _normalize_lang_match_text(c_title, strip_languages=True)
        if not nt_c:
            kept.append(cand)
            continue

        c_lang = (cand.get("language") or "").strip().lower()
        c_dur = int(cand.get("duration") or 0)
        c_art = cand.get("artist") or cand.get("channel") or ""
        c_mov = cand.get("movie") or cand.get("album") or ""

        dup_target = None
        for k in kept:
            k_title = k.get("title") or k.get("track_name") or ""
            nt_k = _normalize_lang_match_text(k_title, strip_languages=True)
            if nt_c != nt_k:
                continue

            k_lang = (k.get("language") or "").strip().lower()
            if c_lang and k_lang and c_lang != k_lang:
                continue

            k_dur = int(k.get("duration") or 0)
            if c_dur > 0 and k_dur > 0 and abs(c_dur - k_dur) > 4:
                continue

            k_art = k.get("artist") or k.get("channel") or ""
            k_mov = k.get("movie") or k.get("album") or ""

            art_ok = _artists_overlap(c_art, k_art)
            mov_ok = bool(c_mov and k_mov and _movies_match(c_mov, k_mov))
            one_empty_album = not c_mov or not k_mov
            if art_ok or mov_ok or (one_empty_album and abs(c_dur - k_dur) <= 2):
                dup_target = k
                break

        if dup_target is None:
            kept.append(cand)
        else:
            # Merge missing metadata and prefer ATV audio + square album art on the kept track
            if not dup_target.get("album") and cand.get("album"):
                dup_target["album"] = cand["album"]
            if not dup_target.get("movie") and cand.get("movie"):
                dup_target["movie"] = cand["movie"]
            if not dup_target.get("language") and cand.get("language"):
                dup_target["language"] = cand["language"]
            if not dup_target.get("track_number") and cand.get("track_number"):
                dup_target["track_number"] = cand["track_number"]
            if not dup_target.get("year") and cand.get("year"):
                dup_target["year"] = cand["year"]
            if not _is_better_square_thumb(dup_target.get("thumbnail", "")) and _is_better_square_thumb(cand.get("thumbnail", "")):
                dup_target["thumbnail"] = cand["thumbnail"]
            if dup_target.get("movie") and dup_target.get("language"):
                dup_target["subtitle"] = f"{dup_target['movie']} • {dup_target['language']}"
            elif dup_target.get("movie"):
                dup_target["subtitle"] = dup_target["movie"]
            # Prefer clean studio Art Track (ATV) video_id when duplicate is ATV and kept is OMV
            if not dup_target.get("is_art_track") and cand.get("is_art_track"):
                dup_target["video_id"] = cand["video_id"]
                if dup_target.get("id"):
                    dup_target["id"] = cand["video_id"]
                dup_target["is_art_track"] = True

    return kept


async def search_youtube(
    query: str,
    max_results: int = 20,
    filter_mode: str = "song",
    expand_albums: bool = True,
) -> List[dict]:
    """
    Search for clean studio audio songs matching the query.
    Primary: YouTube Music official audio Art Tracks (filter='songs') + matching official albums,
             deduplicated by song identity & language for zero clutter.
    Fallback: yt-dlp YouTube search when Art Tracks are sparse or user asks for videos/jukeboxes/BGMs.
    """
    def _search():
        q_lower = (query or "").lower()
        wants_compilation = any(k in q_lower for k in ["jukebox", "all songs", "full album", "playlist", "compilation"])
        wants_video_explicitly = any(k in q_lower for k in ["video song", "full video", "official video", "status", "slowed", "reverb", "mashup"])

        candidates: List[dict] = []
        seen_ids = set()

        # 1. Primary: YouTube Music Audio Songs + matching official album tracks
        if filter_mode in ("song", "all") and not wants_compilation and not wants_video_explicitly:
            ytm_tracks = _search_ytmusic_songs_sync(query, limit=max(max_results, 25))
            album_tracks = _search_ytmusic_matching_album_tracks_sync(query) if expand_albums else []
            for t in (ytm_tracks + album_tracks):
                vid = t.get("video_id")
                if vid and vid not in seen_ids:
                    candidates.append(t)
                    seen_ids.add(vid)

        # 2. Fallback: yt-dlp flat search only if Art Tracks did not satisfy max_results
        if len(candidates) < max_results or wants_compilation or wants_video_explicitly:
            fetch_count = max(max_results * 2, 25)
            search_query = f"ytsearch{fetch_count}:{query}"
            try:
                with yt_dlp.YoutubeDL(SEARCH_OPTS) as ydl:
                    info = ydl.extract_info(search_query, download=False)
                    if info and "entries" in info:
                        for entry in info["entries"]:
                            track = _extract_track_from_entry(entry, query=query)
                            if track and track["video_id"] and track["video_id"] not in seen_ids:
                                candidates.append(track)
                                seen_ids.add(track["video_id"])
            except Exception as e:
                logger.error(f"YouTube search error for '{query}': {e}")

        if not candidates:
            return []

        if filter_mode == "song" and not wants_compilation:
            filtered = []
            for t in candidates:
                dur = t.get("duration", 0)
                upl = t.get("channel") or t.get("artist") or ""
                title = t.get("title") or t.get("track_name") or ""

                if dur > MAX_SONG_DURATION or (0 < dur < MIN_SONG_DURATION):
                    continue
                if is_compilation_or_junk(title, dur):
                    continue
                if not t.get("is_art_track") and not t.get("from_album_match") and is_unofficial_source(upl):
                    continue
                if t.get("track_type") == "playlist":
                    continue

                filtered.append(t)

            filtered.sort(
                key=lambda t: (
                    compute_track_quality_score(t, query),
                    1 if (t.get("album") or t.get("movie")) else 0,
                    1 if t.get("is_art_track") else 0,
                ),
                reverse=True,
            )
            deduped = _deduplicate_tracks(filtered)
            deduped.sort(
                key=lambda t: (
                    compute_track_quality_score(t, query),
                    1 if (t.get("album") or t.get("movie")) else 0,
                    1 if t.get("is_art_track") else 0,
                ),
                reverse=True,
            )

            if len(deduped) < max_results:
                filt_ids = set(t["video_id"] for t in deduped)
                extras = []
                for t in candidates:
                    vid = t.get("video_id")
                    dur = t.get("duration", 0)
                    if vid and vid not in filt_ids:
                        if dur <= MAX_SONG_DURATION and not is_compilation_or_junk(t.get("title", ""), dur):
                            if t.get("is_art_track") or t.get("from_album_match") or not is_unofficial_source(t.get("channel", "")):
                                extras.append(t)
                                filt_ids.add(vid)
                if extras:
                    deduped = _deduplicate_tracks(deduped + extras)

            return deduped[:max_results]

        candidates.sort(key=lambda t: compute_track_quality_score(t, query), reverse=True)
        return _deduplicate_tracks(candidates)[:max_results]

    loop = asyncio.get_running_loop()
    results = await loop.run_in_executor(_ytdlp_executor, _search)

    art_count = sum(1 for r in results if r.get("is_art_track"))
    logger.info(f"🔍 Music search '{query}' (mode={filter_mode}): {len(results)} tracks ({art_count} studio Art Tracks)")
    return results


async def get_video_info(video_id: str) -> Optional[dict]:
    """
    Get detailed info for a specific YouTube video.
    Checks MongoDB song_cache first before invoking yt-dlp.
    """
    db = database.db
    if db is not None:
        try:
            cached = await db.song_cache.find_one({"video_id": video_id})
            if not cached:
                cached = await db.song_cache.find_one({"_id": video_id})

            if cached:
                cached_at = cached.get("cached_at")
                is_recent = True
                if cached_at:
                    if isinstance(cached_at, str):
                        try:
                            cached_at = datetime.fromisoformat(cached_at)
                        except Exception:
                            cached_at = None
                    if isinstance(cached_at, datetime):
                        if cached_at.tzinfo is None:
                            cached_at = cached_at.replace(tzinfo=timezone.utc)
                        # Retain cache for 7 days
                        if (datetime.now(timezone.utc) - cached_at).total_seconds() > 7 * 86400:
                            is_recent = False

                if is_recent:
                    cached.pop("_id", None)
                    cached["video_id"] = video_id
                    return {
                        "video_id": video_id,
                        "title": cached.get("title") or cached.get("track_name") or "Unknown Song",
                        "track_name": cached.get("track_name") or cached.get("title") or "Unknown Song",
                        "movie": cached.get("movie", ""),
                        "language": cached.get("language", ""),
                        "artist": "" if str(cached.get("artist", "")).strip().lower() in ("unknown", "unknown artist") else cached.get("artist", ""),
                        "subtitle": cached.get("subtitle", ""),
                        "album": cached.get("album") or cached.get("movie") or "",
                        "duration": int(cached.get("duration") or 0),
                        "thumbnail": "" if ("ytimg.com" in (cached.get("thumbnail") or "").lower() or "img.youtube.com" in (cached.get("thumbnail") or "").lower()) else (cached.get("thumbnail") or ""),
                        "view_count": cached.get("view_count") or 0,
                        "webpage_url": cached.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}",
                        "source": cached.get("source") or "youtube",
                        "track_type": cached.get("track_type") or "song",
                        "is_official": cached.get("is_official", False),
                        "channel": cached.get("channel", ""),
                    }
        except Exception as e:
            logger.debug(f"Song cache lookup skipped for {video_id}: {e}")

    def _get_info():
        url = f"https://www.youtube.com/watch?v={video_id}"
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": True,
            "ignoreerrors": True,
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if info:
                    return _extract_track_from_entry(info)
        except Exception as e:
            logger.error(f"Video info error for {video_id}: {e}")
        return None

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(_ytdlp_executor, _get_info)

    if result and db is not None:
        try:
            doc_to_cache = {k: v for k, v in result.items() if k != "_id"}
            doc_to_cache["video_id"] = video_id
            doc_to_cache["cached_at"] = datetime.now(timezone.utc)
            await db.song_cache.update_one(
                {"video_id": video_id},
                {"$set": doc_to_cache, "$setOnInsert": {"_id": video_id}},
                upsert=True,
            )
        except Exception as e:
            logger.debug(f"Failed to update song_cache for {video_id}: {e}")

    return result


async def get_stream_url(
    video_id: str,
    codec: str = "auto",
    prefer_alternate: bool = False,
) -> Optional[dict]:
    """
    Extract the direct audio stream URL for a YouTube video using device-aware codec preference.
    Races fast yt-dlp (visionos) and pytubefix (ANDROID_VR/IOS) in parallel with bounded timeouts
    so cloud deployments resolve in ~0.5-2s instead of hanging on sequential retries.
    """
    codec_norm = (codec or "auto").lower().strip()
    if codec_norm not in ("opus", "aac", "auto"):
        codec_norm = "auto"

    def _pick_best_audio_format(formats: list, pref: str) -> Optional[dict]:
        def _is_direct_progressive(f: dict) -> bool:
            u = (f.get("url") or "").lower()
            proto = (f.get("protocol") or "").lower()
            ext = (f.get("ext") or "").lower()
            if not u or ext == "mhtml" or "mhtml" in proto:
                return False
            if "m3u8" in proto or ".m3u8" in u or "manifest" in u or "http_dash_segments" in proto:
                return False
            return True

        audio_only = [
            f for f in formats
            if _is_direct_progressive(f)
            and (f.get("vcodec") == "none" or (f.get("acodec") and f.get("acodec") != "none"))
        ]
        if not audio_only:
            # Fallback if only non-filtered formats exist
            audio_only = [
                f for f in formats
                if f.get("url")
                and (f.get("ext") or "").lower() != "mhtml"
                and (f.get("vcodec") == "none" or (f.get("acodec") and f.get("acodec") != "none"))
            ]
        if not audio_only:
            return None

        def _score(f: dict) -> float:
            acodec = (f.get("acodec") or "").lower()
            ext = (f.get("ext") or "").lower()
            abr = float(f.get("abr") or f.get("tbr") or 0)
            audio_bonus = 1000.0 if f.get("vcodec") == "none" else 0.0
            # Strongly prioritize high-quality tier (>= 96 kbps) over 48k/64k low-bitrate streams
            quality_tier = 500.0 if abr >= 96 else (150.0 if abr >= 64 else 0.0)
            if pref == "opus":
                codec_bonus = 120.0 if "opus" in acodec else (60.0 if ext == "m4a" or "mp4a" in acodec else 0.0)
            elif pref == "aac":
                codec_bonus = 120.0 if (ext == "m4a" or "mp4a" in acodec) else (40.0 if "opus" in acodec else 0.0)
            else:
                codec_bonus = 100.0 if "opus" in acodec else (80.0 if ("mp4a" in acodec or ext == "m4a") else 0.0)
            return audio_bonus + quality_tier + codec_bonus + abr

        audio_only.sort(key=_score, reverse=True)
        return audio_only[0]

    def _build_stream_result(info: dict, chosen: dict) -> dict:
        acodec = (chosen.get("acodec") or info.get("acodec") or "").lower().strip()
        ext = (chosen.get("ext") or info.get("ext") or "mp4").lower().strip()
        if acodec in ("", "none", "unknown"):
            if ext in ("webm", "opus"):
                acodec = "opus"
            elif ext in ("m4a", "mp4", "aac"):
                acodec = "aac"
            else:
                acodec = ""
        duration_sec = int(info.get("duration") or 0)
        filesize = chosen.get("filesize") or chosen.get("filesize_approx") or info.get("filesize")
        abr = int(round(float(chosen.get("abr") or info.get("abr") or 0)))
        if abr <= 0 and filesize and duration_sec > 0:
            abr = max(1, int(round((int(filesize) * 8) / (duration_sec * 1000))))
        asr = int(chosen.get("asr") or info.get("asr") or 0)
        detected_family = "opus" if "opus" in acodec or ext == "webm" else "aac"
        return {
            "url": chosen["url"],
            "format": chosen.get("format") or info.get("format", ""),
            "ext": ext,
            "acodec": acodec,
            "abr": abr,
            "asr": asr,
            "codec_family": detected_family,
            "filesize": filesize,
            "duration": duration_sec,
            "title": info.get("title", ""),
            "http_headers": dict(chosen.get("http_headers") or info.get("http_headers") or {}),
            "expires_at": datetime.now(timezone.utc),
        }

    def _extract_with_opts(url: str, ydl_opts: dict) -> Optional[dict]:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                return None
            formats = info.get("formats") or []
            chosen = _pick_best_audio_format(formats, codec_norm) if formats else None
            if not chosen and info.get("url"):
                chosen = info
            if chosen and chosen.get("url"):
                return _build_stream_result(info, chosen)
        return None

    def _extract_with_pytubefix(url: str) -> Optional[dict]:
        try:
            from pytubefix import YouTube
        except Exception:
            return None
        for client in ("VISION_OS", "ANDROID_VR", "IOS", "ANDROID"):
            try:
                yt = YouTube(url, client=client)
                streams = list(yt.streams.filter(only_audio=True))
                if not streams:
                    continue

                def _pt_score(s) -> float:
                    mime = (s.mime_type or "").lower()
                    abr_val = 0
                    try:
                        abr_val = int(str(s.abr or "0").lower().replace("kbps", "").strip() or 0)
                    except Exception:
                        abr_val = 0
                    quality_tier = 500.0 if abr_val >= 96 else (150.0 if abr_val >= 64 else 0.0)
                    if codec_norm == "opus":
                        c_bonus = 120.0 if "webm" in mime else 50.0
                    elif codec_norm == "aac":
                        c_bonus = 120.0 if "mp4" in mime else 40.0
                    else:
                        c_bonus = 100.0 if "webm" in mime else 80.0
                    return quality_tier + c_bonus + abr_val

                best = max(streams, key=_pt_score)
                if not best or not best.url:
                    continue
                mime = (best.mime_type or "").lower()
                is_webm = "webm" in mime
                ext = "webm" if is_webm else "m4a"
                acodec = "opus" if is_webm else "aac"
                abr_val = 0
                try:
                    abr_val = int(str(best.abr or "0").lower().replace("kbps", "").strip() or 0)
                except Exception:
                    abr_val = 0
                return {
                    "url": best.url,
                    "format": f"pytubefix-{client}-{ext}",
                    "ext": ext,
                    "acodec": acodec,
                    "abr": abr_val,
                    "asr": 48000 if is_webm else 44100,
                    "codec_family": "opus" if is_webm else "aac",
                    "filesize": getattr(best, "filesize", None),
                    "duration": int(getattr(yt, "length", 0) or 0),
                    "title": getattr(yt, "title", "") or "",
                    "http_headers": {},
                    "expires_at": datetime.now(timezone.utc),
                }
            except Exception as e:
                logger.debug(f"pytubefix fallback ({client}) failed for {video_id}: {e}")
        return None

    def _extract_ytdlp_primary() -> Optional[dict]:
        url = f"https://www.youtube.com/watch?v={video_id}"
        try:
            return _extract_with_opts(url, get_stream_opts(codec_norm))
        except Exception as e:
            logger.debug(f"Primary yt-dlp extraction failed for {video_id} ({codec_norm}): {e}")
            return None

    def _extract_ytdlp_fallback() -> Optional[dict]:
        url = f"https://www.youtube.com/watch?v={video_id}"
        js_opts = _base_ytdlp_js_opts()
        for clients in (["android_vr", "tv_simply"], ["web"]):
            fallback_default = {
                **{k: v for k, v in STREAM_OPTS.items() if k != "extractor_args"},
                **js_opts,
                "extractor_args": {"youtube": {"player_client": clients}},
                "format": "bestaudio/best",
            }
            try:
                res = _extract_with_opts(url, fallback_default)
                if res:
                    return res
            except Exception as e:
                logger.debug(f"Fallback yt-dlp ({clients}) extraction failed for {video_id} ({codec_norm}): {e}")
        return None

    def _extract_pytubefix_only() -> Optional[dict]:
        return _extract_with_pytubefix(f"https://www.youtube.com/watch?v={video_id}")

    loop = asyncio.get_running_loop()
    result: Optional[dict] = None

    ytdlp_task = loop.run_in_executor(_ytdlp_executor, _extract_ytdlp_primary)
    pt_task = loop.run_in_executor(_ytdlp_executor, _extract_pytubefix_only)

    try:
        if prefer_alternate:
            # On 403 recovery, prefer yt-dlp (full progressive range support) first, fallback to pytubefix
            done, pending = await asyncio.wait({ytdlp_task, pt_task}, timeout=4.5, return_when=asyncio.FIRST_COMPLETED)
            if ytdlp_task in done and ytdlp_task.result():
                result = ytdlp_task.result()
            elif pt_task in done and pt_task.result():
                if ytdlp_task in pending:
                    done_grace, _ = await asyncio.wait({ytdlp_task}, timeout=2.5)
                    if ytdlp_task in done_grace and ytdlp_task.result():
                        result = ytdlp_task.result()
                if not result:
                    result = pt_task.result()
            elif pending:
                done2, _ = await asyncio.wait(pending, timeout=2.5)
                for t in done2:
                    if t.result():
                        result = t.result()
                        break
        else:
            # Race fast yt-dlp (visionos) vs pytubefix; give yt-dlp up to 2.5s when pytubefix finishes first
            # because yt-dlp yields full progressive range URLs without mid-stream 403 cutoffs.
            done, pending = await asyncio.wait({ytdlp_task, pt_task}, timeout=4.5, return_when=asyncio.FIRST_COMPLETED)
            if ytdlp_task in done and ytdlp_task.result():
                result = ytdlp_task.result()
            elif pt_task in done and pt_task.result():
                if ytdlp_task in pending:
                    done_grace, _ = await asyncio.wait({ytdlp_task}, timeout=2.5)
                    if ytdlp_task in done_grace and ytdlp_task.result():
                        result = ytdlp_task.result()
                if not result:
                    result = pt_task.result()
            elif pending:
                done2, _ = await asyncio.wait(pending, timeout=2.5)
                for t in done2:
                    if t.result():
                        result = t.result()
                        break
    except Exception as e:
        logger.debug(f"Parallel stream extraction note for {video_id}: {e}")

    if not result:
        try:
            result = await asyncio.wait_for(
                loop.run_in_executor(_ytdlp_executor, _extract_ytdlp_fallback),
                timeout=3.5,
            )
        except Exception as e:
            logger.debug(f"Default yt-dlp fallback skipped/timed out for {video_id}: {e}")

    if result:
        logger.info(
            f"🎶 Stream URL extracted for {video_id} "
            f"({result.get('codec_family')}/{result.get('ext')} {result.get('abr') or '?'}kbps)"
        )
    else:
        logger.warning(f"⚠️ Failed to extract stream for {video_id}")

    return result


async def get_search_suggestions(query: str) -> List[str]:
    """Get clean, music-focused YouTube search autocomplete suggestions (Spotify style). Cached via L1."""
    if not query or len(query.strip()) < 2:
        return []

    from app.utils.cache import search_l1_cache
    norm_q = query.lower().strip()
    cache_key = f"sug:{norm_q}"
    cached = search_l1_cache.get(cache_key)
    if cached is not None:
        return cached

    blocked_terms = [
        "trailer", "teaser", "review", "reaction", "full movie", "movie review",
        "movie scenes", "scene", "scenes", "comedy", "interview", "press meet",
        "box office", "public talk", "status", "whatsapp", "roast", "making",
        "news", "vlog", "shorts", "short", "spoiler", "ott", "glimpse", "climax",
        "story", "budget", "collection", "troll", "episode", "episodes", "part 1 full",
        "full hd movie", "movie download", "movie online", "cinema", "film review",
        "movie telugu full", "movie tamil full", "movie hindi full", "full film"
    ]

    try:
        url = "https://suggestqueries-clients6.youtube.com/complete/search"
        params = {
            "client": "youtube",
            "q": query,
            "ds": "yt",
        }
        client = get_http_client()
        resp = await client.get(url, params=params, timeout=4.0)
        if resp.status_code == 200:
            text = resp.text
            start = text.index("(") + 1
            end = text.rindex(")")
            data = json.loads(text[start:end])
            if data and len(data) > 1 and isinstance(data[1], list):
                raw_suggestions = [item[0] for item in data[1] if item and isinstance(item, list)]
                cleaned_list = []
                seen = set()

                for s in raw_suggestions:
                    if not isinstance(s, str):
                        continue
                    s_clean = s.strip()
                    s_lower = s_clean.lower()

                    # Skip blocked non-music terms
                    if any(b in s_lower for b in blocked_terms):
                        continue

                    # If contains "movie" without music terms, skip
                    if "movie" in s_lower:
                        if not any(k in s_lower for k in ["song", "bgm", "music", "audio", "album", "track", "soundtrack"]):
                            continue
                        s_clean = re.sub(r"\bmovie\s+songs?\b", "songs", s_clean, flags=re.IGNORECASE)
                        s_clean = re.sub(r"\bmovie\b", "", s_clean, flags=re.IGNORECASE)

                    # Clean "video song/songs" -> "songs"
                    s_clean = re.sub(r"\bvideo\s+songs?\b", "songs", s_clean, flags=re.IGNORECASE)
                    # Clean noise tags like 4k, hd, full video, official video, etc.
                    s_clean = re.sub(r"\b(4k|8k|hd|full\s*video|official\s*video|lyrical\s*video|lyrics|official)\b", "", s_clean, flags=re.IGNORECASE)
                    s_clean = re.sub(r"\s{2,}", " ", s_clean).strip()

                    if s_clean and s_clean.lower() not in seen:
                        seen.add(s_clean.lower())
                        cleaned_list.append(s_clean)

                final_suggestions = cleaned_list[:8]
                search_l1_cache.set(cache_key, final_suggestions, ttl=1800.0)
                return final_suggestions
    except Exception as e:
        logger.warning(f"Suggestions error for '{query}': {e}")

    return []


# Backwards compatibility alias
get_youtube_suggestions = get_search_suggestions


async def get_related_videos(video_id: str, max_results: int = 10) -> List[dict]:
    """Get related/recommended audio tracks, preferring YouTube Music Art Tracks over video uploads."""
    def _get_related():
        results: List[dict] = []
        seen_ids = {video_id}

        # 1. Primary: YouTube Music Watch Playlist (clean studio audio radio)
        yt = _get_ytmusic()
        if yt is not None:
            try:
                wp = yt.get_watch_playlist(videoId=video_id, limit=max_results + 8) or {}
                for item in (wp.get("tracks") or []):
                    t = _extract_track_from_ytmusic(item, source="ytmusic_related")
                    if not t or not t.get("video_id") or t["video_id"] in seen_ids:
                        continue
                    if not is_valid_single_song(t):
                        continue
                    results.append(t)
                    seen_ids.add(t["video_id"])
                    if len(results) >= max_results:
                        return results
            except Exception as e:
                logger.debug(f"YTMusic watch playlist fallback for {video_id}: {e}")

        # 2. Fallback: yt-dlp related videos if YTMusic returned fewer than needed
        if len(results) < max_results:
            url = f"https://www.youtube.com/watch?v={video_id}"
            opts = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "skip_download": True,
                "ignoreerrors": True,
            }
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    if info:
                        related = info.get("related_videos", []) or []
                        for entry in related:
                            track = _extract_track_from_entry(entry)
                            if not track or not track.get("video_id") or track["video_id"] in seen_ids:
                                continue
                            if not is_valid_single_song(track):
                                continue
                            track["source"] = "youtube_related"
                            results.append(track)
                            seen_ids.add(track["video_id"])
                            if len(results) >= max_results:
                                break
            except Exception as e:
                logger.warning(f"Related videos error for {video_id}: {e}")

        return results

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_ytdlp_executor, _get_related)


async def get_radio_cluster(video_id: str, max_results: int = 25) -> dict:
    """
    Fetch an industry-grade YTMusic radio cluster for a seed track:
      - watch_tracks: YouTube Music watch radio continuation
      - you_might_like: Curated 'You might also like' tracks from get_song_related
      - similar_artists: Similar artist names and browseIds for peer-artist diversity
    Explicitly skips 'Other performances' (covers/remixes/live variants of the same song).
    """
    def _fetch_cluster() -> dict:
        watch_tracks: List[dict] = []
        you_might_like: List[dict] = []
        similar_artists: List[dict] = []
        seed_year: Optional[int] = None
        seen_ids = {video_id} if video_id else set()

        yt = _get_ytmusic()
        if yt is not None and video_id:
            try:
                wp = yt.get_watch_playlist(videoId=video_id, limit=max_results + 10) or {}
                for item in (wp.get("tracks") or []):
                    if seed_year is None and item.get("videoId") == video_id:
                        seed_year = _extract_year_int(item.get("year"))
                    t = _extract_track_from_ytmusic(item, source="ytmusic_watch")
                    if not t or not t.get("video_id") or t["video_id"] in seen_ids:
                        continue
                    if not is_valid_single_song(t):
                        continue
                    watch_tracks.append(t)
                    seen_ids.add(t["video_id"])
                    if len(watch_tracks) >= max_results:
                        break

                related_bid = wp.get("related")
                if related_bid and hasattr(yt, "get_song_related"):
                    try:
                        shelves = yt.get_song_related(related_bid) or []
                        for shelf in shelves:
                            if not isinstance(shelf, dict):
                                continue
                            s_title = (shelf.get("title") or "").strip().lower()
                            contents = shelf.get("contents") or []
                            if "you might also like" in s_title:
                                for item in contents:
                                    t = _extract_track_from_ytmusic(item, source="ytmusic_you_might_like")
                                    if not t or not t.get("video_id") or t["video_id"] == video_id:
                                        continue
                                    if not is_valid_single_song(t):
                                        continue
                                    you_might_like.append(t)
                            elif "similar artists" in s_title:
                                for item in contents:
                                    if not isinstance(item, dict):
                                        continue
                                    a_name = (item.get("title") or item.get("artist") or "").strip()
                                    a_bid = (item.get("browseId") or "").strip()
                                    if a_name:
                                        similar_artists.append({"name": a_name, "browse_id": a_bid})
                    except Exception as re_err:
                        logger.debug(f"YTMusic get_song_related skipped for {video_id}: {re_err}")
            except Exception as wp_err:
                logger.debug(f"YTMusic watch playlist skipped for {video_id}: {wp_err}")

        return {
            "watch_tracks": watch_tracks,
            "you_might_like": you_might_like,
            "similar_artists": similar_artists,
            "seed_year": seed_year,
        }

    loop = asyncio.get_running_loop()
    cluster = await loop.run_in_executor(_ytdlp_executor, _fetch_cluster)
    if not cluster["watch_tracks"] and not cluster["you_might_like"] and video_id:
        fallback_rel = await get_related_videos(video_id, max_results=min(max_results, 12))
        cluster["watch_tracks"] = fallback_rel
    return cluster


async def get_artist_top_songs(browse_id: str, max_results: int = 6) -> List[dict]:
    """Fetch an artist's top official Art Tracks from YTMusic by browseId."""
    if not browse_id:
        return []

    def _fetch() -> List[dict]:
        yt = _get_ytmusic()
        if yt is None:
            return []
        try:
            art = yt.get_artist(browse_id) or {}
            raw_songs = (art.get("songs") or {}).get("results") or []
            out: List[dict] = []
            for item in raw_songs[: max_results * 2]:
                t = _extract_track_from_ytmusic(item, source="ytmusic_similar_artist")
                if t and t.get("video_id") and is_valid_single_song(t):
                    out.append(t)
                    if len(out) >= max_results:
                        break
            return out
        except Exception as e:
            logger.debug(f"get_artist_top_songs failed for {browse_id}: {e}")
            return []

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_ytdlp_executor, _fetch)


_NON_ORIGINAL_VERSION_RE = re.compile(
    r"\b("
    r"cover|remix|lofi|lo-fi|mashup|karaoke|instrumental|unplugged|live|"
    r"slowed|reverb|8d|3d|bgm|ringtone|tribute|parody|acoustic|"
    r"piano|guitar|violin|flute|carnatic|flip|nightcore|status|"
    r"whatsapp|dialogue|dialogues|made popular by|reprise|version by|"
    r"multilanguage|multi language|jukebox|full album|compilation|mix"
    r")\b",
    re.IGNORECASE,
)

_NON_INDIAN_LANGUAGES = {
    "english", "spanish", "korean", "japanese", "french",
    "german", "italian", "portuguese", "arabic",
}

_LANGUAGE_NAMES_RE = re.compile(
    r"\b(telugu|tamil|hindi|malayalam|kannada|punjabi|english|bengali|marathi|gujarati|bhojpuri)\b",
    re.IGNORECASE,
)

_album_meta_cache = TTLCache(maxsize=500, default_ttl=86400.0)


def _normalize_lang_match_text(text: str, strip_languages: bool = True) -> str:
    """Normalize a track title or movie/album name for strict comparison."""
    if not text:
        return ""
    s = clean_spotify_title(text)
    s = re.sub(r"\((?:feat|ft|with)\.?[^)]*\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\[(?:feat|ft|with)\.?[^\]]*\]", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\(original\s+(?:motion\s+picture\s+)?soundtrack\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\[original\s+(?:motion\s+picture\s+)?soundtrack\]", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\boriginal\s+(?:motion\s+picture\s+)?soundtrack\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bpart[\s\-]*0*(\d+)\b", r"part \1", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:ost|soundtrack|vol\.?\s*\d+|volume\s*\d+)\b", "", s, flags=re.IGNORECASE)
    if strip_languages:
        s = _LANGUAGE_NAMES_RE.sub("", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


_VERSION_SUFFIX_RE = re.compile(
    r"\b("
    r"remix|acoustic|live|unplugged|instrumental|karaoke|cover|slowed|reverb|lofi|lo-fi|"
    r"radio\s*edit|extended(?:\s*mix)?|8d|3d|version|deluxe(?:\s*edition)?|remastered|"
    r"remaster|edit|mix|mashup|reprise|session|demo|clean|explicit|mono|stereo"
    r")\b",
    re.IGNORECASE,
)


def normalize_song_identity(title: str, artist: str = "") -> str:
    """
    Produce a canonical song-identity key so different uploads, providers, remixes,
    acoustic/live variants, or 'Artist - Title' formats of the same song collapse identically.
    """
    if not title:
        return ""
    raw = str(title).strip()
    if " - " in raw and artist:
        left, right = raw.split(" - ", 1)
        if _artists_overlap(left, artist) or left.strip().lower() in artist.lower() or artist.lower() in left.strip().lower():
            raw = right
    s = _normalize_lang_match_text(raw, strip_languages=True)
    s = _VERSION_SUFFIX_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def is_same_song_or_version(title_a: str, title_b: str, artist_a: str = "", artist_b: str = "") -> bool:
    """
    Return True if two tracks represent the same song, an alternate version/remix/cover,
    or a mashup incorporating the other song's full title.
    """
    na = normalize_song_identity(title_a, artist_a)
    nb = normalize_song_identity(title_b, artist_b)
    if not na or not nb:
        return False
    if na == nb or na.replace(" ", "") == nb.replace(" ", ""):
        return True
    if _titles_match(title_a, title_b):
        return True
    # Catch mashups / cross-edits like "Shape of You x Mann Mera" or "Shape of You Carnatic Mix"
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if (len(shorter) >= 8 or (len(shorter) >= 6 and " " in shorter)):
        if re.search(rf"\b{re.escape(shorter)}\b", longer):
            return True
    return False


def _normalize_movie_name(movie: str) -> str:
    """Normalize a movie/album name while stripping edition/language/part-01 noise."""
    if not movie:
        return ""
    m_from = re.search(r'from\s*["\'\“\‘]([^"\'\”\’]+)["\'\”\’]', movie, re.IGNORECASE)
    if m_from:
        movie = m_from.group(1)
    s = _normalize_lang_match_text(movie, strip_languages=True)
    # Collapse trailing "part 1" for cases like "Pushpa - The Rise" vs "Pushpa The Rise Part - 01"
    s = re.sub(r"\bpart\s+1\b", "", s).strip()
    return re.sub(r"\s+", " ", s).strip()


def _titles_match(title_a: str, title_b: str) -> bool:
    """Return True if two normalized song titles refer to the same song."""
    na = _normalize_lang_match_text(title_a)
    nb = _normalize_lang_match_text(title_b)
    if not na or not nb:
        return False
    if na == nb or na.replace(" ", "") == nb.replace(" ", ""):
        return True
    ta = set(na.split())
    tb = set(nb.split())
    if not ta or not tb:
        return False
    jaccard = len(ta & tb) / len(ta | tb)
    if jaccard >= 0.75:
        return True
    return SequenceMatcher(None, na, nb).ratio() >= 0.84


def _movies_match(movie_a: str, movie_b: str) -> bool:
    """Return True if two movie/album names refer to the same film."""
    ma = _normalize_movie_name(movie_a)
    mb = _normalize_movie_name(movie_b)
    if not ma or not mb:
        return False
    # Prevent matching sequel "2"/"3" with part 1
    nums_a = set(re.findall(r"\b[2-9]\b", ma))
    nums_b = set(re.findall(r"\b[2-9]\b", mb))
    if nums_a != nums_b:
        return False
    if ma == mb or ma.replace(" ", "") == mb.replace(" ", ""):
        return True
    ta = set(ma.split())
    tb = set(mb.split())
    if ta and tb and (len(ta & tb) / len(ta | tb)) >= 0.75:
        return True
    if len(ma) >= 4 and len(mb) >= 4 and (ma in mb or mb in ma):
        return True
    return SequenceMatcher(None, ma, mb).ratio() >= 0.85


def _artists_overlap(artist_a: str, artist_b: str) -> bool:
    """Return True if two artist strings share at least one artist name."""
    if not artist_a or not artist_b:
        return False
    split_re = re.compile(r"[,&|/]+")
    set_a = {a.strip().lower() for a in split_re.split(artist_a) if len(a.strip()) >= 2}
    set_b = {b.strip().lower() for b in split_re.split(artist_b) if len(b.strip()) >= 2}
    if not set_a or not set_b:
        return False
    for a in set_a:
        for b in set_b:
            if a == b or (len(a) >= 4 and len(b) >= 4 and (a in b or b in a)):
                return True
    return False


def _title_phonetic_overlap(title_a: str, title_b: str) -> bool:
    """Check if translated titles share a strong consonant/prefix stem (e.g. Naatu/Naacho)."""
    na = re.sub(r"\s+", "", _normalize_lang_match_text(title_a))
    nb = re.sub(r"\s+", "", _normalize_lang_match_text(title_b))
    if len(na) < 4 or len(nb) < 4:
        return False
    return na[:4] == nb[:4] or SequenceMatcher(None, na, nb).ratio() >= 0.55


def _is_non_original_version(title: str, album: str = "") -> bool:
    """Return True if title or album indicates a cover, remix, lofi, karaoke, or fan edit."""
    return bool(
        _NON_ORIGINAL_VERSION_RE.search(title or "")
        or _NON_ORIGINAL_VERSION_RE.search(album or "")
    )


def _get_album_metadata_sync(album_id: str) -> Optional[dict]:
    """Fetch and cache lightweight album language + track-title set from YTMusic."""
    if not album_id:
        return None
    cached = _album_meta_cache.get(album_id)
    if cached is not None:
        return cached
    yt = _get_ytmusic()
    if yt is None:
        return None
    try:
        alb = yt.get_album(album_id) or {}
        alb_title = alb.get("title") or ""
        alb_artists = ", ".join(
            a.get("name", "") for a in (alb.get("artists") or []) if isinstance(a, dict) and a.get("name")
        )
        # Do NOT pass Wikipedia film description here: YTMusic copies the original-language
        # film synopsis (e.g. "Telugu-language film") onto dubbed Hindi/Tamil/Kannada albums.
        alb_lang = detect_language(alb_title, alb_artists, query="")
        track_titles = {
            _normalize_lang_match_text(t.get("title") or "")
            for t in (alb.get("tracks") or [])
            if t.get("title")
        }
        track_titles.discard("")
        meta = {
            "language": alb_lang,
            "track_titles": track_titles,
        }
        _album_meta_cache.set(album_id, meta)
        return meta
    except Exception as e:
        logger.debug(f"Album metadata lookup failed for {album_id}: {e}")
        return None


def _get_song_context_sync(video_id: str) -> dict:
    """Fetch duration, artist, album_id, and language for the current track from YTMusic."""
    yt = _get_ytmusic()
    if yt is None or not video_id:
        return {}
    try:
        song = yt.get_song(video_id) or {}
        vd = song.get("videoDetails") or {}
        title = vd.get("title") or ""
        author = vd.get("author") or ""
        duration = int(vd.get("lengthSeconds") or 0)
        album_id = ""
        # Check watch playlist for album browseId if available
        try:
            wp = yt.get_watch_playlist(videoId=video_id, limit=1) or {}
            tracks = wp.get("tracks") or []
            if tracks and isinstance(tracks[0].get("album"), dict):
                album_id = tracks[0]["album"].get("id") or ""
        except Exception:
            pass
        return {
            "title": title,
            "artist": author,
            "duration": duration,
            "album_id": album_id,
            "language": detect_language(title, author, query=""),
        }
    except Exception:
        return {}


async def get_language_versions(
    track_name: str,
    movie: str = "",
    current_video_id: str = "",
    artist: str = "",
    current_language: str = "",
    duration: int = 0,
) -> List[dict]:
    """
    Discover genuine, official multi-language versions of a song across Indian languages
    (Telugu, Tamil, Hindi, Malayalam, Kannada).
    Strictly validates song/movie identity, officiality, duration parity, and target language
    without allowing search query keywords to poison language detection.
    """
    clean_track = clean_spotify_title(track_name)
    if not clean_track or clean_track.lower() in ("song", "unknown", "playing..."):
        return []

    raw_movie = (movie or "").strip()
    norm_track = _normalize_lang_match_text(clean_track)
    norm_movie = _normalize_movie_name(raw_movie)
    has_distinct_movie = bool(norm_movie and norm_movie != norm_track)
    effective_movie = raw_movie if has_distinct_movie else ""

    own_detected_lang = (current_language or "").strip() or detect_language(
        f"{track_name} {raw_movie}", artist, query=""
    )
    if own_detected_lang and own_detected_lang.lower() in _NON_INDIAN_LANGUAGES:
        return []

    loop = asyncio.get_running_loop()
    cur_ctx = {}
    if current_video_id and (not duration or not artist or has_distinct_movie):
        try:
            cur_ctx = await asyncio.wait_for(
                loop.run_in_executor(_ytdlp_executor, _get_song_context_sync, current_video_id),
                timeout=3.0,
            )
        except Exception:
            cur_ctx = {}

    cur_dur = int(duration or cur_ctx.get("duration") or 0)
    cur_artist = artist or cur_ctx.get("artist") or ""
    cur_album_id = cur_ctx.get("album_id") or ""
    cur_album_meta = None
    if cur_album_id:
        cur_album_meta = await loop.run_in_executor(
            _ytdlp_executor, _get_album_metadata_sync, cur_album_id
        )
        if not own_detected_lang and cur_album_meta and cur_album_meta.get("language"):
            own_detected_lang = cur_album_meta["language"]

    if own_detected_lang and own_detected_lang.lower() in _NON_INDIAN_LANGUAGES:
        return []

    languages = ["Telugu", "Tamil", "Hindi", "Malayalam", "Kannada"]
    base_query = f"{clean_track} {effective_movie}".strip() if effective_movie else clean_track
    sem = asyncio.Semaphore(3)

    def _search_ytm_candidates_sync(search_q: str) -> List[tuple]:
        yt = _get_ytmusic()
        if yt is None:
            return []
        try:
            raw_items = yt.search(search_q, filter="songs", limit=8) or []
            out = []
            for item in raw_items:
                # CRITICAL: pass query="" so detect_language uses ONLY the candidate's own metadata
                cand = _extract_track_from_ytmusic(item, query="", source="ytmusic")
                if cand and cand.get("video_id"):
                    alb = item.get("album")
                    alb_id = alb.get("id", "") if isinstance(alb, dict) else ""
                    alb_name = alb.get("name", "") if isinstance(alb, dict) else ""
                    out.append((cand, item.get("title") or "", alb_id, alb_name))
            return out
        except Exception as e:
            logger.debug(f"YTMusic language version search failed for '{search_q}': {e}")
            return []

    async def _search_one_language(lang: str) -> List[dict]:
        if own_detected_lang and own_detected_lang.lower() == lang.lower():
            return []

        async with sem:
            query = f"{base_query} {lang} song"
            try:
                raw_candidates = await asyncio.wait_for(
                    loop.run_in_executor(_ytdlp_executor, _search_ytm_candidates_sync, query),
                    timeout=4.0,
                )
            except asyncio.TimeoutError:
                logger.debug(f"Language version search timed out (4.0s) for {lang}")
                return []
            except Exception as e:
                logger.debug(f"Language version search failed for {lang}: {e}")
                return []

            valid_matches: List[dict] = []
            for rank, (cand, raw_title, alb_id, alb_name) in enumerate(raw_candidates):
                vid = cand.get("video_id", "")
                if not vid or vid == current_video_id:
                    continue
                if _is_non_original_version(raw_title, alb_name):
                    continue
                if not is_valid_single_song(cand, strict_official=True):
                    continue

                cand_dur = int(cand.get("duration") or 0)
                if cur_dur > 0 and cand_dur > 0 and abs(cand_dur - cur_dur) > 18:
                    continue

                cand_title = cand.get("track_name") or cand.get("title") or ""
                cand_album = alb_name or cand.get("movie") or cand.get("album") or ""
                cand_artist = cand.get("artist") or ""
                same_title = _titles_match(clean_track, cand_title)

                # Own-metadata language check (never poisoned by search query)
                cand_own_lang = detect_language(
                    f"{raw_title} {alb_name}", cand_artist, query=""
                )
                if not cand_own_lang and has_distinct_movie and alb_id and rank <= 5:
                    alb_meta = await loop.run_in_executor(
                        _ytdlp_executor, _get_album_metadata_sync, alb_id
                    )
                    if alb_meta and alb_meta.get("language"):
                        cand_own_lang = alb_meta["language"]

                # Strictly require confirmed target language from the candidate's own metadata;
                # never guess or force a language onto an unlabeled track.
                if cand_own_lang.lower() != lang.lower():
                    continue

                if has_distinct_movie:
                    if not _movies_match(effective_movie, cand_album):
                        continue
                    if cur_album_id and alb_id and alb_id == cur_album_id:
                        # Different song in the exact same single-language album -> skip
                        continue
                    if not same_title:
                        # Translated title (e.g. Chuttamalle -> Dheere Dheere / Paththavaikkum, Kesariya -> Kumkumala)
                        if cur_dur <= 0 or cand_dur <= 0 or abs(cand_dur - cur_dur) > 15:
                            continue
                        if rank > 5 and not (_artists_overlap(cur_artist, cand_artist) or _title_phonetic_overlap(clean_track, cand_title)):
                            continue
                else:
                    # Single / non-movie song: must match title AND artist/official source
                    if not same_title:
                        continue
                    if not (_artists_overlap(cur_artist, cand_artist) or is_official_music_source(cand_artist, raw_title)):
                        continue

                cand_copy = dict(cand)
                cand_copy["language"] = lang
                valid_matches.append(cand_copy)

            return valid_matches

    tasks = [_search_one_language(lang) for lang in languages]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    versions = []
    seen_ids = set()
    if current_video_id:
        seen_ids.add(current_video_id)

    for i, candidates_for_lang in enumerate(results):
        if isinstance(candidates_for_lang, list):
            for r in candidates_for_lang:
                vid = r.get("video_id", "")
                if vid and vid not in seen_ids:
                    seen_ids.add(vid)
                    versions.append({
                        "language": languages[i],
                        "video_id": vid,
                        "title": r.get("track_name") or r.get("title", ""),
                        "thumbnail": r.get("thumbnail", ""),
                        "artist": r.get("artist", ""),
                        "duration": r.get("duration", 0),
                        "movie": r.get("movie", ""),
                        "subtitle": r.get("subtitle", ""),
                    })
                    break

    return versions


async def search_multi_language(
    query: str,
    languages: Optional[List[str]] = None,
    max_results: int = 5,
) -> Dict[str, List[dict]]:
    """
    Search YouTube across multiple languages concurrently with Semaphore(3) concurrency cap.
    """
    if languages is None:
        languages = ["Telugu", "Tamil", "Hindi", "Malayalam", "Kannada", "English"]

    sem = asyncio.Semaphore(3)

    async def _search_lang(lang: str) -> tuple[str, List[dict]]:
        async with sem:
            q = f"{query} {lang}".strip()
            try:
                res = await search_youtube(q, max_results=max_results)
                return lang, res
            except Exception as e:
                logger.debug(f"Multi-language search failed for {lang}: {e}")
                return lang, []

    tasks = [_search_lang(l) for l in languages]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    output: Dict[str, List[dict]] = {}
    for r in results:
        if isinstance(r, tuple) and len(r) == 2:
            lang, tracks = r
            output[lang] = tracks
    return output


async def get_trending_multi_language(
    languages: Optional[List[str]] = None,
    max_results: int = 10,
) -> Dict[str, List[dict]]:
    """
    Fetch trending tracks across multiple languages concurrently with Semaphore(3) concurrency cap.
    """
    if languages is None:
        languages = ["Telugu", "Tamil", "Hindi", "English", "Malayalam", "Kannada", "Punjabi"]

    sem = asyncio.Semaphore(3)

    async def _fetch_trending_lang(lang: str) -> tuple[str, List[dict]]:
        async with sem:
            q = f"Top trending {lang} songs"
            try:
                res = await search_youtube(q, max_results=max_results)
                return lang, res
            except Exception as e:
                logger.debug(f"Trending multi-language fetch failed for {lang}: {e}")
                return lang, []

    tasks = [_fetch_trending_lang(l) for l in languages]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    output: Dict[str, List[dict]] = {}
    for r in results:
        if isinstance(r, tuple) and len(r) == 2:
            lang, tracks = r
            output[lang] = tracks
    return output


class YouTubeService:
    """YouTube Service providing search, stream extraction, suggestion, and metadata operations."""

    search_youtube = staticmethod(search_youtube)
    get_video_info = staticmethod(get_video_info)
    get_stream_url = staticmethod(get_stream_url)
    get_search_suggestions = staticmethod(get_search_suggestions)
    get_youtube_suggestions = staticmethod(get_search_suggestions)
    get_related_videos = staticmethod(get_related_videos)
    get_language_versions = staticmethod(get_language_versions)
    search_multi_language = staticmethod(search_multi_language)
    get_trending_multi_language = staticmethod(get_trending_multi_language)
    is_official_music_source = staticmethod(is_official_music_source)
    is_unofficial_source = staticmethod(is_unofficial_source)
    is_compilation_or_junk = staticmethod(is_compilation_or_junk)
    is_valid_single_song = staticmethod(is_valid_single_song)
    classify_track_type = staticmethod(classify_track_type)
