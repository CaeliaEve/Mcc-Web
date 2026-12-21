"""Headless Minecraft 1.7.10 client for AFK and GTNH interactive modes."""

from __future__ import annotations

import asyncio
import os
import re
import struct
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from inspect import isawaitable
from pathlib import Path
from typing import Any

from mcc_web.ring_buffer import RingBuffer

from .afk import AfkController
from .auth import (
    AuthError, AuthSession, authenticate_from_config, encrypt_login_secrets,
    join_minecraft_server, minecraft_server_hash,
)
from .catalog import ItemCatalog
from .inventory import InventoryManager, validate_click_container_args, validate_open_container_args
from .network import open_proxied_connection, resolve_minecraft_srv, validate_proxy_alias
from .packet_tap import PacketTap, _format_packet_hex, record_malformed_packet
from .protocol import (
    HANDSHAKE_C2S_HANDSHAKE, LOGIN_C2S_ENCRYPTION_RESPONSE, LOGIN_C2S_START,
    LOGIN_MAX_PACKET_SIZE, LOGIN_S2C_DISCONNECT, LOGIN_S2C_ENCRYPTION_REQUEST, LOGIN_S2C_SUCCESS,
    PLAY_C2S_CHAT, PLAY_C2S_CLIENT_STATUS, PLAY_C2S_CLOSE_WINDOW, PLAY_C2S_CUSTOM_PAYLOAD,
    PLAY_C2S_KEEP_ALIVE, PLAY_C2S_PLAYER, PLAY_C2S_PLAYER_BLOCK_PLACEMENT, PLAY_C2S_PLAYER_POS_LOOK,
    PLAY_MAX_PACKET_SIZE, PLAY_S2C_CHAT, PLAY_S2C_CLOSE_WINDOW, PLAY_S2C_CONFIRM_TRANSACTION,
    PLAY_S2C_CUSTOM_PAYLOAD, PLAY_S2C_DESTROY_ENTITIES, PLAY_S2C_DISCONNECT, PLAY_S2C_ENTITY_TELEPORT,
    PLAY_S2C_HELD_ITEM_CHANGE, PLAY_S2C_JOIN_GAME, PLAY_S2C_KEEP_ALIVE, PLAY_S2C_OPEN_WINDOW,
    PLAY_S2C_PLAYER_LIST_ITEM, PLAY_S2C_PLAYER_POS_LOOK, PLAY_S2C_RESPAWN, PLAY_S2C_SET_EXPERIENCE,
    PLAY_S2C_SET_SLOT, PLAY_S2C_SPAWN_PLAYER, PLAY_S2C_STATISTICS, PLAY_S2C_TIME_UPDATE, PLAY_S2C_UPDATE_HEALTH,
    PLAY_S2C_WINDOW_ITEMS, ItemWireFormat, PacketStream, _encode_packet_frame, build_chat,
    build_client_status, build_close_window, build_encryption_response,
    build_fml_register_payload, build_handshake, build_keep_alive, build_login_start,
    build_player_block_placement, build_player_on_ground, build_player_pos_look,
    decode_c17_custom_payload, decode_s3f_custom_payload, encode_c17_custom_payload,
    extract_chat_text, parse_chat, parse_close_window, parse_confirm_transaction,
    parse_destroy_entities, parse_disconnect, parse_encryption_request, parse_entity_teleport,
    parse_held_item_change, parse_join_game, parse_keep_alive, parse_login_disconnect,
    parse_login_success, parse_open_window, parse_player_list_item, parse_player_pos_look,
    parse_respawn, parse_set_experience, parse_set_slot, parse_spawn_player, parse_time_update,
    parse_update_health, parse_window_items_tolerant,
)
from .server_utilities import ServerUtilitiesManager
from .shared_store import SharedServerData, SharedServerStore, make_server_key
from .slp_ping import (
    _configure_socket, abort_stream, compute_mod_diff, invalidate_fml_mod_cache, load_fml_mod_cache,
    mod_cache_path, ping_minecraft_server, probe_slp_mods, query_fml_mod_list, save_fml_mod_cache,
    step_fml_handshake,
)
from .telemetry import TelemetryTracker, empty_telemetry_snapshot
from .waypoints import (
    MAX_WAYPOINTS, VALID_WAYPOINT_CATEGORIES, WaypointStore, _SEED_RECEIPT_RE,
    distance_3d, extract_seed_from_chat, synced_feet_block_coords, synced_feet_xyz,
)

VALID_MODES = ("afk", "gtnh_interactive")
DEFAULT_PLUGIN_CHANNELS: tuple[str, ...] = ("FML|HS", "FML", "BQ_NET_CHAN", "VM_NET_CHAN", "modularui2")
_STOP_TOTAL_TIMEOUT, _BEFORE_STOP_HOOK_TIMEOUT, _RUNNER_CANCEL_TIMEOUT = 2.8, 1.2, 1.2
_CLOSE_STREAM_TIMEOUT, _AFK_STOP_TIMEOUT, _DISCONNECT_HOOK_TIMEOUT, _UI_COALESCE_DELAY = 0.8, 0.8, 1.0, 0.03

HANDLED_PLAY_PACKET_IDS: frozenset[int] = frozenset({
    PLAY_S2C_KEEP_ALIVE, PLAY_S2C_JOIN_GAME, PLAY_S2C_CHAT, PLAY_S2C_TIME_UPDATE,
    PLAY_S2C_UPDATE_HEALTH, PLAY_S2C_RESPAWN, PLAY_S2C_PLAYER_POS_LOOK, PLAY_S2C_HELD_ITEM_CHANGE,
    PLAY_S2C_SPAWN_PLAYER, PLAY_S2C_DESTROY_ENTITIES, PLAY_S2C_ENTITY_TELEPORT,
    PLAY_S2C_SET_EXPERIENCE, PLAY_S2C_OPEN_WINDOW, PLAY_S2C_CLOSE_WINDOW, PLAY_S2C_SET_SLOT,
    PLAY_S2C_WINDOW_ITEMS, PLAY_S2C_CONFIRM_TRANSACTION, PLAY_S2C_STATISTICS, PLAY_S2C_PLAYER_LIST_ITEM,
    PLAY_S2C_CUSTOM_PAYLOAD, PLAY_S2C_DISCONNECT,
})


def _delegate_attr(owner: str, attr: str) -> property:
    return property(
        lambda self: getattr(getattr(self, owner), attr),
        lambda self, value: setattr(getattr(self, owner), attr, value),
    )


_TELEMETRY_ALIASES: dict[str, str] = {
    "_health": "health", "_max_health": "max_health", "_is_dead": "is_dead_flag",
    "_death_history": "death_history", "_food": "food", "_saturation": "saturation",
    "_xp_level": "xp_level", "_xp_progress": "xp_progress", "_total_xp": "total_xp",
    "_world_age": "world_age", "_time_of_day": "time_of_day", "_tps_samples": "tps_samples",
    "_estimated_tps": "estimated_tps", "_online_players": "online_players", "_self_ping": "self_ping",
    "_nearby_players": "nearby_players", "_nearby_alert_ts": "nearby_alert_ts",
    "_nearby_alert_cooldown": "nearby_alert_cooldown", "_last_telemetry_emit": "last_telemetry_emit",
    "_telemetry_emit_interval": "telemetry_emit_interval",
}


class GtnhClient:
    HANDLED_PLAY_PACKET_IDS = HANDLED_PLAY_PACKET_IDS
    _configure_socket = staticmethod(_configure_socket)
    _abort_stream = staticmethod(abort_stream)
    _SEED_RECEIPT_RE = _SEED_RECEIPT_RE
    last_gui_status = _delegate_attr("afk", "last_gui_status")
    last_radar_status = _delegate_attr("afk", "last_radar_status")

    def __init__(
        self,
        *,
        server_host: str, server_port: int = 25565, account_type: str = "yggdrasil",
        login: str = "", password: str = "", authlib_server: str = "", player: str = "",
        cwd: str = "", auto_restart: bool = True, restart_delay: float = 5.0,
        catalog: ItemCatalog | None = None, connect_timeout: float = 30.0,
        handshake_timeout: float = 120.0, read_timeout: float = 90.0,
        player_tick_interval: float = 0.05, forge: bool = True,
        client_mods: dict[str, str] | None = None, query_mod_list: bool = True,
        on_player_resolved: Callable[[str], None] | None = None, mode: str = "gtnh_interactive",
        afk_config: dict[str, Any] | None = None, max_retries: int = -1,
        ignore_kick: bool = True, cfg_manager: Any = None, shared_store: SharedServerStore | None = None,
        slp_gate: bool | None = None, proxy_alias: str = "",
    ) -> None:
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid mode: {mode!r}")
        self.mode = mode
        self.cwd = cwd
        self.target_server = f"{server_host}:{server_port}"
        self.player = player or login or "Player"
        self.auto_restart = bool(auto_restart)
        self.restart_delay = float(restart_delay)
        self.max_retries = int(max_retries)
        self.ignore_kick = bool(ignore_kick)
        self._retry_count, self._kicked_no_relog, self.desired_online = 0, False, False
        self.ring_buffer = RingBuffer(max_len=300)
        self.subscribers: list[Callable[[dict[str, Any]], Any]] = []
        self.start_time, self.in_game_status, self.pending_auth = None, "offline", None

        self.inventory = InventoryManager(catalog=catalog)
        self.dimension, self._fml_override_dimension, self.entity_id = 0, None, None
        self.position: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._raw_eye_y, self.yaw, self.pitch = None, 0.0, 0.0
        self._on_ground, self._pos_synced = True, False
        self.auth_session, self.player_uuid, self.known_seed = None, "", None
        self.server_mods: dict[str, str] = {}
        self.packet_tap = PacketTap(maxlen=256)
        self.waypoints = WaypointStore(Path(self.cwd) / "waypoints.json" if self.cwd else None)
        self._channel_handlers: dict[str, list[Callable[[bytes], Any]]] = {}
        self._channel_send_locks: dict[str, asyncio.Lock] = {}
        self._on_online_hooks, self._on_disconnect_hooks = [], []
        self._on_before_stop_hooks, self._on_dimension_change_hooks = [], []
        self._on_window_open_hooks, self._on_window_close_hooks, self._on_window_slots_hooks = [], [], []
        self._stream, self._in_play, self._runner_task, self._state = None, False, None, "stopped"
        self._default_channels: tuple[str, ...] = DEFAULT_PLUGIN_CHANNELS
        self._extra_channels = list(self._default_channels)
        self._announced_channels: set[str] = set()
        self._lifecycle_lock, self._mode_lock, self._container_lock = (
            asyncio.Lock(), asyncio.Lock(), asyncio.Lock(),
        )
        self._container_open = self._container_opening = False
        self._container_window_id = self._container_window_type = self._container_coords = None
        self._container_open_waiter: asyncio.Future[int] | None = None
        self._container_items_waiter: asyncio.Future[bool] | None = None

        self.telemetry = TelemetryTracker(monotonic_fn=lambda: time.monotonic(), time_fn=lambda: time.time())
        self._low_health_disconnect_requested = False
        self._ui_coalesce_delay: float = _UI_COALESCE_DELAY
        self._last_inventory_emit_ts = self._last_container_emit_ts = None
        self._inventory_dirty = self._container_dirty = False
        self._ui_coalesce_task: asyncio.Task[None] | None = None

        self.server_host, self.server_port, self.shared_store = server_host, server_port, shared_store
        self._shared_data, self._shared_server_key = None, None
        self._resolved_server_key: tuple[str, int] | None = None
        self._slp_gate: bool | None = None if slp_gate is None else bool(slp_gate)
        self.proxy_alias: str = validate_proxy_alias(proxy_alias)
        self._backoff_failures: int = 0
        self._start_delay: float = 0.0
        self.account_type, self._login_name, self._password, self.authlib_server = (
            account_type, login, password, authlib_server,
        )
        self.connect_timeout = connect_timeout
        self.handshake_timeout, self.read_timeout = float(handshake_timeout), float(read_timeout)
        self.player_tick_interval, self.forge = float(player_tick_interval), forge
        self.client_mods: dict[str, str] = dict(client_mods) if client_mods else {}
        self.query_mod_list, self._on_player_resolved = bool(query_mod_list), on_player_resolved
        self._reconnect_cooldown: float | None = None
        self._handshake_mods: dict[str, str] = {}
        self._cached_mod_list: dict[str, str] = {}
        self.item_format: ItemWireFormat = ItemWireFormat()
        self._bad_packet_log_ts: dict[int, float] = {}

        merged_afk = dict(afk_config) if afk_config is not None else {"anti_afk": {"enabled": False}}
        relog = merged_afk.get("auto_relog")
        merged_afk["auto_relog"] = {
            "enabled": self.auto_restart, "delay": self.restart_delay,
            "retries": self.max_retries, "ignore_kick": self.ignore_kick,
            **(relog if isinstance(relog, dict) else {}),
        }
        self.afk = AfkController(self, config=merged_afk, cfg_manager=cfg_manager)
        self.server_utilities = ServerUtilitiesManager(self)
        if not isinstance(relog, dict):
            # Preserve the legacy constructor delay when no AFK relog settings were supplied.
            self.restart_delay = float(restart_delay)
        self.acquire_shared_data()

    @property
    def engine(self) -> str:
        return self.mode

    def subscribe(self, cb: Callable[[dict[str, Any]], Any]) -> None:
        if cb not in self.subscribers:
            self.subscribers.append(cb)

    def unsubscribe(self, cb: Callable[[dict[str, Any]], Any]) -> None:
        if cb in self.subscribers:
            self.subscribers.remove(cb)

    def _broadcast(self, item: dict[str, Any]) -> None:
        for cb in list(self.subscribers):
            try:
                result = cb(item)
                if isawaitable(result):
                    asyncio.ensure_future(result).add_done_callback(self._subscriber_done)
            except Exception:
                pass

    @staticmethod
    def _subscriber_done(task: asyncio.Future[Any]) -> None:
        if not task.cancelled():
            task.exception()

    def _redact(self, text: str) -> str:
        token = self.auth_session.access_token if self.auth_session else ""
        for secret in sorted((self._password, token), key=len, reverse=True):
            if secret:
                text = text.replace(secret, "[redacted]")
        return text

    def _log(self, text: str, *, raw: str | None = None) -> None:
        redacted_text = self._redact(text)
        redacted_raw = self._redact(raw) if raw is not None else None
        if redacted_raw is not None and "\u00a7" in redacted_raw:
            # Omit formatting if color codes split a secret in the raw log.
            plain_raw = re.sub(r"\u00a7.", "", redacted_raw)
            if self._redact(plain_raw) != plain_raw:
                redacted_raw = None
        self._broadcast(self.ring_buffer.append(redacted_text, raw=redacted_raw))

    def emit_event(self, event_type: str, data: Any) -> None:
        self._broadcast({"type": event_type, "data": data})

    def get_status(self) -> dict[str, Any]:
        return {
            "state": self._state, "mode": self.mode, "engine": self.mode,
            "desired_online": self.desired_online, "in_game": self.in_game_status,
            "uptime_seconds": max(0, int(time.time() - self.start_time)) if self.start_time is not None else 0,
            "pid": None, "target_server": self.target_server, "player": self.player, "player_uuid": self.player_uuid,
            "dimension": self.dimension, "pending_auth": self.pending_auth,
            "auto_restart": self.auto_restart, "free_slots": self.inventory.free_player_slots(),
            "known_seed": self.known_seed, "last_gui_status": self.afk.last_gui_status,
            "last_radar_status": self.afk.last_radar_status,
            "afk": self.afk.get_status(), "ftb_stats": self.server_utilities.get_compact_summary(),
            "telemetry": self.telemetry.summary(known_seed=self.known_seed),
        }

    def current_position_snapshot(self) -> dict[str, int] | None:
        if self.in_game_status != "online":
            return None
        coords = synced_feet_block_coords(
            self.position, pos_synced=self._pos_synced, raw_eye_y=self._raw_eye_y, allow_unsynced_nonzero=True,
        )
        if coords is None:
            return None
        return {"dim": int(self.dimension), "x": coords[0], "y": coords[1], "z": coords[2]}

    def _synced_feet_coords(self) -> tuple[int, int, int] | None:
        return synced_feet_block_coords(self.position, pos_synced=self._pos_synced, raw_eye_y=self._raw_eye_y)

    def _distance_to(self, x: float, y: float, z: float) -> float | None:
        feet = synced_feet_xyz(self.position, pos_synced=self._pos_synced, raw_eye_y=self._raw_eye_y)
        return distance_3d(feet, x, y, z)

    def known_mod_list(self) -> dict[str, str]:
        for source in (self.server_mods, self._handshake_mods):
            if source:
                return dict(source)
        if cached := self._load_cached_mod_list():
            return cached
        if self.client_mods:
            return dict(self.client_mods)
        return {}

    @property
    def is_dead(self) -> bool:
        return self.telemetry.is_dead

    def telemetry_snapshot(self) -> dict[str, Any]:
        return self.telemetry.snapshot(known_seed=self.known_seed, distance_fn=self._distance_to)

    def _reset_telemetry(self, *, emit: bool = False) -> None:
        had_data = self.telemetry.reset()
        self._low_health_disconnect_requested = False
        if emit and had_data:
            self._emit_telemetry(force=True)

    def _emit_telemetry(self, *, force: bool = False) -> None:
        if self.telemetry.should_emit(force=force):
            self.emit_event("telemetry", self.telemetry_snapshot())

    def _handle_time_update(self, world_age: int, time_of_day: int) -> None:
        self.afk.on_tps_update(self.telemetry.on_time_update(world_age, time_of_day))
        if (astro := self.telemetry.moon_alert_payload()) is not None:
            self.emit_event("moon_phase", astro)
        self._emit_telemetry(force=False)

    async def _handle_update_health(self, health: float, food: int, saturation: float) -> bool:
        guard = self.afk.config["low_health_guard"]
        updated = self.telemetry.on_update_health(
            health, food, saturation, dim=int(self.dimension), coords=self._synced_feet_coords(),
            auto_respawn=bool(guard["enabled"] and guard["auto_respawn"]), waypoints=self.waypoints,
        )
        if updated is None:
            return False
        hp_changed, prev_health, death_entry = updated
        self._emit_telemetry(force=hp_changed)
        assert self.telemetry.health is not None
        should_disconnect = await self.afk.on_health_update(
            self.telemetry.health, max_health=self.telemetry.max_health,
            food=self.telemetry.food, prev_health=prev_health, death_entry=death_entry,
        )
        if should_disconnect:
            self._low_health_disconnect_requested = True
            self.desired_online = False
            return True
        return False

    async def respawn(self) -> dict[str, Any]:
        if self.in_game_status != "online" or not self._in_play or self._stream is None:
            return {"ok": False, "code": "offline", "error": "Client is not online"}
        if not self.is_dead:
            return {"ok": False, "code": "not_dead", "error": "Player is not dead"}
        await self.send_packet(PLAY_C2S_CLIENT_STATUS, build_client_status(0))
        self._log("Sent respawn request (Client Status 0x16 action=0).")
        return {"ok": True, "respawned": True}

    @property
    def container_open(self) -> bool:
        return (
            self._container_open
            and self._container_window_id is not None
            and self.inventory.open_window_id == self._container_window_id
        )

    def is_container_open(self) -> bool:
        return self.container_open

    def is_container_session_active(self) -> bool:
        return self._container_opening or self.container_open

    def _vending_session_active(self) -> bool:
        vending = getattr(self, "vending", None)
        return bool(
            vending is not None
            and (getattr(vending, "session_open", False) or getattr(vending, "_auto_buy_owns_session", False))
        )

    def _container_precheck_error(self, *, opening: bool) -> dict[str, Any] | None:
        if self._vending_session_active():
            msg = (
                "Vending Machine session is open; close it before opening a container"
                if opening else
                "Vending Machine session is open; close it before interacting with another container"
            )
            err: dict[str, Any] = {"ok": False, "code": "vending_session_open", "error": msg}
            if opening:
                err["open"] = False
            return err
        if self.in_game_status != "online" or not self._in_play or self._stream is None:
            err = {"ok": False, "code": "offline", "error": "Client is not online"}
            if opening:
                err["open"] = False
            return err
        return None

    def container_snapshot(self) -> dict[str, Any]:
        return self.inventory.container_snapshot(
            active=self.container_open,
            coords=self._container_coords,
        )

    def _emit_container(self, snapshot: dict[str, Any] | None = None) -> None:
        self._last_container_emit_ts = time.monotonic()
        self._container_dirty = False
        if not self._inventory_dirty:
            self._cancel_ui_coalesce_task()
        self.emit_event("container", snapshot if snapshot is not None else self.container_snapshot())

    def _reset_container_session(self, *, emit: bool = False) -> None:
        was_open = self._container_open or self._container_window_id is not None
        self._container_open = False
        self._container_opening = False
        self._container_window_id = None
        self._container_window_type = None
        self._container_coords = None
        self._container_dirty = False
        if not self._inventory_dirty:
            self._cancel_ui_coalesce_task()
        open_waiter, self._container_open_waiter = self._container_open_waiter, None
        items_waiter, self._container_items_waiter = self._container_items_waiter, None
        if open_waiter is not None and not open_waiter.done():
            open_waiter.set_result(0)
        if items_waiter is not None and not items_waiter.done():
            items_waiter.set_result(False)
        if emit and was_open:
            self._emit_container()

    async def open_container(
        self, x: int, y: int, z: int, direction: int = 1, timeout: float = 4.0,
    ) -> dict[str, Any]:
        if (pre_err := self._container_precheck_error(opening=True)) is not None:
            return pre_err
        parsed_args = validate_open_container_args(x, y, z, direction, timeout)
        if isinstance(parsed_args, dict):
            return parsed_args
        ix, iy, iz, idir, fto = parsed_args

        async with self._container_lock:
            if (pre_err := self._container_precheck_error(opening=True)) is not None:
                return pre_err
            if self.container_open:
                await self._close_container_locked(emit=False)

            loop = asyncio.get_running_loop()
            open_waiter: asyncio.Future[int] = loop.create_future()
            items_waiter: asyncio.Future[bool] = loop.create_future()
            self._container_opening = True
            self._container_coords = {"dim": self.dimension, "x": ix, "y": iy, "z": iz, "direction": idir}
            self._container_open_waiter = open_waiter
            self._container_items_waiter = items_waiter
            deadline = loop.time() + fto
            try:
                await self.right_click_block(ix, iy, iz, direction=idir)
                try:
                    wid = await asyncio.wait_for(open_waiter, timeout=fto)
                except asyncio.TimeoutError:
                    self._reset_container_session(emit=False)
                    return {"ok": False, "code": "timeout", "open": False,
                            "error": "Timed out waiting for container window to open"}
                if wid <= 0 or not self.container_open:
                    self._reset_container_session(emit=False)
                    return {"ok": False, "code": "closed", "error": "Container closed before ready", "open": False}
                remaining = max(0.05, min(1.5, deadline - loop.time()))
                items_arrived = False
                try:
                    items_arrived = await asyncio.wait_for(items_waiter, timeout=remaining)
                except asyncio.TimeoutError:
                    items_arrived = False
                if not self.container_open:
                    self._reset_container_session(emit=False)
                    return {"ok": False, "code": "closed", "open": False,
                            "error": "Container closed before items loaded"}
                snapshot = self.container_snapshot()
                if not items_arrived:
                    self._emit_container(snapshot)
                return {"ok": True, **snapshot}
            except (OSError, RuntimeError, ValueError) as error:
                self._reset_container_session(emit=False)
                return {"ok": False, "code": "error", "error": str(error), "open": False}
            finally:
                self._container_opening = False
                if self._container_open_waiter is open_waiter:
                    self._container_open_waiter = None
                if self._container_items_waiter is items_waiter:
                    self._container_items_waiter = None
                if not open_waiter.done():
                    open_waiter.cancel()
                if not items_waiter.done():
                    items_waiter.cancel()

    async def click_container_slot(
        self, slot: int, button: int = 0, mode: int = 0, timeout: float = 3.0,
    ) -> dict[str, Any]:
        if (pre_err := self._container_precheck_error(opening=False)) is not None:
            return pre_err
        if (arg_err := validate_click_container_args(slot, button, mode)) is not None:
            return arg_err

        async with self._container_lock:
            if (pre_err := self._container_precheck_error(opening=False)) is not None:
                return pre_err
            wid = self._container_window_id
            if not self.container_open or wid is None:
                return {"ok": False, "code": "no_container", "error": "No container is currently open"}
            max_slot = max(len(self.inventory.open_window_slots), self.inventory.open_window_slot_count + 36)
            if slot != -999 and not 0 <= slot < max_slot:
                return {"ok": False, "code": "invalid_slot", "error": f"Invalid container slot index: {slot}"}
            result = await self.inventory.click_slot(
                self.send_packet, slot, button=button, mode=mode,
                window_id=wid, wait_confirm=True, timeout=timeout,
            )
            snapshot = self.container_snapshot()
            self._emit_container(snapshot)
            return {**result, "container": snapshot}

    async def close_container(self) -> dict[str, Any]:
        async with self._container_lock:
            return await self._close_container_locked(emit=True)

    async def _close_container_locked(self, *, emit: bool = True) -> dict[str, Any]:
        wid = self._container_window_id
        was_open = self._container_open or wid is not None
        self._reset_container_session(emit=False)
        if wid is not None and wid > 0:
            if self._in_play and self._stream is not None:
                with suppress(OSError, RuntimeError, asyncio.TimeoutError):
                    await asyncio.wait_for(self.close_window(wid), timeout=1.5)
            else:
                self.inventory.on_close_window(wid)
        snapshot = self.container_snapshot()
        if emit and was_open:
            self._emit_container(snapshot)
        return {"ok": True, **snapshot}

    def acquire_shared_data(
        self, *, host: str | None = None, port: int | None = None,
    ) -> SharedServerData | None:
        if host is not None and port is not None:
            self._resolved_server_key = make_server_key(host, port)
        if self.shared_store is None or self.mode != "gtnh_interactive":
            return None
        key = self._resolved_server_key or make_server_key(self.server_host, self.server_port)
        if self._shared_data is not None:
            if self._shared_server_key == key and self in self._shared_data._owners:
                return self._shared_data
            self.release_shared_data()
            self.inventory.item_registry.clear()
        data = self.shared_store.acquire(*key, self)
        self.inventory.bind_item_registry(data.item_registry)
        self._shared_data = data
        self._shared_server_key = key
        for name in ("quests", "vending"):
            manager = getattr(self, name, None)
            if manager is not None:
                manager._adopt_static_data(data)
        return data

    def release_shared_data(self) -> None:
        key = self._shared_server_key
        if key is None:
            return
        self._shared_data = None
        self._shared_server_key = None
        # An AFK hot switch keeps using the same Forge session for item lookups.
        self.inventory.item_registry = (
            self.inventory.item_registry.copy() if self._in_play and self.in_game_status != "offline" else {}
        )
        if self.shared_store is not None:
            self.shared_store.release(*key, self)

    def apply_connection_settings(
        self,
        *,
        server_host: str, server_port: int, account_type: str, login: str,
        password: str | None = None, authlib_server: str = "", player: str | None = None,
        reset_vending: bool = False, clear_ms_token: bool = False, proxy_alias: str | None = None,
    ) -> None:
        server_changed = (
            make_server_key(self.server_host, self.server_port)
            != make_server_key(server_host, server_port)
        )
        auth_changed = (
            self.account_type != account_type
            or self._login_name != login
            or (password is not None and self._password != password)
            or self.authlib_server != authlib_server
        )
        is_live = self._in_play and self.in_game_status != "offline"
        if server_changed and not is_live:
            self._resolved_server_key = None
            self.release_shared_data()
            self.server_mods.clear()
            self.known_seed = None
            self.telemetry.clear_server_history()
            self.server_utilities.reset_server_state()
            self.inventory.item_registry = {}
            quests = getattr(self, "quests", None)
            if quests is not None and hasattr(quests, "_reset"):
                quests._reset()
            vending = getattr(self, "vending", None)
            if vending is not None:
                vending._clear_trade_db(release_shared=False)
        elif server_changed:
            self._resolved_server_key = None
            self.known_seed = None
        if server_changed and reset_vending:
            vending = getattr(self, "vending", None)
            if vending is not None:
                vending.coords = None
                if vending.auto_buy_config.get("enabled"):
                    vending.set_auto_buy_config({**vending.auto_buy_config, "enabled": False})
        self.server_host = server_host
        self.server_port = server_port
        self.target_server = (
            f"[{server_host}]:{server_port}" if ":" in server_host else f"{server_host}:{server_port}"
        )
        self.account_type = account_type
        self._login_name = login
        if password is not None:
            self._password = password
        if proxy_alias is not None:
            self.proxy_alias = validate_proxy_alias(proxy_alias)
        self.authlib_server = authlib_server
        if player is not None and not is_live:
            self.player = player
        if auth_changed:
            self.auth_session = None
            self.pending_auth = None
        if clear_ms_token and self.cwd:
            token_path = Path(self.cwd) / "ms_token.json"
            with suppress(OSError):
                if token_path.exists():
                    token_path.unlink()
        if server_changed and not is_live and self.mode == "gtnh_interactive":
            self.acquire_shared_data()

    async def set_mode(self, mode: str) -> dict[str, Any]:
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid mode: {mode!r}")
        async with self._mode_lock:
            if mode == self.mode:
                return {"ok": True, "mode": self.mode, "changed": False, "hot_switched": False}

            was_online = self.in_game_status == "online" and self._in_play
            vending = getattr(self, "vending", None)
            quests = getattr(self, "quests", None)
            if mode == "afk":
                if self.container_open and was_online:
                    with suppress(Exception):
                        await asyncio.wait_for(self.close_container(), timeout=2.0)
                else:
                    self._reset_container_session(emit=True)
                if vending is not None and getattr(vending, "session_open", False) and was_online:
                    with suppress(Exception):
                        await asyncio.wait_for(vending.close_session(), timeout=2.0)
                self.mode = mode
                self.release_shared_data()
                if quests is not None:
                    quests.set_enabled(False)
                if vending is not None:
                    vending.set_enabled(False)
                self._log(
                    "Switched to AFK Lite mode (connection preserved, heavy GTNH caches cleared)."
                    if was_online else "Switched to AFK Lite mode."
                )
            else:
                self.mode = mode
                self.acquire_shared_data()
                if quests is not None:
                    quests.set_enabled(True)
                if vending is not None:
                    vending.set_enabled(True)
                if was_online:
                    self._log(
                        "Switched to GTNH Interactive mode "
                        "(requesting live quest & vending sync on active connection)..."
                    )
                    if quests is not None:
                        with suppress(Exception):
                            await quests.request_bulk_sync()
                    if vending is not None:
                        with suppress(Exception):
                            await vending.request_bulk_sync()
                else:
                    self._log("Switched to GTNH Interactive mode.")

            self.emit_event("status", self.get_status())
            if mode == "gtnh_interactive":
                self._emit_inventory()
            return {"ok": True, "mode": self.mode, "changed": True, "hot_switched": was_online}

    def _mark_connecting(self) -> None:
        self._state = "starting"
        self.in_game_status = "connecting"
        self.start_time = time.time()

    def _should_slp_gate(self) -> bool:
        if self._slp_gate is not None:
            return self._slp_gate
        return bool(self.query_mod_list and self._retry_count > 0)

    async def start(self, *, start_delay: float = 0.0) -> bool:
        async with self._lifecycle_lock:
            task = self._runner_task
            if task is not None:
                if task is asyncio.current_task() or (not task.done() and self._state != "stopped"):
                    return True
                with suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(asyncio.shield(asyncio.gather(task, return_exceptions=True)), timeout=1.0)
            self.desired_online = True
            self._retry_count = 0
            self._backoff_failures = 0
            self._start_delay = max(0.0, float(start_delay))
            self._kicked_no_relog = False
            self._low_health_disconnect_requested = False
            self._reconnect_cooldown = None
            self._clear_auth_prompt()
            self._mark_connecting()
            self._log(f"Starting connection to {self.target_server} ({self.account_type})...")
            self._runner_task = asyncio.create_task(self._run_loop())
            self.afk.start_tasks()
            self.emit_event("status", self.get_status())
        return True

    async def stop(self) -> bool:
        async with self._lifecycle_lock:
            self.desired_online = False
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _STOP_TOTAL_TIMEOUT
            try:
                for hook in list(self._on_before_stop_hooks):
                    remaining = deadline - loop.time()
                    if remaining <= 0.1:
                        self._log("Before-stop hook skipped (shutdown deadline reached).")
                        break
                    try:
                        await asyncio.wait_for(hook(), timeout=min(_BEFORE_STOP_HOOK_TIMEOUT, remaining))
                    except Exception as error:
                        self._log(f"Before-stop hook failed ({type(error).__name__}).")
            finally:
                task = self._runner_task
                try:
                    if task is not None and task is not asyncio.current_task():
                        if not task.done():
                            task.cancel()
                        remaining = max(0.2, deadline - loop.time())
                        done, pending = await asyncio.wait({task}, timeout=min(_RUNNER_CANCEL_TIMEOUT, remaining))
                        if pending:
                            if self._stream is not None:
                                self._abort_stream(self._stream)
                            task.cancel()
                            grace = min(0.3, max(0.1, deadline - loop.time()))
                            done, pending = await asyncio.wait({task}, timeout=grace)
                        if task in done and not task.cancelled():
                            with suppress(Exception):
                                task.exception()
                finally:
                    close_budget = min(_CLOSE_STREAM_TIMEOUT, max(0.2, deadline - loop.time()))
                    await self._close_stream(timeout=close_budget)
                    afk_budget = min(_AFK_STOP_TIMEOUT, max(0.2, deadline - loop.time()))
                    with suppress(asyncio.TimeoutError, Exception):
                        await asyncio.wait_for(self.afk.stop_tasks(), timeout=afk_budget)
                    await self._cancel_ui_coalescer_async(reset_timestamps=True)
                    if task is not asyncio.current_task():
                        self._runner_task = None
                    self._clear_auth_prompt()
                    if task is None or self._state != "stopped" or self.in_game_status != "offline":
                        await self._finish_disconnect()
                    else:
                        self._reset_container_session(emit=True)
                        self._reset_telemetry(emit=True)
                        self.release_shared_data()
                        self.emit_event("status", self.get_status())
        return True

    async def _close_stream(self, *, timeout: float = _CLOSE_STREAM_TIMEOUT) -> None:
        self._in_play = False
        self._announced_channels.clear()
        stream = self._stream
        if stream is not None:
            if self._stream is stream:
                self._stream = None
            try:
                await asyncio.wait_for(stream.close(), timeout=timeout)
            except asyncio.CancelledError:
                self._abort_stream(stream)
                raise
            except asyncio.TimeoutError:
                self._abort_stream(stream)
                self._log("Connection close timed out; aborted transport.")
            except Exception as error:
                self._abort_stream(stream)
                self._log(f"Connection close failed ({type(error).__name__}).")

    async def _finish_disconnect(self, *, reconnecting: bool = False) -> None:
        self._state = "reconnecting" if reconnecting else "stopped"
        self.in_game_status = "offline"
        self.start_time = None
        if not reconnecting:
            self._resolved_server_key = None
            self._backoff_failures = 0
            self._start_delay = 0.0
        self._raw_eye_y = None
        self._announced_channels.clear()
        self.item_format = ItemWireFormat()
        await self._cancel_ui_coalescer_async(reset_timestamps=True)
        self._reset_container_session(emit=True)
        self._reset_telemetry(emit=True)
        self.inventory.reset()
        self.release_shared_data()
        for hook in list(self._on_disconnect_hooks):
            try:
                result = hook()
                if isawaitable(result):
                    await asyncio.wait_for(result, timeout=_DISCONNECT_HOOK_TIMEOUT)
            except Exception as error:
                self._log(f"Disconnect hook failed ({type(error).__name__}).")
        self.emit_event("status", self.get_status())

    async def _run_loop(self) -> None:
        try:
            initial_delay = self._start_delay
            self._start_delay = 0.0
            if initial_delay > 0.0 and self.desired_online:
                await asyncio.sleep(initial_delay)
            while self.desired_online:
                auth_failed = False
                try:
                    await self._connect_once()
                except AuthError as error:
                    auth_failed = not getattr(error, "retryable", False)
                    retry_after = getattr(error, "retry_after", None)
                    if retry_after is not None and not auth_failed:
                        self._reconnect_cooldown = max(self._reconnect_cooldown or 0.0, float(retry_after))
                    if self.desired_online:
                        if auth_failed:
                            if self.pending_auth is None or self.pending_auth["type"] != "auth_error":
                                self._report_auth_error(error)
                        else:
                            self._log(f"Authentication temporarily failed: {error}")
                except asyncio.TimeoutError:
                    if self.desired_online:
                        self._log("Connection or login timed out.")
                except asyncio.IncompleteReadError:
                    if self.desired_online:
                        self._log("Connection closed by server.")
                except Exception as error:
                    if self.desired_online:
                        detail = f": {error}" if str(error) else ""
                        self._log(f"Connection failed ({type(error).__name__}){detail}")

                if not self.desired_online:
                    break
                cooldown = getattr(self, "_reconnect_cooldown", None)
                self._reconnect_cooldown = None
                if auth_failed:
                    self._log("Auto-relog paused after authentication failure; fix credentials or retry manually.")
                    break
                if self._kicked_no_relog:
                    self._log("Kick message received with ignore_kick disabled; auto-relog paused.")
                    break
                if not self.desired_online or not self.auto_restart:
                    break
                if self.max_retries >= 0 and self._retry_count >= self.max_retries:
                    self._log(f"Reached max auto-relog retries ({self.max_retries}); stopping.")
                    self.emit_event("relog_exhausted", {"max_retries": self.max_retries})
                    break
                self._retry_count += 1
                await self._close_stream()
                if not self.desired_online:
                    break
                await self._finish_disconnect(reconnecting=True)
                base_delay = max(0.0, float(self.restart_delay))
                max_backoff = max(120.0, base_delay)
                exp_delay = min(max_backoff, base_delay * (2 ** min(self._backoff_failures, 6)))
                self._backoff_failures += 1
                delay = max(exp_delay, cooldown) if cooldown else exp_delay
                if delay > base_delay:
                    self._log(f"Waiting {int(delay)}s before next reconnect...")
                await asyncio.sleep(delay)
                if self.desired_online and self.auto_restart:
                    self._mark_connecting()
                    self.emit_event("status", self.get_status())
                else:
                    break
        finally:
            self.desired_online = False
            self._state = "stopped"
            try:
                await self._close_stream()
                await self.afk.stop_tasks()
            finally:
                try:
                    await self._finish_disconnect()
                finally:
                    if self._runner_task is asyncio.current_task():
                        self._runner_task = None

    def _on_auth_prompt(self, url: str, code: str) -> None:
        self.pending_auth = {"type": "microsoft_device_code", "url": url, "code": code}
        self._log(f"Microsoft sign-in: visit {url} and enter code {code}.")
        self.emit_event("auth_prompt", self.pending_auth)

    def _report_auth_error(self, error: AuthError) -> None:
        message = self._redact(str(error))
        self.pending_auth = {"type": "auth_error", "message": message}
        self.emit_event("auth_prompt", self.pending_auth)
        self._log(f"Authentication failed: {error}")

    def _clear_auth_prompt(self) -> None:
        if self.pending_auth is not None:
            self.pending_auth = None
            self.emit_event("auth_prompt", None)

    def _load_cached_mod_list(self) -> dict[str, str]:
        if self._cached_mod_list:
            return dict(self._cached_mod_list)
        mods = load_fml_mod_cache(self.cwd, self.target_server)
        if mods:
            self._cached_mod_list = dict(mods)
        return mods

    def _save_cached_mod_list(self, mods: dict[str, str]) -> None:
        if not mods:
            return
        self._cached_mod_list = dict(mods)
        save_fml_mod_cache(self.cwd, self.target_server, mods)

    def _invalidate_cached_mod_list(self) -> None:
        self._cached_mod_list.clear()
        invalidate_fml_mod_cache(self.cwd, self.target_server)

    async def _query_server_mod_list_once(self) -> dict[str, str]:
        ping_timeout = min(max(self.connect_timeout, 10.0), 15.0)
        kw: dict[str, Any] = {"forge": self.forge, "timeout": ping_timeout}
        if self.proxy_alias:
            kw["proxy_alias"] = self.proxy_alias
        result = await ping_minecraft_server(self.server_host, self.server_port, **kw)
        modinfo = result.get("modinfo")
        mods = modinfo.get("mods") if isinstance(modinfo, dict) else None
        return dict(mods) if isinstance(mods, dict) else {}

    async def _query_server_mod_list(self) -> tuple[dict[str, str], bool]:
        return await query_fml_mod_list(
            client_mods=self.client_mods, forge=self.forge, query_enabled=self.query_mod_list,
            load_cached=self._load_cached_mod_list, save_cached=self._save_cached_mod_list,
            query_once=self._query_server_mod_list_once, log_fn=self._log,
        )

    async def _connect_once(self) -> None:
        self.acquire_shared_data()
        srv_timeout = min(2.0, max(0.5, self.connect_timeout * 0.25))
        resolved_host, resolved_port, used_srv = await resolve_minecraft_srv(
            self.server_host, self.server_port, timeout=srv_timeout,
        )
        if used_srv:
            self._log(f"Resolved SRV _minecraft._tcp.{self.server_host} -> {resolved_host}:{resolved_port}.")
        if used_srv or make_server_key(resolved_host, resolved_port) != make_server_key(self.server_host, self.server_port):
            self.acquire_shared_data(host=resolved_host, port=resolved_port)

        probed_mods: tuple[dict[str, str], bool] | None = None
        if self._should_slp_gate():
            self._state = "probing_slp"
            self.in_game_status = "connecting"
            self.emit_event("status", self.get_status())
            probed_mods = await probe_slp_mods(
                host=self.server_host, port=self.server_port, forge=self.forge,
                timeout=min(5.0, max(1.0, self.connect_timeout)), ping_fn=ping_minecraft_server,
                client_mods=self.client_mods, load_cached=self._load_cached_mod_list,
                save_cached=self._save_cached_mod_list, log_fn=self._log, proxy_alias=self.proxy_alias,
            )

        self._state = "authenticating"
        self.in_game_status = "connecting"
        self.emit_event("status", self.get_status())
        token_cache_path = Path(self.cwd) / "ms_token.json" if self.cwd else None
        try:
            auth = await authenticate_from_config(
                account_type=self.account_type, login=self._login_name or self.player,
                password=self._password, authlib_server=self.authlib_server,
                token_cache_path=token_cache_path, on_auth_prompt=self._on_auth_prompt,
            )
        except AuthError as error:
            if not getattr(error, "retryable", False):
                self._report_auth_error(error)
            raise
        self.auth_session = auth
        self._clear_auth_prompt()
        self.player = auth.username
        self.player_uuid = auth.uuid
        if self._on_player_resolved is not None and auth.username:
            with suppress(Exception):
                self._on_player_resolved(auth.username)
        self._state = "connecting"
        self.emit_event("status", self.get_status())

        if probed_mods is not None:
            self._handshake_mods, from_cache = probed_mods
        else:
            self._handshake_mods, from_cache = await self._query_server_mod_list()
        if self._handshake_mods:
            source = "cache" if from_cache else "server status ping"
            self._log(f"Loaded {len(self._handshake_mods)} Forge mods from {source}.")
        self._update_item_format(self._handshake_mods)

        conn_kw: dict[str, Any] = {"connect_timeout": self.connect_timeout}
        if self.proxy_alias:
            conn_kw["proxy_alias"] = self.proxy_alias
        reader, writer = await open_proxied_connection(resolved_host, resolved_port, **conn_kw)
        _configure_socket(writer)
        self._log(f"Connected to {self.target_server}, logging in as {auth.username}...")
        stream = self._stream = PacketStream(reader, writer, max_packet_size=LOGIN_MAX_PACKET_SIZE)
        self._in_play = False
        self._on_ground = True
        self._low_health_disconnect_requested = False
        self._reset_fml_state()
        await stream.write_packet(
            HANDSHAKE_C2S_HANDSHAKE,
            build_handshake(self.server_host, resolved_port, next_state=2, forge=self.forge),
        )
        await stream.write_packet(LOGIN_C2S_START, build_login_start(auth.username))
        login_timeout = max(self.connect_timeout, 60.0)
        try:
            await asyncio.wait_for(self._login_to_server(stream, auth), timeout=login_timeout)
        except asyncio.TimeoutError:
            self._log(f"Login handshake timed out after {int(login_timeout)}s.")
            raise
        stream.set_max_packet_size(PLAY_MAX_PACKET_SIZE)
        self._in_play = True
        await self._play_loop(stream)

    def _handle_disconnect_reason(self, reason: str) -> None:
        if "mod rejection" in reason.casefold() and (not self.server_mods or self.server_mods == self._handshake_mods):
            self._invalidate_cached_mod_list()
        self._maybe_set_cooldown(reason)

    def _maybe_set_cooldown(self, reason: str) -> None:
        lowered = reason.casefold()
        if any(tok in reason or tok in lowered for tok in ("频繁", "稍后重试", "too fast", "too many", "cooldown", "throttle")):
            self._reconnect_cooldown = 20.0

    async def _login_to_server(self, stream: PacketStream, auth: AuthSession) -> None:
        while True:
            packet_id, payload = await stream.read_packet()
            if packet_id == LOGIN_S2C_DISCONNECT:
                reason = extract_chat_text(parse_login_disconnect(payload))
                self._handle_disconnect_reason(reason)
                self.emit_event("disconnect_reason", {"reason": reason, "kicked": True})
                raise ConnectionError(reason)
            if packet_id == LOGIN_S2C_ENCRYPTION_REQUEST:
                if auth.auth_mode == "offline":
                    raise AuthError(
                        "Server requires online authentication (encryption requested), "
                        "but this instance is configured for offline mode."
                    )
                request = parse_encryption_request(payload)
                server_id, public_key, verify_token = (
                    request["server_id"], request["public_key"], request["verify_token"],
                )
                shared_secret = os.urandom(16)
                server_hash = minecraft_server_hash(server_id, shared_secret, public_key)
                await join_minecraft_server(auth, server_hash)
                encrypted = encrypt_login_secrets(public_key, shared_secret, verify_token)
                await stream.write_packet(
                    LOGIN_C2S_ENCRYPTION_RESPONSE, build_encryption_response(*encrypted),
                )
                stream.enable_encryption(shared_secret)
            elif packet_id == LOGIN_S2C_SUCCESS:
                login = parse_login_success(payload)
                self.player = login["username"]
                self.player_uuid = login["uuid"]
                return

    async def _player_tick_loop(self, stream: PacketStream) -> None:
        """Send 20Hz C03PacketPlayer (0x03) ticks once positioned so 1.7.10 server runs
        EntityPlayerMP.onUpdateEntity() and increments StatList.minutesPlayedStat (FTB playtime)."""
        interval = self.player_tick_interval
        if interval <= 0:
            return
        next_tick = time.monotonic() + interval
        while self._stream is stream:
            delay = next_tick - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            now = time.monotonic()
            if now - next_tick > interval * 2:
                next_tick = now + interval
            else:
                next_tick += interval
            if self._stream is not stream:
                return
            if self.in_game_status == "online" and self._pos_synced:
                try:
                    await stream.write_packet(
                        PLAY_C2S_PLAYER,
                        build_player_on_ground(self._on_ground),
                    )
                except (ConnectionError, OSError, RuntimeError):
                    return

    async def _play_loop(self, stream: PacketStream) -> None:
        fml_state = "HELLO"
        prev_write_tap = getattr(stream, "_on_write_tap", None)
        stream._on_write_tap = self._record_c2s_packet
        tick_task = asyncio.create_task(self._player_tick_loop(stream))
        try:
            await self._play_loop_body(stream, fml_state)
        finally:
            if getattr(stream, "_on_write_tap", None) == self._record_c2s_packet:
                stream._on_write_tap = prev_write_tap
            self._pos_synced = False
            self._raw_eye_y = None
            await self._cancel_ui_coalescer_async()
            tick_task.cancel()
            with suppress(asyncio.CancelledError):
                await tick_task

    def _record_c2s_packet(self, packet_id: int, body_len: int, payload: bytes) -> None:
        self.packet_tap.record_c2s_payload(packet_id, body_len, payload)

    async def _play_loop_body(self, stream: PacketStream, fml_state: str) -> None:
        handled_ids = self.HANDLED_PLAY_PACKET_IDS
        last_rx_entry: list[dict[str, Any] | None] = [None]

        def _on_rx_meta(pid: int, length: int, skipped: bool) -> None:
            last_rx_entry[0] = self.packet_tap.record_rx(pid, length, skipped=skipped)

        while self._stream is stream:
            online = self.in_game_status == "online"
            timeout = self.read_timeout if online else self.handshake_timeout
            idle_timeout = min(timeout, 45.0) if (not online and timeout > 0) else (timeout if timeout > 0 else None)
            last_progress_bytes = 0
            last_progress_ts = time.monotonic()
            last_rx_entry[0] = None

            def _on_handshake_progress(received: int, total: int) -> None:
                nonlocal last_progress_bytes, last_progress_ts
                if received >= total:
                    return
                now = time.monotonic()
                if received - last_progress_bytes >= 131_072 or (now - last_progress_ts >= 8.0 and received > last_progress_bytes):
                    last_progress_bytes = received
                    last_progress_ts = now
                    pct = int(received * 100 / total) if total > 0 else 0
                    self._log(
                        f"Downloading Forge handshake data: {received // 1024} KB / {total // 1024} KB ({pct}%)..."
                    )

            try:
                packet_id, payload = await stream.read_packet(
                    idle_timeout=idle_timeout,
                    on_progress=None if online else _on_handshake_progress,
                    keep_packet_ids=handled_ids,
                    on_packet_meta=_on_rx_meta,
                )
            except asyncio.TimeoutError:
                if online:
                    self._log(f"Connection timed out (no packets for {int(timeout)}s).")
                else:
                    self._log(f"FML handshake stalled (no data for {int(idle_timeout or timeout)}s), reconnecting...")
                return
            rx_entry = last_rx_entry[0]
            if rx_entry is not None and rx_entry.get("skipped"):
                continue
            keep_running, fml_state = await self._dispatch_play_packet(
                stream, packet_id, payload, fml_state, rx_entry
            )
            if not keep_running:
                return

    def _decode_play(
        self, packet_id: int, payload: bytes, parser: Callable[[bytes], Any],
    ) -> Any:
        try:
            return parser(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
            return None

    async def _dispatch_play_packet(
        self,
        stream: PacketStream, packet_id: int, payload: bytes, fml_state: str,
        rx_entry: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        if packet_id == PLAY_S2C_KEEP_ALIVE:
            await stream.write_packet(PLAY_C2S_KEEP_ALIVE, build_keep_alive(parse_keep_alive(payload)))
        elif packet_id == PLAY_S2C_CUSTOM_PAYLOAD:
            return True, await self._on_play_custom_payload(packet_id, payload, fml_state, rx_entry)
        elif packet_id == PLAY_S2C_UPDATE_HEALTH:
            return (not await self._on_play_update_health(packet_id, payload)), fml_state
        elif packet_id == PLAY_S2C_DISCONNECT:
            self._on_play_disconnect(payload)
            return False, fml_state
        elif packet_id == PLAY_S2C_TIME_UPDATE:
            self._on_play_time_update(packet_id, payload)
        elif packet_id == PLAY_S2C_PLAYER_POS_LOOK:
            await self._on_play_player_pos_look(stream, payload)
        elif packet_id == PLAY_S2C_CHAT:
            self._on_play_chat(payload)
        elif packet_id == PLAY_S2C_SET_SLOT:
            await self._on_play_set_slot(packet_id, payload)
        elif packet_id == PLAY_S2C_WINDOW_ITEMS:
            await self._on_play_window_items(packet_id, payload)
        elif packet_id == PLAY_S2C_OPEN_WINDOW:
            await self._on_play_open_window(packet_id, payload)
        elif packet_id == PLAY_S2C_CLOSE_WINDOW:
            await self._on_play_close_window(payload)
        elif packet_id == PLAY_S2C_CONFIRM_TRANSACTION:
            self.inventory.on_confirm_transaction(**parse_confirm_transaction(payload))
        elif packet_id == PLAY_S2C_STATISTICS:
            self.server_utilities.on_statistics_packet(payload)
        elif packet_id == PLAY_S2C_HELD_ITEM_CHANGE:
            await self._on_play_held_item_change(payload)
        elif packet_id == PLAY_S2C_SET_EXPERIENCE:
            self._on_play_set_experience(packet_id, payload)
        elif packet_id == PLAY_S2C_PLAYER_LIST_ITEM:
            self._on_play_player_list_item(packet_id, payload)
        elif packet_id == PLAY_S2C_SPAWN_PLAYER:
            self._on_play_spawn_player(packet_id, payload)
        elif packet_id == PLAY_S2C_DESTROY_ENTITIES:
            self._on_play_destroy_entities(packet_id, payload)
        elif packet_id == PLAY_S2C_ENTITY_TELEPORT:
            self._on_play_entity_teleport(packet_id, payload)
        elif packet_id == PLAY_S2C_JOIN_GAME:
            self._on_play_join_game(payload)
        elif packet_id == PLAY_S2C_RESPAWN:
            await self._on_play_respawn(payload)
        return True, fml_state

    @staticmethod
    async def _invoke_hooks(hooks: list[Callable[..., Any]], *args: Any) -> None:
        for hook in list(hooks):
            with suppress(Exception):
                res = hook(*args)
                if isawaitable(res):
                    await res

    def _on_play_join_game(self, payload: bytes) -> None:
        game = parse_join_game(payload)
        self._retry_count = 0
        self._backoff_failures = 0
        self._kicked_no_relog = False
        self.telemetry.on_join_game()
        self.entity_id = int(game["entity_id"])
        dim = int(game["dimension"])
        if (
            not game.get("has_int32_dimension")
            and self._fml_override_dimension is not None
            and (self._fml_override_dimension & 0xFF) == (dim & 0xFF)
        ):
            dim = self._fml_override_dimension
        self.dimension = dim
        self._state = "running"
        became_online = self.in_game_status != "online"
        self.in_game_status = "online"
        self._log(f"{self.player} joined {self.target_server} (dimension {self.dimension}).")
        self.emit_event("status", self.get_status())
        if became_online:
            for hook in list(self._on_online_hooks):
                with suppress(Exception):
                    hook()

    async def _on_play_respawn(self, payload: bytes) -> None:
        self._pos_synced = False
        self._raw_eye_y = None
        self.telemetry.on_respawn()
        self.afk._death_alerted = False
        self._reset_container_session(emit=True)
        self.dimension = int(parse_respawn(payload)["dimension"])
        await self._invoke_hooks(self._on_dimension_change_hooks, self.dimension)
        self.emit_event("status", self.get_status())

    def _on_play_time_update(self, packet_id: int, payload: bytes) -> None:
        if (time_data := self._decode_play(packet_id, payload, parse_time_update)) is not None:
            self._handle_time_update(time_data["world_age"], time_data["time_of_day"])

    async def _on_play_update_health(self, packet_id: int, payload: bytes) -> bool:
        if (hp_data := self._decode_play(packet_id, payload, parse_update_health)) is None:
            return False
        return await self._handle_update_health(
            float(hp_data["health"]), int(hp_data["food"]), float(hp_data["saturation"]),
        )

    def _on_play_set_experience(self, packet_id: int, payload: bytes) -> None:
        if (xp_data := self._decode_play(packet_id, payload, parse_set_experience)) is not None:
            self.telemetry.on_set_experience(
                float(xp_data["progress"]), int(xp_data["level"]), int(xp_data["total_xp"]),
            )
            self._emit_telemetry(force=False)

    def _on_play_player_list_item(self, packet_id: int, payload: bytes) -> None:
        if (entry := self._decode_play(packet_id, payload, parse_player_list_item)) is not None:
            if self.telemetry.on_player_list_item(
                str(entry["name"]), bool(entry["online"]), int(entry["ping"]), self_player=self.player,
            ):
                self._emit_telemetry(force=False)

    def _on_play_spawn_player(self, packet_id: int, payload: bytes) -> None:
        if (spawned := self._decode_play(packet_id, payload, parse_spawn_player)) is None:
            return
        changed, alert = self.telemetry.on_spawn_player(
            spawned, self_entity_id=self.entity_id, self_player=self.player,
            self_uuid=self.player_uuid, dim=int(self.dimension), distance_fn=self._distance_to,
        )
        if alert is not None:
            self.emit_event("nearby_player", alert)
        if changed:
            self._emit_telemetry(force=False)

    def _on_play_destroy_entities(self, packet_id: int, payload: bytes) -> None:
        entity_ids = self._decode_play(packet_id, payload, parse_destroy_entities)
        if entity_ids is not None and self.telemetry.on_destroy_entities(entity_ids):
            self._emit_telemetry(force=False)

    def _on_play_entity_teleport(self, packet_id: int, payload: bytes) -> None:
        tp = self._decode_play(packet_id, payload, parse_entity_teleport)
        if tp is not None and self.telemetry.on_entity_teleport(tp, distance_fn=self._distance_to):
            self._emit_telemetry(force=False)

    def _maybe_extract_seed(self, plain_text: str) -> None:
        normalized = extract_seed_from_chat(plain_text, pattern=self._SEED_RECEIPT_RE)
        if normalized is not None and self.known_seed != normalized:
            self.known_seed = normalized
            self._emit_telemetry(force=True)
            self.emit_event("status", self.get_status())

    def _on_play_chat(self, payload: bytes) -> None:
        raw_json = parse_chat(payload)
        plain = extract_chat_text(raw_json, strip_colors=True)
        formatted = extract_chat_text(raw_json, strip_colors=False)
        self._maybe_extract_seed(plain)
        self._log(plain, raw=formatted)
        self.emit_event("chat", {"text": plain, "raw": formatted})

    async def _on_play_player_pos_look(self, stream: PacketStream, payload: bytes) -> None:
        pos = parse_player_pos_look(payload)
        x, y, z = float(pos["x"]), float(pos["y"]), float(pos["z"])
        self.position = (x, y, z)
        self._raw_eye_y = y
        self.yaw = float(pos["yaw"])
        self.pitch = float(pos["pitch"])
        self._on_ground = bool(pos["on_ground"])
        await stream.write_packet(
            PLAY_C2S_PLAYER_POS_LOOK,
            build_player_pos_look(x, y - 1.62, y, z, self.yaw, self.pitch, self._on_ground),
        )
        self._pos_synced = True

    async def _on_play_held_item_change(self, payload: bytes) -> None:
        self.inventory.on_held_item_change(parse_held_item_change(payload))
        had_container_dirty = self._container_dirty and self.container_open
        await self._cancel_ui_coalescer_async()
        self._emit_inventory()
        if had_container_dirty:
            self._emit_container()

    async def _on_play_open_window(self, packet_id: int, payload: bytes) -> None:
        if (window := self._decode_play(packet_id, payload, parse_open_window)) is None:
            return
        wid = int(window["window_id"])
        wtype = int(window["window_type"])
        title = str(window["title"])
        slot_count = int(window["slot_count"])
        info = (wid, title, slot_count)
        await self._cancel_ui_coalescer_async()
        self.inventory.on_open_window(wid, title, slot_count, window_type=wtype)
        if (
            self._container_opening
            and self._container_open_waiter is not None
            and not self._container_open_waiter.done()
        ):
            self._container_window_id = wid
            self._container_window_type = wtype
            self._container_open = True
            self._container_open_waiter.set_result(wid)
        elif self._container_open and self._container_window_id != wid:
            self._reset_container_session(emit=True)
        await self._invoke_hooks(self._on_window_open_hooks, *info)
        self._emit_inventory()

    async def _on_play_close_window(self, payload: bytes) -> None:
        closed_wid = parse_close_window(payload)
        await self._cancel_ui_coalescer_async()
        self.inventory.on_close_window(closed_wid)
        if self._container_window_id is not None and closed_wid == self._container_window_id:
            self._reset_container_session(emit=True)
        await self._invoke_hooks(self._on_window_close_hooks, closed_wid)
        self._emit_inventory()

    async def _on_play_set_slot(self, packet_id: int, payload: bytes) -> None:
        slot_data = self._decode_play(
            packet_id, payload, lambda data: parse_set_slot(data, item_format=self.item_format),
        )
        if slot_data is None:
            return
        self.inventory.on_set_slot(**slot_data)
        include_container = self.container_open and (
            slot_data["window_id"] == self._container_window_id
            or (slot_data["window_id"] == -1 and slot_data["slot"] == -1)
        )
        self._coalesce_ui_emit(include_container=include_container)
        if slot_data["window_id"] > 0:
            await self._invoke_hooks(self._on_window_slots_hooks, slot_data["window_id"])

    async def _on_play_window_items(self, packet_id: int, payload: bytes) -> None:
        parsed = self._decode_play(
            packet_id, payload, lambda data: parse_window_items_tolerant(data, item_format=self.item_format),
        )
        if parsed is None:
            return
        window_id, items, parse_error = parsed
        self.inventory.on_window_items(window_id, items)
        had_container_dirty = self._container_dirty and self.container_open
        await self._cancel_ui_coalescer_async()
        self._emit_inventory()
        if self._container_open and window_id == self._container_window_id:
            if self._container_items_waiter is not None and not self._container_items_waiter.done():
                self._container_items_waiter.set_result(True)
            self._emit_container()
        elif had_container_dirty:
            self._emit_container()
        if window_id > 0:
            await self._invoke_hooks(self._on_window_slots_hooks, window_id)
        if parse_error is not None:
            self._record_malformed_packet(packet_id, payload, parse_error)

    async def _on_play_custom_payload(
        self,
        packet_id: int, payload: bytes, fml_state: str, rx_entry: dict[str, Any] | None = None,
    ) -> str:
        if (decoded := self._decode_play(packet_id, payload, decode_s3f_custom_payload)) is None:
            return fml_state
        channel, data = decoded
        discriminator = data[0] if data else None
        self.packet_tap.annotate_channel(rx_entry, channel, discriminator)
        if channel == "FML|HS":
            return await self._handle_fml_handshake(data, fml_state)
        await self._dispatch_channel(channel, data)
        return fml_state

    def _on_play_disconnect(self, payload: bytes) -> None:
        if not self.ignore_kick:
            self._kicked_no_relog = True
        raw_json = parse_disconnect(payload)
        reason = extract_chat_text(raw_json, strip_colors=True)
        formatted_reason = extract_chat_text(raw_json, strip_colors=False)
        self._handle_disconnect_reason(reason)
        self.emit_event("disconnect_reason", {"reason": reason, "kicked": True})
        self._log(f"Disconnected: {reason}", raw=f"\u00a7cDisconnected: \u00a7r{formatted_reason}")

    def _record_malformed_packet(self, packet_id: int, payload: bytes, error: Exception) -> None:
        record_malformed_packet(
            packet_id, payload, error, cwd=self.cwd, bad_packet_log_ts=self._bad_packet_log_ts,
            log_fn=self._log, monotonic_fn=lambda: time.monotonic(), time_fn=lambda: time.time(),
        )

    def _update_item_format(self, mods: Mapping[str, str] | None) -> None:
        self.item_format = ItemWireFormat.from_mods(mods)
        self.inventory.item_format = self.item_format

    def _reset_fml_state(self) -> None:
        self._pos_synced = False
        self._raw_eye_y = None
        self._fml_override_dimension = None
        self._announced_channels.clear()
        self.server_mods.clear()
        if self._shared_data is None or len(self._shared_data._owners) <= 1:
            self.inventory.item_registry.clear()

    async def _handle_fml_handshake(self, data: bytes, state: str) -> str:
        return await step_fml_handshake(self, data, state)

    def register_channel_handler(self, channel: str, handler: Callable[[bytes], Any]) -> None:
        if not isinstance(channel, str) or not 1 <= len(channel) <= 20:
            raise ValueError("Plugin channel name must be 1 to 20 characters")
        handlers = self._channel_handlers.setdefault(channel, [])
        if handler not in handlers:
            handlers.append(handler)
        if channel not in ("REGISTER", "UNREGISTER") and channel not in self._extra_channels:
            self._extra_channels.append(channel)
        if (
            channel not in ("REGISTER", "UNREGISTER")
            and self._in_play
            and self._stream is not None
            and (self.in_game_status == "online" or bool(self._announced_channels))
            and channel not in self._announced_channels
        ):
            self._announced_channels.add(channel)
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self._announced_channels.discard(channel)
            else:
                task = loop.create_task(self._send_incremental_register(channel))
                task.add_done_callback(self._subscriber_done)

    async def _send_incremental_register(self, channel: str) -> None:
        if not self._in_play or self._stream is None:
            self._announced_channels.discard(channel)
            return
        try:
            await self.send_custom_payload("REGISTER", build_fml_register_payload([channel]))
        except (OSError, RuntimeError, ValueError):
            self._announced_channels.discard(channel)

    def unregister_channel_handler(self, channel: str, handler: Callable[[bytes], Any]) -> None:
        handlers = self._channel_handlers.get(channel)
        if handlers and handler in handlers:
            handlers.remove(handler)
            if not handlers:
                del self._channel_handlers[channel]
                if channel not in self._default_channels:
                    if channel in self._extra_channels:
                        self._extra_channels.remove(channel)
                    self._announced_channels.discard(channel)

    async def _dispatch_channel(self, channel: str, data: bytes) -> None:
        for handler in list(self._channel_handlers.get(channel, ())):
            try:
                result = handler(data)
                if isawaitable(result):
                    await result
            except Exception as error:
                self._log(f"Handler for {channel} failed ({type(error).__name__}: {error}).")

    @staticmethod
    def _append_unique(hooks: list[Any], hook: Any) -> None:
        if hook not in hooks:
            hooks.append(hook)

    def register_online_hook(self, hook: Callable[[], None]) -> None: self._append_unique(self._on_online_hooks, hook)
    def register_disconnect_hook(self, hook: Callable[[], Any]) -> None: self._append_unique(self._on_disconnect_hooks, hook)
    def register_before_stop_hook(self, hook: Callable[[], Awaitable[None]]) -> None: self._append_unique(self._on_before_stop_hooks, hook)
    def register_window_open_hook(self, hook: Callable[[int, str, int], Any]) -> None: self._append_unique(self._on_window_open_hooks, hook)
    def register_window_close_hook(self, hook: Callable[[int], Any]) -> None: self._append_unique(self._on_window_close_hooks, hook)
    def register_window_slots_hook(self, hook: Callable[[int], Any]) -> None: self._append_unique(self._on_window_slots_hooks, hook)
    def register_dimension_change_hook(self, hook: Callable[[int], Any]) -> None: self._append_unique(self._on_dimension_change_hooks, hook)

    _SENSITIVE_CMD_RE = re.compile(r"^/(login|l|register|reg|changepassword|cp)\b", re.IGNORECASE)

    async def send_input(self, command: str) -> bool:
        if self.in_game_status != "online" or self._stream is None or not self._in_play:
            return False
        try:
            await self.send_packet(PLAY_C2S_CHAT, build_chat(command[:100]))
        except (OSError, RuntimeError, ValueError):
            return False
        stripped = command.strip()
        m = self._SENSITIVE_CMD_RE.match(stripped)
        if m:
            self._log(f"> /{m.group(1)} [redacted]")
        else:
            self._log(f"> {command}")
        return True

    async def send_packet(self, packet_id: int, payload: bytes = b"") -> None:
        stream = self._stream
        if stream is None or not self._in_play:
            raise RuntimeError("Client is not connected in play state")
        has_stream_tap = getattr(stream, "_on_write_tap", None) == self._record_c2s_packet
        await stream.write_packet(packet_id, payload)
        if not has_stream_tap:
            _, body_len = _encode_packet_frame(packet_id, payload)
            self._record_c2s_packet(packet_id, body_len, payload)

    async def send_custom_payload(self, channel: str, data: bytes) -> None:
        await self.send_packet(PLAY_C2S_CUSTOM_PAYLOAD, encode_c17_custom_payload(channel, data))

    def channel_send_lock(self, channel: str) -> asyncio.Lock:
        lock = self._channel_send_locks.get(channel)
        if lock is None:
            lock = asyncio.Lock()
            self._channel_send_locks[channel] = lock
        return lock

    async def right_click_block(
        self, x: int, y: int, z: int, direction: int = 1, cx: int = 8, cy: int = 8, cz: int = 8,
    ) -> None:
        payload = build_player_block_placement(
            x, y, z, direction, self.inventory.held_item(), cx, cy, cz, item_format=self.item_format
        )
        await self.send_packet(PLAY_C2S_PLAYER_BLOCK_PLACEMENT, payload)

    async def interact_block(
        self, x: int, y: int, z: int, *, direction: int = 1, timeout: float | None = None,
    ) -> dict[str, Any]:
        return await self.afk.interact_block(x, y, z, direction=direction, timeout=timeout)

    async def interact_radar(self, direction: str) -> dict[str, Any]:
        return await self.afk.interact_radar(direction)

    async def close_window(self, window_id: int) -> None:
        await self.send_packet(PLAY_C2S_CLOSE_WINDOW, build_close_window(window_id))
        self.inventory.on_close_window(window_id)
        self._emit_inventory()

    def _emit_inventory(self) -> None:
        self._last_inventory_emit_ts = time.monotonic()
        self._inventory_dirty = False
        if not self._container_dirty:
            self._cancel_ui_coalesce_task()
        self.emit_event("inventory", self.inventory.snapshot())

    def _cancel_ui_coalesce_task(self, *, reset_timestamps: bool = False) -> asyncio.Task[None] | None:
        self._inventory_dirty = False
        self._container_dirty = False
        if reset_timestamps:
            self._last_inventory_emit_ts = None
            self._last_container_emit_ts = None
        task, self._ui_coalesce_task = self._ui_coalesce_task, None
        if task is not None and not task.done():
            task.cancel()
        return task

    async def _cancel_ui_coalescer_async(self, *, reset_timestamps: bool = False) -> None:
        task = self._cancel_ui_coalesce_task(reset_timestamps=reset_timestamps)
        if task is not None and task is not asyncio.current_task():
            with suppress(asyncio.CancelledError):
                await task

    def _coalesce_ui_emit(self, *, include_container: bool = False) -> None:
        now = time.monotonic()
        delay = self._ui_coalesce_delay
        if delay <= 0:
            self._emit_inventory()
            if include_container:
                self._emit_container()
            return

        if self._last_inventory_emit_ts is None or (now - self._last_inventory_emit_ts) >= delay:
            self._emit_inventory()
        else:
            self._inventory_dirty = True

        if include_container:
            if self._last_container_emit_ts is None or (now - self._last_container_emit_ts) >= delay:
                self._emit_container()
            else:
                self._container_dirty = True

        if self._inventory_dirty or self._container_dirty:
            self._ensure_ui_coalesce_task()

    def _ensure_ui_coalesce_task(self) -> None:
        task = self._ui_coalesce_task
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if self._inventory_dirty:
                self._emit_inventory()
            if self._container_dirty and self.container_open:
                self._emit_container()
            else:
                self._container_dirty = False
            return
        self._ui_coalesce_task = loop.create_task(self._run_ui_coalesce_timer())

    async def _run_ui_coalesce_timer(self) -> None:
        try:
            while self._inventory_dirty or self._container_dirty:
                now = time.monotonic()
                delay = self._ui_coalesce_delay
                deadlines: list[float] = []
                if self._inventory_dirty and self._last_inventory_emit_ts is not None:
                    deadlines.append(self._last_inventory_emit_ts + delay)
                if self._container_dirty and self._last_container_emit_ts is not None:
                    deadlines.append(self._last_container_emit_ts + delay)
                wait_s = max(0.0, min(deadlines) - now) if deadlines else 0.0
                if wait_s > 0.0:
                    await asyncio.sleep(wait_s)
                now = time.monotonic()
                if self._inventory_dirty and (
                    self._last_inventory_emit_ts is None or (now - self._last_inventory_emit_ts) >= delay - 1e-4
                ):
                    self._inventory_dirty = False
                    self._last_inventory_emit_ts = now
                    self.emit_event("inventory", self.inventory.snapshot())
                if self._container_dirty:
                    if not self.container_open:
                        self._container_dirty = False
                    elif (
                        self._last_container_emit_ts is None or (now - self._last_container_emit_ts) >= delay - 1e-4
                    ):
                        self._container_dirty = False
                        self._last_container_emit_ts = now
                        self.emit_event("container", self.container_snapshot())
        finally:
            if self._ui_coalesce_task is asyncio.current_task():
                self._ui_coalesce_task = None

    async def click_slot(
        self,
        slot: int, *, button: int = 0, mode: int = 0, window_id: int = 0,
        wait_confirm: bool = True, timeout: float = 3.0,
    ) -> dict[str, Any]:
        return await self.inventory.click_slot(
            self.send_packet, slot, button=button, mode=mode, window_id=window_id,
            wait_confirm=wait_confirm, timeout=timeout,
        )

    async def swap_or_move(self, from_slot: int, to_slot: int) -> dict[str, Any]: return await self.inventory.swap_or_move(self.send_packet, from_slot, to_slot)
    async def select_hotbar(self, hotbar_index: int) -> dict[str, Any]: return await self.inventory.select_hotbar(self.send_packet, hotbar_index)
    async def drop_slot(self, slot: int, *, drop_all: bool = False) -> dict[str, Any]: return await self.inventory.drop_slot(self.send_packet, slot, drop_all=drop_all)
    async def use_held_item(self) -> dict[str, Any]: return await self.inventory.use_held_item(self.send_packet)
    async def shift_click_window_slot(self, window_id: int, slot: int, timeout: float = 3.0) -> dict[str, Any]: return await self.inventory.shift_click_window_slot(self.send_packet, window_id, slot, timeout=timeout)


for _client_attr, _tracker_attr in _TELEMETRY_ALIASES.items():
    setattr(GtnhClient, _client_attr, _delegate_attr("telemetry", _tracker_attr))
