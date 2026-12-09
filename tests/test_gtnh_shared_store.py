import asyncio
import sys
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest

from mcc_web.gtnh.auth import AuthError
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.nbt import (
    QUEST_SYNC_ID,
    TAG_Compound,
    NbtByte,
    NbtCompound,
    NbtInt,
    NbtList,
    NbtLong,
    NbtString,
    PacketAssembly,
    write_nbt_to_buffer,
    write_uuid_pair,
)
from mcc_web.gtnh.protocol import BufferWriter, ItemStack
from mcc_web.gtnh.quests import QuestManager
from mcc_web.gtnh.shared_store import SharedServerStore, make_server_key
from mcc_web.gtnh.vending import VM_NET_CHAN, VendingManager
from mcc_web.instances import MultiInstanceManager


BQ = "BQ_NET_CHAN"
QUEST = UUID(int=1)
CHAPTER = UUID(int=2)
TRADE_GROUP = UUID(int=3)


def _attach_managers(client):
    client.quests = QuestManager(client)
    client.vending = VendingManager(client)
    client.send_custom_payload = AsyncMock()
    return client


def _bot(store, player=100, *, host="x03", port=25565, mode="gtnh_interactive"):
    client = _attach_managers(GtnhClient(
        server_host=host, server_port=port, mode=mode, shared_store=store, auto_restart=False,
    ))
    client.player_uuid = UUID(int=player).hex
    return client


def _records(*items):
    return NbtList(TAG_Compound, list(items))


def _entry(key, value, **fields):
    entry = NbtCompound(fields)
    write_uuid_pair(entry, key, value)
    return entry


async def _receive(client, channel, message_id, **fields):
    for chunk in PacketAssembly.split_packet(NbtCompound(fields, ID=NbtString(message_id))):
        writer = BufferWriter()
        writer.write_ubyte(0)
        write_nbt_to_buffer(writer, chunk)
        await client._dispatch_channel(channel, writer.getvalue())


async def _registry(client, registry, *, item_id=700):
    writer = BufferWriter()
    writer.write_byte(3)
    writer.write_varint(1)
    name = ("\x02" + registry).encode()
    writer.write_varint(len(name))
    writer.write_bytes(name)
    writer.write_varint(item_id)
    assert await client._handle_fml_handshake(writer.getvalue(), "WAITINGSERVERCOMPLETE") == "PENDINGCOMPLETE"


async def _static_sync(client, *, name="first", version=7, quest=QUEST, chapter=CHAPTER, group=TRADE_GROUP):
    await _registry(client, f"test:{name}")
    chapter_entry = _entry("questLineID", chapter, config=NbtCompound(
        properties=NbtCompound(name=NbtString(name)),
        quests=_records(_entry("questID", quest, x=NbtInt(14), y=NbtInt(22))),
    ))
    await _receive(client, BQ, "betterquesting:chapter_sync", data=_records(chapter_entry))
    items = _records(NbtCompound(id=NbtInt(700)), NbtCompound(id=NbtString("test:other")))
    choice = NbtCompound(rewardID=NbtString("bq_standard:choice"), choices=items)
    config = NbtCompound(properties=NbtCompound(name=NbtString(name)), rewards=_records(choice))
    await _receive(client, BQ, QUEST_SYNC_ID, data=_records(_entry("questID", quest, config=config)))
    trade = NbtCompound(toItems=_records(NbtCompound(id=NbtInt(700), tag=NbtCompound(test=NbtInt(1)))))
    group_entry = _entry("tradeGroupID", group, category=NbtString(name), trades=_records(trade))
    await _receive(client, VM_NET_CHAN, "vendingmachine:tradedb_sync",
                   data=NbtCompound(tradeGroups=_records(group_entry), version=NbtInt(version)))


async def _personal_sync(client, *, claimed=True, cooldown=30):
    completed = NbtCompound(uuid=NbtString(client.player_uuid), claimed=NbtByte(claimed))
    progress = NbtCompound(completed=_records(completed))
    await _receive(client, BQ, QUEST_SYNC_ID, data=_records(_entry("questID", QUEST, progress=progress)))
    trade = _entry("tradeGroupID", TRADE_GROUP, cooldown=NbtLong(cooldown), enabled=NbtByte(1))
    await _receive(client, VM_NET_CHAN, "vendingmachine:availabletrade_sync", trades=_records(trade))


async def _choose(client):
    selection = _entry("questID", QUEST, rewardID=NbtInt(0), selection=NbtInt(1))
    await _receive(client, BQ, "bq_standard:choice_reward", **selection)


def _assert_bound(client, bucket):
    assert client._shared_data is bucket
    assert client.quests.quests is client.quests.quest_configs is bucket.quest_configs
    assert client.quests.chapters is bucket.chapters
    assert client.quests.chapter_order is bucket.chapter_order
    assert client.vending.trade_groups is bucket.trade_groups
    assert client.inventory.item_registry is bucket.item_registry


def _assert_cleared(bucket):
    assert not bucket.item_registry and not bucket.quest_configs
    assert not bucket.chapters and not bucket.chapter_order and not bucket.trade_groups
    assert bucket.trade_db_version is None and not bucket._owners


def test_same_server_reuses_static_data_and_keeps_each_bots_state_private():
    async def exercise():
        store = SharedServerStore()
        first = _bot(store)
        await _static_sync(first)
        await _personal_sync(first)
        await _choose(first)
        first.inventory.on_set_slot(0, 9, ItemStack(item_id=700, count=2, damage=0))
        first.vending.wallet_coins["smith"] = 45

        second = _bot(store, 101, host=" X03 ")
        bucket = first._shared_data
        _assert_bound(first, bucket)
        _assert_bound(second, bucket)
        assert first.acquire_shared_data() is bucket
        assert store.stats() == {"servers": 1, "buckets": {"x03:25565": {
            "owners": 2, "items": 1, "quests": 1, "chapters": 1, "trade_groups": 1,
        }}}
        assert make_server_key(" X03 ", 25565) == ("x03", 25565)
        assert bucket.item_registry[700] is sys.intern("".join(("test:", "first")))
        assert second.vending._db_version == first.vending._db_version == 7
        assert not second.quests.synced and not second.vending.db_synced

        assert first.quests.progress is not second.quests.progress
        assert first.quests.selected_choices is not second.quests.selected_choices
        assert first.vending.available_trades is not second.vending.available_trades
        assert first.vending.wallet_coins is not second.vending.wallet_coins
        assert first.inventory.player_slots is not second.inventory.player_slots
        assert not second.quests.progress and not second.quests.selected_choices
        assert not second.vending.available_trades and not any(second.vending.wallet_coins.values())
        assert second.inventory.player_slots[9] is None
        assert not second.quests.snapshot()["quests"][0]["completed"]

        await _personal_sync(second, claimed=False, cooldown=-1)
        details_a = first.quests.snapshot()["quests"][0]
        details_b = second.quests.snapshot()["quests"][0]
        assert details_a["claimed"] and details_a["rewards"][0]["selection"] == 1
        assert details_b["completed"] and not details_b["claimed"] and details_b["can_claim"]
        assert details_b["rewards"][0]["selection"] is None
        assert first.vending.snapshot()["trades"][0]["live"]["cooldown"] == 30
        view = second.vending.snapshot()["trades"][0]
        assert view["live"]["cooldown"] == -1
        view["to_items"][0]["tag"]["test"] = 2
        assert first.vending.snapshot()["trades"][0]["to_items"][0]["tag"]["test"] == 1

        assert await second._handle_fml_handshake(b"\xfe", "DONE") == "HELLO"
        _assert_bound(second, bucket)
        assert bucket.item_registry[700] == "test:first"
        await _registry(second, "test:torch", item_id=701)
        assert first.inventory.item_registry == {700: "test:first", 701: "test:torch"}

    asyncio.run(exercise())


@pytest.mark.parametrize(("host", "port"), [("x04", 25565), ("x03", 25566)])
def test_host_and_port_isolate_static_data(host, port):
    async def exercise():
        store = SharedServerStore()
        first, second = _bot(store), _bot(store, host=host, port=port)
        await _static_sync(first)
        await _static_sync(second, name="second", version=8)
        assert store.stats()["servers"] == 2
        first_data, second_data = first._shared_data, second._shared_data
        assert first_data is not second_data
        for field in ("quest_configs", "chapters", "chapter_order", "trade_groups", "item_registry"):
            assert getattr(first_data, field) is not getattr(second_data, field)
        for bucket, name in ((first_data, "first"), (second_data, "second")):
            assert bucket.quest_configs[str(QUEST)].name == bucket.chapters[str(CHAPTER)].name == name
            assert bucket.trade_groups[str(TRADE_GROUP)]["category"] == name
            assert bucket.item_registry[700] == f"test:{name}"
        assert first.vending._db_version == 7 and second.vending._db_version == 8
        await first.stop()
        _assert_cleared(first_data)
        assert store.active_owner_count(host, port) == 1
        assert second_data.quest_configs and second_data.item_registry

    asyncio.run(exercise())


@pytest.mark.parametrize("first_exit", ["disconnect", "afk", "quests", "vending"])
def test_owner_release_keeps_static_data_until_last_bot(first_exit, monkeypatch):
    reclaim = Mock()
    monkeypatch.setattr("mcc_web.gtnh.shared_store.reclaim_memory", reclaim)

    async def exercise():
        store = SharedServerStore()
        first, second = _bot(store), _bot(store, 101)
        await _static_sync(first)
        for bot in (first, second):
            await _personal_sync(bot)
            await _choose(bot)
            bot.vending.wallet_coins["smith"] = 45
        bucket = first._shared_data
        saved_stats = store.stats()["buckets"]["x03:25565"]

        if first_exit == "disconnect":
            await first.stop()
        elif first_exit == "afk":
            await first.set_mode("afk")
        else:
            getattr(first, first_exit).set_enabled(False)
        assert first._shared_data is None
        assert first.inventory.item_registry is not bucket.item_registry
        assert not store.release("x03", 25565, first)  # repeated release cannot evict the survivor
        if first_exit != "vending":
            assert not first.quests.progress and not first.quests.selected_choices and not first.quests.synced
        if first_exit != "quests":
            assert not first.vending.available_trades and not any(first.vending.wallet_coins.values())
            assert not first.vending.db_synced and not first.vending.session_open

        _assert_bound(second, bucket)
        assert store.stats()["buckets"]["x03:25565"] == {**saved_stats, "owners": 1}
        assert second.quests.snapshot()["quests"][0]["claimed"]
        assert second.vending.wallet_coins["smith"] == 45
        assert second.vending._db_version == 7
        reclaim.assert_not_called()

        if first_exit == "disconnect":
            await second.set_mode("afk")
        else:
            await second.stop()
        assert store.stats() == {"servers": 0, "buckets": {}}
        _assert_cleared(bucket)
        reclaim.assert_called_once_with()

    asyncio.run(exercise())


def test_sync_resets_preserve_shared_data_until_full_static_replacements():
    async def exercise():
        store = SharedServerStore()
        first, second = _bot(store), _bot(store, 101)
        await _static_sync(first)
        await _personal_sync(second)
        await _choose(second)
        await _personal_sync(first)
        await _choose(first)
        bucket = first._shared_data

        await _receive(first, BQ, "betterquesting:main_sync", reset=NbtByte(1))
        await _receive(first, VM_NET_CHAN, "vendingmachine:bulk_sync", reset=NbtByte(1))
        assert not first.quests.synced and not first.quests.progress and not first.quests.selected_choices
        assert not first.vending.db_synced and not first.vending.available_trades
        assert second.quests.snapshot()["quests"][0]["claimed"]
        assert second.quests.snapshot()["chapters"][0]["entries"][0]["x"] == 14
        assert second.vending.snapshot()["trades"][0]["live"]["cooldown"] == 30
        assert second.vending._db_version == 7
        assert store.active_owner_count("x03", 25565) == 2

        await _receive(first, BQ, QUEST_SYNC_ID, data=_records())
        await _personal_sync(first)
        await _choose(first)
        assert set(bucket.quest_configs) == {str(QUEST)}
        assert str(QUEST) in first.quests.progress and first.quests.selected_choices

        quest, chapter, group = (UUID(int=value) for value in (11, 12, 13))
        await _static_sync(first, name="replacement", version=8, quest=quest, chapter=chapter, group=group)
        _assert_bound(second, bucket)
        assert set(second.quests.quest_configs) == {str(quest)}
        assert set(second.quests.chapters) == {str(chapter)}
        assert second.quests.chapter_order == [str(chapter)]
        assert set(second.vending.trade_groups) == {str(group)}
        assert second.vending._db_version == 8
        assert not first.quests.progress and not first.quests.selected_choices
        assert str(QUEST) in second.quests.progress and second.quests.selected_choices

    asyncio.run(exercise())


def test_online_hot_switch_preserves_forge_lookup_and_rejoins_store():
    async def exercise():
        store = SharedServerStore()
        client = _bot(store, mode="afk")
        assert client._shared_data is None and store.stats()["servers"] == 0
        client.in_game_status, client._in_play = "online", True
        await _registry(client, "test:torch")
        await client.set_mode("gtnh_interactive")
        bucket = client._shared_data
        _assert_bound(client, bucket)
        assert bucket.item_registry == {700: "test:torch"}
        assert store.active_owner_count("x03", 25565) == 1

        result = await client.set_mode("afk")
        assert result["hot_switched"] and not client.quests.enabled and not client.vending.enabled
        assert store.stats()["servers"] == 0
        _assert_cleared(bucket)
        assert client.inventory.item_registry == {700: "test:torch"}
        await client.set_mode("gtnh_interactive")
        assert client._shared_data is not bucket
        _assert_bound(client, client._shared_data)
        assert client.inventory.item_registry == {700: "test:torch"}
        await client.stop()
        assert store.stats()["servers"] == 0

    asyncio.run(exercise())


def test_connection_attempt_reacquires_after_disconnect(monkeypatch):
    async def exercise():
        store = SharedServerStore()
        first, second = _bot(store), _bot(store, 101)
        await _static_sync(second)
        await first.stop()
        seen = []

        async def authenticate(**_kwargs):
            seen.append(first._shared_data)
            raise AuthError("test connection failure")

        monkeypatch.setattr("mcc_web.gtnh.client.authenticate_from_config", authenticate)
        await first.start()
        await first._runner_task
        assert len(seen) == 1 and seen[0] is second._shared_data
        assert first._shared_data is None and not first.quests.progress
        assert second.quests.quest_configs and second.inventory.item_registry
        assert store.active_owner_count("x03", 25565) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("default_kind", ["built", "supplied", "supplied_with_store"])
def test_instance_manager_uses_one_store_and_clears_all_servers(tmp_path, default_kind):
    async def exercise():
        supplied_store = SharedServerStore() if default_kind == "supplied_with_store" else None
        supplied = None if default_kind == "built" else _bot(supplied_store)
        if supplied is not None:
            await _static_sync(supplied)
            await _personal_sync(supplied)
        manager = MultiInstanceManager(base_dir=str(tmp_path), default_server="x03", default_proc_mgr=supplied)
        try:
            default = manager.get_instance("default")
            if supplied is None:
                default.send_custom_payload = AsyncMock()
                await default.set_mode("gtnh_interactive")
                await _static_sync(default)
            else:
                assert default is supplied and default.quests.progress
            if supplied_store is not None:
                assert manager.shared_store is supplied_store

            manager.create_instance("same", "Second", server_host="X03", mode="gtnh_interactive", account_type="offline")
            manager.create_instance("other", "Third", server_host="x04", mode="gtnh_interactive", account_type="offline")
            same, other = manager.get_instance("same"), manager.get_instance("other")
            other.send_custom_payload = AsyncMock()
            await _static_sync(other, name="second")
            first_bucket, other_bucket = default._shared_data, other._shared_data
            assert default.shared_store is same.shared_store is other.shared_store is manager.shared_store
            _assert_bound(same, first_bucket)
            assert same.quests.quest_configs and same.vending.trade_groups and same.inventory.item_registry
            assert not same.quests.progress and manager.shared_store.stats()["servers"] == 2
        finally:
            manager.close()
        assert manager.shared_store.stats() == {"servers": 0, "buckets": {}}
        _assert_cleared(first_bucket)
        _assert_cleared(other_bucket)

    asyncio.run(exercise())


def test_failed_instance_creation_releases_shared_owner(tmp_path, monkeypatch):
    manager = MultiInstanceManager(base_dir=str(tmp_path))
    try:
        monkeypatch.setattr(manager, "_save_meta", Mock(side_effect=OSError("test save failure")))
        with pytest.raises(OSError, match="test save failure"):
            manager.create_instance("failed", "Failed", mode="gtnh_interactive", account_type="offline")
        assert manager.get_instance("failed") is None
        assert manager.shared_store.stats()["servers"] == 0
    finally:
        manager.close()
