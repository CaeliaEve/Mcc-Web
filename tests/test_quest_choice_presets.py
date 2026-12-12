"""Tests for persisted choice presets and BetterQuesting claim integration."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from mcc_web.gtnh import choice_presets
from mcc_web.gtnh.catalog import ItemCatalog
from mcc_web.gtnh.choice_presets import (
    EXPORT_FORMAT,
    EXPORT_VERSION,
    MAX_ENTRIES_PER_PRESET,
    MAX_PRESETS,
    MAX_RULES,
    VALID_POLICIES,
    ChoicePresetManager,
    entry_key,
    resolve_choice_reward,
)
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.nbt import (
    TAG_Compound,
    NbtByte,
    NbtCompound,
    NbtInt,
    NbtList,
    NbtString,
    read_uuid_pair,
    write_uuid_pair,
)
from mcc_web.gtnh.protocol import ItemStack
from mcc_web.gtnh.quests import QuestManager


def _entry(quest_id="quest", reward_id=0, selection=0, **fields):
    return {"quest_id": quest_id, "reward_id": reward_id, "selection": selection, **fields}


def _preset(*entries, policy="skip", rules=(), name="Tools"):
    return {
        "name": name, "unmatched_policy": policy, "rules": list(rules),
        "entries": {entry_key(row["quest_id"], row["reward_id"]): row for row in entries},
    }


def test_preset_crud_canonicalizes_and_does_not_share_mutable_data(tmp_path):
    path = tmp_path / "data" / "quest_choice_presets.json"
    manager = ChoicePresetManager(path)
    assert manager.list_presets() == []
    assert not path.exists()
    quest_id = UUID("aabbccdd-abcd-4321-abcd-ee0011223344")
    alias = f" {quest_id.hex.upper()} "
    raw = {
        "name": "  My rewards  ", "rules": ["  /coins?/  "],
        "entries": {f"{alias}:3": _entry(alias, 3, 1, registry=" mod:Coin ", name_zh="\u786c\u5e01")},
    }
    created = manager.create_preset(raw)
    preset_id = created["id"]
    key = f"{quest_id}:3"
    expected_entry = {
        "quest_id": str(quest_id), "reward_id": 3, "selection": 1, "registry": "mod:Coin",
        "meta": None, "name_en": "", "name_zh": "\u786c\u5e01", "quest_name": "",
    }
    assert re.fullmatch(r"[0-9a-f]{12}", preset_id)
    assert created == {
        "id": preset_id, "name": "My rewards", "unmatched_policy": "skip", "rules": ["/coins?/"],
        "entries": {key: expected_entry}, "updated_at": created["updated_at"],
    }
    assert datetime.fromisoformat(created["updated_at"]).utcoffset() == timedelta(0)
    assert entry_key(alias, 3) == key
    assert entry_key(" arc:quest ", 0) == "arc:quest:0"
    assert ChoicePresetManager(path).get_preset(preset_id) == created
    [summary] = manager.list_presets()
    assert summary == {**{k: v for k, v in created.items() if k != "entries"}, "entry_count": 1}

    raw["rules"].clear()
    summary["rules"].append("other")
    created["entries"][key]["selection"] = 0
    manager.get_preset(preset_id)["entries"].clear()
    assert manager.get_preset(preset_id)["entries"] == {key: expected_entry}
    assert manager.list_presets()[0]["rules"] == ["/coins?/"]

    updated = manager.update_preset(preset_id, {"name": "Again", "unmatched_policy": "rule", "rules": ["gold"]})
    assert (updated["name"], updated["unmatched_policy"], updated["rules"]) == ("Again", "rule", ["gold"])
    assert updated["entries"] == {key: expected_entry}
    set_result = manager.set_entry(preset_id, alias, 3, {"selection": 2, "meta": 0, "name_en": "Coin"})
    assert set_result["entries"][key] == _entry(
        str(quest_id), 3, 2, registry="", meta=0, name_en="Coin", name_zh="", quest_name="",
    )
    assert manager.delete_entry(preset_id, "missing quest", 3) == set_result
    assert manager.delete_entry(preset_id, alias, 3)["entries"] == {}
    replacement = manager.update_preset(preset_id, _preset(_entry("arc:quest", 4)))
    assert list(replacement["entries"]) == ["arc:quest:4"]
    assert manager.update_preset(preset_id, {"entries": {}})["entries"] == {}

    assert manager.delete_preset(preset_id)
    assert not manager.delete_preset(preset_id)
    assert ChoicePresetManager(path).list_presets() == []
    assert manager.get_preset(preset_id) is None
    assert manager.update_preset(preset_id, {}) is None
    assert manager.set_entry(preset_id, "quest", 0, {}) is None
    assert manager.delete_entry(preset_id, "quest", 0) is None
    assert manager.capture_entries(preset_id, []) is None
    assert manager.export_preset(preset_id) is None
    assert manager.import_preset({"name": "Missing"}, target_preset_id=preset_id) is None


@pytest.mark.parametrize("content", [b"not json", b"\xff", b"[]", b'{"000000000000": {"name": "Incomplete"}}'])
def test_corrupt_storage_loads_empty_and_can_be_replaced(tmp_path, content):
    path = tmp_path / "presets.json"
    path.write_bytes(content)
    manager = ChoicePresetManager(path)
    assert manager.list_presets() == []
    created = manager.create_preset({"name": "Recovered"})
    assert ChoicePresetManager(path).get_preset(created["id"]) == created


def test_atomic_write_fsyncs_a_neighbor_and_keeps_old_data_if_replace_fails(tmp_path, monkeypatch):
    path = tmp_path / "presets.json"
    manager = ChoicePresetManager(path)
    sync, replace = os.fsync, os.replace
    events = []

    def fsync(fd):
        events.append("fsync")
        sync(fd)

    def replace_checked(source, dest):
        assert Path(source).parent == path.parent
        assert Path(source) != path and Path(dest) == path
        assert json.loads(Path(source).read_bytes())
        events.append("replace")
        replace(source, dest)

    with monkeypatch.context() as patch:
        patch.setattr(choice_presets.os, "fsync", fsync)
        patch.setattr(choice_presets.os, "replace", replace_checked)
        preset = manager.create_preset({"name": "Original"})
    assert events == ["fsync", "replace"]
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    original = path.read_bytes()

    def fail_replace(source, dest):
        raise OSError("replace failed")

    with monkeypatch.context() as patch:
        patch.setattr(choice_presets.os, "replace", fail_replace)
        with pytest.raises(OSError, match="replace failed"):
            manager.update_preset(preset["id"], {"name": "Unwritten"})
    assert manager.get_preset(preset["id"]) == preset
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_posix_chmod_failure_does_not_block_the_save(tmp_path, monkeypatch):
    path = tmp_path / "presets.json"
    attempts = []

    def deny_chmod(temporary, mode):
        attempts.append((temporary.parent, mode))
        raise OSError("chmod denied")

    with monkeypatch.context() as patch:
        patch.setattr(choice_presets, "os", SimpleNamespace(name="posix", fsync=os.fsync, replace=os.replace))
        patch.setattr(Path, "chmod", deny_chmod)
        created = ChoicePresetManager(path).create_preset({"name": "Still saved"})
    assert attempts == [(path.parent, 0o600)]
    assert ChoicePresetManager(path).get_preset(created["id"]) == created


@pytest.mark.parametrize(
    "raw",
    [
        None, {}, {"name": 12}, {"name": "  "}, {"name": "x" * 65},
        _preset(policy="sometimes"), _preset(policy=None),
        {"name": "Tools", "rules": "coin"}, _preset(rules=[" "]), _preset(rules=[3]),
        _preset(rules=["x" * 121]), _preset(rules=["x"] * (MAX_RULES + 1)), _preset(rules=["/[/"]),
        _preset(rules=["/x{999999999999999999999999}/"]),
        {"name": "Tools", "entries": []},
        {"name": "Tools", "entries": {"other:0": _entry()}},
        {"name": "Tools", "entries": {"quest:1": _entry()}},
        {"name": "Tools", "entries": {"quest:0": _entry(), " quest :0": _entry()}},
    ],
)
def test_invalid_preset_is_rejected_before_writing(tmp_path, raw):
    path = tmp_path / "presets.json"
    manager = ChoicePresetManager(path)
    with pytest.raises(ValueError):
        manager.create_preset(raw)
    assert manager.list_presets() == []
    assert not path.exists()


@pytest.mark.parametrize(
    "fields",
    [
        {"quest_id": " "}, {"quest_id": 3}, {"reward_id": -1}, {"reward_id": False},
        {"selection": -1}, {"selection": True}, {"selection": 0.0}, {"selection": "0"},
        {"meta": -1}, {"meta": False}, {"meta": "0"}, {"registry": None},
        {"name_en": []}, {"name_zh": 5}, {"quest_name": {}},
    ],
)
def test_invalid_entries_leave_the_entire_capture_unchanged(tmp_path, fields):
    path = tmp_path / "presets.json"
    manager = ChoicePresetManager(path)
    preset = manager.create_preset({"name": "Tools"})
    with pytest.raises(ValueError):
        manager.capture_entries(preset["id"], [_entry("valid"), {**_entry(), **fields}])
    assert manager.get_preset(preset["id"]) == preset
    assert ChoicePresetManager(path).get_preset(preset["id"]) == preset


def test_capture_counts_existing_and_new_choices_with_or_without_overwriting(tmp_path):
    manager = ChoicePresetManager(tmp_path / "presets.json")
    preset_id = manager.create_preset(_preset(_entry(registry="mod:old")))["id"]
    entries = [_entry(selection=1, registry="mod:new"), _entry("other", selection=2)]

    capture = manager.capture_entries(preset_id, entries, overwrite=False)
    assert (capture["added"], capture["updated"], capture["skipped"]) == (1, 0, 1)
    assert capture["preset"]["entries"]["quest:0"]["registry"] == "mod:old"
    assert capture["preset"]["entries"]["other:0"]["selection"] == 2

    capture = manager.capture_entries(preset_id, [entries[0], _entry("another")])
    assert (capture["added"], capture["updated"], capture["skipped"]) == (1, 1, 0)
    assert capture["preset"]["entries"]["quest:0"]["registry"] == "mod:new"
    capture["preset"]["entries"].clear()
    saved = manager.get_preset(preset_id)
    assert len(saved["entries"]) == 3
    assert manager.capture_entries(preset_id, []) == {"preset": saved, "added": 0, "updated": 0, "skipped": 0}
    with pytest.raises(ValueError):
        manager.set_entry(preset_id, "quest", 0, {"selection": -1})
    with pytest.raises(ValueError):
        manager.update_preset(preset_id, {"rules": ["broken", "/[/"]})
    assert manager.get_preset(preset_id) == saved


def test_preset_and_rule_limits_accept_the_maximum_and_reject_overflow(tmp_path):
    assert VALID_POLICIES == ("skip", "rule", "first")
    assert (MAX_PRESETS, MAX_ENTRIES_PER_PRESET, MAX_RULES) == (32, 4096, 32)
    manager = ChoicePresetManager(tmp_path / "presets.json")
    full = manager.create_preset(_preset(name="x" * 64, rules=["x" * 120] * MAX_RULES))
    assert len(full["name"]) == 64 and len(full["rules"]) == MAX_RULES
    for i in range(1, MAX_PRESETS):
        manager.create_preset({"name": f"Preset {i}"})
    with pytest.raises(ValueError, match="At most"):
        manager.import_preset({"name": "One too many"})
    assert len(manager.list_presets()) == MAX_PRESETS
    assert manager.update_preset(full["id"], {"name": "Still editable"})["name"] == "Still editable"
    assert manager.delete_preset(full["id"])
    assert manager.create_preset({"name": "Replacement"})["name"] == "Replacement"


def test_entry_limit_across_create_update_set_capture_and_import(tmp_path):
    path = tmp_path / "presets.json"
    manager = ChoicePresetManager(path)
    raw = _preset(*(_entry(reward_id=i) for i in range(MAX_ENTRIES_PER_PRESET)))
    preset = manager.create_preset(raw)
    preset_id = preset["id"]
    preset = manager.set_entry(preset_id, "quest", 0, {"selection": 1})
    assert len(preset["entries"]) == MAX_ENTRIES_PER_PRESET
    raw["entries"]["extra:0"] = _entry("extra")
    with pytest.raises(ValueError, match="at most"):
        manager.create_preset(raw)
    with pytest.raises(ValueError, match="at most"):
        manager.update_preset(preset_id, raw)
    with pytest.raises(ValueError, match="at most"):
        manager.set_entry(preset_id, "extra", 0, {"selection": 1})
    with pytest.raises(ValueError, match="at most"):
        manager.capture_entries(preset_id, [_entry(selection=7), _entry("extra")])
    with pytest.raises(ValueError, match="at most"):
        manager.import_preset(_preset(_entry("extra")), target_preset_id=preset_id, merge=True)
    assert manager.get_preset(preset_id) == preset
    assert ChoicePresetManager(path).get_preset(preset_id) == preset


def test_export_import_round_trip_and_target_merge_or_replace(tmp_path):
    manager = ChoicePresetManager(tmp_path / "presets.json")
    source = manager.create_preset(_preset(
        _entry(registry="mod:coin", meta=4), _entry("source-only"), policy="rule", rules=["coin"],
    ))
    exported = manager.export_preset(source["id"])
    assert exported == {
        "format": "mcc-web-quest-choice-preset", "version": 1,
        "preset": {key: source[key] for key in ("name", "unmatched_policy", "rules", "entries")},
    }
    new = manager.import_preset(exported)
    assert new["id"] != source["id"]
    assert manager.export_preset(new["id"]) == exported
    target = manager.create_preset(_preset(_entry(selection=7), _entry("target-only"), name="Target"))
    target_id = target["id"]
    merged = manager.import_preset(exported, target_preset_id=target_id, merge=True)
    assert (merged["id"], merged["name"], merged["rules"], merged["unmatched_policy"]) == (
        target_id, "Tools", ["coin"], "rule",
    )
    assert merged["entries"] == {**target["entries"], **source["entries"]}
    replaced = manager.import_preset(source, target_preset_id=target_id)
    assert replaced["id"] == target_id
    assert replaced["entries"] == source["entries"]
    exported["preset"]["entries"].clear()
    assert manager.get_preset(source["id"]) == source
    assert manager.get_preset(target_id) == replaced


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "other"}, {"version": 2}, {"version": None}, {"version": True}, {"version": 1.0},
        {"version": "1"}, {"preset": []}, {"preset": {"name": "Tools", "entries": {"quest:0": _entry(meta=-1)}}},
    ],
)
def test_import_rejects_invalid_envelopes_and_entries_atomically(tmp_path, changes):
    manager = ChoicePresetManager(tmp_path / "presets.json")
    original = manager.create_preset({"name": "Original"})
    raw = {"format": EXPORT_FORMAT, "version": EXPORT_VERSION, "preset": _preset(), **changes}
    with pytest.raises(ValueError):
        manager.import_preset(raw, target_preset_id=original["id"], merge=True)
    assert manager.get_preset(original["id"]) == original


@pytest.mark.parametrize(
    ("entry", "choices", "status", "selection"),
    [
        (_entry(selection=1, registry="mod:coin", meta=3), [{"registry": "mod:other"}, {"registry": "mod:coin", "damage": 3}], "exact", 1),
        (_entry(selection=2, registry="mod:coin", meta=3), [{"registry": "mod:coin", "meta": 3}, {"registry": "mod:coin", "meta": 3}, {"registry": "mod:coin", "meta": 0}], "relocated", 0),
        (_entry(selection=9, registry="mod:coin"), [{"registry": "mod:coin", "meta": 3}], "relocated", 0),
        (_entry(registry="mod:coin", meta=3), [{"registry": "mod:coin", "meta": 0, "damage": 3}], "conflict", None),
        (_entry(registry="mod:coin"), [{"registry": "mod:COIN"}], "conflict", None),
        (_entry(meta=7), [{"name": "No registry"}], "exact", 0),
        (_entry(selection=2), [{"name": "Other"}], "conflict", None),
        (_entry(registry="mod:coin"), [], "conflict", None),
    ],
)
def test_binding_resolution_preserves_fingerprints_and_never_falls_back_on_conflict(entry, choices, status, selection):
    for policy in VALID_POLICIES:
        assert resolve_choice_reward(_preset(entry, policy=policy, rules=["/.*/"]), "quest", 0, choices) == {
            "status": status, "selection": selection, "rule": None,
        }


@pytest.mark.parametrize(
    ("field", "value", "rule"),
    [
        ("registry", "mod:Co\u00a7lin", "mod:coin"),
        ("name_en", "Tech\u00a7Anician's Coin\u00a7r", "/^technician.*COIN$/"),
        ("name_zh", "\u00a76\u5de5\u5177\u00a7r", "\u5de5\u5177"),
        ("name", "Stra\u00dfe \u00a7oKit", "STRASSE KIT"),
    ],
)
def test_rule_order_precedes_item_order_and_matches_all_display_fields(field, value, rule):
    choices = [{"name": "Fallback"}, {field: value}, {field: value}]
    assert resolve_choice_reward(_preset(policy="rule", rules=["no match", rule, "fallback"]), "quest", 0, choices) == {
        "status": "rule", "selection": 1, "rule": rule,
    }


def test_resolution_without_matching_binding_or_rule():
    choices = [{"registry": "mod:coin"}]
    unmatched = {"status": "unmatched", "selection": None, "rule": None}
    assert resolve_choice_reward({}, "quest", 0, choices) == unmatched
    assert resolve_choice_reward(_preset(policy="skip", rules=["coin"]), "quest", 0, choices) == unmatched
    assert resolve_choice_reward(_preset(policy="rule", rules=["gold"]), "quest", 0, choices) == unmatched
    assert resolve_choice_reward(_preset(policy="rule"), "quest", 0, choices) == unmatched
    assert resolve_choice_reward(_preset(policy="first"), "quest", 0, []) == unmatched
    assert resolve_choice_reward(_preset(policy="first"), "quest", 0, choices) == {
        "status": "first", "selection": 0, "rule": None,
    }


def _uuid(number):
    return str(UUID(int=number))


def _quests(catalog=None):
    client = GtnhClient(server_host="127.0.0.1", catalog=catalog)
    client.player_uuid = _uuid(1000)
    return QuestManager(client)


def _item(registry, *, meta=0, count=1, custom_name=None):
    item = NbtCompound(Damage=NbtInt(meta), Count=NbtInt(count))
    if registry is not None:
        item["id"] = NbtInt(registry) if isinstance(registry, int) else NbtString(registry)
    if custom_name:
        item["tag"] = NbtCompound(display=NbtCompound(Name=NbtString(custom_name)))
    return item


def _reward(index, *items, choice=True):
    kind, key = ("choice", "choices") if choice else ("item", "rewards")
    return NbtCompound(index=NbtInt(index), rewardID=NbtString(f"bq_standard:{kind}"),
                       **{key: NbtList(TAG_Compound, list(items))})


def _add_quest(quests, number, *rewards, name="Quest", desc="", state="claimable"):
    quest_id = _uuid(number)
    data = NbtCompound(config=NbtCompound(
        properties=NbtCompound(name=NbtString(name), desc=NbtString(desc)),
        rewards=NbtList(TAG_Compound, list(rewards)),
    ))
    if state != "incomplete":
        data["progress"] = NbtCompound(completed=NbtList(TAG_Compound, [
            NbtCompound(uuid=NbtString(quests.client.player_uuid), claimed=NbtByte(state == "claimed")),
        ]))
    write_uuid_pair(data, "questID", UUID(quest_id))
    quests._sync_quests(NbtCompound(merge=NbtByte(1), data=NbtList(TAG_Compound, [data])))
    return quest_id


def _add_chapter(quests, number, name, *quest_ids):
    chapter_id = _uuid(number)
    refs = []
    for quest_id in quest_ids:
        ref = NbtCompound()
        write_uuid_pair(ref, "questID", UUID(quest_id))
        refs.append(ref)
    data = NbtCompound(config=NbtCompound(
        properties=NbtCompound(name=NbtString(name)), quests=NbtList(TAG_Compound, refs),
    ))
    write_uuid_pair(data, "questLineID", UUID(chapter_id))
    quests._sync_chapters(NbtCompound(merge=NbtByte(1), data=NbtList(TAG_Compound, [data])))
    return chapter_id


@pytest.fixture
def item_catalog(tmp_path):
    path = tmp_path / "catalog.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE items (
                item_key TEXT, registry TEXT, meta INTEGER, mod_id TEXT, name_zh TEXT, name_en TEXT,
                tooltip_zh TEXT, stack_limit INTEGER, durability INTEGER, icon_key TEXT
            );
            INSERT INTO items VALUES
                ('test:bronze@0', 'test:bronze', 0, 'test', '\u9752\u94dc', 'Bronze Badge', '["tooltip"]', 64, 0, '');
        """)
    catalog = ItemCatalog(path)
    try:
        yield catalog
    finally:
        catalog.close()


def test_snapshot_preset_preview_preserves_the_original_shape_and_lazy_displays(item_catalog, monkeypatch):
    quests = _quests(item_catalog)
    quests.client.inventory.item_registry[501] = "test:bronze"
    display = Mock(wraps=item_catalog.resolve_display)
    monkeypatch.setattr(item_catalog, "resolve_display", display)
    quest_id = _add_quest(
        quests, 1, _reward(3, _item("test:tin"), _item(501, meta=7)),
        _reward(4, _item("test:plate"), choice=False),
    )
    _add_quest(quests, 2, _reward(0, _item("test:other")))
    quests.selected_choices[quest_id, 3] = 0
    display.assert_not_called()

    legacy = quests.snapshot(limit=1)
    assert display.call_count == 3
    assert legacy["matched_quests"] == 2
    assert set(legacy["quests"][0]["rewards"][0]) == {"index", "reward_id", "choices", "selection"}
    preview = quests.snapshot(limit=1, preset=_preset(_entry(quest_id, 3, registry="test:bronze", meta=7)))
    assert display.call_count == 6
    choice, plain = preview["quests"][0]["rewards"]
    assert plain == legacy["quests"][0]["rewards"][1]
    assert choice["selection"] == 0
    assert (choice.pop("preset_selection"), choice.pop("preset_status"), choice.pop("preset_rule")) == (
        1, "relocated", None,
    )
    assert preview == legacy
    preview = quests.snapshot(limit=1, preset=_preset(policy="rule", rules=["/^bronze badge$/"]))
    choice = preview["quests"][0]["rewards"][0]
    assert (choice["preset_selection"], choice["preset_status"], choice["preset_rule"]) == (
        1, "rule", "/^bronze badge$/",
    )


def test_build_and_capture_only_valid_choices_without_rendering_cached_data(item_catalog, tmp_path, monkeypatch):
    quests = _quests(item_catalog)
    display = Mock(wraps=item_catalog.resolve_display)
    monkeypatch.setattr(item_catalog, "resolve_display", display)
    quests.client.inventory.item_registry[501] = "test:bronze"
    quest_id = _add_quest(
        quests, 1, _reward(3, _item(501, meta=7), _item("test:bronze", custom_name="\u00a7aCustom Badge")),
        _reward(4, _item(501), choice=False), _reward(5, _item(None, meta=-1)), name="Metals",
    )
    expected = _entry(
        quest_id, 3, 0, registry="test:bronze", meta=7, name_en="Bronze Badge", name_zh="\u9752\u94dc",
        quest_name="Metals",
    )
    assert quests.build_choice_entry(f" {UUID(quest_id).hex} ", 3, 0) == expected
    custom = quests.build_choice_entry(quest_id, 3, 1)
    assert custom["name_en"] == custom["name_zh"] == "Custom Badge"
    other_id = _add_quest(quests, 2, _reward(2, _item("test:bronze")), name="Other")
    other = _entry(
        other_id, 2, 0, registry="test:bronze", meta=0, name_en="Bronze Badge", name_zh="\u9752\u94dc",
        quest_name="Other",
    )
    anonymous = quests.build_choice_entry(quest_id, 5, 0)
    assert (anonymous["registry"], anonymous["meta"]) == ("", None)

    for args in [(_uuid(9), 3, 0), (quest_id, 4, 0), (quest_id, 99, 0), (quest_id, 3, -1),
                 (quest_id, 3, 2), (quest_id, 3, True), (quest_id, 3, "1"), (quest_id, -1, 0)]:
        assert quests.build_choice_entry(*args) is None
    quests.selected_choices.update({
        (quest_id, 3): 0, (quest_id, 4): 0, (quest_id, 5): 1, (quest_id, 8): 0, (_uuid(9), 3): 0, (other_id, 2): 0,
    })
    captured = quests.capture_selected_choices()
    assert captured == [expected, other]
    captured[0]["name_en"] = "Changed"
    assert quests.capture_selected_choices() == [expected, other]
    assert item_catalog.lookup("test:bronze", 7).tooltip_zh == ["tooltip"]
    display.assert_not_called()

    manager = ChoicePresetManager(tmp_path / "presets.json")
    preset = manager.create_preset({"name": "Captured"})
    saved = manager.capture_entries(preset["id"], quests.capture_selected_choices())
    assert saved["preset"]["entries"] == {entry_key(quest_id, 3): expected, entry_key(other_id, 2): other}

    without_catalog = _quests()
    quest_id = _add_quest(without_catalog, 2, _reward(0, _item(501, meta=4)))
    assert without_catalog.build_choice_entry(quest_id, 0, 0) == _entry(
        quest_id, registry="id:501", meta=4, name_en="", name_zh="", quest_name="Quest",
    )


def test_choice_catalog_filters_rows_but_keeps_global_counts_and_chapter_membership(item_catalog, monkeypatch):
    quests = _quests(item_catalog)
    assert quests.choice_catalog() == {
        "synced": False, "total_choice_quests": 0, "bound_rewards": 0, "total_choice_rewards": 0,
        "conflict_rewards": 0, "chapters": [], "quests": [],
    }
    one = _add_quest(
        quests, 1, _reward(3, _item("test:bronze")), _reward(4, _item("test:bonus")),
        _reward(5, _item("test:ornament"), choice=False), name="Metallurgy", desc="Build a boiler",
    )
    two = _add_quest(quests, 2, _reward(0, _item("test:tin")), name="Claimed", state="claimed")
    three = _add_quest(quests, 3, _reward(0, _item("test:bonus")), name="Incomplete", state="incomplete")
    plain = _add_quest(quests, 4, _reward(0, _item("test:plain"), choice=False))
    first = _add_chapter(quests, 10, "First", one, two, plain, _uuid(90))
    second = _add_chapter(quests, 11, "Second", one)
    _add_chapter(quests, 12, "No choices", plain)
    quests.synced = True
    quests.selected_choices[one, 3] = 0
    preset = _preset(_entry(one, 3), _entry(two, registry="test:gone"), policy="rule", rules=["bonus"])

    result = quests.choice_catalog(preset)
    assert result["synced"] is True
    assert (result["total_choice_quests"], result["total_choice_rewards"]) == (3, 4)
    assert (result["bound_rewards"], result["conflict_rewards"]) == (2, 1)
    assert result["chapters"] == [
        {"id": first, "name": "First", "choice_quest_count": 2, "bound_count": 1, "conflict_count": 1},
        {"id": second, "name": "Second", "choice_quest_count": 1, "bound_count": 0, "conflict_count": 0},
    ]
    first_row, second_row, third_row = result["quests"]
    assert [row["id"] for row in result["quests"]] == [one, two, three]
    assert first_row["chapter_ids"] == [first, second]
    assert not first_row["claimed"] and first_row["can_claim"]
    assert second_row["claimed"] and not second_row["can_claim"]
    assert third_row["chapter_ids"] == [] and not third_row["can_claim"]
    bound, unbound = first_row["rewards"]
    assert (bound["index"], bound["selection"], bound["preset_status"], bound["bound"]) == (3, 0, "exact", True)
    assert (unbound["index"], unbound["selection"], unbound["preset_status"], unbound["bound"]) == (4, None, "rule", False)
    assert unbound["preset_selection"] == 0 and unbound["choices"][0]["registry"] == "test:bonus"
    assert second_row["rewards"][0]["preset_status"] == "conflict"

    assert [q["id"] for q in quests.choice_catalog(preset, only_unbound=True)["quests"]] == [one, three]
    for search in (" metalLURgy ", "BOILER", "Bronze Badge", "\u9752\u94dc", "TEST:BRONZE"):
        assert [q["id"] for q in quests.choice_catalog(preset, search=search)["quests"]] == [one]
    assert quests.choice_catalog(preset, search="ornament")["quests"] == []
    assert quests.choice_catalog(preset, chapter_id=_uuid(90))["quests"] == []

    display = Mock(wraps=item_catalog.resolve_display)
    monkeypatch.setattr(item_catalog, "resolve_display", display)
    filtered = quests.choice_catalog(preset, chapter_id=UUID(second).hex, only_unbound=True)
    assert filtered == {**result, "quests": [first_row]}
    assert display.call_count == 2  # The conflict on the hidden quest didn't need a full display.
    no_preset = quests.choice_catalog(only_unbound=True)
    assert no_preset["bound_rewards"] == no_preset["conflict_rewards"] == 0
    assert all(reward["preset_status"] == "unmatched" and not reward["bound"]
               for row in no_preset["quests"] for reward in row["rewards"])


def _record_packets(quests, monkeypatch, on_claim=None):
    packets = []

    async def send(handler, payload):
        assert quests._op_lock.locked()
        if handler == "bq_standard:choice_reward":
            packets.append(("choice", str(read_uuid_pair(payload, "questID")),
                            payload.get_int("rewardID"), payload.get_int("selection")))
        else:
            assert handler == "betterquesting:quest_action"
            action = payload.get_int("action")
            ids = [str(read_uuid_pair(entry, "questID")) for entry in payload.get_list("questIDs").items]
            packets.append(("claim", action, ids))
            if on_claim is not None:
                on_claim(action, ids)

    monkeypatch.setattr(quests, "_send", send)
    return packets


def test_claim_quest_preserves_manual_choice_and_applies_relocated_choice_before_claim(monkeypatch):
    quests = _quests()
    quest_id = _add_quest(
        quests, 1, _reward(3, _item("mod:tall", count=130), _item("mod:manual")),
        _reward(5, _item("mod:big", count=130), _item("mod:coin", meta=2)),
    )
    preset = _preset(
        _entry(quest_id, 3, registry="mod:gone"),
        _entry(quest_id, 5, registry="mod:coin", meta=2),
    )
    monkeypatch.setattr(quests.client.inventory, "free_player_slots", lambda: 2)

    def on_claim(action, ids):
        assert quests.selected_choices == {(quest_id, 3): 1, (quest_id, 5): 1}

    packets = _record_packets(quests, monkeypatch, on_claim)

    async def exercise():
        assert (await quests.select_choice(quest_id, 3, 1))["ok"]
        assert packets == [("choice", quest_id, 3, 1)]
        packets.clear()
        return await quests.claim_quest(UUID(quest_id).hex, preset=preset, force_choice=True)

    result = asyncio.run(exercise())
    assert result == {
        "ok": True, "claimed_ids": [quest_id], "needed_slots": 2, "free_slots": 2,
        "dropped_slots": 0, "dropped_items": 0, "preset_applied_count": 1,
    }
    assert packets == [("choice", quest_id, 5, 1), ("claim", 0, [quest_id])]


@pytest.mark.parametrize("force_choice", [False, True])
def test_claim_quest_conflict_blocks_all_packets_even_with_force(monkeypatch, force_choice):
    quests = _quests()
    quest_id = _add_quest(
        quests, 1, _reward(3, _item("mod:matched")), _reward(4, _item("mod:unmatched")),
        _reward(5, _item("mod:changed")),
    )
    preset = _preset(_entry(quest_id, 3), _entry(quest_id, 5, registry="mod:missing"))
    packets = _record_packets(quests, monkeypatch)
    result = asyncio.run(quests.claim_quest(quest_id, preset=preset, force=True, force_choice=force_choice))
    assert result == {
        "ok": False, "error": "Bound preset item no longer exists in this quest's choices",
        "code": "preset_conflict", "skipped_conflict_count": 1,
    }
    assert packets == [] and quests.selected_choices == {}


def test_claim_quest_only_uses_automatic_choice_when_requested_for_an_unmatched_reward(monkeypatch):
    quests = _quests()
    quest_id = _add_quest(quests, 1, _reward(3, _item("mod:matched")), _reward(4, _item("mod:unmatched")))
    preset = _preset(_entry(quest_id, 3))
    packets = _record_packets(quests, monkeypatch)

    async def exercise():
        assert await quests.claim_quest(quest_id, preset=preset) == {
            "ok": False, "error": "Choice reward must be selected first", "code": "choice_required",
        }
        assert packets == [] and quests.selected_choices == {}
        return await quests.claim_quest(quest_id, preset=preset, force_choice=True)

    result = asyncio.run(exercise())
    assert result["ok"] and result["preset_applied_count"] == 1
    assert packets == [("choice", quest_id, 3, 0), ("claim", 2, [quest_id])]


def test_inventory_preflight_leaves_selections_untouched_if_space_is_insufficient(monkeypatch):
    quests = _quests()
    quest_id = _add_quest(quests, 1, _reward(3, _item("mod:small"), _item("mod:big", count=130)))
    _add_quest(quests, 2, _reward(0, _item("mod:unmatched")))
    preset = _preset(_entry(quest_id, 3, 1))
    free = Mock(side_effect=[2, 3])
    monkeypatch.setattr(quests.client.inventory, "free_player_slots", free)
    packets = _record_packets(quests, monkeypatch)

    async def exercise():
        single = await quests.claim_quest(quest_id, preset=preset)
        assert (single["code"], single["needed_slots"], single["preset_applied_count"]) == ("inventory_full", 3, 0)
        # The regular bulk path must check the total before sending either action.
        bulk = await quests.claim_all(preset=preset)
        assert (bulk["code"], bulk["needed_slots"], bulk["preset_applied_count"]) == ("inventory_full", 4, 0)
        assert bulk["skipped_conflict_count"] == bulk["skipped_unmatched_count"] == 0

    asyncio.run(exercise())
    assert packets == [] and quests.selected_choices == {}


@pytest.mark.parametrize("force_choice", [False, True])
def test_claim_all_uses_manual_choices_and_scopes_automatic_action_to_unmatched_quests(monkeypatch, force_choice):
    quests = _quests()
    matched = _add_quest(quests, 1, _reward(3, _item("mod:matched")))
    conflict = _add_quest(
        quests, 2, _reward(0, _item("mod:unmatched")), _reward(1, _item("mod:match")), _reward(2, _item("mod:changed")),
    )
    partial = _add_quest(quests, 3, _reward(0, _item("mod:matched")), _reward(1, _item("mod:unmatched")))
    manual = _add_quest(quests, 4, _reward(0, _item("mod:manual")))
    plain = _add_quest(quests, 5, _reward(0, _item("mod:plain"), choice=False))
    incomplete = _add_quest(quests, 6, _reward(0, _item("mod:incomplete")), state="incomplete")
    outside = _add_quest(quests, 7, _reward(0, _item("mod:outside")))
    chapter = _add_chapter(quests, 10, "Chapter", matched, conflict, partial, manual, plain, incomplete)
    preset = _preset(
        _entry(matched, 3), _entry(conflict, 1), _entry(conflict, 2, registry="mod:gone"),
        _entry(partial), _entry(manual, registry="mod:gone"), _entry(incomplete), _entry(outside),
    )
    quests.selected_choices[manual, 0] = 0
    packets = _record_packets(quests, monkeypatch)
    result = asyncio.run(quests.claim_all(chapter_id=chapter, preset=preset, force_choice=force_choice))

    assert result["ok"] and result["skipped_conflict_count"] == 1
    expected_choices = {(manual, 0): 0, (matched, 3): 0}
    if force_choice:
        assert result["claimed_ids"] == [matched, partial, manual, plain]
        assert (result["preset_applied_count"], result["skipped_unmatched_count"]) == (2, 0)
        assert packets == [
            ("choice", matched, 3, 0), ("claim", 0, [matched]), ("choice", partial, 0, 0),
            ("claim", 2, [partial]), ("claim", 0, [manual, plain]),
        ]
        expected_choices[partial, 0] = 0
    else:
        assert result["claimed_ids"] == [matched, manual, plain]
        assert (result["preset_applied_count"], result["skipped_unmatched_count"]) == (1, 1)
        assert packets == [("choice", matched, 3, 0), ("claim", 0, [matched, manual, plain])]
    assert quests.selected_choices == expected_choices


@pytest.mark.parametrize("policy", ["first", "rule", "skip"])
def test_claim_all_preset_only_requires_matches_and_overrides_manual_choices_when_needed(monkeypatch, policy):
    quests = _quests()
    matched = _add_quest(
        quests, 1, _reward(3, _item("mod:already-set")), _reward(5, _item("mod:other"), _item("mod:moved")),
    )
    partial = _add_quest(quests, 2, _reward(3, _item("mod:matched")), _reward(5, _item("mod:manual")))
    rule_match = _add_quest(quests, 3, _reward(0, _item("mod:rule-match")))
    conflict = _add_quest(quests, 4, _reward(0, _item("mod:changed")))
    _add_quest(quests, 5, _reward(0, _item("mod:no-choices"), choice=False))
    preset = _preset(
        _entry(matched, 3), _entry(matched, 5, registry="mod:moved"),
        _entry(partial, 3), _entry(conflict, registry="mod:gone"),
        policy=policy, rules=["rule-match"],
    )
    quests.selected_choices.update({(matched, 3): 0, (matched, 5): 0, (partial, 5): 0, (conflict, 0): 0})
    packets = _record_packets(quests, monkeypatch)
    result = asyncio.run(quests.claim_all(preset=preset, preset_only=True, force_choice=True))

    assert result["ok"] and result["skipped_conflict_count"] == 1
    assert quests.selected_choices[matched, 5] == 1
    assert (partial, 3) not in quests.selected_choices
    claimed = [matched, rule_match] if policy == "rule" else [matched]
    expected_packets = [("choice", matched, 5, 1)]
    if policy == "rule":
        expected_packets.append(("choice", rule_match, 0, 0))
    assert result["claimed_ids"] == claimed
    assert result["preset_applied_count"] == len(expected_packets)
    assert result["skipped_unmatched_count"] == (1 if policy == "rule" else 2)
    assert packets == [*expected_packets, ("claim", 0, claimed)]


def test_claim_all_preset_only_requires_a_bound_preset(monkeypatch):
    quests = _quests()
    packets = _record_packets(quests, monkeypatch)
    assert asyncio.run(quests.claim_all(preset_only=True)) == {
        "ok": False, "error": "No choice preset is bound to this instance", "code": "no_preset",
    }
    assert packets == []


def test_claim_all_with_first_policy_sends_choices_before_each_protocol_batch(monkeypatch):
    quests = _quests()
    ids = [
        _add_quest(quests, i, _reward(3, _item("mod:first"), _item("mod:second")))
        for i in range(1, 103)
    ]
    packets = _record_packets(quests, monkeypatch)
    result = asyncio.run(quests.claim_all(preset=_preset(policy="first"), force=True))
    assert result["ok"] and result["claimed_ids"] == ids
    assert result["preset_applied_count"] == len(ids) and result["skipped_unmatched_count"] == 0
    assert packets == [
        *(("choice", quest_id, 3, 0) for quest_id in ids[:100]), ("claim", 0, ids[:100]),
        *(("choice", quest_id, 3, 0) for quest_id in ids[100:]), ("claim", 0, ids[100:]),
    ]


def test_drop_after_claim_batches_use_resolved_slot_counts_and_send_choices_per_batch(monkeypatch):
    quests = _quests()
    ids = [
        _add_quest(quests, i, _reward(3, _item("mod:big", count=130), _item("mod:coin", count=2)))
        for i in range(1, 5)
    ]
    preset = _preset(policy="rule", rules=["mod:coin"])
    inventory = quests.client.inventory
    for slot in range(9, 43):
        inventory.on_set_slot(0, slot, ItemStack(1, 64, 0))
    before = list(inventory.player_slots)
    dropped = []

    def receive_reward(action, batch):
        assert action == 0 and len(batch) == 2
        assert inventory.player_slots == before
        for slot, quest_id in enumerate(batch, start=43):
            assert quests.selected_choices[quest_id, 3] == 1
            inventory.on_set_slot(0, slot, ItemStack(2, 2, 0))

    packets = _record_packets(quests, monkeypatch, receive_reward)

    async def drop_slot(slot, *, drop_all):
        assert drop_all and slot in (43, 44)
        dropped.append(slot)
        inventory.on_set_slot(0, slot, None)
        return {"ok": True}

    monkeypatch.setattr(quests.client, "drop_slot", drop_slot)
    result = asyncio.run(quests.claim_all(preset=preset, drop_after_claim=True, preset_only=True))
    assert result == {
        "ok": True, "claimed_ids": ids, "free_slots": 2, "needed_slots": 4, "dropped_slots": 4, "dropped_items": 8,
        "preset_applied_count": 4, "skipped_unmatched_count": 0, "skipped_conflict_count": 0,
    }
    assert packets == [
        ("choice", ids[0], 3, 1), ("choice", ids[1], 3, 1), ("claim", 0, ids[:2]),
        ("choice", ids[2], 3, 1), ("choice", ids[3], 3, 1), ("claim", 0, ids[2:]),
    ]
    assert dropped == [43, 44, 43, 44] and inventory.player_slots == before
