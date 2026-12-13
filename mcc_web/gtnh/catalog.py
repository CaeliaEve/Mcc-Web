"""Read-only GTNH item catalog (SQLite) and optional icons.tar byte-range reader."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

_MC_COLOR_RE = re.compile(r"\u00a7.")
_ICON_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_MAX_ICON_BYTES = 2 * 1024 * 1024
_LOOKUP_CACHE_MAX = 512


def _strip_mc_colors(text: str) -> str:
    return _MC_COLOR_RE.sub("", text)


@dataclass(frozen=True, slots=True)
class CatalogItem:
    item_key: str
    registry: str
    meta: int
    mod_id: str
    name_zh: str
    name_en: str
    tooltip_zh: list[str]
    stack_limit: int
    durability: int
    icon_key: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_key": self.item_key,
            "registry": self.registry,
            "meta": self.meta,
            "mod_id": self.mod_id,
            "name_zh": self.name_zh,
            "name_en": self.name_en,
            "tooltip_zh": list(self.tooltip_zh),
            "stack_limit": self.stack_limit,
            "durability": self.durability,
            "icon_key": self.icon_key,
        }


def _display_name(
    item: CatalogItem | None,
    display: dict[str, Any],
    registry: str | None,
    item_id: int | None,
) -> str:
    raw_name = display.get("Name")
    if isinstance(raw_name, str) and raw_name.strip():
        if custom_name := _strip_mc_colors(raw_name).strip():
            return custom_name
    if item is not None and (name := item.name_zh or item.name_en):
        return name
    return registry or (f"Item #{item_id}" if item_id is not None else "Unknown Item")


def _nbt_display(nbt: dict[str, Any] | None) -> dict[str, Any]:
    display = nbt.get("display") if isinstance(nbt, dict) else None
    return display if isinstance(display, dict) else {}


class ItemCatalog:
    """Low-memory read-only SQLite item metadata + optional icons.tar reader."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        icons_tar_path: str | Path | None = None,
    ) -> None:
        self._db_path = Path(db_path) if db_path else None
        self._icons_tar_path = Path(icons_tar_path) if icons_tar_path else None
        self._lock = threading.Lock()
        self._icon_io_lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._icons_fd: int | None = None
        self._icons_fh: BinaryIO | None = None
        self._cache: OrderedDict[tuple[str, int, str | None], CatalogItem | None] = OrderedDict()
        self._icon_exists_cache: OrderedDict[str, tuple[int, int] | None] = OrderedDict()
        self.available = False
        self.icons_available = False
        self._item_count = 0
        self._icon_count = 0
        self._open()

    def _open(self) -> None:
        if self._db_path is None or not self._db_path.is_file():
            return
        conn = None
        try:
            uri = f"file:{self._db_path.resolve().as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA cache_size = -1024")
            conn.execute("PRAGMA mmap_size = 0")
            conn.execute("PRAGMA temp_store = MEMORY")
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "items" not in tables:
                conn.close()
                return
            item_count = int(conn.execute("SELECT COUNT(*) FROM items").fetchone()[0])
            icon_count = (
                int(conn.execute("SELECT COUNT(*) FROM icon_offsets").fetchone()[0])
                if "icon_offsets" in tables else 0
            )
        except sqlite3.Error:
            if conn is not None:
                with suppress(sqlite3.Error):
                    conn.close()
            return
        self._conn = conn
        self._item_count = item_count
        self._icon_count = icon_count
        self.available = True
        self.icons_available = bool(
            icon_count and self._icons_tar_path is not None and self._icons_tar_path.is_file()
        )
        if self.icons_available:
            self._ensure_icons_handle()

    def _close_icons_handle_locked(self) -> None:
        if self._icons_fd is not None:
            fd = self._icons_fd
            self._icons_fd = None
            with suppress(OSError):
                os.close(fd)
        if self._icons_fh is not None:
            fh = self._icons_fh
            self._icons_fh = None
            with suppress(OSError):
                fh.close()

    def _open_icons_handle_locked(self) -> bool:
        if self._icons_tar_path is None:
            return False
        if hasattr(os, "pread"):
            if self._icons_fd is not None:
                return True
            try:
                self._icons_fd = os.open(os.fspath(self._icons_tar_path), os.O_RDONLY)
                return True
            except OSError:
                self._icons_fd = None
                return False
        if self._icons_fh is not None and not self._icons_fh.closed:
            return True
        try:
            self._icons_fh = self._icons_tar_path.open("rb")
            return True
        except OSError:
            self._icons_fh = None
            return False

    def _ensure_icons_handle(self) -> bool:
        if self._icons_tar_path is None:
            return False
        if hasattr(os, "pread"):
            if self._icons_fd is not None:
                return True
        elif self._icons_fh is not None and not self._icons_fh.closed:
            return True
        with self._icon_io_lock:
            return self._open_icons_handle_locked()

    @staticmethod
    def _pread_exact(fd: int, offset: int, size: int) -> bytes:
        chunks: list[bytes] = []
        remaining = size
        pos = offset
        while remaining > 0:
            chunk = os.pread(fd, remaining, pos)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
            pos += len(chunk)
        return b"".join(chunks)

    def _row_to_item(self, row: sqlite3.Row) -> CatalogItem:
        raw_tip = row["tooltip_zh"]
        tooltip: list[str] = []
        if isinstance(raw_tip, str) and raw_tip:
            try:
                parsed = json.loads(raw_tip)
                if isinstance(parsed, list):
                    tooltip = [_strip_mc_colors(str(line)) for line in parsed if str(line)]
            except ValueError:
                pass
        return CatalogItem(
            item_key=str(row["item_key"]),
            registry=sys.intern(str(row["registry"])),
            meta=int(row["meta"]),
            mod_id=sys.intern(str(row["mod_id"])),
            name_zh=_strip_mc_colors(str(row["name_zh"])),
            name_en=_strip_mc_colors(str(row["name_en"])),
            tooltip_zh=tooltip,
            stack_limit=max(1, int(row["stack_limit"])),
            durability=max(0, int(row["durability"])),
            icon_key=str(row["icon_key"]),
        )

    def lookup(
        self,
        registry: str,
        meta: int = 0,
        *,
        item_key: str | None = None,
    ) -> CatalogItem | None:
        if not self.available or not registry:
            return None
        cache_key = (registry, int(meta), item_key)
        with self._lock:
            conn = self._conn
            if conn is None:
                return None
            if cache_key in self._cache:
                self._cache.move_to_end(cache_key)
                return self._cache[cache_key]

            row: sqlite3.Row | None = None
            target_key = item_key or f"{registry}@{int(meta)}"
            try:
                row = conn.execute(
                    "SELECT * FROM items WHERE item_key = ? LIMIT 1",
                    (target_key,),
                ).fetchone()
                if row is None:
                    row = conn.execute(
                        "SELECT * FROM items WHERE registry = ? AND meta = ? LIMIT 1",
                        (registry, int(meta)),
                    ).fetchone()
                if row is None and int(meta) != 0:
                    row = conn.execute(
                        "SELECT * FROM items WHERE registry = ? AND meta = 0 LIMIT 1",
                        (registry,),
                    ).fetchone()
                if row is None:
                    row = conn.execute(
                        "SELECT * FROM items WHERE registry = ? ORDER BY meta ASC LIMIT 1",
                        (registry,),
                    ).fetchone()
            except sqlite3.Error:
                return None

            item = self._row_to_item(row) if row is not None else None
            self._cache[cache_key] = item
            if len(self._cache) > _LOOKUP_CACHE_MAX:
                self._cache.popitem(last=False)
            return item

    def _lookup_icon_offset(self, icon_key: str) -> tuple[int, int] | None:
        if not self.icons_available or not icon_key:
            return None
        if ".." in icon_key or not _ICON_KEY_RE.fullmatch(icon_key):
            return None
        with self._lock:
            conn = self._conn
            if conn is None:
                return None
            if icon_key in self._icon_exists_cache:
                self._icon_exists_cache.move_to_end(icon_key)
                return self._icon_exists_cache[icon_key]
            try:
                row = conn.execute(
                    "SELECT tar_offset, tar_size FROM icon_offsets WHERE icon_key = ? LIMIT 1",
                    (icon_key,),
                ).fetchone()
            except sqlite3.Error:
                return None
            val = (int(row["tar_offset"]), int(row["tar_size"])) if row is not None else None
            self._icon_exists_cache[icon_key] = val
            if len(self._icon_exists_cache) > _LOOKUP_CACHE_MAX:
                self._icon_exists_cache.popitem(last=False)
            return val

    def resolve_name_and_stack_limit(
        self,
        registry: str | None,
        meta: int = 0,
        nbt: dict[str, Any] | None = None,
        *,
        item_id: int | None = None,
    ) -> tuple[str, int]:
        """Resolve the fields needed for reward search and slot estimates."""
        item = self.lookup(registry, meta) if registry else None
        return _display_name(item, _nbt_display(nbt), registry, item_id), item.stack_limit if item is not None else 64

    def resolve_display(
        self,
        registry: str | None,
        meta: int = 0,
        nbt: dict[str, Any] | None = None,
        *,
        item_id: int | None = None,
    ) -> dict[str, Any]:
        reg = registry or (f"id:{item_id}" if item_id is not None else "unknown")
        item = self.lookup(registry, meta) if registry else None

        display = _nbt_display(nbt)
        name = _display_name(item, display, registry, item_id)
        raw_name = display.get("Name")
        custom_name = _strip_mc_colors(raw_name).strip() if isinstance(raw_name, str) and raw_name.strip() else ""
        name_zh = custom_name or (item.name_zh if item is not None else "")
        name_en = custom_name or (item.name_en if item is not None else "")
        mod_id = (
            item.mod_id
            if item is not None and item.mod_id
            else (registry.split(":", 1)[0] if registry and ":" in registry else "unknown")
        )
        tooltip: list[str] = []
        raw_lore = display.get("Lore")
        if isinstance(raw_lore, list):
            for line in raw_lore:
                cleaned = _strip_mc_colors(str(line)).strip()
                if cleaned:
                    tooltip.append(cleaned)
        if item is not None:
            for line in item.tooltip_zh:
                if line and line not in tooltip:
                    tooltip.append(line)

        icon_key = item.icon_key if item is not None else ""
        has_icon = bool(icon_key and self._lookup_icon_offset(icon_key) is not None)

        return {
            "registry": reg,
            "meta": int(meta),
            "mod_id": mod_id,
            "name": name,
            "name_en": name_en,
            "name_zh": name_zh,
            "tooltip": tooltip,
            "stack_limit": item.stack_limit if item is not None else 64,
            "durability": item.durability if item is not None else 0,
            "icon_key": icon_key,
            "has_icon": has_icon,
        }

    def get_icon_png(self, icon_key: str) -> bytes | None:
        if not self.icons_available or self._icons_tar_path is None:
            return None
        loc = self._lookup_icon_offset(icon_key)
        if loc is None:
            return None
        offset, size = loc
        if offset < 0 or not (0 < size <= _MAX_ICON_BYTES):
            return None
        if not self._ensure_icons_handle():
            return None
        try:
            if hasattr(os, "pread"):
                fd = self._icons_fd
                if fd is None:
                    return None
                data = self._pread_exact(fd, offset, size)
                return data if len(data) == size else None
            with self._icon_io_lock:
                if (self._icons_fh is None or self._icons_fh.closed) and not self._open_icons_handle_locked():
                    return None
                fh = self._icons_fh
                if fh is None:
                    return None
                fh.seek(offset)
                data = fh.read(size)
            return data if len(data) == size else None
        except OSError:
            with self._icon_io_lock:
                self._close_icons_handle_locked()
            return None

    def stats(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "db_path": str(self._db_path) if self._db_path else None,
            "item_count": self._item_count,
            "icons_available": self.icons_available,
            "icon_count": self._icon_count,
        }

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None
            with self._icon_io_lock:
                self._close_icons_handle_locked()
            self.available = False
            self.icons_available = False
            self._cache.clear()
            self._icon_exists_cache.clear()

    def __del__(self) -> None:
        with suppress(Exception):
            self.close()
