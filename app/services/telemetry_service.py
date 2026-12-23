"""
Wave - Backend Observability, Activity Watcher & Product Telemetry Service
Industry-grade real-time + historical monitoring engine for single-admin ops:
  - Golden signals (traffic, latency p50/p95/p99, error rates, saturation)
  - Live website activity watcher & active users tracking (authenticated + guest)
  - Feature popularity & improvement liking / stickiness analytics
  - Automated falling points & keypoint anomaly/insight detector
  - Non-blocking background MongoDB persistence with TTL bounds
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import sys
import threading
import time
from collections import Counter, OrderedDict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.config import settings
from app.database import database

logger = logging.getLogger(__name__)

# --- Constants & Bounds ---
MAX_RECENT_REQUESTS = 300
MAX_LIVE_EVENTS = 250
MAX_MINUTE_BUCKETS = 180  # 3 hours of 1-minute resolution
MAX_LATENCIES_PER_BUCKET = 512
MAX_ROUTE_SAMPLES = 400
MAX_ACTORS = 5000
MAX_ERROR_SIGNATURES = 300
MAX_PENDING_ERRORS = 400
MAX_PENDING_FEATURES = 800
SLOW_REQUEST_THRESHOLD_MS = 800.0
FLUSH_INTERVAL_SECONDS = 30.0

# SLA thresholds per normalized route prefix (ms)
ROUTE_SLA_MS = {
    "/api/health": 25.0,
    "/api/search/moods": 30.0,
    "/api/recommendations/categories": 30.0,
    "/api/recommendations/feed": 450.0,
    "/api/search": 500.0,
    "/api/artists/featured": 450.0,
    "/api/lyrics": 800.0,
    "/api/stream/{video_id}": 3500.0,
    "/api/stream/{video_id}/info": 3500.0,
}

# Feature catalog describing Wave's core capabilities and recent improvements
FEATURE_CATALOG: Dict[str, Dict[str, Any]] = {
    "playback_stream": {
        "name": "Audio Streaming & Gapless Playback",
        "category": "Core Playback",
        "is_improvement": False,
    },
    "search_discovery": {
        "name": "Search & Official Catalog Discovery",
        "category": "Discovery",
        "is_improvement": False,
    },
    "home_feed": {
        "name": "Home Feed & Time-of-Day Scenes",
        "category": "Discovery",
        "is_improvement": True,
    },
    "featured_artists": {
        "name": "Personalized Artists ML Carousel",
        "category": "Personalization",
        "is_improvement": True,
    },
    "lyrics_sync": {
        "name": "Synced Lyrics & Romanization",
        "category": "Lyrics & Sing-Along",
        "is_improvement": True,
    },
    "lyrics_fonts": {
        "name": "Lyrics Fonts & Favorites",
        "category": "Personalization",
        "is_improvement": True,
    },
    "siug_karaoke": {
        "name": "Siug Mode (AI Vocal Separation)",
        "category": "AI & Audio",
        "is_improvement": True,
    },
    "extract_song": {
        "name": "Extract Song & Link Downloader",
        "category": "Tools",
        "is_improvement": True,
    },
    "playlists": {
        "name": "Playlists (Reorder / Shuffle / Merge)",
        "category": "Library",
        "is_improvement": True,
    },
    "playlist_import": {
        "name": "External Playlist Link Import",
        "category": "Library",
        "is_improvement": True,
    },
    "pair_listening": {
        "name": "Pair Listening (Shared Sync Mode)",
        "category": "Social",
        "is_improvement": True,
    },
    "wave_connect_cast": {
        "name": "Wave Connect & Cast (TV / DLNA)",
        "category": "Devices",
        "is_improvement": True,
    },
    "lossless_providers": {
        "name": "Lossless Servers, MusicKit & Audio DSP",
        "category": "AI & Audio",
        "is_improvement": True,
    },
    "library_history": {
        "name": "Liked Songs & Cross-Device History",
        "category": "Library",
        "is_improvement": False,
    },
    "theme_personalization": {
        "name": "Slice Glass Light / Dark Mode",
        "category": "Personalization",
        "is_improvement": True,
    },
    "local_files": {
        "name": "Local Lossless Folder Linking",
        "category": "Library",
        "is_improvement": True,
    },
    "auth_profile": {
        "name": "Authentication & Account Security",
        "category": "Platform",
        "is_improvement": False,
    },
}

# Allowed client-side silent engagement beacon events
ALLOWED_CLIENT_EVENTS: Dict[str, Tuple[str, str]] = {
    "theme_change": ("theme_personalization", "theme_toggle"),
    "lyrics_open": ("lyrics_sync", "open_lyrics"),
    "lyrics_font_apply": ("lyrics_fonts", "apply_font"),
    "lyrics_font_favorite": ("lyrics_fonts", "favorite_font"),
    "siug_toggle": ("siug_karaoke", "toggle_siug"),
    "siug_complete": ("siug_karaoke", "stem_ready"),
    "dsp_eq_toggle": ("lossless_providers", "toggle_dsp_eq"),
    "local_import": ("local_files", "link_folder"),
    "ytbridge_fallback": ("playback_stream", "ytbridge_fallback"),
    "stream_proxy_ok": ("playback_stream", "proxy_stream_ok"),
    "playback_error": ("playback_stream", "playback_error"),
    "hero_scene_view": ("home_feed", "hero_scene_view"),
    "cast_connect": ("wave_connect_cast", "cast_connect"),
    "pair_join": ("pair_listening", "pair_join"),
}


# --- Route Normalization & Classification ---

_ROUTE_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"^/api/stream/[^/]+/info$"), "/api/stream/{video_id}/info"),
    (re.compile(r"^/api/stream/[^/]+$"), "/api/stream/{video_id}"),
    (re.compile(r"^/api/siug/prepare/[^/]+$"), "/api/siug/prepare/{track_id}"),
    (re.compile(r"^/api/siug/status/[^/]+$"), "/api/siug/status/{track_id}"),
    (re.compile(r"^/api/siug/stem/[^/]+/[^/]+$"), "/api/siug/stem/{track_id}/{stem}"),
    (re.compile(r"^/api/lyrics/[^/]+$"), "/api/lyrics/{video_id}"),
    (re.compile(r"^/api/songs/[^/]+/languages$"), "/api/songs/{video_id}/languages"),
    (re.compile(r"^/api/extract/stream/[^/]+$"), "/api/extract/stream/{extract_id}"),
    (re.compile(r"^/api/extract/download/[^/]+$"), "/api/extract/download/{extract_id}"),
    (re.compile(r"^/api/extract/history/[^/]+$"), "/api/extract/history/{entry_id}"),
    (re.compile(r"^/api/playlists/[^/]+/tracks/[^/]+$"), "/api/playlists/{id}/tracks/{video_id}"),
    (re.compile(r"^/api/playlists/[^/]+/tracks$"), "/api/playlists/{id}/tracks"),
    (re.compile(r"^/api/playlists/[^/]+/reorder$"), "/api/playlists/{id}/reorder"),
    (re.compile(r"^/api/playlists/[^/]+/shuffle$"), "/api/playlists/{id}/shuffle"),
    (re.compile(r"^/api/playlists/[^/]+/merge$"), "/api/playlists/{id}/merge"),
    (re.compile(r"^/api/playlists/[^/]+$"), "/api/playlists/{id}"),
    (re.compile(r"^/api/auth/like/[^/]+$"), "/api/auth/like/{video_id}"),
    (re.compile(r"^/api/providers/cover/[^/]+/[^/]+$"), "/api/providers/cover/{pid}/{art_id}"),
    (re.compile(r"^/api/providers/stream/[^/]+$"), "/api/providers/stream/{track_id}"),
    (re.compile(r"^/api/providers/[^/]+/test$"), "/api/providers/{id}/test"),
    (re.compile(r"^/api/providers/[^/]+$"), "/api/providers/{id}"),
    (re.compile(r"^/api/pair/requests/[^/]+/respond$"), "/api/pair/requests/{id}/respond"),
    (re.compile(r"^/api/pair/session/[^/]+$"), "/api/pair/session/{action}"),
    (re.compile(r"^/api/cast/pair/[^/]+$"), "/api/cast/pair/{code}"),
    (re.compile(r"^/api/cast/[^/]+$"), "/api/cast/{action}"),
    (re.compile(r"^/api/recommendations/radio/[^/]+$"), "/api/recommendations/radio/{video_id}"),
    (re.compile(r"^/api/recommendations/category/[^/]+$"), "/api/recommendations/category/{cat}"),
]


def normalize_route(path: str) -> str:
    """Collapse dynamic IDs in API routes to bounded cardinality templates."""
    if not path:
        return "/"
    if path.startswith("/static/"):
        if path.startswith("/static/js/"):
            return "/static/js/*"
        if path.startswith("/static/css/"):
            return "/static/css/*"
        if path.startswith("/static/assets/"):
            return "/static/assets/*"
        return "/static/*"
    for pat, template in _ROUTE_PATTERNS:
        if pat.match(path):
            return template
    return path


def classify_feature(method: str, norm_route: str) -> Optional[str]:
    """Map normalized API endpoints to product feature keys."""
    if norm_route.startswith("/api/stream"):
        return "playback_stream"
    if norm_route.startswith("/api/search"):
        return "search_discovery"
    if norm_route.startswith("/api/recommendations"):
        return "home_feed"
    if norm_route.startswith("/api/artists"):
        return "featured_artists"
    if norm_route.startswith("/api/lyrics") or norm_route.startswith("/api/songs"):
        return "lyrics_sync"
    if norm_route.startswith("/api/siug"):
        return "siug_karaoke"
    if norm_route.startswith("/api/extract"):
        return "extract_song"
    if norm_route == "/api/playlists/import":
        return "playlist_import"
    if norm_route.startswith("/api/playlists"):
        return "playlists"
    if norm_route.startswith("/api/pair"):
        return "pair_listening"
    if norm_route.startswith("/api/cast") or norm_route == "/tv":
        return "wave_connect_cast"
    if norm_route.startswith("/api/providers"):
        return "lossless_providers"
    if norm_route.startswith("/api/history") or norm_route.startswith("/api/auth/like") or norm_route == "/api/auth/liked":
        return "library_history"
    if norm_route.startswith("/api/auth"):
        return "auth_profile"
    return None


def classify_platform(user_agent: str, path: str = "", headers: Any = None) -> str:
    """Classify client device/platform from User-Agent and route context."""
    ua = (user_agent or "").lower()
    if path == "/tv" or "/api/cast/ws" in path:
        return "tv_receiver"
    if "capacitor" in ua or "waveios" in ua or (headers and headers.get("x-wave-native") == "ios"):
        return "ios_native"
    if any(tok in ua for tok in ("iphone", "ipad", "ipod", "android", "mobile")):
        return "mobile_web"
    if any(tok in ua for tok in ("bot", "crawler", "spider", "uptimerobot", "curl/", "python-httpx", "python-requests")):
        return "monitor_client"
    if any(tok in ua for tok in ("mozilla/", "chrome/", "safari/", "firefox/", "edg/")):
        return "desktop_web"
    return "api_client"


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    idx = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 2)


def _dir_size_bytes(path: Path) -> Tuple[int, int]:
    total = 0
    files = 0
    try:
        if not path.exists():
            return 0, 0
        for root, _, filenames in os.walk(path):
            for fname in filenames:
                fp = os.path.join(root, fname)
                try:
                    total += os.path.getsize(fp)
                    files += 1
                except OSError:
                    pass
    except Exception:
        pass
    return total, files


class _MinuteBucket:
    __slots__ = (
        "minute_ts",
        "requests",
        "errors_4xx",
        "errors_5xx",
        "bytes_out",
        "latencies",
        "actors",
        "features",
    )

    def __init__(self, minute_ts: int) -> None:
        self.minute_ts = minute_ts
        self.requests = 0
        self.errors_4xx = 0
        self.errors_5xx = 0
        self.bytes_out = 0
        self.latencies: List[float] = []
        self.actors: set[str] = set()
        self.features: Counter = Counter()


class TelemetryEngine:
    """Thread-safe, low-overhead real-time observability & analytics engine."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.started_at = datetime.now(timezone.utc)
        self._started_mono = time.monotonic()

        self.inflight_requests = 0
        self.total_requests = 0
        self.total_errors_4xx = 0
        self.total_errors_5xx = 0
        self.total_bytes_out = 0

        self._recent_requests: deque = deque(maxlen=MAX_RECENT_REQUESTS)
        self._live_events: deque = deque(maxlen=MAX_LIVE_EVENTS)
        self._minute_buckets: OrderedDict[int, _MinuteBucket] = OrderedDict()

        # Per normalized route stats
        self._route_stats: Dict[str, Dict[str, Any]] = {}
        # Error / falling-point signature map
        self._error_signatures: Dict[str, Dict[str, Any]] = {}
        # Active user / guest actors
        self._actors: Dict[str, Dict[str, Any]] = {}
        # In-memory feature stats
        self._feature_stats: Dict[str, Dict[str, Any]] = {}
        # Client telemetry signal counts
        self._client_signals: Counter = Counter()
        # Platform counts
        self._platform_counts: Counter = Counter()

        # Queues for async MongoDB flush
        self._pending_hour_deltas: Dict[str, Dict[str, Any]] = {}
        self._pending_error_docs: deque = deque(maxlen=MAX_PENDING_ERRORS)
        self._pending_feature_docs: deque = deque(maxlen=MAX_PENDING_FEATURES)

        self._flush_task: Optional[asyncio.Task] = None
        self._running = False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._flush_task = asyncio.create_task(self._flush_loop())
        logger.info("📡 Ops Telemetry Engine started")

    async def stop(self) -> None:
        self._running = False
        if self._flush_task:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
            self._flush_task = None
        try:
            await self.flush_to_db()
        except Exception as e:
            logger.debug(f"Telemetry final flush note: {e}")

    async def _flush_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(FLUSH_INTERVAL_SECONDS)
                await self.flush_to_db()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Telemetry flush loop note: {e}")

    def begin_request(self) -> None:
        with self._lock:
            self.inflight_requests += 1

    def end_request(self) -> None:
        with self._lock:
            if self.inflight_requests > 0:
                self.inflight_requests -= 1

    def record_http_request(
        self,
        method: str,
        path: str,
        status_code: int,
        duration_ms: float,
        bytes_out: int = 0,
        user_id: Optional[str] = None,
        username: Optional[str] = None,
        client_ip: str = "unknown",
        user_agent: str = "",
        platform: Optional[str] = None,
        error_detail: Optional[str] = None,
        query_preview: str = "",
    ) -> None:
        if not settings.telemetry_enabled:
            return
        # Skip ops self-polling & static favicon noise from user traffic metrics
        if path.startswith("/api/ops") or path == "/monitor" or path == "/favicon.ico":
            return

        now = datetime.now(timezone.utc)
        now_epoch = int(now.timestamp())
        minute_ts = now_epoch - (now_epoch % 60)
        hour_dt = now.replace(minute=0, second=0, microsecond=0)
        hour_key = hour_dt.isoformat()

        norm_route = normalize_route(path)
        is_api = path.startswith("/api/") or path in ("/", "/tv")
        feature = classify_feature(method, norm_route)
        plat = platform or classify_platform(user_agent, path)

        if user_id:
            actor_key = f"u:{user_id}"
            actor_label = username or f"user:{user_id[:6]}"
            is_auth = True
        else:
            raw_fp = f"{client_ip}|{user_agent[:120]}"
            fp_hash = hashlib.sha256(raw_fp.encode("utf-8", errors="ignore")).hexdigest()[:12]
            actor_key = f"g:{fp_hash}"
            actor_label = f"guest-{fp_hash[:6]}"
            is_auth = False

        is_4xx = 400 <= status_code < 500
        is_5xx = status_code >= 500
        is_error = status_code >= 400
        is_slow = is_api and duration_ms >= SLOW_REQUEST_THRESHOLD_MS

        # Exclude static assets from route/latency SLA bloat while still allowing actor last_seen
        track_metrics = path.startswith("/api/") or path in ("/", "/tv")

        with self._lock:
            if track_metrics:
                self.total_requests += 1
                self.total_bytes_out += max(0, bytes_out)
                if is_4xx:
                    self.total_errors_4xx += 1
                elif is_5xx:
                    self.total_errors_5xx += 1

                self._platform_counts[plat] += 1

                # Minute bucket
                bucket = self._minute_buckets.get(minute_ts)
                if bucket is None:
                    bucket = _MinuteBucket(minute_ts)
                    self._minute_buckets[minute_ts] = bucket
                    while len(self._minute_buckets) > MAX_MINUTE_BUCKETS:
                        self._minute_buckets.popitem(last=False)

                bucket.requests += 1
                bucket.bytes_out += max(0, bytes_out)
                if is_4xx:
                    bucket.errors_4xx += 1
                elif is_5xx:
                    bucket.errors_5xx += 1
                if len(bucket.latencies) < MAX_LATENCIES_PER_BUCKET:
                    bucket.latencies.append(duration_ms)
                bucket.actors.add(actor_key)
                if feature:
                    bucket.features[feature] += 1

                # Route stats
                route_key = f"{method} {norm_route}"
                rstat = self._route_stats.get(route_key)
                if rstat is None:
                    rstat = {
                        "method": method,
                        "route": norm_route,
                        "count": 0,
                        "ok_2xx": 0,
                        "err_4xx": 0,
                        "err_5xx": 0,
                        "slow_count": 0,
                        "max_ms": 0.0,
                        "sum_ms": 0.0,
                        "samples": deque(maxlen=MAX_ROUTE_SAMPLES),
                        "last_status": status_code,
                        "last_seen": now,
                        "last_error": None,
                        "feature": feature,
                    }
                    self._route_stats[route_key] = rstat
                rstat["count"] += 1
                rstat["sum_ms"] += duration_ms
                if duration_ms > rstat["max_ms"]:
                    rstat["max_ms"] = duration_ms
                rstat["samples"].append(duration_ms)
                rstat["last_status"] = status_code
                rstat["last_seen"] = now
                if is_slow:
                    rstat["slow_count"] += 1
                if is_4xx:
                    rstat["err_4xx"] += 1
                elif is_5xx:
                    rstat["err_5xx"] += 1
                else:
                    rstat["ok_2xx"] += 1
                if is_error and error_detail:
                    rstat["last_error"] = error_detail[:240]

                # Live request stream (skip ultra-chatty /api/health 200 OK probes to keep watcher useful)
                if not (norm_route == "/api/health" and status_code == 200):
                    self._recent_requests.appendleft({
                        "ts": now.isoformat(),
                        "method": method,
                        "route": norm_route,
                        "path": path[:120],
                        "query": query_preview[:80] if query_preview else "",
                        "status": status_code,
                        "duration_ms": round(duration_ms, 2),
                        "bytes": bytes_out,
                        "actor": actor_label,
                        "user_id": user_id,
                        "is_authenticated": is_auth,
                        "platform": plat,
                        "feature": feature,
                        "is_error": is_error,
                        "is_slow": is_slow,
                        "error_detail": (error_detail or "")[:180],
                    })

                # Actor tracking
                actor = self._actors.get(actor_key)
                if actor is None:
                    if len(self._actors) >= MAX_ACTORS:
                        oldest_k = min(self._actors, key=lambda k: self._actors[k]["last_seen_ts"])
                        del self._actors[oldest_k]
                    actor = {
                        "actor_key": actor_key,
                        "user_id": user_id,
                        "username": username,
                        "label": actor_label,
                        "is_authenticated": is_auth,
                        "first_seen": now,
                        "last_seen": now,
                        "last_seen_ts": now_epoch,
                        "session_count": 1,
                        "requests": 0,
                        "errors": 0,
                        "platform": plat,
                        "last_route": norm_route,
                        "last_feature": feature,
                        "features_used": Counter(),
                    }
                    self._actors[actor_key] = actor
                else:
                    if now_epoch - actor["last_seen_ts"] > 1800:  # 30m session gap
                        actor["session_count"] += 1
                    actor["last_seen"] = now
                    actor["last_seen_ts"] = now_epoch
                    actor["platform"] = plat
                    actor["last_route"] = norm_route
                    if feature:
                        actor["last_feature"] = feature
                    if username:
                        actor["username"] = username
                        actor["label"] = username

                actor["requests"] += 1
                if is_error:
                    actor["errors"] += 1
                if feature:
                    actor["features_used"][feature] += 1

                    # Feature usage aggregation
                    fstat = self._feature_stats.get(feature)
                    if fstat is None:
                        fstat = {
                            "total": 0,
                            "success": 0,
                            "fail": 0,
                            "actors": set(),
                            "actor_counts": Counter(),
                            "last_used": now,
                        }
                        self._feature_stats[feature] = fstat
                    fstat["total"] += 1
                    if is_error:
                        fstat["fail"] += 1
                    else:
                        fstat["success"] += 1
                    fstat["actors"].add(actor_key)
                    fstat["actor_counts"][actor_key] += 1
                    fstat["last_used"] = now

                # Error / Falling-point capture (5xx always, plus actionable 4xx except routine 401 guest checks)
                capture_error = is_5xx or (is_4xx and status_code not in (401, 404)) or (status_code == 404 and path.startswith("/api/"))
                if capture_error:
                    err_msg = (error_detail or f"HTTP {status_code}").strip()[:200]
                    sig_key = f"{method}:{norm_route}:{status_code}:{err_msg[:80]}"
                    sig = self._error_signatures.get(sig_key)
                    if sig is None:
                        if len(self._error_signatures) >= MAX_ERROR_SIGNATURES:
                            oldest_s = min(self._error_signatures, key=lambda k: self._error_signatures[k]["last_seen"])
                            del self._error_signatures[oldest_s]
                        sig = {
                            "signature": sig_key,
                            "method": method,
                            "route": norm_route,
                            "status": status_code,
                            "severity": "critical" if is_5xx else "warning",
                            "message": err_msg,
                            "count": 0,
                            "first_seen": now,
                            "last_seen": now,
                            "platforms": Counter(),
                            "sample_path": path[:120],
                        }
                        self._error_signatures[sig_key] = sig
                    sig["count"] += 1
                    sig["last_seen"] = now
                    sig["platforms"][plat] += 1

                    self._pending_error_docs.append({
                        "ts": now,
                        "method": method,
                        "route": norm_route,
                        "path": path[:160],
                        "status": status_code,
                        "severity": "critical" if is_5xx else "warning",
                        "message": err_msg,
                        "duration_ms": round(duration_ms, 2),
                        "platform": plat,
                        "feature": feature,
                        "actor": actor_label,
                    })

                    self._live_events.appendleft({
                        "ts": now.isoformat(),
                        "kind": "error" if is_5xx else "warn",
                        "title": f"{status_code} {method} {norm_route}",
                        "detail": err_msg,
                        "actor": actor_label,
                        "platform": plat,
                    })

                # Queue hourly rollup delta
                h_delta = self._pending_hour_deltas.get(hour_key)
                if h_delta is None:
                    h_delta = {
                        "hour_start": hour_dt,
                        "requests": 0,
                        "err_4xx": 0,
                        "err_5xx": 0,
                        "sum_ms": 0.0,
                        "bytes_out": 0,
                        "actors": set(),
                        "features": Counter(),
                        "platforms": Counter(),
                    }
                    self._pending_hour_deltas[hour_key] = h_delta
                h_delta["requests"] += 1
                if is_4xx:
                    h_delta["err_4xx"] += 1
                elif is_5xx:
                    h_delta["err_5xx"] += 1
                h_delta["sum_ms"] += duration_ms
                h_delta["bytes_out"] += max(0, bytes_out)
                h_delta["actors"].add(actor_key)
                h_delta["platforms"][plat] += 1
                if feature:
                    h_delta["features"][feature] += 1

    def record_client_event(
        self,
        event_name: str,
        user_id: Optional[str] = None,
        username: Optional[str] = None,
        client_ip: str = "unknown",
        user_agent: str = "",
        detail: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Record a validated silent client-side engagement or playback diagnostic event."""
        if not settings.telemetry_enabled:
            return False
        mapping = ALLOWED_CLIENT_EVENTS.get(event_name)
        if not mapping:
            return False
        feature, action = mapping
        now = datetime.now(timezone.utc)
        now_epoch = int(now.timestamp())
        plat = classify_platform(user_agent)

        if user_id:
            actor_key = f"u:{user_id}"
            actor_label = username or f"user:{user_id[:6]}"
        else:
            raw_fp = f"{client_ip}|{user_agent[:120]}"
            fp_hash = hashlib.sha256(raw_fp.encode("utf-8", errors="ignore")).hexdigest()[:12]
            actor_key = f"g:{fp_hash}"
            actor_label = f"guest-{fp_hash[:6]}"

        safe_meta = {}
        if isinstance(meta, dict):
            for k, v in list(meta.items())[:8]:
                if isinstance(k, str) and len(k) <= 32 and isinstance(v, (str, int, float, bool)):
                    safe_meta[k] = v[:80] if isinstance(v, str) else v

        with self._lock:
            self._client_signals[event_name] += 1
            fstat = self._feature_stats.get(feature)
            if fstat is None:
                fstat = {
                    "total": 0,
                    "success": 0,
                    "fail": 0,
                    "actors": set(),
                    "actor_counts": Counter(),
                    "last_used": now,
                }
                self._feature_stats[feature] = fstat
            fstat["total"] += 1
            if event_name == "playback_error":
                fstat["fail"] += 1
            else:
                fstat["success"] += 1
            fstat["actors"].add(actor_key)
            fstat["actor_counts"][actor_key] += 1
            fstat["last_used"] = now

            actor = self._actors.get(actor_key)
            if actor:
                actor["last_seen"] = now
                actor["last_seen_ts"] = now_epoch
                actor["features_used"][feature] += 1
                actor["last_feature"] = feature

            self._live_events.appendleft({
                "ts": now.isoformat(),
                "kind": "error" if event_name == "playback_error" else "feature",
                "title": f"{feature}: {action}",
                "detail": detail[:140] if detail else (str(safe_meta) if safe_meta else action),
                "actor": actor_label,
                "platform": plat,
            })

            self._pending_feature_docs.append({
                "ts": now,
                "feature": feature,
                "action": action,
                "event_name": event_name,
                "actor_key": actor_key,
                "user_id": user_id,
                "platform": plat,
                "detail": detail[:160] if detail else "",
                "meta": safe_meta,
            })

        return True

    def record_domain_event(self, kind: str, title: str, detail: str = "", actor: str = "system") -> None:
        """Record an internal server event (auth, cache clear, proxy fail) in the live watcher."""
        with self._lock:
            self._live_events.appendleft({
                "ts": datetime.now(timezone.utc).isoformat(),
                "kind": kind,
                "title": title[:120],
                "detail": detail[:200],
                "actor": actor[:48],
                "platform": "server",
            })

    async def flush_to_db(self) -> None:
        """Persist buffered hourly telemetry rollups, error events, and feature events to MongoDB."""
        db = database.db
        if db is None:
            return

        with self._lock:
            hour_batch = self._pending_hour_deltas
            self._pending_hour_deltas = {}

            err_batch = list(self._pending_error_docs)
            self._pending_error_docs.clear()

            feat_batch = list(self._pending_feature_docs)
            self._pending_feature_docs.clear()

        for hour_key, h in hour_batch.items():
            try:
                inc_fields: Dict[str, Any] = {
                    "requests": h["requests"],
                    "err_4xx": h["err_4xx"],
                    "err_5xx": h["err_5xx"],
                    "sum_ms": round(h["sum_ms"], 2),
                    "bytes_out": h["bytes_out"],
                }
                for fk, fv in h["features"].items():
                    inc_fields[f"features.{fk}"] = fv
                for pk, pv in h["platforms"].items():
                    inc_fields[f"platforms.{pk}"] = pv

                update_doc: Dict[str, Any] = {
                    "$inc": inc_fields,
                    "$setOnInsert": {"hour_start": h["hour_start"]},
                    "$set": {"updated_at": datetime.now(timezone.utc)},
                }
                if h["actors"]:
                    update_doc["$addToSet"] = {"unique_actors": {"$each": list(h["actors"])[:500]}}

                await db.ops_telemetry_hourly.update_one(
                    {"_id": hour_key},
                    update_doc,
                    upsert=True,
                )
            except Exception as e:
                logger.debug(f"Telemetry hourly flush note: {e}")

        if err_batch:
            try:
                await db.ops_error_events.insert_many(err_batch, ordered=False)
            except Exception as e:
                logger.debug(f"Telemetry error batch flush note: {e}")

        if feat_batch:
            try:
                await db.ops_feature_events.insert_many(feat_batch, ordered=False)
            except Exception as e:
                logger.debug(f"Telemetry feature batch flush note: {e}")

    # =========================================================================
    # DIAGNOSTIC & ANALYTICS QUERIES
    # =========================================================================

    async def measure_event_loop_lag_ms(self) -> float:
        """Measure asyncio event loop scheduling latency."""
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await asyncio.sleep(0)
        return round(max(0.0, (loop.time() - t0) * 1000.0), 3)

    def _window_minutes(self, window: str) -> int:
        return {"15m": 15, "1h": 60, "3h": 180, "24h": 1440, "7d": 10080}.get(window, 60)

    def _collect_system_metrics_sync(self) -> Dict[str, Any]:
        """Collect process & host resource telemetry safely (psutil primary + stdlib fallback)."""
        cpu_percent = 0.0
        rss_mb = 0.0
        mem_percent = 0.0
        disk_free_gb = 0.0
        disk_percent = 0.0
        threads = threading.active_count()

        try:
            import psutil
            proc = psutil.Process(os.getpid())
            cpu_percent = round(proc.cpu_percent(interval=None), 1)
            rss_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
            vm = psutil.virtual_memory()
            mem_percent = round(vm.percent, 1)
            du = psutil.disk_usage(os.getcwd())
            disk_free_gb = round(du.free / (1024 ** 3), 2)
            disk_percent = round(du.percent, 1)
            threads = proc.num_threads()
        except Exception:
            try:
                import resource
                ru = resource.getrusage(resource.RUSAGE_SELF)
                div = (1024 * 1024) if sys.platform == "darwin" else 1024
                rss_mb = round(ru.ru_maxrss / div, 1)
            except Exception:
                pass

        siug_dir = Path(__file__).resolve().parent.parent.parent / ".cache" / "siug"
        siug_bytes, siug_files = _dir_size_bytes(siug_dir)

        from app.tasks import _active_background_tasks
        from app.services import stream_service

        uptime_sec = int(time.monotonic() - self._started_mono)
        return {
            "uptime_seconds": uptime_sec,
            "python_version": sys.version.split()[0],
            "cpu_percent": cpu_percent,
            "rss_mb": rss_mb,
            "system_memory_percent": mem_percent,
            "disk_free_gb": disk_free_gb,
            "disk_used_percent": disk_percent,
            "active_threads": threads,
            "active_background_tasks": len(_active_background_tasks),
            "inflight_requests": self.inflight_requests,
            "inflight_stream_extractions": len(stream_service._inflight_extractions),
            "proxy_degraded": stream_service.is_proxy_degraded(),
            "proxy_failure_count": stream_service._proxy_failure_count,
            "siug_cache_mb": round(siug_bytes / (1024 * 1024), 2),
            "siug_cache_files": siug_files,
        }

    def _collect_cache_stats(self) -> List[Dict[str, Any]]:
        from app.utils import cache as cache_mod
        caches = [
            ("search_l1_cache", cache_mod.search_l1_cache),
            ("home_feed_cache", cache_mod.home_feed_cache),
            ("lyrics_l1_cache", cache_mod.lyrics_l1_cache),
            ("health_cache", cache_mod.health_cache),
            ("artist_l1_cache", cache_mod.artist_l1_cache),
            ("songs_lang_l1_cache", cache_mod.songs_lang_l1_cache),
            ("trending_l1_cache", cache_mod.trending_l1_cache),
            ("provider_search_cache", cache_mod.provider_search_cache),
            ("provider_stream_cache", cache_mod.provider_stream_cache),
            ("musickit_token_cache", cache_mod.musickit_token_cache),
            ("stream_l1_cache", cache_mod.stream_l1_cache),
            ("revoked_jti_cache", cache_mod.revoked_jti_cache),
        ]
        out = []
        for name, c in caches:
            size = len(c)
            maxsize = getattr(c, "maxsize", 0) or 1
            out.append({
                "name": name,
                "size": size,
                "maxsize": maxsize,
                "fill_pct": round((size / maxsize) * 100.0, 1),
                "ttl_seconds": getattr(c, "default_ttl", 0),
            })
        return out

    def clear_cache_by_name(self, name: str) -> List[str]:
        from app.utils import cache as cache_mod
        all_map = {
            "search_l1_cache": cache_mod.search_l1_cache,
            "home_feed_cache": cache_mod.home_feed_cache,
            "lyrics_l1_cache": cache_mod.lyrics_l1_cache,
            "health_cache": cache_mod.health_cache,
            "artist_l1_cache": cache_mod.artist_l1_cache,
            "songs_lang_l1_cache": cache_mod.songs_lang_l1_cache,
            "trending_l1_cache": cache_mod.trending_l1_cache,
            "provider_search_cache": cache_mod.provider_search_cache,
            "provider_stream_cache": cache_mod.provider_stream_cache,
            "musickit_token_cache": cache_mod.musickit_token_cache,
            "stream_l1_cache": cache_mod.stream_l1_cache,
        }
        cleared = []
        if name == "all":
            for k, c in all_map.items():
                c.clear()
                cleared.append(k)
        elif name in all_map:
            all_map[name].clear()
            cleared.append(name)
        return cleared

    def _get_live_ws_stats(self) -> Dict[str, int]:
        online_pair_users = 0
        active_pair_sessions = 0
        active_pair_invites = 0
        active_cast_devices = 0
        try:
            from app.services.pair_service import pair_hub
            online_pair_users = sum(1 for conns in pair_hub._connections.values() if conns)
            active_pair_sessions = len(pair_hub._sessions)
            active_pair_invites = len(pair_hub._invites)
        except Exception:
            pass
        try:
            from app.services.cast_service import connect_hub
            active_cast_devices = len(connect_hub._sessions)
        except Exception:
            pass
        return {
            "online_pair_users": online_pair_users,
            "active_pair_sessions": active_pair_sessions,
            "active_pair_invites": active_pair_invites,
            "active_cast_devices": active_cast_devices,
        }

    def _snapshot_window_metrics(self, minutes: int = 60) -> Dict[str, Any]:
        now_epoch = int(time.time())
        cutoff_min = (now_epoch - (now_epoch % 60)) - (minutes * 60)
        cutoff_5m = now_epoch - 300
        cutoff_15m = now_epoch - 900
        cutoff_1h = now_epoch - 3600

        with self._lock:
            series = []
            all_latencies: List[float] = []
            req_sum = 0
            err4_sum = 0
            err5_sum = 0
            bytes_sum = 0
            window_actors: set[str] = set()
            window_features: Counter = Counter()

            for mts, b in self._minute_buckets.items():
                if mts < cutoff_min:
                    continue
                lats = sorted(b.latencies)
                all_latencies.extend(lats)
                req_sum += b.requests
                err4_sum += b.errors_4xx
                err5_sum += b.errors_5xx
                bytes_sum += b.bytes_out
                window_actors.update(b.actors)
                window_features.update(b.features)
                series.append({
                    "ts": datetime.fromtimestamp(mts, tz=timezone.utc).strftime("%H:%M"),
                    "epoch": mts,
                    "requests": b.requests,
                    "errors": b.errors_4xx + b.errors_5xx,
                    "err_5xx": b.errors_5xx,
                    "p50_ms": _percentile(lats, 50),
                    "p95_ms": _percentile(lats, 95),
                    "active_actors": len(b.actors),
                })

            all_latencies.sort()
            active_5m_auth = 0
            active_5m_guest = 0
            active_15m = 0
            active_1h = 0
            for a in self._actors.values():
                ls = a["last_seen_ts"]
                if ls >= cutoff_5m:
                    if a["is_authenticated"]:
                        active_5m_auth += 1
                    else:
                        active_5m_guest += 1
                if ls >= cutoff_15m:
                    active_15m += 1
                if ls >= cutoff_1h:
                    active_1h += 1

            top_routes = []
            for r in self._route_stats.values():
                cnt = r["count"] or 1
                s_list = sorted(r["samples"])
                top_routes.append({
                    "method": r["method"],
                    "route": r["route"],
                    "feature": r["feature"],
                    "count": r["count"],
                    "ok_2xx": r["ok_2xx"],
                    "err_4xx": r["err_4xx"],
                    "err_5xx": r["err_5xx"],
                    "error_rate_pct": round(((r["err_4xx"] + r["err_5xx"]) / cnt) * 100.0, 2),
                    "avg_ms": round(r["sum_ms"] / cnt, 2),
                    "p50_ms": _percentile(s_list, 50),
                    "p95_ms": _percentile(s_list, 95),
                    "max_ms": round(r["max_ms"], 2),
                    "slow_count": r["slow_count"],
                    "last_status": r["last_status"],
                    "last_error": r["last_error"],
                    "last_seen": r["last_seen"].isoformat(),
                })

            error_sigs = sorted(
                [
                    {
                        "signature": s["signature"],
                        "method": s["method"],
                        "route": s["route"],
                        "status": s["status"],
                        "severity": s["severity"],
                        "message": s["message"],
                        "count": s["count"],
                        "first_seen": s["first_seen"].isoformat(),
                        "last_seen": s["last_seen"].isoformat(),
                        "platforms": dict(s["platforms"]),
                        "sample_path": s["sample_path"],
                    }
                    for s in self._error_signatures.values()
                ],
                key=lambda x: (x["severity"] == "critical", x["count"]),
                reverse=True,
            )

            platforms = dict(self._platform_counts)
            client_signals = dict(self._client_signals)

        span_min = max(1, min(minutes, len(series) or 1))
        return {
            "requests": req_sum,
            "rpm": round(req_sum / span_min, 2),
            "rps": round(req_sum / (span_min * 60.0), 3),
            "err_4xx": err4_sum,
            "err_5xx": err5_sum,
            "error_rate_5xx_pct": round((err5_sum / max(1, req_sum)) * 100.0, 2),
            "error_rate_all_pct": round(((err4_sum + err5_sum) / max(1, req_sum)) * 100.0, 2),
            "bytes_out": bytes_sum,
            "p50_ms": _percentile(all_latencies, 50),
            "p95_ms": _percentile(all_latencies, 95),
            "p99_ms": _percentile(all_latencies, 99),
            "active_5m_total": active_5m_auth + active_5m_guest,
            "active_5m_auth": active_5m_auth,
            "active_5m_guest": active_5m_guest,
            "active_15m": active_15m,
            "active_1h": active_1h,
            "window_unique_actors": len(window_actors),
            "series": series[-60:],
            "top_routes": sorted(top_routes, key=lambda x: x["count"], reverse=True),
            "error_signatures": error_sigs,
            "platforms": platforms,
            "client_signals": client_signals,
            "window_features": dict(window_features),
        }

    async def _db_ping_ms(self) -> Tuple[str, float]:
        if database.client is None:
            return "disconnected", 0.0
        t0 = time.perf_counter()
        try:
            await database.client.admin.command("ping")
            return "connected", round((time.perf_counter() - t0) * 1000.0, 2)
        except Exception:
            return "error", round((time.perf_counter() - t0) * 1000.0, 2)

    async def get_ops_overview(self, window: str = "1h") -> Dict[str, Any]:
        minutes = min(self._window_minutes(window), 180)
        snap = self._snapshot_window_metrics(minutes=minutes)
        sys_metrics = self._collect_system_metrics_sync()
        loop_lag_ms = await self.measure_event_loop_lag_ms()
        db_status, db_ping_ms = await self._db_ping_ms()
        ws_stats = self._get_live_ws_stats()
        caches = self._collect_cache_stats()

        db_summary = await self._query_db_quick_summary()
        features_data = await self.get_feature_analytics(window=window)
        falling = self._analyze_falling_points(snap, sys_metrics, loop_lag_ms, db_status, db_ping_ms, caches)
        keypoints = self._build_keypoints(snap, sys_metrics, db_summary, features_data, falling)

        # Overall status
        health_status = "HEALTHY"
        if db_status != "connected" or snap["error_rate_5xx_pct"] >= 5.0 or sys_metrics["system_memory_percent"] >= 92:
            health_status = "CRITICAL"
        elif (
            snap["error_rate_5xx_pct"] >= 1.0
            or sys_metrics["proxy_degraded"]
            or loop_lag_ms >= 50.0
            or any(f["severity"] == "critical" for f in falling["falling_points"])
        ):
            health_status = "DEGRADED"

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "window": window,
            "health_status": health_status,
            "golden_signals": {
                "active_now": snap["active_5m_total"],
                "active_auth_now": snap["active_5m_auth"],
                "active_guest_now": snap["active_5m_guest"],
                "active_1h": snap["active_1h"],
                "dau_24h": db_summary["dau_24h"],
                "total_users": db_summary["total_users"],
                "requests_window": snap["requests"],
                "rpm": snap["rpm"],
                "rps": snap["rps"],
                "p50_ms": snap["p50_ms"],
                "p95_ms": snap["p95_ms"],
                "p99_ms": snap["p99_ms"],
                "err_4xx": snap["err_4xx"],
                "err_5xx": snap["err_5xx"],
                "error_rate_5xx_pct": snap["error_rate_5xx_pct"],
                "plays_24h": db_summary["plays_24h"],
                "searches_24h": db_summary["searches_24h"],
                "top_liked_feature": features_data["top_liked_feature"],
            },
            "infrastructure": {
                **sys_metrics,
                "event_loop_lag_ms": loop_lag_ms,
                "db_status": db_status,
                "db_ping_ms": db_ping_ms,
                **ws_stats,
            },
            "time_series": snap["series"],
            "platforms": snap["platforms"],
            "top_routes": snap["top_routes"][:12],
            "falling_points": falling["falling_points"][:10],
            "keypoints": keypoints,
        }

    async def _query_db_quick_summary(self) -> Dict[str, Any]:
        db = database.db
        now = datetime.now(timezone.utc)
        summary = {
            "total_users": 0,
            "new_users_24h": 0,
            "new_users_7d": 0,
            "dau_24h": 0,
            "wau_7d": 0,
            "mau_30d": 0,
            "plays_24h": 0,
            "searches_24h": 0,
            "extractions_24h": 0,
            "total_playlists": 0,
            "total_likes": 0,
        }
        if db is None:
            return summary

        since_24h = now - timedelta(hours=24)
        since_7d = now - timedelta(days=7)
        since_30d = now - timedelta(days=30)
        today_str = now.strftime("%Y-%m-%d")
        yesterday_str = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        week_str = since_7d.strftime("%Y-%m-%d")
        month_str = since_30d.strftime("%Y-%m-%d")

        try:
            (
                summary["total_users"],
                summary["new_users_24h"],
                summary["new_users_7d"],
                summary["plays_24h"],
                summary["searches_24h"],
                summary["extractions_24h"],
                summary["total_playlists"],
                summary["total_likes"],
            ) = await asyncio.gather(
                db.users.count_documents({}),
                db.users.count_documents({"created_at": {"$gte": since_24h}}),
                db.users.count_documents({"created_at": {"$gte": since_7d}}),
                db.listening_history.count_documents({"played_at": {"$gte": since_24h}}),
                db.search_history.count_documents({"searched_at": {"$gte": since_24h}}),
                db.link_history.count_documents({"extracted_at": {"$gte": since_24h}}),
                db.playlists.count_documents({}),
                db.liked_songs.count_documents({}),
            )

            dau_ids = await db.daily_tracking.distinct("user_id", {"date": {"$in": [today_str, yesterday_str]}})
            wau_ids = await db.daily_tracking.distinct("user_id", {"date": {"$gte": week_str}})
            mau_ids = await db.daily_tracking.distinct("user_id", {"date": {"$gte": month_str}})
            summary["dau_24h"] = len(dau_ids)
            summary["wau_7d"] = len(wau_ids)
            summary["mau_30d"] = len(mau_ids)
        except Exception as e:
            logger.debug(f"DB quick summary note: {e}")

        return summary

    def get_live_activity(self, filter_mode: str = "all", limit: int = 100) -> Dict[str, Any]:
        now_epoch = int(time.time())
        cutoff_15m = now_epoch - 900

        with self._lock:
            reqs = list(self._recent_requests)
            events = list(self._live_events)
            active_actors = [
                {
                    "actor_key": a["actor_key"],
                    "label": a["label"],
                    "is_authenticated": a["is_authenticated"],
                    "user_id": a["user_id"],
                    "platform": a["platform"],
                    "last_route": a["last_route"],
                    "last_feature": a["last_feature"],
                    "requests": a["requests"],
                    "errors": a["errors"],
                    "session_count": a["session_count"],
                    "idle_seconds": max(0, now_epoch - a["last_seen_ts"]),
                    "last_seen": a["last_seen"].isoformat(),
                    "top_features": [k for k, _ in a["features_used"].most_common(3)],
                }
                for a in self._actors.values()
                if a["last_seen_ts"] >= cutoff_15m
            ]

        if filter_mode == "errors":
            reqs = [r for r in reqs if r["is_error"]]
        elif filter_mode == "slow":
            reqs = [r for r in reqs if r["is_slow"]]
        elif filter_mode == "streams":
            reqs = [r for r in reqs if r["feature"] == "playback_stream"]
        elif filter_mode == "search":
            reqs = [r for r in reqs if r["feature"] == "search_discovery"]
        elif filter_mode == "auth":
            reqs = [r for r in reqs if r["feature"] == "auth_profile"]
        elif filter_mode == "features":
            reqs = [r for r in reqs if r["feature"] in ("siug_karaoke", "extract_song", "pair_listening", "lyrics_sync", "playlists", "playlist_import")]

        active_actors.sort(key=lambda x: x["idle_seconds"])
        return {
            "requests": reqs[:limit],
            "events": events[:60],
            "active_actors": active_actors[:50],
            "ws": self._get_live_ws_stats(),
        }

    async def get_users_analytics(self, window: str = "24h") -> Dict[str, Any]:
        db_summary = await self._query_db_quick_summary()
        db = database.db
        now = datetime.now(timezone.utc)
        now_epoch = int(time.time())
        cutoff_15m = now_epoch - 900

        with self._lock:
            online_auth = [a for a in self._actors.values() if a["is_authenticated"] and a["last_seen_ts"] >= cutoff_15m]
            online_guests = [a for a in self._actors.values() if not a["is_authenticated"] and a["last_seen_ts"] >= cutoff_15m]

        top_listeners: List[Dict[str, Any]] = []
        recent_signups: List[Dict[str, Any]] = []
        language_breakdown: List[Dict[str, Any]] = []
        theme_split = {"light": 0, "dark": 0, "default": 0}
        font_adoption = {"custom_font_users": 0, "favorite_font_users": 0, "top_fonts": []}

        if db is not None:
            try:
                # Top listeners in last 7 days
                since_7d = now - timedelta(days=7)
                pipe_top = [
                    {"$match": {"played_at": {"$gte": since_7d}}},
                    {"$group": {"_id": "$user_id", "plays": {"$sum": 1}, "last_play": {"$max": "$played_at"}}},
                    {"$sort": {"plays": -1}},
                    {"$limit": 12},
                ]
                top_rows = await db.listening_history.aggregate(pipe_top).to_list(length=12)
                user_oids = [r["_id"] for r in top_rows if r.get("_id")]
                users_map = {}
                if user_oids:
                    u_docs = await db.users.find(
                        {"_id": {"$in": user_oids}},
                        {"username": 1, "display_name": 1, "created_at": 1, "liked_tracks": 1, "settings.theme": 1},
                    ).to_list(length=20)
                    for u in u_docs:
                        users_map[str(u["_id"])] = u

                for row in top_rows:
                    uid_str = str(row["_id"])
                    u = users_map.get(uid_str, {})
                    top_listeners.append({
                        "user_id": uid_str,
                        "username": u.get("username", f"user_{uid_str[:6]}"),
                        "display_name": u.get("display_name"),
                        "plays_7d": row["plays"],
                        "liked_count": len(u.get("liked_tracks", [])),
                        "theme": (u.get("settings") or {}).get("theme", "light"),
                        "last_play": row["last_play"].isoformat() if row.get("last_play") else None,
                    })

                # Recent signups
                signup_docs = await db.users.find(
                    {},
                    {"username": 1, "display_name": 1, "created_at": 1, "liked_tracks": 1, "pairs": 1, "settings": 1},
                ).sort("created_at", -1).limit(12).to_list(length=12)
                for u in signup_docs:
                    recent_signups.append({
                        "username": u.get("username"),
                        "display_name": u.get("display_name"),
                        "created_at": u["created_at"].isoformat() if u.get("created_at") else None,
                        "liked_count": len(u.get("liked_tracks", [])),
                        "pairs_count": len(u.get("pairs", [])),
                        "theme": (u.get("settings") or {}).get("theme", "light"),
                    })

                # Language popularity in listening_history (last 7d)
                lang_pipe = [
                    {"$match": {"played_at": {"$gte": since_7d}, "language": {"$ne": ""}}},
                    {"$group": {"_id": {"$toLower": "$language"}, "plays": {"$sum": 1}}},
                    {"$sort": {"plays": -1}},
                    {"$limit": 10},
                ]
                lang_rows = await db.listening_history.aggregate(lang_pipe).to_list(length=10)
                total_lang_plays = sum(r["plays"] for r in lang_rows) or 1
                language_breakdown = [
                    {
                        "language": (r["_id"] or "unknown").title(),
                        "plays": r["plays"],
                        "share_pct": round((r["plays"] / total_lang_plays) * 100.0, 1),
                    }
                    for r in lang_rows
                ]

                # User preference split (theme & lyrics fonts)
                all_settings = await db.users.find({}, {"settings": 1}).to_list(length=2000)
                font_counter: Counter = Counter()
                for u in all_settings:
                    s = u.get("settings") or {}
                    th = (s.get("theme") or "default").lower()
                    if th == "dark":
                        theme_split["dark"] += 1
                    elif th == "light":
                        theme_split["light"] += 1
                    else:
                        theme_split["default"] += 1
                    lf = s.get("lyrics_font")
                    if lf and lf != "default":
                        font_adoption["custom_font_users"] += 1
                        font_counter[lf] += 1
                    favs = s.get("lyrics_favorite_fonts") or []
                    if favs:
                        font_adoption["favorite_font_users"] += 1
                font_adoption["top_fonts"] = [{"font": f, "users": c} for f, c in font_counter.most_common(6)]
            except Exception as e:
                logger.debug(f"Users analytics DB query note: {e}")

        stickiness_pct = round((db_summary["dau_24h"] / max(1, db_summary["mau_30d"])) * 100.0, 1) if db_summary["mau_30d"] else 0.0

        return {
            "summary": {
                **db_summary,
                "online_auth_15m": len(online_auth),
                "online_guests_15m": len(online_guests),
                "dau_mau_stickiness_pct": stickiness_pct,
            },
            "online_users": [
                {
                    "username": a["username"] or a["label"],
                    "platform": a["platform"],
                    "last_route": a["last_route"],
                    "last_feature": a["last_feature"],
                    "requests": a["requests"],
                    "idle_seconds": max(0, now_epoch - a["last_seen_ts"]),
                }
                for a in sorted(online_auth, key=lambda x: x["last_seen_ts"], reverse=True)
            ],
            "top_listeners": top_listeners,
            "recent_signups": recent_signups,
            "language_breakdown": language_breakdown,
            "preferences": {
                "theme_split": theme_split,
                "font_adoption": font_adoption,
            },
        }

    async def get_feature_analytics(self, window: str = "24h") -> Dict[str, Any]:
        """Rank all Wave features & improvements by adoption, repeat-use stickiness, and user liking score."""
        db = database.db
        now = datetime.now(timezone.utc)
        hours = {"15m": 1, "1h": 1, "3h": 3, "24h": 24, "7d": 168}.get(window, 24)
        since_dt = now - timedelta(hours=hours)

        # Combine in-memory feature stats with persisted DB rollups & domain collections
        combined: Dict[str, Dict[str, Any]] = {}
        for fkey, meta in FEATURE_CATALOG.items():
            combined[fkey] = {
                "feature_key": fkey,
                "name": meta["name"],
                "category": meta["category"],
                "is_improvement": meta["is_improvement"],
                "events": 0,
                "success_events": 0,
                "fail_events": 0,
                "unique_users": 0,
                "repeat_users": 0,
                "repeat_rate_pct": 0.0,
                "success_rate_pct": 100.0,
                "liking_score": 0.0,
            }

        with self._lock:
            for fkey, fstat in self._feature_stats.items():
                if fkey not in combined:
                    continue
                c = combined[fkey]
                c["events"] += fstat["total"]
                c["success_events"] += fstat["success"]
                c["fail_events"] += fstat["fail"]
                uniq = len(fstat["actors"])
                rep = sum(1 for _, cnt in fstat["actor_counts"].items() if cnt >= 2)
                c["unique_users"] = max(c["unique_users"], uniq)
                c["repeat_users"] = max(c["repeat_users"], rep)

        total_registered = 1
        signal_breakdown: Dict[str, Any] = {}
        if db is not None:
            try:
                total_registered = max(1, await db.users.count_documents({}))

                # Aggregate persisted feature events in window
                pipe_feat = [
                    {"$match": {"ts": {"$gte": since_dt}}},
                    {
                        "$group": {
                            "_id": {"feature": "$feature", "actor": "$actor_key"},
                            "cnt": {"$sum": 1},
                        }
                    },
                    {
                        "$group": {
                            "_id": "$_id.feature",
                            "events": {"$sum": "$cnt"},
                            "unique_users": {"$sum": 1},
                            "repeat_users": {"$sum": {"$cond": [{"$gte": ["$cnt", 2]}, 1, 0]}},
                        }
                    },
                ]
                feat_rows = await db.ops_feature_events.aggregate(pipe_feat).to_list(length=50)
                for row in feat_rows:
                    fk = row.get("_id")
                    if fk in combined:
                        c = combined[fk]
                        c["events"] = max(c["events"], row["events"])
                        c["unique_users"] = max(c["unique_users"], row["unique_users"])
                        c["repeat_users"] = max(c["repeat_users"], row["repeat_users"])

                # Merge hourly request rollups so API-driven feature counts persist across restarts
                hourly_docs = await db.ops_telemetry_hourly.find(
                    {"hour_start": {"$gte": since_dt}},
                    {"features": 1},
                ).to_list(length=500)
                db_feat_totals: Counter = Counter()
                for hd in hourly_docs:
                    for fk, cnt in (hd.get("features") or {}).items():
                        db_feat_totals[fk] += int(cnt or 0)
                for fk, cnt in db_feat_totals.items():
                    if fk in combined:
                        combined[fk]["events"] = max(combined[fk]["events"], cnt)

                # Ground-truth adoption from product collections
                (
                    users_with_dark,
                    users_with_fonts,
                    users_with_pairs,
                    total_playlists,
                    total_providers,
                    total_extractions,
                    total_plays,
                    total_likes,
                ) = await asyncio.gather(
                    db.users.count_documents({"settings.theme": "dark"}),
                    db.users.count_documents({"$or": [
                        {"settings.lyrics_font": {"$nin": ["", "default", None]}},
                        {"settings.lyrics_favorite_fonts.0": {"$exists": True}},
                    ]}),
                    db.users.count_documents({"pairs.0": {"$exists": True}}),
                    db.playlists.count_documents({}),
                    db.media_providers.count_documents({}),
                    db.link_history.count_documents({}),
                    db.listening_history.count_documents({"played_at": {"$gte": since_dt}}),
                    db.liked_songs.count_documents({}),
                )

                # Enrich adoption signals from DB
                combined["theme_personalization"]["unique_users"] = max(
                    combined["theme_personalization"]["unique_users"], users_with_dark
                )
                combined["lyrics_fonts"]["unique_users"] = max(
                    combined["lyrics_fonts"]["unique_users"], users_with_fonts
                )
                combined["pair_listening"]["unique_users"] = max(
                    combined["pair_listening"]["unique_users"], users_with_pairs
                )
                combined["playlists"]["events"] = max(combined["playlists"]["events"], total_playlists)
                combined["extract_song"]["events"] = max(combined["extract_song"]["events"], total_extractions)
                combined["playback_stream"]["events"] = max(combined["playback_stream"]["events"], total_plays)
                combined["library_history"]["events"] = max(combined["library_history"]["events"], total_likes)
                combined["lossless_providers"]["unique_users"] = max(
                    combined["lossless_providers"]["unique_users"], total_providers
                )

                signal_breakdown = {
                    "dark_mode_users": users_with_dark,
                    "custom_lyrics_font_users": users_with_fonts,
                    "paired_users": users_with_pairs,
                    "lossless_servers_connected": total_providers,
                    "playlists_created": total_playlists,
                    "total_extractions": total_extractions,
                }
            except Exception as e:
                logger.debug(f"Feature analytics DB note: {e}")

        with self._lock:
            client_sig = dict(self._client_signals)

        signal_breakdown.update({
            "ytbridge_fallbacks": client_sig.get("ytbridge_fallback", 0),
            "proxy_stream_ok": client_sig.get("stream_proxy_ok", 0),
            "client_playback_errors": client_sig.get("playback_error", 0),
            "siug_toggles": client_sig.get("siug_toggle", 0),
            "siug_completions": client_sig.get("siug_complete", 0),
            "dsp_eq_toggles": client_sig.get("dsp_eq_toggle", 0),
            "local_imports": client_sig.get("local_import", 0),
        })

        max_events = max((c["events"] for c in combined.values()), default=1) or 1
        items = []
        for c in combined.values():
            ev = c["events"]
            succ = c["success_events"]
            fail = c["fail_events"]
            if ev > 0 and (succ + fail) > 0:
                c["success_rate_pct"] = round((succ / (succ + fail)) * 100.0, 1)
            uniq = c["unique_users"]
            rep = c["repeat_users"]
            c["repeat_rate_pct"] = round((rep / uniq) * 100.0, 1) if uniq > 0 else 0.0

            # Composite Liking Score (0-100):
            # 40% relative usage volume + 35% repeat-use stickiness + 15% user adoption + 10% reliability
            vol_score = min(1.0, ev / max_events) * 40.0
            rep_score = (c["repeat_rate_pct"] / 100.0) * 35.0
            adopt_score = min(1.0, uniq / max(1, total_registered)) * 15.0
            rel_score = (c["success_rate_pct"] / 100.0) * 10.0 if ev > 0 else 0.0
            c["liking_score"] = round(vol_score + rep_score + adopt_score + rel_score, 1) if (ev > 0 or uniq > 0) else 0.0
            items.append(c)

        items.sort(key=lambda x: (x["liking_score"], x["events"], x["unique_users"]), reverse=True)
        improvements_only = [i for i in items if i["is_improvement"]]
        top_liked = improvements_only[0]["name"] if improvements_only and improvements_only[0]["liking_score"] > 0 else (items[0]["name"] if items else "N/A")

        return {
            "window": window,
            "top_liked_feature": top_liked,
            "features": items,
            "improvements_ranked": improvements_only,
            "signal_breakdown": signal_breakdown,
        }

    def _analyze_falling_points(
        self,
        snap: Dict[str, Any],
        sys_metrics: Dict[str, Any],
        loop_lag_ms: float,
        db_status: str,
        db_ping_ms: float,
        caches: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Identify active falling points, failing endpoints, SLA violations, and bottlenecks."""
        falling_points: List[Dict[str, Any]] = []

        # 1. Database connectivity / latency
        if db_status != "connected":
            falling_points.append({
                "id": "DB-DOWN",
                "severity": "critical",
                "area": "Database",
                "title": f"MongoDB is {db_status}",
                "impact": "Auth, playlists, history, and persistent caches are unavailable.",
                "action": "Check MONGODB_URI, Atlas IP allowlist, and network TLS connectivity.",
                "metric": db_status,
            })
        elif db_ping_ms > 150.0:
            falling_points.append({
                "id": "DB-SLOW",
                "severity": "warning",
                "area": "Database",
                "title": f"Elevated MongoDB ping latency ({db_ping_ms}ms)",
                "impact": "Slows authenticated endpoints and cold cache lookups.",
                "action": "Check MongoDB Atlas cluster tier/region proximity and connection pool.",
                "metric": f"{db_ping_ms}ms",
            })

        # 2. Stream Proxy Degradation
        if sys_metrics["proxy_degraded"]:
            falling_points.append({
                "id": "STREAM-PROXY-DEGRADED",
                "severity": "critical",
                "area": "Audio Proxy",
                "title": f"Upstream YouTube stream proxy degraded ({sys_metrics['proxy_failure_count']} recent failures)",
                "impact": "Users may hit 502/403 stalls and fall back to client YTBridge.",
                "action": "Inspect YOUTUBE_COOKIES_FILE / IP throttling and check yt-dlp extraction logs.",
                "metric": f"{sys_metrics['proxy_failure_count']} fails",
            })

        # 3. Client-side YTBridge fallback vs proxy ratio
        ytb = snap["client_signals"].get("ytbridge_fallback", 0)
        p_ok = snap["client_signals"].get("stream_proxy_ok", 0)
        p_err = snap["client_signals"].get("playback_error", 0)
        if ytb >= 3 and ytb > p_ok:
            falling_points.append({
                "id": "CLIENT-YTBRIDGE-HIGH",
                "severity": "warning",
                "area": "Playback",
                "title": f"High client YTBridge fallback rate ({ytb} fallbacks vs {p_ok} proxy plays)",
                "impact": "Indicates server proxy streams are timing out or blocked for clients.",
                "action": "Audit /api/stream/{video_id} 403/502 errors and prewarm hit rates.",
                "metric": f"{ytb} fallbacks",
            })
        if p_err >= 3:
            falling_points.append({
                "id": "CLIENT-PLAYBACK-ERRORS",
                "severity": "warning",
                "area": "Playback",
                "title": f"{p_err} client playback errors reported",
                "impact": "Listeners experienced stalled or failed audio playback.",
                "action": "Check Live Activity stream filter for playback_error details.",
                "metric": f"{p_err} errors",
            })

        # 4. Endpoint Error Hotspots & SLA breaches
        slow_endpoints = []
        failing_endpoints = []
        for r in snap["top_routes"]:
            total_err = r["err_4xx"] + r["err_5xx"]
            if r["err_5xx"] > 0 or (r["count"] >= 5 and r["error_rate_pct"] >= 10.0):
                failing_endpoints.append(r)
                sev = "critical" if r["err_5xx"] > 0 else "warning"
                falling_points.append({
                    "id": f"ROUTE-ERR:{r['route']}",
                    "severity": sev,
                    "area": "API Endpoint",
                    "title": f"Failing endpoint: {r['method']} {r['route']} ({r['error_rate_pct']}% err)",
                    "impact": f"{r['err_5xx']} server errors (5xx), {r['err_4xx']} client errors (4xx) across {r['count']} calls.",
                    "action": f"Last error: {r['last_error'] or 'Inspect error trace table below.'}",
                    "metric": f"{r['err_5xx']}x 5xx / {r['err_4xx']}x 4xx",
                })

            sla = ROUTE_SLA_MS.get(r["route"], 1000.0)
            if r["count"] >= 3 and r["p95_ms"] > sla:
                slow_endpoints.append({**r, "sla_ms": sla})
                falling_points.append({
                    "id": f"ROUTE-SLA:{r['route']}",
                    "severity": "warning",
                    "area": "Latency SLA",
                    "title": f"Slow endpoint: {r['method']} {r['route']} p95={r['p95_ms']}ms (SLA {sla}ms)",
                    "impact": f"{r['slow_count']} slow calls (> {SLOW_REQUEST_THRESHOLD_MS}ms); max={r['max_ms']}ms.",
                    "action": "Verify L1/L2 cache hit rate and avoid blocking calls on event loop.",
                    "metric": f"p95 {r['p95_ms']}ms",
                })

        # 5. Event loop lag & RAM saturation
        if loop_lag_ms >= 35.0:
            falling_points.append({
                "id": "EVENT-LOOP-LAG",
                "severity": "critical" if loop_lag_ms >= 100.0 else "warning",
                "area": "Runtime",
                "title": f"Asyncio event loop lag detected ({loop_lag_ms}ms)",
                "impact": "Blocks concurrent streaming, WebSockets, and API responsiveness.",
                "action": "Check for synchronous CPU/IO calls running outside asyncio.to_thread.",
                "metric": f"{loop_lag_ms}ms",
            })

        if sys_metrics["system_memory_percent"] >= 88.0:
            falling_points.append({
                "id": "HIGH-MEMORY",
                "severity": "critical" if sys_metrics["system_memory_percent"] >= 94.0 else "warning",
                "area": "Infrastructure",
                "title": f"High host memory pressure ({sys_metrics['system_memory_percent']}%)",
                "impact": "Risk of OOM kill on 512MB cloud containers during Siug/yt-dlp bursts.",
                "action": "Verify SIUG_ENGINE=spectral on low-RAM hosts and monitor RSS.",
                "metric": f"{sys_metrics['rss_mb']} MB RSS",
            })

        # 6. Cache pressure
        for c in caches:
            if c["fill_pct"] >= 92.0 and c["maxsize"] >= 50:
                falling_points.append({
                    "id": f"CACHE-FULL:{c['name']}",
                    "severity": "info",
                    "area": "Cache",
                    "title": f"Cache {c['name']} near capacity ({c['fill_pct']}%)",
                    "impact": "Frequent LRU eviction may increase upstream API/DB load.",
                    "action": "Consider tuning maxsize if traffic continues to grow.",
                    "metric": f"{c['size']}/{c['maxsize']}",
                })

        sev_rank = {"critical": 0, "warning": 1, "info": 2}
        falling_points.sort(key=lambda x: sev_rank.get(x["severity"], 3))

        return {
            "falling_points": falling_points,
            "failing_endpoints": sorted(failing_endpoints, key=lambda x: (x["err_5xx"], x["error_rate_pct"]), reverse=True),
            "slow_endpoints": sorted(slow_endpoints, key=lambda x: x["p95_ms"], reverse=True),
        }

    def _build_keypoints(
        self,
        snap: Dict[str, Any],
        sys_metrics: Dict[str, Any],
        db_summary: Dict[str, Any],
        features_data: Dict[str, Any],
        falling: Dict[str, Any],
    ) -> List[Dict[str, str]]:
        """Generate executive & engineering keypoints to notice from live + historical data."""
        points: List[Dict[str, str]] = []

        # 1. Reliability summary
        if not falling["falling_points"]:
            points.append({
                "type": "positive",
                "title": "Zero active falling points",
                "detail": f"All API routes within SLA (p95={snap['p95_ms']}ms, 5xx={snap['error_rate_5xx_pct']}%) and MongoDB healthy.",
            })
        else:
            crit = sum(1 for f in falling["falling_points"] if f["severity"] == "critical")
            warn = sum(1 for f in falling["falling_points"] if f["severity"] == "warning")
            points.append({
                "type": "critical" if crit else "warning",
                "title": f"{crit} critical & {warn} warning falling point(s) active",
                "detail": falling["falling_points"][0]["title"],
            })

        # 2. Top liked improvement
        improvements = features_data.get("improvements_ranked") or []
        active_imps = [i for i in improvements if i["events"] > 0 or i["unique_users"] > 0]
        if active_imps:
            top = active_imps[0]
            points.append({
                "type": "opportunity",
                "title": f"Most liked improvement: {top['name']}",
                "detail": f"Liking score {top['liking_score']}/100 ({top['events']} uses, {top['unique_users']} users, {top['repeat_rate_pct']}% repeat rate).",
            })

        # 3. Platform audience split
        plats = snap.get("platforms") or {}
        total_p = sum(plats.values()) or 0
        if total_p > 0:
            mobile_cnt = plats.get("mobile_web", 0) + plats.get("ios_native", 0)
            mob_pct = round((mobile_cnt / total_p) * 100.0, 1)
            points.append({
                "type": "info",
                "title": f"Mobile traffic share is {mob_pct}% ({mobile_cnt}/{total_p} API calls)",
                "detail": "Prioritize mobile Safari touch ergonomics, lock-screen continuity, and fast stream prewarming." if mob_pct >= 40 else "Desktop Web is currently the primary client surface.",
            })

        # 4. User growth & stickiness
        if db_summary["total_users"] > 0:
            points.append({
                "type": "info",
                "title": f"{db_summary['dau_24h']} DAU / {db_summary['total_users']} total users ({db_summary['new_users_7d']} new in 7d)",
                "detail": f"{db_summary['plays_24h']} tracks played and {db_summary['searches_24h']} searches in the last 24h.",
            })

        # 5. Siug / Extraction diagnostics
        if sys_metrics["siug_cache_mb"] > 1200:
            points.append({
                "type": "warning",
                "title": f"Siug stem cache approaching 1.5 GB cap ({sys_metrics['siug_cache_mb']} MB)",
                "detail": "LRU eviction will prune older stems automatically on next separation.",
            })

        return points

    async def get_falling_points_report(self, window: str = "24h") -> Dict[str, Any]:
        minutes = min(self._window_minutes(window), 180)
        snap = self._snapshot_window_metrics(minutes=minutes)
        sys_metrics = self._collect_system_metrics_sync()
        loop_lag_ms = await self.measure_event_loop_lag_ms()
        db_status, db_ping_ms = await self._db_ping_ms()
        caches = self._collect_cache_stats()
        falling = self._analyze_falling_points(snap, sys_metrics, loop_lag_ms, db_status, db_ping_ms, caches)

        # Persisted historical errors from MongoDB
        db_errors: List[Dict[str, Any]] = []
        db = database.db
        if db is not None:
            try:
                hours = {"15m": 1, "1h": 1, "3h": 3, "24h": 24, "7d": 168}.get(window, 24)
                since = datetime.now(timezone.utc) - timedelta(hours=hours)
                docs = await db.ops_error_events.find({"ts": {"$gte": since}}).sort("ts", -1).limit(80).to_list(length=80)
                for d in docs:
                    db_errors.append({
                        "ts": d["ts"].isoformat() if d.get("ts") else None,
                        "method": d.get("method"),
                        "route": d.get("route"),
                        "status": d.get("status"),
                        "severity": d.get("severity"),
                        "message": d.get("message"),
                        "duration_ms": d.get("duration_ms"),
                        "platform": d.get("platform"),
                    })
            except Exception as e:
                logger.debug(f"DB errors query note: {e}")

        return {
            "window": window,
            "falling_points": falling["falling_points"],
            "failing_endpoints": falling["failing_endpoints"],
            "slow_endpoints": falling["slow_endpoints"],
            "error_signatures": snap["error_signatures"],
            "recent_db_errors": db_errors,
            "all_routes": snap["top_routes"],
        }

    async def get_system_internals(self) -> Dict[str, Any]:
        sys_metrics = self._collect_system_metrics_sync()
        loop_lag_ms = await self.measure_event_loop_lag_ms()
        db_status, db_ping_ms = await self._db_ping_ms()
        caches = self._collect_cache_stats()
        ws = self._get_live_ws_stats()

        collections: List[Dict[str, Any]] = []
        audit_logs: List[Dict[str, Any]] = []
        db = database.db
        if db is not None:
            coll_names = [
                "users", "playlists", "listening_history", "liked_songs",
                "daily_tracking", "link_history", "search_history", "media_providers",
                "stream_cache", "song_cache", "lyrics_cache", "artist_image_cache",
                "ops_telemetry_hourly", "ops_error_events", "ops_feature_events", "ops_audit_logs",
            ]
            for cname in coll_names:
                try:
                    cnt = await db[cname].estimated_document_count()
                    collections.append({"name": cname, "documents": cnt})
                except Exception:
                    pass
            try:
                logs = await db.ops_audit_logs.find({}).sort("ts", -1).limit(30).to_list(length=30)
                for l in logs:
                    audit_logs.append({
                        "ts": l["ts"].isoformat() if l.get("ts") else None,
                        "action": l.get("action"),
                        "actor": l.get("actor"),
                        "ip": l.get("ip"),
                        "success": l.get("success", True),
                        "detail": l.get("detail", ""),
                    })
            except Exception:
                pass

        return {
            "infrastructure": {
                **sys_metrics,
                "event_loop_lag_ms": loop_lag_ms,
                "db_status": db_status,
                "db_ping_ms": db_ping_ms,
                **ws,
            },
            "caches": caches,
            "collections": collections,
            "audit_logs": audit_logs,
        }

    async def log_admin_audit(self, action: str, actor: str, ip: str, success: bool, detail: str = "") -> None:
        self.record_domain_event(
            kind="auth" if success else "warn",
            title=f"Ops Admin: {action}",
            detail=f"{detail} (ip={ip})",
            actor=actor,
        )
        db = database.db
        if db is not None:
            try:
                await db.ops_audit_logs.insert_one({
                    "ts": datetime.now(timezone.utc),
                    "action": action,
                    "actor": actor,
                    "ip": ip,
                    "success": success,
                    "detail": detail[:240],
                })
            except Exception as e:
                logger.debug(f"Admin audit log write note: {e}")


telemetry = TelemetryEngine()
