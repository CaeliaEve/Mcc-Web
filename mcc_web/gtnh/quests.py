"""BetterQuesting sync, reward selection, and quest actions for GTNH."""

from __future__ import annotations

import asyncio
import json
import math
import sys
import time
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import groupby
from typing import TYPE_CHECKING, Any
from uuid import UUID

from .catalog import _nbt_display, _strip_mc_colors
from .choice_presets import entry_key, resolve_choice_reward
from .nbt import (
    NbtByte,
    NbtCompound,
    NbtInt,
    NbtList,
    NbtString,
    PacketAssembler,
    PacketAssembly,
    QUEST_SYNC_ID,
    QuestSyncPayload,
    TAG_Compound,
    read_nbt,
    read_nbt_from_buffer,
    read_quest_sync,
    read_uuid_pair,
    reclaim_memory,
    write_nbt_to_buffer,
    write_uuid_pair,
)
from .protocol import BufferReader, BufferWriter, ItemStack

if TYPE_CHECKING:
    from .client import GtnhClient
    from .shared_store import SharedServerData


_CHANNEL = "BQ_NET_CHAN"
_MAIN_SYNC = "betterquesting:main_sync"
_CHAPTER_SYNC = "betterquesting:chapter_sync"
_QUEST_ACTION = "betterquesting:quest_action"
_CHOICE_REWARD = "bq_standard:choice_reward"
_ITEM = "bq_standard:item"
_CHOICE = "bq_standard:choice"
_ACTION_BATCH_SIZE = 100
_DROP_CLAIM_BATCH_SIZE = 10
_LARGE_QUEST_SYNC = 1024 * 1024

_SlotState = tuple[int, int, str, int]


@dataclass(slots=True)
class _RawItem:
    item_id: int | None
    registry: str | None
    damage: int
    count: int
    nbt_json: str | None
    stack_limit: int
    display_name: str


@dataclass(slots=True)
class _Reward:
    index: int
    reward_id: str
    items: tuple[_RawItem, ...]


@dataclass(slots=True)
class _Task:
    index: int
    task_id: str


@dataclass(slots=True)
class _Completion:
    claimed: bool
    timestamp: int


@dataclass(slots=True)
class _PlayerProgress:
    completion: _Completion | None
    task_indices: set[int] | None
    other_completed: bool
    other_claimed: bool


@dataclass(slots=True)
class _PreLoginProgress:
    completed: list[tuple[str, _Completion]]
    tasks: dict[int, set[str]]

    def for_player(self, player_id: str) -> _PlayerProgress:
        completion = next((entry for user, entry in self.completed if user == player_id), None)
        return _PlayerProgress(
            completion=completion,
            task_indices={index for index, users in self.tasks.items() if player_id in users} or None,
            other_completed=any(user != player_id for user, _ in self.completed),
            other_claimed=any(user != player_id and entry.claimed for user, entry in self.completed),
        )


@dataclass(slots=True)
class _QuestConfig:
    id: str
    name: str = ""
    desc: bytes = b""
    icon: _RawItem | None = None
    is_main: bool = False
    visibility: str = "NORMAL"
    repeat_time: int = -1
    is_global: bool = False
    global_share: bool = False
    task_logic: str = "AND"
    quest_logic: str = "AND"
    prerequisites: tuple[str, ...] = ()
    tasks: tuple[_Task, ...] = ()
    rewards: tuple[_Reward, ...] = ()


@dataclass(slots=True)
class _LayoutEntry:
    quest_id: str
    x: int
    y: int
    size_x: int
    size_y: int

    def to_dict(self) -> dict:
        return {
            "quest_id": self.quest_id, "x": self.x, "y": self.y,
            "size_x": self.size_x, "size_y": self.size_y,
        }


@dataclass(slots=True)
class _Chapter:
    name: str
    desc: str
    icon: _RawItem | None
    quest_ids: tuple[str, ...]
    entries: list[_LayoutEntry]


def _compounds(tag: NbtCompound, key: str) -> Iterator[NbtCompound]:
    return (item for item in tag.get_list(key).items if isinstance(item, NbtCompound))


def _read_ids(tag: NbtCompound, key: str, prefix: str) -> list[str]:
    return list(dict.fromkeys(
        str(value)
        for entry in _compounds(tag, key)
        if (value := read_uuid_pair(entry, prefix)) is not None
    ))


def _properties(config: NbtCompound) -> NbtCompound:
    properties = config.get_compound("properties")
    return (
        config.get_compound("properties.betterquesting")
        or properties.get_compound("betterquesting")
        or properties
    )


def _layout_size(value: int) -> int:
    return max(8, value) if value > 0 else 24


def _logic_satisfied(logic: str, complete_count: int, total: int) -> bool:
    logic = logic.upper()
    if logic == "NAND":
        return complete_count < total
    if logic == "OR":
        return complete_count > 0
    if logic == "NOR":
        return complete_count == 0
    if logic == "XOR":
        return complete_count == 1
    if logic == "XNOR":
        return complete_count != 1
    return complete_count >= total


def _slot_state(item: ItemStack | None) -> _SlotState | None:
    if item is None:
        return None
    nbt = item.nbt.to_python() if item.nbt is not None else None
    return item.item_id, item.damage, json.dumps(nbt, sort_keys=True, separators=(",", ":")), item.count


def _normalize_player_id(value: str) -> str:
    return value.replace("-", "").lower()


def _resolve_id(records: dict[str, _QuestConfig] | dict[str, _Chapter], value: str) -> str:
    if value in records:
        return value
    try:
        return str(UUID(value))
    except ValueError:
        return value


def _stack_slots(item: _RawItem) -> int:
    count = max(0, item.count)
    limit = max(1, item.stack_limit)
    return (count + limit - 1) // limit


def _description(quest: _QuestConfig) -> str:
    return zlib.decompress(quest.desc).decode("utf-8", "surrogatepass") if quest.desc else ""


def _progress_entries(progress: NbtCompound) -> Iterator[tuple[str, NbtCompound]]:
    for entry in _compounds(progress, "completed"):
        if player_id := entry.get_str("uuid"):
            yield _normalize_player_id(player_id), entry


def _task_users(entry: NbtCompound) -> Iterator[str]:
    return (
        _normalize_player_id(value) for value in entry.get_list("completeUsers").items
        if isinstance(value, NbtString) and value
    )


def _read_completion(entry: NbtCompound) -> _Completion:
    return _Completion(entry.get_bool("claimed"), entry.get_long("timestamp"))


class QuestManager:
    def __init__(self, client: GtnhClient) -> None:
        self.client = client
        self.enabled: bool = getattr(client, "mode", "gtnh_interactive") == "gtnh_interactive"
        self._local_chapters: dict[str, _Chapter] = {}
        self._local_chapter_order: list[str] = []
        self._local_quest_configs: dict[str, _QuestConfig] = {}
        self.progress: dict[str, _PlayerProgress | _PreLoginProgress] = {}
        self.selected_choices: dict[tuple[str, int], int] = {}
        self.synced = False
        self._assembler = PacketAssembler()
        self._last_progress_emit = 0
        self._op_lock = asyncio.Lock()
        client.register_channel_handler(_CHANNEL, self._on_channel)
        client.register_disconnect_hook(self._reset)

    @property
    def _shared_data(self) -> SharedServerData | None:
        return self.client._shared_data if self.enabled else None

    @property
    def chapters(self) -> dict[str, _Chapter]:
        data = self._shared_data
        return data.chapters if data is not None else self._local_chapters

    @property
    def chapter_order(self) -> list[str]:
        data = self._shared_data
        return data.chapter_order if data is not None else self._local_chapter_order

    @property
    def quest_configs(self) -> dict[str, _QuestConfig]:
        data = self._shared_data
        return data.quest_configs if data is not None else self._local_quest_configs

    @property
    def quests(self) -> dict[str, _QuestConfig]:
        return self.quest_configs

    def _adopt_static_data(self, data: SharedServerData) -> None:
        if not data.chapters and not data.chapter_order:
            data.chapters.update(self._local_chapters)
            data.chapter_order[:] = self._local_chapter_order
        if not data.quest_configs:
            data.quest_configs.update(self._local_quest_configs)
        self._local_chapters.clear()
        self._local_chapter_order.clear()
        self._local_quest_configs.clear()

    def _emit(self) -> None:
        self.client.emit_event("quests", self.summary())

    def summary(self, *, now_ms: int | None = None) -> dict:
        return self._summary(self._claimable_ids(), now_ms=now_ms)

    def _claimable_ids(self) -> set[str]:
        return {quest_id for quest_id, quest in self.quests.items() if self.can_claim(quest)}

    def _summary(self, claimable: set[str], *, now_ms: int | None = None) -> dict:
        current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        chapters = []
        for chapter_id in dict.fromkeys((*self.chapter_order, *self.chapters)):
            chapter = self.chapters.get(chapter_id)
            if chapter is None:
                continue
            quest_ids = chapter.quest_ids
            chapters.append({
                "id": chapter_id,
                "name": chapter.name,
                "desc": chapter.desc,
                "icon": self._display_item(chapter.icon) if chapter.icon is not None else None,
                "quest_count": len(quest_ids),
                "claimable_count": sum(quest_id in claimable for quest_id in quest_ids),
            })
        cooldown_count = 0
        next_ready_in: int | None = None
        for quest in self.quests.values():
            if quest.repeat_time <= 0:
                continue
            cd = self.repeat_cooldown_info(quest, now_ms=current_ms)["repeat_cooldown_seconds"]
            if cd is not None and cd > 0:
                cooldown_count += 1
                if next_ready_in is None or cd < next_ready_in:
                    next_ready_in = cd
        return {
            "synced": self.synced,
            "free_slots": self.client.inventory.free_player_slots(),
            "total_quests": len(self.quests),
            "claimable_count": len(claimable),
            "repeatable_cooldown_count": cooldown_count,
            "next_repeat_ready_in": next_ready_in,
            "chapters": chapters,
            "sync_progress": self._assembler.progress,
        }

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if self.enabled:
            self.client.acquire_shared_data()
        else:
            self._reset()

    def _reset(self, *, server_reset: bool = False) -> None:
        self._assembler = PacketAssembler()
        self._last_progress_emit = 0
        self.progress.clear()
        self.selected_choices.clear()
        self.synced = False
        if not server_reset:
            self.client.release_shared_data()
        data = self._shared_data
        if data is None or len(data._owners) <= 1:
            self.chapters.clear()
            self.chapter_order.clear()
            self.quest_configs.clear()
        self._emit()

    async def _send(self, handler_id: str, payload: NbtCompound) -> None:
        logical_tag = NbtCompound(payload)
        logical_tag["ID"] = NbtString(handler_id)
        chunks = PacketAssembly.split_packet(logical_tag)
        async with self.client.channel_send_lock(_CHANNEL):
            for chunk in chunks:
                writer = BufferWriter()
                writer.write_ubyte(0)
                write_nbt_to_buffer(writer, chunk)
                await self.client.send_custom_payload(_CHANNEL, writer.getvalue())

    async def _on_channel(self, data: bytes) -> None:
        if not self.enabled or not data or data[0] != 0:
            return
        chunk = read_nbt_from_buffer(BufferReader(data[1:]))
        if chunk is None:
            return
        raw = self._assembler.assemble_nbt_bytes(chunk)
        if raw is None:
            progress = self._assembler.progress
            received = progress["received_bytes"]
            if progress["active"] and (
                received == len(chunk.get_byte_array("data"))
                or received - self._last_progress_emit >= 102_400
            ):
                self._last_progress_emit = received
                self._emit()
            return
        self._last_progress_emit = 0

        quest_sync = read_quest_sync(raw)
        if quest_sync is not None:
            large = len(raw) >= _LARGE_QUEST_SYNC
            del raw
            self._sync_quests(quest_sync)
            del quest_sync
            self.synced = True
            if large:
                reclaim_memory()
            self._emit()
            return

        payload = read_nbt(raw)
        del raw
        handler_id = payload.get_str("ID")
        if handler_id == _MAIN_SYNC:
            if payload.get_bool("reset"):
                self._reset(server_reset=True)
            if payload.get_bool("respond"):
                async with self._op_lock:
                    if self.enabled:
                        await self._send(_MAIN_SYNC, NbtCompound())
        elif handler_id == _CHAPTER_SYNC:
            self._sync_chapters(payload)
            self._emit()
        elif handler_id == _CHOICE_REWARD:
            quest_id = read_uuid_pair(payload, "questID")
            reward_id = payload.get_int("rewardID", -1)
            selection = payload.get_int("selection", -1)
            if quest_id is not None and reward_id >= 0 and selection >= 0:
                self.selected_choices[str(quest_id), reward_id] = selection
                self._emit()

    def _sync_chapters(self, payload: NbtCompound) -> None:
        updated: dict[str, _Chapter] = {}
        for entry in _compounds(payload, "data"):
            chapter_uuid = read_uuid_pair(entry, "questLineID")
            if chapter_uuid is None:
                continue
            chapter_id = str(chapter_uuid)
            config = entry.get_compound("config")
            properties = _properties(config)
            icon = properties.get("icon")
            entries = []
            for quest_entry in _compounds(config, "quests"):
                quest_uuid = read_uuid_pair(quest_entry, "questID")
                if quest_uuid is None:
                    continue
                if isinstance(quest_entry.get("size"), int):
                    size_x = size_y = _layout_size(quest_entry.get_int("size", 24))
                else:
                    size_x = _layout_size(quest_entry.get_int("sizeX", 24))
                    size_y = _layout_size(quest_entry.get_int("sizeY", 24))
                entries.append(_LayoutEntry(
                    str(quest_uuid), quest_entry.get_int("x"), quest_entry.get_int("y"), size_x, size_y,
                ))
            updated[chapter_id] = _Chapter(
                name=properties.get_str("name"),
                desc=properties.get_str("desc"),
                icon=self._read_item(icon) if isinstance(icon, NbtCompound) else None,
                quest_ids=tuple(dict.fromkeys(entry.quest_id for entry in entries)),
                entries=entries,
            )
        order = _read_ids(payload, "order", "questLineID")
        chapters, chapter_order = self.chapters, self.chapter_order
        if not payload.get_bool("merge"):
            chapters.clear()
            chapter_order.clear()
        chapters.update(updated)
        chapter_order[:] = dict.fromkeys((*order, *chapter_order, *chapters))

    def _sync_quests(self, payload: NbtCompound | QuestSyncPayload) -> None:
        if isinstance(payload, QuestSyncPayload):
            merge, reset_completion = payload.merge, payload.reset_completion
            entries = payload.entries
        else:
            merge, reset_completion = payload.get_bool("merge"), payload.get_bool("resetCompletion")
            entries = _compounds(payload, "data")
        # In BetterQuesting NetQuestSync.onClient, resetCompletion only disables
        # per-quest progress merging for quests present in this packet; it must
        # never clear progress on unrelated quests.
        merge_progress = merge and not reset_completion
        player_id = _normalize_player_id(self.client.player_uuid or "")

        # Stage both sets of updates so a malformed packet leaves existing data intact.
        updated_configs: dict[str, _QuestConfig] = {}
        updated_progress: dict[str, _PlayerProgress | _PreLoginProgress | None] = {}
        seen_ids: set[str] = set()
        for entry in entries:
            quest_uuid = read_uuid_pair(entry, "questID")
            if quest_uuid is None:
                continue
            quest_id = str(quest_uuid)
            if not merge:
                seen_ids.add(quest_id)
            config = entry.get("config")
            if isinstance(config, NbtCompound):
                updated_configs[quest_id] = self._read_config(quest_id, config)
            progress = entry.get("progress")
            if isinstance(progress, NbtCompound):
                updated_progress[quest_id] = self._read_progress(
                    progress, self.progress.get(quest_id), player_id, merge=merge_progress,
                )

        # Only a response containing config can remove shared definitions.
        configs = self.quest_configs
        replace_configs = not merge and bool(updated_configs)
        if replace_configs:
            for quest_id in configs.keys() - seen_ids:
                del configs[quest_id]
        configs.update(updated_configs)
        for quest_id, progress in updated_progress.items():
            if progress is None:
                self.progress.pop(quest_id, None)
            else:
                self.progress[quest_id] = progress
        if replace_configs:
            for quest_id in self.progress.keys() - configs.keys():
                del self.progress[quest_id]
            for key in [key for key in self.selected_choices if key[0] not in configs]:
                del self.selected_choices[key]

    def _read_config(self, quest_id: str, config: NbtCompound) -> _QuestConfig:
        properties = _properties(config)
        icon = properties.get("icon")
        rewards = []
        for i, entry in enumerate(_compounds(config, "rewards")):
            reward_id = sys.intern(entry.get_str("rewardID"))
            if reward_id == _ITEM:
                items = tuple(self._read_item(item) for item in _compounds(entry, "rewards"))
            elif reward_id == _CHOICE:
                items = tuple(self._read_item(item) for item in _compounds(entry, "choices"))
            else:
                items = ()
            rewards.append(_Reward(entry.get_int("index", i), reward_id, items))

        desc = properties.get_str("desc")
        return _QuestConfig(
            id=quest_id,
            name=properties.get_str("name"),
            desc=zlib.compress(desc.encode("utf-8", "surrogatepass"), level=1) if desc else b"",
            icon=self._read_item(icon) if isinstance(icon, NbtCompound) else None,
            is_main=properties.get_bool("ismain") or properties.get_bool("isMain"),
            visibility=sys.intern(properties.get_str("visibility", "NORMAL")),
            repeat_time=properties.get_int("repeattime", -1),
            is_global=properties.get_bool("global"),
            global_share=properties.get_bool("globalshare"),
            task_logic=sys.intern(properties.get_str("tasklogic", "AND")),
            quest_logic=sys.intern(properties.get_str("questlogic", "AND")),
            prerequisites=tuple(_read_ids(config, "preRequisites", "questID")),
            tasks=tuple(
                _Task(task.get_int("index", i), sys.intern(task.get_str("taskID")))
                for i, task in enumerate(_compounds(config, "tasks"))
            ),
            rewards=tuple(rewards),
        )

    @staticmethod
    def _read_progress(
        progress: NbtCompound, previous: _PlayerProgress | _PreLoginProgress | None, player_id: str,
        *, merge: bool,
    ) -> _PlayerProgress | _PreLoginProgress | None:
        if not merge:
            previous = None
        if not player_id:
            anonymous = previous if isinstance(previous, _PreLoginProgress) else None
            completed = [(user, _read_completion(entry)) for user, entry in _progress_entries(progress)]
            tasks = {entry.get_int("index", i): set(_task_users(entry))
                     for i, entry in enumerate(_compounds(progress, "tasks"))}
            if merge:
                merged = dict(anonymous.completed) if anonymous is not None else {}
                merged.update(completed)
                completed = list(merged.items())
                if anonymous is not None:
                    for index, users in anonymous.tasks.items():
                        if index in tasks:
                            tasks[index].update(users)
                        else:
                            tasks[index] = users
            return _PreLoginProgress(completed, tasks) if completed or tasks else None

        if isinstance(previous, _PreLoginProgress):
            previous = previous.for_player(player_id)
        completion = previous.completion if previous is not None else None
        other_completed = previous.other_completed if previous is not None else False
        other_claimed = previous.other_claimed if previous is not None else False
        # Progress merges add other players' completions. Reset packets replace
        # these aggregates, while the local completion can be updated directly.
        local_seen = False
        for user, entry in _progress_entries(progress):
            if user == player_id:
                if merge or not local_seen:
                    completion = _read_completion(entry)
                local_seen = True
            else:
                other_completed = True
                other_claimed |= entry.get_bool("claimed")

        task_indices: set[int] = set()
        for i, entry in enumerate(_compounds(progress, "tasks")):
            index = entry.get_int("index", i)
            if player_id in _task_users(entry):
                task_indices.add(index)
            else:
                task_indices.discard(index)
        if previous is not None and previous.task_indices:
            task_indices.update(previous.task_indices)
        if completion is not None or other_completed or task_indices:
            return _PlayerProgress(completion, task_indices or None, other_completed, other_claimed)
        return None

    def _read_item(self, tag: NbtCompound) -> _RawItem:
        raw_id = tag.get("id")
        item_id = int(raw_id) if isinstance(raw_id, int) else None
        inventory = self.client.inventory
        registry = (
            inventory.item_registry.get(item_id) if item_id is not None
            else tag.get_str("id") or None
        )
        registry = sys.intern(registry) if registry else None
        damage = tag.get_int("Damage")
        item_nbt = tag.get("tag")
        nbt = item_nbt.to_python() if isinstance(item_nbt, NbtCompound) else None
        if inventory.catalog is not None:
            name, stack_limit = inventory.catalog.resolve_name_and_stack_limit(registry, damage, nbt, item_id=item_id)
        else:
            name = registry or (f"Item #{item_id}" if item_id is not None else "Unknown Item")
            stack_limit = 64
        return _RawItem(
            item_id, registry, damage, tag.get_int("Count", 1),
            json.dumps(nbt, separators=(",", ":")) if nbt is not None else None,
            stack_limit, sys.intern(name),
        )

    def _display_item(self, raw: _RawItem) -> dict:
        nbt = json.loads(raw.nbt_json) if raw.nbt_json is not None else None
        item = {
            "item_id": raw.item_id,
            "registry": raw.registry or (f"id:{raw.item_id}" if raw.item_id is not None else "unknown"),
            "name": raw.display_name,
            "count": raw.count,
            "damage": raw.damage,
            "meta": raw.damage,
            "nbt": nbt,
            "stack_limit": raw.stack_limit,
        }
        if (catalog := self.client.inventory.catalog) is not None:
            item.update(catalog.resolve_display(raw.registry, raw.damage, nbt, item_id=raw.item_id))
        return item

    def _choice_fingerprint_item(self, raw: _RawItem) -> dict:
        name = raw.display_name
        name_en = name_zh = None
        if (catalog := self.client.inventory.catalog) is not None:
            display = _nbt_display(json.loads(raw.nbt_json)) if raw.nbt_json is not None else {}
            raw_name = display.get("Name")
            custom_name = _strip_mc_colors(raw_name).strip() if isinstance(raw_name, str) else ""
            item = catalog.lookup(raw.registry, raw.damage) if raw.registry and not custom_name else None
            name_en = custom_name or (item.name_en if item is not None else "")
            name_zh = custom_name or (item.name_zh if item is not None else "")
            name = name_zh or name_en or raw.registry or (
                f"Item #{raw.item_id}" if raw.item_id is not None else "Unknown Item"
            )
        return {
            "registry": raw.registry or (f"id:{raw.item_id}" if raw.item_id is not None else "unknown"),
            "meta": raw.damage, "name": name, "name_en": name_en, "name_zh": name_zh,
        }

    def _choice_fingerprint_items(self, reward: _Reward) -> list[dict]:
        return [self._choice_fingerprint_item(raw) for raw in reward.items]

    def _progress(self, quest: _QuestConfig) -> _PlayerProgress | _PreLoginProgress | None:
        progress = self.progress.get(quest.id)
        if isinstance(progress, _PreLoginProgress) and (player_id := _normalize_player_id(self.client.player_uuid or "")):
            progress = self.progress[quest.id] = progress.for_player(player_id)
        return progress

    @staticmethod
    def _completion(progress: _PlayerProgress | _PreLoginProgress | None) -> _Completion | None:
        if isinstance(progress, _PlayerProgress):
            return progress.completion
        # Only infer the local completion before the player's UUID is known.
        if isinstance(progress, _PreLoginProgress) and len(progress.completed) == 1:
            return progress.completed[0][1]
        return None

    def _completed_task_count(self, quest: _QuestConfig) -> int:
        progress = self._progress(quest)
        if isinstance(progress, _PlayerProgress) and progress.task_indices:
            return sum(task.index in progress.task_indices for task in quest.tasks)
        if isinstance(progress, _PreLoginProgress):
            return sum(bool(progress.tasks.get(task.index)) for task in quest.tasks)
        return 0

    def _tasks_satisfied(self, quest: _QuestConfig) -> bool:
        return bool(quest.tasks) and _logic_satisfied(
            quest.task_logic, self._completed_task_count(quest), len(quest.tasks),
        )

    def is_completed(self, quest: _QuestConfig) -> bool:
        progress = self._progress(quest)
        if quest.is_global:
            if isinstance(progress, _PlayerProgress):
                return progress.other_completed or progress.completion is not None
            if isinstance(progress, _PreLoginProgress):
                return bool(progress.completed)
        return self._completion(progress) is not None

    def is_unlocked(self, quest: _QuestConfig) -> bool:
        if not quest.prerequisites:
            return True
        complete_count = sum(
            self.is_completed(prereq)
            for quest_id in quest.prerequisites
            if (prereq := self.quests.get(quest_id)) is not None
        )
        return _logic_satisfied(quest.quest_logic, complete_count, len(quest.prerequisites))

    def is_claimed(self, quest: _QuestConfig) -> bool:
        if not quest.rewards:
            return True
        progress = self._progress(quest)
        if quest.is_global and not quest.global_share:
            if isinstance(progress, _PlayerProgress) and progress.other_claimed:
                return True
            if isinstance(progress, _PreLoginProgress):
                return any(entry.claimed for _, entry in progress.completed)
        completion = self._completion(progress)
        return completion is not None and completion.claimed

    def can_claim(self, quest: _QuestConfig) -> bool:
        if not self.is_completed(quest) or self.is_claimed(quest):
            return False
        if quest.repeat_time >= 0:
            return self._tasks_satisfied(quest)
        return True

    def repeat_cooldown_info(
        self, quest: _QuestConfig, *, now_ms: int | None = None,
    ) -> dict[str, Any]:
        repeat_ticks = int(quest.repeat_time)
        if repeat_ticks < 0:
            return {
                "repeatable": False,
                "repeat_time_ticks": repeat_ticks,
                "repeat_interval_seconds": None,
                "repeat_cooldown_seconds": None,
                "next_claim_at": None,
            }
        current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        interval_seconds = repeat_ticks // 20
        completion = self._completion(self._progress(quest))
        if (
            repeat_ticks > 0
            and self.is_claimed(quest)
            and completion is not None
            and completion.timestamp > 0
        ):
            ready_at_ms = completion.timestamp + repeat_ticks * 50
            cooldown_seconds = max(0, math.ceil((ready_at_ms - current_ms) / 1000))
            next_claim_at = int(ready_at_ms // 1000) if cooldown_seconds > 0 else None
        else:
            cooldown_seconds = 0
            next_claim_at = None
        return {
            "repeatable": True,
            "repeat_time_ticks": repeat_ticks,
            "repeat_interval_seconds": interval_seconds,
            "repeat_cooldown_seconds": cooldown_seconds,
            "next_claim_at": next_claim_at,
        }

    def _choice_selection(self, quest: _QuestConfig, reward: _Reward) -> int | None:
        selection = self.selected_choices.get((quest.id, reward.index))
        return selection if selection is not None and 0 <= selection < len(reward.items) else None

    def has_unselected_choice(self, quest: _QuestConfig) -> bool:
        return any(
            reward.reward_id == _CHOICE and self._choice_selection(quest, reward) is None
            for reward in quest.rewards
        )

    def _estimate_quest_slots(self, quest: _QuestConfig, choices: dict[int, int] | None = None) -> int:
        slots = 0
        for reward in quest.rewards:
            if reward.reward_id == _ITEM:
                slots += sum(_stack_slots(item) for item in reward.items)
            elif reward.reward_id == _CHOICE:
                selection = choices.get(reward.index) if choices is not None else None
                if selection is None:
                    selection = self._choice_selection(quest, reward)
                if selection is None or not 0 <= selection < len(reward.items):
                    slots += max(1, max(map(_stack_slots, reward.items), default=0))
                else:
                    slots += max(1, _stack_slots(reward.items[selection]))
        return slots

    def estimate_required_slots(self, quest_ids: list[str]) -> int:
        return sum(
            self._estimate_quest_slots(quest)
            for quest_id in quest_ids
            if (quest := self.quests.get(_resolve_id(self.quests, quest_id))) is not None
        )

    @staticmethod
    def _matches_search(quest: _QuestConfig, search: str) -> bool:
        return (
            search in quest.name.casefold()
            or any(search in item.display_name.casefold() for reward in quest.rewards for item in reward.items)
            or search in _description(quest).casefold()
        )

    def _display_reward(self, quest: _QuestConfig, reward: _Reward, *, preset: dict | None = None) -> dict:
        data = {"index": reward.index, "reward_id": reward.reward_id}
        if reward.reward_id == _ITEM:
            data["items"] = [self._display_item(item) for item in reward.items]
        elif reward.reward_id == _CHOICE:
            choices = data["choices"] = [self._display_item(item) for item in reward.items]
            data["selection"] = self._choice_selection(quest, reward)
            if preset is not None:
                resolved = resolve_choice_reward(preset, quest.id, reward.index, choices)
                data.update(
                    preset_selection=resolved["selection"], preset_status=resolved["status"],
                    preset_rule=resolved["rule"],
                )
        return data

    def snapshot(
        self, *, chapter_id: str | None = None, only_claimable: bool = False, search: str = "",
        offset: int = 0, limit: int | None = None, preset: dict | None = None,
        now_ms: int | None = None,
    ) -> dict:
        current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        chapter_quest_ids: set[str] | None = None
        if chapter_id is not None:
            chapter_id = _resolve_id(self.chapters, chapter_id)
            chapter = self.chapters.get(chapter_id)
            chapter_quest_ids = set(chapter.quest_ids) if chapter is not None else set()
        search = search.strip().casefold()
        claimable = self._claimable_ids()
        matched_ids = [
            quest_id for quest_id, quest in self.quests.items()
            if (chapter_quest_ids is None or quest_id in chapter_quest_ids)
            and (not only_claimable or quest_id in claimable)
            and (not search or self._matches_search(quest, search))
        ]
        matched_quests = len(matched_ids)
        returned_ids = matched_ids[offset:] if limit is None else matched_ids[offset:offset + limit]

        summary = self._summary(claimable, now_ms=current_ms)
        chapter_ids_by_quest: dict[str, list[str]] = {quest_id: [] for quest_id in returned_ids}
        for chapter_data in summary["chapters"]:
            current_id = chapter_data["id"]
            chapter = self.chapters[current_id]
            # The unpaginated 2D view needs cross-chapter prerequisite links.
            chapter_data["entries"] = (
                [entry.to_dict() for entry in chapter.entries] if limit is None or current_id == chapter_id else []
            )
            if returned_ids:
                for quest_id in chapter.quest_ids:
                    if (chapter_ids := chapter_ids_by_quest.get(quest_id)) is not None:
                        chapter_ids.append(current_id)

        quests = []
        for quest_id in returned_ids:
            quest = self.quests[quest_id]
            task_count = len(quest.tasks)
            quests.append({
                "id": quest_id,
                "name": quest.name,
                "desc": _description(quest),
                "icon": self._display_item(quest.icon) if quest.icon is not None else None,
                "is_main": quest.is_main,
                "visibility": quest.visibility,
                "prerequisites": list(quest.prerequisites),
                "unlocked": self.is_unlocked(quest),
                "chapter_ids": chapter_ids_by_quest[quest_id],
                "completed": self.is_completed(quest),
                "claimed": self.is_claimed(quest),
                "can_claim": quest_id in claimable,
                **self.repeat_cooldown_info(quest, now_ms=current_ms),
                "has_unselected_choice": self.has_unselected_choice(quest),
                "estimated_slots": self._estimate_quest_slots(quest),
                "rewards": [self._display_reward(quest, reward, preset=preset) for reward in quest.rewards],
                "tasks_count": task_count,
                "task_count": task_count,
                "completed_task_count": self._completed_task_count(quest),
            })
        return {**summary, "quests": quests, "matched_quests": matched_quests, "offset": offset, "limit": limit}

    def build_choice_entry(self, quest_id: str, reward_id: int, selection: int) -> dict | None:
        if (
            not isinstance(quest_id, str) or type(reward_id) is not int or reward_id < 0
            or type(selection) is not int or selection < 0
        ):
            return None
        quest = self.quests.get(_resolve_id(self.quests, quest_id.strip()))
        if quest is None:
            return None
        reward = next((
            reward for reward in quest.rewards
            if reward.reward_id == _CHOICE and reward.index == reward_id
        ), None)
        if reward is None or selection >= len(reward.items):
            return None
        raw = reward.items[selection]
        item = self._choice_fingerprint_item(raw)
        return {
            "quest_id": quest.id, "reward_id": reward_id, "selection": selection,
            "registry": item["registry"] if raw.registry or raw.item_id is not None else "",
            "meta": raw.damage if raw.damage >= 0 else None,
            "name_en": item["name_en"] or "", "name_zh": item["name_zh"] or "", "quest_name": quest.name,
        }

    def capture_selected_choices(self) -> list[dict]:
        return [
            entry for (quest_id, reward_id), selection in self.selected_choices.items()
            if (entry := self.build_choice_entry(quest_id, reward_id, selection)) is not None
        ]

    def _matches_choice_search(self, quest: _QuestConfig, rewards: list[_Reward], search: str) -> bool:
        return (
            search in _strip_mc_colors(quest.name).casefold()
            or search in _strip_mc_colors(_description(quest)).casefold()
            or any(
                search in _strip_mc_colors(value).casefold()
                for reward in rewards
                for item in self._choice_fingerprint_items(reward)
                for field in ("registry", "name_en", "name_zh", "name")
                if (value := item[field])
            )
        )

    def _resolve_preset_choice(self, preset: dict, quest: _QuestConfig, reward: _Reward) -> dict:
        return resolve_choice_reward(preset, quest.id, reward.index, self._choice_fingerprint_items(reward))

    def choice_catalog(
        self, preset: dict | None = None, *, chapter_id: str | None = None, search: str = "",
        only_unbound: bool = False,
    ) -> dict:
        """List matching choice quests with totals and chapter counts for the full catalog."""
        chapter_quest_ids = None
        if chapter_id is not None:
            chapter = self.chapters.get(_resolve_id(self.chapters, chapter_id))
            chapter_quest_ids = set(chapter.quest_ids) if chapter is not None else set()
        search = search.strip().casefold()
        preset = preset if preset is not None else {}
        entries = preset.get("entries", {})
        fully_bound = {}
        has_conflict = {}
        listed = {}
        bound_rewards = total_choice_rewards = conflict_rewards = 0
        for quest_id, quest in self.quests.items():
            rewards = [reward for reward in quest.rewards if reward.reward_id == _CHOICE]
            if not rewards:
                continue
            bound = [bool(entries) and entry_key(quest_id, reward.index) in entries for reward in rewards]
            fully_bound[quest_id] = all(bound)
            bound_rewards += sum(bound)
            total_choice_rewards += len(rewards)
            quest_conflict = False
            if (
                (chapter_quest_ids is None or quest_id in chapter_quest_ids)
                and (not only_unbound or not fully_bound[quest_id])
                and (not search or self._matches_choice_search(quest, rewards, search))
            ):
                displayed = []
                for reward, is_bound in zip(rewards, bound):
                    data = self._display_reward(quest, reward, preset=preset)
                    data["bound"] = is_bound
                    displayed.append(data)
                    if data["preset_status"] == "conflict":
                        conflict_rewards += 1
                        quest_conflict = True
                listed[quest_id] = {
                    "id": quest_id, "name": quest.name, "chapter_ids": [],
                    "claimed": self.is_claimed(quest), "can_claim": self.can_claim(quest), "rewards": displayed,
                }
            else:
                # Only an explicit binding can conflict. Skip rendering filtered quests.
                for reward, is_bound in zip(rewards, bound):
                    if is_bound and self._resolve_preset_choice(preset, quest, reward)["status"] == "conflict":
                        conflict_rewards += 1
                        quest_conflict = True
            has_conflict[quest_id] = quest_conflict

        chapters = []
        for current_id in dict.fromkeys((*self.chapter_order, *self.chapters)):
            chapter = self.chapters.get(current_id)
            if chapter is None:
                continue
            choice_quest_count = bound_count = conflict_count = 0
            for quest_id in chapter.quest_ids:
                if quest_id in fully_bound:
                    choice_quest_count += 1
                    bound_count += fully_bound[quest_id]
                    conflict_count += has_conflict[quest_id]
                    if (row := listed.get(quest_id)) is not None:
                        row["chapter_ids"].append(current_id)
            if choice_quest_count:
                chapters.append({
                    "id": current_id, "name": chapter.name,
                    "choice_quest_count": choice_quest_count, "bound_count": bound_count,
                    "conflict_count": conflict_count,
                })
        return {
            "synced": self.synced, "total_choice_quests": len(fully_bound), "bound_rewards": bound_rewards,
            "total_choice_rewards": total_choice_rewards, "conflict_rewards": conflict_rewards,
            "chapters": chapters, "quests": list(listed.values()),
        }

    async def request_bulk_sync(self) -> None:
        async with self._op_lock:
            await self._send(_MAIN_SYNC, NbtCompound())

    async def request_sync(self, *, config: bool = True, progress: bool = True) -> None:
        async with self._op_lock:
            await self._send(QUEST_SYNC_ID, NbtCompound(
                getConfig=NbtByte(int(config)),
                getProgress=NbtByte(int(progress)),
            ))

    async def select_choice(self, quest_id: str, reward_id: int, selection: int) -> dict:
        async with self._op_lock:
            quest_id = _resolve_id(self.quests, quest_id)
            quest = self.quests.get(quest_id)
            if quest is None:
                return {"ok": False, "error": "Quest not found"}
            reward = next((
                reward for reward in quest.rewards
                if reward.reward_id == _CHOICE and reward.index == reward_id
            ), None)
            if reward is None:
                return {"ok": False, "error": "Choice reward not found"}
            if not 0 <= selection < len(reward.items):
                return {"ok": False, "error": "Choice selection is out of range"}

            if await self._send_choice(quest_id, reward_id, selection):
                self._emit()
            return {"ok": True, "quest_id": quest_id, "reward_id": reward_id, "selection": selection}

    async def _send_choice(self, quest_id: str, reward_id: int, selection: int) -> bool:
        payload = NbtCompound(rewardID=NbtInt(reward_id), selection=NbtInt(selection))
        write_uuid_pair(payload, "questID", UUID(quest_id))
        assembler = self._assembler
        await self._send(_CHOICE_REWARD, payload)
        if self._assembler is assembler and quest_id in self.quests:
            self.selected_choices[quest_id, reward_id] = selection
            return True
        return False

    async def _send_action(self, action: int, quest_ids: list[str]) -> None:
        for start in range(0, len(quest_ids), _ACTION_BATCH_SIZE):
            entries = []
            for quest_id in quest_ids[start:start + _ACTION_BATCH_SIZE]:
                entry = NbtCompound()
                write_uuid_pair(entry, "questID", UUID(quest_id))
                entries.append(entry)
            await self._send(_QUEST_ACTION, NbtCompound(
                action=NbtInt(action), questIDs=NbtList(TAG_Compound, entries),
            ))

    async def detect_quests(self, quest_ids: list[str] | None = None) -> dict:
        async with self._op_lock:
            if quest_ids is None:
                ids = [
                    quest_id for quest_id, quest in self.quests.items()
                    if not self.is_completed(quest)
                    or (
                        quest.repeat_time >= 0
                        and not self.is_claimed(quest)
                        and not self._tasks_satisfied(quest)
                    )
                ]
            else:
                ids = list(dict.fromkeys(_resolve_id(self.quests, quest_id) for quest_id in quest_ids))
                if any(quest_id not in self.quests for quest_id in ids):
                    return {"ok": False, "error": "Quest not found"}
            await self._send_action(1, ids)
            return {"ok": True, "detected_ids": ids}

    def _snapshot_player_slots(self) -> dict[int, _SlotState]:
        return {
            slot: state
            for slot, item in enumerate(self.client.inventory.player_slots[9:45], start=9)
            if (state := _slot_state(item)) is not None
        }

    async def _drop_inventory_delta(
        self, before: dict[int, _SlotState], *, settle_timeout: float = 0.6,
    ) -> dict:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + settle_timeout
        after = before
        last_change = loop.time()
        while True:
            current = self._snapshot_player_slots()
            now = loop.time()
            if current != after:
                after, last_change = current, now
            if now >= deadline or (after != before and now - last_change >= 0.15):
                break
            await asyncio.sleep(min(0.05, deadline - now))

        def slot_state(slot: int) -> _SlotState | None:
            return _slot_state(self.client.inventory.player_slots[slot])

        dropped_slots = dropped_items = 0
        pending_updates = {}
        for slot, item in after.items():
            previous = before.get(slot)
            amount_dropped = 0
            if previous is None or previous[:3] != item[:3]:
                if slot_state(slot) == item and (await self.client.drop_slot(slot, drop_all=True))["ok"]:
                    amount_dropped = item[3]
            else:
                for _ in range(item[3] - previous[3]):
                    current_item = slot_state(slot)
                    if (
                        current_item is None or current_item[:3] != item[:3]
                        or not previous[3] < current_item[3] <= item[3]
                    ):
                        break
                    if not (await self.client.drop_slot(slot, drop_all=False))["ok"]:
                        break
                    amount_dropped += 1
            if amount_dropped:
                dropped_slots += 1
                dropped_items += amount_dropped
                pending_updates[slot] = item, item[3] - amount_dropped

        # ConfirmTransaction can arrive before SetSlot. Let those updates land
        # before the next claim batch takes its baseline and checks free space.
        deadline = loop.time() + min(0.15, settle_timeout)
        while pending_updates:
            pending_updates = {
                slot: (item, count) for slot, (item, count) in pending_updates.items()
                if (current_item := slot_state(slot)) is not None
                and current_item[:3] == item[:3] and current_item[3] > count
            }
            remaining = deadline - loop.time()
            if not pending_updates or remaining <= 0:
                break
            await asyncio.sleep(min(0.025, remaining))
        return {"dropped_slots": dropped_slots, "dropped_items": dropped_items}

    def _plan_preset_choices(
        self, quest: _QuestConfig, preset: dict, *, preset_only: bool = False,
    ) -> tuple[dict[int, int], str | None]:
        choices = {}
        unmatched = False
        for reward in quest.rewards:
            if reward.reward_id != _CHOICE:
                continue
            if not preset_only and (quest.id, reward.index) in self.selected_choices:
                unmatched |= self._choice_selection(quest, reward) is None
                continue
            resolved = self._resolve_preset_choice(preset, quest, reward)
            if resolved["status"] == "conflict":
                return {}, "conflict"
            selection = resolved["selection"]
            if selection is None or (preset_only and resolved["status"] not in ("exact", "relocated", "rule")):
                unmatched = True
            else:
                choices[reward.index] = selection
        return choices, "unmatched" if unmatched else None

    async def _send_preset_claims(
        self, quest_ids: list[str], preset_choices: dict[str, dict[int, int]], auto_choice_ids: set[str],
    ) -> int:
        applied = 0
        changed = False
        # The automatic action is only needed for quests with unresolved choices.
        # Group adjacent quests to keep the original claim order.
        for automatic, group in groupby(quest_ids, key=auto_choice_ids.__contains__):
            ids = list(group)
            for start in range(0, len(ids), _ACTION_BATCH_SIZE):
                batch = ids[start:start + _ACTION_BATCH_SIZE]
                for quest_id in batch:
                    for reward_id, selection in preset_choices.get(quest_id, {}).items():
                        if self.selected_choices.get((quest_id, reward_id)) != selection:
                            changed |= await self._send_choice(quest_id, reward_id, selection)
                            applied += 1
                await self._send_action(2 if automatic else 0, batch)
        if changed:
            self._emit()
        return applied

    async def _claim(
        self, quest_ids: list[str], *, force: bool, force_choice: bool, drop_after_claim: bool = False,
        preset_choices: dict[str, dict[int, int]] | None = None, auto_choice_ids: set[str] | None = None,
    ) -> dict:
        preset_counts = {}
        if preset_choices is None:
            needed = self.estimate_required_slots(quest_ids)
        else:
            needed = sum(
                self._estimate_quest_slots(quest, preset_choices.get(quest_id))
                for quest_id in quest_ids if (quest := self.quests.get(quest_id)) is not None
            )
            preset_counts["preset_applied_count"] = 0
        free = self.client.inventory.free_player_slots()
        drop_counts = {"dropped_slots": 0, "dropped_items": 0}
        if quest_ids and not force and (free == 0 if drop_after_claim else needed > free):
            return {
                "ok": False, "error": "Insufficient free inventory slots", "code": "inventory_full",
                "needed_slots": needed, "free_slots": free, **drop_counts, **preset_counts,
            }
        before = self._snapshot_player_slots() if drop_after_claim and quest_ids else None
        if preset_choices is None:
            await self._send_action(2 if force_choice else 0, quest_ids)
        else:
            preset_counts["preset_applied_count"] = await self._send_preset_claims(
                quest_ids, preset_choices, auto_choice_ids or set(),
            )
        if before is not None:
            drop_counts = await self._drop_inventory_delta(before)
        return {
            "ok": True, "claimed_ids": quest_ids, "needed_slots": needed, "free_slots": free,
            **drop_counts, **preset_counts,
        }

    async def claim_quest(
        self, quest_id: str, *, force: bool = False, force_choice: bool = False, drop_after_claim: bool = False,
        preset: dict | None = None,
    ) -> dict:
        async with self._op_lock:
            quest_id = _resolve_id(self.quests, quest_id)
            quest = self.quests.get(quest_id)
            if quest is None:
                return {"ok": False, "error": "Quest not found"}
            if not self.can_claim(quest):
                return {"ok": False, "error": "Quest is not claimable"}
            preset_claim = {}
            if preset is None:
                unselected = self.has_unselected_choice(quest)
            else:
                choices, issue = self._plan_preset_choices(quest, preset)
                if issue == "conflict":
                    return {
                        "ok": False, "error": "Bound preset item no longer exists in this quest's choices",
                        "code": "preset_conflict", "skipped_conflict_count": 1,
                    }
                unselected = issue == "unmatched"
                preset_claim = {
                    "preset_choices": {quest_id: choices},
                    "auto_choice_ids": {quest_id} if unselected and force_choice else set(),
                }
            if unselected and not force_choice:
                return {
                    "ok": False, "error": "Choice reward must be selected first",
                    "code": "choice_required",
                }
            return await self._claim(
                [quest_id], force=force, force_choice=force_choice, drop_after_claim=drop_after_claim,
                **preset_claim,
            )

    async def claim_all(
        self, *, force: bool = False, force_choice: bool = True, chapter_id: str | None = None,
        drop_after_claim: bool = False, preset: dict | None = None, preset_only: bool = False,
    ) -> dict:
        if preset_only and preset is None:
            return {"ok": False, "error": "No choice preset is bound to this instance", "code": "no_preset"}
        async with self._op_lock:
            if chapter_id is None:
                candidates = self.quests
            else:
                chapter = self.chapters.get(_resolve_id(self.chapters, chapter_id))
                candidates = {
                    quest_id: self.quests[quest_id]
                    for quest_id in (chapter.quest_ids if chapter is not None else ())
                    if quest_id in self.quests
                }
            preset_counts = {}
            preset_claim = {}
            preset_choices = None
            if preset is None:
                quest_ids = [
                    quest_id for quest_id, quest in candidates.items()
                    if self.can_claim(quest) and (force_choice or not self.has_unselected_choice(quest))
                ]
            else:
                quest_ids = []
                preset_choices = {}
                auto_choice_ids = set()
                skipped_unmatched = skipped_conflict = 0
                for quest_id, quest in candidates.items():
                    if not self.can_claim(quest):
                        continue
                    if preset_only and not any(reward.reward_id == _CHOICE for reward in quest.rewards):
                        continue
                    choices, issue = self._plan_preset_choices(quest, preset, preset_only=preset_only)
                    if issue == "conflict":
                        skipped_conflict += 1
                        continue
                    if issue == "unmatched":
                        if preset_only or not force_choice:
                            skipped_unmatched += 1
                            continue
                        auto_choice_ids.add(quest_id)
                    quest_ids.append(quest_id)
                    if choices:
                        preset_choices[quest_id] = choices
                preset_claim = {"preset_choices": preset_choices, "auto_choice_ids": auto_choice_ids}
                preset_counts = {"skipped_unmatched_count": skipped_unmatched, "skipped_conflict_count": skipped_conflict}
            if not drop_after_claim:
                result = await self._claim(quest_ids, force=force, force_choice=force_choice, **preset_claim)
                return {**result, **preset_counts}

            estimates = [
                self._estimate_quest_slots(
                    candidates[quest_id], preset_choices.get(quest_id) if preset_choices is not None else None,
                )
                for quest_id in quest_ids
            ]
            result = {
                "ok": True,
                "claimed_ids": [],
                "needed_slots": sum(estimates),
                "free_slots": self.client.inventory.free_player_slots(),
                "dropped_slots": 0,
                "dropped_items": 0,
                **preset_counts,
            }
            if preset is not None:
                result["preset_applied_count"] = 0
            start = 0
            while start < len(quest_ids):
                free = self.client.inventory.free_player_slots()
                max_batch = max(1, min(_DROP_CLAIM_BATCH_SIZE, free))
                end, needed_slots = start, 0
                while end < len(quest_ids) and end - start < max_batch:
                    slots = estimates[end]
                    if end > start and needed_slots + slots > free:
                        break
                    needed_slots += slots
                    end += 1
                batch = await self._claim(
                    quest_ids[start:end], force=force, force_choice=force_choice, drop_after_claim=True,
                    **preset_claim,
                )
                if preset is not None:
                    result["preset_applied_count"] += batch["preset_applied_count"]
                if not batch["ok"]:
                    result.update(ok=False, error=batch["error"], code=batch["code"], free_slots=batch["free_slots"])
                    break
                result["claimed_ids"].extend(batch["claimed_ids"])
                result["dropped_slots"] += batch["dropped_slots"]
                result["dropped_items"] += batch["dropped_items"]
                start = end
            return result
