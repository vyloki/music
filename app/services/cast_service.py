"""
Wave - Cast & Wave Connect Service
Provides LAN device discovery (Google Cast mDNS + UPnP/DLNA SSDP),
DLNA MediaRenderer SOAP control, and Wave Connect WebSocket multi-device handoff.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import secrets
import socket
import ssl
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
        lan_ip = get_lan_ip()
        if lan_ip and not lan_ip.startswith("127."):
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan_ip))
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
        first_wait = min(0.35, max(0.1, timeout * 0.35))
        await asyncio.sleep(first_wait)
        # Re-send once over lossy Wi-Fi multicast to catch sleepy TVs
        if timeout > first_wait:
            try:
                transport.sendto(query, ("224.0.0.251", 5353))
            except Exception:
                pass
            await asyncio.sleep(max(0.05, timeout - first_wait))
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
        dev_id = f"gcast:{cast_id}"
        port = srv.get("port", 8009)
        is_tv = any(
            kw in f"{model} {friendly_name}".lower()
            for kw in ("tv", "chromecast", "shield", "bravia", "stream")
        )
        googlecast_registry[dev_id] = {
            "id": dev_id,
            "name": friendly_name,
            "host": ip,
            "port": port,
            "model": model,
        }
        devices.append({
            "id": dev_id,
            "name": friendly_name,
            "type": "tv" if is_tv else "speaker",
            "protocol": "googlecast",
            "protocol_label": "Google Cast",
            "host": ip,
            "port": port,
            "model": model,
            "status": "available",
            "is_playing": False,
            "can_control_server": True,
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

# Map of Google Cast device IDs -> LAN host/port metadata for CastV2 control
googlecast_registry: Dict[str, Dict[str, Any]] = {}

DEFAULT_MEDIA_RECEIVER_APP_ID = "CC1AD845"
_CAST_NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
_CAST_NS_HEARTBEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
_CAST_NS_RECEIVER = "urn:x-cast:com.google.cast.receiver"
_CAST_NS_MEDIA = "urn:x-cast:com.google.cast.media"


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _encode_cast_message(
    source_id: str,
    destination_id: str,
    namespace: str,
    payload: Dict[str, Any],
) -> bytes:
    """Serialize a CastV2 CastMessage protobuf frame with 4-byte length prefix."""
    body = bytearray()
    # Field 1: protocol_version = CASTV2_1_0 (0)
    body += b"\x08\x00"
    for field_num, text in ((2, source_id), (3, destination_id), (4, namespace)):
        raw = text.encode("utf-8")
        body += bytes([(field_num << 3) | 2]) + _encode_varint(len(raw)) + raw
    # Field 5: payload_type = STRING (0)
    body += b"\x28\x00"
    # Field 6: payload_utf8
    payload_bytes = json.dumps(payload).encode("utf-8")
    body += b"\x32" + _encode_varint(len(payload_bytes)) + payload_bytes
    return struct.pack(">I", len(body)) + bytes(body)


def _decode_cast_message(buf: bytes) -> Dict[str, Any]:
    """Parse a CastV2 CastMessage protobuf frame into dict fields."""
    idx = 0
    total = len(buf)
    fields: Dict[int, Any] = {}

    def read_varint() -> int:
        nonlocal idx
        shift = 0
        val = 0
        while idx < total:
            b = buf[idx]
            idx += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                return val
            shift += 7
        return val

    while idx < total:
        key = read_varint()
        field_num, wire = key >> 3, key & 7
        if wire == 0:
            fields[field_num] = read_varint()
        elif wire == 2:
            ln = read_varint()
            fields[field_num] = buf[idx:idx + ln]
            idx += ln
        elif wire == 1:
            idx += 8
        elif wire == 5:
            idx += 4
        else:
            break

    payload_obj: Dict[str, Any] = {}
    if isinstance(fields.get(6), (bytes, bytearray)):
        try:
            payload_obj = json.loads(fields[6].decode("utf-8", errors="replace"))
        except Exception:
            payload_obj = {}

    return {
        "source_id": fields.get(2, b"").decode("utf-8", errors="replace") if isinstance(fields.get(2), (bytes, bytearray)) else "",
        "destination_id": fields.get(3, b"").decode("utf-8", errors="replace") if isinstance(fields.get(3), (bytes, bytearray)) else "",
        "namespace": fields.get(4, b"").decode("utf-8", errors="replace") if isinstance(fields.get(4), (bytes, bytearray)) else "",
        "payload": payload_obj,
    }


class GoogleCastClient:
    """Pure-Python async Google Cast V2 (TLS port 8009) session manager."""

    _HEARTBEAT_INTERVAL = 5.0
    _HEARTBEAT_STALE_SEC = 18.0

    def __init__(self, device_id: str, name: str, host: str, port: int = 8009, model: str = "Google Cast"):
        self.device_id = device_id
        self.name = name
        self.host = host
        self.port = port
        self.model = model
        self.source_id = "sender-0"
        self.reader: Optional[asyncio.StreamReader] = None
        self.writer: Optional[asyncio.StreamWriter] = None
        self._reader_task: Optional[asyncio.Task] = None
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._req_counter = 0

        self.transport_id: Optional[str] = None
        self.session_id: Optional[str] = None
        self._connected_transport_id: Optional[str] = None
        self.media_session_id: Optional[int] = None
        self.current_track_id: Optional[str] = None
        self.player_state: str = "IDLE"
        self.idle_reason: Optional[str] = None
        self.current_time: float = 0.0
        self.duration: float = 0.0
        self.volume: float = 0.8
        self._last_status_ts: float = 0.0
        self._last_rx_ts: float = 0.0
        self._user_disconnected: bool = False

        self._pending: Dict[int, asyncio.Future] = {}
        self._receiver_event = asyncio.Event()
        self._media_event = asyncio.Event()
        self._last_media_error: Optional[str] = None

    @property
    def is_connected(self) -> bool:
        return (
            self.writer is not None
            and not self.writer.is_closing()
            and self._reader_task is not None
            and not self._reader_task.done()
        )

    def _next_req_id(self) -> int:
        self._req_counter += 1
        return self._req_counter

    async def _send(self, destination_id: str, namespace: str, payload: Dict[str, Any]) -> None:
        if not self.writer or self.writer.is_closing():
            raise ConnectionError("Google Cast socket is closed")
        frame = _encode_cast_message(self.source_id, destination_id, namespace, payload)
        self.writer.write(frame)
        await self.writer.drain()

    async def _send_and_wait(
        self,
        destination_id: str,
        namespace: str,
        payload: Dict[str, Any],
        timeout: float = 5.0,
    ) -> Dict[str, Any]:
        req_id = self._next_req_id()
        payload = {**payload, "requestId": req_id}
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._send(destination_id, namespace, payload)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)

    async def _close_socket(self) -> None:
        current = asyncio.current_task()
        if self._heartbeat_task and not self._heartbeat_task.done() and self._heartbeat_task is not current:
            self._heartbeat_task.cancel()
        if self._reader_task and not self._reader_task.done() and self._reader_task is not current:
            self._reader_task.cancel()
        if self.writer:
            try:
                self.writer.close()
            except Exception:
                pass
        self.reader = None
        self.writer = None
        if self._reader_task is not current:
            self._reader_task = None
        if self._heartbeat_task is not current:
            self._heartbeat_task = None
        self.transport_id = None
        self.session_id = None
        self._connected_transport_id = None
        self.media_session_id = None
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(ConnectionError("Google Cast disconnected"))
        self._pending.clear()

    async def _ensure_connected(self) -> None:
        if self.is_connected:
            return
        await self._close_socket()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port, ssl=ctx),
            timeout=5.0,
        )
        self._last_rx_ts = time.time()
        self._reader_task = asyncio.create_task(self._reader_loop())
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        await self._send("receiver-0", _CAST_NS_CONNECTION, {"type": "CONNECT"})

    async def _heartbeat_loop(self) -> None:
        try:
            while self.is_connected:
                await asyncio.sleep(self._HEARTBEAT_INTERVAL)
                if not self.is_connected:
                    break
                if self._last_rx_ts > 0 and (time.time() - self._last_rx_ts) > self._HEARTBEAT_STALE_SEC:
                    logger.debug(f"Google Cast heartbeat timeout for {self.name}; resetting socket")
                    await self._close_socket()
                    break
                await self._send("receiver-0", _CAST_NS_HEARTBEAT, {"type": "PING"})
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"Google Cast heartbeat ended for {self.name}: {e}")
            await self._close_socket()

    async def _reader_loop(self) -> None:
        try:
            while self.reader is not None:
                hdr = await self.reader.readexactly(4)
                ln = struct.unpack(">I", hdr)[0]
                if ln <= 0 or ln > 1024 * 1024:
                    break
                body = await self.reader.readexactly(ln)
                self._last_rx_ts = time.time()
                msg = _decode_cast_message(body)
                self._handle_message(msg)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"Google Cast reader closed for {self.name}: {e}")
        finally:
            self.transport_id = None
            self._connected_transport_id = None
            if self.writer and not self.writer.is_closing():
                try:
                    self.writer.close()
                except Exception:
                    pass
            self.writer = None
            self.reader = None
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(ConnectionError("Google Cast connection closed"))
            self._pending.clear()

    def _handle_message(self, msg: Dict[str, Any]) -> None:
        ns = msg.get("namespace", "")
        payload = msg.get("payload") or {}
        msg_type = payload.get("type", "")
        req_id = payload.get("requestId")

        if ns == _CAST_NS_HEARTBEAT and msg_type == "PING":
            if self.writer and not self.writer.is_closing():
                try:
                    reply_target = msg.get("source_id") or "receiver-0"
                    frame = _encode_cast_message(self.source_id, reply_target, _CAST_NS_HEARTBEAT, {"type": "PONG"})
                    self.writer.write(frame)
                except Exception as exc:
                    logger.debug(f"Google Cast PONG write failed for {self.name}: {exc}")
            return

        if ns == _CAST_NS_CONNECTION and msg_type == "CLOSE":
            if msg.get("source_id") == self.transport_id:
                self.transport_id = None
                self.session_id = None
                self._connected_transport_id = None
                self.media_session_id = None
                self.player_state = "IDLE"
                self._receiver_event.set()
            return

        if ns == _CAST_NS_RECEIVER and msg_type == "RECEIVER_STATUS":
            status = payload.get("status") or {}
            vol = status.get("volume") or {}
            if "level" in vol:
                self.volume = float(vol["level"])
            apps = status.get("applications") or []
            matched = next((a for a in apps if a.get("appId") == DEFAULT_MEDIA_RECEIVER_APP_ID), None)
            if matched and matched.get("transportId"):
                self.transport_id = matched["transportId"]
                self.session_id = matched.get("sessionId")
            else:
                self.transport_id = None
                self.session_id = None
                self._connected_transport_id = None
            self._receiver_event.set()

        if ns == _CAST_NS_MEDIA:
            if msg_type == "MEDIA_STATUS":
                statuses = payload.get("status") or []
                if statuses:
                    st = statuses[0]
                    self.media_session_id = st.get("mediaSessionId", self.media_session_id)
                    new_state = st.get("playerState", self.player_state)
                    self.player_state = new_state
                    if new_state == "IDLE":
                        self.idle_reason = st.get("idleReason") or self.idle_reason
                    else:
                        self.idle_reason = None
                    if "currentTime" in st and st["currentTime"] is not None:
                        self.current_time = float(st["currentTime"])
                    media_obj = st.get("media") or {}
                    if "duration" in media_obj and media_obj["duration"] is not None:
                        self.duration = float(media_obj["duration"])
                    self._last_status_ts = time.time()
                else:
                    self.player_state = "IDLE"
                    self.media_session_id = None
                self._last_media_error = None
                self._media_event.set()
            elif msg_type in ("LOAD_FAILED", "LOAD_CANCELLED", "INVALID_REQUEST", "ERROR"):
                self._last_media_error = payload.get("reason") or msg_type
                self._media_event.set()

        if isinstance(req_id, int) and req_id in self._pending:
            fut = self._pending.pop(req_id)
            if not fut.done():
                fut.set_result(payload)

    async def _ensure_media_app(self, launch_if_missing: bool = True) -> bool:
        """Ensure TLS socket, receiver app launch, and media channel CONNECT handshake."""
        self._user_disconnected = False
        await self._ensure_connected()
        await self._send_and_wait("receiver-0", _CAST_NS_RECEIVER, {"type": "GET_STATUS"}, timeout=4.0)

        if not self.transport_id:
            if not launch_if_missing:
                return False
            self._receiver_event.clear()
            resp = await self._send_and_wait(
                "receiver-0",
                _CAST_NS_RECEIVER,
                {"type": "LAUNCH", "appId": DEFAULT_MEDIA_RECEIVER_APP_ID},
                timeout=9.0,
            )
            if resp.get("type") == "LAUNCH_ERROR":
                raise RuntimeError(f"TV failed to launch receiver: {resp.get('reason', 'unknown')}")

            deadline = time.time() + 7.0
            polled_again = False
            while not self.transport_id and time.time() < deadline:
                self._receiver_event.clear()
                remaining = max(0.2, min(2.0, deadline - time.time()))
                try:
                    await asyncio.wait_for(self._receiver_event.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    if not polled_again and not self.transport_id:
                        polled_again = True
                        try:
                            await self._send_and_wait("receiver-0", _CAST_NS_RECEIVER, {"type": "GET_STATUS"}, timeout=2.5)
                        except Exception:
                            pass

        if not self.transport_id:
            raise RuntimeError("TV did not open Default Media Receiver")

        freshly_connected = False
        if self._connected_transport_id != self.transport_id:
            await self._send(self.transport_id, _CAST_NS_CONNECTION, {"type": "CONNECT"})
            self._connected_transport_id = self.transport_id
            freshly_connected = True

        # Wait for newly launched Default Media Receiver to initialize its media message bus
        if freshly_connected:
            try:
                await self._send_and_wait(
                    self.transport_id,
                    _CAST_NS_MEDIA,
                    {"type": "GET_STATUS"},
                    timeout=1.5,
                )
            except Exception:
                await asyncio.sleep(0.15)

        return True

    async def _reattach_media_session(self) -> bool:
        """Attempt to recover an active TV media session after a transient socket drop."""
        if self._user_disconnected:
            return False
        if not self.is_connected or not self.transport_id or self._connected_transport_id != self.transport_id:
            ok = await self._ensure_media_app(launch_if_missing=False)
            if not ok:
                return False
        if self.media_session_id is None and self.transport_id:
            try:
                await self._send_and_wait(
                    self.transport_id,
                    _CAST_NS_MEDIA,
                    {"type": "GET_STATUS"},
                    timeout=2.5,
                )
            except Exception:
                pass
        return self.is_connected and bool(self.transport_id)

    @staticmethod
    def _infer_content_type(stream_url: str) -> str:
        lower = (stream_url or "").lower()
        if "/api/extract/" in lower or lower.endswith(".mp3"):
            return "audio/mpeg"
        if "codec=opus" in lower or ".webm" in lower:
            return "audio/webm"
        if ".flac" in lower:
            return "audio/flac"
        return "audio/mp4"

    async def execute(self, action: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = payload or {}
        async with self._lock:
            if action == "disconnect":
                self._user_disconnected = True
                try:
                    if self.is_connected and self.session_id:
                        await self._send_and_wait(
                            "receiver-0",
                            _CAST_NS_RECEIVER,
                            {"type": "STOP", "sessionId": self.session_id},
                            timeout=2.5,
                        )
                except Exception:
                    pass
                await self._close_socket()
                self.player_state = "IDLE"
                self.idle_reason = None
                self.current_track_id = None
                self.current_time = 0.0
                self.duration = 0.0
                self._last_status_ts = 0.0
                return {"ok": True, "action": "disconnect"}

            if action == "connect":
                await self._ensure_media_app(launch_if_missing=True)
                return {
                    "ok": True,
                    "action": "connect",
                    "connected": self.is_connected,
                    "receiver_active": bool(self.transport_id),
                    "volume": round(self.volume * 100),
                    "player_state": self.player_state,
                    "position": round(self.current_time, 2),
                    "duration": round(self.duration, 2),
                }

            if action == "play_track":
                stream_url = str(payload.get("stream_url", ""))
                # Ensure TV receives a LAN-reachable IP rather than localhost/0.0.0.0
                if stream_url:
                    parsed = urllib.parse.urlparse(stream_url)
                    if parsed.hostname in ("localhost", "127.0.0.1", "0.0.0.0"):
                        lan_ip = get_lan_ip()
                        netloc = f"{lan_ip}:{parsed.port}" if parsed.port else lan_ip
                        stream_url = urllib.parse.urlunparse(parsed._replace(netloc=netloc))

                content_type = self._infer_content_type(stream_url)
                title = str(payload.get("title") or "Wave Track")
                artist = str(payload.get("artist") or "Wave Music")
                album = str(payload.get("album") or "Wave")
                thumbnail = str(payload.get("thumbnail") or "")
                track_obj = payload.get("track") if isinstance(payload.get("track"), dict) else {}
                track_id = str(payload.get("track_id") or track_obj.get("video_id") or "")
                start_pos = float(payload.get("position") or 0.0)
                self.current_track_id = track_id or None

                metadata: Dict[str, Any] = {
                    "metadataType": 3,
                    "title": title,
                    "artist": artist,
                    "albumName": album,
                }
                if thumbnail:
                    metadata["images"] = [{"url": thumbnail}]

                last_err: Optional[str] = None
                for attempt in range(2):
                    try:
                        await self._ensure_media_app(launch_if_missing=True)
                        self._last_media_error = None
                        self._media_event.clear()
                        self.media_session_id = None
                        self.player_state = "BUFFERING"
                        self.idle_reason = None
                        self.current_time = max(0.0, start_pos)
                        self.duration = 0.0
                        self._last_status_ts = time.time()
                        load_msg = {
                            "type": "LOAD",
                            "sessionId": self.session_id or "",
                            "autoplay": True,
                            "currentTime": max(0.0, start_pos),
                            "media": {
                                "contentId": stream_url,
                                "streamType": "BUFFERED",
                                "contentType": content_type,
                                "metadata": metadata,
                            },
                        }
                        resp = await self._send_and_wait(self.transport_id, _CAST_NS_MEDIA, load_msg, timeout=10.0)
                        if resp.get("type") in ("LOAD_FAILED", "LOAD_CANCELLED", "INVALID_REQUEST", "ERROR"):
                            last_err = f"TV rejected stream: {resp.get('reason') or resp.get('type')}"
                            if attempt == 0:
                                self._connected_transport_id = None
                                await asyncio.sleep(0.35)
                                continue
                            return {"ok": False, "error": last_err}

                        if not self.media_session_id:
                            try:
                                await asyncio.wait_for(self._media_event.wait(), timeout=3.0)
                            except asyncio.TimeoutError:
                                pass

                        if self._last_media_error:
                            last_err = f"TV failed to load stream: {self._last_media_error}"
                            if attempt == 0 and self._last_media_error in ("INVALID_REQUEST", "LOAD_CANCELLED"):
                                self._connected_transport_id = None
                                await asyncio.sleep(0.35)
                                continue
                            return {"ok": False, "error": last_err}

                        return {
                            "ok": True,
                            "action": "LOAD",
                            "media_session_id": self.media_session_id,
                            "duration": self.duration,
                        }
                    except (ConnectionError, asyncio.TimeoutError, RuntimeError) as exc:
                        last_err = str(exc)
                        if attempt == 0:
                            await self._close_socket()
                            await asyncio.sleep(0.3)
                            continue
                        return {"ok": False, "error": last_err}

                return {"ok": False, "error": last_err or "Failed to load track on TV"}

            if action == "pause":
                await self._reattach_media_session()
                if not self.is_connected or not self.transport_id or self.media_session_id is None:
                    return {"ok": True, "action": "PAUSE", "connected": self.is_connected}
                await self._send_and_wait(
                    self.transport_id,
                    _CAST_NS_MEDIA,
                    {"type": "PAUSE", "mediaSessionId": self.media_session_id},
                    timeout=4.0,
                )
                self.player_state = "PAUSED"
                return {"ok": True, "action": "PAUSE"}

            if action == "resume":
                await self._reattach_media_session()
                if not self.is_connected or not self.transport_id or self.media_session_id is None:
                    return {"ok": False, "error": "No active media session on TV"}
                await self._send_and_wait(
                    self.transport_id,
                    _CAST_NS_MEDIA,
                    {"type": "PLAY", "mediaSessionId": self.media_session_id},
                    timeout=4.0,
                )
                self.player_state = "PLAYING"
                self._last_status_ts = time.time()
                return {"ok": True, "action": "PLAY"}

            if action == "seek":
                await self._reattach_media_session()
                if not self.is_connected or not self.transport_id or self.media_session_id is None:
                    return {"ok": False, "error": "No active media session on TV"}
                target = max(0.0, float(payload.get("position") or 0.0))
                await self._send_and_wait(
                    self.transport_id,
                    _CAST_NS_MEDIA,
                    {"type": "SEEK", "mediaSessionId": self.media_session_id, "currentTime": target},
                    timeout=4.0,
                )
                self.current_time = target
                self._last_status_ts = time.time()
                return {"ok": True, "action": "SEEK", "position": target}

            if action == "set_volume":
                self._user_disconnected = False
                await self._ensure_connected()
                vol = max(0, min(100, int(payload.get("volume", 80))))
                level = round(vol / 100.0, 3)
                await self._send_and_wait(
                    "receiver-0",
                    _CAST_NS_RECEIVER,
                    {"type": "SET_VOLUME", "volume": {"level": level}},
                    timeout=4.0,
                )
                self.volume = level
                return {"ok": True, "action": "SET_VOLUME", "volume": vol}

            if action == "stop":
                await self._reattach_media_session()
                if self.is_connected and self.transport_id and self.media_session_id is not None:
                    await self._send_and_wait(
                        self.transport_id,
                        _CAST_NS_MEDIA,
                        {"type": "STOP", "mediaSessionId": self.media_session_id},
                        timeout=4.0,
                    )
                self.player_state = "IDLE"
                return {"ok": True, "action": "STOP"}

            if action == "status":
                if not self._user_disconnected:
                    try:
                        if not self.is_connected or not self.transport_id:
                            await self._ensure_media_app(launch_if_missing=False)
                        if self.is_connected and self.transport_id:
                            await self._send_and_wait(
                                self.transport_id,
                                _CAST_NS_MEDIA,
                                {"type": "GET_STATUS"},
                                timeout=2.5,
                            )
                    except Exception:
                        pass
                pos = self.current_time
                if self.player_state == "PLAYING" and self._last_status_ts > 0:
                    pos += max(0.0, time.time() - self._last_status_ts)
                if self.duration > 0:
                    pos = min(pos, self.duration)
                return {
                    "ok": True,
                    "connected": self.is_connected,
                    "receiver_active": bool(self.transport_id),
                    "player_state": self.player_state,
                    "idle_reason": self.idle_reason,
                    "is_playing": self.player_state in ("PLAYING", "BUFFERING"),
                    "position": round(pos, 2),
                    "duration": round(self.duration, 2),
                    "volume": round(self.volume * 100),
                    "track_id": self.current_track_id,
                }

            return {"ok": False, "error": f"Unsupported Google Cast command: {action}"}


_gcast_clients: Dict[str, GoogleCastClient] = {}


def _validate_cast_lan_host(host: Any, port: Any = 8009) -> Optional[tuple[str, int]]:
    """Validate that a fallback Google Cast endpoint is a safe private LAN IPv4 address."""
    if not host or not isinstance(host, str):
        return None
    raw_host = host.strip()
    try:
        ip_obj = ipaddress.ip_address(raw_host)
    except ValueError:
        return None
    if (
        ip_obj.version != 4
        or not ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    ):
        return None
    try:
        port_int = int(port or 8009)
    except (TypeError, ValueError):
        return None
    if port_int < 1024 or port_int > 65535:
        return None
    return str(ip_obj), port_int


async def send_googlecast_command(
    device_id: str,
    action: str,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute a Google Cast V2 command directly from the backend to a LAN Chromecast/Google TV."""
    payload = payload or {}
    info = googlecast_registry.get(device_id)
    if not info:
        # Allow saved Favorites / Previously Connected devices to reconnect directly via validated LAN IP
        dev_hint = payload.get("device") if isinstance(payload.get("device"), dict) else payload
        validated = _validate_cast_lan_host(dev_hint.get("host"), dev_hint.get("port", 8009))
        if validated:
            host_ip, port_int = validated
            info = {
                "id": device_id,
                "name": str(dev_hint.get("name") or "Google Cast")[:64],
                "host": host_ip,
                "port": port_int,
                "model": str(dev_hint.get("model") or "Google Cast")[:64],
            }
            googlecast_registry[device_id] = info
    if not info:
        await discover_googlecast_mdns(timeout=1.0)
        info = googlecast_registry.get(device_id)
    if not info:
        return {"ok": False, "error": "Google Cast device not found on LAN. Refresh Connect devices."}

    client = _gcast_clients.get(device_id)
    if client is None or client.host != info["host"] or client.port != info["port"]:
        if client is not None:
            await client._close_socket()
        client = GoogleCastClient(
            device_id=device_id,
            name=info["name"],
            host=info["host"],
            port=info["port"],
            model=info.get("model", "Google Cast"),
        )
        _gcast_clients[device_id] = client

    try:
        return await client.execute(action, payload)
    except Exception as e:
        await client._close_socket()
        return {"ok": False, "error": f"{info['name']}: {e}"}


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

    from urllib.parse import urlparse
    parsed_target = urlparse(target_url)
    if parsed_target.scheme not in ("http", "https") or not parsed_target.hostname:
        return {"ok": False, "error": "Invalid DLNA control URL"}
    if parsed_target.hostname in ("localhost", "127.0.0.1", "::1"):
        return {"ok": False, "error": "Refusing loopback DLNA control URL"}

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
        logger.debug(f"DLNA SOAP command error ({soap_action}): {e}")
        return {"ok": False, "error": f"DLNA {soap_action} failed"}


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
    seen_ids: Set[str] = set()
    if isinstance(gcast_res, list):
        for dev in gcast_res:
            if dev.get("id") and dev["id"] not in seen_ids:
                seen_ids.add(dev["id"])
                devices.append(dev)
    if isinstance(ssdp_res, list):
        for dev in ssdp_res:
            if dev.get("id") and dev["id"] not in seen_ids:
                seen_ids.add(dev["id"])
                devices.append(dev)

    # Preserve any actively connected Google Cast session even if an mDNS packet was missed
    for dev_id, client in list(_gcast_clients.items()):
        if not client._user_disconnected and (client.is_connected or client.transport_id) and dev_id not in seen_ids:
            seen_ids.add(dev_id)
            model = client.model or "Google Cast"
            is_tv = any(kw in f"{model} {client.name}".lower() for kw in ("tv", "chromecast", "shield", "bravia", "stream"))
            devices.append({
                "id": dev_id,
                "name": client.name,
                "type": "tv" if is_tv else "speaker",
                "protocol": "googlecast",
                "protocol_label": "Google Cast",
                "host": client.host,
                "port": client.port,
                "model": model,
                "status": "connected" if client.is_connected else "available",
                "is_playing": client.player_state in ("PLAYING", "BUFFERING"),
                "can_control_server": True,
            })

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
    track_id: Optional[str] = None
    controller_device_id: Optional[str] = None
    state_seq: int = 0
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
            "track_id": self.track_id or (self.current_track.get("video_id") if isinstance(self.current_track, dict) else None),
            "controller_device_id": self.controller_device_id,
            "state_seq": self.state_seq,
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
            code = f"{1000 + secrets.randbelow(9000)}"
            if code not in self._code_index:
                return code
        return f"{10000 + secrets.randbelow(90000)}"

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
            prev_code = existing.pair_code if existing else None
            if existing and existing.pair_code in self._code_index:
                self._code_index.pop(existing.pair_code, None)

            if requested_code and requested_code.strip().isdigit() and requested_code.strip() not in self._code_index:
                code = requested_code.strip()
            elif prev_code and prev_code not in self._code_index:
                code = prev_code
            else:
                code = self._generate_pair_code()

            session = WaveDeviceSession(
                device_id=device_id,
                name=(name or "Wave Device")[:48],
                device_type=device_type or "computer",
                role=role or "both",
                room=room or "default",
                pair_code=code,
                websocket=websocket,
                is_playing=existing.is_playing if existing else False,
                current_track=existing.current_track if existing else None,
                track_id=existing.track_id if existing else None,
                controller_device_id=existing.controller_device_id if existing else None,
                state_seq=existing.state_seq if existing else 0,
                position=existing.position if existing else 0.0,
                duration=existing.duration if existing else 0.0,
                volume=existing.volume if existing else 80,
            )
            self._sessions[device_id] = session
            self._code_index[code] = device_id

        await self.broadcast_room_devices(session.room, exclude_id=device_id)
        return session

    async def unregister(self, device_id: str, websocket: Optional[WebSocket] = None) -> None:
        room = None
        orphaned_receivers: List[WaveDeviceSession] = []
        async with self._lock:
            existing = self._sessions.get(device_id)
            if not existing:
                return
            if websocket is not None and existing.websocket is not websocket:
                return
            session = self._sessions.pop(device_id, None)
            if session:
                room = session.room
                if self._code_index.get(session.pair_code) == device_id:
                    self._code_index.pop(session.pair_code, None)
                # Stop any /tv receiver that was actively driven by the disconnected controller
                for other in list(self._sessions.values()):
                    if other.controller_device_id == device_id:
                        other.controller_device_id = None
                        other.is_playing = False
                        other.state_seq += 1
                        orphaned_receivers.append(other)

        for receiver in orphaned_receivers:
            try:
                await receiver.websocket.send_json({
                    "type": "command",
                    "command": "controller_disconnected",
                    "payload": {
                        "clear_queue": True,
                        "reason": "controller_offline",
                    },
                    "from_device_id": device_id,
                })
            except Exception:
                pass
            await self._broadcast_to_room(
                receiver.room,
                {"type": "device_state", "device": receiver.to_lean_dict(), "event": "controller_disconnected"},
                exclude_id=receiver.device_id,
            )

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

        # Guard against out-of-order stale state frames from a previous track
        incoming_track_id = None
        if isinstance(state.get("current_track"), dict) and state["current_track"].get("video_id"):
            incoming_track_id = str(state["current_track"]["video_id"])
        elif state.get("track_id"):
            incoming_track_id = str(state["track_id"])

        incoming_seq_raw = state.get("state_seq")
        incoming_seq: Optional[int] = None
        if incoming_seq_raw is not None:
            try:
                incoming_seq = int(incoming_seq_raw)
            except (TypeError, ValueError):
                incoming_seq = None

        is_track_event = state.get("event") in ("track_changed", "track_ended")
        if incoming_seq is not None and incoming_seq < sess.state_seq and not is_track_event:
            return
        if (
            sess.track_id
            and incoming_track_id
            and incoming_track_id != sess.track_id
            and not is_track_event
            and (incoming_seq is None or incoming_seq <= sess.state_seq)
        ):
            # Ignore delayed updates still referencing the previous track
            return

        if incoming_seq is not None and incoming_seq >= sess.state_seq:
            sess.state_seq = incoming_seq
        if "is_playing" in state:
            sess.is_playing = bool(state["is_playing"])
        if "current_track" in state:
            sess.current_track = state["current_track"]
            if incoming_track_id:
                sess.track_id = incoming_track_id
        elif incoming_track_id:
            sess.track_id = incoming_track_id
        if "position" in state and state["position"] is not None:
            try:
                sess.position = max(0.0, float(state["position"]))
            except (TypeError, ValueError):
                pass
        if "duration" in state and state["duration"] is not None:
            try:
                sess.duration = max(0.0, float(state["duration"]))
            except (TypeError, ValueError):
                pass
        if "volume" in state and state["volume"] is not None:
            try:
                sess.volume = max(0, min(100, int(state["volume"])))
            except (TypeError, ValueError):
                pass
        if "name" in state and state["name"]:
            sess.name = str(state["name"])[:48]

        broadcast_msg: Dict[str, Any] = {
            "type": "device_state",
            "device": sess.to_lean_dict(),
        }
        if state.get("event"):
            broadcast_msg["event"] = str(state["event"])[:64]
        if state.get("finished_track_id"):
            broadcast_msg["finished_track_id"] = str(state["finished_track_id"])[:128]
        if isinstance(state.get("queue_index"), int):
            broadcast_msg["queue_index"] = state["queue_index"]

        await self._broadcast_to_room(
            sess.room,
            broadcast_msg,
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
        cmd_payload = dict(payload or {})
        if sender_device_id and command in ("play_track", "sync_queue", "set_lyrics_font", "set_repeat", "resume", "pause", "toggle_play", "seek", "next", "prev", "set_volume"):
            sess.controller_device_id = sender_device_id
        elif command in ("stop", "controller_disconnected"):
            sess.controller_device_id = None
            sess.is_playing = False
            sess.state_seq += 1
            cmd_payload.setdefault("clear_queue", True)

        if command == "play_track" and isinstance(cmd_payload.get("track"), dict):
            track = cmd_payload["track"]
            new_tid = str(track.get("video_id") or "")
            start_pos = 0.0
            try:
                start_pos = max(0.0, float(cmd_payload.get("position") or 0.0))
            except (TypeError, ValueError):
                start_pos = 0.0
            sess.state_seq += 1
            sess.track_id = new_tid or None
            sess.current_track = track
            sess.position = start_pos
            try:
                sess.duration = max(0.0, float(track.get("duration") or 0.0))
            except (TypeError, ValueError):
                sess.duration = 0.0
            sess.is_playing = True
            cmd_payload["state_seq"] = sess.state_seq
        msg = {
            "type": "command",
            "command": command,
            "payload": cmd_payload,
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
