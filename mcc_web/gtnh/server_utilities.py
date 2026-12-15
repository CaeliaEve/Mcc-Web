"""Read-only FTB / ServerUtilities 1.7.10 wire codecs and manager for GTNH.

Implements:
- Vanilla 1.7.10 Play statistics (`C2S 0x16 action=1` -> `S2C 0x37`) extracting only compact
  summary stats (playtime, AFK time, active time, deaths, kills, distance) to keep RSS minimal.
- `serverutilities` channel passive `MessageUpdatePlayTime` (discriminator 8).
- `utilities_stats` channel on-demand leaderboards (`MessageLeaderboardList` / `MessageLeaderboard`),
  shared per server via `SharedServerData` with TTL expiration.
- `utilities_my_team` channel on-demand read-only team summary and member list.
- `utilities_claim` channel on-demand read-only 15x15 claimed & force-loaded chunk snapshot.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
import json
import math
import re
import struct
import time
from typing import TYPE_CHECKING, Any
from uuid import UUID

from .protocol import (
    BufferReader,
    BufferWriter,
    CLIENT_STATUS_REQUEST_STATS,
    PLAY_C2S_CLIENT_STATUS,
    build_client_status,
    extract_chat_text,
    parse_statistics,
)

if TYPE_CHECKING:
    from .client import GtnhClient

SU_CHANNEL_GENERAL = "serverutilities"
SU_CHANNEL_STATS = "utilities_stats"
SU_CHANNEL_MY_TEAM = "utilities_my_team"
SU_CHANNEL_CLAIMS = "utilities_claim"
SU_CHANNELS: tuple[str, ...] = (
    SU_CHANNEL_GENERAL,
    SU_CHANNEL_STATS,
    SU_CHANNEL_MY_TEAM,
    SU_CHANNEL_CLAIMS,
)

# ServerUtilitiesNetHandler discriminators (1-based via NetworkWrapper.registerBlank()).
DISC_GENERAL_UPDATE_PLAY_TIME = 8

DISC_STATS_LEADERBOARD_LIST_REQ = 1
DISC_STATS_LEADERBOARD_LIST_RESP = 2
DISC_STATS_LEADERBOARD_REQ = 3
DISC_STATS_LEADERBOARD_RESP = 4

DISC_MY_TEAM_SELECT_GUI = 1
DISC_MY_TEAM_GUI_REQ = 2
DISC_MY_TEAM_GUI_RESP = 3
DISC_MY_TEAM_ACTION_REQ = 4
DISC_MY_TEAM_PLAYER_LIST_RESP = 5

DISC_CLAIMS_REQUEST = 1
DISC_CLAIMS_UPDATE = 2

# Exact ServerUtilities EnumTeamColor ordinals & RGB hex values from bytecode.
ENUM_TEAM_COLORS: tuple[tuple[str, str], ...] = (
    ("blue", "#0094ff"),
    ("cyan", "#00ddff"),
    ("green", "#23d30c"),
    ("yellow", "#ffcf00"),
    ("orange", "#ff9300"),
    ("red", "#ea492b"),
    ("pink", "#e889b9"),
    ("magenta", "#ff00bf"),
    ("purple", "#b342ff"),
    ("gray", "#c0c0c0"),
)

# Exact ServerUtilities EnumTeamStatus ordinals from bytecode.
ENUM_TEAM_STATUSES: tuple[str, ...] = (
    "enemy",
    "none",
    "invited",
    "ally",
    "member",
    "mod",
    "owner",
)

# Exact vanilla 1.7.10 EnumChatFormatting ordinals (0..21).
ENUM_CHAT_COLORS: tuple[str, ...] = (
    "black", "dark_blue", "dark_green", "dark_aqua", "dark_red", "dark_purple",
    "gold", "gray", "dark_gray", "blue", "green", "aqua", "red", "light_purple",
    "yellow", "white", "obfuscated", "bold", "strikethrough", "underline", "italic", "reset",
)

PUBLIC_TEAM_TYPES: tuple[str, ...] = (
    "needs_invite",
    "can_join",
    "requesting_invite",
    "enemy",
)

# Friendly English fallback labels for ServerUtilities/vanilla translation keys.
_TRANSLATE_LABELS: dict[str, str] = {
    "serverutilities.stat.dph": "Deaths / Hour",
    "serverutilities.stat.time_active": "Active Playtime",
    "serverutilities.stat.time_afk": "AFK Time",
    "serverutilities.stat.time_afk_percent": "AFK %",
    "serverutilities.stat.last_seen": "Last Seen",
    "serverutilities.stat.killed_by": "Killed by %s",
    "serverutilities.stat.entities_killed": "Killed %s",
    "stat.playOneMinute": "Time Played",
    "stat.deaths": "Deaths",
    "stat.mobKills": "Mob Kills",
    "stat.playerKills": "Player Kills",
    "stat.jump": "Jumps",
    "stat.walkOneCm": "Distance Walked",
    "stat.sprintOneCm": "Distance Sprinted",
    "stat.flyOneCm": "Distance Flown",
    "stat.damageDealt": "Damage Dealt",
    "stat.damageTaken": "Damage Taken",
    "stat.leaveGame": "Games Quit",
    "gui.online": "Online",
    "ftbutilities.stat.dph": "Deaths / Hour",
    "ftbutilities.stat.time_active": "Active Playtime",
    "ftbutilities.stat.time_afk": "AFK Time",
    "ftbutilities.stat.time_afk_percent": "AFK %",
    "ftbutilities.stat.last_seen": "Last Seen",
}

_RESOURCE_LOC_RE = re.compile(r"^[a-zA-Z0-9_.:/-]{1,128}$")


def is_valid_resource_location(value: str) -> bool:
    return bool(value and _RESOURCE_LOC_RE.fullmatch(value))
_EMPTY_COMPOUND_BYTES = b"\x0a\x00\x00\x00"  # TAG_Compound(name="", TAG_End)
_MAX_COLLECTION_ITEMS = 8192
_MAX_JSON_DEPTH = 16
_LEADERBOARD_CACHE_TTL = 300.0
_MAX_CACHED_LEADERBOARDS = 12
_AUTO_STATS_DELAY = 1.5
_MIN_STATS_EMIT_TICK_DELTA = 1200  # 1 minute (1200 ticks) between passive playtime broadcasts

# Core vanilla/ServerUtilities stat keys retained in memory (all others discarded).
_CORE_STAT_KEYS = frozenset({
    "stat.playOneMinute",
    "serverutilities.stat.time_afk",
    "ftbutilities.stat.time_afk",
    "stat.deaths",
    "stat.mobKills",
    "stat.playerKills",
    "stat.damageDealt",
    "stat.damageTaken",
    "stat.jump",
    "stat.walkOneCm",
    "stat.sprintOneCm",
    "stat.flyOneCm",
    "stat.leaveGame",
})


# ---------------------------------------------------------------------------
# ServerUtilities DataIn / DataOut Wire Codec (verified against 2.5.4 bytecode)
# ---------------------------------------------------------------------------


class SuReader:
    """Bit-exact decoder for `serverutils.lib.io.DataIn`."""

    __slots__ = ("_r",)

    def __init__(self, data: bytes | bytearray | memoryview) -> None:
        self._r = BufferReader(data)

    def remaining(self) -> int:
        return self._r.remaining()

    def read_bool(self) -> bool:
        return self._r.read_bool()

    def read_byte(self) -> int:
        return self._r.read_byte()

    def read_ubyte(self) -> int:
        return self._r.read_ubyte()

    def read_short(self) -> int:
        return self._r.read_short()

    def read_int(self) -> int:
        return self._r.read_int()

    def read_long(self) -> int:
        return self._r.read_long()

    def read_float(self) -> float:
        return self._r.read_float()

    def read_double(self) -> float:
        return self._r.read_double()

    def read_varint(self) -> int:
        first = self._r.read_byte()
        if first == 121:
            return self._r.read_byte()
        if first == 122:
            return self._r.read_short()
        if first == 123:
            return self._r.read_int()
        return first

    def read_varlong(self) -> int:
        first = self._r.read_byte()
        if first == 121:
            return self._r.read_byte()
        if first == 122:
            return self._r.read_short()
        if first == 123:
            return self._r.read_int()
        if first == 124:
            return self._r.read_long()
        return first

    def read_string(self, max_bytes: int = 131072) -> str:
        length = self.read_varint()
        if length == 0:
            return ""
        if length < 0 or length > max_bytes:
            raise ValueError(f"Invalid ServerUtilities string length: {length}")
        return self._r.read_bytes(length).decode("utf-8", errors="replace")

    def read_resource_location(self) -> str:
        return self.read_string(512)

    def read_uuid(self) -> str:
        msb = self._r.read_long() & 0xFFFFFFFFFFFFFFFF
        lsb = self._r.read_long() & 0xFFFFFFFFFFFFFFFF
        return str(UUID(int=(msb << 64) | lsb))

    def read_chunk_dim_pos(self) -> tuple[int, int, int]:
        return self.read_varint(), self.read_varint(), self.read_varint()

    def read_collection(self, item_fn: Callable[[], Any], *, max_items: int = _MAX_COLLECTION_ITEMS) -> list[Any]:
        raw_len = self.read_varint()
        if raw_len == 0:
            return []
        count = abs(raw_len)
        if count > max_items:
            raise ValueError(f"ServerUtilities collection exceeds limit: {count}")
        return [item_fn() for _ in range(count)]

    def read_map(
        self,
        key_fn: Callable[[], Any],
        val_fn: Callable[[], Any],
        *,
        max_items: int = _MAX_COLLECTION_ITEMS,
    ) -> dict[Any, Any]:
        raw_len = self.read_varint()
        if raw_len == 0:
            return {}
        count = abs(raw_len)
        if count > max_items:
            raise ValueError(f"ServerUtilities map exceeds limit: {count}")
        out: dict[Any, Any] = {}
        for _ in range(count):
            k = key_fn()
            v = val_fn()
            out[k] = v
        return out

    def read_json(self, *, _depth: int = 0) -> Any:
        if _depth > _MAX_JSON_DEPTH:
            raise ValueError("ServerUtilities JSON nesting depth exceeded")
        tag = self.read_ubyte()
        if tag == 0:
            return None
        if tag == 1:
            return self.read_map(self.read_string, lambda: self.read_json(_depth=_depth + 1))
        if tag == 2:
            return self.read_collection(lambda: self.read_json(_depth=_depth + 1))
        if tag == 3:
            return self.read_string()
        if tag == 4:
            return 0
        if tag == 5:
            return True
        if tag == 6:
            return False
        if tag == 7:
            return self.read_varlong()
        if tag == 8:
            return self.read_float()
        if tag == 9:
            return self.read_double()
        if tag == 10:
            return ""
        return None

    def read_text_component(self) -> tuple[str, str | None]:
        """Return `(display_text, translation_key_or_none)` from an SU binary JSON chat component."""
        obj = self.read_json()
        return su_component_to_text(obj)


class SuWriter:
    """Bit-exact encoder for `serverutils.lib.io.DataOut`."""

    __slots__ = ("_w",)

    def __init__(self) -> None:
        self._w = BufferWriter()

    def write_ubyte(self, value: int) -> None:
        self._w.write_ubyte(value)

    def write_byte(self, value: int) -> None:
        self._w.write_byte(value)

    def write_short(self, value: int) -> None:
        self._w.write_short(value)

    def write_int(self, value: int) -> None:
        self._w.write_int(value)

    def write_long(self, value: int) -> None:
        self._w.write_long(value)

    def write_bool(self, value: bool) -> None:
        self._w.write_bool(value)

    def write_bytes(self, data: bytes) -> None:
        self._w.write_bytes(data)

    def write_varint(self, value: int) -> None:
        v = int(value)
        if v > 32767 or v < -32768:
            self._w.write_byte(123)
            self._w.write_int(v)
        elif v > 127 or v < -128:
            self._w.write_byte(122)
            self._w.write_short(v)
        elif 121 <= v <= 123:
            self._w.write_byte(121)
            self._w.write_byte(v)
        else:
            self._w.write_byte(v)

    def write_varlong(self, value: int) -> None:
        v = int(value)
        if v > 2147483647 or v < -2147483648:
            self._w.write_byte(124)
            self._w.write_long(v)
        elif v > 32767 or v < -32768:
            self._w.write_byte(123)
            self._w.write_int(v)
        elif v > 127 or v < -128:
            self._w.write_byte(122)
            self._w.write_short(v)
        elif 121 <= v <= 124:
            self._w.write_byte(121)
            self._w.write_byte(v)
        else:
            self._w.write_byte(v)

    def write_string(self, text: str) -> None:
        if not text:
            self.write_varint(0)
            return
        raw = text.encode("utf-8")
        self.write_varint(len(raw))
        self._w.write_bytes(raw)

    def write_resource_location(self, res_loc: str) -> None:
        self.write_string(res_loc)

    def to_bytes(self) -> bytes:
        return self._w.getvalue()


def su_component_to_text(obj: Any) -> tuple[str, str | None]:
    """Flatten a decoded ServerUtilities JSON chat component to clean plain text + optional translate key."""
    if obj is None:
        return "", None
    if isinstance(obj, str):
        return obj, None
    if isinstance(obj, (int, float, bool)):
        return str(obj), None
    translate_key: str | None = None
    if isinstance(obj, dict) and isinstance(obj.get("translate"), str):
        translate_key = obj["translate"]
        if translate_key in _TRANSLATE_LABELS:
            template = _TRANSLATE_LABELS[translate_key]
            raw_with = obj.get("with")
            if isinstance(raw_with, list) and "%s" in template:
                args = [su_component_to_text(item)[0] for item in raw_with]
                try:
                    rendered = template % tuple(args)
                except (TypeError, ValueError):
                    rendered = template
            else:
                rendered = template
            extra = obj.get("extra")
            if isinstance(extra, list):
                rendered += "".join(su_component_to_text(item)[0] for item in extra)
            return rendered.strip(), translate_key
    try:
        plain = extract_chat_text(json.dumps(obj, ensure_ascii=False), strip_colors=True).strip()
    except (TypeError, ValueError):
        plain = str(obj)
    return plain, translate_key


# ---------------------------------------------------------------------------
# Packet Builders & Parsers
# ---------------------------------------------------------------------------


def parse_update_play_time(data: bytes) -> int | None:
    """Decode `serverutilities` S2C MessageUpdatePlayTime (disc=8) -> ticks."""
    reader = SuReader(data)
    if reader.remaining() < 2 or reader.read_ubyte() != DISC_GENERAL_UPDATE_PLAY_TIME:
        return None
    return max(0, reader.read_varint())


def build_leaderboard_list_request() -> bytes:
    """Encode `utilities_stats` C2S MessageLeaderboardList (disc=1)."""
    return bytes((DISC_STATS_LEADERBOARD_LIST_REQ,))


def parse_leaderboard_list_response(data: bytes) -> list[dict[str, str]] | None:
    """Decode `utilities_stats` S2C MessageLeaderboardListResponse (disc=2)."""
    reader = SuReader(data)
    if reader.remaining() < 1 or reader.read_ubyte() != DISC_STATS_LEADERBOARD_LIST_RESP:
        return None
    raw_map = reader.read_map(reader.read_resource_location, reader.read_text_component)
    items: list[dict[str, str]] = []
    for lb_id, (title, tkey) in raw_map.items():
        items.append({
            "id": str(lb_id),
            "title": title or str(lb_id),
            "translate_key": tkey or "",
        })
    return items


def build_leaderboard_request(lb_id: str) -> bytes:
    """Encode `utilities_stats` C2S MessageLeaderboard (disc=3)."""
    clean_id = str(lb_id or "").strip()
    if not clean_id or not _RESOURCE_LOC_RE.fullmatch(clean_id):
        raise ValueError("Invalid leaderboard id")
    writer = SuWriter()
    writer.write_ubyte(DISC_STATS_LEADERBOARD_REQ)
    writer.write_resource_location(clean_id)
    return writer.to_bytes()


def parse_leaderboard_response(data: bytes) -> dict[str, Any] | None:
    """Decode `utilities_stats` S2C MessageLeaderboardResponse (disc=4)."""
    reader = SuReader(data)
    if reader.remaining() < 1 or reader.read_ubyte() != DISC_STATS_LEADERBOARD_RESP:
        return None
    title, tkey = reader.read_text_component()

    def _read_entry() -> dict[str, Any]:
        username = reader.read_string(256)
        value_text, value_tkey = reader.read_text_component()
        color_idx = reader.read_ubyte()
        color_name = ENUM_CHAT_COLORS[color_idx] if 0 <= color_idx < len(ENUM_CHAT_COLORS) else "reset"
        return {
            "username": username,
            "value": value_text,
            "value_key": value_tkey or "",
            "color": color_name,
            "is_self": color_name == "dark_green",
        }

    entries = reader.read_collection(_read_entry)
    for idx, entry in enumerate(entries, start=1):
        entry["rank"] = idx
    return {
        "title": title,
        "translate_key": tkey or "",
        "entries": entries,
        "total": len(entries),
    }


def build_my_team_gui_request() -> bytes:
    """Encode `utilities_my_team` C2S MessageMyTeamGui (disc=2)."""
    return bytes((DISC_MY_TEAM_GUI_REQ,))


def build_my_team_action_request(action_id: str) -> bytes:
    """Encode `utilities_my_team` C2S MessageMyTeamAction (disc=4) with an empty read-only NBT compound."""
    clean_id = str(action_id or "").strip()
    if not clean_id or not _RESOURCE_LOC_RE.fullmatch(clean_id):
        raise ValueError("Invalid team action id")
    writer = SuWriter()
    writer.write_ubyte(DISC_MY_TEAM_ACTION_REQ)
    writer.write_resource_location(clean_id)
    writer.write_bytes(_EMPTY_COMPOUND_BYTES)
    return writer.to_bytes()


def parse_my_team_gui_response(data: bytes) -> dict[str, Any] | None:
    """Decode `utilities_my_team` S2C MessageMyTeamGuiResponse (disc=3)."""
    reader = SuReader(data)
    if reader.remaining() < 1 or reader.read_ubyte() != DISC_MY_TEAM_GUI_RESP:
        return None
    title, _ = reader.read_text_component()

    def _read_action() -> dict[str, Any]:
        act_id = reader.read_resource_location()
        act_title, _ = reader.read_text_component()
        requires_confirm = reader.read_bool()
        _icon = reader.read_json()  # discard icon payload to save memory
        enabled = reader.read_bool()
        order = reader.read_varint()
        return {
            "id": act_id,
            "title": act_title or act_id,
            "requires_confirm": requires_confirm,
            "enabled": enabled,
            "order": order,
        }

    actions = reader.read_collection(_read_action)
    return {
        "has_team": True,
        "title": title,
        "actions": actions,
        "can_read_members": any(a["id"] == "serverutilities:members" and a["enabled"] for a in actions),
    }


def parse_select_team_gui(data: bytes) -> dict[str, Any] | None:
    """Decode `utilities_my_team` S2C MessageSelectTeamGui (disc=1) when player is not in a team."""
    reader = SuReader(data)
    if reader.remaining() < 1 or reader.read_ubyte() != DISC_MY_TEAM_SELECT_GUI:
        return None

    def _read_public_team() -> dict[str, Any]:
        tid = reader.read_string(256)
        display_name, _ = reader.read_text_component()
        desc = reader.read_string(512)
        color_idx = reader.read_varint()
        color_name, color_hex = (
            ENUM_TEAM_COLORS[color_idx] if 0 <= color_idx < len(ENUM_TEAM_COLORS) else ("gray", "#c0c0c0")
        )
        _icon = reader.read_json()
        type_idx = reader.read_ubyte()
        team_type = PUBLIC_TEAM_TYPES[type_idx] if 0 <= type_idx < len(PUBLIC_TEAM_TYPES) else "needs_invite"
        return {
            "id": tid,
            "name": display_name or tid,
            "description": desc,
            "color": color_name,
            "color_hex": color_hex,
            "type": team_type,
        }

    public_teams = reader.read_collection(_read_public_team)
    can_create = reader.read_bool()
    return {
        "has_team": False,
        "title": "",
        "can_create": can_create,
        "public_teams": public_teams[:100],
        "public_team_count": len(public_teams),
    }


def parse_my_team_player_list(data: bytes) -> dict[str, Any] | None:
    """Decode `utilities_my_team` S2C MessageMyTeamPlayerList (disc=5)."""
    reader = SuReader(data)
    if reader.remaining() < 1 or reader.read_ubyte() != DISC_MY_TEAM_PLAYER_LIST_RESP:
        return None
    list_id = reader.read_resource_location()

    def _read_member() -> dict[str, Any]:
        uid = reader.read_uuid()
        name = reader.read_string(128)
        status_idx = reader.read_varint()
        status = ENUM_TEAM_STATUSES[status_idx] if 0 <= status_idx < len(ENUM_TEAM_STATUSES) else "none"
        requesting_invite = reader.read_bool()
        return {
            "uuid": uid,
            "name": name,
            "status": status,
            "requesting_invite": requesting_invite,
        }

    entries = reader.read_collection(_read_member)
    return {"id": list_id, "entries": entries}


def build_claimed_chunks_request(start_x: int, start_z: int) -> bytes:
    """Encode `utilities_claim` C2S MessageClaimedChunksRequest (disc=1)."""
    writer = SuWriter()
    writer.write_ubyte(DISC_CLAIMS_REQUEST)
    writer.write_varint(int(start_x))
    writer.write_varint(int(start_z))
    return writer.to_bytes()


def parse_claimed_chunks_update(data: bytes) -> dict[str, Any] | None:
    """Decode `utilities_claim` S2C MessageClaimedChunksUpdate (disc=2)."""
    reader = SuReader(data)
    if reader.remaining() < 1 or reader.read_ubyte() != DISC_CLAIMS_UPDATE:
        return None
    start_x = reader.read_varint()
    start_z = reader.read_varint()
    claimed_chunks = reader.read_varint()
    loaded_chunks = reader.read_varint()
    max_claimed_chunks = reader.read_varint()
    max_loaded_chunks = reader.read_varint()

    teams_out: list[dict[str, Any]] = []
    cells_out: list[dict[str, Any]] = []

    def _read_team() -> None:
        uid = reader.read_short()
        name, _ = reader.read_text_component()
        color_idx = reader.read_varint()
        color_name, color_hex = (
            ENUM_TEAM_COLORS[color_idx] if 0 <= color_idx < len(ENUM_TEAM_COLORS) else ("gray", "#c0c0c0")
        )
        is_ally = reader.read_bool()
        is_member = reader.read_bool()
        chunk_pos_map = reader.read_map(reader.read_chunk_dim_pos, reader.read_int)
        chunks_map = reader.read_map(reader.read_int, reader.read_int)

        seen_grid: set[tuple[int, int]] = set()
        for idx, flags in chunks_map.items():
            if 0 <= idx < 225:
                rx = idx % 15
                rz = idx // 15
                seen_grid.add((rx, rz))
                cells_out.append({
                    "rel_x": rx,
                    "rel_z": rz,
                    "chunk_x": start_x + rx,
                    "chunk_z": start_z + rz,
                    "team_uid": uid,
                    "loaded": bool(flags & 1),
                })
        # Also include any chunkPos entries falling inside the 15x15 window if chunks_map omitted them.
        for (cx, cz, _dim), flags in chunk_pos_map.items():
            rx = cx - start_x
            rz = cz - start_z
            if 0 <= rx < 15 and 0 <= rz < 15 and (rx, rz) not in seen_grid:
                seen_grid.add((rx, rz))
                cells_out.append({
                    "rel_x": rx,
                    "rel_z": rz,
                    "chunk_x": cx,
                    "chunk_z": cz,
                    "team_uid": uid,
                    "loaded": bool(flags & 1),
                })

        teams_out.append({
            "uid": uid,
            "name": name or f"Team #{uid}",
            "color": color_name,
            "color_hex": color_hex,
            "is_ally": is_ally,
            "is_member": is_member,
        })

    reader.read_collection(_read_team)
    return {
        "start_x": start_x,
        "start_z": start_z,
        "grid_size": 15,
        "claimed_chunks": claimed_chunks,
        "loaded_chunks": loaded_chunks,
        "max_claimed_chunks": max_claimed_chunks,
        "max_loaded_chunks": max_loaded_chunks,
        "teams": teams_out,
        "cells": cells_out,
    }


# ---------------------------------------------------------------------------
# Per-Instance Manager (Low-Memory, Pure Read-Only)
# ---------------------------------------------------------------------------


def _normalize_core_stats(raw_stats: dict[str, int]) -> dict[str, int]:
    """Retain only core summary stats from vanilla 0x37 so memory stays < 2 KiB per instance."""
    return {k: int(v) for k, v in raw_stats.items() if k in _CORE_STAT_KEYS}


def _resolve_waiter(waiter: asyncio.Future[Any] | None, value: Any) -> None:
    if waiter is not None and not waiter.done():
        waiter.set_result(value)


class ServerUtilitiesManager:
    """Manages read-only vanilla statistics + ServerUtilities (FTB) data for a GtnhClient."""

    def __init__(self, client: GtnhClient) -> None:
        self.client = client
        self._seen_su_packet = False

        # Compact permanent stats state (~1 KiB)
        self.play_time_ticks: int | None = None
        self.afk_time_ticks: int | None = None
        self.core_stats: dict[str, int] = {}
        self.stats_synced_at: float | None = None
        self._last_emitted_play_ticks: int | None = None

        # Compact last-known team / chunk quota summary (populated on demand)
        self.team_name: str | None = None
        self.has_team: bool | None = None
        self.claimed_chunks: int | None = None
        self.max_claimed_chunks: int | None = None
        self.loaded_chunks: int | None = None
        self.max_loaded_chunks: int | None = None

        # On-demand query locks & pending waiters (no persistent heavy snapshots kept on idle)
        self._stats_lock = asyncio.Lock()
        self._lb_lock = asyncio.Lock()
        self._team_lock = asyncio.Lock()
        self._claims_lock = asyncio.Lock()

        self._stats_waiter: asyncio.Future[dict[str, Any]] | None = None
        self._lb_list_waiter: asyncio.Future[list[dict[str, str]]] | None = None
        self._lb_waiter: asyncio.Future[dict[str, Any]] | None = None
        self._team_gui_waiter: asyncio.Future[dict[str, Any]] | None = None
        self._team_members_waiter: asyncio.Future[dict[str, Any]] | None = None
        self._claims_waiter: asyncio.Future[dict[str, Any]] | None = None
        self._auto_sync_task: asyncio.Task[None] | None = None

        # Local fallback leaderboard cache if SharedServerData is unavailable
        self._local_lb_list: list[dict[str, str]] = []
        self._local_lb_list_at: float = 0.0
        self._local_lb_cache: dict[str, tuple[float, dict[str, Any]]] = {}

        # Register Forge channels & client lifecycle hooks
        client.register_channel_handler(SU_CHANNEL_GENERAL, self._on_general_packet)
        client.register_channel_handler(SU_CHANNEL_STATS, self._on_stats_packet)
        client.register_channel_handler(SU_CHANNEL_MY_TEAM, self._on_my_team_packet)
        client.register_channel_handler(SU_CHANNEL_CLAIMS, self._on_claims_packet)
        client.register_online_hook(self._on_online)
        client.register_disconnect_hook(self._on_disconnect)

    @property
    def has_server_utilities(self) -> bool:
        if self._seen_su_packet:
            return True
        mods = self.client.known_mod_list()
        for key in mods:
            low = key.lower()
            if low in ("serverutilities", "ftbutilities", "ftbu"):
                return True
        return False

    def reset_server_state(self) -> None:
        """Clear cached server-specific stats/quotas when switching servers."""
        self._seen_su_packet = False
        self.play_time_ticks = None
        self.afk_time_ticks = None
        self.core_stats.clear()
        self.stats_synced_at = None
        self._last_emitted_play_ticks = None
        self.team_name = None
        self.has_team = None
        self.claimed_chunks = None
        self.max_claimed_chunks = None
        self.loaded_chunks = None
        self.max_loaded_chunks = None
        self._local_lb_list.clear()
        self._local_lb_list_at = 0.0
        self._local_lb_cache.clear()

    def _cancel_waiters(self, reason: str = "Disconnected") -> None:
        for attr in (
            "_stats_waiter",
            "_lb_list_waiter",
            "_lb_waiter",
            "_team_gui_waiter",
            "_team_members_waiter",
            "_claims_waiter",
        ):
            waiter = getattr(self, attr)
            setattr(self, attr, None)
            if waiter is not None and not waiter.done():
                waiter.set_exception(ConnectionError(reason))

    def _on_online(self) -> None:
        if self._auto_sync_task is not None and not self._auto_sync_task.done():
            self._auto_sync_task.cancel()
        self._auto_sync_task = asyncio.ensure_future(self._auto_sync_on_join())

    async def _auto_sync_on_join(self) -> None:
        try:
            await asyncio.sleep(_AUTO_STATS_DELAY)
            if self.client._in_play and self.client.in_game_status == "online":
                await self.refresh_stats(timeout=5.0)
        except (asyncio.CancelledError, Exception):
            pass

    def _on_disconnect(self) -> None:
        if self._auto_sync_task is not None and not self._auto_sync_task.done():
            self._auto_sync_task.cancel()
        self._auto_sync_task = None
        self._cancel_waiters("Disconnected from server")

    # ------------------------------------------------------------------
    # Incoming packet handlers
    # ------------------------------------------------------------------

    def on_statistics_packet(self, payload: bytes) -> None:
        """Handle vanilla S2C 0x37 Statistics packet."""
        try:
            raw = parse_statistics(payload)
        except (ValueError, struct.error, IndexError):
            return
        core = _normalize_core_stats(raw)
        del raw  # explicitly drop full stat dict immediately
        if not core and self.stats_synced_at is None:
            self.core_stats = {}
        else:
            self.core_stats.update(core)

        if "stat.playOneMinute" in self.core_stats:
            self.play_time_ticks = max(0, self.core_stats["stat.playOneMinute"])
        if "serverutilities.stat.time_afk" in self.core_stats:
            self.afk_time_ticks = max(0, self.core_stats["serverutilities.stat.time_afk"])
            self._seen_su_packet = True
        elif "ftbutilities.stat.time_afk" in self.core_stats:
            self.afk_time_ticks = max(0, self.core_stats["ftbutilities.stat.time_afk"])
            self._seen_su_packet = True

        self.stats_synced_at = time.time()
        self._last_emitted_play_ticks = self.play_time_ticks
        snap = self.get_stats_snapshot()
        _resolve_waiter(self._stats_waiter, snap)
        self.client.emit_event("ftb_stats", snap)

    def _on_general_packet(self, data: bytes) -> None:
        self._seen_su_packet = True
        try:
            ticks = parse_update_play_time(data)
        except (ValueError, struct.error, IndexError):
            return
        if ticks is None:
            return
        self.play_time_ticks = ticks
        self.core_stats["stat.playOneMinute"] = ticks
        self.stats_synced_at = time.time()
        if (
            self._last_emitted_play_ticks is None
            or abs(ticks - self._last_emitted_play_ticks) >= _MIN_STATS_EMIT_TICK_DELTA
        ):
            self._last_emitted_play_ticks = ticks
            self.client.emit_event("ftb_stats", self.get_stats_snapshot())

    def _on_stats_packet(self, data: bytes) -> None:
        self._seen_su_packet = True
        if not data:
            return
        disc = data[0]
        try:
            if disc == DISC_STATS_LEADERBOARD_LIST_RESP:
                items = parse_leaderboard_list_response(data)
                if items is not None:
                    _resolve_waiter(self._lb_list_waiter, items)
            elif disc == DISC_STATS_LEADERBOARD_RESP:
                board = parse_leaderboard_response(data)
                if board is not None:
                    _resolve_waiter(self._lb_waiter, board)
        except (ValueError, struct.error, IndexError):
            return

    def _on_my_team_packet(self, data: bytes) -> None:
        self._seen_su_packet = True
        if not data:
            return
        disc = data[0]
        try:
            if disc == DISC_MY_TEAM_GUI_RESP:
                parsed = parse_my_team_gui_response(data)
                if parsed is not None:
                    self.has_team = True
                    self.team_name = parsed.get("title") or self.team_name
                    _resolve_waiter(self._team_gui_waiter, parsed)
            elif disc == DISC_MY_TEAM_SELECT_GUI:
                parsed = parse_select_team_gui(data)
                if parsed is not None:
                    self.has_team = False
                    self.team_name = None
                    _resolve_waiter(self._team_gui_waiter, parsed)
            elif disc == DISC_MY_TEAM_PLAYER_LIST_RESP:
                parsed = parse_my_team_player_list(data)
                if parsed is not None:
                    _resolve_waiter(self._team_members_waiter, parsed)
        except (ValueError, struct.error, IndexError):
            return

    def _on_claims_packet(self, data: bytes) -> None:
        self._seen_su_packet = True
        try:
            parsed = parse_claimed_chunks_update(data)
        except (ValueError, struct.error, IndexError):
            return
        if parsed is None:
            return
        self.claimed_chunks = parsed["claimed_chunks"]
        self.loaded_chunks = parsed["loaded_chunks"]
        self.max_claimed_chunks = parsed["max_claimed_chunks"]
        self.max_loaded_chunks = parsed["max_loaded_chunks"]
        for t in parsed.get("teams") or ():
            if t.get("is_member") and t.get("name"):
                self.team_name = t["name"]
                self.has_team = True
                break
        _resolve_waiter(self._claims_waiter, parsed)
        self.client.emit_event("ftb_stats", self.get_stats_snapshot())

    # ------------------------------------------------------------------
    # Snapshots (tiny, safe for status/WS broadcasts)
    # ------------------------------------------------------------------

    def get_stats_snapshot(self) -> dict[str, Any]:
        play_ticks = self.play_time_ticks
        afk_ticks = self.afk_time_ticks
        play_sec = int(play_ticks // 20) if play_ticks is not None else None
        afk_sec = int(afk_ticks // 20) if afk_ticks is not None else None
        active_ticks: int | None = None
        active_sec: int | None = None
        afk_percent: float | None = None
        if play_ticks is not None and afk_ticks is not None:
            active_ticks = max(0, play_ticks - afk_ticks)
            active_sec = int(active_ticks // 20)
            afk_percent = round(min(100.0, (afk_ticks * 100.0) / max(1, play_ticks)), 1)
        elif play_ticks is not None:
            active_ticks = play_ticks
            active_sec = play_sec
            afk_percent = 0.0

        walk_cm = self.core_stats.get("stat.walkOneCm", 0)
        sprint_cm = self.core_stats.get("stat.sprintOneCm", 0)
        fly_cm = self.core_stats.get("stat.flyOneCm", 0)
        return {
            "synced": self.stats_synced_at is not None,
            "synced_at": self.stats_synced_at,
            "server_utilities_detected": self.has_server_utilities,
            "play_time_ticks": play_ticks,
            "play_time_seconds": play_sec,
            "afk_time_ticks": afk_ticks,
            "afk_time_seconds": afk_sec,
            "active_time_ticks": active_ticks,
            "active_time_seconds": active_sec,
            "afk_percent": afk_percent,
            "deaths": self.core_stats.get("stat.deaths"),
            "mob_kills": self.core_stats.get("stat.mobKills"),
            "player_kills": self.core_stats.get("stat.playerKills"),
            "jumps": self.core_stats.get("stat.jump"),
            "sessions": self.core_stats.get("stat.leaveGame"),
            "damage_dealt": self.core_stats.get("stat.damageDealt"),
            "damage_taken": self.core_stats.get("stat.damageTaken"),
            "distance_blocks": {
                "walk": walk_cm // 100 if "stat.walkOneCm" in self.core_stats else None,
                "sprint": sprint_cm // 100 if "stat.sprintOneCm" in self.core_stats else None,
                "fly": fly_cm // 100 if "stat.flyOneCm" in self.core_stats else None,
            },
            "team_name": self.team_name,
            "has_team": self.has_team,
            "claimed_chunks": self.claimed_chunks,
            "max_claimed_chunks": self.max_claimed_chunks,
            "loaded_chunks": self.loaded_chunks,
            "max_loaded_chunks": self.max_loaded_chunks,
        }

    def get_compact_summary(self) -> dict[str, Any]:
        """Minimal dict embedded in `get_status()` for sidebar / telemetry / fleet digest."""
        snap = self.get_stats_snapshot()
        return {
            "synced": snap["synced"],
            "su": snap["server_utilities_detected"],
            "play_time_seconds": snap["play_time_seconds"],
            "afk_time_seconds": snap["afk_time_seconds"],
            "active_time_seconds": snap["active_time_seconds"],
            "afk_percent": snap["afk_percent"],
            "team_name": snap["team_name"],
            "claimed_chunks": snap["claimed_chunks"],
            "max_claimed_chunks": snap["max_claimed_chunks"],
            "loaded_chunks": snap["loaded_chunks"],
            "max_loaded_chunks": snap["max_loaded_chunks"],
        }

    # ------------------------------------------------------------------
    # SharedServerData leaderboard cache helpers (TTL = 5 min)
    # ------------------------------------------------------------------

    def _lb_store(self) -> tuple[list[dict[str, str]], float, dict[str, tuple[float, dict[str, Any]]]]:
        store = self.client.shared_store
        if store is not None:
            su_cache = store.get_su_cache(self.client.server_host, self.client.server_port)
            return su_cache.leaderboards_list, su_cache.leaderboards_list_at, su_cache.leaderboards_cache
        shared = self.client._shared_data
        if shared is not None:
            return shared.su_leaderboards_list, shared.su_leaderboards_list_at, shared.su_leaderboards_cache
        return self._local_lb_list, self._local_lb_list_at, self._local_lb_cache

    def _set_lb_list_cache(self, items: list[dict[str, str]]) -> None:
        now = time.monotonic()
        store = self.client.shared_store
        if store is not None:
            su_cache = store.get_su_cache(self.client.server_host, self.client.server_port)
            su_cache.leaderboards_list[:] = items
            su_cache.leaderboards_list_at = now
            return
        shared = self.client._shared_data
        if shared is not None:
            shared.su_leaderboards_list[:] = items
            shared.su_leaderboards_list_at = now
        else:
            self._local_lb_list = list(items)
            self._local_lb_list_at = now

    def _set_lb_board_cache(self, lb_id: str, board: dict[str, Any]) -> None:
        now = time.monotonic()
        _, _, cache = self._lb_store()
        # Evict expired entries first, then oldest if exceeding cap.
        expired = [k for k, (ts, _) in cache.items() if now - ts > _LEADERBOARD_CACHE_TTL]
        for k in expired:
            cache.pop(k, None)
        while len(cache) >= _MAX_CACHED_LEADERBOARDS:
            oldest_key = min(cache.items(), key=lambda item: item[1][0])[0]
            cache.pop(oldest_key, None)
        cache[lb_id] = (now, board)

    # ------------------------------------------------------------------
    # On-demand read-only async queries
    # ------------------------------------------------------------------

    def _require_online(self) -> str | None:
        if not self.client._in_play or self.client.in_game_status != "online":
            return "Instance must be online to query FTB / ServerUtilities data"
        return None

    async def refresh_stats(self, *, timeout: float = 5.0) -> dict[str, Any]:
        if (err := self._require_online()) is not None:
            return {"ok": False, "error": err, **self.get_stats_snapshot()}
        async with self._stats_lock:
            if (err := self._require_online()) is not None:
                return {"ok": False, "error": err, **self.get_stats_snapshot()}
            loop = asyncio.get_running_loop()
            waiter: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._stats_waiter = waiter
            try:
                await self.client.send_packet(
                    PLAY_C2S_CLIENT_STATUS,
                    build_client_status(CLIENT_STATUS_REQUEST_STATS),
                )
                snap = await asyncio.wait_for(waiter, timeout=max(0.5, min(15.0, float(timeout))))
                return {"ok": True, **snap}
            except asyncio.TimeoutError:
                return {"ok": False, "error": "Timed out waiting for statistics response", **self.get_stats_snapshot()}
            except (ConnectionError, OSError, RuntimeError) as exc:
                return {"ok": False, "error": str(exc), **self.get_stats_snapshot()}
            finally:
                if self._stats_waiter is waiter:
                    self._stats_waiter = None

    async def fetch_leaderboard_list(self, *, force: bool = False, timeout: float = 6.0) -> dict[str, Any]:
        cached_list, cached_at, _ = self._lb_store()
        now = time.monotonic()
        if not force and cached_list and (now - cached_at) < _LEADERBOARD_CACHE_TTL:
            return {
                "ok": True,
                "available": True,
                "cached": True,
                "leaderboards": list(cached_list),
            }
        if (err := self._require_online()) is not None:
            return {"ok": False, "available": self.has_server_utilities, "error": err, "leaderboards": list(cached_list)}
        if not self.client.forge:
            return {
                "ok": False,
                "available": False,
                "error": "ServerUtilities leaderboards require a Forge / GTNH server",
                "leaderboards": [],
            }
        async with self._lb_lock:
            cached_list, cached_at, _ = self._lb_store()
            if not force and cached_list and (time.monotonic() - cached_at) < _LEADERBOARD_CACHE_TTL:
                return {"ok": True, "available": True, "cached": True, "leaderboards": list(cached_list)}
            loop = asyncio.get_running_loop()
            waiter: asyncio.Future[list[dict[str, str]]] = loop.create_future()
            self._lb_list_waiter = waiter
            try:
                await self.client.send_custom_payload(SU_CHANNEL_STATS, build_leaderboard_list_request())
                items = await asyncio.wait_for(waiter, timeout=max(0.5, min(15.0, float(timeout))))
                self._set_lb_list_cache(items)
                return {"ok": True, "available": True, "cached": False, "leaderboards": items}
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "available": self.has_server_utilities,
                    "error": "Server did not respond to ServerUtilities leaderboard list (mod may be disabled or restricted)",
                    "leaderboards": list(cached_list),
                }
            except (ConnectionError, OSError, RuntimeError) as exc:
                return {"ok": False, "available": self.has_server_utilities, "error": str(exc), "leaderboards": []}
            finally:
                if self._lb_list_waiter is waiter:
                    self._lb_list_waiter = None

    async def fetch_leaderboard(
        self, lb_id: str, *, force: bool = False, timeout: float = 6.0,
    ) -> dict[str, Any]:
        clean_id = str(lb_id or "").strip()
        if not clean_id or not _RESOURCE_LOC_RE.fullmatch(clean_id):
            return {"ok": False, "error": "Invalid leaderboard id"}
        _, _, cache = self._lb_store()
        now = time.monotonic()
        cached_entry = cache.get(clean_id)
        if not force and cached_entry is not None and (now - cached_entry[0]) < _LEADERBOARD_CACHE_TTL:
            return {"ok": True, "available": True, "cached": True, "id": clean_id, **cached_entry[1]}
        if (err := self._require_online()) is not None:
            return {"ok": False, "available": self.has_server_utilities, "id": clean_id, "error": err}
        if not self.client.forge:
            return {"ok": False, "available": False, "id": clean_id, "error": "Forge required for leaderboards"}
        async with self._lb_lock:
            _, _, cache = self._lb_store()
            cached_entry = cache.get(clean_id)
            if not force and cached_entry is not None and (time.monotonic() - cached_entry[0]) < _LEADERBOARD_CACHE_TTL:
                return {"ok": True, "available": True, "cached": True, "id": clean_id, **cached_entry[1]}
            loop = asyncio.get_running_loop()
            waiter: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._lb_waiter = waiter
            try:
                await self.client.send_custom_payload(SU_CHANNEL_STATS, build_leaderboard_request(clean_id))
                board = await asyncio.wait_for(waiter, timeout=max(0.5, min(15.0, float(timeout))))
                board["fetched_at"] = time.time()
                self._set_lb_board_cache(clean_id, board)
                return {"ok": True, "available": True, "cached": False, "id": clean_id, **board}
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "available": self.has_server_utilities,
                    "id": clean_id,
                    "error": "Timed out waiting for leaderboard data (missing permission or unknown board)",
                }
            except (ConnectionError, OSError, RuntimeError, ValueError) as exc:
                return {"ok": False, "available": self.has_server_utilities, "id": clean_id, "error": str(exc)}
            finally:
                if self._lb_waiter is waiter:
                    self._lb_waiter = None

    async def fetch_team(self, *, include_members: bool = True, timeout: float = 6.0) -> dict[str, Any]:
        if (err := self._require_online()) is not None:
            return {"ok": False, "available": self.has_server_utilities, "error": err}
        if not self.client.forge:
            return {"ok": False, "available": False, "error": "Forge required for ServerUtilities team data"}
        async with self._team_lock:
            loop = asyncio.get_running_loop()
            gui_waiter: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._team_gui_waiter = gui_waiter
            try:
                await self.client.send_custom_payload(SU_CHANNEL_MY_TEAM, build_my_team_gui_request())
                gui = await asyncio.wait_for(gui_waiter, timeout=max(0.5, min(15.0, float(timeout))))
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "available": self.has_server_utilities,
                    "error": "Timed out waiting for ServerUtilities team response",
                }
            except (ConnectionError, OSError, RuntimeError) as exc:
                return {"ok": False, "available": self.has_server_utilities, "error": str(exc)}
            finally:
                if self._team_gui_waiter is gui_waiter:
                    self._team_gui_waiter = None

            result: dict[str, Any] = {
                "ok": True,
                "available": True,
                "fetched_at": time.time(),
                "members": [],
                "members_available": False,
                **gui,
            }
            if include_members and gui.get("has_team") and gui.get("can_read_members"):
                mem_waiter: asyncio.Future[dict[str, Any]] = loop.create_future()
                self._team_members_waiter = mem_waiter
                try:
                    await self.client.send_custom_payload(
                        SU_CHANNEL_MY_TEAM,
                        build_my_team_action_request("serverutilities:members"),
                    )
                    plist = await asyncio.wait_for(mem_waiter, timeout=max(0.5, min(8.0, float(timeout))))
                    entries = plist.get("entries") or []
                    # Keep actual team members, moderators, owner, allies, and invited (skip unrelated 'none').
                    relevant = [e for e in entries if e.get("status") != "none" or e.get("requesting_invite")]
                    rank_order = {"owner": 0, "mod": 1, "member": 2, "ally": 3, "invited": 4, "enemy": 5, "none": 6}
                    relevant.sort(key=lambda e: (rank_order.get(e.get("status", "none"), 9), e.get("name", "").casefold()))
                    result["members"] = relevant
                    result["members_available"] = True
                except (asyncio.TimeoutError, ConnectionError, OSError, RuntimeError):
                    pass
                finally:
                    if self._team_members_waiter is mem_waiter:
                        self._team_members_waiter = None
            return result

    async def fetch_claimed_chunks(
        self,
        *,
        start_x: int | None = None,
        start_z: int | None = None,
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        if (err := self._require_online()) is not None:
            return {"ok": False, "available": self.has_server_utilities, "error": err}
        if not self.client.forge:
            return {"ok": False, "available": False, "error": "Forge required for claimed chunks"}
        px, _py, pz = self.client.position
        player_cx = math.floor(px) >> 4
        player_cz = math.floor(pz) >> 4
        sx = (player_cx - 7) if start_x is None else int(start_x)
        sz = (player_cz - 7) if start_z is None else int(start_z)
        async with self._claims_lock:
            loop = asyncio.get_running_loop()
            waiter: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._claims_waiter = waiter
            try:
                await self.client.send_custom_payload(
                    SU_CHANNEL_CLAIMS,
                    build_claimed_chunks_request(sx, sz),
                )
                snap = await asyncio.wait_for(waiter, timeout=max(0.5, min(15.0, float(timeout))))
                return {
                    "ok": True,
                    "available": True,
                    "fetched_at": time.time(),
                    "dimension": int(self.client.dimension),
                    "player_chunk_x": player_cx,
                    "player_chunk_z": player_cz,
                    **snap,
                }
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "available": self.has_server_utilities,
                    "error": "Timed out waiting for claimed chunks snapshot (claims may be disabled)",
                }
            except (ConnectionError, OSError, RuntimeError) as exc:
                return {"ok": False, "available": self.has_server_utilities, "error": str(exc)}
            finally:
                if self._claims_waiter is waiter:
                    self._claims_waiter = None
