"""Headless Minecraft 1.7.10 client for AFK and GTNH interactive modes."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import socket
import struct
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from datetime import datetime, timezone
from inspect import isawaitable
from pathlib import Path
import secrets
import tempfile
from typing import Any

from mcc_web.ring_buffer import RingBuffer

from .afk import AfkController
from .auth import (
    AuthError,
    AuthSession,
    authenticate_from_config,
    encrypt_login_secrets,
    join_minecraft_server,
    minecraft_server_hash,
)
from .catalog import ItemCatalog
from .inventory import InventoryManager
from .network import (
    open_proxied_connection,
    resolve_minecraft_srv,
)
from .protocol import (
    HANDSHAKE_C2S_HANDSHAKE,
    LOGIN_C2S_ENCRYPTION_RESPONSE,
    LOGIN_C2S_START,
    LOGIN_MAX_PACKET_SIZE,
    LOGIN_S2C_DISCONNECT,
    LOGIN_S2C_ENCRYPTION_REQUEST,
    LOGIN_S2C_SUCCESS,
    PLAY_C2S_CHAT,
    PLAY_C2S_CLIENT_STATUS,
    PLAY_C2S_CLOSE_WINDOW,
    PLAY_C2S_CUSTOM_PAYLOAD,
    PLAY_C2S_KEEP_ALIVE,
    PLAY_C2S_PLAYER,
    PLAY_C2S_PLAYER_BLOCK_PLACEMENT,
    PLAY_C2S_PLAYER_POS_LOOK,
    PLAY_MAX_PACKET_SIZE,
    PLAY_S2C_CHAT,
    PLAY_S2C_CLOSE_WINDOW,
    PLAY_S2C_CONFIRM_TRANSACTION,
    PLAY_S2C_CUSTOM_PAYLOAD,
    PLAY_S2C_DESTROY_ENTITIES,
    PLAY_S2C_DISCONNECT,
    PLAY_S2C_ENTITY_TELEPORT,
    PLAY_S2C_HELD_ITEM_CHANGE,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_KEEP_ALIVE,
    PLAY_S2C_OPEN_WINDOW,
    PLAY_S2C_PLAYER_LIST_ITEM,
    PLAY_S2C_PLAYER_POS_LOOK,
    PLAY_S2C_RESPAWN,
    PLAY_S2C_SET_EXPERIENCE,
    PLAY_S2C_SET_SLOT,
    PLAY_S2C_SPAWN_PLAYER,
    PLAY_S2C_TIME_UPDATE,
    PLAY_S2C_UPDATE_HEALTH,
    PLAY_S2C_WINDOW_ITEMS,
    ItemWireFormat,
    PacketStream,
    _encode_packet_frame,
    build_chat,
    build_client_status,
    build_close_window,
    build_encryption_response,
    build_fml_client_hello,
    build_fml_handshake_ack,
    build_fml_mod_list,
    build_fml_register_payload,
    build_handshake,
    build_keep_alive,
    build_login_start,
    build_player_block_placement,
    build_player_on_ground,
    build_player_pos_look,
    decode_c17_custom_payload,
    decode_s3f_custom_payload,
    encode_c17_custom_payload,
    extract_chat_text,
    extract_item_registry,
    parse_chat,
    parse_close_window,
    parse_confirm_transaction,
    parse_destroy_entities,
    parse_disconnect,
    parse_encryption_request,
    parse_entity_teleport,
    parse_fml_handshake,
    parse_held_item_change,
    parse_join_game,
    parse_keep_alive,
    parse_login_disconnect,
    parse_login_success,
    parse_open_window,
    parse_player_list_item,
    parse_player_pos_look,
    parse_respawn,
    parse_set_experience,
    parse_set_slot,
    parse_spawn_player,
    parse_time_update,
    parse_update_health,
    parse_window_items_tolerant,
)
from .shared_store import SharedServerData, SharedServerStore, make_server_key


VALID_MODES = ("afk", "gtnh_interactive")
VALID_WAYPOINT_CATEGORIES: tuple[str, ...] = ("vein", "machine", "death", "vending", "custom")
MAX_WAYPOINTS = 500
DEFAULT_PLUGIN_CHANNELS: tuple[str, ...] = (
    "FML|HS",
    "FML",
    "BQ_NET_CHAN",
    "VM_NET_CHAN",
    "modularui2",
)
_STOP_TOTAL_TIMEOUT = 2.8
_BEFORE_STOP_HOOK_TIMEOUT = 1.2
_RUNNER_CANCEL_TIMEOUT = 1.2
_CLOSE_STREAM_TIMEOUT = 0.8
_AFK_STOP_TIMEOUT = 0.8
_DISCONNECT_HOOK_TIMEOUT = 1.0
_MAX_ONLINE_PLAYERS = 256
_MAX_DEATH_HISTORY = 20
_MAX_NEARBY_PLAYERS = 64
_NEARBY_ALERT_COOLDOWN = 60.0
_MAX_NEARBY_ALERT_CACHE = 256
_TPS_WINDOW_SIZE = 15
_TELEMETRY_EMIT_INTERVAL = 1.0
_UI_COALESCE_DELAY = 0.03
_COORD_MIN = -2147483648
_COORD_MAX = 2147483647
_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1
_MAX_CHANNEL_STATS = 256
_MC_STRIP_RE = re.compile(r"\u00a7.")
_SEED_RECEIPT_RE = re.compile(
    r"^(?:seed|世界种子|地图种子|种子)\s*[:：]\s*\[?\s*([+-]?\d{1,20})\s*\]?\.?$",
    re.IGNORECASE,
)

HANDLED_PLAY_PACKET_IDS: frozenset[int] = frozenset({
    PLAY_S2C_KEEP_ALIVE,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_CHAT,
    PLAY_S2C_TIME_UPDATE,
    PLAY_S2C_UPDATE_HEALTH,
    PLAY_S2C_RESPAWN,
    PLAY_S2C_PLAYER_POS_LOOK,
    PLAY_S2C_HELD_ITEM_CHANGE,
    PLAY_S2C_SPAWN_PLAYER,
    PLAY_S2C_DESTROY_ENTITIES,
    PLAY_S2C_ENTITY_TELEPORT,
    PLAY_S2C_SET_EXPERIENCE,
    PLAY_S2C_OPEN_WINDOW,
    PLAY_S2C_CLOSE_WINDOW,
    PLAY_S2C_SET_SLOT,
    PLAY_S2C_WINDOW_ITEMS,
    PLAY_S2C_CONFIRM_TRANSACTION,
    PLAY_S2C_PLAYER_LIST_ITEM,
    PLAY_S2C_CUSTOM_PAYLOAD,
    PLAY_S2C_DISCONNECT,
})


def _configure_socket(writer: asyncio.StreamWriter | Any) -> None:
    if writer is None or not hasattr(writer, "get_extra_info"):
        return
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 30)
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)


def _format_packet_hex(packet_id: int) -> str:
    if 0 <= packet_id <= 0xFF:
        return f"0x{packet_id:02X}"
    return f"0x{packet_id & 0xFFFFFFFF:X}"


class PacketTap:
    """Bounded in-memory Play-phase packet metadata tap (never stores payload bytes or secrets)."""

    def __init__(self, maxlen: int = 256) -> None:
        if maxlen < 1:
            raise ValueError("PacketTap maxlen must be positive")
        self._entries: deque[dict[str, Any]] = deque(maxlen=int(maxlen))
        self._seq: int = 0
        self.total_rx: int = 0
        self.total_tx: int = 0
        self.skipped_rx: int = 0
        self.bytes_rx: int = 0
        self.bytes_tx: int = 0
        self.bytes_skipped: int = 0
        self.channel_counts: dict[str, int] = {}

    def _bump_channel(self, channel: str) -> None:
        if not channel:
            return
        if channel in self.channel_counts or len(self.channel_counts) < _MAX_CHANNEL_STATS:
            self.channel_counts[channel] = self.channel_counts.get(channel, 0) + 1

    def record_rx(
        self,
        packet_id: int,
        size: int,
        *,
        skipped: bool = False,
        channel: str | None = None,
        discriminator: int | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        pkt_size = max(0, int(size))
        is_skipped = bool(skipped)
        self.total_rx += 1
        self.bytes_rx += pkt_size
        if is_skipped:
            self.skipped_rx += 1
            self.bytes_skipped += pkt_size
        if channel:
            self._bump_channel(channel)
        entry: dict[str, Any] = {
            "seq": self._seq,
            "ts": time.time(),
            "dir": "s2c",
            "packet_id": int(packet_id),
            "packet_hex": _format_packet_hex(int(packet_id)),
            "size": pkt_size,
            "skipped": is_skipped,
            "channel": channel,
            "discriminator": discriminator,
        }
        self._entries.append(entry)
        return entry

    def annotate_channel(
        self,
        entry: dict[str, Any] | None,
        channel: str,
        discriminator: int | None,
    ) -> None:
        if entry is None:
            return
        if entry.get("channel") is None and channel:
            self._bump_channel(channel)
        entry["channel"] = channel
        entry["discriminator"] = discriminator

    def record_tx(
        self,
        packet_id: int,
        size: int,
        *,
        channel: str | None = None,
        discriminator: int | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        pkt_size = max(0, int(size))
        self.total_tx += 1
        self.bytes_tx += pkt_size
        if channel:
            self._bump_channel(channel)
        entry: dict[str, Any] = {
            "seq": self._seq,
            "ts": time.time(),
            "dir": "c2s",
            "packet_id": int(packet_id),
            "packet_hex": _format_packet_hex(int(packet_id)),
            "size": pkt_size,
            "skipped": False,
            "channel": channel,
            "discriminator": discriminator,
        }
        self._entries.append(entry)
        return entry

    def stats(self) -> dict[str, Any]:
        return {
            "total_rx": self.total_rx,
            "total_tx": self.total_tx,
            "skipped_rx": self.skipped_rx,
            "bytes_rx": self.bytes_rx,
            "bytes_tx": self.bytes_tx,
            "bytes_skipped": self.bytes_skipped,
            "channel_counts": dict(self.channel_counts),
            "buffered": len(self._entries),
            "capacity": self._entries.maxlen or 256,
        }

    def get_entries(
        self,
        *,
        limit: int = 100,
        direction: str = "all",
        channel: str = "",
        include_skipped: bool = True,
    ) -> list[dict[str, Any]]:
        norm_dir = direction.strip().lower() or "all"
        if norm_dir not in ("all", "s2c", "c2s"):
            raise ValueError("dir must be 'all', 's2c', or 'c2s'")
        if limit < 1:
            return []
        chan_filter = channel.strip()
        matched: list[dict[str, Any]] = []
        for item in self._entries:
            if norm_dir != "all" and item["dir"] != norm_dir:
                continue
            if not include_skipped and item["skipped"]:
                continue
            if chan_filter and item["channel"] != chan_filter:
                continue
            matched.append(dict(item))
        return matched[-limit:]

    def snapshot(
        self,
        *,
        limit: int = 100,
        direction: str = "all",
        channel: str = "",
        include_skipped: bool = True,
    ) -> dict[str, Any]:
        return {
            "stats": self.stats(),
            "entries": self.get_entries(
                limit=limit,
                direction=direction,
                channel=channel,
                include_skipped=include_skipped,
            ),
        }

    def clear(self) -> None:
        self._entries.clear()
        self._seq = 0
        self.total_rx = 0
        self.total_tx = 0
        self.skipped_rx = 0
        self.bytes_rx = 0
        self.bytes_tx = 0
        self.bytes_skipped = 0
        self.channel_counts.clear()


def _validate_int_coord(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    if not _COORD_MIN <= value <= _COORD_MAX:
        raise ValueError(f"{field} must fit in a signed 32-bit integer")
    return value


class WaypointStore:
    """Per-instance persistent coordinate book backed by atomic 0600 JSON writes."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_entries: int = MAX_WAYPOINTS,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self._path: Path | None = Path(path) if path else None
        self._max_entries = int(max_entries)
        self._items: list[dict[str, Any]] = self._load()

    @staticmethod
    def _normalize_item(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise ValueError("Waypoint must be an object")
        wp_id = raw.get("id")
        if not isinstance(wp_id, str) or not 1 <= len(wp_id.strip()) <= 64:
            raise ValueError("Invalid waypoint id")
        raw_label = raw.get("label")
        if not isinstance(raw_label, str):
            raise ValueError("label must be a string")
        clean_label = re.sub(r"[\r\n\x00]+", " ", raw_label).strip()
        if not 1 <= len(clean_label) <= 120:
            raise ValueError("label must be 1 to 120 characters")
        category = raw.get("category", "custom")
        if not isinstance(category, str) or category not in VALID_WAYPOINT_CATEGORIES:
            raise ValueError(f"category must be one of {', '.join(VALID_WAYPOINT_CATEGORIES)}")
        dim = _validate_int_coord(raw.get("dim", 0), "dim")
        x = _validate_int_coord(raw.get("x"), "x")
        y = _validate_int_coord(raw.get("y"), "y")
        z = _validate_int_coord(raw.get("z"), "z")
        raw_note = raw.get("note", "")
        if raw_note is None:
            raw_note = ""
        if not isinstance(raw_note, str):
            raise ValueError("note must be a string")
        clean_note = raw_note.replace("\x00", "").strip()
        if len(clean_note) > 500:
            raise ValueError("note must be at most 500 characters")
        created_at = raw.get("created_at")
        if not isinstance(created_at, str) or not created_at.strip():
            created_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        return {
            "id": wp_id.strip(),
            "label": clean_label,
            "category": category,
            "dim": dim,
            "x": x,
            "y": y,
            "z": z,
            "note": clean_note,
            "created_at": created_at,
        }

    def _load(self) -> list[dict[str, Any]]:
        if self._path is None or not self._path.is_file():
            return []
        try:
            parsed = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return []
        raw_list = parsed.get("waypoints") if isinstance(parsed, dict) else parsed
        if not isinstance(raw_list, list):
            return []
        loaded: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for entry in raw_list:
            try:
                norm = self._normalize_item(entry)
            except ValueError:
                continue
            if norm["id"] in seen_ids:
                continue
            seen_ids.add(norm["id"])
            loaded.append(norm)
        return loaded[-self._max_entries :]

    def _save(self, items: list[dict[str, Any]]) -> None:
        if self._path is not None:
            path = self._path
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=path.parent,
                    prefix=f".{path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as handle:
                    temporary = Path(handle.name)
                    if os.name == "posix":
                        with suppress(OSError):
                            os.fchmod(handle.fileno(), 0o600)
                    json.dump({"waypoints": items}, handle, indent=2, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                if os.name == "posix":
                    with suppress(OSError):
                        temporary.chmod(0o600)
                os.replace(temporary, path)
                temporary = None
            finally:
                if temporary is not None:
                    with suppress(OSError):
                        temporary.unlink()
        self._items = items

    def reload(self) -> None:
        self._items = self._load()

    def list_waypoints(self, category: str | None = None) -> list[dict[str, Any]]:
        if category is not None and category.strip():
            cat = category.strip()
            if cat not in VALID_WAYPOINT_CATEGORIES:
                raise ValueError(f"category must be one of {', '.join(VALID_WAYPOINT_CATEGORIES)}")
            return [dict(item) for item in self._items if item["category"] == cat]
        return [dict(item) for item in self._items]

    def add_waypoint(
        self,
        *,
        label: str,
        x: int,
        y: int,
        z: int,
        dim: int = 0,
        category: str = "custom",
        note: str = "",
    ) -> dict[str, Any]:
        existing_ids = {item["id"] for item in self._items}
        wp_id = secrets.token_hex(6)
        while wp_id in existing_ids:
            wp_id = secrets.token_hex(6)
        normalized = self._normalize_item(
            {
                "id": wp_id,
                "label": label,
                "category": category,
                "dim": dim,
                "x": x,
                "y": y,
                "z": z,
                "note": note,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            }
        )
        next_items = [*self._items, normalized][-self._max_entries :]
        self._save(next_items)
        return dict(normalized)

    def delete_waypoint(self, wp_id: str) -> bool:
        if not isinstance(wp_id, str) or not wp_id.strip():
            return False
        target = wp_id.strip()
        remaining = [item for item in self._items if item["id"] != target]
        if len(remaining) == len(self._items):
            return False
        self._save(remaining)
        return True


def compute_mod_diff(
    baseline_mods: Mapping[str, str],
    remote_mods: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    added = {k: remote_mods[k] for k in sorted(remote_mods.keys() - baseline_mods.keys())}
    removed = {k: baseline_mods[k] for k in sorted(baseline_mods.keys() - remote_mods.keys())}
    changed = {
        k: {"from": baseline_mods[k], "to": remote_mods[k]}
        for k in sorted(baseline_mods.keys() & remote_mods.keys())
        if baseline_mods[k] != remote_mods[k]
    }
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
    }


async def ping_minecraft_server(
    host: str,
    port: int = 25565,
    *,
    forge: bool = True,
    timeout: float = 10.0,
    proxy_url: str | None = None,
    explicit_port: bool = False,
) -> dict[str, Any]:
    """Perform MC 1.7.10 Server List Ping (0x00 Status + 0x01 Ping/Pong) with SRV & proxy support."""
    if not isinstance(host, str) or not host.strip():
        raise ValueError("Server host is required")
    clean_host = host.strip()
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in clean_host):
        raise ValueError("Invalid server host")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Server port must be between 1 and 65535")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive")

    loop = asyncio.get_running_loop()
    total_timeout = float(timeout)
    deadline = loop.time() + total_timeout
    srv_budget = min(2.0, max(0.2, total_timeout * 0.35))
    resolved_host, resolved_port, used_srv = await resolve_minecraft_srv(
        clean_host,
        port,
        explicit_port=explicit_port,
        timeout=srv_budget,
    )

    conn_budget = max(0.2, deadline - loop.time())
    reader, writer = await open_proxied_connection(
        resolved_host,
        resolved_port,
        proxy_url=proxy_url,
        connect_timeout=conn_budget,
    )
    _configure_socket(writer)
    ping_stream = PacketStream(reader, writer, max_packet_size=LOGIN_MAX_PACKET_SIZE)
    try:
        io_budget = max(0.2, deadline - loop.time())
        await asyncio.wait_for(
            ping_stream.write_packet(
                HANDSHAKE_C2S_HANDSHAKE,
                build_handshake(clean_host, resolved_port, next_state=1, forge=bool(forge)),
            ),
            timeout=io_budget,
        )
        await asyncio.wait_for(
            ping_stream.write_packet(0x00, b""),
            timeout=max(0.2, deadline - loop.time()),
        )
        packet_id, payload = await asyncio.wait_for(
            ping_stream.read_packet(),
            timeout=max(0.2, deadline - loop.time()),
        )
        if packet_id != 0x00:
            raise ConnectionError(f"Unexpected status response packet id: {packet_id}")
        data = json.loads(parse_login_disconnect(payload))
        if not isinstance(data, dict):
            raise ConnectionError("Server status response is not a JSON object")

        ver_raw = data.get("version")
        if isinstance(ver_raw, dict):
            ver_name = str(ver_raw.get("name", ""))
            proto_val = ver_raw.get("protocol")
            ver_proto = (
                int(proto_val)
                if isinstance(proto_val, int) and not isinstance(proto_val, bool)
                else None
            )
        else:
            ver_name = ""
            ver_proto = None

        raw_desc = data.get("description")
        if isinstance(raw_desc, str):
            motd_raw = raw_desc
            motd = _MC_STRIP_RE.sub("", raw_desc)
        elif isinstance(raw_desc, (dict, list)):
            desc_json = json.dumps(raw_desc, ensure_ascii=False)
            motd = extract_chat_text(desc_json, strip_colors=True)
            motd_raw = extract_chat_text(desc_json, strip_colors=False)
        else:
            motd = ""
            motd_raw = ""

        players_raw = data.get("players")
        online_count = 0
        max_players = 0
        sample_names: list[str] = []
        if isinstance(players_raw, dict):
            raw_online = players_raw.get("online", 0)
            raw_max = players_raw.get("max", 0)
            if isinstance(raw_online, int) and not isinstance(raw_online, bool):
                online_count = max(0, raw_online)
            if isinstance(raw_max, int) and not isinstance(raw_max, bool):
                max_players = max(0, raw_max)
            raw_sample = players_raw.get("sample")
            if isinstance(raw_sample, list):
                for item in raw_sample[:100]:
                    if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]:
                        sample_names.append(item["name"])
                    elif isinstance(item, str) and item:
                        sample_names.append(item)

        has_favicon = bool(isinstance(data.get("favicon"), str) and data["favicon"].strip())

        modinfo_raw = data.get("modinfo")
        mod_type = ""
        mods: dict[str, str] = {}
        if isinstance(modinfo_raw, dict):
            if isinstance(modinfo_raw.get("type"), str):
                mod_type = modinfo_raw["type"]
            mod_list = modinfo_raw.get("modList")
            if isinstance(mod_list, list):
                for entry in mod_list:
                    if isinstance(entry, dict) and isinstance(entry.get("modid"), str):
                        mods[entry["modid"]] = str(entry.get("version", ""))

        latency_ms: int | None = None
        rem_ping = deadline - loop.time()
        if rem_ping > 0.05:
            ping_nonce = int(time.time() * 1000)
            ping_budget = min(3.0, rem_ping)
            try:
                t0 = time.perf_counter()
                await asyncio.wait_for(
                    ping_stream.write_packet(0x01, struct.pack(">q", ping_nonce)),
                    timeout=ping_budget,
                )
                pong_budget = min(3.0, max(0.05, deadline - loop.time()))
                pong_id, pong_payload = await asyncio.wait_for(
                    ping_stream.read_packet(),
                    timeout=pong_budget,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if pong_id == 0x01 and len(pong_payload) == 8:
                    echoed = struct.unpack(">q", pong_payload)[0]
                    if echoed == ping_nonce:
                        latency_ms = max(0, int(round(elapsed_ms)))
            except (
                OSError,
                asyncio.IncompleteReadError,
                asyncio.TimeoutError,
                ValueError,
                struct.error,
                RuntimeError,
            ):
                latency_ms = None

        return {
            "host": clean_host,
            "port": port,
            "resolved_host": resolved_host,
            "resolved_port": resolved_port,
            "used_srv": used_srv,
            "version": {
                "name": ver_name,
                "protocol": ver_proto,
            },
            "description": raw_desc,
            "motd": motd,
            "motd_raw": motd_raw,
            "players": {
                "online": online_count,
                "max": max_players,
                "sample": sample_names,
            },
            "has_favicon": has_favicon,
            "modinfo": {
                "mod_type": mod_type,
                "mod_count": len(mods),
                "mods": mods,
            },
            "latency_ms": latency_ms,
        }
    finally:
        with suppress(Exception):
            await asyncio.wait_for(ping_stream.close(), timeout=1.0)


class GtnhClient:
    HANDLED_PLAY_PACKET_IDS = HANDLED_PLAY_PACKET_IDS
    _configure_socket = staticmethod(_configure_socket)
    _SEED_RECEIPT_RE = _SEED_RECEIPT_RE

    def __init__(
        self,
        *,
        server_host: str,
        server_port: int = 25565,
        account_type: str = "yggdrasil",
        login: str = "",
        password: str = "",
        authlib_server: str = "",
        player: str = "",
        cwd: str = "",
        auto_restart: bool = True,
        restart_delay: float = 5.0,
        catalog: ItemCatalog | None = None,
        connect_timeout: float = 30.0,
        handshake_timeout: float = 120.0,
        read_timeout: float = 90.0,
        player_tick_interval: float = 0.05,
        forge: bool = True,
        client_mods: dict[str, str] | None = None,
        query_mod_list: bool = True,
        on_player_resolved: Callable[[str], None] | None = None,
        mode: str = "gtnh_interactive",
        afk_config: dict[str, Any] | None = None,
        max_retries: int = -1,
        ignore_kick: bool = True,
        cfg_manager: Any = None,
        shared_store: SharedServerStore | None = None,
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
        self._retry_count = 0
        self._kicked_no_relog = False
        self.desired_online = False
        self.ring_buffer = RingBuffer(max_len=300)
        self.subscribers: list[Callable[[dict[str, Any]], Any]] = []
        self.start_time: float | None = None
        self.in_game_status: str = "offline"
        self.pending_auth: dict[str, Any] | None = None

        self.inventory = InventoryManager(catalog=catalog)
        self.dimension: int = 0
        self._fml_override_dimension: int | None = None
        self.entity_id: int | None = None
        self.position: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._raw_eye_y: float | None = None
        self.yaw: float = 0.0
        self.pitch: float = 0.0
        self._on_ground: bool = True
        self._pos_synced: bool = False
        self.auth_session: AuthSession | None = None
        self.player_uuid: str = ""
        self.server_mods: dict[str, str] = {}
        self.known_seed: str | None = None
        self.packet_tap = PacketTap(maxlen=256)
        self.waypoints = WaypointStore(Path(self.cwd) / "waypoints.json" if self.cwd else None)
        self._channel_handlers: dict[str, list[Callable[[bytes], Any]]] = {}
        self._channel_send_locks: dict[str, asyncio.Lock] = {}
        self._on_online_hooks: list[Callable[[], None]] = []
        self._on_disconnect_hooks: list[Callable[[], Any]] = []
        self._on_before_stop_hooks: list[Callable[[], Awaitable[None]]] = []
        self._on_window_open_hooks: list[Callable[[int, str, int], Any]] = []
        self._on_window_close_hooks: list[Callable[[int], Any]] = []
        self._on_window_slots_hooks: list[Callable[[int], Any]] = []
        self._on_dimension_change_hooks: list[Callable[[int], Any]] = []
        self._stream: PacketStream | None = None
        self._in_play: bool = False
        self._runner_task: asyncio.Task[None] | None = None
        self._state: str = "stopped"
        self._default_channels: tuple[str, ...] = DEFAULT_PLUGIN_CHANNELS
        self._extra_channels = list(self._default_channels)
        self._announced_channels: set[str] = set()
        self._lifecycle_lock = asyncio.Lock()
        self._mode_lock = asyncio.Lock()
        self._container_lock = asyncio.Lock()
        self._container_open: bool = False
        self._container_opening: bool = False
        self._container_window_id: int | None = None
        self._container_window_type: int | None = None
        self._container_coords: dict[str, int] | None = None
        self._container_open_waiter: asyncio.Future[int] | None = None
        self._container_items_waiter: asyncio.Future[bool] | None = None

        self._health: float | None = None
        self._max_health: float = 20.0
        self._is_dead: bool = False
        self._death_history: deque[dict[str, Any]] = deque(maxlen=_MAX_DEATH_HISTORY)
        self._food: int | None = None
        self._saturation: float | None = None
        self._xp_level: int = 0
        self._xp_progress: float = 0.0
        self._total_xp: int = 0
        self._world_age: int | None = None
        self._time_of_day: int | None = None
        self._tps_samples: deque[tuple[float, int]] = deque(maxlen=_TPS_WINDOW_SIZE)
        self._estimated_tps: float | None = None
        self._online_players: dict[str, int] = {}
        self._self_ping: int | None = None
        self._nearby_players: dict[int, dict[str, Any]] = {}
        self._nearby_alert_ts: dict[str, float] = {}
        self._nearby_alert_cooldown: float = _NEARBY_ALERT_COOLDOWN
        self._last_telemetry_emit: float = 0.0
        self._telemetry_emit_interval: float = _TELEMETRY_EMIT_INTERVAL
        self._low_health_disconnect_requested: bool = False
        self._ui_coalesce_delay: float = _UI_COALESCE_DELAY
        self._last_inventory_emit_ts: float | None = None
        self._last_container_emit_ts: float | None = None
        self._inventory_dirty: bool = False
        self._container_dirty: bool = False
        self._ui_coalesce_task: asyncio.Task[None] | None = None

        self.server_host = server_host
        self.server_port = server_port
        self.shared_store = shared_store
        self._shared_data: SharedServerData | None = None
        self._shared_server_key: tuple[str, int] | None = None
        self.account_type = account_type
        self._login_name = login
        self._password = password
        self.authlib_server = authlib_server
        self.connect_timeout = connect_timeout
        self.handshake_timeout = float(handshake_timeout)
        self.read_timeout = float(read_timeout)
        self.player_tick_interval = float(player_tick_interval)
        self.forge = forge
        self.client_mods: dict[str, str] = dict(client_mods) if client_mods else {}
        self.query_mod_list = bool(query_mod_list)
        self._on_player_resolved = on_player_resolved
        self._reconnect_cooldown: float | None = None
        self._handshake_mods: dict[str, str] = {}
        self._cached_mod_list: dict[str, str] = {}
        self.item_format: ItemWireFormat = ItemWireFormat()
        self._bad_packet_log_ts: dict[int, float] = {}

        merged_afk = dict(afk_config) if afk_config is not None else {"anti_afk": {"enabled": False}}
        relog = merged_afk.get("auto_relog")
        merged_afk["auto_relog"] = {
            "enabled": self.auto_restart,
            "delay": self.restart_delay,
            "retries": self.max_retries,
            "ignore_kick": self.ignore_kick,
            **(relog if isinstance(relog, dict) else {}),
        }
        self.afk = AfkController(self, config=merged_afk, cfg_manager=cfg_manager)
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
            "state": self._state,
            "mode": self.mode,
            "engine": self.mode,
            "desired_online": self.desired_online,
            "in_game": self.in_game_status,
            "uptime_seconds": max(0, int(time.time() - self.start_time)) if self.start_time is not None else 0,
            "pid": None,
            "target_server": self.target_server,
            "player": self.player,
            "dimension": self.dimension,
            "pending_auth": self.pending_auth,
            "auto_restart": self.auto_restart,
            "free_slots": self.inventory.free_player_slots(),
            "known_seed": self.known_seed,
            "last_gui_status": self.afk.last_gui_status,
            "last_radar_status": self.afk.last_radar_status,
            "afk": self.afk.get_status(),
            "telemetry": self._telemetry_summary(),
        }

    def current_position_snapshot(self) -> dict[str, int] | None:
        if self.in_game_status != "online":
            return None
        px, py, pz = self.position
        if not self._pos_synced and (px, py, pz) == (0.0, 0.0, 0.0):
            return None
        if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
            return None
        if self._raw_eye_y is not None and abs(py - self._raw_eye_y) < 1e-9:
            feet_y = math.floor(py - 1.62 + 1e-6)
        else:
            feet_y = math.floor(py)
        return {
            "dim": int(self.dimension),
            "x": math.floor(px),
            "y": feet_y,
            "z": math.floor(pz),
        }

    def _self_feet_xyz(self) -> tuple[float, float, float] | None:
        if not self._pos_synced:
            return None
        px, py, pz = self.position
        if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
            return None
        if self._raw_eye_y is not None and abs(py - self._raw_eye_y) < 1e-9:
            py = py - 1.62
        return px, py, pz

    def _synced_feet_coords(self) -> tuple[int, int, int] | None:
        if not self._pos_synced:
            return None
        px, py, pz = self.position
        if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
            return None
        if self._raw_eye_y is not None and abs(py - self._raw_eye_y) < 1e-9:
            feet_y = math.floor(py - 1.62 + 1e-6)
        else:
            feet_y = math.floor(py)
        return math.floor(px), feet_y, math.floor(pz)

    def _distance_to(self, x: float, y: float, z: float) -> float | None:
        self_xyz = self._self_feet_xyz()
        if self_xyz is None or not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return None
        sx, sy, sz = self_xyz
        return round(math.sqrt((x - sx) ** 2 + (y - sy) ** 2 + (z - sz) ** 2), 2)

    def _record_death(self, *, auto_respawn: bool = False) -> dict[str, Any]:
        dim = int(self.dimension)
        coords = self._synced_feet_coords()
        dx, dy, dz = coords if coords is not None else (None, None, None)
        entry: dict[str, Any] = {
            "dim": dim,
            "x": dx,
            "y": dy,
            "z": dz,
            "timestamp": time.time(),
            "auto_respawn": bool(auto_respawn),
        }
        self._death_history.append(entry)
        if coords is not None and self.waypoints is not None:
            with suppress(Exception):
                self.waypoints.add_waypoint(
                    label=f"Death ({dx}, {dy}, {dz})",
                    x=dx,
                    y=dy,
                    z=dz,
                    dim=dim,
                    category="death",
                )
        return dict(entry)

    def _nearby_players_snapshot(self) -> list[dict[str, Any]]:
        if not self._nearby_players:
            return []
        rows: list[dict[str, Any]] = []
        for entry in self._nearby_players.values():
            dist = self._distance_to(entry["x"], entry["y"], entry["z"])
            rows.append({
                **entry,
                "distance": dist,
            })
        rows.sort(
            key=lambda item: (
                item["distance"] is None,
                item["distance"] if item["distance"] is not None else 0.0,
                item["entity_id"],
            )
        )
        return rows

    def known_mod_list(self) -> dict[str, str]:
        if self.server_mods:
            return dict(self.server_mods)
        if self._handshake_mods:
            return dict(self._handshake_mods)
        cached = self._load_cached_mod_list()
        if cached:
            return cached
        if self.client_mods:
            return dict(self.client_mods)
        return {}

    @property
    def is_dead(self) -> bool:
        return self._is_dead or (self._health is not None and self._health <= 0.0)

    def _telemetry_summary(self) -> dict[str, Any]:
        last_death = dict(self._death_history[-1]) if self._death_history else None
        return {
            "health": self._health,
            "max_health": self._max_health,
            "food": self._food,
            "saturation": self._saturation,
            "xp_level": self._xp_level,
            "xp_progress": self._xp_progress,
            "total_xp": self._total_xp,
            "is_dead": self.is_dead,
            "death_count": len(self._death_history),
            "last_death": last_death,
            "estimated_tps": self._estimated_tps,
            "online_count": len(self._online_players),
            "self_ping": self._self_ping,
            "nearby_player_count": len(self._nearby_players),
            "known_seed": self.known_seed,
        }

    def telemetry_snapshot(self) -> dict[str, Any]:
        return {
            **self._telemetry_summary(),
            "world_age": self._world_age,
            "time_of_day": self._time_of_day,
            "online_players": dict(self._online_players),
            "death_history": [dict(item) for item in reversed(self._death_history)],
            "nearby_players": self._nearby_players_snapshot(),
        }

    def _has_telemetry_data(self) -> bool:
        return (
            self._health is not None
            or self._food is not None
            or self._saturation is not None
            or self._xp_level != 0
            or self._xp_progress != 0.0
            or self._total_xp != 0
            or self._world_age is not None
            or self._estimated_tps is not None
            or bool(self._online_players)
            or self._self_ping is not None
            or bool(self._nearby_players)
        )

    def _reset_telemetry(self, *, emit: bool = False) -> None:
        had_data = self._has_telemetry_data()
        self._health = None
        self._max_health = 20.0
        self._is_dead = False
        self._food = None
        self._saturation = None
        self._xp_level = 0
        self._xp_progress = 0.0
        self._total_xp = 0
        self._world_age = None
        self._time_of_day = None
        self._tps_samples.clear()
        self._estimated_tps = None
        self._online_players.clear()
        self._self_ping = None
        self._nearby_players.clear()
        self._nearby_alert_ts.clear()
        self._last_telemetry_emit = 0.0
        self._low_health_disconnect_requested = False
        if emit and had_data:
            self._emit_telemetry(force=True)

    def _emit_telemetry(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if (
            force
            or self._last_telemetry_emit == 0.0
            or (now - self._last_telemetry_emit) >= self._telemetry_emit_interval
        ):
            self._last_telemetry_emit = now
            self.emit_event("telemetry", self.telemetry_snapshot())

    def _handle_time_update(self, world_age: int, time_of_day: int) -> None:
        self._world_age = int(world_age)
        self._time_of_day = int(time_of_day)
        now = time.monotonic()
        if self._tps_samples and self._world_age < self._tps_samples[-1][1]:
            self._tps_samples.clear()
            self._estimated_tps = None
        self._tps_samples.append((now, self._world_age))
        if len(self._tps_samples) >= 2:
            oldest_ts, oldest_age = self._tps_samples[0]
            dt = now - oldest_ts
            if dt > 0.0:
                ticks = self._world_age - oldest_age
                self._estimated_tps = round(max(0.0, min(20.0, ticks / dt)), 2)
        else:
            self._estimated_tps = None
        self.afk.on_tps_update(self._estimated_tps)
        self._emit_telemetry(force=False)

    async def _handle_update_health(self, health: float, food: int, saturation: float) -> bool:
        if not math.isfinite(health):
            return False
        prev_health = self._health
        prev_dead = self._is_dead
        self._health = max(0.0, float(health))
        self._food = max(0, min(20, int(food)))
        self._saturation = max(0.0, float(saturation)) if math.isfinite(saturation) else 0.0
        now_dead = self._health <= 0.0
        death_entry: dict[str, Any] | None = None
        if now_dead and not prev_dead:
            self._is_dead = True
            guard = self.afk.config["low_health_guard"]
            will_respawn = bool(guard["enabled"] and guard["auto_respawn"])
            death_entry = self._record_death(auto_respawn=will_respawn)
        elif not now_dead:
            self._is_dead = False
        hp_changed = (
            prev_health is None
            or abs(self._health - prev_health) > 1e-6
            or self._is_dead != prev_dead
        )
        self._emit_telemetry(force=hp_changed)
        should_disconnect = await self.afk.on_health_update(
            self._health,
            max_health=self._max_health,
            food=self._food,
            prev_health=prev_health,
            death_entry=death_entry,
        )
        if should_disconnect:
            self._low_health_disconnect_requested = True
            self.desired_online = False
            return True
        return False

    def _handle_set_experience(self, progress: float, level: int, total_xp: int) -> None:
        self._xp_progress = max(0.0, min(1.0, float(progress))) if math.isfinite(progress) else 0.0
        self._xp_level = max(0, int(level))
        self._total_xp = max(0, int(total_xp))
        self._emit_telemetry(force=False)

    def _handle_player_list_item(self, name: str, online: bool, ping: int) -> None:
        clean_name = name.strip()
        if not clean_name:
            return
        ping_val = int(ping)
        plain_name = re.sub(r"\u00a7.", "", clean_name).strip()
        is_self = (
            clean_name == self.player
            or clean_name.casefold() == self.player.casefold()
            or plain_name.casefold() == self.player.casefold()
        )
        if online:
            if clean_name in self._online_players:
                self._online_players[clean_name] = ping_val
            elif len(self._online_players) < _MAX_ONLINE_PLAYERS:
                self._online_players[clean_name] = ping_val
            elif is_self:
                for existing in self._online_players:
                    if existing.casefold() != self.player.casefold():
                        del self._online_players[existing]
                        break
                self._online_players[clean_name] = ping_val
            if is_self:
                self._self_ping = ping_val
        else:
            self._online_players.pop(clean_name, None)
            if is_self:
                self._self_ping = None
        self._emit_telemetry(force=False)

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
        if self._vending_session_active():
            return {
                "ok": False,
                "code": "vending_session_open",
                "error": "Vending Machine session is open; close it before opening a container",
                "open": False,
            }
        if self.in_game_status != "online" or not self._in_play or self._stream is None:
            return {"ok": False, "code": "offline", "error": "Client is not online", "open": False}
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
            return {
                "ok": False,
                "code": "invalid_args",
                "error": "Block X and Z must fit in a signed 32-bit integer",
                "open": False,
            }
        if not 0 <= idir <= 5:
            return {"ok": False, "code": "invalid_args", "error": "Direction must be between 0 and 5", "open": False}
        if not math.isfinite(fto) or fto <= 0.0:
            return {"ok": False, "code": "invalid_args", "error": "Timeout must be a positive number", "open": False}

        async with self._container_lock:
            if self._vending_session_active():
                return {
                    "ok": False,
                    "code": "vending_session_open",
                    "error": "Vending Machine session is open; close it before opening a container",
                    "open": False,
                }
            if self.in_game_status != "online" or not self._in_play or self._stream is None:
                return {"ok": False, "code": "offline", "error": "Client is not online", "open": False}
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
                    return {
                        "ok": False,
                        "code": "timeout",
                        "error": "Timed out waiting for container window to open",
                        "open": False,
                    }
                if wid <= 0 or not self.container_open:
                    self._reset_container_session(emit=False)
                    return {
                        "ok": False,
                        "code": "closed",
                        "error": "Container closed before ready",
                        "open": False,
                    }
                remaining = max(0.05, min(1.5, deadline - loop.time()))
                items_arrived = False
                try:
                    items_arrived = await asyncio.wait_for(items_waiter, timeout=remaining)
                except asyncio.TimeoutError:
                    items_arrived = False
                if not self.container_open:
                    self._reset_container_session(emit=False)
                    return {
                        "ok": False,
                        "code": "closed",
                        "error": "Container closed before items loaded",
                        "open": False,
                    }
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
        if self._vending_session_active():
            return {
                "ok": False,
                "code": "vending_session_open",
                "error": "Vending Machine session is open; close it before interacting with another container",
            }
        if self.in_game_status != "online" or not self._in_play or self._stream is None:
            return {"ok": False, "code": "offline", "error": "Client is not online"}
        if isinstance(mode, bool) or not isinstance(mode, int) or mode not in (0, 1):
            return {
                "ok": False,
                "code": "invalid_mode",
                "error": "Container click mode must be 0 (normal) or 1 (shift-click)",
            }
        if isinstance(button, bool) or not isinstance(button, int) or button not in (0, 1):
            return {"ok": False, "code": "invalid_button", "error": "Button must be 0 (left) or 1 (right)"}
        if isinstance(slot, bool) or not isinstance(slot, int):
            return {"ok": False, "code": "invalid_slot", "error": "Slot must be an integer"}

        async with self._container_lock:
            if self._vending_session_active():
                return {
                    "ok": False,
                    "code": "vending_session_open",
                    "error": "Vending Machine session is open; close it before interacting with another container",
                }
            if self.in_game_status != "online" or not self._in_play or self._stream is None:
                return {"ok": False, "code": "offline", "error": "Client is not online"}
            wid = self._container_window_id
            if not self.container_open or wid is None:
                return {"ok": False, "code": "no_container", "error": "No container is currently open"}
            max_slot = max(len(self.inventory.open_window_slots), self.inventory.open_window_slot_count + 36)
            if slot != -999 and not 0 <= slot < max_slot:
                return {"ok": False, "code": "invalid_slot", "error": f"Invalid container slot index: {slot}"}
            result = await self.inventory.click_slot(
                self.send_packet,
                slot,
                button=button,
                mode=mode,
                window_id=wid,
                wait_confirm=True,
                timeout=timeout,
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

    def acquire_shared_data(self) -> SharedServerData | None:
        if self.shared_store is None or self.mode != "gtnh_interactive":
            return None
        key = make_server_key(self.server_host, self.server_port)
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
        server_host: str,
        server_port: int,
        account_type: str,
        login: str,
        password: str | None = None,
        authlib_server: str = "",
        player: str | None = None,
        reset_vending: bool = False,
        clear_ms_token: bool = False,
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
            self.release_shared_data()
            self.server_mods.clear()
            self.known_seed = None
            self._death_history.clear()
            self._nearby_players.clear()
            self._nearby_alert_ts.clear()
            self.inventory.item_registry = {}
            quests = getattr(self, "quests", None)
            if quests is not None and hasattr(quests, "_reset"):
                quests._reset()
            vending = getattr(self, "vending", None)
            if vending is not None:
                vending._clear_trade_db(release_shared=False)
        elif server_changed:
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

    async def start(self) -> bool:
        async with self._lifecycle_lock:
            task = self._runner_task
            if task is not None:
                if task is asyncio.current_task() or (not task.done() and self._state != "stopped"):
                    return True
                with suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(asyncio.shield(asyncio.gather(task, return_exceptions=True)), timeout=1.0)
            self.desired_online = True
            self._retry_count = 0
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

    @staticmethod
    def _abort_stream(stream: Any) -> None:
        transport = getattr(stream, "transport", None)
        writer = getattr(stream, "_writer", None)
        if transport is None and writer is not None:
            transport = getattr(writer, "transport", None)
        if transport is None and writer is not None and hasattr(writer, "get_extra_info"):
            with suppress(Exception):
                transport = writer.get_extra_info("transport")
        if transport is not None and hasattr(transport, "abort"):
            with suppress(Exception):
                transport.abort()
        elif writer is not None and hasattr(writer, "close"):
            with suppress(Exception):
                writer.close()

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
        self._state = "starting" if reconnecting else "stopped"
        self.in_game_status = "offline"
        self.start_time = None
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
            while self.desired_online:
                auth_failed = False
                try:
                    await self._connect_once()
                except AuthError as error:
                    auth_failed = not getattr(error, "retryable", False)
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
                except OSError as error:
                    if self.desired_online:
                        detail = f": {error}" if str(error) else ""
                        self._log(f"Connection failed ({type(error).__name__}){detail}")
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
                delay = max(self.restart_delay, cooldown) if cooldown else self.restart_delay
                if cooldown and cooldown > self.restart_delay:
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

    def _mod_cache_path(self) -> Path | None:
        return Path(self.cwd) / "fml_mods_cache.json" if self.cwd else None

    def _load_cached_mod_list(self) -> dict[str, str]:
        if self._cached_mod_list:
            return dict(self._cached_mod_list)
        cache_path = self._mod_cache_path()
        if cache_path is None or not cache_path.is_file():
            return {}
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        entry = data.get(self.target_server)
        if isinstance(entry, dict):
            mods = {str(k): str(v) for k, v in entry.items() if isinstance(k, str)}
            if mods:
                self._cached_mod_list = mods
                return dict(mods)
        return {}

    def _save_cached_mod_list(self, mods: dict[str, str]) -> None:
        if not mods:
            return
        self._cached_mod_list = dict(mods)
        cache_path = self._mod_cache_path()
        if cache_path is None:
            return
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            data: dict[str, Any] = {}
            if cache_path.is_file():
                with suppress(OSError, ValueError):
                    loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data = loaded
            data[self.target_server] = dict(mods)
            tmp_path = cache_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, cache_path)
        except OSError:
            pass

    def _invalidate_cached_mod_list(self) -> None:
        self._cached_mod_list.clear()
        cache_path = self._mod_cache_path()
        if cache_path is None or not cache_path.is_file():
            return
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and self.target_server in loaded:
                del loaded[self.target_server]
                tmp_path = cache_path.with_suffix(".tmp")
                tmp_path.write_text(json.dumps(loaded, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp_path, cache_path)
        except (OSError, ValueError):
            pass

    async def _query_server_mod_list_once(self) -> dict[str, str]:
        ping_timeout = min(max(self.connect_timeout, 10.0), 15.0)
        result = await ping_minecraft_server(
            self.server_host,
            self.server_port,
            forge=self.forge,
            timeout=ping_timeout,
        )
        modinfo = result.get("modinfo")
        mods = modinfo.get("mods") if isinstance(modinfo, dict) else None
        return dict(mods) if isinstance(mods, dict) else {}

    async def _query_server_mod_list(self) -> tuple[dict[str, str], bool]:
        """Query MC 1.7.10 Server List Ping (next_state=1) to discover FML modinfo.

        Returns ``(mods, from_cache)``. Raises ``ConnectionError`` if Forge status ping
        fails across all retry attempts and no cached mod list is available.
        """
        if self.client_mods:
            return dict(self.client_mods), True
        if not self.forge or not self.query_mod_list:
            return {}, False
        cached = self._load_cached_mod_list()
        if cached:
            return cached, True

        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                mods = await self._query_server_mod_list_once()
            except Exception as error:
                last_error = error
                if attempt < 3:
                    self._log(
                        f"Forge status ping attempt {attempt}/3 failed ({type(error).__name__}), retrying..."
                    )
                    await asyncio.sleep(1.0)
                continue
            if mods:
                self._save_cached_mod_list(mods)
            return mods, False

        raise ConnectionError(
            f"Forge status ping failed after 3 attempts ({type(last_error).__name__ if last_error else 'unknown'})"
        )

    async def _connect_once(self) -> None:
        self.acquire_shared_data()
        token_cache_path = Path(self.cwd) / "ms_token.json" if self.cwd else None
        try:
            auth = await authenticate_from_config(
                account_type=self.account_type,
                login=self._login_name or self.player,
                password=self._password,
                authlib_server=self.authlib_server,
                token_cache_path=token_cache_path,
                on_auth_prompt=self._on_auth_prompt,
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
        self.emit_event("status", self.get_status())

        self._handshake_mods, from_cache = await self._query_server_mod_list()
        if self._handshake_mods:
            source = "cache" if from_cache else "server status ping"
            self._log(f"Loaded {len(self._handshake_mods)} Forge mods from {source}.")
        self._update_item_format(self._handshake_mods)

        srv_timeout = min(2.0, max(0.5, self.connect_timeout * 0.25))
        resolved_host, resolved_port, used_srv = await resolve_minecraft_srv(
            self.server_host,
            self.server_port,
            timeout=srv_timeout,
        )
        if used_srv:
            self._log(
                f"Resolved SRV _minecraft._tcp.{self.server_host} -> {resolved_host}:{resolved_port}."
            )
        reader, writer = await open_proxied_connection(
            resolved_host,
            resolved_port,
            connect_timeout=self.connect_timeout,
        )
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
        channel: str | None = None
        discriminator: int | None = None
        if packet_id == PLAY_C2S_CUSTOM_PAYLOAD:
            with suppress(ValueError, struct.error, IndexError):
                ch, data = decode_c17_custom_payload(payload)
                channel = ch
                discriminator = data[0] if data else None
        self.packet_tap.record_tx(
            packet_id,
            body_len,
            channel=channel,
            discriminator=discriminator,
        )

    def _handled_play_packet_ids(self) -> frozenset[int]:
        return self.HANDLED_PLAY_PACKET_IDS

    async def _play_loop_body(self, stream: PacketStream, fml_state: str) -> None:
        handled_ids = self._handled_play_packet_ids()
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

    async def _dispatch_play_packet(
        self,
        stream: PacketStream,
        packet_id: int,
        payload: bytes,
        fml_state: str,
        rx_entry: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        if packet_id == PLAY_S2C_KEEP_ALIVE:
            await stream.write_packet(PLAY_C2S_KEEP_ALIVE, build_keep_alive(parse_keep_alive(payload)))
            return True, fml_state
        if packet_id == PLAY_S2C_CUSTOM_PAYLOAD:
            next_fml = await self._on_play_custom_payload(packet_id, payload, fml_state, rx_entry)
            return True, next_fml
        if packet_id == PLAY_S2C_TIME_UPDATE:
            self._on_play_time_update(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_PLAYER_POS_LOOK:
            await self._on_play_player_pos_look(stream, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_CHAT:
            self._on_play_chat(payload)
            return True, fml_state
        if packet_id == PLAY_S2C_SET_SLOT:
            await self._on_play_set_slot(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_WINDOW_ITEMS:
            await self._on_play_window_items(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_OPEN_WINDOW:
            await self._on_play_open_window(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_CLOSE_WINDOW:
            await self._on_play_close_window(payload)
            return True, fml_state
        if packet_id == PLAY_S2C_CONFIRM_TRANSACTION:
            self.inventory.on_confirm_transaction(**parse_confirm_transaction(payload))
            return True, fml_state
        if packet_id == PLAY_S2C_HELD_ITEM_CHANGE:
            await self._on_play_held_item_change(payload)
            return True, fml_state
        if packet_id == PLAY_S2C_UPDATE_HEALTH:
            should_stop = await self._on_play_update_health(packet_id, payload)
            return (not should_stop), fml_state
        if packet_id == PLAY_S2C_SET_EXPERIENCE:
            self._on_play_set_experience(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_PLAYER_LIST_ITEM:
            self._on_play_player_list_item(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_SPAWN_PLAYER:
            self._on_play_spawn_player(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_DESTROY_ENTITIES:
            self._on_play_destroy_entities(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_ENTITY_TELEPORT:
            self._on_play_entity_teleport(packet_id, payload)
            return True, fml_state
        if packet_id == PLAY_S2C_JOIN_GAME:
            self._on_play_join_game(payload)
            return True, fml_state
        if packet_id == PLAY_S2C_RESPAWN:
            await self._on_play_respawn(payload)
            return True, fml_state
        if packet_id == PLAY_S2C_DISCONNECT:
            self._on_play_disconnect(payload)
            return False, fml_state
        return True, fml_state

    def _on_play_join_game(self, payload: bytes) -> None:
        game = parse_join_game(payload)
        self._retry_count = 0
        self._kicked_no_relog = False
        self._nearby_players.clear()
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
        self._is_dead = False
        self.afk._death_alerted = False
        self._nearby_players.clear()
        self._tps_samples.clear()
        self._estimated_tps = None
        self._reset_container_session(emit=True)
        self.dimension = int(parse_respawn(payload)["dimension"])
        for hook in list(self._on_dimension_change_hooks):
            with suppress(Exception):
                res = hook(self.dimension)
                if isawaitable(res):
                    await res
        self.emit_event("status", self.get_status())

    def _on_play_time_update(self, packet_id: int, payload: bytes) -> None:
        try:
            time_data = parse_time_update(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
        else:
            self._handle_time_update(time_data["world_age"], time_data["time_of_day"])

    async def _on_play_update_health(self, packet_id: int, payload: bytes) -> bool:
        try:
            hp_data = parse_update_health(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
            return False
        return await self._handle_update_health(
            float(hp_data["health"]),
            int(hp_data["food"]),
            float(hp_data["saturation"]),
        )

    def _on_play_set_experience(self, packet_id: int, payload: bytes) -> None:
        try:
            xp_data = parse_set_experience(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
        else:
            self._handle_set_experience(
                float(xp_data["progress"]),
                int(xp_data["level"]),
                int(xp_data["total_xp"]),
            )

    def _on_play_player_list_item(self, packet_id: int, payload: bytes) -> None:
        try:
            entry = parse_player_list_item(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
        else:
            self._handle_player_list_item(
                str(entry["name"]),
                bool(entry["online"]),
                int(entry["ping"]),
            )

    def _is_self_entity(self, entity_id: int, name: str, uuid: str) -> bool:
        if self.entity_id is not None and entity_id == self.entity_id:
            return True
        clean_name = name.strip()
        plain_name = _MC_STRIP_RE.sub("", clean_name).strip()
        self_fold = self.player.casefold()
        if (clean_name and clean_name.casefold() == self_fold) or (
            plain_name and plain_name.casefold() == self_fold
        ):
            return True
        if self.player_uuid and uuid:
            if uuid.replace("-", "").lower() == self.player_uuid.replace("-", "").lower():
                return True
        return False

    def _on_play_spawn_player(self, packet_id: int, payload: bytes) -> None:
        try:
            spawned = parse_spawn_player(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
            return
        entity_id = int(spawned["entity_id"])
        uuid = str(spawned["uuid"]).strip()
        raw_name = str(spawned["name"]).strip()
        clean_name = _MC_STRIP_RE.sub("", raw_name).strip() or raw_name
        if not clean_name and not uuid:
            return
        if self._is_self_entity(entity_id, raw_name, uuid):
            return
        x = float(spawned["x"])
        y = float(spawned["y"])
        z = float(spawned["z"])
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return
        was_present = entity_id in self._nearby_players
        if not was_present and len(self._nearby_players) >= _MAX_NEARBY_PLAYERS:
            return
        now_wall = time.time()
        prev = self._nearby_players.get(entity_id)
        first_seen_at = prev["first_seen_at"] if prev is not None else now_wall
        dist = self._distance_to(x, y, z)
        self._nearby_players[entity_id] = {
            "entity_id": entity_id,
            "uuid": uuid,
            "name": clean_name,
            "x": x,
            "y": y,
            "z": z,
            "distance": dist,
            "first_seen_at": first_seen_at,
            "last_seen_at": now_wall,
        }
        if not was_present:
            alert_key = (clean_name or uuid).casefold()
            now_mono = time.monotonic()
            last_alert = self._nearby_alert_ts.get(alert_key)
            if last_alert is None or (now_mono - last_alert) >= self._nearby_alert_cooldown:
                if alert_key not in self._nearby_alert_ts and len(self._nearby_alert_ts) >= _MAX_NEARBY_ALERT_CACHE:
                    oldest_key = min(self._nearby_alert_ts, key=self._nearby_alert_ts.__getitem__)
                    self._nearby_alert_ts.pop(oldest_key, None)
                self._nearby_alert_ts[alert_key] = now_mono
                self.emit_event(
                    "nearby_player",
                    {
                        "player": clean_name,
                        "uuid": uuid,
                        "dim": int(self.dimension),
                        "x": math.floor(x),
                        "y": math.floor(y),
                        "z": math.floor(z),
                        "distance": dist,
                    },
                )
        self._emit_telemetry(force=False)

    def _on_play_destroy_entities(self, packet_id: int, payload: bytes) -> None:
        try:
            entity_ids = parse_destroy_entities(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
            return
        removed = False
        for eid in entity_ids:
            if self._nearby_players.pop(eid, None) is not None:
                removed = True
        if removed:
            self._emit_telemetry(force=False)

    def _on_play_entity_teleport(self, packet_id: int, payload: bytes) -> None:
        try:
            tp = parse_entity_teleport(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
            return
        entry = self._nearby_players.get(int(tp["entity_id"]))
        if entry is None:
            return
        x = float(tp["x"])
        y = float(tp["y"])
        z = float(tp["z"])
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return
        entry["x"] = x
        entry["y"] = y
        entry["z"] = z
        entry["distance"] = self._distance_to(x, y, z)
        entry["last_seen_at"] = time.time()
        self._emit_telemetry(force=False)

    def _maybe_extract_seed(self, plain_text: str) -> None:
        match = self._SEED_RECEIPT_RE.match(plain_text.strip())
        if match is None:
            return
        try:
            seed_int = int(match.group(1), 10)
        except ValueError:
            return
        if not _INT64_MIN <= seed_int <= _INT64_MAX:
            return
        normalized = str(seed_int)
        if self.known_seed != normalized:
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
        try:
            window = parse_open_window(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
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
        for hook in list(self._on_window_open_hooks):
            with suppress(Exception):
                res = hook(*info)
                if isawaitable(res):
                    await res
        self._emit_inventory()

    async def _on_play_close_window(self, payload: bytes) -> None:
        closed_wid = parse_close_window(payload)
        await self._cancel_ui_coalescer_async()
        self.inventory.on_close_window(closed_wid)
        if self._container_window_id is not None and closed_wid == self._container_window_id:
            self._reset_container_session(emit=True)
        for hook in list(self._on_window_close_hooks):
            with suppress(Exception):
                res = hook(closed_wid)
                if isawaitable(res):
                    await res
        self._emit_inventory()

    async def _on_play_set_slot(self, packet_id: int, payload: bytes) -> None:
        try:
            slot_data = parse_set_slot(payload, item_format=self.item_format)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
            return
        self.inventory.on_set_slot(**slot_data)
        include_container = self.container_open and (
            slot_data["window_id"] == self._container_window_id
            or (slot_data["window_id"] == -1 and slot_data["slot"] == -1)
        )
        self._coalesce_ui_emit(include_container=include_container)
        if slot_data["window_id"] > 0:
            for hook in list(self._on_window_slots_hooks):
                with suppress(Exception):
                    res = hook(slot_data["window_id"])
                    if isawaitable(res):
                        await res

    async def _on_play_window_items(self, packet_id: int, payload: bytes) -> None:
        try:
            window_id, items, parse_error = parse_window_items_tolerant(
                payload, item_format=self.item_format
            )
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
            return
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
            for hook in list(self._on_window_slots_hooks):
                with suppress(Exception):
                    res = hook(window_id)
                    if isawaitable(res):
                        await res
        if parse_error is not None:
            self._record_malformed_packet(packet_id, payload, parse_error)

    async def _on_play_custom_payload(
        self,
        packet_id: int,
        payload: bytes,
        fml_state: str,
        rx_entry: dict[str, Any] | None = None,
    ) -> str:
        try:
            channel, data = decode_s3f_custom_payload(payload)
        except (ValueError, struct.error, IndexError) as error:
            self._record_malformed_packet(packet_id, payload, error)
            return fml_state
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
        now = time.monotonic()
        last = self._bad_packet_log_ts.get(packet_id, -60.0)
        if now - last >= 60.0:
            self._bad_packet_log_ts[packet_id] = now
            self._log(
                f"Skipped malformed packet 0x{packet_id:02X} ({len(payload)} bytes): "
                f"{type(error).__name__}: {error}"
            )
        if not self.cwd:
            return
        try:
            debug_dir = Path(self.cwd) / "debug_packets"
            debug_dir.mkdir(parents=True, exist_ok=True)
            prefix = f"pkt_{packet_id:02x}_"
            target = debug_dir / f"{prefix}{int(time.time() * 1000)}.bin"
            target.write_bytes(payload)
            existing = sorted(debug_dir.glob(f"{prefix}*.bin"))
            for stale in existing[:-5]:
                stale.unlink(missing_ok=True)
        except OSError:
            pass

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
        message = parse_fml_handshake(data)
        kind = message.get("type", "handshake_reset")
        if kind == "handshake_reset":
            self._log("FML handshake reset by proxy, re-negotiating...")
            self._reset_fml_state()
            return "HELLO"
        if kind == "server_hello":
            if "override_dimension" in message:
                self._fml_override_dimension = int(message["override_dimension"])
                if self._fml_override_dimension:
                    self.dimension = self._fml_override_dimension
            self._log(
                f"FML handshake started (dim {self.dimension}, sending {len(self._handshake_mods)} mods)..."
            )
            channels_to_register = list(self._extra_channels)
            self._announced_channels.update(channels_to_register)
            await self.send_custom_payload("REGISTER", build_fml_register_payload(channels_to_register))
            await self.send_custom_payload("FML|HS", build_fml_client_hello(2))
            await self.send_custom_payload("FML|HS", build_fml_mod_list(self._handshake_mods))
            return "WAITINGSERVERDATA"
        if kind == "mod_list":
            self.server_mods = message["mods"]
            self._update_item_format(self.server_mods)
            if self.server_mods and not self.client_mods and self.server_mods != self._handshake_mods:
                self._save_cached_mod_list(self.server_mods)
            self._log(
                f"FML server mod list received ({len(self.server_mods)} mods), "
                "receiving item registry (may take 30-90s on large modpacks)..."
            )
            await self.send_custom_payload("FML|HS", build_fml_handshake_ack(2))
            return "WAITINGSERVERCOMPLETE"
        if kind == "mod_id_data":
            self.inventory.update_item_registry(extract_item_registry(message["mod_ids"]))
            self._log(
                f"FML item registry loaded ({len(self.inventory.item_registry)} items), finalizing join..."
            )
            await self.send_custom_payload("FML|HS", build_fml_handshake_ack(3))
            return "PENDINGCOMPLETE"
        if kind == "handshake_ack":
            if message["phase"] == 2:
                await self.send_custom_payload("FML|HS", build_fml_handshake_ack(4))
                return "COMPLETE"
            if message["phase"] == 3:
                await self.send_custom_payload("FML|HS", build_fml_handshake_ack(5))
                return "DONE"
        return state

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

    def register_online_hook(self, hook: Callable[[], None]) -> None:
        if hook not in self._on_online_hooks:
            self._on_online_hooks.append(hook)

    def register_disconnect_hook(self, hook: Callable[[], Any]) -> None:
        if hook not in self._on_disconnect_hooks:
            self._on_disconnect_hooks.append(hook)

    def register_before_stop_hook(self, hook: Callable[[], Awaitable[None]]) -> None:
        if hook not in self._on_before_stop_hooks:
            self._on_before_stop_hooks.append(hook)

    def register_window_open_hook(self, hook: Callable[[int, str, int], Any]) -> None:
        if hook not in self._on_window_open_hooks:
            self._on_window_open_hooks.append(hook)

    def register_window_close_hook(self, hook: Callable[[int], Any]) -> None:
        if hook not in self._on_window_close_hooks:
            self._on_window_close_hooks.append(hook)

    def register_window_slots_hook(self, hook: Callable[[int], Any]) -> None:
        if hook not in self._on_window_slots_hooks:
            self._on_window_slots_hooks.append(hook)

    def register_dimension_change_hook(self, hook: Callable[[int], Any]) -> None:
        if hook not in self._on_dimension_change_hooks:
            self._on_dimension_change_hooks.append(hook)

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

    @property
    def last_gui_status(self) -> dict[str, Any] | None:
        return self.afk.last_gui_status

    @last_gui_status.setter
    def last_gui_status(self, value: dict[str, Any] | None) -> None:
        self.afk.last_gui_status = value

    @property
    def last_radar_status(self) -> dict[str, Any]:
        return self.afk.last_radar_status

    @last_radar_status.setter
    def last_radar_status(self, value: dict[str, Any]) -> None:
        self.afk.last_radar_status = value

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
                    self._last_inventory_emit_ts is None
                    or (now - self._last_inventory_emit_ts) >= delay - 1e-4
                ):
                    self._inventory_dirty = False
                    self._last_inventory_emit_ts = now
                    self.emit_event("inventory", self.inventory.snapshot())
                if self._container_dirty:
                    if not self.container_open:
                        self._container_dirty = False
                    elif (
                        self._last_container_emit_ts is None
                        or (now - self._last_container_emit_ts) >= delay - 1e-4
                    ):
                        self._container_dirty = False
                        self._last_container_emit_ts = now
                        self.emit_event("container", self.container_snapshot())
        finally:
            if self._ui_coalesce_task is asyncio.current_task():
                self._ui_coalesce_task = None

    async def click_slot(
        self,
        slot: int,
        *,
        button: int = 0,
        mode: int = 0,
        window_id: int = 0,
        wait_confirm: bool = True,
        timeout: float = 3.0,
    ) -> dict[str, Any]:
        return await self.inventory.click_slot(
            self.send_packet, slot, button=button, mode=mode, window_id=window_id,
            wait_confirm=wait_confirm, timeout=timeout,
        )

    async def swap_or_move(self, from_slot: int, to_slot: int) -> dict[str, Any]:
        return await self.inventory.swap_or_move(self.send_packet, from_slot, to_slot)

    async def select_hotbar(self, hotbar_index: int) -> dict[str, Any]:
        return await self.inventory.select_hotbar(self.send_packet, hotbar_index)

    async def drop_slot(self, slot: int, *, drop_all: bool = False) -> dict[str, Any]:
        return await self.inventory.drop_slot(self.send_packet, slot, drop_all=drop_all)

    async def use_held_item(self) -> dict[str, Any]:
        return await self.inventory.use_held_item(self.send_packet)

    async def shift_click_window_slot(self, window_id: int, slot: int, timeout: float = 3.0) -> dict[str, Any]:
        return await self.inventory.shift_click_window_slot(self.send_packet, window_id, slot, timeout=timeout)
