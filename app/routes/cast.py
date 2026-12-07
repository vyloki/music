"""
Wave - Cast & Wave Connect Routes
Handles LAN device discovery (Chromecast/Google TV & DLNA), pairing codes,
remote playback commands, and real-time Wave Connect WebSocket handoff.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from app.services.cast_service import (
    connect_hub,
    discover_lan_devices,
    get_lan_ip,
    send_dlna_command,
    send_googlecast_command,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/cast", tags=["Cast & Connect"])


class CastCommandRequest(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=128)
    protocol: str = Field(default="wave_connect", max_length=32)
    command: str = Field(..., min_length=1, max_length=32)
    payload: Dict[str, Any] = Field(default_factory=dict)
    sender_device_id: Optional[str] = Field(default=None, max_length=128)


@router.get("/info", summary="Get LAN host info for external Cast & TV devices")
async def cast_info(request: Request):
    """Return LAN IP and reachable base URL so TVs can stream audio when UI runs on localhost."""
    lan_ip = get_lan_ip()
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    scheme = request.url.scheme or "http"
    host_header = (request.headers.get("host") or "").lower()
    is_local = host_header.startswith("localhost") or host_header.startswith("127.0.0.1")

    if is_local and lan_ip and not lan_ip.startswith("127."):
        stream_origin = f"{scheme}://{lan_ip}:{port}" if port not in (80, 443) else f"{scheme}://{lan_ip}"
    else:
        stream_origin = str(request.base_url).rstrip("/")

    lan_base_url = f"http://{lan_ip}:{port}" if port not in (80, 443) else f"http://{lan_ip}"
    return {
        "lan_ip": lan_ip,
        "port": port,
        "lan_base_url": lan_base_url,
        "stream_origin": stream_origin,
    }


@router.get("/devices", summary="Discover Cast, DLNA TV, and Wave Connect devices")
async def list_cast_devices(
    request: Request,
    room: str = Query(default="default", max_length=64),
    exclude_id: Optional[str] = Query(default=None, max_length=128),
    refresh: bool = Query(default=False),
):
    """List available LAN Cast/DLNA devices and connected Wave Connect receivers."""
    lan_devices = await discover_lan_devices(force=refresh)
    connect_devices = connect_hub.list_devices(room=room, exclude_device_id=exclude_id)
    info = await cast_info(request)
    return {
        "lan_base_url": info["lan_base_url"],
        "stream_origin": info["stream_origin"],
        "devices": [*connect_devices, *lan_devices],
        "total": len(connect_devices) + len(lan_devices),
    }


@router.get("/pair/{code}", summary="Look up a Wave Connect TV or app by 4-digit pairing code")
async def lookup_pair_code(code: str):
    """Resolve a 4-digit pairing code displayed on /tv or another Wave instance."""
    device = connect_hub.find_by_pair_code(code)
    if not device:
        raise HTTPException(status_code=404, detail="No active device found with that pairing code")
    return {"device": device}


@router.post("/command", summary="Send playback command to a connected device or DLNA TV")
async def send_cast_command(req: CastCommandRequest):
    """Dispatch play, pause, seek, volume, or track handoff commands."""
    if req.protocol == "googlecast" or req.device_id.startswith("gcast:"):
        res = await send_googlecast_command(req.device_id, req.command, req.payload)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "Google Cast command failed"))
        return res

    if req.protocol == "dlna" or req.device_id.startswith("dlna:"):
        res = await send_dlna_command(req.device_id, req.command, req.payload)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "DLNA command failed"))
        return res

    res = await connect_hub.send_command(
        target_device_id=req.device_id,
        command=req.command,
        payload=req.payload,
        sender_device_id=req.sender_device_id,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "Device offline"))
    return res


@router.websocket("/ws")
async def cast_websocket(
    websocket: WebSocket,
    device_id: Optional[str] = Query(default=None, max_length=128),
    name: str = Query(default="Wave Player", max_length=64),
    device_type: str = Query(default="computer", max_length=32),
    role: str = Query(default="both", max_length=32),
    room: str = Query(default="default", max_length=64),
    code: Optional[str] = Query(default=None, max_length=16),
):
    """Real-time Wave Connect WebSocket channel for TV/desktop/mobile device discovery & sync."""
    await websocket.accept()
    resolved_id = (device_id or "").strip() or f"wave-{uuid.uuid4().hex[:12]}"
    session = await connect_hub.register(
        websocket=websocket,
        device_id=resolved_id,
        name=name,
        device_type=device_type,
        role=role,
        room=room,
        requested_code=code,
    )

    try:
        await websocket.send_json({
            "type": "registered",
            "device": session.to_lean_dict(),
            "devices": connect_hub.list_devices(room=room, exclude_device_id=resolved_id),
        })

        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")

            if msg_type == "state_update":
                await connect_hub.update_state(resolved_id, data.get("state") or {})
            elif msg_type == "command":
                target_id = data.get("target_device_id")
                cmd = data.get("command")
                payload = data.get("payload") or {}
                if target_id and cmd:
                    res = await connect_hub.send_command(
                        target_device_id=target_id,
                        command=cmd,
                        payload=payload,
                        sender_device_id=resolved_id,
                    )
                    if not res.get("ok"):
                        await websocket.send_json({
                            "type": "error",
                            "detail": res.get("error", "Command failed"),
                            "target_device_id": target_id,
                        })
            elif msg_type == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.debug(f"Wave Connect WS closed for {resolved_id}: {e}")
    finally:
        await connect_hub.unregister(resolved_id)
