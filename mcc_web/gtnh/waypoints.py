"""Per-instance persistent waypoint store and /seed chat receipt extraction."""

from __future__ import annotations

from contextlib import suppress
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import secrets
import tempfile
from typing import Any

VALID_WAYPOINT_CATEGORIES: tuple[str, ...] = ("vein", "machine", "death", "vending", "custom")
MAX_WAYPOINTS = 500
_COORD_MIN = -2147483648
_COORD_MAX = 2147483647
_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1
_SEED_RECEIPT_RE = re.compile(
    r"^(?:seed|世界种子|地图种子|种子)\s*[:：]\s*\[?\s*([+-]?\d{1,20})\s*\]?\.?$",
    re.IGNORECASE,
)


def _validate_int_coord(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    if not _COORD_MIN <= value <= _COORD_MAX:
        raise ValueError(f"{field} must fit in a signed 32-bit integer")
    return value


def extract_seed_from_chat(
    plain_text: str,
    *,
    pattern: re.Pattern[str] = _SEED_RECEIPT_RE,
) -> str | None:
    """Parse a signed 64-bit world seed from a plain `/seed` receipt line."""
    match = pattern.match(plain_text.strip())
    if match is None:
        return None
    try:
        seed_int = int(match.group(1), 10)
    except ValueError:
        return None
    if not _INT64_MIN <= seed_int <= _INT64_MAX:
        return None
    return str(seed_int)


def synced_feet_xyz(
    position: tuple[float, float, float],
    *,
    pos_synced: bool,
    raw_eye_y: float | None,
) -> tuple[float, float, float] | None:
    if not pos_synced:
        return None
    px, py, pz = position
    if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
        return None
    if raw_eye_y is not None and abs(py - raw_eye_y) < 1e-9:
        py = py - 1.62
    return px, py, pz


def synced_feet_block_coords(
    position: tuple[float, float, float],
    *,
    pos_synced: bool,
    raw_eye_y: float | None,
    allow_unsynced_nonzero: bool = False,
) -> tuple[int, int, int] | None:
    px, py, pz = position
    if not pos_synced and (not allow_unsynced_nonzero or (px, py, pz) == (0.0, 0.0, 0.0)):
        return None
    if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
        return None
    feet_y = (
        math.floor(py - 1.62 + 1e-6)
        if (raw_eye_y is not None and abs(py - raw_eye_y) < 1e-9)
        else math.floor(py)
    )
    return math.floor(px), feet_y, math.floor(pz)


def distance_3d(
    origin: tuple[float, float, float] | None,
    x: float,
    y: float,
    z: float,
) -> float | None:
    if origin is None or not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        return None
    sx, sy, sz = origin
    return round(math.sqrt((x - sx) ** 2 + (y - sy) ** 2 + (z - sz) ** 2), 2)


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


__all__ = [
    "MAX_WAYPOINTS",
    "VALID_WAYPOINT_CATEGORIES",
    "WaypointStore",
    "_SEED_RECEIPT_RE",
    "_validate_int_coord",
    "distance_3d",
    "extract_seed_from_chat",
    "synced_feet_block_coords",
    "synced_feet_xyz",
]
