"""Integration tests for GtnhClient + InventoryManager against a local Mock 1.7.10 Forge TCP server."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from mcc_web.gtnh.auth import AuthError, AuthSession
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.inventory import InventoryManager
from mcc_web.gtnh.nbt import NbtCompound, NbtString
from mcc_web.gtnh.protocol import (
    HANDSHAKE_C2S_HANDSHAKE,
    LOGIN_C2S_ENCRYPTION_RESPONSE,
    LOGIN_C2S_START,
    LOGIN_S2C_ENCRYPTION_REQUEST,
    LOGIN_S2C_SUCCESS,
    PLAY_C2S_CHAT,
    PLAY_C2S_CLICK_WINDOW,
    PLAY_C2S_CONFIRM_TRANSACTION,
    PLAY_C2S_CUSTOM_PAYLOAD,
    PLAY_C2S_HELD_ITEM_CHANGE,
    PLAY_C2S_KEEP_ALIVE,
    PLAY_C2S_PLAYER,
    PLAY_C2S_PLAYER_BLOCK_PLACEMENT,
    PLAY_C2S_PLAYER_POS_LOOK,
    PLAY_S2C_CHAT,
    PLAY_S2C_CONFIRM_TRANSACTION,
    PLAY_S2C_CUSTOM_PAYLOAD,
    PLAY_S2C_DISCONNECT,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_KEEP_ALIVE,
    PLAY_S2C_PLAYER_POS_LOOK,
    PLAY_S2C_RESPAWN,
    PLAY_S2C_SET_SLOT,
    PLAY_S2C_WINDOW_ITEMS,
    BufferReader,
    BufferWriter,
    ItemStack,
    PacketStream,
    build_fml_handshake_ack,
    build_fml_mod_list,
    encode_packet,
    parse_fml_handshake,
    read_item_stack,
    write_item_stack,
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


def _build_mod_id_data(entries: list[tuple[str, int]]) -> bytes:
    w = BufferWriter()
    w.write_byte(3)
    w.write_varint(len(entries), 3)
    for k, v in entries:
        b = k.encode("utf-8")
        w.write_varint(len(b), 2)
        w.write_bytes(b)
        w.write_varint(v, 3)
    w.write_varint(0, 3)
    w.write_varint(0, 3)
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


def test_gtnh_client_full_forge_handshake_and_inventory_ops():
    async def _run() -> None:
        server_mods = {
            "FML": "7.10.99.99",
            "betterquesting": "3.0.328-GTNH",
            "vendingmachine": "1.2.3",
            "modularui2": "2.1.0",
        }
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        pub_der = private_key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)

        observed: dict[str, Any] = {
            "fml_client_mods": None,
            "fml_acks": [],
            "keep_alives": [],
            "pos_acks": [],
            "chats": [],
            "clicks": [],
            "held_changes": [],
            "block_placements": [],
            "c0f_resyncs": [],
        }

        slots: list[ItemStack | None] = [None] * 45
        slots[9] = ItemStack(
            item_id=500,
            count=16,
            damage=0,
            nbt=NbtCompound(display=NbtCompound(Name=NbtString("测试铁锭"))),
        )
        slots[36] = ItemStack(item_id=501, count=1, damage=0)
        cursor: list[ItemStack | None] = [None]
        reject_next_click = [False]

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            stream = PacketStream(reader, writer)
            try:
                pid, hs_payload = await stream.read_packet()
                assert pid == HANDSHAKE_C2S_HANDSHAKE
                hr = BufferReader(hs_payload)
                assert hr.read_varint() == 5
                host_str = hr.read_string(255)
                assert "\x00FML\x00" in host_str
                hr.read_ushort()
                next_state = hr.read_varint()

                if next_state == 1:
                    # Server list ping with FML modinfo
                    req_id, _ = await stream.read_packet()
                    assert req_id == 0x00
                    resp_obj = {
                        "version": {"name": "1.7.10", "protocol": 5},
                        "modinfo": {
                            "type": "FML",
                            "modList": [{"modid": k, "version": v} for k, v in server_mods.items()],
                        },
                    }
                    sw = BufferWriter()
                    sw.write_string(json.dumps(resp_obj))
                    await stream.write_packet(0x00, sw.getvalue())
                    return

                assert next_state == 2
                pid, login_payload = await stream.read_packet()
                assert pid == LOGIN_C2S_START
                username = BufferReader(login_payload).read_string(16)

                # Exercise RSA + AES-CFB8 encryption with an authenticated online session
                verify_token = b"\xaa\xbb\xcc\xdd"
                er = BufferWriter()
                er.write_string("", 20)
                er.write_short(len(pub_der))
                er.write_bytes(pub_der)
                er.write_short(len(verify_token))
                er.write_bytes(verify_token)
                await stream.write_packet(LOGIN_S2C_ENCRYPTION_REQUEST, er.getvalue())

                pid, enc_resp = await stream.read_packet()
                assert pid == LOGIN_C2S_ENCRYPTION_RESPONSE
                err = BufferReader(enc_resp)
                enc_secret = err.read_bytes(err.read_short())
                enc_token = err.read_bytes(err.read_short())
                shared_secret = private_key.decrypt(enc_secret, padding.PKCS1v15())
                assert private_key.decrypt(enc_token, padding.PKCS1v15()) == verify_token
                stream.enable_encryption(shared_secret)

                # LoginSuccess
                ls = BufferWriter()
                ls.write_string("01234567-89ab-cdef-0123-456789abcdef", 36)
                ls.write_string(username, 16)
                await stream.write_packet(LOGIN_S2C_SUCCESS, ls.getvalue())

                # Real Forge 1.7.10 FML|HS handshake sequence
                sh = BufferWriter()
                sh.write_byte(0)
                sh.write_byte(2)
                sh.write_int(0)
                await stream.write_packet(PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", sh.getvalue()))

                # Expect REGISTER + ClientHello + ClientModList
                got_hello = False
                got_mods = False
                while not (got_hello and got_mods):
                    pid, p = await stream.read_packet()
                    assert pid == PLAY_C2S_CUSTOM_PAYLOAD
                    ch, data = _decode_c17(p)
                    if ch == "FML|HS":
                        msg = parse_fml_handshake(data)
                        if msg["type"] == "client_hello":
                            got_hello = True
                        elif msg["type"] == "mod_list":
                            observed["fml_client_mods"] = msg["mods"]
                            got_mods = True

                # Server sends ModList, waits for Ack(2)
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_mod_list(server_mods))
                )
                pid, p = await stream.read_packet()
                ch, data = _decode_c17(p)
                assert ch == "FML|HS"
                ack2 = parse_fml_handshake(data)
                assert ack2 == {"type": "handshake_ack", "phase": 2}
                observed["fml_acks"].append(2)

                # Server sends ModIdData + Ack(2), waits for Ack(3) & Ack(4)
                mod_id_payload = _build_mod_id_data(
                    [("\x02minecraft:iron_ingot", 500), ("\x02enhancedlootbags:lootbag", 501)]
                )
                await stream.write_packet(PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", mod_id_payload))
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_handshake_ack(2))
                )
                for expected_ack in (3, 4):
                    pid, p = await stream.read_packet()
                    ch, data = _decode_c17(p)
                    assert parse_fml_handshake(data) == {"type": "handshake_ack", "phase": expected_ack}
                    observed["fml_acks"].append(expected_ack)

                # Server sends Ack(3) and expects Ack(5)
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_handshake_ack(3))
                )
                pid, p = await stream.read_packet()
                ch, data = _decode_c17(p)
                assert parse_fml_handshake(data) == {"type": "handshake_ack", "phase": 5}
                observed["fml_acks"].append(5)

                # JoinGame + PosLook + KeepAlive + Chat + WindowItems
                jg = BufferWriter()
                jg.write_int(101)
                jg.write_ubyte(0)
                jg.write_byte(0)
                jg.write_ubyte(2)
                jg.write_ubyte(20)
                jg.write_string("default", 64)
                await stream.write_packet(PLAY_S2C_JOIN_GAME, jg.getvalue())

                pl = BufferWriter()
                pl.write_double(10.0)
                pl.write_double(65.62)
                pl.write_double(-5.0)
                pl.write_float(0.0)
                pl.write_float(0.0)
                pl.write_bool(True)
                await stream.write_packet(PLAY_S2C_PLAYER_POS_LOOK, pl.getvalue())

                ka = BufferWriter()
                ka.write_int(777)
                await stream.write_packet(PLAY_S2C_KEEP_ALIVE, ka.getvalue())

                ch_w = BufferWriter()
                ch_w.write_string(json.dumps({"text": "\u00a7aWelcome to GTNH!"}))
                await stream.write_packet(PLAY_S2C_CHAT, ch_w.getvalue())

                await stream.write_packet(PLAY_S2C_WINDOW_ITEMS, _build_window_items(0, slots))

                # Play receive loop handling client actions
                while True:
                    pid, payload = await stream.read_packet()
                    if pid == PLAY_C2S_KEEP_ALIVE:
                        observed["keep_alives"].append(BufferReader(payload).read_int())
                    elif pid == PLAY_C2S_PLAYER_POS_LOOK:
                        pr = BufferReader(payload)
                        observed["pos_acks"].append((pr.read_double(), pr.read_double(), pr.read_double()))
                    elif pid == PLAY_C2S_CHAT:
                        observed["chats"].append(BufferReader(payload).read_string(100))
                    elif pid == PLAY_C2S_HELD_ITEM_CHANGE:
                        observed["held_changes"].append(BufferReader(payload).read_short())
                    elif pid == PLAY_C2S_PLAYER_BLOCK_PLACEMENT:
                        br = BufferReader(payload)
                        x, y, z, d = br.read_int(), br.read_ubyte(), br.read_int(), br.read_byte()
                        item = read_item_stack(br)
                        observed["block_placements"].append((x, y, z, d, item.item_id if item else None))
                    elif pid == PLAY_C2S_CONFIRM_TRANSACTION:
                        cr = BufferReader(payload)
                        observed["c0f_resyncs"].append((cr.read_ubyte(), cr.read_short(), cr.read_bool()))
                    elif pid == PLAY_C2S_CLICK_WINDOW:
                        cr = BufferReader(payload)
                        wid = cr.read_ubyte()
                        slot = cr.read_short()
                        btn = cr.read_byte()
                        action = cr.read_short()
                        mode = cr.read_byte()
                        observed["clicks"].append((wid, slot, btn, mode, action))

                        if reject_next_click[0]:
                            reject_next_click[0] = False
                            tx = BufferWriter()
                            tx.write_ubyte(wid)
                            tx.write_short(action)
                            tx.write_bool(False)
                            await stream.write_packet(PLAY_S2C_CONFIRM_TRANSACTION, tx.getvalue())
                            continue

                        if mode == 0 and btn == 0 and 0 <= slot < 45:
                            slots[slot], cursor[0] = cursor[0], slots[slot]
                            await stream.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(0, slot, slots[slot]))
                            await stream.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(-1, -1, cursor[0]))
                        elif mode == 4 and 0 <= slot < 45:
                            slots[slot] = None
                            await stream.write_packet(PLAY_S2C_SET_SLOT, _build_set_slot(0, slot, None))

                        tx = BufferWriter()
                        tx.write_ubyte(wid)
                        tx.write_short(action)
                        tx.write_bool(True)
                        await stream.write_packet(PLAY_S2C_CONFIRM_TRANSACTION, tx.getvalue())
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                await stream.close()

        server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        client = GtnhClient(
            server_host="127.0.0.1",
            server_port=port,
            account_type="microsoft",
            login="TestBot",
            auto_restart=False,
        )
        events: list[dict[str, Any]] = []
        client.subscribe(events.append)

        online_session = AuthSession(
            username="TestBot",
            uuid="01234567-89ab-cdef-0123-456789abcdef",
            access_token="test-token",
            session_server_url="https://sessionserver.mojang.com",
            auth_mode="microsoft",
        )
        async with server:
            with (
                patch("mcc_web.gtnh.client.authenticate_from_config", new=AsyncMock(return_value=online_session)),
                patch("mcc_web.gtnh.client.join_minecraft_server", new=AsyncMock(return_value=None)),
            ):
                await client.start()
                for _ in range(100):
                    if client.in_game_status == "online" and client.inventory.player_slots[9] is not None:
                        break
                    await asyncio.sleep(0.02)

            assert client.in_game_status == "online"
            assert observed["fml_client_mods"] == server_mods
            assert observed["fml_acks"] == [2, 3, 4, 5]
            assert client.inventory.item_registry[500] == "minecraft:iron_ingot"
            assert client.inventory.item_registry[501] == "enhancedlootbags:lootbag"
            assert client.inventory.free_player_slots() == 34

            # Wait briefly for KeepAlive + PosLook acks
            for _ in range(50):
                if observed["keep_alives"] and observed["pos_acks"]:
                    break
                await asyncio.sleep(0.02)
            assert observed["keep_alives"] == [777]
            assert observed["pos_acks"][0][1] == pytest.approx(64.0)

            # Chat
            assert await client.send_input("/ping") is True

            # Swap slot 9 (iron) with slot 36 (lootbag)
            res = await client.swap_or_move(9, 36)
            assert res["ok"] is True
            assert client.inventory.player_slots[9].item_id == 501
            assert client.inventory.player_slots[36].item_id == 500

            # Select hotbar 0 (now holds iron) and right-click use
            assert (await client.select_hotbar(0))["ok"] is True
            assert (await client.use_held_item())["ok"] is True

            # Drop slot 9
            drop_res = await client.drop_slot(9, drop_all=True)
            assert drop_res["ok"] is True
            assert client.inventory.player_slots[9] is None
            assert client.inventory.free_player_slots() == 35

            # Rejected transaction triggers C0F resync
            reject_next_click[0] = True
            rej = await client.click_slot(36)
            assert rej["ok"] is False and rej["accepted"] is False
            for _ in range(50):
                if observed["c0f_resyncs"]:
                    break
                await asyncio.sleep(0.01)
            assert len(observed["c0f_resyncs"]) == 1
            assert observed["c0f_resyncs"][0][2] is False

            # Wait briefly for chat & placement delivery
            for _ in range(50):
                if observed["chats"] and observed["block_placements"]:
                    break
                await asyncio.sleep(0.01)
            assert observed["chats"] == ["/ping"]
            assert observed["held_changes"] == [0]
            assert observed["block_placements"] == [(-1, 255, -1, -1, 500)]
            assert any("Welcome to GTNH!" in entry["text"] for entry in client.ring_buffer.get_all())

            await client.stop()
            assert client.get_status()["state"] == "stopped"
            assert client.in_game_status == "offline"

    asyncio.run(_run())


def test_gtnh_client_mod_cache_retry_invalidation_and_backhand_offhand(tmp_path):
    async def _run() -> None:
        ping_calls = [0]
        fail_first_ping = [True]
        reject_login = [False]
        observed_mods: list[dict[str, str]] = []

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            stream = PacketStream(reader, writer)
            try:
                pid, hs_payload = await stream.read_packet()
                assert pid == HANDSHAKE_C2S_HANDSHAKE
                hr = BufferReader(hs_payload)
                hr.read_varint()
                hr.read_string(255)
                hr.read_ushort()
                next_state = hr.read_varint()

                if next_state == 1:
                    ping_calls[0] += 1
                    await stream.read_packet()
                    if fail_first_ping[0] and ping_calls[0] == 1:
                        return  # Simulate truncated/dropped status ping
                    resp_obj = {
                        "modinfo": {
                            "type": "FML",
                            "modList": [{"modid": "FML", "version": "7.10.99.99"}, {"modid": "gregtech", "version": "5.09"}],
                        }
                    }
                    sw = BufferWriter()
                    sw.write_string(json.dumps(resp_obj))
                    await stream.write_packet(0x00, sw.getvalue())
                    return

                await stream.read_packet()  # LOGIN_C2S_START
                ls = BufferWriter()
                ls.write_string("01234567-89ab-cdef-0123-456789abcdef", 36)
                ls.write_string("ResolvedName", 16)
                await stream.write_packet(LOGIN_S2C_SUCCESS, ls.getvalue())

                sh = BufferWriter()
                sh.write_byte(0)
                sh.write_byte(2)
                sh.write_int(0)
                await stream.write_packet(PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", sh.getvalue()))

                while True:
                    _, p = await stream.read_packet()
                    ch, data = _decode_c17(p)
                    if ch == "FML|HS":
                        msg = parse_fml_handshake(data)
                        if msg["type"] == "mod_list":
                            observed_mods.append(msg["mods"])
                            break

                if reject_login[0]:
                    dw = BufferWriter()
                    dw.write_string(json.dumps({"text": "Mod rejections [FMLMod:gregtech{5.09}]"}))
                    await stream.write_packet(0x40, dw.getvalue())
                    return

                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD,
                    _encode_s3f("FML|HS", build_fml_mod_list({"FML": "7.10.99.99", "gregtech": "5.09"})),
                )
                await stream.read_packet()  # Ack 2
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD,
                    _encode_s3f("FML|HS", _build_mod_id_data([("\x02minecraft:torch", 50)])),
                )
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_handshake_ack(2))
                )
                await stream.read_packet()  # Ack 3
                await stream.read_packet()  # Ack 4
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_handshake_ack(3))
                )
                await stream.read_packet()  # Ack 5

                jg = BufferWriter()
                jg.write_int(1)
                jg.write_ubyte(0)
                jg.write_byte(0)
                jg.write_ubyte(1)
                jg.write_ubyte(20)
                jg.write_string("default", 64)
                await stream.write_packet(PLAY_S2C_JOIN_GAME, jg.getvalue())

                # Backhand sends 46 slots (45 vanilla + slot 45 offhand)
                slots_46: list[ItemStack | None] = [None] * 46
                slots_46[45] = ItemStack(item_id=50, count=8, damage=0)
                await stream.write_packet(PLAY_S2C_WINDOW_ITEMS, _build_window_items(0, slots_46))
                await asyncio.sleep(0.3)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                pass
            finally:
                try:
                    await stream.close()
                except Exception:
                    pass

        server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        resolved_names: list[str] = []

        async with server:
            # First connect: ping #1 fails, ping #2 succeeds and persists to disk cache
            c1 = GtnhClient(
                server_host="127.0.0.1",
                server_port=port,
                account_type="offline",
                login="ResolvedName",
                cwd=str(tmp_path),
                auto_restart=False,
                on_player_resolved=resolved_names.append,
            )
            await c1.start()
            for _ in range(150):
                if c1.in_game_status == "online" and c1.inventory.offhand_item is not None:
                    break
                await asyncio.sleep(0.02)
            assert c1.in_game_status == "online"
            assert ping_calls[0] == 2
            assert resolved_names == ["ResolvedName"]
            assert c1.inventory.free_player_slots() == 36
            snap = c1.inventory.snapshot()
            assert snap["offhand"]["empty"] is False
            assert snap["offhand"]["registry"] == "minecraft:torch"
            assert snap["offhand"]["count"] == 8
            await c1.stop()

            # Second connect (fresh instance): must reuse disk cache without calling StatusPing
            c2 = GtnhClient(
                server_host="127.0.0.1",
                server_port=port,
                account_type="offline",
                login="ResolvedName",
                cwd=str(tmp_path),
                auto_restart=False,
            )
            await c2.start()
            for _ in range(100):
                if c2.in_game_status == "online":
                    break
                await asyncio.sleep(0.02)
            assert c2.in_game_status == "online"
            assert ping_calls[0] == 2  # Still 2 -> cache hit!
            await c2.stop()

            # Third connect: server rejects mods -> disk cache must be invalidated
            reject_login[0] = True
            fail_first_ping[0] = False
            c3 = GtnhClient(
                server_host="127.0.0.1",
                server_port=port,
                account_type="offline",
                login="ResolvedName",
                cwd=str(tmp_path),
                auto_restart=False,
            )
            await c3.start()
            for _ in range(100):
                if c3.get_status()["state"] == "stopped":
                    break
                await asyncio.sleep(0.02)
            await c3.stop()
            assert c3._load_cached_mod_list() == {}

    asyncio.run(_run())


def test_gtnh_client_negotiates_endlessids_modularui_and_sends_matching_clicks():
    from mcc_web.gtnh.nbt import NbtInt
    from mcc_web.gtnh.protocol import ItemWireFormat, PLAY_S2C_CONFIRM_TRANSACTION

    async def _run() -> None:
        server_mods = {
            "FML": "7.10.99.99",
            "endlessids": "1.7.4",
            "endlessids_blockitem": "1.7.4",
            "modularui": "1.3.4",
            "hodgepodge": "2.7.227",
        }
        gtnh_fmt = ItemWireFormat.from_mods(server_mods)
        clicks: list[tuple[int, int, ItemStack | None]] = []
        placements: list[ItemStack | None] = []

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            stream = PacketStream(reader, writer)
            try:
                pid, hs = await stream.read_packet()
                assert pid == HANDSHAKE_C2S_HANDSHAKE
                await stream.read_packet()  # LOGIN_C2S_START

                ls = BufferWriter()
                ls.write_string("01234567-89ab-cdef-0123-456789abcdef", 36)
                ls.write_string("PlayerTest", 16)
                await stream.write_packet(LOGIN_S2C_SUCCESS, ls.getvalue())

                sh = BufferWriter()
                sh.write_byte(0)
                sh.write_byte(2)
                sh.write_int(0)
                await stream.write_packet(PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", sh.getvalue()))

                while True:
                    _, p = await stream.read_packet()
                    ch, data = _decode_c17(p)
                    if ch == "FML|HS" and parse_fml_handshake(data)["type"] == "mod_list":
                        break

                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_mod_list(server_mods))
                )
                await stream.read_packet()  # Ack 2
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD,
                    _encode_s3f("FML|HS", _build_mod_id_data([("\x02botania:manaTablet", 70000)])),
                )
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_handshake_ack(2))
                )
                await stream.read_packet()  # Ack 3
                await stream.read_packet()  # Ack 4
                await stream.write_packet(
                    PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_handshake_ack(3))
                )
                await stream.read_packet()  # Ack 5

                jg = BufferWriter()
                jg.write_int(1)
                jg.write_ubyte(0)
                jg.write_byte(-76)
                jg.write_ubyte(1)
                jg.write_ubyte(20)
                jg.write_string("default", 64)
                await stream.write_packet(PLAY_S2C_JOIN_GAME, jg.getvalue())

                slots: list[ItemStack | None] = [None] * 46
                slots[36] = ItemStack(item_id=70000, count=256, damage=0, nbt=NbtCompound(mana=NbtInt(378287)))
                w = BufferWriter()
                w.write_ubyte(0)
                w.write_short(46)
                for it in slots:
                    write_item_stack(w, it, item_format=gtnh_fmt)
                await stream.write_packet(PLAY_S2C_WINDOW_ITEMS, w.getvalue())

                while True:
                    pid, payload = await stream.read_packet()
                    if pid == PLAY_C2S_CLICK_WINDOW:
                        pr = BufferReader(payload)
                        wid = pr.read_ubyte()
                        slot = pr.read_short()
                        _btn = pr.read_byte()
                        action_num = pr.read_short()
                        _mode = pr.read_byte()
                        clicked = read_item_stack(pr, item_format=gtnh_fmt)
                        clicks.append((wid, slot, clicked))
                        cw = BufferWriter()
                        cw.write_ubyte(wid)
                        cw.write_short(action_num)
                        cw.write_bool(True)
                        await stream.write_packet(PLAY_S2C_CONFIRM_TRANSACTION, cw.getvalue())
                    elif pid == PLAY_C2S_PLAYER_BLOCK_PLACEMENT:
                        pr = BufferReader(payload)
                        pr.read_int()
                        pr.read_ubyte()
                        pr.read_int()
                        pr.read_byte()
                        placements.append(read_item_stack(pr, item_format=gtnh_fmt))
                        break
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                pass
            finally:
                await stream.close()

        server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            client = GtnhClient(
                server_host="127.0.0.1",
                server_port=port,
                account_type="offline",
                login="PlayerTest",
                query_mod_list=False,
                auto_restart=False,
            )
            await client.start()
            for _ in range(150):
                if client.in_game_status == "online" and client.inventory.player_slots[36] is not None:
                    break
                await asyncio.sleep(0.02)

            assert client.in_game_status == "online"
            assert client.item_format == gtnh_fmt
            assert not any("Skipped malformed" in e["text"] for e in client.ring_buffer.get_all())
            snap = client.inventory.snapshot()
            assert snap["free_slots"] == 35
            assert snap["hotbar"][0]["item_id"] == 70000
            assert snap["hotbar"][0]["count"] == 256
            assert snap["hotbar"][0]["registry"] == "botania:manaTablet"

            res = await client.click_slot(36)
            assert res["ok"] is True
            assert len(clicks) == 1 and clicks[0][2] is not None and clicks[0][2].item_id == 70000
            await client.use_held_item()
            await asyncio.sleep(0.05)
            assert len(placements) == 1 and placements[0] is not None and placements[0].count == 256
            await client.stop()

    asyncio.run(_run())


def test_swap_or_move_completes_three_clicks_when_confirm_precedes_set_slot_and_supports_offhand():
    async def _run() -> None:
        from mcc_web.gtnh.inventory import InventoryManager

        inv = InventoryManager()
        inv.player_slots[9] = ItemStack(item_id=1, count=10, damage=0)
        inv.player_slots[10] = ItemStack(item_id=2, count=5, damage=0)
        inv.offhand_item = ItemStack(item_id=50, count=8, damage=0)

        sent_slots: list[int] = []

        async def send_packet(packet_id: int, payload: bytes) -> None:
            assert packet_id == PLAY_C2S_CLICK_WINDOW
            r = BufferReader(payload)
            wid = r.read_ubyte()
            slot = r.read_short()
            r.read_byte()
            action = r.read_short()
            sent_slots.append(slot)
            # Simulate real 1.7.10 server: ConfirmTransaction arrives BEFORE SetSlot updates cursor!
            inv.on_confirm_transaction(wid, action, True)

        res = await inv.swap_or_move(send_packet, 9, 10)
        assert res["ok"] is True
        assert sent_slots == [9, 10, 9]

        # Offhand slot 45 can also be swapped with storage slots
        sent_slots.clear()
        res_off = await inv.swap_or_move(send_packet, 9, 45)
        assert res_off["ok"] is True
        assert sent_slots == [9, 45, 9]

    asyncio.run(_run())


def test_gtnh_client_sends_periodic_c03_player_ticks_after_pos_look_and_pauses_on_respawn():
    async def _run() -> None:
        player_ticks: list[bool] = []
        pos_acks = 0
        respawn_sent = asyncio.Event()
        resumed_pos_sent = asyncio.Event()

        def build_pos_look(on_ground: bool) -> bytes:
            w = BufferWriter()
            w.write_double(10.0)
            w.write_double(65.62)
            w.write_double(20.0)
            w.write_float(0.0)
            w.write_float(0.0)
            w.write_bool(on_ground)
            return w.getvalue()

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal pos_acks
            stream = PacketStream(reader, writer)
            try:
                await stream.read_packet()  # handshake
                _, login_payload = await stream.read_packet()
                username = BufferReader(login_payload).read_string(16)

                ls = BufferWriter()
                ls.write_string("01234567-89ab-cdef-0123-456789abcdef", 36)
                ls.write_string(username, 16)
                await stream.write_packet(LOGIN_S2C_SUCCESS, ls.getvalue())

                jg = BufferWriter()
                jg.write_int(1)
                jg.write_ubyte(0)
                jg.write_byte(0)
                jg.write_ubyte(2)
                jg.write_ubyte(20)
                jg.write_string("default", 64)
                await stream.write_packet(PLAY_S2C_JOIN_GAME, jg.getvalue())

                # Wait briefly before sending S08 PosLook -> client must NOT send C03 yet
                await asyncio.sleep(0.06)
                assert player_ticks == []

                await stream.write_packet(PLAY_S2C_PLAYER_POS_LOOK, build_pos_look(True))

                while True:
                    pid, payload = await stream.read_packet()
                    if pid == PLAY_C2S_PLAYER_POS_LOOK:
                        pos_acks += 1
                    elif pid == PLAY_C2S_PLAYER:
                        player_ticks.append(BufferReader(payload).read_bool())
                        if len(player_ticks) == 3 and not respawn_sent.is_set():
                            respawn_sent.set()
                            rw = BufferWriter()
                            rw.write_int(-1)
                            rw.write_ubyte(2)
                            rw.write_ubyte(0)
                            rw.write_string("default", 64)
                            await stream.write_packet(PLAY_S2C_RESPAWN, rw.getvalue())
                            await asyncio.sleep(0.06)
                            await stream.write_packet(PLAY_S2C_PLAYER_POS_LOOK, build_pos_look(False))
                            resumed_pos_sent.set()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                await stream.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        client = GtnhClient(
            server_host="127.0.0.1",
            server_port=port,
            account_type="offline",
            login="TickBot",
            auto_restart=False,
            query_mod_list=False,
            player_tick_interval=0.02,
        )
        async with server:
            await client.start()
            for _ in range(100):
                if resumed_pos_sent.is_set() and len(player_ticks) >= 6:
                    break
                await asyncio.sleep(0.02)

            assert pos_acks == 2
            assert True in player_ticks[:3]
            assert False in player_ticks[3:]
            await client.stop()

    asyncio.run(_run())


def _play_stream(*packets: tuple[int, bytes]) -> PacketStream:
    reader = asyncio.StreamReader()
    for packet in packets:
        reader.feed_data(encode_packet(*packet))
    reader.feed_eof()
    return PacketStream(reader, None)


def _disconnect_packet(reason: str) -> tuple[int, bytes]:
    writer = BufferWriter()
    writer.write_string(json.dumps({"text": reason}))
    return PLAY_S2C_DISCONNECT, writer.to_bytes()


def test_gtnh_client_skips_malformed_s3f_and_dispatches_next_large_payload():
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1", player_tick_interval=0, handshake_timeout=0)
        received = []
        client.register_channel_handler("TEST", received.append)
        stream = client._stream = _play_stream(
            (PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("TEST", b"missing data")[:-1]),
            (PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("TEST", b"X" * (3 * 1024 * 1024))),
            _disconnect_packet("Done"),
        )

        await client._play_loop(stream)

        assert received == [b"X" * (3 * 1024 * 1024)]
        logs = [entry["text"] for entry in client.ring_buffer.get_all()]
        assert any("Skipped malformed packet 0x3F" in text for text in logs)
        assert "Disconnected: Done" in logs

    asyncio.run(exercise())


@pytest.mark.parametrize("case", ["learned", "same", "configured"])
def test_gtnh_client_mod_rejection_cache_tracks_handshake_results(tmp_path, case):
    async def exercise():
        original_mods = {"gregtech": "old"}
        learned_mods = original_mods if case == "same" else {"gregtech": "new", "EndlessIDs": "1.0"}
        client = GtnhClient(
            server_host="127.0.0.1", cwd=str(tmp_path), player_tick_interval=0, handshake_timeout=0,
            client_mods=original_mods if case == "configured" else None,
        )
        client._save_cached_mod_list(original_mods)
        client._handshake_mods, _ = await client._query_server_mod_list()
        client.send_custom_payload = AsyncMock()
        stream = client._stream = _play_stream(
            (PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("FML|HS", build_fml_mod_list(learned_mods))),
            _disconnect_packet("Mod rejections [FMLMod:gregtech]"),
        )

        await client._play_loop(stream)

        next_client = GtnhClient(server_host="127.0.0.1", cwd=str(tmp_path))
        expected = {"learned": learned_mods, "same": {}, "configured": original_mods}[case]
        assert next_client._load_cached_mod_list() == expected
        assert client._load_cached_mod_list() == expected

    asyncio.run(exercise())


def test_gtnh_fml_reset_discards_position_dimension_mods_and_item_registry():
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1")
        client.send_custom_payload = AsyncMock()
        client._pos_synced = True
        client._fml_override_dimension = 180
        client.server_mods = {"oldmod": "1.0"}
        client.inventory.item_registry[500] = "oldmod:stack"

        state = await client._handle_fml_handshake(b"\xfe", "DONE")

        assert state == "HELLO"
        assert client._pos_synced is False
        assert client._fml_override_dimension is None
        assert client.server_mods == {}
        await client._handle_fml_handshake(_build_mod_id_data([("\x02minecraft:torch", 50)]), state)
        assert client.inventory.item_registry == {50: "minecraft:torch"}

    asyncio.run(exercise())


@pytest.mark.parametrize("exit_reason", ["no-relog", "auth-error", "self-stop"])
def test_gtnh_terminal_runner_closes_stream_and_emits_offline_intent(exit_reason):
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1", auto_restart=exit_reason != "no-relog")
        stream = SimpleNamespace(close=AsyncMock())
        statuses = []
        client.subscribe(lambda event: statuses.append(event["data"]) if event["type"] == "status" else None)

        async def connect():
            client._stream = stream
            client._in_play = True
            if exit_reason == "auth-error":
                raise AuthError("Rejected credentials")
            if exit_reason == "self-stop":
                client.desired_online = False

        client._connect_once = connect
        await client.start()
        await asyncio.wait_for(client._runner_task, 1)

        stream.close.assert_awaited_once()
        assert client._stream is None
        assert not client._in_play
        assert statuses[-1] == client.get_status()
        assert statuses[-1]["state"] == "stopped"
        assert statuses[-1]["in_game"] == "offline"
        assert statuses[-1]["desired_online"] is False

    asyncio.run(exercise())


@pytest.mark.parametrize("finishing", [False, True])
def test_gtnh_start_reaps_previous_runner_before_restarting(finishing):
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1")
        release = asyncio.Event()
        entered = asyncio.Event()

        async def old_runner():
            await release.wait()

        task = client._runner_task = asyncio.create_task(old_runner())
        if not finishing:
            release.set()
            await task
            client._state = "starting"  # A done task can still have stale state.

        async def connect():
            assert task.done()
            entered.set()
            await asyncio.Future()

        client._connect_once = connect
        restart = asyncio.create_task(client.start())
        await asyncio.sleep(0)
        if finishing:
            assert not restart.done()
            release.set()
        await asyncio.wait_for(restart, 1)
        await asyncio.wait_for(entered.wait(), 1)
        assert client._runner_task is not task
        await client.stop()

    asyncio.run(exercise())


def test_gtnh_start_during_reconnect_keeps_runner():
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1", restart_delay=30)
        client._connect_once = AsyncMock()
        disconnected = asyncio.Event()
        client.register_disconnect_hook(disconnected.set)
        await client.start()
        runner = client._runner_task
        try:
            await asyncio.wait_for(disconnected.wait(), 1)
            assert await asyncio.wait_for(client.start(), 1)
            assert client._runner_task is runner
            assert client.desired_online
        finally:
            await client.stop()

    asyncio.run(exercise())


def test_gtnh_stop_closes_a_stream_attached_during_runner_shutdown():
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1")
        stream = SimpleNamespace(close=AsyncMock())
        entered = asyncio.Event()

        async def runner():
            try:
                entered.set()
                await asyncio.Future()
            except asyncio.CancelledError:
                client._stream = stream
                raise

        client._state = "starting"
        client._runner_task = asyncio.create_task(runner())
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.wait_for(client.stop(), 1)

        stream.close.assert_awaited_once()
        assert client._stream is None
        assert client.get_status()["state"] == "stopped"

    asyncio.run(exercise())


@pytest.mark.parametrize(("window_id", "replace_window"), [(7, False), (7, True), (0, True)])
def test_inventory_resolves_pending_click_on_reset_or_window_replacement(window_id, replace_window):
    async def exercise():
        inventory = InventoryManager()
        sent = asyncio.Event()

        async def send_packet(packet_id, _payload):
            assert packet_id == PLAY_C2S_CLICK_WINDOW
            sent.set()

        if window_id != 0:
            inventory.on_open_window(window_id, "First", 27)
        click = asyncio.create_task(inventory.shift_click_window_slot(send_packet, window_id, 0))
        await asyncio.wait_for(sent.wait(), 1)
        if replace_window:
            inventory.on_open_window(8, "Replacement", 18)
        else:
            inventory.reset()

        result = await asyncio.wait_for(click, 1)
        assert result["ok"] is False
        assert result["accepted"] is False
        assert result["error"] == "Window closed"
        assert inventory.open_window_id == (8 if replace_window else 0)

    asyncio.run(exercise())
