"""
Wave - Backend Ops & Single-Admin Monitoring Routes
Hidden from regular users and excluded from public API schema.
All /api/ops/* endpoints (except /login and /logout) strictly require the single configured admin session.
"""

from __future__ import annotations

import logging
import os
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from app.config import settings
from app.database import get_db
from app.services.telemetry_service import ALLOWED_CLIENT_EVENTS, telemetry
from app.utils.security import (
    ADMIN_ACCESS_COOKIE_NAME,
    create_admin_access_token,
    decode_admin_token,
    enforce_rate_limit,
    get_client_ip,
    get_current_admin,
    get_optional_user,
    revoke_token,
    security_scheme,
    verify_password_async,
)

logger = logging.getLogger(__name__)

# Hidden Ops router (excluded from OpenAPI schema)
router = APIRouter(tags=["Backend Ops"], include_in_schema=False)

# Public silent telemetry router
telemetry_router = APIRouter(prefix="/api/telemetry", tags=["Telemetry"], include_in_schema=False)

OPS_UI_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ops_ui", "ops.html")


class AdminLoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class CacheClearRequest(BaseModel):
    cache_name: str = Field(..., min_length=1, max_length=64)


class ClientTelemetryEventRequest(BaseModel):
    event: str = Field(..., min_length=1, max_length=64)
    detail: str = Field(default="", max_length=160)
    meta: Optional[Dict[str, Any]] = None


def _is_https_request(request: Request) -> bool:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded_proto:
        return forwarded_proto == "https"
    return request.url.scheme == "https"


@router.get("/monitor")
async def serve_ops_console():
    """Serve the hidden backend operations & website activity monitoring console."""
    if not os.path.exists(OPS_UI_PATH):
        raise HTTPException(status_code=404, detail="Ops console unavailable")
    return FileResponse(
        OPS_UI_PATH,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Robots-Tag": "noindex, nofollow, noarchive",
            "X-Frame-Options": "DENY",
        },
    )


@router.post("/api/ops/login")
async def admin_login(
    body: AdminLoginRequest,
    request: Request,
    response: Response,
):
    """Authenticate the single configured backend ops administrator."""
    client_ip = get_client_ip(request)
    enforce_rate_limit(
        "ops_admin_login",
        client_ip,
        limit=8,
        window_seconds=300.0,
        detail="Too many admin login attempts. Locked for 5 minutes.",
    )

    configured_user = (settings.admin_username or "").strip()
    configured_hash = (settings.admin_password_hash or "").strip()
    if not configured_user or not configured_hash:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin monitoring credentials are not configured",
        )

    submitted_user = body.username.strip()
    username_ok = secrets.compare_digest(submitted_user.encode("utf-8"), configured_user.encode("utf-8"))
    password_ok = await verify_password_async(body.password, configured_hash)

    if not (username_ok and password_ok):
        await telemetry.log_admin_audit(
            action="admin_login_failed",
            actor=submitted_user[:32] or "unknown",
            ip=client_ip,
            success=False,
            detail="Invalid admin credentials",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin username or password",
        )

    access_token = create_admin_access_token(configured_user)
    is_secure = _is_https_request(request)
    response.set_cookie(
        key=ADMIN_ACCESS_COOKIE_NAME,
        value=access_token,
        httponly=True,
        samesite="strict",
        secure=is_secure,
        max_age=settings.admin_session_expire_minutes * 60,
        path="/",
    )

    await telemetry.log_admin_audit(
        action="admin_login_success",
        actor=configured_user,
        ip=client_ip,
        success=True,
        detail="Ops console session started",
    )

    return {
        "authenticated": True,
        "username": configured_user,
        "role": "ops_admin",
        "access_token": access_token,
        "expires_in": settings.admin_session_expire_minutes * 60,
    }


@router.post("/api/ops/logout")
async def admin_logout(
    request: Request,
    response: Response,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
    db=Depends(get_db),
):
    """Revoke admin JWT and clear the ops cookie."""
    token = (
        (credentials.credentials if credentials and credentials.credentials else None)
        or request.cookies.get(ADMIN_ACCESS_COOKIE_NAME)
    )
    actor = "ops_admin"
    if token:
        try:
            payload = decode_admin_token(token)
            actor = payload.get("username") or "ops_admin"
            await revoke_token(token, payload=payload, db=db)
        except Exception:
            pass

    is_secure = _is_https_request(request)
    response.delete_cookie(key=ADMIN_ACCESS_COOKIE_NAME, path="/", samesite="strict", secure=is_secure)
    await telemetry.log_admin_audit(
        action="admin_logout",
        actor=actor,
        ip=get_client_ip(request),
        success=True,
        detail="Ops session ended",
    )
    return {"authenticated": False, "message": "Signed out of backend ops"}


@router.get("/api/ops/session")
async def admin_session(admin: dict = Depends(get_current_admin)):
    """Verify current single-admin session."""
    return {"authenticated": True, "username": admin["username"], "role": admin["role"]}


@router.get("/api/ops/overview")
async def ops_overview(
    window: str = Query(default="1h", pattern=r"^(15m|1h|3h|24h|7d)$"),
    admin: dict = Depends(get_current_admin),
):
    """Golden signals, active users, infrastructure health, falling points, and key insights."""
    return await telemetry.get_ops_overview(window=window)


@router.get("/api/ops/activity")
async def ops_live_activity(
    filter: str = Query(default="all", pattern=r"^(all|errors|slow|streams|search|auth|features)$"),
    limit: int = Query(default=100, ge=10, le=300),
    admin: dict = Depends(get_current_admin),
):
    """Real-time website activity watcher stream and live active users/guests."""
    return telemetry.get_live_activity(filter_mode=filter, limit=limit)


@router.get("/api/ops/users")
async def ops_users(
    window: str = Query(default="24h", pattern=r"^(15m|1h|3h|24h|7d)$"),
    admin: dict = Depends(get_current_admin),
):
    """User activity, DAU/WAU/MAU retention, top listeners, language & theme preferences."""
    return await telemetry.get_users_analytics(window=window)


@router.get("/api/ops/features")
async def ops_features(
    window: str = Query(default="24h", pattern=r"^(15m|1h|3h|24h|7d)$"),
    admin: dict = Depends(get_current_admin),
):
    """Feature popularity, improvement liking scores, adoption, and stickiness metrics."""
    return await telemetry.get_feature_analytics(window=window)


@router.get("/api/ops/falling-points")
async def ops_falling_points(
    window: str = Query(default="24h", pattern=r"^(15m|1h|3h|24h|7d)$"),
    admin: dict = Depends(get_current_admin),
):
    """Detailed falling points, failing endpoints, SLA bottlenecks, and grouped error traces."""
    return await telemetry.get_falling_points_report(window=window)


@router.get("/api/ops/system")
async def ops_system(admin: dict = Depends(get_current_admin)):
    """Process CPU/RAM, event loop lag, L1 TTLCache usage, MongoDB collections, and audit logs."""
    return await telemetry.get_system_internals()


@router.post("/api/ops/caches/clear")
async def ops_clear_cache(
    body: CacheClearRequest,
    request: Request,
    admin: dict = Depends(get_current_admin),
):
    """Flush a named L1 cache (or 'all') for incident remediation."""
    cleared = telemetry.clear_cache_by_name(body.cache_name.strip())
    if not cleared:
        raise HTTPException(status_code=400, detail="Unknown cache name")
    await telemetry.log_admin_audit(
        action="cache_clear",
        actor=admin["username"],
        ip=get_client_ip(request),
        success=True,
        detail=f"Cleared {', '.join(cleared)}",
    )
    return {"cleared": cleared, "caches": telemetry._collect_cache_stats()}


@router.get("/api/ops/export")
async def ops_export_report(
    window: str = Query(default="24h", pattern=r"^(15m|1h|3h|24h|7d)$"),
    request: Request = None,
    admin: dict = Depends(get_current_admin),
):
    """Export a complete JSON observability diagnostic snapshot."""
    overview = await telemetry.get_ops_overview(window=window)
    users = await telemetry.get_users_analytics(window=window)
    features = await telemetry.get_feature_analytics(window=window)
    falling = await telemetry.get_falling_points_report(window=window)
    system = await telemetry.get_system_internals()
    await telemetry.log_admin_audit(
        action="export_report",
        actor=admin["username"],
        ip=get_client_ip(request),
        success=True,
        detail=f"window={window}",
    )
    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "window": window,
        "overview": overview,
        "users": users,
        "features": features,
        "falling_points": falling,
        "system": system,
    }
    return JSONResponse(
        content=payload,
        headers={
            "Content-Disposition": f'attachment; filename="wave-ops-report-{window}.json"',
            "Cache-Control": "no-store",
        },
    )


@telemetry_router.post("/event", status_code=status.HTTP_202_ACCEPTED)
async def ingest_client_telemetry(
    body: ClientTelemetryEventRequest,
    request: Request,
    user: Optional[dict] = Depends(get_optional_user),
):
    """Silent, non-blocking client engagement & playback diagnostic beacon."""
    client_ip = get_client_ip(request)
    enforce_rate_limit(
        "client_telemetry",
        client_ip,
        limit=120,
        window_seconds=60.0,
        detail="Telemetry rate limit exceeded",
    )
    if body.event not in ALLOWED_CLIENT_EVENTS:
        raise HTTPException(status_code=400, detail="Unsupported telemetry event")

    uid = str(user["_id"]) if user and user.get("_id") else None
    uname = user.get("username") if user else None
    telemetry.record_client_event(
        event_name=body.event,
        user_id=uid,
        username=uname,
        client_ip=client_ip,
        user_agent=request.headers.get("user-agent", ""),
        detail=body.detail,
        meta=body.meta,
    )
    return {"accepted": True}
