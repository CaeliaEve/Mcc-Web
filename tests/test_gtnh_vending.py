"""Integration tests for ModularUI2 + VendingMachine closed-loop flow over local Mock 1.7.10 TCP server."""

from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from mcc_web.gtnh import vending as vending_mod
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.modularui import (
    DISC_C_CLOSE_GUI,
    DISC_C_SYNC_HANDLER,
    DISC_S_OPEN_GUI,
    DISC_S_SYNC_HANDLER,
    MODULARUI_CHANNEL,
    CloseGuiPacket,
    build_bool_sync_payload,
    build_close_gui_c2s,
    build_int_sync_payload,
    parse_modularui_s2c,
    write_byte_buf,
    write_string_safe,
)
from mcc_web.gtnh.nbt import (
    NbtByte,
    NbtCompound,
    NbtInt,
    NbtList,
    NbtLong,
    NbtString,
    PacketAssembler,
    PacketAssembly,
    TAG_Compound,
    read_nbt_from_buffer,
    read_uuid_pair,
    write_nbt_to_buffer,
    write_uuid_pair,
)
from mcc_web.gtnh.protocol import (
    HANDSHAKE_C2S_HANDSHAKE,
    LOGIN_C2S_START,
    LOGIN_S2C_SUCCESS,
    PLAY_C2S_CLICK_WINDOW,
    PLAY_C2S_CLOSE_WINDOW,
    PLAY_C2S_CUSTOM_PAYLOAD,
    PLAY_C2S_PLAYER_BLOCK_PLACEMENT,
    PLAY_S2C_CONFIRM_TRANSACTION,
    PLAY_S2C_CUSTOM_PAYLOAD,
    PLAY_S2C_DISCONNECT,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_OPEN_WINDOW,
    PLAY_S2C_SET_SLOT,
    PLAY_S2C_WINDOW_ITEMS,
    BufferReader,
    BufferWriter,
    ItemStack,
    PacketStream,
    write_item_stack,
)
from mcc_web.gtnh.vending import (
    DEFAULT_AUTO_BUY_CONFIG,
    OUTPUT_SLOT_START,
    VM_NET_CHAN,
    VendingManager,
    normalize_auto_buy_config,
)


def _encode_s3f(channel: str, data: bytes) -> bytes:
    w = BufferWriter()
    w.write_string(channel, 20)
    w.write_varshort(len(data))
    w.write_bytes(data)
    return w.getvalue()


def _decode_c17(payload: bytes) -> tuple[str, bytes]:
    r = BufferReader(payload)
    ch = r.read_string(20)
    n = r.read_short()
    return ch, r.read_bytes(n)


def _vm_payloads(handler_id: str, payload: NbtCompound):
    root = NbtCompound(payload)
    root["ID"] = NbtString(handler_id)
    for chunk in PacketAssembly.split_packet(root):
        bw = BufferWriter()
        bw.write_ubyte(0)
        write_nbt_to_buffer(bw, chunk)
        yield bw.getvalue()


async def _send_vm(stream: PacketStream, handler_id: str, payload: NbtCompound) -> None:
    for chunk in _vm_payloads(handler_id, payload):
        await stream.write_packet(PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f(VM_NET_CHAN, chunk))


def _build_mui_open_gui(window_id: int, network_id: int, factory: str = "gt:pos", data: bytes = b"") -> bytes:
    w = BufferWriter()
    w.write_ubyte(DISC_S_OPEN_GUI)
    w.write_varint(window_id)
    w.write_varint(network_id)
    write_string_safe(w, factory)
    write_byte_buf(w, data)
    return w.getvalue()


def _build_mui_sync(network_id: int, key: str, payload: bytes, panel: str = "MTEMultiBlockBase") -> bytes:
    w = BufferWriter()
    w.write_ubyte(DISC_S_SYNC_HANDLER)
    w.write_varint(network_id)
    write_string_safe(w, panel)
    write_string_safe(w, key)
    w.write_bool(False)
    write_byte_buf(w, payload)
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


def test_vending_machine_full_closed_loop_and_guaranteed_cleanup():
    async def _run() -> None:
        tg_uuid = uuid.UUID("bbbbbbbb-1111-2222-3333-444444444444")
        server_asm = PacketAssembler()

        observed: dict[str, Any] = {
            "vm_packets": [],
            "mui_c2s": [],
            "closed_windows": [],
            "shift_clicks": [],
            "right_clicks": [],
        }
        player_slots: list[ItemStack | None] = [None] * 45
        player_slots[36] = ItemStack(item_id=600, count=5, damage=0)  # CoinSmithI in hotbar slot 0
        machine_slots: list[ItemStack | None] = [None] * 144
        # Populate input slot (0) and player inventory slots (108=hotbar0, 117=main9) matching ModularUI2 layout
        machine_slots[0] = ItemStack(item_id=3, count=64, damage=0)
        machine_slots[108] = player_slots[36]
        machine_slots[117] = ItemStack(item_id=351, count=64, damage=15)
        drop_ack_once = [False]

        def build_tradedb() -> NbtCompound:
            tg_id_tag = NbtCompound()
            write_uuid_pair(tg_id_tag, "tradeGroupID", tg_uuid)
            trade_nbt = NbtCompound(
                displayItem=NbtCompound(id=NbtString("minecraft:diamond"), Count=NbtInt(2), Damage=NbtInt(0)),
                fromCurrency=NbtList(TAG_Compound, [NbtCompound(type=NbtString("smith"), value=NbtInt(25))]),
                fromItems=NbtList(TAG_Compound, []),
                nonConsumedItems=NbtList(TAG_Compound, []),
                toItems=NbtList(
                    TAG_Compound,
                    [NbtCompound(id=NbtString("minecraft:diamond"), Count=NbtInt(2), Damage=NbtInt(0))],
                ),
            )
            tg_nbt = NbtCompound(
                id=tg_id_tag,
                category=NbtString("resources"),
                cooldown=NbtInt(-1),
                maxTrades=NbtInt(-1),
                trades=NbtList(TAG_Compound, [trade_nbt]),
            )
            return NbtCompound(
                merge=NbtByte(0),
                data=NbtCompound(version=NbtInt(1), tradeGroups=NbtList(TAG_Compound, [tg_nbt])),
            )

        def build_available_trades() -> NbtCompound:
            entry = NbtCompound(
                order=NbtInt(0),
                cooldown=NbtLong(-1),
                enabled=NbtByte(1),
                tradableNowPersonal=NbtByte(1),
                tradableNowTeam=NbtByte(1),
                cdTradeCount=NbtInt(0),
            )
            write_uuid_pair(entry, "tradeGroupID", tg_uuid)
            return NbtCompound(teamSize=NbtInt(2), trades=NbtList(TAG_Compound, [entry]))

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            stream = PacketStream(reader, writer)
            win_id = 7
            net_id = 99
            try:
                await stream.read_packet()  # Handshake
                _, login_p = await stream.read_packet()
                username = BufferReader(login_p).read_string(16)

                ls = BufferWriter()
                ls.write_string("22222222-3333-4444-5555-666666666666", 36)
                ls.write_string(username, 16)
                await stream.write_packet(LOGIN_S2C_SUCCESS, ls.getvalue())

                jg = BufferWriter()
                jg.write_int(10)
                jg.write_ubyte(0)
                jg.write_byte(0)
                jg.write_ubyte(2)
                jg.write_ubyte(20)
                jg.write_string("default", 64)
                await stream.write_packet(PLAY_S2C_JOIN_GAME, jg.getvalue())
                await stream.write_packet(PLAY_S2C_WINDOW_ITEMS, _build_window_items(0, player_slots))

                # Trigger VM bulk sync
                await _send_vm(
                    stream,
                    "vendingmachine:bulk_sync",
                    NbtCompound(reset=NbtByte(1), respond=NbtByte(1)),
                )

                while True:
                    pid, payload = await stream.read_packet()
                    if pid == PLAY_C2S_PLAYER_BLOCK_PLACEMENT:
                        br = BufferReader(payload)
                        coords = (br.read_int(), br.read_ubyte(), br.read_int())
                        observed["right_clicks"].append(coords)
                        # Open ModularUI2 vending GUI + send coin sync + available trades
                        await stream.write_packet(
                            PLAY_S2C_CUSTOM_PAYLOAD,
                            _encode_s3f(MODULARUI_CHANNEL, _build_mui_open_gui(win_id, net_id)),
                        )
                        await stream.write_packet(
                            PLAY_S2C_WINDOW_ITEMS, _build_window_items(win_id, machine_slots)
                        )
                        await stream.write_packet(
                            PLAY_S2C_CUSTOM_PAYLOAD,
                            _encode_s3f(MODULARUI_CHANNEL, _build_mui_sync(net_id, "hasTeam", build_bool_sync_payload(True))),
                        )
                        await stream.write_packet(
                            PLAY_S2C_CUSTOM_PAYLOAD,
                            _encode_s3f(
                                MODULARUI_CHANNEL,
                                _build_mui_sync(net_id, "coinAmount_smith", build_int_sync_payload(120)),
                            ),
                        )
                        await stream.write_packet(
                            PLAY_S2C_CUSTOM_PAYLOAD,
                            _encode_s3f(
                                MODULARUI_CHANNEL,
                                _build_mui_sync(net_id, "coinAmountMe_smith", build_int_sync_payload(500)),
                            ),
                        )
                        await _send_vm(stream, "vendingmachine:availabletrade_sync", build_available_trades())
                    elif pid == PLAY_C2S_CLOSE_WINDOW:
                        observed["closed_windows"].append(BufferReader(payload).read_ubyte())
                    elif pid == PLAY_C2S_CLICK_WINDOW:
                        cr = BufferReader(payload)
                        wid = cr.read_ubyte()
                        slot = cr.read_short()
                        btn = cr.read_byte()
                        action = cr.read_short()
                        mode = cr.read_byte()
                        observed["shift_clicks"].append((wid, slot, btn, mode))
                        # Transfer dispensed item from output slot to player slot 9
                        if wid == win_id and mode == 1 and 0 <= slot < len(machine_slots) and machine_slots[slot]:
                            item = machine_slots[slot]
                            machine_slots[slot] = None
                            player_slots[9] = item
                            await stream.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(win_id, slot, None))
                            await stream.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(0, 9, item))
                        tx = BufferWriter()
                        tx.write_ubyte(wid)
                        tx.write_short(action)
                        tx.write_bool(True)
                        await stream.write_packet(PLAY_S2C_CONFIRM_TRANSACTION, tx.getvalue())
                    elif pid == PLAY_C2S_CUSTOM_PAYLOAD:
                        ch, data = _decode_c17(payload)
                        if ch == MODULARUI_CHANNEL and data:
                            observed["mui_c2s"].append(data[0])
                        elif ch == VM_NET_CHAN and data and data[0] == 0:
                            chunk = read_nbt_from_buffer(BufferReader(data[1:]))
                            if chunk is not None:
                                full = server_asm.assemble(chunk)
                                if full is not None:
                                    observed["vm_packets"].append(full)
                                    vm_id = full.get_str("ID")
                                    if vm_id == "vendingmachine:bulk_sync":
                                        await _send_vm(stream, "vendingmachine:tradedb_sync", build_tradedb())
                                    elif vm_id == "vendingmachine:traderequest_sync":
                                        if drop_ack_once[0]:
                                            drop_ack_once[0] = False
                                            continue
                                        # Dispense 2 diamonds into output slot 44 and send trade ack
                                        diamond = ItemStack(item_id=264, count=2, damage=0)
                                        machine_slots[OUTPUT_SLOT_START] = diamond
                                        await stream.write_packet(
                                            PLAY_S2C_SET_SLOT,
                                            _build_set_slot(win_id, OUTPUT_SLOT_START, diamond),
                                        )
                                        await _send_vm(stream, "vendingmachine:traderequest_sync", NbtCompound())
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                await stream.close()

        server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        client = GtnhClient(
            server_host="127.0.0.1",
            server_port=port,
            account_type="offline",
            login="ShopBot",
            auto_restart=False,
            query_mod_list=False,
        )
        client.inventory.item_registry[600] = "dreamcraft:CoinSmithI"
        client.inventory.item_registry[264] = "minecraft:diamond"
        vending = VendingManager(client, coords={"dim": 0, "x": 100, "y": 64, "z": -200})

        async with server:
            await client.start()
            for _ in range(100):
                if vending.db_synced and client.inventory.player_slots[36] is not None:
                    break
                await asyncio.sleep(0.02)

            assert vending.db_synced is True
            snap = vending.snapshot()
            assert snap["total_trades"] == 1
            assert snap["trades"][0]["category"] == "resources"

            # Deposit held CoinSmithI into personal wallet
            dep = await vending.deposit_held_coins(wallet_mode="personal", slot=0)
            assert dep["ok"] is True

            # Buy 1 trade with auto_collect=True (auto opens, switches to team wallet, buys, shift-clicks output, closes + reset_vmuser!)
            buy = await vending.buy_trade(str(tg_uuid), 0, wallet_mode="team", count=1, auto_collect=True)
            assert buy["ok"] is True
            assert buy["acknowledged"] == 1
            assert buy["collected_slots"] == 1
            assert vending.session_open is False
            assert vending.has_team is True
            assert vending.wallet_coins["smith"] == 120
            assert vending.me_coins["smith"] == 500
            assert client.inventory.player_slots[9] is not None
            assert client.inventory.player_slots[9].item_id == 264

            # Verify guaranteed cleanup even when trade ack times out!
            drop_ack_once[0] = True
            fail_buy = await vending.buy_trade(str(tg_uuid), 0, wallet_mode="personal", count=1, timeout=0.25)
            assert fail_buy["ok"] is False
            assert vending.session_open is False

            for _ in range(50):
                resets = [p for p in observed["vm_packets"] if p.get_str("ID") == "vendingmachine:reset_vmuser"]
                if len(resets) >= 2:
                    break
                await asyncio.sleep(0.01)

            vm_ids = [p.get_str("ID") for p in observed["vm_packets"]]
            assert "vendingmachine:coin_deposit" in vm_ids
            assert vm_ids.count("vendingmachine:reset_vmuser") >= 2
            assert DISC_C_CLOSE_GUI in observed["mui_c2s"]
            assert DISC_C_SYNC_HANDLER in observed["mui_c2s"]
            assert len(observed["closed_windows"]) >= 2
            assert observed["shift_clicks"] == [(7, OUTPUT_SLOT_START, 0, 1)]
            assert observed["right_clicks"][0] == (100, 64, -200)

            await client.stop()

    asyncio.run(_run())


def test_vending_locate_nearby_finds_controller_in_front_of_player_and_opens():
    async def _run() -> None:
        controller = (78, 36, -451)
        probed_blocks: list[tuple[int, int, int]] = []

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            stream = PacketStream(reader, writer)
            try:
                await stream.read_packet()  # Handshake
                _, login_p = await stream.read_packet()
                username = BufferReader(login_p).read_string(16)

                ls = BufferWriter()
                ls.write_string("22222222-3333-4444-5555-666666666666", 36)
                ls.write_string(username, 16)
                await stream.write_packet(LOGIN_S2C_SUCCESS, ls.getvalue())

                # Hodgepodge JoinGame with dim=180 (byte -76 + trailing int32 180)
                jg = BufferWriter()
                jg.write_int(2)
                jg.write_ubyte(0)
                jg.write_byte(-76)
                jg.write_ubyte(2)
                jg.write_ubyte(20)
                jg.write_string("default", 64)
                jg.write_int(180)
                await stream.write_packet(PLAY_S2C_JOIN_GAME, jg.getvalue())

                # Place player right in front of (78, 36, -451) facing +X (yaw=-90)
                pos = BufferWriter()
                pos.write_double(76.5)
                pos.write_double(35.0 + 1.62)
                pos.write_double(-450.5)
                pos.write_float(-90.0)
                pos.write_float(0.0)
                pos.write_bool(True)
                await stream.write_packet(0x08, pos.getvalue())

                while True:
                    pid, payload = await stream.read_packet()
                    if pid == PLAY_C2S_PLAYER_BLOCK_PLACEMENT:
                        br = BufferReader(payload)
                        bx, by, bz = br.read_int(), br.read_ubyte(), br.read_int()
                        probed_blocks.append((bx, by, bz))
                        if (bx, by, bz) == controller:
                            # Use real Forge 1.7.10 ModularUI2 wire discriminators (0x03 / 0x0B)
                            # and PanelSyncManager ":0" sync key suffixes.
                            w_open = BufferWriter()
                            w_open.write_ubyte(3)
                            w_open.write_varint(9)
                            w_open.write_varint(102)
                            write_string_safe(w_open, "gregtech:mte")
                            write_byte_buf(w_open, b"")
                            await stream.write_packet(
                                PLAY_S2C_CUSTOM_PAYLOAD,
                                _encode_s3f(MODULARUI_CHANNEL, w_open.getvalue()),
                            )
                            for sync_key, sync_payload in (
                                ("hasTeam:0", build_bool_sync_payload(True)),
                                ("coinAmount_technician:0", build_int_sync_payload(50)),
                            ):
                                w_sync = BufferWriter()
                                w_sync.write_ubyte(11)
                                w_sync.write_varint(102)
                                write_string_safe(w_sync, "MTEMultiBlockBase")
                                write_string_safe(w_sync, sync_key)
                                w_sync.write_bool(False)
                                write_byte_buf(w_sync, sync_payload)
                                await stream.write_packet(
                                    PLAY_S2C_CUSTOM_PAYLOAD,
                                    _encode_s3f(MODULARUI_CHANNEL, w_sync.getvalue()),
                                )
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                await stream.close()

        server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        client = GtnhClient(
            server_host="127.0.0.1",
            server_port=port,
            account_type="offline",
            login="LocateBot",
            auto_restart=False,
            query_mod_list=False,
        )
        vending = VendingManager(client, coords=None)

        async with server:
            await client.start()
            for _ in range(100):
                if client.in_game_status == "online" and client.position[0] > 70:
                    break
                await asyncio.sleep(0.02)

            assert client.dimension == 180
            res = await vending.locate_nearby(probe_timeout=0.15)
            assert res["ok"] is True
            assert res["session_open"] is True
            assert res["coords"] == {"dim": 180, "x": 78, "y": 36, "z": -451}
            assert vending.wallet_coins["technician"] == 50
            assert controller in probed_blocks

            # Verify open container player-slot mirroring (108..116 -> hotbar 36..44, 117..143 -> main 9..35)
            client.inventory.on_set_slot(9, 109, ItemStack(item_id=381, count=32, damage=0))
            client.inventory.on_set_slot(9, 118, ItemStack(item_id=265, count=16, damage=0))
            assert client.inventory.player_slots[37] == ItemStack(item_id=381, count=32, damage=0)
            assert client.inventory.player_slots[10] == ItemStack(item_id=265, count=16, damage=0)
            await client.stop()

    asyncio.run(_run())


def _online_vending() -> tuple[GtnhClient, VendingManager]:
    client = GtnhClient(server_host="127.0.0.1", player_tick_interval=0)
    client.in_game_status = "online"
    client.dimension = 180
    vending = VendingManager(client, coords={"dim": 180, "x": 77, "y": 36, "z": -452})
    return client, vending


async def _open_test_gui(vending: VendingManager, window_id: int = 7, network_id: int = 31) -> None:
    waiter = vending._open_waiter = asyncio.get_running_loop().create_future()
    await vending._on_modularui_packet(_build_mui_open_gui(window_id, network_id))
    assert waiter.result() is True
    vending._open_waiter = None


@pytest.mark.parametrize("failure", ["timeout", "failed-waiter", "closed"])
def test_vending_buy_can_retry_after_ack_wait_fails(failure):
    async def exercise():
        client, vending = _online_vending()
        group_id = str(uuid.UUID(int=1))
        vending.trade_groups[group_id] = {"trades": [{"order": 0}]}
        await _open_test_gui(vending)
        outcomes = iter([failure, "ack"])

        async def place_block(*_args, **_kwargs):
            await vending._on_modularui_packet(_build_mui_open_gui(8, 32))

        async def send_trade(packet_id, _payload):
            assert packet_id == "vendingmachine:traderequest_sync"
            outcome = next(outcomes)
            if outcome == "failed-waiter":
                # A before-stop hook wakes the buyer before it can take the session lock.
                vending._ack_waiter.set_result(False)
            elif outcome == "closed":
                await vending._on_modularui_packet(build_close_gui_c2s(31))
            elif outcome == "ack":
                for payload in _vm_payloads(packet_id, NbtCompound()):
                    await vending._on_vm_packet(payload)

        client.right_click_block = place_block
        vending._send_vm_packet = send_trade
        buy = await vending.buy_trade(group_id, 0, auto_collect=False, keep_session_open=True, timeout=0.01)
        assert not buy["ok"]
        assert ("Timed out" if failure == "timeout" else "session closed") in buy["error"]
        assert buy["acknowledged"] == 0
        assert vending._ack_waiter is None
        assert vending._outstanding_acks == 0
        assert vending.session_open == (failure != "closed")

        retry = await vending.buy_trade(group_id, 0, auto_collect=False, keep_session_open=True, timeout=1)
        assert retry == {"ok": True, "acknowledged": 1, "dropped_slots": 0, "dropped_items": 0}
        assert vending._outstanding_acks == 0

    asyncio.run(exercise())


def test_vending_close_and_sync_require_matching_network_id():
    async def exercise():
        _, vending = _online_vending()
        pending = vending._open_waiter = asyncio.get_running_loop().create_future()
        sync = build_int_sync_payload(50)
        await vending._on_modularui_packet(build_close_gui_c2s(31))
        await vending._on_modularui_packet(_build_mui_sync(31, "coinAmount_smith:0", sync))
        assert not pending.done()
        assert vending.wallet_coins["smith"] == 0
        assert not vending._saw_vm_sync

        await vending._on_modularui_packet(_build_mui_open_gui(7, 0))
        assert pending.result() is True
        await vending._on_modularui_packet(build_close_gui_c2s(31))
        await vending._on_modularui_packet(_build_mui_sync(31, "coinAmount_smith:0", sync))
        assert vending.session_open
        assert vending.wallet_coins["smith"] == 0

        await vending._on_modularui_packet(_build_mui_sync(0, "coinAmount_smith:0", sync))
        assert vending.wallet_coins["smith"] == 50
        await vending._on_modularui_packet(build_close_gui_c2s(0))
        assert not vending.session_open

    asyncio.run(exercise())


@pytest.mark.parametrize("open_state", ["no-waiter", "timed-out", "disabled"])
def test_vending_closes_late_or_disabled_gui(open_state):
    async def exercise():
        client, vending = _online_vending()
        client.send_custom_payload = AsyncMock()
        if open_state == "timed-out":
            vending._open_waiter = asyncio.get_running_loop().create_future()
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(vending._open_waiter, 0)
        elif open_state == "disabled":
            vending.set_enabled(False)

        await vending._on_modularui_packet(_build_mui_open_gui(7, 31))

        client.send_custom_payload.assert_awaited_once()
        channel, payload = client.send_custom_payload.await_args.args
        assert channel == MODULARUI_CHANNEL
        assert parse_modularui_s2c(payload) == CloseGuiPacket(31, True)
        assert not vending.session_open
        assert client.inventory.open_window_id == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("has_server_coords", [True, False])
def test_vending_locate_attributes_delayed_open_to_server_coordinates(monkeypatch, has_server_coords):
    async def exercise():
        client, vending = _online_vending()
        vending.coords = None
        first, second = (77, 36, -452), (78, 36, -451)
        monkeypatch.setattr(vending_mod, "_candidate_blocks_near_player", lambda *a, **kw: [first, second])
        probes = []

        async def place_block(x, y, z, *, direction):
            probes.append((x, y, z))
            if (x, y, z) == second:
                # Captured gregtech:mte payload at (77, 36, -452), arriving during probe two.
                data = bytes.fromhex("4d24bcfcffff0f") if has_server_coords else bytes.fromhex("4d24")
                await vending._on_modularui_packet(_build_mui_open_gui(7, 31, "gregtech:mte", data))
                await vending._on_modularui_packet(_build_mui_sync(31, "hasTeam:0", build_bool_sync_payload(True)))

        client.right_click_block = place_block
        result = await vending.locate_nearby(probe_timeout=0.01, max_probes=2)

        expected = dict(zip(("x", "y", "z"), first if has_server_coords else second), dim=180)
        assert probes == [first, second]
        assert result["ok"] and result["session_open"]
        assert result["probed"] == 2
        assert result["coords"] == vending.coords == expected

    asyncio.run(exercise())


def test_vending_disable_closes_active_gui_resets_state_and_blocks_operations():
    async def exercise():
        client, vending = _online_vending()
        await _open_test_gui(vending)
        client.send_custom_payload = AsyncMock()
        client.right_click_block = AsyncMock()
        client.shift_click_window_slot = AsyncMock()
        client.inventory.on_set_slot(7, OUTPUT_SLOT_START, ItemStack(item_id=1, count=1, damage=0))
        vending._session_coords = dict(vending.coords)
        vending.wallet_mode = "team"
        vending.has_team = True
        vending.team_size = 3
        vending.wallet_coins["smith"] = vending.me_coins["smith"] = 100
        vending.db_synced = True
        ack = vending._ack_waiter = asyncio.get_running_loop().create_future()
        vending._outstanding_acks = 1

        vending.set_enabled(False)
        await asyncio.wait_for(vending._disable_close_task, 1)

        assert client.send_custom_payload.await_args.args[0] == MODULARUI_CHANNEL
        assert parse_modularui_s2c(client.send_custom_payload.await_args.args[1]) == CloseGuiPacket(31, True)
        assert ack.result() is False
        assert vending._ack_waiter is None and vending._outstanding_acks == 0
        assert vending._session_coords is None and vending.session_network_id is None
        summary = vending.snapshot()
        assert not summary["session_open"] and not summary["db_synced"]
        assert summary["team_size"] == 1 and not summary["has_team"]
        assert summary["wallet_mode"] == "personal"
        assert not any(summary["wallet_coins"].values()) and not any(summary["me_coins"].values())
        assert summary["output_items"] == [] and client.inventory.open_window_id == 0

        for operation in (vending.open_session, vending.locate_nearby, vending.collect_output_items):
            result = await operation()
            assert not result["ok"] and "disabled" in result["error"]
        client.right_click_block.assert_not_called()
        client.shift_click_window_slot.assert_not_called()

    asyncio.run(exercise())


def test_vending_reopen_waits_for_disabled_session_to_close():
    async def exercise():
        client, vending = _online_vending()
        await _open_test_gui(vending)
        closing = asyncio.Event()
        closed = asyncio.Event()

        async def send_close(_channel, _packet):
            closing.set()
            await closed.wait()

        async def place_block(*_args, **_kwargs):
            assert closed.is_set()
            await vending._on_modularui_packet(_build_mui_open_gui(8, 32))

        client.send_custom_payload = send_close
        client.right_click_block = AsyncMock(side_effect=place_block)
        vending.set_enabled(False)
        await asyncio.wait_for(closing.wait(), 1)
        vending.set_enabled(True)
        reopen = asyncio.create_task(vending.open_session(timeout=1))
        await asyncio.sleep(0)
        client.right_click_block.assert_not_called()
        closed.set()

        assert (await asyncio.wait_for(reopen, 1))["ok"]
        assert vending.session_network_id == 32

    asyncio.run(exercise())


def test_vending_session_ends_when_vanilla_container_replaces_it():
    async def exercise():
        client, vending = _online_vending()
        await _open_test_gui(vending)
        ack = vending._ack_waiter = asyncio.get_running_loop().create_future()
        vending._outstanding_acks = 1
        window = BufferWriter()
        window.write_ubyte(8)
        window.write_ubyte(0)
        window.write_string("Chest")
        window.write_ubyte(27)
        window.write_bool(True)
        disconnect = BufferWriter()
        disconnect.write_string('{"text": "Done"}')
        stream = client._stream = SimpleNamespace(read_packet=AsyncMock(side_effect=[
            (PLAY_S2C_OPEN_WINDOW, window.to_bytes()),
            (PLAY_S2C_DISCONNECT, disconnect.to_bytes()),
        ]))

        await client._play_loop(stream)

        assert not vending.session_open
        assert vending.session_network_id is None and vending.session_window_id is None
        assert ack.result() is False and vending._outstanding_acks == 0
        assert client.inventory.open_window_id == 8
        assert client.inventory.open_window_title == "Chest"

    asyncio.run(exercise())


def test_normalize_auto_buy_config_sanitizes_fields_and_deduplicates_targets():
    group = uuid.UUID("bbbbbbbb-1111-2222-3333-444444444444")
    config = normalize_auto_buy_config({
        "enabled": "false",
        "wallet_mode": " TEAM ",
        "drop_output": "yes",
        "poll_interval_seconds": 4,
        "min_coin_reserve": -5,
        "targets": [
            {"trade_group_id": group.hex.upper(), "order": "2", "max_per_cycle": 100, "label": " Steel "},
            {"trade_group_id": str(group), "order": 2, "label": "Duplicate"},
            {"trade_group_id": str(group), "enabled": 0, "max_per_cycle": -1},
            {"trade_group_id": str(group), "order": -1},
            {"trade_group_id": "not a UUID"},
            None,
        ],
    })
    assert config == {
        "enabled": False, "wallet_mode": "team", "drop_output": True,
        "poll_interval_seconds": 60, "min_coin_reserve": 0,
        "targets": [
            {"trade_group_id": str(group), "order": 2, "enabled": True, "max_per_cycle": 64, "label": "Steel"},
            {"trade_group_id": str(group), "order": 0, "enabled": False, "max_per_cycle": 0, "label": ""},
        ],
    }
    assert normalize_auto_buy_config(None) == DEFAULT_AUTO_BUY_CONFIG
    assert normalize_auto_buy_config({"poll_interval_seconds": 99999})["poll_interval_seconds"] == 3600
    _, vending = _online_vending()
    normalized = vending.set_auto_buy_config(config)
    normalized["targets"].clear()
    status = vending.get_auto_buy_status()
    assert len(status["config"]["targets"]) == 2
    status["config"]["targets"].clear()
    assert vending.get_auto_buy_status()["config"] == config


def test_vending_drops_tray_stacks_with_ctrl_q_and_pickup_fallback():
    async def exercise():
        client, vending = _online_vending()
        await _open_test_gui(vending)
        inventory = client.inventory
        wid = 7
        direct, fallback, untouched = (OUTPUT_SLOT_START + i for i in range(3))
        stacks = [ItemStack(1, 12, 0), ItemStack(2, 9, 0), ItemStack(3, 2, 0)]
        for slot, item in zip((direct, fallback, untouched), stacks):
            inventory.on_set_slot(wid, slot, item)
        input_stack = ItemStack(4, 11, 0)
        inventory.on_set_slot(wid, 0, input_stack)
        clicks = []

        async def send_packet(packet_id, data):
            assert packet_id == PLAY_C2S_CLICK_WINDOW
            reader = BufferReader(data)
            window_id, slot, button = reader.read_ubyte(), reader.read_short(), reader.read_byte()
            action, mode = reader.read_short(), reader.read_byte()
            clicks.append((window_id, slot, button, mode))
            inventory.on_confirm_transaction(window_id, action, True)
            # Confirm first, then report the slot and cursor changes.
            loop = asyncio.get_running_loop()
            if (slot, mode) == (direct, 4):
                loop.call_later(0.025, inventory.on_set_slot, wid, direct, None)
            elif (slot, mode) == (fallback, 0):
                loop.call_later(0.025, inventory.on_set_slot, wid, fallback, None)
                loop.call_later(0.025, inventory.on_set_slot, -1, -1, stacks[1])
            elif slot == -999:
                assert inventory.cursor_item == stacks[1]
                loop.call_later(0.025, inventory.on_set_slot, -1, -1, None)

        client.send_packet = send_packet
        result = await vending.drop_output_items(max_slots=2)
        assert result == {"ok": True, "dropped_slots": 2, "dropped_items": 21, "remaining_output": 1}
        assert clicks == [(wid, direct, 1, 4), (wid, fallback, 1, 4), (wid, fallback, 0, 0), (wid, -999, 0, 0)]
        assert inventory.open_window_slots[0] == input_stack
        assert inventory.open_window_slots[untouched] == stacks[2]
        assert inventory.cursor_item is None
        assert inventory.free_player_slots() == 36

    asyncio.run(exercise())


async def _receive_vm(vending, packet_id, payload=None):
    for data in _vm_payloads(packet_id, payload if payload is not None else NbtCompound()):
        await vending._on_vm_packet(data)


def _test_available(group_id, *, team_size=3, cooldown=-1, used=0, personal=True, team=True):
    live = NbtCompound(
        order=NbtInt(0), cooldown=NbtLong(cooldown), cdTradeCount=NbtInt(used),
        enabled=NbtByte(1), tradableNowPersonal=NbtByte(personal), tradableNowTeam=NbtByte(team),
    )
    write_uuid_pair(live, "tradeGroupID", group_id)
    return NbtCompound(teamSize=NbtInt(team_size), trades=NbtList(TAG_Compound, [live]))


def _test_trade_db(group_id):
    # Two costs in one currency must be combined before checking the reserve.
    trade = NbtCompound(fromCurrency=NbtList(TAG_Compound, [
        NbtCompound(type=NbtString("smith"), value=NbtInt(12)),
        NbtCompound(type=NbtString("smith"), value=NbtInt(8)),
    ]))
    group = NbtCompound(category=NbtString("test"), cooldown=NbtInt(60), trades=NbtList(TAG_Compound, [trade]))
    write_uuid_pair(group, "tradeGroupID", group_id)
    return NbtCompound(data=NbtCompound(tradeGroups=NbtList(TAG_Compound, [group])))


def _mock_vending_machine(client, vending, available, *, wallet_coins=75, me_coins=25, on_trade=None):
    events = []
    assembler = PacketAssembler()

    async def place_block(*_args, **_kwargs):
        events.append(("open", 7))
        await vending._on_modularui_packet(_build_mui_open_gui(7, 31))
        for key, amount in (("coinAmount_smith", wallet_coins), ("coinAmountMe_smith", me_coins)):
            await vending._on_modularui_packet(_build_mui_sync(31, key, build_int_sync_payload(amount)))
        await _receive_vm(vending, "vendingmachine:availabletrade_sync", available())

    async def send_custom_payload(channel, data):
        if channel == MODULARUI_CHANNEL:
            if data[0] == DISC_C_CLOSE_GUI:
                events.append(("gui", parse_modularui_s2c(data)))
            return
        assert channel == VM_NET_CHAN
        payload = assembler.assemble(read_nbt_from_buffer(BufferReader(data[1:])))
        if payload is None:
            return
        packet_id = payload.get_str("ID")
        if packet_id == "vendingmachine:reset_vmuser":
            events.append(("reset", {key: payload.get_int(key) for key in ("dim", "x", "y", "z")}))
            return
        assert packet_id == "vendingmachine:traderequest_sync"
        assert vending.session_open and vending._outstanding_acks == 1
        events.append(("trade", payload))
        if on_trade is not None and not await on_trade():
            return
        item = client.inventory.open_window_slots[OUTPUT_SLOT_START]
        new_count = (item.count if item else 0) + 2
        client.inventory.on_set_slot(7, OUTPUT_SLOT_START, ItemStack(264, new_count, 0))
        await _receive_vm(vending, packet_id)

    async def send_packet(packet_id, data):
        assert packet_id == PLAY_C2S_CLOSE_WINDOW
        events.append(("window", BufferReader(data).read_ubyte()))

    async def click_slot(slot, *, button, mode, window_id, timeout):
        assert (button, mode, window_id) == (1, 4, 7)
        events.append(("drop", slot))
        client.inventory.on_set_slot(window_id, slot, None)
        return {"ok": True}

    client.right_click_block = place_block
    client.send_custom_payload = send_custom_payload
    client.send_packet = send_packet
    client.click_slot = click_slot
    client.shift_click_window_slot = AsyncMock(return_value={"ok": True})
    return events


async def _wait_until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), 2)


def test_vending_buy_drops_output_with_full_player_inventory():
    async def exercise():
        client, vending = _online_vending()
        group = uuid.UUID(int=5)
        await _receive_vm(vending, "vendingmachine:tradedb_sync", _test_trade_db(group))
        events = _mock_vending_machine(client, vending, lambda: _test_available(group))
        for slot in range(9, 45):
            client.inventory.on_set_slot(0, slot, ItemStack(1, 64, 0))
        before = list(client.inventory.player_slots)

        result = await vending.buy_trade(str(group), 0, auto_collect=False, drop_output=True)

        assert result == {"ok": True, "acknowledged": 1, "dropped_slots": 1, "dropped_items": 2, "remaining_output": 0}
        assert client.inventory.player_slots == before
        assert client.inventory.free_player_slots() == 0
        client.shift_click_window_slot.assert_not_awaited()
        assert [name for name, _ in events] == ["open", "trade", "drop", "gui", "window", "reset"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("live", "wallet_coins", "me_coins", "reserve", "cap", "expected"),
    [
        ({"team_size": 3}, 75, 25, 0, 0, 3),
        ({"team_size": 4, "cooldown": 40, "used": 2}, 75, 25, 0, 64, 2),
        ({"team_size": 4}, 40, 25, 25, 64, 2),
        ({"team_size": 4}, 75, 25, 0, 1, 1),
        ({"team_size": 4, "team": False}, 75, 25, 0, 0, 0),
    ],
    ids=["team-quota", "partially-used-quota", "coin-reserve", "target-cap", "team-wallet-gate"],
)
def test_auto_buy_uses_one_session_for_each_burst(live, wallet_coins, me_coins, reserve, cap, expected):
    async def exercise():
        client, vending = _online_vending()
        group = uuid.UUID(int=5)
        await _receive_vm(vending, "vendingmachine:tradedb_sync", _test_trade_db(group))
        # A closed GUI's cached availability must not gate the next round.
        vending._sync_available_trades(_test_available(group, team=False))
        events = _mock_vending_machine(
            client, vending, lambda: _test_available(group, **live),
            wallet_coins=wallet_coins, me_coins=me_coins,
        )
        vending.set_auto_buy_config({
            "enabled": False, "wallet_mode": "team", "drop_output": True, "min_coin_reserve": reserve,
            "targets": [{"trade_group_id": str(group), "max_per_cycle": cap}],
        })

        result = await vending.run_auto_buy_now()

        assert result["ok"]
        assert result["bought"] == expected
        assert result["dropped_items"] == expected * 2
        assert [name for name, _ in events] == [
            "open", *(["trade"] * expected), *(["drop"] if expected else []), "gui", "window", "reset",
        ]
        for _, payload in (event for event in events if event[0] == "trade"):
            assert payload.get_int("wallet") == 1
            assert payload.get_int("tradeGroupOrder") == 0
            assert read_uuid_pair(payload, "tradeGroupID") == group
        assert events[-3:] == [("gui", CloseGuiPacket(31, True)), ("window", 7), ("reset", vending.coords)]
        assert not vending.session_open and client.inventory.open_window_id == 0
        status = vending.get_auto_buy_status()
        assert not status["active"] and not status["running_round"]
        assert status["total_bought"] == expected
        assert status["total_dropped_items"] == expected * 2
        assert status["history"][-1]["bought"] == expected

    asyncio.run(exercise())


def test_auto_buy_stops_burst_on_live_cooldown_and_cleans_up_after_timeout(monkeypatch):
    async def exercise():
        client, vending = _online_vending()
        group = uuid.UUID(int=5)
        await _receive_vm(vending, "vendingmachine:tradedb_sync", _test_trade_db(group))
        vending.set_auto_buy_config({"drop_output": True, "targets": [{"trade_group_id": str(group)}]})
        timeout = False

        async def on_trade():
            if timeout:
                return False
            await _receive_vm(vending, "vendingmachine:availabletrade_sync", _test_available(group, cooldown=60, used=1))
            return True

        events = _mock_vending_machine(client, vending, lambda: _test_available(group), on_trade=on_trade)
        monkeypatch.setattr(vending_mod, "_AUTO_BUY_TIMEOUT", 0.1)

        first = await vending.run_auto_buy_now()
        assert first["ok"] and first["bought"] == 1
        assert events[-3:] == [("gui", CloseGuiPacket(31, True)), ("window", 7), ("reset", vending.coords)]
        timeout = True
        failed = await vending.run_auto_buy_now()
        assert not failed["ok"] and failed["bought"] == 0
        assert "Timed out waiting for trade acknowledgement" in failed["error"]
        assert events[-3:] == [("gui", CloseGuiPacket(31, True)), ("window", 7), ("reset", vending.coords)]
        assert not vending.session_open and vending._ack_waiter is None

    asyncio.run(exercise())


def test_auto_buy_starts_on_join_wakes_on_restock_and_restarts_on_reconnect():
    async def exercise():
        client, vending = _online_vending()
        client.in_game_status = "connecting"
        group, other = uuid.UUID(int=5), uuid.UUID(int=6)
        initial = _test_available(group, cooldown=40, used=3, personal=False)
        await _receive_vm(vending, "vendingmachine:tradedb_sync", _test_trade_db(group))
        available = initial
        events = _mock_vending_machine(client, vending, lambda: available)
        vending.set_auto_buy_config({
            "enabled": True, "drop_output": True, "targets": [{"trade_group_id": str(group)}],
        })
        assert not vending.get_auto_buy_status()["active"]
        queue = asyncio.Queue()

        async def read_packet(**_kwargs):
            return await queue.get()

        stream = client._stream = SimpleNamespace(read_packet=read_packet)
        player = BufferWriter()
        player.write_int(5)
        player.write_ubyte(0)
        player.write_byte(-76)  # Dimension 180's legacy byte
        player.write_ubyte(2)
        player.write_ubyte(20)
        player.write_string("default", 64)
        player.write_int(180)
        join = (PLAY_S2C_JOIN_GAME, player.getvalue())
        play_task = asyncio.create_task(client._play_loop(stream))
        try:
            await queue.put(join)
            await _wait_until(lambda: len(vending.get_auto_buy_status()["history"]) == 1)
            task = vending._auto_buy_task
            assert task is not None
            snapshot = vending.snapshot()
            status = snapshot["auto_buy"]
            live = snapshot["trades"][0]["live"]
            assert status["active"] and not snapshot["session_open"]
            assert live["remaining_in_window"] == 0
            assert live["ready_at"] == live["synced_at"] + 40
            assert status["next_check_at"] == pytest.approx(live["ready_at"] + 1.5, abs=0.1, rel=0)

            available = _test_available(group)
            notified, second = NbtCompound(), NbtCompound()
            write_uuid_pair(notified, "tradeGroupID", group)
            write_uuid_pair(second, "tradeGroupID", other)
            before = time.time()
            await _receive_vm(vending, "vendingmachine:trade_notification", NbtCompound(
                notifications=NbtList(TAG_Compound, [notified, NbtCompound(), second, notified]),
            ))
            assert vending._auto_buy_wakeup.is_set()
            assert vending._last_notified_trade_group_ids == [str(group), str(other)]
            assert before <= vending._last_notification_at <= time.time()
            await _wait_until(lambda: vending.get_auto_buy_status()["total_bought"] == 3)
            assert len([event for event in events if event[0] == "open"]) == 2
            live = vending.snapshot()["trades"][0]["live"]
            assert live["remaining_in_window"] == 3 and live["ready_at"] is None

            await client._finish_disconnect(reconnecting=True)
            assert task.cancelled() and not vending.get_auto_buy_status()["active"]
            await _receive_vm(vending, "vendingmachine:tradedb_sync", _test_trade_db(group))
            available = initial
            await queue.put(join)
            await _wait_until(lambda: len(vending.get_auto_buy_status()["history"]) == 3)
            assert vending._auto_buy_task is not task and vending.get_auto_buy_status()["active"]
        finally:
            play_task.cancel()
            await asyncio.gather(play_task, return_exceptions=True)
            await client._finish_disconnect()

    asyncio.run(exercise())


@pytest.mark.parametrize("stop", ["config", "disable", "before-stop"])
def test_auto_buy_cancellation_releases_machine_during_an_unacknowledged_trade(stop):
    async def exercise():
        client, vending = _online_vending()
        group = uuid.UUID(int=5)
        await _receive_vm(vending, "vendingmachine:tradedb_sync", _test_trade_db(group))
        events = _mock_vending_machine(
            client, vending, lambda: _test_available(group), on_trade=AsyncMock(return_value=False),
        )
        config = {"enabled": True, "targets": [{"trade_group_id": str(group)}]}
        vending.set_auto_buy_config(config)
        task = vending._auto_buy_task
        await _wait_until(lambda: any(name == "trade" for name, _ in events))
        if stop == "config":
            vending.set_auto_buy_config({**config, "enabled": False})
        elif stop == "disable":
            vending.set_enabled(False)
        else:
            await vending._cleanup_before_stop()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)

        assert task.cancelled() and not vending.get_auto_buy_status()["active"]
        assert vending.get_auto_buy_status()["next_check_at"] is None
        assert not vending.session_open and vending._ack_waiter is None
        assert events[-3:] == [("gui", CloseGuiPacket(31, True)), ("window", 7), ("reset", vending.coords)]
        assert [name for name, _ in events].count("reset") == 1

    asyncio.run(exercise())
