"""
Wave - Playlist Domain Service
Business logic for reordering, shuffling, and merging user playlists.
"""

from collections import deque
from datetime import datetime, timezone
import random
from typing import Optional

from fastapi import HTTPException, status

from app.utils.db import to_object_id


def _pick_cover_url(tracks: list, fallback: str = "") -> str:
    """Return the first non-empty track thumbnail or the fallback cover URL."""
    for track in tracks:
        if isinstance(track, dict):
            thumb = (track.get("thumbnail") or "").strip()
            if thumb:
                return thumb
    return fallback or ""


async def reorder_playlist_tracks(
    db,
    user_id: str,
    playlist_id: str,
    video_ids: list[str],
) -> dict:
    """Reorder tracks in a user's playlist according to the supplied video_id sequence."""
    p_oid = to_object_id(playlist_id, "Playlist")
    user_oid = to_object_id(user_id, "User")

    doc = await db.playlists.find_one({"_id": p_oid, "user_id": user_oid})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Playlist not found")

    existing_tracks = list(doc.get("tracks") or [])
    if not existing_tracks:
        return {"message": "Playlist is empty", "tracks": [], "track_count": 0}

    buckets: dict[str, deque] = {}
    unkeyed: list[dict] = []
    for track in existing_tracks:
        vid = str(track.get("video_id") or "").strip() if isinstance(track, dict) else ""
        if vid:
            buckets.setdefault(vid, deque()).append(track)
        elif isinstance(track, dict):
            unkeyed.append(track)

    reordered: list[dict] = []
    for raw_vid in video_ids:
        vid = str(raw_vid or "").strip()
        if not vid:
            continue
        q = buckets.get(vid)
        if q:
            reordered.append(q.popleft())

    # Preserve any remaining tracks (e.g. concurrent additions) at the tail
    for q in buckets.values():
        while q:
            reordered.append(q.popleft())
    reordered.extend(unkeyed)

    now = datetime.now(timezone.utc)
    await db.playlists.update_one(
        {"_id": p_oid, "user_id": user_oid},
        {
            "$set": {
                "tracks": reordered,
                "track_count": len(reordered),
                "updated_at": now,
            }
        },
    )
    return {
        "message": "Playlist reordered",
        "tracks": reordered,
        "track_count": len(reordered),
    }


async def shuffle_playlist_tracks(
    db,
    user_id: str,
    playlist_id: str,
) -> dict:
    """Shuffle and persist the track order of a user's playlist."""
    p_oid = to_object_id(playlist_id, "Playlist")
    user_oid = to_object_id(user_id, "User")

    doc = await db.playlists.find_one({"_id": p_oid, "user_id": user_oid})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Playlist not found")

    tracks = list(doc.get("tracks") or [])
    if len(tracks) > 1:
        shuffled = list(tracks)
        random.shuffle(shuffled)
        if shuffled == tracks:
            shuffled[0], shuffled[1] = shuffled[1], shuffled[0]
        tracks = shuffled

        now = datetime.now(timezone.utc)
        await db.playlists.update_one(
            {"_id": p_oid, "user_id": user_oid},
            {
                "$set": {
                    "tracks": tracks,
                    "track_count": len(tracks),
                    "updated_at": now,
                }
            },
        )

    return {
        "message": "Playlist order shuffled",
        "tracks": tracks,
        "track_count": len(tracks),
    }


async def merge_playlists(
    db,
    user_id: str,
    target_playlist_id: str,
    source_playlist_id: str,
    mode: str = "into_current",
    custom_name: Optional[str] = None,
) -> dict:
    """Merge another playlist into the current playlist or combine both into a new playlist."""
    target_oid = to_object_id(target_playlist_id, "Playlist")
    source_oid = to_object_id(source_playlist_id, "Source playlist")
    user_oid = to_object_id(user_id, "User")

    if target_oid == source_oid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot merge a playlist with itself",
        )

    target_doc = await db.playlists.find_one({"_id": target_oid, "user_id": user_oid})
    if not target_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Playlist not found")

    source_doc = await db.playlists.find_one({"_id": source_oid, "user_id": user_oid})
    if not source_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source playlist not found")

    target_tracks = list(target_doc.get("tracks") or [])
    source_tracks = list(source_doc.get("tracks") or [])
    now = datetime.now(timezone.utc)

    if mode == "new":
        merged_tracks: list[dict] = []
        seen_ids: set[str] = set()
        skipped_count = 0

        for track in target_tracks + source_tracks:
            if not isinstance(track, dict):
                continue
            vid = str(track.get("video_id") or "").strip()
            if vid:
                if vid in seen_ids:
                    skipped_count += 1
                    continue
                seen_ids.add(vid)
            merged_tracks.append(dict(track))

        base_name = (custom_name or "").strip()
        if not base_name:
            t_name = (target_doc.get("name") or "Playlist").strip()
            s_name = (source_doc.get("name") or "Mix").strip()
            base_name = f"{t_name} + {s_name}"[:100].strip()

        cover_url = _pick_cover_url(
            merged_tracks,
            target_doc.get("cover_url") or source_doc.get("cover_url") or "",
        )
        new_doc = {
            "user_id": user_oid,
            "name": base_name,
            "description": "",
            "tracks": merged_tracks,
            "track_count": len(merged_tracks),
            "cover_url": cover_url,
            "created_at": now,
            "updated_at": now,
        }
        insert_res = await db.playlists.insert_one(new_doc)
        return {
            "message": "Playlists merged into new playlist",
            "mode": "new",
            "added_count": len(merged_tracks),
            "skipped_count": skipped_count,
            "playlist": {
                "id": str(insert_res.inserted_id),
                "name": base_name,
                "description": "",
                "track_count": len(merged_tracks),
                "cover_url": cover_url,
                "created_at": now,
                "updated_at": now,
            },
        }

    # mode == "into_current"
    existing_ids = {
        str(t.get("video_id") or "").strip()
        for t in target_tracks
        if isinstance(t, dict) and t.get("video_id")
    }
    tracks_to_add: list[dict] = []
    skipped_count = 0

    for track in source_tracks:
        if not isinstance(track, dict):
            continue
        vid = str(track.get("video_id") or "").strip()
        if vid:
            if vid in existing_ids:
                skipped_count += 1
                continue
            existing_ids.add(vid)
        track_copy = dict(track)
        track_copy["added_at"] = now
        tracks_to_add.append(track_copy)

    if tracks_to_add:
        await db.playlists.update_one(
            {"_id": target_oid, "user_id": user_oid},
            {
                "$push": {"tracks": {"$each": tracks_to_add}},
                "$inc": {"track_count": len(tracks_to_add)},
                "$set": {"updated_at": now},
            },
        )
        first_thumb = _pick_cover_url(tracks_to_add)
        if first_thumb:
            await db.playlists.update_one(
                {
                    "_id": target_oid,
                    "user_id": user_oid,
                    "$or": [{"cover_url": ""}, {"cover_url": None}, {"cover_url": {"$exists": False}}],
                },
                {"$set": {"cover_url": first_thumb}},
            )

    return {
        "message": "Playlist merged into current playlist",
        "mode": "into_current",
        "added_count": len(tracks_to_add),
        "skipped_count": skipped_count,
        "track_count": len(target_tracks) + len(tracks_to_add),
    }
