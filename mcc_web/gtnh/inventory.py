"""Player and container inventory state for Minecraft 1.7.10."""

from __future__ import annotations

import asyncio
import math
import sys
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .catalog import ItemCatalog
from .protocol import (
    PLAY_C2S_CLICK_WINDOW,
    PLAY_C2S_CONFIRM_TRANSACTION,
    PLAY_C2S_HELD_ITEM_CHANGE,
    PLAY_C2S_PLAYER_BLOCK_PLACEMENT,
    ItemStack,
    ItemWireFormat,
    build_click_window,
    build_confirm_transaction,
    build_held_item_change,
    build_player_block_placement,
)

SendPacket = Callable[[int, bytes], Awaitable[None]]

_PLAYER_SLOT_COUNT = 45
_STORAGE_START = 9
_HOTBAR_START = 36
_HOTBAR_SIZE = 9
_MAX_ACTION_ID = 32767


async def _await_future_with_timeout(waiter: asyncio.Future[bool], timeout: float) -> bool:
    """Await a Future with a timeout while preserving task cancellation on Python 3.10/3.11."""
    loop = asyncio.get_running_loop()

    def _on_timeout() -> None:
        if not waiter.done():
            waiter.set_exception(asyncio.TimeoutError())

    handle = loop.call_later(timeout, _on_timeout)
    try:
        return await waiter
    finally:
        handle.cancel()
        if waiter.done() and not waiter.cancelled():
            waiter.exception()


class InventoryManager:
    def __init__(self, catalog: ItemCatalog | None = None) -> None:
        self.player_slots: list[ItemStack | None] = [None] * _PLAYER_SLOT_COUNT
        self.offhand_item: ItemStack | None = None
        self.cursor_item: ItemStack | None = None
        self.held_slot = 0
        self.open_window_id = 0
        self.open_window_type: int | None = None
        self.open_window_title = ""
        self.open_window_slot_count = 0
        self.open_window_slots: list[ItemStack | None] = []
        self.open_window_player_map: dict[int, int] = {}
        self._explicit_player_slot_map = False
        self.item_registry: dict[int, str] = {}
        self.item_format = ItemWireFormat()
        self.catalog = catalog
        self._next_action_id = 1
        self._op_lock = asyncio.Lock()
        self._pending_tx: dict[tuple[int, int], asyncio.Future[bool]] = {}

    def bind_item_registry(self, registry: dict[int, str]) -> None:
        if not registry:
            registry.update(self.item_registry)
        self.item_registry = registry

    def update_item_registry(self, items: Mapping[int, str]) -> None:
        self.item_registry.update((item_id, sys.intern(name)) for item_id, name in items.items())

    def _resolve_container_slot_count(self, total_slots: int) -> int:
        if 0 < self.open_window_slot_count <= total_slots:
            return self.open_window_slot_count
        player_section = _PLAYER_SLOT_COUNT - _STORAGE_START
        if total_slots >= player_section:
            return total_slots - player_section
        return total_slots

    def on_window_items(self, window_id: int, items: list[ItemStack | None]) -> None:
        if window_id == 0:
            slots = items[:_PLAYER_SLOT_COUNT]
            self.player_slots = slots + [None] * (_PLAYER_SLOT_COUNT - len(slots))
            self.offhand_item = items[_PLAYER_SLOT_COUNT] if len(items) > _PLAYER_SLOT_COUNT else None
        elif window_id == self.open_window_id:
            # Mods can put the player slots at either end of a container.
            self.open_window_slots = list(items)
            if not self._explicit_player_slot_map and window_id > 0:
                container_count = self._resolve_container_slot_count(len(items))
                player_section = len(items) - container_count
                if player_section == _PLAYER_SLOT_COUNT - _STORAGE_START:
                    self.open_window_player_map = {
                        container_count + offset: _STORAGE_START + offset
                        for offset in range(player_section)
                    }
            for container_slot, player_slot in self.open_window_player_map.items():
                if 0 <= container_slot < len(items) and 0 <= player_slot < _PLAYER_SLOT_COUNT:
                    self.player_slots[player_slot] = items[container_slot]

    def on_set_slot(self, window_id: int, slot: int, item: ItemStack | None) -> None:
        if window_id == -1 and slot == -1:
            self.cursor_item = item
        elif window_id == 0:
            if 0 <= slot < _PLAYER_SLOT_COUNT:
                self.player_slots[slot] = item
            elif slot == _PLAYER_SLOT_COUNT:
                self.offhand_item = item
        elif window_id == self.open_window_id and slot >= 0:
            if slot >= len(self.open_window_slots):
                self.open_window_slots.extend([None] * (slot + 1 - len(self.open_window_slots)))
            self.open_window_slots[slot] = item
            player_slot = self.open_window_player_map.get(slot)
            if player_slot is not None and 0 <= player_slot < _PLAYER_SLOT_COUNT:
                self.player_slots[player_slot] = item

    def on_open_window(
        self,
        window_id: int,
        title: str,
        slot_count: int,
        *,
        window_type: int | None = None,
        player_slot_map: dict[int, int] | None = None,
    ) -> None:
        if self.open_window_id != window_id:
            self.on_close_window(self.open_window_id)
        self.open_window_id = window_id
        self.open_window_type = window_type
        self.open_window_title = title
        self.open_window_slot_count = max(0, int(slot_count))
        self.open_window_slots = [None] * self.open_window_slot_count
        self.open_window_player_map = dict(player_slot_map) if player_slot_map else {}
        self._explicit_player_slot_map = player_slot_map is not None

    def on_close_window(self, window_id: int) -> None:
        if window_id == self.open_window_id:
            self.open_window_id = 0
            self.open_window_type = None
            self.open_window_title = ""
            self.open_window_slot_count = 0
            self.open_window_slots = []
            self.open_window_player_map = {}
            self._explicit_player_slot_map = False
        for key in list(self._pending_tx):
            if key[0] == window_id:
                confirmation = self._pending_tx.pop(key)
                if not confirmation.done():
                    confirmation.set_result(False)

    def on_held_item_change(self, slot: int) -> None:
        if 0 <= slot < _HOTBAR_SIZE:
            self.held_slot = slot

    def on_confirm_transaction(self, window_id: int, action_number: int, accepted: bool) -> None:
        confirmation = self._pending_tx.get((window_id, action_number))
        if confirmation is not None and not confirmation.done():
            confirmation.set_result(accepted)

    def reset(self) -> None:
        self.player_slots = [None] * _PLAYER_SLOT_COUNT
        self.offhand_item = None
        self.cursor_item = None
        self.held_slot = 0
        self.open_window_id = 0
        self.open_window_type = None
        self.open_window_title = ""
        self.open_window_slot_count = 0
        self.open_window_slots = []
        self.open_window_player_map = {}
        self._explicit_player_slot_map = False
        self.item_format = ItemWireFormat()
        self._next_action_id = 1
        for confirmation in self._pending_tx.values():
            if not confirmation.done():
                confirmation.set_result(False)
        self._pending_tx.clear()

    def free_player_slots(self) -> int:
        return self.player_slots[_STORAGE_START:_PLAYER_SLOT_COUNT].count(None)

    def held_item(self) -> ItemStack | None:
        return self.player_slots[_HOTBAR_START + self.held_slot]

    def slot_to_dict(self, slot_index: int, stack: ItemStack | None) -> dict:
        if stack is None:
            return {
                "slot": slot_index,
                "empty": True,
                "item_id": None,
                "registry": None,
                "count": 0,
                "damage": 0,
                "name": "",
                "mod_id": "",
                "tooltip": [],
                "stack_limit": 0,
                "durability": 0,
                "icon_key": "",
                "has_icon": False,
                "nbt": None,
            }

        item = stack.to_dict()
        registry = self.item_registry.get(stack.item_id)
        if self.catalog is None:
            display = {
                "registry": registry or f"id:{stack.item_id}",
                "name": registry or f"Item #{stack.item_id}",
                "mod_id": registry.split(":", 1)[0] if registry and ":" in registry else "unknown",
                "tooltip": [],
                "stack_limit": 64,
                "durability": 0,
                "icon_key": "",
                "has_icon": False,
            }
        else:
            display = self.catalog.resolve_display(
                registry, stack.damage, item["nbt"], item_id=stack.item_id,
            )

        return {
            "slot": slot_index,
            "empty": False,
            **item,
            "registry": display["registry"],
            "name": display["name"],
            "name_en": display.get("name_en", ""),
            "name_zh": display.get("name_zh", ""),
            "mod_id": display["mod_id"],
            "tooltip": display["tooltip"],
            "stack_limit": display["stack_limit"],
            "durability": display["durability"],
            "icon_key": display["icon_key"],
            "has_icon": display["has_icon"],
        }

    def snapshot(self) -> dict:
        return {
            "held_slot": self.held_slot,
            "free_slots": self.free_player_slots(),
            "open_window_id": self.open_window_id,
            "open_window_title": self.open_window_title,
            "cursor": self.slot_to_dict(-1, self.cursor_item) if self.cursor_item else None,
            "armor": self._slot_group(5, _STORAGE_START),
            "offhand": self.slot_to_dict(_PLAYER_SLOT_COUNT, self.offhand_item),
            "main": self._slot_group(_STORAGE_START, _HOTBAR_START),
            "hotbar": self._slot_group(_HOTBAR_START, _PLAYER_SLOT_COUNT),
            "crafting": self._slot_group(0, 5),
            "open_window_slots": [
                self.slot_to_dict(index, stack)
                for index, stack in enumerate(self.open_window_slots)
            ],
        }

    def container_snapshot(
        self, *, active: bool = False, coords: Mapping[str, int] | None = None,
    ) -> dict:
        cursor = self.slot_to_dict(-1, self.cursor_item) if self.cursor_item else None
        if not active or self.open_window_id <= 0:
            return {
                "open": False,
                "window_id": None,
                "window_type": None,
                "title": "",
                "slot_count": 0,
                "container_slots": [],
                "player_slots": [],
                "cursor": cursor,
                "coords": None,
            }
        total = len(self.open_window_slots)
        container_count = self._resolve_container_slot_count(total)
        container_slots = [
            self.slot_to_dict(index, self.open_window_slots[index])
            for index in range(container_count)
        ]
        if total > container_count:
            player_slots = [
                self.slot_to_dict(index, self.open_window_slots[index])
                for index in range(container_count, total)
            ]
        else:
            player_slots = [
                self.slot_to_dict(container_count + offset, self.player_slots[_STORAGE_START + offset])
                for offset in range(_PLAYER_SLOT_COUNT - _STORAGE_START)
            ]
        return {
            "open": True,
            "window_id": self.open_window_id,
            "window_type": self.open_window_type,
            "title": self.open_window_title,
            "slot_count": container_count,
            "container_slots": container_slots,
            "player_slots": player_slots,
            "cursor": cursor,
            "coords": dict(coords) if coords is not None else None,
        }

    def _slot_group(self, start: int, end: int) -> list[dict]:
        return [self.slot_to_dict(index, self.player_slots[index]) for index in range(start, end)]

    async def click_slot(
        self,
        send_packet: SendPacket,
        slot: int,
        *,
        button: int = 0,
        mode: int = 0,
        window_id: int = 0,
        wait_confirm: bool = True,
        timeout: float = 3.0,
    ) -> dict:
        async with self._op_lock:
            return await self._click_slot_locked(
                send_packet, slot, button=button, mode=mode, window_id=window_id,
                wait_confirm=wait_confirm, timeout=timeout,
            )

    async def _click_slot_locked(
        self,
        send_packet: SendPacket,
        slot: int,
        *,
        button: int = 0,
        mode: int = 0,
        window_id: int = 0,
        wait_confirm: bool = True,
        timeout: float = 3.0,
    ) -> dict:
        action_number = self._next_action_id
        self._next_action_id = action_number % _MAX_ACTION_ID + 1
        slots = self.player_slots if window_id == 0 else self.open_window_slots
        clicked_item = None
        # The packet carries the predicted click result; drop clicks return no stack.
        if mode in (0, 1) and window_id in (0, self.open_window_id):
            if window_id == 0 and slot == _PLAYER_SLOT_COUNT:
                clicked_item = self.offhand_item
            elif 0 <= slot < len(slots):
                clicked_item = slots[slot]

        key = (window_id, action_number)
        confirmation = asyncio.get_running_loop().create_future()
        self._pending_tx[key] = confirmation
        result = {"window_id": window_id, "slot": slot, "action_number": action_number}
        try:
            await send_packet(
                PLAY_C2S_CLICK_WINDOW,
                build_click_window(
                    window_id, slot, button, action_number, mode, clicked_item, item_format=self.item_format
                ),
            )
            if not wait_confirm:
                return {**result, "ok": True, "accepted": None}
            try:
                accepted = await _await_future_with_timeout(confirmation, timeout)
            except asyncio.TimeoutError:
                return {**result, "ok": False, "accepted": None, "error": "Transaction timed out"}

            if self._pending_tx.get(key) is not confirmation:
                return {**result, "ok": False, "accepted": False, "error": "Window closed"}
            if not accepted:
                await send_packet(
                    PLAY_C2S_CONFIRM_TRANSACTION,
                    build_confirm_transaction(window_id, action_number, False),
                )
                return {**result, "ok": False, "accepted": False, "error": "Transaction rejected"}
            return {**result, "ok": True, "accepted": True}
        finally:
            if self._pending_tx.get(key) is confirmation:
                del self._pending_tx[key]
            if not confirmation.done():
                confirmation.cancel()

    def _get_player_slot(self, slot: int) -> ItemStack | None:
        if slot == _PLAYER_SLOT_COUNT:
            return self.offhand_item
        return self.player_slots[slot]

    async def swap_or_move(self, send_packet: SendPacket, from_slot: int, to_slot: int) -> dict:
        self._validate_player_slot(from_slot)
        self._validate_player_slot(to_slot)
        if from_slot == to_slot:
            raise ValueError("Source and destination slots must differ")

        async with self._op_lock:
            had_to_item = self._get_player_slot(to_slot) is not None
            had_cursor = self.cursor_item is not None
            result = await self._click_slot_locked(send_packet, from_slot)
            if not result["ok"]:
                return result
            result = await self._click_slot_locked(send_packet, to_slot)
            if result["ok"] and (self.cursor_item is not None or (had_to_item and not had_cursor)):
                result = await self._click_slot_locked(send_packet, from_slot)
            return result

    async def select_hotbar(self, send_packet: SendPacket, hotbar_index: int) -> dict:
        if not 0 <= hotbar_index < _HOTBAR_SIZE:
            raise ValueError(f"Hotbar index must be between 0 and {_HOTBAR_SIZE - 1}")
        async with self._op_lock:
            self.held_slot = hotbar_index
            await send_packet(PLAY_C2S_HELD_ITEM_CHANGE, build_held_item_change(hotbar_index))
            return {"ok": True, "held_slot": self.held_slot}

    async def drop_slot(self, send_packet: SendPacket, slot: int, *, drop_all: bool = False) -> dict:
        self._validate_player_slot(slot)
        return await self.click_slot(send_packet, slot, button=int(drop_all), mode=4)

    async def use_held_item(self, send_packet: SendPacket) -> dict:
        async with self._op_lock:
            await send_packet(
                PLAY_C2S_PLAYER_BLOCK_PLACEMENT,
                build_player_block_placement(held_item=self.held_item(), item_format=self.item_format),
            )
            return {"ok": True}

    async def shift_click_window_slot(
        self, send_packet: SendPacket, window_id: int, slot: int, timeout: float = 3.0,
    ) -> dict:
        return await self.click_slot(send_packet, slot, mode=1, window_id=window_id, timeout=timeout)

    @staticmethod
    def _validate_player_slot(slot: int) -> None:
        if not 0 <= slot <= _PLAYER_SLOT_COUNT:
            raise ValueError(f"Player slot must be between 0 and {_PLAYER_SLOT_COUNT}")


def validate_open_container_args(
    x: Any, y: Any, z: Any, direction: Any, timeout: Any,
) -> tuple[int, int, int, int, float] | dict[str, Any]:
    if any(isinstance(v, bool) for v in (x, y, z, direction, timeout)):
        return {"ok": False, "code": "invalid_args", "error": "Invalid container arguments", "open": False}
    try:
        ix, iy, iz, idir = int(x), int(y), int(z), int(direction)
        fto = float(timeout)
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "code": "invalid_args", "error": "Invalid container arguments", "open": False}
    if not 0 <= iy <= 255:
        return {"ok": False, "code": "invalid_args", "error": "Block Y must be between 0 and 255", "open": False}
    if not (-2147483648 <= ix <= 2147483647 and -2147483648 <= iz <= 2147483647):
        return {"ok": False, "code": "invalid_args", "open": False,
                "error": "Block X and Z must fit in a signed 32-bit integer"}
    if not 0 <= idir <= 5:
        return {"ok": False, "code": "invalid_args", "error": "Direction must be between 0 and 5", "open": False}
    if not math.isfinite(fto) or fto <= 0.0:
        return {"ok": False, "code": "invalid_args", "error": "Timeout must be a positive number", "open": False}
    return ix, iy, iz, idir, fto


def validate_click_container_args(slot: Any, button: Any, mode: Any) -> dict[str, Any] | None:
    if isinstance(mode, bool) or not isinstance(mode, int) or mode not in (0, 1):
        return {"ok": False, "code": "invalid_mode",
                "error": "Container click mode must be 0 (normal) or 1 (shift-click)"}
    if isinstance(button, bool) or not isinstance(button, int) or button not in (0, 1):
        return {"ok": False, "code": "invalid_button", "error": "Button must be 0 (left) or 1 (right)"}
    if isinstance(slot, bool) or not isinstance(slot, int):
        return {"ok": False, "code": "invalid_slot", "error": "Slot must be an integer"}
    return None
