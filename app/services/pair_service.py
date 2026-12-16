"""
Wave - Pair Listening Service & Real-Time WebSocket Hub
Manages 6-digit pair codes, QR auto-pairing, pair requests/notifications,
online presence tracking, synchronized Pair Mode playback, and Sender/Receiver role swaps.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId
from fastapi import HTTPException, WebSocket, status

from app.routes.auth import ensure_user_pair_code
from app.utils.db import to_object_id
from app.utils.qr import generate_qr_svg

logger = logging.getLogger(__name__)

_PAIR_CODE_RE = re.compile(r"^\d{6}$")
_INVITE_TTL_SECONDS = 300.0


def validate_pair_code(raw_code: str) -> str:
    """Validate a 6-digit numeric pair ID."""
    cleaned = re.sub(r"\s+", "", str(raw_code or ""))
    if not _PAIR_CODE_RE.match(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Pair ID must be a 6-digit number",
        )
    return cleaned


def _sanitize_sync_track(raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Keep only safe, lean track fields for real-time pair playback sync."""
    if not isinstance(raw, dict):
        return None
    video_id = str(raw.get("video_id") or raw.get("id") or "").strip()
    if not video_id or len(video_id) > 128:
        return None
    # Local files on one device cannot be streamed by another device
    if raw.get("isLocal"):
        return None
    try:
        duration = max(0, int(raw.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0

    thumb = str(raw.get("thumbnail") or raw.get("album_art") or "").strip()[:512]
    return {
        "id": video_id,
        "video_id": video_id,
        "title": str(raw.get("title") or raw.get("track_name") or "Song").strip()[:200],
        "track_name": str(raw.get("track_name") or raw.get("title") or "Song").strip()[:200],
        "artist": str(raw.get("artist") or "").strip()[:200],
        "movie": str(raw.get("movie") or "").strip()[:200],
        "language": str(raw.get("language") or "").strip()[:64],
        "thumbnail": thumb,
        "album_art": thumb,
        "duration": duration,
        "is_extracted": bool(raw.get("is_extracted") or video_id.startswith("ext_")),
    }


def _lean_user_summary(user_doc: Dict[str, Any], online: bool = False) -> Dict[str, Any]:
    """Return lean user metadata for pairs lists and notifications."""
    uid = str(user_doc.get("_id") or user_doc.get("id") or "")
    username = str(user_doc.get("username") or "")
    display_name = str(user_doc.get("display_name") or username or "Listener")
    return {
        "id": uid,
        "username": username,
        "display_name": display_name,
        "avatar_url": user_doc.get("avatar_url"),
        "pair_code": user_doc.get("pair_code"),
        "online": bool(online),
    }


@dataclass
class PairModeInvite:
    invite_id: str
    from_user: Dict[str, Any]
    to_user_id: str
    created_at: float = field(default_factory=time.time)

    def is_expired(self) -> bool:
        return (time.time() - self.created_at) > _INVITE_TTL_SECONDS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.invite_id,
            "invite_id": self.invite_id,
            "type": "pair_mode",
            "from_user": self.from_user,
            "to_user_id": self.to_user_id,
            "created_at": datetime.fromtimestamp(self.created_at, tz=timezone.utc).isoformat(),
        }


@dataclass
class PairSession:
    session_id: str
    sender_id: str
    receiver_id: str
    users_meta: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    current_track: Optional[Dict[str, Any]] = None
    next_track: Optional[Dict[str, Any]] = None
    is_playing: bool = False
    is_buffering: bool = False
    position: float = 0.0
    updated_at: float = field(default_factory=time.time)
    sync_seq: int = 0
    pending_swap_from: Optional[str] = None

    def role_for(self, user_id: str) -> Optional[str]:
        if user_id == self.sender_id:
            return "sender"
        if user_id == self.receiver_id:
            return "receiver"
        return None

    def partner_for(self, user_id: str) -> Optional[Dict[str, Any]]:
        partner_id = self.receiver_id if user_id == self.sender_id else self.sender_id
        return self.users_meta.get(partner_id)

    def current_position_estimate(self, at_time: Optional[float] = None) -> float:
        now = time.time() if at_time is None else float(at_time)
        pos = max(0.0, float(self.position or 0.0))
        if self.is_playing and not self.is_buffering and self.updated_at:
            pos += max(0.0, now - self.updated_at)
        if self.current_track and self.current_track.get("duration"):
            dur = float(self.current_track["duration"])
            if dur > 0:
                pos = min(pos, dur)
        return round(pos, 3)

    def to_dict_for(self, user_id: str) -> Dict[str, Any]:
        role = self.role_for(user_id)
        now = time.time()
        return {
            "session_id": self.session_id,
            "role": role,
            "sender_id": self.sender_id,
            "receiver_id": self.receiver_id,
            "partner": self.partner_for(user_id),
            "current_track": self.current_track,
            "next_track": self.next_track,
            "is_playing": self.is_playing,
            "is_buffering": self.is_buffering,
            "position": self.current_position_estimate(at_time=now),
            "sync_seq": self.sync_seq,
            "pending_swap_from": self.pending_swap_from,
            "server_time": now,
        }


class PairHub:
    """Thread/async-safe real-time hub for online presence, Pair Mode invites, and active sessions."""

    def __init__(self) -> None:
        self._connections: Dict[str, Dict[str, WebSocket]] = {}
        self._user_meta: Dict[str, Dict[str, Any]] = {}
        self._user_pair_ids: Dict[str, List[str]] = {}
        self._invites: Dict[str, PairModeInvite] = {}
        self._sessions: Dict[str, PairSession] = {}
        self._user_session: Dict[str, str] = {}
        self._lock = asyncio.Lock()

    def is_user_online(self, user_id: str) -> bool:
        conns = self._connections.get(str(user_id))
        return bool(conns and len(conns) > 0)

    def get_session_for_user(self, user_id: str) -> Optional[PairSession]:
        sid = self._user_session.get(str(user_id))
        if not sid:
            return None
        return self._sessions.get(sid)

    async def register_connection(
        self,
        user_id: str,
        conn_id: str,
        websocket: WebSocket,
        user_summary: Dict[str, Any],
        pair_ids: List[str],
    ) -> None:
        was_online = False
        async with self._lock:
            was_online = bool(self._connections.get(user_id))
            self._connections.setdefault(user_id, {})[conn_id] = websocket
            self._user_meta[user_id] = user_summary
            self._user_pair_ids[user_id] = list(pair_ids)

        if not was_online:
            await self._broadcast_presence(user_id, True, pair_ids)

    async def unregister_connection(self, user_id: str, conn_id: str) -> None:
        went_offline = False
        pair_ids: List[str] = []
        async with self._lock:
            conns = self._connections.get(user_id)
            if conns:
                conns.pop(conn_id, None)
                if not conns:
                    self._connections.pop(user_id, None)
                    went_offline = True
                    pair_ids = list(self._user_pair_ids.get(user_id, []))

        if went_offline:
            await self._broadcast_presence(user_id, False, pair_ids)

    async def update_user_pair_ids(self, user_id: str, pair_ids: List[str]) -> None:
        async with self._lock:
            self._user_pair_ids[user_id] = list(pair_ids)

    async def _send_to_user(self, user_id: str, payload: Dict[str, Any]) -> int:
        async with self._lock:
            conns = list((self._connections.get(str(user_id)) or {}).items())

        sent = 0
        dead: List[str] = []
        for conn_id, ws in conns:
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception:
                dead.append(conn_id)

        if dead:
            async with self._lock:
                user_conns = self._connections.get(str(user_id))
                if user_conns:
                    for cid in dead:
                        user_conns.pop(cid, None)
                    if not user_conns:
                        self._connections.pop(str(user_id), None)
        return sent

    async def _broadcast_presence(self, user_id: str, online: bool, pair_ids: List[str]) -> None:
        if not pair_ids:
            return
        payload = {"type": "pair_presence", "user_id": user_id, "online": online}
        for friend_id in pair_ids:
            await self._send_to_user(friend_id, payload)

    def _prune_expired_invites_locked(self) -> None:
        expired = [iid for iid, inv in self._invites.items() if inv.is_expired()]
        for iid in expired:
            self._invites.pop(iid, None)

    def list_pair_mode_invites_for(self, user_id: str) -> List[Dict[str, Any]]:
        uid = str(user_id)
        result: List[Dict[str, Any]] = []
        expired_ids: List[str] = []
        for iid, inv in list(self._invites.items()):
            if inv.is_expired():
                expired_ids.append(iid)
            elif inv.to_user_id == uid:
                result.append(inv.to_dict())
        for iid in expired_ids:
            self._invites.pop(iid, None)
        result.sort(key=lambda x: x["created_at"], reverse=True)
        return result

    async def create_pair_mode_invite(
        self,
        from_user_summary: Dict[str, Any],
        to_user_id: str,
    ) -> PairModeInvite:
        from_id = str(from_user_summary["id"])
        to_id = str(to_user_id)

        async with self._lock:
            self._prune_expired_invites_locked()
            if not self.is_user_online(to_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="User is currently offline",
                )
            if from_id in self._user_session:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Exit your current Pair session before starting a new one",
                )
            if to_id in self._user_session:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This friend is already in an active Pair session",
                )

            # Replace any existing invite between the same sender -> receiver
            existing_ids = [
                iid for iid, inv in self._invites.items()
                if inv.from_user.get("id") == from_id and inv.to_user_id == to_id
            ]
            for iid in existing_ids:
                self._invites.pop(iid, None)

            invite = PairModeInvite(
                invite_id=f"pm_{uuid.uuid4().hex[:12]}",
                from_user=from_user_summary,
                to_user_id=to_id,
            )
            self._invites[invite.invite_id] = invite

        await self._send_to_user(to_id, {
            "type": "pair_mode_invite",
            "invite": invite.to_dict(),
        })
        return invite

    async def respond_pair_mode_invite(
        self,
        invite_id: str,
        responder_summary: Dict[str, Any],
        accept: bool,
    ) -> Tuple[Optional[PairSession], Optional[Dict[str, Any]]]:
        responder_id = str(responder_summary["id"])
        async with self._lock:
            self._prune_expired_invites_locked()
            invite = self._invites.get(invite_id)
            if not invite or invite.to_user_id != responder_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Pair Mode invite not found or expired",
                )

            self._invites.pop(invite_id, None)
            from_user = invite.from_user
            sender_id = str(from_user["id"])

            if not accept:
                session = None
            else:
                if sender_id in self._user_session or responder_id in self._user_session:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="One of the users is already in an active Pair session",
                    )
                if not self.is_user_online(sender_id):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Sender is no longer online",
                    )

                session_id = f"ps_{uuid.uuid4().hex[:12]}"
                session = PairSession(
                    session_id=session_id,
                    sender_id=sender_id,
                    receiver_id=responder_id,
                    users_meta={
                        sender_id: from_user,
                        responder_id: responder_summary,
                    },
                )
                self._sessions[session_id] = session
                self._user_session[sender_id] = session_id
                self._user_session[responder_id] = session_id

                # Clear any other pending invites involving either user
                stale = [
                    iid for iid, inv in self._invites.items()
                    if inv.to_user_id in (sender_id, responder_id)
                    or inv.from_user.get("id") in (sender_id, responder_id)
                ]
                for iid in stale:
                    self._invites.pop(iid, None)

        if not accept:
            await self._send_to_user(sender_id, {
                "type": "pair_mode_declined",
                "by_user": responder_summary,
                "invite_id": invite_id,
            })
            await self._send_to_user(responder_id, {
                "type": "pair_notifications_updated",
            })
            return None, from_user

        await self._send_to_user(sender_id, {
            "type": "pair_session_started",
            "session": session.to_dict_for(sender_id),
        })
        await self._send_to_user(responder_id, {
            "type": "pair_session_started",
            "session": session.to_dict_for(responder_id),
        })
        return session, from_user

    async def sync_state(self, user_id: str, payload: Dict[str, Any]) -> Optional[PairSession]:
        uid = str(user_id)
        async with self._lock:
            session = self.get_session_for_user(uid)
            if not session:
                return None
            if session.sender_id != uid:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only the Sender can broadcast playback state",
                )

            now = time.time()
            # Freeze current estimate before mutating flags if position wasn't explicitly sent
            if "position" not in payload or payload.get("position") is None:
                session.position = session.current_position_estimate(at_time=now)

            if "track" in payload:
                track = _sanitize_sync_track(payload.get("track"))
                if track is not None:
                    session.current_track = track
                elif payload.get("track") is None:
                    session.current_track = None

            if "next_track" in payload:
                next_t = _sanitize_sync_track(payload.get("next_track"))
                session.next_track = next_t

            if "is_buffering" in payload:
                session.is_buffering = bool(payload.get("is_buffering"))
            elif "is_playing" in payload and bool(payload.get("is_playing")):
                session.is_buffering = False

            if "is_playing" in payload:
                session.is_playing = False if session.is_buffering else bool(payload.get("is_playing"))

            if "position" in payload and payload.get("position") is not None:
                try:
                    session.position = max(0.0, float(payload.get("position")))
                except (TypeError, ValueError):
                    pass

            # Account for Sender -> Server transit latency when Sender supplies calibrated server time
            effective_ts = now
            if "sent_at" in payload and payload.get("sent_at") is not None:
                try:
                    sent_at = float(payload.get("sent_at"))
                    if (now - 5.0) <= sent_at <= now:
                        effective_ts = sent_at
                except (TypeError, ValueError):
                    pass

            session.updated_at = effective_ts
            session.sync_seq += 1
            receiver_id = session.receiver_id
            receiver_view = session.to_dict_for(receiver_id)

        await self._send_to_user(receiver_id, {
            "type": "pair_sync_state",
            "session": receiver_view,
        })
        return session

    async def forward_receiver_command(self, user_id: str, command: str) -> None:
        uid = str(user_id)
        allowed = {"play", "pause", "toggle_play", "next", "previous"}
        if command not in allowed:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsupported pair playback command",
            )

        async with self._lock:
            session = self.get_session_for_user(uid)
            if not session:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No active Pair session")
            if session.receiver_id != uid:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only Receiver sends remote commands")
            sender_id = session.sender_id

        await self._send_to_user(sender_id, {
            "type": "pair_remote_command",
            "command": command,
            "from_user_id": uid,
        })

    async def request_sender_swap(self, user_id: str) -> Dict[str, Any]:
        uid = str(user_id)
        async with self._lock:
            session = self.get_session_for_user(uid)
            if not session:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No active Pair session")
            if session.receiver_id != uid:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You are already the Sender")
            session.pending_swap_from = uid
            sender_id = session.sender_id
            from_user = session.users_meta.get(uid)
            sender_view = session.to_dict_for(sender_id)

        await self._send_to_user(sender_id, {
            "type": "pair_swap_request",
            "from_user": from_user,
            "session": sender_view,
        })
        return {"ok": True, "pending_swap_from": uid}

    async def respond_sender_swap(self, user_id: str, accept: bool) -> Dict[str, Any]:
        uid = str(user_id)
        async with self._lock:
            session = self.get_session_for_user(uid)
            if not session:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No active Pair session")
            if session.sender_id != uid:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only current Sender can approve swap")
            if not session.pending_swap_from:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No pending Sender swap request")

            receiver_id = session.receiver_id
            sender_meta = session.users_meta.get(uid)
            session.pending_swap_from = None

            if accept:
                session.sender_id, session.receiver_id = receiver_id, uid
                new_sender_id = session.sender_id
                new_receiver_id = session.receiver_id
                view_new_sender = session.to_dict_for(new_sender_id)
                view_new_receiver = session.to_dict_for(new_receiver_id)
            else:
                view_new_sender = None
                view_new_receiver = None

        if accept:
            await self._send_to_user(new_sender_id, {
                "type": "pair_role_swapped",
                "session": view_new_sender,
            })
            await self._send_to_user(new_receiver_id, {
                "type": "pair_role_swapped",
                "session": view_new_receiver,
            })
            return {"ok": True, "swapped": True, "session": view_new_receiver}

        await self._send_to_user(receiver_id, {
            "type": "pair_swap_declined",
            "by_user": sender_meta,
        })
        return {"ok": True, "swapped": False}

    async def leave_session(self, user_id: str) -> bool:
        uid = str(user_id)
        partner_id: Optional[str] = None
        session_id: Optional[str] = None

        async with self._lock:
            sid = self._user_session.get(uid)
            if not sid:
                return False
            session = self._sessions.pop(sid, None)
            if session:
                session_id = sid
                partner_id = session.receiver_id if session.sender_id == uid else session.sender_id
                self._user_session.pop(session.sender_id, None)
                self._user_session.pop(session.receiver_id, None)
            else:
                self._user_session.pop(uid, None)

        if partner_id:
            await self._send_to_user(partner_id, {
                "type": "pair_session_ended",
                "session_id": session_id,
                "by_user_id": uid,
            })
        return True

    def reset(self) -> None:
        """Clear in-memory hub state (used in isolated unit tests)."""
        self._connections.clear()
        self._user_meta.clear()
        self._user_pair_ids.clear()
        self._invites.clear()
        self._sessions.clear()
        self._user_session.clear()


pair_hub = PairHub()


async def get_pairs_overview(db, user: dict, origin_url: str) -> Dict[str, Any]:
    """Return current user's 6-digit pair ID, scannable QR SVG, sorted online/offline pairs, and active session."""
    user = await ensure_user_pair_code(db, user)
    uid = str(user["_id"])
    pair_code = user.get("pair_code") or ""
    clean_origin = (origin_url or "").rstrip("/")
    qr_url = f"{clean_origin}/#pair-scan?code={pair_code}" if clean_origin else f"#pair-scan?code={pair_code}"
    qr_svg = generate_qr_svg(qr_url, size_px=152)

    raw_pair_ids = [str(pid) for pid in (user.get("pairs") or []) if ObjectId.is_valid(str(pid))]
    await pair_hub.update_user_pair_ids(uid, raw_pair_ids)

    friends: List[Dict[str, Any]] = []
    if db is not None and raw_pair_ids:
        pair_oids = [ObjectId(pid) for pid in raw_pair_ids]
        cursor = db.users.find(
            {"_id": {"$in": pair_oids}},
            {"username": 1, "display_name": 1, "avatar_url": 1, "pair_code": 1},
        )
        docs = await cursor.to_list(200)
        for doc in docs:
            fid = str(doc["_id"])
            friends.append(_lean_user_summary(doc, online=pair_hub.is_user_online(fid)))

    # Sort online friends at the top, offline friends below
    friends.sort(key=lambda f: (0 if f["online"] else 1, (f.get("display_name") or f.get("username") or "").lower()))

    session = pair_hub.get_session_for_user(uid)
    return {
        "me": _lean_user_summary(user, online=pair_hub.is_user_online(uid)),
        "pair_code": pair_code,
        "qr_url": qr_url,
        "qr_svg": qr_svg,
        "pairs": friends,
        "active_session": session.to_dict_for(uid) if session else None,
    }


async def send_pair_request(db, from_user: dict, raw_target_code: str) -> Dict[str, Any]:
    """Validate 6-digit ID exists and send a pair request notification to that user."""
    if db is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database service unavailable")

    target_code = validate_pair_code(raw_target_code)
    from_user = await ensure_user_pair_code(db, from_user)
    from_id = str(from_user["_id"])

    target = await db.users.find_one(
        {"pair_code": target_code},
        {"username": 1, "display_name": 1, "avatar_url": 1, "pair_code": 1, "pairs": 1},
    )
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No user found with this 6-digit ID")

    to_id = str(target["_id"])
    if to_id == from_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot send a pair request to yourself")

    existing_pairs = {str(p) for p in (from_user.get("pairs") or [])}
    if to_id in existing_pairs:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This user is already in your pairs list")

    # If the target already sent us a pending request, connect both immediately
    reverse_req = await db.pair_requests.find_one(
        {"from_user_id": to_id, "to_user_id": from_id, "status": "pending"}
    )
    if reverse_req:
        await _link_users_bidirectional(db, from_id, to_id)
        await db.pair_requests.delete_many({
            "$or": [
                {"from_user_id": from_id, "to_user_id": to_id},
                {"from_user_id": to_id, "to_user_id": from_id},
            ]
        })
        await pair_hub._send_to_user(to_id, {"type": "pairs_updated"})
        await pair_hub._send_to_user(from_id, {"type": "pairs_updated"})
        return {
            "ok": True,
            "auto_connected": True,
            "message": f"Connected with {target.get('display_name') or target.get('username')}",
            "target": _lean_user_summary(target, online=pair_hub.is_user_online(to_id)),
        }

    already_sent = await db.pair_requests.find_one(
        {"from_user_id": from_id, "to_user_id": to_id, "status": "pending"}
    )
    if already_sent:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Pair request already sent")

    req_doc = {
        "from_user_id": from_id,
        "to_user_id": to_id,
        "status": "pending",
        "created_at": datetime.now(timezone.utc),
    }
    res = await db.pair_requests.insert_one(req_doc)

    await pair_hub._send_to_user(to_id, {
        "type": "pair_request_received",
        "request": {
            "id": str(res.inserted_id),
            "from_user": _lean_user_summary(from_user, online=True),
        },
    })

    return {
        "ok": True,
        "auto_connected": False,
        "request_id": str(res.inserted_id),
        "message": f"Pair request sent to {target.get('display_name') or target.get('username')}",
        "target": _lean_user_summary(target, online=pair_hub.is_user_online(to_id)),
    }


async def _link_users_bidirectional(db, user_a_id: str, user_b_id: str) -> None:
    """Atomically add each user to the other's pairs list."""
    oid_a = to_object_id(user_a_id, "user_id")
    oid_b = to_object_id(user_b_id, "user_id")
    await db.users.update_one({"_id": oid_a}, {"$addToSet": {"pairs": user_b_id}})
    await db.users.update_one({"_id": oid_b}, {"$addToSet": {"pairs": user_a_id}})


async def qr_auto_connect(db, current_user: dict, raw_target_code: str) -> Dict[str, Any]:
    """Automatically add both users to each other's pairs list when one scans the other's QR code."""
    if db is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database service unavailable")

    target_code = validate_pair_code(raw_target_code)
    current_user = await ensure_user_pair_code(db, current_user)
    me_id = str(current_user["_id"])

    target = await db.users.find_one(
        {"pair_code": target_code},
        {"username": 1, "display_name": 1, "avatar_url": 1, "pair_code": 1},
    )
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No user found for this QR code")

    target_id = str(target["_id"])
    if target_id == me_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot scan your own QR code")

    await _link_users_bidirectional(db, me_id, target_id)
    await db.pair_requests.delete_many({
        "$or": [
            {"from_user_id": me_id, "to_user_id": target_id},
            {"from_user_id": target_id, "to_user_id": me_id},
        ]
    })

    target_summary = _lean_user_summary(target, online=pair_hub.is_user_online(target_id))
    me_summary = _lean_user_summary(current_user, online=True)

    await pair_hub._send_to_user(target_id, {
        "type": "pairs_updated",
        "added_user": me_summary,
    })
    await pair_hub._send_to_user(me_id, {
        "type": "pairs_updated",
        "added_user": target_summary,
    })

    return {
        "ok": True,
        "friend": target_summary,
        "message": f"{target_summary['display_name']} added to your pairs list",
    }


async def list_notifications(db, user: dict) -> Dict[str, Any]:
    """Return pending Pair Mode invites (shown first/above) and Pair-add requests."""
    uid = str(user["_id"])
    pair_mode_invites = pair_hub.list_pair_mode_invites_for(uid)

    pair_requests: List[Dict[str, Any]] = []
    if db is not None:
        cursor = db.pair_requests.find({"to_user_id": uid, "status": "pending"}).sort("created_at", -1)
        docs = await cursor.to_list(100)
        from_oids = [ObjectId(d["from_user_id"]) for d in docs if ObjectId.is_valid(str(d.get("from_user_id")))]
        senders_map: Dict[str, Dict[str, Any]] = {}
        if from_oids:
            u_cursor = db.users.find(
                {"_id": {"$in": from_oids}},
                {"username": 1, "display_name": 1, "avatar_url": 1, "pair_code": 1},
            )
            for u in await u_cursor.to_list(100):
                senders_map[str(u["_id"])] = _lean_user_summary(u, online=pair_hub.is_user_online(str(u["_id"])))

        for d in docs:
            fid = str(d.get("from_user_id") or "")
            sender = senders_map.get(fid)
            if not sender:
                continue
            created = d.get("created_at")
            pair_requests.append({
                "id": str(d["_id"]),
                "type": "pair_request",
                "from_user": sender,
                "created_at": created.isoformat() if hasattr(created, "isoformat") else str(created or ""),
            })

    session = pair_hub.get_session_for_user(uid)
    swap_request = None
    if session and session.sender_id == uid and session.pending_swap_from:
        swap_request = {
            "session_id": session.session_id,
            "from_user": session.users_meta.get(session.pending_swap_from),
        }

    return {
        "pair_mode_invites": pair_mode_invites,
        "pair_requests": pair_requests,
        "swap_request": swap_request,
        "total_count": len(pair_mode_invites) + len(pair_requests) + (1 if swap_request else 0),
    }


async def respond_pair_request(db, current_user: dict, request_id: str, accept: bool) -> Dict[str, Any]:
    """Accept or decline a pending pair-add request notification."""
    if db is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database service unavailable")

    req_oid = to_object_id(request_id, "request_id")
    me_id = str(current_user["_id"])

    req_doc = await db.pair_requests.find_one_and_delete(
        {"_id": req_oid, "to_user_id": me_id, "status": "pending"}
    )
    if not req_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pair request notification not found")

    from_id = str(req_doc.get("from_user_id") or "")
    if not accept:
        await pair_hub._send_to_user(me_id, {"type": "pair_notifications_updated"})
        return {"ok": True, "accepted": False, "message": "Pair request declined"}

    if not ObjectId.is_valid(from_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid sender user ID")

    await _link_users_bidirectional(db, me_id, from_id)
    # Remove any reverse duplicate request between the two users
    await db.pair_requests.delete_many({
        "$or": [
            {"from_user_id": me_id, "to_user_id": from_id},
            {"from_user_id": from_id, "to_user_id": me_id},
        ]
    })

    await pair_hub._send_to_user(from_id, {"type": "pairs_updated"})
    await pair_hub._send_to_user(me_id, {"type": "pairs_updated"})
    await pair_hub._send_to_user(me_id, {"type": "pair_notifications_updated"})

    return {"ok": True, "accepted": True, "message": "Added to pairs list"}


async def invite_online_pair_to_mode(db, current_user: dict, target_user_id: str) -> Dict[str, Any]:
    """Send a Pair Mode join notification to an online friend in the user's pairs list."""
    target_oid = to_object_id(target_user_id, "user_id")
    me_id = str(current_user["_id"])
    target_id = str(target_oid)

    if target_id == me_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot invite yourself")

    existing_pairs = {str(p) for p in (current_user.get("pairs") or [])}
    if target_id not in existing_pairs:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User is not in your pairs list")

    current_user = await ensure_user_pair_code(db, current_user)
    from_summary = _lean_user_summary(current_user, online=True)
    invite = await pair_hub.create_pair_mode_invite(from_summary, target_id)
    return {"ok": True, "invite": invite.to_dict()}
