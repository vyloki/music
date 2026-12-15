"""
Wave - Self-Hosted Lossless Provider & MusicKit Service
=======================================================
Supports OpenSubsonic / Navidrome, Jellyfin, and Plex libraries for zero-transcode
16-bit/44.1kHz and 24-bit/192kHz FLAC/ALAC streaming, plus optional Apple MusicKit
ES256 Developer Token minting.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import logging
import os
import re
import secrets
import socket
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, status
from jose import jwt

from app.config import settings
from app.services.http_client import get_http_client
from app.services.stream_service import format_quality_label
from app.utils.cache import (
    musickit_token_cache,
    provider_search_cache,
    provider_stream_cache,
)
from app.utils.db import to_object_id

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDER_TYPES = ("subsonic", "navidrome", "jellyfin", "plex")
PROVIDER_PREFIXES = ("sub_", "jf_", "plex_")
PROVIDER_QUERY_TIMEOUT = 2.0


def _get_fernet() -> Fernet:
    """Derive a deterministic Fernet key from configured secret."""
    raw_secret = (settings.provider_encryption_key or settings.jwt_secret_key).encode("utf-8")
    digest = hashlib.sha256(raw_secret).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plain: str) -> str:
    """Encrypt a provider password or API token before storing in MongoDB."""
    if not plain:
        return ""
    return _get_fernet().encrypt(plain.encode("utf-8")).decode("utf-8")


def decrypt_secret(token: str) -> str:
    """Decrypt a stored provider secret."""
    if not token:
        return ""
    try:
        return _get_fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        logger.warning("Failed to decrypt provider secret (key mismatch)")
        return ""


_BLOCKED_PROVIDER_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
}


def _is_blocked_provider_ip(ip_obj) -> bool:
    return bool(
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_provider_url(raw_url: str) -> str:
    """Validate HTTP(S) provider base URL and block localhost, loopback, link-local, and cloud metadata SSRF targets."""
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Server URL is required",
        )
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Server URL must use http:// or https:// with a valid host",
        )
    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Embedded credentials in URL are not allowed",
        )
    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_PROVIDER_HOSTS or host.endswith(".localhost") or host.endswith(".internal"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Disallowed local or metadata host",
        )
    try:
        ip_obj = ipaddress.ip_address(host)
        if _is_blocked_provider_ip(ip_obj):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Disallowed loopback or metadata network address",
            )
    except ValueError:
        try:
            for item in socket.getaddrinfo(host, None):
                ip_str = item[4][0].split("%")[0]
                if _is_blocked_provider_ip(ipaddress.ip_address(ip_str)):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Host resolves to a disallowed loopback or metadata address",
                    )
        except socket.gaierror:
            pass
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def is_provider_track_id(track_id: str) -> bool:
    """Return True if track_id belongs to a self-hosted lossless provider."""
    return bool(track_id and any(track_id.startswith(p) for p in PROVIDER_PREFIXES))


def encode_provider_item_id(raw_id: str) -> str:
    """Encode an upstream item ID so the full track ID satisfies validate_safe_id."""
    if re.match(r"^[A-Za-z0-9-]+$", raw_id or ""):
        return raw_id
    encoded = base64.urlsafe_b64encode((raw_id or "").encode("utf-8")).decode("ascii").rstrip("=")
    return f"b64-{encoded}"


def decode_provider_item_id(encoded_id: str) -> str:
    """Decode an upstream item ID encoded via encode_provider_item_id."""
    if encoded_id and encoded_id.startswith("b64-"):
        payload = encoded_id[4:]
        pad = "=" * (-len(payload) % 4)
        return base64.urlsafe_b64decode(payload + pad).decode("utf-8")
    return encoded_id


def parse_provider_track_id(track_id: str) -> Optional[Tuple[str, str, str]]:
    """Parse 'sub_<provider_id>_<item_id>' -> (prefix, provider_id, decoded_item_id)."""
    if not track_id:
        return None
    for prefix in PROVIDER_PREFIXES:
        if track_id.startswith(prefix):
            parts = track_id.split("_", 2)
            if len(parts) == 3 and parts[1] and parts[2]:
                return parts[0], parts[1], decode_provider_item_id(parts[2])
    return None


def mint_provider_stream_token(user_id: str) -> str:
    """Mint a short-lived signed JWT so native/cross-origin <audio> elements can stream private provider tracks."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "scope": "provider_stream",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def verify_provider_stream_token(token: Optional[str]) -> Optional[str]:
    """Validate a provider stream token and return user_id if valid."""
    if not token:
        return None
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
        if payload.get("scope") == "provider_stream" and payload.get("sub"):
            return str(payload["sub"])
    except Exception:
        return None
    return None


def _subsonic_auth_params(username: str, secret: str) -> Dict[str, str]:
    """Generate OpenSubsonic salted MD5 auth query parameters."""
    salt = secrets.token_hex(6)
    token = hashlib.md5(f"{secret}{salt}".encode("utf-8")).hexdigest()
    return {
        "u": username,
        "t": token,
        "s": salt,
        "v": "1.16.1",
        "c": "WaveMusic",
        "f": "json",
    }


def _subsonic_track_dict(
    provider_id: str,
    song: Dict[str, Any],
    stream_token: str = "",
) -> Dict[str, Any]:
    """Normalize a Subsonic/Navidrome song object into a Wave playable track."""
    item_id = str(song.get("id") or "")
    suffix = (song.get("suffix") or "flac").lower()
    bit_depth = int(song.get("bitDepth") or 0)
    sample_rate = int(song.get("samplingRate") or 0)
    bitrate = int(song.get("bitRate") or 0)
    is_lossless = suffix in ("flac", "alac", "wav", "aiff", "dsf")
    cover_id = str(song.get("coverArt") or item_id)
    quality_label = format_quality_label(
        acodec=suffix,
        abr=bitrate,
        asr=sample_rate,
        bit_depth=bit_depth,
        is_lossless=is_lossless,
    )
    track_id = f"sub_{provider_id}_{encode_provider_item_id(item_id)}"
    return {
        "id": track_id,
        "video_id": track_id,
        "title": song.get("title") or "Untitled",
        "track_name": song.get("title") or "Untitled",
        "artist": song.get("artist") or "Unknown Artist",
        "album": song.get("album") or "",
        "movie": song.get("album") or "",
        "duration": int(song.get("duration") or 0),
        "thumbnail": f"/api/providers/cover/{provider_id}/{urllib.parse.quote(cover_id, safe='')}",
        "source": "navidrome",
        "provider_id": provider_id,
        "codec": suffix,
        "abr": bitrate,
        "asr": sample_rate,
        "bit_depth": bit_depth,
        "is_lossless": is_lossless,
        "quality_label": quality_label,
        "stream_token": stream_token,
    }


def _jellyfin_track_dict(
    provider_id: str,
    item: Dict[str, Any],
    stream_token: str = "",
) -> Dict[str, Any]:
    """Normalize a Jellyfin Audio item into a Wave playable track."""
    item_id = str(item.get("Id") or "")
    artists = item.get("Artists") or []
    artist = ", ".join(artists) if artists else (item.get("AlbumArtist") or "Unknown Artist")
    run_ticks = int(item.get("RunTimeTicks") or 0)
    duration = int(run_ticks // 10_000_000) if run_ticks else 0

    media_sources = item.get("MediaSources") or []
    container = ""
    codec = ""
    bitrate = 0
    sample_rate = 0
    bit_depth = 0
    if media_sources:
        ms = media_sources[0]
        container = (ms.get("Container") or "").lower()
        for st in ms.get("MediaStreams") or []:
            if st.get("Type") == "Audio":
                codec = (st.get("Codec") or container).lower()
                bitrate = int((st.get("BitRate") or 0) // 1000)
                sample_rate = int(st.get("SampleRate") or 0)
                bit_depth = int(st.get("BitDepth") or 0)
                break

    is_lossless = codec in ("flac", "alac", "pcm", "wav") or container in ("flac", "wav")
    quality_label = format_quality_label(
        acodec=codec or container or "flac",
        abr=bitrate,
        asr=sample_rate,
        bit_depth=bit_depth,
        is_lossless=is_lossless,
    )
    track_id = f"jf_{provider_id}_{encode_provider_item_id(item_id)}"
    return {
        "id": track_id,
        "video_id": track_id,
        "title": item.get("Name") or "Untitled",
        "track_name": item.get("Name") or "Untitled",
        "artist": artist,
        "album": item.get("Album") or "",
        "movie": item.get("Album") or "",
        "duration": duration,
        "thumbnail": f"/api/providers/cover/{provider_id}/{urllib.parse.quote(item_id, safe='')}",
        "source": "jellyfin",
        "provider_id": provider_id,
        "codec": codec or container,
        "abr": bitrate,
        "asr": sample_rate,
        "bit_depth": bit_depth,
        "is_lossless": is_lossless,
        "quality_label": quality_label,
        "stream_token": stream_token,
    }


def _plex_track_dict(
    provider_id: str,
    item: Dict[str, Any],
    stream_token: str = "",
) -> Dict[str, Any]:
    """Normalize a Plex track metadata object into a Wave playable track."""
    rating_key = str(item.get("ratingKey") or "")
    duration = int((item.get("duration") or 0) // 1000)
    media = (item.get("Media") or [{}])[0]
    codec = (media.get("audioCodec") or media.get("container") or "flac").lower()
    bitrate = int(media.get("bitrate") or 0)
    is_lossless = codec in ("flac", "alac", "pcm", "wav")
    quality_label = format_quality_label(
        acodec=codec,
        abr=bitrate,
        is_lossless=is_lossless,
    )
    thumb_key = str(item.get("thumb") or item.get("parentThumb") or rating_key)
    track_id = f"plex_{provider_id}_{encode_provider_item_id(rating_key)}"
    return {
        "id": track_id,
        "video_id": track_id,
        "title": item.get("title") or "Untitled",
        "track_name": item.get("title") or "Untitled",
        "artist": item.get("grandparentTitle") or item.get("originalTitle") or "Unknown Artist",
        "album": item.get("parentTitle") or "",
        "movie": item.get("parentTitle") or "",
        "duration": duration,
        "thumbnail": f"/api/providers/cover/{provider_id}/{urllib.parse.quote(thumb_key, safe='')}",
        "source": "plex",
        "provider_id": provider_id,
        "codec": codec,
        "abr": bitrate,
        "asr": 0,
        "bit_depth": 0,
        "is_lossless": is_lossless,
        "quality_label": quality_label,
        "stream_token": stream_token,
    }


async def ping_provider(
    provider_type: str,
    base_url: str,
    username: str,
    secret: str,
) -> Tuple[bool, str]:
    """Verify connectivity and authentication against a self-hosted lossless server."""
    ptype = provider_type.lower().strip()
    client = get_http_client()
    try:
        if ptype in ("subsonic", "navidrome"):
            params = _subsonic_auth_params(username, secret)
            resp = await client.get(f"{base_url}/rest/ping.view", params=params, timeout=4.0)
            resp.raise_for_status()
            data = resp.json().get("subsonic-response", {})
            if data.get("status") == "ok":
                ver = data.get("serverVersion") or data.get("version") or "OpenSubsonic"
                return True, f"Connected ({ver})"
            err = (data.get("error") or {}).get("message") or "Authentication failed"
            return False, err

        if ptype == "jellyfin":
            headers = {"X-Emby-Token": secret}
            resp = await client.get(f"{base_url}/System/Info", headers=headers, timeout=4.0)
            if resp.status_code == 401:
                return False, "Invalid Jellyfin API key / access token"
            resp.raise_for_status()
            info = resp.json()
            return True, f"Connected ({info.get('ServerName', 'Jellyfin')})"

        if ptype == "plex":
            headers = {"X-Plex-Token": secret, "Accept": "application/json"}
            resp = await client.get(f"{base_url}/library/sections", headers=headers, timeout=4.0)
            if resp.status_code == 401:
                return False, "Invalid Plex Token"
            resp.raise_for_status()
            return True, "Connected (Plex Media Server)"
    except Exception as e:
        return False, f"Unreachable: {str(e)[:120]}"

    return False, "Unsupported provider type"


def _serialize_provider_summary(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Project safe provider summary without returning secrets."""
    return {
        "id": str(doc["_id"]),
        "name": doc.get("name") or doc.get("provider_type", "").title(),
        "provider_type": doc.get("provider_type"),
        "base_url": doc.get("base_url"),
        "username": doc.get("username") or "",
        "enabled": bool(doc.get("enabled", True)),
        "status": doc.get("status") or "connected",
        "created_at": doc.get("created_at").isoformat() if doc.get("created_at") else "",
    }


async def list_providers(db, user_id: str) -> List[Dict[str, Any]]:
    """List user's connected lossless media servers."""
    if db is None:
        return []
    cursor = db.media_providers.find(
        {"user_id": str(user_id)},
        {"secret_enc": 0},
    ).sort("created_at", -1)
    docs = await cursor.to_list(length=25)
    return [_serialize_provider_summary(d) for d in docs]


async def create_provider(
    db,
    user_id: str,
    name: str,
    provider_type: str,
    base_url: str,
    username: str = "",
    secret: str = "",
) -> Dict[str, Any]:
    """Validate, verify ping, encrypt credentials, and persist a lossless server."""
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable")

    ptype = (provider_type or "").lower().strip()
    if ptype not in SUPPORTED_PROVIDER_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported provider_type. Use one of: {', '.join(SUPPORTED_PROVIDER_TYPES)}",
        )

    clean_url = validate_provider_url(base_url)
    clean_secret = (secret or "").strip()
    if not clean_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password or API token is required",
        )
    if ptype in ("subsonic", "navidrome") and not (username or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username is required for Subsonic / Navidrome",
        )

    ok, status_msg = await ping_provider(ptype, clean_url, (username or "").strip(), clean_secret)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not verify media server: {status_msg}",
        )

    doc = {
        "user_id": str(user_id),
        "name": (name or ptype.title()).strip()[:80],
        "provider_type": ptype,
        "base_url": clean_url,
        "username": (username or "").strip()[:120],
        "secret_enc": encrypt_secret(clean_secret),
        "enabled": True,
        "status": status_msg,
        "created_at": datetime.now(timezone.utc),
    }
    res = await db.media_providers.insert_one(doc)
    doc["_id"] = res.inserted_id
    return _serialize_provider_summary(doc)


async def delete_provider(db, user_id: str, provider_id: str) -> bool:
    """Delete a user's media server using safe ObjectId validation."""
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    oid = to_object_id(provider_id, "Provider")
    res = await db.media_providers.delete_one({"_id": oid, "user_id": str(user_id)})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Media server not found")
    return True


async def _search_single_provider(
    provider_doc: Dict[str, Any],
    query: str,
    limit: int,
    stream_token: str,
) -> List[Dict[str, Any]]:
    """Query a single Navidrome/Jellyfin/Plex server with strict timeout."""
    ptype = provider_doc.get("provider_type", "")
    base_url = provider_doc.get("base_url", "")
    provider_id = str(provider_doc["_id"])
    secret = decrypt_secret(provider_doc.get("secret_enc", ""))
    username = provider_doc.get("username", "")
    if not secret or not base_url:
        return []

    client = get_http_client()
    try:
        if ptype in ("subsonic", "navidrome"):
            params = _subsonic_auth_params(username, secret)
            params.update({"query": query, "songCount": str(limit), "albumCount": "0", "artistCount": "0"})
            resp = await client.get(f"{base_url}/rest/search3.view", params=params, timeout=PROVIDER_QUERY_TIMEOUT)
            resp.raise_for_status()
            songs = (resp.json().get("subsonic-response", {}).get("searchResult3") or {}).get("song") or []
            return [_subsonic_track_dict(provider_id, s, stream_token) for s in songs[:limit]]

        if ptype == "jellyfin":
            headers = {"X-Emby-Token": secret}
            params = {
                "SearchTerm": query,
                "IncludeItemTypes": "Audio",
                "Recursive": "true",
                "Limit": str(limit),
                "Fields": "MediaSources",
            }
            resp = await client.get(f"{base_url}/Items", headers=headers, params=params, timeout=PROVIDER_QUERY_TIMEOUT)
            resp.raise_for_status()
            items = resp.json().get("Items") or []
            return [_jellyfin_track_dict(provider_id, it, stream_token) for it in items[:limit]]

        if ptype == "plex":
            headers = {"X-Plex-Token": secret, "Accept": "application/json"}
            params = {"query": query, "type": "10", "limit": str(limit)}
            resp = await client.get(f"{base_url}/search", headers=headers, params=params, timeout=PROVIDER_QUERY_TIMEOUT)
            resp.raise_for_status()
            metadata = resp.json().get("MediaContainer", {}).get("Metadata") or []
            return [_plex_track_dict(provider_id, it, stream_token) for it in metadata[:limit]]
    except Exception as e:
        logger.debug(f"Provider search skipped for {provider_id} ({ptype}): {e}")
    return []


async def search_providers(
    db,
    user_id: str,
    query: str,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Search across all enabled self-hosted lossless servers in parallel with L1 cache."""
    if db is None or not query or not query.strip():
        return []

    clean_q = query.strip()
    cache_key = f"psearch:{user_id}:{clean_q.lower()}:{limit}"
    cached = provider_search_cache.get(cache_key)
    stream_token = mint_provider_stream_token(user_id)
    if cached is not None:
        # Refresh stream token on cached items
        return [{**item, "stream_token": stream_token} for item in cached]

    cursor = db.media_providers.find({"user_id": str(user_id), "enabled": True})
    providers = await cursor.to_list(length=10)
    if not providers:
        return []

    tasks = [_search_single_provider(p, clean_q, limit, stream_token) for p in providers]
    batches = await asyncio.gather(*tasks, return_exceptions=True)

    results: List[Dict[str, Any]] = []
    for b in batches:
        if isinstance(b, list):
            results.extend(b)
    results = results[:limit]
    if results:
        provider_search_cache.set(cache_key, results, ttl=120.0)
    return results


async def browse_provider_tracks(
    db,
    user_id: str,
    provider_id: str,
    limit: int = 40,
) -> List[Dict[str, Any]]:
    """List recent/random lossless tracks from a connected media server."""
    if db is None:
        return []
    oid = to_object_id(provider_id, "Provider")
    doc = await db.media_providers.find_one({"_id": oid, "user_id": str(user_id)})
    if not doc:
        raise HTTPException(status_code=404, detail="Media server not found")

    ptype = doc.get("provider_type", "")
    base_url = doc.get("base_url", "")
    secret = decrypt_secret(doc.get("secret_enc", ""))
    username = doc.get("username", "")
    stream_token = mint_provider_stream_token(user_id)
    client = get_http_client()

    try:
        if ptype in ("subsonic", "navidrome"):
            params = _subsonic_auth_params(username, secret)
            params["size"] = str(limit)
            resp = await client.get(f"{base_url}/rest/getRandomSongs.view", params=params, timeout=3.0)
            resp.raise_for_status()
            songs = (resp.json().get("subsonic-response", {}).get("randomSongs") or {}).get("song") or []
            return [_subsonic_track_dict(provider_id, s, stream_token) for s in songs[:limit]]

        if ptype == "jellyfin":
            headers = {"X-Emby-Token": secret}
            params = {
                "IncludeItemTypes": "Audio",
                "Recursive": "true",
                "SortBy": "DateCreated",
                "SortOrder": "Descending",
                "Limit": str(limit),
                "Fields": "MediaSources",
            }
            resp = await client.get(f"{base_url}/Items", headers=headers, params=params, timeout=3.0)
            resp.raise_for_status()
            items = resp.json().get("Items") or []
            return [_jellyfin_track_dict(provider_id, it, stream_token) for it in items[:limit]]

        if ptype == "plex":
            headers = {"X-Plex-Token": secret, "Accept": "application/json"}
            sec_resp = await client.get(f"{base_url}/library/sections", headers=headers, timeout=3.0)
            sec_resp.raise_for_status()
            sections = sec_resp.json().get("MediaContainer", {}).get("Directory") or []
            music_sections = [s["key"] for s in sections if s.get("type") == "artist"]
            if not music_sections:
                return []
            resp = await client.get(
                f"{base_url}/library/sections/{music_sections[0]}/all",
                headers=headers,
                params={"type": "10", "X-Plex-Container-Start": "0", "X-Plex-Container-Size": str(limit)},
                timeout=3.0,
            )
            resp.raise_for_status()
            items = resp.json().get("MediaContainer", {}).get("Metadata") or []
            return [_plex_track_dict(provider_id, it, stream_token) for it in items[:limit]]
    except Exception as e:
        logger.warning(f"Failed to browse provider {provider_id}: {e}")
        raise HTTPException(status_code=502, detail="Could not load tracks from media server")
    return []


async def _load_authorized_provider(
    db,
    provider_id: str,
    user: Optional[dict],
    stream_token: Optional[str],
) -> Dict[str, Any]:
    """Load provider document and verify ownership via Bearer user OR signed stream token."""
    auth_user_id: Optional[str] = None
    if user:
        raw_uid = user.get("_id") or user.get("user_id") or user.get("id")
        if raw_uid:
            auth_user_id = str(raw_uid)
    if not auth_user_id and stream_token:
        auth_user_id = verify_provider_stream_token(stream_token)

    if not auth_user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required for private media server")

    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable")

    oid = to_object_id(provider_id, "Provider")
    doc = await db.media_providers.find_one({"_id": oid, "user_id": auth_user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Media server not found")
    return doc


async def resolve_provider_stream(
    db,
    track_id: str,
    user: Optional[dict] = None,
    stream_token: Optional[str] = None,
    supports_alac: bool = False,
) -> Dict[str, Any]:
    """
    Resolve direct zero-transcode stream URL + headers + lossless audio specs
    for sub_*, jf_*, or plex_* track IDs.
    """
    parsed = parse_provider_track_id(track_id)
    if not parsed:
        raise HTTPException(status_code=400, detail="Invalid provider track ID")

    prefix, provider_id, item_id = parsed
    doc = await _load_authorized_provider(db, provider_id, user, stream_token)

    cache_key = f"pstream:{track_id}:alac={int(supports_alac)}"
    cached = provider_stream_cache.get(cache_key)
    if cached is not None:
        return cached

    ptype = doc.get("provider_type", "")
    base_url = doc.get("base_url", "")
    secret = decrypt_secret(doc.get("secret_enc", ""))
    username = doc.get("username", "")
    client = get_http_client()

    if prefix == "sub" and ptype in ("subsonic", "navidrome"):
        # Probe metadata to detect ALAC incompatibility on non-Safari browsers
        meta_params = _subsonic_auth_params(username, secret)
        meta_params["id"] = item_id
        acodec, abr, asr, bit_depth, ext = "flac", 0, 0, 0, "flac"
        try:
            meta_resp = await client.get(f"{base_url}/rest/getSong.view", params=meta_params, timeout=2.0)
            if meta_resp.status_code == 200:
                song = meta_resp.json().get("subsonic-response", {}).get("song") or {}
                ext = (song.get("suffix") or "flac").lower()
                acodec = ext
                abr = int(song.get("bitRate") or 0)
                asr = int(song.get("samplingRate") or 0)
                bit_depth = int(song.get("bitDepth") or 0)
        except Exception:
            pass

        stream_params = _subsonic_auth_params(username, secret)
        stream_params["id"] = item_id
        if ext in ("alac", "m4a") and not supports_alac:
            # Chrome/Firefox cannot decode ALAC natively -> lossless FLAC transcode
            stream_params["format"] = "flac"
            acodec, ext = "flac", "flac"
        else:
            stream_params["format"] = "raw"

        url = f"{base_url}/rest/stream.view?{urllib.parse.urlencode(stream_params)}"
        is_lossless = ext in ("flac", "alac", "wav", "aiff", "dsf")
        result = {
            "url": url,
            "headers": {},
            "ext": ext,
            "acodec": acodec,
            "abr": abr,
            "asr": asr,
            "bit_depth": bit_depth,
            "is_lossless": is_lossless,
            "quality_label": format_quality_label(acodec, abr, asr, bit_depth, is_lossless),
        }
        provider_stream_cache.set(cache_key, result, ttl=300.0)
        return result

    if prefix == "jf" and ptype == "jellyfin":
        headers = {"X-Emby-Token": secret}
        acodec, abr, asr, bit_depth, ext = "flac", 0, 0, 0, "flac"
        try:
            item_resp = await client.get(
                f"{base_url}/Items",
                headers=headers,
                params={"Ids": item_id, "Fields": "MediaSources"},
                timeout=2.0,
            )
            if item_resp.status_code == 200:
                items = item_resp.json().get("Items") or []
                if items and items[0].get("MediaSources"):
                    ms = items[0]["MediaSources"][0]
                    ext = (ms.get("Container") or "flac").lower()
                    for st in ms.get("MediaStreams") or []:
                        if st.get("Type") == "Audio":
                            acodec = (st.get("Codec") or ext).lower()
                            abr = int((st.get("BitRate") or 0) // 1000)
                            asr = int(st.get("SampleRate") or 0)
                            bit_depth = int(st.get("BitDepth") or 0)
                            break
        except Exception:
            pass

        if acodec == "alac" and not supports_alac:
            url = f"{base_url}/Audio/{urllib.parse.quote(item_id, safe='')}/stream?audioCodec=flac&container=flac"
            acodec, ext = "flac", "flac"
        else:
            url = f"{base_url}/Audio/{urllib.parse.quote(item_id, safe='')}/stream?static=true"

        is_lossless = acodec in ("flac", "alac", "pcm", "wav") or ext in ("flac", "wav")
        result = {
            "url": url,
            "headers": headers,
            "ext": ext,
            "acodec": acodec,
            "abr": abr,
            "asr": asr,
            "bit_depth": bit_depth,
            "is_lossless": is_lossless,
            "quality_label": format_quality_label(acodec, abr, asr, bit_depth, is_lossless),
        }
        provider_stream_cache.set(cache_key, result, ttl=300.0)
        return result

    if prefix == "plex" and ptype == "plex":
        headers = {"X-Plex-Token": secret, "Accept": "application/json"}
        meta_resp = await client.get(
            f"{base_url}/library/metadata/{urllib.parse.quote(item_id, safe='')}",
            headers=headers,
            timeout=2.5,
        )
        if meta_resp.status_code >= 400:
            raise HTTPException(status_code=502, detail="Plex metadata lookup failed")
        items = meta_resp.json().get("MediaContainer", {}).get("Metadata") or []
        if not items:
            raise HTTPException(status_code=404, detail="Plex track not found")
        media = (items[0].get("Media") or [{}])[0]
        part = (media.get("Part") or [{}])[0]
        part_key = part.get("key")
        if not part_key:
            raise HTTPException(status_code=404, detail="Plex stream part missing")

        acodec = (media.get("audioCodec") or media.get("container") or "flac").lower()
        ext = (media.get("container") or acodec or "flac").lower()
        abr = int(media.get("bitrate") or 0)
        url = f"{base_url}{part_key}"
        is_lossless = acodec in ("flac", "alac", "pcm", "wav")
        result = {
            "url": url,
            "headers": {"X-Plex-Token": secret},
            "ext": ext,
            "acodec": acodec,
            "abr": abr,
            "asr": 0,
            "bit_depth": 0,
            "is_lossless": is_lossless,
            "quality_label": format_quality_label(acodec, abr, 0, 0, is_lossless),
        }
        provider_stream_cache.set(cache_key, result, ttl=300.0)
        return result

    raise HTTPException(status_code=400, detail="Provider type mismatch for track ID")


async def fetch_provider_cover(
    db,
    provider_id: str,
    cover_id: str,
    user: Optional[dict] = None,
    stream_token: Optional[str] = None,
) -> Tuple[bytes, str]:
    """Fetch cover art bytes from a user's media server cleanly."""
    doc = await _load_authorized_provider(db, provider_id, user, stream_token)
    ptype = doc.get("provider_type", "")
    base_url = doc.get("base_url", "")
    secret = decrypt_secret(doc.get("secret_enc", ""))
    username = doc.get("username", "")
    client = get_http_client()

    if ptype in ("subsonic", "navidrome"):
        params = _subsonic_auth_params(username, secret)
        params.update({"id": cover_id, "size": "600"})
        resp = await client.get(f"{base_url}/rest/getCoverArt.view", params=params, timeout=3.0)
    elif ptype == "jellyfin":
        resp = await client.get(
            f"{base_url}/Items/{urllib.parse.quote(cover_id, safe='')}/Images/Primary",
            headers={"X-Emby-Token": secret},
            params={"maxWidth": "600"},
            timeout=3.0,
        )
    elif ptype == "plex":
        path = cover_id if cover_id.startswith("/") else f"/library/metadata/{cover_id}/thumb"
        resp = await client.get(
            f"{base_url}{path}",
            headers={"X-Plex-Token": secret},
            timeout=3.0,
        )
    else:
        raise HTTPException(status_code=400, detail="Unsupported provider")

    if resp.status_code >= 400:
        raise HTTPException(status_code=404, detail="Cover art not found")

    ctype = resp.headers.get("content-type", "image/jpeg")
    return resp.content, ctype


def get_musickit_developer_token() -> Dict[str, Any]:
    """
    Mint and cache a short-lived Apple MusicKit Developer JWT (ES256) if configured.
    Returns { configured: False } cleanly when Apple Music keys are not set.
    """
    team_id = (settings.apple_team_id or "").strip()
    key_id = (settings.apple_key_id or "").strip()
    priv_key = (settings.apple_private_key or "").strip()

    if not priv_key and settings.apple_private_key_path:
        key_path = settings.apple_private_key_path.strip()
        if os.path.isfile(key_path):
            try:
                with open(key_path, "r", encoding="utf-8") as f:
                    priv_key = f.read().strip()
            except Exception as e:
                logger.warning(f"Could not read APPLE_PRIVATE_KEY_PATH: {e}")

    if not (team_id and key_id and priv_key):
        return {"configured": False}

    # Normalize escaped newlines in env vars
    priv_key = priv_key.replace("\\n", "\n")

    cached = musickit_token_cache.get("dev_token")
    if cached:
        return {"configured": True, "developer_token": cached}

    try:
        now = int(time.time())
        headers = {"alg": "ES256", "kid": key_id}
        payload = {
            "iss": team_id,
            "iat": now,
            "exp": now + 43200,  # 12 hours
        }
        token = jwt.encode(payload, priv_key, algorithm="ES256", headers=headers)
        musickit_token_cache.set("dev_token", token, ttl=40000.0)
        return {"configured": True, "developer_token": token}
    except Exception as e:
        logger.error(f"Apple MusicKit token signing failed: {e}")
        return {"configured": False, "error": "Invalid Apple MusicKit key configuration"}
