#!/usr/bin/env python3
"""
Wave — High-Quality Popular Songs Backblaze B2 Seeder (Art Tracks, 2011–2025)

Builds a clean, deduplicated manifest of popular studio Art Tracks across
multiple languages from YouTube Music (via `ytmusicapi`), then downloads and
uploads high-bitrate audio directly from your Mac (home IP) into Backblaze B2
under `cache/tracks/{video_id}.{ext}` using the exact `b2_track_cache` schema.

Why Art Tracks instead of raw YouTube view-count videos?
  - Wave's search, home feed, and radio play YouTube Music Art Tracks (`ATV`),
    which have DIFFERENT `video_id`s than official music videos (`OMV`).
  - Art Tracks have studio-master audio (no movie dialogues or intro logo ads)
    and exact 0.0s lyrics sync.

Quality guarantee:
  - Requests best progressive `.m4a` (AAC) stream first (universal iOS Safari,
    Android, desktop support) with fallback to best `auto` stream.
  - Enforces `--min-bitrate` (default 96 kbps) so low-quality 48k/64k streams
    are NEVER stored in B2.

Storage limit:
  - Defaults `--max-gb` to `9.3` GiB (~9.99 GB decimal), filling Backblaze B2's
    10 GB free tier safely. Pass `--max-gb 9.8` or higher when upgrading or
    pointing `.env` at a new B2 account.

Usage:
    # Step 1: Build & preview deduplicated manifest (zero uploads)
    ./venv/bin/python scripts/seed_popular_to_b2.py --build-list --dry-run

    # Step 2: Upload from saved manifest (resumable, Ctrl+C safe)
    ./venv/bin/python scripts/seed_popular_to_b2.py --upload

    # Custom language split & target count
    ./venv/bin/python scripts/seed_popular_to_b2.py --build-list --target 2600 \
        --split telugu=35,hindi=25,tamil=15,english=15,kannada=5,malayalam=5

    # Check live B2 usage and manifest progress
    ./venv/bin/python scripts/seed_popular_to_b2.py --status
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ytmusicapi import YTMusic

# Silence noisy third-party loggers so CLI progress stays clean
for _noisy in (
    "botocore",
    "boto3",
    "s3transfer",
    "urllib3",
    "httpx",
    "httpcore",
    "pytubefix",
    "pymongo",
    "yt_dlp",
):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import settings  # noqa: E402
from app.database import database  # noqa: E402
from app.services.b2_cache_service import (  # noqa: E402
    _MAX_SINGLE_CACHE_BYTES,
    _get_total_b2_bytes,
    _mime_for_dot_ext,
    _normalize_ext,
    is_cacheable_video_id,
)
from app.services.http_client import close_http_clients, get_stream_client  # noqa: E402
from app.services.storage_service import (  # noqa: E402
    _get_s3_client,
    close_storage_client,
    is_b2_configured,
)
from app.services.youtube_service import get_stream_url  # noqa: E402

DEFAULT_MANIFEST_PATH = ROOT_DIR / ".cache" / "seed_manifest.json"
DEFAULT_SPLIT = {
    "telugu": 35,
    "hindi": 25,
    "tamil": 15,
    "english": 15,
    "kannada": 5,
    "malayalam": 5,
}
DEFAULT_MAX_GIB = 9.3  # ~9.99 GB decimal (Backblaze B2 10 GB free-tier boundary)
DEFAULT_MIN_BITRATE_KBPS = 96
MIN_DURATION_SEC = 60
MAX_DURATION_SEC = 600  # 10 min max — skips jukeboxes, medleys, full movies

# Reject derivative / low-value uploads when building the popular catalog
_NOISY_TITLE_RE = re.compile(
    r"\b("
    r"jukebox|non[\s\-]?stop|mashup|medley|full\s+movie|full\s+album|"
    r"slowed|reverb|8d\s+audio|bass\s+boosted|karaoke|instrumental\s+cover|"
    r"nightcore|sped\s+up|ringtone|status\s+video|whatsapp\s+status|"
    r"teaser|trailer|promo|dialogue|making\s+video|reaction|tutorial|"
    r"interview|podcast|chapter|episode|lyrical\s+video\s+jukebox|"
    r"cover\s+version|tribute|unplugged\s+cover|remix"
    r")\b",
    re.IGNORECASE,
)

# Language keywords a playlist title/description should match so random user
# playlists don't pollute language buckets (e.g. English EDM inside Telugu).
_LANGUAGE_TITLE_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "telugu": ("telugu", "tollywood", "hyderabad", "dsp", "thaman", "rajamouli", "sid sriram"),
    "hindi": ("hindi", "bollywood", "arijit", "pritam", "shreya", "desi", "punjabi"),
    "tamil": ("tamil", "kollywood", "anirudh", "yuvan", "harris", "ilayaraja", "rahman"),
    "english": ("pop", "english", "global", "billboard", "hot 100", "spotify", "hits", "2010s", "2020s", "chart"),
    "kannada": ("kannada", "sandalwood", "kgf", "kantara"),
    "malayalam": ("malayalam", "mollywood", "sushin", "kerala"),
}

_OFFICIAL_AUTHOR_KEYWORDS = (
    "youtube music",
    "t-series",
    "sony music",
    "aditya music",
    "zee music",
    "saregama",
    "tips",
    "lahari",
    "think music",
    "junglee",
    "muzik247",
    "mango music",
    "warner",
    "universal",
    "billboard",
    "vevo",
)

# Curated YouTube Music search queries covering ~2011–2025 per language
LANGUAGE_QUERIES: Dict[str, List[str]] = {
    "telugu": [
        "top telugu hits 2025",
        "top telugu hits 2024",
        "top telugu hits 2023",
        "top telugu hits 2022",
        "top telugu hits 2021",
        "top telugu hits 2020",
        "best telugu songs 2010s",
        "tollywood blockbuster songs",
        "telugu romantic hits",
        "telugu party mass hits",
        "devi sri prasad telugu hits",
        "thaman telugu hits",
        "anirudh telugu hits",
        "sid sriram telugu hits",
        "telugu melody hits 2015 2024",
        "ss rajamouli movie songs telugu",
        "telugu superhit movie songs",
        "best of ar rahman telugu",
    ],
    "hindi": [
        "top bollywood hits 2025",
        "top bollywood hits 2024",
        "top bollywood hits 2023",
        "top bollywood hits 2022",
        "top bollywood hits 2021",
        "top bollywood hits 2020",
        "best bollywood songs 2010s",
        "arijit singh top hits",
        "bollywood romantic hits",
        "bollywood party dance hits",
        "pritam bollywood hits",
        "vishal shekhar hits",
        "ar rahman hindi hits",
        "hindi indie pop hits",
        "bollywood superhit movie songs",
        "shreya ghoshal hindi hits",
    ],
    "tamil": [
        "top tamil hits 2025",
        "top tamil hits 2024",
        "top tamil hits 2023",
        "top tamil hits 2022",
        "top tamil hits 2021",
        "top tamil hits 2020",
        "best tamil songs 2010s",
        "anirudh tamil hits",
        "ar rahman tamil hits",
        "yuvan shankar raja hits",
        "tamil romantic melody hits",
        "kollywood blockbuster songs",
        "harris jayaraj hits",
    ],
    "english": [
        "top pop hits 2025",
        "top pop hits 2024",
        "top pop hits 2023",
        "top pop hits 2022",
        "top pop hits 2021",
        "top pop hits 2020",
        "biggest hits 2010s",
        "most streamed songs spotify",
        "global top 100 hits",
        "billboard hot 100 top hits 2010s",
        "the weeknd drake taylor swift hits",
        "ed sheeran bruno mars dua lipa hits",
        "english workout pop hits",
    ],
    "kannada": [
        "top kannada hits 2024 2025",
        "top kannada hits 2020 2023",
        "best kannada songs 2010s",
        "sandalwood blockbuster songs",
        "kannada romantic hits",
        "kgf kantara kannada songs",
    ],
    "malayalam": [
        "top malayalam hits 2024 2025",
        "top malayalam hits 2020 2023",
        "best malayalam songs 2010s",
        "malayalam romantic melody hits",
        "sushin shyam malayalam hits",
        "mollywood blockbuster songs",
    ],
}


def _parse_split(raw: str) -> Dict[str, int]:
    """Parse 'telugu=35,hindi=25,...' into normalized dict of positive ints."""
    if not raw or not raw.strip():
        return dict(DEFAULT_SPLIT)
    out: Dict[str, int] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"Invalid split token '{part}'. Expected format lang=percent.")
        lang, val_str = part.split("=", 1)
        lang = lang.strip().lower()
        val = int(val_str.strip())
        if val > 0:
            out[lang] = val
    if not out:
        raise ValueError("Split must include at least one language with positive weight.")
    return out


def _normalize_text(text: str) -> str:
    """Normalize title/artist for cross-playlist duplicate collapse."""
    t = (text or "").lower()
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)  # strip (From "..."), [Official], etc.
    t = re.sub(r"[^a-z0-9\u0900-\u0d7f]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _dedupe_key(title: str, artist: str) -> str:
    norm_title = _normalize_text(title)
    primary_artist = re.split(r"[,&/]|feat\.?|ft\.?", artist or "", maxsplit=1, flags=re.IGNORECASE)[0]
    norm_artist = _normalize_text(primary_artist)
    return f"{norm_title}::{norm_artist}"


def _parse_duration_sec(raw_dur: Any) -> int:
    if raw_dur is None:
        return 0
    if isinstance(raw_dur, (int, float)):
        return int(raw_dur)
    text = str(raw_dur).strip()
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    if not all(p.isdigit() for p in parts):
        return 0
    if len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    return 0


def _extract_artist_name(item: Dict[str, Any]) -> str:
    artists = item.get("artists") or []
    if isinstance(artists, list):
        names = [str(a.get("name") or "").strip() for a in artists if isinstance(a, dict) and a.get("name")]
        if names:
            return ", ".join(names[:3])
    return str(item.get("artist") or "").strip()


def _extract_album_name(item: Dict[str, Any]) -> str:
    album = item.get("album")
    if isinstance(album, dict):
        return str(album.get("name") or "").strip()
    return str(album or "").strip()


def _is_valid_track(video_id: str, title: str, duration_sec: int) -> bool:
    if not is_cacheable_video_id(video_id):
        return False
    if not title or _NOISY_TITLE_RE.search(title):
        return False
    if duration_sec and (duration_sec < MIN_DURATION_SEC or duration_sec > MAX_DURATION_SEC):
        return False
    return True


def _collect_language_tracks_sync(
    ytm: YTMusic,
    language: str,
    target_count: int,
    seen_ids: set[str],
    seen_keys: set[str],
    existing_b2_ids: set[str],
    playlists_per_query: int = 3,
    resolve_omv: bool = False,
) -> List[Dict[str, Any]]:
    """Collect deduplicated Art Track candidates for a single language."""
    queries = LANGUAGE_QUERIES.get(language, [f"top {language} hits 2024", f"best {language} songs 2010s"])
    collected: List[Dict[str, Any]] = []
    seen_playlists: set[str] = set()
    # Keep track of ATV (Art Track) vs OMV (Music Video) so ATV always wins
    omv_candidates: List[Dict[str, Any]] = []

    def _try_add(item: Dict[str, Any], force_atv: bool = False) -> bool:
        vid = str(item.get("videoId") or "").strip()
        title = str(item.get("title") or "").strip()
        artist = _extract_artist_name(item)
        album = _extract_album_name(item)
        dur = _parse_duration_sec(item.get("duration_seconds") or item.get("duration"))
        vtype = str(item.get("videoType") or "")

        if not _is_valid_track(vid, title, dur):
            return False
        if vid in existing_b2_ids or vid in seen_ids:
            return False

        dkey = _dedupe_key(title, artist)
        if not dkey or dkey.startswith("::") or dkey in seen_keys:
            return False

        is_atv = force_atv or vtype == "MUSIC_VIDEO_TYPE_ATV"
        entry = {
            "video_id": vid,
            "title": title[:200],
            "artist": artist[:200],
            "album": album[:200],
            "duration": dur,
            "language": language,
            "video_type": "MUSIC_VIDEO_TYPE_ATV" if is_atv else (vtype or "UNKNOWN"),
        }
        if is_atv:
            seen_ids.add(vid)
            seen_keys.add(dkey)
            collected.append(entry)
            return True
        else:
            omv_candidates.append(entry)
            return False

    # Phase 1: Pull relevant/official playlists (fast, 50–100 tracks per API call)
    lang_kws = _LANGUAGE_TITLE_KEYWORDS.get(language, (language,))
    for query in queries:
        if len(collected) >= target_count:
            break
        try:
            pl_results = ytm.search(query, filter="playlists", limit=playlists_per_query + 5)
        except Exception as exc:
            print(f"  [warn] {language} playlist search failed for '{query}': {exc}")
            continue

        # Score playlists: prefer official channels & titles matching the target language
        scored_pls = []
        for pl in pl_results or []:
            pl_id = str(pl.get("browseId") or "").strip()
            if not pl_id or pl_id in seen_playlists:
                continue
            pl_title = str(pl.get("title") or "").lower()
            pl_author = str(pl.get("author") or "").lower()
            is_official = any(k in pl_author for k in _OFFICIAL_AUTHOR_KEYWORDS)
            matches_lang = any(k in pl_title for k in lang_kws)
            if not matches_lang and not is_official:
                continue
            score = (2 if is_official else 0) + (1 if matches_lang else 0)
            scored_pls.append((score, pl_id, pl))
        scored_pls.sort(key=lambda x: x[0], reverse=True)

        added_pl = 0
        for _score, pl_id, _pl in scored_pls:
            if len(collected) >= target_count or added_pl >= playlists_per_query:
                break
            seen_playlists.add(pl_id)
            added_pl += 1
            try:
                pl_data = ytm.get_playlist(pl_id, limit=100)
                tracks = pl_data.get("tracks") or []
                for tr in tracks:
                    if len(collected) >= target_count:
                        break
                    _try_add(tr, force_atv=False)
            except Exception as exc:
                print(f"  [warn] {language} get_playlist({pl_id}) failed: {exc}")
            time.sleep(0.15)

    # Phase 2: Direct `filter="songs"` Art Track searches if still below target
    if len(collected) < target_count:
        for query in queries:
            if len(collected) >= target_count:
                break
            try:
                song_results = ytm.search(query, filter="songs", limit=40)
                for tr in song_results or []:
                    if len(collected) >= target_count:
                        break
                    _try_add(tr, force_atv=True)
            except Exception as exc:
                print(f"  [warn] {language} song search failed for '{query}': {exc}")
            time.sleep(0.15)

    # Phase 3: Optional OMV -> ATV resolution for any remaining shortfall
    if resolve_omv and len(collected) < target_count and omv_candidates:
        for cand in omv_candidates:
            if len(collected) >= target_count:
                break
            dkey = _dedupe_key(cand["title"], cand["artist"])
            if dkey in seen_keys:
                continue
            try:
                hits = ytm.search(f"{cand['title']} {cand['artist']}".strip(), filter="songs", limit=1)
                if hits:
                    _try_add(hits[0], force_atv=True)
            except Exception:
                continue
            time.sleep(0.1)

    return collected


def _interleave_by_weight(buckets: Dict[str, List[Dict[str, Any]]], weights: Dict[str, int]) -> List[Dict[str, Any]]:
    """
    Interleave tracks proportionally across languages so stopping early or hitting
    the B2 cap leaves every language fairly represented.
    """
    queues = {lang: list(items) for lang, items in buckets.items() if items}
    result: List[Dict[str, Any]] = []
    # Smooth weighted round-robin
    current: Dict[str, float] = {lang: 0.0 for lang in queues}
    total_w = float(sum(weights.get(l, 1) for l in queues))

    while queues:
        for lang in list(queues.keys()):
            current[lang] += weights.get(lang, 1)
        best_lang = max(queues.keys(), key=lambda l: current[l])
        result.append(queues[best_lang].pop(0))
        current[best_lang] -= total_w
        if not queues[best_lang]:
            queues.pop(best_lang)
            current.pop(best_lang, None)
            total_w = float(sum(weights.get(l, 1) for l in queues)) if queues else 1.0
    return result


async def _fetch_existing_b2_ids(db) -> set[str]:
    existing: set[str] = set()
    cursor = db.b2_track_cache.find({}, {"_id": 1})
    async for doc in cursor:
        existing.add(str(doc.get("_id")))
    return existing


async def _download_high_quality_audio(
    video_id: str,
    min_bitrate_kbps: int = DEFAULT_MIN_BITRATE_KBPS,
) -> Optional[Tuple[bytes, str, str, int]]:
    """
    Download high-quality audio for `video_id` using bounded 1 MB HTTP Range chunks.
    Prefers progressive `.m4a` (AAC) >= `min_bitrate_kbps` for universal playback,
    then falls back to `codec='auto'` / `prefer_alternate=True` if needed.

    Returns (audio_bytes, dot_ext, mime, bitrate_kbps) or None.
    """
    attempts = [
        ("aac", False),
        ("auto", False),
        ("aac", True),
        ("auto", True),
    ]
    best_below_min: Optional[Tuple[Dict[str, Any], int]] = None
    chosen: Optional[Tuple[Dict[str, Any], int]] = None

    for codec, prefer_alt in attempts:
        try:
            info = await get_stream_url(video_id, codec=codec, prefer_alternate=prefer_alt)
        except Exception:
            continue
        if not info or not info.get("url"):
            continue
        abr = int(round(float(info.get("abr") or 0)))
        # Accept immediately if bitrate meets threshold (or if YouTube didn't report abr for m4a/webm)
        if abr >= min_bitrate_kbps:
            chosen = (info, abr)
            break
        if best_below_min is None or abr > best_below_min[1]:
            best_below_min = (info, abr)

    if chosen is None:
        # Strict quality floor: reject confirmed low-bitrate (< min_bitrate_kbps) streams
        if best_below_min is not None and best_below_min[1] == 0:
            chosen = best_below_min
        else:
            return None

    stream_info, abr = chosen
    url = stream_info["url"]
    base_headers = dict(stream_info.get("http_headers") or {})
    dot_ext = _normalize_ext(stream_info.get("ext"))
    mime = _mime_for_dot_ext(dot_ext)

    client = get_stream_client()
    chunk_size = 1024 * 1024  # 1 MB bounded range requests
    offset = 0
    total_size: Optional[int] = None
    if stream_info.get("filesize"):
        try:
            fs = int(stream_info["filesize"])
            if fs > 0:
                total_size = fs
        except (TypeError, ValueError):
            pass

    if total_size and total_size > _MAX_SINGLE_CACHE_BYTES:
        return None

    buf = bytearray()
    while True:
        end = offset + chunk_size - 1
        if total_size is not None:
            end = min(end, total_size - 1)
        if offset > end:
            break

        headers = dict(base_headers)
        headers["Range"] = f"bytes={offset}-{end}"

        async with client.stream("GET", url, headers=headers, timeout=25.0) as resp:
            if resp.status_code not in (200, 206):
                if offset == 0:
                    return None
                break

            cr = resp.headers.get("content-range", "")
            if "/" in cr:
                total_part = cr.rsplit("/", 1)[-1].strip()
                if total_part.isdigit():
                    total_size = int(total_part)
                    if total_size > _MAX_SINGLE_CACHE_BYTES:
                        return None

            chunk_bytes = 0
            async for part in resp.aiter_bytes(chunk_size=65536):
                if not part:
                    continue
                if len(buf) + len(part) > _MAX_SINGLE_CACHE_BYTES:
                    return None
                buf.extend(part)
                chunk_bytes += len(part)

            if chunk_bytes == 0:
                break

            expected_len = end - offset + 1
            offset += chunk_bytes

            if resp.status_code == 200:
                break
            if total_size is not None and offset >= total_size:
                break
            if chunk_bytes < expected_len:
                break

    if len(buf) < 64 * 1024:  # Reject tiny broken payloads (< 64 KB)
        return None

    return bytes(buf), dot_ext, mime, abr


def _save_manifest(path: Path, tracks: List[Dict[str, Any]], split: Dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    counts: Dict[str, int] = {}
    for t in tracks:
        lang = t.get("language", "unknown")
        counts[lang] = counts.get(lang, 0) + 1
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "split": split,
        "total_tracks": len(tracks),
        "counts_by_language": counts,
        "tracks": tracks,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_manifest(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


async def cmd_status(manifest_path: Path) -> int:
    await database.connect()
    db = database.db
    try:
        cloud_b, cache_b = await _get_total_b2_bytes(db)
        total_b = cloud_b + cache_b
        total_docs = await db.b2_track_cache.count_documents({})
        seeded_docs = await db.b2_track_cache.count_documents({"source": "popular_seed"})
        print("=" * 72)
        print("WAVE — BACKBLAZE B2 STORAGE STATUS")
        print("=" * 72)
        print(f"Bucket         : {settings.b2_bucket_name} ({settings.b2_endpoint_url})")
        print(f"Cached tracks  : {total_docs} total ({seeded_docs} popular_seed)")
        print(f"Used storage   : {total_b / (1024**3):.3f} GiB ({total_b / 1e9:.3f} GB decimal)")
        print(f"10 GB free cap : {DEFAULT_MAX_GIB:.2f} GiB (~9.99 GB decimal)")
        print(f"Remaining      : {max(0.0, DEFAULT_MAX_GIB - total_b / (1024**3)):.3f} GiB")
        if manifest_path.exists():
            mf = _load_manifest(manifest_path)
            existing = await _fetch_existing_b2_ids(db)
            tracks = mf.get("tracks") or []
            pending = sum(1 for t in tracks if t.get("video_id") not in existing)
            print(f"Manifest       : {manifest_path} ({len(tracks)} tracks, {pending} not yet uploaded)")
        else:
            print(f"Manifest       : not found at {manifest_path}")
        print("=" * 72)
        return 0
    finally:
        await database.disconnect()


async def cmd_build_list(args: argparse.Namespace) -> int:
    split = _parse_split(args.split)
    total_weight = sum(split.values())
    manifest_path = Path(args.manifest)

    await database.connect()
    db = database.db
    try:
        existing_b2_ids = await _fetch_existing_b2_ids(db)
    finally:
        await database.disconnect()

    print("=" * 72)
    print("WAVE — BUILDING POPULAR ART TRACK MANIFEST (2011–2025)")
    print("=" * 72)
    print(f"Already in B2  : {len(existing_b2_ids)} tracks (will skip)")
    print(f"Target count   : {args.target} new Art Tracks")
    print(f"Language split : {split}")
    print("=" * 72)

    ytm = YTMusic()
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    buckets: Dict[str, List[Dict[str, Any]]] = {}

    for lang, weight in split.items():
        lang_target = max(1, round(args.target * (weight / total_weight)))
        print(f"Collecting {lang.title():<10} (target {lang_target})...")
        tracks = await asyncio.to_thread(
            _collect_language_tracks_sync,
            ytm,
            lang,
            lang_target,
            seen_ids,
            seen_keys,
            existing_b2_ids,
            args.playlists_per_query,
            args.resolve_omv,
        )
        buckets[lang] = tracks
        print(f"  -> Found {len(tracks)} unique studio Art Tracks for {lang.title()}")

    interleaved = _interleave_by_weight(buckets, split)
    _save_manifest(manifest_path, interleaved, split)

    print("=" * 72)
    print(f"Saved manifest : {manifest_path}")
    print(f"Total unique   : {len(interleaved)} Art Tracks")
    for lang, items in buckets.items():
        print(f"  - {lang.title():<10}: {len(items)}")
    est_gb = len(interleaved) * 3.8 / 1024
    print(f"Est. size      : ~{est_gb:.2f} GiB (at ~3.8 MB/song high-quality AAC)")
    print("=" * 72)

    if args.dry_run:
        print("\nSample (first 15 interleaved tracks):")
        for i, t in enumerate(interleaved[:15], start=1):
            print(f"  [{i:2d}] [{t['language'][:3].upper()}] {t['video_id']} | {t['title']} — {t['artist']}")
        print("\nDry run complete. Review the manifest, then run with --upload to populate B2.")
    return 0


async def cmd_upload(args: argparse.Namespace) -> int:
    if not is_b2_configured():
        print("ERROR: Backblaze B2 credentials are missing in .env.")
        return 1

    manifest_path = Path(args.manifest)
    if not manifest_path.exists():
        print(f"ERROR: Manifest not found at {manifest_path}. Run --build-list first.")
        return 1

    mf = _load_manifest(manifest_path)
    all_tracks: List[Dict[str, Any]] = mf.get("tracks") or []
    cap_bytes = int(max(0.1, float(args.max_gb)) * 1024 * 1024 * 1024)
    min_bitrate = max(64, int(args.min_bitrate))
    concurrency = max(1, min(int(args.concurrency), 6))
    delay = max(0.0, float(args.delay))

    await database.connect()
    db = database.db
    try:
        existing_b2_ids = await _fetch_existing_b2_ids(db)
        pending = [t for t in all_tracks if t.get("video_id") not in existing_b2_ids]
        if args.limit and args.limit > 0:
            pending = pending[: args.limit]

        cloud_b, cache_b = await _get_total_b2_bytes(db)
        used_bytes = cloud_b + cache_b

        print("=" * 72)
        print("WAVE — HIGH-QUALITY B2 SEED UPLOADER")
        print("=" * 72)
        print(f"Bucket         : {settings.b2_bucket_name} ({settings.b2_endpoint_url})")
        print(f"Manifest       : {manifest_path} ({len(all_tracks)} total, {len(pending)} pending)")
        print(f"Current usage  : {used_bytes / (1024**3):.3f} GiB / {args.max_gb:.2f} GiB cap")
        print(f"Remaining      : {max(0, cap_bytes - used_bytes) / (1024**3):.3f} GiB")
        print(f"Quality floor  : >= {min_bitrate} kbps (preferring progressive .m4a AAC)")
        print(f"Throttle       : concurrency={concurrency}, delay={delay:.2f}s")
        print("=" * 72)

        if not pending:
            print("Nothing to upload — every track in the manifest is already in B2.")
            return 0
        if used_bytes >= cap_bytes:
            print("Storage cap already reached. Swap to a new B2 account or raise --max-gb.")
            return 0

        sem = asyncio.Semaphore(concurrency)
        lock = asyncio.Lock()
        uploaded = 0
        skipped_quality = 0
        failed = 0
        cap_reached = False
        running_bytes = used_bytes
        bucket_name = settings.b2_bucket_name.strip()
        t_start = time.perf_counter()

        async def _worker(idx: int, item: Dict[str, Any]) -> None:
            nonlocal uploaded, skipped_quality, failed, cap_reached, running_bytes
            vid = str(item.get("video_id") or "").strip()
            title = str(item.get("title") or "")
            artist = str(item.get("artist") or "")
            lang = str(item.get("language") or "")
            label = f"[{lang[:3].upper()}] {title} — {artist}".strip(" —")

            async with sem:
                if cap_reached:
                    return
                if delay > 0:
                    await asyncio.sleep(delay + random.uniform(0.0, delay * 0.4))

                # Re-check DB dedup and cap before downloading
                if await db.b2_track_cache.find_one({"_id": vid}, {"_id": 1}):
                    return
                async with lock:
                    if running_bytes >= cap_bytes:
                        cap_reached = True
                        return

                t0 = time.perf_counter()
                try:
                    downloaded = await _download_high_quality_audio(vid, min_bitrate_kbps=min_bitrate)
                except Exception as exc:
                    async with lock:
                        failed += 1
                        print(f"[{idx}/{len(pending)}] FAIL     | {vid} | {type(exc).__name__} | {label}")
                    return

                if downloaded is None:
                    async with lock:
                        skipped_quality += 1
                        print(f"[{idx}/{len(pending)}] SKIP     | {vid} | no >={min_bitrate}kbps stream | {label}")
                    return

                data, dot_ext, mime, abr = downloaded
                async with lock:
                    if running_bytes + len(data) > cap_bytes:
                        cap_reached = True
                        print(f"[{idx}/{len(pending)}] CAP HIT  | {running_bytes / (1024**3):.3f} GiB / {args.max_gb:.2f} GiB — stopping cleanly.")
                        return

                object_key = f"cache/tracks/{vid}{dot_ext}"

                def _put_object() -> None:
                    client = _get_s3_client()
                    client.put_object(
                        Bucket=bucket_name,
                        Key=object_key,
                        Body=data,
                        ContentType=mime,
                        CacheControl="private, max-age=604800",
                    )

                try:
                    await asyncio.to_thread(_put_object)
                except Exception as exc:
                    async with lock:
                        failed += 1
                        print(f"[{idx}/{len(pending)}] B2 ERR   | {vid} | {type(exc).__name__} | {label}")
                    return

                now = datetime.now(timezone.utc)
                await db.b2_track_cache.update_one(
                    {"_id": vid},
                    {
                        "$setOnInsert": {
                            "object_key": object_key,
                            "bucket": bucket_name,
                            "content_type": mime,
                            "size_bytes": len(data),
                            "title": title[:200],
                            "artist": artist[:200],
                            "language": lang,
                            "bitrate_kbps": abr,
                            "cached_at": now,
                            "last_accessed_at": now,
                            "source": "popular_seed",
                        }
                    },
                    upsert=True,
                )

                elapsed = time.perf_counter() - t0
                async with lock:
                    running_bytes += len(data)
                    uploaded += 1
                    mb = len(data) / (1024 * 1024)
                    gb_used = running_bytes / (1024**3)
                    abr_str = f"{abr}k" if abr else "?k"
                    print(
                        f"[{idx}/{len(pending)}] UPLOADED | {vid} | {mb:4.2f} MB | {abr_str:>4} | "
                        f"{elapsed:4.1f}s | {gb_used:.3f}/{args.max_gb:.2f} GiB | {label}"
                    )

        await asyncio.gather(*[_worker(i, t) for i, t in enumerate(pending, start=1)])

        total_time = time.perf_counter() - t_start
        print("=" * 72)
        print(f"DONE in {total_time:.1f}s")
        print(f"Uploaded         : {uploaded}")
        print(f"Skipped quality  : {skipped_quality}")
        print(f"Failed           : {failed}")
        print(f"Est. B2 usage    : {running_bytes / (1024**3):.3f} GiB / {args.max_gb:.2f} GiB cap")
        if cap_reached:
            print("NOTE: Storage cap reached! Ready to attach a new 10 GB B2 account and resume.")
        print("=" * 72)
        return 0
    finally:
        await close_http_clients()
        close_storage_client()
        await database.disconnect()


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave high-quality popular Art Tracks B2 seeder")
    parser.add_argument("--build-list", action="store_true", help="Build deduplicated Art Track manifest from YouTube Music")
    parser.add_argument("--upload", action="store_true", help="Upload pending tracks from manifest to Backblaze B2")
    parser.add_argument("--status", action="store_true", help="Show live B2 usage and manifest progress")
    parser.add_argument("--dry-run", action="store_true", help="Preview manifest without uploading")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH), help="Path to manifest JSON file")
    parser.add_argument("--target", type=int, default=2600, help="Target total Art Tracks to collect (default 2600)")
    parser.add_argument(
        "--split",
        default="telugu=35,hindi=25,tamil=15,english=15,kannada=5,malayalam=5",
        help="Language percentage weights (e.g. telugu=35,hindi=25,tamil=15,english=15,kannada=5,malayalam=5)",
    )
    parser.add_argument("--playlists-per-query", type=int, default=3, help="Playlists fetched per search query")
    parser.add_argument("--resolve-omv", action="store_true", help="Resolve music video items to Art Track IDs if below target")
    parser.add_argument(
        "--max-gb",
        type=float,
        default=DEFAULT_MAX_GIB,
        help=f"Stop uploading at this GiB ceiling (default {DEFAULT_MAX_GIB} GiB ≈ 9.99 GB decimal)",
    )
    parser.add_argument(
        "--min-bitrate",
        type=int,
        default=DEFAULT_MIN_BITRATE_KBPS,
        help=f"Minimum acceptable bitrate in kbps (default {DEFAULT_MIN_BITRATE_KBPS})",
    )
    parser.add_argument("--concurrency", type=int, default=3, help="Parallel downloads/uploads (1–6, default 3)")
    parser.add_argument("--delay", type=float, default=0.4, help="Base delay in seconds between tasks (rate-limit safety)")
    parser.add_argument("--limit", type=int, default=0, help="Upload at most N tracks in this run (0 = until cap/done)")
    args = parser.parse_args()

    if args.status:
        return asyncio.run(cmd_status(Path(args.manifest)))
    if args.build_list:
        return asyncio.run(cmd_build_list(args))
    if args.upload:
        return asyncio.run(cmd_upload(args))

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
