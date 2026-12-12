"""Persistent BetterQuesting choice presets and reward resolution."""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
from contextlib import suppress
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

VALID_POLICIES = ("skip", "rule", "first")
EXPORT_FORMAT = "mcc-web-quest-choice-preset"
EXPORT_VERSION = 1
MAX_PRESETS = 32
MAX_ENTRIES_PER_PRESET = 4096
MAX_RULES = 32

_MC_FORMAT = re.compile(r"\u00a7[0-9a-fklmnor]", re.IGNORECASE)
_RULE_FIELDS = ("registry", "name_en", "name_zh", "name")


def _normalize_quest_id(quest_id: str) -> str:
    if not isinstance(quest_id, str) or not (quest_id := quest_id.strip()):
        raise ValueError("quest_id must be a non-empty string")
    try:
        return str(UUID(quest_id))
    except ValueError:
        return quest_id


def _non_negative_int(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def entry_key(quest_id: str, reward_id: int) -> str:
    return f"{_normalize_quest_id(quest_id)}:{_non_negative_int(reward_id, 'reward_id')}"


def _is_regex(rule: str) -> bool:
    return len(rule) >= 2 and rule.startswith("/") and rule.endswith("/")


def _normalize_entry(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Choice entry must be an object")
    meta = raw.get("meta")
    entry = {
        "quest_id": _normalize_quest_id(raw.get("quest_id")),
        "reward_id": _non_negative_int(raw.get("reward_id"), "reward_id"),
        "selection": _non_negative_int(raw.get("selection"), "selection"),
        "meta": None if meta is None else _non_negative_int(meta, "meta"),
    }
    for field in ("registry", "name_en", "name_zh", "quest_name"):
        value = raw.get(field, "")
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a string")
        entry[field] = value.strip() if field == "registry" else value
    return entry


def _check_entry_limit(entries: dict) -> None:
    if len(entries) > MAX_ENTRIES_PER_PRESET:
        raise ValueError(f"A choice preset can have at most {MAX_ENTRIES_PER_PRESET} entries")


def _normalize_entries(raw: dict) -> dict[str, dict]:
    if not isinstance(raw, dict):
        raise ValueError("Preset entries must be an object")
    _check_entry_limit(raw)
    entries = {}
    for key, value in raw.items():
        entry = _normalize_entry(value)
        if not isinstance(key, str):
            raise ValueError("Choice entry key must be a string")
        quest_id, sep, reward_id = key.rpartition(":")
        if (
            not sep or reward_id != str(entry["reward_id"])
            or _normalize_quest_id(quest_id) != entry["quest_id"]
        ):
            raise ValueError("Choice entry key must match its quest_id and reward_id")
        canonical_key = entry_key(entry["quest_id"], entry["reward_id"])
        if canonical_key in entries:
            raise ValueError("Duplicate choice entry key")
        entries[canonical_key] = entry
    return entries


def _normalize_preset(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Choice preset must be an object")
    name = raw.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
        raise ValueError("Preset name must be 1 to 64 characters")
    policy = raw.get("unmatched_policy", "skip")
    if not isinstance(policy, str) or policy not in VALID_POLICIES:
        raise ValueError("Unknown unmatched choice policy")
    raw_rules = raw.get("rules", [])
    if not isinstance(raw_rules, list) or len(raw_rules) > MAX_RULES:
        raise ValueError(f"Preset rules must be a list of at most {MAX_RULES} strings")
    rules = []
    for rule in raw_rules:
        if not isinstance(rule, str) or not 1 <= len(rule.strip()) <= 120:
            raise ValueError("Each choice rule must be 1 to 120 characters")
        rule = rule.strip()
        if _is_regex(rule):
            try:
                re.compile(rule[1:-1], re.IGNORECASE)
            except (re.error, OverflowError):
                raise ValueError(f"Invalid choice rule regex: {rule}") from None
        rules.append(rule)
    return {
        "name": name.strip(), "unmatched_policy": policy, "rules": rules,
        "entries": _normalize_entries(raw.get("entries", {})),
    }


class ChoicePresetManager:
    """Own the choice presets stored in one JSON file."""

    def __init__(self, config_path: str | Path) -> None:
        self._config_path = Path(config_path)
        self._presets = self._load()

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self._config_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or len(data) > MAX_PRESETS:
                return {}
            presets = {}
            for preset_id, raw in data.items():
                preset = _normalize_preset(raw)
                if not re.fullmatch(r"[0-9a-f]{12}", preset_id) or raw.get("id") != preset_id:
                    return {}
                updated_at = raw.get("updated_at")
                if not isinstance(updated_at, str):
                    return {}
                timestamp = updated_at[:-1] + "+00:00" if updated_at.endswith("Z") else updated_at
                if datetime.fromisoformat(timestamp).utcoffset() != timedelta(0):
                    return {}
                presets[preset_id] = {**preset, "id": preset_id, "updated_at": updated_at}
        except (OSError, ValueError, RecursionError):
            return {}
        return presets

    def _save(self, presets: dict[str, dict]) -> None:
        path = self._config_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                prefix=f".{path.name}.", suffix=".tmp", delete=False,
            ) as file:
                temporary = Path(file.name)
                json.dump(presets, file, indent=2)
                file.flush()
                os.fsync(file.fileno())
            if os.name == "posix":
                with suppress(OSError):
                    temporary.chmod(0o600)
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink()
        self._presets = presets

    def _store_preset(self, preset_id: str, preset: dict) -> dict:
        saved = {**preset, "id": preset_id, "updated_at": datetime.now(timezone.utc).isoformat()}
        self._save({**self._presets, preset_id: saved})
        return deepcopy(saved)

    def _create(self, preset: dict) -> dict:
        if len(self._presets) >= MAX_PRESETS:
            raise ValueError(f"At most {MAX_PRESETS} choice presets are supported")
        preset_id = secrets.token_hex(6)
        while preset_id in self._presets:
            preset_id = secrets.token_hex(6)
        return self._store_preset(preset_id, preset)

    def list_presets(self) -> list[dict]:
        return [
            {
                "id": preset["id"], "name": preset["name"], "unmatched_policy": preset["unmatched_policy"],
                "rules": list(preset["rules"]), "entry_count": len(preset["entries"]),
                "updated_at": preset["updated_at"],
            }
            for preset in self._presets.values()
        ]

    def get_preset(self, preset_id: str) -> dict | None:
        return deepcopy(self._presets.get(preset_id))

    def create_preset(self, raw: dict) -> dict:
        return self._create(_normalize_preset(raw))

    def update_preset(self, preset_id: str, raw: dict) -> dict | None:
        if (previous := self._presets.get(preset_id)) is None:
            return None
        if not isinstance(raw, dict):
            raise ValueError("Choice preset must be an object")
        return self._store_preset(preset_id, _normalize_preset({**previous, **raw}))

    def delete_preset(self, preset_id: str) -> bool:
        if preset_id not in self._presets:
            return False
        self._save({key: preset for key, preset in self._presets.items() if key != preset_id})
        return True

    def set_entry(self, preset_id: str, quest_id: str, reward_id: int, entry: dict) -> dict | None:
        if (previous := self._presets.get(preset_id)) is None:
            return None
        if not isinstance(entry, dict):
            raise ValueError("Choice entry must be an object")
        key = entry_key(quest_id, reward_id)
        normalized = _normalize_entry({**entry, "quest_id": quest_id, "reward_id": reward_id})
        entries = {**previous["entries"], key: normalized}
        _check_entry_limit(entries)
        return self._store_preset(preset_id, {**previous, "entries": entries})

    def delete_entry(self, preset_id: str, quest_id: str, reward_id: int) -> dict | None:
        if (previous := self._presets.get(preset_id)) is None:
            return None
        key = entry_key(quest_id, reward_id)
        if key not in previous["entries"]:
            return deepcopy(previous)
        entries = previous["entries"].copy()
        del entries[key]
        return self._store_preset(preset_id, {**previous, "entries": entries})

    def capture_entries(self, preset_id: str, entries: list[dict], *, overwrite: bool = True) -> dict | None:
        if (previous := self._presets.get(preset_id)) is None:
            return None
        if not isinstance(entries, list) or not isinstance(overwrite, bool):
            raise ValueError("Capture requires a list of entries and a boolean overwrite flag")
        merged = previous["entries"].copy()
        added = updated = skipped = 0
        for raw in entries:
            entry = _normalize_entry(raw)
            key = entry_key(entry["quest_id"], entry["reward_id"])
            if key not in merged:
                added += 1
            elif overwrite:
                updated += 1
            else:
                skipped += 1
                continue
            merged[key] = entry
            _check_entry_limit(merged)
        preset = (
            self._store_preset(preset_id, {**previous, "entries": merged})
            if added or updated else deepcopy(previous)
        )
        return {"preset": preset, "added": added, "updated": updated, "skipped": skipped}

    def export_preset(self, preset_id: str) -> dict | None:
        if (preset := self._presets.get(preset_id)) is None:
            return None
        return {
            "format": EXPORT_FORMAT, "version": EXPORT_VERSION,
            "preset": deepcopy({key: preset[key] for key in ("name", "unmatched_policy", "rules", "entries")}),
        }

    def import_preset(self, raw: dict, *, target_preset_id: str | None = None, merge: bool = False) -> dict | None:
        """Import settings and optionally preserve target entries absent from the import."""
        previous = None
        if target_preset_id is not None and (previous := self._presets.get(target_preset_id)) is None:
            return None
        if not isinstance(raw, dict):
            raise ValueError("Choice preset import must be an object")
        if not isinstance(merge, bool):
            raise ValueError("merge must be a boolean")
        if any(key in raw for key in ("format", "version", "preset")):
            if raw.get("format") != EXPORT_FORMAT:
                raise ValueError("Unknown choice preset export format")
            version = raw.get("version")
            if type(version) is not int or version != EXPORT_VERSION:
                raise ValueError("Unsupported choice preset export version")
            raw = raw.get("preset")
        preset = _normalize_preset(raw)
        if previous is None:
            return self._create(preset)
        if merge:
            entries = {**previous["entries"], **preset["entries"]}
            _check_entry_limit(entries)
            preset["entries"] = entries
        return self._store_preset(previous["id"], preset)


def _item_matches_fingerprint(item: dict, registry: str, meta: int | None) -> bool:
    return item.get("registry") == registry and (meta is None or item.get("meta", item.get("damage")) == meta)


def resolve_choice_reward(preset: dict, quest_id: str, reward_id: int, choice_items: list[dict]) -> dict:
    """Resolve an explicit binding before considering the preset's fallback policy."""
    entries = preset.get("entries", {})
    entry = entries.get(entry_key(quest_id, reward_id)) if entries else None
    if entry is not None:
        idx, registry, meta = entry["selection"], entry.get("registry", ""), entry.get("meta")
        if 0 <= idx < len(choice_items) and (
            not registry or _item_matches_fingerprint(choice_items[idx], registry, meta)
        ):
            return {"status": "exact", "selection": idx, "rule": None}
        if registry:
            for new_idx, item in enumerate(choice_items):
                if _item_matches_fingerprint(item, registry, meta):
                    return {"status": "relocated", "selection": new_idx, "rule": None}
        return {"status": "conflict", "selection": None, "rule": None}

    policy = preset.get("unmatched_policy", "skip")
    if policy == "first" and choice_items:
        return {"status": "first", "selection": 0, "rule": None}
    if policy == "rule" and (rules := preset.get("rules", [])):
        fields = [
            tuple(_MC_FORMAT.sub("", value) for field in _RULE_FIELDS if isinstance(value := item.get(field), str))
            for item in choice_items
        ]
        for rule in rules:
            if _is_regex(rule):
                pattern = re.compile(rule[1:-1], re.IGNORECASE)
                selection = next((idx for idx, texts in enumerate(fields) if any(map(pattern.search, texts))), None)
            else:
                folded = rule.casefold()
                selection = next((
                    idx for idx, texts in enumerate(fields) if any(folded in text.casefold() for text in texts)
                ), None)
            if selection is not None:
                return {"status": "rule", "selection": selection, "rule": rule}
    return {"status": "unmatched", "selection": None, "rule": None}
