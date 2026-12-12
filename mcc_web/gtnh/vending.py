"""Client-side state and operations for the GTNH vending machine."""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from copy import deepcopy
from uuid import UUID

from .client import GtnhClient
from .modularui import (
    MODULARUI_CHANNEL,
    SYNC_VALUE_ID,
    CloseGuiPacket,
    OpenGuiPacket,
    SyncHandlerPacket,
    build_close_gui_c2s,
    build_enum_sync_payload,
    build_sync_handler_c2s,
    decode_bool_sync_value,
    decode_int_sync_value,
    parse_modularui_s2c,
)
from .nbt import (
    NbtByte,
    NbtCompound,
    NbtInt,
    NbtString,
    PacketAssembler,
    PacketAssembly,
    read_nbt_from_buffer,
    read_uuid_pair,
    write_nbt_to_buffer,
    write_uuid_pair,
)
from .protocol import BufferReader, BufferWriter, ItemStack
from .shared_store import SharedServerData

VM_NET_CHAN = "VM_NET_CHAN"
# GTNH VendingMachine ModularUI2 container layout (144 slots total):
#   0..7     -> inputItems (8 input slots, 2x4 grid)
#   8..107   -> outputItems (100 output / dispenser tray slots)
#   108..143 -> playerInventory (36 player inventory slots)
INPUT_SLOT_START = 0
INPUT_SLOT_END = 8
OUTPUT_SLOT_START = 8
OUTPUT_SLOT_END = 108
PLAYER_SLOT_START = 108
TOTAL_WINDOW_SLOTS = 144
# ModularUI2 bindPlayerInventory binds InventoryPlayer.mainInventory[0..35]:
#   108..116 -> hotbar (player_slots 36..44)
#   117..143 -> main inventory (player_slots 9..35)
VENDING_PLAYER_SLOT_MAP: dict[int, int] = {
    **{PLAYER_SLOT_START + i: 36 + i for i in range(9)},
    **{PLAYER_SLOT_START + i: i for i in range(9, 36)},
}

CURRENCY_LABELS_ZH = {
    "adventure": "冒险币",
    "bees": "蜜蜂币",
    "blood": "血魔法币",
    "chemist": "化学家币",
    "cook": "厨师币",
    "darkWizard": "黑魔法师币",
    "farmer": "农夫币",
    "flower": "园丁币",
    "forestry": "林业币",
    "smith": "铁匠币",
    "space": "航天币",
    "survivor": "幸存者币",
    "technician": "技师币",
    "witch": "女巫币",
}
CURRENCY_TYPES = tuple(CURRENCY_LABELS_ZH)

COIN_DENOMINATIONS = {"": 1, "I": 10, "II": 100, "III": 1000, "IV": 10000}
_COIN_ITEMS = {
    f"dreamcraft:Coin{currency[0].upper()}{currency[1:]}{suffix}"
    for currency in CURRENCY_TYPES
    for suffix in COIN_DENOMINATIONS
}
_WALLET_IDS = {"personal": 0, "team": 1}
_PANEL = "MTEMultiBlockBase"
_BULK_SYNC = "vendingmachine:bulk_sync"
_TRADE_DB_SYNC = "vendingmachine:tradedb_sync"
_AVAILABLE_TRADE_SYNC = "vendingmachine:availabletrade_sync"
_TRADE_NOTIFICATION = "vendingmachine:trade_notification"
_TRADE_REQUEST = "vendingmachine:traderequest_sync"
_COIN_DEPOSIT = "vendingmachine:coin_deposit"
_RESET_VMUSER = "vendingmachine:reset_vmuser"
_AUTO_BUY_TIMEOUT = 5.0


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
_OUTPUT_FLUSH_THRESHOLD = 60

DEFAULT_AUTO_BUY_CONFIG = {
    "enabled": False,
    "wallet_mode": "personal",
    "drop_output": False,
    "poll_interval_seconds": 300,
    "min_coin_reserve": 0,
    "targets": [],
}


def _config_int(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    if isinstance(value, float) and not value.is_integer():
        return default
    try:
        return int(value)
    except (ValueError, OverflowError):
        return default


def _config_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (str, int)):
        text = str(value).strip().lower()
        if text in {"true", "on", "yes", "1"}:
            return True
        if text in {"false", "off", "no", "0"}:
            return False
    return default


def normalize_auto_buy_config(raw: dict | None) -> dict:
    config = {**DEFAULT_AUTO_BUY_CONFIG, **(raw if isinstance(raw, dict) else {})}
    wallet_mode = config["wallet_mode"]
    wallet_mode = wallet_mode.strip().lower() if isinstance(wallet_mode, str) else ""
    targets = []
    seen = set()
    if isinstance(config["targets"], list):
        for target in config["targets"]:
            if not isinstance(target, dict) or not isinstance(target.get("trade_group_id"), str):
                continue
            try:
                group_id = str(UUID(target["trade_group_id"].strip()))
            except ValueError:
                continue
            order = _config_int(target.get("order", 0), -1)
            key = (group_id, order)
            if not 0 <= order <= 0x7fffffff or key in seen:
                continue
            seen.add(key)
            label = target.get("label")
            targets.append({
                "trade_group_id": group_id,
                "order": order,
                "enabled": _config_bool(target.get("enabled"), True),
                "max_per_cycle": max(0, min(64, _config_int(target.get("max_per_cycle"), 0))),
                "label": label.strip() if isinstance(label, str) else "",
            })
    return {
        "enabled": _config_bool(config["enabled"], False),
        "wallet_mode": wallet_mode if wallet_mode in _WALLET_IDS else "personal",
        "drop_output": _config_bool(config["drop_output"], False),
        "poll_interval_seconds": max(60, min(3600, _config_int(config["poll_interval_seconds"], 300))),
        "min_coin_reserve": max(0, _config_int(config["min_coin_reserve"], 0)),
        "targets": targets,
    }


def _compounds(tag: NbtCompound, key: str) -> list[NbtCompound]:
    return [item for item in tag.get_list(key).items if isinstance(item, NbtCompound)]


def _trade_details(trade: NbtCompound, order: int) -> dict:
    display_item = trade.get("displayItem")
    return {
        "order": order,
        "display_item": display_item.to_python() if isinstance(display_item, NbtCompound) else None,
        "from_currency": [
            {"type": cost.get_str("type"), "value": cost.get_int("value")}
            for cost in _compounds(trade, "fromCurrency")
        ],
        "from_items": [item.to_python() for item in _compounds(trade, "fromItems")],
        "non_consumed_items": [item.to_python() for item in _compounds(trade, "nonConsumedItems")],
        "to_items": [item.to_python() for item in _compounds(trade, "toItems")],
    }


def _matches_search(trade: dict, search: str) -> bool:
    terms = [trade["category"], trade["trade_group_id"]]
    for cost in trade["from_currency"]:
        terms.extend((cost["type"], CURRENCY_LABELS_ZH.get(cost["type"], "")))
    if trade["display_item"]:
        terms.append(str(trade["display_item"]))
    for key in ("from_items", "non_consumed_items", "to_items"):
        terms.extend(str(item) for item in trade[key])
    return any(search in term.casefold() for term in terms)


def _position_payload(coords: dict[str, int]) -> NbtCompound:
    return NbtCompound({key: NbtInt(coords[key]) for key in ("dim", "x", "y", "z")})


def _same_item(first: ItemStack, second: ItemStack) -> bool:
    return (
        first.item_id == second.item_id and first.damage == second.damage and first.nbt == second.nbt
    )


def _face_toward_player(
    bx: int, by: int, bz: int, px: float, eye_y: float, pz: float
) -> int:
    """Choose the Minecraft block face (0..5) pointing back toward the player's eyes."""
    dx = px - (bx + 0.5)
    dy = eye_y - (by + 0.5)
    dz = pz - (bz + 0.5)
    ax, ay, az = abs(dx), abs(dy), abs(dz)
    if ax >= ay and ax >= az:
        return 5 if dx >= 0 else 4  # +X East, -X West
    if az >= ax and az >= ay:
        return 3 if dz >= 0 else 2  # +Z South, -Z North
    return 1 if dy >= 0 else 0  # +Y Top, -Y Bottom


def _candidate_blocks_near_player(
    px: float, eye_y: float, pz: float, yaw: float, pitch: float, max_candidates: int = 24
) -> list[tuple[int, int, int]]:
    """Order nearby block coordinates prioritizing the player's look ray and front hemisphere."""
    yaw_rad = math.radians(yaw)
    pitch_rad = math.radians(pitch)
    fx = -math.sin(yaw_rad) * math.cos(pitch_rad)
    fy = -math.sin(pitch_rad)
    fz = math.cos(yaw_rad) * math.cos(pitch_rad)
    horiz_x = -math.sin(yaw_rad)
    horiz_z = math.cos(yaw_rad)

    seen: set[tuple[int, int, int]] = set()
    ordered: list[tuple[int, int, int]] = []
    feet_x, feet_y, feet_z = math.floor(px), math.floor(eye_y - 1.62), math.floor(pz)

    def add(bx: int, by: int, bz: int) -> None:
        if by < 0 or by > 255:
            return
        if bx == feet_x and bz == feet_z and by in (feet_y, feet_y + 1):
            return
        key = (bx, by, bz)
        if key not in seen:
            seen.add(key)
            ordered.append(key)

    # 1. Trace the 3D look ray first (plus y±1 for the 3-block-tall Vending Machine controller).
    for step in range(2, 13):
        dist = step * 0.4
        bx = math.floor(px + fx * dist)
        by = math.floor(eye_y + fy * dist)
        bz = math.floor(pz + fz * dist)
        add(bx, by, bz)
        add(bx, by - 1, bz)
        add(bx, by + 1, bz)

    # 2. Fallback: nearby blocks around chest/eye height ranked by front alignment and proximity.
    ring: list[tuple[float, tuple[int, int, int]]] = []
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            for dy in (1, 0, 2, -1):
                bx, by, bz = feet_x + dx, feet_y + dy, feet_z + dz
                if (bx, by, bz) in seen or (dx == 0 and dz == 0 and dy in (0, 1)):
                    continue
                vx, vy, vz = (bx + 0.5) - px, (by + 0.5) - eye_y, (bz + 0.5) - pz
                dist = math.sqrt(vx * vx + vy * vy + vz * vz)
                if dist > 4.5 or dist < 0.3:
                    continue
                h_len = math.hypot(vx, vz) or 1.0
                align = (vx * horiz_x + vz * horiz_z) / h_len
                # Prefer blocks in front of the player, near eye/chest level, and close by.
                score = dist - align * 2.2 + abs(dy - 1) * 0.35
                ring.append((score, (bx, by, bz)))
    ring.sort(key=lambda item: item[0])
    for _, coords in ring:
        add(*coords)
        if len(ordered) >= max_candidates:
            break
    return ordered[:max_candidates]


class VendingManager:
    def __init__(self, client: GtnhClient, coords: dict[str, int] | None = None) -> None:
        self.client = client
        self.enabled: bool = getattr(client, "mode", "gtnh_interactive") == "gtnh_interactive"
        self.coords = dict(coords) if coords is not None else None
        self._local_trade_groups: dict[str, dict] = {}
        self._local_db_version: int | None = None
        self.available_trades: dict[tuple[str, int], dict] = {}
        self._available_synced_at: float | None = None
        self._available_synced_wall: float | None = None
        self._last_notification_at: float | None = None
        self._last_notified_trade_group_ids: list[str] = []
        self.team_size = 1
        self.db_synced = False

        self.session_open = False
        self.session_window_id: int | None = None
        self.session_network_id: int | None = None
        self.wallet_mode = "personal"
        self.has_team = False
        self.wallet_coins = dict.fromkeys(CURRENCY_TYPES, 0)
        self.me_coins = dict.fromkeys(CURRENCY_TYPES, 0)

        self._assembler = PacketAssembler()
        self._last_progress_emit = 0
        self._session_lock = asyncio.Lock()
        self._session_coords: dict[str, int] | None = None
        self._open_waiter: asyncio.Future[bool] | None = None
        self._saw_vm_sync = False
        self._ack_waiter: asyncio.Future[bool] | None = None
        self._outstanding_acks = 0
        self._disable_close_task: asyncio.Task[None] | None = None
        self._stopping = False

        self.auto_buy_config = normalize_auto_buy_config(None)
        self._auto_buy_wakeup = asyncio.Event()
        self._auto_buy_task: asyncio.Task[None] | None = None
        self._auto_buy_cancelling = False
        self._auto_buy_running_round = False
        self._auto_buy_owns_session = False
        self._auto_buy_next_check: float | None = None
        self._auto_buy_last_run_at: float | None = None
        self._auto_buy_last_result: str | None = None
        self._auto_buy_last_error: str | None = None
        self._auto_buy_total_bought = 0
        self._auto_buy_total_dropped_items = 0
        self._auto_buy_history: deque[dict] = deque(maxlen=20)

        client.register_channel_handler(VM_NET_CHAN, self._on_vm_packet)
        client.register_channel_handler(MODULARUI_CHANNEL, self._on_modularui_packet)
        client.register_online_hook(self.on_online)
        client.register_before_stop_hook(self._cleanup_before_stop)
        client.register_disconnect_hook(self._on_disconnect)
        client.register_window_open_hook(self._on_window_opened)
        client.register_window_close_hook(self._on_window_closed)
        client.register_window_slots_hook(self.on_window_slots_changed)
        client.register_dimension_change_hook(self._on_dimension_changed)

    @property
    def _shared_data(self) -> SharedServerData | None:
        return self.client._shared_data if self.enabled else None

    @property
    def trade_groups(self) -> dict[str, dict]:
        data = self._shared_data
        return data.trade_groups if data is not None else self._local_trade_groups

    @property
    def _db_version(self) -> int | None:
        data = self._shared_data
        return data.trade_db_version if data is not None else self._local_db_version

    @_db_version.setter
    def _db_version(self, version: int | None) -> None:
        data = self._shared_data
        if data is not None:
            data.trade_db_version = version
        else:
            self._local_db_version = version

    def _adopt_static_data(self, data: SharedServerData) -> None:
        if data.trade_db_version is None and not data.trade_groups:
            data.trade_groups.update(self._local_trade_groups)
            data.trade_db_version = self._local_db_version
        self._local_trade_groups.clear()
        self._local_db_version = None

    def set_coords(self, dim: int, x: int, y: int, z: int) -> dict[str, int]:
        self.coords = {"dim": dim, "x": x, "y": y, "z": z}
        self._wake_auto_buy()
        return dict(self.coords)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if not self.enabled:
            self._cancel_auto_buy()
            self._assembler = PacketAssembler()
            self._last_progress_emit = 0
            if self._auto_buy_owns_session:
                # The round owns both the GUI close and the currentUser reset.
                self._interrupt_session_waiters()
            else:
                network_id = self.session_network_id
                self._end_session()
                self._session_coords = None
                if network_id is not None and self.client.in_game_status == "online":
                    with suppress(RuntimeError):
                        loop = asyncio.get_running_loop()
                        self._disable_close_task = loop.create_task(self._close_unclaimed_gui(network_id))
            self.team_size = 1
            self._reset_wallet()
            self._clear_trade_db(release_shared=True)
        else:
            self.client.acquire_shared_data()
            self._wake_auto_buy()
            self._refresh_auto_buy_task()
        self._emit_summary()

    def on_online(self) -> None:
        if self._should_auto_buy():
            self._wake_auto_buy()
            self._refresh_auto_buy_task()
            self._emit_summary()

    def set_auto_buy_config(self, raw: dict | None) -> dict:
        self.auto_buy_config = normalize_auto_buy_config(raw)
        self._wake_auto_buy()
        self._refresh_auto_buy_task()
        self._emit_summary()
        return deepcopy(self.auto_buy_config)

    def get_auto_buy_status(self) -> dict:
        active = (
            self._should_auto_buy()
            and self._auto_buy_task is not None
            and not self._auto_buy_task.done()
            and not self._auto_buy_cancelling
        )
        deadline = self._auto_buy_next_check
        return {
            "config": deepcopy(self.auto_buy_config),
            "active": active,
            "running_round": self._auto_buy_running_round,
            "next_check_at": time.time() + max(0.0, deadline - time.monotonic())
            if active and deadline is not None else None,
            "last_run_at": self._auto_buy_last_run_at,
            "last_result": self._auto_buy_last_result,
            "last_error": self._auto_buy_last_error,
            "total_bought": self._auto_buy_total_bought,
            "total_dropped_items": self._auto_buy_total_dropped_items,
            "history": deepcopy(list(self._auto_buy_history)),
        }

    def _should_auto_buy(self) -> bool:
        return (
            self.enabled and self.auto_buy_config["enabled"]
            and not self._stopping and self.client.in_game_status == "online"
        )

    def _wake_auto_buy(self) -> None:
        self._auto_buy_next_check = time.monotonic()
        self._auto_buy_wakeup.set()

    def _cancel_auto_buy(self) -> asyncio.Task[None] | None:
        self._auto_buy_next_check = None
        task = self._auto_buy_task
        if task is not None and not task.done() and not self._auto_buy_cancelling:
            self._auto_buy_cancelling = True
            task.cancel()
        return task

    def _refresh_auto_buy_task(self) -> None:
        if not self._should_auto_buy():
            self._cancel_auto_buy()
        elif self._auto_buy_task is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._auto_buy_task = loop.create_task(self._auto_buy_loop())
            self._auto_buy_task.add_done_callback(self._auto_buy_task_done)

    def _auto_buy_task_done(self, task: asyncio.Task[None]) -> None:
        restart = self._auto_buy_cancelling
        self._auto_buy_task = None
        self._auto_buy_cancelling = False
        error = task.exception() if not task.cancelled() else None
        if error is None and restart:
            self._refresh_auto_buy_task()
        elif error is not None:
            self._auto_buy_last_error = str(error)
        self._emit_summary()

    def _auto_buy_delay(self) -> float:
        delay = self.auto_buy_config["poll_interval_seconds"]
        if self._available_synced_at is not None:
            now = time.monotonic()
            for target in self.auto_buy_config["targets"]:
                live = self.available_trades.get((target["trade_group_id"], target["order"]))
                if target["enabled"] and live and live["enabled"] and live["cooldown"] >= 0:
                    remaining = max(0.0, self._available_synced_at + live["cooldown"] - now)
                    delay = min(delay, remaining + 1.5)
        return max(1.0, delay)

    async def _auto_buy_loop(self) -> None:
        while self._should_auto_buy():
            self._auto_buy_wakeup.clear()
            if self._auto_buy_running_round:
                await self._auto_buy_wakeup.wait()
                continue
            deadline = self._auto_buy_next_check
            if deadline is None or deadline <= time.monotonic():
                await self._run_auto_buy_round()
            else:
                try:
                    await asyncio.wait_for(self._auto_buy_wakeup.wait(), timeout=deadline - time.monotonic())
                except asyncio.TimeoutError:
                    pass

    def _summary(self) -> dict:
        px, eye_y, pz = self.client.position
        return {
            "coords": dict(self.coords) if self.coords is not None else None,
            "player_pos": {
                "dim": self.client.dimension,
                "x": round(px, 2),
                "y": round(eye_y - 1.62, 2),
                "z": round(pz, 2),
                "yaw": round(getattr(self.client, "yaw", 0.0), 1),
                "pitch": round(getattr(self.client, "pitch", 0.0), 1),
            },
            "db_synced": self.db_synced,
            "sync_progress": self._assembler.progress,
            "session_open": self.session_open,
            "wallet_mode": self.wallet_mode,
            "has_team": self.has_team,
            "team_size": self.team_size,
            "auto_buy": self.get_auto_buy_status(),
            "free_slots": self.client.inventory.free_player_slots(),
            "wallet_coins": dict(self.wallet_coins),
            "me_coins": dict(self.me_coins),
            "output_items": [
                self.client.inventory.slot_to_dict(index, item) for index, item in self._output_slots()
            ],
        }

    def _emit_summary(self) -> None:
        self.client.emit_event("vending", self._summary())

    def _enrich_item(self, raw_item: dict | None) -> dict | None:
        if not isinstance(raw_item, dict):
            return None
        raw_item = deepcopy(raw_item)
        raw_id = raw_item.get("id")
        item_id = int(raw_id) if isinstance(raw_id, int) else None
        inventory = self.client.inventory
        registry = (
            inventory.item_registry.get(item_id)
            if item_id is not None
            else (str(raw_id) if isinstance(raw_id, str) and raw_id else None)
        )
        damage = int(raw_item.get("Damage", 0)) if isinstance(raw_item.get("Damage", 0), int) else 0
        count = int(raw_item.get("Count", 1)) if isinstance(raw_item.get("Count", 1), int) else 1
        nbt = raw_item.get("tag") if isinstance(raw_item.get("tag"), dict) else None
        if inventory.catalog is not None:
            display = inventory.catalog.resolve_display(registry, damage, nbt, item_id=item_id)
        else:
            display = {
                "registry": registry or (f"id:{item_id}" if item_id is not None else "unknown"),
                "meta": damage,
                "mod_id": registry.split(":", 1)[0] if registry and ":" in registry else "unknown",
                "name": registry or (f"Item #{item_id}" if item_id is not None else "Unknown Item"),
                "tooltip": [],
                "stack_limit": 64,
                "durability": 0,
                "icon_key": "",
                "has_icon": False,
            }
        return {
            **raw_item,
            **display,
            "count": count,
            "damage": damage,
            "oredict": str(raw_item.get("OreDict") or ""),
        }

    def snapshot(
        self, *, category: str | None = None, search: str = "", only_available: bool = False
    ) -> dict:
        search = search.strip().casefold()
        wallet_flag = f"tradable_now_{self.wallet_mode}"
        categories = set()
        total_trades = 0
        trades = []
        for group_id, group in self.trade_groups.items():
            group_category = group["category"]
            categories.add(group_category)
            total_trades += len(group["trades"])
            if category is not None and group_category != category:
                continue
            for entry in group["trades"]:
                live = self.available_trades.get((group_id, entry["order"]))
                if live is not None:
                    cooling_down = live["cooldown"] >= 0
                    synced_at = self._available_synced_wall
                    live = {
                        **live,
                        "available": live["enabled"] and live[wallet_flag],
                        "synced_at": synced_at,
                        "ready_at": synced_at + live["cooldown"] if cooling_down and synced_at is not None else None,
                        "remaining_in_window": max(0, self.team_size - live["cd_trade_count"])
                        if cooling_down else (max(1, self.team_size) if group["cooldown_base"] > 0 else None),
                    }
                if only_available and (live is None or not live["available"]):
                    continue
                enriched_to = [x for x in (self._enrich_item(i) for i in entry["to_items"]) if x is not None]
                enriched_display = self._enrich_item(entry["display_item"])
                if (
                    enriched_display is None
                    or enriched_display.get("registry") == "vendingmachine:placeholder"
                ) and enriched_to:
                    enriched_display = enriched_to[0]
                trade = {
                    "order": entry["order"],
                    "display_item": enriched_display,
                    "from_currency": deepcopy(entry["from_currency"]),
                    "from_items": [x for x in (self._enrich_item(i) for i in entry["from_items"]) if x is not None],
                    "non_consumed_items": [
                        x for x in (self._enrich_item(i) for i in entry["non_consumed_items"]) if x is not None
                    ],
                    "to_items": enriched_to,
                    "trade_group_id": group_id,
                    "category": group_category,
                    "cooldown_base": group["cooldown_base"],
                    "max_trades": group["max_trades"],
                    "live": live,
                }
                if not search or _matches_search(trade, search):
                    trades.append(trade)
        return {
            **self._summary(),
            "currencies": [{"type": kind, "label": CURRENCY_LABELS_ZH[kind]} for kind in CURRENCY_TYPES],
            "output_items": [
                self.client.inventory.slot_to_dict(index, item) for index, item in self._output_slots()
            ],
            "categories": sorted(categories),
            "total_trades": total_trades,
            "trades": trades,
        }

    async def _send_vm_packet(self, packet_id: str, payload: NbtCompound) -> None:
        root = NbtCompound(payload)
        root["ID"] = NbtString(packet_id)
        chunks = PacketAssembly.split_packet(root)
        async with self.client.channel_send_lock(VM_NET_CHAN):
            for chunk in chunks:
                writer = BufferWriter()
                writer.write_ubyte(0)
                write_nbt_to_buffer(writer, chunk)
                await self.client.send_custom_payload(VM_NET_CHAN, writer.getvalue())

    async def request_bulk_sync(self) -> None:
        await self._send_vm_packet(_BULK_SYNC, NbtCompound())

    async def _on_vm_packet(self, data: bytes) -> None:
        if not self.enabled:
            return
        reader = BufferReader(data)
        if reader.read_ubyte() != 0:
            return
        chunk = read_nbt_from_buffer(reader)
        if chunk is None:
            return
        payload = self._assembler.assemble(chunk)
        if payload is None:
            progress = self._assembler.progress
            received = progress["received_bytes"]
            if progress["active"] and (
                received == len(chunk.get_byte_array("data"))
                or received - self._last_progress_emit >= 65_536
            ):
                self._last_progress_emit = received
                self._emit_summary()
            return
        self._last_progress_emit = 0
        packet_id = payload.get_str("ID")
        if packet_id == _BULK_SYNC:
            if payload.get_bool("reset"):
                self._clear_trade_db()
                self._emit_summary()
            if payload.get_bool("respond"):
                await self._send_vm_packet(_BULK_SYNC, NbtCompound())
        elif packet_id == _TRADE_DB_SYNC:
            first_sync = not self.db_synced
            self._sync_trade_db(payload)
            if first_sync and self._should_auto_buy() and not self._auto_buy_running_round:
                self._wake_auto_buy()
            self._emit_summary()
        elif packet_id == _AVAILABLE_TRADE_SYNC:
            self._sync_available_trades(payload)
            self._emit_summary()
        elif packet_id == _TRADE_NOTIFICATION:
            self._last_notified_trade_group_ids = list(dict.fromkeys(
                str(group_id)
                for entry in _compounds(payload, "notifications")
                if (group_id := read_uuid_pair(entry, "tradeGroupID")) is not None
            ))
            self._last_notification_at = time.time()
            self._wake_auto_buy()
            if self._should_auto_buy():
                self._emit_summary()
        elif packet_id == _TRADE_REQUEST:
            if self._outstanding_acks > 0:
                self._outstanding_acks -= 1
            if self._outstanding_acks == 0:
                self._resolve(self._ack_waiter, True)

    def _clear_trade_db(self, *, release_shared: bool = False) -> None:
        self.available_trades.clear()
        self._available_synced_at = None
        self._available_synced_wall = None
        self._last_notification_at = None
        self._last_notified_trade_group_ids = []
        self.db_synced = False
        if release_shared:
            self.client.release_shared_data()
        # A bulk reset can precede a fresh database for just one of the bots.
        if self._shared_data is None:
            self.trade_groups.clear()
            self._db_version = None

    def _sync_trade_db(self, payload: NbtCompound) -> None:
        data = payload.get_compound("data")
        groups = {}
        for group in _compounds(data, "tradeGroups"):
            group_id = read_uuid_pair(group.get_compound("id"), "tradeGroupID")
            if group_id is None:
                group_id = read_uuid_pair(group, "tradeGroupID")
            if group_id is None:
                continue
            groups[str(group_id)] = {
                "category": group.get_str("category"),
                "cooldown_base": group.get_int("cooldown", -1),
                "max_trades": group.get_int("maxTrades", -1),
                "trades": [
                    _trade_details(trade, order)
                    for order, trade in enumerate(group.get_list("trades").items)
                    if isinstance(trade, NbtCompound)
                ],
            }
        trade_groups = self.trade_groups
        if not payload.get_bool("merge"):
            trade_groups.clear()
        trade_groups.update(groups)
        self._db_version = data.get_int("version")
        self.db_synced = True

    def _sync_available_trades(self, payload: NbtCompound) -> None:
        live = {}
        for entry in _compounds(payload, "trades"):
            group_id = read_uuid_pair(entry, "tradeGroupID")
            if group_id is None:
                continue
            live[str(group_id), entry.get_int("order")] = {
                "cooldown": entry.get_long("cooldown", -1),
                "enabled": entry.get_bool("enabled"),
                "tradable_now_personal": entry.get_bool("tradableNowPersonal"),
                "tradable_now_team": entry.get_bool("tradableNowTeam"),
                "cd_trade_count": entry.get_int("cdTradeCount"),
            }
        self.available_trades = live
        self.team_size = payload.get_int("teamSize", 1)
        self._available_synced_at = time.monotonic()
        self._available_synced_wall = time.time()

    async def _on_modularui_packet(self, data: bytes) -> None:
        packet = parse_modularui_s2c(data)
        if isinstance(packet, OpenGuiPacket):
            if not self.enabled or self._open_waiter is None or self._open_waiter.done():
                await self._close_unclaimed_gui(packet.network_id)
                return
            if packet.factory_name == "gregtech:mte":
                reader = BufferReader(packet.data)
                try:
                    x, y, z = reader.read_varint(), reader.read_varint(), reader.read_varint()
                except ValueError:
                    pass  # Older or synthetic packets may lack coordinates.
                else:
                    self._session_coords = {"dim": self.client.dimension, "x": x, "y": y, "z": z}
            self.session_window_id = packet.window_id
            self.session_network_id = packet.network_id
            self.session_open = True
            if self.client.inventory.open_window_id != packet.window_id:
                self.client.inventory.on_open_window(
                    packet.window_id,
                    "Vending Machine",
                    TOTAL_WINDOW_SLOTS,
                    player_slot_map=VENDING_PLAYER_SLOT_MAP,
                )
            self._resolve(self._open_waiter, True)
        elif not self.enabled:
            return
        elif isinstance(packet, CloseGuiPacket):
            if self.session_network_id is None or packet.network_id != self.session_network_id:
                return
            self._end_session()
        elif isinstance(packet, dict) and packet.get("type") == "close_all":
            self._end_session()
        elif isinstance(packet, SyncHandlerPacket):
            if self.session_network_id is None or packet.network_id != self.session_network_id:
                return
            if not self._apply_ui_sync(packet):
                return
        else:
            return
        self._emit_summary()

    async def _close_unclaimed_gui(self, network_id: int) -> None:
        with suppress(OSError, RuntimeError, asyncio.TimeoutError):
            await asyncio.wait_for(
                self.client.send_custom_payload(MODULARUI_CHANNEL, build_close_gui_c2s(network_id)),
                timeout=1.5,
            )

    async def _wait_for_disable_close(self) -> None:
        task = self._disable_close_task
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=1.5)
            except (asyncio.TimeoutError, Exception):
                task.cancel()
            if self._disable_close_task is task:
                self._disable_close_task = None

    def _apply_ui_sync(self, packet: SyncHandlerPacket) -> bool:
        if packet.panel != _PANEL:
            return False
        raw_key = packet.key or ""
        key = raw_key.split(":", 1)[0]
        if key == "hasTeam":
            sync_id, has_team = decode_bool_sync_value(packet.packet)
            if sync_id == SYNC_VALUE_ID:
                self.has_team = has_team
                self._saw_vm_sync = True
                return True
        for prefix, wallet in (("coinAmountMe_", self.me_coins), ("coinAmount_", self.wallet_coins)):
            if key.startswith(prefix):
                currency = key[len(prefix):]
                if currency in CURRENCY_LABELS_ZH:
                    sync_id, amount = decode_int_sync_value(packet.packet)
                    if sync_id == SYNC_VALUE_ID:
                        wallet[currency] = amount
                        self._saw_vm_sync = True
                        return True
                break
        return False

    @staticmethod
    def _resolve(waiter: asyncio.Future[bool] | None, result: bool) -> None:
        if waiter is not None and not waiter.done():
            waiter.set_result(result)

    def _end_session(self) -> None:
        window_id = self.session_window_id
        self.session_open = False
        self.session_window_id = None
        self.session_network_id = None
        self._saw_vm_sync = False
        self._outstanding_acks = 0
        open_waiter, self._open_waiter = self._open_waiter, None
        ack_waiter, self._ack_waiter = self._ack_waiter, None
        self._resolve(open_waiter, False)
        self._resolve(ack_waiter, False)
        if window_id is not None and self.client.inventory.open_window_id == window_id:
            self.client.inventory.on_close_window(window_id)

    def _reset_wallet(self) -> None:
        self.wallet_mode = "personal"
        self.has_team = False
        self.wallet_coins = dict.fromkeys(CURRENCY_TYPES, 0)
        self.me_coins = dict.fromkeys(CURRENCY_TYPES, 0)

    def on_window_slots_changed(self, window_id: int) -> None:
        if self.session_open and self.session_window_id is not None and window_id == self.session_window_id:
            self._emit_summary()

    def _on_window_opened(self, window_id: int, _title: str, _slot_count: int) -> None:
        if self.session_open and self.session_window_id != window_id:
            self._end_session()
            self._session_coords = None
            self._emit_summary()

    def _on_window_closed(self, window_id: int) -> None:
        if self.session_window_id is not None and window_id == self.session_window_id:
            self._end_session()
            self._emit_summary()

    def _on_dimension_changed(self, _dimension: int) -> None:
        self._wake_auto_buy()
        if self.session_open:
            self._end_session()
            self._emit_summary()

    def _machine_error(self, wallet_mode: str) -> str | None:
        if not self.enabled:
            return "Vending machine is disabled"
        if wallet_mode not in _WALLET_IDS:
            return "Wallet mode must be personal or team"
        if self.coords is None:
            return "Vending machine coordinates are not configured"
        if self._stopping or self.client.in_game_status != "online":
            return "Client is not online"
        return None

    async def _set_wallet_mode(self, wallet_mode: str) -> None:
        network_id = self.session_network_id
        if not self.enabled or wallet_mode == self.wallet_mode or network_id is None:
            return
        await self.client.send_custom_payload(
            MODULARUI_CHANNEL,
            build_sync_handler_c2s(
                network_id, _PANEL, "walletMode:0",
                build_enum_sync_payload(_WALLET_IDS[wallet_mode]),
            ),
        )
        if self.session_network_id == network_id:
            self.wallet_mode = wallet_mode
            self._emit_summary()

    async def open_session(self, *, wallet_mode: str = "personal", timeout: float = 5.0) -> dict:
        async with self._session_lock:
            if error := self._machine_error(wallet_mode):
                return {"ok": False, "error": error}
            opened_here = not self.session_open
            result = None
            try:
                result = await self._open_session_locked(wallet_mode=wallet_mode, timeout=timeout)
                return result
            except (OSError, RuntimeError, ValueError) as error:
                return {"ok": False, "error": str(error)}
            finally:
                if opened_here and (result is None or not result["ok"]):
                    await self._close_session_locked()

    async def _open_session_locked(self, *, wallet_mode: str, timeout: float) -> dict:
        if not self.session_open:
            await self._wait_for_disable_close()
            if getattr(self.client, "container_open", False):
                with suppress(Exception):
                    await asyncio.wait_for(self.client.close_container(), timeout=1.5)
            if error := self._machine_error(wallet_mode):
                return {"ok": False, "error": error}
            assert self.coords is not None
            if self.client.dimension != self.coords["dim"]:
                return {
                    "ok": False,
                    "error": f"Player is in dimension {self.client.dimension}, expected {self.coords['dim']}",
                }
            self._session_coords = dict(self.coords)
            self._reset_wallet()
            self._saw_vm_sync = False
            waiter = asyncio.get_running_loop().create_future()
            self._open_waiter = waiter
            try:
                px, eye_y, pz = self.client.position
                direction = _face_toward_player(
                    self._session_coords["x"], self._session_coords["y"], self._session_coords["z"],
                    px, eye_y, pz,
                )
                await self.client.right_click_block(
                    self._session_coords["x"], self._session_coords["y"], self._session_coords["z"],
                    direction=direction,
                )
                if await _await_future_with_timeout(waiter, timeout):
                    await asyncio.sleep(0.15)
            except asyncio.TimeoutError:
                return {"ok": False, "error": "Timed out waiting for vending machine GUI"}
            finally:
                self._open_waiter = None
                waiter.cancel()
        if not self.session_open or self._stopping:
            return {"ok": False, "error": "Vending machine session closed before it was ready"}
        await self._set_wallet_mode(wallet_mode)
        if not self.session_open:
            return {"ok": False, "error": "Vending machine session closed before it was ready"}
        return {"ok": True, "session_open": self.session_open, "wallet_mode": self.wallet_mode}

    async def locate_nearby(
        self,
        *,
        wallet_mode: str = "personal",
        probe_timeout: float = 0.35,
        max_probes: int = 24,
    ) -> dict:
        """Probe blocks in front of / around the player to find and open a nearby Vending Machine."""
        async with self._session_lock:
            if self.enabled:
                await self._wait_for_disable_close()
            if getattr(self.client, "container_open", False):
                with suppress(Exception):
                    await asyncio.wait_for(self.client.close_container(), timeout=1.5)
            if not self.enabled:
                return {"ok": False, "error": "Vending machine is disabled"}
            if wallet_mode not in _WALLET_IDS:
                return {"ok": False, "error": "Wallet mode must be personal or team"}
            if self._stopping or self.client.in_game_status != "online":
                return {"ok": False, "error": "Client is not online"}
            coords = self._session_coords or self.coords
            if self.session_open and coords is not None:
                await self._set_wallet_mode(wallet_mode)
                if not self.session_open:
                    return {"ok": False, "error": "Vending machine session closed while locating"}
                self.set_coords(**coords)
                return {
                    "ok": True,
                    "coords": dict(self.coords),
                    "session_open": True,
                    "wallet_mode": self.wallet_mode,
                    "probed": 0,
                }

            px, eye_y, pz = self.client.position
            yaw = float(getattr(self.client, "yaw", 0.0))
            pitch = float(getattr(self.client, "pitch", 0.0))
            dim = self.client.dimension
            candidates = _candidate_blocks_near_player(px, eye_y, pz, yaw, pitch, max_candidates=max_probes)
            # If user already saved coords in this dimension, check the saved block and its Y±1 neighbors first.
            if self.coords is not None and self.coords.get("dim") == dim:
                sx, sy, sz = self.coords["x"], self.coords["y"], self.coords["z"]
                priority = [(sx, sy, sz), (sx, sy - 1, sz), (sx, sy + 1, sz)]
                candidates = list(dict.fromkeys((*priority, *candidates)))[:max_probes]

            probed = 0
            for bx, by, bz in candidates:
                if not self.enabled:
                    break
                if self._stopping or self.client.in_game_status != "online":
                    return {"ok": False, "error": "Client disconnected while locating vending machine"}
                probed += 1
                probed_coords = {"dim": dim, "x": bx, "y": by, "z": bz}
                self._session_coords = probed_coords
                self._reset_wallet()
                self._saw_vm_sync = False
                waiter = asyncio.get_running_loop().create_future()
                self._open_waiter = waiter
                try:
                    direction = _face_toward_player(bx, by, bz, px, eye_y, pz)
                    await self.client.right_click_block(bx, by, bz, direction=direction)
                    opened = await _await_future_with_timeout(waiter, probe_timeout)
                except asyncio.TimeoutError:
                    opened = False
                finally:
                    self._open_waiter = None
                    waiter.cancel()

                if opened:
                    if not self.session_open:
                        continue
                    await asyncio.sleep(0.18)
                    if not self.session_open:
                        continue
                    if self._saw_vm_sync:
                        await self._set_wallet_mode(wallet_mode)
                        if not self.session_open:
                            continue
                        self.set_coords(**(self._session_coords or probed_coords))
                        self._emit_summary()
                        return {
                            "ok": True,
                            "coords": dict(self.coords),
                            "session_open": True,
                            "wallet_mode": self.wallet_mode,
                            "probed": probed,
                        }
                    # Opened a different ModularUI2 GUI (not Vending Machine) -> close and keep looking.
                    await self._close_session_locked(deadline_seconds=0.8)
                elif self.enabled and self.client.inventory.open_window_id:
                    # Opened a non-ModularUI container (e.g. chest) -> close immediately.
                    with suppress(Exception):
                        await self.client.close_window(self.client.inventory.open_window_id)

            self._session_coords = None
            if not self.enabled:
                return {"ok": False, "error": "Vending machine is disabled"}
            return {
                "ok": False,
                "error": (
                    f"No reachable vending machine found nearby (probed {probed} blocks around Dim {dim} "
                    f"({int(math.floor(px))}, {int(math.floor(eye_y - 1.62))}, {int(math.floor(pz))})). "
                    "Stand within 4 blocks of a formed vending machine and try again."
                ),
            }

    async def close_session(self) -> dict:
        async with self._session_lock:
            return await self._close_session_locked()

    async def _close_session_locked(self, *, deadline_seconds: float = 1.5) -> dict:
        network_id, window_id = self.session_network_id, self.session_window_id
        coords = self._session_coords if self._session_coords is not None else self.coords
        loop = asyncio.get_running_loop()
        deadline = loop.time() + deadline_seconds
        cleanup_errors: list[str] = []

        async def _bounded(coro, label: str) -> None:
            remaining = deadline - loop.time()
            if remaining <= 0:
                coro.close()
                cleanup_errors.append(f"{label}: deadline exceeded")
                return
            try:
                await asyncio.wait_for(coro, timeout=remaining)
            except Exception as exc:
                cleanup_errors.append(f"{label}: {type(exc).__name__}")

        try:
            if network_id is not None:
                await _bounded(
                    self.client.send_custom_payload(
                        MODULARUI_CHANNEL, build_close_gui_c2s(network_id, dispose=True)
                    ),
                    "close_gui",
                )
            if window_id is not None:
                await _bounded(self.client.close_window(window_id), "close_window")
            if coords is not None:
                await _bounded(
                    self._send_vm_packet(_RESET_VMUSER, _position_payload(coords)),
                    "reset_vmuser",
                )
        finally:
            self._session_coords = None
            self._end_session()
            self._emit_summary()
        if cleanup_errors:
            return {"ok": False, "session_open": False, "error": "; ".join(cleanup_errors)}
        return {"ok": True, "session_open": False}

    def _interrupt_session_waiters(self) -> None:
        self._resolve(self._open_waiter, False)
        self._resolve(self._ack_waiter, False)
        if self.session_window_id is not None:
            self.client.inventory.on_close_window(self.session_window_id)

    async def _cleanup_before_stop(self) -> None:
        self._stopping = True
        auto_owned_session = self._auto_buy_owns_session
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 1.5
        task = self._cancel_auto_buy()
        self._interrupt_session_waiters()
        if task is not None:
            remaining = max(0.1, deadline - loop.time())
            try:
                await asyncio.wait_for(
                    asyncio.shield(asyncio.gather(task, return_exceptions=True)),
                    timeout=remaining,
                )
            except asyncio.TimeoutError:
                task.cancel()
        remaining = deadline - loop.time()
        if remaining <= 0:
            self._session_coords = None
            self._end_session()
            return
        acquired = False
        try:
            await asyncio.wait_for(self._session_lock.acquire(), timeout=min(0.5, remaining))
            acquired = True
            if not auto_owned_session:
                close_budget = max(0.1, deadline - loop.time())
                await self._close_session_locked(deadline_seconds=close_budget)
        except asyncio.TimeoutError:
            self._session_coords = None
            self._end_session()
        finally:
            if acquired:
                self._session_lock.release()

    async def _on_disconnect(self) -> None:
        task = self._cancel_auto_buy()
        self._end_session()
        self._session_coords = None
        self._assembler = PacketAssembler()
        self._last_progress_emit = 0
        self.team_size = 1
        self._reset_wallet()
        self._clear_trade_db(release_shared=True)
        if task is not None:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1.0)
        disable_task, self._disable_close_task = self._disable_close_task, None
        if disable_task is not None and not disable_task.done():
            disable_task.cancel()
        self._stopping = False
        self._emit_summary()

    async def deposit_held_coins(self, *, wallet_mode: str = "personal", slot: int | None = None) -> dict:
        async with self._session_lock:
            if error := self._machine_error(wallet_mode):
                return {"ok": False, "error": error}
            if slot is not None and not 0 <= slot <= 8:
                return {"ok": False, "error": "Hotbar slot must be between 0 and 8"}
            assert self.coords is not None
            payload = _position_payload(self.coords)
            try:
                if slot is not None:
                    await self.client.select_hotbar(slot)
                held = self.client.inventory.held_item()
                if held is None or held.count <= 0:
                    return {"ok": False, "error": "Hold a coin stack before depositing"}
                registry_name = self.client.inventory.item_registry.get(held.item_id)
                if registry_name is not None and registry_name not in _COIN_ITEMS:
                    return {"ok": False, "error": "The held item is not a vending machine coin"}
                payload["wallet"] = NbtByte(_WALLET_IDS[wallet_mode])
                await self._send_vm_packet(_COIN_DEPOSIT, payload)
            except (OSError, RuntimeError, ValueError) as error:
                return {"ok": False, "error": str(error)}
            return {"ok": True, "wallet_mode": wallet_mode}

    def _output_slots(self) -> list[tuple[int, ItemStack]]:
        inventory = self.client.inventory
        if (
            not self.session_open
            or self.session_window_id is None
            or inventory.open_window_id != self.session_window_id
        ):
            return []
        slots = inventory.open_window_slots
        end = min(len(slots), OUTPUT_SLOT_END)
        return [
            (index, item)
            for index in range(OUTPUT_SLOT_START, end)
            if (item := slots[index]) is not None
        ]

    async def collect_output_items(self, *, max_slots: int = 100, timeout: float = 2.0) -> dict:
        async with self._session_lock:
            return await self._collect_output_locked(max_slots=max_slots, timeout=timeout)

    async def _collect_output_locked(self, *, max_slots: int = 100, timeout: float = 2.0) -> dict:
        if not self.enabled:
            return {"ok": False, "error": "Vending machine is disabled"}
        window_id = self.session_window_id
        if not self.session_open or window_id is None:
            return {"ok": False, "error": "Open the vending machine before collecting output"}
        inventory = self.client.inventory
        collected = 0
        for index, _ in self._output_slots()[:max(0, max_slots)]:
            if (
                not self.enabled
                or self._stopping
                or self.session_window_id != window_id
                or inventory.open_window_id != window_id
                or inventory.free_player_slots() <= 0
            ):
                break
            slots = inventory.open_window_slots
            if index >= len(slots) or slots[index] is None:
                continue
            result = await self.client.shift_click_window_slot(window_id, index, timeout=timeout)
            if result["ok"]:
                collected += 1
        return {
            "ok": True,
            "collected_slots": collected,
            "remaining_output_items": len(self._output_slots()),
        }

    async def _wait_for_output(self, timeout: float) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(timeout, 1.5)
        while self.session_open and not self._stopping and not self._output_slots():
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.05, remaining))

    async def drop_output_items(self, *, max_slots: int = 100, timeout: float = 2.0) -> dict:
        async with self._session_lock:
            return await self._drop_output_locked(max_slots=max_slots, timeout=timeout)

    def _output_window_open(self, window_id: int) -> bool:
        return (
            self.enabled and not self._stopping and self.session_open
            and self.session_window_id == self.client.inventory.open_window_id == window_id
        )

    async def _wait_for_drop_update(self, window_id: int, changed: Callable[[], bool], timeout: float) -> None:
        # The server can confirm a click before sending the corresponding slot state.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(0.1, timeout)
        while self._output_window_open(window_id) and not changed():
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.02, remaining))

    async def _drop_output_locked(self, *, max_slots: int = 100, timeout: float = 2.0) -> dict:
        if not self.enabled:
            return {"ok": False, "error": "Vending machine is disabled"}
        window_id = self.session_window_id
        if not self.session_open or window_id is None:
            return {"ok": False, "error": "Open the vending machine before dropping output"}
        inventory = self.client.inventory

        def slot_item(index: int) -> ItemStack | None:
            slots = inventory.open_window_slots
            return slots[index] if index < len(slots) else None

        dropped_slots = dropped_items = 0
        for index, _ in self._output_slots()[:max(0, max_slots)]:
            if not self._output_window_open(window_id):
                break
            item = slot_item(index)
            if item is None:
                continue
            count = item.count
            await self.client.click_slot(index, button=1, mode=4, window_id=window_id, timeout=timeout)
            await self._wait_for_drop_update(
                window_id, lambda: slot_item(index) != item or item.count != count, timeout,
            )
            if not self._output_window_open(window_id):
                break
            remaining = slot_item(index)
            dropped = count if remaining is None else 0
            if remaining is not None and _same_item(item, remaining):
                dropped = max(0, count - remaining.count)
            # Leave any stack the player was already holding on the cursor alone.
            if remaining is not None and inventory.cursor_item is None:
                pickup_count = remaining.count
                await self.client.click_slot(index, button=0, mode=0, window_id=window_id, timeout=timeout)
                await self._wait_for_drop_update(window_id, lambda: inventory.cursor_item is not None, timeout)
                cursor = inventory.cursor_item
                if (
                    self._output_window_open(window_id) and cursor is not None
                    and _same_item(remaining, cursor) and 0 < cursor.count <= pickup_count
                ):
                    cursor_count = cursor.count
                    result = await self.client.click_slot(
                        -999, button=0, mode=0, window_id=window_id, timeout=timeout,
                    )
                    if result["ok"]:
                        dropped += cursor_count
                        await self._wait_for_drop_update(window_id, lambda: inventory.cursor_item is None, timeout)
            if dropped:
                dropped_slots += 1
                dropped_items += dropped
        return {
            "ok": True,
            "dropped_slots": dropped_slots,
            "dropped_items": dropped_items,
            "remaining_output": len(self._output_slots()),
        }

    def _trade_request_payload(self, trade_group_id: str, order: int, wallet_mode: str) -> NbtCompound:
        coords = self._session_coords if self._session_coords is not None else self.coords
        assert coords is not None
        payload = _position_payload(coords)
        write_uuid_pair(payload, "tradeGroupID", UUID(trade_group_id))
        payload["tradeGroupOrder"] = NbtInt(order)
        payload["wallet"] = NbtByte(_WALLET_IDS[wallet_mode])
        return payload

    async def _request_trade_locked(self, payload: NbtCompound, *, timeout: float) -> None:
        if not self.enabled or not self.session_open or self._stopping:
            raise RuntimeError("Vending machine session closed")
        if self._outstanding_acks > 0:
            raise RuntimeError("A previous vending machine trade acknowledgement is still pending")
        waiter = asyncio.get_running_loop().create_future()
        self._ack_waiter = waiter
        self._outstanding_acks += 1
        confirmed = False
        try:
            await self._send_vm_packet(_TRADE_REQUEST, payload)
            confirmed = await _await_future_with_timeout(waiter, timeout)
            if not confirmed:
                raise RuntimeError("Vending machine session closed")
        except asyncio.TimeoutError:
            raise RuntimeError("Timed out waiting for trade acknowledgement") from None
        finally:
            if not confirmed:
                self._outstanding_acks = max(0, self._outstanding_acks - 1)
            self._ack_waiter = None
            waiter.cancel()

    async def buy_trade(
        self,
        trade_group_id: str,
        order: int,
        *,
        wallet_mode: str = "personal",
        count: int = 1,
        auto_collect: bool = True,
        keep_session_open: bool = False,
        timeout: float = 5.0,
        drop_output: bool = False,
    ) -> dict:
        async with self._session_lock:
            drop_counts = {"dropped_slots": 0, "dropped_items": 0}
            if not 1 <= count <= 64:
                return {"ok": False, "error": "Trade count must be between 1 and 64", **drop_counts}
            if error := self._machine_error(wallet_mode):
                return {"ok": False, "error": error, **drop_counts}
            if self._outstanding_acks > 0:
                return {
                    "ok": False,
                    "error": "A previous vending machine trade acknowledgement is still pending",
                    **drop_counts,
                }
            group = self.trade_groups.get(trade_group_id)
            if group is None or not any(trade["order"] == order for trade in group["trades"]):
                return {"ok": False, "error": "Unknown vending machine trade", **drop_counts}

            opened_here = not self.session_open
            opened = not opened_here
            acknowledged = 0
            try:
                if opened_here:
                    result = await self._open_session_locked(wallet_mode=wallet_mode, timeout=timeout)
                    if not result["ok"]:
                        return {**drop_counts, **result}
                    opened = True
                else:
                    await self._set_wallet_mode(wallet_mode)
                payload = self._trade_request_payload(trade_group_id, order, wallet_mode)
                for _ in range(count):
                    await self._request_trade_locked(payload, timeout=timeout)
                    acknowledged += 1
                result = {"ok": True, "acknowledged": acknowledged, **drop_counts}
                if drop_output or auto_collect:
                    await self._wait_for_output(timeout)
                    output = await self._drop_output_locked() if drop_output else await self._collect_output_locked()
                    result.update(output)
                return result
            except (OSError, RuntimeError, ValueError) as error:
                return {"ok": False, "error": str(error), "acknowledged": acknowledged, **drop_counts}
            finally:
                if opened_here and (not keep_session_open or not opened):
                    await self._close_session_locked()

    async def run_auto_buy_now(self) -> dict:
        return await self._run_auto_buy_round()

    async def _run_auto_buy_round(self) -> dict:
        if self._auto_buy_running_round:
            return {"ok": False, "error": "An auto-buy round is already running"}
        self._auto_buy_running_round = True
        self._auto_buy_next_check = None
        result = {"ok": True, "bought": 0, "collected_slots": 0, "dropped_slots": 0, "dropped_items": 0}
        try:
            async with self._session_lock:
                config = self.auto_buy_config
                wallet_mode = config["wallet_mode"]
                if error := self._machine_error(wallet_mode):
                    raise RuntimeError(error)
                targets = [target for target in config["targets"] if target["enabled"]]
                if not targets:
                    raise RuntimeError("Configure at least one enabled auto-buy target")
                self._auto_buy_owns_session = True
                try:
                    before_sync = self.available_trades
                    was_open = self.session_open
                    opened = await self._open_session_locked(wallet_mode=wallet_mode, timeout=_AUTO_BUY_TIMEOUT)
                    if not opened["ok"]:
                        raise RuntimeError(opened["error"])
                    await self._wait_for_auto_buy_sync(before_sync, was_open=was_open)
                    await self._buy_auto_targets_locked(config, targets, result)
                finally:
                    close_budget = 1.0 if self._stopping else 1.5
                    close_task = asyncio.create_task(self._close_session_locked(deadline_seconds=close_budget))
                    try:
                        closed = await asyncio.wait_for(asyncio.shield(close_task), timeout=close_budget + 0.3)
                        if not closed["ok"] and result["ok"]:
                            result.update(ok=False, error=closed["error"])
                    except asyncio.TimeoutError:
                        close_task.cancel()
                        self._session_coords = None
                        self._end_session()
                        if result["ok"]:
                            result.update(ok=False, error="Timed out closing vending machine session")
                    except asyncio.CancelledError:
                        try:
                            await asyncio.wait_for(close_task, timeout=1.0)
                        except (asyncio.TimeoutError, Exception):
                            if not close_task.done():
                                close_task.cancel()
                            self._session_coords = None
                            self._end_session()
                        raise
                    finally:
                        self._auto_buy_owns_session = False
        except asyncio.CancelledError:
            result.update(ok=False, error="Auto-buy round cancelled")
            raise
        except Exception as error:
            result.update(ok=False, error=str(error) or type(error).__name__)
        finally:
            self._auto_buy_running_round = False
            self._auto_buy_last_run_at = time.time()
            self._auto_buy_last_error = result.get("error")
            if not result["ok"]:
                self._auto_buy_last_result = "Auto-buy round failed"
            elif result["bought"]:
                self._auto_buy_last_result = f"Bought {result['bought']} trade(s)"
            else:
                self._auto_buy_last_result = "No eligible trades"
            self._auto_buy_total_bought += result["bought"]
            self._auto_buy_total_dropped_items += result["dropped_items"]
            self._auto_buy_history.append({"at": self._auto_buy_last_run_at, **result})
            if self._should_auto_buy() and self._auto_buy_next_check is None:
                self._auto_buy_next_check = time.monotonic() + self._auto_buy_delay()
            self._auto_buy_wakeup.set()
            self._emit_summary()
            self.client.emit_event("vending_auto_buy_round", {"at": self._auto_buy_last_run_at, **result})
        return result

    async def _wait_for_auto_buy_sync(self, before_sync: dict, *, was_open: bool) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 0.2
        while self.enabled and self.session_open and not self._stopping:
            if self._available_synced_at is not None and (was_open or self.available_trades is not before_sync):
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise RuntimeError("Timed out waiting for vending machine availability")
            await asyncio.sleep(min(0.025, remaining))
        raise RuntimeError("Vending machine session closed")

    async def _flush_auto_buy_output_locked(self, *, drop_output: bool, result: dict) -> None:
        output = await self._drop_output_locked() if drop_output else await self._collect_output_locked()
        if not output["ok"]:
            raise RuntimeError(output["error"])
        for key in ("collected_slots", "dropped_slots", "dropped_items"):
            result[key] += output.get(key, 0)

    async def _buy_auto_targets_locked(self, config: dict, targets: list[dict], result: dict) -> None:
        wallet_flag = f"tradable_now_{config['wallet_mode']}"
        reserve, drop_output = config["min_coin_reserve"], config["drop_output"]
        balances: dict[str, int] = {}
        group_quotas: dict[str, int] = {}
        exhausted_groups: set[str] = set()
        for target in targets:
            group_id, order = target["trade_group_id"], target["order"]
            key = (group_id, order)
            group = self.trade_groups.get(group_id)
            if group is None or group_id in exhausted_groups:
                continue
            trade = next((trade for trade in group["trades"] if trade["order"] == order), None)
            if trade is None:
                continue
            costs: dict[str, int] = {}
            for cost in trade["from_currency"]:
                if cost["value"] > 0:
                    kind = cost["type"]
                    costs[kind] = costs.get(kind, 0) + cost["value"]
            cap = target["max_per_cycle"] or max(1, self.team_size)
            bought_before = result["bought"]
            try:
                for _ in range(cap):
                    live = self.available_trades.get(key)
                    if not live or not live["enabled"] or not live[wallet_flag]:
                        break
                    if len(self._output_slots()) > _OUTPUT_FLUSH_THRESHOLD:
                        await self._flush_auto_buy_output_locked(drop_output=drop_output, result=result)
                        if len(self._output_slots()) >= OUTPUT_SLOT_END - OUTPUT_SLOT_START:
                            break
                        updated = self.available_trades.get(key)
                        if not updated or not updated["enabled"] or not updated[wallet_flag]:
                            break
                        if updated is not live and updated["cooldown"] >= 0:
                            exhausted_groups.add(group_id)
                            break
                        live = updated

                    cooldown, count = live["cooldown"], live["cd_trade_count"]
                    quota = None
                    if cooldown >= 0 or group["cooldown_base"] > 0:
                        quota = max(0, self.team_size - count) if cooldown >= 0 else max(1, self.team_size)
                        quota = min(group_quotas.get(group_id, quota), quota)
                        if quota <= 0:
                            break

                    for kind in costs:
                        synced_balance = self.wallet_coins.get(kind, 0) + self.me_coins.get(kind, 0)
                        # Keep the local debit until a sync reflects it; never spend
                        # stale balances or subtract the same purchase twice.
                        balances[kind] = min(balances.get(kind, synced_balance), synced_balance)
                    if any(balances[kind] - cost < reserve for kind, cost in costs.items()):
                        break
                    payload = self._trade_request_payload(group_id, order, config["wallet_mode"])
                    await self._request_trade_locked(payload, timeout=_AUTO_BUY_TIMEOUT)
                    result["bought"] += 1
                    for kind, cost in costs.items():
                        balances[kind] -= cost
                    if quota is not None:
                        group_quotas[group_id] = quota - 1
                    # Let queued syncs take effect without spacing out purchases.
                    await asyncio.sleep(0)
                    if not self.session_open or not self.enabled or self._stopping:
                        raise RuntimeError("Vending machine session closed")
                    updated = self.available_trades.get(key)
                    if updated and updated["cooldown"] >= 0 and (
                        updated is not live or updated["cooldown"] != cooldown or updated["cd_trade_count"] != count
                    ):
                        exhausted_groups.add(group_id)
                        break
            except (OSError, RuntimeError, ValueError) as error:
                result.update(ok=False, error=str(error))
            if result["bought"] > bought_before and self.session_open and self.enabled and not self._stopping:
                await self._wait_for_output(_AUTO_BUY_TIMEOUT)
                await self._flush_auto_buy_output_locked(drop_output=drop_output, result=result)
            if not result["ok"]:
                break
