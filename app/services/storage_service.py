"""
Wave - Backblaze B2 Cloud Object Storage Service (S3-compatible)

Provides async-safe upload, listing, presigned HTTPS streaming URL generation,
and deletion of user audio tracks stored in Backblaze B2.
All blocking boto3 calls are offloaded to worker threads via asyncio.to_thread.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings
from app.utils.db import to_object_id

logger = logging.getLogger(__name__)

# Allowed audio extensions -> canonical MIME types
ALLOWED_AUDIO_MIME_BY_EXT: Dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".webm": "audio/webm",
}

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_B2_ENDPOINT_REGION_RE = re.compile(r"s3\.([a-z0-9-]+)\.backblazeb2\.com", re.IGNORECASE)

_client_lock = threading.Lock()
_s3_client = None
_s3_client_fingerprint: Optional[tuple[str, str, str]] = None


class StorageNotConfiguredError(RuntimeError):
    """Raised when Backblaze B2 environment variables are missing."""


class StorageValidationError(ValueError):
    """Raised when an uploaded audio file fails validation."""


class StorageNotFoundError(LookupError):
    """Raised when a cloud track document does not exist for the user."""


def is_b2_configured() -> bool:
    """Return True when Backblaze B2 credentials and bucket are configured."""
    return settings.b2_configured


def extract_b2_region(endpoint_url: str) -> str:
    """Extract AWS-style region name from a Backblaze B2 S3 endpoint URL."""
    url = (endpoint_url or "").strip()
    if not url:
        return "us-west-004"
    match = _B2_ENDPOINT_REGION_RE.search(url)
    if match:
        return match.group(1).lower()
    host = urlparse(url).hostname or ""
    parts = host.split(".")
    if len(parts) >= 3 and parts[0].lower() == "s3":
        return parts[1].lower()
    return "us-west-004"


def sanitize_filename(filename: str) -> str:
    """Sanitize a user-supplied filename for safe S3/B2 object key usage."""
    base = os.path.basename((filename or "track.mp3").strip())
    stem, ext = os.path.splitext(base)
    ext_low = ext.lower()
    if ext_low not in ALLOWED_AUDIO_MIME_BY_EXT:
        ext_low = ".mp3"
    clean_stem = _SAFE_FILENAME_RE.sub("_", stem).strip("._-")[:80] or "track"
    return f"{clean_stem}{ext_low}"


def validate_audio_upload(
    filename: str,
    content_type: Optional[str],
    size_bytes: int,
) -> str:
    """
    Validate file extension, size, and MIME type for audio uploads.
    Returns the canonical audio MIME type to store in Backblaze B2.
    """
    if size_bytes <= 0:
        raise StorageValidationError("Uploaded file is empty.")

    max_bytes = max(1, int(settings.b2_max_upload_mb)) * 1024 * 1024
    if size_bytes > max_bytes:
        raise StorageValidationError(
            f"File exceeds maximum allowed size of {settings.b2_max_upload_mb} MB."
        )

    ext = os.path.splitext((filename or "").strip())[1].lower()
    canonical_mime = ALLOWED_AUDIO_MIME_BY_EXT.get(ext)
    if not canonical_mime:
        allowed = ", ".join(sorted(ALLOWED_AUDIO_MIME_BY_EXT.keys()))
        raise StorageValidationError(f"Unsupported audio format. Allowed: {allowed}")

    # Allow generic octet-stream (common on mobile uploads) or matching audio/* types
    provided = (content_type or "").split(";")[0].strip().lower()
    if provided and provided not in ("application/octet-stream", canonical_mime) and not provided.startswith("audio/"):
        raise StorageValidationError(f"Invalid content type '{provided}' for audio upload.")

    return canonical_mime


def _normalize_endpoint_url(raw_url: str) -> str:
    url = (raw_url or "").strip().rstrip("/")
    if url and not url.startswith(("https://", "http://")):
        url = f"https://{url}"
    return url


def _get_s3_client():
    """Return a lazily initialized thread-safe boto3 S3 client for Backblaze B2."""
    global _s3_client, _s3_client_fingerprint
    if not is_b2_configured():
        raise StorageNotConfiguredError(
            "Backblaze B2 is not configured. Set B2_ENDPOINT_URL, B2_BUCKET_NAME, "
            "B2_KEY_ID, and B2_APPLICATION_KEY in .env."
        )

    endpoint_url = _normalize_endpoint_url(settings.b2_endpoint_url)
    key_id = settings.b2_key_id.strip()
    app_key = settings.b2_application_key.strip()
    fingerprint = (endpoint_url, key_id, app_key)

    with _client_lock:
        if _s3_client is not None and _s3_client_fingerprint == fingerprint:
            return _s3_client

        region = extract_b2_region(endpoint_url)
        client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=key_id,
            aws_secret_access_key=app_key,
            region_name=region,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"max_attempts": 2, "mode": "standard"},
                connect_timeout=10,
                read_timeout=30,
            ),
        )
        _s3_client = client
        _s3_client_fingerprint = fingerprint
        return _s3_client


def close_storage_client() -> None:
    """Release the cached boto3 S3 client."""
    global _s3_client, _s3_client_fingerprint
    with _client_lock:
        if _s3_client is not None:
            try:
                _s3_client.close()
            except Exception:
                pass
        _s3_client = None
        _s3_client_fingerprint = None


def _build_object_key(user_id: str, filename: str) -> str:
    safe_name = sanitize_filename(filename)
    token = uuid.uuid4().hex
    return f"audio/{user_id}/{token}_{safe_name}"


def _serialize_track(doc: Dict[str, Any]) -> Dict[str, Any]:
    created_at = doc.get("created_at")
    if isinstance(created_at, datetime):
        created_iso = created_at.isoformat()
    else:
        created_iso = str(created_at or "")
    return {
        "id": str(doc["_id"]),
        "title": doc.get("title", ""),
        "artist": doc.get("artist", ""),
        "filename": doc.get("filename", ""),
        "content_type": doc.get("content_type", "audio/mpeg"),
        "size_bytes": int(doc.get("size_bytes", 0)),
        "created_at": created_iso,
        "storage_provider": "backblaze_b2",
    }


def _generate_presigned_get_url(object_key: str, expires_in: int) -> str:
    client = _get_s3_client()
    return client.generate_presigned_url(
        ClientMethod="get_object",
        Params={
            "Bucket": settings.b2_bucket_name.strip(),
            "Key": object_key,
        },
        ExpiresIn=expires_in,
    )


def _generate_presigned_put_url(object_key: str, content_type: str, expires_in: int) -> str:
    client = _get_s3_client()
    return client.generate_presigned_url(
        ClientMethod="put_object",
        Params={
            "Bucket": settings.b2_bucket_name.strip(),
            "Key": object_key,
            "ContentType": content_type,
        },
        ExpiresIn=expires_in,
    )


def _head_object_metadata(object_key: str) -> Optional[Dict[str, Any]]:
    """Return authoritative S3/B2 object metadata or None if the object does not exist."""
    client = _get_s3_client()
    try:
        meta = client.head_object(
            Bucket=settings.b2_bucket_name.strip(),
            Key=object_key,
        )
        return {
            "content_length": int(meta.get("ContentLength") or 0),
            "content_type": str(meta.get("ContentType") or "").split(";")[0].strip().lower(),
        }
    except ClientError as exc:
        code = str((exc.response or {}).get("Error", {}).get("Code") or "")
        if code in ("404", "NoSuchKey", "NotFound"):
            return None
        raise


async def check_storage_health(verify: bool = False) -> Dict[str, Any]:
    """
    Return Backblaze B2 configuration status without leaking secrets.
    When verify=True, performs a lightweight head_bucket call.
    """
    configured = is_b2_configured()
    result: Dict[str, Any] = {
        "provider": "backblaze_b2",
        "configured": configured,
        "bucket": settings.b2_bucket_name.strip() if configured else None,
        "endpoint": _normalize_endpoint_url(settings.b2_endpoint_url) if configured else None,
        "region": extract_b2_region(settings.b2_endpoint_url) if configured else None,
        "max_upload_mb": int(settings.b2_max_upload_mb),
        "presign_ttl_seconds": int(settings.b2_presign_ttl_seconds),
        "connected": False,
    }
    if not configured or not verify:
        return result

    def _head_bucket() -> None:
        client = _get_s3_client()
        client.head_bucket(Bucket=settings.b2_bucket_name.strip())

    try:
        await asyncio.to_thread(_head_bucket)
        result["connected"] = True
    except (ClientError, BotoCoreError, Exception) as exc:
        logger.warning(f"Backblaze B2 health check failed: {type(exc).__name__}: {exc}")
        result["connected"] = False
        result["error"] = f"{type(exc).__name__}: unable to reach bucket"
    return result


async def upload_user_track(
    db,
    user_id: str,
    filename: str,
    content_type: Optional[str],
    data: bytes,
    title: str = "",
    artist: str = "",
) -> Dict[str, Any]:
    """Upload an audio file to Backblaze B2 and record metadata in MongoDB."""
    if not is_b2_configured():
        raise StorageNotConfiguredError(
            "Backblaze B2 is not configured. Set B2_ENDPOINT_URL, B2_BUCKET_NAME, "
            "B2_KEY_ID, and B2_APPLICATION_KEY in .env."
        )

    canonical_mime = validate_audio_upload(filename, content_type, len(data))
    safe_name = sanitize_filename(filename)
    bucket = settings.b2_bucket_name.strip()
    sha256_hash = hashlib.sha256(data).hexdigest()

    if db is None:
        raise RuntimeError("Database is unavailable.")

    # SHA-256 deduplication: reuse an existing B2 object if identical audio bytes were already uploaded
    existing_obj = await db.cloud_tracks.find_one(
        {"sha256": sha256_hash},
        {"_id": 1, "object_key": 1, "bucket": 1, "content_type": 1, "size_bytes": 1},
    )
    deduplicated = False
    if existing_obj and existing_obj.get("object_key"):
        object_key = existing_obj["object_key"]
        bucket = (existing_obj.get("bucket") or bucket).strip()
        deduplicated = True
    else:
        object_key = _build_object_key(user_id, safe_name)

        def _put_object() -> None:
            client = _get_s3_client()
            client.put_object(
                Bucket=bucket,
                Key=object_key,
                Body=data,
                ContentType=canonical_mime,
                CacheControl="private, max-age=86400",
            )

        await asyncio.to_thread(_put_object)

    clean_title = (title or "").strip() or os.path.splitext(safe_name)[0].replace("_", " ").strip()
    clean_artist = (artist or "").strip()
    now = datetime.now(timezone.utc)

    doc: Dict[str, Any] = {
        "user_id": str(user_id),
        "object_key": object_key,
        "bucket": bucket,
        "sha256": sha256_hash,
        "filename": safe_name,
        "title": clean_title[:200],
        "artist": clean_artist[:200],
        "content_type": canonical_mime,
        "size_bytes": len(data),
        "created_at": now,
    }

    insert_res = await db.cloud_tracks.insert_one(doc)
    doc["_id"] = insert_res.inserted_id

    expires_in = max(60, min(int(settings.b2_presign_ttl_seconds), 86400))
    stream_url = await asyncio.to_thread(_generate_presigned_get_url, object_key, expires_in)

    payload = _serialize_track(doc)
    payload["sha256"] = sha256_hash
    payload["deduplicated"] = deduplicated
    payload["stream_url"] = stream_url
    payload["expires_in"] = expires_in
    return payload


async def list_user_tracks(
    db,
    user_id: str,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """Return a lean list of cloud audio tracks owned by the user."""
    if db is None:
        return []
    safe_limit = max(1, min(int(limit), 200))
    cursor = (
        db.cloud_tracks.find(
            {"user_id": str(user_id)},
            {
                "_id": 1,
                "title": 1,
                "artist": 1,
                "filename": 1,
                "content_type": 1,
                "size_bytes": 1,
                "created_at": 1,
            },
        )
        .sort("created_at", -1)
        .limit(safe_limit)
    )
    docs = await cursor.to_list(length=safe_limit)
    return [_serialize_track(d) for d in docs]


async def get_track_stream_url(
    db,
    user_id: str,
    track_id: str,
) -> Dict[str, Any]:
    """Generate a short-lived presigned HTTPS URL for browser <audio> playback."""
    if not is_b2_configured():
        raise StorageNotConfiguredError(
            "Backblaze B2 is not configured. Set B2_ENDPOINT_URL, B2_BUCKET_NAME, "
            "B2_KEY_ID, and B2_APPLICATION_KEY in .env."
        )

    oid = to_object_id(track_id)
    if db is None:
        raise RuntimeError("Database is unavailable.")

    doc = await db.cloud_tracks.find_one(
        {"_id": oid, "user_id": str(user_id)},
        {"_id": 1, "object_key": 1, "title": 1, "artist": 1, "content_type": 1, "size_bytes": 1},
    )
    if not doc:
        raise StorageNotFoundError("Cloud track not found.")

    expires_in = max(60, min(int(settings.b2_presign_ttl_seconds), 86400))
    stream_url = await asyncio.to_thread(
        _generate_presigned_get_url,
        doc["object_key"],
        expires_in,
    )
    return {
        "id": str(doc["_id"]),
        "title": doc.get("title", ""),
        "artist": doc.get("artist", ""),
        "content_type": doc.get("content_type", "audio/mpeg"),
        "size_bytes": int(doc.get("size_bytes", 0)),
        "stream_url": stream_url,
        "expires_in": expires_in,
    }


async def delete_user_track(
    db,
    user_id: str,
    track_id: str,
) -> bool:
    """Delete a cloud track from Backblaze B2 and remove its metadata record."""
    if not is_b2_configured():
        raise StorageNotConfiguredError(
            "Backblaze B2 is not configured. Set B2_ENDPOINT_URL, B2_BUCKET_NAME, "
            "B2_KEY_ID, and B2_APPLICATION_KEY in .env."
        )

    oid = to_object_id(track_id)
    if db is None:
        raise RuntimeError("Database is unavailable.")

    doc = await db.cloud_tracks.find_one(
        {"_id": oid, "user_id": str(user_id)},
        {"_id": 1, "object_key": 1, "bucket": 1},
    )
    if not doc:
        raise StorageNotFoundError("Cloud track not found.")

    bucket = (doc.get("bucket") or settings.b2_bucket_name).strip()
    object_key = doc["object_key"]

    await db.cloud_tracks.delete_one({"_id": oid, "user_id": str(user_id)})

    # Only delete the physical B2 object if no other deduplicated track record references it
    remaining = await db.cloud_tracks.find_one({"object_key": object_key}, {"_id": 1})
    if not remaining:
        def _delete_object() -> None:
            client = _get_s3_client()
            client.delete_object(Bucket=bucket, Key=object_key)

        await asyncio.to_thread(_delete_object)
    return True
