"""Comprehensive tests for MCC-web v0.6.0 Wave 2 (Network Transport & Protocol Base)."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager, suppress
import json
import os
from pathlib import Path
import socket
import struct
from tempfile import TemporaryDirectory
from typing import Any, AsyncIterator, Callable
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import AioHTTPTestCase
import pytest

from mcc_web.config import ConfigManager
from mcc_web.gtnh import auth as gtnh_auth
from mcc_web.gtnh.auth import AuthError, AuthSession, get_auth_egress_status, get_auth_proxy
from mcc_web.gtnh.client import (
    GtnhClient,
    PacketTap,
    WaypointStore,
    compute_mod_diff,
    ping_minecraft_server,
)
from mcc_web.gtnh.network import (
    DNS_QCLASS_IN,
    DNS_QTYPE_SRV,
    ProxyError,
    SrvRecord,
    _SrvUdpProtocol,
    _encode_dns_qname,
    _read_dns_name,
    _read_resolv_conf_servers,
    _read_windows_registry_servers,
    build_srv_query,
    discover_dns_servers,
    get_mc_egress_status,
    open_proxied_connection,
    parse_srv_response,
    resolve_minecraft_srv,
    select_srv_record,
)
from mcc_web.gtnh.protocol import (
    BufferReader,
    BufferWriter,
    HANDSHAKE_C2S_HANDSHAKE,
    LOGIN_C2S_START,
    LOGIN_S2C_SUCCESS,
    PLAY_C2S_CUSTOM_PAYLOAD,
    PLAY_C2S_KEEP_ALIVE,
    PLAY_S2C_CHAT,
    PLAY_S2C_CUSTOM_PAYLOAD,
    PLAY_S2C_DISCONNECT,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_KEEP_ALIVE,
    PLAY_S2C_PLAYER_POS_LOOK,
    PacketStream,
    decode_c17_custom_payload,
    encode_c17_custom_payload,
    encode_packet,
)
from mcc_web.instances import MultiInstanceManager
from mcc_web.rate_limit import DualRateLimiter
from mcc_web.server import APP_CTX_KEY, create_app


class _DummyWriter:
    def __init__(self) -> None:
        self.buffer = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


def _build_chat_payload(obj: Any) -> bytes:
    writer = BufferWriter()
    writer.write_string(json.dumps(obj, ensure_ascii=False))
    return writer.getvalue()


def _build_s3f_payload(channel: str, data: bytes) -> bytes:
    writer = BufferWriter()
    writer.write_string(channel)
    writer.write_ushort(len(data))
    writer.write_bytes(data)
    return writer.getvalue()


def _build_dns_srv_response(
    txid: int,
    qname: str,
    answers: list[tuple[int, int, int, str]],
    *,
    rcode: int = 0,
    compress_owner: bool = True,
) -> bytes:
    flags = 0x8180 | (rcode & 0x000F)
    header = struct.pack(">HHHHHH", txid & 0xFFFF, flags, 1, len(answers), 0, 0)
    question = _encode_dns_qname(qname) + struct.pack(">HH", DNS_QTYPE_SRV, DNS_QCLASS_IN)
    body = bytearray(header + question)
    for priority, weight, port, target in answers:
        owner = b"\xC0\x0C" if compress_owner else _encode_dns_qname(qname)
        target_wire = b"\x00" if target == "." else _encode_dns_qname(target)
        rdata = struct.pack(">HHH", priority, weight, port) + target_wire
        body.extend(owner)
        body.extend(struct.pack(">HHIH", DNS_QTYPE_SRV, DNS_QCLASS_IN, 60, len(rdata)))
        body.extend(rdata)
    return bytes(body)


# ---------------------------------------------------------------------------
# Group 1: Pure-Python RFC 2782 SRV DNS Resolver
# ---------------------------------------------------------------------------


def test_srv_dns_wire_codec_pointer_compression_and_loop_guard(tmp_path: Path) -> None:
    txid, query = build_srv_query("play.gtnh.example", txid=0x4A2B)
    assert txid == 0x4A2B
    hdr = struct.unpack_from(">HHHHHH", query, 0)
    assert hdr == (0x4A2B, 0x0100, 1, 0, 0, 0)
    decoded_qname, after_qname = _read_dns_name(query, 12)
    assert decoded_qname == "_minecraft._tcp.play.gtnh.example"
    assert struct.unpack_from(">HH", query, after_qname) == (DNS_QTYPE_SRV, DNS_QCLASS_IN)

    with pytest.raises(ValueError):
        build_srv_query("bad host\r\n")

    # Parse compressed SRV response + filter out root target "." and port 0
    pkt = bytearray(
        _build_dns_srv_response(
            0x4A2B,
            "_minecraft._tcp.play.gtnh.example",
            [
                (20, 5, 25570, "backup.gtnh.example"),
                (10, 10, 25566, "node1.gtnh.example"),
                (5, 0, 25565, "."),
                (1, 0, 0, "zero.gtnh.example"),
            ],
        )
    )
    records = parse_srv_response(bytes(pkt), 0x4A2B)
    assert records == [
        SrvRecord(priority=20, weight=5, port=25570, target="backup.gtnh.example"),
        SrvRecord(priority=10, weight=10, port=25566, target="node1.gtnh.example"),
    ]

    # Also verify compression inside SRV target domain suffix (pointing into question suffix)
    # Question "_minecraft"(11) + "_tcp"(5) -> offset 12 + 11 + 5 = 28 is "play.gtnh.example"
    q_part = _encode_dns_qname("_minecraft._tcp.play.gtnh.example") + struct.pack(">HH", 33, 1)
    hdr_bytes = struct.pack(">HHHHHH", 0x1111, 0x8180, 1, 1, 0, 0)
    # Target: "\x02s1" + pointer to offset 28 ("play.gtnh.example") => "s1.play.gtnh.example"
    rdata_comp = struct.pack(">HHH", 5, 10, 25588) + b"\x02s1\xC0\x1C"
    rr_comp = b"\xC0\x0C" + struct.pack(">HHIH", 33, 1, 120, len(rdata_comp)) + rdata_comp
    comp_records = parse_srv_response(hdr_bytes + q_part + rr_comp, 0x1111)
    assert comp_records == [SrvRecord(priority=5, weight=10, port=25588, target="s1.play.gtnh.example")]

    # TXID mismatch & NXDOMAIN
    with pytest.raises(ValueError, match="transaction ID"):
        parse_srv_response(bytes(pkt), 0x9999)
    nx_pkt = _build_dns_srv_response(0x4A2B, "_minecraft._tcp.play.gtnh.example", [], rcode=3)
    assert parse_srv_response(nx_pkt, 0x4A2B) == []

    # Pointer self-loop (0xC0 0x0C at offset 12) must fail immediately
    self_loop_pkt = struct.pack(">HHHHHH", 1, 0x8180, 1, 0, 0, 0) + b"\xC0\x0C\x00\x21\x00\x01"
    with pytest.raises(ValueError, match="loop|jump"):
        parse_srv_response(self_loop_pkt, 1)

    # Pointer chain depth: 16 jumps allowed, 17 jumps rejected
    chain = bytearray(b"\x01a\x00")  # offset 0..2 = "a"
    offsets: list[int] = [0]
    for _ in range(17):
        prev = offsets[-1]
        cur = len(chain)
        chain.extend(bytes([0xC0 | ((prev >> 8) & 0x3F), prev & 0xFF]))
        offsets.append(cur)
    name_16, _ = _read_dns_name(bytes(chain), offsets[16])
    assert name_16 == "a"
    with pytest.raises(ValueError, match="loop|jump"):
        _read_dns_name(bytes(chain), offsets[17])

    # RFC 2782 priority & weight selection
    candidates = [
        SrvRecord(priority=20, weight=100, port=25570, target="slow.example"),
        SrvRecord(priority=10, weight=10, port=25561, target="w10.example"),
        SrvRecord(priority=10, weight=30, port=25562, target="w30.example"),
    ]
    assert select_srv_record(candidates, randbelow=lambda _n: 5) == SrvRecord(
        priority=10, weight=10, port=25561, target="w10.example"
    )
    assert select_srv_record(candidates, randbelow=lambda _n: 25) == SrvRecord(
        priority=10, weight=30, port=25562, target="w30.example"
    )

    # resolv.conf & MCC_DNS_SERVERS discovery
    resolv_file = tmp_path / "resolv.conf"
    resolv_file.write_text(
        "# comment\nnameserver 1.1.1.1 # inline\nnameserver 8.8.8.8;semi\nnameserver 1.1.1.1\n",
        encoding="utf-8",
    )
    assert _read_resolv_conf_servers(resolv_file) == [("1.1.1.1", 53), ("8.8.8.8", 53)]
    with patch.dict(os.environ, {"MCC_DNS_SERVERS": "127.0.0.1:5353, [::1]:5354"}, clear=False):
        assert discover_dns_servers() == [("127.0.0.1", 5353), ("::1", 5354)]

    # Windows registry DNS discovery mock (Tcpip Parameters + Interfaces)
    fake_winreg = MagicMock()
    fake_winreg.HKEY_LOCAL_MACHINE = 0x80000002

    class _FakeKey:
        def __init__(self, path: str) -> None:
            self.path = path

        def __enter__(self) -> "_FakeKey":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    fake_winreg.OpenKey.side_effect = lambda _root, sub: _FakeKey(sub)

    def _fake_query(key: _FakeKey, val_name: str) -> tuple[str, int]:
        if key.path.endswith(r"Tcpip\Parameters") and val_name == "NameServer":
            return ("9.9.9.9,1.0.0.1", 1)
        if key.path.endswith("iface0") and val_name == "DhcpNameServer":
            return ("8.8.4.4 0.0.0.0 fec0:0:0:ffff::1", 1)
        raise OSError("missing")

    def _fake_enum(key: _FakeKey, idx: int) -> str:
        if key.path.endswith(r"Tcpip\Parameters\Interfaces") and idx == 0:
            return "iface0"
        raise OSError("end")

    fake_winreg.QueryValueEx.side_effect = _fake_query
    fake_winreg.EnumKey.side_effect = _fake_enum
    with patch("mcc_web.gtnh.network.winreg", fake_winreg):
        assert _read_windows_registry_servers() == [("9.9.9.9", 53), ("1.0.0.1", 53), ("8.8.4.4", 53)]


def test_srv_udp_protocol_duck_types_sendto_for_py310_py311() -> None:
    """CPython 3.10/3.11 _SelectorDatagramTransport does not subclass asyncio.DatagramTransport."""

    class _Py310LikeTransport(asyncio.BaseTransport):
        def __init__(self) -> None:
            super().__init__()
            self.sent: list[bytes] = []

        def sendto(self, data: bytes, addr: Any = None) -> None:
            self.sent.append(data)

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bytes] = loop.create_future()
        proto = _SrvUdpProtocol(b"\x12\x34query", 0x1234, fut)
        fake_transport = _Py310LikeTransport()
        assert not isinstance(fake_transport, asyncio.DatagramTransport)
        proto.connection_made(fake_transport)
        assert fake_transport.sent == [b"\x12\x34query"]

    asyncio.run(_run())


def test_srv_udp_mock_server_skip_rules_fallback_and_client_virtual_host() -> None:
    async def _run() -> None:
        loop = asyncio.get_running_loop()
        queries_seen: list[str] = []
        mode = {"behavior": "ok"}

        class _MockDnsProto(asyncio.DatagramProtocol):
            def __init__(self) -> None:
                self.transport: asyncio.DatagramTransport | None = None

            def connection_made(self, transport: asyncio.BaseTransport) -> None:
                self.transport = transport  # type: ignore[assignment]

            def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
                rx_txid = struct.unpack_from(">H", data, 0)[0]
                qname, _ = _read_dns_name(data, 12)
                queries_seen.append(qname)
                if mode["behavior"] == "timeout":
                    return
                if mode["behavior"] == "nxdomain":
                    resp = _build_dns_srv_response(rx_txid, qname, [], rcode=3)
                else:
                    resp = _build_dns_srv_response(
                        rx_txid,
                        qname,
                        [(10, 5, mc_port, "127.0.0.1")],
                    )
                assert self.transport is not None
                self.transport.sendto(resp, addr)

        # Also spin up a mock MC Login server on 127.0.0.1:0 to verify GtnhClient._connect_once
        # connects to resolved SRV target:port while preserving original domain in Handshake!
        captured_handshake: dict[str, Any] = {}

        async def _handle_mc_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            stream = PacketStream(reader, writer)
            try:
                pid, payload = await asyncio.wait_for(stream.read_packet(), timeout=3.0)
                r = BufferReader(payload)
                proto_ver = r.read_varint()
                raw_host = r.read_string(255)
                raw_port = r.read_ushort()
                next_state = r.read_varint()
                captured_handshake.update(
                    packet_id=pid,
                    proto=proto_ver,
                    host=raw_host,
                    port=raw_port,
                    next_state=next_state,
                )
                login_pid, _ = await asyncio.wait_for(stream.read_packet(), timeout=3.0)
                assert login_pid == LOGIN_C2S_START
                w = BufferWriter()
                w.write_string("00000000-0000-3000-8000-000000000001")
                w.write_string("SrvBot")
                await stream.write_packet(LOGIN_S2C_SUCCESS, w.getvalue())
                await stream.write_packet(PLAY_S2C_DISCONNECT, _build_chat_payload({"text": "bye"}))
            finally:
                await stream.close()

        mc_server = await asyncio.start_server(_handle_mc_client, "127.0.0.1", 0)
        mc_port = mc_server.sockets[0].getsockname()[1]
        dns_transport, _ = await loop.create_datagram_endpoint(
            _MockDnsProto, local_addr=("127.0.0.1", 0)
        )
        dns_port = dns_transport.get_extra_info("sockname")[1]
        dns_ep = f"127.0.0.1:{dns_port}"

        try:
            # 1. Successful SRV resolution
            host, port, used_srv = await resolve_minecraft_srv(
                "play.gtnh.example", 25565, dns_servers=[dns_ep], timeout=1.5
            )
            assert (host, port, used_srv) == ("127.0.0.1", mc_port, True)
            assert queries_seen == ["_minecraft._tcp.play.gtnh.example"]

            # 2. Skip rules: explicit_port, custom port, IPv4, IPv6, localhost, .local, single label, MCC_DISABLE_SRV
            queries_seen.clear()
            assert await resolve_minecraft_srv(
                "play.gtnh.example", 25565, explicit_port=True, dns_servers=[dns_ep]
            ) == ("play.gtnh.example", 25565, False)
            assert await resolve_minecraft_srv(
                "play.gtnh.example", 25566, dns_servers=[dns_ep]
            ) == ("play.gtnh.example", 25566, False)
            for skip_host in ("127.0.0.1", "::1", "[::1]", "localhost", "box.local", "intranet"):
                assert await resolve_minecraft_srv(skip_host, 25565, dns_servers=[dns_ep]) == (
                    skip_host,
                    25565,
                    False,
                )
            with patch.dict(os.environ, {"MCC_DISABLE_SRV": "true"}, clear=False):
                assert await resolve_minecraft_srv(
                    "play.gtnh.example", 25565, dns_servers=[dns_ep]
                ) == ("play.gtnh.example", 25565, False)
            assert queries_seen == []

            # 3. NXDOMAIN & timeout silent fallbacks
            mode["behavior"] = "nxdomain"
            assert await resolve_minecraft_srv(
                "missing.gtnh.example", 25565, dns_servers=[dns_ep], timeout=1.0
            ) == ("missing.gtnh.example", 25565, False)

            mode["behavior"] = "timeout"
            assert await resolve_minecraft_srv(
                "slow.gtnh.example", 25565, dns_servers=[dns_ep], timeout=0.25
            ) == ("slow.gtnh.example", 25565, False)

            # 4. GtnhClient._connect_once preserves original virtual host in Handshake packet
            mode["behavior"] = "ok"
            # Verify secondary DNS failover when primary times out
            dead_transport, _ = await loop.create_datagram_endpoint(
                asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0)
            )
            dead_port = dead_transport.get_extra_info("sockname")[1]
            try:
                failover_res = await resolve_minecraft_srv(
                    "play.gtnh.example",
                    25565,
                    dns_servers=[f"127.0.0.1:{dead_port}", dns_ep],
                    timeout=1.2,
                )
                assert failover_res == ("127.0.0.1", mc_port, True)
            finally:
                dead_transport.close()

            with patch.dict(
                os.environ,
                {"MCC_DNS_SERVERS": dns_ep, "MCC_MC_PROXY": "", "MCC_DISABLE_SRV": ""},
                clear=False,
            ):
                bot = GtnhClient(
                    server_host="play.gtnh.example",
                    server_port=25565,
                    account_type="offline",
                    login="SrvBot",
                    forge=True,
                    query_mod_list=False,
                    auto_restart=False,
                    player_tick_interval=0,
                )
                await bot._connect_once()
                assert captured_handshake["packet_id"] == HANDSHAKE_C2S_HANDSHAKE
                assert captured_handshake["host"] == "play.gtnh.example\x00FML\x00"
                assert captured_handshake["port"] == mc_port
                assert captured_handshake["next_state"] == 2
        finally:
            dns_transport.close()
            mc_server.close()
            await mc_server.wait_closed()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Group 2: Pure-Python SOCKS5 & HTTP CONNECT Outbound Proxy + Auth Egress
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _start_echo_target() -> AsyncIterator[int]:
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            data = await asyncio.wait_for(reader.read(1024), timeout=3.0)
            writer.write(b"TARGET_ACK:" + data)
            await writer.drain()
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    srv = await asyncio.start_server(_handle, "127.0.0.1", 0)
    try:
        yield srv.sockets[0].getsockname()[1]
    finally:
        srv.close()
        await srv.wait_closed()


async def _relay_bidirectional(
    r1: asyncio.StreamReader,
    w1: asyncio.StreamWriter,
    r2: asyncio.StreamReader,
    w2: asyncio.StreamWriter,
) -> None:
    async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await src.read(4096)
                if not chunk:
                    break
                dst.write(chunk)
                await dst.drain()
        except OSError:
            pass
        finally:
            with suppress(Exception):
                dst.write_eof()

    await asyncio.gather(_pipe(r1, w2), _pipe(r2, w1), return_exceptions=True)


def test_socks5_and_http_connect_proxies_egress_redaction_and_auth_proxy() -> None:
    async def _run() -> None:
        async with _start_echo_target() as target_port:
            socks_events: list[dict[str, Any]] = []
            socks_cfg = {"require_auth": False, "user": "alice", "pass": "s3cr3t!", "fail_rep": 0}

            async def _handle_socks5(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                up_writer: asyncio.StreamWriter | None = None
                try:
                    ver, nmethods = await reader.readexactly(2)
                    assert ver == 5
                    methods = await reader.readexactly(nmethods)
                    if socks_cfg["require_auth"]:
                        assert 0x02 in methods
                        writer.write(b"\x05\x02")
                        await writer.drain()
                        aver = (await reader.readexactly(1))[0]
                        assert aver == 0x01
                        ulen = (await reader.readexactly(1))[0]
                        uname = (await reader.readexactly(ulen)).decode("utf-8")
                        plen = (await reader.readexactly(1))[0]
                        upass = (await reader.readexactly(plen)).decode("utf-8")
                        if uname != socks_cfg["user"] or upass != socks_cfg["pass"]:
                            writer.write(b"\x01\x01")
                            await writer.drain()
                            return
                        writer.write(b"\x01\x00")
                        await writer.drain()
                    else:
                        assert 0x00 in methods
                        writer.write(b"\x05\x00")
                        await writer.drain()

                    c_ver, cmd, _rsv, atyp = await reader.readexactly(4)
                    assert (c_ver, cmd) == (5, 1)
                    if atyp == 0x01:
                        dst_host = socket.inet_ntoa(await reader.readexactly(4))
                    elif atyp == 0x03:
                        dlen = (await reader.readexactly(1))[0]
                        dst_host = (await reader.readexactly(dlen)).decode("ascii")
                    else:
                        dst_host = socket.inet_ntop(socket.AF_INET6, await reader.readexactly(16))
                    dst_port = struct.unpack(">H", await reader.readexactly(2))[0]
                    socks_events.append({"atyp": atyp, "host": dst_host, "port": dst_port})

                    if socks_cfg["fail_rep"]:
                        writer.write(bytes([0x05, socks_cfg["fail_rep"], 0x00, 0x01]) + b"\x00" * 6)
                        await writer.drain()
                        return

                    up_reader, up_writer = await asyncio.open_connection("127.0.0.1", dst_port)
                    # Return domain BND.ATYP=0x03 to verify client consumes variable-length BND.ADDR
                    bnd_host = b"bnd.proxy.local"
                    writer.write(
                        b"\x05\x00\x00\x03"
                        + bytes([len(bnd_host)])
                        + bnd_host
                        + struct.pack(">H", dst_port)
                    )
                    await writer.drain()
                    await _relay_bidirectional(reader, writer, up_reader, up_writer)
                finally:
                    if up_writer is not None:
                        up_writer.close()
                        with suppress(Exception):
                            await up_writer.wait_closed()
                    writer.close()
                    with suppress(Exception):
                        await writer.wait_closed()

            http_events: list[dict[str, Any]] = []
            http_cfg = {"expected_auth": "", "oversized_header": False, "status": 200}

            async def _handle_http_connect(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                up_writer: asyncio.StreamWriter | None = None
                try:
                    raw_hdr = await reader.readuntil(b"\r\n\r\n")
                    lines = raw_hdr.decode("latin-1").split("\r\n")
                    req_line = lines[0]
                    headers = {}
                    for ln in lines[1:]:
                        if ":" in ln:
                            k, v = ln.split(":", 1)
                            headers[k.strip().lower()] = v.strip()
                    http_events.append({"request_line": req_line, "headers": headers})
                    if http_cfg["oversized_header"]:
                        writer.write(b"HTTP/1.1 200 OK\r\nX-Pad: " + (b"A" * 17000) + b"\r\n\r\n")
                        await writer.drain()
                        return
                    if http_cfg["status"] != 200:
                        writer.write(f"HTTP/1.1 {http_cfg['status']} Denied\r\n\r\n".encode("ascii"))
                        await writer.drain()
                        return
                    if http_cfg["expected_auth"]:
                        if headers.get("proxy-authorization") != http_cfg["expected_auth"]:
                            writer.write(b"HTTP/1.1 407 Proxy Auth Required\r\n\r\n")
                            await writer.drain()
                            return
                    authority = req_line.split(" ")[1]
                    _, port_s = authority.rsplit(":", 1)
                    up_reader, up_writer = await asyncio.open_connection("127.0.0.1", int(port_s))
                    writer.write(
                        b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: Mock\r\n\r\n"
                    )
                    await writer.drain()
                    await _relay_bidirectional(reader, writer, up_reader, up_writer)
                finally:
                    if up_writer is not None:
                        up_writer.close()
                        with suppress(Exception):
                            await up_writer.wait_closed()
                    writer.close()
                    with suppress(Exception):
                        await writer.wait_closed()

            socks_srv = await asyncio.start_server(_handle_socks5, "127.0.0.1", 0)
            socks_port = socks_srv.sockets[0].getsockname()[1]
            http_srv = await asyncio.start_server(_handle_http_connect, "127.0.0.1", 0)
            http_port = http_srv.sockets[0].getsockname()[1]

            try:
                # 1. SOCKS5 no-auth with IPv4 (ATYP=0x01)
                r, w = await open_proxied_connection(
                    "127.0.0.1", target_port, proxy_url=f"socks5://127.0.0.1:{socks_port}"
                )
                w.write(b"ping-v4")
                await w.drain()
                assert await r.read(64) == b"TARGET_ACK:ping-v4"
                w.close()
                await w.wait_closed()
                assert socks_events[-1] == {"atyp": 0x01, "host": "127.0.0.1", "port": target_port}

                # 2. SOCKS5h RFC 1929 auth + remote domain ATYP=0x03 (zero local DNS leak)
                socks_cfg["require_auth"] = True
                r, w = await open_proxied_connection(
                    "mc.gtnh.example",
                    target_port,
                    proxy_url=f"socks5h://alice:s3cr3t%21@127.0.0.1:{socks_port}",
                )
                w.write(b"ping-domain")
                await w.drain()
                assert await r.read(64) == b"TARGET_ACK:ping-domain"
                w.close()
                await w.wait_closed()
                assert socks_events[-1] == {
                    "atyp": 0x03,
                    "host": "mc.gtnh.example",
                    "port": target_port,
                }

                # 3. SOCKS5 wrong password & REP error -> ProxyError with zero secret leakage
                with pytest.raises(ProxyError) as exc_info:
                    await open_proxied_connection(
                        "mc.gtnh.example",
                        target_port,
                        proxy_url=f"socks5://alice:wrongSecret999@127.0.0.1:{socks_port}",
                    )
                assert "wrongSecret999" not in str(exc_info.value)

                socks_cfg["fail_rep"] = 0x05
                with pytest.raises(ProxyError, match="connection refused"):
                    await open_proxied_connection(
                        "mc.gtnh.example",
                        target_port,
                        proxy_url=f"socks5://alice:s3cr3t%21@127.0.0.1:{socks_port}",
                    )
                socks_cfg["fail_rep"] = 0

                # 4. HTTP CONNECT with Basic Auth
                expected_b64 = base64.b64encode(b"bob:topSecret#1").decode("ascii")
                http_cfg["expected_auth"] = f"Basic {expected_b64}"
                r, w = await open_proxied_connection(
                    "mc.gtnh.example",
                    target_port,
                    proxy_url=f"http://bob:topSecret%231@127.0.0.1:{http_port}",
                )
                w.write(b"via-http")
                await w.drain()
                assert await r.read(64) == b"TARGET_ACK:via-http"
                w.close()
                await w.wait_closed()
                assert (
                    http_events[-1]["request_line"]
                    == f"CONNECT mc.gtnh.example:{target_port} HTTP/1.1"
                )
                assert http_events[-1]["headers"]["proxy-authorization"] == f"Basic {expected_b64}"

                # 5. HTTP CONNECT >16KB header guard & CR/LF smuggling rejection
                http_cfg["oversized_header"] = True
                with pytest.raises(ProxyError, match="16KB"):
                    await open_proxied_connection(
                        "mc.gtnh.example",
                        target_port,
                        proxy_url=f"http://bob:topSecret%231@127.0.0.1:{http_port}",
                    )
                http_cfg["oversized_header"] = False

                with pytest.raises(ValueError, match="Invalid target host"):
                    await open_proxied_connection(
                        "evil.example\r\nX-Injected: pwn",
                        target_port,
                        proxy_url=f"http://127.0.0.1:{http_port}",
                    )
                with pytest.raises(ProxyError):
                    await open_proxied_connection(
                        "mc.gtnh.example",
                        target_port,
                        proxy_url=f"http://127.0.0.1:{http_port}\r\nX-Smuggle: 1",
                    )
            finally:
                socks_srv.close()
                http_srv.close()
                await socks_srv.wait_closed()
                await http_srv.wait_closed()

        # 6. get_mc_egress_status() zero credential leakage + auth.py proxy pass-through
        with patch.dict(
            os.environ,
            {
                "MCC_MC_PROXY": "socks5h://proxyUser:UltraSecretPass@proxy.corp.local:1080",
                "MCC_AUTH_PROXY": "",
                "MCC_DISABLE_SRV": "0",
            },
            clear=False,
        ):
            st = get_mc_egress_status()
            assert st == {
                "proxy_configured": True,
                "proxy_scheme": "socks5h",
                "proxy_host": "proxy.corp.local:1080",
                "srv_enabled": True,
            }
            serialized = json.dumps(st)
            assert "proxyUser" not in serialized
            assert "UltraSecretPass" not in serialized
            # socks5h is NOT reused by HTTP-only aiohttp auth unless MCC_AUTH_PROXY is set
            assert get_auth_proxy() == ""
            assert get_auth_egress_status()["proxy_configured"] is False

        with patch.dict(
            os.environ,
            {"MCC_MC_PROXY": "http://u1:p1@127.0.0.1:8888", "MCC_AUTH_PROXY": ""},
            clear=False,
        ):
            assert get_auth_proxy() == "http://u1:p1@127.0.0.1:8888"
            auth_st = get_auth_egress_status()
            assert auth_st == {
                "proxy_configured": True,
                "proxy_scheme": "http",
                "proxy_host": "127.0.0.1:8888",
                "source": "MCC_MC_PROXY",
            }

            # Verify gtnh_auth._request passes proxy=... to aiohttp request callable
            captured_kwargs: dict[str, Any] = {}

            @asynccontextmanager
            async def _fake_req(url: str, **kwargs: Any) -> AsyncIterator[Any]:
                captured_kwargs.update(kwargs)
                resp = MagicMock()
                resp.status = 200
                resp.json = AsyncMock(return_value={"ok": True})
                yield resp

            status_code, data = await gtnh_auth._request(_fake_req, "https://example.com", "test")
            assert status_code == 200 and data == {"ok": True}
            assert captured_kwargs["proxy"] == "http://u1:p1@127.0.0.1:8888"

            # Verify _discover_authlib also forwards proxy when configured
            disc_kwargs: dict[str, Any] = {}
            mock_session = MagicMock()

            @asynccontextmanager
            async def _fake_get(url: str, **kwargs: Any) -> AsyncIterator[Any]:
                disc_kwargs.update(kwargs)
                resp = MagicMock()
                resp.url = url
                resp.headers = {"X-Authlib-Injector-API-Location": "/api/yggdrasil/"}
                yield resp

            mock_session.get = _fake_get
            discovered = await gtnh_auth._discover_authlib(mock_session, "https://skin.example.com")
            assert discovered == "https://skin.example.com/api/yggdrasil"
            assert disc_kwargs["proxy"] == "http://u1:p1@127.0.0.1:8888"

        with patch.dict(os.environ, {"MCC_MC_PROXY": "", "MCC_AUTH_PROXY": ""}, clear=False):
            no_proxy_kwargs: dict[str, Any] = {}

            @asynccontextmanager
            async def _fake_req_direct(url: str, **kwargs: Any) -> AsyncIterator[Any]:
                no_proxy_kwargs.update(kwargs)
                resp = MagicMock()
                resp.status = 200
                resp.json = AsyncMock(return_value={"ok": True})
                yield resp

            await gtnh_auth._request(_fake_req_direct, "https://example.com", "test")
            assert "proxy" not in no_proxy_kwargs

        with patch.dict(os.environ, {"MCC_AUTH_PROXY": "socks5://127.0.0.1:1080"}, clear=False):
            with pytest.raises(AuthError):
                get_auth_proxy()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Group 3: Server List Ping (SLP) + FML ModList + 0x01 RTT Probe
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _start_mock_slp_server(
    *,
    status_payload: dict[str, Any],
    reply_pong: bool = True,
    pong_delay: float = 0.01,
    handshakes_out: list[dict[str, Any]] | None = None,
) -> AsyncIterator[int]:
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        stream = PacketStream(reader, writer)
        try:
            hs_id, hs_body = await asyncio.wait_for(stream.read_packet(), timeout=3.0)
            assert hs_id == HANDSHAKE_C2S_HANDSHAKE
            r = BufferReader(hs_body)
            proto = r.read_varint()
            host = r.read_string(255)
            port = r.read_ushort()
            next_state = r.read_varint()
            if handshakes_out is not None:
                handshakes_out.append(
                    {"proto": proto, "host": host, "port": port, "next_state": next_state}
                )
            req_id, _ = await asyncio.wait_for(stream.read_packet(), timeout=3.0)
            assert req_id == 0x00
            w = BufferWriter()
            w.write_string(json.dumps(status_payload, ensure_ascii=False))
            await stream.write_packet(0x00, w.getvalue())
            if not reply_pong:
                return
            ping_id, ping_body = await asyncio.wait_for(stream.read_packet(), timeout=3.0)
            assert ping_id == 0x01 and len(ping_body) == 8
            if pong_delay > 0:
                await asyncio.sleep(pong_delay)
            await stream.write_packet(0x01, ping_body)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            await stream.close()

    srv = await asyncio.start_server(_handle, "127.0.0.1", 0)
    try:
        yield srv.sockets[0].getsockname()[1]
    finally:
        srv.close()
        await srv.wait_closed()


def test_ping_minecraft_server_slp_modinfo_rtt_and_proxy_tunnel() -> None:
    async def _run() -> None:
        sample_status = {
            "version": {"name": "1.7.10", "protocol": 5},
            "description": {"text": "\u00a76GTNH \u00a7bOfficial \u00a7a2.7.0"},
            "players": {
                "max": 60,
                "online": 12,
                "sample": [
                    {"name": "DreamMasterXXL", "id": "1"},
                    {"name": "Caelia", "id": "2"},
                ],
            },
            "favicon": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB",
            "modinfo": {
                "type": "FML",
                "modList": [
                    {"modid": "FML", "version": "7.10.99.99"},
                    {"modid": "gregtech", "version": "5.09.50"},
                    {"modid": "betterquesting", "version": "3.0.400"},
                ],
            },
        }
        seen_hs: list[dict[str, Any]] = []

        async with _start_mock_slp_server(
            status_payload=sample_status, reply_pong=True, pong_delay=0.015, handshakes_out=seen_hs
        ) as port:
            # Test via HTTP CONNECT proxy + SRV disabled
            async def _tiny_http_proxy(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                up_w: asyncio.StreamWriter | None = None
                try:
                    hdr = await reader.readuntil(b"\r\n\r\n")
                    target_auth = hdr.decode("latin-1").split("\r\n", 1)[0].split(" ")[1]
                    t_host, t_port = target_auth.rsplit(":", 1)
                    up_r, up_w = await asyncio.open_connection(t_host, int(t_port))
                    writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
                    await writer.drain()
                    await _relay_bidirectional(reader, writer, up_r, up_w)
                finally:
                    if up_w is not None:
                        up_w.close()
                        with suppress(Exception):
                            await up_w.wait_closed()
                    writer.close()
                    with suppress(Exception):
                        await writer.wait_closed()

            proxy_srv = await asyncio.start_server(_tiny_http_proxy, "127.0.0.1", 0)
            proxy_port = proxy_srv.sockets[0].getsockname()[1]
            try:
                res = await ping_minecraft_server(
                    "127.0.0.1",
                    port,
                    forge=True,
                    timeout=5.0,
                    proxy_url=f"http://127.0.0.1:{proxy_port}",
                )
            finally:
                proxy_srv.close()
                await proxy_srv.wait_closed()

            assert seen_hs[-1] == {
                "proto": 5,
                "host": "127.0.0.1\x00FML\x00",
                "port": port,
                "next_state": 1,
            }
            assert res["version"] == {"name": "1.7.10", "protocol": 5}
            assert res["motd"] == "GTNH Official 2.7.0"
            assert "\u00a76" in res["motd_raw"]
            assert res["players"] == {
                "online": 12,
                "max": 60,
                "sample": ["DreamMasterXXL", "Caelia"],
            }
            assert res["has_favicon"] is True
            assert "favicon" not in res
            assert res["modinfo"] == {
                "mod_type": "FML",
                "mod_count": 3,
                "mods": {
                    "FML": "7.10.99.99",
                    "gregtech": "5.09.50",
                    "betterquesting": "3.0.400",
                },
            }
            assert isinstance(res["latency_ms"], int) and res["latency_ms"] >= 5

            # Verify GtnhClient._query_server_mod_list_once reuses ping_minecraft_server
            bot = GtnhClient(server_host="127.0.0.1", server_port=port, forge=True)
            assert await bot._query_server_mod_list_once() == res["modinfo"]["mods"]

            # Verify ping_minecraft_server via SRV DNS preserves original virtual host in SLP Handshake
            loop = asyncio.get_running_loop()

            class _SlpSrvDns(asyncio.DatagramProtocol):
                def connection_made(self, transport: asyncio.BaseTransport) -> None:
                    self.t = transport  # type: ignore[attr-defined]

                def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
                    rx_id = struct.unpack_from(">H", data, 0)[0]
                    qn, _ = _read_dns_name(data, 12)
                    self.t.sendto(_build_dns_srv_response(rx_id, qn, [(5, 1, port, "127.0.0.1")]), addr)

            srv_dns_t, _ = await loop.create_datagram_endpoint(
                _SlpSrvDns, local_addr=("127.0.0.1", 0)
            )
            srv_dns_ep = f"127.0.0.1:{srv_dns_t.get_extra_info('sockname')[1]}"
            try:
                with patch.dict(
                    os.environ,
                    {"MCC_DNS_SERVERS": srv_dns_ep, "MCC_DISABLE_SRV": ""},
                    clear=False,
                ):
                    srv_ping = await ping_minecraft_server(
                        "vhost.gtnh.example", 25565, forge=True, proxy_url=""
                    )
                assert srv_ping["used_srv"] is True
                assert srv_ping["resolved_port"] == port
                assert seen_hs[-1]["host"] == "vhost.gtnh.example\x00FML\x00"
            finally:
                srv_dns_t.close()

        # Server closing right after 0x00 Status Response -> latency_ms degrades gracefully to None
        async with _start_mock_slp_server(
            status_payload={"version": {"name": "1.7.10", "protocol": 5}, "description": "\u00a7aUp"},
            reply_pong=False,
        ) as no_pong_port:
            res_no_pong = await ping_minecraft_server("127.0.0.1", no_pong_port, forge=False)
            assert res_no_pong["motd"] == "Up"
            assert res_no_pong["motd_raw"] == "\u00a7aUp"
            assert res_no_pong["latency_ms"] is None

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Group 4: Dynamic REGISTER Channel Router + PacketTap Ring Buffer
# ---------------------------------------------------------------------------


def test_dynamic_register_channel_router_and_live_incremental_c17() -> None:
    async def _run() -> None:
        bot = GtnhClient(server_host="127.0.0.1", player_tick_interval=0, handshake_timeout=0)
        received_custom: list[bytes] = []
        handler = lambda data: received_custom.append(data)

        with pytest.raises(ValueError):
            bot.register_channel_handler("X" * 21, handler)

        # 1. Offline registration joins _extra_channels and initial FML REGISTER announcement
        bot.register_channel_handler("AE2_NET", handler)
        assert "AE2_NET" in bot._extra_channels

        dummy_writer = _DummyWriter()
        reader = asyncio.StreamReader()
        stream = bot._stream = PacketStream(reader, dummy_writer)  # type: ignore[arg-type]
        bot._in_play = True

        # Trigger FML ServerHello (discriminator=0, fml_proto=2, override_dim=0)
        next_state = await bot._handle_fml_handshake(b"\x00\x02\x00\x00\x00\x00", "HELLO")
        assert next_state == "WAITINGSERVERDATA"
        assert "AE2_NET" in bot._announced_channels

        # Parse first C2S packet from dummy_writer -> must be 0x17 REGISTER containing AE2_NET
        tx_reader = asyncio.StreamReader()
        tx_reader.feed_data(bytes(dummy_writer.buffer))
        tx_stream = PacketStream(tx_reader, _DummyWriter())  # type: ignore[arg-type]
        pkt_id, pkt_body = await tx_stream.read_packet()
        assert pkt_id == PLAY_C2S_CUSTOM_PAYLOAD
        reg_chan, reg_data = decode_c17_custom_payload(pkt_body)
        assert reg_chan == "REGISTER"
        announced_list = reg_data.decode("utf-8").split("\x00")
        assert "AE2_NET" in announced_list
        assert "BQ_NET_CHAN" in announced_list

        # 2. Live online registration immediately dispatches incremental C17 REGISTER
        dummy_writer.buffer.clear()
        bot.in_game_status = "online"
        live_handler = lambda _d: None
        bot.register_channel_handler("OC_CHAN", live_handler)
        await asyncio.sleep(0.02)

        inc_reader = asyncio.StreamReader()
        inc_reader.feed_data(bytes(dummy_writer.buffer))
        inc_stream = PacketStream(inc_reader, _DummyWriter())  # type: ignore[arg-type]
        inc_id, inc_body = await inc_stream.read_packet()
        assert inc_id == PLAY_C2S_CUSTOM_PAYLOAD
        inc_chan, inc_data = decode_c17_custom_payload(inc_body)
        assert inc_chan == "REGISTER"
        assert inc_data == b"OC_CHAN"

        # Dispatch incoming S2C custom payload to AE2_NET
        await bot._on_play_custom_payload(
            PLAY_S2C_CUSTOM_PAYLOAD,
            _build_s3f_payload("AE2_NET", b"\x07hello"),
            next_state,
            None,
        )
        assert received_custom == [b"\x07hello"]

        # 3. Unregister removes dynamic channel from _extra_channels & _announced_channels
        bot.unregister_channel_handler("OC_CHAN", live_handler)
        assert "OC_CHAN" not in bot._extra_channels
        assert "OC_CHAN" not in bot._announced_channels

    asyncio.run(_run())


def test_packet_tap_s2c_c2s_skipped_chunks_ring_eviction_and_no_login_leak() -> None:
    async def _run() -> None:
        # 1. Verify Login-stage packets are NEVER recorded in PacketTap, while Play packets ARE
        async def _mock_play_server(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            stream = PacketStream(reader, writer)
            try:
                await stream.read_packet()  # Handshake
                await stream.read_packet()  # Login Start
                w = BufferWriter()
                w.write_string("00000000-0000-3000-8000-000000000009")
                w.write_string("TapBot")
                await stream.write_packet(LOGIN_S2C_SUCCESS, w.getvalue())

                # Play S2C: KeepAlive(0x00), unhandled ChunkData(0x21, 4096B), CustomPayload(0x3F), Disconnect(0x40)
                await stream.write_packet(PLAY_S2C_KEEP_ALIVE, struct.pack(">i", 42))
                await stream.write_packet(0x21, b"Z" * 4096)
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _build_s3f_payload("BQ_NET_CHAN", b"\x05payload")
                )
                # Read KeepAlive reply from client before sending Disconnect
                ka_id, _ = await asyncio.wait_for(stream.read_packet(), timeout=3.0)
                assert ka_id == PLAY_C2S_KEEP_ALIVE
                await stream.write_packet(PLAY_S2C_DISCONNECT, _build_chat_payload({"text": "end"}))
            finally:
                await stream.close()

        srv = await asyncio.start_server(_mock_play_server, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        try:
            bot = GtnhClient(
                server_host="127.0.0.1",
                server_port=port,
                account_type="offline",
                login="TapBot",
                forge=False,
                query_mod_list=False,
                auto_restart=False,
                player_tick_interval=0,
            )
            await bot._connect_once()
        finally:
            srv.close()
            await srv.wait_closed()

        entries = bot.packet_tap.get_entries(limit=100)
        # Ensure LoginSuccess (0x02 in Login) / LoginStart / Handshake were NOT tapped;
        # first tapped entry must be Play S2C KeepAlive (0x00, size=5)
        assert entries[0]["dir"] == "s2c"
        assert entries[0]["packet_id"] == PLAY_S2C_KEEP_ALIVE
        assert entries[0]["packet_hex"] == "0x00"
        assert entries[0]["skipped"] is False

        skipped = [e for e in entries if e["skipped"]]
        assert len(skipped) == 1
        assert skipped[0]["packet_id"] == 0x21
        assert skipped[0]["packet_hex"] == "0x21"
        assert skipped[0]["size"] > 4096

        s3f = next(e for e in entries if e["dir"] == "s2c" and e["packet_id"] == PLAY_S2C_CUSTOM_PAYLOAD)
        assert s3f["channel"] == "BQ_NET_CHAN"
        assert s3f["discriminator"] == 5

        c2s = [e for e in entries if e["dir"] == "c2s"]
        assert len(c2s) == 1 and c2s[0]["packet_id"] == PLAY_C2S_KEEP_ALIVE

        # Also test C2S 0x17 CustomPayload tap annotation & 256-entry ring buffer bound
        write_metas: list[tuple[int, int]] = []
        meta_stream = PacketStream(
            asyncio.StreamReader(),
            _DummyWriter(),  # type: ignore[arg-type]
            on_write_meta=lambda pid, sz: write_metas.append((pid, sz)),
        )
        await meta_stream.write_packet(PLAY_C2S_KEEP_ALIVE, b"\x00\x00\x00\x01")
        assert write_metas == [(PLAY_C2S_KEEP_ALIVE, 5)]

        tap = PacketTap(maxlen=256)
        bot.packet_tap = tap
        bot._stream = PacketStream(asyncio.StreamReader(), _DummyWriter())  # type: ignore[arg-type]
        bot._in_play = True
        await bot.send_custom_payload("VM_NET_CHAN", b"\x09trade")
        tx_entries = tap.get_entries(direction="c2s")
        assert len(tx_entries) == 1
        assert tx_entries[0]["packet_hex"] == "0x17"
        assert tx_entries[0]["channel"] == "VM_NET_CHAN"
        assert tx_entries[0]["discriminator"] == 9

        for idx in range(300):
            tap.record_rx(0x00, 5, skipped=(idx % 2 == 0))
        stats = tap.stats()
        assert stats["buffered"] == 256
        assert stats["capacity"] == 256
        assert stats["total_rx"] == 300
        assert stats["skipped_rx"] == 150
        assert stats["total_tx"] == 1
        assert stats["channel_counts"] == {"VM_NET_CHAN": 1}
        assert len(tap.get_entries(limit=500, include_skipped=False)) < 256

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Group 5: /seed Receipt Capture + WaypointStore Persistence + REST API Suite
# ---------------------------------------------------------------------------


def test_seed_receipt_extraction_and_waypoint_store_persistence(tmp_path: Path) -> None:
    bot = GtnhClient(server_host="127.0.0.1", cwd=str(tmp_path), player_tick_interval=0)
    assert bot.known_seed is None

    # Spoofed player chat must be ignored
    bot._on_play_chat(_build_chat_payload({"text": "<Griefer> Seed: [123456789]"}))
    bot._on_play_chat(_build_chat_payload({"text": "Seed: [99999999999999999999999]"}))  # > int64
    assert bot.known_seed is None

    # Valid English / Forge bracketed receipt
    bot._on_play_chat(_build_chat_payload({"text": "\u00a7aSeed: [-8472910482910482910]"}))
    assert bot.known_seed == "-8472910482910482910"
    assert bot.get_status()["known_seed"] == "-8472910482910482910"
    assert bot.telemetry_snapshot()["known_seed"] == "-8472910482910482910"

    # Valid Chinese full-width colon & plain English & vanilla translation component
    bot._on_play_chat(_build_chat_payload({"text": "种子：[-1234567890]"}))
    assert bot.known_seed == "-1234567890"
    bot._on_play_chat(_build_chat_payload({"text": "种子: 42"}))
    assert bot.known_seed == "42"
    bot._on_play_chat(
        _build_chat_payload({"translate": "commands.seed.success", "with": ["-777888999"]})
    )
    assert bot.known_seed == "-777888999"

    # WaypointStore atomic write, reload, category filter, POSIX 0600, and 500-cap truncation
    wp_file = tmp_path / "waypoints.json"
    store = WaypointStore(wp_file)
    w1 = store.add_waypoint(label="Naquadah Vein", category="vein", dim=1, x=120, y=35, z=-450, note="Tier 7")
    w2 = store.add_waypoint(label="EBF Array", category="machine", dim=0, x=10, y=64, z=20)
    assert wp_file.is_file()
    assert list(tmp_path.glob("*.tmp")) == []
    assert [w["id"] for w in store.list_waypoints(category="vein")] == [w1["id"]]

    reloaded = WaypointStore(wp_file)
    assert len(reloaded.list_waypoints()) == 2
    assert reloaded.delete_waypoint(w2["id"]) is True
    assert reloaded.delete_waypoint("nonexistent") is False
    assert [w["id"] for w in WaypointStore(wp_file).list_waypoints()] == [w1["id"]]

    # Verify POSIX 0o600 chmod path (portable check even on Windows)
    chmod_modes: list[int] = []
    with (
        patch("mcc_web.gtnh.client.os.name", "posix"),
        patch("mcc_web.gtnh.client.os.fchmod", side_effect=lambda _fd, m: chmod_modes.append(m), create=True),
        patch.object(Path, "chmod", side_effect=lambda m: chmod_modes.append(m)),
    ):
        store.add_waypoint(label="PosixPermTest", category="custom", dim=0, x=1, y=64, z=1)
    assert 0o600 in chmod_modes

    # Verify 500-entry max cap
    capped = WaypointStore(tmp_path / "capped.json", max_entries=500)
    for idx in range(505):
        capped.add_waypoint(label=f"WP-{idx}", category="custom", dim=0, x=idx, y=64, z=0)
    items = WaypointStore(tmp_path / "capped.json").list_waypoints()
    assert len(items) == 500
    assert items[0]["label"] == "WP-5"
    assert items[-1]["label"] == "WP-504"


class TestV06Wave2RestApi(AioHTTPTestCase):
    async def get_application(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base_dir = Path(temp.name)
        self.config_mgr = ConfigManager(str(self.base_dir / "web_config.json"))
        self.token = self.config_mgr.create_token()
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.cookie_headers = {"Cookie": f"mcc_token={self.token}"}
        self.bot = GtnhClient(
            server_host="127.0.0.1",
            server_port=25565,
            account_type="offline",
            login="Wave2Bot",
            cwd=str(self.base_dir),
            mode="gtnh_interactive",
            auto_restart=False,
            query_mod_list=False,
        )
        self.instance_mgr = MultiInstanceManager(
            base_dir=str(self.base_dir),
            default_proc_mgr=self.bot,
            cfg_manager=self.config_mgr,
        )
        app = create_app(self.config_mgr, self.bot, self.instance_mgr)
        # Keep ping endpoint assertions deterministic on fast loopback (rate limiting is tested separately).
        app[APP_CTX_KEY].rate_limiter = DualRateLimiter(ping_rate=100.0, ping_burst=100.0)
        return app

    async def test_egress_ping_packet_tap_and_waypoints_endpoints(self) -> None:
        # 1. GET /api/network/egress (auth + zero credential exposure)
        unauth = await self.client.get("/api/network/egress")
        self.assertEqual(unauth.status, 401)

        with patch.dict(
            os.environ,
            {
                "MCC_MC_PROXY": "socks5h://secretUser:secretPass@10.0.0.9:1080",
                "MCC_AUTH_PROXY": "http://authUser:authPass@10.0.0.9:8080",
                "MCC_DISABLE_SRV": "false",
            },
            clear=False,
        ):
            egress_resp = await self.client.get("/api/network/egress", headers=self.headers)
            self.assertEqual(egress_resp.status, 200)
            egress_json = await egress_resp.json()
            raw_text = json.dumps(egress_json)
            self.assertTrue(egress_json["proxy_configured"])
            self.assertEqual(egress_json["proxy_scheme"], "socks5h")
            self.assertEqual(egress_json["proxy_host"], "10.0.0.9:1080")
            self.assertEqual(egress_json["auth"]["proxy_host"], "10.0.0.9:8080")
            self.assertNotIn("secretUser", raw_text)
            self.assertNotIn("secretPass", raw_text)
            self.assertNotIn("authUser", raw_text)
            self.assertNotIn("authPass", raw_text)

        # 2. POST /api/ping & GET /api/instances/{id}/ping (with mod_diff + CSRF check)
        csrf_bad = await self.client.post(
            "/api/ping",
            json={"host": "127.0.0.1", "port": 25565},
            headers={**self.cookie_headers, "Origin": "https://evil.example"},
        )
        self.assertEqual(csrf_bad.status, 403)

        bad_host = await self.client.post(
            "/api/ping",
            json={"host": "bad\r\nhost", "port": 25565},
            headers=self.headers,
        )
        self.assertEqual(bad_host.status, 400)

        missing_inst_ping = await self.client.get(
            "/api/instances/does_not_exist/ping", headers=self.headers
        )
        self.assertEqual(missing_inst_ping.status, 404)

        # Find an unbound ephemeral port to confirm 502 error response on connection refusal
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            closed_port = s.getsockname()[1]
        unreachable = await self.client.post(
            "/api/ping",
            json={"host": "127.0.0.1", "port": closed_port, "timeout": 1.0},
            headers=self.headers,
        )
        self.assertEqual(unreachable.status, 502)
        self.assertFalse((await unreachable.json())["ok"])

        slp_data = {
            "version": {"name": "1.7.10", "protocol": 5},
            "description": "\u00a7bTest GTNH Server",
            "players": {"online": 3, "max": 20, "sample": [{"name": "Alice", "id": "1"}]},
            "modinfo": {
                "type": "FML",
                "modList": [
                    {"modid": "FML", "version": "7.10.99.99"},
                    {"modid": "gregtech", "version": "5.09.51"},  # changed from 5.09.50
                    {"modid": "newmod", "version": "1.0.0"},  # added
                ],
            },
        }
        async with _start_mock_slp_server(status_payload=slp_data, reply_pong=True) as mock_port:
            with patch.dict(os.environ, {"MCC_MC_PROXY": ""}, clear=False):
                ping_resp = await self.client.post(
                    "/api/ping",
                    json={"host": "127.0.0.1", "port": mock_port, "forge": True},
                    headers=self.headers,
                )
                self.assertEqual(ping_resp.status, 200)
                ping_body = await ping_resp.json()
                self.assertTrue(ping_body["ok"])
                self.assertEqual(ping_body["motd"], "Test GTNH Server")
                self.assertEqual(ping_body["players"]["sample"], ["Alice"])
                self.assertIsNotNone(ping_body["latency_ms"])

                # Configure default instance to point at mock_port and populate baseline mods
                self.instance_mgr.instances_meta["default"]["server_port"] = mock_port
                self.bot.server_port = mock_port
                self.bot._handshake_mods = {
                    "FML": "7.10.99.99",
                    "gregtech": "5.09.50",
                    "oldmod": "0.9.0",
                }
                inst_ping = await self.client.get(
                    "/api/instances/default/ping", headers=self.headers
                )
                self.assertEqual(inst_ping.status, 200)
                inst_ping_body = await inst_ping.json()
                self.assertEqual(
                    inst_ping_body["mod_diff"],
                    {
                        "added": {"newmod": "1.0.0"},
                        "removed": {"oldmod": "0.9.0"},
                        "changed": {"gregtech": {"from": "5.09.50", "to": "5.09.51"}},
                    },
                )

        # 3. GET & POST /api/instances/{id}/packet-tap (/clear)
        self.bot.packet_tap.record_rx(0x00, 5, skipped=False)
        self.bot.packet_tap.record_rx(0x21, 8192, skipped=True)
        self.bot.packet_tap.record_tx(0x17, 24, channel="BQ_NET_CHAN", discriminator=2)

        tap_resp = await self.client.get(
            "/api/instances/default/packet-tap?limit=10&dir=all&include_skipped=false",
            headers=self.headers,
        )
        self.assertEqual(tap_resp.status, 200)
        tap_body = await tap_resp.json()
        self.assertEqual(tap_body["stats"]["total_rx"], 2)
        self.assertEqual(tap_body["stats"]["skipped_rx"], 1)
        self.assertEqual(tap_body["stats"]["total_tx"], 1)
        self.assertEqual(len(tap_body["entries"]), 2)

        chan_resp = await self.client.get(
            "/api/instances/default/packet-tap?channel=BQ_NET_CHAN",
            headers=self.headers,
        )
        chan_body = await chan_resp.json()
        self.assertEqual(len(chan_body["entries"]), 1)
        self.assertEqual(chan_body["entries"][0]["discriminator"], 2)

        clear_csrf = await self.client.post(
            "/api/instances/default/packet-tap/clear",
            headers={**self.cookie_headers, "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(clear_csrf.status, 403)

        clear_resp = await self.client.post(
            "/api/instances/default/packet-tap/clear",
            headers=self.headers,
        )
        self.assertEqual(clear_resp.status, 200)
        clear_body = await clear_resp.json()
        self.assertEqual(clear_body["stats"]["buffered"], 0)
        self.assertEqual(clear_body["stats"]["total_rx"], 0)

        # 4. GET / POST / DELETE /api/instances/{id}/waypoints (auto-coords + PIN lock + CSRF)
        self.bot.known_seed = "-424242"
        # While offline, omitting x/y/z returns 400 offline
        offline_wp = await self.client.post(
            "/api/instances/default/waypoints",
            json={"label": "Offline Spot", "category": "custom"},
            headers=self.headers,
        )
        self.assertEqual(offline_wp.status, 400)
        self.assertEqual((await offline_wp.json())["code"], "offline")

        # Bring bot online at eye Y = 65.62 (feet Y = 64), X = 100.7 (100), Z = -200.2 (-201), dim = 7
        self.bot.in_game_status = "online"
        self.bot.dimension = 7
        self.bot.position = (100.7, 65.62, -200.2)
        self.bot._raw_eye_y = 65.62
        self.bot._pos_synced = True

        # Enable PIN lock on default instance -> verify POST & DELETE require valid PIN
        self.instance_mgr.instances_meta["default"]["pin_hash"] = self.instance_mgr._hash_pin("2468")

        no_pin_resp = await self.client.post(
            "/api/instances/default/waypoints",
            json={"label": "Twilight Portal", "category": "vein"},
            headers=self.headers,
        )
        self.assertEqual(no_pin_resp.status, 403)
        self.assertTrue((await no_pin_resp.json())["pin_required"])

        add_resp = await self.client.post(
            "/api/instances/default/waypoints",
            json={
                "label": "Twilight Vein",
                "category": "vein",
                "note": "Auto-filled from live player position",
                "pin": "2468",
            },
            headers=self.headers,
        )
        self.assertEqual(add_resp.status, 201)
        created_wp = (await add_resp.json())["waypoint"]
        self.assertEqual(
            (created_wp["dim"], created_wp["x"], created_wp["y"], created_wp["z"]),
            (7, 100, 64, -201),
        )

        list_resp = await self.client.get(
            "/api/instances/default/waypoints?category=vein",
            headers=self.headers,
        )
        self.assertEqual(list_resp.status, 200)
        list_body = await list_resp.json()
        self.assertEqual(list_body["known_seed"], "-424242")
        self.assertEqual(list_body["current_pos"], {"dim": 7, "x": 100, "y": 64, "z": -201})
        self.assertEqual(len(list_body["waypoints"]), 1)

        # DELETE without PIN -> 403; DELETE with X-Instance-Pin -> 200
        del_nopin = await self.client.delete(
            f"/api/instances/default/waypoints/{created_wp['id']}",
            headers=self.headers,
        )
        self.assertEqual(del_nopin.status, 403)

        del_ok = await self.client.delete(
            f"/api/instances/default/waypoints/{created_wp['id']}",
            headers={**self.headers, "X-Instance-Pin": "2468"},
        )
        self.assertEqual(del_ok.status, 200)
        self.assertEqual((await del_ok.json())["deleted"], created_wp["id"])

        after_del = await self.client.get("/api/instances/default/waypoints", headers=self.headers)
        self.assertEqual((await after_del.json())["waypoints"], [])
