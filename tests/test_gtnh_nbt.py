"""Memory and compatibility checks for selective BetterQuesting NBT decoding."""

import gzip
import random
import struct
import sys
from dataclasses import dataclass
from io import BytesIO

import pytest

from mcc_web.gtnh import nbt
from mcc_web.gtnh.nbt import (
    CHUNK_SIZE,
    NbtByte,
    NbtByteArray,
    NbtCompound,
    NbtDouble,
    NbtFloat,
    NbtInt,
    NbtIntArray,
    NbtList,
    NbtLong,
    NbtShort,
    NbtString,
    PacketAssembler,
    TAG_Byte_Array,
    TAG_Compound,
    TAG_End,
    TAG_Int,
    TAG_Int_Array,
    TAG_List,
    TAG_String,
    read_gzip_nbt,
    read_nbt,
    read_quest_sync,
    skip_nbt_payload,
    split_packet,
    write_nbt,
)


@pytest.mark.parametrize(("tag_type", "base", "value"), [
    (NbtByte, int, 1), (NbtShort, int, 128), (NbtInt, int, 131072), (NbtLong, int, 1 << 48),
    (NbtFloat, float, 0.5), (NbtDouble, float, -1.25),
    (NbtByteArray, bytes, b"test"), (NbtString, str, "test"),
    (NbtCompound, dict, {"v": NbtInt(12)}), (NbtIntArray, list, [1, 2, 3]),
])
def test_nbt_values_do_not_have_instance_dicts(tag_type, base, value):
    legacy_type = type("LegacyNbtTag", (base,), {})
    tag = tag_type(value)
    legacy = legacy_type(value)
    assert not hasattr(tag, "__dict__")
    assert sys.getsizeof(tag) <= sys.getsizeof(legacy)
    assert sys.getsizeof(tag) < sys.getsizeof(legacy) + sys.getsizeof(legacy.__dict__)


def test_nbt_list_uses_slots():
    @dataclass
    class LegacyList:
        elem_type: int
        items: list

    tag = NbtList(TAG_End, [])
    legacy = LegacyList(TAG_End, [])
    assert not hasattr(tag, "__dict__")
    assert sys.getsizeof(tag) < sys.getsizeof(legacy) + sys.getsizeof(legacy.__dict__)


def test_streamed_quest_fields_match_full_decode_without_reading_large_skipped_tags(monkeypatch):
    required_item = NbtCompound(
        bytes=NbtByteArray(random.Random(3).randbytes(2 * CHUNK_SIZE)),
        numbers=NbtIntArray([3, 5, 8]),
    )
    item = NbtCompound(id=NbtString("minecraft:diamond"), tag=NbtCompound(
        display=NbtCompound(Name=NbtString("耀眼钻石")),
    ))
    quests = [
        NbtCompound(
            questIDHigh=NbtLong(1), questIDLow=NbtLong(30),
            config=NbtCompound(
                properties=NbtCompound(betterquesting=NbtCompound(
                    name=NbtString("任务\0🚀"), desc=NbtString("Read me"), icon=item, unused=required_item,
                )),
                tasks=NbtList(TAG_Compound, [NbtCompound(
                    requiredItems=NbtList(TAG_Compound, [required_item]),
                    index=NbtInt(2), taskID=NbtString("bq_standard:retrieval"), another=required_item,
                )]),
                rewards=NbtList(TAG_Compound, [NbtCompound(
                    rewardID=NbtString("bq_standard:choice"), choices=NbtList(TAG_Compound, [item]),
                )]),
            ),
        ),
        NbtCompound(questIDHigh=NbtLong(2), questIDLow=NbtLong(40), progress=NbtCompound(
            completed=NbtList(TAG_Compound, [NbtCompound(uuid=NbtString("player"), timestamp=NbtLong(42))]),
            tasks=NbtList(TAG_Compound, [NbtCompound(
                index=NbtInt(2), completeUsers=NbtList(TAG_String, [NbtString("player")]), ignored=required_item,
            )]),
        )),
    ]
    payload = NbtCompound(data=NbtList(TAG_Compound, quests), merge=NbtByte(1),
                          ID=NbtString("betterquesting:quest_sync"), resetCompletion=NbtByte(1))
    chunks = split_packet(payload)
    assert len(chunks) > 1
    assembler = PacketAssembler()
    for chunk in chunks[:-1]:
        assert assembler.assemble_nbt_bytes(chunk) is None
        assert assembler.progress["active"]
    raw = assembler.assemble_nbt_bytes(chunks[-1])
    assert raw == write_nbt(payload)
    assert not assembler.progress["active"]

    full = read_nbt(raw)
    assert full == payload
    [first, second] = full.get_list("data").items
    config = first.get_compound("config")
    del config["properties"]["betterquesting"]["unused"]
    del config.get_list("tasks").items[0]["requiredItems"]
    del config.get_list("tasks").items[0]["another"]
    del second["progress"].get_list("tasks").items[0]["ignored"]

    read_payload = nbt._read_payload

    def no_skipped_array(buf, tag_id, depth):
        assert tag_id not in (TAG_Byte_Array, TAG_Int_Array)
        return read_payload(buf, tag_id, depth)

    monkeypatch.setattr(nbt, "_read_payload", no_skipped_array)
    streamed = read_quest_sync(raw)
    assert streamed is not None
    assert (streamed.merge, streamed.reset_completion, streamed.entry_count) == (True, True, 2)
    assert next(streamed.entries) == first
    assert list(streamed.entries) == [second]


def test_other_packet_ids_still_decode_the_complete_payload():
    payload = NbtCompound(data=NbtList(TAG_List, [NbtList(TAG_Int, [NbtInt(4), NbtInt(5)])]),
                          ID=NbtString("betterquesting:chapter_sync"))
    assert read_quest_sync(write_nbt(payload)) is None
    [chunk] = split_packet(payload)
    assert PacketAssembler().assemble(chunk) == payload


def test_gzip_nbt_accepts_multiple_members_and_enforces_the_uncompressed_limit(monkeypatch):
    packet = NbtCompound(data=NbtByteArray(b"z" * 1024))
    raw = write_nbt(packet)
    monkeypatch.setattr(nbt, "_GZIP_READ_SIZE", 100)
    monkeypatch.setattr(nbt, "MAX_DECOMPRESSED_SIZE", len(raw))
    combined = gzip.compress(raw[:42]) + gzip.compress(raw[42:])
    assert read_gzip_nbt(combined) == packet
    with pytest.raises(ValueError, match="Decompressed NBT exceeds"):
        read_gzip_nbt(combined + gzip.compress(b"\0"))
    with pytest.raises(ValueError, match="Invalid GZIP NBT"):
        read_gzip_nbt(combined[:-1])


@pytest.mark.parametrize(("data", "tag_id", "error"), [
    (struct.pack(">i", -1), TAG_Int_Array, "Negative NBT length"),
    (struct.pack(">i", 3) + b"\0" * 11, TAG_Int_Array, "Truncated NBT"),
    (struct.pack(">Bi", TAG_Int, 3) + b"\0" * 11, TAG_List, "Truncated NBT"),
    (struct.pack(">Bi", TAG_End, 1), TAG_List, "Invalid NBT list"),
    (struct.pack(">Bi", TAG_List, 1) * 513, TAG_List, "nesting is too deep"),
])
def test_skipping_nbt_checks_lengths_types_and_depth(data, tag_id, error):
    with pytest.raises(ValueError, match=error):
        skip_nbt_payload(BytesIO(data), tag_id)
