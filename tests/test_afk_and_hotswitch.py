"""AFK and mode switching tests against a local Minecraft 1.7.10 peer."""

import asyncio
import json
import re
from contextlib import asynccontextmanager, suppress
from struct import unpack_from
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from mcc_web.gtnh.auth import AuthSession
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.nbt import (
    TAG_Compound,
    NbtByte,
    NbtCompound,
    NbtList,
    NbtString,
    PacketAssembler,
    PacketAssembly,
    read_nbt_from_buffer,
    write_nbt_to_buffer,
    write_uuid_pair,
)
from mcc_web.gtnh.protocol import (
    HANDSHAKE_C2S_HANDSHAKE,
    LOGIN_C2S_START,
    LOGIN_S2C_SUCCESS,
    PLAY_C2S_CLOSE_WINDOW,
    PLAY_C2S_CUSTOM_PAYLOAD,
    PLAY_C2S_KEEP_ALIVE,
    PLAY_C2S_PLAYER_BLOCK_PLACEMENT,
    PLAY_S2C_CHAT,
    PLAY_S2C_CUSTOM_PAYLOAD,
    PLAY_S2C_DISCONNECT,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_KEEP_ALIVE,
    PLAY_S2C_OPEN_WINDOW,
    BufferReader,
    BufferWriter,
    PacketStream,
)
from mcc_web.gtnh.quests import QuestManager
from mcc_web.gtnh.vending import VM_NET_CHAN, VendingManager
from mcc_web.ring_buffer import RingBuffer

IO_TIMEOUT = 3.0
PLAYER = "TestBot"
PLAYER_UUID = str(UUID(int=1))
BQ_NET_CHAN = "BQ_NET_CHAN"


async def _close_peer(peer):
    with suppress(OSError):
        await asyncio.wait_for(peer.close(), IO_TIMEOUT)


@asynccontextmanager
async def _local_client(*, auto_restart=False, **options):
    accepted = asyncio.Queue()
    connections = []

    def accept(reader, writer):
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
            mode="afk",
            forge=False,
            query_mod_list=False,
            auto_restart=auto_restart,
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


async def _read(peer):
    return await asyncio.wait_for(peer.read_packet(), IO_TIMEOUT)


async def _login_and_join(peer):
    packet_id, payload = await _read(peer)
    assert packet_id == HANDSHAKE_C2S_HANDSHAKE
    handshake = BufferReader(payload)
    assert handshake.read_varint() == 5  # Minecraft 1.7.10
    handshake.read_string(255)
    handshake.read_ushort()
    assert handshake.read_varint() == 2  # Login state

    packet_id, payload = await _read(peer)
    assert packet_id == LOGIN_C2S_START
    assert BufferReader(payload).read_string(16) == PLAYER
    login = BufferWriter()
    login.write_string(PLAYER_UUID)
    login.write_string(PLAYER)
    await peer.write_packet(LOGIN_S2C_SUCCESS, login.getvalue())

    join = BufferWriter()
    join.write_int(1)  # Entity ID
    join.write_ubyte(0)  # Game mode
    join.write_byte(0)  # Overworld
    join.write_ubyte(2)  # Difficulty
    join.write_ubyte(20)  # Max players
    join.write_string("default")
    await peer.write_packet(PLAY_S2C_JOIN_GAME, join.getvalue())


async def _keep_alive(peer, nonce):
    # Earlier packets have been processed by the time this reply arrives.
    payload = nonce.to_bytes(4, "big")
    await peer.write_packet(PLAY_S2C_KEEP_ALIVE, payload)
    assert await _read(peer) == (PLAY_C2S_KEEP_ALIVE, payload)


async def _send_chat_component(peer, packet_id, text):
    payload = BufferWriter()
    payload.write_string(json.dumps({"text": text}))
    await peer.write_packet(packet_id, payload.getvalue())


async def _read_placement(peer):
    packet_id, payload = await _read(peer)
    assert packet_id == PLAY_C2S_PLAYER_BLOCK_PLACEMENT
    return unpack_from(">iBib", payload)  # x, y, z, face


async def _send_mod_packet(peer, channel, message_id, **fields):
    root = NbtCompound(ID=NbtString(message_id), **fields)
    for chunk in PacketAssembly.split_packet(root):
        writer = BufferWriter()
        writer.write_ubyte(0)
        write_nbt_to_buffer(writer, chunk)
        data = writer.getvalue()
        payload = BufferWriter()
        payload.write_string(channel, 20)
        payload.write_varshort(len(data))
        payload.write_bytes(data)
        await peer.write_packet(PLAY_S2C_CUSTOM_PAYLOAD, payload.getvalue())


async def _read_sync_request(peer):
    packet_id, payload = await _read(peer)
    assert packet_id == PLAY_C2S_CUSTOM_PAYLOAD
    reader = BufferReader(payload)
    channel = reader.read_string(20)
    data = BufferReader(reader.read_bytes(reader.read_short()))
    assert data.read_ubyte() == 0
    chunk = read_nbt_from_buffer(data)
    assert chunk is not None
    message = PacketAssembler().assemble(chunk)
    assert message is not None
    return channel, message.get_str("ID")


def _record_list(id_key, number, **fields):
    record = NbtCompound(**fields)
    write_uuid_pair(record, id_key, UUID(int=number))
    return NbtList(TAG_Compound, [record])


def test_ring_buffer_preserves_raw_mc_colors_and_bounds():
    buffer = RingBuffer(max_len=3)
    oldest = buffer.append("oldest")
    colored = buffer.append("Hello GTNH", raw="\u00a7aHello \u00a76GTNH")
    unchanged = buffer.append("plain", raw="plain")
    assert buffer.get_all() == [oldest, colored, unchanged]
    assert "raw" not in oldest
    assert "raw" not in unchanged
    assert colored["text"] == "Hello GTNH"
    assert colored["raw"] == "\u00a7aHello \u00a76GTNH"

    newest = buffer.append("newest")
    assert buffer.get_all() == [colored, unchanged, newest]
    assert newest["text"] == "newest"
    for entry in (oldest, colored, unchanged, newest):
        assert re.fullmatch(r"\d{2}:\d{2}:\d{2}", entry["time"])


def test_afk_controller_anti_afk_and_block_keeper_and_radar():
    async def exercise():
        auto_close_delay = 0.125
        front = {"id": "front", "name": "Front", "coords": [56, 38, -434], "face": 4}
        afk_config = {
            "anti_afk": {"enabled": False},
            "block_keeper": {"auto_close_delay": auto_close_delay},
        }
        async with _local_client(
            afk_config=afk_config, cfg_manager=SimpleNamespace(get_radar_cards=lambda: [front])
        ) as (client, accepted, _):
            events = []
            client.subscribe(events.append)
            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _keep_alive(peer, 1)

            async def open_window_on_click():
                assert await _read_placement(peer) == (55, 37, -435, 1)
                window = BufferWriter()
                window.write_ubyte(3)
                window.write_ubyte(0)  # Chest-style container
                window.write_string("GT Machine")
                window.write_ubyte(27)
                window.write_bool(True)
                await peer.write_packet(PLAY_S2C_OPEN_WINDOW, window.getvalue())

            delay_started = asyncio.Event()
            release_close = asyncio.Event()
            real_sleep = asyncio.sleep

            async def gate_auto_close(delay):
                if delay == auto_close_delay:
                    delay_started.set()
                    await release_close.wait()
                else:
                    await real_sleep(delay)

            with patch("mcc_web.gtnh.afk.asyncio.sleep", new=gate_auto_close):
                result, _ = await asyncio.gather(
                    client.interact_block(55, 37, -435, direction=1, timeout=IO_TIMEOUT),
                    open_window_on_click(),
                )
                assert result["status"] == "success"
                assert (result["container_id"], result["title"], result["slots"]) == (3, "GT Machine", 27)
                assert {"type": "device_gui", "data": result} in events
                await asyncio.wait_for(delay_started.wait(), IO_TIMEOUT)
                await _keep_alive(peer, 2)  # The window must stay open until the delay ends.
                release_close.set()
                assert await _read(peer) == (PLAY_C2S_CLOSE_WINDOW, b"\x03")

            result = await client.interact_block(55, 37, -435, direction=1, timeout=0.01)
            assert result["status"] == "timeout"
            assert await _read_placement(peer) == (55, 37, -435, 1)

            with patch("mcc_web.gtnh.afk.time") as clock:
                clock.time.return_value = 100.0
                assert (await client.interact_radar("front"))["status"] == "success"
                assert await _read_placement(peer) == (*front["coords"], front["face"])
                clock.time.return_value = 100.799
                assert (await client.interact_radar("front"))["status"] == "error"
                await _keep_alive(peer, 3)  # A cooldown rejection sends no placement.
                clock.time.return_value = 100.801
                assert (await client.interact_radar("front"))["status"] == "success"
                assert await _read_placement(peer) == (*front["coords"], front["face"])

            updates = {
                "auto_relog": {"enabled": True, "delay": 7.5, "retries": 2, "ignore_kick": False},
                "anti_afk": {"enabled": True, "delay": 15.0, "command": "/list"},
                "block_keeper": {"enabled": True, "interval_seconds": 12, "x": 56, "direction": 4},
            }
            config = client.afk.update_config(updates)
            for section, fields in updates.items():
                assert {key: config[section][key] for key in fields} == fields
            assert client.afk.get_config() == config
            assert client.in_game_status == "online"
            assert events[-1]["type"] == "afk"
            assert events[-1]["data"]["config"] == config
            assert (client.auto_restart, client.restart_delay, client.max_retries, client.ignore_kick) == (
                True, 7.5, 2, False
            )

    asyncio.run(exercise())


def test_zero_disconnect_hot_switch_afk_to_gtnh_and_back():
    async def exercise():
        async with _local_client() as (client, accepted, connections):
            client.quests = QuestManager(client)
            client.vending = VendingManager(client)
            statuses = []

            def collect_status(event):
                if event.get("type") == "status":
                    statuses.append(event["data"]["in_game"])

            client.subscribe(collect_status)
            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)

            requests = {
                BQ_NET_CHAN: "betterquesting:main_sync",
                VM_NET_CHAN: "vendingmachine:bulk_sync",
            }
            for channel, message_id in requests.items():
                await _send_mod_packet(peer, channel, message_id, reset=NbtByte(1), respond=NbtByte(1))
            await _keep_alive(peer, 1)  # Neither mod channel may reply before the keep-alive.
            assert client.in_game_status == "online"
            assert client.mode == "afk"
            assert client.dimension == 0
            assert client.quests.synced is False
            assert client.vending.db_synced is False
            statuses.clear()

            result = await asyncio.wait_for(client.set_mode("gtnh_interactive"), IO_TIMEOUT)
            assert result["ok"] is True
            assert result["changed"] is True
            assert result["hot_switched"] is True
            assert client.mode == "gtnh_interactive"
            assert {await _read_sync_request(peer) for _ in requests} == set(requests.items())

            await _send_mod_packet(
                peer, BQ_NET_CHAN, "betterquesting:quest_sync",
                data=_record_list("questID", 2, config=NbtCompound()),
            )
            await _send_mod_packet(
                peer, BQ_NET_CHAN, "betterquesting:chapter_sync",
                data=_record_list("questLineID", 3, config=NbtCompound(quests=_record_list("questID", 2))),
            )
            await _send_mod_packet(
                peer, VM_NET_CHAN, "vendingmachine:tradedb_sync",
                data=NbtCompound(tradeGroups=_record_list("tradeGroupID", 4)),
            )
            await _keep_alive(peer, 2)
            assert client.quests.synced is True
            assert len(client.quests.quests) == 1
            assert len(client.quests.chapters) == 1
            assert client.vending.db_synced is True
            assert len(client.vending.trade_groups) == 1
            assert client.quests.summary()["sync_progress"]["active"] is False

            result = await asyncio.wait_for(client.set_mode("afk"), IO_TIMEOUT)
            assert result["ok"] is True
            assert result["hot_switched"] is True
            assert client.mode == "afk"
            await _keep_alive(peer, 3)
            assert client.in_game_status == "online"
            assert statuses and set(statuses) == {"online"}
            assert connections == [peer]
            assert not client.quests.quests
            assert not client.quests.chapters
            assert not client.vending.trade_groups

    asyncio.run(exercise())


def test_auto_relog_respects_ignore_kick_false_and_max_retries():
    async def exercise():
        async with _local_client(
            auto_restart=True, restart_delay=0.0, ignore_kick=False
        ) as (client, accepted, connections):
            await client.start()
            runner = client._runner_task
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)
            await _send_chat_component(peer, PLAY_S2C_DISCONNECT, "You were kicked")
            await asyncio.wait_for(asyncio.shield(runner), IO_TIMEOUT)
            assert connections == [peer]
            assert client.in_game_status == "offline"
            assert any(entry["text"] == "Disconnected: You were kicked" for entry in client.ring_buffer.get_all())

        async with _local_client(
            auto_restart=True, restart_delay=0.0, ignore_kick=True, max_retries=1
        ) as (client, accepted, connections):
            await client.start()
            runner = client._runner_task
            for _ in range(2):
                peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
                await _close_peer(peer)  # Drop the socket before login completes.
            await asyncio.wait_for(asyncio.shield(runner), IO_TIMEOUT)
            assert len(connections) == 2
            assert client.get_status()["state"] == "stopped"
            assert client.in_game_status == "offline"

    asyncio.run(exercise())


def test_chat_preserves_mc_color_codes_in_raw_and_redacts_secrets():
    async def exercise():
        password = "test-password"
        token = "test-access-token"
        auth = AuthSession(PLAYER, PLAYER_UUID, token, "", "offline")
        async with _local_client(password=password) as (client, accepted, _):
            with patch("mcc_web.gtnh.client.authenticate_from_config", return_value=auth):
                await client.start()
                peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
                await _login_and_join(peer)
            formatted = "\u00a7aHello \u00a76GTNH"
            await _send_chat_component(peer, PLAY_S2C_CHAT, formatted)
            await _send_chat_component(peer, PLAY_S2C_CHAT, f"\u00a7cSecrets: {password} {token}")
            await _send_chat_component(peer, PLAY_S2C_CHAT, "Split: \u00a7ctest-\u00a7dpassword")
            await _keep_alive(peer, 1)

            history = client.ring_buffer.get_all()
            entries = {entry["text"]: entry for entry in history}
            assert entries["Hello GTNH"]["raw"] == formatted
            assert entries["Secrets: [redacted] [redacted]"]["raw"] == "\u00a7cSecrets: [redacted] [redacted]"
            assert "raw" not in entries["Split: [redacted]"]
            serialized = json.dumps(history)
            assert password not in serialized
            assert token not in serialized

    asyncio.run(exercise())


def test_auth_error_halts_auto_relog_without_infinite_retry():
    from mcc_web.gtnh.auth import AuthError

    async def exercise():
        calls = 0

        async def fail_auth(**kwargs):
            nonlocal calls
            calls += 1
            raise AuthError("Microsoft device code failed (HTTP 400): bad client")

        async with _local_client(auto_restart=True, restart_delay=0.01) as (client, _, _):
            with patch("mcc_web.gtnh.client.authenticate_from_config", side_effect=fail_auth):
                await client.start()
                runner = client._runner_task
                assert runner is not None
                await asyncio.wait_for(asyncio.shield(runner), IO_TIMEOUT)

            assert calls == 1
            status = client.get_status()
            assert status["state"] == "stopped"
            assert status["in_game"] == "offline"
            assert status["desired_online"] is False
            assert status["pending_auth"] == {
                "type": "auth_error",
                "message": "Microsoft device code failed (HTTP 400): bad client",
            }

    asyncio.run(exercise())


def test_retryable_auth_error_allows_auto_relog():
    from mcc_web.gtnh.auth import AuthError

    async def exercise():
        calls = 0

        async def fail_then_stop(**kwargs):
            nonlocal calls
            calls += 1
            raise AuthError("Yggdrasil authentication request failed (network/timeout).", retryable=True)

        async with _local_client(auto_restart=True, restart_delay=0.01, max_retries=1) as (client, _, _):
            with patch("mcc_web.gtnh.client.authenticate_from_config", side_effect=fail_then_stop):
                await client.start()
                runner = client._runner_task
                assert runner is not None
                await asyncio.wait_for(asyncio.shield(runner), IO_TIMEOUT)

            assert calls == 2
            assert client.get_status()["pending_auth"] is None

    asyncio.run(exercise())


def test_malformed_inventory_packet_does_not_drop_connection(tmp_path):
    from mcc_web.gtnh.nbt import write_gzip_nbt
    from mcc_web.gtnh.protocol import PLAY_S2C_WINDOW_ITEMS, ItemStack, write_item_stack

    async def exercise():
        async with _local_client(cwd=str(tmp_path)) as (client, accepted, _):
            await client.start()
            peer = await asyncio.wait_for(accepted.get(), IO_TIMEOUT)
            await _login_and_join(peer)

            # Build 0x30 WINDOW_ITEMS: slot 0 valid item, slot 1 truncated gzip NBT
            w = BufferWriter()
            w.write_ubyte(0)
            w.write_short(2)
            write_item_stack(w, ItemStack(item_id=1, count=5, damage=0))
            gz = write_gzip_nbt(NbtCompound(display=NbtCompound(Name=NbtString("Broken"))))
            truncated = gz[: max(1, len(gz) // 2)]
            w.write_short(2)
            w.write_byte(1)
            w.write_short(0)
            w.write_short(len(truncated))
            w.write_bytes(truncated)

            await peer.write_packet(PLAY_S2C_WINDOW_ITEMS, w.getvalue())
            await _keep_alive(peer, 77)

            assert client.in_game_status == "online"
            slot0 = client.inventory.player_slots[0]
            assert slot0 is not None and slot0.item_id == 1 and slot0.count == 5
            assert any("Skipped malformed packet 0x30" in e["text"] for e in client.ring_buffer.get_all())
            dumped = list((tmp_path / "debug_packets").glob("pkt_30_*.bin"))
            assert len(dumped) == 1
            assert dumped[0].read_bytes() == w.getvalue()

    asyncio.run(exercise())


def test_rate_limit_disconnect_applies_reconnect_cooldown():
    async def exercise():
        async with _local_client(auto_restart=True, restart_delay=0.01, max_retries=1) as (client, _, _):
            client._maybe_set_cooldown("您的登录过于频繁，请稍后重试。")
            assert client._reconnect_cooldown == 20.0
            client._maybe_set_cooldown("Normal kick")
            # Does not shrink or reset unrelated reasons unless cleared by _run_loop
            client._reconnect_cooldown = None
            client._maybe_set_cooldown("Too many connection attempts, throttle active")
            assert client._reconnect_cooldown == 20.0

    asyncio.run(exercise())
