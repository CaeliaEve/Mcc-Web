import asyncio
from collections.abc import Iterable
import ipaddress
import os
import random
import re
import shutil
from copy import deepcopy
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Any
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from mcc_web.config import (
    _apply_afk_settings,
    _hash_secret,
    _merge_afk_sections,
    _read_json_object,
    _verify_secret,
    _write_json_atomic,
    read_legacy_ini_credentials,
    read_legacy_ini_settings,
)
from mcc_web.gtnh.afk import DEFAULT_AFK_CONFIG, normalize_afk_config
from mcc_web.gtnh.avatar import invalidate_avatar_cache
from mcc_web.gtnh.catalog import ItemCatalog
from mcc_web.gtnh.client import GtnhClient, VALID_MODES, WaypointStore
from mcc_web.gtnh.network import validate_proxy_alias
from mcc_web.gtnh.quests import QuestManager
from mcc_web.gtnh.shared_store import SharedServerStore
from mcc_web.gtnh.vending import VendingManager, normalize_auto_buy_config


SAFE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
VALID_ACCOUNT_TYPES = ("yggdrasil", "microsoft", "offline")
VALID_ENGINES = VALID_MODES


def _default_server_address() -> str:
    return os.environ.get("MCC_DEFAULT_SERVER", "").strip() or "127.0.0.1:25565"


def _default_auth_url() -> str:
    return os.environ.get("MCC_DEFAULT_AUTH_URL", "").strip()


def resolve_auth_server_url(account_type: str, value: Optional[str]) -> str:
    url = (value or "").strip()
    if not url and account_type == "yggdrasil":
        url = _default_auth_url()
        if not url:
            raise ValueError("Yggdrasil auth_server_url is required")
    if not url:
        return ""
    try:
        if url.lower().startswith(("http://", "https://")) and urlsplit(url).hostname:
            return url
    except ValueError:
        pass
    raise ValueError("auth_server_url must be an http:// or https:// URL with a host")


def parse_server_address(address: str, port: Any = 25565) -> tuple[str, int]:
    address = address.strip()
    if address.startswith("["):
        host, bracket, suffix = address[1:].partition("]")
        if not bracket or (suffix and not suffix.startswith(":")):
            raise ValueError("Invalid bracketed IPv6 server_host")
        ipaddress.IPv6Address(host)
        if suffix:
            port = suffix[1:]
    elif address.count(":") == 1:
        host, port = address.split(":", 1)
    else:
        host = address
        if ":" in host:
            ipaddress.IPv6Address(host)
    host = host.strip()
    if not host:
        raise ValueError("Server host is required")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in host):
        raise ValueError("Invalid characters in server_host")
    if isinstance(port, bool) or not isinstance(port, (int, str)):
        raise ValueError("Invalid server_port")
    try:
        port = int(port)
    except ValueError:
        raise ValueError("Invalid server_port") from None
    if not 1 <= port <= 65535:
        raise ValueError("server_port must be between 1 and 65535")
    return host, port


def _format_server_address(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _normalize_mode(value: Any) -> str:
    if value in ("mcc", "afk"):
        return "afk"
    if value == "gtnh_interactive":
        return "gtnh_interactive"
    raise ValueError(f"Unsupported mode: {value!r}")


@dataclass
class InstanceInfo:
    id: str
    name: str
    server_host: str
    server_port: int
    target_server: str
    account_type: str
    login: str
    player: str
    has_pin: bool
    state: str = "stopped"
    in_game: str = "offline"
    uptime_seconds: int = 0
    pid: Optional[int] = None
    engine: str = "afk"
    vending_coords: Optional[Dict[str, int]] = None
    mode: str = "afk"
    dimension: int = 0
    free_slots: int = 36
    desired_online: bool = False
    pending_auth: Optional[Dict[str, Any]] = None
    auth_server_url: str = ""
    quest_choice_preset_id: Optional[str] = None
    proxy_alias: str = ""
    player_uuid: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class MultiInstanceManager:
    def __init__(
        self,
        base_dir: str = "/opt/mcc",
        mcc_bin: str = "",
        default_player: str = "Player",
        default_server: Optional[str] = None,
        default_proc_mgr: Optional[GtnhClient] = None,
        default_auto_restart: bool = True,
        catalog: Optional[ItemCatalog] = None,
        catalog_db_path: Optional[str] = None,
        icons_tar_path: Optional[str] = None,
        cfg_manager: Any = None,
    ):
        self.base_dir = base_dir
        self.cfg_manager = cfg_manager
        self.default_player = default_player
        self.default_server = default_server or _default_server_address()
        self.default_auto_restart = bool(default_auto_restart)
        supplied_store = default_proc_mgr.shared_store if isinstance(default_proc_mgr, GtnhClient) else None
        self.shared_store = supplied_store if supplied_store is not None else SharedServerStore()
        self.instances_dir = os.path.join(self.base_dir, "instances")
        os.makedirs(self.instances_dir, exist_ok=True)
        self.meta_file = os.path.join(self.instances_dir, "instances.json")

        self.catalog: ItemCatalog
        if catalog is not None:
            self.catalog = catalog
        else:
            db_path = (
                catalog_db_path
                or os.environ.get("MCC_GTNH_CATALOG_DB")
                or os.path.join(self.base_dir, "gtnh_data", "gtnh_catalog.db")
            )
            tar_path = (
                icons_tar_path
                or os.environ.get("MCC_GTNH_ICONS_TAR")
                or os.path.join(self.base_dir, "gtnh_data", "icons.tar")
            )
            self.catalog = ItemCatalog(db_path=db_path, icons_tar_path=tar_path)

        self.instances_meta: Dict[str, Dict[str, Any]] = {}
        self.proc_managers: Dict[str, GtnhClient] = {}
        self._instance_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

        self._load_meta()
        self._load_saved_instances()
        self._ensure_default_instance(default_proc_mgr)

    def get_instance_lock(self, instance_id: str) -> asyncio.Lock:
        # Holders and waiters keep the lock alive even during deletion and ID reuse.
        key = instance_id.casefold()
        lock = self._instance_locks.get(key)
        if lock is None:
            lock = self._instance_locks[key] = asyncio.Lock()
        return lock

    def _validate_instance_id(self, instance_id: str) -> str:
        if not instance_id or not SAFE_ID_PATTERN.fullmatch(instance_id):
            raise ValueError("Invalid instance id: only 1-64 chars of [a-zA-Z0-9_-] allowed")
        return instance_id

    def _safe_instance_dir(self, instance_id: str) -> str:
        self._validate_instance_id(instance_id)
        base_real = os.path.realpath(self.instances_dir)
        target_real = os.path.realpath(os.path.join(base_real, instance_id))
        if os.path.commonpath([base_real, target_real]) != base_real or target_real == base_real:
            raise ValueError("Instance directory escapes sandbox")
        return target_real

    @staticmethod
    def _normalize_vending_coords(coords: Optional[Dict[str, Any]]) -> Optional[Dict[str, int]]:
        if coords is None:
            return None
        if not isinstance(coords, dict):
            raise ValueError("vending_coords must be a dict")
        parsed: Dict[str, int] = {}
        try:
            for key in ("x", "y", "z"):
                val = coords[key]
                if isinstance(val, bool):
                    raise ValueError("Coordinates cannot be boolean")
                parsed[key] = int(val)
            dim_val = coords.get("dim", 0)
            if isinstance(dim_val, bool):
                raise ValueError("Dimension cannot be boolean")
            parsed["dim"] = int(dim_val)
            return parsed
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("vending_coords must include integer x, y, z and optional dim") from exc

    @staticmethod
    def _read_ini_password(ini_path: str) -> str:
        return read_legacy_ini_credentials(ini_path).get("password", "")

    def _read_instance_password(self, inst_dir: str) -> str:
        path = os.path.join(inst_dir, "credentials.json")
        if os.path.lexists(path):
            credentials = _read_json_object(path) or {}
            password = credentials.get("password")
            return password if isinstance(password, str) else ""

        password = self._read_ini_password(os.path.join(inst_dir, "MinecraftClient.ini"))
        if password:
            try:
                self._write_instance_password(inst_dir, password)
            except OSError:
                # The client can still start when the legacy deployment is read-only.
                pass
        return password

    @staticmethod
    def _write_instance_password(inst_dir: str, password: str) -> None:
        _write_json_atomic(os.path.join(inst_dir, "credentials.json"), {"password": password})

    def _load_instance_afk_config(self, inst_dir: str, meta: dict[str, Any]) -> dict[str, Any]:
        cfg = _read_json_object(os.path.join(inst_dir, "afk_config.json"))
        if cfg is None:
            fallback = read_legacy_ini_settings(os.path.join(inst_dir, "MinecraftClient.ini"))
            embedded = meta.get("afk_config")
            cfg = _merge_afk_sections(fallback, embedded if isinstance(embedded, dict) else {})
        relog = cfg.get("auto_relog")
        cfg["auto_relog"] = {
            "enabled": bool(meta.get("watchdog_enabled", self.default_auto_restart)),
            **(relog if isinstance(relog, dict) else {}),
        }
        return normalize_afk_config(cfg)

    @staticmethod
    def _save_instance_afk_config(inst_dir: str, cfg: dict[str, Any]) -> dict[str, Any]:
        normalized = normalize_afk_config(cfg)
        _write_json_atomic(os.path.join(inst_dir, "afk_config.json"), normalized)
        return normalized

    def _hash_pin(self, pin: Optional[str]) -> Optional[str]:
        clean_pin = str(pin).strip() if pin else ""
        return _hash_secret(clean_pin) if clean_pin else None

    def _load_meta(self):
        self.instances_meta = _read_json_object(self.meta_file) or {}

    def _save_meta(self, *, strict: bool = False):
        try:
            _write_json_atomic(self.meta_file, self.instances_meta)
        except Exception as e:
            if strict:
                raise
            print(f"[MultiInstance] Failed to save metadata: {e}")

    def _ensure_default_instance(self, default_proc_mgr: Optional[GtnhClient] = None):
        meta = self.instances_meta.get("default")
        if meta is None:
            if isinstance(default_proc_mgr, GtnhClient):
                host, port = default_proc_mgr.server_host, default_proc_mgr.server_port
            else:
                host, port = parse_server_address(self.default_server)
            legacy = read_legacy_ini_credentials(os.path.join(self.base_dir, "MinecraftClient.ini"))
            account_type = legacy.get("account_type", "microsoft").lower()
            meta = {
                "id": "default",
                "name": self.default_player,
                "server_host": legacy.get("server_host") or host,
                "server_port": int(legacy.get("server_port") or port),
                "account_type": account_type if account_type in VALID_ACCOUNT_TYPES else "microsoft",
                "login": legacy.get("login") or self.default_player,
                "player": self.default_player,
                "auth_server_url": legacy.get("auth_server_url", ""),
                "pin_hash": None,
                "created_at": "default",
                "mode": "afk",
                "engine": "afk",
            }
            self.instances_meta["default"] = meta
            self._save_meta()

        if self.cfg_manager is not None:
            self.attach_config_manager(self.cfg_manager)
        if default_proc_mgr is None:
            default_proc_mgr = self._build_engine_manager("default", meta, self.base_dir)
        elif isinstance(default_proc_mgr, GtnhClient):
            if self.cfg_manager is not None:
                default_proc_mgr.afk.cfg_manager = self.cfg_manager
                default_proc_mgr.afk.update_config(self.cfg_manager.get_afk_settings())
            if getattr(default_proc_mgr, "quests", None) is None:
                default_proc_mgr.quests = QuestManager(default_proc_mgr)
            if getattr(default_proc_mgr, "vending", None) is None:
                default_proc_mgr.vending = VendingManager(default_proc_mgr, coords=meta.get("vending_coords"))
            if default_proc_mgr.shared_store is None:
                default_proc_mgr.shared_store = self.shared_store
                default_proc_mgr.acquire_shared_data()
            if getattr(default_proc_mgr, "waypoints", None) is None or (
                default_proc_mgr.waypoints._path is None and self.base_dir
            ):
                default_proc_mgr.waypoints = WaypointStore(os.path.join(self.base_dir, "waypoints.json"))
            self._restore_vending_auto_buy_config("default", default_proc_mgr)
        self.proc_managers["default"] = default_proc_mgr

    def attach_config_manager(self, config_mgr: Any) -> None:
        config_mgr.bind_default_afk_config(
            os.path.join(self.base_dir, "afk_config.json"),
            legacy_watchdog=self.instances_meta["default"].get("watchdog_enabled"),
        )
        self.cfg_manager = config_mgr
        proc = self.proc_managers.get("default")
        if isinstance(proc, GtnhClient):
            proc.afk.cfg_manager = config_mgr
            proc.afk.update_config(config_mgr.get_afk_settings())

    def _saved_server_address(self, meta: dict[str, Any]) -> tuple[str, int]:
        host, port = meta.get("server_host"), 25565
        if not host:
            host, port = parse_server_address(self.default_server)
        return host, int(meta.get("server_port", port))

    def _build_engine_manager(
        self, inst_id: str, meta: dict[str, Any], inst_dir: str, password: str = ""
    ) -> GtnhClient:
        mode = _normalize_mode(meta.get("mode") or meta.get("engine") or "afk")
        player_name = meta.get("player") or meta.get("login") or meta.get("name") or inst_id
        account_type = meta.get("account_type", "yggdrasil")
        if not password:
            password = self._read_instance_password(inst_dir)
        cfg_for_client = self.cfg_manager if inst_id == "default" else None
        afk_cfg = (
            cfg_for_client.get_afk_settings()
            if cfg_for_client is not None else self._load_instance_afk_config(inst_dir, meta)
        )

        def _persist_resolved_player(resolved_name: str) -> None:
            current = self.instances_meta.get(inst_id)
            if current is None:
                return
            changed = False
            if resolved_name and current.get("player") != resolved_name:
                current["player"] = resolved_name
                changed = True
            proc_ref = self.proc_managers.get(inst_id)
            resolved_uuid = str(getattr(proc_ref, "player_uuid", "") or "").strip()
            if resolved_uuid and current.get("player_uuid") != resolved_uuid:
                current["player_uuid"] = resolved_uuid
                changed = True
            if changed:
                self._save_meta()

        server_host, server_port = self._saved_server_address(meta)
        client = GtnhClient(
            server_host=server_host,
            server_port=server_port,
            account_type=account_type,
            login=meta.get("login", player_name),
            password=password,
            authlib_server=meta.get("auth_server_url", "") or (
                _default_auth_url() if account_type == "yggdrasil" else ""
            ),
            player=player_name,
            cwd=inst_dir,
            mode=mode,
            afk_config=afk_cfg,
            cfg_manager=cfg_for_client,
            catalog=self.catalog,
            on_player_resolved=_persist_resolved_player,
            shared_store=self.shared_store,
            proxy_alias=str(meta.get("proxy_alias", "") or ""),
        )
        try:
            client.target_server = _format_server_address(client.server_host, client.server_port)
            client.quests = QuestManager(client)
            client.vending = VendingManager(client, coords=meta.get("vending_coords"))
            self._restore_vending_auto_buy_config(inst_id, client)
        except Exception:
            client.release_shared_data()
            raise
        return client

    def _load_saved_instances(self):
        """Migrate saved modes and restore clients for non-default instances."""
        changed = False
        for inst_id, meta in self.instances_meta.items():
            try:
                mode = "afk" if meta.get("engine") == "mcc" else _normalize_mode(
                    meta.get("mode") or meta.get("engine") or "afk"
                )
                if meta.get("mode") != mode or meta.get("engine") != mode:
                    meta.update(mode=mode, engine=mode)
                    changed = True
                if inst_id == "default" or inst_id in self.proc_managers:
                    continue
                inst_dir = self._safe_instance_dir(inst_id)
                os.makedirs(inst_dir, exist_ok=True)
                self.proc_managers[inst_id] = self._build_engine_manager(inst_id, meta, inst_dir)
            except Exception as e:
                print(f"[MultiInstance] Skipped invalid persisted instance '{inst_id}': {e}")
        if changed:
            self._save_meta()

    def list_instances(self) -> List[Dict[str, Any]]:
        result = []
        for inst_id, meta in self.instances_meta.items():
            info = self.get_instance_info(inst_id)
            if info:
                result.append(info.to_dict())
        return result

    def get_instance_info(self, instance_id: str) -> Optional[InstanceInfo]:
        meta = self.instances_meta.get(instance_id)
        if not meta:
            return None

        proc = self.proc_managers.get(instance_id)
        state = "stopped"
        in_game = "offline"
        uptime_seconds = 0
        pid = None
        player = meta.get("player", meta.get("login", instance_id))

        if proc is not None:
            status = proc.get_status()
            state = status.get("state", "stopped")
            in_game = status.get("in_game", "offline")
            uptime_seconds = status.get("uptime_seconds", 0)
            pid = status.get("pid")
            if state in ("running", "starting", "online") or in_game == "online":
                player = status.get("player") or player
            mode = proc.mode
        else:
            status = {}
            mode = _normalize_mode(meta.get("mode") or meta.get("engine") or "afk")

        server_host, server_port = self._saved_server_address(meta)

        return InstanceInfo(
            id=instance_id,
            name=meta.get("name", instance_id),
            server_host=server_host,
            server_port=server_port,
            target_server=_format_server_address(server_host, server_port),
            account_type=meta.get("account_type", "microsoft"),
            login=meta.get("login", ""),
            player=player,
            has_pin=bool(meta.get("pin_hash")),
            state=state,
            in_game=in_game,
            uptime_seconds=uptime_seconds,
            pid=pid,
            engine=mode,
            vending_coords=meta.get("vending_coords"),
            mode=mode,
            dimension=status.get("dimension", 0),
            free_slots=status.get("free_slots", 36),
            desired_online=status.get("desired_online", False),
            pending_auth=status.get("pending_auth"),
            auth_server_url=meta.get("auth_server_url", ""),
            quest_choice_preset_id=meta.get("quest_choice_preset_id") or None,
            proxy_alias=str(meta.get("proxy_alias", "") or ""),
            player_uuid=str(
                status.get("player_uuid")
                or getattr(proc, "player_uuid", "")
                or meta.get("player_uuid", "")
                or ""
            ),
        )

    def get_instance(self, instance_id: str) -> Optional[GtnhClient]:
        return self.proc_managers.get(instance_id)

    async def switch_instance_mode(self, instance_id: str, mode: str) -> Optional[dict[str, Any]]:
        norm_mode = _normalize_mode(mode)
        expected_proc = self.get_instance(instance_id)
        async with self.get_instance_lock(instance_id):
            meta = self.instances_meta.get(instance_id)
            proc = self.proc_managers.get(instance_id)
            if meta is None or proc is None or proc is not expected_proc:
                return None
            result = await proc.set_mode(norm_mode)
            meta.update(mode=norm_mode, engine=norm_mode)
            self._save_meta(strict=True)
            info = self.get_instance_info(instance_id)
            assert info is not None
            return {**result, "instance": info.to_dict()}

    def _instance_data_dir(self, instance_id: str) -> str:
        return self.base_dir if instance_id == "default" else self._safe_instance_dir(instance_id)

    def get_instance_config(self, instance_id: str, config_mgr: Any) -> Optional[Dict[str, Any]]:
        meta = self.instances_meta.get(instance_id)
        if meta is None:
            return None
        global_config = (config_mgr or self.cfg_manager) if instance_id == "default" else None
        if global_config is not None:
            return global_config.get_afk_settings()
        cfg = self._load_instance_afk_config(self._instance_data_dir(instance_id), meta)
        return {**cfg, "watchdog_enabled": bool(meta.get("watchdog_enabled", cfg["auto_relog"]["enabled"]))}

    def update_instance_config(
        self, instance_id: str, settings: Dict[str, Any], config_mgr: Any
    ) -> Optional[Dict[str, Any]]:
        meta = self.instances_meta.get(instance_id)
        if meta is None:
            return None

        global_config = (config_mgr or self.cfg_manager) if instance_id == "default" else None
        if global_config is not None:
            if global_config is not self.cfg_manager:
                self.attach_config_manager(global_config)
            updated = global_config.update_afk_settings(settings)
        else:
            current = self.get_instance_config(instance_id, None)
            updated = _apply_afk_settings(current, settings)
            self._save_instance_afk_config(self._instance_data_dir(instance_id), updated)
            meta["watchdog_enabled"] = updated["watchdog_enabled"]
            self._save_meta(strict=True)
        proc = self.proc_managers.get(instance_id)
        if isinstance(proc, GtnhClient):
            proc.afk.update_config(updated)
        return updated

    def create_instance(
        self,
        instance_id: str,
        name: str,
        server_host: Optional[str] = None,
        server_port: Optional[int] = None,
        account_type: str = "yggdrasil",
        login: str = "",
        password: str = "",
        pin: Optional[str] = None,
        auth_server_url: Optional[str] = None,
        engine: str = "afk",
        vending_coords: Optional[Dict[str, Any]] = None,
        mode: Optional[str] = None,
        proxy_alias: str = "",
        *,
        _pin_hash: Optional[str] = None,
    ) -> InstanceInfo:
        if instance_id == "default":
            raise ValueError("Cannot overwrite default instance")
        if any(existing.lower() == instance_id.lower() for existing in self.instances_meta):
            raise ValueError(f"Instance '{instance_id}' already exists")
        inst_dir = self._safe_instance_dir(instance_id)
        if account_type not in VALID_ACCOUNT_TYPES:
            raise ValueError(f"Unsupported account_type: {account_type}")
        norm_mode = _normalize_mode(mode if mode is not None else engine)
        norm_coords = self._normalize_vending_coords(vending_coords)
        norm_proxy_alias = validate_proxy_alias(proxy_alias)
        default_port = 25565
        if server_host is None:
            server_host, default_port = parse_server_address(self.default_server)
        server_host, port_num = parse_server_address(server_host, default_port if server_port is None else server_port)
        auth_server_url = resolve_auth_server_url(account_type, auth_server_url)

        try:
            os.makedirs(inst_dir, exist_ok=False)
        except FileExistsError:
            raise ValueError(f"Instance directory for '{instance_id}' already exists")

        try:
            effective_login = login.strip()
            if account_type == "microsoft" and not effective_login:
                effective_login = instance_id

            if password:
                self._write_instance_password(inst_dir, password)
            initial_afk = deepcopy(DEFAULT_AFK_CONFIG)
            initial_afk["auto_relog"]["enabled"] = self.default_auto_restart
            afk_cfg = self._save_instance_afk_config(inst_dir, initial_afk)

            player_name = effective_login if effective_login else name
            meta = {
                "id": instance_id,
                "name": name,
                "server_host": server_host,
                "server_port": port_num,
                "account_type": account_type,
                "login": effective_login,
                "player": player_name,
                "pin_hash": _pin_hash if _pin_hash is not None else self._hash_pin(pin),
                "watchdog_enabled": afk_cfg["auto_relog"]["enabled"],
                "auth_server_url": auth_server_url if account_type == "yggdrasil" else "",
                "mode": norm_mode,
                "engine": norm_mode,
                "vending_coords": norm_coords,
                "proxy_alias": norm_proxy_alias,
            }
            proc = self._build_engine_manager(instance_id, meta, inst_dir, password=password)
            self.instances_meta[instance_id] = meta
            self.proc_managers[instance_id] = proc
            info = self.get_instance_info(instance_id)
            assert info is not None
            self._save_meta(strict=True)
            return info
        except Exception:
            self.instances_meta.pop(instance_id, None)
            proc = self.proc_managers.pop(instance_id, None)
            if proc is not None:
                proc.release_shared_data()
            shutil.rmtree(inst_dir, ignore_errors=True)
            raise

    async def create_instance_async(self, *, pin: Optional[str] = None, **settings: Any) -> InstanceInfo:
        pin_hash = await asyncio.to_thread(self._hash_pin, pin) if pin else None
        return self.create_instance(**settings, _pin_hash=pin_hash)

    async def update_instance_async(
        self,
        instance_id: str,
        *,
        name: Optional[str] = None,
        server_host: Optional[str] = None,
        server_port: Optional[int] = None,
        account_type: Optional[str] = None,
        login: Optional[str] = None,
        password: Optional[str] = None,
        auth_server_url: Optional[str] = None,
        new_pin: Optional[str] = None,
        clear_pin: bool = False,
        reset_vending_on_server_change: bool = True,
        reconnect: bool = False,
        proxy_alias: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if new_pin is not None and str(new_pin).strip():
            clean_new_pin = str(new_pin).strip()
            if len(clean_new_pin) < 4 or len(clean_new_pin) > 16 or "\n" in clean_new_pin or "\r" in clean_new_pin:
                raise ValueError("PIN must be 4-16 characters")
            hashed_new_pin: Optional[str] = await asyncio.to_thread(self._hash_pin, clean_new_pin)
        else:
            clean_new_pin = None
            hashed_new_pin = None

        async with self.get_instance_lock(instance_id):
            meta = self.instances_meta.get(instance_id)
            proc = self.proc_managers.get(instance_id)
            if meta is None or proc is None:
                return None

            inst_dir = self._instance_data_dir(instance_id)
            old_host, old_port = self._saved_server_address(meta)
            old_account = str(meta.get("account_type", "microsoft")).lower()
            old_login = str(meta.get("login", ""))
            old_auth_url = str(meta.get("auth_server_url", ""))
            old_proxy_alias = str(meta.get("proxy_alias", "") or "")
            next_proxy_alias = old_proxy_alias if proxy_alias is None else validate_proxy_alias(proxy_alias)

            next_name = meta.get("name", instance_id) if name is None else str(name).strip()
            if not next_name:
                raise ValueError("Instance name is required")

            if server_host is not None or server_port is not None:
                raw_host = old_host if server_host is None else str(server_host)
                raw_port: Any = old_port if server_port is None else server_port
                next_host, next_port = parse_server_address(raw_host, raw_port)
            else:
                next_host, next_port = old_host, old_port

            next_account = old_account if account_type is None else str(account_type).lower().strip()
            if next_account not in VALID_ACCOUNT_TYPES:
                raise ValueError(f"Unsupported account_type: {next_account}")

            next_login = old_login if login is None else str(login).strip()
            if next_account != "microsoft" and not next_login:
                raise ValueError("Login is required for non-Microsoft accounts")
            if next_account == "microsoft" and not next_login:
                next_login = instance_id

            if next_account == "yggdrasil":
                candidate_url = old_auth_url if auth_server_url is None else str(auth_server_url)
                next_auth_url = resolve_auth_server_url(next_account, candidate_url)
            else:
                next_auth_url = ""

            provided_password = None if password is None or password == "" else str(password)
            existing_password = self._read_instance_password(inst_dir) or getattr(proc, "_password", "")
            if next_account == "yggdrasil" and not provided_password and not existing_password:
                raise ValueError("Password is required for Yggdrasil accounts")

            server_changed = (next_host.strip().lower(), int(next_port)) != (old_host.strip().lower(), int(old_port))
            auth_changed = (
                next_account != old_account
                or next_login != old_login
                or provided_password is not None
                or next_auth_url != old_auth_url
            )
            connection_changed = server_changed or auth_changed or (next_proxy_alias != old_proxy_alias)
            clear_ms_token = (
                (old_account == "microsoft" and next_account != "microsoft")
                or (next_account == "microsoft" and next_login != old_login)
            )

            was_running = bool(
                getattr(proc, "desired_online", False)
                or proc.get_status().get("state") in ("running", "starting", "online")
            )
            reconnected = False
            if connection_changed and was_running and reconnect:
                await proc.stop()

            prev_meta = deepcopy(meta)
            vending_reset = False
            try:
                if provided_password is not None:
                    self._write_instance_password(inst_dir, provided_password)

                meta["name"] = next_name
                meta["server_host"] = next_host
                meta["server_port"] = next_port
                meta["account_type"] = next_account
                meta["login"] = next_login
                meta["auth_server_url"] = next_auth_url
                meta["proxy_alias"] = next_proxy_alias
                if auth_changed:
                    meta["player"] = next_login or next_name
                    meta["player_uuid"] = ""
                    invalidate_avatar_cache(inst_dir)

                if clear_pin:
                    meta["pin_hash"] = None
                elif hashed_new_pin is not None:
                    meta["pin_hash"] = hashed_new_pin

                if server_changed and reset_vending_on_server_change:
                    meta["vending_coords"] = None
                    vending_reset = True
                    if hasattr(proc, "vending"):
                        paused = {**proc.vending.auto_buy_config, "enabled": False}
                        _write_json_atomic(self._vending_auto_buy_path(instance_id), paused)

                self._save_meta(strict=True)
            except Exception:
                meta.clear()
                meta.update(prev_meta)
                raise

            if isinstance(proc, GtnhClient):
                proc.apply_connection_settings(
                    server_host=next_host,
                    server_port=next_port,
                    account_type=next_account,
                    login=next_login,
                    password=provided_password,
                    authlib_server=next_auth_url,
                    player=meta["player"] if auth_changed else None,
                    reset_vending=vending_reset,
                    clear_ms_token=clear_ms_token,
                    proxy_alias=next_proxy_alias,
                )

            if connection_changed and was_running and reconnect:
                reconnected = bool(await proc.start())

            info = self.get_instance_info(instance_id)
            assert info is not None
            return {
                "instance": info.to_dict(),
                "reconnected": reconnected,
                "restart_required": bool(connection_changed and was_running and not reconnect),
                "vending_reset": vending_reset,
                "pin_changed": bool(clear_pin or clean_new_pin is not None),
            }

    def update_vending_coords(self, instance_id: str, coords: Dict[str, Any]) -> Optional[Dict[str, int]]:
        if instance_id not in self.instances_meta:
            return None

        norm = self._normalize_vending_coords(coords)
        prev = self.instances_meta[instance_id].get("vending_coords")
        self.instances_meta[instance_id]["vending_coords"] = norm
        try:
            self._save_meta(strict=True)
        except Exception:
            self.instances_meta[instance_id]["vending_coords"] = prev
            raise

        proc = self.proc_managers.get(instance_id)
        if norm is not None and hasattr(proc, "vending"):
            proc.vending.set_coords(**norm)
        return norm

    def _vending_auto_buy_path(self, instance_id: str) -> str:
        return os.path.join(self._instance_data_dir(instance_id), "vending_auto_buy.json")

    def _restore_vending_auto_buy_config(self, instance_id: str, client: GtnhClient) -> None:
        cfg = _read_json_object(self._vending_auto_buy_path(instance_id))
        if cfg is not None:
            client.vending.set_auto_buy_config(cfg)

    def get_vending_auto_buy_config(self, instance_id: str) -> Optional[dict]:
        if instance_id not in self.instances_meta:
            return None
        return normalize_auto_buy_config(_read_json_object(self._vending_auto_buy_path(instance_id)))

    def update_vending_auto_buy_config(self, instance_id: str, raw: dict) -> Optional[dict]:
        if instance_id not in self.instances_meta:
            return None

        normalized = normalize_auto_buy_config(raw)
        _write_json_atomic(self._vending_auto_buy_path(instance_id), normalized)

        proc = self.proc_managers.get(instance_id)
        if isinstance(proc, GtnhClient) and getattr(proc, "vending", None) is not None:
            proc.vending.set_auto_buy_config(normalized)
        return normalized

    def get_quest_choice_preset_id(self, instance_id: str) -> Optional[str]:
        meta = self.instances_meta.get(instance_id)
        if not meta:
            return None
        value = meta.get("quest_choice_preset_id")
        return str(value) if isinstance(value, str) and value.strip() else None

    def set_quest_choice_preset_id(self, instance_id: str, preset_id: Optional[str]) -> bool:
        if instance_id not in self.instances_meta:
            return False
        clean = str(preset_id).strip() if isinstance(preset_id, str) and preset_id.strip() else None
        prev = self.instances_meta[instance_id].get("quest_choice_preset_id")
        self.instances_meta[instance_id]["quest_choice_preset_id"] = clean
        try:
            self._save_meta(strict=True)
        except Exception:
            self.instances_meta[instance_id]["quest_choice_preset_id"] = prev
            raise
        return True

    def clear_deleted_choice_preset(self, preset_id: str) -> list[str]:
        affected: list[str] = []
        previous: dict[str, Any] = {}
        for inst_id, meta in self.instances_meta.items():
            if meta.get("quest_choice_preset_id") == preset_id:
                previous[inst_id] = meta.get("quest_choice_preset_id")
                meta["quest_choice_preset_id"] = None
                affected.append(inst_id)
        if affected:
            try:
                self._save_meta(strict=True)
            except Exception:
                for inst_id, old in previous.items():
                    self.instances_meta[inst_id]["quest_choice_preset_id"] = old
                raise
        return affected

    def verify_pin(self, instance_id: str, pin: Optional[str]) -> bool:
        meta = self.instances_meta.get(instance_id)
        if not meta:
            return False
        expected_hash = meta.get("pin_hash")
        if not expected_hash:
            return True
        clean_pin = str(pin).strip() if pin else ""
        return bool(clean_pin) and _verify_secret(clean_pin, expected_hash)

    async def delete_instance_async(self, instance_id: str, *, expected_meta: Optional[dict] = None) -> bool:
        if instance_id == "default":
            return False

        async with self.get_instance_lock(instance_id):
            meta = self.instances_meta.get(instance_id)
            if meta is None or (expected_meta is not None and meta is not expected_meta):
                return False

            inst_dir = self._safe_instance_dir(instance_id)
            proc = self.proc_managers.get(instance_id)
            if proc is not None:
                await proc.stop()

            # A failed metadata write must leave the directory available to the saved instance.
            del self.instances_meta[instance_id]
            try:
                self._save_meta(strict=True)
            except Exception:
                self.instances_meta[instance_id] = meta
                raise
            self.proc_managers.pop(instance_id, None)

            try:
                if os.path.exists(inst_dir):
                    for attempt in range(6):
                        try:
                            shutil.rmtree(inst_dir)
                            break
                        except FileNotFoundError:
                            break
                        except OSError:
                            if attempt < 5:
                                await asyncio.sleep(0.05)
                return not os.path.exists(inst_dir)
            finally:
                if os.path.exists(inst_dir):
                    self.instances_meta[instance_id] = meta
                    if proc is not None:
                        self.proc_managers[instance_id] = proc
                    self._save_meta(strict=True)

    def delete_instance(self, instance_id: str) -> bool:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.delete_instance_async(instance_id))
        raise RuntimeError("Use delete_instance_async from an event loop")

    async def reload_from_disk_async(self) -> Dict[str, List[str]]:
        """Reload instance metadata, AFK configs, and vending settings after backup restore."""
        loaded_meta = _read_json_object(self.meta_file) or {}
        if "default" not in loaded_meta and "default" in self.instances_meta:
            loaded_meta["default"] = deepcopy(self.instances_meta["default"])

        removed_ids = [
            inst_id for inst_id in list(self.proc_managers.keys())
            if inst_id != "default" and inst_id not in loaded_meta
        ]
        for inst_id in removed_ids:
            proc = self.proc_managers.pop(inst_id, None)
            if proc is not None:
                try:
                    await asyncio.wait_for(proc.stop(), timeout=3.0)
                except Exception:
                    pass
                if callable(getattr(proc, "release_shared_data", None)):
                    try:
                        proc.release_shared_data()
                    except Exception:
                        pass

        self.instances_meta = loaded_meta
        added_ids: List[str] = []
        updated_ids: List[str] = []

        for inst_id, meta in list(self.instances_meta.items()):
            if not isinstance(meta, dict):
                continue
            try:
                mode = "afk" if meta.get("engine") == "mcc" else _normalize_mode(
                    meta.get("mode") or meta.get("engine") or "afk"
                )
                meta["mode"] = mode
                meta["engine"] = mode
                inst_dir = self._instance_data_dir(inst_id)
                os.makedirs(inst_dir, exist_ok=True)
            except Exception as exc:
                print(f"[MultiInstance] Skipped invalid restored instance '{inst_id}': {exc}")
                continue

            proc = self.proc_managers.get(inst_id)
            if proc is None:
                try:
                    self.proc_managers[inst_id] = self._build_engine_manager(inst_id, meta, inst_dir)
                    added_ids.append(inst_id)
                except Exception as exc:
                    print(f"[MultiInstance] Failed to initialize restored instance '{inst_id}': {exc}")
                continue

            if isinstance(proc, GtnhClient):
                if getattr(proc, "mode", "afk") != mode:
                    try:
                        await proc.set_mode(mode)
                    except Exception:
                        pass
                server_host, server_port = self._saved_server_address(meta)
                saved_password = self._read_instance_password(inst_dir)
                proc.apply_connection_settings(
                    server_host=server_host,
                    server_port=server_port,
                    account_type=str(meta.get("account_type", proc.account_type)),
                    login=str(meta.get("login", proc._login_name)),
                    password=saved_password if saved_password else None,
                    authlib_server=str(meta.get("auth_server_url", "")),
                    player=str(meta.get("player") or proc.player),
                    reset_vending=False,
                    clear_ms_token=False,
                )
                if inst_id == "default" and self.cfg_manager is not None:
                    afk_cfg = self.cfg_manager.get_afk_settings()
                else:
                    afk_cfg = self._load_instance_afk_config(inst_dir, meta)
                proc.afk.update_config(afk_cfg)
                if getattr(proc, "vending", None) is not None:
                    coords = meta.get("vending_coords")
                    if isinstance(coords, dict):
                        try:
                            norm = self._normalize_vending_coords(coords)
                            if norm is not None:
                                proc.vending.set_coords(**norm)
                        except ValueError:
                            pass
                    else:
                        proc.vending.coords = None
                    self._restore_vending_auto_buy_config(inst_id, proc)
                if getattr(proc, "waypoints", None) is not None:
                    proc.waypoints.reload()
            updated_ids.append(inst_id)

        return {"added": added_ids, "updated": updated_ids, "removed": removed_ids}

    async def start_many(
        self,
        instance_ids: Optional[Iterable[str]] = None,
        *,
        jitter_min: float = 0.4,
        jitter_max: float = 2.2,
    ) -> Dict[str, bool]:
        """Start multiple instances with staggered random jitter to avoid auth/TCP bursts."""
        low = max(0.0, float(jitter_min))
        high = max(low, float(jitter_max))
        targets = (
            list(instance_ids)
            if instance_ids is not None
            else list(self.proc_managers.keys())
        )
        results: Dict[str, bool] = {}
        cumulative_delay = 0.0
        started_any = False
        for inst_id in targets:
            pm = self.proc_managers.get(inst_id)
            if pm is None:
                results[inst_id] = False
                continue
            delay = 0.0
            if started_any and high > 0.0:
                cumulative_delay += random.uniform(low, high)
                delay = cumulative_delay
            started_any = True
            if isinstance(pm, GtnhClient):
                results[inst_id] = bool(await pm.start(start_delay=delay))
            else:
                if delay > 0.0:
                    await asyncio.sleep(delay)
                results[inst_id] = bool(await pm.start())
        return results

    def close(self) -> None:
        self.shared_store.clear()
        self.catalog.close()
