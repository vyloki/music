"""
Wave - Cast & Wave Connect Service
Provides LAN device discovery (Google Cast mDNS + UPnP/DLNA SSDP),
DLNA MediaRenderer SOAP control, and Wave Connect WebSocket multi-device handoff.
"""

from __future__ import annotations

import asyncio
import logging
import random
import socket
import struct
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set
from fastapi import WebSocket

from app.services.http_client import get_http_client
from app.utils.cache import TTLCache

logger = logging.getLogger(__name__)

# Short-lived caches for LAN discovery and local IP resolution
_lan_ip_cache = TTLCache(maxsize=2, default_ttl=60.0)
_discovery_cache = TTLCache(maxsize=4, default_ttl=10.0)


def get_lan_ip() -> str:
    """Resolve the host's active LAN IPv4 address for TV / Chromecast stream URLs."""
    cached = _lan_ip_cache.get("lan_ip")
    if cached:
        return cached

    ip = "127.0.0.1"
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.2)
        # Does not transmit packets; asks OS routing table which interface reaches public IP
        sock.connect(("8.8.8.8", 80))
        candidate = sock.getsockname()[0]
        if candidate and not candidate.startswith("127."):
            ip = candidate
    except Exception:
        try:
            candidate = socket.gethostbyname(socket.gethostname())
            if candidate and not candidate.startswith("127."):
                ip = candidate
        except Exception:
            pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    _lan_ip_cache.set("lan_ip", ip, ttl=60.0)
    return ip


# =============================================================================
# Pure-Python Async mDNS (_googlecast._tcp.local) & SSDP (UPnP/DLNA) Discovery
# =============================================================================

def _encode_dns_name(name: str) -> bytes:
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def _build_mdns_ptr_query(service_name: str) -> bytes:
    """Build a minimal DNS-SD PTR query packet for mDNS multicast."""
    header = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    question = _encode_dns_name(service_name) + struct.pack(">HH", 12, 1)  # PTR (12), IN (1)
    return header + question


def _read_dns_name(data: bytes, offset: int) -> tuple[str, int]:
    labels: List[str] = []
    jumped = False
    orig_offset = offset
    seen_ptrs: Set[int] = set()

    while offset < len(data):
        length = data[offset]
        if length == 0:
            offset += 1
            break
        if (length & 0xC0) == 0xC0:
            if offset + 1 >= len(data):
                break
            ptr = ((length & 0x3F) << 8) | data[offset + 1]
            if ptr in seen_ptrs or ptr >= len(data):
                break
            seen_ptrs.add(ptr)
            if not jumped:
                orig_offset = offset + 2
            jumped = True
            offset = ptr
            continue
        offset += 1
        labels.append(data[offset:offset + length].decode("utf-8", errors="replace"))
        offset += length

    return ".".join(labels), (orig_offset if jumped else offset)


def _parse_mdns_response(data: bytes, records_acc: Dict[str, Any]) -> None:
    """Extract PTR, SRV, TXT, and A records from an mDNS response packet."""
    if len(data) < 12:
        return
    _, _, qdcount, ancount, nscount, arcount = struct.unpack(">HHHHHH", data[:12])
    offset = 12

    for _ in range(qdcount):
        _, offset = _read_dns_name(data, offset)
        offset += 4
        if offset > len(data):
            return

    total_rr = ancount + nscount + arcount
    for _ in range(total_rr):
        if offset >= len(data):
            break
        name, offset = _read_dns_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, _rclass, _ttl, rdlength = struct.unpack(">HHIH", data[offset:offset + 10])
        offset += 10
        rdata_start = offset
        rdata_end = offset + rdlength
        if rdata_end > len(data):
            break

        lname = name.lower()
        if rtype == 12:  # PTR
            target, _ = _read_dns_name(data, rdata_start)
            if "_googlecast._tcp" in lname:
                records_acc["ptrs"].add(target)
        elif rtype == 33 and rdlength >= 6:  # SRV
            _prio, _weight, port = struct.unpack(">HHH", data[rdata_start:rdata_start + 6])
            target, _ = _read_dns_name(data, rdata_start + 6)
            records_acc["srvs"][lname] = {"port": port, "target": target.lower()}
        elif rtype == 16:  # TXT
            txt_map: Dict[str, str] = {}
            pos = rdata_start
            while pos < rdata_end:
                slen = data[pos]
                pos += 1
                if pos + slen > rdata_end:
                    break
                entry = data[pos:pos + slen].decode("utf-8", errors="replace")
                pos += slen
                if "=" in entry:
                    k, v = entry.split("=", 1)
                    txt_map[k] = v
            records_acc["txts"][lname] = txt_map
        elif rtype == 1 and rdlength == 4:  # A
            ip = socket.inet_ntoa(data[rdata_start:rdata_end])
            records_acc["addrs"][lname] = ip

        offset = rdata_end


class _MulticastCollectorProtocol(asyncio.DatagramProtocol):
    def __init__(self, on_packet):
        self.on_packet = on_packet
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data: bytes, addr):
        try:
            self.on_packet(data, addr)
        except Exception:
            pass

    def error_received(self, exc):
        pass


async def discover_googlecast_mdns(timeout: float = 1.2) -> List[Dict[str, Any]]:
    """Discover Chromecast / Google TV devices via async mDNS multicast."""
    records: Dict[str, Any] = {
        "ptrs": set(),
        "srvs": {},
        "txts": {},
        "addrs": {},
    }

    loop = asyncio.get_running_loop()
    transport = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.setblocking(False)
        sock.bind(("", 0))

        transport, _ = await loop.create_datagram_endpoint(
            lambda: _MulticastCollectorProtocol(lambda data, _addr: _parse_mdns_response(data, records)),
            sock=sock,
        )
        query = _build_mdns_ptr_query("_googlecast._tcp.local")
        transport.sendto(query, ("224.0.0.251", 5353))
        await asyncio.sleep(timeout)
    except Exception as e:
        logger.debug(f"mDNS Google Cast discovery skipped: {e}")
        return []
    finally:
        if transport is not None:
            transport.close()

    devices: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    # Collect from PTRs or TXT/SRV entries matching _googlecast._tcp.local
    candidate_instances = set(records["ptrs"])
    for k in list(records["srvs"].keys()) + list(records["txts"].keys()):
        if "_googlecast._tcp.local" in k and not k.startswith("_googlecast._tcp.local"):
            candidate_instances.add(k)

    for inst in candidate_instances:
        key = inst.lower()
        srv = records["srvs"].get(key, {})
        txt = records["txts"].get(key, {})
        target = srv.get("target", "")
        ip = records["addrs"].get(target)
        if not ip and txt.get("id"):
            # Fallback: try matching any A record whose hostname starts with instance prefix
            for host_key, addr in records["addrs"].items():
                if txt["id"][:8].lower() in host_key:
                    ip = addr
                    break
        if not ip:
            continue

        cast_id = txt.get("id") or f"cast-{ip}"
        if cast_id in seen_ids:
            continue
        seen_ids.add(cast_id)

        friendly_name = txt.get("fn") or inst.split(".")[0] or f"Chromecast ({ip})"
        model = txt.get("md") or "Google Cast"
        devices.append({
            "id": f"gcast:{cast_id}",
            "name": friendly_name,
            "type": "tv" if "tv" in model.lower() or "chromecast" in model.lower() else "speaker",
            "protocol": "googlecast",
            "protocol_label": "Google Cast",
            "host": ip,
            "port": srv.get("port", 8009),
            "model": model,
            "status": "available",
            "is_playing": False,
            "can_control_server": False,  # Browser Cast SDK handles media session; server exposes discovery
        })

    return devices


def _parse_ssdp_headers(raw_text: str) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    for line in raw_text.splitlines()[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return headers


async def _fetch_upnp_description(location: str) -> Optional[Dict[str, Any]]:
    """Fetch UPnP/DLNA device XML description to get friendlyName and AVTransport control URL."""
    try:
        client = get_http_client()
        resp = await client.get(location, timeout=1.2)
        if resp.status_code != 200 or not resp.text:
            return None

        root = ET.fromstring(resp.text)
        # Strip namespaces for resilient XML traversal
        for elem in root.iter():
            if "}" in elem.tag:
                elem.tag = elem.tag.split("}", 1)[1]

        device_el = root.find(".//device")
        if device_el is None:
            return None

        friendly_name = (device_el.findtext("friendlyName") or "").strip()
        model_name = (device_el.findtext("modelName") or "Smart TV").strip()
        udn = (device_el.findtext("UDN") or location).strip()

        av_control_url = None
        rc_control_url = None
        parsed_loc = urllib.parse.urlparse(location)
        base_url = f"{parsed_loc.scheme}://{parsed_loc.netloc}"

        for svc in device_el.findall(".//service"):
            st = (svc.findtext("serviceType") or "").lower()
            ctrl = (svc.findtext("controlURL") or "").strip()
            if not ctrl:
                continue
            full_ctrl = urllib.parse.urljoin(base_url + "/", ctrl.lstrip("/")) if not ctrl.startswith("http") else ctrl
            if "avtransport" in st:
                av_control_url = full_ctrl
            elif "renderingcontrol" in st:
                rc_control_url = full_ctrl

        if not friendly_name and not av_control_url:
            return None

        return {
            "udn": udn,
            "name": friendly_name or model_name,
            "model": model_name,
            "host": parsed_loc.hostname or "",
            "port": parsed_loc.port or 80,
            "location": location,
            "av_control_url": av_control_url,
            "rc_control_url": rc_control_url,
        }
    except Exception:
        return None


async def discover_ssdp_devices(timeout: float = 1.2) -> List[Dict[str, Any]]:
    """Discover UPnP/DLNA MediaRenderers and DIAL Smart TVs on the LAN via SSDP."""
    locations: Dict[str, str] = {}

    def on_packet(data: bytes, _addr):
        text = data.decode("utf-8", errors="replace")
        hdrs = _parse_ssdp_headers(text)
        loc = hdrs.get("location")
        st = hdrs.get("st", "")
        if loc and loc not in locations:
            locations[loc] = st

    loop = asyncio.get_running_loop()
    transport = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setblocking(False)
        sock.bind(("", 0))

        transport, _ = await loop.create_datagram_endpoint(
            lambda: _MulticastCollectorProtocol(on_packet),
            sock=sock,
        )

        for search_target in (
            "urn:schemas-upnp-org:device:MediaRenderer:1",
            "urn:dial-multiscreen-org:service:dial:1",
        ):
            msg = (
                "M-SEARCH * HTTP/1.1\r\n"
                "HOST: 239.255.255.250:1900\r\n"
                'MAN: "ssdp:discover"\r\n'
                "MX: 1\r\n"
                f"ST: {search_target}\r\n\r\n"
            ).encode("utf-8")
            transport.sendto(msg, ("239.255.255.250", 1900))

        await asyncio.sleep(timeout)
    except Exception as e:
        logger.debug(f"SSDP discovery skipped: {e}")
        return []
    finally:
        if transport is not None:
            transport.close()

    if not locations:
        return []

    descs = await asyncio.gather(
        *[_fetch_upnp_description(loc) for loc in list(locations.keys())[:12]],
        return_exceptions=True,
    )

    devices: List[Dict[str, Any]] = []
    seen_udns: Set[str] = set()
    for desc in descs:
        if not isinstance(desc, dict):
            continue
        if not desc.get("av_control_url"):
            # Only expose devices that can actually accept media playback via UPnP AVTransport
            continue
        udn = desc["udn"]
        if udn in seen_udns:
            continue
        seen_udns.add(udn)

        dev_id = f"dlna:{abs(hash(udn))}"
        dlna_registry[dev_id] = desc
        devices.append({
            "id": dev_id,
            "name": desc["name"],
            "type": "tv",
            "protocol": "dlna",
            "protocol_label": "Smart TV / DLNA",
            "host": desc["host"],
            "port": desc["port"],
            "model": desc["model"],
            "status": "available",
            "is_playing": False,
            "can_control_server": True,
        })

    return devices


# Map of DLNA device IDs -> control URLs for SOAP commands
dlna_registry: Dict[str, Dict[str, Any]] = {}


def _xml_escape(val: str) -> str:
    return (
        val.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


async def send_dlna_command(device_id: str, action: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Send a UPnP SOAP command (SetAVTransportURI, Play, Pause, Stop, Seek, SetVolume) to a DLNA TV."""
    desc = dlna_registry.get(device_id)
    if not desc:
        return {"ok": False, "error": "DLNA device not found or expired"}

    payload = payload or {}
    av_url = desc.get("av_control_url")
    rc_url = desc.get("rc_control_url")
    client = get_http_client()

    service_type = "urn:schemas-upnp-org:service:AVTransport:1"
    target_url = av_url
    soap_action = action
    body_inner = ""

    if action == "play_track":
        stream_url = _xml_escape(str(payload.get("stream_url", "")))
        title = _xml_escape(str(payload.get("title", "Wave Music")))
        artist = _xml_escape(str(payload.get("artist", "Wave")))
        artwork = _xml_escape(str(payload.get("thumbnail", "")))
        didl = _xml_escape(
            f'<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            f'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            f'<item id="0" parentID="-1" restricted="1">'
            f'<dc:title>{title}</dc:title>'
            f'<dc:creator>{artist}</dc:creator>'
            f'<upnp:artist>{artist}</upnp:artist>'
            f'<upnp:albumArtURI>{artwork}</upnp:albumArtURI>'
            f'<upnp:class>object.item.audioItem.musicTrack</upnp:class>'
            f'<res protocolInfo="http-get:*:audio/mp4:*">{stream_url}</res>'
            f'</item></DIDL-Lite>'
        )
        soap_action = "SetAVTransportURI"
        body_inner = (
            f"<u:SetAVTransportURI xmlns:u=\"{service_type}\">"
            f"<InstanceID>0</InstanceID>"
            f"<CurrentURI>{stream_url}</CurrentURI>"
            f"<CurrentURIMetaData>{didl}</CurrentURIMetaData>"
            f"</u:SetAVTransportURI>"
        )
    elif action in ("resume", "play"):
        soap_action = "Play"
        body_inner = f"<u:Play xmlns:u=\"{service_type}\"><InstanceID>0</InstanceID><Speed>1</Speed></u:Play>"
    elif action == "pause":
        soap_action = "Pause"
        body_inner = f"<u:Pause xmlns:u=\"{service_type}\"><InstanceID>0</InstanceID></u:Pause>"
    elif action == "stop":
        soap_action = "Stop"
        body_inner = f"<u:Stop xmlns:u=\"{service_type}\"><InstanceID>0</InstanceID></u:Stop>"
    elif action == "seek":
        secs = max(0, int(payload.get("position", 0)))
        hh, rem = divmod(secs, 3600)
        mm, ss = divmod(rem, 60)
        target_ts = f"{hh:02d}:{mm:02d}:{ss:02d}"
        soap_action = "Seek"
        body_inner = (
            f"<u:Seek xmlns:u=\"{service_type}\">"
            f"<InstanceID>0</InstanceID><Unit>REL_TIME</Unit><Target>{target_ts}</Target>"
            f"</u:Seek>"
        )
    elif action == "set_volume":
        if not rc_url:
            return {"ok": False, "error": "Volume control unavailable on this DLNA device"}
        service_type = "urn:schemas-upnp-org:service:RenderingControl:1"
        target_url = rc_url
        vol = max(0, min(100, int(payload.get("volume", 50))))
        soap_action = "SetVolume"
        body_inner = (
            f"<u:SetVolume xmlns:u=\"{service_type}\">"
            f"<InstanceID>0</InstanceID><Channel>Master</Channel><DesiredVolume>{vol}</DesiredVolume>"
            f"</u:SetVolume>"
        )
    else:
        return {"ok": False, "error": f"Unsupported DLNA action: {action}"}

    if not target_url:
        return {"ok": False, "error": "Target DLNA control URL unavailable"}

    envelope = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        f"<s:Body>{body_inner}</s:Body></s:Envelope>"
    )

    try:
        resp = await client.post(
            target_url,
            content=envelope.encode("utf-8"),
            headers={
                "Content-Type": 'text/xml; charset="utf-8"',
                "SOAPAction": f'"{service_type}#{soap_action}"',
            },
            timeout=3.0,
        )
        if resp.status_code >= 400:
            return {"ok": False, "error": f"TV rejected {soap_action} (HTTP {resp.status_code})"}

        # Automatically follow SetAVTransportURI with Play
        if action == "play_track":
            await send_dlna_command(device_id, "resume")

        return {"ok": True, "action": soap_action}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def discover_lan_devices(force: bool = False) -> List[Dict[str, Any]]:
    """Run mDNS Google Cast + SSDP DLNA discovery concurrently with caching."""
    if not force:
        cached = _discovery_cache.get("lan_devices")
        if cached is not None:
            return cached

    gcast_res, ssdp_res = await asyncio.gather(
        discover_googlecast_mdns(timeout=1.1),
        discover_ssdp_devices(timeout=1.1),
        return_exceptions=True,
    )

    devices: List[Dict[str, Any]] = []
    if isinstance(gcast_res, list):
        devices.extend(gcast_res)
    if isinstance(ssdp_res, list):
        devices.extend(ssdp_res)

    _discovery_cache.set("lan_devices", devices, ttl=10.0)
    return devices


# =============================================================================
# Wave Connect Hub (WebSocket Cross-Device & Cross-App Playback Handoff)
# =============================================================================

@dataclass
class WaveDeviceSession:
    device_id: str
    name: str
    device_type: str  # "tv" | "computer" | "mobile" | "speaker" | "app"
    role: str         # "receiver" | "controller" | "both"
    room: str
    pair_code: str
    websocket: WebSocket
    is_playing: bool = False
    current_track: Optional[Dict[str, Any]] = None
    position: float = 0.0
    duration: float = 0.0
    volume: int = 80
    connected_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)

    def to_lean_dict(self) -> Dict[str, Any]:
        return {
            "id": self.device_id,
            "name": self.name,
            "type": self.device_type,
            "role": self.role,
            "protocol": "wave_connect",
            "protocol_label": "Wave Connect",
            "pair_code": self.pair_code,
            "status": "playing" if self.is_playing else "available",
            "is_playing": self.is_playing,
            "current_track": self.current_track,
            "position": round(self.position, 2),
            "duration": round(self.duration, 2),
            "volume": self.volume,
            "can_control_server": True,
        }


class WaveConnectHub:
    """In-memory async registry for real-time Wave Connect device sessions."""

    def __init__(self) -> None:
        self._sessions: Dict[str, WaveDeviceSession] = {}
        self._code_index: Dict[str, str] = {}  # 4-digit code -> device_id
        self._lock = asyncio.Lock()

    def _generate_pair_code(self) -> str:
        for _ in range(30):
            code = f"{random.randint(1000, 9999)}"
            if code not in self._code_index:
                return code
        return f"{random.randint(10000, 99999)}"

    async def register(
        self,
        websocket: WebSocket,
        device_id: str,
        name: str,
        device_type: str = "computer",
        role: str = "both",
        room: str = "default",
        requested_code: Optional[str] = None,
    ) -> WaveDeviceSession:
        async with self._lock:
            existing = self._sessions.get(device_id)
            if existing and existing.pair_code in self._code_index:
                self._code_index.pop(existing.pair_code, None)

            code = (
                requested_code.strip()
                if requested_code and requested_code.strip().isdigit() and requested_code.strip() not in self._code_index
                else self._generate_pair_code()
            )
            session = WaveDeviceSession(
                device_id=device_id,
                name=(name or "Wave Device")[:48],
                device_type=device_type or "computer",
                role=role or "both",
                room=room or "default",
                pair_code=code,
                websocket=websocket,
            )
            self._sessions[device_id] = session
            self._code_index[code] = device_id

        await self.broadcast_room_devices(session.room, exclude_id=device_id)
        return session

    async def unregister(self, device_id: str) -> None:
        room = None
        async with self._lock:
            session = self._sessions.pop(device_id, None)
            if session:
                room = session.room
                self._code_index.pop(session.pair_code, None)
        if room:
            await self.broadcast_room_devices(room)

    def list_devices(self, room: Optional[str] = None, exclude_device_id: Optional[str] = None) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for sess in list(self._sessions.values()):
            if room and sess.room != room:
                continue
            if exclude_device_id and sess.device_id == exclude_device_id:
                continue
            if sess.role in ("receiver", "both"):
                result.append(sess.to_lean_dict())
        return result

    def find_by_pair_code(self, code: str) -> Optional[Dict[str, Any]]:
        clean = (code or "").strip().upper().replace("WAVE-", "")
        dev_id = self._code_index.get(clean)
        if not dev_id:
            return None
        sess = self._sessions.get(dev_id)
        return sess.to_lean_dict() if sess else None

    async def update_state(self, device_id: str, state: Dict[str, Any]) -> None:
        sess = self._sessions.get(device_id)
        if not sess:
            return
        sess.last_seen = time.time()
        if "is_playing" in state:
            sess.is_playing = bool(state["is_playing"])
        if "current_track" in state:
            sess.current_track = state["current_track"]
        if "position" in state and state["position"] is not None:
            try:
                sess.position = float(state["position"])
            except (TypeError, ValueError):
                pass
        if "duration" in state and state["duration"] is not None:
            try:
                sess.duration = float(state["duration"])
            except (TypeError, ValueError):
                pass
        if "volume" in state and state["volume"] is not None:
            try:
                sess.volume = max(0, min(100, int(state["volume"])))
            except (TypeError, ValueError):
                pass
        if "name" in state and state["name"]:
            sess.name = str(state["name"])[:48]

        await self._broadcast_to_room(
            sess.room,
            {
                "type": "device_state",
                "device": sess.to_lean_dict(),
            },
            exclude_id=device_id,
        )

    async def send_command(
        self,
        target_device_id: str,
        command: str,
        payload: Optional[Dict[str, Any]] = None,
        sender_device_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        sess = self._sessions.get(target_device_id)
        if not sess:
            return {"ok": False, "error": "Target Wave device is offline"}
        msg = {
            "type": "command",
            "command": command,
            "payload": payload or {},
            "from_device_id": sender_device_id,
        }
        try:
            await sess.websocket.send_json(msg)
            return {"ok": True, "device": sess.to_lean_dict()}
        except Exception as e:
            await self.unregister(target_device_id)
            return {"ok": False, "error": f"Failed to reach device: {e}"}

    async def _broadcast_to_room(self, room: str, message: Dict[str, Any], exclude_id: Optional[str] = None) -> None:
        targets = [
            s for s in list(self._sessions.values())
            if s.room == room and s.device_id != exclude_id
        ]
        stale: List[str] = []
        for s in targets:
            try:
                await s.websocket.send_json(message)
            except Exception:
                stale.append(s.device_id)
        for dev_id in stale:
            self._sessions.pop(dev_id, None)

    async def broadcast_room_devices(self, room: str, exclude_id: Optional[str] = None) -> None:
        devices = [s.to_lean_dict() for s in list(self._sessions.values()) if s.room == room and s.role in ("receiver", "both")]
        await self._broadcast_to_room(room, {"type": "devices_updated", "devices": devices}, exclude_id=exclude_id)


connect_hub = WaveConnectHub()
