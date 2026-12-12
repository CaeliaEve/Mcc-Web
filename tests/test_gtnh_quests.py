"""Integration tests for BetterQuesting QuestManager over local Mock 1.7.10 Forge TCP server."""

from __future__ import annotations

import asyncio
import gzip
import sqlite3
import uuid
import zlib
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from mcc_web.gtnh.catalog import ItemCatalog
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.nbt import (
    NbtByte,
    NbtByteArray,
    NbtCompound,
    NbtInt,
    NbtList,
    NbtLong,
    NbtString,
    PacketAssembler,
    PacketAssembly,
    TAG_Compound,
    TAG_String,
    read_nbt_from_buffer,
    read_uuid_pair,
    write_nbt,
    write_nbt_to_buffer,
    write_uuid_pair,
)
from mcc_web.gtnh.protocol import (
    HANDSHAKE_C2S_HANDSHAKE,
    LOGIN_C2S_START,
    LOGIN_S2C_SUCCESS,
    PLAY_C2S_CUSTOM_PAYLOAD,
    PLAY_S2C_CUSTOM_PAYLOAD,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_WINDOW_ITEMS,
    BufferReader,
    BufferWriter,
    ItemStack,
    PacketStream,
    write_item_stack,
)
from mcc_web.gtnh.quests import QuestManager


def _quest_entry(quest_id, **fields):
    entry = NbtCompound(fields)
    write_uuid_pair(entry, "questID", quest_id)
    return entry


def _item_rewards(item):
    return NbtList(TAG_Compound, [NbtCompound(
        rewardID=NbtString("bq_standard:item"),
        rewards=NbtList(TAG_Compound, [item]),
    )])


def _sync_entries(quests, *entries, merge=False, reset=False):
    quests._sync_quests(NbtCompound(
        data=NbtList(TAG_Compound, list(entries)), merge=NbtByte(merge), resetCompletion=NbtByte(reset),
    ))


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


async def _send_bq(stream: PacketStream, handler_id: str, payload: NbtCompound) -> None:
    root = NbtCompound(payload)
    root["ID"] = NbtString(handler_id)
    for chunk in PacketAssembly.split_packet(root):
        bw = BufferWriter()
        bw.write_ubyte(0)
        write_nbt_to_buffer(bw, chunk)
        await stream.write_packet(PLAY_S2C_CUSTOM_PAYLOAD, _encode_s3f("BQ_NET_CHAN", bw.getvalue()))


def _build_window_items(window_id: int, items: list[ItemStack | None]) -> bytes:
    w = BufferWriter()
    w.write_ubyte(window_id)
    w.write_short(len(items))
    for item in items:
        write_item_stack(w, item)
    return w.getvalue()


def test_betterquesting_sync_choice_antioverflow_and_claim_all():
    async def _run() -> None:
        player_uuid = uuid.UUID("11111111-2222-3333-4444-555555555555")
        ch_uuid = uuid.UUID("aaaaaaaa-1111-2222-3333-444444444444")
        q1_uuid = uuid.UUID("00000001-0000-0000-0000-000000000001")
        q2_uuid = uuid.UUID("00000002-0000-0000-0000-000000000002")
        q3_uuid = uuid.UUID("00000003-0000-0000-0000-000000000003")

        received_bq: list[NbtCompound] = []
        server_assembler = PacketAssembler()

        # Fill 35 of 36 player storage slots -> only 1 free slot left!
        inv_slots: list[ItemStack | None] = [None] * 45
        for idx in range(9, 44):
            inv_slots[idx] = ItemStack(1, 64, 0)

        def make_item_nbt(reg: str, count: int = 1) -> NbtCompound:
            return NbtCompound(id=NbtString(reg), Count=NbtInt(count), Damage=NbtInt(0))

        def build_quest_sync() -> NbtCompound:
            # q1: completed & unclaimed, 2 item stacks (needs 2 slots -> triggers anti-overflow with 1 free slot!)
            q1 = NbtCompound(
                config=NbtCompound(
                    properties=NbtCompound(
                        betterquesting=NbtCompound(name=NbtString("蒸汽时代起步"), desc=NbtString("制造青铜高炉"))
                    ),
                    tasks=NbtList(TAG_Compound, [NbtCompound(index=NbtInt(0), taskID=NbtString("bq_standard:retrieval"))]),
                    rewards=NbtList(
                        TAG_Compound,
                        [
                            NbtCompound(
                                index=NbtInt(0),
                                rewardID=NbtString("bq_standard:item"),
                                rewards=NbtList(
                                    TAG_Compound,
                                    [make_item_nbt("minecraft:iron_ingot", 64), make_item_nbt("dreamcraft:CoinTechnician", 10)],
                                ),
                            )
                        ],
                    ),
                ),
                progress=NbtCompound(
                    completed=NbtList(
                        TAG_Compound,
                        [NbtCompound(uuid=NbtString(str(player_uuid)), claimed=NbtByte(0), timestamp=NbtLong(1000))],
                    )
                ),
            )
            write_uuid_pair(q1, "questID", q1_uuid)

            # q2: completed & unclaimed, choice reward (lootbag vs ingots, needs 1 slot)
            q2 = NbtCompound(
                config=NbtCompound(
                    properties=NbtCompound(
                        betterquesting=NbtCompound(name=NbtString("战利品袋选择"), desc=NbtString("选择奖励"))
                    ),
                    tasks=NbtList(TAG_Compound, [NbtCompound(index=NbtInt(0), taskID=NbtString("bq_standard:checkbox"))]),
                    rewards=NbtList(
                        TAG_Compound,
                        [
                            NbtCompound(
                                index=NbtInt(0),
                                rewardID=NbtString("bq_standard:choice"),
                                choices=NbtList(
                                    TAG_Compound,
                                    [make_item_nbt("minecraft:coal", 8), make_item_nbt("enhancedlootbags:lootbag", 1)],
                                ),
                            )
                        ],
                    ),
                ),
                progress=NbtCompound(
                    completed=NbtList(
                        TAG_Compound,
                        [NbtCompound(uuid=NbtString(str(player_uuid)), claimed=NbtByte(0), timestamp=NbtLong(1001))],
                    )
                ),
            )
            write_uuid_pair(q2, "questID", q2_uuid)

            # q3: incomplete quest (eligible for detect)
            q3 = NbtCompound(
                config=NbtCompound(
                    properties=NbtCompound(
                        betterquesting=NbtCompound(name=NbtString("待检测任务"), desc=NbtString("检测背包物品"))
                    ),
                    tasks=NbtList(TAG_Compound, [NbtCompound(index=NbtInt(0), taskID=NbtString("bq_standard:retrieval"))]),
                    rewards=NbtList(TAG_Compound, []),
                ),
                progress=NbtCompound(completed=NbtList(TAG_Compound, [])),
            )
            write_uuid_pair(q3, "questID", q3_uuid)

            return NbtCompound(
                merge=NbtByte(0),
                resetCompletion=NbtByte(0),
                data=NbtList(TAG_Compound, [q1, q2, q3]),
            )

        def build_chapter_sync() -> NbtCompound:
            q_refs = []
            for qid in (q1_uuid, q2_uuid, q3_uuid):
                ref = NbtCompound()
                write_uuid_pair(ref, "questID", qid)
                q_refs.append(ref)
            ch_entry = NbtCompound(
                config=NbtCompound(
                    properties=NbtCompound(
                        betterquesting=NbtCompound(name=NbtString("Tier 0 - 石器与蒸汽"), desc=NbtString("起步章节"))
                    ),
                    quests=NbtList(TAG_Compound, q_refs),
                )
            )
            write_uuid_pair(ch_entry, "questLineID", ch_uuid)
            order_entry = NbtCompound()
            write_uuid_pair(order_entry, "questLineID", ch_uuid)
            return NbtCompound(
                merge=NbtByte(0),
                data=NbtList(TAG_Compound, [ch_entry]),
                order=NbtList(TAG_Compound, [order_entry]),
            )

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            stream = PacketStream(reader, writer)
            try:
                pid, hs = await stream.read_packet()
                assert pid == HANDSHAKE_C2S_HANDSHAKE
                pid, login_p = await stream.read_packet()
                assert pid == LOGIN_C2S_START
                username = BufferReader(login_p).read_string(16)

                ls = BufferWriter()
                ls.write_string(str(player_uuid), 36)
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
                await stream.write_packet(PLAY_S2C_WINDOW_ITEMS, _build_window_items(0, inv_slots))

                # Kick off BQ main_sync handshake!
                await _send_bq(
                    stream,
                    "betterquesting:main_sync",
                    NbtCompound(reset=NbtByte(1), respond=NbtByte(1)),
                )

                while True:
                    pid, payload = await stream.read_packet()
                    if pid == PLAY_C2S_CUSTOM_PAYLOAD:
                        ch, data = _decode_c17(payload)
                        if ch == "BQ_NET_CHAN" and data and data[0] == 0:
                            chunk = read_nbt_from_buffer(BufferReader(data[1:]))
                            if chunk is not None:
                                full = server_assembler.assemble(chunk)
                                if full is not None:
                                    received_bq.append(full)
                                    if full.get_str("ID") == "betterquesting:main_sync":
                                        await _send_bq(stream, "betterquesting:chapter_sync", build_chapter_sync())
                                        await _send_bq(stream, "betterquesting:quest_sync", build_quest_sync())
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
            login="QuestBot",
            auto_restart=False,
            query_mod_list=False,
        )
        quests = QuestManager(client)

        async with server:
            await client.start()
            for _ in range(100):
                if quests.synced and len(quests.quests) == 3:
                    break
                await asyncio.sleep(0.02)

            assert quests.synced is True
            snap = quests.snapshot()
            assert snap["free_slots"] == 1
            assert snap["total_quests"] == 3
            assert snap["claimable_count"] == 2
            assert snap["chapters"][0]["name"] == "Tier 0 - 石器与蒸汽"
            assert snap["chapters"][0]["claimable_count"] == 2

            # Anti-overflow blocks q1 (needs 2 slots, only 1 free)
            res_block = await quests.claim_quest(str(q1_uuid))
            assert res_block["ok"] is False
            assert res_block["code"] == "inventory_full"
            assert res_block["needed_slots"] == 2
            assert res_block["free_slots"] == 1

            # Explicit force=True overrides anti-overflow
            res_force = await quests.claim_quest(str(q1_uuid), force=True)
            assert res_force["ok"] is True

            # Choice reward requires selection unless force_choice=True
            res_need_choice = await quests.claim_quest(str(q2_uuid))
            assert res_need_choice["ok"] is False
            assert res_need_choice["code"] == "choice_required"

            # Select lootbag (index 1) and claim q2 (needs 1 slot, 1 free -> OK!)
            sel = await quests.select_choice(str(q2_uuid), 0, 1)
            assert sel["ok"] is True
            res_q2 = await quests.claim_quest(str(q2_uuid))
            assert res_q2["ok"] is True

            # Claim-all with force_choice=True (action=2) and force=True
            res_all = await quests.claim_all(force=True, force_choice=True, chapter_id=str(ch_uuid))
            assert res_all["ok"] is True
            assert set(res_all["claimed_ids"]) == {str(q1_uuid), str(q2_uuid)}

            # Detect incomplete quests (q3)
            res_det = await quests.detect_quests()
            assert res_det["ok"] is True
            assert res_det["detected_ids"] == [str(q3_uuid)]

            for _ in range(50):
                if len(received_bq) >= 6:
                    break
                await asyncio.sleep(0.01)

            ids_sent = [p.get_str("ID") for p in received_bq]
            assert ids_sent[0] == "betterquesting:main_sync"
            assert "bq_standard:choice_reward" in ids_sent
            actions = [p.get_int("action") for p in received_bq if p.get_str("ID") == "betterquesting:quest_action"]
            # action=0 (q1 force), action=0 (q2), action=2 (claim_all), action=1 (detect)
            assert actions == [0, 0, 2, 1]

            choice_pkt = next(p for p in received_bq if p.get_str("ID") == "bq_standard:choice_reward")
            assert read_uuid_pair(choice_pkt, "questID") == q2_uuid
            assert choice_pkt.get_int("rewardID") == 0
            assert choice_pkt.get_int("selection") == 1

            await client.stop()

    asyncio.run(_run())


def test_partial_dirty_quest_sync_with_reset_completion_preserves_other_quests():
    """BetterQuesting EventHandler sends merge=True, resetCompletion=True for dirty quests only."""
    player_uuid = uuid.UUID("11111111-2222-3333-4444-555555555555")
    q1_uuid = uuid.UUID("00000001-0000-0000-0000-000000000001")
    q2_uuid = uuid.UUID("00000002-0000-0000-0000-000000000002")
    q3_uuid = uuid.UUID("00000003-0000-0000-0000-000000000003")

    client = GtnhClient(
        server_host="127.0.0.1",
        server_port=25565,
        account_type="offline",
        login="QuestBot",
        auto_restart=False,
        query_mod_list=False,
    )
    client.player_uuid = str(player_uuid)
    quests = QuestManager(client)

    def make_reward() -> NbtList:
        return NbtList(
            TAG_Compound,
            [
                NbtCompound(
                    index=NbtInt(0),
                    rewardID=NbtString("bq_standard:item"),
                    rewards=NbtList(
                        TAG_Compound,
                        [NbtCompound(id=NbtString("minecraft:iron_ingot"), Count=NbtInt(1), Damage=NbtInt(0))],
                    ),
                )
            ],
        )

    def make_quest(qid: uuid.UUID, name: str, *, completed: bool, claimed: bool = False, repeat_time: int = -1, task_done: bool = False) -> NbtCompound:
        completed_list = (
            [NbtCompound(uuid=NbtString(str(player_uuid)), claimed=NbtByte(int(claimed)), timestamp=NbtLong(1000))]
            if completed
            else []
        )
        task_users = [NbtString(str(player_uuid))] if task_done else []
        entry = NbtCompound(
            config=NbtCompound(
                properties=NbtCompound(
                    betterquesting=NbtCompound(
                        name=NbtString(name),
                        desc=NbtString(""),
                        repeattime=NbtInt(repeat_time),
                    )
                ),
                tasks=NbtList(TAG_Compound, [NbtCompound(index=NbtInt(0), taskID=NbtString("bq_standard:retrieval"))]),
                rewards=make_reward(),
            ),
            progress=NbtCompound(
                completed=NbtList(TAG_Compound, completed_list),
                tasks=NbtList(
                    TAG_Compound,
                    [NbtCompound(index=NbtInt(0), completeUsers=NbtList(8, task_users))],
                ),
            ),
        )
        write_uuid_pair(entry, "questID", qid)
        return entry

    # Initial full bulk sync: q1 claimable, q2 incomplete, q3 repeatable & cooldown-reset (claimed=False, task not done)
    quests._sync_quests(
        NbtCompound(
            merge=NbtByte(0),
            resetCompletion=NbtByte(0),
            data=NbtList(
                TAG_Compound,
                [
                    make_quest(q1_uuid, "已完成待领", completed=True, claimed=False),
                    make_quest(q2_uuid, "正在进行", completed=False),
                    make_quest(q3_uuid, "可重复冷却后", completed=True, claimed=False, repeat_time=600, task_done=False),
                ],
            ),
        )
    )
    assert quests.can_claim(quests.quests[str(q1_uuid)]) is True
    assert quests.can_claim(quests.quests[str(q2_uuid)]) is False
    # Repeatable quest whose tasks were reset after cooldown must NOT be falsely claimable
    assert quests.can_claim(quests.quests[str(q3_uuid)]) is False

    # Server sends a periodic dirty-quest packet (merge=True, resetCompletion=True) containing ONLY q2
    dirty_q2 = NbtCompound(
        progress=NbtCompound(
            completed=NbtList(TAG_Compound, []),
            tasks=NbtList(TAG_Compound, [NbtCompound(index=NbtInt(0), completeUsers=NbtList(8, []))]),
        )
    )
    write_uuid_pair(dirty_q2, "questID", q2_uuid)
    quests._sync_quests(
        NbtCompound(
            merge=NbtByte(1),
            resetCompletion=NbtByte(1),
            data=NbtList(TAG_Compound, [dirty_q2]),
        )
    )

    # q1 MUST still be completed and claimable!
    assert quests.is_completed(quests.quests[str(q1_uuid)]) is True
    assert quests.can_claim(quests.quests[str(q1_uuid)]) is True
    assert quests.snapshot()["claimable_count"] == 1

    # Now q3's repeatable task completes via dirty-quest update -> becomes claimable!
    dirty_q3 = NbtCompound(
        progress=NbtCompound(
            completed=NbtList(
                TAG_Compound,
                [NbtCompound(uuid=NbtString(str(player_uuid)), claimed=NbtByte(0), timestamp=NbtLong(2000))],
            ),
            tasks=NbtList(
                TAG_Compound,
                [NbtCompound(index=NbtInt(0), completeUsers=NbtList(8, [NbtString(str(player_uuid))]))],
            ),
        )
    )
    write_uuid_pair(dirty_q3, "questID", q3_uuid)
    quests._sync_quests(
        NbtCompound(
            merge=NbtByte(1),
            resetCompletion=NbtByte(1),
            data=NbtList(TAG_Compound, [dirty_q3]),
        )
    )
    assert quests.can_claim(quests.quests[str(q3_uuid)]) is True
    assert quests.snapshot()["claimable_count"] == 2

    # When q1 itself is reset in a resetCompletion=True packet, only q1's progress is replaced
    dirty_q1_reset = NbtCompound(progress=NbtCompound(completed=NbtList(TAG_Compound, [])))
    write_uuid_pair(dirty_q1_reset, "questID", q1_uuid)
    quests._sync_quests(
        NbtCompound(
            merge=NbtByte(1),
            resetCompletion=NbtByte(1),
            data=NbtList(TAG_Compound, [dirty_q1_reset]),
        )
    )
    assert quests.is_completed(quests.quests[str(q1_uuid)]) is False
    assert quests.can_claim(quests.quests[str(q3_uuid)]) is True
    assert quests.snapshot()["claimable_count"] == 1


def test_quest_completion_does_not_borrow_another_players_record():
    client = GtnhClient(server_host="127.0.0.1")
    quests = QuestManager(client)
    personal_id, global_id = uuid.UUID(int=1), uuid.UUID(int=2)
    other = NbtCompound(uuid=NbtString("11111111-1111-1111-1111-111111111111"), claimed=NbtByte(1))
    local = NbtCompound(uuid=NbtString("22222222-2222-2222-2222-222222222222"), claimed=NbtByte(0))
    remote_only = NbtCompound(completed=NbtList(TAG_Compound, [other]))
    config = NbtCompound(rewards=_item_rewards(NbtCompound(id=NbtString("minecraft:diamond"))))
    global_config = NbtCompound(config, properties=NbtCompound({"global": NbtByte(1), "globalshare": NbtByte(1)}))
    _sync_entries(quests,
                  _quest_entry(personal_id, config=config, progress=remote_only),
                  _quest_entry(global_id, config=global_config, progress=remote_only))
    quest = quests.quests[str(personal_id)]
    assert quests.is_completed(quest)  # The only record can be used before login identifies the player.

    client.player_uuid = uuid.UUID(local.get_str("uuid")).hex
    assert not quests.is_completed(quest)
    assert not quests.can_claim(quest)

    assert quests.can_claim(quests.quests[str(global_id)])  # The other player's claim does not consume ours.

    _sync_entries(quests, _quest_entry(personal_id, progress=NbtCompound(
        completed=NbtList(TAG_Compound, [local]),
    )), merge=True)
    quest = quests.quests[str(personal_id)]
    assert quests.is_completed(quest)
    assert quests.can_claim(quest)
    _sync_entries(quests, _quest_entry(global_id, progress=NbtCompound(
        completed=NbtList(TAG_Compound, [NbtCompound(local, claimed=NbtByte(1))]),
    )), merge=True)
    assert not quests.can_claim(quests.quests[str(global_id)])


def test_quest_item_without_registry_keeps_numeric_display_id_with_catalog():
    client = GtnhClient(server_host="127.0.0.1", catalog=ItemCatalog())
    quests = QuestManager(client)

    _sync_entries(quests, _quest_entry(uuid.UUID(int=1), config=NbtCompound(
        properties=NbtCompound(icon=NbtCompound(id=NbtInt(4512), Damage=NbtInt(3))),
    )))
    item = quests.snapshot()["quests"][0]["icon"]

    assert (item["item_id"], item["registry"], item["name"], item["meta"]) == (
        4512, "id:4512", "Item #4512", 3,
    )


def test_quest_snapshot_has_layout_icons_prerequisites_and_task_progress():
    client = GtnhClient(server_host="127.0.0.1")
    client.player_uuid = str(uuid.UUID(int=10))
    client.inventory.item_registry[264] = "minecraft:diamond"
    quests = QuestManager(client)
    chapter_id, root_id, and_id, or_id = (uuid.UUID(int=i) for i in range(1, 5))

    def ref(quest_id, **fields):
        entry = NbtCompound(fields)
        write_uuid_pair(entry, "questID", quest_id)
        return entry

    icon = NbtCompound(id=NbtInt(264), Count=NbtInt(3), Damage=NbtInt(2))
    chapter = NbtCompound(config=NbtCompound(
        properties=NbtCompound(betterquesting=NbtCompound(name=NbtString("Getting Started"), icon=icon)),
        quests=NbtList(TAG_Compound, [
            ref(root_id, x=NbtInt(-40), y=NbtInt(12), size=NbtInt(5), sizeX=NbtInt(48)),
            ref(and_id, x=NbtInt(5), y=NbtInt(-25), sizeX=NbtInt(32), sizeY=NbtInt(0)),
            NbtCompound(x=NbtInt(10)),  # Entries without a quest ID are ignored.
            ref(or_id),
        ]),
    ))
    write_uuid_pair(chapter, "questLineID", chapter_id)
    quests._sync_chapters(NbtCompound(data=NbtList(TAG_Compound, [chapter])))

    prereqs = NbtList(TAG_Compound, [ref(root_id), ref(uuid.UUID(int=100))])
    root = ref(root_id, config=NbtCompound(), progress=NbtCompound(completed=NbtList(
        TAG_Compound, [NbtCompound(uuid=NbtString(client.player_uuid), claimed=NbtByte(0))],
    )))
    locked = ref(and_id, config=NbtCompound(
        properties=NbtCompound(betterquesting=NbtCompound(
            isMain=NbtByte(1), icon=icon, visibility=NbtString("HIDDEN"), questlogic=NbtString("and"),
        )),
        preRequisites=prereqs,
        tasks=NbtList(TAG_Compound, [
            NbtCompound(index=NbtInt(0), taskID=NbtString("bq_standard:checkbox")),
            NbtCompound(index=NbtInt(1), taskID=NbtString("bq_standard:retrieval")),
        ]),
    ), progress=NbtCompound(tasks=NbtList(TAG_Compound, [
        NbtCompound(index=NbtInt(0), completeUsers=NbtList(8, [NbtString(client.player_uuid)])),
        NbtCompound(index=NbtInt(1), completeUsers=NbtList(8, [NbtString(str(uuid.UUID(int=11)))])),
    ])))
    unlocked = ref(or_id, config=NbtCompound(
        properties=NbtCompound(betterquesting=NbtCompound(ismain=NbtByte(1), questlogic=NbtString("OR"))),
        preRequisites=prereqs,
    ))
    quests._sync_quests(NbtCompound(data=NbtList(TAG_Compound, [root, locked, unlocked])))

    snap = quests.snapshot(chapter_id=chapter_id.hex)
    assert snap["chapters"][0]["entries"] == [
        {"quest_id": str(root_id), "x": -40, "y": 12, "size_x": 8, "size_y": 8},
        {"quest_id": str(and_id), "x": 5, "y": -25, "size_x": 32, "size_y": 24},
        {"quest_id": str(or_id), "x": 0, "y": 0, "size_x": 24, "size_y": 24},
    ]
    assert quests.chapters[str(chapter_id)].quest_ids == (str(root_id), str(and_id), str(or_id))
    root_data, and_data, or_data = snap["quests"]
    assert root_data["unlocked"] and not and_data["unlocked"] and or_data["unlocked"]
    assert and_data["prerequisites"] == [str(root_id), str(uuid.UUID(int=100))]
    assert and_data["is_main"] and or_data["is_main"] and not root_data["is_main"]
    assert and_data["visibility"] == "HIDDEN" and or_data["visibility"] == "NORMAL"
    assert (and_data["task_count"], and_data["completed_task_count"]) == (2, 1)
    assert or_data["icon"] is None
    assert and_data["icon"] == snap["chapters"][0]["icon"]
    assert (and_data["icon"]["registry"], and_data["icon"]["count"], and_data["icon"]["meta"]) == (
        "minecraft:diamond", 3, 2,
    )
    chapter_summary = quests.summary()["chapters"][0]
    assert set(chapter_summary) == {"id", "name", "desc", "icon", "quest_count", "claimable_count"}
    assert chapter_summary["icon"] == and_data["icon"]


def test_quest_page_resolves_items_lazily_and_keeps_search_and_slot_estimates(tmp_path, monkeypatch):
    db = tmp_path / "catalog.db"
    icons = tmp_path / "icons.tar"
    icons.write_bytes(b"fake png")
    conn = sqlite3.connect(db)
    try:
        conn.executescript("""
            CREATE TABLE items (
                item_key TEXT, registry TEXT, meta INTEGER, mod_id TEXT, name_zh TEXT, name_en TEXT,
                tooltip_zh TEXT, stack_limit INTEGER, durability INTEGER, icon_key TEXT
            );
            INSERT INTO items VALUES
                ('test:bronze@0', 'test:bronze', 0, 'test', '青铜工具', 'Bronze Tool', '["§a工具说明"]', 4, 150, 'bronze'),
                ('test:tin@0', 'test:tin', 0, 'test', '', 'Tin Can', '[]', 16, 0, '');
            CREATE TABLE icon_offsets (icon_key TEXT, tar_offset INTEGER, tar_size INTEGER);
            INSERT INTO icon_offsets VALUES ('bronze', 0, 8);
        """)
    finally:
        conn.close()

    catalog = ItemCatalog(db, icons)
    try:
        client = GtnhClient(server_host="127.0.0.1", catalog=catalog)
        client.inventory.item_registry[501] = "test:bronze"
        quests = QuestManager(client)
        quest_id, other_id = uuid.UUID(int=1), uuid.UUID(int=2)
        desc = "Find a boiler — 锅炉 🚀\n" * 20
        bronze = NbtCompound(id=NbtInt(501), Damage=NbtInt(7), Count=NbtInt(9))
        custom = NbtCompound(bronze, tag=NbtCompound(display=NbtCompound(
            Name=NbtString("§b定制徽章"), Lore=NbtList(TAG_String, [NbtString("§7 手工制作 ")]),
        )))
        resolve = Mock(wraps=catalog.resolve_display)
        monkeypatch.setattr(catalog, "resolve_display", resolve)
        _sync_entries(quests, _quest_entry(quest_id, config=NbtCompound(
            properties=NbtCompound(name=NbtString("Metallurgy"), desc=NbtString(desc), icon=custom),
            rewards=_item_rewards(bronze),
        )), _quest_entry(other_id, config=NbtCompound(
            rewards=_item_rewards(NbtCompound(id=NbtString("test:tin"))),
        )))
        assert zlib.decompress(quests.quests[str(quest_id)].desc).decode() == desc
        assert quests.quests[str(other_id)].desc == b""
        assert quests.summary()["total_quests"] == 2
        assert quests.estimate_required_slots([str(quest_id)]) == 3
        resolve.assert_not_called()

        page = quests.snapshot(limit=1)
        assert page["matched_quests"] == 2
        assert resolve.call_count == 2  # Only the visible quest's icon and reward.
        [quest] = page["quests"]
        [item] = quest["rewards"][0]["items"]
        icon = quest["icon"]
        assert quest["desc"] == desc
        assert quest["estimated_slots"] == 3
        assert item == {
            "item_id": 501, "registry": "test:bronze", "name": "青铜工具",
            "name_en": "Bronze Tool", "name_zh": "青铜工具", "count": 9,
            "damage": 7, "meta": 7, "nbt": None, "stack_limit": 4, "mod_id": "test",
            "tooltip": ["工具说明"], "durability": 150, "icon_key": "bronze", "has_icon": True,
        }
        assert icon == {
            **item, "name": "定制徽章", "name_en": "定制徽章", "name_zh": "定制徽章",
            "tooltip": ["手工制作", "工具说明"],
            "nbt": {"display": {"Name": "§b定制徽章", "Lore": ["§7 手工制作 "]}},
        }
        icon["nbt"]["display"]["Lore"].clear()
        item["tooltip"].clear()
        assert quests.snapshot(limit=1)["quests"][0]["icon"]["tooltip"] == ["手工制作", "工具说明"]
        assert quests.snapshot(limit=1)["quests"][0]["rewards"][0]["items"][0]["tooltip"] == ["工具说明"]

        for search, match in (("Metallurgy", quest_id), (" 青铜工具 ", quest_id), ("Boiler", quest_id),
                              ("tin CAN", other_id)):
            result = quests.snapshot(search=search, limit=1)
            assert result["matched_quests"] == 1
            assert [data["id"] for data in result["quests"]] == [str(match)]
    finally:
        catalog.close()


def test_multiplayer_progress_keeps_local_tasks_and_global_aggregates():
    client = GtnhClient(server_host="127.0.0.1")
    local_id = uuid.UUID("abcdefab-cdef-4321-abcd-ee0011223344")
    client.player_uuid = local_id.hex
    quests = QuestManager(client)
    personal, global_once, global_shared, local = (uuid.UUID(int=i) for i in range(1, 5))
    others = [NbtString(str(uuid.UUID(int=i))) for i in range(100, 160)]

    def config(*, global_quest=False, share=False):
        return NbtCompound(
            properties=NbtCompound({"global": NbtByte(global_quest), "globalshare": NbtByte(share)}),
            tasks=NbtList(TAG_Compound, [NbtCompound(index=NbtInt(i)) for i in (7, 10, 12)]),
            rewards=_item_rewards(NbtCompound(id=NbtString("test:reward"))),
        )

    def task(index, users):
        return NbtCompound(index=NbtInt(index), completeUsers=NbtList(TAG_String, users))

    local_user = NbtString(str(local_id).upper())
    local_completion = NbtCompound(uuid=local_user, claimed=NbtByte(0), timestamp=NbtLong(1234))
    completed = [NbtCompound(uuid=other, claimed=NbtByte(i == 1)) for i, other in enumerate(others)]
    remote = NbtCompound(
        completed=NbtList(TAG_Compound, completed),
        tasks=NbtList(TAG_Compound, [task(7, others), task(12, others)]),
    )
    mixed = NbtCompound(
        completed=NbtList(TAG_Compound, [*completed, local_completion]),
        tasks=NbtList(TAG_Compound, [task(7, [*others, local_user]), task(12, others)]),
    )
    _sync_entries(quests,
                  _quest_entry(personal, config=config(), progress=remote),
                  _quest_entry(global_once, config=config(global_quest=True), progress=remote),
                  _quest_entry(global_shared, config=config(global_quest=True, share=True), progress=remote),
                  _quest_entry(local, config=config(), progress=mixed))

    p1, p2, p3, p4 = quests.snapshot()["quests"]
    assert not p1["completed"] and not p1["claimed"] and p1["completed_task_count"] == 0
    assert p2["completed"] and p2["claimed"] and not p2["can_claim"]
    assert p3["completed"] and not p3["claimed"] and p3["can_claim"]
    assert p4["completed"] and p4["can_claim"] and p4["completed_task_count"] == 1
    stored = quests.progress[str(local)]
    assert stored.completion.timestamp == 1234 and stored.completion.claimed is False
    assert stored.task_indices == {7}
    assert stored.other_completed and stored.other_claimed
    assert str(others[1]) not in repr(stored)
    assert quests.progress[str(global_once)].task_indices is None
    assert quests.progress[str(global_once)].completion is None

    _sync_entries(quests, _quest_entry(local, progress=NbtCompound(
        completed=NbtList(TAG_Compound, [NbtCompound(local_completion, claimed=NbtByte(1))]),
        tasks=NbtList(TAG_Compound, [task(10, [local_user]), task(7, others)]),
    )), merge=True)
    assert quests.is_claimed(quests.quests[str(local)])
    assert quests.progress[str(local)].task_indices == {7, 10}

    _sync_entries(quests, _quest_entry(global_once, progress=NbtCompound(
        completed=NbtList(TAG_Compound, [NbtCompound(completed[1], claimed=NbtByte(0))]),
    )), merge=True, reset=True)
    assert quests.can_claim(quests.quests[str(global_once)])
    assert quests.is_claimed(quests.quests[str(local)])


def test_snapshot_paginates_after_matching_and_preserves_chapter_layout():
    client = GtnhClient(server_host="127.0.0.1")
    client.player_uuid = uuid.UUID(int=100).hex
    quests = QuestManager(client)
    quest_ids = [uuid.UUID(int=i) for i in range(1, 7)]
    chapter_a, chapter_b = uuid.UUID(int=11), uuid.UUID(int=12)
    chapters = []
    for chapter_id, ids in ((chapter_a, quest_ids[:5]), (chapter_b, quest_ids[5:])):
        config = NbtCompound(quests=NbtList(TAG_Compound, [
            _quest_entry(quest_id, x=NbtInt(i - 10), y=NbtInt(i + 10)) for i, quest_id in enumerate(ids)
        ]))
        chapter = NbtCompound(config=config)
        write_uuid_pair(chapter, "questLineID", chapter_id)
        chapters.append(chapter)
    quests._sync_chapters(NbtCompound(data=NbtList(TAG_Compound, chapters)))
    _sync_entries(quests, *[
        _quest_entry(quest_id, config=NbtCompound(
            properties=NbtCompound(name=NbtString("Metalworking" if i else "Coal")),
            rewards=_item_rewards(NbtCompound()),
        ), progress=NbtCompound(completed=NbtList(TAG_Compound, [
            NbtCompound(uuid=NbtString(client.player_uuid), claimed=NbtByte(i == 2)),
        ]))) for i, quest_id in enumerate(quest_ids)
    ])
    filters = {"chapter_id": chapter_a.hex, "only_claimable": True, "search": "Metal"}
    snapshot = quests.snapshot(**filters)
    assert snapshot["matched_quests"] == 3
    assert [quest["id"] for quest in snapshot["quests"]] == [str(quest_ids[i]) for i in (1, 3, 4)]
    page = quests.snapshot(**filters, offset=1, limit=1)
    assert (page["offset"], page["limit"], page["matched_quests"]) == (1, 1, 3)
    assert page["quests"] == snapshot["quests"][1:2]
    assert quests.snapshot(**filters, offset=1)["quests"] == snapshot["quests"][1:]
    assert quests.snapshot(**filters, offset=99, limit=1)["quests"] == []
    # A paginated response only builds requested layout entries. An
    # unpaginated chapter includes both layouts for cross-chapter navigation.
    assert page["chapters"][0]["entries"] == snapshot["chapters"][0]["entries"]
    assert page["chapters"][1]["entries"] == []
    assert snapshot["chapters"][1]["entries"][0]["quest_id"] == str(quest_ids[-1])
    assert all(not chapter["entries"] for chapter in quests.snapshot(limit=2)["chapters"])


def test_large_quest_sync_uses_streaming_and_reclaims_memory(monkeypatch):
    client = GtnhClient(server_host="127.0.0.1")
    quests = QuestManager(client)
    reference = QuestManager(GtnhClient(server_host="127.0.0.1"))
    raw_item = NbtCompound(id=NbtString("minecraft:diamond"))
    entry = _quest_entry(uuid.UUID(int=1), config=NbtCompound({
        "properties.betterquesting": NbtCompound(ignored=NbtString("higher precedence")),
        "properties": NbtCompound(betterquesting=NbtCompound(name=NbtString("fallback not used"))),
        "tasks": NbtList(TAG_Compound, [NbtCompound(
            requiredItems=NbtList(TAG_Compound, [NbtCompound(blob=NbtByteArray(b"0" * 1024 * 1024))]),
            index=NbtInt(5), taskID=NbtString("bq_standard:retrieval"),
        )]),
        "rewards": _item_rewards(raw_item),
    }))
    payload = NbtCompound(data=NbtList(TAG_Compound, [entry]), ID=NbtString("betterquesting:quest_sync"))
    reference._sync_quests(payload)
    reference.synced = True
    full_decode = Mock(side_effect=AssertionError("Quest sync must not decode the full NBT tree"))
    reclaim = Mock()
    monkeypatch.setattr("mcc_web.gtnh.quests.read_nbt", full_decode)
    monkeypatch.setattr("mcc_web.gtnh.quests.reclaim_memory", reclaim)

    async def receive(chunks):
        for chunk in chunks:
            buf = BufferWriter()
            buf.write_ubyte(0)
            write_nbt_to_buffer(buf, chunk)
            await quests._on_channel(buf.getvalue())

    asyncio.run(receive(PacketAssembly.split_packet(payload)))
    full_decode.assert_not_called()
    reclaim.assert_called_once_with()
    assert quests.snapshot() == reference.snapshot()

    # A failure decoding a later retained field must leave the previous sync intact.
    payload.get_list("data").items[:] = [
        _quest_entry(uuid.UUID(int=2), config=NbtCompound(properties=NbtCompound(name=NbtString("Valid")))),
        _quest_entry(uuid.UUID(int=3), config=NbtCompound(properties=NbtCompound(name=NbtString("BAD")))),
    ]
    damaged = gzip.compress(write_nbt(payload).replace(b"\x00\x03BAD", b"\x00\x03\xffAD"))
    chunk = NbtCompound(size=NbtInt(len(damaged)), index=NbtInt(0), end=NbtByte(1), data=NbtByteArray(damaged))
    with pytest.raises(UnicodeDecodeError):
        asyncio.run(receive([chunk]))
    assert quests.snapshot() == reference.snapshot()


def _add_claimable_quest(quests, quest_id, *, reward_count=1):
    _sync_entries(quests, _quest_entry(
        uuid.UUID(quest_id),
        config=NbtCompound(rewards=_item_rewards(NbtCompound(Count=NbtInt(reward_count)))),
        progress=NbtCompound(completed=NbtList(TAG_Compound, [
            NbtCompound(uuid=NbtString(quests.client.player_uuid)),
        ])),
    ), merge=True)


def _mock_player_drops(client):
    dropped = []

    async def drop_slot(slot, *, drop_all):
        item = client.inventory.player_slots[slot]
        assert item is not None and 9 <= slot <= 44
        dropped.append((slot, drop_all))
        leftover = None if drop_all or item.count == 1 else ItemStack(item.item_id, item.count - 1, item.damage, item.nbt)
        client.inventory.on_set_slot(0, slot, leftover)
        return {"ok": True}

    client.drop_slot = drop_slot
    return dropped


def test_drop_after_one_quest_claim_preserves_original_stacks_and_counts():
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1")
        client.player_uuid = str(uuid.UUID(int=10))
        quests = QuestManager(client)
        quest_id = str(uuid.UUID(int=1))
        _add_claimable_quest(quests, quest_id, reward_count=65)
        inventory = client.inventory
        for slot in range(9, 44):
            inventory.on_set_slot(0, slot, ItemStack(1, 64, 0))
        nbt = NbtCompound(a=NbtInt(1), b=NbtInt(2))
        inventory.on_set_slot(0, 9, ItemStack(5, 10, 3, nbt))
        inventory.on_set_slot(0, 10, ItemStack(6, 7, 0))
        inventory.on_set_slot(0, 11, ItemStack(6, 6, 0, NbtCompound(a=NbtInt(2))))
        dropped = _mock_player_drops(client)

        async def claim(action, ids):
            assert action == 0 and ids == [quest_id]
            loop = asyncio.get_running_loop()
            # The server reports different reward slots on different ticks.
            loop.call_later(0.03, inventory.on_set_slot, 0, 9, ItemStack(5, 13, 3, NbtCompound(b=NbtInt(2), a=NbtInt(1))))
            loop.call_later(0.08, inventory.on_set_slot, 0, 44, ItemStack(8, 7, 0))
            # A slot with different NBT is a newly added stack, even if its ID and damage match.
            inventory.on_set_slot(0, 11, ItemStack(6, 2, 0, NbtCompound(a=NbtInt(3))))
            inventory.on_set_slot(0, 5, ItemStack(9, 1, 0))
            inventory.on_set_slot(0, 45, ItemStack(10, 1, 0))

        quests._send_action = AsyncMock(side_effect=claim)
        blocked = await quests.claim_quest(quest_id)
        assert blocked["code"] == "inventory_full" and blocked["needed_slots"] == 2
        quests._send_action.assert_not_awaited()

        result = await quests.claim_quest(quest_id, drop_after_claim=True)

        assert result["ok"] and result["free_slots"] == 1
        assert (result["dropped_slots"], result["dropped_items"]) == (3, 12)
        assert dropped == [(9, False)] * 3 + [(11, True), (44, True)]
        assert inventory.player_slots[9] == ItemStack(5, 10, 3, nbt)
        assert inventory.player_slots[10] == ItemStack(6, 7, 0)
        assert inventory.player_slots[11] is None and inventory.player_slots[44] is None
        assert inventory.player_slots[5] == ItemStack(9, 1, 0)
        assert inventory.offhand_item == ItemStack(10, 1, 0)

    asyncio.run(exercise())


def test_drop_after_claim_all_reuses_free_slots_across_reward_batches():
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1")
        client.player_uuid = str(uuid.UUID(int=100))
        quests = QuestManager(client)
        quest_ids = [str(uuid.UUID(int=i)) for i in range(1, 40)]
        for quest_id in quest_ids:
            _add_claimable_quest(quests, quest_id)
        inventory = client.inventory
        for slot in range(9, 36):
            inventory.on_set_slot(0, slot, ItemStack(1, 64, 0))
        inventory.on_set_slot(0, 9, ItemStack(1, 5, 0))
        before = list(inventory.player_slots)
        dropped = _mock_player_drops(client)
        batches = []

        async def claim(action, ids):
            assert action == 2
            assert inventory.player_slots == before, "The previous batch must be dropped first"
            assert 1 <= len(ids) <= inventory.free_player_slots() == 9
            batches.append(ids)
            for slot, quest_id in enumerate(ids, start=36):
                inventory.on_set_slot(0, slot, ItemStack(100 + uuid.UUID(quest_id).int, 2, 0))
            inventory.on_set_slot(0, 9, ItemStack(1, 5 + len(ids), 0))

        quests._send_action = AsyncMock(side_effect=claim)

        result = await quests.claim_all(drop_after_claim=True)

        assert result["ok"] and result["claimed_ids"] == quest_ids
        assert [len(batch) for batch in batches] == [9, 9, 9, 9, 3]
        assert result["dropped_items"] == 117 and result["dropped_slots"] == 44
        assert dropped.count((9, False)) == 39 and (9, True) not in dropped
        assert inventory.player_slots == before

    asyncio.run(exercise())
