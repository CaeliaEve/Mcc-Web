"""Pure-stdlib Minecraft SRV DNS resolution and SOCKS5 / HTTP CONNECT egress proxy."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import re
import secrets
import socket
import struct
from typing import Any
from urllib.parse import unquote, urlsplit

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows platforms
    winreg = None  # type: ignore[assignment]

DNS_QTYPE_SRV = 33
DNS_QCLASS_IN = 1
_DNS_FLAG_QR = 0x8000
_DNS_FLAG_TC = 0x0200
_DNS_FLAG_RD = 0x0100
_DNS_RCODE_MASK = 0x000F
_MAX_DNS_JUMPS = 16
_MAX_HTTP_CONNECT_HEADER = 16384

_CONTROL_OR_SPACE_RE = re.compile(r"[\x00-\x20\x7f]")
_DNS_SPLIT_RE = re.compile(r"[\s,;]+")
_HTTP_STATUS_RE = re.compile(r"^HTTP/1\.[01]\s+(\d{3})(?:\s|$)", re.ASCII)
PROXY_ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_PROXY_POOL_PREFIX = "MCC_PROXY_POOL_"

_SOCKS5_ERRORS: dict[int, str] = {
    0x01: "general SOCKS server failure",
    0x02: "connection not allowed by ruleset",
    0x03: "network unreachable",
    0x04: "host unreachable",
    0x05: "connection refused",
    0x06: "TTL expired",
    0x07: "command not supported",
    0x08: "address type not supported",
}


class ProxyError(ConnectionError):
    """Safe outbound proxy connection error that never exposes credentials."""


@dataclass(frozen=True)
class SrvRecord:
    priority: int
    weight: int
    port: int
    target: str


@dataclass(frozen=True)
class _ParsedProxy:
    scheme: str
    host: str
    port: int
    username: str | None
    password: str | None


def is_srv_enabled() -> bool:
    return os.environ.get("MCC_DISABLE_SRV", "").strip().lower() not in {"1", "true", "yes"}


def _strip_brackets(host: str) -> str:
    text = host.strip()
    if text.startswith("[") and text.endswith("]"):
        return text[1:-1]
    return text


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    candidate = _strip_brackets(host)
    if not candidate:
        return None
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _validate_target_endpoint(host: str, port: int) -> tuple[str, int]:
    if not isinstance(host, str):
        raise ValueError("Target host must be a string")
    clean_host = _strip_brackets(host.strip())
    if not clean_host or _CONTROL_OR_SPACE_RE.search(clean_host):
        raise ValueError("Invalid target host")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Target port must be between 1 and 65535")
    return clean_host, port


def _parse_dns_endpoint(raw: str) -> tuple[str, int] | None:
    entry = raw.strip()
    if not entry or _CONTROL_OR_SPACE_RE.search(entry):
        return None
    host_part = entry
    port = 53
    if entry.startswith("["):
        addr, bracket, rest = entry[1:].partition("]")
        if not bracket:
            return None
        host_part = addr
        if rest:
            if not rest.startswith(":"):
                return None
            try:
                port = int(rest[1:])
            except ValueError:
                return None
    elif entry.count(":") == 1:
        maybe_host, maybe_port = entry.rsplit(":", 1)
        try:
            port = int(maybe_port)
            host_part = maybe_host
        except ValueError:
            return None

    if not 1 <= port <= 65535:
        return None
    zone_stripped = host_part.split("%", 1)[0]
    ip_obj = _parse_ip_literal(zone_stripped)
    if ip_obj is None or ip_obj.is_unspecified:
        return None
    if isinstance(ip_obj, ipaddress.IPv6Address) and str(ip_obj).lower().startswith("fec0:"):
        return None
    return str(ip_obj), port


def _read_resolv_conf_servers(resolv_path: Path = Path("/etc/resolv.conf")) -> list[tuple[str, int]]:
    if not resolv_path.is_file():
        return []
    servers: list[tuple[str, int]] = []
    try:
        lines = resolv_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    for line in lines:
        stripped = line.split("#", 1)[0].split(";", 1)[0].strip()
        if not stripped:
            continue
        parts = stripped.split()
        if len(parts) >= 2 and parts[0].lower() == "nameserver":
            parsed = _parse_dns_endpoint(parts[1])
            if parsed is not None and parsed not in servers:
                servers.append(parsed)
    return servers


def _read_windows_registry_servers() -> list[tuple[str, int]]:
    if winreg is None:
        return []
    servers: list[tuple[str, int]] = []

    def _collect_from_key(key_handle: Any) -> None:
        for value_name in ("NameServer", "DhcpNameServer"):
            try:
                raw_val, _ = winreg.QueryValueEx(key_handle, value_name)
            except OSError:
                continue
            if not isinstance(raw_val, str) or not raw_val.strip():
                continue
            for token in _DNS_SPLIT_RE.split(raw_val.strip()):
                parsed = _parse_dns_endpoint(token)
                if parsed is not None and parsed not in servers:
                    servers.append(parsed)

    for service in ("Tcpip", "Tcpip6"):
        params_path = rf"SYSTEM\CurrentControlSet\Services\{service}\Parameters"
        with suppress(OSError):
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, params_path) as params_key:
                _collect_from_key(params_key)
        interfaces_path = rf"{params_path}\Interfaces"
        with suppress(OSError):
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, interfaces_path) as ifaces_key:
                idx = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(ifaces_key, idx)
                    except OSError:
                        break
                    idx += 1
                    with suppress(OSError):
                        with winreg.OpenKey(ifaces_key, subkey_name) as subkey:
                            _collect_from_key(subkey)
    return servers


def discover_dns_servers(dns_servers: Sequence[str] | None = None) -> list[tuple[str, int]]:
    if dns_servers is not None:
        explicit: list[tuple[str, int]] = []
        for item in dns_servers:
            if isinstance(item, str):
                parsed = _parse_dns_endpoint(item)
                if parsed is not None and parsed not in explicit:
                    explicit.append(parsed)
        return explicit

    env_raw = os.environ.get("MCC_DNS_SERVERS", "").strip()
    if env_raw:
        from_env: list[tuple[str, int]] = []
        for token in env_raw.split(","):
            parsed = _parse_dns_endpoint(token)
            if parsed is not None and parsed not in from_env:
                from_env.append(parsed)
        if from_env:
            return from_env

    resolv_servers = _read_resolv_conf_servers()
    if resolv_servers:
        return resolv_servers
    return _read_windows_registry_servers()


def _encode_dns_qname(name: str) -> bytes:
    clean = name.strip().rstrip(".")
    if not clean:
        raise ValueError("Empty DNS query name")
    out = bytearray()
    for label in clean.split("."):
        if not label:
            raise ValueError("Empty label in DNS query name")
        encoded = label.encode("ascii") if label.isascii() else label.encode("idna")
        if not 1 <= len(encoded) <= 63:
            raise ValueError("DNS label length out of bounds")
        out.append(len(encoded))
        out.extend(encoded)
    out.append(0)
    if len(out) > 255:
        raise ValueError("DNS query name exceeds 255 bytes")
    return bytes(out)


def build_srv_query(domain: str, txid: int | None = None) -> tuple[int, bytes]:
    clean_domain = domain.strip().rstrip(".")
    if not clean_domain or _CONTROL_OR_SPACE_RE.search(clean_domain):
        raise ValueError("Invalid domain for SRV lookup")
    qname = _encode_dns_qname(f"_minecraft._tcp.{clean_domain}")
    query_id = secrets.randbits(16) if txid is None else (int(txid) & 0xFFFF)
    header = struct.pack(">HHHHHH", query_id, _DNS_FLAG_RD, 1, 0, 0, 0)
    question = qname + struct.pack(">HH", DNS_QTYPE_SRV, DNS_QCLASS_IN)
    return query_id, header + question


def _read_dns_name(
    packet: bytes,
    offset: int,
    *,
    max_jumps: int = _MAX_DNS_JUMPS,
) -> tuple[str, int]:
    total_len = len(packet)
    if not 0 <= offset < total_len:
        raise ValueError("DNS name offset out of bounds")
    labels: list[str] = []
    visited_ptrs: set[int] = set()
    jumps = 0
    next_offset: int | None = None
    wire_chars = 0

    while True:
        if offset >= total_len:
            raise ValueError("Truncated DNS name")
        length = packet[offset]
        flag_bits = length & 0xC0
        if flag_bits == 0xC0:
            if offset + 1 >= total_len:
                raise ValueError("Truncated DNS compression pointer")
            ptr = ((length & 0x3F) << 8) | packet[offset + 1]
            jumps += 1
            if jumps > max_jumps or ptr in visited_ptrs or ptr >= total_len:
                raise ValueError("DNS compression pointer loop or max jump depth exceeded")
            visited_ptrs.add(ptr)
            if next_offset is None:
                next_offset = offset + 2
            offset = ptr
            continue
        if flag_bits != 0:
            raise ValueError("Unsupported DNS label compression flags")
        if length == 0:
            if next_offset is None:
                next_offset = offset + 1
            break
        end = offset + 1 + length
        if end > total_len:
            raise ValueError("Truncated DNS label")
        wire_chars += length + 1
        if wire_chars > 255:
            raise ValueError("Decoded DNS name exceeds 255 bytes")
        raw_label = packet[offset + 1 : end]
        label_text = raw_label.decode("ascii", errors="strict")
        labels.append(label_text)
        offset = end

    return ("." if not labels else ".".join(labels)), next_offset


def parse_srv_response(packet: bytes, expected_txid: int) -> list[SrvRecord]:
    if len(packet) < 12:
        raise ValueError("DNS packet shorter than 12-byte header")
    rx_txid, flags, qdcount, ancount, _nscount, _arcount = struct.unpack_from(">HHHHHH", packet, 0)
    if rx_txid != (expected_txid & 0xFFFF):
        raise ValueError("DNS transaction ID mismatch")
    if not (flags & _DNS_FLAG_QR):
        raise ValueError("DNS packet is not a response")
    rcode = flags & _DNS_RCODE_MASK
    if rcode != 0:
        return []
    if (flags & _DNS_FLAG_TC) and ancount == 0:
        raise ValueError("Truncated DNS response")

    offset = 12
    for _ in range(qdcount):
        _, offset = _read_dns_name(packet, offset)
        if offset + 4 > len(packet):
            raise ValueError("Truncated DNS question section")
        offset += 4

    records: list[SrvRecord] = []
    for _ in range(ancount):
        _, offset = _read_dns_name(packet, offset)
        if offset + 10 > len(packet):
            raise ValueError("Truncated DNS resource record header")
        rtype, rclass, _ttl, rdlength = struct.unpack_from(">HHIH", packet, offset)
        offset += 10
        rdata_end = offset + rdlength
        if rdata_end > len(packet):
            raise ValueError("Truncated DNS resource record data")
        if rtype == DNS_QTYPE_SRV and (rclass & 0x7FFF) == DNS_QCLASS_IN and rdlength >= 7:
            priority, weight, srv_port = struct.unpack_from(">HHH", packet, offset)
            target, target_end = _read_dns_name(packet, offset + 6)
            if target_end <= rdata_end:
                clean_target = target.strip().rstrip(".")
                if (
                    clean_target
                    and clean_target != "."
                    and not _CONTROL_OR_SPACE_RE.search(clean_target)
                    and 1 <= srv_port <= 65535
                ):
                    records.append(
                        SrvRecord(
                            priority=priority,
                            weight=weight,
                            port=srv_port,
                            target=clean_target,
                        )
                    )
        offset = rdata_end
    return records


def select_srv_record(
    records: Sequence[SrvRecord],
    *,
    randbelow: Callable[[int], int] = secrets.randbelow,
) -> SrvRecord | None:
    valid = [
        rec for rec in records
        if rec.target and rec.target != "." and 1 <= rec.port <= 65535
    ]
    if not valid:
        return None
    min_priority = min(rec.priority for rec in valid)
    same_prio = [rec for rec in valid if rec.priority == min_priority]
    if len(same_prio) == 1:
        return same_prio[0]

    # RFC 2782: records with weight 0 are placed first, then non-zero weights.
    ordered = [rec for rec in same_prio if rec.weight == 0] + [
        rec for rec in same_prio if rec.weight > 0
    ]
    total_weight = sum(rec.weight for rec in ordered)
    if total_weight <= 0:
        return ordered[0]
    pick = randbelow(total_weight + 1)
    running = 0
    for rec in ordered:
        running += rec.weight
        if running >= pick:
            return rec
    return ordered[-1]


class _SrvUdpProtocol(asyncio.DatagramProtocol):
    def __init__(
        self,
        query_packet: bytes,
        expected_txid: int,
        response_future: asyncio.Future[bytes],
    ) -> None:
        self._query_packet = query_packet
        self._expected_txid = expected_txid & 0xFFFF
        self._future = response_future

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # CPython 3.10/3.11 _SelectorDatagramTransport does not subclass asyncio.DatagramTransport;
        # duck-type sendto() so SRV UDP queries work uniformly across Python 3.10-3.14+.
        sendto = getattr(transport, "sendto", None)
        if callable(sendto):
            sendto(self._query_packet)

    def datagram_received(self, data: bytes, addr: tuple[str | Any, ...]) -> None:
        if self._future.done() or len(data) < 2:
            return
        rx_txid = struct.unpack_from(">H", data, 0)[0]
        if rx_txid == self._expected_txid:
            self._future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self._future.done():
            self._future.set_exception(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if exc is not None and not self._future.done():
            self._future.set_exception(exc)


async def _query_srv_udp_once(
    server_ip: str,
    server_port: int,
    domain: str,
    timeout: float,
) -> list[SrvRecord]:
    loop = asyncio.get_running_loop()
    txid, query_bytes = build_srv_query(domain)
    fut: asyncio.Future[bytes] = loop.create_future()
    ip_obj = _parse_ip_literal(server_ip)
    family = socket.AF_INET6 if isinstance(ip_obj, ipaddress.IPv6Address) else socket.AF_INET
    transport, _ = await asyncio.wait_for(
        loop.create_datagram_endpoint(
            lambda: _SrvUdpProtocol(query_bytes, txid, fut),
            remote_addr=(server_ip, server_port),
            family=family,
        ),
        timeout=timeout,
    )
    try:
        raw_resp = await asyncio.wait_for(fut, timeout=timeout)
    finally:
        transport.close()
    return parse_srv_response(raw_resp, txid)


async def resolve_minecraft_srv(
    host: str,
    port: int = 25565,
    *,
    explicit_port: bool = False,
    dns_servers: Sequence[str] | None = None,
    timeout: float = 2.0,
) -> tuple[str, int, bool]:
    if explicit_port or port != 25565 or not is_srv_enabled():
        return host, port, False
    if not isinstance(host, str):
        return host, port, False
    clean_host = host.strip()
    if not clean_host or _CONTROL_OR_SPACE_RE.search(clean_host):
        return host, port, False
    if _parse_ip_literal(clean_host) is not None:
        return host, port, False
    lower_domain = clean_host.rstrip(".").lower()
    if (
        not lower_domain
        or lower_domain == "localhost"
        or lower_domain.endswith(".local")
        or "." not in lower_domain
    ):
        return host, port, False
    if timeout <= 0:
        return host, port, False

    resolvers = discover_dns_servers(dns_servers)[:3]
    if not resolvers:
        return host, port, False

    loop = asyncio.get_running_loop()
    deadline = loop.time() + float(timeout)
    per_server = max(0.1, float(timeout) / len(resolvers))
    for server_ip, server_port in resolvers:
        remaining = deadline - loop.time()
        if remaining <= 0.02:
            break
        budget = min(remaining, max(per_server, min(remaining, 0.5)))
        try:
            records = await _query_srv_udp_once(server_ip, server_port, clean_host, budget)
            chosen = select_srv_record(records)
            if chosen is not None:
                return chosen.target, chosen.port, True
            # Valid authoritative empty/NXDOMAIN response: stop probing fallback resolvers.
            return host, port, False
        except (OSError, asyncio.TimeoutError, ValueError, struct.error):
            continue
    return host, port, False


def _parse_proxy_url(
    raw_proxy: str,
    *,
    allowed_schemes: tuple[str, ...] = ("http", "socks5", "socks5h"),
) -> _ParsedProxy:
    if _CONTROL_OR_SPACE_RE.search(raw_proxy):
        raise ProxyError("Proxy URL contains invalid control characters")
    try:
        parts = urlsplit(raw_proxy)
        scheme = parts.scheme.lower()
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        raise ProxyError("Malformed proxy URL") from None

    if scheme not in allowed_schemes:
        raise ProxyError(f"Unsupported proxy scheme: {scheme or 'empty'}")
    if not hostname or _CONTROL_OR_SPACE_RE.search(hostname):
        raise ProxyError("Proxy URL is missing a valid host")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ProxyError("Proxy URL must not include path, query, or fragment")
    if port is None:
        port = 1080 if scheme in ("socks5", "socks5h") else (443 if scheme == "https" else 8080)
    if not 1 <= port <= 65535:
        raise ProxyError("Proxy port must be between 1 and 65535")

    username = unquote(parts.username) if parts.username is not None else None
    password = unquote(parts.password) if parts.password is not None else None
    return _ParsedProxy(
        scheme=scheme,
        host=hostname,
        port=port,
        username=username,
        password=password,
    )


def redact_proxy_status(
    raw_proxy: str,
    *,
    allowed_schemes: tuple[str, ...] = ("http", "socks5", "socks5h"),
) -> dict[str, Any]:
    clean = raw_proxy.strip()
    if not clean:
        return {
            "proxy_configured": False,
            "proxy_scheme": "",
            "proxy_host": "",
        }
    try:
        parsed = _parse_proxy_url(clean, allowed_schemes=allowed_schemes)
    except ProxyError:
        return {
            "proxy_configured": True,
            "proxy_scheme": "invalid",
            "proxy_host": "",
        }
    host_fmt = f"[{parsed.host}]:{parsed.port}" if ":" in parsed.host else f"{parsed.host}:{parsed.port}"
    return {
        "proxy_configured": True,
        "proxy_scheme": parsed.scheme,
        "proxy_host": host_fmt,
    }


def validate_proxy_alias(raw: Any) -> str:
    """Validate an instance proxy pool alias (forbids raw URLs / SSRF injection)."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("proxy_alias must be a string")
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if "://" in cleaned or not PROXY_ALIAS_RE.fullmatch(cleaned):
        raise ValueError("proxy_alias must be 1-32 chars of [A-Za-z0-9_-] (raw URLs are not allowed)")
    return cleaned


def _iter_proxy_pool_env() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for key, value in sorted(os.environ.items()):
        if not key.startswith(_PROXY_POOL_PREFIX):
            continue
        alias = key[len(_PROXY_POOL_PREFIX) :].strip()
        if not alias or not PROXY_ALIAS_RE.fullmatch(alias):
            continue
        raw = value.strip()
        if not raw:
            continue
        found.append((alias, raw))
    return found


def list_proxy_pool() -> list[dict[str, Any]]:
    """Return redacted metadata for all host-configured MCC_PROXY_POOL_<ALIAS> entries."""
    items: list[dict[str, Any]] = []
    for alias, raw in _iter_proxy_pool_env():
        info = redact_proxy_status(raw, allowed_schemes=("http", "socks5", "socks5h"))
        items.append({
            "alias": alias,
            "scheme": info["proxy_scheme"],
            "host": info["proxy_host"],
            "valid": info["proxy_scheme"] != "invalid",
        })
    return items


def resolve_proxy_alias(alias: str | None) -> str | None:
    """Resolve an instance's proxy_alias from host MCC_PROXY_POOL_<ALIAS>; fails closed if unknown."""
    clean = validate_proxy_alias(alias)
    if not clean:
        return None
    target = clean.casefold()
    for env_alias, raw in _iter_proxy_pool_env():
        if env_alias.casefold() == target:
            # Validate syntax early without exposing credentials.
            _parse_proxy_url(raw, allowed_schemes=("http", "socks5", "socks5h"))
            return raw
    raise ProxyError(f"Configured proxy alias '{clean}' is not defined in host MCC_PROXY_POOL_*")


def get_mc_egress_status() -> dict[str, Any]:
    raw = os.environ.get("MCC_MC_PROXY", "").strip()
    info = redact_proxy_status(raw, allowed_schemes=("http", "socks5", "socks5h"))
    return {
        **info,
        "srv_enabled": is_srv_enabled(),
    }


async def _close_writer_quietly(writer: asyncio.StreamWriter) -> None:
    with suppress(Exception):
        writer.close()
    with suppress(Exception):
        await asyncio.wait_for(writer.wait_closed(), timeout=1.0)


async def _handshake_http_connect(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    proxy: _ParsedProxy,
    target_host: str,
    target_port: int,
    deadline: float,
) -> None:
    loop = asyncio.get_running_loop()
    authority = f"[{target_host}]:{target_port}" if ":" in target_host else f"{target_host}:{target_port}"
    if "\r" in authority or "\n" in authority:
        raise ProxyError("Target authority contains CR/LF")
    lines = [
        f"CONNECT {authority} HTTP/1.1",
        f"Host: {authority}",
        "Proxy-Connection: keep-alive",
    ]
    if proxy.username is not None or proxy.password is not None:
        cred_bytes = f"{proxy.username or ''}:{proxy.password or ''}".encode("utf-8")
        token = base64.b64encode(cred_bytes).decode("ascii")
        lines.append(f"Proxy-Authorization: Basic {token}")
    request_bytes = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")

    writer.write(request_bytes)
    await asyncio.wait_for(writer.drain(), timeout=max(0.1, deadline - loop.time()))

    try:
        header_block = await asyncio.wait_for(
            reader.readuntil(b"\r\n\r\n"),
            timeout=max(0.1, deadline - loop.time()),
        )
    except asyncio.LimitOverrunError:
        raise ProxyError("HTTP CONNECT proxy response header exceeded 16KB limit") from None
    except asyncio.IncompleteReadError:
        raise ProxyError("HTTP CONNECT proxy closed connection before tunnel established") from None

    if len(header_block) > _MAX_HTTP_CONNECT_HEADER:
        raise ProxyError("HTTP CONNECT proxy response header exceeded 16KB limit")

    status_line = header_block.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
    match = _HTTP_STATUS_RE.match(status_line)
    if match is None:
        raise ProxyError("Invalid HTTP CONNECT status line from proxy")
    status_code = int(match.group(1))
    if status_code != 200:
        raise ProxyError(f"HTTP CONNECT tunnel rejected by proxy (HTTP {status_code})")


async def _handshake_socks5(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    proxy: _ParsedProxy,
    target_host: str,
    target_port: int,
    deadline: float,
) -> None:
    loop = asyncio.get_running_loop()
    has_creds = proxy.username is not None or proxy.password is not None
    if has_creds:
        user_bytes = (proxy.username or "").encode("utf-8")
        pass_bytes = (proxy.password or "").encode("utf-8")
        if len(user_bytes) > 255 or len(pass_bytes) > 255:
            raise ProxyError("SOCKS5 credentials exceed 255-byte RFC 1929 limit")
        greeting = b"\x05\x02\x00\x02"
    else:
        user_bytes = b""
        pass_bytes = b""
        greeting = b"\x05\x01\x00"

    writer.write(greeting)
    await asyncio.wait_for(writer.drain(), timeout=max(0.1, deadline - loop.time()))

    try:
        ver, method = await asyncio.wait_for(
            reader.readexactly(2),
            timeout=max(0.1, deadline - loop.time()),
        )
    except asyncio.IncompleteReadError:
        raise ProxyError("SOCKS5 proxy closed connection during method negotiation") from None

    if ver != 0x05:
        raise ProxyError(f"Unexpected SOCKS version from proxy: {ver}")
    if method == 0xFF:
        raise ProxyError("SOCKS5 proxy rejected offered authentication methods")
    if method == 0x02:
        if not has_creds:
            raise ProxyError("SOCKS5 proxy requires username/password authentication")
        auth_pkt = (
            b"\x01"
            + bytes([len(user_bytes)])
            + user_bytes
            + bytes([len(pass_bytes)])
            + pass_bytes
        )
        writer.write(auth_pkt)
        await asyncio.wait_for(writer.drain(), timeout=max(0.1, deadline - loop.time()))
        try:
            auth_ver, auth_status = await asyncio.wait_for(
                reader.readexactly(2),
                timeout=max(0.1, deadline - loop.time()),
            )
        except asyncio.IncompleteReadError:
            raise ProxyError("SOCKS5 proxy closed connection during authentication") from None
        if auth_ver != 0x01 or auth_status != 0x00:
            raise ProxyError("SOCKS5 username/password authentication failed")
    elif method != 0x00:
        raise ProxyError(f"Unsupported SOCKS5 auth method selected: 0x{method:02X}")

    ip_obj = _parse_ip_literal(target_host)
    if isinstance(ip_obj, ipaddress.IPv4Address):
        addr_field = b"\x01" + ip_obj.packed
    elif isinstance(ip_obj, ipaddress.IPv6Address):
        addr_field = b"\x04" + ip_obj.packed
    else:
        clean_domain = target_host.rstrip(".")
        host_wire = clean_domain.encode("ascii") if clean_domain.isascii() else clean_domain.encode("idna")
        if not 1 <= len(host_wire) <= 255:
            raise ProxyError("Target domain length out of SOCKS5 bounds")
        addr_field = b"\x03" + bytes([len(host_wire)]) + host_wire

    connect_req = b"\x05\x01\x00" + addr_field + struct.pack(">H", target_port)
    writer.write(connect_req)
    await asyncio.wait_for(writer.drain(), timeout=max(0.1, deadline - loop.time()))

    try:
        rep_ver, rep_code, _rsv, bnd_atyp = await asyncio.wait_for(
            reader.readexactly(4),
            timeout=max(0.1, deadline - loop.time()),
        )
    except asyncio.IncompleteReadError:
        raise ProxyError("SOCKS5 proxy closed connection before CONNECT reply") from None

    if rep_ver != 0x05:
        raise ProxyError(f"Invalid SOCKS5 reply version: {rep_ver}")
    if rep_code != 0x00:
        reason = _SOCKS5_ERRORS.get(rep_code, f"code 0x{rep_code:02X}")
        raise ProxyError(f"SOCKS5 CONNECT failed ({reason})")

    try:
        if bnd_atyp == 0x01:
            await asyncio.wait_for(reader.readexactly(6), timeout=max(0.1, deadline - loop.time()))
        elif bnd_atyp == 0x04:
            await asyncio.wait_for(reader.readexactly(18), timeout=max(0.1, deadline - loop.time()))
        elif bnd_atyp == 0x03:
            bnd_len = (
                await asyncio.wait_for(reader.readexactly(1), timeout=max(0.1, deadline - loop.time()))
            )[0]
            await asyncio.wait_for(
                reader.readexactly(bnd_len + 2),
                timeout=max(0.1, deadline - loop.time()),
            )
        else:
            raise ProxyError(f"Unsupported SOCKS5 BND.ATYP: 0x{bnd_atyp:02X}")
    except asyncio.IncompleteReadError:
        raise ProxyError("Truncated SOCKS5 BND.ADDR/BND.PORT in CONNECT reply") from None


async def open_proxied_connection(
    host: str,
    port: int,
    *,
    proxy_url: str | None = None,
    proxy_alias: str | None = None,
    connect_timeout: float = 15.0,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    clean_host, clean_port = _validate_target_endpoint(host, port)
    if connect_timeout <= 0:
        raise ValueError("connect_timeout must be positive")

    if proxy_url is not None:
        effective_proxy = proxy_url.strip()
    elif proxy_alias:
        effective_proxy = resolve_proxy_alias(proxy_alias) or ""
    else:
        effective_proxy = os.environ.get("MCC_MC_PROXY", "").strip()
    if not effective_proxy:
        return await asyncio.wait_for(
            asyncio.open_connection(clean_host, clean_port),
            timeout=connect_timeout,
        )

    proxy = _parse_proxy_url(effective_proxy, allowed_schemes=("http", "socks5", "socks5h"))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + float(connect_timeout)
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(proxy.host, proxy.port),
        timeout=connect_timeout,
    )
    try:
        if proxy.scheme == "http":
            await _handshake_http_connect(reader, writer, proxy, clean_host, clean_port, deadline)
        else:
            await _handshake_socks5(reader, writer, proxy, clean_host, clean_port, deadline)
    except BaseException:
        await _close_writer_quietly(writer)
        raise
    return reader, writer
