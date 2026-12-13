"""Survival telemetry, TPS sliding-window estimator, Tab list, nearby player radar, and death log."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
import math
import re
import sys
import time
from typing import Any

_MAX_ONLINE_PLAYERS = 256
_MAX_DEATH_HISTORY = 20
_MAX_NEARBY_PLAYERS = 64
_NEARBY_ALERT_COOLDOWN = 60.0
_MAX_NEARBY_ALERT_CACHE = 256
_TPS_WINDOW_SIZE = 15
_TELEMETRY_EMIT_INTERVAL = 1.0
_MC_STRIP_RE = re.compile(r"\u00a7.")

MOON_PHASES: tuple[tuple[str, str], ...] = (
    ("full_moon", "🌕"),
    ("waning_gibbous", "🌖"),
    ("last_quarter", "🌗"),
    ("waning_crescent", "🌘"),
    ("new_moon", "🌑"),
    ("waxing_crescent", "🌒"),
    ("first_quarter", "🌓"),
    ("waxing_gibbous", "🌔"),
)


def compute_astronomy(
    time_of_day: int | None,
    estimated_tps: float | None,
    *,
    daylight_frozen: bool = False,
) -> dict[str, Any] | None:
    """Compute zero-packet MC 1.7.10 / GTNH astronomy metrics from 0x03 Time Update."""
    if time_of_day is None:
        return None
    raw_tod = int(time_of_day)
    frozen = bool(daylight_frozen or raw_tod < 0)
    abs_tod = abs(raw_tod)
    day_index = abs_tod // 24000
    day = day_index + 1
    day_ticks = abs_tod % 24000
    total_minutes = ((day_ticks + 6000) % 24000) * 1440 // 24000
    clock = f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"
    is_day = day_ticks < 12000

    tps = (
        float(estimated_tps)
        if (estimated_tps is not None and math.isfinite(estimated_tps) and estimated_tps > 0.1)
        else 20.0
    )
    moon_phase = day_index % 8
    moon_phase_key, moon_phase_emoji = MOON_PHASES[moon_phase]
    is_full_moon_night = moon_phase == 0 and day_ticks >= 12000

    cycle = day_index // 8
    if moon_phase == 0:
        full_moon_epoch = cycle
        ticks_to_full_moon = 0 if is_full_moon_night else (12000 - day_ticks)
    else:
        full_moon_epoch = cycle + 1
        ticks_to_full_moon = (cycle + 1) * 192000 + 12000 - abs_tod

    if frozen:
        next_transition: str | None = None
        next_transition_sec: int | None = None
        full_moon_eta_sec: int | None = None
    else:
        next_transition = "sunset" if is_day else "sunrise"
        next_transition_sec = round(((12000 - day_ticks) if is_day else (24000 - day_ticks)) / tps)
        full_moon_eta_sec = 0 if is_full_moon_night else round(ticks_to_full_moon / tps)

    return {
        "day": day,
        "day_ticks": day_ticks,
        "clock": clock,
        "is_day": is_day,
        "daylight_frozen": frozen,
        "next_transition": next_transition,
        "next_transition_sec": next_transition_sec,
        "moon_phase": moon_phase,
        "moon_phase_key": moon_phase_key,
        "moon_phase_emoji": moon_phase_emoji,
        "is_full_moon_night": is_full_moon_night,
        "full_moon_epoch": full_moon_epoch,
        "full_moon_eta_sec": full_moon_eta_sec,
        "tps_used": round(tps, 2),
    }


def _default_monotonic() -> float:
    client_mod = sys.modules.get("mcc_web.gtnh.client")
    clock = getattr(client_mod, "time", time) if client_mod is not None else time
    return float(clock.monotonic())


def _default_wall_time() -> float:
    client_mod = sys.modules.get("mcc_web.gtnh.client")
    clock = getattr(client_mod, "time", time) if client_mod is not None else time
    return float(clock.time())


def empty_telemetry_snapshot() -> dict[str, Any]:
    """Default telemetry snapshot payload when an engine has no active tracker."""
    return {
        "health": None,
        "max_health": 20.0,
        "food": None,
        "saturation": None,
        "xp_level": 0,
        "xp_progress": 0.0,
        "total_xp": 0,
        "is_dead": False,
        "death_count": 0,
        "last_death": None,
        "death_history": [],
        "estimated_tps": None,
        "world_age": None,
        "time_of_day": None,
        "astronomy": None,
        "online_players": {},
        "online_count": 0,
        "self_ping": None,
        "nearby_player_count": 0,
        "nearby_players": [],
        "known_seed": None,
    }


class TelemetryTracker:
    """Encapsulates player survival stats, 0x03 world time/TPS window, Tab list, nearby radar, and deaths."""

    def __init__(
        self,
        *,
        monotonic_fn: Callable[[], float] | None = None,
        time_fn: Callable[[], float] | None = None,
        nearby_alert_cooldown: float = _NEARBY_ALERT_COOLDOWN,
        telemetry_emit_interval: float = _TELEMETRY_EMIT_INTERVAL,
    ) -> None:
        self._monotonic: Callable[[], float] = monotonic_fn or _default_monotonic
        self._wall_time: Callable[[], float] = time_fn or _default_wall_time
        self.health: float | None = None
        self.max_health: float = 20.0
        self.is_dead_flag: bool = False
        self.death_history: deque[dict[str, Any]] = deque(maxlen=_MAX_DEATH_HISTORY)
        self.food: int | None = None
        self.saturation: float | None = None
        self.xp_level: int = 0
        self.xp_progress: float = 0.0
        self.total_xp: int = 0
        self.world_age: int | None = None
        self.time_of_day: int | None = None
        self._prev_world_age: int | None = None
        self._zero_tod_streak: int = 0
        self.daylight_frozen: bool = False
        self.tps_samples: deque[tuple[float, int]] = deque(maxlen=_TPS_WINDOW_SIZE)
        self.estimated_tps: float | None = None
        self.online_players: dict[str, int] = {}
        self.self_ping: int | None = None
        self.nearby_players: dict[int, dict[str, Any]] = {}
        self.nearby_alert_ts: dict[str, float] = {}
        self.nearby_alert_cooldown: float = float(nearby_alert_cooldown)
        self.last_telemetry_emit: float = 0.0
        self.telemetry_emit_interval: float = float(telemetry_emit_interval)

    @property
    def is_dead(self) -> bool:
        return self.is_dead_flag or (self.health is not None and self.health <= 0.0)

    def has_data(self) -> bool:
        return (
            self.health is not None
            or self.food is not None
            or self.saturation is not None
            or self.xp_level != 0
            or self.xp_progress != 0.0
            or self.total_xp != 0
            or self.world_age is not None
            or self.estimated_tps is not None
            or bool(self.online_players)
            or self.self_ping is not None
            or bool(self.nearby_players)
        )

    def reset(self) -> bool:
        """Reset per-connection live telemetry while preserving rolling death_history."""
        had_data = self.has_data()
        self.health = None
        self.max_health = 20.0
        self.is_dead_flag = False
        self.food = None
        self.saturation = None
        self.xp_level = 0
        self.xp_progress = 0.0
        self.total_xp = 0
        self.world_age = None
        self.time_of_day = None
        self._prev_world_age = None
        self._zero_tod_streak = 0
        self.daylight_frozen = False
        self.tps_samples.clear()
        self.estimated_tps = None
        self.online_players.clear()
        self.self_ping = None
        self.nearby_players.clear()
        self.nearby_alert_ts.clear()
        self.last_telemetry_emit = 0.0
        return had_data

    def clear_server_history(self) -> None:
        self.death_history.clear()
        self.nearby_players.clear()
        self.nearby_alert_ts.clear()

    def on_join_game(self) -> None:
        self.nearby_players.clear()

    def on_respawn(self) -> None:
        self.is_dead_flag = False
        self.nearby_players.clear()
        self.tps_samples.clear()
        self.estimated_tps = None
        self._prev_world_age = None
        self._zero_tod_streak = 0
        self.daylight_frozen = False

    def should_emit(self, *, force: bool = False) -> bool:
        now = self._monotonic()
        if (
            force
            or self.last_telemetry_emit == 0.0
            or (now - self.last_telemetry_emit) >= self.telemetry_emit_interval
        ):
            self.last_telemetry_emit = now
            return True
        return False

    def record_death(
        self,
        *,
        dim: int,
        coords: tuple[int, int, int] | None,
        auto_respawn: bool = False,
        waypoints: Any = None,
    ) -> dict[str, Any]:
        dx, dy, dz = coords if coords is not None else (None, None, None)
        entry: dict[str, Any] = {
            "dim": int(dim),
            "x": dx,
            "y": dy,
            "z": dz,
            "timestamp": self._wall_time(),
            "auto_respawn": bool(auto_respawn),
        }
        self.death_history.append(entry)
        if coords is not None and waypoints is not None:
            with suppress(Exception):
                waypoints.add_waypoint(
                    label=f"Death ({dx}, {dy}, {dz})",
                    x=dx,
                    y=dy,
                    z=dz,
                    dim=int(dim),
                    category="death",
                )
        return dict(entry)

    def nearby_players_snapshot(
        self,
        distance_fn: Callable[[float, float, float], float | None] | None = None,
    ) -> list[dict[str, Any]]:
        if not self.nearby_players:
            return []
        rows: list[dict[str, Any]] = []
        for entry in self.nearby_players.values():
            dist = (
                distance_fn(entry["x"], entry["y"], entry["z"])
                if distance_fn is not None
                else entry.get("distance")
            )
            rows.append({**entry, "distance": dist})
        rows.sort(
            key=lambda item: (
                item["distance"] is None,
                item["distance"] if item["distance"] is not None else 0.0,
                item["entity_id"],
            )
        )
        return rows

    def astronomy(self) -> dict[str, Any] | None:
        return compute_astronomy(
            self.time_of_day,
            self.estimated_tps,
            daylight_frozen=self.daylight_frozen,
        )

    def moon_alert_payload(self) -> dict[str, Any] | None:
        astro = self.astronomy()
        if (
            astro is not None
            and not astro["daylight_frozen"]
            and astro["full_moon_eta_sec"] is not None
            and 0 <= astro["full_moon_eta_sec"] <= 3600
        ):
            return astro
        return None

    def summary(self, *, known_seed: str | None = None) -> dict[str, Any]:
        last_death = dict(self.death_history[-1]) if self.death_history else None
        return {
            "health": self.health,
            "max_health": self.max_health,
            "food": self.food,
            "saturation": self.saturation,
            "xp_level": self.xp_level,
            "xp_progress": self.xp_progress,
            "total_xp": self.total_xp,
            "is_dead": self.is_dead,
            "death_count": len(self.death_history),
            "last_death": last_death,
            "estimated_tps": self.estimated_tps,
            "astronomy": self.astronomy(),
            "online_count": len(self.online_players),
            "self_ping": self.self_ping,
            "nearby_player_count": len(self.nearby_players),
            "known_seed": known_seed,
        }

    def snapshot(
        self,
        *,
        known_seed: str | None = None,
        distance_fn: Callable[[float, float, float], float | None] | None = None,
    ) -> dict[str, Any]:
        return {
            **self.summary(known_seed=known_seed),
            "world_age": self.world_age,
            "time_of_day": self.time_of_day,
            "online_players": dict(self.online_players),
            "death_history": [dict(item) for item in reversed(self.death_history)],
            "nearby_players": self.nearby_players_snapshot(distance_fn),
        }

    def on_time_update(self, world_age: int, time_of_day: int) -> float | None:
        """Update 0x03 world_age/time_of_day, daylight-freeze state, and sliding-window TPS."""
        age = int(world_age)
        tod = int(time_of_day)
        if tod < 0:
            self.daylight_frozen = True
            self._zero_tod_streak = 0
        elif tod == 0 and self._prev_world_age is not None and age > self._prev_world_age:
            self._zero_tod_streak += 1
            self.daylight_frozen = self._zero_tod_streak >= 2
        else:
            self._zero_tod_streak = 0
            self.daylight_frozen = False
        self._prev_world_age = age
        self.world_age = age
        self.time_of_day = tod
        now = self._monotonic()
        if self.tps_samples and self.world_age < self.tps_samples[-1][1]:
            self.tps_samples.clear()
            self.estimated_tps = None
        self.tps_samples.append((now, self.world_age))
        if len(self.tps_samples) >= 2:
            oldest_ts, oldest_age = self.tps_samples[0]
            dt = now - oldest_ts
            if dt > 0.0:
                ticks = self.world_age - oldest_age
                self.estimated_tps = round(max(0.0, min(20.0, ticks / dt)), 2)
        else:
            self.estimated_tps = None
        return self.estimated_tps

    def on_update_health(
        self,
        health: float,
        food: int,
        saturation: float,
        *,
        dim: int = 0,
        coords: tuple[int, int, int] | None = None,
        auto_respawn: bool = False,
        waypoints: Any = None,
    ) -> tuple[bool, float | None, dict[str, Any] | None] | None:
        if not math.isfinite(health):
            return None
        prev_health = self.health
        prev_dead = self.is_dead_flag
        self.health = max(0.0, float(health))
        self.food = max(0, min(20, int(food)))
        self.saturation = max(0.0, float(saturation)) if math.isfinite(saturation) else 0.0
        now_dead = self.health <= 0.0
        death_entry: dict[str, Any] | None = None
        if now_dead and not prev_dead:
            self.is_dead_flag = True
            death_entry = self.record_death(
                dim=dim,
                coords=coords,
                auto_respawn=auto_respawn,
                waypoints=waypoints,
            )
        elif not now_dead:
            self.is_dead_flag = False
        hp_changed = (
            prev_health is None
            or abs(self.health - prev_health) > 1e-6
            or self.is_dead_flag != prev_dead
        )
        return hp_changed, prev_health, death_entry

    def on_set_experience(self, progress: float, level: int, total_xp: int) -> None:
        self.xp_progress = max(0.0, min(1.0, float(progress))) if math.isfinite(progress) else 0.0
        self.xp_level = max(0, int(level))
        self.total_xp = max(0, int(total_xp))

    def on_player_list_item(self, name: str, online: bool, ping: int, *, self_player: str) -> bool:
        clean_name = name.strip()
        if not clean_name:
            return False
        ping_val = int(ping)
        plain_name = _MC_STRIP_RE.sub("", clean_name).strip()
        is_self = (
            clean_name == self_player
            or clean_name.casefold() == self_player.casefold()
            or plain_name.casefold() == self_player.casefold()
        )
        if online:
            if clean_name in self.online_players:
                self.online_players[clean_name] = ping_val
            elif len(self.online_players) < _MAX_ONLINE_PLAYERS:
                self.online_players[clean_name] = ping_val
            elif is_self:
                for existing in self.online_players:
                    if existing.casefold() != self_player.casefold():
                        del self.online_players[existing]
                        break
                self.online_players[clean_name] = ping_val
            if is_self:
                self.self_ping = ping_val
        else:
            self.online_players.pop(clean_name, None)
            if is_self:
                self.self_ping = None
        return True

    @staticmethod
    def is_self_entity(
        entity_id: int,
        name: str,
        uuid: str,
        *,
        self_entity_id: int | None,
        self_player: str,
        self_uuid: str,
    ) -> bool:
        if self_entity_id is not None and entity_id == self_entity_id:
            return True
        clean_name = name.strip()
        plain_name = _MC_STRIP_RE.sub("", clean_name).strip()
        self_fold = self_player.casefold()
        if (clean_name and clean_name.casefold() == self_fold) or (
            plain_name and plain_name.casefold() == self_fold
        ):
            return True
        if self_uuid and uuid:
            if uuid.replace("-", "").lower() == self_uuid.replace("-", "").lower():
                return True
        return False

    def on_spawn_player(
        self,
        spawned: Mapping[str, Any],
        *,
        self_entity_id: int | None,
        self_player: str,
        self_uuid: str,
        dim: int,
        distance_fn: Callable[[float, float, float], float | None],
    ) -> tuple[bool, dict[str, Any] | None]:
        entity_id = int(spawned["entity_id"])
        uuid = str(spawned["uuid"]).strip()
        raw_name = str(spawned["name"]).strip()
        clean_name = _MC_STRIP_RE.sub("", raw_name).strip() or raw_name
        if not clean_name and not uuid:
            return False, None
        if self.is_self_entity(
            entity_id,
            raw_name,
            uuid,
            self_entity_id=self_entity_id,
            self_player=self_player,
            self_uuid=self_uuid,
        ):
            return False, None
        x = float(spawned["x"])
        y = float(spawned["y"])
        z = float(spawned["z"])
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return False, None
        was_present = entity_id in self.nearby_players
        if not was_present and len(self.nearby_players) >= _MAX_NEARBY_PLAYERS:
            return False, None
        now_wall = self._wall_time()
        prev = self.nearby_players.get(entity_id)
        first_seen_at = prev["first_seen_at"] if prev is not None else now_wall
        dist = distance_fn(x, y, z)
        self.nearby_players[entity_id] = {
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
        alert_payload: dict[str, Any] | None = None
        if not was_present:
            alert_key = (clean_name or uuid).casefold()
            now_mono = self._monotonic()
            last_alert = self.nearby_alert_ts.get(alert_key)
            if last_alert is None or (now_mono - last_alert) >= self.nearby_alert_cooldown:
                if alert_key not in self.nearby_alert_ts and len(self.nearby_alert_ts) >= _MAX_NEARBY_ALERT_CACHE:
                    oldest_key = min(self.nearby_alert_ts, key=self.nearby_alert_ts.__getitem__)
                    self.nearby_alert_ts.pop(oldest_key, None)
                self.nearby_alert_ts[alert_key] = now_mono
                alert_payload = {
                    "player": clean_name,
                    "uuid": uuid,
                    "dim": int(dim),
                    "x": math.floor(x),
                    "y": math.floor(y),
                    "z": math.floor(z),
                    "distance": dist,
                }
        return True, alert_payload

    def on_destroy_entities(self, entity_ids: Iterable[int]) -> bool:
        removed = False
        for eid in entity_ids:
            if self.nearby_players.pop(eid, None) is not None:
                removed = True
        return removed

    def on_entity_teleport(
        self,
        tp: Mapping[str, Any],
        *,
        distance_fn: Callable[[float, float, float], float | None],
    ) -> bool:
        entry = self.nearby_players.get(int(tp["entity_id"]))
        if entry is None:
            return False
        x = float(tp["x"])
        y = float(tp["y"])
        z = float(tp["z"])
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return False
        entry["x"] = x
        entry["y"] = y
        entry["z"] = z
        entry["distance"] = distance_fn(x, y, z)
        entry["last_seen_at"] = self._wall_time()
        return True


__all__ = [
    "MOON_PHASES",
    "TelemetryTracker",
    "_MAX_DEATH_HISTORY",
    "_MAX_NEARBY_ALERT_CACHE",
    "_MAX_NEARBY_PLAYERS",
    "_MAX_ONLINE_PLAYERS",
    "_NEARBY_ALERT_COOLDOWN",
    "_TELEMETRY_EMIT_INTERVAL",
    "_TPS_WINDOW_SIZE",
    "compute_astronomy",
    "empty_telemetry_snapshot",
]
