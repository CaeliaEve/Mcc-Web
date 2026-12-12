"""Offline builder converting read-only NeoNEI-Exporter dumps into gtnh_catalog.db."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import tarfile
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_MC_COLOR_RE = re.compile(r"\u00a7.")


def _strip_mc_colors(text: str) -> str:
    return _MC_COLOR_RE.sub("", text)


def _iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj


def _load_locale_map(path: Path | None) -> dict[str, tuple[str, list[str]]]:
    if path is None or not path.is_file():
        return {}
    mapping: dict[str, tuple[str, list[str]]] = {}
    for row in _iter_jsonl(path):
        kind = row.get("kind")
        if kind and kind != "item":
            continue
        key = row.get("key")
        if not isinstance(key, str) or not key:
            continue
        raw_name = row.get("name")
        name = _strip_mc_colors(raw_name).strip() if isinstance(raw_name, str) else ""
        raw_tip = row.get("tooltip")
        tooltip: list[str] = []
        if isinstance(raw_tip, list):
            for entry in raw_tip:
                if isinstance(entry, str):
                    cleaned = _strip_mc_colors(entry)
                    if cleaned:
                        tooltip.append(cleaned)
        mapping[key] = (name, tooltip)
    return mapping


def _discover_dump_files(dumps_dir: Path) -> dict[str, Path | None]:
    """Find newest items.jsonl.gz, zh_CN.jsonl.gz, en_US.jsonl.gz, and icons.tar read-only."""
    if not dumps_dir.is_dir():
        raise FileNotFoundError(f"Dumps directory does not exist: {dumps_dir}")

    def newest(pattern: str) -> Path | None:
        matches = sorted(
            (p for p in dumps_dir.rglob(pattern) if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return matches[0] if matches else None

    items = newest("items.jsonl.gz") or newest("items.jsonl")
    if items is None:
        raise FileNotFoundError(f"No items.jsonl.gz found under {dumps_dir}")
    zh = newest("zh_CN.jsonl.gz") or newest("zh_CN.jsonl")
    en = newest("en_US.jsonl.gz") or newest("en_US.jsonl")
    icons_tar = items.parent / "icons.tar"
    if not icons_tar.is_file():
        icons_tar = newest("icons.tar")
    return {"items": items, "zh": zh, "en": en, "icons_tar": icons_tar}


def build_catalog(
    items_path: str | Path,
    output_db: str | Path,
    *,
    zh_locale_path: str | Path | None = None,
    en_locale_path: str | Path | None = None,
    icons_tar_path: str | Path | None = None,
) -> dict[str, Any]:
    """Build a compact read-only SQLite item catalog from NeoNEI-Exporter dump files."""
    items_file = Path(items_path)
    out_file = Path(output_db)
    zh_file = Path(zh_locale_path) if zh_locale_path else None
    en_file = Path(en_locale_path) if en_locale_path else None
    tar_file = Path(icons_tar_path) if icons_tar_path else None

    if not items_file.is_file():
        raise FileNotFoundError(f"Items dump file not found: {items_file}")

    zh_map = _load_locale_map(zh_file)
    en_map = _load_locale_map(en_file)

    out_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".gtnh_catalog_", suffix=".tmp", dir=str(out_file.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)

    item_count = 0
    zh_matched = 0
    en_matched = 0
    icons_indexed = 0

    try:
        conn = sqlite3.connect(str(tmp_path))
        try:
            conn.execute("PRAGMA synchronous = OFF")
            conn.execute("PRAGMA journal_mode = MEMORY")
            conn.execute("PRAGMA temp_store = MEMORY")
            conn.executescript(
                """
                CREATE TABLE items (
                    item_key TEXT PRIMARY KEY,
                    registry TEXT NOT NULL,
                    meta INTEGER NOT NULL,
                    mod_id TEXT NOT NULL,
                    name_zh TEXT NOT NULL,
                    name_en TEXT NOT NULL,
                    tooltip_zh TEXT NOT NULL,
                    stack_limit INTEGER NOT NULL,
                    durability INTEGER NOT NULL,
                    icon_key TEXT NOT NULL
                );
                CREATE TABLE icon_offsets (
                    icon_key TEXT PRIMARY KEY,
                    tar_offset INTEGER NOT NULL,
                    tar_size INTEGER NOT NULL
                );
                """
            )

            batch: list[tuple[Any, ...]] = []
            for row in _iter_jsonl(items_file):
                item_key = row.get("key")
                registry = row.get("registry")
                if not isinstance(item_key, str) or not item_key or not isinstance(registry, str):
                    continue
                try:
                    meta = int(row.get("meta", 0))
                except (TypeError, ValueError):
                    meta = 0
                mod_id = str(row.get("modId") or (registry.split(":", 1)[0] if ":" in registry else "minecraft"))
                try:
                    stack_limit = max(1, int(row.get("stackLimit", 64)))
                except (TypeError, ValueError):
                    stack_limit = 64
                try:
                    durability = max(0, int(row.get("durability", 0)))
                except (TypeError, ValueError):
                    durability = 0
                icon_key = str(row.get("iconKey") or "")

                zh_entry = zh_map.get(item_key)
                en_entry = en_map.get(item_key)
                name_zh = zh_entry[0] if zh_entry else ""
                tooltip_zh = zh_entry[1] if zh_entry else []
                name_en = en_entry[0] if en_entry else ""
                if name_zh:
                    zh_matched += 1
                if name_en:
                    en_matched += 1
                if not tooltip_zh and en_entry and en_entry[1]:
                    tooltip_zh = en_entry[1]

                batch.append(
                    (
                        item_key,
                        registry,
                        meta,
                        mod_id,
                        name_zh,
                        name_en,
                        json.dumps(tooltip_zh, ensure_ascii=False),
                        stack_limit,
                        durability,
                        icon_key,
                    )
                )
                item_count += 1
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT OR REPLACE INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        batch,
                    )
                    batch.clear()

            if batch:
                conn.executemany(
                    "INSERT OR REPLACE INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    batch,
                )
                batch.clear()

            conn.execute("CREATE INDEX idx_items_reg_meta ON items(registry, meta)")
            conn.execute("CREATE INDEX idx_items_reg ON items(registry)")

            if tar_file is not None and tar_file.is_file():
                icon_batch: list[tuple[str, int, int]] = []
                with tarfile.open(tar_file, "r:") as tf:
                    for member in tf:
                        if not member.isfile() or not member.name.lower().endswith(".png"):
                            continue
                        stem = Path(member.name).stem
                        if not stem or member.size <= 0:
                            continue
                        icon_batch.append((stem, int(member.offset_data), int(member.size)))
                        icons_indexed += 1
                        if len(icon_batch) >= 5000:
                            conn.executemany(
                                "INSERT OR REPLACE INTO icon_offsets VALUES (?, ?, ?)",
                                icon_batch,
                            )
                            icon_batch.clear()
                if icon_batch:
                    conn.executemany(
                        "INSERT OR REPLACE INTO icon_offsets VALUES (?, ?, ?)",
                        icon_batch,
                    )

            conn.commit()
            conn.execute("ANALYZE")
            conn.commit()
        finally:
            conn.close()

        os.replace(tmp_path, out_file)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "items": item_count,
        "zh_matched": zh_matched,
        "en_matched": en_matched,
        "icons_indexed": icons_indexed,
        "output_db": str(out_file),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build gtnh_catalog.db from read-only NeoNEI-Exporter dumps.")
    parser.add_argument("--dumps-dir", type=Path, help="Auto-discover latest files in a NeoNEI dumps/ directory")
    parser.add_argument("--items", type=Path, help="Path to items.jsonl.gz or items.jsonl")
    parser.add_argument("--zh", type=Path, help="Path to zh_CN.jsonl.gz or zh_CN.jsonl")
    parser.add_argument("--en", type=Path, help="Path to en_US.jsonl.gz or en_US.jsonl")
    parser.add_argument("--icons-tar", type=Path, help="Optional path to icons.tar to index byte offsets")
    parser.add_argument("--output", type=Path, required=True, help="Output SQLite DB path (e.g. gtnh_catalog.db)")
    args = parser.parse_args(argv)

    items = args.items
    zh = args.zh
    en = args.en
    icons_tar = args.icons_tar

    if args.dumps_dir:
        discovered = _discover_dump_files(args.dumps_dir)
        items = items or discovered["items"]
        zh = zh or discovered["zh"]
        en = en or discovered["en"]
        icons_tar = icons_tar or discovered["icons_tar"]

    if not items:
        parser.error("Provide --items or --dumps-dir")

    summary = build_catalog(
        items,
        args.output,
        zh_locale_path=zh,
        en_locale_path=en,
        icons_tar_path=icons_tar,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
