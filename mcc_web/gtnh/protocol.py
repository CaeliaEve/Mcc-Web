"""Minecraft 1.7.10 and Forge wire codecs."""

from __future__ import annotations

import asyncio
import codecs
import json
import re
import struct
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.utils import CryptographyDeprecationWarning

from .nbt import NbtCompound, read_nbt_from_buffer, write_nbt_to_buffer

PROTOCOL_VERSION = 5
HANDSHAKE_C2S_HANDSHAKE = 0x00
_MAX_S3F_PAYLOAD_SIZE = 4 * 1024 * 1024
DEFAULT_MAX_PACKET_SIZE = 4 * 1024 * 1024
LOGIN_MAX_PACKET_SIZE = 256 * 1024
PLAY_MAX_PACKET_SIZE = 8 * 1024 * 1024
MAX_CHAT_DEPTH = 32

LOGIN_S2C_DISCONNECT = 0x00
LOGIN_S2C_ENCRYPTION_REQUEST = 0x01
LOGIN_S2C_SUCCESS = 0x02
LOGIN_C2S_START = 0x00
LOGIN_C2S_ENCRYPTION_RESPONSE = 0x01

PLAY_S2C_KEEP_ALIVE = 0x00
PLAY_S2C_JOIN_GAME = 0x01
PLAY_S2C_CHAT = 0x02
PLAY_S2C_TIME_UPDATE = 0x03
PLAY_S2C_UPDATE_HEALTH = 0x06
PLAY_S2C_RESPAWN = 0x07
PLAY_S2C_PLAYER_POS_LOOK = 0x08
PLAY_S2C_HELD_ITEM_CHANGE = 0x09
PLAY_S2C_SPAWN_PLAYER = 0x0C
PLAY_S2C_DESTROY_ENTITIES = 0x13
PLAY_S2C_ENTITY_TELEPORT = 0x18
PLAY_S2C_SET_EXPERIENCE = 0x1F
PLAY_S2C_OPEN_WINDOW = 0x2D
PLAY_S2C_CLOSE_WINDOW = 0x2E
PLAY_S2C_SET_SLOT = 0x2F
PLAY_S2C_WINDOW_ITEMS = 0x30
PLAY_S2C_CONFIRM_TRANSACTION = 0x32
PLAY_S2C_STATISTICS = 0x37
PLAY_S2C_PLAYER_LIST_ITEM = 0x38
PLAY_S2C_CUSTOM_PAYLOAD = 0x3F
PLAY_S2C_DISCONNECT = 0x40

PLAY_C2S_KEEP_ALIVE = 0x00
PLAY_C2S_CHAT = 0x01
PLAY_C2S_PLAYER = 0x03
PLAY_C2S_PLAYER_POS_LOOK = 0x06
PLAY_C2S_PLAYER_DIGGING = 0x07
PLAY_C2S_PLAYER_BLOCK_PLACEMENT = 0x08
PLAY_C2S_HELD_ITEM_CHANGE = 0x09
PLAY_C2S_CLOSE_WINDOW = 0x0D
PLAY_C2S_CLICK_WINDOW = 0x0E
PLAY_C2S_CONFIRM_TRANSACTION = 0x0F
PLAY_C2S_CLIENT_STATUS = 0x16
PLAY_C2S_CUSTOM_PAYLOAD = 0x17
CLIENT_STATUS_RESPAWN = 0
CLIENT_STATUS_REQUEST_STATS = 1


def _check_varint_limit(max_bytes: int) -> None:
    if not 1 <= max_bytes <= 5:
        raise ValueError("VarInt byte limit must be between 1 and 5")


def _check_string_length(text: str, max_len: int) -> None:
    # Java counts UTF-16 code units, including both halves of a surrogate pair.
    if len(text.encode("utf-16-le")) // 2 > max_len:
        raise ValueError("String exceeds character limit")


_STRUCT_BYTE = struct.Struct(">b")
_STRUCT_SHORT = struct.Struct(">h")
_STRUCT_USHORT = struct.Struct(">H")
_STRUCT_INT = struct.Struct(">i")
_STRUCT_LONG = struct.Struct(">q")
_STRUCT_FLOAT = struct.Struct(">f")
_STRUCT_DOUBLE = struct.Struct(">d")


class BufferReader:
    def __init__(self, data: bytes | bytearray | memoryview) -> None:
        view = memoryview(data)
        self._view = view if view.format == "B" and view.ndim == 1 else view.cast("B")
        self._len = len(self._view)
        self._offset = 0

    def remaining(self) -> int:
        return self._len - self._offset

    def read_memoryview(self, length: int) -> memoryview:
        if length < 0:
            raise ValueError("Negative byte length")
        end = self._offset + length
        if end > self._len:
            raise ValueError("Truncated packet data")
        chunk = self._view[self._offset:end]
        self._offset = end
        return chunk

    def read_bytes(self, length: int) -> bytes:
        return self.read_memoryview(length).tobytes()

    def read_rest(self) -> bytes:
        return self.read_bytes(self.remaining())

    def read_varint(self, max_bytes: int = 5) -> int:
        _check_varint_limit(max_bytes)
        value = 0
        view = self._view
        offset = self._offset
        total = self._len
        for index in range(max_bytes):
            if offset >= total:
                raise ValueError("Truncated packet data")
            byte = view[offset]
            offset += 1
            if index == 4 and byte > 0x0F:
                raise ValueError("VarInt exceeds 32 bits")
            value |= (byte & 0x7F) << (index * 7)
            if not byte & 0x80:
                self._offset = offset
                return value - (1 << 32) if value & (1 << 31) else value
        raise ValueError("VarInt exceeds byte limit")

    def read_varshort(self) -> int:
        low = self.read_ushort()
        if low & 0x8000:
            return (low & 0x7FFF) | (self.read_ubyte() << 15)
        return low

    def read_string(self, max_len: int = 32767) -> str:
        length = self.read_varint()
        if not 0 <= length <= max_len * 4:
            raise ValueError("Invalid UTF-8 string byte length")
        text = codecs.utf_8_decode(self.read_memoryview(length), "strict", True)[0]
        _check_string_length(text, max_len)
        return text

    def _unpack(self, fmt: struct.Struct) -> Any:
        end = self._offset + fmt.size
        if end > self._len:
            raise ValueError("Truncated packet data")
        value = fmt.unpack_from(self._view, self._offset)[0]
        self._offset = end
        return value

    def read_byte(self) -> int:
        return self._unpack(_STRUCT_BYTE)

    def read_ubyte(self) -> int:
        if self._offset >= self._len:
            raise ValueError("Truncated packet data")
        value = self._view[self._offset]
        self._offset += 1
        return value

    def read_short(self) -> int:
        return self._unpack(_STRUCT_SHORT)

    def read_ushort(self) -> int:
        return self._unpack(_STRUCT_USHORT)

    def read_int(self) -> int:
        return self._unpack(_STRUCT_INT)

    def read_long(self) -> int:
        return self._unpack(_STRUCT_LONG)

    def read_float(self) -> float:
        return self._unpack(_STRUCT_FLOAT)

    def read_double(self) -> float:
        return self._unpack(_STRUCT_DOUBLE)

    def read_bool(self) -> bool:
        return self.read_ubyte() != 0


class BufferWriter:
    def __init__(self) -> None:
        self._data = bytearray()

    def write_bytes(self, data: bytes) -> None:
        self._data.extend(data)

    def getvalue(self) -> bytes:
        return bytes(self._data)

    to_bytes = getvalue

    def write_varint(self, value: int, max_bytes: int = 5) -> None:
        _check_varint_limit(max_bytes)
        if not -(1 << 31) <= value < (1 << 31):
            raise ValueError("VarInt requires a signed 32-bit integer")
        value &= 0xFFFFFFFF
        if value.bit_length() > max_bytes * 7:
            raise ValueError("VarInt exceeds byte limit")
        while value >= 0x80:
            self.write_ubyte((value & 0x7F) | 0x80)
            value >>= 7
        self.write_ubyte(value)

    def write_varshort(self, value: int) -> None:
        if not 0 <= value <= 0x7FFFFF:
            raise ValueError("VarShort requires an unsigned 23-bit integer")
        high = value >> 15
        self.write_ushort((value & 0x7FFF) | (0x8000 if high else 0))
        if high:
            self.write_ubyte(high)

    def write_string(self, s: str, max_len: int = 32767) -> None:
        _check_string_length(s, max_len)
        data = s.encode("utf-8")
        if len(data) > min(32767, max_len * 4):
            raise ValueError("String exceeds UTF-8 byte limit")
        self.write_varint(len(data))
        self.write_bytes(data)

    def write_byte(self, value: int) -> None:
        self.write_bytes(struct.pack(">b", value))

    def write_ubyte(self, value: int) -> None:
        self._data.append(value)

    def write_short(self, value: int) -> None:
        self.write_bytes(struct.pack(">h", value))

    def write_ushort(self, value: int) -> None:
        self.write_bytes(struct.pack(">H", value))

    def write_int(self, value: int) -> None:
        self.write_bytes(struct.pack(">i", value))

    def write_long(self, value: int) -> None:
        self.write_bytes(struct.pack(">q", value))

    def write_float(self, value: float) -> None:
        self.write_bytes(struct.pack(">f", value))

    def write_double(self, value: float) -> None:
        self.write_bytes(struct.pack(">d", value))

    def write_bool(self, value: bool) -> None:
        self.write_ubyte(int(bool(value)))


@dataclass
class ItemStack:
    item_id: int
    count: int
    damage: int
    nbt: NbtCompound | None = None

    def to_dict(self) -> dict:
        return {
            "item_id": self.item_id,
            "count": self.count,
            "damage": self.damage,
            "nbt": self.nbt.to_python() if self.nbt is not None else None,
        }


@dataclass(frozen=True)
class ItemWireFormat:
    """Wire encoding options for PacketBuffer ItemStacks on modded 1.7.10 servers."""

    int_item_id: bool = False
    trailing_varint_count: bool = False
    large_nbt: bool = False

    @classmethod
    def from_mods(cls, mods: Mapping[str, str] | None) -> ItemWireFormat:
        if not mods:
            return cls()
        return cls(
            int_item_id=("endlessids_blockitem" in mods or "endlessids" in mods),
            trailing_varint_count=("modularui" in mods),
            large_nbt=("hodgepodge" in mods),
        )


def read_item_stack(
    reader: BufferReader, *, item_format: ItemWireFormat | None = None
) -> ItemStack | None:
    fmt = item_format or ItemWireFormat()
    item_id = reader.read_int() if fmt.int_item_id else reader.read_short()
    if item_id < 0:
        return None
    count = reader.read_byte()
    damage = reader.read_short()
    nbt = read_nbt_from_buffer(reader, large_nbt=fmt.large_nbt)
    if fmt.trailing_varint_count:
        count = reader.read_varint()
    return ItemStack(item_id, count, damage, nbt)


def write_item_stack(
    writer: BufferWriter, stack: ItemStack | None, *, item_format: ItemWireFormat | None = None
) -> None:
    fmt = item_format or ItemWireFormat()
    if stack is None:
        if fmt.int_item_id:
            writer.write_int(-1)
        else:
            writer.write_short(-1)
        return
    if stack.item_id < 0:
        raise ValueError("An occupied slot must have a nonnegative item ID")
    if fmt.int_item_id:
        writer.write_int(stack.item_id)
    else:
        writer.write_short(stack.item_id)
    if fmt.trailing_varint_count:
        # Java ByteBuf.writeByte writes the low 8 bits, followed by VarInt real stackSize.
        writer.write_ubyte(stack.count & 0xFF)
    else:
        writer.write_byte(stack.count)
    writer.write_short(stack.damage)
    write_nbt_to_buffer(writer, stack.nbt, large_nbt=fmt.large_nbt)
    if fmt.trailing_varint_count:
        writer.write_varint(stack.count)


class _AesEcbCfb8Cipher:
    """AES-128-ECB 16-byte shift-register CFB8 fallback (100% wire-compatible)."""

    _DECRYPT_BATCH = 256

    def __init__(self, shared_secret: bytes) -> None:
        secret = bytes(shared_secret)
        if len(secret) != 16:
            raise ValueError("AES-CFB8 shared secret must be 16 bytes")
        aes_cls = getattr(algorithms, "AES128", algorithms.AES)
        cipher = Cipher(aes_cls(secret), modes.ECB())
        self._enc_ecb = cipher.encryptor()
        self._dec_ecb = cipher.encryptor()
        self._enc_reg = bytearray(secret)
        self._dec_reg = bytearray(secret)
        self._scratch = bytearray(32)

    def encrypt(self, data: bytes) -> bytes:
        if not data:
            return b""
        out = bytearray(len(data))
        reg = self._enc_reg
        scratch = self._scratch
        update_into = self._enc_ecb.update_into
        for idx, plain in enumerate(data):
            update_into(reg, scratch)
            cipher_byte = plain ^ scratch[0]
            out[idx] = cipher_byte
            reg[:-1] = reg[1:]
            reg[-1] = cipher_byte
        return bytes(out)

    def decrypt(self, data: bytes) -> bytes:
        if not data:
            return b""
        total = len(data)
        out = bytearray(total)
        view = memoryview(data)
        reg = self._dec_reg
        update = self._dec_ecb.update
        pos = 0
        while pos < total:
            chunk_len = min(self._DECRYPT_BATCH, total - pos)
            chunk = view[pos : pos + chunk_len]
            window = bytes(reg) + chunk.tobytes()
            blocks = b"".join(window[i : i + 16] for i in range(chunk_len))
            keystream = update(blocks)[::16]
            for i in range(chunk_len):
                out[pos + i] = chunk[i] ^ keystream[i]
            reg[:] = window[-16:]
            pos += chunk_len
        return bytes(out)


def _build_native_cfb8_pair(shared_secret: bytes) -> tuple[Any, Any] | None:
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", CryptographyDeprecationWarning)
            try:
                from cryptography.hazmat.decrepit.ciphers.modes import CFB8 as cfb8_cls
            except ImportError:
                cfb8_cls = getattr(modes, "CFB8", None)
            if cfb8_cls is None:
                return None
            aes_cls = getattr(algorithms, "AES128", algorithms.AES) if len(shared_secret) == 16 else algorithms.AES
            cipher = Cipher(aes_cls(shared_secret), cfb8_cls(shared_secret))
            encryptor = cipher.encryptor()
            decryptor = cipher.decryptor()
        if any(issubclass(w.category, CryptographyDeprecationWarning) for w in caught):
            return None
        return encryptor, decryptor
    except (UnsupportedAlgorithm, AttributeError, NotImplementedError):
        return None


class AesCfb8Cipher:
    def __init__(self, shared_secret: bytes) -> None:
        secret = bytes(shared_secret)
        if len(secret) != 16:
            raise ValueError("AES-CFB8 shared secret must be 16 bytes")
        pair = _build_native_cfb8_pair(secret)
        if pair is not None:
            self._encryptor, self._decryptor = pair
            self._fallback: _AesEcbCfb8Cipher | None = None
        else:
            self._encryptor = None
            self._decryptor = None
            self._fallback = _AesEcbCfb8Cipher(secret)

    def encrypt(self, data: bytes) -> bytes:
        if self._fallback is not None:
            return self._fallback.encrypt(data)
        return self._encryptor.update(data)

    def decrypt(self, data: bytes) -> bytes:
        if self._fallback is not None:
            return self._fallback.decrypt(data)
        return self._decryptor.update(data)


def _encode_packet_frame(packet_id: int, payload: bytes = b"") -> tuple[bytes, int]:
    packet = BufferWriter()
    packet.write_varint(packet_id)
    body = packet.getvalue() + payload
    header = BufferWriter()
    header.write_varint(len(body))
    return header.getvalue() + body, len(body)


def encode_packet(packet_id: int, payload: bytes = b"") -> bytes:
    return _encode_packet_frame(packet_id, payload)[0]


class PacketStream:
    _READ_CHUNK_SIZE = 65536
    _SKIP_CHUNK_SIZE = 16384
    _COMPACT_THRESHOLD = 65536

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        max_packet_size: int = DEFAULT_MAX_PACKET_SIZE,
        write_timeout: float = 15.0,
        on_write_meta: Callable[[int, int], None] | None = None,
    ) -> None:
        if max_packet_size < 1:
            raise ValueError("max_packet_size must be positive")
        if write_timeout <= 0:
            raise ValueError("write_timeout must be positive")
        self._reader = reader
        self._writer = writer
        self._max_packet_size = int(max_packet_size)
        self._write_timeout = float(write_timeout)
        self._cipher: AesCfb8Cipher | None = None
        self._write_lock = asyncio.Lock()
        self._rx_buf = bytearray()
        self._rx_pos = 0
        self._on_write_meta = on_write_meta
        self._on_write_tap: Callable[[int, int, bytes], None] | None = None

    @property
    def max_packet_size(self) -> int:
        return self._max_packet_size

    @max_packet_size.setter
    def max_packet_size(self, value: int) -> None:
        self.set_max_packet_size(value)

    def set_max_packet_size(self, max_packet_size: int) -> None:
        if max_packet_size < 1:
            raise ValueError("max_packet_size must be positive")
        self._max_packet_size = int(max_packet_size)

    def enable_encryption(self, shared_secret: bytes) -> None:
        cipher = AesCfb8Cipher(shared_secret)
        remaining = len(self._rx_buf) - self._rx_pos
        if remaining > 0:
            unread = bytes(memoryview(self._rx_buf)[self._rx_pos:])
            self._rx_buf[:] = cipher.decrypt(unread)
            self._rx_pos = 0
        elif self._rx_buf or self._rx_pos:
            self._rx_buf.clear()
            self._rx_pos = 0
        self._cipher = cipher

    def _compact_rx_buf(self) -> None:
        if self._rx_pos >= len(self._rx_buf):
            if self._rx_buf:
                self._rx_buf.clear()
            self._rx_pos = 0
        elif self._rx_pos >= self._COMPACT_THRESHOLD:
            del self._rx_buf[:self._rx_pos]
            self._rx_pos = 0

    async def _read_chunk(self, max_bytes: int, *, idle_timeout: float | None = None) -> bytes:
        coro = self._reader.read(max_bytes)
        if idle_timeout is not None and idle_timeout > 0:
            return await asyncio.wait_for(coro, timeout=idle_timeout)
        return await coro

    async def _fill_rx_buf(
        self, max_bytes: int = _READ_CHUNK_SIZE, *, idle_timeout: float | None = None
    ) -> int:
        self._compact_rx_buf()
        chunk = await self._read_chunk(max_bytes, idle_timeout=idle_timeout)
        if not chunk:
            return 0
        self._rx_buf.extend(self._cipher.decrypt(chunk) if self._cipher is not None else chunk)
        return len(chunk)

    async def _read_varint_from_rx(
        self, *, idle_timeout: float | None = None, max_packet_bytes: int | None = None
    ) -> tuple[int, int]:
        limit_bytes = 5 if max_packet_bytes is None else min(5, max_packet_bytes)
        value = 0
        for index in range(limit_bytes):
            if self._rx_pos >= len(self._rx_buf):
                if await self._fill_rx_buf(idle_timeout=idle_timeout) == 0:
                    raise asyncio.IncompleteReadError(b"", 1)
            byte = self._rx_buf[self._rx_pos]
            self._rx_pos += 1
            if index == 4 and byte > 0x0F:
                raise ValueError("VarInt exceeds 32 bits")
            value |= (byte & 0x7F) << (index * 7)
            if not byte & 0x80:
                signed = value - (1 << 32) if value & (1 << 31) else value
                return signed, index + 1
        if max_packet_bytes is not None and max_packet_bytes < 5:
            raise ValueError("Truncated packet data")
        raise ValueError("VarInt exceeds byte limit")

    async def _skip_bytes(self, count: int, *, idle_timeout: float | None = None) -> None:
        if count <= 0:
            self._compact_rx_buf()
            return
        avail = len(self._rx_buf) - self._rx_pos
        if avail >= count:
            self._rx_pos += count
            self._compact_rx_buf()
            return
        remaining = count - avail
        self._rx_buf.clear()
        self._rx_pos = 0
        while remaining > 0:
            chunk = await self._read_chunk(
                min(self._SKIP_CHUNK_SIZE, remaining), idle_timeout=idle_timeout
            )
            if not chunk:
                raise asyncio.IncompleteReadError(b"", remaining)
            if self._cipher is not None:
                self._cipher.decrypt(chunk)
            remaining -= len(chunk)

    async def read_packet(
        self,
        *,
        idle_timeout: float | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        max_packet_size: int | None = None,
        keep_packet_ids: frozenset[int] | set[int] | None = None,
        on_packet_meta: Callable[[int, int, bool], None] | None = None,
    ) -> tuple[int, bytes]:
        limit = self._max_packet_size if max_packet_size is None else int(max_packet_size)
        if limit < 1:
            raise ValueError("max_packet_size must be positive")
        length, _ = await self._read_varint_from_rx(idle_timeout=idle_timeout)
        if not 1 <= length <= limit:
            raise ValueError(f"Invalid packet length: {length} (max {limit})")
        packet_id, pid_len = await self._read_varint_from_rx(
            idle_timeout=idle_timeout, max_packet_bytes=length
        )
        body_remaining = length - pid_len
        if keep_packet_ids is not None and packet_id not in keep_packet_ids:
            await self._skip_bytes(body_remaining, idle_timeout=idle_timeout)
            if on_packet_meta is not None:
                on_packet_meta(packet_id, length, True)
            return packet_id, b""

        report_progress = on_progress is not None and length >= 32768
        avail = len(self._rx_buf) - self._rx_pos
        if avail >= body_remaining:
            if report_progress:
                assert on_progress is not None
                on_progress(length, length)
        else:
            if report_progress and avail > 0:
                assert on_progress is not None
                on_progress(pid_len + avail, length)
            while len(self._rx_buf) - self._rx_pos < body_remaining:
                need = body_remaining - (len(self._rx_buf) - self._rx_pos)
                read_size = min(self._SKIP_CHUNK_SIZE, need) if report_progress else self._READ_CHUNK_SIZE
                got = await self._fill_rx_buf(read_size, idle_timeout=idle_timeout)
                if got == 0:
                    partial = bytes(memoryview(self._rx_buf)[self._rx_pos:])
                    raise asyncio.IncompleteReadError(partial, body_remaining)
                if report_progress:
                    assert on_progress is not None
                    got_body = min(body_remaining, len(self._rx_buf) - self._rx_pos)
                    on_progress(pid_len + got_body, length)

        if body_remaining > 0:
            end_pos = self._rx_pos + body_remaining
            payload = bytes(memoryview(self._rx_buf)[self._rx_pos:end_pos])
            self._rx_pos = end_pos
        else:
            payload = b""
        self._compact_rx_buf()
        if on_packet_meta is not None:
            on_packet_meta(packet_id, length, False)
        return packet_id, payload

    async def write_packet(
        self,
        packet_id: int,
        payload: bytes = b"",
        *,
        on_write_meta: Callable[[int, int], None] | None = None,
    ) -> None:
        frame, body_len = _encode_packet_frame(packet_id, payload)
        async with self._write_lock:
            if self._cipher is not None:
                frame = self._cipher.encrypt(frame)
            self._writer.write(frame)
            await asyncio.wait_for(self._writer.drain(), timeout=self._write_timeout)
        meta_cb = self._on_write_meta if on_write_meta is None else on_write_meta
        if meta_cb is not None:
            meta_cb(packet_id, body_len)
        if self._on_write_tap is not None:
            self._on_write_tap(packet_id, body_len, payload)

    async def close(self) -> None:
        self._writer.close()
        await self._writer.wait_closed()


def decode_s3f_custom_payload(
    payload: bytes, *, max_size: int = _MAX_S3F_PAYLOAD_SIZE
) -> tuple[str, bytes]:
    reader = BufferReader(payload)
    channel = reader.read_string(20)
    length = reader.read_varshort()
    if length > max_size:
        raise ValueError("Server custom payload exceeds the Forge size limit")
    return channel, reader.read_bytes(length)


def encode_c17_custom_payload(channel: str, data: bytes) -> bytes:
    if len(data) >= 32767:
        raise ValueError("Client custom payload must be shorter than 32767 bytes")
    writer = BufferWriter()
    writer.write_string(channel, 20)
    writer.write_short(len(data))
    writer.write_bytes(data)
    return writer.getvalue()


def decode_c17_custom_payload(payload: bytes) -> tuple[str, bytes]:
    reader = BufferReader(payload)
    channel = reader.read_string(20)
    length = reader.read_short()
    if length < 0:
        raise ValueError("Negative client custom payload length")
    return channel, reader.read_bytes(length)


def _read_fml_string(reader: BufferReader) -> str:
    return codecs.utf_8_decode(
        reader.read_memoryview(reader.read_varint(max_bytes=2)), "strict", True
    )[0]


def _write_fml_string(writer: BufferWriter, text: str) -> None:
    data = text.encode("utf-8")
    writer.write_varint(len(data), max_bytes=2)
    writer.write_bytes(data)


def _read_fml_substitutions(reader: BufferReader) -> set[str]:
    return {_read_fml_string(reader) for _ in range(reader.read_varint(max_bytes=3))}


def parse_fml_handshake(data: bytes) -> dict:
    reader = BufferReader(data)
    discriminator = reader.read_byte()
    if discriminator == 0:
        version = reader.read_ubyte()
        return {
            "type": "server_hello",
            "protocol_version": version,
            "override_dimension": reader.read_int() if version > 1 else 0,
        }
    if discriminator == 1:
        return {"type": "client_hello", "protocol_version": reader.read_ubyte()}
    if discriminator == 2:
        mods = {
            _read_fml_string(reader): _read_fml_string(reader)
            for _ in range(reader.read_varint(max_bytes=2))
        }
        return {"type": "mod_list", "mods": mods}
    if discriminator == 3:
        mod_ids = {
            _read_fml_string(reader): reader.read_varint(max_bytes=3)
            for _ in range(reader.read_varint(max_bytes=3))
        }
        if reader.remaining():
            block_substitutions = _read_fml_substitutions(reader)
            item_substitutions = _read_fml_substitutions(reader)
        else:
            block_substitutions, item_substitutions = set(), set()
        return {
            "type": "mod_id_data",
            "mod_ids": mod_ids,
            "block_substitutions": block_substitutions,
            "item_substitutions": item_substitutions,
        }
    if discriminator == -1:
        return {"type": "handshake_ack", "phase": reader.read_ubyte()}
    if discriminator == -2:
        return {}
    raise ValueError(f"Unknown FML handshake discriminator: {discriminator}")


def extract_item_registry(mod_ids: Mapping[str, int]) -> dict[int, str]:
    registry: dict[int, str] = {}
    priorities: dict[int, int] = {}
    for key, item_id in mod_ids.items():
        priority = {"\x01": 1, "\x02": 2}.get(key[:1], 0)
        if priority >= priorities.get(item_id, -1):
            registry[item_id] = key[1:] if priority else key
            priorities[item_id] = priority
    return registry


def build_fml_register_payload(channels: Sequence[str]) -> bytes:
    return "\x00".join(channels).encode("utf-8")


def build_fml_client_hello(protocol_version: int = 2) -> bytes:
    if not 0 <= protocol_version <= 255:
        raise ValueError("FML protocol version must be between 0 and 255")
    return struct.pack(">bB", 1, protocol_version)


def build_fml_mod_list(mods: Mapping[str, str]) -> bytes:
    writer = BufferWriter()
    writer.write_byte(2)
    writer.write_varint(len(mods), max_bytes=2)
    for mod_id, version in mods.items():
        _write_fml_string(writer, mod_id)
        _write_fml_string(writer, version)
    return writer.getvalue()


def build_fml_handshake_ack(phase: int) -> bytes:
    if not 0 <= phase <= 255:
        raise ValueError("FML handshake phase must be between 0 and 255")
    return struct.pack(">bB", -1, phase)


def build_handshake(host: str, port: int, next_state: int = 2, *, forge: bool = True) -> bytes:
    writer = BufferWriter()
    writer.write_varint(PROTOCOL_VERSION)
    writer.write_string(host + "\x00FML\x00" if forge else host, 255)
    writer.write_ushort(port)
    writer.write_varint(next_state)
    return writer.getvalue()


def build_login_start(username: str) -> bytes:
    writer = BufferWriter()
    writer.write_string(username, 16)
    return writer.getvalue()


def build_encryption_response(encrypted_secret: bytes, encrypted_token: bytes) -> bytes:
    writer = BufferWriter()
    for data in (encrypted_secret, encrypted_token):
        if len(data) > 0x7FFF:
            raise ValueError("Encryption response field is too large")
        writer.write_short(len(data))
        writer.write_bytes(data)
    return writer.getvalue()


def build_keep_alive(keep_alive_id: int) -> bytes:
    return struct.pack(">i", keep_alive_id)


def build_chat(message: str) -> bytes:
    writer = BufferWriter()
    writer.write_string(message, 100)
    return writer.getvalue()


def build_player_on_ground(on_ground: bool = True) -> bytes:
    return struct.pack(">?", on_ground)


def build_player_pos_look(
    x: float,
    feet_y: float,
    head_y: float,
    z: float,
    yaw: float,
    pitch: float,
    on_ground: bool,
) -> bytes:
    return struct.pack(">ddddff?", x, feet_y, head_y, z, yaw, pitch, on_ground)


def build_held_item_change(slot: int) -> bytes:
    return struct.pack(">h", slot)


def build_player_digging(status: int, x: int, y: int, z: int, face: int) -> bytes:
    return struct.pack(">biBib", status, x, y, z, face)


def build_player_block_placement(
    x: int = -1,
    y: int = 255,
    z: int = -1,
    direction: int = -1,
    held_item: ItemStack | None = None,
    cx: int = 0,
    cy: int = 0,
    cz: int = 0,
    *,
    item_format: ItemWireFormat | None = None,
) -> bytes:
    writer = BufferWriter()
    # The air-use direction is also commonly represented as signed -1.
    direction = -1 if direction == 255 else direction
    writer.write_bytes(struct.pack(">iBib", x, y, z, direction))
    write_item_stack(writer, held_item, item_format=item_format)
    writer.write_bytes(struct.pack(">BBB", cx & 0xFF, cy & 0xFF, cz & 0xFF))
    return writer.getvalue()


def build_close_window(window_id: int) -> bytes:
    return struct.pack(">B", window_id & 0xFF)


def build_click_window(
    window_id: int, slot: int, button: int, action_number: int, mode: int,
    clicked_item: ItemStack | None = None,
    *,
    item_format: ItemWireFormat | None = None,
) -> bytes:
    writer = BufferWriter()
    writer.write_bytes(struct.pack(">Bhbhb", window_id & 0xFF, slot, button, action_number, mode))
    write_item_stack(writer, clicked_item, item_format=item_format)
    return writer.getvalue()


def build_confirm_transaction(window_id: int, action_number: int, accepted: bool) -> bytes:
    return struct.pack(">Bh?", window_id & 0xFF, action_number, accepted)


def build_client_status(action_id: int = 0) -> bytes:
    return struct.pack(">b", action_id)


def parse_login_disconnect(payload: bytes) -> str:
    return BufferReader(payload).read_string()


def parse_encryption_request(payload: bytes) -> dict[str, str | bytes]:
    reader = BufferReader(payload)
    return {
        "server_id": reader.read_string(20),
        "public_key": reader.read_bytes(reader.read_short()),
        "verify_token": reader.read_bytes(reader.read_short()),
    }


def parse_login_success(payload: bytes) -> dict[str, str]:
    reader = BufferReader(payload)
    return {"uuid": reader.read_string(36), "username": reader.read_string(16)}


def parse_keep_alive(payload: bytes) -> int:
    return BufferReader(payload).read_int()


def parse_join_game(payload: bytes) -> dict[str, int | str | bool]:
    reader = BufferReader(payload)
    result: dict[str, int | str | bool] = {
        "entity_id": reader.read_int(),
        "gamemode": reader.read_ubyte(),
        "dimension": reader.read_byte(),
        "difficulty": reader.read_ubyte(),
        "max_players": reader.read_ubyte(),
        "level_type": reader.read_string(64),
        "has_int32_dimension": False,
    }
    # GTNH Hodgepodge MixinS01PacketJoinGame_FixDimensionID appends the full int32 dimension ID.
    if reader.remaining() >= 4:
        result["dimension"] = reader.read_int()
        result["has_int32_dimension"] = True
    return result


def parse_chat(payload: bytes) -> str:
    return BufferReader(payload).read_string()


_MC_COLOR_CODES: dict[str, str] = {
    "black": "0",
    "dark_blue": "1",
    "dark_green": "2",
    "dark_aqua": "3",
    "dark_red": "4",
    "dark_purple": "5",
    "gold": "6",
    "gray": "7",
    "dark_gray": "8",
    "blue": "9",
    "green": "a",
    "aqua": "b",
    "red": "c",
    "light_purple": "d",
    "yellow": "e",
    "white": "f",
}
_MC_STYLE_FLAGS: tuple[tuple[str, str], ...] = (
    ("bold", "l"),
    ("italic", "o"),
    ("underlined", "n"),
    ("strikethrough", "m"),
    ("obfuscated", "k"),
)
_MC_COLOR_STRIP_RE = re.compile(r"\u00a7.")
_TRANSLATE_TOKEN_RE = re.compile(r"%(?:(\d+)\$)?([s%])")
_CHAT_TRANSLATIONS: dict[str, str] = {
    "chat.type.text": "<%s> %s",
    "chat.type.emote": "* %s %s",
    "chat.type.announcement": "[%s] %s",
    "chat.type.admin": "[%s: %s]",
    "commands.seed.success": "Seed: %s",
    "commands.message.display.incoming": "%s whispers to you: %s",
    "commands.message.display.outgoing": "You whisper to %s: %s",
    "multiplayer.player.joined": "%s joined the game",
    "multiplayer.player.joined.renamed": "%s (formerly known as %s) joined the game",
    "multiplayer.player.left": "%s left the game",
    "chat.type.achievement": "%s has just earned the achievement %s",
    "death.attack.inFire": "%s went up in flames",
    "death.attack.onFire": "%s burned to death",
    "death.attack.lava": "%s tried to swim in lava",
    "death.attack.drown": "%s drowned",
    "death.attack.fall": "%s hit the ground too hard",
    "death.attack.outOfWorld": "%s fell out of the world",
    "death.attack.mob": "%s was slain by %s",
    "death.attack.player": "%s was slain by %s",
    "death.attack.arrow": "%s was shot by %s",
    "death.attack.explosion.player": "%s was blown up by %s",
    "death.attack.magic": "%s was killed by magic",
    "death.attack.generic": "%s died",
}

_ChatStyle = tuple[str, tuple[bool, bool, bool, bool, bool]]
_DEFAULT_CHAT_STYLE: _ChatStyle = ("", (False, False, False, False, False))


def _style_codes(style: _ChatStyle) -> str:
    color, flags = style
    parts = [f"\u00a7{color}"] if color else []
    for active, (_, code) in zip(flags, _MC_STYLE_FLAGS):
        if active:
            parts.append(f"\u00a7{code}")
    return "".join(parts)


def extract_chat_text(
    json_str: str, *, strip_colors: bool = True, max_depth: int = MAX_CHAT_DEPTH
) -> str:
    """Flatten Minecraft JSON chat components with style inheritance and common vanilla templates."""
    chunks: list[str] = []
    emitted_style: list[_ChatStyle | None] = [_DEFAULT_CHAT_STYLE]
    depth_limit = max(0, int(max_depth))

    def emit(text: str, style: _ChatStyle) -> None:
        if not text:
            return
        if not strip_colors:
            current = emitted_style[0]
            if current != style:
                codes = _style_codes(style)
                if current == _DEFAULT_CHAT_STYLE and not chunks:
                    if codes:
                        chunks.append(codes)
                else:
                    chunks.append(f"\u00a7r{codes}")
                emitted_style[0] = style
            if "\u00a7" in text:
                emitted_style[0] = None
        chunks.append(text)

    def resolve_style(component: dict[str, object], inherited: _ChatStyle) -> _ChatStyle:
        color, flags = inherited
        raw_color = component.get("color")
        if isinstance(raw_color, str):
            mapped = _MC_COLOR_CODES.get(raw_color.strip().lower())
            if mapped is not None:
                color = mapped
            elif raw_color.strip().lower() == "reset":
                color = ""
                flags = _DEFAULT_CHAT_STYLE[1]
        next_flags = list(flags)
        for idx, (field, _) in enumerate(_MC_STYLE_FLAGS):
            val = component.get(field)
            if isinstance(val, bool):
                next_flags[idx] = val
        return color, (next_flags[0], next_flags[1], next_flags[2], next_flags[3], next_flags[4])

    def render_translation(
        key: str, args: list[object] | None, style: _ChatStyle, depth: int
    ) -> None:
        template = _CHAT_TRANSLATIONS.get(key)
        if template is None:
            emit(key, style)
            if args:
                for arg in args:
                    before = len(chunks)
                    flatten(arg, style, depth + 1)
                    if len(chunks) > before:
                        chunks.insert(before, " ")
                        if not strip_colors:
                            emitted_style[0] = None
            return
        auto_index = 0
        pos = 0
        arg_list = args or []
        for match in _TRANSLATE_TOKEN_RE.finditer(template):
            if match.start() > pos:
                emit(template[pos:match.start()], style)
            kind = match.group(2)
            if kind == "%":
                emit("%", style)
            else:
                explicit = match.group(1)
                if explicit is not None:
                    idx = int(explicit) - 1
                else:
                    idx = auto_index
                    auto_index += 1
                if 0 <= idx < len(arg_list):
                    flatten(arg_list[idx], style, depth + 1)
            pos = match.end()
        if pos < len(template):
            emit(template[pos:], style)

    def flatten(component: object, inherited: _ChatStyle, depth: int = 0) -> None:
        if depth > depth_limit:
            return
        if isinstance(component, str):
            emit(component, inherited)
        elif isinstance(component, list):
            for child in component:
                flatten(child, inherited, depth + 1)
        elif isinstance(component, dict):
            style = resolve_style(component, inherited)
            if "text" in component:
                text_val = component["text"]
                if isinstance(text_val, str):
                    emit(text_val, style)
                else:
                    flatten(text_val, style, depth + 1)
            elif "translate" in component:
                key = str(component["translate"])
                args = component.get("with")
                render_translation(key, args if isinstance(args, list) else None, style, depth)
            extra = component.get("extra")
            if extra is not None:
                flatten(extra, style, depth + 1)
        elif isinstance(component, (int, float, bool)):
            emit(str(component).lower(), inherited)

    try:
        flatten(json.loads(json_str), _DEFAULT_CHAT_STYLE, 0)
        text = "".join(chunks)
    except (ValueError, RecursionError):
        text = json_str
    if strip_colors:
        text = _MC_COLOR_STRIP_RE.sub("", text)
    return text


def parse_time_update(payload: bytes) -> dict[str, int]:
    reader = BufferReader(payload)
    return {
        "world_age": reader.read_long(),
        "time_of_day": reader.read_long(),
    }


def parse_update_health(payload: bytes) -> dict[str, float | int]:
    reader = BufferReader(payload)
    return {
        "health": reader.read_float(),
        "food": reader.read_short(),
        "saturation": reader.read_float(),
    }


def parse_set_experience(payload: bytes) -> dict[str, float | int]:
    reader = BufferReader(payload)
    return {
        "progress": reader.read_float(),
        "level": reader.read_short(),
        "total_xp": reader.read_short(),
    }


def parse_player_list_item(payload: bytes) -> dict[str, str | bool | int]:
    reader = BufferReader(payload)
    return {
        "name": reader.read_string(256),
        "online": reader.read_bool(),
        "ping": reader.read_short(),
    }


def parse_respawn(payload: bytes) -> dict[str, int | str]:
    reader = BufferReader(payload)
    return {
        "dimension": reader.read_int(),
        "difficulty": reader.read_ubyte(),
        "gamemode": reader.read_ubyte(),
        "level_type": reader.read_string(64),
    }


def parse_player_pos_look(payload: bytes) -> dict[str, float | bool]:
    reader = BufferReader(payload)
    return {
        "x": reader.read_double(),
        "y": reader.read_double(),
        "z": reader.read_double(),
        "yaw": reader.read_float(),
        "pitch": reader.read_float(),
        "on_ground": reader.read_bool(),
    }


def parse_held_item_change(payload: bytes) -> int:
    return BufferReader(payload).read_byte()


def parse_spawn_player(payload: bytes) -> dict[str, Any]:
    reader = BufferReader(payload)
    entity_id = reader.read_varint()
    uuid = reader.read_string(36)
    name = reader.read_string(16)
    data_count = reader.read_varint()
    if not 0 <= data_count <= 64:
        raise ValueError(f"Invalid spawn player property count: {data_count}")
    for _ in range(data_count):
        reader.read_string(32767)
        reader.read_string(32767)
        reader.read_string(32767)
    x = reader.read_int() / 32.0
    y = reader.read_int() / 32.0
    z = reader.read_int() / 32.0
    reader.read_byte()  # yaw
    reader.read_byte()  # pitch
    current_item = reader.read_short()
    return {
        "entity_id": entity_id,
        "uuid": uuid,
        "name": name,
        "x": x,
        "y": y,
        "z": z,
        "current_item": current_item,
    }


def parse_destroy_entities(payload: bytes) -> list[int]:
    reader = BufferReader(payload)
    count = reader.read_ubyte()
    return [reader.read_int() for _ in range(count)]


def parse_entity_teleport(payload: bytes) -> dict[str, Any]:
    reader = BufferReader(payload)
    entity_id = reader.read_int()
    x = reader.read_int() / 32.0
    y = reader.read_int() / 32.0
    z = reader.read_int() / 32.0
    yaw = reader.read_byte()
    pitch = reader.read_byte()
    return {
        "entity_id": entity_id,
        "x": x,
        "y": y,
        "z": z,
        "yaw": yaw,
        "pitch": pitch,
    }


def parse_open_window(payload: bytes) -> dict[str, int | str | bool | None]:
    reader = BufferReader(payload)
    window_id = reader.read_ubyte()
    window_type = reader.read_ubyte()
    return {
        "window_id": window_id,
        "window_type": window_type,
        "title": reader.read_string(32767),
        "slot_count": reader.read_ubyte(),
        "use_title": reader.read_bool(),
        "entity_id": reader.read_int() if window_type == 11 else None,
    }


def parse_close_window(payload: bytes) -> int:
    return BufferReader(payload).read_ubyte()


def parse_set_slot(
    payload: bytes, *, item_format: ItemWireFormat | None = None
) -> dict[str, int | ItemStack | None]:
    reader = BufferReader(payload)
    return {
        "window_id": reader.read_byte(),
        "slot": reader.read_short(),
        "item": read_item_stack(reader, item_format=item_format),
    }


def parse_window_items(
    payload: bytes, *, item_format: ItemWireFormat | None = None
) -> dict[str, int | list[ItemStack | None]]:
    reader = BufferReader(payload)
    window_id = reader.read_ubyte()
    count = reader.read_short()
    if count < 0:
        raise ValueError("Negative window item count")
    return {
        "window_id": window_id,
        "count": count,
        "items": [read_item_stack(reader, item_format=item_format) for _ in range(count)],
    }


def parse_window_items_tolerant(
    payload: bytes, *, item_format: ItemWireFormat | None = None
) -> tuple[int, list[ItemStack | None], Exception | None]:
    reader = BufferReader(payload)
    window_id = reader.read_ubyte()
    count = reader.read_short()
    if count < 0:
        raise ValueError("Negative window item count")
    items: list[ItemStack | None] = []
    for _ in range(count):
        try:
            items.append(read_item_stack(reader, item_format=item_format))
        except (ValueError, struct.error, IndexError) as error:
            items.extend([None] * (count - len(items)))
            return window_id, items, error
    return window_id, items, None


def parse_confirm_transaction(payload: bytes) -> dict[str, int | bool]:
    reader = BufferReader(payload)
    return {
        "window_id": reader.read_ubyte(),
        "action_number": reader.read_short(),
        "accepted": reader.read_bool(),
    }


def parse_disconnect(payload: bytes) -> str:
    return BufferReader(payload).read_string()


def parse_statistics(payload: bytes, *, max_entries: int = 65535) -> dict[str, int]:
    """Decode vanilla 1.7.10 Play S2C 0x37 Statistics packet (VarInt count + (name, VarInt) pairs)."""
    reader = BufferReader(payload)
    count = reader.read_varint()
    if count < 0 or count > max_entries:
        raise ValueError(f"Invalid statistics entry count: {count}")
    stats: dict[str, int] = {}
    for _ in range(count):
        name = reader.read_string(32767)
        value = reader.read_varint()
        stats[name] = value
    return stats
