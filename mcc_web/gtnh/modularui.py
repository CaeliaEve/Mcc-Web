"""ModularUI2 packet codecs for GTNH."""

from dataclasses import dataclass

from .protocol import BufferReader, BufferWriter

MODULARUI_CHANNEL = "modularui2"
DISC_S_CLIPBOARD = 0
DISC_C_SYNC_CONFIG = 1
DISC_S_OPEN_GUI = 2
DISC_C_OPEN_GUI = 3
DISC_S_REOPEN_GUI = 4
DISC_C_REOPEN_GUI = 5
DISC_S_CLOSE_GUI = 6
DISC_C_CLOSE_GUI = 7
DISC_S_CLOSE_ALL_GUI = 8
DISC_C_CLOSE_ALL_GUI = 9
DISC_S_SYNC_HANDLER = 10
DISC_C_SYNC_HANDLER = 11
SYNC_VALUE_ID = 0

_MAX_STRING_BYTES = 32767


def read_string_safe(reader: BufferReader) -> str | None:
    length = reader.read_varint()
    if length > _MAX_STRING_BYTES:
        return None
    return reader.read_bytes(length).decode("utf-8") if length else ""


def write_string_safe(writer: BufferWriter, s: str | None) -> None:
    if s is None:
        writer.write_varint(_MAX_STRING_BYTES + 1)
        return
    encoded = s.encode("utf-8")
    if len(encoded) > _MAX_STRING_BYTES:
        raise ValueError("ModularUI2 string exceeds 32767 UTF-8 bytes")
    writer.write_varint(len(encoded))
    writer.write_bytes(encoded)


def read_byte_buf(reader: BufferReader) -> bytes:
    return reader.read_bytes(reader.read_varint())


def write_byte_buf(writer: BufferWriter, data: bytes) -> None:
    writer.write_varint(len(data))
    writer.write_bytes(data)


@dataclass
class OpenGuiPacket:
    window_id: int
    network_id: int
    factory_name: str | None
    data: bytes


@dataclass
class CloseGuiPacket:
    network_id: int
    dispose: bool


@dataclass
class SyncHandlerPacket:
    network_id: int
    panel: str | None
    key: str | None
    action: bool
    packet: bytes


def parse_modularui_s2c(
    data: bytes,
) -> OpenGuiPacket | CloseGuiPacket | SyncHandlerPacket | dict | None:
    reader = BufferReader(data)
    discriminator = reader.read_ubyte()
    # In Forge 1.7.10 SimpleIndexedCodec, registerBoth() registers the same class
    # under both the S2C (even) and C2S (odd) discriminator, overwriting the outbound
    # class->byte map to the odd ID (3, 7, 9, 11) for both directions. Accept both.
    if discriminator in (DISC_S_OPEN_GUI, DISC_C_OPEN_GUI):
        return OpenGuiPacket(
            reader.read_varint(),
            reader.read_varint(),
            read_string_safe(reader),
            read_byte_buf(reader),
        )
    if discriminator in (DISC_S_CLOSE_GUI, DISC_C_CLOSE_GUI):
        return CloseGuiPacket(reader.read_varint(), reader.read_bool())
    if discriminator in (DISC_S_CLOSE_ALL_GUI, DISC_C_CLOSE_ALL_GUI):
        return {"type": "close_all"}
    if discriminator in (DISC_S_SYNC_HANDLER, DISC_C_SYNC_HANDLER):
        return SyncHandlerPacket(
            reader.read_varint(),
            read_string_safe(reader),
            read_string_safe(reader),
            reader.read_bool(),
            read_byte_buf(reader),
        )
    return None


def build_close_gui_c2s(network_id: int, dispose: bool = True) -> bytes:
    writer = BufferWriter()
    writer.write_ubyte(DISC_C_CLOSE_GUI)
    writer.write_varint(network_id)
    writer.write_bool(dispose)
    return writer.to_bytes()


def build_sync_handler_c2s(
    network_id: int, panel: str, key: str, packet: bytes, *, action: bool = False
) -> bytes:
    writer = BufferWriter()
    writer.write_ubyte(DISC_C_SYNC_HANDLER)
    writer.write_varint(network_id)
    write_string_safe(writer, panel)
    write_string_safe(writer, key)
    writer.write_bool(action)
    write_byte_buf(writer, packet)
    return writer.to_bytes()


def build_int_sync_payload(value: int, sync_id: int = SYNC_VALUE_ID) -> bytes:
    writer = BufferWriter()
    writer.write_varint(sync_id)
    writer.write_varint(value)
    return writer.to_bytes()


def build_bool_sync_payload(value: bool, sync_id: int = SYNC_VALUE_ID) -> bytes:
    writer = BufferWriter()
    writer.write_varint(sync_id)
    writer.write_bool(value)
    return writer.to_bytes()


def build_enum_sync_payload(ordinal: int, sync_id: int = SYNC_VALUE_ID) -> bytes:
    return build_int_sync_payload(ordinal, sync_id)


def decode_int_sync_value(packet: bytes) -> tuple[int, int]:
    reader = BufferReader(packet)
    return reader.read_varint(), reader.read_varint()


def decode_bool_sync_value(packet: bytes) -> tuple[int, bool]:
    reader = BufferReader(packet)
    return reader.read_varint(), reader.read_bool()


def decode_enum_sync_value(packet: bytes) -> tuple[int, int]:
    return decode_int_sync_value(packet)
