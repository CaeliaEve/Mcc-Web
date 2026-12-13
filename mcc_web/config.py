import os
import json
import secrets
import hashlib
import hmac
import logging
import re
import math
import tempfile
import time
from copy import deepcopy
from dataclasses import dataclass
from threading import RLock
from typing import Dict, Any, Optional

from mcc_web.gtnh.afk import DEFAULT_AFK_CONFIG, normalize_afk_config
from mcc_web.totp import (
    build_otpauth_uri,
    generate_recovery_codes,
    generate_totp_secret,
    normalize_recovery_code,
    render_qr_svg,
    verify_totp,
)

DEFAULT_RADAR_CONFIG = {
    "enabled": False,
    "interval_seconds": 300,
    "selected_target": "front",
    "anchor": {
        "x": 55.5,
        "y": 37.0,
        "z": -434.5
    },
    "directions": {
        "front": {"name": "正前方装置", "desc": "正前 (北向)", "offset": [0, 0, -1], "face": 3},
        "right": {"name": "正右方装置", "desc": "正右 (东向)", "offset": [1, 0, 0], "face": 4},
        "back":  {"name": "正后方装置", "desc": "正后 (南向)", "offset": [0, 0, 1], "face": 2},
        "left":  {"name": "正左方装置", "desc": "正左 (西向)", "offset": [-1, 0, 0], "face": 5},
        "down":  {"name": "脚底地面装置", "desc": "身下 (地面)", "offset": [0, -1, 0], "face": 1},
        "up":    {"name": "头顶上方装置", "desc": "头上 (顶面)", "offset": [0, 1, 0], "face": 0}
    }
}

DEFAULT_WEB_CONFIG = {
    "port": 8088,
    "password_hash": "",
    "must_change_password": False,
    "tokens": [],
    "watchdog_enabled": True,
    "afk_settings": deepcopy(DEFAULT_AFK_CONFIG),
    "device_keeper": {
        "enabled": False,
        "interval_seconds": 300,
        "target_x": 55,
        "target_y": 37,
        "target_z": -435,
        "auto_close_delay": 1.5,
        "interaction_timeout": 4.0
    },
    "radar": DEFAULT_RADAR_CONFIG
}

TOKEN_LIFETIME = 30 * 86400
MAX_TOKENS = 50
ROOT_USER_ID = "root"
VALID_ROLES = ("admin", "operator", "viewer")
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")


@dataclass(frozen=True)
class AuthPrincipal:
    user_id: str
    username: str
    role: str
    allowed_instances: tuple[str, ...]
    totp_enabled: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def can_write(self) -> bool:
        return self.role in ("admin", "operator")

    def can_access_instance(self, inst_id: str) -> bool:
        if self.is_admin or "*" in self.allowed_instances:
            return True
        return inst_id in self.allowed_instances

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.user_id,
            "username": self.username,
            "role": self.role,
            "allowed_instances": list(self.allowed_instances),
            "totp_enabled": self.totp_enabled,
        }


def _normalize_allowed_instances(raw: Any, role: str) -> list[str]:
    if role == "admin":
        return ["*"]
    if raw is None:
        return ["*"]
    if not isinstance(raw, list):
        raise ValueError("allowed_instances must be a list of instance IDs")
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("allowed_instances entries must be strings")
        val = item.strip()
        if not val:
            continue
        if val == "*":
            return ["*"]
        if val not in cleaned:
            cleaned.append(val)
    return cleaned


def _read_json_object(path: str) -> Optional[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json_atomic(path: str, data: dict[str, Any]) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=directory, prefix=".mcc_", suffix=".tmp", delete=False
        ) as f:
            tmp_path = f.name
            if os.name == "posix":
                os.fchmod(f.fileno(), 0o600)
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _read_legacy_ini(ini_path: str) -> str:
    try:
        with open(ini_path, encoding="utf-8-sig") as f:
            return f.read()
    except (OSError, UnicodeError):
        return ""


# The legacy writer escaped quotes but could leave a literal final backslash.
_INI_STRING = r'"(?:\\.|[^"\\\r\n])*\\?"'
_KEEPER_COORDS = {"target_x": "x", "target_y": "y", "target_z": "z"}
_BLOCK_BOUNDS = {"x": (-2**31, 2**31 - 1), "y": (0, 255), "z": (-2**31, 2**31 - 1)}


def _finite_number(value: Any, field: str) -> int | float:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a finite number")
    if isinstance(value, int):
        return value
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"{field} must be a finite number") from None
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number")
    return number


def _block_coordinate(value: Any, axis: str) -> int | float:
    number = _finite_number(value, axis)
    lower, upper = _BLOCK_BOUNDS[axis]
    if not lower <= number <= upper:
        raise ValueError(f"Block {axis} must be between {lower} and {upper}")
    return number


def _block_keeper_settings(device_keeper: dict) -> dict:
    return {
        field: value
        for key, value in device_keeper.items()
        if (field := _KEEPER_COORDS.get(key, key)) in DEFAULT_AFK_CONFIG["block_keeper"]
    }


def _device_keeper_settings(block_keeper: dict) -> dict:
    legacy_keys = {key: legacy for legacy, key in _KEEPER_COORDS.items()}
    return {legacy_keys.get(key, key): value for key, value in block_keeper.items()}


def _legacy_assignment(content: str, key: str, pattern: str) -> Optional[str]:
    match = re.search(rf"^[ \t]*{key}[ \t]*=[ \t]*({pattern})", content, re.I | re.M)
    return match[1] if match else None


def _legacy_string(value: str) -> str:
    return value[1:-1].replace(r'\"', '"')


def read_legacy_ini_settings(ini_path: str) -> dict[str, Any]:
    """Extract the AFK settings that were explicitly set in a legacy INI."""
    content = _read_legacy_ini(ini_path)
    settings = {}
    for old_name, name in (("AutoRelog", "auto_relog"), ("AntiAFK", "anti_afk")):
        match = re.search(
            rf"^[ \t]*\[ChatBot\.{old_name}\]([^\n]*\n.*?|$)(?=^[ \t]*\[|\Z)",
            content, re.I | re.M | re.S,
        )
        if not match:
            continue
        section = match[1]
        values = settings[name] = {}
        if (enabled := _legacy_assignment(section, "Enabled", r"(?:true|false)\b")) is not None:
            values["enabled"] = enabled.lower() == "true"
        number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
        delay = _legacy_assignment(section, "Delay", rf"\{{[^}}]*\}}|{number}")
        if delay is not None:
            if delay.startswith("{"):
                min_match = re.search(rf"\bmin\s*=\s*({number})", delay, re.I)
                delay = min_match[1] if min_match else None
            if delay is not None:
                values["delay"] = float(delay)
        if name == "auto_relog":
            if (retries := _legacy_assignment(section, "Retries", r"[+-]?\d+")) is not None:
                values["retries"] = int(retries)
            if (ignore := _legacy_assignment(section, "Ignore_Kick_Message", r"(?:true|false)\b")) is not None:
                values["ignore_kick"] = ignore.lower() == "true"
        elif (command := _legacy_assignment(section, "Command", rf"{_INI_STRING}(?=[ \t]*(?:[#;]|$))")) is not None:
            values["command"] = _legacy_string(command)
    return settings


def read_legacy_ini_credentials(ini_path: str) -> dict[str, str]:
    """Read legacy account and server fields without altering the INI."""
    content = _read_legacy_ini(ini_path)
    credentials = {}
    for table, fields in (
        ("Account", {"login": "login", "password": "password"}),
        ("Server", {"host": "server_host", "port": "server_port"}),
    ):
        raw = _legacy_assignment(content, table, rf'\{{(?:{_INI_STRING}|[^"}}])*\}}')
        if raw is not None:
            for match in re.finditer(rf"\b(\w+)\s*=\s*({_INI_STRING}|\d+)(?=\s*[,}}])", raw):
                key = fields.get(match[1].lower())
                if key is not None:
                    value = match[2]
                    credentials[key] = _legacy_string(value) if value.startswith('"') else value
    for old_key, key in (
        ("AccountType", "account_type"), ("AuthServerUrl", "auth_server_url"), ("Password", "password")
    ):
        if key in credentials:
            continue
        value = _legacy_assignment(content, old_key, rf"{_INI_STRING}(?=[ \t]*(?:[#;]|$))")
        if value is not None:
            credentials[key] = _legacy_string(value)
    return credentials


def _merge_afk_sections(base: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    merged = {}
    for section in DEFAULT_AFK_CONFIG:
        original, patch = base.get(section), updates.get(section)
        if isinstance(original, dict) or isinstance(patch, dict):
            merged[section] = {
                **(original if isinstance(original, dict) else {}),
                **(patch if isinstance(patch, dict) else {}),
            }
    return merged


def _apply_afk_settings(base: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    merged = _merge_afk_sections(base, settings)
    if "block_keeper" in settings:
        keeper = settings["block_keeper"]
        if not isinstance(keeper, dict):
            raise ValueError("block_keeper must be a JSON object")
        for axis in _BLOCK_BOUNDS.keys() & keeper.keys():
            merged["block_keeper"][axis] = int(_block_coordinate(keeper[axis], axis))
        for field in ("interval_seconds", "direction", "auto_close_delay", "interaction_timeout"):
            if field in keeper:
                merged["block_keeper"][field] = _finite_number(keeper[field], field)
    relog_update = settings.get("auto_relog")
    has_relog_enabled = isinstance(relog_update, dict) and "enabled" in relog_update
    if "watchdog_enabled" in settings:
        watchdog = bool(settings["watchdog_enabled"])
        if not has_relog_enabled:
            merged.setdefault("auto_relog", {})["enabled"] = watchdog
    elif has_relog_enabled:
        watchdog = bool(relog_update["enabled"])
    else:
        watchdog = bool(base["watchdog_enabled"])
    return {**normalize_afk_config(merged), "watchdog_enabled": watchdog}


def _with_device_keeper(raw: Any, device_keeper: Any) -> dict[str, Any]:
    afk = dict(raw) if isinstance(raw, dict) else {}
    if "block_keeper" not in afk and isinstance(device_keeper, dict):
        afk["block_keeper"] = _block_keeper_settings(device_keeper)
    return afk


def _pbkdf2_digest(secret: str, salt: str, iterations: int) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", secret.encode("utf-8"), salt.encode("utf-8"), iterations
    ).hex()


def _hash_secret(secret: str, salt: Optional[str] = None, iterations: int = 200_000) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    digest = _pbkdf2_digest(secret, salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def _verify_secret(secret: str, stored: Optional[str]) -> bool:
    if not isinstance(stored, str) or not stored:
        return False

    parts = stored.split("$")
    try:
        if len(parts) == 4 and parts[0] == "pbkdf2_sha256":
            _, iterations, salt, digest = parts
            if not re.fullmatch(r"[0-9]+", iterations) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                return False
            candidate = _pbkdf2_digest(secret, salt, int(iterations))
        elif len(parts) == 2:
            salt, digest = parts
            candidate = hashlib.sha256((salt + secret).encode("utf-8")).hexdigest()
        elif len(parts) == 1:
            digest = stored
            candidate = hashlib.sha256(secret.encode("utf-8")).hexdigest()
        else:
            return False
    except (ValueError, OverflowError):
        return False
    return digest.isascii() and hmac.compare_digest(candidate, digest)


def _token_digest(token: str) -> str:
    # HTTP headers may carry surrogate escapes for bytes that were not valid UTF-8.
    return hashlib.sha256(token.encode("utf-8", errors="surrogatepass")).hexdigest()


def _active_tokens(tokens: Any, now: float) -> list[dict]:
    active = []
    for entry in tokens if isinstance(tokens, list) else []:
        if isinstance(entry, str) and entry:
            # Give existing sessions one normal lifetime from the time of migration.
            active.append({"hash": _token_digest(entry), "expires_at": now + TOKEN_LIFETIME})
        elif isinstance(entry, dict):
            digest, expiry = entry.get("hash"), entry.get("expires_at")
            if (
                isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
                and isinstance(expiry, (int, float)) and now < expiry < math.inf
            ):
                rec: dict[str, Any] = {"hash": digest, "expires_at": expiry}
                uid = entry.get("user_id")
                if isinstance(uid, str) and uid and uid != ROOT_USER_ID:
                    rec["user_id"] = uid
                active.append(rec)
    return active[-MAX_TOKENS:]


class ConfigManager:
    def __init__(
        self,
        web_config_path: str = "/opt/mcc/web_config.json",
        ini_path: Optional[str] = None,
    ):
        self.web_config_path = web_config_path
        self.ini_path = ini_path
        self.generated_initial_password: str | None = None
        self._write_lock = RLock()
        self._default_afk_path: str | None = None
        self._pending_totp: dict[str, tuple[str, float]] = {}
        self.data = self._load_web_config()

    def _hash_pw(self, password: str, salt: Optional[str] = None, iterations: int = 200_000) -> str:
        return _hash_secret(password, salt, iterations)

    def _load_web_config(self) -> Dict[str, Any]:
        cfg = _read_json_object(self.web_config_path)
        is_new = cfg is None
        cfg = cfg or {}
        original = deepcopy(cfg)
        migrate_afk = "afk_settings" not in cfg
        for key, default in DEFAULT_WEB_CONFIG.items():
            if key == "afk_settings":
                continue
            if key not in cfg:
                cfg[key] = deepcopy(default)
            elif isinstance(default, dict) and isinstance(cfg[key], dict):
                for subkey, value in default.items():
                    if subkey not in cfg[key]:
                        cfg[key][subkey] = deepcopy(value)
        if migrate_afk:
            legacy = read_legacy_ini_settings(self.ini_path) if self.ini_path else {}
            afk = _with_device_keeper(legacy, cfg.get("device_keeper"))
            afk.setdefault("auto_relog", {}).setdefault("enabled", cfg["watchdog_enabled"])
            cfg["afk_settings"] = normalize_afk_config(afk)
        if is_new:
            initial_password = os.environ.get("MCC_INITIAL_PASSWORD", "").strip()
            if not initial_password:
                self.generated_initial_password = initial_password = secrets.token_urlsafe(12)
            cfg["password_hash"] = self._hash_pw(initial_password)
            cfg["must_change_password"] = self.generated_initial_password is not None
        cfg["tokens"] = _active_tokens(cfg["tokens"], time.time())
        if cfg != original:
            self._save_web_config(cfg)
        if self.generated_initial_password is not None:
            logging.getLogger(__name__).warning(
                "MCC_INITIAL_PASSWORD is unset or blank. Sign in with this one-time password "
                "and change it immediately: %s", self.generated_initial_password,
            )
        return cfg

    def _save_web_config(self, cfg: Optional[Dict[str, Any]] = None):
        _write_json_atomic(self.web_config_path, self.data if cfg is None else cfg)

    def _commit(self, **updates: Any) -> None:
        self._save_web_config({**self.data, **updates})
        self.data.update(updates)

    def set_password(self, password: str, *, expected_password_hash: Optional[str] = None) -> bool:
        password_hash = self._hash_pw(password)
        with self._write_lock:
            if expected_password_hash is not None and expected_password_hash != self.data.get("password_hash"):
                return False
            self._commit(password_hash=password_hash, must_change_password=False, tokens=[])
            self.generated_initial_password = None
            return True

    def verify_password(self, password: str) -> bool:
        return _verify_secret(password, self.data.get("password_hash"))

    def _raw_users(self) -> list[dict[str, Any]]:
        raw = self.data.get("users")
        return [u for u in raw if isinstance(u, dict)] if isinstance(raw, list) else []

    def _find_user_record(self, user_id: str) -> Optional[dict[str, Any]]:
        for entry in self._raw_users():
            if entry.get("id") == user_id:
                return entry
        return None

    def _principal_for_user_id(self, user_id: str) -> Optional[AuthPrincipal]:
        if not user_id or user_id == ROOT_USER_ID:
            totp_cfg = self.data.get("totp")
            return AuthPrincipal(
                user_id=ROOT_USER_ID,
                username="admin",
                role="admin",
                allowed_instances=("*",),
                totp_enabled=bool(isinstance(totp_cfg, dict) and totp_cfg.get("enabled")),
            )
        user = self._find_user_record(user_id)
        if user is None or user.get("disabled") is True:
            return None
        role = str(user.get("role", "viewer"))
        if role not in VALID_ROLES:
            role = "viewer"
        allowed = tuple(
            ["*"] if role == "admin" else [str(x) for x in (user.get("allowed_instances") or []) if isinstance(x, str)]
        )
        totp_cfg = user.get("totp")
        return AuthPrincipal(
            user_id=str(user["id"]),
            username=str(user.get("username", user["id"])),
            role=role,
            allowed_instances=allowed,
            totp_enabled=bool(isinstance(totp_cfg, dict) and totp_cfg.get("enabled")),
        )

    def has_multi_users(self) -> bool:
        return bool(self._raw_users())

    def get_principal(self, user_id: str) -> Optional[AuthPrincipal]:
        with self._write_lock:
            return self._principal_for_user_id(user_id)

    def authenticate_user(self, username: Optional[str], password: str) -> Optional[AuthPrincipal]:
        """Verify credentials for root admin (empty/'admin') or a configured team sub-user."""
        clean_name = (username or "").strip()
        with self._write_lock:
            users = self._raw_users()
            if clean_name:
                for entry in users:
                    if str(entry.get("username", "")).casefold() == clean_name.casefold():
                        if entry.get("disabled") is True:
                            return None
                        stored_hash = entry.get("password_hash")
                        user_id = str(entry["id"])
                        break
                else:
                    if clean_name.casefold() != "admin":
                        return None
                    stored_hash = self.data.get("password_hash")
                    user_id = ROOT_USER_ID
            else:
                stored_hash = self.data.get("password_hash")
                user_id = ROOT_USER_ID
        if user_id == ROOT_USER_ID:
            if not self.verify_password(password):
                return None
        elif not _verify_secret(password, stored_hash):
            return None
        with self._write_lock:
            return self._principal_for_user_id(user_id)

    def verify_user_password(self, user_id: str, password: str) -> bool:
        if not user_id or user_id == ROOT_USER_ID:
            return self.verify_password(password)
        with self._write_lock:
            user = self._find_user_record(user_id)
            stored = user.get("password_hash") if user and user.get("disabled") is not True else None
        return _verify_secret(password, stored)

    def set_user_password(self, user_id: str, new_password: str) -> bool:
        if not user_id or user_id == ROOT_USER_ID:
            return self.set_password(new_password)
        new_hash = self._hash_pw(new_password)
        with self._write_lock:
            users = deepcopy(self._raw_users())
            updated = False
            for entry in users:
                if entry.get("id") == user_id:
                    entry["password_hash"] = new_hash
                    updated = True
                    break
            if not updated:
                return False
            tokens = [
                t for t in _active_tokens(self.data.get("tokens"), time.time())
                if t.get("user_id", ROOT_USER_ID) != user_id
            ]
            self._commit(users=users, tokens=tokens)
            return True

    def create_token(
        self,
        *,
        expected_password_hash: Optional[str] = None,
        user_id: str = ROOT_USER_ID,
    ) -> Optional[str]:
        with self._write_lock:
            if expected_password_hash is not None and expected_password_hash != self.data.get("password_hash"):
                return None
            if user_id != ROOT_USER_ID and self._principal_for_user_id(user_id) is None:
                return None
            token = secrets.token_hex(24)
            now = time.time()
            tokens = _active_tokens(self.data.get("tokens"), now)
            entry: dict[str, Any] = {"hash": _token_digest(token), "expires_at": now + TOKEN_LIFETIME}
            if user_id and user_id != ROOT_USER_ID:
                entry["user_id"] = user_id
            tokens.append(entry)
            self._commit(tokens=tokens[-MAX_TOKENS:])
            return token

    def resolve_token(self, token: str) -> Optional[AuthPrincipal]:
        with self._write_lock:
            tokens = _active_tokens(self.data.get("tokens"), time.time())
            if tokens != self.data.get("tokens"):
                self._commit(tokens=tokens)
            if not token:
                return None
            digest = _token_digest(token)
            for entry in tokens:
                if hmac.compare_digest(digest, entry["hash"]):
                    return self._principal_for_user_id(str(entry.get("user_id") or ROOT_USER_ID))
            return None

    def validate_token(self, token: str) -> bool:
        return self.resolve_token(token) is not None

    def revoke_user_tokens(self, user_id: str) -> int:
        with self._write_lock:
            tokens = _active_tokens(self.data.get("tokens"), time.time())
            remaining = [t for t in tokens if t.get("user_id", ROOT_USER_ID) != user_id]
            removed = len(tokens) - len(remaining)
            if remaining != self.data.get("tokens"):
                self._commit(tokens=remaining)
            return removed

    def list_users(self) -> list[dict[str, Any]]:
        with self._write_lock:
            out: list[dict[str, Any]] = []
            for entry in self._raw_users():
                totp_cfg = entry.get("totp")
                out.append({
                    "id": str(entry.get("id", "")),
                    "username": str(entry.get("username", "")),
                    "role": str(entry.get("role", "viewer")),
                    "allowed_instances": list(entry.get("allowed_instances") or []),
                    "disabled": bool(entry.get("disabled", False)),
                    "totp_enabled": bool(isinstance(totp_cfg, dict) and totp_cfg.get("enabled")),
                    "created_at": entry.get("created_at"),
                })
            return out

    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: str = "viewer",
        allowed_instances: Any = None,
    ) -> dict[str, Any]:
        if not isinstance(username, str) or not USERNAME_PATTERN.fullmatch(username.strip()):
            raise ValueError("username must be 2-32 chars of [A-Za-z0-9_.-]")
        clean_user = username.strip()
        if clean_user.casefold() == "admin":
            raise ValueError("Username 'admin' is reserved for the root account")
        if not isinstance(password, str) or not 8 <= len(password) <= 128:
            raise ValueError("password must be 8-128 characters")
        if not isinstance(role, str) or role not in VALID_ROLES:
            raise ValueError(f"role must be one of {', '.join(VALID_ROLES)}")
        norm_allowed = _normalize_allowed_instances(allowed_instances, role)
        pw_hash = self._hash_pw(password)
        with self._write_lock:
            users = deepcopy(self._raw_users())
            if any(str(u.get("username", "")).casefold() == clean_user.casefold() for u in users):
                raise ValueError(f"User '{clean_user}' already exists")
            user_id = f"u_{secrets.token_hex(6)}"
            record = {
                "id": user_id,
                "username": clean_user,
                "role": role,
                "password_hash": pw_hash,
                "allowed_instances": norm_allowed,
                "disabled": False,
                "totp": None,
                "created_at": round(time.time(), 3),
            }
            users.append(record)
            self._commit(users=users)
            return {
                "id": user_id,
                "username": clean_user,
                "role": role,
                "allowed_instances": norm_allowed,
                "disabled": False,
                "totp_enabled": False,
                "created_at": record["created_at"],
            }

    def update_user(
        self,
        user_id: str,
        *,
        role: Optional[str] = None,
        allowed_instances: Any = None,
        disabled: Optional[bool] = None,
        password: Optional[str] = None,
        reset_totp: bool = False,
    ) -> Optional[dict[str, Any]]:
        if role is not None and (not isinstance(role, str) or role not in VALID_ROLES):
            raise ValueError(f"role must be one of {', '.join(VALID_ROLES)}")
        if password is not None:
            if not isinstance(password, str) or not 8 <= len(password) <= 128:
                raise ValueError("password must be 8-128 characters")
            new_pw_hash = self._hash_pw(password)
        else:
            new_pw_hash = None
        with self._write_lock:
            users = deepcopy(self._raw_users())
            target = next((u for u in users if u.get("id") == user_id), None)
            if target is None:
                return None
            next_role = role if role is not None else str(target.get("role", "viewer"))
            target["role"] = next_role
            if allowed_instances is not None or next_role == "admin":
                target["allowed_instances"] = _normalize_allowed_instances(
                    allowed_instances if allowed_instances is not None else target.get("allowed_instances"),
                    next_role,
                )
            if disabled is not None:
                target["disabled"] = bool(disabled)
            if new_pw_hash is not None:
                target["password_hash"] = new_pw_hash
            if reset_totp:
                target["totp"] = None
                self._pending_totp.pop(user_id, None)
            tokens = _active_tokens(self.data.get("tokens"), time.time())
            if target.get("disabled") is True or new_pw_hash is not None:
                tokens = [t for t in tokens if t.get("user_id", ROOT_USER_ID) != user_id]
            self._commit(users=users, tokens=tokens)
            totp_cfg = target.get("totp")
            return {
                "id": str(target["id"]),
                "username": str(target["username"]),
                "role": str(target["role"]),
                "allowed_instances": list(target.get("allowed_instances") or []),
                "disabled": bool(target.get("disabled", False)),
                "totp_enabled": bool(isinstance(totp_cfg, dict) and totp_cfg.get("enabled")),
                "created_at": target.get("created_at"),
            }

    def delete_user(self, user_id: str) -> bool:
        if not user_id or user_id == ROOT_USER_ID:
            return False
        with self._write_lock:
            users = self._raw_users()
            remaining_users = [u for u in users if u.get("id") != user_id]
            if len(remaining_users) == len(users):
                return False
            self._pending_totp.pop(user_id, None)
            tokens = [
                t for t in _active_tokens(self.data.get("tokens"), time.time())
                if t.get("user_id", ROOT_USER_ID) != user_id
            ]
            self._commit(users=remaining_users, tokens=tokens)
            return True

    def _get_totp_record_locked(self, user_id: str) -> Optional[dict[str, Any]]:
        if not user_id or user_id == ROOT_USER_ID:
            rec = self.data.get("totp")
            return rec if isinstance(rec, dict) else None
        user = self._find_user_record(user_id)
        if user is None:
            return None
        rec = user.get("totp")
        return rec if isinstance(rec, dict) else None

    def _set_totp_record_locked(self, user_id: str, totp_record: Optional[dict[str, Any]]) -> bool:
        if not user_id or user_id == ROOT_USER_ID:
            self._commit(totp=totp_record)
            return True
        users = deepcopy(self._raw_users())
        for entry in users:
            if entry.get("id") == user_id:
                entry["totp"] = totp_record
                self._commit(users=users)
                return True
        return False

    def get_totp_status(self, user_id: str) -> dict[str, Any]:
        with self._write_lock:
            rec = self._get_totp_record_locked(user_id)
            enabled = bool(rec and rec.get("enabled"))
            remaining = len(rec.get("recovery_hashes") or []) if enabled and rec else 0
            return {"enabled": enabled, "recovery_codes_remaining": remaining}

    def begin_totp_setup(self, user_id: str, *, issuer: str = "MCC-web") -> Optional[dict[str, Any]]:
        with self._write_lock:
            principal = self._principal_for_user_id(user_id)
            if principal is None:
                return None
            secret = generate_totp_secret()
            self._pending_totp[user_id] = (secret, time.time() + 600.0)
            uri = build_otpauth_uri(secret, principal.username, issuer=issuer)
            svg = render_qr_svg(uri)
            return {
                "secret": secret,
                "otpauth_uri": uri,
                "qr_svg": svg,
                "account": principal.username,
            }

    def enable_totp(self, user_id: str, code: str) -> Optional[list[str]]:
        with self._write_lock:
            pending = self._pending_totp.get(user_id)
            if pending is None:
                return None
            secret, expires_at = pending
            if time.time() > expires_at:
                self._pending_totp.pop(user_id, None)
                return None
            ok, matched_step = verify_totp(secret, code)
            if not ok or matched_step is None:
                return None
            recovery_codes = generate_recovery_codes(8)
            recovery_hashes = [self._hash_pw(normalize_recovery_code(c)) for c in recovery_codes]
            record = {
                "enabled": True,
                "secret": secret,
                "last_step": matched_step,
                "recovery_hashes": recovery_hashes,
            }
            if not self._set_totp_record_locked(user_id, record):
                return None
            self._pending_totp.pop(user_id, None)
            return recovery_codes

    def verify_user_totp_or_recovery(self, user_id: str, code: str) -> bool:
        with self._write_lock:
            rec = deepcopy(self._get_totp_record_locked(user_id))
            if not rec or not rec.get("enabled") or not rec.get("secret"):
                return False
            secret = str(rec["secret"])
            last_step = rec.get("last_step")
            last_step_int = int(last_step) if isinstance(last_step, int) and not isinstance(last_step, bool) else None
            ok, matched_step = verify_totp(secret, code, last_verified_step=last_step_int)
            if ok and matched_step is not None:
                rec["last_step"] = matched_step
                self._set_totp_record_locked(user_id, rec)
                return True
            norm_recovery = normalize_recovery_code(code)
            hashes = list(rec.get("recovery_hashes") or [])
        # Verify PBKDF2 recovery codes outside lock, then atomically consume under lock.
        matched_hash: Optional[str] = None
        if len(norm_recovery) >= 8:
            for stored in hashes:
                if _verify_secret(norm_recovery, stored):
                    matched_hash = stored
                    break
        if matched_hash is None:
            return False
        with self._write_lock:
            rec = deepcopy(self._get_totp_record_locked(user_id))
            if not rec or not rec.get("enabled"):
                return False
            current_hashes = list(rec.get("recovery_hashes") or [])
            if matched_hash not in current_hashes:
                return False
            current_hashes.remove(matched_hash)
            rec["recovery_hashes"] = current_hashes
            self._set_totp_record_locked(user_id, rec)
            return True

    def disable_totp(self, user_id: str) -> bool:
        with self._write_lock:
            self._pending_totp.pop(user_id, None)
            return self._set_totp_record_locked(user_id, None)

    def revoke_token(self, token: str) -> bool:
        with self._write_lock:
            tokens = _active_tokens(self.data.get("tokens"), time.time())
            digest = _token_digest(token)
            remaining = [entry for entry in tokens if not hmac.compare_digest(digest, entry["hash"])]
            if remaining != self.data.get("tokens"):
                self._commit(tokens=remaining)
            return len(remaining) < len(tokens)

    def get_device_keeper_config(self) -> Dict[str, Any]:
        return self.data.get("device_keeper", dict(DEFAULT_WEB_CONFIG["device_keeper"]))

    def update_device_keeper_config(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        updated = self.update_afk_settings({"block_keeper": _block_keeper_settings(cfg)})
        return _device_keeper_settings(updated["block_keeper"])

    def get_radar_config(self) -> Dict[str, Any]:
        cfg = self.data.get("radar")
        return cfg if isinstance(cfg, dict) else deepcopy(DEFAULT_RADAR_CONFIG)

    def get_radar_cards(self) -> list:
        return self._radar_cards(self.get_radar_config())

    @staticmethod
    def _radar_cards(cfg: dict) -> list:
        anchor = cfg.get("anchor", DEFAULT_RADAR_CONFIG["anchor"])
        if not isinstance(anchor, dict):
            raise ValueError("anchor must be a JSON object")
        base = [
            math.floor(_block_coordinate(anchor.get(axis, default), axis))
            for axis, default in DEFAULT_RADAR_CONFIG["anchor"].items()
        ]

        selected = cfg.get("selected_target", "front")
        cards = []
        directions = cfg.get("directions", DEFAULT_RADAR_CONFIG["directions"])
        for d_id, d_info in directions.items():
            off = d_info.get("offset", [0, 0, 0])
            card_coords = [coord + delta for coord, delta in zip(base, off)]
            cards.append({
                "id": d_id,
                "name": d_info.get("name", d_id),
                "desc": d_info.get("desc", ""),
                "offset": off,
                "face": int(d_info.get("face", 1)),
                "coords": card_coords,
                "is_selected": (d_id == selected)
            })
        return cards

    def update_radar_config(self, new_cfg: Dict[str, Any]) -> Dict[str, Any]:
        with self._write_lock:
            cfg = deepcopy(self.get_radar_config())
            if "enabled" in new_cfg:
                cfg["enabled"] = bool(new_cfg["enabled"])
            if "interval_seconds" in new_cfg:
                cfg["interval_seconds"] = max(5, int(_finite_number(new_cfg["interval_seconds"], "interval_seconds")))
            if "selected_target" in new_cfg:
                target = new_cfg["selected_target"]
                if not isinstance(target, str) or target not in cfg.get("directions", {}):
                    raise ValueError("Unknown radar direction")
                cfg["selected_target"] = target
            if "anchor" in new_cfg:
                updates = new_cfg["anchor"]
                if not isinstance(updates, dict):
                    raise ValueError("anchor must be a JSON object")
                anchor = cfg.get("anchor")
                cfg["anchor"] = {
                    **(anchor if isinstance(anchor, dict) else DEFAULT_RADAR_CONFIG["anchor"]),
                    **{axis: float(_block_coordinate(updates[axis], axis)) for axis in _BLOCK_BOUNDS if axis in updates},
                }
            if "directions" in new_cfg and isinstance(new_cfg["directions"], dict):
                for d_id, d_val in new_cfg["directions"].items():
                    if d_id in cfg.setdefault("directions", {}) and isinstance(d_val, dict) and "name" in d_val:
                        cfg["directions"][d_id]["name"] = str(d_val["name"]).strip()
            for card in self._radar_cards(cfg):
                if card["is_selected"]:
                    for axis, coord in zip(_BLOCK_BOUNDS, card["coords"]):
                        _block_coordinate(coord, axis)
            self._commit(radar=cfg)
            return cfg

    def get_afk_settings(
        self, config_path: Optional[str] = None, watchdog_enabled: Optional[bool] = None
    ) -> dict[str, Any]:
        raw = _read_json_object(config_path) if config_path is not None else None
        if raw is not None:
            settings = normalize_afk_config(raw)
            watchdog = raw.get("watchdog_enabled", settings["auto_relog"]["enabled"])
        else:
            afk = _with_device_keeper(self.data.get("afk_settings"), self.data.get("device_keeper"))
            settings = normalize_afk_config(afk)
            watchdog = self.data.get("watchdog_enabled", True)
        settings["watchdog_enabled"] = bool(watchdog if watchdog_enabled is None else watchdog_enabled)
        return settings

    def bind_default_afk_config(self, path: str, *, legacy_watchdog: Optional[bool] = None) -> None:
        """Migrate the old default AFK file once, then mirror the authoritative web settings."""
        with self._write_lock:
            saved = _read_json_object(path)
            if self.data.get("default_afk_migrated") is not True:
                current = self.get_afk_settings()
                if saved is not None:
                    current = normalize_afk_config(saved)
                    current["watchdog_enabled"] = bool(saved.get(
                        "watchdog_enabled", current["auto_relog"]["enabled"],
                    ))
                if legacy_watchdog is not None:
                    current["watchdog_enabled"] = bool(legacy_watchdog)
                self._commit_default_afk(current, path, migrated=True)
            else:
                current = self.get_afk_settings()
                if saved != current:
                    _write_json_atomic(path, current)
            self._default_afk_path = os.path.abspath(path)

    def _commit_default_afk(
        self, settings: dict[str, Any], path: Optional[str], *, migrated: bool = False
    ) -> None:
        updates = {
            "afk_settings": {key: settings[key] for key in DEFAULT_AFK_CONFIG},
            "watchdog_enabled": settings["watchdog_enabled"],
            "device_keeper": _device_keeper_settings(settings["block_keeper"]),
        }
        if migrated:
            updates["default_afk_migrated"] = True
        previous = _read_json_object(path) if path is not None else None
        if path is not None:
            _write_json_atomic(path, settings)
        try:
            self._commit(**updates)
        except Exception:
            if path is not None:
                if previous is None:
                    os.unlink(path)
                else:
                    _write_json_atomic(path, previous)
            raise

    def update_afk_settings(
        self, settings: dict[str, Any], config_path: Optional[str] = None, save_watchdog: bool = True
    ) -> dict[str, Any]:
        with self._write_lock:
            if config_path is not None and os.path.abspath(config_path) == self._default_afk_path:
                config_path = None
            current = self.get_afk_settings(config_path)
            updated = _apply_afk_settings(current, settings)
            if config_path is not None:
                _write_json_atomic(config_path, updated)
            else:
                if not save_watchdog:
                    updated["watchdog_enabled"] = current["watchdog_enabled"]
                self._commit_default_afk(updated, self._default_afk_path)
            return updated

    def read_mcc_settings(
        self, ini_path: Optional[str] = None, watchdog_enabled: Optional[bool] = None,
        *, config_path: Optional[str] = None,
    ) -> dict[str, Any]:
        return self.get_afk_settings(config_path=config_path, watchdog_enabled=watchdog_enabled)

    def update_mcc_settings(
        self, settings: dict[str, Any], ini_path: Optional[str] = None, save_watchdog: bool = True,
        *, config_path: Optional[str] = None,
    ) -> dict[str, Any]:
        return self.update_afk_settings(settings, config_path=config_path, save_watchdog=save_watchdog)
