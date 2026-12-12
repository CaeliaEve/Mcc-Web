"""Tests for graceful shutdown hardening, Generic Container Inspector, and Survival Telemetry / Low-HP safety."""

from __future__ import annotations

import asyncio
import struct
import time
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from mcc_web.gtnh.afk import DEFAULT_AFK_CONFIG, normalize_afk_config
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.modularui import (
    DISC_S_OPEN_GUI,
    MODULARUI_CHANNEL,
    write_byte_buf,
    write_string_safe,
)
from mcc_web.gtnh.protocol import (
    HANDSHAKE_C2S_HANDSHAKE,
    LOGIN_C2S_ENCRYPTION_RESPONSE,
    LOGIN_C2S_START,
    LOGIN_S2C_ENCRYPTION_REQUEST,
    LOGIN_S2C_SUCCESS,
    PLAY_C2S_CLICK_WINDOW,
    PLAY_C2S_CLIENT_STATUS,
    PLAY_C2S_CLOSE_WINDOW,
    PLAY_C2S_KEEP_ALIVE,
    PLAY_C2S_PLAYER_BLOCK_PLACEMENT,
    PLAY_S2C_CLOSE_WINDOW,
    PLAY_S2C_CONFIRM_TRANSACTION,
    PLAY_S2C_CUSTOM_PAYLOAD,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_KEEP_ALIVE,
    PLAY_S2C_OPEN_WINDOW,
    PLAY_S2C_PLAYER_LIST_ITEM,
    PLAY_S2C_SET_EXPERIENCE,
    PLAY_S2C_SET_SLOT,
    PLAY_S2C_TIME_UPDATE,
    PLAY_S2C_UPDATE_HEALTH,
    PLAY_S2C_WINDOW_ITEMS,
    BufferReader,
    BufferWriter,
    ItemStack,
    PacketStream,
    write_item_stack,
)
from mcc_web.gtnh.vending import VendingManager

IO_TIMEOUT = 3.0
PLAYER = "TestBot"
PLAYER_UUID = str(UUID(int=42))


async def _close_peer(peer: PacketStream) -> None:
    with suppress(OSError, asyncio.TimeoutError):
        await asyncio.wait_for(peer.close(), IO_TIMEOUT)


@asynccontextmanager
async def _local_client(*, auto_restart: bool = False, mode: str = "gtnh_interactive", **options):
    accepted: asyncio.Queue[PacketStream] = asyncio.Queue()
    connections: list[PacketStream] = []

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = PacketStream(reader, writer)
        connections.append(peer)
        accepted.put_nowait(peer)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    async with server:
        client = GtnhClient(
            server_host="127.0.0.1",
            server_port=server.sockets[0].getsockname()[1],
            account_type="offline",
            login=PLAYER,
            mode=mode,
            forge=False,
            query_mod_list=False,
            auto_restart=auto_restart,
            player_tick_interval=0.0,
            **options,
        )
        try:
            yield client, accepted, connections
        finally:
            try:
                await client.stop()
            finally:
                for peer in connections:
                    await _close_peer(peer)


async def _read(peer: PacketStream) -> tuple[int, bytes]:
    return await asyncio.wait_for(peer.read_packet(), IO_TIMEOUT)


async def _login_and_join(peer: PacketStream, *, player: str = PLAYER) -> None:
    pid, _ = await _read(peer)
    assert pid == HANDSHAKE_C2S_HANDSHAKE
    pid, payload = await _read(peer)
    assert pid == LOGIN_C2S_START
    assert BufferReader(payload).read_string(16) == player

    ls = BufferWriter()
    ls.write_string(PLAYER_UUID, 36)
    ls.write_string(player, 16)
    await peer.write_packet(LOGIN_S2C_SUCCESS, ls.getvalue())

    jg = BufferWriter()
    jg.write_int(1)
    jg.write_ubyte(0)
    jg.write_byte(0)
    jg.write_ubyte(2)
    jg.write_ubyte(20)
    jg.write_string("default", 64)
    await peer.write_packet(PLAY_S2C_JOIN_GAME, jg.getvalue())


async def _keep_alive(peer: PacketStream, nonce: int) -> None:
    payload = nonce.to_bytes(4, "big")
    await peer.write_packet(PLAY_S2C_KEEP_ALIVE, payload)
    assert await _read(peer) == (PLAY_C2S_KEEP_ALIVE, payload)


def _build_open_window(window_id: int, window_type: int, title: str, slot_count: int) -> bytes:
    w = BufferWriter()
    w.write_ubyte(window_id)
    w.write_ubyte(window_type)
    w.write_string(title)
    w.write_ubyte(slot_count)
    w.write_bool(True)
    return w.getvalue()


def _build_window_items(window_id: int, items: list[ItemStack | None]) -> bytes:
    w = BufferWriter()
    w.write_ubyte(window_id)
    w.write_short(len(items))
    for item in items:
        write_item_stack(w, item)
    return w.getvalue()


def _build_set_slot(window_id: int, slot: int, item: ItemStack | None) -> bytes:
    w = BufferWriter()
    w.write_byte(window_id)
    w.write_short(slot)
    write_item_stack(w, item)
    return w.getvalue()


def _build_confirm_tx(window_id: int, action: int, accepted: bool = True) -> bytes:
    w = BufferWriter()
    w.write_ubyte(window_id)
    w.write_short(action)
    w.write_bool(accepted)
    return w.getvalue()


def _build_time_update(world_age: int, time_of_day: int = 6000) -> bytes:
    return struct.pack(">qq", world_age, time_of_day)


def _build_update_health(health: float, food: int = 20, saturation: float = 5.0) -> bytes:
    return struct.pack(">fhf", health, food, saturation)


def _build_set_experience(progress: float, level: int, total_xp: int) -> bytes:
    return struct.pack(">fhh", progress, level, total_xp)


def _build_player_list_item(name: str, online: bool, ping: int) -> bytes:
    w = BufferWriter()
    w.write_string(name, 256)
    w.write_bool(online)
    w.write_short(ping)
    return w.getvalue()


def _encode_s3f(channel: str, data: bytes) -> bytes:
    w = BufferWriter()
    w.write_string(channel, 20)
    w.write_varshort(len(data))
    w.write_bytes(data)
    return w.getvalue()


def _build_mui_open_gui(window_id: int, network_id: int, factory: str = "gt:pos", data: bytes = b"") -> bytes:
    w = BufferWriter()
    w.write_ubyte(DISC_S_OPEN_GUI)
    w.write_varint(window_id)
    w.write_varint(network_id)
    write_string_safe(w, factory)
    write_byte_buf(w, data)
    return w.getvalue()


# ---------------------------------------------------------------------------
# 1. Graceful Shutdown Hardening
# ---------------------------------------------------------------------------


def test_stop_bounds_hung_runner_task_and_aborts_hung_stream():
    async def exercise() -> None:
        client = GtnhClient(server_host="127.0.0.1", account_type="offline", login=PLAYER)
        client._state = "running"
        client.in_game_status = "online"
        client._in_play = True
        client.desired_online = True

        transport = MagicMock()
        hung_writer = SimpleNamespace(transport=transport, close=MagicMock())

        class HungStream:
            def __init__(self) -> None:
                self._writer = hung_writer

            async def close(self) -> None:
                await asyncio.sleep(90.0)

        client._stream = HungStream()  # type: ignore[assignment]

        async def stubborn_runner() -> None:
            try:
                await asyncio.sleep(90.0)
            except asyncio.CancelledError:
                await asyncio.sleep(90.0)

        runner = asyncio.create_task(stubborn_runner())
        client._runner_task = runner
        await asyncio.sleep(0)

        started = time.monotonic()
        try:
            assert await client.stop() is True
            elapsed = time.monotonic() - started
            assert elapsed <= 3.0, f"stop() took too long: {elapsed:.2f}s"
            assert transport.abort.called
            assert client._stream is None
            assert client._runner_task is None
            assert client.get_status()["state"] == "stopped"
            assert client.in_game_status == "offline"
        finally:
            runner.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await runner

    asyncio.run(exercise())


def test_offline_session_rejects_encryption_request_fast_with_auth_error():
    async def exercise() -> None:
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        pub_der = private_key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        got_encryption_response = False

        async with _local_client(auto_restart=True, restart_delay=0.01) as (client, accepted, connections):
            await client.start()
            runner = client._runner_task
            assert runner is not None

            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            pid, _ = await _read(peer)
            assert pid == HANDSHAKE_C2S_HANDSHAKE
            pid, _ = await _read(peer)
            assert pid == LOGIN_C2S_START

            er = BufferWriter()
            er.write_string("", 20)
            er.write_short(len(pub_der))
            er.write_bytes(pub_der)
            er.write_short(4)
            er.write_bytes(b"\x01\x02\x03\x04")
            await peer.write_packet(LOGIN_S2C_ENCRYPTION_REQUEST, er.getvalue())

            with suppress(asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
                resp_pid, _ = await asyncio.wait_for(peer.read_packet(), timeout=0.5)
                if resp_pid == LOGIN_C2S_ENCRYPTION_RESPONSE:
                    got_encryption_response = True

            await asyncio.wait_for(asyncio.shield(runner), IO_TIMEOUT)
            assert got_encryption_response is False
            assert len(connections) == 1
            status = client.get_status()
            assert status["state"] == "stopped"
            assert status["in_game"] == "offline"
            assert status["pending_auth"] is not None
            assert status["pending_auth"]["type"] == "auth_error"
            assert "offline" in status["pending_auth"]["message"].lower()

    asyncio.run(exercise())


def test_player_tick_loop_catches_runtime_error_cleanly():
    async def exercise() -> None:
        client = GtnhClient(
            server_host="127.0.0.1", account_type="offline", login=PLAYER, player_tick_interval=0.005,
        )
        client.in_game_status = "online"
        client._pos_synced = True

        class BrokenWriteStream:
            async def write_packet(self, _pid: int, _payload: bytes = b"") -> None:
                raise RuntimeError("WriteTransport is closed")

        stream = BrokenWriteStream()
        client._stream = stream  # type: ignore[assignment]
        await asyncio.wait_for(client._player_tick_loop(stream), timeout=1.0)  # type: ignore[arg-type]

    asyncio.run(exercise())


def test_vending_cleanup_before_stop_bounds_hung_close_and_auto_buy():
    async def exercise() -> None:
        client = GtnhClient(server_host="127.0.0.1", account_type="offline", login=PLAYER)
        vending = VendingManager(client, coords={"dim": 0, "x": 1, "y": 64, "z": 2})
        client.vending = vending
        client.in_game_status = "online"
        client._in_play = True
        vending.session_open = True
        vending.session_window_id = 7
        vending.session_network_id = 11

        async def hang_packet(*_args, **_kwargs) -> None:
            await asyncio.sleep(90.0)

        client.send_packet = hang_packet  # type: ignore[method-assign]
        client.close_window = hang_packet  # type: ignore[method-assign]

        async def stubborn_auto_buy() -> None:
            try:
                await asyncio.sleep(90.0)
            except asyncio.CancelledError:
                await asyncio.sleep(90.0)

        ab_task = asyncio.create_task(stubborn_auto_buy())
        vending._auto_buy_task = ab_task
        await asyncio.sleep(0)

        started = time.monotonic()
        try:
            await vending._cleanup_before_stop()
            elapsed = time.monotonic() - started
            assert elapsed <= 2.2, f"_cleanup_before_stop took too long: {elapsed:.2f}s"
            assert vending.session_open is False
        finally:
            ab_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await ab_task

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# 2. Feature 4: Generic Container Inspector & Safe Interaction
# ---------------------------------------------------------------------------


def _fake_catalog() -> SimpleNamespace:
    def resolve_display(registry: str | None, damage: int, nbt: dict | None, *, item_id: int | None = None) -> dict:
        if registry == "minecraft:diamond":
            return {
                "registry": registry,
                "name": "Diamond",
                "name_en": "Diamond",
                "name_zh": "钻石",
                "mod_id": "minecraft",
                "tooltip": ["Diamond", "Shiny gem"],
                "stack_limit": 64,
                "durability": 0,
                "icon_key": "minecraft:diamond@0",
                "has_icon": True,
            }
        if registry == "minecraft:iron_pickaxe":
            return {
                "registry": registry,
                "name": "Iron Pickaxe",
                "name_en": "Iron Pickaxe",
                "name_zh": "铁镐",
                "mod_id": "minecraft",
                "tooltip": ["Iron Pickaxe", f"Damage: {damage}"],
                "stack_limit": 1,
                "durability": 250,
                "icon_key": "minecraft:iron_pickaxe@0",
                "has_icon": True,
            }
        return {
            "registry": registry or f"id:{item_id}",
            "name": registry or f"Item #{item_id}",
            "name_en": registry or "",
            "name_zh": "",
            "mod_id": "minecraft",
            "tooltip": [],
            "stack_limit": 64,
            "durability": 0,
            "icon_key": "",
            "has_icon": False,
        }

    return SimpleNamespace(resolve_display=resolve_display)


def test_container_open_snapshot_click_shift_click_and_close():
    async def exercise() -> None:
        afk_cfg = {"anti_afk": {"enabled": False}, "block_keeper": {"auto_close_delay": 0.05}}
        async with _local_client(catalog=_fake_catalog(), afk_config=afk_cfg) as (client, accepted, _):
            events: list[dict] = []
            client.subscribe(events.append)
            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)
            client.inventory.update_item_registry({264: "minecraft:diamond", 257: "minecraft:iron_pickaxe"})

            chest_items: list[ItemStack | None] = [None] * (27 + 36)
            chest_items[0] = ItemStack(item_id=264, count=12, damage=0)
            chest_items[1] = ItemStack(item_id=257, count=1, damage=30)

            async def serve_open() -> None:
                pid, payload = await _read(peer)
                assert pid == PLAY_C2S_PLAYER_BLOCK_PLACEMENT
                x, y, z, direction = struct.unpack_from(">iBib", payload)
                assert (x, y, z, direction) == (10, 64, -20, 1)
                await peer.write_packet(PLAY_S2C_OPEN_WINDOW, _build_open_window(5, 0, "Supply Chest", 27))
                await peer.write_packet(PLAY_S2C_WINDOW_ITEMS, _build_window_items(5, chest_items))

            opened, _ = await asyncio.gather(
                client.open_container(10, 64, -20, direction=1, timeout=IO_TIMEOUT),
                serve_open(),
            )
            assert opened["ok"] is True
            assert opened["open"] is True
            assert opened["window_id"] == 5
            assert opened["window_type"] == 0
            assert opened["title"] == "Supply Chest"
            assert opened["slot_count"] == 27
            assert len(opened["container_slots"]) == 27
            assert len(opened["player_slots"]) == 36
            assert opened["coords"] == {"dim": 0, "x": 10, "y": 64, "z": -20, "direction": 1}
            assert opened["player_slots"][0]["slot"] == 27
            assert opened["player_slots"][-1]["slot"] == 62

            slot0 = opened["container_slots"][0]
            assert slot0["name_en"] == "Diamond"
            assert slot0["name_zh"] == "钻石"
            assert slot0["count"] == 12
            assert slot0["icon_key"] == "minecraft:diamond@0"
            assert slot0["has_icon"] is True
            assert slot0["tooltip"] == ["Diamond", "Shiny gem"]

            slot1 = opened["container_slots"][1]
            assert slot1["name_zh"] == "铁镐"
            assert slot1["durability"] == 250
            assert slot1["damage"] == 30

            # Auto-close delay (0.05s) must NOT close interactive containers!
            await asyncio.sleep(0.1)
            await _keep_alive(peer, 2)
            assert client.container_open is True

            # Normal click (mode=0) on slot 0 -> pick up into cursor
            async def serve_normal_click() -> None:
                pid, payload = await _read(peer)
                assert pid == PLAY_C2S_CLICK_WINDOW
                br = BufferReader(payload)
                wid, slot, btn, action, mode = br.read_ubyte(), br.read_short(), br.read_byte(), br.read_short(), br.read_byte()
                assert (wid, slot, btn, mode) == (5, 0, 0, 0)
                picked = chest_items[0]
                chest_items[0] = None
                await peer.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(5, 0, None))
                await peer.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(-1, -1, picked))
                await peer.write_packet(PLAY_S2C_CONFIRM_TRANSACTION, _build_confirm_tx(wid, action, True))

            click_res, _ = await asyncio.gather(
                client.click_container_slot(0, button=0, mode=0),
                serve_normal_click(),
            )
            assert click_res["ok"] is True
            assert click_res["accepted"] is True
            assert click_res["container"]["container_slots"][0]["empty"] is True
            assert click_res["container"]["cursor"]["name_en"] == "Diamond"
            assert click_res["container"]["cursor"]["count"] == 12

            # Shift-click quick-move (mode=1) on slot 1 -> moves iron pickaxe to player slot 27
            async def serve_shift_click() -> None:
                pid, payload = await _read(peer)
                assert pid == PLAY_C2S_CLICK_WINDOW
                br = BufferReader(payload)
                wid, slot, btn, action, mode = br.read_ubyte(), br.read_short(), br.read_byte(), br.read_short(), br.read_byte()
                assert (wid, slot, btn, mode) == (5, 1, 0, 1)
                moved = chest_items[1]
                chest_items[1] = None
                chest_items[27] = moved
                await peer.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(5, 1, None))
                await peer.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(5, 27, moved))
                await peer.write_packet(PLAY_S2C_CONFIRM_TRANSACTION, _build_confirm_tx(wid, action, True))

            shift_res, _ = await asyncio.gather(
                client.click_container_slot(1, button=0, mode=1),
                serve_shift_click(),
            )
            assert shift_res["ok"] is True
            assert shift_res["accepted"] is True
            assert shift_res["container"]["container_slots"][1]["empty"] is True
            assert shift_res["container"]["player_slots"][0]["name_en"] == "Iron Pickaxe"
            assert client.inventory.player_slots[9] is not None
            assert client.inventory.player_slots[9].item_id == 257

            # Close container -> sends 0x0D Close Window & emits container event
            close_res, close_pkt = await asyncio.gather(client.close_container(), _read(peer))
            assert close_pkt == (PLAY_C2S_CLOSE_WINDOW, b"\x05")
            assert close_res["ok"] is True
            assert close_res["open"] is False
            assert client.container_snapshot()["open"] is False
            container_events = [e["data"] for e in events if e.get("type") == "container"]
            assert len(container_events) >= 3
            assert container_events[-1]["open"] is False

    asyncio.run(exercise())


def test_container_mutual_exclusion_with_vending_and_auto_close_on_vending_open():
    async def exercise() -> None:
        async with _local_client() as (client, accepted, _):
            vending = VendingManager(client, coords={"dim": 0, "x": 5, "y": 64, "z": 5})
            client.vending = vending
            events: list[dict] = []
            client.subscribe(events.append)

            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            # 1. Vending open -> open_container strictly refused without sending packets
            vending.session_open = True
            refused = await client.open_container(10, 64, -20)
            assert refused["ok"] is False
            assert refused["code"] == "vending_session_open"
            await _keep_alive(peer, 2)

            click_refused = await client.click_container_slot(0)
            assert click_refused["ok"] is False
            assert click_refused["code"] == "vending_session_open"
            vending.session_open = False

            # 2. Container open -> VendingMachine open_session auto-closes generic container first
            async def serve_chest_open() -> None:
                pid, _ = await _read(peer)
                assert pid == PLAY_C2S_PLAYER_BLOCK_PLACEMENT
                await peer.write_packet(PLAY_S2C_OPEN_WINDOW, _build_open_window(6, 0, "Chest", 27))
                await peer.write_packet(PLAY_S2C_WINDOW_ITEMS, _build_window_items(6, [None] * 63))

            opened, _ = await asyncio.gather(client.open_container(10, 64, -20), serve_chest_open())
            assert opened["ok"] is True and client.container_open is True

            async def serve_vending_open() -> None:
                # Must receive Close Window for chest (wid=6) BEFORE Vending right-click!
                pid, payload = await _read(peer)
                assert (pid, payload) == (PLAY_C2S_CLOSE_WINDOW, b"\x06")
                pid, _ = await _read(peer)
                assert pid == PLAY_C2S_PLAYER_BLOCK_PLACEMENT
                await peer.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD,
                    _encode_s3f(MODULARUI_CHANNEL, _build_mui_open_gui(9, 42)),
                )

            vm_res, _ = await asyncio.gather(vending.open_session(timeout=IO_TIMEOUT), serve_vending_open())
            assert vm_res["ok"] is True
            assert vending.session_open is True
            assert client.container_open is False
            assert client.container_snapshot()["open"] is False

    asyncio.run(exercise())


def test_container_auto_resets_on_server_close_and_disconnect():
    async def exercise() -> None:
        async with _local_client() as (client, accepted, _):
            events: list[dict] = []
            client.subscribe(events.append)

            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            async def serve_open(wid: int) -> None:
                pid, _ = await _read(peer)
                assert pid == PLAY_C2S_PLAYER_BLOCK_PLACEMENT
                await peer.write_packet(PLAY_S2C_OPEN_WINDOW, _build_open_window(wid, 0, "Chest", 27))
                await peer.write_packet(PLAY_S2C_WINDOW_ITEMS, _build_window_items(wid, [None] * 63))

            res, _ = await asyncio.gather(client.open_container(1, 64, 1), serve_open(4))
            assert res["ok"] is True

            # Server sends S2C Close Window (0x2E) -> resets & emits container event
            await peer.write_packet(PLAY_S2C_CLOSE_WINDOW, bytes([4]))
            await _keep_alive(peer, 2)
            assert client.container_open is False
            assert [e["data"] for e in events if e.get("type") == "container"][-1]["open"] is False

            # Re-open, then drop connection -> auto-resets on disconnect
            res2, _ = await asyncio.gather(client.open_container(1, 64, 1), serve_open(5))
            assert res2["ok"] is True
            await _close_peer(peer)
            for _ in range(100):
                if client.in_game_status == "offline":
                    break
                await asyncio.sleep(0.02)
            assert client.in_game_status == "offline"
            assert client.container_open is False
            assert [e["data"] for e in events if e.get("type") == "container"][-1]["open"] is False

    asyncio.run(exercise())


def test_afk_block_keeper_pauses_while_container_open_and_auto_closes_when_not():
    async def exercise() -> None:
        client = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login=PLAYER,
            afk_config={"block_keeper": {"enabled": True, "interval_seconds": 5, "x": 1, "y": 64, "z": 2}},
        )
        client.in_game_status = "online"
        client._in_play = True
        client.afk.interact_block = AsyncMock(return_value={"status": "success"})  # type: ignore[method-assign]

        # Simulate interactive container open -> _keeper_loop must skip interact_block
        client.inventory.on_open_window(7, "Chest", 27, window_type=0)
        client._container_open = True
        client._container_window_id = 7

        ticks = 0

        async def fake_periodic(_get_settings, _key, _default):
            nonlocal ticks
            for _ in range(2):
                ticks += 1
                yield client.afk.config["block_keeper"]
                if ticks == 1:
                    # Close container before second tick so second tick runs!
                    client._reset_container_session(emit=False)

        with patch.object(client.afk, "_periodic", new=fake_periodic):
            await client.afk._keeper_loop()

        assert client.afk.interact_block.await_count == 1

    asyncio.run(exercise())


def test_container_validation_and_error_paths():
    async def exercise() -> None:
        client = GtnhClient(server_host="127.0.0.1", account_type="offline", login=PLAYER)
        assert (await client.open_container(0, 64, 0))["code"] == "offline"
        assert (await client.click_container_slot(0))["code"] == "offline"

        client.in_game_status = "online"
        client._in_play = True
        client._stream = SimpleNamespace()  # type: ignore[assignment]
        assert (await client.open_container(0, 300, 0))["code"] == "invalid_args"
        assert (await client.open_container(0, 64, 0, direction=9))["code"] == "invalid_args"
        assert (await client.click_container_slot(0, mode=4))["code"] == "invalid_mode"
        assert (await client.click_container_slot(0, button=2))["code"] == "invalid_button"
        assert (await client.click_container_slot(0))["code"] == "no_container"

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# 3. Feature 3: Survival Telemetry, TPS Probe, Respawn & Low-HP Safety
# ---------------------------------------------------------------------------


class _FakeTimeProxy:
    """Module-local time proxy so patching monotonic() never perturbs asyncio's global loop clock."""

    def __init__(self, clock: list[float]) -> None:
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock[0]

    def __getattr__(self, name: str):
        return getattr(time, name)


def test_telemetry_health_xp_tps_player_list_cap_and_throttling():
    async def exercise() -> None:
        clock = [100.0]

        async with _local_client() as (client, accepted, _):
            events: list[dict] = []
            client.subscribe(events.append)

            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            # Before packets arrive: health/tps/self_ping are None, is_dead is False
            snap0 = client.telemetry_snapshot()
            assert snap0["health"] is None
            assert snap0["max_health"] == 20.0
            assert snap0["is_dead"] is False
            assert snap0["estimated_tps"] is None
            assert snap0["online_count"] == 0
            assert snap0["self_ping"] is None
            assert "online_players" not in client.get_status()["telemetry"]

            with patch("mcc_web.gtnh.client.time", _FakeTimeProxy(clock)):
                # 0x06 Update Health -> immediate telemetry event
                await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(18.5, 19, 4.5))
                await _keep_alive(peer, 2)
                tel_events = [e["data"] for e in events if e.get("type") == "telemetry"]
                assert len(tel_events) == 1
                assert tel_events[-1]["health"] == pytest.approx(18.5)
                assert tel_events[-1]["food"] == 19
                assert tel_events[-1]["saturation"] == pytest.approx(4.5)
                assert tel_events[-1]["is_dead"] is False

                # 0x1F Set Experience within same 1s window -> state updates, telemetry event throttled
                clock[0] = 100.2
                await peer.write_packet(PLAY_S2C_SET_EXPERIENCE, _build_set_experience(0.5, 30, 1395))
                await _keep_alive(peer, 3)
                assert len([e for e in events if e.get("type") == "telemetry"]) == 1
                snap = client.telemetry_snapshot()
                assert snap["xp_level"] == 30
                assert snap["xp_progress"] == pytest.approx(0.5)
                assert snap["total_xp"] == 1395

                # HP change within throttle window -> immediate telemetry event!
                clock[0] = 100.3
                await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(14.0, 19, 4.5))
                await _keep_alive(peer, 4)
                assert len([e for e in events if e.get("type") == "telemetry"]) == 2
                assert client.get_status()["telemetry"]["health"] == pytest.approx(14.0)

                # 0x03 Time Update -> TPS Probe (None until >= 2 samples, clamped 0..20)
                clock[0] = 101.0
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(1000, 6000))
                await _keep_alive(peer, 5)
                assert client.telemetry_snapshot()["estimated_tps"] is None

                clock[0] = 102.0
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(1020, 6020))
                await _keep_alive(peer, 6)
                assert client.telemetry_snapshot()["estimated_tps"] == pytest.approx(20.0)

                clock[0] = 103.0
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(1030, 6030))
                await _keep_alive(peer, 7)
                # Sliding window: 30 ticks over 2.0s = 15.0 TPS
                assert client.telemetry_snapshot()["estimated_tps"] == pytest.approx(15.0)

                # Burst > 20 ticks/s clamped to 20.0
                clock[0] = 103.5
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(1200, 6200))
                await _keep_alive(peer, 8)
                assert client.telemetry_snapshot()["estimated_tps"] == pytest.approx(20.0)

                # Backwards world_age resets sliding window cleanly
                clock[0] = 104.0
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(50, 100))
                await _keep_alive(peer, 9)
                assert client.telemetry_snapshot()["estimated_tps"] is None

                # 0x38 Player List Item -> 256-entry cap + self_ping preservation
                clock[0] = 105.0
                for idx in range(270):
                    await peer.write_packet(
                        PLAY_S2C_PLAYER_LIST_ITEM,
                        _build_player_list_item(f"Player{idx:03d}", True, 10 + (idx % 50)),
                    )
                await peer.write_packet(PLAY_S2C_PLAYER_LIST_ITEM, _build_player_list_item(PLAYER, True, 42))
                await _keep_alive(peer, 10)
                snap = client.telemetry_snapshot()
                assert snap["online_count"] == 256
                assert len(snap["online_players"]) == 256
                assert snap["self_ping"] == 42
                assert snap["online_players"][PLAYER] == 42
                assert client.get_status()["telemetry"]["online_count"] == 256
                assert client.get_status()["telemetry"]["self_ping"] == 42

                # Remove player & self
                await peer.write_packet(PLAY_S2C_PLAYER_LIST_ITEM, _build_player_list_item("Player005", False, 0))
                await peer.write_packet(PLAY_S2C_PLAYER_LIST_ITEM, _build_player_list_item(PLAYER, False, 0))
                await _keep_alive(peer, 11)
                snap = client.telemetry_snapshot()
                assert snap["online_count"] == 254
                assert snap["self_ping"] is None

    asyncio.run(exercise())


def test_low_health_guard_config_normalization_and_backwards_compat():
    # Backwards compatibility: legacy config without low_health_guard
    legacy = normalize_afk_config({"auto_relog": {"enabled": True}, "anti_afk": {"delay": 30}})
    assert legacy["low_health_guard"] == DEFAULT_AFK_CONFIG["low_health_guard"]
    assert legacy["low_health_guard"] == {
        "enabled": False,
        "threshold_hp": 6.0,
        "action": "disconnect",
        "auto_respawn": False,
        "low_tps_threshold": 0.0,
    }

    # Clamping & invalid values
    clamped = normalize_afk_config({
        "low_health_guard": {
            "enabled": True,
            "threshold_hp": 99.0,
            "action": "ALERT",
            "auto_respawn": True,
            "low_tps_threshold": -5.0,
        }
    })
    assert clamped["low_health_guard"] == {
        "enabled": True,
        "threshold_hp": 20.0,
        "action": "alert",
        "auto_respawn": True,
        "low_tps_threshold": 0.0,
    }

    bad = normalize_afk_config({
        "low_health_guard": {
            "threshold_hp": float("nan"),
            "action": "unknown_action",
            "low_tps_threshold": 40.0,
        }
    })
    assert bad["low_health_guard"]["threshold_hp"] == 6.0
    assert bad["low_health_guard"]["action"] == "disconnect"
    assert bad["low_health_guard"]["low_tps_threshold"] == 20.0


def test_low_health_guard_disconnect_pauses_auto_relog():
    async def exercise() -> None:
        afk_cfg = {
            "low_health_guard": {
                "enabled": True,
                "threshold_hp": 6.0,
                "action": "disconnect",
                "auto_respawn": False,
            }
        }
        async with _local_client(auto_restart=True, restart_delay=0.01, afk_config=afk_cfg) as (
            client, accepted, connections,
        ):
            events: list[dict] = []
            client.subscribe(events.append)

            await client.start()
            runner = client._runner_task
            assert runner is not None
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(20.0, 20, 5.0))
            await _keep_alive(peer, 2)
            assert client.in_game_status == "online"

            # HP drops to 5.0 <= 6.0 -> emit low_health, pause auto-relog, safely disconnect
            await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(5.0, 18, 2.0))
            await asyncio.wait_for(asyncio.shield(runner), IO_TIMEOUT)

            assert len(connections) == 1  # Auto-relog paused; no second connection attempt!
            assert client.get_status()["state"] == "stopped"
            assert client.in_game_status == "offline"
            low_hp_events = [e["data"] for e in events if e.get("type") == "low_health"]
            assert len(low_hp_events) == 1
            assert low_hp_events[0]["health"] == pytest.approx(5.0)
            assert low_hp_events[0]["threshold_hp"] == pytest.approx(6.0)
            assert low_hp_events[0]["disconnected"] is True

    asyncio.run(exercise())


def test_low_health_guard_alert_mode_stays_online():
    async def exercise() -> None:
        afk_cfg = {
            "low_health_guard": {
                "enabled": True,
                "threshold_hp": 6.0,
                "action": "alert",
            }
        }
        async with _local_client(afk_config=afk_cfg) as (client, accepted, _):
            events: list[dict] = []
            client.subscribe(events.append)

            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(4.0, 16, 1.0))
            await _keep_alive(peer, 2)
            assert client.in_game_status == "online"
            low_hp_events = [e["data"] for e in events if e.get("type") == "low_health"]
            assert len(low_hp_events) == 1
            assert low_hp_events[0]["disconnected"] is False
            assert low_hp_events[0]["action"] == "alert"

            # Same HP again (only food changed) does not spam duplicate low_health
            await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(4.0, 15, 0.5))
            await _keep_alive(peer, 3)
            assert len([e for e in events if e.get("type") == "low_health"]) == 1

    asyncio.run(exercise())


def test_death_manual_respawn_and_auto_respawn():
    async def exercise() -> None:
        # Part A: manual respawn
        async with _local_client() as (client, accepted, _):
            events: list[dict] = []
            client.subscribe(events.append)

            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            # Not dead -> respawn refused
            assert (await client.respawn())["code"] == "not_dead"

            await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(0.0, 10, 0.0))
            await _keep_alive(peer, 2)
            assert client.is_dead is True
            died_events = [e["data"] for e in events if e.get("type") == "player_died"]
            assert len(died_events) == 1
            assert died_events[0]["auto_respawn"] is False

            respawn_res, pkt = await asyncio.gather(client.respawn(), _read(peer))
            assert respawn_res == {"ok": True, "respawned": True}
            assert pkt == (PLAY_C2S_CLIENT_STATUS, b"\x00")

            # Server restores health -> alive again
            await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(20.0, 20, 5.0))
            await _keep_alive(peer, 3)
            assert client.is_dead is False
            assert (await client.respawn())["code"] == "not_dead"

        # Part B: auto_respawn enabled
        afk_cfg = {"low_health_guard": {"enabled": True, "auto_respawn": True}}
        async with _local_client(afk_config=afk_cfg) as (client, accepted, _):
            events = []
            client.subscribe(events.append)

            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            await peer.write_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(0.0, 0, 0.0))
            assert await _read(peer) == (PLAY_C2S_CLIENT_STATUS, b"\x00")
            died_events = [e["data"] for e in events if e.get("type") == "player_died"]
            assert len(died_events) == 1
            assert died_events[0]["auto_respawn"] is True

    asyncio.run(exercise())


def test_low_tps_event_throttled_when_tps_stays_below_threshold():
    async def exercise() -> None:
        clock = [200.0]
        afk_cfg = {"low_health_guard": {"low_tps_threshold": 12.0}}
        async with _local_client(afk_config=afk_cfg) as (client, accepted, _):
            events: list[dict] = []
            client.subscribe(events.append)

            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            fake_time = _FakeTimeProxy(clock)
            with (
                patch("mcc_web.gtnh.client.time", fake_time),
                patch("mcc_web.gtnh.afk.time", fake_time),
            ):
                # Sample 1 -> TPS None
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(100))
                await _keep_alive(peer, 2)
                assert [e for e in events if e.get("type") == "low_tps"] == []

                # Sample 2 -> 8.0 TPS (streak 1, waiting for sustained low TPS)
                clock[0] = 201.0
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(108))
                await _keep_alive(peer, 3)
                assert client.telemetry_snapshot()["estimated_tps"] == pytest.approx(8.0)
                assert [e for e in events if e.get("type") == "low_tps"] == []

                # Sample 3 -> 8.0 TPS (streak 2 -> emits low_tps!)
                clock[0] = 202.0
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(116))
                await _keep_alive(peer, 4)
                low_tps = [e["data"] for e in events if e.get("type") == "low_tps"]
                assert len(low_tps) == 1
                assert low_tps[0]["estimated_tps"] == pytest.approx(8.0)
                assert low_tps[0]["low_tps_threshold"] == pytest.approx(12.0)

                # Sample 4 within 30s cooldown -> throttled
                clock[0] = 203.0
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(124))
                await _keep_alive(peer, 5)
                assert len([e for e in events if e.get("type") == "low_tps"]) == 1

                # Sample 5 past 30s cooldown -> emits again
                clock[0] = 235.0
                await peer.write_packet(PLAY_S2C_TIME_UPDATE, _build_time_update(380))
                await _keep_alive(peer, 6)
                assert len([e for e in events if e.get("type") == "low_tps"]) == 2

    asyncio.run(exercise())
