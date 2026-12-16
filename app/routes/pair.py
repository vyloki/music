"""
Wave - Pair Listening & Friend Connection Routes
Thin router delegating all logic to app.services.pair_service.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Dict, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field

from app.database import get_db
from app.routes.auth import ensure_user_pair_code
from app.services.pair_service import (
    _lean_user_summary,
    get_pairs_overview,
    invite_online_pair_to_mode,
    list_notifications,
    pair_hub,
    qr_auto_connect,
    respond_pair_request,
    send_pair_request,
)
from app.utils.security import ACCESS_COOKIE_NAME, decode_token, enforce_rate_limit, get_current_user, is_token_revoked

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/pair", tags=["Pair"])


class PairCodePayload(BaseModel):
    pair_code: str = Field(..., min_length=4, max_length=16)


class RespondRequestPayload(BaseModel):
    accept: bool


class ModeInvitePayload(BaseModel):
    target_user_id: str = Field(..., min_length=1, max_length=64)


class SyncStatePayload(BaseModel):
    track: Optional[Dict[str, Any]] = None
    is_playing: Optional[bool] = None
    position: Optional[float] = None
    sent_at: Optional[float] = None
    is_buffering: Optional[bool] = None
    next_track: Optional[Dict[str, Any]] = None


class ReceiverCommandPayload(BaseModel):
    command: str = Field(..., min_length=1, max_length=32)


@router.get("/overview", summary="Get user pair ID, QR code, online/offline pairs, and active session")
async def pair_overview(
    request: Request,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    origin = str(request.base_url).rstrip("/")
    return await get_pairs_overview(db, user, origin)


@router.post("/request", summary="Send a pair friend request using another user's 6-digit ID")
async def request_pair_by_code(
    body: PairCodePayload,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    enforce_rate_limit(
        "pair_request",
        str(user["_id"]),
        limit=10,
        window_seconds=60.0,
        detail="Too many pair requests. Please wait a minute.",
    )
    return await send_pair_request(db, user, body.pair_code)


@router.post("/qr-connect", summary="Automatically add pair via scanned QR code")
async def connect_via_qr(
    body: PairCodePayload,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    return await qr_auto_connect(db, user, body.pair_code)


@router.get("/notifications", summary="List incoming Pair Mode invites and pair requests")
async def get_pair_notifications(
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    return await list_notifications(db, user)


@router.post("/notifications/{request_id}/respond", summary="Accept or decline a pair request")
async def respond_to_pair_request(
    request_id: str,
    body: RespondRequestPayload,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    return await respond_pair_request(db, user, request_id, body.accept)


@router.post("/mode/invite", summary="Invite an online pair into Pair Mode")
async def send_mode_invite(
    body: ModeInvitePayload,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    return await invite_online_pair_to_mode(db, user, body.target_user_id)


@router.post("/mode/invites/{invite_id}/respond", summary="Join or decline a Pair Mode invite")
async def respond_mode_invite(
    invite_id: str,
    body: RespondRequestPayload,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    user = await ensure_user_pair_code(db, user)
    responder_summary = _lean_user_summary(user, online=True)
    session, _ = await pair_hub.respond_pair_mode_invite(invite_id, responder_summary, body.accept)
    return {
        "ok": True,
        "joined": bool(session),
        "session": session.to_dict_for(str(user["_id"])) if session else None,
    }


@router.get("/session", summary="Get active Pair Mode session")
async def get_active_pair_session(user: dict = Depends(get_current_user)):
    uid = str(user["_id"])
    session = pair_hub.get_session_for_user(uid)
    return {"session": session.to_dict_for(uid) if session else None}


@router.post("/session/sync", summary="Sync Sender playback state to Receiver")
async def sync_pair_session_state(
    body: SyncStatePayload,
    user: dict = Depends(get_current_user),
):
    payload = body.model_dump(exclude_unset=True)
    session = await pair_hub.sync_state(str(user["_id"]), payload)
    if not session:
        return {"ok": False, "session": None}
    return {"ok": True, "session": session.to_dict_for(str(user["_id"]))}


@router.post("/session/command", summary="Send play, pause, next, or previous command from Receiver")
async def send_receiver_playback_command(
    body: ReceiverCommandPayload,
    user: dict = Depends(get_current_user),
):
    await pair_hub.forward_receiver_command(str(user["_id"]), body.command)
    return {"ok": True}


@router.post("/session/swap-request", summary="Receiver requests the Sender position")
async def request_sender_role_swap(user: dict = Depends(get_current_user)):
    return await pair_hub.request_sender_swap(str(user["_id"]))


@router.post("/session/swap-respond", summary="Sender accepts or declines a Receiver swap request")
async def respond_sender_role_swap(
    body: RespondRequestPayload,
    user: dict = Depends(get_current_user),
):
    return await pair_hub.respond_sender_swap(str(user["_id"]), body.accept)


@router.post("/session/leave", summary="Exit Pair Mode")
async def leave_pair_session(user: dict = Depends(get_current_user)):
    left = await pair_hub.leave_session(str(user["_id"]))
    return {"ok": True, "left": left}


@router.websocket("/ws")
async def pair_websocket(
    websocket: WebSocket,
    db=Depends(get_db),
):
    """Real-time authenticated WebSocket for presence, notifications, and Pair Mode sync."""
    # Reject tokens in query strings so JWTs never leak into server/proxy URL logs
    if websocket.query_params.get("token"):
        await websocket.close(code=4401)
        return

    raw_token = ""
    auth_header = websocket.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        raw_token = auth_header[7:].strip()
    if not raw_token:
        raw_token = (websocket.cookies.get(ACCESS_COOKIE_NAME) or "").strip()

    await websocket.accept()

    if not raw_token:
        try:
            first_msg = await asyncio.wait_for(websocket.receive_json(), timeout=5.0)
            if isinstance(first_msg, dict) and first_msg.get("type") == "auth":
                raw_token = str(first_msg.get("token") or "").strip()
        except Exception:
            raw_token = ""

    if not raw_token:
        await websocket.close(code=4401)
        return

    try:
        payload = decode_token(raw_token)
        if payload.get("type") != "access":
            await websocket.close(code=4401)
            return
        if await is_token_revoked(payload, raw_token, db=db):
            await websocket.close(code=4401)
            return
        user_id = payload.get("sub")
        if not user_id or not ObjectId.is_valid(user_id):
            await websocket.close(code=4401)
            return
    except HTTPException:
        await websocket.close(code=4401)
        return

    if db is None:
        await websocket.close(code=1013)
        return

    user = await db.users.find_one(
        {"_id": ObjectId(user_id)},
        {"username": 1, "display_name": 1, "avatar_url": 1, "pair_code": 1, "pairs": 1},
    )
    if not user:
        await websocket.close(code=4401)
        return

    user["_id"] = str(user["_id"])
    user = await ensure_user_pair_code(db, user)
    pair_ids = [str(pid) for pid in (user.get("pairs") or []) if ObjectId.is_valid(str(pid))]
    summary = _lean_user_summary(user, online=True)
    conn_id = uuid.uuid4().hex[:12]

    await pair_hub.register_connection(
        user_id=str(user["_id"]),
        conn_id=conn_id,
        websocket=websocket,
        user_summary=summary,
        pair_ids=pair_ids,
    )

    try:
        active_session = pair_hub.get_session_for_user(str(user["_id"]))
        await websocket.send_json({
            "type": "pair_ws_ready",
            "user": summary,
            "active_session": active_session.to_dict_for(str(user["_id"])) if active_session else None,
            "invites": pair_hub.list_pair_mode_invites_for(str(user["_id"])),
        })

        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")
            if msg_type == "ping":
                await websocket.send_json({
                    "type": "pong",
                    "client_ts": data.get("client_ts"),
                    "client_perf": data.get("client_perf"),
                    "server_time": time.time(),
                })
            elif msg_type == "sync_state":
                await pair_hub.sync_state(str(user["_id"]), data.get("payload") or {})
            elif msg_type == "remote_command":
                cmd = str(data.get("command") or "")
                if cmd:
                    await pair_hub.forward_receiver_command(str(user["_id"]), cmd)
            elif msg_type == "leave_session":
                await pair_hub.leave_session(str(user["_id"]))
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.debug(f"Pair WS closed for {user_id}: {e}")
    finally:
        await pair_hub.unregister_connection(str(user["_id"]), conn_id)
