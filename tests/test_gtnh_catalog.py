"""Unit tests for GTNH offline catalog builder and runtime ItemCatalog reader."""

from __future__ import annotations

import gzip
import io
import json
import sqlite3
import tarfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest

from mcc_web.gtnh.catalog import ItemCatalog
from scripts.build_gtnh_catalog import build_catalog


def _write_jsonl_gz(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _write_icons_tar(path: Path, pngs: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:") as tf:
        for name, data in pngs.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def test_build_catalog_and_runtime_lookup(tmp_path: Path):
    items_path = tmp_path / "items.jsonl.gz"
    zh_path = tmp_path / "zh_CN.jsonl.gz"
    en_path = tmp_path / "en_US.jsonl.gz"
    tar_path = tmp_path / "icons.tar"
    db_path = tmp_path / "gtnh_catalog.db"

    _write_jsonl_gz(
        items_path,
        [
            {
                "key": "minecraft:stone@0",
                "registry": "minecraft:stone",
                "meta": 0,
                "nbt": None,
                "modId": "minecraft",
                "stackLimit": 64,
                "durability": 0,
                "iconKey": "i_stone001",
            },
            {
                "key": "gregtech:gt.metaitem.01@1001",
                "registry": "gregtech:gt.metaitem.01",
                "meta": 1001,
                "nbt": None,
                "modId": "gregtech",
                "stackLimit": 64,
                "durability": 0,
                "iconKey": "i_gt_ingot",
            },
            {
                "key": "minecraft:diamond_pickaxe@0",
                "registry": "minecraft:diamond_pickaxe",
                "meta": 0,
                "nbt": None,
                "modId": "minecraft",
                "stackLimit": 1,
                "durability": 1561,
                "iconKey": "i_pick001",
            },
        ],
    )
    _write_jsonl_gz(
        zh_path,
        [
            {"kind": "item", "key": "minecraft:stone@0", "name": "\u00a7f石头", "tooltip": ["\u00a7f石头"]},
            {
                "kind": "item",
                "key": "gregtech:gt.metaitem.01@1001",
                "name": "铜锭",
                "tooltip": ["铜锭", "Cu"],
            },
            {
                "kind": "item",
                "key": "minecraft:diamond_pickaxe@0",
                "name": "钻石镐",
                "tooltip": ["钻石镐"],
            },
        ],
    )
    _write_jsonl_gz(
        en_path,
        [
            {"kind": "item", "key": "minecraft:stone@0", "name": "Stone", "tooltip": ["Stone"]},
            {"kind": "item", "key": "gregtech:gt.metaitem.01@1001", "name": "Copper Ingot", "tooltip": ["Copper Ingot"]},
        ],
    )

    fake_png = b"\x89PNG\r\n\x1a\nFAKE_STONE_PNG_DATA"
    _write_icons_tar(tar_path, {"i_stone001.png": fake_png})

    summary = build_catalog(
        items_path,
        db_path,
        zh_locale_path=zh_path,
        en_locale_path=en_path,
        icons_tar_path=tar_path,
    )
    assert summary["items"] == 3
    assert summary["zh_matched"] == 3
    assert summary["icons_indexed"] == 1
    assert db_path.exists()

    catalog = ItemCatalog(db_path=db_path, icons_tar_path=tar_path)
    try:
        stats = catalog.stats()
        assert stats["available"] is True
        assert stats["item_count"] == 3
        assert stats["icons_available"] is True
        assert stats["icon_count"] == 1

        copper = catalog.lookup("gregtech:gt.metaitem.01", 1001)
        assert copper is not None
        assert copper.name_zh == "铜锭"
        assert copper.name_en == "Copper Ingot"
        assert copper.mod_id == "gregtech"
        assert copper.tooltip_zh == ["铜锭", "Cu"]

        copper_disp = catalog.resolve_display("gregtech:gt.metaitem.01", 1001)
        assert copper_disp["name_zh"] == "铜锭"
        assert copper_disp["name_en"] == "Copper Ingot"

        # Damaged tool (meta=42) should fall back to meta=0 entry
        pick = catalog.resolve_display("minecraft:diamond_pickaxe", 42)
        assert pick["name"] == "钻石镐"
        assert pick["durability"] == 1561

        # Custom NBT name & lore take priority
        custom = catalog.resolve_display(
            "minecraft:stone",
            0,
            nbt={"display": {"Name": "\u00a7b定制石头", "Lore": ["\u00a77来自任务奖励"]}},
        )
        assert custom["name"] == "定制石头"
        assert "来自任务奖励" in custom["tooltip"]
        assert custom["has_icon"] is True

        # Icon binary fetch & traversal rejection
        assert catalog.get_icon_png("i_stone001") == fake_png
        assert catalog.get_icon_png("../etc/passwd") is None
        assert catalog.get_icon_png("i_missing") is None
    finally:
        catalog.close()


def test_catalog_graceful_degradation_when_missing(tmp_path: Path):
    catalog = ItemCatalog(db_path=tmp_path / "nonexistent.db", icons_tar_path=tmp_path / "none.tar")
    try:
        assert catalog.stats()["available"] is False
        assert catalog.lookup("minecraft:stone", 0) is None
        disp = catalog.resolve_display("dreamcraft:CoinSmith", 0)
        assert disp["name"] == "dreamcraft:CoinSmith"
        assert disp["mod_id"] == "dreamcraft"
        assert disp["has_icon"] is False
        assert catalog.get_icon_png("i_stone001") is None
    finally:
        catalog.close()


def test_catalog_caps_the_sqlite_page_cache_and_evicts_least_recent_lookups(tmp_path):
    registry = "minecraft:stone"
    items = tmp_path / "items.jsonl.gz"
    db = tmp_path / "catalog.db"
    _write_jsonl_gz(items, [
        {"key": f"{registry}@{i}", "registry": registry, "meta": i, "modId": "minecraft"}
        for i in range(2)
    ])
    build_catalog(items, db)
    catalog = ItemCatalog(db)
    try:
        conn = catalog._conn
        assert conn is not None
        assert conn.execute("PRAGMA cache_size").fetchone()[0] == -1024
        assert conn.execute("PRAGMA mmap_size").fetchone()[0] == 0
        assert conn.execute("PRAGMA temp_store").fetchone()[0] == 2

        stone = catalog.lookup(registry, 0)
        variant = catalog.lookup(registry, 1)
        assert stone.registry is variant.registry
        assert stone.mod_id is variant.mod_id
        assert not hasattr(stone, "__dict__")
        for i in range(2, 512):
            assert catalog.lookup(registry, i) == stone
        assert catalog.lookup(registry, 0) is stone
        assert catalog.lookup("minecraft:missing") is None
        assert len(catalog._cache) == 512
        assert catalog.lookup(registry, 0) is stone
        reloaded = catalog.lookup(registry, 1)
        assert reloaded == variant and reloaded is not variant
    finally:
        catalog.close()


@pytest.mark.parametrize("fail_on_catalog_count", [False, True])
def test_catalog_closes_connection_when_initialization_query_fails(tmp_path, monkeypatch, fail_on_catalog_count):
    db = tmp_path / "catalog.db"
    db.touch()
    connection = Mock(spec=sqlite3.Connection)
    table_list = Mock()
    table_list.fetchall.return_value = [("items",)]
    error = sqlite3.DatabaseError("cannot read catalog")
    def execute(sql):
        if sql.startswith("PRAGMA "):
            return Mock()
        if fail_on_catalog_count and "sqlite_master" in sql:
            return table_list
        raise error

    connection.execute.side_effect = execute
    monkeypatch.setattr(sqlite3, "connect", Mock(return_value=connection))

    catalog = ItemCatalog(db)

    connection.close.assert_called_once()
    assert catalog.stats()["available"] is False
    assert catalog.lookup("minecraft:stone") is None


@pytest.mark.parametrize(("method", "key"), [("lookup", "minecraft:stone"), ("get_icon_png", "i_stone")])
def test_catalog_lookup_handles_close_before_lock_acquisition(tmp_path, monkeypatch, method, key):
    db = tmp_path / "catalog.db"
    icons = tmp_path / "icons.tar"
    db.touch()
    icons.touch()
    connection = Mock(spec=sqlite3.Connection)
    connection.execute.return_value.fetchall.return_value = [("items",), ("icon_offsets",)]
    connection.execute.return_value.fetchone.return_value = (1,)
    monkeypatch.setattr(sqlite3, "connect", Mock(return_value=connection))
    catalog = ItemCatalog(db, icons)
    real_lock = catalog._lock
    connection.execute.reset_mock()

    @contextmanager
    def close_before_acquiring():
        catalog._lock = real_lock
        catalog.close()
        with real_lock:
            yield

    monkeypatch.setattr(catalog, "_lock", close_before_acquiring())

    assert getattr(catalog, method)(key) is None
    connection.execute.assert_not_called()
