"""Unit tests for Minecraft 1.7.10 NBT and Forge protocol codecs."""

from __future__ import annotations

import asyncio
import math
import random
import uuid

import pytest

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
    PacketAssembly,
    TAG_Compound,
    TAG_End,
    TAG_Int,
    TAG_String,
    read_gzip_nbt,
    read_nbt,
    read_nbt_from_buffer,
    read_uuid_pair,
    write_gzip_nbt,
    write_nbt,
    write_nbt_to_buffer,
    write_uuid_pair,
)
from mcc_web.gtnh.protocol import (
    AesCfb8Cipher,
    BufferReader,
    BufferWriter,
    ItemStack,
    ItemWireFormat,
    PLAY_C2S_CHAT,
    PLAY_S2C_KEEP_ALIVE,
    PacketStream,
    build_click_window,
    build_encryption_response,
    build_fml_client_hello,
    build_fml_handshake_ack,
    build_fml_mod_list,
    build_fml_register_payload,
    build_handshake,
    build_player_block_placement,
    build_player_pos_look,
    decode_s3f_custom_payload,
    encode_c17_custom_payload,
    extract_chat_text,
    extract_item_registry,
    parse_encryption_request,
    parse_fml_handshake,
    parse_join_game,
    parse_open_window,
    parse_player_pos_look,
    parse_set_slot,
    parse_window_items,
    parse_window_items_tolerant,
    read_item_stack,
    write_item_stack,
)


def test_varint_roundtrip_and_overflow():
    for val in (0, 1, 127, 128, 255, 25565, 2097151, 2147483647, -1, -2147483648):
        w = BufferWriter()
        w.write_varint(val)
        r = BufferReader(w.to_bytes())
        assert r.read_varint() == val
        assert r.remaining() == 0

    with pytest.raises(ValueError):
        BufferReader(b"\x80\x80\x80\x80\x80\x01").read_varint()
    with pytest.raises(ValueError):
        w = BufferWriter()
        w.write_varint(1 << 20, max_bytes=2)


def test_varshort_roundtrip_over_32k():
    for val in (0, 1, 32767, 32768, 65535, 100000, 2_097_050, 0x7FFFFF):
        w = BufferWriter()
        w.write_varshort(val)
        raw = w.to_bytes()
        assert len(raw) == (2 if val < 0x8000 else 3)
        r = BufferReader(raw)
        assert r.read_varshort() == val
        assert r.remaining() == 0

    with pytest.raises(ValueError):
        BufferWriter().write_varshort(0x800000)


def test_nbt_all_11_tag_types_and_unicode():
    root = NbtCompound(
        b=NbtByte(-42),
        s=NbtShort(-12345),
        i=NbtInt(987654321),
        l=NbtLong(-9223372036854775807),
        f=NbtFloat(3.5),
        d=NbtDouble(math.pi),
        ba=NbtByteArray(b"\x00\x01\xfe\xff"),
        txt=NbtString("格雷科技新视野 GTNH \x00 测试 🚀"),
        empty_list=NbtList(TAG_End, []),
        int_list=NbtList(TAG_Int, [NbtInt(1), NbtInt(-2), NbtInt(3)]),
        str_list=NbtList(TAG_String, [NbtString("甲"), NbtString("乙")]),
        nested_list=NbtList(
            TAG_Compound,
            [NbtCompound(name=NbtString("战利品袋"), count=NbtInt(64))],
        ),
        nested=NbtCompound(flag=NbtByte(1)),
        ia=NbtIntArray([-10, 0, 42, 2**30]),
    )
    raw = write_nbt(root, root_name="root")
    parsed = read_nbt(raw)
    assert parsed.get_byte("b") == -42
    assert parsed.get_int("s") == -12345
    assert parsed.get_int("i") == 987654321
    assert parsed.get_long("l") == -9223372036854775807
    assert parsed["f"] == pytest.approx(3.5)
    assert parsed["d"] == pytest.approx(math.pi)
    assert parsed.get_byte_array("ba") == b"\x00\x01\xfe\xff"
    assert parsed.get_str("txt") == "格雷科技新视野 GTNH \x00 测试 🚀"
    assert parsed.get_list("empty_list").items == []
    assert [int(x) for x in parsed.get_list("int_list").items] == [1, -2, 3]
    assert parsed.get_list("nested_list").items[0].get_str("name") == "战利品袋"
    assert parsed.get_compound("nested").get_bool("flag") is True
    assert list(parsed["ia"]) == [-10, 0, 42, 2**30]
    py = parsed.to_python()
    assert py["nested"]["flag"] == 1


def test_nbt_uuid_pairs_including_high_bit():
    # High bit set in both most-significant and least-significant 64-bit halves
    u = uuid.UUID("fedcba98-7654-3210-9876-543210fedcba")
    tag = NbtCompound()
    write_uuid_pair(tag, "questID", u)
    assert int(tag["questIDHigh"]) < 0
    assert int(tag["questIDLow"]) < 0
    roundtripped = read_nbt(write_nbt(tag))
    assert read_uuid_pair(roundtripped, "questID") == u


def test_nbt_gzip_and_buffer_tag():
    tag = NbtCompound(ID=NbtString("betterquesting:quest_sync"), merge=NbtByte(1))
    assert read_gzip_nbt(write_gzip_nbt(tag)).get_str("ID") == "betterquesting:quest_sync"

    w = BufferWriter()
    write_nbt_to_buffer(w, None)
    write_nbt_to_buffer(w, tag)
    r = BufferReader(w.to_bytes())
    assert read_nbt_from_buffer(r) is None
    restored = read_nbt_from_buffer(r)
    assert restored is not None
    assert restored.get_bool("merge") is True


def test_packet_assembly_single_and_multichunk_and_validation():
    small = NbtCompound(ID=NbtString("vendingmachine:bulk_sync"), reset=NbtByte(1))
    chunks = PacketAssembly.split_packet(small)
    assert len(chunks) == 1
    assert chunks[0].get_int("size") > 0
    assert chunks[0].get_bool("end") is True
    asm = PacketAssembler()
    assert asm.assemble(chunks[0]).get_str("ID") == "vendingmachine:bulk_sync"

    # Build genuinely incompressible random payload > 2 * CHUNK_SIZE
    big_bytes = random.Random(42).randbytes(60_000)
    big = NbtCompound(ID=NbtString("betterquesting:quest_sync"), blob=NbtByteArray(big_bytes))
    big_chunks = PacketAssembly.split_packet(big)
    assert len(big_chunks) >= 2
    total_size = big_chunks[0].get_int("size")
    for ch in big_chunks:
        # Real BetterQuesting/VendingMachine checks size on EVERY chunk!
        assert ch.get_int("size") == total_size
        assert len(ch.get_byte_array("data")) <= CHUNK_SIZE

    out = None
    for idx, ch in enumerate(big_chunks):
        out = asm.assemble(ch)
        if idx < len(big_chunks) - 1:
            assert out is None
    assert out is not None
    assert out.get_byte_array("blob") == big_bytes

    # Corrupted oversize chunk must fail and reset cleanly
    bad = NbtCompound(
        size=NbtInt(32 * 1024 * 1024),
        index=NbtInt(0),
        end=NbtByte(1),
        data=NbtByteArray(b"abc"),
    )
    with pytest.raises(ValueError):
        asm.assemble(bad)
    # Assembler should work again after error reset
    assert asm.assemble(chunks[0]).get_str("ID") == "vendingmachine:bulk_sync"

    # Interrupted partial packet followed by a fresh index=0 packet must recover seamlessly
    assert asm.assemble(big_chunks[0]) is None
    assert asm.progress["active"] is True
    assert asm.assemble(chunks[0]).get_str("ID") == "vendingmachine:bulk_sync"
    assert asm.progress["active"] is False


def test_packet_stream_large_packet_progress_and_idle_timeout():
    from mcc_web.gtnh.protocol import PacketStream, encode_packet

    async def _run() -> None:
        payload = b"X" * 40_000
        frame = encode_packet(0x3F, payload)
        reader = asyncio.StreamReader()
        for offset in range(0, len(frame), 8192):
            reader.feed_data(frame[offset : offset + 8192])
        reader.feed_eof()

        class _DummyWriter:
            def close(self) -> None: ...
            async def wait_closed(self) -> None: ...

        stream = PacketStream(reader, _DummyWriter())  # type: ignore[arg-type]
        seen: list[tuple[int, int]] = []
        pid, body = await stream.read_packet(
            idle_timeout=2.0, on_progress=lambda got, total: seen.append((got, total))
        )
        assert pid == 0x3F
        assert body == payload
        assert seen and seen[-1][0] == seen[-1][1]

        # Stalled stream triggers TimeoutError on idle_timeout
        stalled = asyncio.StreamReader()
        stalled_stream = PacketStream(stalled, _DummyWriter())  # type: ignore[arg-type]
        with pytest.raises(asyncio.TimeoutError):
            await stalled_stream.read_packet(idle_timeout=0.02)

    asyncio.run(_run())


def test_item_stack_codec():
    w = BufferWriter()
    write_item_stack(w, None)
    write_item_stack(w, ItemStack(item_id=1, count=64, damage=0, nbt=None))
    write_item_stack(
        w,
        ItemStack(
            item_id=4512,
            count=1,
            damage=12,
            nbt=NbtCompound(display=NbtCompound(Name=NbtString("高级战利品袋"))),
        ),
    )
    r = BufferReader(w.to_bytes())
    assert read_item_stack(r) is None
    s1 = read_item_stack(r)
    assert s1 == ItemStack(item_id=1, count=64, damage=0, nbt=None)
    s2 = read_item_stack(r)
    assert s2 is not None and s2.item_id == 4512 and s2.damage == 12
    assert s2.nbt is not None and s2.nbt.get_compound("display").get_str("Name") == "高级战利品袋"
    assert s2.to_dict()["nbt"]["display"]["Name"] == "高级战利品袋"


def test_custom_payload_s3f_varshort_and_c17_limit():
    big_data = b"X" * 45_000
    w = BufferWriter()
    w.write_string("FML|HS", 20)
    w.write_varshort(len(big_data))
    w.write_bytes(big_data)
    ch, payload = decode_s3f_custom_payload(w.to_bytes())
    assert ch == "FML|HS"
    assert payload == big_data

    c17 = encode_c17_custom_payload("BQ_NET_CHAN", b"\x00hello")
    r = BufferReader(c17)
    assert r.read_string(20) == "BQ_NET_CHAN"
    assert r.read_short() == 6
    assert r.read_bytes(6) == b"\x00hello"

    with pytest.raises(ValueError):
        encode_c17_custom_payload("BQ_NET_CHAN", b"A" * 32767)


def test_s3f_custom_payload_allows_up_to_four_mib():
    data = b"X" * (4 * 1024 * 1024)
    payload = BufferWriter()
    payload.write_string("FML|HS", 20)
    payload.write_varshort(len(data))
    assert decode_s3f_custom_payload(payload.to_bytes() + data) == ("FML|HS", data)

    oversized = BufferWriter()
    oversized.write_string("FML|HS", 20)
    oversized.write_varshort(len(data) + 1)
    with pytest.raises(ValueError, match="size limit"):
        decode_s3f_custom_payload(oversized.to_bytes())


def test_fml_handshake_messages_and_registry_extraction():
    # ServerHello v2 with override dimension
    sh_w = BufferWriter()
    sh_w.write_byte(0)
    sh_w.write_byte(2)
    sh_w.write_int(-1)
    sh = parse_fml_handshake(sh_w.to_bytes())
    assert sh["type"] == "server_hello"
    assert sh["protocol_version"] == 2
    assert sh["override_dimension"] == -1

    # ClientHello
    ch = parse_fml_handshake(build_fml_client_hello(2))
    assert ch == {"type": "client_hello", "protocol_version": 2}

    # ModList
    mods = {"FML": "7.10.99.99", "betterquesting": "3.0.328-GTNH", "vendingmachine": "1.0.0"}
    ml = parse_fml_handshake(build_fml_mod_list(mods))
    assert ml["type"] == "mod_list"
    assert ml["mods"] == mods

    # ModIdData with \x01 blocks, \x02 items, and substitutions
    mid_w = BufferWriter()
    mid_w.write_byte(3)
    entries = [("\x01minecraft:stone", 1), ("\x02minecraft:stone", 1), ("\x02dreamcraft:CoinSmith", 5000)]
    mid_w.write_varint(len(entries), 3)
    for k, v in entries:
        b = k.encode("utf-8")
        mid_w.write_varint(len(b), 2)
        mid_w.write_bytes(b)
        mid_w.write_varint(v, 3)
    mid_w.write_varint(1, 3)
    mid_w.write_varint(len(b"minecraft:wool"), 2)
    mid_w.write_bytes(b"minecraft:wool")
    mid_w.write_varint(0, 3)

    mid = parse_fml_handshake(mid_w.to_bytes())
    assert mid["type"] == "mod_id_data"
    assert mid["block_substitutions"] == {"minecraft:wool"}
    reg = extract_item_registry(mid["mod_ids"])
    assert reg[1] == "minecraft:stone"
    assert reg[5000] == "dreamcraft:CoinSmith"

    # Ack & Register
    assert parse_fml_handshake(build_fml_handshake_ack(2))["phase"] == 2
    assert build_fml_register_payload(["FML|HS", "BQ_NET_CHAN"]) == b"FML|HS\x00BQ_NET_CHAN"


def test_1710_play_packet_builders_and_parsers():
    hs = build_handshake("mc.example.com", 25565, forge=True)
    r = BufferReader(hs)
    assert r.read_varint() == 5
    assert r.read_string(255) == "mc.example.com\x00FML\x00"
    assert r.read_ushort() == 25565
    assert r.read_varint() == 2

    # EncryptionRequest + Response
    er_w = BufferWriter()
    er_w.write_string("", 20)
    er_w.write_short(4)
    er_w.write_bytes(b"PUBK")
    er_w.write_short(4)
    er_w.write_bytes(b"TOKN")
    assert parse_encryption_request(er_w.to_bytes()) == {
        "server_id": "",
        "public_key": b"PUBK",
        "verify_token": b"TOKN",
    }
    resp = build_encryption_response(b"ESEC", b"ETOK")
    rr = BufferReader(resp)
    assert rr.read_bytes(rr.read_short()) == b"ESEC"
    assert rr.read_bytes(rr.read_short()) == b"ETOK"

    # S08 -> C06 feet_y = y - 1.62
    s08_w = BufferWriter()
    s08_w.write_double(10.5)
    s08_w.write_double(65.62)
    s08_w.write_double(-20.25)
    s08_w.write_float(90.0)
    s08_w.write_float(15.0)
    s08_w.write_bool(True)
    pos = parse_player_pos_look(s08_w.to_bytes())
    assert pos["y"] == pytest.approx(65.62)
    c06 = BufferReader(
        build_player_pos_look(
            pos["x"], pos["y"] - 1.62, pos["y"], pos["z"], pos["yaw"], pos["pitch"], pos["on_ground"]
        )
    )
    assert c06.read_double() == pytest.approx(10.5)
    assert c06.read_double() == pytest.approx(64.0)
    assert c06.read_double() == pytest.approx(65.62)

    # SetSlot + WindowItems + ClickWindow + BlockPlacement
    ss_w = BufferWriter()
    ss_w.write_byte(0)
    ss_w.write_short(36)
    write_item_stack(ss_w, ItemStack(1, 16, 0))
    ss = parse_set_slot(ss_w.to_bytes())
    assert ss["window_id"] == 0 and ss["slot"] == 36 and ss["item"].count == 16

    wi_w = BufferWriter()
    wi_w.write_ubyte(0)
    wi_w.write_short(2)
    write_item_stack(wi_w, None)
    write_item_stack(wi_w, ItemStack(2, 5, 0))
    wi = parse_window_items(wi_w.to_bytes())
    assert wi["items"][0] is None and wi["items"][1].item_id == 2

    cw = BufferReader(build_click_window(0, 36, 0, 1, 0, ItemStack(1, 16, 0)))
    assert cw.read_ubyte() == 0 and cw.read_short() == 36

    bp = BufferReader(build_player_block_placement(100, 64, -50, 1, None, 8, 16, 8))
    assert (bp.read_int(), bp.read_ubyte(), bp.read_int(), bp.read_byte()) == (100, 64, -50, 1)
    assert read_item_stack(bp) is None
    assert (bp.read_ubyte(), bp.read_ubyte(), bp.read_ubyte()) == (8, 16, 8)

    # Chat extraction
    chat_json = '{"text":"\u00a7aHello ","extra":[{"text":"\u00a7bGTNH"}]}'
    assert extract_chat_text(chat_json) == "Hello GTNH"

    # JoinGame + OpenWindow
    jg_w = BufferWriter()
    jg_w.write_int(42)
    jg_w.write_ubyte(0)
    jg_w.write_byte(0)
    jg_w.write_ubyte(2)
    jg_w.write_ubyte(20)
    jg_w.write_string("default_1_1_gtnh_custom", 64)
    assert parse_join_game(jg_w.to_bytes())["entity_id"] == 42

    ow_w = BufferWriter()
    ow_w.write_ubyte(3)
    ow_w.write_ubyte(0)
    ow_w.write_string("A Very Long Modded GTNH Container Title Over 32 Chars", 32767)
    ow_w.write_ubyte(54)
    ow_w.write_bool(True)
    assert parse_open_window(ow_w.to_bytes())["window_id"] == 3


def test_aes_cfb8_and_packet_stream_loopback():
    secret = bytes(range(16))
    c1 = AesCfb8Cipher(secret)
    c2 = AesCfb8Cipher(secret)
    pt = b"Minecraft 1.7.10 AES-CFB8 stream check 0123456789!"
    ct = c1.encrypt(pt[:7]) + c1.encrypt(pt[7:21]) + c1.encrypt(pt[21:])
    assert ct != pt
    out = c2.decrypt(ct[:3]) + c2.decrypt(ct[3:19]) + c2.decrypt(ct[19:])
    assert out == pt

    async def _run() -> None:
        received: list[tuple[int, bytes]] = []

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            stream = PacketStream(reader, writer)
            try:
                pid, payload = await stream.read_packet()
                received.append((pid, payload))
                stream.enable_encryption(secret)
                pid2, payload2 = await stream.read_packet()
                received.append((pid2, payload2))
                await stream.write_packet(PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x2a")
            finally:
                await stream.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            r, w = await asyncio.open_connection("127.0.0.1", port)
            client = PacketStream(r, w)
            try:
                await client.write_packet(PLAY_C2S_CHAT, b"plain")
                client.enable_encryption(secret)
                await client.write_packet(PLAY_C2S_CHAT, b"secret-msg")
                pid, payload = await client.read_packet()
                assert pid == PLAY_S2C_KEEP_ALIVE
                assert payload == b"\x00\x00\x00\x2a"
            finally:
                await client.close()

        assert received == [(PLAY_C2S_CHAT, b"plain"), (PLAY_C2S_CHAT, b"secret-msg")]

    asyncio.run(_run())


def test_gzip_nbt_allows_gtnh_quest_database_above_8mib():
    # Real GTNH 2.9.2 NetQuestSync payloads can exceed 8 MiB uncompressed.
    large_tag = NbtCompound(blob=NbtByteArray(b"\x00" * (9 * 1024 * 1024)))
    compressed = write_gzip_nbt(large_tag)
    decoded = read_gzip_nbt(compressed)
    assert len(decoded.get_byte_array("blob")) == 9 * 1024 * 1024


def test_nbt_hodgepodge_large_buffer_roundtrip():
    big = NbtCompound(blob=NbtByteArray(random.Random(99).randbytes(40_000)))
    with pytest.raises(ValueError, match="signed short length"):
        write_nbt_to_buffer(BufferWriter(), big, large_nbt=False)

    w = BufferWriter()
    write_nbt_to_buffer(w, big, large_nbt=True)
    raw = w.to_bytes()
    r = BufferReader(raw)
    assert r.read_short() == 0x7FFF
    assert r.read_int() >= 0x7FFF

    decoded = read_nbt_from_buffer(BufferReader(raw), large_nbt=True)
    assert decoded is not None and decoded.get_byte_array("blob") == big.get_byte_array("blob")


def test_gtnh_item_wire_format_endlessids_modularui_and_real_0x30_layout():
    assert ItemWireFormat.from_mods({"FML": "7.10", "modularui2": "2.1.0"}) == ItemWireFormat()
    gtnh_fmt = ItemWireFormat.from_mods({
        "endlessids_blockitem": "1.7.4",
        "modularui": "1.3.4",
        "hodgepodge": "2.7.227",
    })
    assert gtnh_fmt == ItemWireFormat(int_item_id=True, trailing_varint_count=True, large_nbt=True)

    # Roundtrip item_id > 32767, count > 127, and null 4-byte sentinel
    high_item = ItemStack(item_id=70000, count=512, damage=12, nbt=NbtCompound(mana=NbtInt(378287)))
    w = BufferWriter()
    write_item_stack(w, None, item_format=gtnh_fmt)
    write_item_stack(w, high_item, item_format=gtnh_fmt)
    r = BufferReader(w.to_bytes())
    assert read_item_stack(r, item_format=gtnh_fmt) is None
    decoded_high = read_item_stack(r, item_format=gtnh_fmt)
    assert decoded_high == high_item
    assert r.remaining() == 0

    # Reconstruct a GTNH 2.9.2 46-slot 0x30 player inventory payload.
    slots: list[ItemStack | None] = [None] * 46
    for armor_slot, armor_id in zip((5, 6, 7, 8), (11016, 11008, 10981, 11004)):
        slots[armor_slot] = ItemStack(item_id=armor_id, count=1, damage=0)
    slots[11] = ItemStack(item_id=6055, count=1, damage=0, nbt=NbtCompound(mana=NbtInt(378287)))
    slots[13] = ItemStack(
        item_id=7615,
        count=1,
        damage=32412,
        nbt=NbtCompound(**{"GT.FluidContent": NbtCompound(FluidName=NbtString("milk"), Amount=NbtInt(800))}),
    )
    slots[21] = ItemStack(item_id=351, count=64, damage=15)
    slots[25] = ItemStack(
        item_id=6210,
        count=1,
        damage=0,
        nbt=NbtCompound(**{"backpack-UID": NbtString("02702333-36a2-4e08-aa10-033f1e314580")}),
    )
    slots[36] = ItemStack(item_id=4659, count=1, damage=0, nbt=NbtCompound(internalCurrentPower=NbtDouble(1600000.0)))
    slots[37] = ItemStack(item_id=10333, count=1, damage=12, nbt=NbtCompound(TeaOwner=NbtString("TestPlayer")))

    pkt = BufferWriter()
    pkt.write_ubyte(0)
    pkt.write_short(len(slots))
    for item in slots:
        write_item_stack(pkt, item, item_format=gtnh_fmt)
    payload = pkt.to_bytes()

    # Vanilla format fails (which used to trigger Truncated NBT / misread slots); GTNH format decodes cleanly.
    wid, items, err = parse_window_items_tolerant(payload, item_format=gtnh_fmt)
    assert err is None
    assert wid == 0
    assert len(items) == 46
    assert items[5] == ItemStack(item_id=11016, count=1, damage=0)
    assert items[11] is not None and items[11].nbt is not None and items[11].nbt.get_int("mana") == 378287
    assert items[36] is not None and items[36].item_id == 4659
    assert items[37] is not None and items[37].nbt is not None and items[37].nbt.get_str("TeaOwner") == "TestPlayer"
    assert items[45] is None


def test_parse_join_game_decodes_hodgepodge_int32_dimension():
    from mcc_web.gtnh.protocol import parse_join_game

    # Vanilla 1.7.10 JoinGame: 1-byte dimension (-1 = Nether)
    vanilla = BufferWriter()
    vanilla.write_int(42)
    vanilla.write_ubyte(0)
    vanilla.write_byte(-1)
    vanilla.write_ubyte(2)
    vanilla.write_ubyte(20)
    vanilla.write_string("default", 64)
    assert parse_join_game(vanilla.to_bytes())["dimension"] == -1

    # GTNH Hodgepodge MixinS01PacketJoinGame_FixDimensionID:
    # 1-byte dimension overflows 180 -> -76, followed by full int32 dimension 180 at tail
    hodge = BufferWriter()
    hodge.write_int(42)
    hodge.write_ubyte(0)
    hodge.write_byte(-76)  # (byte) 180
    hodge.write_ubyte(2)
    hodge.write_ubyte(20)
    hodge.write_string("default", 64)
    hodge.write_int(180)
    assert parse_join_game(hodge.to_bytes())["dimension"] == 180


def test_parse_modularui_s2c_accepts_forge_register_both_odd_discriminators():
    from mcc_web.gtnh.modularui import (
        DISC_C_CLOSE_ALL_GUI,
        DISC_C_CLOSE_GUI,
        DISC_C_OPEN_GUI,
        DISC_C_SYNC_HANDLER,
        CloseGuiPacket,
        OpenGuiPacket,
        SyncHandlerPacket,
        parse_modularui_s2c,
        write_byte_buf,
        write_string_safe,
    )

    # Real captured GTNH 2.9.2 ModularUI2 OpenGuiPacket (discriminator 0x03)
    raw_open = bytes.fromhex("0301000c67726567746563683a6d7465074d24bcfcffff0f")
    parsed_open = parse_modularui_s2c(raw_open)
    assert isinstance(parsed_open, OpenGuiPacket)
    assert parsed_open.window_id == 1
    assert parsed_open.network_id == 0
    assert parsed_open.factory_name == "gregtech:mte"

    w = BufferWriter()
    w.write_ubyte(DISC_C_SYNC_HANDLER)
    w.write_varint(0)
    write_string_safe(w, "MTEMultiBlockBase")
    write_string_safe(w, "hasTeam")
    w.write_bool(False)
    write_byte_buf(w, b"\x00\x01")
    parsed_sync = parse_modularui_s2c(w.to_bytes())
    assert isinstance(parsed_sync, SyncHandlerPacket)
    assert parsed_sync.panel == "MTEMultiBlockBase"
    assert parsed_sync.key == "hasTeam"

    w_close = BufferWriter()
    w_close.write_ubyte(DISC_C_CLOSE_GUI)
    w_close.write_varint(0)
    w_close.write_bool(True)
    assert parse_modularui_s2c(w_close.to_bytes()) == CloseGuiPacket(0, True)

    assert parse_modularui_s2c(bytes((DISC_C_CLOSE_ALL_GUI,))) == {"type": "close_all"}


def test_extract_chat_text_json_styles_inheritance_and_translations():
    import json

    styled = json.dumps({
        "color": "gold",
        "bold": True,
        "text": "[Server] ",
        "extra": [
            {"text": "Alex", "color": "aqua", "bold": False},
            {"text": " joined", "italic": True},
        ],
    })
    assert extract_chat_text(styled, strip_colors=True) == "[Server] Alex joined"
    assert extract_chat_text(styled, strip_colors=False) == "\u00a76\u00a7l[Server] \u00a7r\u00a7bAlex\u00a7r\u00a76\u00a7l\u00a7o joined"

    # Legacy section codes inside one child do not bleed into the next JSON sibling.
    bleed = json.dumps({
        "color": "green",
        "extra": [
            {"text": "\u00a7cError! "},
            {"text": "Recovered"},
        ],
    })
    assert extract_chat_text(bleed, strip_colors=False) == "\u00a7a\u00a7cError! \u00a7r\u00a7aRecovered"
    assert extract_chat_text(bleed, strip_colors=True) == "Error! Recovered"

    # Built-in 1.7.10 vanilla translate templates preserve argument styling.
    chat = json.dumps({
        "translate": "chat.type.text",
        "with": [
            {"text": "Steve", "color": "yellow"},
            {"text": "hello world", "color": "white"},
        ],
    })
    assert extract_chat_text(chat, strip_colors=True) == "<Steve> hello world"
    assert extract_chat_text(chat, strip_colors=False) == "<\u00a7r\u00a7eSteve\u00a7r> \u00a7r\u00a7fhello world"

    joined = json.dumps({
        "translate": "multiplayer.player.joined",
        "color": "yellow",
        "with": [{"text": "Alex", "bold": True}],
    })
    assert extract_chat_text(joined, strip_colors=True) == "Alex joined the game"
    assert extract_chat_text(joined, strip_colors=False) == "\u00a7e\u00a7lAlex\u00a7r\u00a7e joined the game"

    # Unknown translation keys keep graceful fallback.
    unknown = json.dumps({"translate": "mod.custom.notice", "color": "light_purple", "with": ["42"]})
    assert extract_chat_text(unknown, strip_colors=True) == "mod.custom.notice 42"
    assert "\u00a7d" in extract_chat_text(unknown, strip_colors=False)
