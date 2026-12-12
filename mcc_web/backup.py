"""Portable configuration and preset backup & restore with optional AES-GCM secret encryption."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from mcc_web.config import (
    _device_keeper_settings,
    _read_json_object,
    _write_json_atomic,
)
from mcc_web.gtnh.afk import DEFAULT_AFK_CONFIG, normalize_afk_config
from mcc_web.gtnh.choice_presets import (
    MAX_PRESETS,
    _normalize_preset,
)
from mcc_web.gtnh.vending import normalize_auto_buy_config
from mcc_web.instances import (
    SAFE_ID_PATTERN,
    VALID_ACCOUNT_TYPES,
    MultiInstanceManager,
    parse_server_address,
    resolve_auth_server_url,
)
from mcc_web.notifications import (
    _MAX_CHANNELS,
    _allow_private_urls,
    _normalize_channel,
)

BACKUP_FORMAT = "mcc-web-backup"
BACKUP_VERSION = 1
MIN_PASSPHRASE_LENGTH = 8
PBKDF2_ITERATIONS = 200_000
_MIN_ITERATIONS = 10_000
_MAX_ITERATIONS = 2_000_000
_AAD = b"mcc-web-backup:v1"
_PRESET_ID_RE = re.compile(r"^[0-9a-f]{12}$")

_SAFE_META_FIELDS = (
    "id",
    "name",
    "server_host",
    "server_port",
    "account_type",
    "login",
    "player",
    "auth_server_url",
    "mode",
    "engine",
    "vending_coords",
    "watchdog_enabled",
    "quest_choice_preset_id",
    "created_at",
)

_PUBLIC_CHANNEL_FIELDS = (
    "id",
    "name",
    "type",
    "enabled",
    "lang",
    "instances",
    "events",
    "keywords",
    "cooldown_seconds",
)
_TELEGRAM_PUBLIC_FIELDS = ("chat_id", "thread_id", "remote_control", "allowed_chat_ids")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _validate_instance_id(inst_id: Any) -> str:
    if not isinstance(inst_id, str) or not SAFE_ID_PATTERN.fullmatch(inst_id):
        raise ValueError(f"Invalid instance id: {inst_id!r}")
    return inst_id


def _instance_dir(base: Path, inst_id: str) -> Path:
    _validate_instance_id(inst_id)
    base_real = base.resolve()
    if inst_id == "default":
        return base_real
    instances_root = (base_real / "instances").resolve()
    target = (instances_root / inst_id).resolve()
    if os.path.commonpath([str(instances_root), str(target)]) != str(instances_root) or target == instances_root:
        raise ValueError(f"Instance path escapes base directory: {inst_id!r}")
    return target


def _validate_passphrase(passphrase: Any) -> bytes:
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_LENGTH or not passphrase.strip():
        raise ValueError(
            f"A passphrase of at least {MIN_PASSPHRASE_LENGTH} characters is required when include_secrets is enabled"
        )
    return passphrase.encode("utf-8")


def _encrypt_secrets(payload: dict[str, Any], passphrase: str) -> dict[str, Any]:
    pass_bytes = _validate_passphrase(passphrase)
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    key = kdf.derive(pass_bytes)
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, _AAD)
    return {
        "kdf": "pbkdf2_hmac_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "cipher": "aes-256-gcm",
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }


def _b64_decode(value: Any, field_name: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Invalid encrypted secrets field: {field_name}")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except Exception:
        raise ValueError(f"Invalid base64 in encrypted secrets field: {field_name}") from None


def _decrypt_secrets(envelope: Any, passphrase: str | None) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        raise ValueError("secrets_encrypted must be an object")
    if envelope.get("kdf") != "pbkdf2_hmac_sha256":
        raise ValueError("Unsupported KDF in encrypted secrets")
    if envelope.get("cipher") != "aes-256-gcm":
        raise ValueError("Unsupported cipher in encrypted secrets")
    iterations = envelope.get("iterations")
    if type(iterations) is not int or not _MIN_ITERATIONS <= iterations <= _MAX_ITERATIONS:
        raise ValueError("Invalid PBKDF2 iteration count in encrypted secrets")
    salt = _b64_decode(envelope.get("salt"), "salt")
    nonce = _b64_decode(envelope.get("nonce"), "nonce")
    ciphertext = _b64_decode(envelope.get("ciphertext"), "ciphertext")
    if len(salt) < 16 or len(nonce) != 12 or len(ciphertext) < 16:
        raise ValueError("Malformed encrypted secrets envelope")
    if not isinstance(passphrase, str) or not passphrase:
        raise ValueError("Passphrase is required to decrypt secrets in this backup")

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    key = kdf.derive(passphrase.encode("utf-8"))
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, _AAD)
    except InvalidTag:
        raise ValueError("Invalid passphrase or corrupted encrypted secrets") from None
    try:
        parsed = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("Decrypted secrets payload is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise ValueError("Decrypted secrets payload must be an object")
    return parsed


def _sanitize_meta_for_export(inst_id: str, meta: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for field in _SAFE_META_FIELDS:
        if field in meta:
            clean[field] = deepcopy(meta[field])
    clean["id"] = inst_id
    return clean


def _sanitize_channel_for_export(channel: dict[str, Any]) -> dict[str, Any]:
    clean = {field: deepcopy(channel[field]) for field in _PUBLIC_CHANNEL_FIELDS if field in channel}
    if channel.get("type") == "telegram":
        for field in _TELEGRAM_PUBLIC_FIELDS:
            if field in channel:
                clean[field] = deepcopy(channel[field])
    return clean


def _read_default_afk_for_export(base: Path, config_mgr: Any) -> dict[str, Any]:
    if config_mgr is not None and callable(getattr(config_mgr, "get_afk_settings", None)):
        return config_mgr.get_afk_settings()
    afk_file = _read_json_object(str(base / "afk_config.json"))
    if afk_file is not None:
        cfg = normalize_afk_config(afk_file)
        cfg["watchdog_enabled"] = bool(afk_file.get("watchdog_enabled", cfg["auto_relog"]["enabled"]))
        return cfg
    web_cfg = _read_json_object(str(base / "web_config.json"))
    if web_cfg is not None and isinstance(web_cfg.get("afk_settings"), dict):
        cfg = normalize_afk_config(web_cfg["afk_settings"])
        cfg["watchdog_enabled"] = bool(web_cfg.get("watchdog_enabled", cfg["auto_relog"]["enabled"]))
        return cfg
    cfg = normalize_afk_config(None)
    cfg["watchdog_enabled"] = cfg["auto_relog"]["enabled"]
    return cfg


def export_bundle(
    base_dir: str | Path,
    *,
    include_secrets: bool = False,
    passphrase: str | None = None,
    config_mgr: Any = None,
) -> dict[str, Any]:
    """Export instances, AFK/vending configs, quest presets, and notification channels.

    When include_secrets=True, a passphrase (>=8 chars) is required and all sensitive values
    (instance passwords, pin_hash, Microsoft tokens, notification bot tokens / webhook URLs)
    are encrypted with PBKDF2-HMAC-SHA256 + AES-256-GCM so zero plaintext secrets appear in output.
    Never exports web_config.json auth password_hash or session tokens.
    """
    if not isinstance(include_secrets, bool):
        raise ValueError("include_secrets must be a boolean")
    if include_secrets:
        _validate_passphrase(passphrase)

    base = Path(base_dir)
    instances_meta = _read_json_object(str(base / "instances" / "instances.json")) or {}

    exported_instances: dict[str, dict[str, Any]] = {}
    instance_secrets: dict[str, dict[str, Any]] = {}

    for inst_id, raw_meta in instances_meta.items():
        if not isinstance(raw_meta, dict):
            continue
        try:
            inst_dir = _instance_dir(base, inst_id)
        except ValueError:
            continue

        if inst_id == "default":
            afk_cfg = _read_default_afk_for_export(base, config_mgr)
        else:
            raw_afk = _read_json_object(str(inst_dir / "afk_config.json"))
            afk_cfg = normalize_afk_config(raw_afk)
            afk_cfg["watchdog_enabled"] = bool(
                raw_meta.get("watchdog_enabled", afk_cfg["auto_relog"]["enabled"])
            )

        raw_vending = _read_json_object(str(inst_dir / "vending_auto_buy.json"))
        vending_cfg = normalize_auto_buy_config(raw_vending) if raw_vending is not None else None

        exported_instances[inst_id] = {
            "meta": _sanitize_meta_for_export(inst_id, raw_meta),
            "afk_config": afk_cfg,
            "vending_auto_buy": vending_cfg,
        }

        if include_secrets:
            sec: dict[str, Any] = {}
            pin_hash = raw_meta.get("pin_hash")
            if isinstance(pin_hash, str) and pin_hash:
                sec["pin_hash"] = pin_hash
            creds = _read_json_object(str(inst_dir / "credentials.json"))
            if creds and isinstance(creds.get("password"), str) and creds["password"]:
                sec["password"] = creds["password"]
            ms_token = _read_json_object(str(inst_dir / "ms_token.json"))
            if ms_token is not None:
                sec["ms_token"] = ms_token
            if sec:
                instance_secrets[inst_id] = sec

    raw_presets = _read_json_object(str(base / "quest_choice_presets.json")) or {}
    exported_presets: dict[str, dict[str, Any]] = {}
    for preset_id, raw_preset in raw_presets.items():
        if not isinstance(preset_id, str) or not _PRESET_ID_RE.fullmatch(preset_id):
            continue
        if not isinstance(raw_preset, dict):
            continue
        try:
            normalized_preset = _normalize_preset(raw_preset)
        except ValueError:
            continue
        updated_at = raw_preset.get("updated_at")
        if not isinstance(updated_at, str):
            updated_at = _utc_now()
        exported_presets[preset_id] = {
            **normalized_preset,
            "id": preset_id,
            "updated_at": updated_at,
        }
        if len(exported_presets) >= MAX_PRESETS:
            break

    raw_notify = _read_json_object(str(base / "notifications.json")) or {}
    exported_channels: list[dict[str, Any]] = []
    notify_secrets: dict[str, dict[str, str]] = {}
    raw_channels = raw_notify.get("channels") if isinstance(raw_notify.get("channels"), list) else []
    seen_ch: set[str] = set()
    for raw_ch in raw_channels:
        if not isinstance(raw_ch, dict):
            continue
        ch_id = raw_ch.get("id")
        if not isinstance(ch_id, str) or not ch_id or ch_id in seen_ch:
            continue
        try:
            norm = _normalize_channel(raw_ch, allow_private_urls=True)
        except ValueError:
            continue
        norm["id"] = ch_id
        seen_ch.add(ch_id)
        exported_channels.append(_sanitize_channel_for_export(norm))
        if include_secrets:
            if norm["type"] == "telegram":
                notify_secrets[ch_id] = {"bot_token": norm["bot_token"]}
            else:
                notify_secrets[ch_id] = {"webhook_url": norm["webhook_url"]}
        if len(exported_channels) >= _MAX_CHANNELS:
            break

    secrets_encrypted: dict[str, Any] | None = None
    if include_secrets:
        assert passphrase is not None
        secrets_encrypted = _encrypt_secrets(
            {
                "instances": instance_secrets,
                "notifications": notify_secrets,
            },
            passphrase,
        )

    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "exported_at": _utc_now(),
        "includes_secrets": include_secrets,
        "instances": exported_instances,
        "quest_choice_presets": exported_presets,
        "notifications": {"channels": exported_channels},
        "secrets_encrypted": secrets_encrypted,
    }


def _validate_instance_meta(inst_id: str, raw_meta: Any) -> dict[str, Any]:
    if not isinstance(raw_meta, dict):
        raise ValueError(f"Instance '{inst_id}' meta must be an object")
    name = raw_meta.get("name", inst_id)
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 128:
        raise ValueError(f"Instance '{inst_id}' has invalid name")
    raw_host = raw_meta.get("server_host", "127.0.0.1")
    raw_port = raw_meta.get("server_port", 25565)
    if not isinstance(raw_host, str):
        raise ValueError(f"Instance '{inst_id}' has invalid server_host")
    host, port = parse_server_address(raw_host, raw_port)

    account_type = raw_meta.get("account_type", "microsoft")
    if not isinstance(account_type, str) or account_type not in VALID_ACCOUNT_TYPES:
        raise ValueError(f"Instance '{inst_id}' has unsupported account_type: {account_type!r}")

    login = raw_meta.get("login", "")
    if not isinstance(login, str):
        raise ValueError(f"Instance '{inst_id}' login must be a string")
    player = raw_meta.get("player", login or name)
    if not isinstance(player, str):
        raise ValueError(f"Instance '{inst_id}' player must be a string")

    raw_auth_url = raw_meta.get("auth_server_url", "")
    if raw_auth_url is None:
        raw_auth_url = ""
    if not isinstance(raw_auth_url, str):
        raise ValueError(f"Instance '{inst_id}' auth_server_url must be a string")
    auth_server_url = resolve_auth_server_url("offline", raw_auth_url) if raw_auth_url.strip() else ""
    if account_type != "yggdrasil":
        auth_server_url = ""

    raw_mode = raw_meta.get("mode") or raw_meta.get("engine") or "afk"
    if raw_mode in ("mcc", "afk"):
        mode = "afk"
    elif raw_mode == "gtnh_interactive":
        mode = "gtnh_interactive"
    else:
        raise ValueError(f"Instance '{inst_id}' has unsupported mode: {raw_mode!r}")

    vending_coords = MultiInstanceManager._normalize_vending_coords(raw_meta.get("vending_coords"))

    preset_id = raw_meta.get("quest_choice_preset_id")
    if preset_id is not None:
        if not isinstance(preset_id, str):
            raise ValueError(f"Instance '{inst_id}' quest_choice_preset_id must be a string or null")
        preset_id = preset_id.strip() or None

    meta: dict[str, Any] = {
        "id": inst_id,
        "name": name.strip(),
        "server_host": host,
        "server_port": port,
        "account_type": account_type,
        "login": login.strip(),
        "player": player.strip() or login.strip() or name.strip(),
        "auth_server_url": auth_server_url,
        "mode": mode,
        "engine": mode,
        "vending_coords": vending_coords,
        "quest_choice_preset_id": preset_id,
    }
    if "watchdog_enabled" in raw_meta:
        meta["watchdog_enabled"] = bool(raw_meta["watchdog_enabled"])
    if isinstance(raw_meta.get("created_at"), str):
        meta["created_at"] = raw_meta["created_at"]
    return meta


def _validate_utc_timestamp(value: Any) -> str:
    if value is None:
        return _utc_now()
    if not isinstance(value, str):
        raise ValueError("Preset updated_at must be an ISO-8601 UTC string")
    ts = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError:
        raise ValueError("Preset updated_at is not a valid ISO-8601 timestamp") from None
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("Preset updated_at must use UTC offset")
    return value


def _validate_sanitized_channel_fields(raw_ch: dict[str, Any], *, allow_private_urls: bool) -> None:
    """Validate all non-secret fields of a sanitized channel using dummy valid credentials."""
    kind = raw_ch.get("type")
    probe = dict(raw_ch)
    if kind == "telegram":
        probe.setdefault("bot_token", "100000:DummyValidationToken_0123456789")
    elif kind == "discord":
        probe.setdefault("webhook_url", "https://discord.com/api/webhooks/100000/DummyToken")
    elif kind == "webhook":
        probe.setdefault("webhook_url", "https://validation.example/hook")
    _normalize_channel(probe, allow_private_urls=allow_private_urls)


def _update_default_afk_preserving_web_auth(base: Path, afk_cfg: dict[str, Any], config_mgr: Any) -> None:
    """Restore default instance AFK settings without touching web_config.json auth fields."""
    if config_mgr is not None and callable(getattr(config_mgr, "update_afk_settings", None)):
        config_mgr.update_afk_settings(afk_cfg)
        return

    _write_json_atomic(str(base / "afk_config.json"), afk_cfg)
    web_cfg_path = base / "web_config.json"
    existing_web = _read_json_object(str(web_cfg_path))
    if existing_web is not None:
        # Strictly update ONLY AFK/keeper sections; preserve password_hash, tokens, must_change_password, etc.
        updated_web = dict(existing_web)
        updated_web["afk_settings"] = {key: afk_cfg[key] for key in DEFAULT_AFK_CONFIG}
        updated_web["watchdog_enabled"] = bool(afk_cfg.get("watchdog_enabled", afk_cfg["auto_relog"]["enabled"]))
        updated_web["device_keeper"] = _device_keeper_settings(afk_cfg["block_keeper"])
        _write_json_atomic(str(web_cfg_path), updated_web)


def import_bundle(
    base_dir: str | Path,
    bundle: dict[str, Any],
    *,
    passphrase: str | None = None,
    merge: bool = True,
    config_mgr: Any = None,
) -> dict[str, Any]:
    """Validate and restore a portable backup bundle into base_dir.

    Strictly validates all sections before mutating disk, decrypts secrets when present
    (raising ValueError on wrong/missing passphrase), and NEVER overwrites web_config.json
    authentication password_hash, must_change_password, or session tokens.
    """
    if not isinstance(bundle, dict):
        raise ValueError("Backup bundle must be a JSON object")
    if not isinstance(merge, bool):
        raise ValueError("merge must be a boolean")
    if bundle.get("format") != BACKUP_FORMAT:
        raise ValueError("Unsupported backup format")
    version = bundle.get("version")
    if type(version) is not int or version != BACKUP_VERSION:
        raise ValueError("Unsupported backup version")

    includes_secrets = bundle.get("includes_secrets", False)
    if not isinstance(includes_secrets, bool):
        raise ValueError("includes_secrets must be a boolean")
    envelope = bundle.get("secrets_encrypted")
    if includes_secrets and envelope is None:
        raise ValueError("Backup indicates secrets are included, but secrets_encrypted is missing")

    decrypted_secrets: dict[str, Any] = {}
    secrets_decrypted = False
    if envelope is not None:
        decrypted_secrets = _decrypt_secrets(envelope, passphrase)
        secrets_decrypted = True

    inst_secrets_map = decrypted_secrets.get("instances", {})
    notify_secrets_map = decrypted_secrets.get("notifications", {})
    if not isinstance(inst_secrets_map, dict) or not isinstance(notify_secrets_map, dict):
        raise ValueError("Decrypted secrets payload has invalid structure")

    base = Path(base_dir)
    allow_private = _allow_private_urls()

    # 1. Validate instances section completely before writing anything.
    raw_instances = bundle.get("instances", {})
    if not isinstance(raw_instances, dict):
        raise ValueError("instances must be an object")

    validated_instances: dict[str, dict[str, Any]] = {}
    for inst_id, entry in raw_instances.items():
        _validate_instance_id(inst_id)
        _instance_dir(base, inst_id)
        if not isinstance(entry, dict):
            raise ValueError(f"Instance entry '{inst_id}' must be an object")
        meta = _validate_instance_meta(inst_id, entry.get("meta"))
        afk_raw = entry.get("afk_config")
        if afk_raw is not None:
            if not isinstance(afk_raw, dict):
                raise ValueError(f"Instance '{inst_id}' afk_config must be an object")
            afk_cfg = normalize_afk_config(afk_raw)
            watchdog = bool(afk_raw.get("watchdog_enabled", meta.get("watchdog_enabled", afk_cfg["auto_relog"]["enabled"])))
            afk_cfg["watchdog_enabled"] = watchdog
            meta["watchdog_enabled"] = watchdog
        else:
            afk_cfg = None

        vending_raw = entry.get("vending_auto_buy")
        if vending_raw is not None:
            if not isinstance(vending_raw, dict):
                raise ValueError(f"Instance '{inst_id}' vending_auto_buy must be an object")
            vending_cfg = normalize_auto_buy_config(vending_raw)
        else:
            vending_cfg = None

        sec = inst_secrets_map.get(inst_id)
        if sec is not None and not isinstance(sec, dict):
            raise ValueError(f"Decrypted secrets for instance '{inst_id}' must be an object")

        validated_instances[inst_id] = {
            "meta": meta,
            "afk_config": afk_cfg,
            "vending_auto_buy": vending_cfg,
            "secrets": sec or {},
        }

    # 2. Validate quest_choice_presets section completely.
    raw_presets = bundle.get("quest_choice_presets", {})
    if not isinstance(raw_presets, dict):
        raise ValueError("quest_choice_presets must be an object")
    if len(raw_presets) > MAX_PRESETS:
        raise ValueError(f"At most {MAX_PRESETS} quest choice presets are supported")

    validated_presets: dict[str, dict[str, Any]] = {}
    for preset_id, raw_preset in raw_presets.items():
        if not isinstance(preset_id, str) or not _PRESET_ID_RE.fullmatch(preset_id):
            raise ValueError(f"Invalid quest choice preset id: {preset_id!r}")
        normalized_preset = _normalize_preset(raw_preset)
        updated_at = _validate_utc_timestamp(raw_preset.get("updated_at"))
        validated_presets[preset_id] = {
            **normalized_preset,
            "id": preset_id,
            "updated_at": updated_at,
        }

    raw_existing_presets = _read_json_object(str(base / "quest_choice_presets.json")) or {}
    existing_presets: dict[str, dict[str, Any]] = {}
    for pid, praw in raw_existing_presets.items():
        if isinstance(pid, str) and _PRESET_ID_RE.fullmatch(pid) and isinstance(praw, dict) and praw.get("id") == pid:
            try:
                _normalize_preset(praw)
                _validate_utc_timestamp(praw.get("updated_at"))
            except ValueError:
                continue
            existing_presets[pid] = praw
    if merge:
        merged_presets = {**existing_presets, **validated_presets}
        if len(merged_presets) > MAX_PRESETS:
            raise ValueError(f"Merged quest choice presets exceed limit of {MAX_PRESETS}")
        final_presets = merged_presets
    else:
        final_presets = validated_presets

    # 3. Validate notifications section completely.
    raw_notify = bundle.get("notifications", {})
    if not isinstance(raw_notify, dict):
        raise ValueError("notifications must be an object")
    raw_channels = raw_notify.get("channels", [])
    if not isinstance(raw_channels, list):
        raise ValueError("notifications.channels must be a list")

    existing_notify = _read_json_object(str(base / "notifications.json")) or {}
    existing_ch_map: dict[str, dict[str, Any]] = {}
    for ch in existing_notify.get("channels", []) if isinstance(existing_notify.get("channels"), list) else []:
        if isinstance(ch, dict) and isinstance(ch.get("id"), str) and ch["id"]:
            existing_ch_map[ch["id"]] = ch

    validated_channels: dict[str, dict[str, Any]] = {}
    skipped_channels: list[dict[str, Any]] = []
    for raw_ch in raw_channels:
        if not isinstance(raw_ch, dict):
            raise ValueError("Notification channel entry must be an object")
        ch_id = raw_ch.get("id")
        if not isinstance(ch_id, str) or not ch_id.strip():
            ch_id = secrets.token_hex(6)
        ch_id = ch_id.strip()

        candidate = dict(raw_ch)
        ch_secret = notify_secrets_map.get(ch_id)
        if isinstance(ch_secret, dict):
            if candidate.get("type") == "telegram" and isinstance(ch_secret.get("bot_token"), str):
                candidate["bot_token"] = ch_secret["bot_token"]
            elif candidate.get("type") in ("discord", "webhook") and isinstance(ch_secret.get("webhook_url"), str):
                candidate["webhook_url"] = ch_secret["webhook_url"]

        secret_key = "bot_token" if candidate.get("type") == "telegram" else "webhook_url"
        has_secret_value = isinstance(candidate.get(secret_key), str) and bool(candidate[secret_key].strip())
        if not has_secret_value:
            existing_local = existing_ch_map.get(ch_id)
            if (
                existing_local is not None
                and existing_local.get("type") == candidate.get("type")
                and isinstance(existing_local.get(secret_key), str)
                and existing_local[secret_key].strip()
            ):
                candidate[secret_key] = existing_local[secret_key]
                has_secret_value = True

        if not has_secret_value:
            _validate_sanitized_channel_fields(candidate, allow_private_urls=allow_private)
            skipped_channels.append({
                "id": ch_id,
                "name": str(candidate.get("name", "")).strip(),
                "type": candidate.get("type"),
                "reason": "missing_secret",
            })
            continue

        normalized_ch = _normalize_channel(candidate, allow_private_urls=allow_private)
        normalized_ch["id"] = ch_id
        validated_channels[ch_id] = normalized_ch

    if merge:
        merged_channels = {**existing_ch_map, **validated_channels}
        if len(merged_channels) > _MAX_CHANNELS:
            raise ValueError(f"Merged notification channels exceed limit of {_MAX_CHANNELS}")
        final_channels = list(merged_channels.values())
    else:
        if len(validated_channels) > _MAX_CHANNELS:
            raise ValueError(f"Notification channels exceed limit of {_MAX_CHANNELS}")
        final_channels = list(validated_channels.values())

    # 4. All validation passed! Commit atomically to disk.
    instances_dir = base / "instances"
    instances_dir.mkdir(parents=True, exist_ok=True)
    meta_path = instances_dir / "instances.json"
    existing_meta = _read_json_object(str(meta_path)) or {}

    new_meta: dict[str, Any] = deepcopy(existing_meta) if merge else {}
    if not merge and "default" in existing_meta and "default" not in validated_instances:
        new_meta["default"] = deepcopy(existing_meta["default"])

    restored_instances: list[str] = []
    restored_afk: list[str] = []
    restored_vending: list[str] = []

    for inst_id, payload in validated_instances.items():
        inst_dir = _instance_dir(base, inst_id)
        inst_dir.mkdir(parents=True, exist_ok=True)

        meta = deepcopy(payload["meta"])
        sec = payload["secrets"]
        prev_inst_meta = existing_meta.get(inst_id) if isinstance(existing_meta.get(inst_id), dict) else {}

        if isinstance(sec.get("pin_hash"), str) and sec["pin_hash"]:
            meta["pin_hash"] = sec["pin_hash"]
        elif "pin_hash" in prev_inst_meta:
            meta["pin_hash"] = prev_inst_meta["pin_hash"]
        else:
            meta["pin_hash"] = None

        new_meta[inst_id] = meta
        restored_instances.append(inst_id)

        if isinstance(sec.get("password"), str) and sec["password"]:
            _write_json_atomic(str(inst_dir / "credentials.json"), {"password": sec["password"]})
        if isinstance(sec.get("ms_token"), dict):
            _write_json_atomic(str(inst_dir / "ms_token.json"), sec["ms_token"])

        if payload["afk_config"] is not None:
            if inst_id == "default":
                _update_default_afk_preserving_web_auth(base, payload["afk_config"], config_mgr)
            else:
                _write_json_atomic(str(inst_dir / "afk_config.json"), payload["afk_config"])
            restored_afk.append(inst_id)

        if payload["vending_auto_buy"] is not None:
            _write_json_atomic(str(inst_dir / "vending_auto_buy.json"), payload["vending_auto_buy"])
            restored_vending.append(inst_id)

    if new_meta or not merge:
        _write_json_atomic(str(meta_path), new_meta)

    if "quest_choice_presets" in bundle:
        _write_json_atomic(str(base / "quest_choice_presets.json"), final_presets)

    if "notifications" in bundle:
        _write_json_atomic(str(base / "notifications.json"), {"channels": final_channels})

    return {
        "ok": True,
        "merge": merge,
        "secrets_decrypted": secrets_decrypted,
        "restored": {
            "instances": restored_instances,
            "afk_configs": restored_afk,
            "vending_configs": restored_vending,
            "quest_choice_presets": len(validated_presets),
            "notification_channels": len(validated_channels),
        },
        "skipped_channels": skipped_channels,
    }
