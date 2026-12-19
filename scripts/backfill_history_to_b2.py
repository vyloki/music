"""
Wave - Backfill Listening History Songs to Backblaze B2

Reads unique played songs from MongoDB `listening_history`, skips any track
already cached in `b2_track_cache` (zero duplicates), respects the configured
`B2_AUTO_CACHE_MAX_GB` (default 8.5 GB) free-tier cap, and uploads the rest
to Backblaze B2 under `cache/tracks/{video_id}.{ext}`.

Usage:
    ./venv/bin/python scripts/backfill_history_to_b2.py --dry-run
    ./venv/bin/python scripts/backfill_history_to_b2.py
    ./venv/bin/python scripts/backfill_history_to_b2.py --limit 20 --concurrency 2
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from typing import Dict, List

# Silence noisy third-party debug loggers so backfill progress stays readable
for _noisy in ("botocore", "boto3", "s3transfer", "urllib3", "httpx", "httpcore", "pytubefix", "pymongo"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

# Ensure project root is on sys.path when executed directly
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from app.config import settings
from app.database import database
from app.services import b2_cache_service
from app.services.http_client import close_http_clients
from app.services.storage_service import close_storage_client, is_b2_configured


async def _fetch_unique_history_tracks(db) -> List[Dict[str, str]]:
    pipeline = [
        {"$match": {"video_id": {"$exists": True, "$ne": ""}}},
        {"$sort": {"played_at": -1}},
        {
            "$group": {
                "_id": "$video_id",
                "title": {"$first": "$title"},
                "artist": {"$first": "$artist"},
                "duration": {"$first": "$duration"},
                "played_at": {"$first": "$played_at"},
            }
        },
        {"$sort": {"played_at": -1}},
    ]
    rows = await db.listening_history.aggregate(pipeline).to_list(length=5000)
    tracks: List[Dict[str, str]] = []
    for row in rows:
        vid = str(row.get("_id") or "").strip()
        if not b2_cache_service.is_cacheable_video_id(vid):
            continue
        duration = int(row.get("duration") or 0)
        if duration > 900:  # Skip jukeboxes / full-length movies (> 15 min)
            continue
        tracks.append({
            "video_id": vid,
            "title": str(row.get("title") or "").strip(),
            "artist": str(row.get("artist") or "").strip(),
        })
    return tracks


async def _filter_missing_tracks(db, tracks: List[Dict[str, str]]) -> tuple[List[Dict[str, str]], int]:
    if not tracks:
        return [], 0
    existing_ids = set()
    cursor = db.b2_track_cache.find({}, {"_id": 1})
    async for doc in cursor:
        existing_ids.add(str(doc.get("_id")))
    missing = [t for t in tracks if t["video_id"] not in existing_ids]
    already_cached = len(tracks) - len(missing)
    return missing, already_cached


async def main() -> int:
    parser = argparse.ArgumentParser(description="Upload played history songs to Backblaze B2.")
    parser.add_argument("--dry-run", action="store_true", help="List songs without uploading.")
    parser.add_argument("--limit", type=int, default=0, help="Max number of tracks to upload (0 = all).")
    parser.add_argument("--concurrency", type=int, default=6, help="Parallel uploads (1–10, default 6).")
    args = parser.parse_args()

    if not is_b2_configured():
        print("ERROR: Backblaze B2 is not configured in .env.")
        return 1

    await database.connect()
    db = database.db
    if db is None:
        print("ERROR: Could not connect to MongoDB.")
        return 1

    try:
        all_tracks = await _fetch_unique_history_tracks(db)
        missing, already_cached = await _filter_missing_tracks(db, all_tracks)
        stats_before = await b2_cache_service.get_cache_stats(db)

        print("=" * 72)
        print("WAVE — BACKBLAZE B2 HISTORY BACKFILL")
        print("=" * 72)
        print(f"Bucket             : {settings.b2_bucket_name} ({settings.b2_endpoint_url})")
        print(f"Unique history     : {len(all_tracks)} songs")
        print(f"Already in B2      : {already_cached} songs (skipped — zero duplicates)")
        print(f"Missing (to upload): {len(missing)} songs")
        print(
            f"Current B2 usage   : {stats_before['total_used_bytes'] / (1024**3):.3f} GB "
            f"/ {stats_before['cap_gb']:.2f} GB cap"
        )
        print("=" * 72)

        if args.limit and args.limit > 0:
            missing = missing[: args.limit]
            print(f"Limiting this run to first {len(missing)} missing songs.")

        if args.dry_run:
            for idx, t in enumerate(missing, start=1):
                print(f"  [{idx:3d}] {t['video_id']} | {t['title']} — {t['artist']}")
            print("\nDry run complete. Remove --dry-run to upload these songs.")
            return 0

        if not missing:
            print("Nothing to upload — all history songs are already in B2.")
            return 0

        concurrency = max(1, min(int(args.concurrency), 10))
        # Raise the service semaphore for this dedicated CLI backfill so all workers run truly in parallel
        b2_cache_service._CACHE_SEMAPHORE = asyncio.Semaphore(concurrency)
        sem = asyncio.Semaphore(concurrency)
        uploaded_count = 0
        failed_count = 0
        cap_reached = False
        counter_lock = asyncio.Lock()
        t_start = time.perf_counter()

        async def _worker(idx: int, item: Dict[str, str]) -> None:
            nonlocal uploaded_count, failed_count, cap_reached
            vid = item["video_id"]
            label = f"{item['title']} — {item['artist']}".strip(" —")
            async with sem:
                if cap_reached:
                    return
                stats_now = await b2_cache_service.get_cache_stats(db)
                if stats_now["remaining_bytes"] <= 0:
                    cap_reached = True
                    print(f"[{idx}/{len(missing)}] CAP REACHED — stopping safely.")
                    return

                t0 = time.perf_counter()
                await b2_cache_service._cache_single_track_task(
                    db=db,
                    video_id=vid,
                    title=item["title"],
                    artist=item["artist"],
                )
                elapsed = time.perf_counter() - t0
                doc = await db.b2_track_cache.find_one({"_id": vid}, {"size_bytes": 1})
                async with counter_lock:
                    if doc:
                        uploaded_count += 1
                        mb = int(doc.get("size_bytes", 0)) / (1024 * 1024)
                        print(f"[{idx}/{len(missing)}] UPLOADED | {vid} | {mb:.2f} MB | {elapsed:.1f}s | {label}")
                    else:
                        failed_count += 1
                        print(f"[{idx}/{len(missing)}] SKIP/FAIL | {vid} | {elapsed:.1f}s | {label}")

        await asyncio.gather(*[_worker(i, t) for i, t in enumerate(missing, start=1)])

        stats_after = await b2_cache_service.get_cache_stats(db)
        total_time = time.perf_counter() - t_start
        print("=" * 72)
        print(f"DONE in {total_time:.1f}s")
        print(f"Uploaded : {uploaded_count}")
        print(f"Failed   : {failed_count}")
        print(
            f"B2 usage : {stats_after['total_used_bytes'] / (1024**3):.3f} GB "
            f"/ {stats_after['cap_gb']:.2f} GB cap"
        )
        print("=" * 72)
        return 0
    finally:
        await close_http_clients()
        close_storage_client()
        await database.disconnect()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
