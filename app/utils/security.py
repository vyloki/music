"""
Wave - Security Utilities
Password hashing (bcrypt), JWT token creation/validation, and auth dependencies.
"""

import asyncio
from collections import OrderedDict, deque
import hashlib
import ipaddress
import re
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse
from jose import JWTError, jwt
import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from app.config import settings
from app.database import get_db
from app.utils.cache import revoked_jti_cache, user_l1_cache
from app.utils.db import to_object_id
from bson import ObjectId
import logging

logger = logging.getLogger(__name__)

ACCESS_COOKIE_NAME = "wave_access_cookie"
REFRESH_COOKIE_NAME = "wave_refresh_cookie"
ADMIN_ACCESS_COOKIE_NAME = "wave_ops_cookie"


# --- Sliding-Window Rate Limiter ---

class SlidingWindowRateLimiter:
    """Thread-safe bounded sliding-window rate limiter."""

    def __init__(self, max_buckets: int = 10000):
        self._max_buckets = max_buckets
        self._buckets: OrderedDict[str, deque] = OrderedDict()
        self._lock = threading.RLock()

    def allow(self, key: str, limit: int, window_seconds: float) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            else:
                self._buckets.move_to_end(key)

            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= limit:
                retry_after = max(1, int(dq[0] + window_seconds - now) + 1)
                return False, retry_after

            dq.append(now)
            while len(self._buckets) > self._max_buckets:
                self._buckets.popitem(last=False)
            return True, 0

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()


def get_client_ip(request: Optional[Request]) -> str:
    """Extract client IP safely (first X-Forwarded-For hop if present, else request.client.host)."""
    if request is None:
        return "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def enforce_rate_limit(
    bucket: str,
    key: str,
    limit: int,
    window_seconds: float,
    detail: str = "Too many requests. Please wait and try again.",
) -> None:
    """Enforce sliding-window rate limit and raise HTTP 429 on breach."""
    allowed, retry_after = rate_limiter.allow(f"{bucket}:{key}", limit, window_seconds)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            headers={"Retry-After": str(retry_after)},
        )

# --- Password Hashing (Direct native bcrypt for Python 3.13 compatibility) ---

def _hash_worker(password: str) -> str:
    """Worker function for bcrypt hashing with rounds=11."""
    pwd_bytes = password.encode("utf-8")
    if len(pwd_bytes) > 72:
        raise ValueError("Password cannot exceed 72 bytes")
    salt = bcrypt.gensalt(rounds=11)
    return bcrypt.hashpw(pwd_bytes, salt).decode("utf-8")


def _verify_worker(plain_password: str, hashed_password: str) -> bool:
    """Worker function for bcrypt verification."""
    try:
        pwd_bytes = plain_password.encode("utf-8")
        if len(pwd_bytes) > 72:
            return False
        return bcrypt.checkpw(pwd_bytes, hashed_password.encode("utf-8"))
    except Exception:
        return False


def hash_password(password: str) -> str:
    """Hash a password using bcrypt (synchronous)."""
    return _hash_worker(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a bcrypt hash (synchronous)."""
    return _verify_worker(plain_password, hashed_password)


async def hash_password_async(password: str) -> str:
    """Hash a password asynchronously using asyncio.to_thread to avoid blocking the event loop."""
    return await asyncio.to_thread(_hash_worker, password)


async def verify_password_async(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password asynchronously using asyncio.to_thread."""
    return await asyncio.to_thread(_verify_worker, plain_password, hashed_password)


# --- JWT Token Management ---

def create_access_token(
    user_id: str,
    username: str,
    expires_delta: Optional[timedelta] = None,
    session_id: Optional[str] = None,
    token_version: int = 0,
) -> str:
    """Create a JWT access token."""
    expire = datetime.now(timezone.utc) + (
        expires_delta
        or timedelta(minutes=settings.jwt_access_token_expire_minutes)
    )
    payload = {
        "sub": user_id,
        "username": username,
        "type": "access",
        "jti": uuid.uuid4().hex,
        "tv": int(token_version or 0),
        "exp": expire,
        "iat": datetime.now(timezone.utc),
    }
    if session_id:
        payload["sid"] = session_id
    return jwt.encode(
        payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm
    )


def create_refresh_token(
    user_id: str,
    expires_delta: Optional[timedelta] = None,
    session_id: Optional[str] = None,
    token_version: int = 0,
    jti: Optional[str] = None,
) -> str:
    """Create a JWT refresh token (longer lived)."""
    expire = datetime.now(timezone.utc) + (
        expires_delta
        or timedelta(days=settings.jwt_refresh_token_expire_days)
    )
    payload = {
        "sub": user_id,
        "type": "refresh",
        "jti": jti or uuid.uuid4().hex,
        "tv": int(token_version or 0),
        "exp": expire,
        "iat": datetime.now(timezone.utc),
    }
    if session_id:
        payload["sid"] = session_id
    return jwt.encode(
        payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm
    )


def create_admin_access_token(
    admin_username: str,
    expires_delta: Optional[timedelta] = None,
) -> str:
    """Create a domain-separated JWT access token strictly for the single backend ops admin."""
    expire = datetime.now(timezone.utc) + (
        expires_delta
        or timedelta(minutes=settings.admin_session_expire_minutes)
    )
    payload = {
        "sub": "ops_admin",
        "username": admin_username,
        "role": "ops_admin",
        "type": "admin_access",
        "aud": "wave_ops",
        "jti": uuid.uuid4().hex,
        "exp": expire,
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(
        payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )


def decode_admin_token(token: str) -> dict:
    """Decode and validate an ops-admin JWT token."""
    try:
        return jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            audience="wave_ops",
        )
    except JWTError as e:
        logger.warning(f"Admin JWT decode error: {e}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired admin session",
            headers={"WWW-Authenticate": "Bearer"},
        )


def decode_token(token: str) -> dict:
    """Decode and validate a JWT token. Raises HTTPException on failure."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm]
        )
        return payload
    except JWTError as e:
        logger.warning(f"JWT decode error: {e}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _token_revocation_key(payload: Optional[dict], token: str) -> str:
    jti = payload.get("jti") if isinstance(payload, dict) else None
    if jti:
        return f"jti:{jti}"
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return f"tok:{digest}"


def invalidate_user_cache(user_id: Optional[str]) -> None:
    """Evict a cached user document from L1 RAM immediately on mutations."""
    if user_id:
        user_l1_cache.delete(f"user:{user_id}")


async def revoke_token(token: str, payload: Optional[dict] = None, db=None) -> None:
    """Revoke an access or refresh JWT in both L1 cache and MongoDB (when available)."""
    if not token:
        return
    if payload is None:
        try:
            payload = jwt.decode(
                token,
                settings.jwt_secret_key,
                algorithms=[settings.jwt_algorithm],
                options={"verify_exp": False},
            )
        except Exception:
            payload = {}

    ttl = 86400.0
    exp = payload.get("exp") if isinstance(payload, dict) else None
    if isinstance(exp, (int, float)):
        ttl = max(60.0, float(exp) - datetime.now(timezone.utc).timestamp() + 60.0)
    elif isinstance(payload, dict) and payload.get("type") == "refresh":
        ttl = float(settings.jwt_refresh_token_expire_days * 86400)

    cache_key = _token_revocation_key(payload, token)
    revoked_jti_cache.set(cache_key, True, ttl=ttl)
    jti = payload.get("jti") if isinstance(payload, dict) else None
    if jti:
        revoked_jti_cache.delete(f"tok_ok:jti:{jti}")
        tok_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        revoked_jti_cache.set(f"tok:{tok_digest}", True, ttl=ttl)
        revoked_jti_cache.delete(f"tok_ok:tok:{tok_digest}")
    else:
        revoked_jti_cache.delete(f"tok_ok:{cache_key}")
    if isinstance(payload, dict) and payload.get("sub"):
        invalidate_user_cache(str(payload.get("sub")))

    revoked_col = getattr(db, "revoked_tokens", None) if db is not None else None
    if revoked_col is not None:
        try:
            await revoked_col.update_one(
                {"token": token},
                {
                    "$set": {
                        "token": token,
                        "jti": payload.get("jti") if isinstance(payload, dict) else None,
                        "token_type": payload.get("type") if isinstance(payload, dict) else None,
                        "user_id": payload.get("sub") if isinstance(payload, dict) else None,
                        "revoked_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )
        except Exception as e:
            logger.debug(f"Revoke token DB note: {e}")


def mark_session_revoked_cache(session_id: Optional[str], ttl: float = 86400.0 * 30) -> None:
    """Mark a session ID as revoked in L1 cache for fast rejection across requests."""
    if session_id:
        revoked_jti_cache.delete(f"sid_ok:{session_id}")
        revoked_jti_cache.set(f"sid_revoked:{session_id}", True, ttl=max(60.0, float(ttl)))


async def is_session_revoked(session_id: Optional[str], db=None) -> bool:
    """Return True if a per-device session ID has been revoked."""
    if not session_id:
        return False
    if revoked_jti_cache.get(f"sid_revoked:{session_id}"):
        return True
    if revoked_jti_cache.get(f"sid_ok:{session_id}"):
        return False
    sessions_col = getattr(db, "user_sessions", None) if db is not None else None
    if sessions_col is not None:
        try:
            doc = await sessions_col.find_one({"_id": session_id}, {"revoked_at": 1})
            if doc and doc.get("revoked_at") is not None:
                mark_session_revoked_cache(session_id)
                return True
            ok_ttl = max(5.0, float(getattr(settings, "auth_user_cache_ttl_seconds", 45.0)))
            revoked_jti_cache.set(f"sid_ok:{session_id}", True, ttl=ok_ttl)
        except Exception as e:
            logger.debug(f"Session revocation check DB note: {e}")
    return False


async def is_token_revoked(payload: Optional[dict], token: str, db=None) -> bool:
    """Return True if a JWT has been revoked by jti or raw token."""
    if not token:
        return False
    jti = payload.get("jti") if isinstance(payload, dict) else None
    if jti and revoked_jti_cache.get(f"jti:{jti}"):
        return True
    tok_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if revoked_jti_cache.get(f"tok:{tok_digest}"):
        return True
    ok_key = f"tok_ok:jti:{jti}" if jti else f"tok_ok:tok:{tok_digest}"
    if revoked_jti_cache.get(ok_key):
        return False

    revoked_col = getattr(db, "revoked_tokens", None) if db is not None else None
    if revoked_col is not None:
        try:
            clauses = [{"token": token}]
            if jti:
                clauses.append({"jti": jti})
            found = await revoked_col.find_one({"$or": clauses}, {"_id": 1})
            if found:
                revoked_jti_cache.set(_token_revocation_key(payload, token), True)
                return True
            ok_ttl = max(5.0, float(getattr(settings, "auth_user_cache_ttl_seconds", 45.0)))
            revoked_jti_cache.set(ok_key, True, ttl=ok_ttl)
        except Exception as e:
            logger.debug(f"Revocation check DB note: {e}")
    return False


# --- Auth Dependency (Route Protection) ---

security_scheme = HTTPBearer(auto_error=False)


def _extract_request_access_token(
    request: Optional[Request],
    credentials: Optional[HTTPAuthorizationCredentials],
) -> Optional[str]:
    if credentials is not None and credentials.credentials:
        return credentials.credentials
    if request is not None:
        cookie_tok = request.cookies.get(ACCESS_COOKIE_NAME)
        if cookie_tok:
            return cookie_tok.strip()
    return None


async def get_current_user(
    request: Request = None,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(
        security_scheme
    ),
    db=Depends(get_db)
) -> dict:
    """
    FastAPI dependency to extract and validate the current user from JWT (Bearer header or HttpOnly cookie).
    Use this on any route that requires authentication.
    """
    token = _extract_request_access_token(request, credentials)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_token(token)

    # Verify this is an access token (not a refresh token)
    if payload.get("type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
        )

    if await is_token_revoked(payload, token, db=db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    session_id = payload.get("sid")
    if session_id and await is_session_revoked(session_id, db=db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = payload.get("sub")
    if not user_id or not ObjectId.is_valid(user_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )

    # Fetch user from short-lived L1 cache first, falling back to MongoDB
    user_cache_key = f"user:{user_id}"
    cached_user = user_l1_cache.get(user_cache_key)
    if isinstance(cached_user, dict):
        user = dict(cached_user)
    else:
        user = await db.users.find_one({"_id": ObjectId(user_id)}, {"password_hash": 0})
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found",
            )
        user["_id"] = str(user["_id"])
        cache_ttl = max(5.0, float(getattr(settings, "auth_user_cache_ttl_seconds", 45.0)))
        user_l1_cache.set(user_cache_key, dict(user), ttl=cache_ttl)

    if "tv" in payload:
        expected_tv = int(user.get("token_version") or 0)
        if int(payload.get("tv") or 0) != expected_tv:
            invalidate_user_cache(user_id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session invalidated; please sign in again",
                headers={"WWW-Authenticate": "Bearer"},
            )

    user["_id"] = str(user["_id"])
    if session_id:
        user["_session_id"] = session_id
    if request is not None:
        try:
            request.state.telemetry_user_id = user["_id"]
            request.state.telemetry_username = user.get("username")
        except Exception:
            pass
    return user


def _extract_admin_access_token(
    request: Optional[Request],
    credentials: Optional[HTTPAuthorizationCredentials],
) -> Optional[str]:
    if credentials is not None and credentials.credentials:
        return credentials.credentials
    if request is not None:
        cookie_tok = request.cookies.get(ADMIN_ACCESS_COOKIE_NAME)
        if cookie_tok:
            return cookie_tok.strip()
    return None


async def get_current_admin(
    request: Request = None,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
    db=Depends(get_db),
) -> dict:
    """
    Strictly authenticate the single configured backend ops admin.
    Rejects regular user tokens, unconfigured admin environments, and revoked tokens.
    """
    configured_user = (settings.admin_username or "").strip()
    configured_hash = (settings.admin_password_hash or "").strip()
    if not configured_user or not configured_hash:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin monitoring credentials are not configured",
        )

    token = _extract_admin_access_token(request, credentials)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_admin_token(token)
    if (
        payload.get("type") != "admin_access"
        or payload.get("role") != "ops_admin"
        or payload.get("sub") != "ops_admin"
        or payload.get("username") != configured_user
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access denied",
        )

    if await is_token_revoked(payload, token, db=db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin session has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return {
        "username": configured_user,
        "role": "ops_admin",
        "jti": payload.get("jti"),
    }


def extract_telemetry_identity(request: Optional[Request]) -> tuple[Optional[str], Optional[str]]:
    """
    Best-effort lightweight user attribution for telemetry middleware without database queries.
    Returns (user_id, username) or (None, None).
    """
    if request is None:
        return None, None
    try:
        uid = getattr(request.state, "telemetry_user_id", None)
        uname = getattr(request.state, "telemetry_username", None)
        if uid:
            return str(uid), uname
        token = None
        auth_header = request.headers.get("authorization")
        if auth_header and auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
        if not token:
            token = request.cookies.get(ACCESS_COOKIE_NAME)
        if not token:
            return None, None
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"verify_exp": False},
        )
        if payload.get("type") == "access" and payload.get("sub"):
            return str(payload.get("sub")), payload.get("username")
    except Exception:
        pass
    return None, None


async def get_optional_user(
    request: Request = None,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(
        security_scheme
    ),
    db=Depends(get_db)
) -> Optional[dict]:
    """
    Optional auth dependency — returns user if authenticated, None otherwise.
    Use for routes that work with or without authentication.
    """
    token = _extract_request_access_token(request, credentials)
    if not token:
        return None

    try:
        return await get_current_user(request, credentials, db)
    except HTTPException:
        return None


async def get_optional_user_or_401(
    request: Request = None,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(
        security_scheme
    ),
    db=Depends(get_db)
) -> Optional[dict]:
    """
    Optional auth dependency that rejects invalid/expired tokens with 401
    while still allowing unauthenticated guest requests (no Authorization header or cookie).
    """
    token = _extract_request_access_token(request, credentials)
    if not token:
        return None

    return await get_current_user(request, credentials, db)


# --- Input & SSRF Validation Helpers ---

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
}


def validate_safe_id(value: str, label: str = "identifier") -> str:
    """Validate path/resource IDs against NoSQL operator injection and path traversal."""
    if not value or not isinstance(value, str) or not _SAFE_ID_RE.match(value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label} format",
        )
    return value


def _is_forbidden_ip(ip_obj) -> bool:
    """Return True if an IP address is private, loopback, link-local, multicast, or reserved."""
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_http_url(url: str) -> str:
    """Validate that a URL uses http(s) and does not resolve to localhost or private/metadata IPs."""
    if not url or not isinstance(url, str):
        raise ValueError("Invalid URL")

    candidate = url.strip()
    if len(candidate) > 2048:
        raise ValueError("URL exceeds maximum length")

    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only public http/https URLs are supported")

    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed")

    hostname = parsed.hostname.strip().lower().rstrip(".")
    if (
        hostname in _BLOCKED_HOSTNAMES
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise ValueError("Local or internal hostnames are not allowed")

    try:
        ip_literal = ipaddress.ip_address(hostname)
        if _is_forbidden_ip(ip_literal):
            raise ValueError("Private or loopback IP addresses are not allowed")
        return candidate
    except ValueError as exc:
        if "not allowed" in str(exc):
            raise

    try:
        addr_info = socket.getaddrinfo(hostname, None)
        for item in addr_info:
            ip_str = item[4][0].split("%")[0]
            ip_obj = ipaddress.ip_address(ip_str)
            if _is_forbidden_ip(ip_obj):
                raise ValueError("URL resolves to a private or internal IP address")
    except socket.gaierror:
        # Unresolvable hostnames cannot connect to internal networks; let upstream fetch handle gracefully
        pass

    return candidate
