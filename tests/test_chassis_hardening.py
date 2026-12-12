"""Unit tests for protocol/auth/deploy/shutdown chassis hardening and MC 1.7.10 telemetry codecs."""

from __future__ import annotations

import asyncio
import json
import os
import random
import struct
import sys
import types
import warnings
from http.client import HTTPMessage
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.utils import CryptographyDeprecationWarning

from deploy import deploy
from mcc_web import main as main_mod
from mcc_web.gtnh import auth as auth_mod
from mcc_web.gtnh import protocol as proto
from mcc_web.gtnh.protocol import (
    DEFAULT_MAX_PACKET_SIZE,
    LOGIN_MAX_PACKET_SIZE,
    MAX_CHAT_DEPTH,
    PLAY_C2S_CLIENT_STATUS,
    PLAY_MAX_PACKET_SIZE,
    PLAY_S2C_PLAYER_LIST_ITEM,
    PLAY_S2C_SET_EXPERIENCE,
    PLAY_S2C_TIME_UPDATE,
    PLAY_S2C_UPDATE_HEALTH,
    AesCfb8Cipher,
    BufferReader,
    BufferWriter,
    PacketStream,
    _AesEcbCfb8Cipher,
    build_client_status,
    build_fml_client_hello,
    build_fml_handshake_ack,
    encode_packet,
    extract_chat_text,
    parse_fml_handshake,
    parse_player_list_item,
    parse_set_experience,
    parse_time_update,
    parse_update_health,
)


# ---------------------------------------------------------------------------
# 1. Graceful shutdown & deploy alignment
# ---------------------------------------------------------------------------


def test_main_passes_bounded_shutdown_timeout(tmp_path: Path):
    fake_app = object()
    fake_run_app = MagicMock()
    with (
        patch.object(main_mod, "ConfigManager", return_value=MagicMock(data={})),
        patch.object(main_mod, "MultiInstanceManager") as mgr_cls,
        patch.object(main_mod, "create_app", return_value=fake_app),
        patch.object(main_mod.web, "run_app", fake_run_app),
    ):
        mgr_cls.return_value.get_instance.return_value = MagicMock()
        main_mod.main(["--host", "127.0.0.1", "--port", "9099", "--data-dir", str(tmp_path)])

    fake_run_app.assert_called_once_with(
        fake_app, host="127.0.0.1", port=9099, shutdown_timeout=5.0
    )


def test_check_public_https_verifies_healthz_endpoint():
    class _FakeResponse:
        def __init__(self, status: int, body: bytes, hdrs: dict[str, str] | None = None):
            self.status = status
            self._body = body
            msg = HTTPMessage()
            for k, v in (hdrs or {}).items():
                msg[k] = v
            self.headers = msg

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def _run_with_health(health_status: int, health_body: bytes):
        seen_paths: list[str] = []

        class _FakeConn:
            def __init__(self, *_args, **_kwargs):
                self._next = None

            def request(self, _method: str, path: str, **_kwargs):
                seen_paths.append(path)
                if path == "/":
                    self._next = _FakeResponse(
                        200,
                        b'<div id="console-box"></div>',
                        {"X-Content-Type-Options": "nosniff"},
                    )
                elif path == "/healthz":
                    self._next = _FakeResponse(health_status, health_body)
                else:
                    raise AssertionError(f"Unexpected path: {path}")

            def getresponse(self):
                return self._next

            def close(self):
                pass

        args = deploy.parse_args(["--host", "panel.example.com", "--insecure-tls"])
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(deploy.http.client, "HTTPSConnection", _FakeConn),
        ):
            deploy.check_public_https(args)
        return seen_paths

    paths = _run_with_health(200, b'{"status":"ok"}')
    assert paths == ["/", "/healthz"]

    with pytest.raises(RuntimeError, match="/healthz"):
        _run_with_health(200, b'{"status":"degraded"}')

    with pytest.raises(RuntimeError, match="/healthz"):
        _run_with_health(503, b'{"status":"down"}')


# ---------------------------------------------------------------------------
# 2. AES-CFB8 deprecation-free handling & ECB shift-register fallback
# ---------------------------------------------------------------------------


def test_aes_cfb8_emits_zero_cryptography_deprecation_warnings():
    secret = random.Random(1337).randbytes(16)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        cipher = AesCfb8Cipher(secret)
        ct = cipher.encrypt(b"Minecraft 1.7.10 encrypted packet payload")
        pt = cipher.decrypt(ct)

    assert pt == b"Minecraft 1.7.10 encrypted packet payload"
    assert not [w for w in caught if issubclass(w.category, CryptographyDeprecationWarning)]


def _native_cfb8_mode(iv: bytes):
    try:
        from cryptography.hazmat.decrepit.ciphers.modes import CFB8 as decrepit_cfb8
    except ImportError:
        return modes.CFB8(iv)
    return decrepit_cfb8(iv)


def test_aes_ecb_cfb8_fallback_wire_compatible_with_native_cfb8():
    rng = random.Random(2026)
    secret = rng.randbytes(16)
    # Cover empty, sub-block, multi-block, and >256-byte batched decrypt paths.
    plaintext = rng.randbytes(1024)

    native_cipher = Cipher(algorithms.AES(secret), _native_cfb8_mode(secret))
    nat_enc = native_cipher.encryptor()
    nat_dec = native_cipher.decryptor()
    fallback = _AesEcbCfb8Cipher(secret)

    assert fallback.encrypt(b"") == b""
    assert fallback.decrypt(b"") == b""

    splits = [0, 1, 2, 7, 15, 16, 17, 33, 255, 256, 257, 600, 1024]
    ct_nat = b"".join(nat_enc.update(plaintext[a:b]) for a, b in zip(splits, splits[1:]))
    # Intentionally use different chunk boundaries on fallback encrypt.
    fb_splits = [0, 3, 19, 128, 400, 777, 1024]
    ct_fb = b"".join(fallback.encrypt(plaintext[a:b]) for a, b in zip(fb_splits, fb_splits[1:]))
    assert ct_fb == ct_nat

    # Cross-decrypt: fallback decrypts native ciphertext with varying chunk sizes,
    # and native decrypts fallback ciphertext.
    dec_splits = [0, 1, 5, 16, 17, 290, 610, 1024]
    pt_from_fb = b"".join(fallback.decrypt(ct_nat[a:b]) for a, b in zip(dec_splits, dec_splits[1:]))
    assert pt_from_fb == plaintext
    assert nat_dec.update(ct_fb) == plaintext


def test_aes_cfb8_falls_back_cleanly_on_deprecation_warning_or_removal(monkeypatch: pytest.MonkeyPatch):
    secret = bytes(range(16))
    payload = b"GTNH Forge encrypted handshake and play packets 0123456789"
    real_mode = _native_cfb8_mode(secret)
    expected_ct = Cipher(algorithms.AES(secret), real_mode).encryptor().update(payload)

    # Simulate cryptography versions without decrepit.ciphers.modes so modes.CFB8 paths are exercised.
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.decrepit.ciphers.modes", None)

    # Case A: modes.CFB8 emits CryptographyDeprecationWarning -> suppressed & falls back to ECB shift-register
    def _warn_cfb8(_iv: bytes):
        warnings.warn("CFB8 is deprecated", CryptographyDeprecationWarning, stacklevel=2)
        return real_mode

    fake_modes_warn = types.SimpleNamespace(CFB8=_warn_cfb8, ECB=modes.ECB)
    monkeypatch.setattr(proto, "modes", fake_modes_warn)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        c_warn = AesCfb8Cipher(secret)
        assert c_warn._fallback is not None
        assert c_warn.encrypt(payload) == expected_ct
        assert c_warn.decrypt(expected_ct) == payload
    assert not [w for w in caught if issubclass(w.category, CryptographyDeprecationWarning)]

    # Case B: modes.CFB8 removed -> falls back cleanly
    fake_modes_missing = types.SimpleNamespace(ECB=modes.ECB)
    monkeypatch.setattr(proto, "modes", fake_modes_missing)
    c_missing = AesCfb8Cipher(secret)
    assert c_missing._fallback is not None
    assert c_missing.encrypt(payload) == expected_ct
    assert c_missing.decrypt(expected_ct) == payload

    # Case C: backend raises UnsupportedAlgorithm -> falls back cleanly
    class _UnsupportedCfb8:
        def __init__(self, _iv: bytes):
            raise UnsupportedAlgorithm("CFB8 disabled")

    monkeypatch.setattr(proto, "modes", types.SimpleNamespace(CFB8=_UnsupportedCfb8, ECB=modes.ECB))
    c_unsup = AesCfb8Cipher(secret)
    assert c_unsup._fallback is not None
    assert c_unsup.encrypt(payload) == expected_ct
    assert c_unsup.decrypt(expected_ct) == payload

    # Case D: invalid secret length still raises ValueError in fallback mode
    with pytest.raises(ValueError, match="16 bytes"):
        AesCfb8Cipher(b"short")


def test_aes_cfb8_prefers_decrepit_cfb8_when_present(monkeypatch: pytest.MonkeyPatch):
    secret = bytes(range(16))
    real_mode = _native_cfb8_mode(secret)
    used_decrepit = False

    def _decrepit_cfb8(_iv: bytes):
        nonlocal used_decrepit
        used_decrepit = True
        return real_mode

    fake_mod = types.ModuleType("cryptography.hazmat.decrepit.ciphers.modes")
    fake_mod.CFB8 = _decrepit_cfb8  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.decrepit.ciphers.modes", fake_mod)

    cipher = AesCfb8Cipher(secret)
    assert used_decrepit is True
    assert cipher._fallback is None
    ct = cipher.encrypt(b"decrepit-test")
    assert cipher.decrypt(ct) == b"decrepit-test"


# ---------------------------------------------------------------------------
# 3. Zero-copy memoryview BufferReader
# ---------------------------------------------------------------------------


def test_buffer_reader_zero_copy_memoryview_and_types():
    w = BufferWriter()
    w.write_byte(-42)
    w.write_ubyte(200)
    w.write_short(-1234)
    w.write_ushort(65000)
    w.write_int(-987654)
    w.write_long(-(1 << 50))
    w.write_float(1.5)
    w.write_double(3.1415926535)
    w.write_bool(True)
    w.write_varint(300000)
    w.write_varshort(0x54321)
    w.write_string("GTNH 测试", 32)
    w.write_bytes(b"\xde\xad\xbe\xef")
    raw_bytes = w.getvalue()

    for container in (raw_bytes, bytearray(raw_bytes), memoryview(raw_bytes)):
        r = BufferReader(container)
        assert isinstance(r._view, memoryview)
        assert r.read_byte() == -42
        assert r.read_ubyte() == 200
        assert r.read_short() == -1234
        assert r.read_ushort() == 65000
        assert r.read_int() == -987654
        assert r.read_long() == -(1 << 50)
        assert r.read_float() == pytest.approx(1.5)
        assert r.read_double() == pytest.approx(3.1415926535)
        assert r.read_bool() is True
        assert r.read_varint() == 300000
        assert r.read_varshort() == 0x54321
        assert r.read_string(32) == "GTNH 测试"
        mv = r.read_memoryview(2)
        assert isinstance(mv, memoryview)
        assert mv.tobytes() == b"\xde\xad"
        rest = r.read_rest()
        assert isinstance(rest, bytes)
        assert rest == b"\xbe\xef"
        assert r.remaining() == 0

    # Zero-copy guarantee: mutating a backing bytearray is visible through read_memoryview,
    # while read_bytes returns an isolated bytes copy.
    backing = bytearray(b"ABCDEFGH")
    reader = BufferReader(backing)
    slice_mv = reader.read_memoryview(4)
    slice_bytes = reader.read_bytes(4)
    backing[0] = ord("Z")
    backing[4] = ord("Q")
    assert slice_mv[0] == ord("Z")
    assert slice_bytes == b"EFGH"

    # Truncated and invalid-length checks
    with pytest.raises(ValueError, match="Negative"):
        BufferReader(b"abc").read_bytes(-1)
    with pytest.raises(ValueError, match="Truncated"):
        BufferReader(b"\x01").read_int()
    with pytest.raises(ValueError, match="Truncated"):
        BufferReader(b"\x80\x80").read_varint()

    # Incomplete trailing multi-byte UTF-8 sequence must raise UnicodeDecodeError (final=True).
    bad_utf8 = BufferWriter()
    bad_utf8.write_varint(4)
    bad_utf8.write_bytes(b"abc\xc3")
    with pytest.raises(UnicodeDecodeError):
        BufferReader(bad_utf8.getvalue()).read_string(32)

    bad_fml = BufferWriter()
    bad_fml.write_byte(2)
    bad_fml.write_varint(1, max_bytes=2)
    bad_fml.write_varint(4, max_bytes=2)
    bad_fml.write_bytes(b"mod\xe2")
    bad_fml.write_varint(1, max_bytes=2)
    bad_fml.write_bytes(b"1")
    with pytest.raises(UnicodeDecodeError):
        parse_fml_handshake(bad_fml.getvalue())


# ---------------------------------------------------------------------------
# 4. Chat recursion depth guard
# ---------------------------------------------------------------------------


def test_extract_chat_text_recursion_depth_limit():
    assert MAX_CHAT_DEPTH == 32

    # 80-deep nested extra dicts should never crash and should truncate past max_depth.
    node: dict[str, object] = {"text": "DEEP_LEAF"}
    for i in range(80, 0, -1):
        node = {"text": f"{i},", "extra": node}
    rendered = extract_chat_text(json.dumps(node))
    assert rendered.startswith("1,2,3,")
    assert "DEEP_LEAF" not in rendered

    # Custom max_depth controls exact cutoff.
    shallow = {"text": "L0-", "extra": {"text": "L1-", "extra": {"text": "L2"}}}
    assert extract_chat_text(json.dumps(shallow), max_depth=1) == "L0-L1-"
    assert extract_chat_text(json.dumps(shallow), max_depth=2) == "L0-L1-L2"

    # 80-deep nested lists and translation args terminate safely.
    nested_list: object = "TAIL"
    for _ in range(80):
        nested_list = [nested_list]
    assert extract_chat_text(json.dumps(nested_list)) == ""

    nested_trans: dict[str, object] = {"text": "INNER"}
    for _ in range(80):
        nested_trans = {"translate": "chat.type.text", "with": ["A", nested_trans]}
    out_trans = extract_chat_text(json.dumps(nested_trans))
    assert "INNER" not in out_trans
    assert "<A>" in out_trans


# ---------------------------------------------------------------------------
# 5. Unsigned FML handshake protocol version / phase bytes
# ---------------------------------------------------------------------------


def test_fml_handshake_unsigned_version_and_phase_bytes():
    # Version 1: no override_dimension
    sh_v1 = parse_fml_handshake(struct.pack(">bB", 0, 1))
    assert sh_v1 == {"type": "server_hello", "protocol_version": 1, "override_dimension": 0}

    # Version 200 (>= 128): must be treated as unsigned 200 (> 1), NOT signed -56!
    sh_v200 = parse_fml_handshake(struct.pack(">bBi", 0, 200, 180))
    assert sh_v200 == {"type": "server_hello", "protocol_version": 200, "override_dimension": 180}

    # ClientHello roundtrip for high unsigned version byte
    raw_ch = build_fml_client_hello(200)
    assert parse_fml_handshake(raw_ch) == {"type": "client_hello", "protocol_version": 200}

    # HandshakeAck roundtrip and HandshakeReset (-2)
    raw_ack = build_fml_handshake_ack(130)
    assert parse_fml_handshake(raw_ack) == {"type": "handshake_ack", "phase": 130}
    assert parse_fml_handshake(struct.pack(">b", -2)) == {}

    with pytest.raises(ValueError):
        build_fml_client_hello(256)
    with pytest.raises(ValueError):
        build_fml_client_hello(-1)
    with pytest.raises(ValueError):
        build_fml_handshake_ack(256)


# ---------------------------------------------------------------------------
# 6. Configurable PacketStream max packet size (Login/Ping strict vs Play large)
# ---------------------------------------------------------------------------


def test_packet_stream_configurable_max_packet_size():
    assert LOGIN_MAX_PACKET_SIZE < DEFAULT_MAX_PACKET_SIZE < PLAY_MAX_PACKET_SIZE

    class _DummyWriter:
        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    async def _run() -> None:
        # Strict login/ping limit rejects oversized packet.
        big_login_payload = b"A" * (LOGIN_MAX_PACKET_SIZE + 64)
        reader = asyncio.StreamReader()
        reader.feed_data(encode_packet(0x00, big_login_payload))
        reader.feed_eof()
        stream = PacketStream(reader, _DummyWriter(), max_packet_size=LOGIN_MAX_PACKET_SIZE)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="Invalid packet length"):
            await stream.read_packet()

        # Upgrading stream to Play limit handles >4 MiB GTNH Play packets cleanly.
        gtnh_play_payload = b"G" * (5 * 1024 * 1024)
        play_reader = asyncio.StreamReader()
        play_reader.feed_data(encode_packet(0x3F, gtnh_play_payload))
        play_reader.feed_eof()
        play_stream = PacketStream(play_reader, _DummyWriter(), max_packet_size=LOGIN_MAX_PACKET_SIZE)  # type: ignore[arg-type]
        play_stream.set_max_packet_size(PLAY_MAX_PACKET_SIZE)
        assert play_stream.max_packet_size == PLAY_MAX_PACKET_SIZE
        pid, payload = await play_stream.read_packet()
        assert pid == 0x3F
        assert len(payload) == len(gtnh_play_payload)

        # Per-call max_packet_size override enforces strict cap without mutating stream default.
        medium_reader = asyncio.StreamReader()
        medium_reader.feed_data(encode_packet(0x02, b"B" * 2048))
        medium_reader.feed_eof()
        med_stream = PacketStream(medium_reader, _DummyWriter(), max_packet_size=PLAY_MAX_PACKET_SIZE)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="Invalid packet length"):
            await med_stream.read_packet(max_packet_size=1024)
        assert med_stream.max_packet_size == PLAY_MAX_PACKET_SIZE

        with pytest.raises(ValueError, match="positive"):
            PacketStream(asyncio.StreamReader(), _DummyWriter(), max_packet_size=0)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="positive"):
            med_stream.set_max_packet_size(-5)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 7. MC 1.7.10 Telemetry & Respawn codecs
# ---------------------------------------------------------------------------


def test_mc_1710_telemetry_and_respawn_codecs():
    # 0x03 Time Update (Long world_age, Long time_of_day)
    assert PLAY_S2C_TIME_UPDATE == 0x03
    assert parse_time_update(struct.pack(">qq", 9876543210, 6000)) == {
        "world_age": 9876543210,
        "time_of_day": 6000,
    }
    assert parse_time_update(struct.pack(">qq", 1200, -18000)) == {
        "world_age": 1200,
        "time_of_day": -18000,
    }
    with pytest.raises(ValueError, match="Truncated"):
        parse_time_update(b"\x00" * 15)

    # 0x06 Update Health (Float health, Short food, Float saturation)
    assert PLAY_S2C_UPDATE_HEALTH == 0x06
    hp = parse_update_health(struct.pack(">fhf", 14.5, 19, 3.25))
    assert hp["health"] == pytest.approx(14.5)
    assert hp["food"] == 19
    assert hp["saturation"] == pytest.approx(3.25)

    dead = parse_update_health(struct.pack(">fhf", 0.0, 0, 0.0))
    assert dead == {"health": 0.0, "food": 0, "saturation": 0.0}
    with pytest.raises(ValueError, match="Truncated"):
        parse_update_health(b"\x00" * 9)

    # 0x1F Set Experience (Float progress, Short level, Short total_xp)
    assert PLAY_S2C_SET_EXPERIENCE == 0x1F
    xp = parse_set_experience(struct.pack(">fhh", 0.625, 37, 2450))
    assert xp["progress"] == pytest.approx(0.625)
    assert xp["level"] == 37
    assert xp["total_xp"] == 2450
    with pytest.raises(ValueError, match="Truncated"):
        parse_set_experience(b"\x00" * 7)

    # 0x38 Player List Item (String name, Bool online, Short ping)
    assert PLAY_S2C_PLAYER_LIST_ITEM == 0x38
    w = BufferWriter()
    w.write_string("GTNHPlayer", 256)
    w.write_bool(True)
    w.write_short(42)
    assert parse_player_list_item(w.getvalue()) == {
        "name": "GTNHPlayer",
        "online": True,
        "ping": 42,
    }

    w_off = BufferWriter()
    w_off.write_string("\u00a7bVIP_Steve", 256)
    w_off.write_bool(False)
    w_off.write_short(0)
    assert parse_player_list_item(w_off.getvalue()) == {
        "name": "\u00a7bVIP_Steve",
        "online": False,
        "ping": 0,
    }
    with pytest.raises(ValueError, match="Truncated"):
        parse_player_list_item(b"\x05Steve\x01")

    # 0x16 Client Status (Byte action_id, default 0 = Perform Respawn)
    assert PLAY_C2S_CLIENT_STATUS == 0x16
    assert build_client_status() == b"\x00"
    assert build_client_status(0) == b"\x00"
    assert build_client_status(1) == b"\x01"
    assert build_client_status(2) == b"\x02"


# ---------------------------------------------------------------------------
# 8. Auth config downgrade protection (cross-check)
# ---------------------------------------------------------------------------


def test_auth_from_config_blocks_silent_offline_downgrade():
    for acct in ("yggdrasil", "YGGDRASIL", "mojang", "custom"):
        with pytest.raises(auth_mod.AuthError):
            asyncio.run(auth_mod.authenticate_from_config(acct, "Player", "", ""))
