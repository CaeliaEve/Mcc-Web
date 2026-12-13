"""Unit and integration tests for MCC-web v0.6.0 Wave 1 (P0 transport & WS optimizations)."""

from __future__ import annotations

import asyncio
from collections import deque
import json
import os
import random
import shutil
import socket
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch

from aiohttp.test_utils import AioHTTPTestCase
import pytest

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient, HANDLED_PLAY_PACKET_IDS, _configure_socket
from mcc_web.gtnh.nbt import (
    NbtByteArray,
    NbtCompound,
    NbtString,
    PacketAssembler,
    read_nbt_from_buffer,
)
from mcc_web.gtnh.protocol import (
    AesCfb8Cipher,
    BufferReader,
    BufferWriter,
    ItemStack,
    LOGIN_S2C_ENCRYPTION_REQUEST,
    LOGIN_S2C_SUCCESS,
    PLAY_C2S_KEEP_ALIVE,
    PLAY_S2C_CHAT,
    PLAY_S2C_CLOSE_WINDOW,
    PLAY_S2C_DISCONNECT,
    PLAY_S2C_HELD_ITEM_CHANGE,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_KEEP_ALIVE,
    PLAY_S2C_OPEN_WINDOW,
    PLAY_S2C_SET_SLOT,
    PLAY_S2C_WINDOW_ITEMS,
    PacketStream,
    encode_packet,
    parse_chat,
    parse_keep_alive,
    parse_login_success,
    write_item_stack,
)
from mcc_web.gtnh.quests import QuestManager, _CHANNEL as BQ_NET_CHAN
from mcc_web.gtnh.vending import VM_NET_CHAN, VendingManager
from mcc_web.instances import MultiInstanceManager
from mcc_web.ring_buffer import RingBuffer
from mcc_web.server import create_app


class _DummyWriter:
    def __init__(self, *, stall_drain: bool = False) -> None:
        self.buffer = bytearray()
        self.stall_drain = stall_drain
        self.closed = False

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        if self.stall_drain:
            await asyncio.Future()

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


def _build_set_slot(window_id: int, slot: int, item: ItemStack | None) -> bytes:
    writer = BufferWriter()
    writer.write_byte(window_id)
    writer.write_short(slot)
    write_item_stack(writer, item)
    return writer.getvalue()


def _build_window_items(window_id: int, items: list[ItemStack | None]) -> bytes:
    writer = BufferWriter()
    writer.write_ubyte(window_id)
    writer.write_short(len(items))
    for item in items:
        write_item_stack(writer, item)
    return writer.getvalue()


def _build_open_window(window_id: int, window_type: int, title: str, slot_count: int) -> bytes:
    writer = BufferWriter()
    writer.write_ubyte(window_id)
    writer.write_ubyte(window_type)
    writer.write_string(title)
    writer.write_ubyte(slot_count)
    writer.write_bool(True)
    return writer.getvalue()


def _build_chat_payload(text: str) -> bytes:
    writer = BufferWriter()
    writer.write_string(json.dumps({"text": text}))
    return writer.getvalue()


# ---------------------------------------------------------------------------
# 1. PacketStream read-ahead buffer, Login->Play encryption handoff,
#    whitelist streaming discard, compaction, and bounded write_timeout
# ---------------------------------------------------------------------------


def test_packet_stream_fragmented_readahead_and_compaction():
    async def _run() -> None:
        reader = asyncio.StreamReader()
        stream = PacketStream(reader, _DummyWriter())  # type: ignore[arg-type]

        frames = [
            encode_packet(PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x01"),
            encode_packet(PLAY_S2C_CHAT, _build_chat_payload("hello world")),
            encode_packet(0x3F, b"A" * 70_000),
            encode_packet(PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x02"),
        ]
        wire = b"".join(frames)

        async def _drip() -> None:
            # Feed 3-byte micro-fragments first, then large chunks to exercise compaction.
            pos = 0
            while pos < 64 and pos < len(wire):
                reader.feed_data(wire[pos : pos + 3])
                pos += 3
                await asyncio.sleep(0)
            reader.feed_data(wire[pos:])
            reader.feed_eof()

        feeder = asyncio.create_task(_drip())
        p1 = await stream.read_packet(idle_timeout=2.0)
        p2 = await stream.read_packet(idle_timeout=2.0)
        p3 = await stream.read_packet(idle_timeout=2.0)
        # After >64KB consumed, _rx_pos must have been compacted.
        assert stream._rx_pos < PacketStream._COMPACT_THRESHOLD
        p4 = await stream.read_packet(idle_timeout=2.0)
        await feeder

        assert p1 == (PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x01")
        assert parse_chat(p2[1]) == json.dumps({"text": "hello world"})
        assert p3 == (0x3F, b"A" * 70_000)
        assert p4 == (PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x02")
        assert len(stream._rx_buf) == 0 and stream._rx_pos == 0

    asyncio.run(_run())


def test_packet_stream_enable_encryption_decrypts_pipelined_readahead_bytes():
    async def _run() -> None:
        secret = b"0123456789abcdef"
        server_cipher = AesCfb8Cipher(secret)

        # Plaintext Login EncryptionRequest followed immediately in the same TCP read
        # by encrypted LoginSuccess + encrypted Play KeepAlive + encrypted Play Chat.
        enc_req = BufferWriter()
        enc_req.write_string("", 20)
        enc_req.write_short(4)
        enc_req.write_bytes(b"PUBK")
        enc_req.write_short(4)
        enc_req.write_bytes(b"TOKN")
        plain_part = encode_packet(LOGIN_S2C_ENCRYPTION_REQUEST, enc_req.getvalue())

        login_ok = BufferWriter()
        login_ok.write_string("01234567-89ab-cdef-0123-456789abcdef", 36)
        login_ok.write_string("PipelinedBot", 16)
        encrypted_part = server_cipher.encrypt(
            encode_packet(LOGIN_S2C_SUCCESS, login_ok.getvalue())
            + encode_packet(PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x03\xe8")
            + encode_packet(PLAY_S2C_CHAT, _build_chat_payload("after-cipher-switch"))
        )

        reader = asyncio.StreamReader()
        # Single combined feed guarantees encrypted bytes are pulled into _rx_buf
        # before enable_encryption() is called!
        reader.feed_data(plain_part + encrypted_part[:30])

        stream = PacketStream(reader, _DummyWriter())  # type: ignore[arg-type]
        pid, payload = await stream.read_packet()
        assert pid == LOGIN_S2C_ENCRYPTION_REQUEST
        assert len(stream._rx_buf) - stream._rx_pos == 30

        # Switch cipher while 30 ciphertext bytes are already buffered in _rx_buf,
        # then feed the rest of the ciphertext stream.
        stream.enable_encryption(secret)
        reader.feed_data(encrypted_part[30:])
        reader.feed_eof()

        pid_ok, payload_ok = await stream.read_packet()
        assert pid_ok == LOGIN_S2C_SUCCESS
        assert parse_login_success(payload_ok)["username"] == "PipelinedBot"

        pid_ka, payload_ka = await stream.read_packet()
        assert pid_ka == PLAY_S2C_KEEP_ALIVE
        assert parse_keep_alive(payload_ka) == 1000

        pid_chat, payload_chat = await stream.read_packet()
        assert pid_chat == PLAY_S2C_CHAT
        assert json.loads(parse_chat(payload_chat))["text"] == "after-cipher-switch"

    asyncio.run(_run())


def test_packet_stream_whitelist_streaming_discard_preserves_cfb8_cipher_sync():
    async def _run() -> None:
        secret = os.urandom(16)
        server_cipher = AesCfb8Cipher(secret)
        rng = random.Random(202606)

        # Mix whitelisted Play packets with huge non-whitelisted 0x26 MapChunkBulk (~320 KB)
        # and 0x21 ChunkData (~96 KB) + small entity motion packets (0x15, 0x17).
        chunk_bulk_body = rng.randbytes(320_000)
        chunk_data_body = rng.randbytes(96_000)
        raw_stream = b"".join([
            encode_packet(PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x0a"),
            encode_packet(0x15, b"\x01\x02\x03\x04"),  # Entity Rel Move (buffered skip)
            encode_packet(0x26, chunk_bulk_body),      # Map Chunk Bulk (streaming multi-chunk skip)
            encode_packet(PLAY_S2C_CHAT, _build_chat_payload("survived-chunk-bulk")),
            encode_packet(0x21, chunk_data_body),      # Chunk Data (streaming skip)
            encode_packet(0x17, rng.randbytes(512)),   # Entity Look & Rel Move
            encode_packet(PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x2a"),
        ])
        ciphertext = server_cipher.encrypt(raw_stream)

        reader = asyncio.StreamReader()
        stream = PacketStream(reader, _DummyWriter())  # type: ignore[arg-type]
        stream.enable_encryption(secret)

        # Feed in 12KB network segments to exercise both buffered and streaming skip paths.
        for offset in range(0, len(ciphertext), 12_288):
            reader.feed_data(ciphertext[offset : offset + 12_288])
        reader.feed_eof()

        whitelist = frozenset({PLAY_S2C_KEEP_ALIVE, PLAY_S2C_CHAT})
        meta_events: list[tuple[int, int, bool]] = []
        results: list[tuple[int, bytes]] = []
        for _ in range(7):
            pkt = await stream.read_packet(
                idle_timeout=2.0,
                keep_packet_ids=whitelist,
                on_packet_meta=lambda pid, length, skipped: meta_events.append((pid, length, skipped)),
            )
            results.append(pkt)
            # Streaming skip must never accumulate the 320 KB chunk body in _rx_buf.
            assert len(stream._rx_buf) <= PacketStream._READ_CHUNK_SIZE

        assert results[0] == (PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x0a")
        assert results[1] == (0x15, b"")
        assert results[2] == (0x26, b"")
        assert results[3][0] == PLAY_S2C_CHAT
        assert json.loads(parse_chat(results[3][1]))["text"] == "survived-chunk-bulk"
        assert results[4] == (0x21, b"")
        assert results[5] == (0x17, b"")
        assert results[6] == (PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x2a")

        skipped_map = [(pid, skipped) for pid, _, skipped in meta_events]
        assert skipped_map == [
            (PLAY_S2C_KEEP_ALIVE, False),
            (0x15, True),
            (0x26, True),
            (PLAY_S2C_CHAT, False),
            (0x21, True),
            (0x17, True),
            (PLAY_S2C_KEEP_ALIVE, False),
        ]

    asyncio.run(_run())


def test_packet_stream_write_timeout_prevents_stalled_drain_deadlock():
    async def _run() -> None:
        stalled_writer = _DummyWriter(stall_drain=True)
        stream = PacketStream(
            asyncio.StreamReader(),
            stalled_writer,  # type: ignore[arg-type]
            write_timeout=0.04,
        )
        with pytest.raises(asyncio.TimeoutError):
            await stream.write_packet(PLAY_C2S_KEEP_ALIVE, b"\x00\x00\x00\x01")
        # Ensure _write_lock was released after timeout.
        assert not stream._write_lock.locked()

        with pytest.raises(ValueError):
            PacketStream(asyncio.StreamReader(), _DummyWriter(), write_timeout=0)  # type: ignore[arg-type]

    asyncio.run(_run())


def test_configure_socket_sets_nodelay_and_keepalive_and_client_play_whitelist():
    mock_sock = MagicMock()
    mock_writer = MagicMock()
    mock_writer.get_extra_info.return_value = mock_sock

    _configure_socket(mock_writer)

    calls = [(c.args[0], c.args[1], c.args[2]) for c in mock_sock.setsockopt.call_args_list]
    assert (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1) in calls
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in calls

    # Ensure OSError on platform-specific TCP_KEEP* options is gracefully suppressed.
    failing_sock = MagicMock()
    failing_sock.setsockopt.side_effect = OSError("unsupported socket option")
    failing_writer = MagicMock()
    failing_writer.get_extra_info.return_value = failing_sock
    _configure_socket(failing_writer)
    _configure_socket(None)

    # Verify GtnhClient._play_loop skips 0x26 MapChunkBulk without error and handles KeepAlive + Disconnect.
    async def _run_play() -> None:
        client = GtnhClient(server_host="127.0.0.1", player_tick_interval=0, handshake_timeout=0)
        assert 0x21 not in HANDLED_PLAY_PACKET_IDS
        assert 0x26 not in HANDLED_PLAY_PACKET_IDS
        assert PLAY_S2C_KEEP_ALIVE in HANDLED_PLAY_PACKET_IDS

        reader = asyncio.StreamReader()
        writer = _DummyWriter()
        for pkt_id, body in (
            (0x26, b"Z" * 100_000),
            (PLAY_S2C_KEEP_ALIVE, b"\x00\x00\x00\x7b"),
            (0x21, b"Y" * 50_000),
            (PLAY_S2C_DISCONNECT, _build_chat_payload("bye")),
        ):
            reader.feed_data(encode_packet(pkt_id, body))
        reader.feed_eof()
        stream = client._stream = PacketStream(reader, writer)  # type: ignore[arg-type]
        await client._play_loop(stream)
        # KeepAlive response (packet 0x00, int 123) must have been written out.
        assert bytes(writer.buffer) == encode_packet(PLAY_C2S_KEEP_ALIVE, b"\x00\x00\x00\x7b")

    asyncio.run(_run_play())


# ---------------------------------------------------------------------------
# 2. Per-channel multi-chunk NBT send lock (VM_NET_CHAN & BQ_NET_CHAN)
# ---------------------------------------------------------------------------


def test_channel_send_lock_prevents_concurrent_multichunk_interleaving():
    async def _run() -> None:
        client = GtnhClient(server_host="127.0.0.1", player_tick_interval=0)
        vending = VendingManager(client)
        quests = QuestManager(client)

        assert client.channel_send_lock(VM_NET_CHAN) is client.channel_send_lock(VM_NET_CHAN)
        assert client.channel_send_lock(VM_NET_CHAN) is not client.channel_send_lock(BQ_NET_CHAN)

        sent_by_channel: dict[str, list[bytes]] = {VM_NET_CHAN: [], BQ_NET_CHAN: []}

        async def _slow_send_custom_payload(channel: str, data: bytes) -> None:
            # Yield mid-flight between chunks so unlocked senders would interleave!
            await asyncio.sleep(0.002)
            sent_by_channel[channel].append(data)

        client.send_custom_payload = _slow_send_custom_payload  # type: ignore[method-assign]

        rng = random.Random(99)
        blob_a = rng.randbytes(70_000)
        blob_b = rng.randbytes(75_000)
        blob_c = rng.randbytes(68_000)
        blob_d = rng.randbytes(72_000)

        await asyncio.gather(
            vending._send_vm_packet("vm:pkt_a", NbtCompound(blob=NbtByteArray(blob_a))),
            vending._send_vm_packet("vm:pkt_b", NbtCompound(blob=NbtByteArray(blob_b))),
            quests._send("bq:pkt_c", NbtCompound(blob=NbtByteArray(blob_c))),
            quests._send("bq:pkt_d", NbtCompound(blob=NbtByteArray(blob_d))),
        )

        def _reassemble_all(frames: list[bytes]) -> dict[str, bytes]:
            assert len(frames) >= 6  # Each ~70KB incompressible payload splits into >=3 chunks
            assembler = PacketAssembler()
            reconstructed: dict[str, bytes] = {}
            for frame in frames:
                assert frame[0] == 0
                chunk = read_nbt_from_buffer(BufferReader(frame[1:]))
                assert chunk is not None
                tag = assembler.assemble(chunk)
                if tag is not None:
                    reconstructed[tag.get_str("ID")] = tag.get_byte_array("blob")
            assert not assembler.progress["active"]
            return reconstructed

        vm_out = _reassemble_all(sent_by_channel[VM_NET_CHAN])
        assert vm_out == {"vm:pkt_a": blob_a, "vm:pkt_b": blob_b}

        bq_out = _reassemble_all(sent_by_channel[BQ_NET_CHAN])
        assert bq_out == {"bq:pkt_c": blob_c, "bq:pkt_d": blob_d}

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. RingBuffer deque + monotonic seq + get_since incremental & truncation
# ---------------------------------------------------------------------------


def test_ring_buffer_deque_monotonic_seq_and_get_since():
    rb = RingBuffer(max_len=4)
    assert isinstance(rb.buffer, deque)
    assert rb.latest_seq == 0
    assert rb.get_since(0) == ([], False)
    assert rb.get_since(5) == ([], False)

    items = [rb.append(f"line-{i}") for i in range(1, 5)]
    assert [it["seq"] for it in items] == [1, 2, 3, 4]
    assert rb.latest_seq == 4
    assert rb.get_all() == items

    # since_seq <= 0 -> full history, truncated=False
    assert rb.get_since(0) == (items, False)
    assert rb.get_since(-3) == (items, False)

    # Incremental hit without truncation
    delta, truncated = rb.get_since(2)
    assert truncated is False
    assert [it["seq"] for it in delta] == [3, 4]

    # Already up-to-date
    assert rb.get_since(4) == ([], False)
    assert rb.get_since(99) == ([], False)

    # Evict seq 1 and seq 2 from deque head
    it5 = rb.append("line-5")
    it6 = rb.append("line-6")
    assert rb.latest_seq == 6
    assert [it["seq"] for it in rb.get_all()] == [3, 4, 5, 6]

    # since_seq=2 was evicted -> returns full current window + truncated=True
    evicted_entries, evicted_trunc = rb.get_since(2)
    assert evicted_trunc is True
    assert [it["seq"] for it in evicted_entries] == [3, 4, 5, 6]

    # since_seq=3 is still at head -> returns [4, 5, 6] with truncated=False
    head_entries, head_trunc = rb.get_since(3)
    assert head_trunc is False
    assert head_entries == [items[3], it5, it6]


# ---------------------------------------------------------------------------
# 4. GtnhClient SetSlot 30ms leading + trailing coalescing & clean task cancel
# ---------------------------------------------------------------------------


def test_gtnh_client_set_slot_burst_coalescing_and_immediate_window_overrides():
    async def _run() -> None:
        client = GtnhClient(server_host="127.0.0.1", player_tick_interval=0, handshake_timeout=0)
        inv_events: list[dict[str, Any]] = []
        container_events: list[dict[str, Any]] = []

        def _on_event(ev: dict[str, Any]) -> None:
            if ev.get("type") == "inventory":
                inv_events.append(ev["data"])
            elif ev.get("type") == "container":
                container_events.append(ev["data"])

        client.subscribe(_on_event)

        reader = asyncio.StreamReader()
        stream = client._stream = PacketStream(reader, _DummyWriter())  # type: ignore[arg-type]
        play_task = asyncio.create_task(client._play_loop(stream))
        try:
            # Burst 30 back-to-back SetSlot packets within a few milliseconds
            for i in range(30):
                slot_idx = 9 + i
                reader.feed_data(
                    encode_packet(
                        PLAY_S2C_SET_SLOT,
                        _build_set_slot(0, slot_idx, ItemStack(item_id=264, count=i + 1, damage=0)),
                    )
                )

            # Yield briefly so _play_loop_body processes all 30 packets, before 30ms trailing timer fires.
            await asyncio.sleep(0.005)
            # Leading edge must have fired immediately once, with 1 pending trailing timer task!
            assert len(inv_events) == 1
            assert client._ui_coalesce_task is not None and not client._ui_coalesce_task.done()

            # Wait for trailing edge (>30ms) to flush final coalesced snapshot.
            await asyncio.sleep(0.05)
            assert len(inv_events) == 2  # Far fewer than 30!
            assert client._ui_coalesce_task is None
            snap = inv_events[-1]
            final_slots = {s["slot"]: s for s in (*snap["main"], *snap["hotbar"])}
            for i in range(30):
                assert final_slots[9 + i]["count"] == i + 1
                assert final_slots[9 + i]["item_id"] == 264

            # Verify HELD_ITEM_CHANGE / WINDOW_ITEMS cancel pending timer and immediately flush
            reader.feed_data(
                encode_packet(PLAY_S2C_SET_SLOT, _build_set_slot(0, 9, ItemStack(265, 64, 0)))
            )
            reader.feed_data(
                encode_packet(PLAY_S2C_SET_SLOT, _build_set_slot(0, 10, ItemStack(266, 32, 0)))
            )
            await asyncio.sleep(0.004)
            assert client._ui_coalesce_task is not None
            count_before_override = len(inv_events)
            reader.feed_data(encode_packet(PLAY_S2C_HELD_ITEM_CHANGE, b"\x02"))
            await asyncio.sleep(0.005)
            assert client._ui_coalesce_task is None
            assert len(inv_events) == count_before_override + 1
            assert inv_events[-1]["held_slot"] == 2
            snap_override = inv_events[-1]
            final_slots_after_override = {
                s["slot"]: s for s in (*snap_override["main"], *snap_override["hotbar"])
            }
            assert final_slots_after_override[10]["item_id"] == 266
            assert final_slots_after_override[10]["count"] == 32

            # Now trigger a new dirty timer and immediately disconnect -> zero dangling tasks!
            await asyncio.sleep(0.04)
            reader.feed_data(
                encode_packet(PLAY_S2C_SET_SLOT, _build_set_slot(0, 11, ItemStack(264, 7, 0)))
            )
            reader.feed_data(
                encode_packet(PLAY_S2C_SET_SLOT, _build_set_slot(0, 12, ItemStack(264, 8, 0)))
            )
            reader.feed_data(encode_packet(PLAY_S2C_DISCONNECT, _build_chat_payload("done")))
            reader.feed_eof()
            await asyncio.wait_for(play_task, timeout=2.0)

            assert client._ui_coalesce_task is None
            dangling = [
                t for t in asyncio.all_tasks()
                if t is not asyncio.current_task() and "_run_ui_coalesce_timer" in repr(t.get_coro())
            ]
            assert dangling == []
        finally:
            if not play_task.done():
                play_task.cancel()
                await asyncio.gather(play_task, return_exceptions=True)

    asyncio.run(_run())


def test_gtnh_client_container_set_slot_coalescing_and_stop_cleanup():
    async def _run() -> None:
        client = GtnhClient(server_host="127.0.0.1", player_tick_interval=0, handshake_timeout=0)
        container_events: list[dict[str, Any]] = []
        client.subscribe(
            lambda ev: container_events.append(ev["data"]) if ev.get("type") == "container" else None
        )

        reader = asyncio.StreamReader()
        stream = client._stream = PacketStream(reader, _DummyWriter())  # type: ignore[arg-type]
        client._container_opening = True
        client._container_open_waiter = asyncio.get_running_loop().create_future()
        play_task = asyncio.create_task(client._play_loop(stream))
        try:
            reader.feed_data(encode_packet(PLAY_S2C_OPEN_WINDOW, _build_open_window(5, 0, "Chest", 27)))
            reader.feed_data(encode_packet(PLAY_S2C_WINDOW_ITEMS, _build_window_items(5, [None] * 63)))
            await asyncio.sleep(0.04)
            container_events.clear()

            # Burst 20 container SetSlot packets within 30ms window -> leading + single trailing
            for idx in range(20):
                reader.feed_data(
                    encode_packet(
                        PLAY_S2C_SET_SLOT,
                        _build_set_slot(5, idx, ItemStack(264, idx + 1, 0)),
                    )
                )
            await asyncio.sleep(0.005)
            assert len(container_events) == 1
            assert client._ui_coalesce_task is not None

            await asyncio.sleep(0.05)
            assert len(container_events) == 2
            assert client._ui_coalesce_task is None
            for idx in range(20):
                assert container_events[-1]["container_slots"][idx]["count"] == idx + 1

            # Dirty again then call client.stop() -> cancels coalesce timer cleanly
            reader.feed_data(encode_packet(PLAY_S2C_SET_SLOT, _build_set_slot(5, 0, ItemStack(265, 9, 0))))
            reader.feed_data(encode_packet(PLAY_S2C_SET_SLOT, _build_set_slot(5, 1, ItemStack(265, 10, 0))))
            await asyncio.sleep(0.004)
            assert client._ui_coalesce_task is not None
            await client.stop()
            assert client._ui_coalesce_task is None
        finally:
            if not play_task.done():
                play_task.cancel()
                await asyncio.gather(play_task, return_exceptions=True)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. WebSocket single pre-serialization broadcast & since_seq / log_sync
# ---------------------------------------------------------------------------


class TestWebSocketV06Optimizations(AioHTTPTestCase):
    async def get_application(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.config_mgr = ConfigManager(str(base / "web_config.json"))
        self.token = self.config_mgr.create_token()
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.bot = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login="BotDefault",
            mode="afk",
            auto_restart=False,
            query_mod_list=False,
        )
        self.instance_mgr = MultiInstanceManager(
            base_dir=str(base),
            default_proc_mgr=self.bot,
            cfg_manager=self.config_mgr,
        )
        return create_app(self.config_mgr, self.bot, self.instance_mgr)

    @staticmethod
    async def _drain_until_afk(ws) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        while True:
            msg = await ws.receive_json(timeout=5)
            messages.append(msg)
            if msg["type"] == "afk":
                return messages

    async def test_broadcast_serializes_once_across_multiple_ws_sessions(self):
        async with (
            self.client.ws_connect("/ws?instance=default", headers=self.headers) as ws1,
            self.client.ws_connect("/ws?instance=default", headers=self.headers) as ws2,
            self.client.ws_connect("/ws?instance=default", headers=self.headers) as ws3,
        ):
            for ws in (ws1, ws2, ws3):
                await self._drain_until_afk(ws)

            real_dumps = json.dumps
            with patch("mcc_web.server.json.dumps", wraps=real_dumps) as spy_dumps:
                entry = self.bot.ring_buffer.append("Shared broadcast message 🚀")
                self.bot._broadcast(entry)
                assert spy_dumps.call_count == 1

                for ws in (ws1, ws2, ws3):
                    live = await ws.receive_json(timeout=5)
                    assert live["type"] == "log"
                    assert live["data"]["text"] == "Shared broadcast message 🚀"
                    assert live["data"]["seq"] == entry["seq"]

            # auth_prompt broadcasts to all sessions and also serializes once
            with patch("mcc_web.server.json.dumps", wraps=real_dumps) as spy_auth_dumps:
                self.bot.emit_event(
                    "auth_prompt",
                    {"type": "microsoft_device_code", "url": "https://www.microsoft.com/link", "code": "TEST1234"},
                )
                assert spy_auth_dumps.call_count == 1
                for ws in (ws1, ws2, ws3):
                    prompt = await ws.receive_json(timeout=5)
                    assert prompt["type"] == "auth_prompt"
                    assert prompt["data"]["code"] == "TEST1234"

    async def test_ws_since_seq_incremental_replay_truncation_and_switch_instance(self):
        create_resp = await self.client.post(
            "/api/instances",
            json={
                "id": "bot2",
                "name": "BotTwo",
                "server_host": "127.0.0.1",
                "account_type": "offline",
                "login": "BotTwo",
            },
            headers=self.headers,
        )
        self.assertEqual(create_resp.status, 201)
        bot2 = self.instance_mgr.get_instance("bot2")
        assert bot2 is not None
        bot2.ring_buffer = RingBuffer(max_len=3)

        for idx in range(1, 5):
            self.bot.ring_buffer.append(f"default-log-{idx}")

        # 1. Default connection without since_seq -> legacy full replay (no log_sync)
        async with self.client.ws_connect("/ws?instance=default", headers=self.headers) as ws_full:
            initial = await self._drain_until_afk(ws_full)
            types = [m["type"] for m in initial]
            self.assertNotIn("log_sync", types)
            logs = [m["data"] for m in initial if m["type"] == "log"]
            self.assertEqual([l["seq"] for l in logs], [1, 2, 3, 4])

        # 2. Reconnect with ?since_seq=2 -> log_sync(truncated=False, latest_seq=4) + only [3, 4]
        async with self.client.ws_connect(
            "/ws?instance=default&since_seq=2", headers=self.headers
        ) as ws_inc:
            inc_msgs = await self._drain_until_afk(ws_inc)
            sync = next(m for m in inc_msgs if m["type"] == "log_sync")
            self.assertEqual(sync, {
                "type": "log_sync",
                "instance": "default",
                "latest_seq": 4,
                "truncated": False,
            })
            inc_logs = [m["data"] for m in inc_msgs if m["type"] == "log"]
            self.assertEqual([l["text"] for l in inc_logs], ["default-log-3", "default-log-4"])

            # 3. Overflow bot2's RingBuffer(max_len=3) with 5 entries -> seq 1..2 evicted, 3..5 remain
            for idx in range(1, 6):
                bot2.ring_buffer.append(f"bot2-log-{idx}")

            # switch_instance to bot2 with stale since_seq=1 -> truncated=True + [3, 4, 5]
            await ws_inc.send_json({
                "action": "switch_instance",
                "target_instance": "bot2",
                "instance": "bot2",
                "since_seq": 1,
            })
            sw_msgs = await self._drain_until_afk(ws_inc)
            sw_sync = next(m for m in sw_msgs if m["type"] == "log_sync")
            self.assertEqual(sw_sync, {
                "type": "log_sync",
                "instance": "bot2",
                "latest_seq": 5,
                "truncated": True,
            })
            sw_logs = [m["data"] for m in sw_msgs if m["type"] == "log"]
            self.assertEqual([l["seq"] for l in sw_logs], [3, 4, 5])

            # switch_instance back to default with up-to-date since_seq=4 -> 0 replayed logs
            await ws_inc.send_json({
                "action": "switch_instance",
                "target_instance": "default",
                "instance": "default",
                "since_seq": 4,
            })
            up_msgs = await self._drain_until_afk(ws_inc)
            up_sync = next(m for m in up_msgs if m["type"] == "log_sync")
            self.assertEqual(up_sync["truncated"], False)
            self.assertEqual(up_sync["latest_seq"], 4)
            self.assertEqual([m for m in up_msgs if m["type"] == "log"], [])

    async def test_frontend_app_js_tracks_last_log_seq_and_handles_log_sync_truncation(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is required to test app.js incremental WS log sync")
        static_js = (Path(__file__).resolve().parents[1] / "mcc_web" / "static" / "js")
        ws_url = (static_js / "core" / "ws.mjs").as_uri()
        api_url = (static_js / "core" / "api.mjs").as_uri()
        roster_url = (static_js / "app" / "roster.mjs").as_uri()
        terminal_url = (static_js / "app" / "terminal.mjs").as_uri()
        script = f"""
            import assert from 'node:assert/strict';
            const elements = new Map();
            const flattenNodes = (nodes) => nodes.flatMap((n) => (n && n.tag === 'fragment' ? n.children : [n]));
            const makeNode = (tag = 'div') => ({{
                tag,
                children: [],
                textContent: '',
                value: '',
                scrollTop: 0,
                scrollHeight: 100,
                dataset: {{}},
                style: {{}},
                classList: {{ toggle() {{}}, contains() {{ return false; }}, add() {{}}, remove() {{}} }},
                append(...nodes) {{ this.children.push(...flattenNodes(nodes)); }},
                replaceChildren(...nodes) {{ this.children = flattenNodes(nodes); }},
                get childElementCount() {{ return this.children.length; }},
                get firstElementChild() {{ return this.children[0] ?? null; }},
                get lastElementChild() {{ return this.children.at(-1) ?? null; }},
                remove() {{}},
                reset() {{}},
                setAttribute() {{}},
                addEventListener() {{}},
                querySelectorAll() {{ return []; }},
                closest() {{ return makeNode(); }},
            }});
            const field = (id) => {{
                if (!elements.has(id)) elements.set(id, makeNode(id));
                return elements.get(id);
            }};
            const sockets = [];
            class MockWebSocket {{
                static CONNECTING = 0;
                static OPEN = 1;
                static CLOSED = 3;
                constructor(url) {{
                    this.url = String(url);
                    this.readyState = MockWebSocket.CONNECTING;
                    this.sent = [];
                    this.listeners = {{}};
                    sockets.push(this);
                }}
                addEventListener(type, cb) {{
                    (this.listeners[type] ||= []).push(cb);
                }}
                send(payload) {{ this.sent.push(JSON.parse(payload)); }}
                close() {{ this.readyState = MockWebSocket.CLOSED; }}
                emit(type, ev) {{
                    for (const cb of this.listeners[type] || []) cb(ev);
                }}
            }}
            globalThis.WebSocket = MockWebSocket;
            globalThis.document = {{
                readyState: 'loading',
                addEventListener() {{}},
                getElementById: field,
                createElement: makeNode,
                createElementNS: (_ns, tag) => makeNode(tag),
                createDocumentFragment: () => makeNode('fragment'),
                createTextNode: (t) => ({{ textContent: String(t) }}),
            }};
            globalThis.window = {{
                location: {{ href: 'http://localhost:8080/' }},
                setTimeout: () => 1,
                clearTimeout() {{}},
            }};
            globalThis.fetch = async () => ({{ ok: true, status: 200, text: async () => '{{}}' }});

            const {{
                connectSocket, closeSocket, configureWsHandlers, handleWsMessage, lastLogSeqByInstance,
            }} = await import({json.dumps(ws_url)});
            const {{ appState, instances }} = await import({json.dumps(api_url)});
            const {{ selectInstance }} = await import({json.dumps(roster_url)});
            const {{
                appendLogs, clearConsole, logEntriesByInstance, recordInstanceLogs,
            }} = await import({json.dumps(terminal_url)});
            configureWsHandlers({{
                clearConsole,
                appendLogs,
                recordInstanceLogs,
                getCachedLogs: (id) => logEntriesByInstance.get(id),
                deleteCachedLogs: (id) => logEntriesByInstance.delete(id),
            }});

            appState.authenticated = true;
            instances.set('default', {{ id: 'default', name: 'Default', mode: 'afk' }});
            instances.set('alt', {{ id: 'alt', name: 'Alt', mode: 'afk' }});

            selectInstance('default');
            connectSocket();
            assert.equal(sockets.length, 1);
            assert.equal(sockets[0].url, 'ws://localhost:8080/ws?instance=default&lazy=1&tab=terminal');
            sockets[0].readyState = MockWebSocket.OPEN;
            sockets[0].emit('open', {{}});

            handleWsMessage({{ type: 'log', instance: 'default', data: {{ seq: 1, time: '12:00:01', text: 'one' }} }});
            handleWsMessage({{ type: 'log', instance: 'default', data: {{ seq: 2, time: '12:00:02', text: 'two' }} }});
            assert.equal(lastLogSeqByInstance.get('default'), 2);
            assert.equal(field('console-box').childElementCount, 2);

            // Simulate disconnect & reconnect to same instance -> carries ?since_seq=2 without wiping DOM
            closeSocket();
            connectSocket();
            assert.equal(sockets.length, 2);
            assert.equal(sockets[1].url, 'ws://localhost:8080/ws?instance=default&lazy=1&tab=terminal&since_seq=2');
            sockets[1].readyState = MockWebSocket.OPEN;
            sockets[1].emit('open', {{}});
            assert.equal(field('console-box').childElementCount, 2);

            handleWsMessage({{ type: 'log_sync', instance: 'default', latest_seq: 3, truncated: false }});
            handleWsMessage({{ type: 'log', instance: 'default', data: {{ seq: 3, time: '12:00:03', text: 'three' }} }});
            assert.equal(lastLogSeqByInstance.get('default'), 3);
            assert.equal(field('console-box').childElementCount, 3);

            // Switch to alt (unseen -> no since_seq), then back to default (seen -> since_seq: 3)
            selectInstance('alt');
            assert.deepEqual(sockets[1].sent.at(-1), {{
                action: 'switch_instance',
                target_instance: 'alt',
                instance: 'alt',
            }});
            selectInstance('default');
            assert.deepEqual(sockets[1].sent.at(-1), {{
                action: 'switch_instance',
                target_instance: 'default',
                instance: 'default',
                since_seq: 3,
            }});

            // Receive truncated=true log_sync -> clears old 3 lines and renders fresh window
            handleWsMessage({{ type: 'log_sync', instance: 'default', latest_seq: 305, truncated: true }});
            assert.equal(field('console-box').childElementCount, 0);
            handleWsMessage({{ type: 'log', instance: 'default', data: {{ seq: 305, time: '12:05:00', text: 'fresh' }} }});
            assert.equal(field('console-box').childElementCount, 1);
            assert.equal(lastLogSeqByInstance.get('default'), 305);
        """
        proc = subprocess.run(
            [node, "--input-type=module", "-"], input=script, text=True, encoding="utf-8", capture_output=True, timeout=10
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
