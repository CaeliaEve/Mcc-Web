"""Typed Java NBT and the BetterQuesting/VendingMachine chunk format."""

from __future__ import annotations

import gc
import gzip
import math
import re
import struct
import sys
import uuid
import zlib
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from io import SEEK_CUR, BytesIO
from typing import TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    from .protocol import BufferReader, BufferWriter

(
    TAG_End,
    TAG_Byte,
    TAG_Short,
    TAG_Int,
    TAG_Long,
    TAG_Float,
    TAG_Double,
    TAG_Byte_Array,
    TAG_String,
    TAG_List,
    TAG_Compound,
    TAG_Int_Array,
) = range(12)

CHUNK_SIZE = 20_480
MAX_ASSEMBLY_SIZE = 16 * 1024 * 1024
MAX_DECOMPRESSED_SIZE = 64 * 1024 * 1024
QUEST_SYNC_ID = "betterquesting:quest_sync"
_GZIP_READ_SIZE = 256 * 1024
_MAX_COMPRESSED_TAG_SIZE = 2_097_152
_MAX_DEPTH = 512
_LONG_MASK = (1 << 64) - 1
_SUPPLEMENTARY = re.compile(r"[\U00010000-\U0010ffff]")


class NbtByte(int):
    __slots__ = ()


class NbtShort(int):
    __slots__ = ()


class NbtInt(int):
    __slots__ = ()


class NbtLong(int):
    __slots__ = ()


class NbtFloat(float):
    __slots__ = ()


class NbtDouble(float):
    __slots__ = ()


class NbtByteArray(bytes):
    __slots__ = ()


class NbtString(str):
    __slots__ = ()


@dataclass(slots=True)
class NbtList:
    elem_type: int
    items: list[NbtTag]


class NbtCompound(dict[str, "NbtTag"]):
    __slots__ = ()

    def get_str(self, key: str, default: str = "") -> str:
        value = self.get(key)
        return str(value) if isinstance(value, NbtString) else default

    def get_int(self, key: str, default: int = 0) -> int:
        value = self.get(key)
        return int(value) if isinstance(value, (NbtByte, NbtShort, NbtInt, NbtLong)) else default

    get_long = get_int
    get_byte = get_int

    def get_bool(self, key: str, default: bool = False) -> bool:
        return bool(self.get_byte(key, int(default)))

    def get_compound(self, key: str) -> NbtCompound:
        value = self.get(key)
        return value if isinstance(value, NbtCompound) else NbtCompound()

    def get_list(self, key: str) -> NbtList:
        value = self.get(key)
        return value if isinstance(value, NbtList) else NbtList(TAG_End, [])

    def get_byte_array(self, key: str) -> bytes:
        value = self.get(key)
        return bytes(value) if isinstance(value, NbtByteArray) else b""

    def to_python(self) -> dict[str, JsonValue]:
        return {key: _to_python(value) for key, value in self.items()}


class NbtIntArray(list[int]):
    __slots__ = ()


NbtTag: TypeAlias = (
    NbtByte | NbtShort | NbtInt | NbtLong | NbtFloat | NbtDouble
    | NbtByteArray | NbtString | NbtList | NbtCompound | NbtIntArray
)
JsonValue: TypeAlias = (
    "None | int | float | str | list[JsonValue] | dict[str, JsonValue]"
)

_TAG_IDS: dict[type[NbtTag], int] = {
    NbtByte: TAG_Byte,
    NbtShort: TAG_Short,
    NbtInt: TAG_Int,
    NbtLong: TAG_Long,
    NbtFloat: TAG_Float,
    NbtDouble: TAG_Double,
    NbtByteArray: TAG_Byte_Array,
    NbtString: TAG_String,
    NbtList: TAG_List,
    NbtCompound: TAG_Compound,
    NbtIntArray: TAG_Int_Array,
}
_NUMERIC_TAGS: dict[int, tuple[struct.Struct, type[NbtTag]]] = {
    TAG_Byte: (struct.Struct(">b"), NbtByte),
    TAG_Short: (struct.Struct(">h"), NbtShort),
    TAG_Int: (struct.Struct(">i"), NbtInt),
    TAG_Long: (struct.Struct(">q"), NbtLong),
    TAG_Float: (struct.Struct(">f"), NbtFloat),
    TAG_Double: (struct.Struct(">d"), NbtDouble),
}
_SHORT = struct.Struct(">H")
_INT = struct.Struct(">i")
_INTEGER_IDS = (TAG_Byte, TAG_Short, TAG_Int, TAG_Long)

# A projection can keep a tag as is, select fields in a compound, or select
# fields in each element of a list of compounds.
_Fields: TypeAlias = "dict[str, int | tuple[int, ...] | _Fields | list[int | _Fields]]"
_QUEST_UUID: _Fields = {"questIDHigh": TAG_Long, "questIDLow": TAG_Long}
_QUEST_ITEM: _Fields = {
    "id": (*_INTEGER_IDS, TAG_String), "Damage": _INTEGER_IDS,
    "Count": _INTEGER_IDS, "tag": TAG_Compound,
}
_QUEST_PROPERTIES: _Fields = {
    "name": TAG_String, "desc": TAG_String, "icon": _QUEST_ITEM,
    "ismain": _INTEGER_IDS, "isMain": _INTEGER_IDS, "visibility": TAG_String,
    "repeattime": _INTEGER_IDS, "global": _INTEGER_IDS, "globalshare": _INTEGER_IDS,
    "tasklogic": TAG_String, "questlogic": TAG_String,
}
_NAMESPACED_PROPERTIES: _Fields = {**_QUEST_PROPERTIES, "betterquesting": _QUEST_PROPERTIES}
_QUEST_CONFIG: _Fields = {
    "properties": _NAMESPACED_PROPERTIES,
    "properties.betterquesting": _QUEST_PROPERTIES,
    "preRequisites": [_QUEST_UUID],
    "tasks": [{"index": _INTEGER_IDS, "taskID": TAG_String}],
    "rewards": [{
        "index": _INTEGER_IDS, "rewardID": TAG_String, "rewards": [_QUEST_ITEM], "choices": [_QUEST_ITEM],
    }],
}
_QUEST_ENTRY: _Fields = {
    **_QUEST_UUID,
    "config": _QUEST_CONFIG,
    "progress": {
        "completed": [{"uuid": TAG_String, "claimed": _INTEGER_IDS, "timestamp": _INTEGER_IDS}],
        "tasks": [{"index": _INTEGER_IDS, "completeUsers": [TAG_String]}],
    },
}


def _to_python(tag: NbtTag) -> JsonValue:
    if isinstance(tag, NbtCompound):
        result: dict[str, JsonValue] = {}
        for key, value in tag.items():
            result[key] = _to_python(value)
        return result
    if isinstance(tag, NbtList):
        items: list[JsonValue] = []
        for item in tag.items:
            items.append(_to_python(item))
        return items
    if isinstance(tag, (NbtByteArray, NbtIntArray)):
        return [int(item) for item in tag]
    if isinstance(tag, float):
        return float(tag) if math.isfinite(tag) else None
    if isinstance(tag, str):
        return str(tag)
    return int(tag)


def _read_exact(buf: BytesIO, size: int) -> bytes:
    if size < 0:
        raise ValueError("Negative NBT length")
    data = buf.read(size)
    if len(data) != size:
        raise ValueError("Truncated NBT")
    return data


def _read_utf(buf: BytesIO) -> str:
    size = _SHORT.unpack(_read_exact(buf, _SHORT.size))[0]
    data = _read_exact(buf, size).replace(b"\xc0\x80", b"\0")
    # Also accept ordinary UTF-8. The UTF-16 round trip joins Java surrogate
    # pairs into a code point while preserving unpaired surrogates.
    text = data.decode("utf-8", "surrogatepass")
    return text.encode("utf-16-be", "surrogatepass").decode("utf-16-be", "surrogatepass")


def _surrogate_pair(match: re.Match[str]) -> str:
    code = ord(match[0]) - 0x10000
    return chr(0xD800 + (code >> 10)) + chr(0xDC00 + (code & 0x3FF))


def _write_utf(buf: BytesIO, text: str) -> None:
    units = _SUPPLEMENTARY.sub(_surrogate_pair, text)
    data = units.encode("utf-8", "surrogatepass").replace(b"\0", b"\xc0\x80")
    if len(data) > 0xFFFF:
        raise ValueError("Modified UTF-8 string exceeds 65535 bytes")
    buf.write(_SHORT.pack(len(data)))
    buf.write(data)


def _read_list_header(buf: BytesIO) -> tuple[int, int]:
    elem_type = _read_exact(buf, 1)[0]
    size = _INT.unpack(_read_exact(buf, _INT.size))[0]
    if not TAG_End <= elem_type <= TAG_Int_Array or size < 0 or (size and elem_type == TAG_End):
        raise ValueError("Invalid NBT list type or length")
    return elem_type, size


def _read_payload(buf: BytesIO, tag_id: int, depth: int) -> NbtTag:
    if depth > _MAX_DEPTH:
        raise ValueError("NBT nesting is too deep")
    if tag_id in _NUMERIC_TAGS:
        fmt, wrapper = _NUMERIC_TAGS[tag_id]
        return wrapper(fmt.unpack(_read_exact(buf, fmt.size))[0])
    if tag_id == TAG_Byte_Array:
        size = _INT.unpack(_read_exact(buf, _INT.size))[0]
        return NbtByteArray(_read_exact(buf, size))
    if tag_id == TAG_String:
        return NbtString(_read_utf(buf))
    if tag_id == TAG_List:
        elem_type, size = _read_list_header(buf)
        items: list[NbtTag] = []
        for _ in range(size):
            items.append(_read_payload(buf, elem_type, depth + 1))
        return NbtList(elem_type, items)
    if tag_id == TAG_Compound:
        compound = NbtCompound()
        while (child_id := _read_exact(buf, 1)[0]) != TAG_End:
            name = _read_utf(buf)
            compound[name] = _read_payload(buf, child_id, depth + 1)
        return compound
    if tag_id == TAG_Int_Array:
        size = _INT.unpack(_read_exact(buf, _INT.size))[0]
        data = _read_exact(buf, size * _INT.size)
        return NbtIntArray(item for (item,) in _INT.iter_unpack(data))
    raise ValueError(f"Unsupported NBT tag ID: {tag_id}")


def _skip_exact(buf: BytesIO, size: int) -> None:
    if size < 0:
        raise ValueError("Negative NBT length")
    if size:
        # BytesIO permits seeking beyond EOF. Check the last byte without
        # copying the preceding payload or exporting the underlying buffer.
        buf.seek(size - 1, SEEK_CUR)
        _read_exact(buf, 1)


def _skip_utf(buf: BytesIO) -> None:
    _skip_exact(buf, _SHORT.unpack(_read_exact(buf, _SHORT.size))[0])


def _skip_fixed_list_elements(buf: BytesIO, elem_type: int, size: int, depth: int) -> bool:
    """Skip a list in one seek if its elements have fixed width."""
    if not size:
        return True
    if depth > _MAX_DEPTH:
        raise ValueError("NBT nesting is too deep")
    numeric = _NUMERIC_TAGS.get(elem_type)
    if numeric is None:
        return False
    _skip_exact(buf, size * numeric[0].size)
    return True


def skip_nbt_payload(buf: BytesIO, tag_id: int, depth: int = 0) -> None:
    """Advance past an NBT payload without decoding its values."""
    if depth > _MAX_DEPTH:
        raise ValueError("NBT nesting is too deep")
    numeric = _NUMERIC_TAGS.get(tag_id)
    if numeric is not None:
        _skip_exact(buf, numeric[0].size)
    elif tag_id in (TAG_Byte_Array, TAG_Int_Array):
        size = _INT.unpack(_read_exact(buf, _INT.size))[0]
        _skip_exact(buf, size if tag_id == TAG_Byte_Array else size * _INT.size)
    elif tag_id == TAG_String:
        _skip_utf(buf)
    elif tag_id == TAG_List:
        elem_type, size = _read_list_header(buf)
        if not _skip_fixed_list_elements(buf, elem_type, size, depth + 1):
            for _ in range(size):
                skip_nbt_payload(buf, elem_type, depth + 1)
    elif tag_id == TAG_Compound:
        while (child_id := _read_exact(buf, 1)[0]) != TAG_End:
            _skip_utf(buf)
            skip_nbt_payload(buf, child_id, depth + 1)
    else:
        raise ValueError(f"Unsupported NBT tag ID: {tag_id}")


def _read_selected_compound(buf: BytesIO, depth: int, fields: _Fields) -> NbtCompound:
    if depth > _MAX_DEPTH:
        raise ValueError("NBT nesting is too deep")
    result = NbtCompound()
    nonempty_namespace = None
    while (tag_id := _read_exact(buf, 1)[0]) != TAG_End:
        name = _read_utf(buf)
        field = fields.get(name)
        if tag_id == TAG_Compound and isinstance(field, dict):
            start = buf.tell()
            result[name] = _read_selected_compound(buf, depth + 1, field)
            if name in ("betterquesting", "properties.betterquesting"):
                nonempty_namespace = name if buf.tell() > start + 1 else None
        elif tag_id == TAG_List and isinstance(field, list):
            elem_type, size = _read_list_header(buf)
            element = field[0]
            if elem_type == TAG_Compound and isinstance(element, dict):
                result[name] = NbtList(elem_type, [
                    _read_selected_compound(buf, depth + 2, element) for _ in range(size)
                ])
            elif elem_type == element:
                result[name] = NbtList(elem_type, [
                    _read_payload(buf, elem_type, depth + 2) for _ in range(size)
                ])
            else:
                if not _skip_fixed_list_elements(buf, elem_type, size, depth + 2):
                    for _ in range(size):
                        skip_nbt_payload(buf, elem_type, depth + 2)
                result.pop(name, None)
        elif tag_id == field or (isinstance(field, tuple) and tag_id in field):
            result[name] = _read_payload(buf, tag_id, depth + 1)
        else:
            skip_nbt_payload(buf, tag_id, depth + 1)
            result.pop(name, None)
            if name == nonempty_namespace:
                nonempty_namespace = None

    # A namespace containing only ignored fields still wins over fallback
    # properties if it was nonempty on the wire.
    if nonempty_namespace and not result[nonempty_namespace]:
        if fields is _QUEST_CONFIG:
            result.pop("properties", None)
        else:
            result = NbtCompound({nonempty_namespace: result[nonempty_namespace]})
    return result


@dataclass(slots=True)
class QuestSyncPayload:
    merge: bool
    reset_completion: bool
    entry_count: int
    entries: Iterator[NbtCompound]


def read_quest_sync(data: bytes) -> QuestSyncPayload | None:
    """Read quest sync flags and stream the quest fields used by the panel."""
    buf = BytesIO(data)
    if _read_exact(buf, 1)[0] != TAG_Compound:
        raise ValueError("NBT root is not a compound")
    _read_utf(buf)
    header = NbtCompound()
    entry_start, entry_type, entry_count = 0, TAG_End, 0
    # Java can put ID and the sync flags after data. Locate them without
    # constructing the list, then rewind to read one projected quest at a time.
    while (tag_id := _read_exact(buf, 1)[0]) != TAG_End:
        name = _read_utf(buf)
        if name == "data":
            if tag_id == TAG_List:
                entry_type, entry_count = _read_list_header(buf)
                entry_start = buf.tell()
                if not _skip_fixed_list_elements(buf, entry_type, entry_count, 2):
                    for _ in range(entry_count):
                        skip_nbt_payload(buf, entry_type, 2)
                continue
            entry_type, entry_count = TAG_End, 0
        elif (name == "ID" and tag_id == TAG_String) or (
            name in ("merge", "resetCompletion") and tag_id in _INTEGER_IDS
        ):
            header[name] = _read_payload(buf, tag_id, 1)
            continue
        header.pop(name, None)
        skip_nbt_payload(buf, tag_id, 1)
    if buf.read(1):
        raise ValueError("Trailing data after NBT root")
    if header.get_str("ID") != QUEST_SYNC_ID:
        return None

    def entries() -> Iterator[NbtCompound]:
        if entry_type == TAG_Compound:
            buf.seek(entry_start)
            for _ in range(entry_count):
                yield _read_selected_compound(buf, 2, _QUEST_ENTRY)

    return QuestSyncPayload(header.get_bool("merge"), header.get_bool("resetCompletion"), entry_count, entries())


def _tag_id(tag: NbtTag) -> int:
    try:
        return _TAG_IDS[type(tag)]
    except KeyError as exc:
        raise ValueError(f"Expected a typed NBT value, got {type(tag).__name__}") from exc


def _write_payload(buf: BytesIO, tag: NbtTag, depth: int) -> None:
    if depth > _MAX_DEPTH:
        raise ValueError("NBT nesting is too deep")
    if isinstance(tag, (int, float)):
        fmt, _ = _NUMERIC_TAGS[_tag_id(tag)]
        buf.write(fmt.pack(tag))
    elif isinstance(tag, NbtByteArray):
        buf.write(_INT.pack(len(tag)))
        buf.write(tag)
    elif isinstance(tag, NbtString):
        _write_utf(buf, tag)
    elif isinstance(tag, NbtList):
        if not TAG_End <= tag.elem_type <= TAG_Int_Array or (tag.items and tag.elem_type == TAG_End):
            raise ValueError("Invalid NBT list element type")
        buf.write(bytes((tag.elem_type,)))
        buf.write(_INT.pack(len(tag.items)))
        for item in tag.items:
            if _tag_id(item) != tag.elem_type:
                raise ValueError("NBT list element does not match its declared type")
            _write_payload(buf, item, depth + 1)
    elif isinstance(tag, NbtCompound):
        for name, item in tag.items():
            buf.write(bytes((_tag_id(item),)))
            _write_utf(buf, name)
            _write_payload(buf, item, depth + 1)
        buf.write(b"\0")
    elif isinstance(tag, NbtIntArray):
        buf.write(_INT.pack(len(tag)))
        for item in tag:
            buf.write(_INT.pack(item))


def read_nbt(data: bytes) -> NbtCompound:
    """Read a named compound root, returning its contents."""
    buf = BytesIO(data)
    if _read_exact(buf, 1)[0] != TAG_Compound:
        raise ValueError("NBT root is not a compound")
    _read_utf(buf)
    tag = _read_payload(buf, TAG_Compound, 0)
    if buf.read(1):
        raise ValueError("Trailing data after NBT root")
    assert isinstance(tag, NbtCompound)
    return tag


def write_nbt(tag: NbtCompound, root_name: str = "") -> bytes:
    if not isinstance(tag, NbtCompound):
        raise ValueError("NBT root is not a compound")
    buf = BytesIO()
    buf.write(bytes((TAG_Compound,)))
    _write_utf(buf, root_name)
    try:
        _write_payload(buf, tag, 0)
    except (struct.error, OverflowError) as exc:
        raise ValueError("NBT number or length does not fit its tag type") from exc
    return buf.getvalue()


def _decompress_gzip_nbt(data: bytes) -> bytes:
    try:
        with gzip.GzipFile(fileobj=BytesIO(data)) as stream, BytesIO() as raw:
            remaining = MAX_DECOMPRESSED_SIZE + 1
            # A single large read can keep several copies of the output alive.
            # Bound the reader's temporary buffer while still validating GZIP.
            while remaining:
                size = min(remaining, _GZIP_READ_SIZE)
                block = stream.read(size)
                if len(block) < size and raw.tell() == 0:
                    return block
                raw.write(block)
                if len(block) < size:
                    return raw.getvalue()
                remaining -= len(block)
    except (EOFError, OSError, zlib.error) as exc:
        raise ValueError("Invalid GZIP NBT") from exc
    raise ValueError("Decompressed NBT exceeds 64 MiB")


def read_gzip_nbt(data: bytes) -> NbtCompound:
    return read_nbt(_decompress_gzip_nbt(data))


def reclaim_memory() -> None:
    gc.collect()
    if sys.platform == "linux":
        with suppress(OSError, AttributeError, ImportError):
            from ctypes import CDLL

            CDLL("libc.so.6").malloc_trim(0)


def write_gzip_nbt(tag: NbtCompound, root_name: str = "") -> bytes:
    return gzip.compress(write_nbt(tag, root_name), mtime=0)


def read_nbt_from_buffer(buf: BufferReader, *, large_nbt: bool = False) -> NbtCompound | None:
    size = buf.read_short()
    if size < 0:
        return None
    if large_nbt and size == 0x7FFF:
        size = buf.read_int()
        if size < 0:
            raise ValueError("Negative compressed NBT length")
    if size > _MAX_COMPRESSED_TAG_SIZE:
        raise ValueError("Compressed NBT exceeds 2 MiB")
    return read_gzip_nbt(buf.read_bytes(size))


def write_nbt_to_buffer(
    buf: BufferWriter, tag: NbtCompound | None, *, large_nbt: bool = False
) -> None:
    if tag is None:
        buf.write_short(-1)
        return
    data = write_gzip_nbt(tag)
    if large_nbt and len(data) >= 0x7FFF:
        if len(data) > _MAX_COMPRESSED_TAG_SIZE:
            raise ValueError("Compressed NBT exceeds 2 MiB")
        buf.write_short(0x7FFF)
        buf.write_int(len(data))
    elif len(data) > 0x7FFF:
        raise ValueError("Compressed NBT does not fit a signed short length")
    else:
        buf.write_short(len(data))
    buf.write_bytes(data)


def read_uuid_pair(tag: NbtCompound, prefix: str) -> uuid.UUID | None:
    high, low = tag.get(prefix + "High"), tag.get(prefix + "Low")
    if not isinstance(high, NbtLong) or not isinstance(low, NbtLong):
        return None
    return uuid.UUID(int=((high & _LONG_MASK) << 64) | (low & _LONG_MASK))


def _signed_long(value: int) -> NbtLong:
    return NbtLong(value if value < 1 << 63 else value - (1 << 64))


def write_uuid_pair(tag: NbtCompound, prefix: str, value: uuid.UUID) -> None:
    tag[prefix + "High"] = _signed_long(value.int >> 64)
    tag[prefix + "Low"] = _signed_long(value.int & _LONG_MASK)


def split_packet(payload: NbtCompound) -> list[NbtCompound]:
    data = write_gzip_nbt(payload)
    size = len(data)
    if size > MAX_ASSEMBLY_SIZE:
        raise ValueError("PacketAssembly size exceeds 16 MiB")
    chunks: list[NbtCompound] = []
    for offset in range(0, size, CHUNK_SIZE):
        end = min(offset + CHUNK_SIZE, size)
        chunk = NbtCompound(
            size=NbtInt(size),
            index=NbtInt(offset),
            end=NbtByte(int(end == size)),
            data=NbtByteArray(data[offset:end]),
        )
        chunks.append(chunk)
    return chunks


class PacketAssembly:
    CHUNK_SIZE = CHUNK_SIZE
    split_packet = staticmethod(split_packet)


class PacketAssembler:
    """Reassemble one ordered packet at a time on an already ordered stream."""

    def __init__(self) -> None:
        self._size = 0
        self._data = bytearray()

    @property
    def progress(self) -> dict[str, int | bool]:
        total = self._size
        received = len(self._data)
        return {
            "active": total > 0 and received < total,
            "received_bytes": received,
            "total_bytes": total,
        }

    def assemble(self, chunk: NbtCompound) -> NbtCompound | None:
        raw = self.assemble_nbt_bytes(chunk)
        return read_nbt(raw) if raw is not None else None

    def assemble_nbt_bytes(self, chunk: NbtCompound) -> bytes | None:
        """Reassemble and decompress a packet without decoding its NBT."""
        try:
            index, end, data = chunk.get("index"), chunk.get("end"), chunk.get("data")
            if not isinstance(index, NbtInt) or not isinstance(end, NbtByte) or not isinstance(data, NbtByteArray):
                raise ValueError("Invalid PacketAssembly chunk fields")
            size = chunk.get("size")
            if index == 0:
                if self._data:
                    self._reset()
                if not isinstance(size, NbtInt) or not 0 < size <= MAX_ASSEMBLY_SIZE:
                    raise ValueError("Invalid PacketAssembly size (maximum 16 MiB)")
                self._size = size
            elif "size" in chunk and (not isinstance(size, NbtInt) or size != self._size):
                raise ValueError("Inconsistent PacketAssembly size")
            stop = index + len(data)
            if not (0 <= index == len(self._data) and 0 < len(data) <= CHUNK_SIZE and stop <= self._size):
                raise ValueError("PacketAssembly chunk is out of bounds or out of order")
            if bool(end) != (stop == self._size):
                raise ValueError("Invalid PacketAssembly end marker")
            self._data.extend(data)
            if end:
                compressed = bytes(self._data)
                self._reset()
                return _decompress_gzip_nbt(compressed)
            return None
        except ValueError:
            self._reset()
            raise

    def _reset(self) -> None:
        self._size = 0
        self._data.clear()
