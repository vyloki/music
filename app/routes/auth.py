"""
Wave - Authentication Routes
User registration, login, token refresh, and profile management.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status, Body
from fastapi.security import HTTPAuthorizationCredentials
from typing import Optional, Dict, Any
from app.database import get_db
from app.services.artwork_service import sanitize_artwork_url
from app.models.user import (
    UserRegister,
    UserLogin,
    UserProfileUpdate,
    UserResponse,
    TokenResponse,
    RefreshTokenRequest,
    MessageResponse,
    RegisterOtpVerifyRequest,
    RegisterOtpResponse,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    SessionInfo,
    SessionListResponse,
    RevokeSessionsResponse,
)
from app.utils.security import (
    ACCESS_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    hash_password,
    verify_password,
    hash_password_async,
    verify_password_async,
    create_access_token,
    create_refresh_token,
    decode_token,
    enforce_rate_limit,
    get_client_ip,
    get_current_user,
    invalidate_user_cache,
    is_session_revoked,
    is_token_revoked,
    mark_session_revoked_cache,
    revoke_token,
    security_scheme,
    validate_safe_id,
)
from app.services.youtube_service import get_video_info
from app.services.email_service import (
    EmailDeliveryError,
    mask_email,
    send_password_reset_otp_email,
    send_verification_otp_email,
)
from app.config import settings
from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from app.utils.db import to_object_id
from datetime import datetime, timedelta, timezone
import asyncio
import hashlib
import hmac
import logging
import secrets
import uuid

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


async def generate_unique_pair_code(db) -> str:
    """Generate a unique 6-digit numeric pair ID for a user account."""
    for _ in range(25):
        candidate = f"{secrets.randbelow(900000) + 100000}"
        if db is None:
            return candidate
        try:
            existing = await db.users.find_one({"pair_code": candidate}, {"_id": 1})
            if not existing:
                return candidate
        except Exception:
            return candidate
    return f"{secrets.randbelow(900000) + 100000}"


async def ensure_user_pair_code(db, user: dict) -> dict:
    """Lazily assign a unique 6-digit pair_code if an existing user lacks one."""
    if not user or user.get("pair_code"):
        return user
    if db is None:
        user["pair_code"] = f"{secrets.randbelow(900000) + 100000}"
        return user
    user_oid = to_object_id(str(user.get("_id")), "user_id")
    for _ in range(10):
        candidate = await generate_unique_pair_code(db)
        try:
            updated = await db.users.find_one_and_update(
                {"_id": user_oid, "$or": [{"pair_code": {"$exists": False}}, {"pair_code": None}, {"pair_code": ""}]},
                {"$set": {"pair_code": candidate}},
                return_document=ReturnDocument.AFTER,
            )
            if updated:
                updated["_id"] = str(updated["_id"])
                invalidate_user_cache(updated["_id"])
                return updated
            existing = await db.users.find_one({"_id": user_oid}, {"password_hash": 0})
            if existing and existing.get("pair_code"):
                existing["_id"] = str(existing["_id"])
                return existing
        except DuplicateKeyError:
            continue
        except Exception:
            return user
    return user


def user_to_response(user: dict) -> UserResponse:
    """Convert a MongoDB user document to a UserResponse model."""
    return UserResponse(
        id=str(user["_id"]),
        username=user["username"],
        email=user["email"],
        display_name=user.get("display_name"),
        avatar_url=user.get("avatar_url"),
        created_at=user.get("created_at"),
        pair_code=user.get("pair_code"),
        liked_tracks=user.get("liked_tracks", []),
        settings=user.get("settings", {
            "theme": "sand",
            "quality": "high",
            "language_preference": [],
            "lyrics_font": "default",
            "lyrics_favorite_fonts": [],
        }),
    )


def _is_https_request(request: Request) -> bool:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded_proto:
        return forwarded_proto == "https"
    return request.url.scheme == "https"


def _set_auth_cookies(response: Response, request: Request, access_token: str, refresh_token: str) -> None:
    is_secure = _is_https_request(request)
    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=access_token,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=settings.jwt_access_token_expire_minutes * 60,
        path="/",
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=settings.jwt_refresh_token_expire_days * 86400,
        path="/api/auth",
    )


def _clear_auth_cookies(response: Response, request: Request) -> None:
    is_secure = _is_https_request(request)
    response.delete_cookie(key=ACCESS_COOKIE_NAME, path="/", samesite="lax", secure=is_secure)
    response.delete_cookie(key=REFRESH_COOKIE_NAME, path="/api/auth", samesite="lax", secure=is_secure)


_OTP_MAX_ATTEMPTS = 5
_OTP_RESEND_COOLDOWN_SECONDS = 30
REFRESH_ROTATION_GRACE_SECONDS = 30.0


def _parse_device_name(user_agent: str, explicit_name: Optional[str] = None) -> str:
    """Derive a concise, human-readable device label from User-Agent."""
    if explicit_name and explicit_name.strip():
        return explicit_name.strip()[:80]
    ua = (user_agent or "").lower()
    os_name = "Device"
    if "iphone" in ua:
        os_name = "iPhone"
    elif "ipad" in ua:
        os_name = "iPad"
    elif "android" in ua:
        os_name = "Android"
    elif "macintosh" in ua or "mac os x" in ua:
        os_name = "macOS"
    elif "windows" in ua:
        os_name = "Windows"
    elif "linux" in ua:
        os_name = "Linux"

    browser = ""
    if "edg/" in ua or "edgios" in ua:
        browser = "Edge"
    elif "opr/" in ua or "opera" in ua:
        browser = "Opera"
    elif "firefox" in ua or "fxios" in ua:
        browser = "Firefox"
    elif "chrome" in ua or "crios" in ua:
        browser = "Chrome"
    elif "safari" in ua:
        browser = "Safari"

    if browser and os_name != "Device":
        return f"{os_name} • {browser}"
    return os_name if os_name != "Device" else (browser or "Web Browser")


async def _create_user_session_and_tokens(
    db,
    request: Request,
    response: Response,
    user: dict,
    device_name: Optional[str] = None,
) -> TokenResponse:
    """Create an isolated per-device session record and return scoped JWTs + HttpOnly cookies."""
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=settings.jwt_refresh_token_expire_days)
    user_id = str(user["_id"])
    username = user["username"]
    token_version = int(user.get("token_version") or 0)
    session_id = uuid.uuid4().hex
    refresh_jti = uuid.uuid4().hex
    ua = (request.headers.get("user-agent") or "")[:300] if request is not None else ""
    client_ip = get_client_ip(request)
    label = _parse_device_name(ua, device_name)

    sessions_col = getattr(db, "user_sessions", None) if db is not None else None
    if sessions_col is not None:
        try:
            user_oid = ObjectId(user_id) if ObjectId.is_valid(user_id) else user_id
            await sessions_col.insert_one({
                "_id": session_id,
                "user_id": user_oid,
                "device_name": label,
                "user_agent": ua,
                "ip": client_ip,
                "refresh_jti": refresh_jti,
                "prev_refresh_jti": None,
                "rotated_at": None,
                "created_at": now,
                "last_seen_at": now,
                "expires_at": expires_at,
                "revoked_at": None,
            })
        except Exception as e:
            logger.warning(f"Session creation DB note: {e}")

    access_token = create_access_token(
        user_id,
        username,
        session_id=session_id,
        token_version=token_version,
    )
    refresh_token = create_refresh_token(
        user_id,
        session_id=session_id,
        token_version=token_version,
        jti=refresh_jti,
    )
    _set_auth_cookies(response, request, access_token, refresh_token)

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.jwt_access_token_expire_minutes * 60,
        cookie_auth=True,
        user=user_to_response(user),
    )


async def _revoke_user_session(db, session_id: Optional[str], user_id: Optional[str] = None) -> bool:
    """Revoke a single per-device session without affecting other active devices."""
    if not session_id:
        return False
    now = datetime.now(timezone.utc)
    mark_session_revoked_cache(session_id)
    sessions_col = getattr(db, "user_sessions", None) if db is not None else None
    if sessions_col is None:
        return False
    query: Dict[str, Any] = {"_id": session_id, "revoked_at": None}
    if user_id:
        query["user_id"] = ObjectId(user_id) if ObjectId.is_valid(user_id) else user_id
    try:
        res = await sessions_col.update_one(query, {"$set": {"revoked_at": now}})
        return bool(res.modified_count)
    except Exception as e:
        logger.debug(f"Session revoke DB note: {e}")
        return False


async def _revoke_all_user_sessions(db, user_id: str, exclude_session_id: Optional[str] = None) -> int:
    """Revoke all active sessions for a user (optionally keeping one current session)."""
    sessions_col = getattr(db, "user_sessions", None) if db is not None else None
    if sessions_col is None:
        return 0
    now = datetime.now(timezone.utc)
    user_oid = ObjectId(user_id) if ObjectId.is_valid(user_id) else user_id
    query: Dict[str, Any] = {"user_id": user_oid, "revoked_at": None}
    if exclude_session_id:
        query["_id"] = {"$ne": exclude_session_id}
    try:
        cursor = sessions_col.find(query, {"_id": 1})
        docs = await cursor.to_list(length=200)
        for doc in docs:
            mark_session_revoked_cache(str(doc.get("_id")))
        res = await sessions_col.update_many(query, {"$set": {"revoked_at": now}})
        return int(res.modified_count)
    except Exception as e:
        logger.debug(f"Revoke all sessions DB note: {e}")
        return 0


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _generate_otp_code() -> str:
    return f"{secrets.randbelow(900000) + 100000}"


def _hash_otp_code(email_norm: str, purpose: str, otp_code: str) -> str:
    secret = (settings.jwt_secret_key or "").encode("utf-8")
    msg = f"{purpose}:{email_norm}:{otp_code.strip()}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def _find_user_by_email(db, email_raw: str) -> Optional[dict]:
    email_norm = _normalize_email(email_raw)
    user = await db.users.find_one({"email": email_norm})
    if not user and email_raw.strip() != email_norm:
        user = await db.users.find_one({"email": email_raw.strip()})
    return user


async def _upsert_email_otp(
    db,
    email_norm: str,
    purpose: str,
    ttl_minutes: int,
    extra_fields: Optional[dict] = None,
) -> str:
    now = datetime.now(timezone.utc)
    existing = await db.email_otps.find_one({"email": email_norm, "purpose": purpose})
    if existing:
        created_at = _as_utc(existing.get("created_at"))
        expires_at = _as_utc(existing.get("expires_at"))
        if created_at and expires_at and expires_at > now:
            elapsed = (now - created_at).total_seconds()
            if elapsed < _OTP_RESEND_COOLDOWN_SECONDS:
                wait_sec = max(1, int(_OTP_RESEND_COOLDOWN_SECONDS - elapsed))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Please wait {wait_sec}s before requesting another verification code.",
                    headers={"Retry-After": str(wait_sec)},
                )

    otp_code = _generate_otp_code()
    expires_at = now + timedelta(minutes=max(1, int(ttl_minutes)))
    doc = {
        "email": email_norm,
        "purpose": purpose,
        "otp_hash": _hash_otp_code(email_norm, purpose, otp_code),
        "attempts": 0,
        "created_at": now,
        "expires_at": expires_at,
    }
    if extra_fields:
        doc.update(extra_fields)

    await db.email_otps.update_one(
        {"email": email_norm, "purpose": purpose},
        {"$set": doc},
        upsert=True,
    )
    return otp_code


async def _verify_and_consume_otp(
    db,
    email_norm: str,
    purpose: str,
    otp_code: str,
) -> dict:
    now = datetime.now(timezone.utc)
    doc = await db.email_otps.find_one({"email": email_norm, "purpose": purpose})
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification code is invalid or expired. Please request a new one.",
        )

    expires_at = _as_utc(doc.get("expires_at"))
    if not expires_at or expires_at <= now:
        await db.email_otps.delete_one({"_id": doc["_id"]})
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification code has expired. Please request a new one.",
        )

    if int(doc.get("attempts", 0)) >= _OTP_MAX_ATTEMPTS:
        await db.email_otps.delete_one({"_id": doc["_id"]})
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Too many incorrect attempts. Please request a new verification code.",
        )

    expected_hash = doc.get("otp_hash", "")
    candidate_hash = _hash_otp_code(email_norm, purpose, otp_code)
    if not expected_hash or not hmac.compare_digest(expected_hash, candidate_hash):
        updated = await db.email_otps.find_one_and_update(
            {"_id": doc["_id"]},
            {"$inc": {"attempts": 1}},
            return_document=ReturnDocument.AFTER,
        )
        attempts_used = int((updated or {}).get("attempts", 1))
        if attempts_used >= _OTP_MAX_ATTEMPTS:
            await db.email_otps.delete_one({"_id": doc["_id"]})
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Too many incorrect attempts. Please request a new verification code.",
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid verification code",
        )

    consumed = await db.email_otps.find_one_and_delete(
        {"_id": doc["_id"], "otp_hash": expected_hash}
    )
    if not consumed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification code has already been used.",
        )
    return consumed


async def _create_verified_user_and_tokens(
    db,
    request: Request,
    response: Response,
    username: str,
    email_norm: str,
    password_hash: str,
    display_name: Optional[str],
    email_verified: bool,
) -> TokenResponse:
    now = datetime.now(timezone.utc)
    pair_code = await generate_unique_pair_code(db)
    user_doc = {
        "username": username,
        "email": email_norm,
        "password_hash": password_hash,
        "display_name": display_name or username,
        "avatar_url": None,
        "email_verified": email_verified,
        "pair_code": pair_code,
        "pairs": [],
        "created_at": now,
        "updated_at": now,
        "liked_tracks": [],
        "liked_songs": [],
        "settings": {
            "theme": "sand",
            "quality": "high",
            "language_preference": [],
            "lyrics_font": "default",
            "lyrics_favorite_fonts": [],
        },
    }

    try:
        result = await db.users.insert_one(user_doc)
    except DuplicateKeyError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email or username already registered",
        )
    user_doc["_id"] = result.inserted_id

    logger.info(f"✅ New user registered: {username} ({mask_email(email_norm)})")

    return await _create_user_session_and_tokens(
        db=db,
        request=request,
        response=response,
        user=user_doc,
    )


@router.post(
    "/register/send-otp",
    response_model=RegisterOtpResponse,
    status_code=status.HTTP_200_OK,
    summary="Send account confirmation OTP to email"
)
async def send_register_otp(data: UserRegister, request: Request, db=Depends(get_db)):
    """
    Validate registration details, store a hashed 6-digit OTP in MongoDB,
    and email the Wave-themed account confirmation code.
    """
    client_ip = get_client_ip(request)
    email_norm = _normalize_email(data.email)
    enforce_rate_limit(
        "auth_reg_otp_ip",
        client_ip,
        limit=5,
        window_seconds=60.0,
        detail="Too many verification requests. Please try again in a minute.",
    )
    enforce_rate_limit(
        "auth_reg_otp_email",
        email_norm,
        limit=4,
        window_seconds=180.0,
        detail="Too many verification codes sent to this email. Please wait a few minutes.",
    )
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )
    if not settings.email_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Email verification service is currently unavailable",
        )

    existing_email = await _find_user_by_email(db, email_norm)
    if existing_email:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    existing_username = await db.users.find_one({"username": data.username}, {"_id": 1})
    if existing_username:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already taken",
        )

    password_hash = await hash_password_async(data.password)
    ttl_minutes = settings.otp_expire_minutes
    otp_code = await _upsert_email_otp(
        db=db,
        email_norm=email_norm,
        purpose="register",
        ttl_minutes=ttl_minutes,
        extra_fields={
            "username": data.username,
            "password_hash": password_hash,
            "display_name": data.display_name or data.username,
        },
    )

    try:
        await send_verification_otp_email(
            recipient_email=email_norm,
            otp_code=otp_code,
            recipient_name=data.display_name or data.username,
            expires_minutes=ttl_minutes,
        )
    except EmailDeliveryError as exc:
        await db.email_otps.delete_one({"email": email_norm, "purpose": "register"})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )

    return RegisterOtpResponse(
        otp_required=True,
        email=email_norm,
        expires_in_seconds=ttl_minutes * 60,
        message=f"Verification code sent to {email_norm}.",
    )


@router.post(
    "/register/verify-otp",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Verify email OTP and create user account"
)
async def verify_register_otp(
    data: RegisterOtpVerifyRequest,
    request: Request,
    response: Response,
    db=Depends(get_db),
):
    """
    Verify the 6-digit registration OTP, create the verified user account,
    and issue JWT access + refresh tokens + HttpOnly cookies.
    """
    client_ip = get_client_ip(request)
    email_norm = _normalize_email(data.email)
    enforce_rate_limit(
        "auth_verify_otp_ip",
        client_ip,
        limit=15,
        window_seconds=60.0,
        detail="Too many verification attempts. Please try again in a minute.",
    )
    enforce_rate_limit(
        "auth_verify_otp_email",
        f"{client_ip}:{email_norm}",
        limit=10,
        window_seconds=60.0,
        detail="Too many verification attempts for this email.",
    )
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )

    pending = await _verify_and_consume_otp(
        db=db,
        email_norm=email_norm,
        purpose="register",
        otp_code=data.otp_code,
    )

    username = pending.get("username")
    password_hash = pending.get("password_hash")
    if not username or not password_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Registration session is incomplete. Please sign up again.",
        )

    if await _find_user_by_email(db, email_norm):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )
    if await db.users.find_one({"username": username}, {"_id": 1}):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already taken",
        )

    return await _create_verified_user_and_tokens(
        db=db,
        request=request,
        response=response,
        username=username,
        email_norm=email_norm,
        password_hash=password_hash,
        display_name=pending.get("display_name") or username,
        email_verified=True,
    )


@router.post(
    "/forgot-password",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Request a password reset OTP email"
)
async def forgot_password(data: ForgotPasswordRequest, request: Request, db=Depends(get_db)):
    """
    Send a Wave-themed 6-digit password reset code if the account exists.
    Returns a uniform response to prevent account enumeration.
    """
    client_ip = get_client_ip(request)
    email_norm = _normalize_email(data.email)
    enforce_rate_limit(
        "auth_forgot_ip",
        client_ip,
        limit=5,
        window_seconds=60.0,
        detail="Too many password reset requests. Please try again in a minute.",
    )
    enforce_rate_limit(
        "auth_forgot_email",
        email_norm,
        limit=3,
        window_seconds=120.0,
        detail="Too many reset requests for this email. Please wait a couple of minutes.",
    )
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )
    if not settings.email_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Password reset email service is currently unavailable",
        )

    generic_msg = "If an account exists for that email, a password reset code has been sent."
    user = await _find_user_by_email(db, email_norm)
    if not user:
        return MessageResponse(message=generic_msg)

    ttl_minutes = settings.password_reset_expire_minutes
    otp_code = await _upsert_email_otp(
        db=db,
        email_norm=email_norm,
        purpose="password_reset",
        ttl_minutes=ttl_minutes,
        extra_fields={"user_id": str(user["_id"])},
    )

    try:
        await send_password_reset_otp_email(
            recipient_email=user.get("email") or email_norm,
            otp_code=otp_code,
            recipient_name=user.get("display_name") or user.get("username"),
            expires_minutes=ttl_minutes,
        )
    except EmailDeliveryError as exc:
        await db.email_otps.delete_one({"email": email_norm, "purpose": "password_reset"})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )

    return MessageResponse(message=generic_msg)


@router.post(
    "/reset-password",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Reset user password using OTP code"
)
async def reset_password(data: ResetPasswordRequest, request: Request, db=Depends(get_db)):
    """Verify the password reset OTP and update the user's password."""
    client_ip = get_client_ip(request)
    email_norm = _normalize_email(data.email)
    enforce_rate_limit(
        "auth_reset_ip",
        client_ip,
        limit=10,
        window_seconds=60.0,
        detail="Too many reset attempts. Please try again in a minute.",
    )
    enforce_rate_limit(
        "auth_reset_email",
        f"{client_ip}:{email_norm}",
        limit=8,
        window_seconds=60.0,
        detail="Too many reset attempts for this email.",
    )
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )

    await _verify_and_consume_otp(
        db=db,
        email_norm=email_norm,
        purpose="password_reset",
        otp_code=data.otp_code,
    )

    user = await _find_user_by_email(db, email_norm)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found",
        )

    new_hash = await hash_password_async(data.new_password)
    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "password_hash": new_hash,
                "email_verified": True,
                "updated_at": datetime.now(timezone.utc),
            },
            "$inc": {"token_version": 1},
        },
    )
    await _revoke_all_user_sessions(db, str(user["_id"]))
    invalidate_user_cache(str(user["_id"]))
    logger.info(f"Password reset completed for {mask_email(email_norm)}")
    return MessageResponse(
        message="Password reset successfully. You can now sign in with your new password."
    )


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user"
)
async def register(data: UserRegister, request: Request, response: Response, db=Depends(get_db)):
    """
    Register a new user account.

    - Validates email uniqueness
    - Validates username uniqueness
    - Requires verified email OTP when email verification is configured
    - Hashes password with bcrypt
    - Returns JWT access + refresh tokens and sets HttpOnly session cookies
    """
    enforce_rate_limit(
        "auth_register",
        get_client_ip(request),
        limit=5,
        window_seconds=60.0,
        detail="Too many registration attempts. Please try again in a minute.",
    )
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )

    email_norm = _normalize_email(data.email)

    # Check if email already exists
    existing_email = await _find_user_by_email(db, email_norm)
    if existing_email:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered"
        )

    # Check if username already exists
    existing_username = await db.users.find_one({"username": data.username})
    if existing_username:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already taken"
        )

    email_verified = False
    if data.otp_code:
        await _verify_and_consume_otp(
            db=db,
            email_norm=email_norm,
            purpose="register",
            otp_code=data.otp_code,
        )
        email_verified = True
    elif settings.email_configured:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email verification code is required. Request an OTP via /api/auth/register/send-otp first.",
        )

    password_hash = await hash_password_async(data.password)
    return await _create_verified_user_and_tokens(
        db=db,
        request=request,
        response=response,
        username=data.username,
        email_norm=email_norm,
        password_hash=password_hash,
        display_name=data.display_name or data.username,
        email_verified=email_verified,
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Login with email and password"
)
async def login(data: UserLogin, request: Request, response: Response, db=Depends(get_db)):
    """
    Authenticate a user with email and password.
    Returns JWT access + refresh tokens on success and sets HttpOnly session cookies.
    """
    client_ip = get_client_ip(request)
    enforce_rate_limit(
        "auth_login_ip",
        client_ip,
        limit=30,
        window_seconds=60.0,
        detail="Too many login attempts. Please try again in a minute.",
    )
    enforce_rate_limit(
        "auth_login_acct",
        f"{client_ip}:{data.email.strip().lower()}",
        limit=10,
        window_seconds=60.0,
        detail="Too many login attempts for this account. Please wait a minute.",
    )
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )

    # Find user by email (normalized with legacy fallback)
    user = await _find_user_by_email(db, data.email)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )

    # Verify password asynchronously
    if not await verify_password_async(data.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )

    logger.info(f"✅ User logged in: {user['username']}")

    user = await ensure_user_pair_code(db, user)

    # Create isolated per-device session + tokens
    return await _create_user_session_and_tokens(
        db=db,
        request=request,
        response=response,
        user=user,
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Refresh an expired access token"
)
async def refresh_token(
    request: Request,
    response: Response,
    data: Optional[RefreshTokenRequest] = Body(default=None),
    db=Depends(get_db),
):
    """
    Use a valid refresh token (from body or HttpOnly cookie) to get a new access token.
    Rotates the refresh token and invalidates the previous one.
    """
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )

    raw_refresh = (data.refresh_token if data and data.refresh_token else None) or request.cookies.get(REFRESH_COOKIE_NAME)
    if not raw_refresh:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token required",
        )

    # Decode the refresh token
    payload = decode_token(raw_refresh)

    if payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type — expected refresh token"
        )

    user_id = payload.get("sub")
    if not user_id or not ObjectId.is_valid(user_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user identifier"
        )

    user = await db.users.find_one({"_id": ObjectId(user_id)})
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found"
        )

    expected_tv = int(user.get("token_version") or 0)
    if "tv" in payload and int(payload.get("tv") or 0) != expected_tv:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session invalidated; please sign in again",
        )

    sid = payload.get("sid")
    presented_jti = payload.get("jti")
    sessions_col = getattr(db, "user_sessions", None)

    if sid and sessions_col is not None:
        if await is_session_revoked(sid, db=db):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has been revoked",
            )
        user_oid = ObjectId(user_id)
        session_doc = await sessions_col.find_one({"_id": sid, "user_id": user_oid})
        if not session_doc or session_doc.get("revoked_at") is not None:
            mark_session_revoked_cache(sid)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has been revoked",
            )
        now = datetime.now(timezone.utc)
        sess_exp = _as_utc(session_doc.get("expires_at"))
        if sess_exp and sess_exp <= now:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has expired",
            )

        user = await ensure_user_pair_code(db, user)
        current_jti = session_doc.get("refresh_jti")
        prev_jti = session_doc.get("prev_refresh_jti")
        rotated_at = _as_utc(session_doc.get("rotated_at"))
        within_grace = bool(
            presented_jti
            and prev_jti
            and presented_jti == prev_jti
            and rotated_at
            and (now - rotated_at).total_seconds() <= REFRESH_ROTATION_GRACE_SECONDS
        )

        # Case A: Normal rotation
        if presented_jti and presented_jti == current_jti:
            new_refresh_jti = uuid.uuid4().hex
            new_expires_at = now + timedelta(days=settings.jwt_refresh_token_expire_days)
            ua = (request.headers.get("user-agent") or "")[:300]
            client_ip = get_client_ip(request)
            rot_res = await sessions_col.update_one(
                {"_id": sid, "refresh_jti": presented_jti, "revoked_at": None},
                {
                    "$set": {
                        "prev_refresh_jti": presented_jti,
                        "refresh_jti": new_refresh_jti,
                        "rotated_at": now,
                        "last_seen_at": now,
                        "expires_at": new_expires_at,
                        "ip": client_ip,
                        "user_agent": ua,
                    }
                },
            )
            if rot_res.matched_count == 1:
                new_access_token = create_access_token(
                    str(user["_id"]),
                    user["username"],
                    session_id=sid,
                    token_version=expected_tv,
                )
                new_refresh_token = create_refresh_token(
                    str(user["_id"]),
                    session_id=sid,
                    token_version=expected_tv,
                    jti=new_refresh_jti,
                )
                _set_auth_cookies(response, request, new_access_token, new_refresh_token)
                return TokenResponse(
                    access_token=new_access_token,
                    refresh_token=new_refresh_token,
                    expires_in=settings.jwt_access_token_expire_minutes * 60,
                    cookie_auth=True,
                    user=user_to_response(user),
                )

            # Lost atomic race to a concurrent tab — re-read and converge via grace window
            latest = await sessions_col.find_one({"_id": sid, "user_id": user_oid})
            if not latest or latest.get("revoked_at") is not None:
                mark_session_revoked_cache(sid)
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session has been revoked",
                )
            latest_rotated = _as_utc(latest.get("rotated_at"))
            if (
                presented_jti == latest.get("prev_refresh_jti")
                and latest_rotated
                and (now - latest_rotated).total_seconds() <= REFRESH_ROTATION_GRACE_SECONDS
                and latest.get("refresh_jti")
            ):
                converged_jti = latest["refresh_jti"]
                new_access_token = create_access_token(
                    str(user["_id"]),
                    user["username"],
                    session_id=sid,
                    token_version=expected_tv,
                )
                new_refresh_token = create_refresh_token(
                    str(user["_id"]),
                    session_id=sid,
                    token_version=expected_tv,
                    jti=converged_jti,
                )
                _set_auth_cookies(response, request, new_access_token, new_refresh_token)
                return TokenResponse(
                    access_token=new_access_token,
                    refresh_token=new_refresh_token,
                    expires_in=settings.jwt_access_token_expire_minutes * 60,
                    cookie_auth=True,
                    user=user_to_response(user),
                )

        # Case B: Concurrent tab presented previous JTI within the grace window
        if within_grace and current_jti:
            new_access_token = create_access_token(
                str(user["_id"]),
                user["username"],
                session_id=sid,
                token_version=expected_tv,
            )
            new_refresh_token = create_refresh_token(
                str(user["_id"]),
                session_id=sid,
                token_version=expected_tv,
                jti=current_jti,
            )
            _set_auth_cookies(response, request, new_access_token, new_refresh_token)
            return TokenResponse(
                access_token=new_access_token,
                refresh_token=new_refresh_token,
                expires_in=settings.jwt_access_token_expire_minutes * 60,
                cookie_auth=True,
                user=user_to_response(user),
            )

        # Case C: Stale/unknown JTI outside grace window -> reuse detected, revoke ONLY this session
        await _revoke_user_session(db, sid, user_id=user_id)
        await revoke_token(raw_refresh, payload=payload, db=db)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked",
        )

    # Legacy token fallback (no sid): check revoked_tokens and migrate to a per-device session
    if await is_token_revoked(payload, raw_refresh, db=db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked"
        )
    await revoke_token(raw_refresh, payload=payload, db=db)
    user = await ensure_user_pair_code(db, user)
    return await _create_user_session_and_tokens(
        db=db,
        request=request,
        response=response,
        user=user,
    )


@router.post(
    "/logout",
    response_model=MessageResponse,
    summary="Sign out user and invalidate access + refresh tokens"
)
async def logout(
    request: Request,
    response: Response,
    data: Optional[RefreshTokenRequest] = Body(default=None),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
    db=Depends(get_db),
):
    """Revoke both active access and refresh tokens for the current device session and clear HttpOnly cookies."""
    revoked_sid: Optional[str] = None
    raw_refresh = (data.refresh_token if data and data.refresh_token else None) or request.cookies.get(REFRESH_COOKIE_NAME)
    if raw_refresh:
        try:
            payload = decode_token(raw_refresh)
            if payload.get("type") == "refresh":
                revoked_sid = payload.get("sid") or revoked_sid
                await revoke_token(raw_refresh, payload=payload, db=db)
        except Exception:
            pass

    raw_access = (credentials.credentials if credentials and credentials.credentials else None) or request.cookies.get(ACCESS_COOKIE_NAME)
    if raw_access:
        try:
            access_payload = decode_token(raw_access)
            if access_payload.get("type") == "access":
                revoked_sid = access_payload.get("sid") or revoked_sid
                await revoke_token(raw_access, payload=access_payload, db=db)
        except Exception:
            pass

    if revoked_sid:
        await _revoke_user_session(db, revoked_sid)

    _clear_auth_cookies(response, request)
    return MessageResponse(message="Successfully signed out")


@router.get(
    "/sessions",
    response_model=SessionListResponse,
    summary="List active device sessions for the current user",
)
async def list_sessions(
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """List all active, non-expired sessions for the authenticated user."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )
    sessions_col = getattr(db, "user_sessions", None)
    if sessions_col is None:
        return SessionListResponse(sessions=[])

    user_id = str(user["_id"])
    user_oid = ObjectId(user_id) if ObjectId.is_valid(user_id) else user_id
    current_sid = user.get("_session_id")
    now = datetime.now(timezone.utc)

    cursor = sessions_col.find(
        {"user_id": user_oid, "revoked_at": None, "expires_at": {"$gt": now}}
    ).sort("last_seen_at", -1)
    docs = await cursor.to_list(length=50)

    sessions = [
        SessionInfo(
            id=str(doc["_id"]),
            device_name=doc.get("device_name") or "Web Browser",
            user_agent=doc.get("user_agent") or "",
            ip=doc.get("ip") or "",
            created_at=doc.get("created_at"),
            last_seen_at=doc.get("last_seen_at"),
            expires_at=doc.get("expires_at"),
            is_current=bool(current_sid and str(doc["_id"]) == current_sid),
        )
        for doc in docs
    ]
    return SessionListResponse(sessions=sessions)


@router.post(
    "/sessions/revoke-others",
    response_model=RevokeSessionsResponse,
    summary="Sign out all other devices except the current session",
)
async def revoke_other_sessions(
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Revoke every active session belonging to the user except the current device session."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )
    current_sid = user.get("_session_id")
    revoked_count = await _revoke_all_user_sessions(
        db,
        str(user["_id"]),
        exclude_session_id=current_sid,
    )
    return RevokeSessionsResponse(
        revoked_count=revoked_count,
        message=f"Signed out {revoked_count} other device session(s).",
    )


@router.delete(
    "/sessions/{session_id}",
    response_model=MessageResponse,
    summary="Sign out a specific device session",
)
async def revoke_single_session(
    session_id: str,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Revoke a single active session owned by the authenticated user."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )
    clean_sid = (session_id or "").strip()
    if not clean_sid or len(clean_sid) > 64:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session ID",
        )
    revoked = await _revoke_user_session(db, clean_sid, user_id=str(user["_id"]))
    if not revoked:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found or already revoked",
        )
    return MessageResponse(message="Device session revoked.")


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current user profile"
)
async def get_me(user: dict = Depends(get_current_user), db=Depends(get_db)):
    """
    Get the profile of the currently authenticated user.
    Requires a valid JWT access token.
    """
    user = await ensure_user_pair_code(db, user)
    return user_to_response(user)


@router.put(
    "/profile",
    response_model=UserResponse,
    summary="Update user profile"
)
async def update_profile(
    data: UserProfileUpdate,
    user: dict = Depends(get_current_user),
    db=Depends(get_db)
):
    """
    Update the current user's profile information.
    Only provided fields will be updated using find_one_and_update in a single query.
    """
    update_fields = {}

    if data.display_name is not None:
        update_fields["display_name"] = data.display_name
    if data.avatar_url is not None:
        update_fields["avatar_url"] = data.avatar_url
    if data.settings is not None:
        current_settings = user.get("settings")
        if isinstance(current_settings, dict):
            # Atomic dot-notation $set per key avoids overwriting concurrent setting updates
            for k, val in data.settings.items():
                update_fields[f"settings.{k}"] = val
        else:
            update_fields["settings"] = data.settings

    if update_fields and db is not None:
        update_fields["updated_at"] = datetime.now(timezone.utc)
        updated_user = await db.users.find_one_and_update(
            {"_id": ObjectId(user["_id"])},
            {"$set": update_fields},
            return_document=ReturnDocument.AFTER
        )
        if not updated_user:
            updated_user = dict(user)
    else:
        updated_user = dict(user)
        if data.display_name is not None:
            updated_user["display_name"] = data.display_name
        if data.avatar_url is not None:
            updated_user["avatar_url"] = data.avatar_url
        if data.settings is not None:
            cur_s = updated_user.get("settings")
            merged = dict(cur_s) if isinstance(cur_s, dict) else {}
            merged.update(data.settings)
            updated_user["settings"] = merged

    updated_user["_id"] = str(updated_user["_id"])
    invalidate_user_cache(updated_user["_id"])
    return user_to_response(updated_user)


@router.post(
    "/like/{video_id}",
    summary="Toggle like on a track"
)
async def toggle_like(
    video_id: str,
    body: Optional[Dict[str, Any]] = Body(default=None),
    user: dict = Depends(get_current_user),
    db=Depends(get_db)
):
    """Toggle like/unlike on a track with full track metadata preservation."""
    video_id = validate_safe_id(video_id, "video_id")
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )

    liked_tracks = user.get("liked_tracks", [])
    liked_songs = user.get("liked_songs", [])
    user_id_str = str(user["_id"])
    raw_track = body.get("track") if (body and isinstance(body, dict)) else None
    track_data = raw_track if isinstance(raw_track, dict) else None

    is_currently_liked = (
        video_id in liked_tracks or
        video_id in liked_songs or
        (isinstance(liked_songs, list) and any(isinstance(item, dict) and item.get("video_id") == video_id for item in liked_songs))
    )

    if is_currently_liked:
        # Unlike
        await db.users.update_one(
            {"_id": ObjectId(user["_id"])},
            {
                "$pull": {
                    "liked_tracks": video_id,
                    "liked_songs": video_id,
                }
            }
        )
        if isinstance(liked_songs, list) and any(isinstance(item, dict) for item in liked_songs):
            await db.users.update_one(
                {"_id": ObjectId(user["_id"])},
                {"$pull": {"liked_songs": {"video_id": video_id}}}
            )
        if db is not None:
            await db.liked_songs.delete_one({"user_id": user_id_str, "video_id": video_id})
        invalidate_user_cache(user_id_str)
        return {"status": "unliked", "is_liked": False, "message": "Track unliked"}
    else:
        # Like
        await db.users.update_one(
            {"_id": ObjectId(user["_id"])},
            {
                "$addToSet": {
                    "liked_tracks": video_id,
                    "liked_songs": video_id,
                }
            }
        )
        if db is not None:
            # If track_data was not sent, check song_cache or stream_cache
            if not track_data:
                cached = await db.song_cache.find_one({"video_id": video_id})
                if not cached:
                    cached = await db.song_cache.find_one({"_id": video_id})
                if cached:
                    track_data = cached
                else:
                    stream_cached = await db.stream_cache.find_one({"_id": video_id})
                    if stream_cached:
                        track_data = stream_cached

            title = str((track_data.get("title") or track_data.get("track_name") or "Liked Song") if track_data else "Liked Song")[:300]
            artist = str((track_data.get("artist") or "") if track_data else "")[:200]
            movie = str((track_data.get("movie") or "") if track_data else "")[:200]
            language = str((track_data.get("language") or "") if track_data else "")[:64]
            thumbnail = sanitize_artwork_url(str((track_data.get("thumbnail") or track_data.get("album_art") or "") if track_data else ""))[:512]
            try:
                duration = max(0, int((track_data.get("duration") or 0))) if track_data else 0
            except (TypeError, ValueError):
                duration = 0
            is_extracted = bool(track_data.get("is_extracted") or video_id.startswith("ext_")) if track_data else video_id.startswith("ext_")
            platform = str((track_data.get("platform") or "YouTube") if track_data else "YouTube")[:64]

            sanitized_track = {
                "video_id": video_id,
                "title": title,
                "track_name": title,
                "artist": artist,
                "movie": movie,
                "language": language,
                "thumbnail": thumbnail,
                "album_art": thumbnail,
                "duration": duration,
                "is_extracted": is_extracted,
                "platform": platform,
            }

            song_doc = {
                "user_id": user_id_str,
                **sanitized_track,
                "track": sanitized_track,
                "liked_at": datetime.now(timezone.utc),
            }

            await db.liked_songs.update_one(
                {"user_id": user_id_str, "video_id": video_id},
                {"$set": song_doc},
                upsert=True
            )

        invalidate_user_cache(user_id_str)
        return {"status": "liked", "is_liked": True, "message": "Track liked"}


@router.delete(
    "/like/{video_id}",
    summary="Unlike a track"
)
async def unlike_track(
    video_id: str,
    user: dict = Depends(get_current_user),
    db=Depends(get_db)
):
    """
    Unlike a track using standard DELETE REST method.
    Pulls track from user's liked collections using $pull and removes from liked_songs.
    """
    video_id = validate_safe_id(video_id, "video_id")
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service unavailable",
        )
    user_id_str = str(user["_id"])
    if db is not None:
        await db.users.update_one(
            {"_id": ObjectId(user["_id"])},
            {
                "$pull": {
                    "liked_songs": video_id,
                    "liked_tracks": video_id,
                }
            }
        )
        liked_songs_list = user.get("liked_songs", [])
        if isinstance(liked_songs_list, list) and any(isinstance(item, dict) for item in liked_songs_list):
            await db.users.update_one(
                {"_id": ObjectId(user["_id"])},
                {"$pull": {"liked_songs": {"video_id": video_id}}}
            )
        await db.liked_songs.delete_one({"user_id": user_id_str, "video_id": video_id})
    invalidate_user_cache(user_id_str)

    return {"status": "unliked", "is_liked": False, "message": "Track unliked"}


@router.get(
    "/liked",
    summary="Get all liked tracks"
)
async def get_liked_tracks(
    user: dict = Depends(get_current_user),
    db=Depends(get_db)
):
    """
    Retrieve full track objects for all liked songs of the user.
    Eliminates N+1 sequential fetches:
    - Partitions liked items into full objects vs string video IDs.
    - Queries song_cache with db.song_cache.find({"video_id": {"$in": string_ids}}) in ONE single query.
    - Concurrently fetches remaining IDs with asyncio.gather.
    """
    user_id_str = str(user["_id"])
    if db is None:
        return {"tracks": [], "total": 0}

    tracks = []
    seen_ids = set()

    # 1. Lookup from liked_songs collection (instant, preserved metadata)
    cursor = db.liked_songs.find({"user_id": user_id_str}).sort("liked_at", -1)
    docs = await cursor.to_list(200)

    for doc in docs:
        vid = doc.get("video_id")
        if vid and vid not in seen_ids:
            seen_ids.add(vid)
            t = doc.get("track") or doc
            t["video_id"] = vid
            t["title"] = doc.get("title") or t.get("title") or "Liked Song"
            t["track_name"] = t["title"]
            t["artist"] = doc.get("artist") or t.get("artist") or ""
            t["movie"] = doc.get("movie") or t.get("movie") or ""
            t["language"] = doc.get("language") or t.get("language") or ""
            t["thumbnail"] = sanitize_artwork_url(doc.get("thumbnail") or t.get("thumbnail") or "")
            t["album_art"] = t["thumbnail"]
            t["duration"] = doc.get("duration") or t.get("duration") or 0
            t["is_extracted"] = doc.get("is_extracted") or vid.startswith("ext_")
            t["is_liked"] = True
            tracks.append(t)

    # 2. Partition user-level liked items into full objects vs string video IDs
    raw_user_liked = []
    for key in ("liked_songs", "liked_tracks"):
        val = user.get(key)
        if isinstance(val, list):
            for item in val:
                if item is not None and item not in raw_user_liked:
                    raw_user_liked.append(item)

    full_objects = []
    string_ids = []

    for item in raw_user_liked:
        if isinstance(item, dict):
            vid = item.get("video_id") or item.get("id")
            if vid:
                vid = str(vid)
                if vid not in seen_ids:
                    seen_ids.add(vid)
                    t = dict(item)
                    t["video_id"] = vid
                    t["is_liked"] = True
                    full_objects.append(t)
        elif isinstance(item, str) and item.strip():
            vid = item.strip()
            if vid not in seen_ids and vid not in string_ids:
                string_ids.append(vid)

    tracks.extend(full_objects)

    # 3. For string video IDs, query song_cache in ONE single query
    if string_ids:
        cached_map = {}
        cursor = db.song_cache.find({"video_id": {"$in": string_ids}})
        cached_docs = await cursor.to_list(len(string_ids) + 10)
        for c in cached_docs:
            vid = c.get("video_id") or c.get("_id")
            if vid:
                c.pop("_id", None)
                c["video_id"] = str(vid)
                c["is_liked"] = True
                cached_map[str(vid)] = c

        # 4. If any remaining IDs are not in song_cache, fetch concurrently with asyncio.gather
        remaining_ids = [vid for vid in string_ids if vid not in cached_map]

        if remaining_ids:
            async def _fetch_single_track(vid: str) -> dict:
                try:
                    if not vid.startswith("ext_"):
                        info = await get_video_info(vid)
                        if info and isinstance(info, dict):
                            info.pop("_id", None)
                            info["video_id"] = vid
                            info["is_liked"] = True
                            return info
                    else:
                        stream_cached = await db.stream_cache.find_one({"_id": vid})
                        if stream_cached:
                            return {
                                "video_id": vid,
                                "title": stream_cached.get("title") or "Liked Audio",
                                "track_name": stream_cached.get("title") or "Liked Audio",
                                "artist": stream_cached.get("artist") or "",
                                "thumbnail": stream_cached.get("thumbnail") or "",
                                "album_art": stream_cached.get("thumbnail") or "",
                                "duration": stream_cached.get("duration", 0),
                                "is_extracted": True,
                                "is_liked": True,
                            }
                except Exception as e:
                    logger.warning(f"Error fetching track info for {vid}: {e}")

                return {
                    "video_id": vid,
                    "title": "Liked Song",
                    "track_name": "Liked Song",
                    "artist": "",
                    "thumbnail": "",
                    "album_art": "",
                    "duration": 0,
                    "is_extracted": vid.startswith("ext_"),
                    "is_liked": True,
                }

            fetched_tracks = await asyncio.gather(*[_fetch_single_track(vid) for vid in remaining_ids])
            for t in fetched_tracks:
                cached_map[t["video_id"]] = t

        for vid in string_ids:
            if vid in cached_map and vid not in seen_ids:
                seen_ids.add(vid)
                tracks.append(cached_map[vid])

    return {"tracks": tracks, "total": len(tracks)}
