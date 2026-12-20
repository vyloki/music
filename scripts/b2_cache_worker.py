#!/usr/bin/env python3
"""
Wave — External Backblaze B2 Cache Worker

Runs on a non-datacenter machine (home Mac/PC/server) whose IP is NOT blocked by YouTube.
Polls MongoDB `b2_cache_jobs` (and optionally recent `history` entries) for tracks missing
from Backblaze B2, downloads audio via bounded HTTP Range streaming, uploads to B2 under
`cache/tracks/{video_id}.{ext}`, and registers metadata in `b2_track_cache` so ALL devices
(iPhone PWA, Android, desktop, iOS native) stream directly from B2.

Usage:
    ./venv/bin/python scripts/b2_cache_worker.py --backfill-history --once
    ./venv/bin/python scripts/b2_cache_worker.py --loop --interval 15
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from pymongo import ReturnDocument

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.database import database  # noqa: E402
from app.config import settings  # noqa: E402
from app.services.b2_cache_service import (  # noqa: E402
    _auto_cache_cap_bytes,
    _download_audio_bytes,
    _enqueue_persistent_job,
    _get_total_b2_bytes,
    is_cacheable_video_id,
)
from app.services.http_client import close_http_clients  # noqa: E402
from app.services.storage_service import _get_s3_client, close_storage_client, is_b2_configured  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | b2_worker | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("b2_worker")

MAX_JOB_ATTEMPTS = 3
STALE_PROCESSING_MINUTES = 10


async def _reset_stale_jobs(db) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=STALE_PROCESSING_MINUTES)
    res = await db.b2_cache_jobs.update_many(
        {"status": "processing", "updated_at": {"$lt": cutoff}},
        {"$set": {"status": "pending", "updated_at": datetime.now(timezone.utc)}},
    )
    return int(res.modified_count or 0)


async def _backfill_from_history(db, limit: int = 50) -> int:
    """Enqueue recent listening_history tracks that are not yet cached in B2."""
    cursor = db.listening_history.find(
        {"video_id": {"$exists": True, "$ne": ""}},
        {"video_id": 1, "title": 1, "artist": 1, "played_at": 1},
    ).sort("played_at", -1).limit(limit)
    docs = await cursor.to_list(length=limit)

    added = 0
    seen = set()
    for doc in docs:
        vid = str(doc.get("video_id") or "").strip()
        if not vid or vid in seen or not is_cacheable_video_id(vid):
            continue
        seen.add(vid)
        cached = await db.b2_track_cache.find_one({"_id": vid}, {"_id": 1})
        if cached:
            continue
        await _enqueue_persistent_job(
            db,
            vid,
            title=str(doc.get("title") or ""),
            artist=str(doc.get("artist") or ""),
        )
        added += 1
    if added:
        logger.info(f"Backfilled {added} uncached history track(s) into b2_cache_jobs.")
    return added


async def _claim_next_job(db) -> Optional[dict]:
    now = datetime.now(timezone.utc)
    return await db.b2_cache_jobs.find_one_and_update(
        {"status": "pending", "attempts": {"$lt": MAX_JOB_ATTEMPTS}},
        {
            "$set": {"status": "processing", "updated_at": now},
            "$inc": {"attempts": 1},
        },
        sort=[("created_at", 1)],
        return_document=ReturnDocument.AFTER,
    )


async def _process_job(db, job: dict) -> bool:
    video_id = str(job.get("video_id") or job.get("_id") or "").strip()
    title = str(job.get("title") or "")
    artist = str(job.get("artist") or "")
    attempts = int(job.get("attempts") or 1)

    if not is_cacheable_video_id(video_id):
        await db.b2_cache_jobs.delete_one({"_id": job["_id"]})
        return False

    existing = await db.b2_track_cache.find_one({"_id": video_id}, {"_id": 1})
    if existing:
        await db.b2_cache_jobs.delete_one({"_id": job["_id"]})
        logger.info(f"Skip {video_id}: already cached in B2.")
        return True

    cloud_bytes, cache_bytes = await _get_total_b2_bytes(db)
    cap_bytes = _auto_cache_cap_bytes()
    if (cloud_bytes + cache_bytes) >= cap_bytes:
        logger.warning("B2 free-tier safety cap reached; pausing worker uploads.")
        await db.b2_cache_jobs.update_one(
            {"_id": job["_id"]},
            {"$set": {"status": "pending", "last_error": "cap_reached", "updated_at": datetime.now(timezone.utc)}},
        )
        return False

    logger.info(f"Downloading {video_id} ({title or 'unknown'}) [attempt {attempts}/{MAX_JOB_ATTEMPTS}]...")
    downloaded = await _download_audio_bytes(video_id, prefer_alternate=False)
    if not downloaded:
        downloaded = await _download_audio_bytes(video_id, prefer_alternate=True)

    if not downloaded:
        new_status = "failed" if attempts >= MAX_JOB_ATTEMPTS else "pending"
        await db.b2_cache_jobs.update_one(
            {"_id": job["_id"]},
            {"$set": {"status": new_status, "last_error": "download_failed", "updated_at": datetime.now(timezone.utc)}},
        )
        logger.warning(f"Failed downloading {video_id} (status={new_status}).")
        return False

    data, dot_ext, mime = downloaded
    if (cloud_bytes + cache_bytes + len(data)) > cap_bytes:
        logger.warning(f"Skip {video_id}: adding {len(data)} bytes would exceed safety cap.")
        await db.b2_cache_jobs.update_one(
            {"_id": job["_id"]},
            {"$set": {"status": "failed", "last_error": "cap_reached", "updated_at": datetime.now(timezone.utc)}},
        )
        return False

    bucket = settings.b2_bucket_name.strip()
    object_key = f"cache/tracks/{video_id}{dot_ext}"

    def _put_object() -> None:
        client = _get_s3_client()
        client.put_object(
            Bucket=bucket,
            Key=object_key,
            Body=data,
            ContentType=mime,
            CacheControl="private, max-age=604800",
        )

    await asyncio.to_thread(_put_object)

    now = datetime.now(timezone.utc)
    await db.b2_track_cache.update_one(
        {"_id": video_id},
        {
            "$setOnInsert": {
                "object_key": object_key,
                "bucket": bucket,
                "content_type": mime,
                "size_bytes": len(data),
                "title": title[:200],
                "artist": artist[:200],
                "cached_at": now,
                "last_accessed_at": now,
                "source": "external_worker",
            }
        },
        upsert=True,
    )
    await db.b2_cache_jobs.delete_one({"_id": job["_id"]})
    logger.info(f"Uploaded {video_id} to B2 ({len(data) / (1024 * 1024):.2f} MB) -> {object_key}")
    return True


async def run_worker(once: bool, interval: int, limit: int, backfill_history: bool, history_limit: int) -> None:
    if not is_b2_configured():
        logger.error("Backblaze B2 credentials are missing in .env.")
        sys.exit(1)

    await database.connect()
    db = database.db
    if db is None:
        logger.error("MongoDB connection unavailable.")
        sys.exit(1)

    try:
        stale = await _reset_stale_jobs(db)
        if stale:
            logger.info(f"Reset {stale} stale processing job(s) back to pending.")

        if backfill_history:
            await _backfill_from_history(db, limit=history_limit)

        processed = 0
        uploaded = 0
        while True:
            job = await _claim_next_job(db)
            if job is None:
                if once:
                    logger.info(f"Done. Processed={processed}, Uploaded={uploaded}.")
                    break
                await asyncio.sleep(max(5, interval))
                if backfill_history:
                    await _backfill_from_history(db, limit=20)
                continue

            processed += 1
            try:
                ok = await _process_job(db, job)
                if ok:
                    uploaded += 1
            except Exception as exc:
                logger.warning(f"Unexpected error processing {job.get('_id')}: {exc}")
                await db.b2_cache_jobs.update_one(
                    {"_id": job["_id"]},
                    {"$set": {"status": "pending", "last_error": type(exc).__name__, "updated_at": datetime.now(timezone.utc)}},
                )

            if limit > 0 and processed >= limit:
                logger.info(f"Reached limit ({limit}). Processed={processed}, Uploaded={uploaded}.")
                break
    finally:
        await close_http_clients()
        close_storage_client()
        await database.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(description="Wave Backblaze B2 external cache worker")
    parser.add_argument("--once", action="store_true", help="Process available pending jobs and exit")
    parser.add_argument("--loop", action="store_true", help="Keep polling continuously (default if --once not set)")
    parser.add_argument("--interval", type=int, default=15, help="Poll interval in seconds when looping")
    parser.add_argument("--limit", type=int, default=0, help="Max jobs to process (0 = unlimited)")
    parser.add_argument("--backfill-history", action="store_true", help="Enqueue recent history tracks missing from B2")
    parser.add_argument("--history-limit", type=int, default=50, help="Max recent history records to scan")
    args = parser.parse_args()

    once = bool(args.once or (not args.loop and args.limit > 0))
    try:
        asyncio.run(
            run_worker(
                once=once,
                interval=args.interval,
                limit=args.limit,
                backfill_history=args.backfill_history,
                history_limit=args.history_limit,
            )
        )
    except KeyboardInterrupt:
        logger.info("Worker stopped by user.")


if __name__ == "__main__":
    main()
