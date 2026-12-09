"""Minecraft 1.7.10 and Forge wire codecs."""

from __future__ import annotations

import asyncio
import json
import struct
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .nbt import NbtCompound, read_nbt_from_buffer, write_nbt_to_buffer

PROTOCOL_VERSION = 5
HANDSHAKE_C2S_HANDSHAKE = 0x00
_MAX_S3F_PAYLOAD_SIZE = 4 * 1024 * 1024

LOGIN_S2C_DISCONNECT = 0x00
LOGIN_S2C_ENCRYPTION_REQUEST = 0x01
LOGIN_S2C_SUCCESS = 0x02
LOGIN_C2S_START = 0x00
LOGIN_C2S_ENCRYPTION_RESPONSE = 0x01

PLAY_S2C_KEEP_ALIVE = 0x00
PLAY_S2C_JOIN_GAME = 0x01
PLAY_S2C_CHAT = 0x02
PLAY_S2C_RESPAWN = 0x07
PLAY_S2C_PLAYER_POS_LOOK = 0x08
PLAY_S2C_HELD_ITEM_CHANGE = 0x09
PLAY_S2C_OPEN_WINDOW = 0x2D
PLAY_S2C_CLOSE_WINDOW = 0x2E
PLAY_S2C_SET_SLOT = 0x2F
PLAY_S2C_WINDOW_ITEMS = 0x30
PLAY_S2C_CONFIRM_TRANSACTION = 0x32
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


def _check_varint_limit(max_bytes: int) -> None:
    if not 1 <= max_bytes <= 5:
        raise ValueError("VarInt byte limit must be between 1 and 5")


def _check_string_length(text: str, max_len: int) -> None:
    # Java counts UTF-16 code units, including both halves of a surrogate pair.
    if len(text.encode("utf-16-le")) // 2 > max_len:
        raise ValueError("String exceeds character limit")


class BufferReader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._offset = 0

    def remaining(self) -> int:
        return len(self._data) - self._offset

    def read_bytes(self, length: int) -> bytes:
        if length < 0:
            raise ValueError("Negative byte length")
        end = self._offset + length
        if end > len(self._data):
            raise ValueError("Truncated packet data")
        data = self._data[self._offset:end]
        self._offset = end
        return data

    def read_rest(self) -> bytes:
        return self.read_bytes(self.remaining())

    def read_varint(self, max_bytes: int = 5) -> int:
        _check_varint_limit(max_bytes)
        value = 0
        for index in range(max_bytes):
            byte = self.read_ubyte()
            if index == 4 and byte > 0x0F:
                raise ValueError("VarInt exceeds 32 bits")
            value |= (byte & 0x7F) << (index * 7)
            if not byte & 0x80:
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
        text = self.read_bytes(length).decode("utf-8")
        _check_string_length(text, max_len)
        return text

    def read_byte(self) -> int:
        return struct.unpack(">b", self.read_bytes(1))[0]

    def read_ubyte(self) -> int:
        return self.read_bytes(1)[0]

    def read_short(self) -> int:
        return struct.unpack(">h", self.read_bytes(2))[0]

    def read_ushort(self) -> int:
        return struct.unpack(">H", self.read_bytes(2))[0]

    def read_int(self) -> int:
        return struct.unpack(">i", self.read_bytes(4))[0]

    def read_long(self) -> int:
        return struct.unpack(">q", self.read_bytes(8))[0]

    def read_float(self) -> float:
        return struct.unpack(">f", self.read_bytes(4))[0]

    def read_double(self) -> float:
        return struct.unpack(">d", self.read_bytes(8))[0]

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


class AesCfb8Cipher:
    def __init__(self, shared_secret: bytes) -> None:
        cipher = Cipher(algorithms.AES(shared_secret), modes.CFB8(shared_secret))
        self._encryptor = cipher.encryptor()
        self._decryptor = cipher.decryptor()

    def encrypt(self, data: bytes) -> bytes:
        return self._encryptor.update(data)

    def decrypt(self, data: bytes) -> bytes:
        return self._decryptor.update(data)


def encode_packet(packet_id: int, payload: bytes = b"") -> bytes:
    packet = BufferWriter()
    packet.write_varint(packet_id)
    body = packet.getvalue() + payload
    header = BufferWriter()
    header.write_varint(len(body))
    return header.getvalue() + body


class PacketStream:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        max_packet_size: int = 4 * 1024 * 1024,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._max_packet_size = max_packet_size
        self._cipher: AesCfb8Cipher | None = None
        self._write_lock = asyncio.Lock()

    def enable_encryption(self, shared_secret: bytes) -> None:
        self._cipher = AesCfb8Cipher(shared_secret)

    async def _read_exactly(self, length: int, *, idle_timeout: float | None = None) -> bytes:
        if idle_timeout is None or idle_timeout <= 0:
            data = await self._reader.readexactly(length)
            return self._cipher.decrypt(data) if self._cipher is not None else data
        buf = bytearray()
        while len(buf) < length:
            chunk = await asyncio.wait_for(
                self._reader.read(min(16384, length - len(buf))),
                timeout=idle_timeout,
            )
            if not chunk:
                raise asyncio.IncompleteReadError(bytes(buf), length)
            buf.extend(self._cipher.decrypt(chunk) if self._cipher is not None else chunk)
        return bytes(buf)

    async def read_packet(
        self,
        *,
        idle_timeout: float | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[int, bytes]:
        prefix = bytearray()
        for _ in range(5):
            byte = (await self._read_exactly(1, idle_timeout=idle_timeout))[0]
            prefix.append(byte)
            if not byte & 0x80:
                break
        length = BufferReader(bytes(prefix)).read_varint()
        if not 1 <= length <= self._max_packet_size:
            raise ValueError(f"Invalid packet length: {length}")
        if on_progress is not None and length >= 32768:
            buf = bytearray()
            while len(buf) < length:
                coro = self._reader.read(min(16384, length - len(buf)))
                chunk = (
                    await asyncio.wait_for(coro, timeout=idle_timeout)
                    if idle_timeout is not None and idle_timeout > 0
                    else await coro
                )
                if not chunk:
                    raise asyncio.IncompleteReadError(bytes(buf), length)
                buf.extend(self._cipher.decrypt(chunk) if self._cipher is not None else chunk)
                on_progress(len(buf), length)
            body = BufferReader(bytes(buf))
        else:
            body = BufferReader(await self._read_exactly(length, idle_timeout=idle_timeout))
        return body.read_varint(), body.read_rest()

    async def write_packet(self, packet_id: int, payload: bytes = b"") -> None:
        frame = encode_packet(packet_id, payload)
        async with self._write_lock:
            if self._cipher is not None:
                frame = self._cipher.encrypt(frame)
            self._writer.write(frame)
            await self._writer.drain()

    async def close(self) -> None:
        self._writer.close()
        await self._writer.wait_closed()


def decode_s3f_custom_payload(payload: bytes) -> tuple[str, bytes]:
    reader = BufferReader(payload)
    channel = reader.read_string(20)
    length = reader.read_varshort()
    if length > _MAX_S3F_PAYLOAD_SIZE:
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


def _read_fml_string(reader: BufferReader) -> str:
    return reader.read_bytes(reader.read_varint(max_bytes=2)).decode("utf-8")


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
        version = reader.read_byte()
        return {
            "type": "server_hello",
            "protocol_version": version,
            "override_dimension": reader.read_int() if version > 1 else 0,
        }
    if discriminator == 1:
        return {"type": "client_hello", "protocol_version": reader.read_byte()}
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
        return {"type": "handshake_ack", "phase": reader.read_byte()}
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
    return struct.pack(">bb", 1, protocol_version)


def build_fml_mod_list(mods: Mapping[str, str]) -> bytes:
    writer = BufferWriter()
    writer.write_byte(2)
    writer.write_varint(len(mods), max_bytes=2)
    for mod_id, version in mods.items():
        _write_fml_string(writer, mod_id)
        _write_fml_string(writer, version)
    return writer.getvalue()


def build_fml_handshake_ack(phase: int) -> bytes:
    return struct.pack(">bb", -1, phase)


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


def build_client_status(action_id: int) -> bytes:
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


def extract_chat_text(json_str: str, *, strip_colors: bool = True) -> str:
    """Flatten chat components, retaining translation keys when no locale is available."""

    def flatten(component: object) -> str:
        if isinstance(component, str):
            return component
        if isinstance(component, list):
            return "".join(flatten(child) for child in component)
        if isinstance(component, dict):
            if "text" in component:
                text = flatten(component["text"])
            elif "translate" in component:
                text = flatten(component["translate"])
                args = component.get("with")
                if isinstance(args, list):
                    text = " ".join(filter(None, [text, *(flatten(arg) for arg in args)]))
            else:
                text = ""
            return text + flatten(component.get("extra"))
        if isinstance(component, (int, float, bool)):
            return str(component).lower()
        return ""

    try:
        text = flatten(json.loads(json_str))
    except (ValueError, RecursionError):
        text = json_str
    if strip_colors:
        import re as _re
        text = _re.sub(r"\u00a7.", "", text)
    return text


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
