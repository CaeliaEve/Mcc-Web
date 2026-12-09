"""Auto-relog settings and scheduled Minecraft chat and block interactions."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from copy import deepcopy
from datetime import datetime
from math import isnan
from struct import error as StructError
from typing import TYPE_CHECKING, Any

from mcc_web.ring_buffer import CST

if TYPE_CHECKING:
    from .client import GtnhClient


DEFAULT_AFK_CONFIG: dict[str, Any] = {
    "auto_relog": {
        "enabled": True,
        "delay": 5.0,
        "retries": -1,
        "ignore_kick": True,
    },
    "anti_afk": {
        "enabled": True,
        "delay": 60.0,
        "command": "/ping",
    },
    "block_keeper": {
        "enabled": False,
        "interval_seconds": 300,
        "x": 55,
        "y": 37,
        "z": -435,
        "direction": 1,
        "auto_close_delay": 1.5,
        "interaction_timeout": 4.0,
    },
}


def _merge_config(base: dict[str, Any], raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    merged = {}
    for section, defaults in base.items():
        updates = raw.get(section)
        if isinstance(updates, dict):
            merged[section] = {key: updates.get(key, default) for key, default in defaults.items()}
        else:
            merged[section] = dict(defaults)
    return merged


def _number(value: Any, default: int | float) -> int | float:
    try:
        number = type(default)(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return default if isinstance(number, float) and isnan(number) else number


def normalize_afk_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    config = _merge_config(DEFAULT_AFK_CONFIG, raw)
    command = str(config["anti_afk"]["command"]).replace("\r", "").replace("\n", " ").strip()[:100]

    def number(section: str, key: str) -> int | float:
        return _number(config[section][key], DEFAULT_AFK_CONFIG[section][key])

    return {
        "auto_relog": {
            "enabled": bool(config["auto_relog"]["enabled"]),
            "delay": max(1.0, min(300.0, number("auto_relog", "delay"))),
            "retries": max(-1, min(999, number("auto_relog", "retries"))),
            "ignore_kick": bool(config["auto_relog"]["ignore_kick"]),
        },
        "anti_afk": {
            "enabled": bool(config["anti_afk"]["enabled"]),
            "delay": max(10.0, min(3600.0, number("anti_afk", "delay"))),
            "command": command or "/ping",
        },
        "block_keeper": {
            "enabled": bool(config["block_keeper"]["enabled"]),
            "interval_seconds": max(5, min(86400, number("block_keeper", "interval_seconds"))),
            "x": number("block_keeper", "x"),
            "y": max(0, min(255, number("block_keeper", "y"))),
            "z": number("block_keeper", "z"),
            "direction": max(0, min(5, number("block_keeper", "direction"))),
            "auto_close_delay": max(0.0, min(30.0, number("block_keeper", "auto_close_delay"))),
            "interaction_timeout": max(0.5, min(30.0, number("block_keeper", "interaction_timeout"))),
        },
    }


class AfkController:
    def __init__(
        self, client: GtnhClient, config: dict[str, Any] | None = None, cfg_manager: Any = None,
    ) -> None:
        self.client = client
        self.cfg_manager = cfg_manager
        self.config = normalize_afk_config(config)
        self.last_afk_time: float | None = None
        self.afk_sent_count: int = 0
        self.last_interaction_time: float | None = None
        self.last_gui_status: dict[str, Any] | None = None
        self.last_radar_interact_time: float = 0.0
        self.last_radar_status: dict[str, Any] = {}
        self._pending_interaction: asyncio.Future[dict[str, Any]] | None = None
        self._anti_afk_task: asyncio.Task[None] | None = None
        self._keeper_task: asyncio.Task[None] | None = None
        self._radar_task: asyncio.Task[None] | None = None
        self._auto_close_tasks: set[asyncio.Task[None]] = set()

        self._apply_auto_relog()
        client.register_window_open_hook(self._on_window_opened)
        client.register_disconnect_hook(self._on_disconnect)

    def _apply_auto_relog(self) -> None:
        relog = self.config["auto_relog"]
        self.client.auto_restart = relog["enabled"]
        self.client.restart_delay = relog["delay"]
        self.client.max_retries = relog["retries"]
        self.client.ignore_kick = relog["ignore_kick"]

    def get_config(self) -> dict[str, Any]:
        return deepcopy(self.config)

    def update_config(self, partial: dict[str, Any]) -> dict[str, Any]:
        self.config = normalize_afk_config(_merge_config(self.config, partial))
        self._apply_auto_relog()
        self.client.emit_event("afk", self.get_status())
        return self.get_config()

    def start_tasks(self) -> None:
        if self._anti_afk_task is None or self._anti_afk_task.done():
            self._anti_afk_task = asyncio.create_task(self._anti_afk_loop())
        if self._keeper_task is None or self._keeper_task.done():
            self._keeper_task = asyncio.create_task(self._keeper_loop())
        if self._radar_task is None or self._radar_task.done():
            self._radar_task = asyncio.create_task(self._radar_loop())

    async def stop_tasks(self) -> None:
        self._resolve_disconnected_interaction()
        tasks = [
            task for task in (self._anti_afk_task, self._keeper_task, self._radar_task, *self._auto_close_tasks)
            if task is not None
        ]
        self._anti_afk_task = self._keeper_task = self._radar_task = None
        self._auto_close_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _on_disconnect(self) -> None:
        self._resolve_disconnected_interaction()
        for task in self._auto_close_tasks:
            task.cancel()
        self.client.emit_event("afk", self.get_status())

    def _resolve_disconnected_interaction(self) -> None:
        pending, self._pending_interaction = self._pending_interaction, None
        if pending is not None and not pending.done():
            pending.set_result({"status": "error", "error": "Client disconnected while waiting for the GUI"})

    def _on_window_opened(self, window_id: int, title: str, slot_count: int) -> None:
        pending = self._pending_interaction
        if pending is None or pending.done():
            return
        status = {
            "status": "success",
            "container_id": window_id,
            "title": title or "Container",
            "slots": slot_count,
            "time": datetime.now(CST).strftime("%H:%M:%S"),
        }
        self.last_gui_status = status
        pending.set_result(status)
        self.client.emit_event("device_gui", status)
        task = asyncio.create_task(self._schedule_auto_close(window_id))
        self._auto_close_tasks.add(task)
        task.add_done_callback(self._auto_close_tasks.discard)

    async def _schedule_auto_close(self, window_id: int) -> None:
        delay = self.config["block_keeper"]["auto_close_delay"]
        if delay > 0:
            await asyncio.sleep(delay)
        if self.client.in_game_status == "online" and self.client.inventory.open_window_id == window_id:
            with suppress(OSError, RuntimeError):
                await self.client.close_window(window_id)

    async def interact_block(
        self, x: int, y: int, z: int, *, direction: int = 1, timeout: float | None = None,
    ) -> dict[str, Any]:
        if self.client.in_game_status != "online":
            return {"status": "error", "error": "角色当前未在线，无法进行方块交互"}
        if self._pending_interaction is not None and not self._pending_interaction.done():
            return {"status": "error", "error": "已有正在等待的方块交互"}
        try:
            x, y, z = int(x), int(y), int(z)
        except (TypeError, ValueError, OverflowError):
            return {"status": "error", "error": "Block coordinates must be integers"}
        if not 0 <= y <= 255:
            return {"status": "error", "error": "Block Y must be between 0 and 255"}
        if not (-2147483648 <= x <= 2147483647 and -2147483648 <= z <= 2147483647):
            return {"status": "error", "error": "Block X and Z must fit in a signed 32-bit integer"}

        future = asyncio.get_running_loop().create_future()
        self._pending_interaction = future
        self.last_interaction_time = time.time()
        if timeout is None:
            timeout = self.config["block_keeper"]["interaction_timeout"]
        try:
            await self.client.right_click_block(x, y, z, direction=int(direction))
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            self.last_gui_status = {
                "status": "timeout",
                "error": "未检测到 GUI 响应（请检查角色是否在 4.5 格交互距离内）",
                "time": datetime.now(CST).strftime("%H:%M:%S"),
            }
            self.client.emit_event("device_gui", self.last_gui_status)
            return self.last_gui_status
        finally:
            future.cancel()
            if self._pending_interaction is future:
                self._pending_interaction = None

    async def interact_radar(self, direction: str) -> dict[str, Any]:
        if self.client.in_game_status != "online":
            return {"status": "error", "error": "角色当前未在线，无法进行雷达交互"}

        now = time.time()
        if now - self.last_radar_interact_time < 0.8:
            return {"status": "error", "error": "操作过于频繁，请等待 800ms 冷却"}
        self.last_radar_interact_time = now

        cards = self.cfg_manager.get_radar_cards() if self.cfg_manager else []
        card = next((card for card in cards if card.get("id") == direction), None)
        if card is None:
            return {"status": "error", "error": f"未知方向: {direction}"}

        x, y, z = card.get("coords", [0, 0, 0])
        face = card.get("face", 1)
        name = card.get("name", direction)
        await self.client.right_click_block(x, y, z, direction=face)
        result = {
            "status": "success",
            "direction": direction,
            "name": name,
            "coords": [x, y, z],
            "face": face,
            "time": datetime.now(CST).strftime("%H:%M:%S"),
            "message": f"已向 [{name}] ({x}, {y}, {z}) 发送右键交互包",
        }
        self.last_radar_status = result
        self.client.emit_event("radar_event", result)
        return result

    async def _periodic(
        self, get_settings: Callable[[], dict[str, Any]], interval_key: str, default_interval: float,
    ) -> AsyncIterator[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        last_run = loop.time()
        while True:
            await asyncio.sleep(1.0)
            now = loop.time()
            if self.client.in_game_status != "online":
                last_run = now
                continue
            settings = get_settings()
            if not settings.get("enabled"):
                last_run = now
            elif now - last_run >= _number(settings.get(interval_key), default_interval):
                last_run = now
                yield settings

    async def _anti_afk_loop(self) -> None:
        async for settings in self._periodic(lambda: self.config["anti_afk"], "delay", 60.0):
            if await self.client.send_input(settings["command"]):
                self.afk_sent_count += 1
                self.last_afk_time = time.time()
                self.client.emit_event("afk", self.get_status())

    async def _keeper_loop(self) -> None:
        async for settings in self._periodic(lambda: self.config["block_keeper"], "interval_seconds", 300.0):
            await asyncio.gather(
                self.interact_block(settings["x"], settings["y"], settings["z"], direction=settings["direction"]),
                return_exceptions=True,
            )

    async def _radar_loop(self) -> None:
        get_settings = getattr(self.cfg_manager, "get_radar_config", dict)
        async for settings in self._periodic(get_settings, "interval_seconds", 300.0):
            with suppress(OSError, RuntimeError, ValueError, StructError):
                await self.interact_radar(settings.get("selected_target", "front"))

    def get_status(self) -> dict[str, Any]:
        return {
            "config": self.get_config(),
            "last_afk_time": self.last_afk_time,
            "afk_sent_count": self.afk_sent_count,
            "last_interaction_time": self.last_interaction_time,
            "last_gui_status": self.last_gui_status,
            "last_radar_status": self.last_radar_status,
        }
