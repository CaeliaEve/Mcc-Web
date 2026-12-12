import os
import re
import json
import hmac
import secrets
import asyncio
import ipaddress
from contextlib import suppress
from dataclasses import dataclass, field
from functools import wraps
from struct import error as StructError
from time import monotonic
from typing import Dict, Any, Optional
from urllib.parse import urlsplit
from uuid import UUID
from aiohttp import web

from .audit import AuditLog
from .backup import export_bundle, import_bundle
from .config import (
    ConfigManager,
    TOKEN_LIFETIME,
    _block_coordinate,
    _block_keeper_settings,
    _finite_number,
    _token_digest,
)
from .gtnh.afk import DEFAULT_AFK_CONFIG
from .gtnh.auth import get_auth_egress_status
from .gtnh.choice_presets import ChoicePresetManager
from .gtnh.client import (
    GtnhClient,
    VALID_MODES,
    VALID_WAYPOINT_CATEGORIES,
    compute_mod_diff,
    ping_minecraft_server,
)
from .gtnh.network import get_mc_egress_status
from .instances import (
    MultiInstanceManager,
    SAFE_ID_PATTERN,
    VALID_ACCOUNT_TYPES,
    parse_server_address,
    resolve_auth_server_url,
)
from .notifications import NotificationManager, get_network_status

# Use web.AppKey when available (aiohttp >= 3.9) to follow official standard without warnings
if hasattr(web, "AppKey"):
    CONFIG_MGR_KEY: Any = web.AppKey("config_mgr", ConfigManager)
    PROC_MGR_KEY: Any = web.AppKey("proc_mgr", Any)
    INSTANCE_MGR_KEY: Any = web.AppKey("instance_mgr", MultiInstanceManager)
    NOTIFY_MGR_KEY: Any = web.AppKey("notify_mgr", NotificationManager)
    CHOICE_PRESETS_KEY: Any = web.AppKey("choice_presets", ChoicePresetManager)
    AUDIT_LOG_KEY: Any = web.AppKey("audit_log", AuditLog)
    WS_CLIENTS_KEY: Any = web.AppKey("ws_clients", dict)
else:
    CONFIG_MGR_KEY = "config_mgr"
    PROC_MGR_KEY = "proc_mgr"
    INSTANCE_MGR_KEY = "instance_mgr"
    NOTIFY_MGR_KEY = "notify_mgr"
    CHOICE_PRESETS_KEY = "choice_presets"
    AUDIT_LOG_KEY = "audit_log"
    WS_CLIENTS_KEY = "ws_clients"


def _bearer_token(request: web.Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _request_token(request: web.Request) -> str:
    return _bearer_token(request) or request.cookies.get("mcc_token") or request.query.get("token", "")


def check_auth(request: web.Request, config_mgr: ConfigManager) -> bool:
    """Validate token from Bearer header, Cookie 'mcc_token', or Query param 'token'."""
    token = _request_token(request)
    return bool(token) and config_mgr.validate_token(token)


_IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
_IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _trusted_proxy_networks() -> list[_IPNetwork]:
    networks = []
    for entry in os.environ.get("MCC_TRUSTED_PROXIES", "127.0.0.1,::1").split(","):
        try:
            networks.append(ipaddress.ip_network(entry.strip(), strict=False))
        except ValueError:
            continue
    return networks


def _parse_ip(value: str) -> Optional[_IPAddress]:
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def _is_trusted_proxy(address: Optional[_IPAddress], networks: list[_IPNetwork]) -> bool:
    return address is not None and any(address in network for network in networks)


def _client_ip(request: web.Request) -> str:
    remote = request.remote or "unknown"
    networks = _trusted_proxy_networks()
    if not _is_trusted_proxy(_parse_ip(remote), networks):
        return remote

    leftmost = None
    # Proxies may append an address as a separate header field.
    for value in reversed(request.headers.getall("X-Forwarded-For", [])):
        for entry in reversed(value.split(",")):
            address = _parse_ip(entry)
            if address is None:
                continue
            if not _is_trusted_proxy(address, networks):
                return str(address)
            leftmost = address

    real_ip = leftmost or _parse_ip(request.headers.get("X-Real-IP", ""))
    return str(real_ip) if real_ip is not None else remote


def _is_https(request: web.Request) -> bool:
    if request.scheme == "https":
        return True
    proto = request.headers.getall("X-Forwarded-Proto", [])
    return (
        len(proto) == 1
        and proto[0].lower() == "https"
        and _is_trusted_proxy(_parse_ip(request.remote or ""), _trusted_proxy_networks())
    )


def _url_origin(url: str, *, origin_header: bool = False) -> Optional[tuple[str, str, int]]:
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
            return None
        if origin_header and (parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            return None
        default_port = 443 if parsed.scheme == "https" else 80
        return parsed.scheme, parsed.hostname, default_port if parsed.port is None else parsed.port
    except ValueError:
        return None


def _check_cookie_origin(request: web.Request) -> bool:
    """Check browser request provenance unless an explicit Bearer token is supplied."""
    if _bearer_token(request):
        return True
    origins = request.headers.getall("Origin", [])
    has_origin = bool(origins)
    if not has_origin:
        if any(site.strip().lower() == "cross-site" for site in request.headers.getall("Sec-Fetch-Site", [])):
            return False
        origins = request.headers.getall("Referer", [])
        if not origins:
            return True
    expected_scheme = "https" if _is_https(request) else "http"
    expected = _url_origin(f"{expected_scheme}://{request.host}", origin_header=True)
    return (
        len(origins) == 1 and expected is not None
        and _url_origin(origins[0], origin_header=has_origin) == expected
    )


def _set_security_headers(response: web.StreamResponse) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")


@web.middleware
async def security_headers_middleware(request: web.Request, handler) -> web.StreamResponse:
    try:
        response = await handler(request)
    except web.HTTPException as response:
        _set_security_headers(response)
        raise
    _set_security_headers(response)
    if request.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


_PIN_REQUIRED_ERROR = "PIN required or incorrect"
_PIN_RATE_LIMIT_ERROR = "PIN 验证错误次数过多，请 1 分钟后再试"
_AUTH_RATE_LIMIT_ERROR = "尝试次数过多，请 1 分钟后再试"
_WS_QUEUE_SIZE = 384  # Allows a full 300-line history plus initial snapshots and live events.
_WS_SEND_TIMEOUT = 3.0


@dataclass
class _Attempts:
    failures: list[float] = field(default_factory=list)
    pending: int = 0


class _FailureLimiter:
    """Reserve attempts before yielding to a password or PIN worker."""

    def __init__(self, limit: int, *, window: float = 60, max_keys: int = 4096, max_pending: int = 8):
        self._limit = limit
        self._window = window
        self._max_keys = max_keys
        self._max_pending = max_pending
        self._entries: dict[str, _Attempts] = {}
        self._pending = 0
        self._sweep_at = 0.0

    def _prune(self, key: str, now: float) -> None:
        attempts = self._entries[key]
        attempts.failures = [stamp for stamp in attempts.failures if now - stamp < self._window]
        if not attempts.failures and not attempts.pending:
            del self._entries[key]

    def is_limited(self, key: str) -> bool:
        now = monotonic()
        if now >= self._sweep_at:
            for stale_key in list(self._entries):
                self._prune(stale_key, now)
            self._sweep_at = now + self._window / 4
        if key in self._entries:
            self._prune(key, now)
        attempts = self._entries.get(key)
        if attempts is None:
            return len(self._entries) >= self._max_keys
        return len(attempts.failures) + attempts.pending >= self._limit

    async def verify(self, key: str, verify_secret, *args: str) -> Optional[bool]:
        if self.is_limited(key) or self._pending >= self._max_pending:
            return None
        attempts = self._entries.setdefault(key, _Attempts())
        attempts.pending += 1
        self._pending += 1
        valid = None
        try:
            valid = await asyncio.to_thread(verify_secret, *args)
            return valid
        finally:
            attempts.pending -= 1
            self._pending -= 1
            if valid is True:
                attempts.failures.clear()
            elif valid is False:
                attempts.failures.append(monotonic())
            self._prune(key, monotonic())


class _WebSocketSession:
    def __init__(self, ws: web.WebSocketResponse, request: web.Request, config: ConfigManager, instance: str):
        self.ws = ws
        self.instance = instance
        self.token = _request_token(request)
        self.token_hash = _token_digest(self.token)
        self._transport = request.transport
        self._config = config
        self._queue: asyncio.Queue[Optional[dict[str, Any] | str]] = asyncio.Queue(_WS_QUEUE_SIZE)
        self.close_reason: Optional[tuple[int, bytes]] = None
        self.writer = asyncio.create_task(self._write())

    def enqueue(self, payload: dict) -> None:
        if self.close_reason is not None or self.ws.closed:
            return
        try:
            self._queue.put_nowait(payload)
        except asyncio.QueueFull:
            self.close(1013, b"WebSocket consumer is too slow")

    def enqueue_raw(self, frame: str) -> None:
        if self.close_reason is not None or self.ws.closed:
            return
        try:
            self._queue.put_nowait(frame)
        except asyncio.QueueFull:
            self.close(1013, b"WebSocket consumer is too slow")

    def close(self, code: int, message: bytes) -> None:
        if self.close_reason is None:
            self.close_reason = (code, message)
            while not self._queue.empty():
                self._queue.get_nowait()
            self._queue.put_nowait(None)

    async def _write(self) -> None:
        try:
            while self.close_reason is None:
                payload = await self._queue.get()
                if payload is None:
                    break
                if not self._config.validate_token(self.token):
                    self.close(4401, b"Session expired or revoked")
                    break
                if isinstance(payload, str):
                    await asyncio.wait_for(self.ws.send_str(payload), _WS_SEND_TIMEOUT)
                else:
                    await asyncio.wait_for(self.ws.send_json(payload), _WS_SEND_TIMEOUT)
        except asyncio.TimeoutError:
            self.close(1013, b"WebSocket consumer is too slow")
        except (OSError, RuntimeError, ValueError, TypeError):
            self.close(1011, b"WebSocket send failed")
        if self.close_reason is not None:
            code, message = self.close_reason
            try:
                await asyncio.wait_for(self.ws.close(code=code, message=message, drain=False), 3)
            except (asyncio.TimeoutError, OSError, RuntimeError):
                if self._transport is not None:
                    self._transport.abort()

    async def finish(self) -> None:
        if self.close_reason is None:
            self.writer.cancel()
        await asyncio.gather(self.writer, return_exceptions=True)


def create_app(
    config_mgr: ConfigManager,
    proc_mgr: Any = None,
    instance_mgr: Optional[MultiInstanceManager] = None,
    notify_mgr: Optional[NotificationManager] = None,
    choice_presets: Optional[ChoicePresetManager] = None,
    audit_log: Optional[AuditLog] = None,
) -> web.Application:
    """Create and configure the aiohttp Application instance."""
    app = web.Application(middlewares=[security_headers_middleware])
    app[CONFIG_MGR_KEY] = config_mgr

    if instance_mgr is None:
        instance_mgr = MultiInstanceManager(
            base_dir=getattr(proc_mgr, "cwd", "") or os.path.dirname(os.path.abspath(config_mgr.web_config_path)),
            default_player=getattr(proc_mgr, "player", "Player"),
            default_server=getattr(proc_mgr, "target_server", None),
            default_proc_mgr=proc_mgr,
            default_auto_restart=bool(config_mgr.data.get("watchdog_enabled", True)),
            cfg_manager=config_mgr,
        )
    elif instance_mgr.cfg_manager is not config_mgr:
        instance_mgr.attach_config_manager(config_mgr)
    proc_mgr = instance_mgr.get_instance("default")
    app[PROC_MGR_KEY] = proc_mgr
    app[INSTANCE_MGR_KEY] = instance_mgr

    if notify_mgr is None:
        notify_mgr = NotificationManager(os.path.join(instance_mgr.base_dir, "notifications.json"))
    app[NOTIFY_MGR_KEY] = notify_mgr

    if choice_presets is None:
        choice_presets = ChoicePresetManager(os.path.join(instance_mgr.base_dir, "quest_choice_presets.json"))
    app[CHOICE_PRESETS_KEY] = choice_presets

    if audit_log is None:
        audit_log = AuditLog(os.path.join(instance_mgr.base_dir, "audit_log.jsonl"))
    app[AUDIT_LOG_KEY] = audit_log

    ws_clients: dict[web.WebSocketResponse, _WebSocketSession] = {}
    app[WS_CLIENTS_KEY] = ws_clients

    def _audit(
        action: str,
        *,
        actor: str = "web",
        instance: Optional[str] = None,
        summary: str = "",
        ok: bool = True,
        detail: Optional[dict[str, Any]] = None,
    ) -> None:
        with suppress(Exception):
            audit_log.record(
                action,
                actor=actor,
                instance=instance,
                summary=summary,
                ok=ok,
                detail=detail,
            )

    block_keeper_defaults = DEFAULT_AFK_CONFIG["block_keeper"]

    # Process manager subscribers map to clean up on shutdown
    proc_subscribers: Dict[str, Any] = {}
    auth_failures = _FailureLimiter(10)
    pin_failures = _FailureLimiter(5)
    password_change_lock = asyncio.Lock()
    backup_import_lock = asyncio.Lock()

    async def _parse_json_dict(
        request: web.Request, *, allow_empty: bool = False
    ) -> tuple[Optional[dict], Optional[web.Response]]:
        try:
            if allow_empty and not await request.read():
                return {}, None
            body = await request.json()
        except (ValueError, LookupError, RecursionError):
            return None, web.json_response({"error": "Invalid JSON"}, status=400)
        if not isinstance(body, dict):
            return None, web.json_response({"error": "Expected a JSON object"}, status=400)
        return body, None

    async def _enforce_instance_pin(
        request: web.Request, inst_id: str, body: dict
    ) -> Optional[web.Response]:
        meta = instance_mgr.instances_meta.get(inst_id)
        if meta is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        if not meta.get("pin_hash"):
            return None

        pin_key = f"{_client_ip(request)}:{inst_id}"
        if pin_failures.is_limited(pin_key):
            return web.json_response({"error": _PIN_RATE_LIMIT_ERROR, "pin_required": True}, status=429)

        pin = body.get("pin")
        if pin is None:
            pin = request.headers.get("X-Instance-Pin")
        pin = str(pin).strip() if isinstance(pin, (str, int)) else ""
        valid = await pin_failures.verify(pin_key, instance_mgr.verify_pin, inst_id, pin) if pin else False
        if instance_mgr.instances_meta.get(inst_id) is not meta:
            return web.json_response({"error": "Instance not found"}, status=404)
        if valid is None:
            return web.json_response({"error": _PIN_RATE_LIMIT_ERROR, "pin_required": True}, status=429)
        if not valid:
            return web.json_response({"error": _PIN_REQUIRED_ERROR, "pin_required": True}, status=403)
        return None

    async def _instance_post_body(
        request: web.Request, inst_id: str, *, allow_empty: bool = False
    ) -> tuple[Optional[dict], Optional[web.Response]]:
        if not check_auth(request, config_mgr):
            return None, web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return None, web.json_response({"error": "Cross-origin request rejected"}, status=403)
        if inst_id not in instance_mgr.instances_meta:
            return None, web.json_response({"error": "Instance not found"}, status=404)
        return await _parse_json_dict(request, allow_empty=allow_empty)

    def _gtnh_access_error(pm: Any, *, allow_afk: bool = False) -> Optional[web.Response]:
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        if not isinstance(pm, GtnhClient):
            return web.json_response({
                "error": "Instance does not use GTNH interactive engine",
                "code": "unsupported_engine",
            }, status=400)
        if not allow_afk and getattr(pm, "mode", "gtnh_interactive") != "gtnh_interactive":
            return web.json_response({
                "ok": False,
                "error": "当前实例处于纯净挂机模式，请先一键切换至 GTNH 交互模式",
                "code": "mode_afk",
            }, status=409)
        return None

    def _get_gtnh_client(
        request: web.Request, *, allow_afk: bool = False
    ) -> tuple[str, Optional[GtnhClient], Optional[web.Response]]:
        if not check_auth(request, config_mgr):
            return "", None, web.json_response({"error": "Unauthorized"}, status=401)
        inst_id = request.match_info.get("id", "")
        pm = instance_mgr.get_instance(inst_id)
        error = _gtnh_access_error(pm, allow_afk=allow_afk)
        if error is not None:
            return inst_id, None, error
        return inst_id, pm, None

    def _action_response(res: dict) -> web.Response:
        if res.get("ok") is True:
            return web.json_response(res, status=200)
        if res.get("code") in ("inventory_full", "choice_required", "preset_conflict", "vending_session_open"):
            return web.json_response(res, status=409)
        return web.json_response(res, status=400)

    def _bound_choice_preset(inst_id: str) -> Optional[dict]:
        preset_id = instance_mgr.get_quest_choice_preset_id(inst_id)
        return choice_presets.get_preset(preset_id) if preset_id else None

    def _gtnh_post(*, allow_empty: bool = False, allow_afk: bool = False):
        def decorate(action):
            @wraps(action)
            async def handler(request: web.Request) -> web.Response:
                if not check_auth(request, config_mgr):
                    return web.json_response({"error": "Unauthorized"}, status=401)
                if not _check_cookie_origin(request):
                    return web.json_response({"error": "Cross-origin request rejected"}, status=403)
                inst_id = request.match_info.get("id", "")
                body, error = await _parse_json_dict(request, allow_empty=allow_empty)
                if error is not None:
                    return error
                assert body is not None
                pm = instance_mgr.get_instance(inst_id)
                error = _gtnh_access_error(pm, allow_afk=allow_afk)
                if error is not None:
                    return error
                error = await _enforce_instance_pin(request, inst_id, body)
                if error is not None:
                    return error
                if instance_mgr.get_instance(inst_id) is not pm:
                    return web.json_response({"error": "Instance not found"}, status=404)
                try:
                    res = await action(pm, body, inst_id)
                except (ValueError, RuntimeError, OverflowError, StructError) as e:
                    return web.json_response({"ok": False, "error": str(e)}, status=400)
                if res is None:
                    return web.json_response({"error": "Instance not found"}, status=404)
                return _action_response(res)

            return handler

        return decorate

    def _int_field(body: dict, field: str, default: Optional[int] = None) -> int:
        value = body.get(field, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{field} must be an integer")
        return value

    def _bool_field(body: dict, field: str, default: bool = False) -> bool:
        value = body.get(field, default)
        if not isinstance(value, bool):
            raise ValueError(f"{field} must be a boolean")
        return value

    def _str_field(body: dict, field: str, default: Optional[str] = None) -> str:
        value = body.get(field, default)
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a string")
        return value

    def _validate_vending_coords(coords: Any) -> None:
        if not isinstance(coords, dict):
            raise ValueError("vending_coords must be a JSON object")
        for field in ("x", "y", "z"):
            _block_coordinate(_int_field(coords, field), field)
        _int_field(coords, "dim", default=0)

    def _vending_auto_buy_updates(body: dict) -> dict:
        updates = {}
        for field in ("enabled", "drop_output"):
            if field in body:
                updates[field] = _bool_field(body, field)
        if "wallet_mode" in body:
            wallet_mode = _str_field(body, "wallet_mode")
            if wallet_mode not in ("personal", "team"):
                raise ValueError("wallet_mode must be personal or team")
            updates["wallet_mode"] = wallet_mode
        if "poll_interval_seconds" in body:
            interval = _int_field(body, "poll_interval_seconds")
            if not 60 <= interval <= 3600:
                raise ValueError("poll_interval_seconds must be between 60 and 3600")
            updates["poll_interval_seconds"] = interval
        if "min_coin_reserve" in body:
            reserve = _int_field(body, "min_coin_reserve")
            if reserve < 0:
                raise ValueError("min_coin_reserve must be non-negative")
            updates["min_coin_reserve"] = reserve
        if "targets" in body:
            targets = body["targets"]
            if not isinstance(targets, list):
                raise ValueError("targets must be a list")
            for target in targets:
                if not isinstance(target, dict):
                    raise ValueError("targets must contain JSON objects")
                try:
                    UUID(_str_field(target, "trade_group_id"))
                except ValueError:
                    raise ValueError("trade_group_id must be a UUID string") from None
                if _int_field(target, "order") < 0:
                    raise ValueError("order must be non-negative")
                if "enabled" in target:
                    _bool_field(target, "enabled")
                if "max_per_cycle" in target and not 0 <= _int_field(target, "max_per_cycle") <= 64:
                    raise ValueError("max_per_cycle must be between 0 and 64")
                if "label" in target:
                    _str_field(target, "label")
            updates["targets"] = targets
        return updates

    def _gtnh_snapshot_events(inst_id: str, pm: Any):
        if not isinstance(pm, GtnhClient) or pm.mode != "gtnh_interactive":
            return
        yield {"type": "inventory", "instance": inst_id, "data": pm.inventory.snapshot()}
        if callable(getattr(pm, "container_snapshot", None)):
            container = pm.container_snapshot()
            if isinstance(container, dict) and container.get("open") is True:
                yield {"type": "container", "instance": inst_id, "data": container}
        if getattr(pm, "quests", None) is not None:
            yield {"type": "quests", "instance": inst_id, "data": pm.quests.summary()}
        if getattr(pm, "vending", None) is not None:
            yield {"type": "vending", "instance": inst_id, "data": pm.vending._summary()}

    def _parse_since_seq(raw: Any) -> int:
        if raw is None or isinstance(raw, bool):
            return 0
        if isinstance(raw, int):
            return raw if raw > 0 else 0
        if isinstance(raw, str):
            stripped = raw.strip()
            if re.fullmatch(r"\+?[0-9]+", stripped):
                value = int(stripped)
                return value if value > 0 else 0
        return 0

    def _enqueue_initial_state(
        session: _WebSocketSession, inst_id: str, pm: Any, *, since_seq: int = 0
    ) -> None:
        session.enqueue({"type": "status", "instance": inst_id, "data": pm.get_status()})
        if since_seq > 0 and hasattr(pm.ring_buffer, "get_since"):
            entries, truncated = pm.ring_buffer.get_since(since_seq)
            latest_seq = getattr(
                pm.ring_buffer,
                "latest_seq",
                entries[-1].get("seq", 0) if entries else 0,
            )
            session.enqueue({
                "type": "log_sync",
                "instance": inst_id,
                "latest_seq": int(latest_seq),
                "truncated": bool(truncated),
            })
            for item in entries:
                session.enqueue({"type": "log", "instance": inst_id, "data": item})
        else:
            for item in pm.ring_buffer.get_all():
                session.enqueue({"type": "log", "instance": inst_id, "data": item})
        if hasattr(pm, "afk"):
            session.enqueue({"type": "afk", "instance": inst_id, "data": pm.afk.get_status()})
        if callable(getattr(pm, "telemetry_snapshot", None)) and (
            getattr(pm, "in_game_status", "offline") == "online"
            or getattr(pm, "mode", "afk") == "gtnh_interactive"
        ):
            session.enqueue({"type": "telemetry", "instance": inst_id, "data": pm.telemetry_snapshot()})
        for event in _gtnh_snapshot_events(inst_id, pm):
            session.enqueue(event)
        if getattr(pm, "pending_auth", None):
            session.enqueue({"type": "auth_prompt", "instance": inst_id, "data": pm.pending_auth})

    def _broadcast_all_sessions(payload: Dict[str, Any]) -> None:
        targets = [
            session for session in ws_clients.values()
            if session.close_reason is None and not session.ws.closed
        ]
        if not targets:
            return
        frame = json.dumps(payload, ensure_ascii=False)
        for session in targets:
            session.enqueue_raw(frame)

    def _broadcast_instance_event(inst_id: str, payload: Dict[str, Any]):
        targets = [
            session for session in ws_clients.values()
            if session.instance == inst_id and session.close_reason is None and not session.ws.closed
        ]
        if not targets:
            return
        frame = json.dumps(payload, ensure_ascii=False)
        for session in targets:
            session.enqueue_raw(frame)

    _INTERNAL_NOTIFY_EVENTS = frozenset({
        "chat",
        "disconnect_reason",
        "relog_exhausted",
        "vending_auto_buy_round",
        "low_health",
        "player_died",
        "low_tps",
        "nearby_player",
    })

    def bind_proc_broadcast(inst_id: str, pm: Any):
        old = proc_subscribers.pop(inst_id, None)
        if old:
            old_pm, old_cb = old
            try:
                old_pm.unsubscribe(old_cb)
            except Exception:
                pass

        def on_log(item):
            if isinstance(item, dict) and "type" in item:
                ev_type = item["type"]
                inst_name = instance_mgr.instances_meta.get(inst_id, {}).get("name") or inst_id
                with suppress(Exception):
                    notify_mgr.handle_instance_event(inst_id, inst_name, ev_type, item.get("data"))
                if ev_type in _INTERNAL_NOTIFY_EVENTS:
                    return
                data = dict(item)
                data.setdefault("instance", inst_id)
                if ev_type == "auth_prompt":
                    _broadcast_all_sessions(data)
                else:
                    _broadcast_instance_event(inst_id, data)
            else:
                _broadcast_instance_event(inst_id, {
                    "type": "log",
                    "instance": inst_id,
                    "data": item
                })
        if callable(getattr(pm, "subscribe", None)):
            pm.subscribe(on_log)
            proc_subscribers[inst_id] = (pm, on_log)

    # Bind all initial instances
    for inst_id, pm in instance_mgr.proc_managers.items():
        bind_proc_broadcast(inst_id, pm)

    async def _handle_telegram_command(
        command: str,
        instance_id: Optional[str],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        is_zh = context.get("lang") == "zh-CN"
        chat_id = str(context.get("chat_id", "unknown"))
        from_user = str(context.get("from_user", chat_id))
        actor = f"telegram:{chat_id}"

        if command not in ("status", "start", "stop", "relog", "claim"):
            _audit(
                f"telegram.{command}",
                actor=actor,
                instance=instance_id,
                ok=False,
                summary=f"Rejected unsupported Telegram command /{command}",
                detail={"from_user": from_user},
            )
            return {
                "ok": False,
                "message": "不支持的指令。" if is_zh else "Unsupported command.",
            }

        if command == "status":
            if not instance_id:
                items = instance_mgr.list_instances()
                lines = []
                for info in items:
                    pm_item = instance_mgr.get_instance(info["id"])
                    telem = pm_item.telemetry_snapshot() if callable(getattr(pm_item, "telemetry_snapshot", None)) else {}
                    hp = telem.get("health")
                    tps = telem.get("estimated_tps")
                    extras = []
                    if hp is not None:
                        extras.append(f"HP {hp:.1f}")
                    if tps is not None:
                        extras.append(f"TPS {tps:.1f}")
                    suffix = f" ({', '.join(extras)})" if extras else ""
                    pin_tag = " [PIN]" if info.get("has_pin") else ""
                    lines.append(
                        f"- {info['id']} ({info['name']}): {info['in_game']}/{info['state']} [{info['mode']}]{pin_tag}{suffix}"
                    )
                header = "实例状态：" if is_zh else "Instances status:"
                msg = f"{header}\n" + ("\n".join(lines) if lines else ("无实例" if is_zh else "No instances"))
                _audit(
                    "telegram.status",
                    actor=actor,
                    ok=True,
                    summary=f"Queried status for {len(items)} instance(s)",
                    detail={"from_user": from_user, "count": len(items)},
                )
                return {"ok": True, "message": msg}

            info_obj = instance_mgr.get_instance_info(instance_id)
            pm_target = instance_mgr.get_instance(instance_id)
            if info_obj is None or pm_target is None:
                _audit(
                    "telegram.status",
                    actor=actor,
                    instance=instance_id,
                    ok=False,
                    summary=f"Instance '{instance_id}' not found",
                    detail={"from_user": from_user},
                )
                return {
                    "ok": False,
                    "message": f"未找到实例：{instance_id}" if is_zh else f"Instance not found: {instance_id}",
                }
            info = info_obj.to_dict()
            telem = pm_target.telemetry_snapshot() if callable(getattr(pm_target, "telemetry_snapshot", None)) else {}
            hp = telem.get("health")
            food = telem.get("food")
            tps = telem.get("estimated_tps")
            online_cnt = telem.get("online_count", 0)
            parts = [
                f"{info['name']} ({instance_id})",
                f"{info['in_game']} / {info['state']}",
                f"mode={info['mode']}",
                f"DIM {info.get('dimension', 0)}",
            ]
            if hp is not None:
                parts.append(f"HP={hp:.1f}")
            if food is not None:
                parts.append(f"Food={food}")
            if tps is not None:
                parts.append(f"TPS={tps:.1f}")
            if online_cnt:
                parts.append(f"Players={online_cnt}")
            _audit(
                "telegram.status",
                actor=actor,
                instance=instance_id,
                ok=True,
                summary=f"Queried status for {instance_id}",
                detail={"from_user": from_user, "state": info["state"], "in_game": info["in_game"]},
            )
            return {"ok": True, "message": " · ".join(parts)}

        if not instance_id:
            _audit(
                f"telegram.{command}",
                actor=actor,
                ok=False,
                summary=f"Missing instance_id for /{command}",
                detail={"from_user": from_user},
            )
            return {
                "ok": False,
                "message": f"用法：/{command} <实例ID>" if is_zh else f"Usage: /{command} <instance_id>",
            }

        async with instance_mgr.get_instance_lock(instance_id):
            meta = instance_mgr.instances_meta.get(instance_id)
            pm_target = instance_mgr.get_instance(instance_id)
            if meta is None or pm_target is None:
                _audit(
                    f"telegram.{command}",
                    actor=actor,
                    instance=instance_id,
                    ok=False,
                    summary=f"Instance '{instance_id}' not found",
                    detail={"from_user": from_user},
                )
                return {
                    "ok": False,
                    "message": f"未找到实例：{instance_id}" if is_zh else f"Instance not found: {instance_id}",
                }

            if meta.get("pin_hash"):
                _audit(
                    f"telegram.{command}",
                    actor=actor,
                    instance=instance_id,
                    ok=False,
                    summary=f"Rejected /{command}: instance '{instance_id}' is PIN-protected",
                    detail={"from_user": from_user, "reason": "pin_locked"},
                )
                return {
                    "ok": False,
                    "message": (
                        f"已拒绝：实例 {instance_id} 已启用 PIN 保护，禁止 Telegram 远程修改。"
                        if is_zh
                        else f"Rejected: instance '{instance_id}' is PIN-protected and cannot be mutated via Telegram."
                    ),
                }

            if command == "start":
                ok = bool(await pm_target.start())
                _broadcast_instance_event(instance_id, {"type": "status", "instance": instance_id, "data": pm_target.get_status()})
                _audit(
                    "telegram.start",
                    actor=actor,
                    instance=instance_id,
                    ok=ok,
                    summary=f"Telegram /start {instance_id}",
                    detail={"from_user": from_user},
                )
                return {
                    "ok": ok,
                    "message": (
                        (f"已启动实例：{instance_id}" if ok else f"启动实例失败：{instance_id}")
                        if is_zh
                        else (f"Started instance: {instance_id}" if ok else f"Failed to start instance: {instance_id}")
                    ),
                }

            if command == "stop":
                ok = bool(await pm_target.stop())
                _broadcast_instance_event(instance_id, {"type": "status", "instance": instance_id, "data": pm_target.get_status()})
                _audit(
                    "telegram.stop",
                    actor=actor,
                    instance=instance_id,
                    ok=ok,
                    summary=f"Telegram /stop {instance_id}",
                    detail={"from_user": from_user},
                )
                return {
                    "ok": ok,
                    "message": (
                        (f"已停止实例：{instance_id}" if ok else f"停止实例失败：{instance_id}")
                        if is_zh
                        else (f"Stopped instance: {instance_id}" if ok else f"Failed to stop instance: {instance_id}")
                    ),
                }

            if command == "relog":
                await pm_target.stop()
                ok = bool(await pm_target.start())
                _broadcast_instance_event(instance_id, {"type": "status", "instance": instance_id, "data": pm_target.get_status()})
                _audit(
                    "telegram.relog",
                    actor=actor,
                    instance=instance_id,
                    ok=ok,
                    summary=f"Telegram /relog {instance_id}",
                    detail={"from_user": from_user},
                )
                return {
                    "ok": ok,
                    "message": (
                        (f"已触发重连：{instance_id}" if ok else f"重连失败：{instance_id}")
                        if is_zh
                        else (f"Relogged instance: {instance_id}" if ok else f"Failed to relog instance: {instance_id}")
                    ),
                }

            # command == "claim" (preset-only safe quest claim!)
            if not isinstance(pm_target, GtnhClient) or getattr(pm_target, "mode", "afk") != "gtnh_interactive":
                _audit(
                    "telegram.claim",
                    actor=actor,
                    instance=instance_id,
                    ok=False,
                    summary=f"Rejected /claim: instance '{instance_id}' is not in gtnh_interactive mode",
                    detail={"from_user": from_user, "reason": "mode_afk"},
                )
                return {
                    "ok": False,
                    "message": (
                        f"实例 {instance_id} 未处于 GTNH 交互模式。"
                        if is_zh
                        else f"Instance '{instance_id}' is not in GTNH Interactive mode."
                    ),
                }
            preset = _bound_choice_preset(instance_id)
            if preset is None:
                _audit(
                    "telegram.claim",
                    actor=actor,
                    instance=instance_id,
                    ok=False,
                    summary=f"Rejected /claim: no quest choice preset bound to '{instance_id}'",
                    detail={"from_user": from_user, "reason": "no_preset"},
                )
                return {
                    "ok": False,
                    "message": (
                        f"已拒绝：实例 {instance_id} 未绑定自选奖励预设（/claim 仅允许预设安全领取）。"
                        if is_zh
                        else f"Rejected: instance '{instance_id}' has no bound quest choice preset (/claim is preset-only)."
                    ),
                }
            res = await pm_target.quests.claim_all(
                force=False,
                force_choice=False,
                chapter_id=None,
                drop_after_claim=False,
                preset=preset,
                preset_only=True,
            )
            ok = bool(res.get("ok"))
            claimed_count = len(res.get("claimed_ids") or [])
            _audit(
                "telegram.claim",
                actor=actor,
                instance=instance_id,
                ok=ok,
                summary=f"Telegram /claim {instance_id}: claimed {claimed_count} quest(s) (preset-only)",
                detail={
                    "from_user": from_user,
                    "claimed_count": claimed_count,
                    "preset_id": preset["id"],
                    "code": res.get("code"),
                },
            )
            if ok:
                return {
                    "ok": True,
                    "message": (
                        f"已按预设为 {instance_id} 领取 {claimed_count} 项任务奖励。"
                        if is_zh
                        else f"Claimed {claimed_count} preset quest(s) for {instance_id}."
                    ),
                }
            err_msg = str(res.get("error") or res.get("code") or "claim failed")
            return {
                "ok": False,
                "message": (
                    f"领取失败（{instance_id}）：{err_msg}"
                    if is_zh
                    else f"Claim failed for {instance_id}: {err_msg}"
                ),
            }

    if callable(getattr(notify_mgr, "set_command_handler", None)):
        notify_mgr.set_command_handler(_handle_telegram_command)

    async def on_startup(_app: web.Application):
        await notify_mgr.start()

    async def on_shutdown(_app: web.Application):
        for pm, cb in list(proc_subscribers.values()):
            with suppress(Exception):
                pm.unsubscribe(cb)
        sessions = list(ws_clients.values())
        for session in sessions:
            session.close(web.WSCloseCode.GOING_AWAY, b"Server shutdown")
        if sessions:
            with suppress(Exception):
                await asyncio.wait_for(
                    asyncio.gather(*(session.finish() for session in sessions), return_exceptions=True),
                    timeout=3.0,
                )
        procs = list(instance_mgr.proc_managers.values())
        if procs:
            with suppress(Exception):
                await asyncio.wait_for(
                    asyncio.gather(*(pm.stop() for pm in procs), return_exceptions=True),
                    timeout=5.0,
                )
        with suppress(Exception):
            await asyncio.wait_for(notify_mgr.close(), timeout=3.0)
        with suppress(Exception):
            instance_mgr.close()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)

    def _auth_response(request: web.Request, token: str) -> web.Response:
        response = web.json_response({
            "success": True,
            "token": token,
            "must_change_password": bool(config_mgr.data.get("must_change_password", False)),
        }, headers={"Cache-Control": "no-store"})
        response.set_cookie(
            "mcc_token", token, max_age=TOKEN_LIFETIME, httponly=True,
            samesite="Lax", secure=_is_https(request), path="/",
        )
        return response

    async def handle_auth_check(request: web.Request) -> web.Response:
        headers = {"Cache-Control": "no-store"}
        if not check_auth(request, config_mgr):
            return web.json_response({"authenticated": False}, status=401, headers=headers)
        return web.json_response({
            "authenticated": True,
            "must_change_password": bool(config_mgr.data.get("must_change_password", False)),
        }, headers=headers)

    async def _verify_web_password(request: web.Request, password: str) -> Optional[web.Response]:
        valid = await auth_failures.verify(_client_ip(request), config_mgr.verify_password, password)
        if valid is None:
            return web.json_response({"success": False, "error": _AUTH_RATE_LIMIT_ERROR}, status=429)
        if not valid:
            return web.json_response({"success": False, "error": "密码错误"}, status=401)
        return None

    async def handle_auth(request: web.Request) -> web.Response:
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error

        password = body.get("password", "")
        if not isinstance(password, str):
            return web.json_response({"success": False, "error": "Invalid password format"}, status=400)
        password_hash = config_mgr.data.get("password_hash", "")
        error = await _verify_web_password(request, password)
        if error is not None:
            _audit("auth.login", ok=False, summary=f"Failed login from {_client_ip(request)}", detail={"status": error.status})
            return error
        token = config_mgr.create_token(expected_password_hash=password_hash)
        if token is None:
            _audit("auth.login", ok=False, summary="Login invalidated by concurrent password change")
            return web.json_response({"success": False, "error": "Password changed; sign in again"}, status=401)
        _audit("auth.login", ok=True, summary=f"Console login from {_client_ip(request)}")
        return _auth_response(request, token)

    async def handle_auth_password(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        current = body.get("current_password")
        new = body.get("new_password")
        if not isinstance(current, str):
            return web.json_response({"error": "current_password must be a string"}, status=400)
        if not isinstance(new, str) or not 8 <= len(new) <= 128:
            return web.json_response({"error": "new_password must be 8–128 characters"}, status=400)

        password_hash = config_mgr.data.get("password_hash", "")
        error = await _verify_web_password(request, current)
        if error is not None:
            return error
        async with password_change_lock:
            if not check_auth(request, config_mgr):
                return web.json_response({"error": "Unauthorized"}, status=401)
            try:
                changed = await asyncio.to_thread(config_mgr.set_password, new, expected_password_hash=password_hash)
            except UnicodeError:
                return web.json_response({"error": "Invalid new_password encoding"}, status=400)
            if not changed:
                return web.json_response({"error": "Password changed; sign in again"}, status=401)
            token = config_mgr.create_token()
            assert token is not None
            for session in ws_clients.values():
                if not config_mgr.validate_token(session.token):
                    session.close(4401, b"Password changed")
        _audit("auth.password_change", ok=True, summary=f"Console password updated from {_client_ip(request)}")
        return _auth_response(request, token)

    async def handle_logout(request: web.Request) -> web.Response:
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        token = _request_token(request)
        if token and not config_mgr.revoke_token(token):
            resp = web.json_response({"success": False, "error": "Unauthorized"}, status=401)
        else:
            resp = web.json_response({"success": True})
            _audit("auth.logout", ok=True, summary=f"Console logout from {_client_ip(request)}")
        if token:
            digest = _token_digest(token)
            for session in ws_clients.values():
                if hmac.compare_digest(session.token_hash, digest):
                    session.close(4401, b"Logged out")
        resp.del_cookie("mcc_token", path="/")
        return resp

    async def handle_status(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        pm = instance_mgr.get_instance(request.query.get("instance", "default"))
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        return web.json_response(pm.get_status())

    async def _handle_instance_lifecycle(request: web.Request, inst_id: str, *, start: bool) -> web.Response:
        body, error = await _instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        expected = instance_mgr.get_instance(inst_id)
        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None or pm is not expected:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await _enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            ok = await (pm.start() if start else pm.stop())
            status = pm.get_status()
            _broadcast_instance_event(inst_id, {"type": "status", "instance": inst_id, "data": status})
        _audit(
            "instance.start" if start else "instance.stop",
            instance=inst_id,
            ok=bool(ok),
            summary=f"{'Started' if start else 'Stopped'} instance {inst_id}",
        )
        return web.json_response({"success": ok, "status": status})

    async def handle_start(request: web.Request) -> web.Response:
        return await _handle_instance_lifecycle(request, "default", start=True)

    async def handle_stop(request: web.Request) -> web.Response:
        return await _handle_instance_lifecycle(request, "default", start=False)

    async def _handle_command(request: web.Request, inst_id: str) -> web.Response:
        body, error = await _instance_post_body(request, inst_id)
        if error is not None:
            return error
        command = body.get("command")
        if not isinstance(command, str) or not command.strip():
            return web.json_response({"error": "Empty command"}, status=400)
        expected = instance_mgr.get_instance(inst_id)
        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None or pm is not expected:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await _enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            ok = await pm.send_input(command)
        return web.json_response({"success": ok})

    async def handle_send(request: web.Request) -> web.Response:
        return await _handle_command(request, "default")

    # Multi-instance REST APIs
    async def handle_list_instances(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response(instance_mgr.list_instances())

    async def handle_create_instance(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        name = str(body.get("name", "")).strip()
        if not name:
            return web.json_response({"error": "Instance name is required"}, status=400)

        raw_id = str(body.get("id", "")).strip()
        if raw_id:
            if raw_id == "default":
                return web.json_response({"error": "Cannot overwrite default instance"}, status=400)
            if not SAFE_ID_PATTERN.fullmatch(raw_id):
                return web.json_response({"error": "Invalid instance id: only [a-zA-Z0-9_-] (1-64 chars) allowed"}, status=400)
            inst_id = raw_id
        else:
            ascii_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.lower()).strip("_")[:48]
            inst_id = ascii_slug if (ascii_slug and ascii_slug != "default") else f"bot_{secrets.token_hex(4)}"

        server_input = str(body.get("server_host", body.get("host")) or "")
        raw_port = body.get("server_port")
        if raw_port is None:
            raw_port = body.get("port", 25565)
        try:
            server_host, server_port = parse_server_address(server_input, raw_port)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)

        account_type = str(body.get("account_type", "yggdrasil")).lower().strip()
        if account_type not in VALID_ACCOUNT_TYPES:
            return web.json_response({"error": f"Invalid account_type: {account_type}"}, status=400)

        mode = body.get("mode", body.get("engine", "afk"))
        if not isinstance(mode, str) or mode not in (*VALID_MODES, "mcc"):
            return web.json_response({"error": "Invalid mode or engine"}, status=400)
        vending_coords = body.get("vending_coords")

        login = str(body.get("login", "")).strip()
        raw_password = body.get("password")
        if raw_password is None:
            raw_password = body.get("account_password", "")
        password = str(raw_password)
        pin = body.get("pin")
        if pin is not None and str(pin).strip():
            clean_pin = str(pin).strip()
            if len(clean_pin) < 4 or len(clean_pin) > 16 or "\n" in clean_pin or "\r" in clean_pin:
                return web.json_response({"error": "PIN must be 4-16 characters"}, status=400)
        else:
            clean_pin = None

        try:
            raw_auth_url = body.get("auth_server_url") or body.get("auth_url") or ""
            auth_server_url = resolve_auth_server_url(account_type, str(raw_auth_url))
            if vending_coords is not None:
                _validate_vending_coords(vending_coords)
            async with instance_mgr.get_instance_lock(inst_id):
                if any(existing.casefold() == inst_id.casefold() for existing in instance_mgr.instances_meta):
                    return web.json_response({"error": f"Instance '{inst_id}' already exists"}, status=409)
                info = await instance_mgr.create_instance_async(
                    instance_id=inst_id, name=name, server_host=server_host, server_port=server_port,
                    account_type=account_type, login=login, password=password, pin=clean_pin,
                    auth_server_url=auth_server_url, mode=mode, vending_coords=vending_coords,
                )
                new_pm = instance_mgr.get_instance(inst_id)
                if new_pm is not None:
                    bind_proc_broadcast(inst_id, new_pm)
                data = info.to_dict()
                for session in ws_clients.values():
                    session.enqueue({"type": "instance_created", "instance": inst_id, "data": data})
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        _audit(
            "instance.create",
            instance=inst_id,
            ok=True,
            summary=f"Created instance {inst_id} ({name})",
            detail={"mode": data.get("mode"), "account_type": account_type, "has_pin": bool(data.get("has_pin"))},
        )
        return web.json_response(data, status=201)

    async def handle_instance_start(request: web.Request) -> web.Response:
        return await _handle_instance_lifecycle(request, request.match_info["id"], start=True)

    async def handle_instance_stop(request: web.Request) -> web.Response:
        return await _handle_instance_lifecycle(request, request.match_info["id"], start=False)

    async def handle_instance_command(request: web.Request) -> web.Response:
        return await _handle_command(request, request.match_info["id"])

    async def handle_instance_update(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await _instance_post_body(request, inst_id)
        if error is not None:
            return error
        if inst_id not in instance_mgr.instances_meta:
            return web.json_response({"error": "Instance not found"}, status=404)
        error = await _enforce_instance_pin(request, inst_id, body)
        if error is not None:
            return error

        kwargs: Dict[str, Any] = {}
        if "name" in body:
            kwargs["name"] = body.get("name")
        if "server_host" in body or "host" in body:
            kwargs["server_host"] = body.get("server_host", body.get("host"))
        if "server_port" in body or "port" in body:
            kwargs["server_port"] = body.get("server_port", body.get("port"))
        if "account_type" in body:
            kwargs["account_type"] = body.get("account_type")
        if "login" in body:
            kwargs["login"] = body.get("login")
        if "password" in body or "account_password" in body:
            kwargs["password"] = body.get("password", body.get("account_password"))
        if "auth_server_url" in body or "auth_url" in body:
            kwargs["auth_server_url"] = body.get("auth_server_url", body.get("auth_url"))
        if "new_pin" in body:
            kwargs["new_pin"] = body.get("new_pin")
        if "clear_pin" in body:
            if not isinstance(body["clear_pin"], bool):
                return web.json_response({"error": "clear_pin must be boolean"}, status=400)
            kwargs["clear_pin"] = body["clear_pin"]
        if "reset_vending_on_server_change" in body:
            if not isinstance(body["reset_vending_on_server_change"], bool):
                return web.json_response({"error": "reset_vending_on_server_change must be boolean"}, status=400)
            kwargs["reset_vending_on_server_change"] = body["reset_vending_on_server_change"]
        if "reconnect" in body:
            if not isinstance(body["reconnect"], bool):
                return web.json_response({"error": "reconnect must be boolean"}, status=400)
            kwargs["reconnect"] = body["reconnect"]

        try:
            result = await instance_mgr.update_instance_async(inst_id, **kwargs)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if result is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        for session in ws_clients.values():
            session.enqueue({"type": "instance_updated", "instance": inst_id, "data": result["instance"]})
        _audit(
            "instance.update",
            instance=inst_id,
            ok=True,
            summary=f"Updated instance {inst_id}",
            detail={"reconnected": bool(result.get("reconnected")), "pin_changed": bool(result.get("pin_changed"))},
        )
        return web.json_response({"success": True, **result})

    async def handle_instance_delete(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await _instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        meta = instance_mgr.instances_meta.get(inst_id)
        if meta is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        if inst_id == "default":
            return web.json_response({"error": "Cannot delete default instance"}, status=400)
        error = await _enforce_instance_pin(request, inst_id, body)
        if error is not None:
            return error
        ok = await instance_mgr.delete_instance_async(inst_id, expected_meta=meta)
        if not ok:
            if instance_mgr.instances_meta.get(inst_id) is not meta:
                return web.json_response({"error": "Instance not found"}, status=404)
            return web.json_response({"success": False, "error": "Failed to delete instance"}, status=500)
        sub_entry = proc_subscribers.pop(inst_id, None)
        if sub_entry:
            old_pm, old_cb = sub_entry
            with suppress(Exception):
                old_pm.unsubscribe(old_cb)
        notify_mgr.forget_instance(inst_id)
        event = {"type": "instance_deleted", "instance": inst_id}
        for session in ws_clients.values():
            if session.instance == inst_id:
                session.instance = "default"
                session.enqueue({**event, "fallback": "default"})
            else:
                session.enqueue(event)
        _audit("instance.delete", instance=inst_id, ok=True, summary=f"Deleted instance {inst_id}")
        return web.json_response({"success": True})

    async def handle_get_config(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        inst_id = request.match_info.get("id", request.query.get("instance", "default"))
        settings = instance_mgr.get_instance_config(inst_id, config_mgr)
        if settings is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        return web.json_response(settings)

    async def _save_instance_settings(
        request: web.Request, inst_id: str, *, device_keeper: bool = False
    ) -> tuple[Optional[dict], Optional[web.Response]]:
        body, error = await _instance_post_body(request, inst_id)
        if error is not None:
            return None, error
        expected = instance_mgr.instances_meta.get(inst_id)
        async with instance_mgr.get_instance_lock(inst_id):
            if instance_mgr.instances_meta.get(inst_id) is not expected:
                return None, web.json_response({"error": "Instance not found"}, status=404)
            error = await _enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return None, error
            if device_keeper:
                body = {"block_keeper": _block_keeper_settings(body)}
            elif "low_health_guard" in body:
                guard = body["low_health_guard"]
                if not isinstance(guard, dict):
                    return None, web.json_response({"error": "low_health_guard must be a JSON object"}, status=400)
                try:
                    for flag in ("enabled", "auto_respawn"):
                        if flag in guard and not isinstance(guard[flag], bool):
                            raise ValueError(f"low_health_guard.{flag} must be a boolean")
                    if "threshold_hp" in guard:
                        hp = float(_finite_number(guard["threshold_hp"], "threshold_hp"))
                        if not 0.0 <= hp <= 20.0:
                            raise ValueError("threshold_hp must be between 0 and 20")
                    if "low_tps_threshold" in guard:
                        tps = float(_finite_number(guard["low_tps_threshold"], "low_tps_threshold"))
                        if not 0.0 <= tps <= 20.0:
                            raise ValueError("low_tps_threshold must be between 0 and 20")
                    if "action" in guard:
                        act = guard["action"]
                        if not isinstance(act, str) or act not in ("disconnect", "alert"):
                            raise ValueError("low_health_guard.action must be 'disconnect' or 'alert'")
                except ValueError as e:
                    return None, web.json_response({"error": str(e)}, status=400)
            try:
                updated = instance_mgr.update_instance_config(inst_id, body, config_mgr)
            except ValueError as e:
                return None, web.json_response({"error": str(e)}, status=400)
        _audit("instance.afk_config", instance=inst_id, ok=True, summary=f"Updated AFK config for {inst_id}")
        return updated, None

    async def handle_save_config(request: web.Request) -> web.Response:
        inst_id = request.match_info.get("id", request.query.get("instance", "default"))
        updated, error = await _save_instance_settings(request, inst_id)
        if error is not None:
            return error
        return web.json_response({"success": True, "settings": updated})

    async def handle_instance_mode(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await _instance_post_body(request, inst_id)
        if error is not None:
            return error
        error = await _enforce_instance_pin(request, inst_id, body)
        if error is not None:
            return error
        mode = body.get("mode")
        if not isinstance(mode, str) or mode not in VALID_MODES:
            return web.json_response({"error": "Invalid mode"}, status=400)

        res = await instance_mgr.switch_instance_mode(inst_id, mode)
        if res is None:
            return web.json_response({"error": "Instance not found"}, status=404)

        _broadcast_instance_event(inst_id, {"type": "mode_changed", "instance": inst_id, "data": res})
        pm = instance_mgr.get_instance(inst_id)
        if pm is not None:
            _broadcast_instance_event(inst_id, {"type": "status", "instance": inst_id, "data": pm.get_status()})
            if mode == "gtnh_interactive":
                for event in _gtnh_snapshot_events(inst_id, pm):
                    _broadcast_instance_event(inst_id, event)
        _audit("instance.mode", instance=inst_id, ok=True, summary=f"Switched {inst_id} mode to {mode}", detail={"mode": mode})
        return web.json_response(res)

    async def handle_instance_afk_get(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        inst_id = request.match_info["id"]
        pm = instance_mgr.get_instance(inst_id)
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        return web.json_response({
            "ok": True,
            "mode": getattr(pm, "mode", "afk"),
            "config": instance_mgr.get_instance_config(inst_id, config_mgr),
            "afk": pm.afk.get_status() if hasattr(pm, "afk") else None,
        })

    async def handle_instance_afk_save(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        updated, error = await _save_instance_settings(request, inst_id)
        if error is not None:
            return error

        pm = instance_mgr.get_instance(inst_id)
        afk_status = pm.afk.get_status() if hasattr(pm, "afk") else None
        return web.json_response({"ok": True, "success": True, "settings": updated, "afk": afk_status})

    async def handle_instance_block_interact(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await _instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        error = await _enforce_instance_pin(request, inst_id, body)
        if error is not None:
            return error
        pm = instance_mgr.get_instance(inst_id)
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)

        keeper = pm.afk.config["block_keeper"] if hasattr(pm, "afk") else block_keeper_defaults
        try:
            x, y, z = (
                int(_block_coordinate(_int_field(body, axis, keeper[axis]), axis)) for axis in ("x", "y", "z")
            )
            direction = _int_field(body, "direction", keeper["direction"])
            if not 0 <= direction <= 5:
                raise ValueError("direction must be between 0 and 5")
            timeout = float(_finite_number(body.get("timeout", keeper["interaction_timeout"]), "timeout"))
            if timeout < 0:
                raise ValueError("timeout must be a finite, non-negative number")
            res = await pm.interact_block(x, y, z, direction=direction, timeout=timeout)
        except (ValueError, RuntimeError, OverflowError, StructError) as e:
            return web.json_response({"status": "error", "error": str(e)}, status=400)
        return web.json_response(res, status=400 if res.get("status") == "error" else 200)

    async def handle_catalog_stats(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response(instance_mgr.catalog.stats())

    async def handle_catalog_icon(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        icon_key = request.match_info["icon_key"]
        png = await asyncio.to_thread(instance_mgr.catalog.get_icon_png, icon_key)
        if png is None:
            return web.json_response({"error": "Icon not found"}, status=404)
        return web.Response(
            body=png, content_type="image/png", headers={"Cache-Control": "private, max-age=86400"}
        )

    async def handle_inventory(request: web.Request) -> web.Response:
        _, pm, error = _get_gtnh_client(request)
        if error is not None:
            return error
        assert pm is not None
        return web.json_response(pm.inventory.snapshot())

    @_gtnh_post()
    async def handle_inventory_click(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        return await pm.click_slot(
            _int_field(body, "slot"),
            button=_int_field(body, "button", default=0),
            mode=_int_field(body, "mode", default=0),
            window_id=_int_field(body, "window_id", default=0),
        )

    @_gtnh_post()
    async def handle_inventory_swap(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        return await pm.swap_or_move(_int_field(body, "from_slot"), _int_field(body, "to_slot"))

    @_gtnh_post()
    async def handle_inventory_hotbar(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        return await pm.select_hotbar(_int_field(body, "slot"))

    @_gtnh_post()
    async def handle_inventory_drop(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        return await pm.drop_slot(_int_field(body, "slot"), drop_all=_bool_field(body, "drop_all", False))

    @_gtnh_post(allow_empty=True)
    async def handle_inventory_use(pm: GtnhClient, _body: dict, _inst_id: str) -> dict:
        return await pm.use_held_item()

    async def handle_quests(request: web.Request) -> web.Response:
        inst_id, pm, error = _get_gtnh_client(request)
        if error is not None:
            return error
        assert pm is not None
        raw_offset = request.query.get("offset", "0")
        raw_limit = request.query.get("limit")
        try:
            if not re.fullmatch(r"[+-]?[0-9]+", raw_offset) or (
                raw_limit is not None and not re.fullmatch(r"[+-]?[0-9]+", raw_limit)
            ):
                raise ValueError
            offset = int(raw_offset)
            limit = int(raw_limit) if raw_limit is not None else None
        except ValueError:
            return web.json_response({"error": "offset and limit must be integers"}, status=400)
        if offset < 0:
            return web.json_response({"error": "offset must be at least 0"}, status=400)
        if limit is not None and not 1 <= limit <= 500:
            return web.json_response({"error": "limit must be between 1 and 500"}, status=400)
        bound_preset = _bound_choice_preset(inst_id)
        req_preset_id = request.query.get("preset_id")
        if req_preset_id is not None:
            clean_id = req_preset_id.strip()
            preview_preset = choice_presets.get_preset(clean_id) if clean_id else None
            if clean_id and preview_preset is None:
                return web.json_response({"error": "Choice preset not found"}, status=404)
        else:
            preview_preset = bound_preset
        snap = pm.quests.snapshot(
            chapter_id=request.query.get("chapter") or None,
            only_claimable=request.query.get("only_claimable") in ("1", "true"),
            search=request.query.get("search", ""),
            offset=offset,
            limit=limit,
            preset=preview_preset,
        )
        snap["bound_preset_id"] = bound_preset["id"] if bound_preset else None
        snap["bound_preset_name"] = bound_preset["name"] if bound_preset else None
        snap["bound_preset_policy"] = bound_preset["unmatched_policy"] if bound_preset else None
        snap["preset_id"] = preview_preset["id"] if preview_preset else None
        snap["preset_name"] = preview_preset["name"] if preview_preset else None
        snap["preset_policy"] = preview_preset["unmatched_policy"] if preview_preset else None
        return web.json_response(snap)

    @_gtnh_post(allow_empty=True)
    async def handle_quests_sync(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        await pm.quests.request_sync(
            config=_bool_field(body, "config", True), progress=_bool_field(body, "progress", True)
        )
        return {"ok": True}

    @_gtnh_post()
    async def handle_quests_choice(pm: GtnhClient, body: dict, inst_id: str) -> dict:
        res = await pm.quests.select_choice(
            _str_field(body, "quest_id"),
            _int_field(body, "reward_id"),
            _int_field(body, "selection"),
        )
        if res.get("ok") is True and _bool_field(body, "record_to_preset", False):
            preset_id = instance_mgr.get_quest_choice_preset_id(inst_id)
            if preset_id and choice_presets.get_preset(preset_id) is not None:
                entry = pm.quests.build_choice_entry(res["quest_id"], res["reward_id"], res["selection"])
                if entry is not None:
                    choice_presets.set_entry(preset_id, entry["quest_id"], entry["reward_id"], entry)
                    res["recorded_to_preset"] = preset_id
        return res

    @_gtnh_post(allow_empty=True)
    async def handle_quests_detect(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        quest_ids = body.get("quest_ids")
        if quest_ids is not None and (
            not isinstance(quest_ids, list) or not all(isinstance(quest_id, str) for quest_id in quest_ids)
        ):
            raise ValueError("quest_ids must be a list of strings")
        return await pm.quests.detect_quests(quest_ids=quest_ids)

    @_gtnh_post()
    async def handle_quests_claim(pm: GtnhClient, body: dict, inst_id: str) -> dict:
        use_preset = _bool_field(body, "use_preset", True)
        preset = _bound_choice_preset(inst_id) if use_preset else None
        quest_id = _str_field(body, "quest_id")
        res = await pm.quests.claim_quest(
            quest_id,
            force=_bool_field(body, "force", False),
            force_choice=_bool_field(body, "force_choice", False),
            drop_after_claim=_bool_field(body, "drop_after_claim", False),
            preset=preset,
        )
        _audit(
            "quest.claim",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Claim quest {quest_id}",
            detail={"quest_id": quest_id, "code": res.get("code")},
        )
        return res

    @_gtnh_post(allow_empty=True)
    async def handle_quests_claim_all(pm: GtnhClient, body: dict, inst_id: str) -> dict:
        raw_chapter = body.get("chapter_id")
        chapter_id = None if raw_chapter is None else _str_field(body, "chapter_id")
        use_preset = _bool_field(body, "use_preset", True)
        preset = _bound_choice_preset(inst_id) if use_preset else None
        preset_only = _bool_field(body, "preset_only", False)
        default_force_choice = preset is None
        force_choice = _bool_field(body, "force_choice", default_force_choice)
        res = await pm.quests.claim_all(
            force=_bool_field(body, "force", False),
            force_choice=force_choice,
            chapter_id=chapter_id,
            drop_after_claim=_bool_field(body, "drop_after_claim", False),
            preset=preset,
            preset_only=preset_only,
        )
        claimed_count = len(res.get("claimed_ids") or [])
        _audit(
            "quest.claim_all",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Claimed {claimed_count} quest(s)",
            detail={"chapter_id": chapter_id, "claimed_count": claimed_count, "preset_only": preset_only},
        )
        return res

    async def handle_quests_choice_catalog(request: web.Request) -> web.Response:
        inst_id, pm, error = _get_gtnh_client(request)
        if error is not None:
            return error
        assert pm is not None
        req_preset_id = request.query.get("preset_id")
        if req_preset_id is not None:
            clean_id = req_preset_id.strip()
            preset = choice_presets.get_preset(clean_id) if clean_id else None
            if clean_id and preset is None:
                return web.json_response({"error": "Choice preset not found"}, status=404)
        else:
            preset = _bound_choice_preset(inst_id)
        catalog = pm.quests.choice_catalog(
            preset=preset,
            chapter_id=request.query.get("chapter") or None,
            search=request.query.get("search", ""),
            only_unbound=request.query.get("only_unbound") in ("1", "true"),
        )
        catalog["preset_id"] = preset["id"] if preset else None
        catalog["preset_name"] = preset["name"] if preset else None
        return web.json_response(catalog, headers={"Cache-Control": "no-store"})

    @_gtnh_post(allow_empty=True, allow_afk=True)
    async def handle_quests_bind_choice_preset(_pm: GtnhClient, body: dict, inst_id: str) -> dict:
        raw_id = body.get("preset_id")
        if raw_id is None or (isinstance(raw_id, str) and not raw_id.strip()):
            preset_id = None
            preset = None
        else:
            preset_id = _str_field(body, "preset_id").strip()
            preset = choice_presets.get_preset(preset_id)
            if preset is None:
                raise ValueError("Choice preset not found")
        if not instance_mgr.set_quest_choice_preset_id(inst_id, preset_id):
            return None
        info = instance_mgr.get_instance_info(inst_id)
        if info is not None:
            for session in ws_clients.values():
                session.enqueue({"type": "instance_updated", "instance": inst_id, "data": info.to_dict()})
        return {
            "ok": True,
            "preset_id": preset["id"] if preset else None,
            "preset_name": preset["name"] if preset else None,
            "unmatched_policy": preset["unmatched_policy"] if preset else None,
        }

    @_gtnh_post(allow_empty=True)
    async def handle_quests_capture_choice_preset(pm: GtnhClient, body: dict, inst_id: str) -> dict:
        raw_id = body.get("preset_id")
        preset_id = (
            _str_field(body, "preset_id").strip()
            if raw_id is not None and str(raw_id).strip()
            else instance_mgr.get_quest_choice_preset_id(inst_id)
        )
        if not preset_id:
            raise ValueError("No choice preset specified or bound")
        overwrite = _bool_field(body, "overwrite", True)
        entries = pm.quests.capture_selected_choices()
        captured = choice_presets.capture_entries(preset_id, entries, overwrite=overwrite)
        if captured is None:
            raise ValueError("Choice preset not found")
        return {"ok": True, **captured}

    async def handle_choice_presets_list(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response(
            {"presets": choice_presets.list_presets()}, headers={"Cache-Control": "no-store"}
        )

    async def handle_choice_presets_create(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        try:
            preset = choice_presets.create_preset(body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(
            {"status": "ok", "preset": preset}, status=201, headers={"Cache-Control": "no-store"}
        )

    async def handle_choice_presets_get(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        preset = choice_presets.get_preset(request.match_info["preset_id"])
        if preset is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response({"preset": preset}, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_update(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        try:
            preset = choice_presets.update_preset(request.match_info["preset_id"], body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if preset is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response({"status": "ok", "preset": preset}, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_delete(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        preset_id = request.match_info["preset_id"]
        if not choice_presets.delete_preset(preset_id):
            return web.json_response({"error": "Choice preset not found"}, status=404)
        affected = instance_mgr.clear_deleted_choice_preset(preset_id)
        for inst_id in affected:
            info = instance_mgr.get_instance_info(inst_id)
            if info is not None:
                for session in ws_clients.values():
                    session.enqueue({"type": "instance_updated", "instance": inst_id, "data": info.to_dict()})
        return web.json_response(
            {"status": "ok", "unbound_instances": affected}, headers={"Cache-Control": "no-store"}
        )

    async def handle_choice_presets_set_entry(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        preset_id = request.match_info["preset_id"]
        try:
            quest_id = _str_field(body, "quest_id")
            reward_id = _int_field(body, "reward_id")
            selection = _int_field(body, "selection")
            entry_payload = dict(body)
            inst_id = body.get("instance_id")
            if isinstance(inst_id, str) and inst_id.strip():
                pm = instance_mgr.get_instance(inst_id.strip())
                if isinstance(pm, GtnhClient) and getattr(pm, "quests", None) is not None:
                    built = pm.quests.build_choice_entry(quest_id, reward_id, selection)
                    if built is not None:
                        entry_payload = {**built, **{k: v for k, v in body.items() if k in ("registry", "meta", "name_en", "name_zh", "quest_name") and v is not None}}
            preset = choice_presets.set_entry(preset_id, quest_id, reward_id, entry_payload)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if preset is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response({"status": "ok", "preset": preset}, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_delete_entry(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        preset_id = request.match_info["preset_id"]
        try:
            quest_id = _str_field(body, "quest_id")
            reward_id = _int_field(body, "reward_id")
            preset = choice_presets.delete_entry(preset_id, quest_id, reward_id)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if preset is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response({"status": "ok", "preset": preset}, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_export(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        exported = choice_presets.export_preset(request.match_info["preset_id"])
        if exported is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response(exported, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_import(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        target_id = body.get("target_preset_id")
        merge = body.get("merge", False)
        raw = body.get("data") if "data" in body else body
        if target_id is not None and not isinstance(target_id, str):
            return web.json_response({"error": "target_preset_id must be a string"}, status=400)
        if not isinstance(merge, bool):
            return web.json_response({"error": "merge must be a boolean"}, status=400)
        clean_target = target_id.strip() if isinstance(target_id, str) and target_id.strip() else None
        try:
            preset = choice_presets.import_preset(raw, target_preset_id=clean_target, merge=merge)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if preset is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response(
            {"status": "ok", "preset": preset},
            status=200 if clean_target else 201,
            headers={"Cache-Control": "no-store"},
        )

    async def handle_vending(request: web.Request) -> web.Response:
        _, pm, error = _get_gtnh_client(request)
        if error is not None:
            return error
        assert pm is not None
        return web.json_response(pm.vending.snapshot(
            category=request.query.get("category") or None,
            search=request.query.get("search", ""),
            only_available=request.query.get("only_available") in ("1", "true"),
        ))

    @_gtnh_post(allow_afk=True)
    async def handle_vending_coords(pm: GtnhClient, body: dict, inst_id: str) -> Optional[dict]:
        _validate_vending_coords(body)
        async with instance_mgr.get_instance_lock(inst_id):
            if instance_mgr.get_instance(inst_id) is not pm:
                return None
            return {"ok": True, "coords": instance_mgr.update_vending_coords(inst_id, body)}

    @_gtnh_post(allow_empty=True)
    async def handle_vending_locate(pm: GtnhClient, body: dict, inst_id: str) -> Optional[dict]:
        result = await pm.vending.locate_nearby(
            wallet_mode=_str_field(body, "wallet_mode", default="personal"),
        )
        if result.get("ok") and isinstance(result.get("coords"), dict):
            async with instance_mgr.get_instance_lock(inst_id):
                if instance_mgr.get_instance(inst_id) is not pm:
                    return None
                instance_mgr.update_vending_coords(inst_id, result["coords"])
        return result

    @_gtnh_post(allow_empty=True)
    async def handle_vending_open(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        return await pm.vending.open_session(wallet_mode=_str_field(body, "wallet_mode", default="personal"))

    @_gtnh_post(allow_empty=True)
    async def handle_vending_close(pm: GtnhClient, _body: dict, _inst_id: str) -> dict:
        return await pm.vending.close_session()

    @_gtnh_post(allow_empty=True)
    async def handle_vending_deposit(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        raw_slot = body.get("slot")
        slot = None if raw_slot is None else _int_field(body, "slot")
        return await pm.vending.deposit_held_coins(
            wallet_mode=_str_field(body, "wallet_mode", default="personal"),
            slot=slot,
        )

    @_gtnh_post(allow_empty=True)
    async def handle_vending_collect(pm: GtnhClient, _body: dict, _inst_id: str) -> dict:
        return await pm.vending.collect_output_items()

    @_gtnh_post(allow_empty=True)
    async def handle_vending_drop(pm: GtnhClient, _body: dict, _inst_id: str) -> dict:
        return await pm.vending.drop_output_items()

    @_gtnh_post()
    async def handle_vending_buy(pm: GtnhClient, body: dict, inst_id: str) -> dict:
        trade_group_id = _str_field(body, "trade_group_id")
        order = _int_field(body, "order")
        count = _int_field(body, "count", default=1)
        res = await pm.vending.buy_trade(
            trade_group_id,
            order,
            wallet_mode=_str_field(body, "wallet_mode", default="personal"),
            count=count,
            auto_collect=_bool_field(body, "auto_collect", True),
            keep_session_open=_bool_field(body, "keep_session_open", False),
            drop_output=_bool_field(body, "drop_output", False),
        )
        _audit(
            "vending.buy",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Vending buy {trade_group_id} #{order} x{count}",
            detail={"trade_group_id": trade_group_id, "order": order, "count": count},
        )
        return res

    async def handle_vending_auto_buy_get(request: web.Request) -> web.Response:
        _, pm, error = _get_gtnh_client(request, allow_afk=True)
        if error is not None:
            return error
        assert pm is not None
        return web.json_response({"ok": True, **pm.vending.get_auto_buy_status()})

    @_gtnh_post(allow_afk=True)
    async def handle_vending_auto_buy_save(pm: GtnhClient, body: dict, inst_id: str) -> Optional[dict]:
        updates = _vending_auto_buy_updates(body)
        async with instance_mgr.get_instance_lock(inst_id):
            if instance_mgr.get_instance(inst_id) is not pm:
                return None
            merged = {**pm.vending.auto_buy_config, **updates}
            if instance_mgr.update_vending_auto_buy_config(inst_id, merged) is None:
                return None
            return {"ok": True, **pm.vending.get_auto_buy_status()}

    @_gtnh_post(allow_empty=True)
    async def handle_vending_auto_buy_run(pm: GtnhClient, _body: dict, _inst_id: str) -> dict:
        return await pm.vending.run_auto_buy_now()

    async def handle_device_interact(request: web.Request) -> web.Response:
        body, error = await _instance_post_body(request, "default", allow_empty=True)
        if error is not None:
            return error
        error = await _enforce_instance_pin(request, "default", body)
        if error is not None:
            return error

        dk_cfg = config_mgr.get_device_keeper_config()
        try:
            x, y, z = (
                round(_block_coordinate(body.get(axis, dk_cfg.get(f"target_{axis}", block_keeper_defaults[axis])), axis))
                for axis in ("x", "y", "z")
            )
            timeout = float(_finite_number(body.get("timeout", dk_cfg.get("interaction_timeout", 4.0)), "timeout"))
            if timeout < 0:
                raise ValueError("timeout must be a finite, non-negative number")
        except (ValueError, OverflowError) as e:
            return web.json_response({"status": "error", "error": str(e)}, status=400)

        res = await proc_mgr.interact_block(x, y, z, timeout=timeout)
        if isinstance(res, dict) and res.get("status") == "error":
            return web.json_response(res, status=400)
        return web.json_response(res, status=200)

    async def handle_get_device_config(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response({
            "config": config_mgr.get_device_keeper_config(),
            "last_gui_status": proc_mgr.last_gui_status
        })

    async def handle_save_device_config(request: web.Request) -> web.Response:
        _, error = await _save_instance_settings(request, "default", device_keeper=True)
        if error is not None:
            return error
        return web.json_response({
            "success": True,
            "config": config_mgr.get_device_keeper_config(),
        })

    async def handle_device_status(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response({
            "last_gui_status": proc_mgr.last_gui_status,
            "config": config_mgr.get_device_keeper_config()
        })

    async def handle_radar_status(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        radar_cfg = config_mgr.get_radar_config()
        try:
            cards = config_mgr.get_radar_cards()
        except ValueError as e:
            return web.json_response({"status": "error", "error": str(e)}, status=400)
        return web.json_response({
            "status": "ok",
            "enabled": radar_cfg.get("enabled", False),
            "interval_seconds": radar_cfg.get("interval_seconds", 300),
            "selected_target": radar_cfg.get("selected_target", "front"),
            "anchor": radar_cfg.get("anchor", {}),
            "cards": cards,
            "last_status": getattr(proc_mgr, "last_radar_status", {}),
            "bot_online": proc_mgr.in_game_status == "online"
        })

    async def handle_radar_interact(request: web.Request) -> web.Response:
        body, error = await _instance_post_body(request, "default", allow_empty=True)
        if error is not None:
            return error
        error = await _enforce_instance_pin(request, "default", body)
        if error is not None:
            return error
        try:
            direction = _str_field(body, "direction", default="front")
            card = next((card for card in config_mgr.get_radar_cards() if card["id"] == direction), None)
            if card is None:
                raise ValueError("Unknown radar direction")
            for axis, coord in zip(("x", "y", "z"), card["coords"]):
                _block_coordinate(coord, axis)
        except ValueError as e:
            return web.json_response({"status": "error", "error": str(e)}, status=400)
        result = await proc_mgr.interact_radar(direction)
        return web.json_response(result)

    async def handle_save_radar_config(request: web.Request) -> web.Response:
        body, error = await _instance_post_body(request, "default")
        if error is not None:
            return error
        async with instance_mgr.get_instance_lock("default"):
            error = await _enforce_instance_pin(request, "default", body)
            if error is not None:
                return error
            try:
                updated = config_mgr.update_radar_config(body)
            except ValueError as e:
                return web.json_response({"status": "error", "error": str(e)}, status=400)
        _broadcast_instance_event("default", {"type": "radar_config", "instance": "default", "data": updated})
        return web.json_response({"status": "ok", "config": updated})

    async def handle_ws(request: web.Request) -> web.StreamResponse:
        if not check_auth(request, config_mgr):
            return web.Response(status=401, text="Unauthorized WebSocket")
        if not _check_cookie_origin(request):
            return web.Response(status=403, text="Cross-origin WebSocket rejected")

        ws = web.WebSocketResponse(heartbeat=20.0, timeout=2.0, max_msg_size=64 * 1024)
        _set_security_headers(ws)
        await ws.prepare(request)

        inst_id = request.query.get("instance", "default")
        pm = instance_mgr.get_instance(inst_id)
        if not check_auth(request, config_mgr):
            await ws.close(code=4401, message=b"Session expired or revoked", drain=False)
            return ws
        if pm is None:
            await ws.close(code=4404, message=b"Instance not found", drain=False)
            return ws

        session = ws_clients[ws] = _WebSocketSession(ws, request, config_mgr, inst_id)

        def unknown_instance(instance: Any) -> None:
            session.enqueue({
                "type": "error", "instance": instance if isinstance(instance, str) else None,
                "code": "instance_not_found", "error": "Instance not found",
            })

        def still_authenticated() -> bool:
            if session.close_reason is not None:
                return False
            if not config_mgr.validate_token(session.token):
                session.close(4401, b"Session expired or revoked")
                return False
            return True

        try:
            initial_since = _parse_since_seq(request.query.get("since_seq"))
            _enqueue_initial_state(session, inst_id, pm, since_seq=initial_since)
            async for msg in ws:
                if not still_authenticated() or msg.type == web.WSMsgType.ERROR:
                    break
                if msg.type != web.WSMsgType.TEXT:
                    continue
                try:
                    data = msg.json()
                except (ValueError, RecursionError):
                    data = None
                if not isinstance(data, dict):
                    session.enqueue({"type": "error", "code": "invalid_payload", "error": "Expected a JSON object"})
                    continue
                action = data.get("action") or data.get("type")
                current = data.get("instance", session.instance)
                if action == "switch_instance":
                    target = data.get("target_instance", data.get("instance_id", current))
                    pm = instance_mgr.get_instance(target) if isinstance(target, str) else None
                    if pm is None:
                        unknown_instance(target)
                        continue
                    session.instance = target
                    switch_since = _parse_since_seq(data.get("since_seq"))
                    _enqueue_initial_state(session, target, pm, since_seq=switch_since)
                elif action in ("get_status", "send"):
                    pm = instance_mgr.get_instance(current) if isinstance(current, str) else None
                    if pm is None:
                        unknown_instance(current)
                        continue
                    if action == "get_status":
                        session.enqueue({"type": "status", "instance": current, "data": pm.get_status()})
                        continue
                    command = data.get("command")
                    if not isinstance(command, str) or not command.strip():
                        continue
                    async with instance_mgr.get_instance_lock(current):
                        if instance_mgr.get_instance(current) is not pm:
                            unknown_instance(current)
                            continue
                        error = await _enforce_instance_pin(request, current, data)
                        if not still_authenticated():
                            break
                        if error is not None:
                            limited = error.status == 429
                            session.enqueue({
                                "type": "error", "instance": current,
                                "code": "pin_rate_limited" if limited else "pin_required",
                                "pin_required": True,
                                "error": _PIN_RATE_LIMIT_ERROR if limited else _PIN_REQUIRED_ERROR,
                            })
                            continue
                        await pm.send_input(command)
        finally:
            ws_clients.pop(ws, None)
            await session.finish()

        return ws

    async def handle_notifications_get(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response(notify_mgr.get_snapshot(), headers={"Cache-Control": "no-store"})

    async def handle_notifications_create(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        try:
            channel = notify_mgr.create_channel(body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        _audit(
            "notification.create",
            ok=True,
            summary=f"Created notification channel {channel.get('name', '')} ({channel.get('type', '')})",
            detail={"channel_id": channel.get("id"), "type": channel.get("type")},
        )
        return web.json_response(
            {"status": "ok", "channel": channel}, status=201, headers={"Cache-Control": "no-store"}
        )

    async def handle_notifications_update(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        ch_id = request.match_info["id"]
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        try:
            channel = notify_mgr.update_channel(ch_id, body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if channel is None:
            return web.json_response({"error": "Channel not found"}, status=404)
        _audit(
            "notification.update",
            ok=True,
            summary=f"Updated notification channel {channel.get('name', ch_id)}",
            detail={"channel_id": ch_id, "type": channel.get("type")},
        )
        return web.json_response(
            {"status": "ok", "channel": channel}, headers={"Cache-Control": "no-store"}
        )

    async def handle_notifications_delete(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        ch_id = request.match_info["id"]
        if not notify_mgr.delete_channel(ch_id):
            return web.json_response({"error": "Channel not found"}, status=404)
        _audit("notification.delete", ok=True, summary=f"Deleted notification channel {ch_id}", detail={"channel_id": ch_id})
        return web.json_response({"status": "ok"}, headers={"Cache-Control": "no-store"})

    async def handle_notifications_test(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        ch_id = request.match_info["id"]
        result = await notify_mgr.send_test(ch_id)
        if result is None:
            return web.json_response({"error": "Channel not found"}, status=404)
        return web.json_response(
            {**result, "history": notify_mgr.get_snapshot()["history"]},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_instance_telemetry(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        inst_id = request.match_info["id"]
        pm = instance_mgr.get_instance(inst_id)
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        if callable(getattr(pm, "telemetry_snapshot", None)):
            snap = pm.telemetry_snapshot()
        else:
            snap = {
                "health": None, "max_health": 20.0, "food": None, "saturation": None,
                "xp_level": 0, "xp_progress": 0.0, "total_xp": 0, "is_dead": False,
                "death_count": 0, "last_death": None, "death_history": [],
                "estimated_tps": None, "world_age": None, "time_of_day": None,
                "online_players": {}, "online_count": 0, "self_ping": None,
                "nearby_player_count": 0, "nearby_players": [],
                "known_seed": None,
            }
        return web.json_response(snap, headers={"Cache-Control": "no-store"})

    async def handle_instance_respawn(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await _instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        assert body is not None
        expected = instance_mgr.get_instance(inst_id)
        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None or pm is not expected:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await _enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            if not callable(getattr(pm, "respawn", None)):
                return web.json_response({"ok": False, "error": "Instance does not support respawn"}, status=400)
            try:
                res = await pm.respawn()
            except (ValueError, RuntimeError, OverflowError, StructError) as exc:
                return web.json_response({"ok": False, "error": str(exc)}, status=400)
        _audit(
            "instance.respawn",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Respawn requested for {inst_id}",
            detail={"code": res.get("code")},
        )
        return _action_response(res)

    async def handle_container_get(request: web.Request) -> web.Response:
        _, pm, error = _get_gtnh_client(request)
        if error is not None:
            return error
        assert pm is not None
        return web.json_response(pm.container_snapshot(), headers={"Cache-Control": "no-store"})

    @_gtnh_post(allow_empty=True)
    async def handle_container_open(pm: GtnhClient, body: dict, inst_id: str) -> dict:
        if getattr(pm, "vending", None) is not None and getattr(pm.vending, "session_open", False):
            res = {
                "ok": False,
                "code": "vending_session_open",
                "error": "Vending Machine session is open; close it before opening a container",
                "open": False,
            }
            _audit("container.open", instance=inst_id, ok=False, summary="Blocked by active VendingMachine session", detail={"code": "vending_session_open"})
            return res

        keeper = pm.afk.config["block_keeper"] if hasattr(pm, "afk") else block_keeper_defaults
        coord_keys = ("x", "y", "z")
        present = [axis for axis in coord_keys if axis in body and body[axis] is not None]
        if present and len(present) < 3:
            raise ValueError("Provide all three x, y, z coordinates, or omit all to use Block Keeper coordinates")
        if present:
            x, y, z = (int(_block_coordinate(_int_field(body, axis), axis)) for axis in coord_keys)
        else:
            x, y, z = (int(_block_coordinate(keeper[axis], axis)) for axis in coord_keys)

        if "dim" in body and body["dim"] is not None:
            req_dim = _int_field(body, "dim")
            if getattr(pm, "in_game_status", "offline") == "online" and req_dim != getattr(pm, "dimension", 0):
                return {
                    "ok": False,
                    "code": "wrong_dimension",
                    "error": f"Player is in DIM {pm.dimension}, not target DIM {req_dim}",
                    "open": False,
                }

        direction = _int_field(body, "direction", default=int(keeper["direction"]))
        if not 0 <= direction <= 5:
            raise ValueError("direction must be between 0 and 5")
        timeout = float(_finite_number(body.get("timeout", 4.0), "timeout"))
        if not 0.1 <= timeout <= 30.0:
            raise ValueError("timeout must be between 0.1 and 30.0")

        res = await pm.open_container(x, y, z, direction=direction, timeout=timeout)
        _audit(
            "container.open",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Open container ({x}, {y}, {z})",
            detail={"x": x, "y": y, "z": z, "direction": direction, "code": res.get("code")},
        )
        return res

    @_gtnh_post()
    async def handle_container_click(pm: GtnhClient, body: dict, inst_id: str) -> dict:
        if getattr(pm, "vending", None) is not None and getattr(pm.vending, "session_open", False):
            return {
                "ok": False,
                "code": "vending_session_open",
                "error": "Vending Machine session is open; close it before interacting with another container",
            }
        slot = _int_field(body, "slot")
        button = _int_field(body, "button", default=0)
        mode = _int_field(body, "mode", default=0)
        timeout = float(_finite_number(body.get("timeout", 3.0), "timeout"))
        if not 0.1 <= timeout <= 30.0:
            raise ValueError("timeout must be between 0.1 and 30.0")
        res = await pm.click_container_slot(slot, button=button, mode=mode, timeout=timeout)
        _audit(
            "container.click",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Container click slot {slot} (mode={mode}, button={button})",
            detail={"slot": slot, "button": button, "mode": mode, "accepted": res.get("accepted")},
        )
        return res

    @_gtnh_post(allow_empty=True)
    async def handle_container_close(pm: GtnhClient, _body: dict, inst_id: str) -> dict:
        if getattr(pm, "vending", None) is not None and getattr(pm.vending, "session_open", False):
            return {
                "ok": False,
                "code": "vending_session_open",
                "error": "Vending Machine session is open; close it from the Vending panel",
            }
        res = await pm.close_container()
        _audit("container.close", instance=inst_id, ok=bool(res.get("ok")), summary="Close container")
        return res

    async def handle_audit_list(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        raw_limit = request.query.get("limit", "100")
        if not re.fullmatch(r"[+-]?[0-9]+", raw_limit):
            return web.json_response({"error": "limit must be an integer"}, status=400)
        limit = int(raw_limit)
        if not 1 <= limit <= 500:
            return web.json_response({"error": "limit must be between 1 and 500"}, status=400)
        action_filter = (request.query.get("action") or "").strip() or None
        instance_filter = (request.query.get("instance") or "").strip() or None
        entries = audit_log.list_entries(limit=limit, action=action_filter, instance=instance_filter)
        return web.json_response({"entries": entries}, headers={"Cache-Control": "no-store"})

    async def handle_backup_export(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request, allow_empty=True)
        if error is not None:
            return error
        assert body is not None
        try:
            include_secrets = _bool_field(body, "include_secrets", default=False)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        passphrase = body.get("passphrase")
        if passphrase is not None and not isinstance(passphrase, str):
            return web.json_response({"error": "passphrase must be a string"}, status=400)
        try:
            bundle = await asyncio.to_thread(
                export_bundle,
                instance_mgr.base_dir,
                include_secrets=include_secrets,
                passphrase=passphrase,
                config_mgr=config_mgr,
            )
        except ValueError as exc:
            _audit("backup.export", ok=False, summary=f"Backup export failed: {exc}", detail={"includes_secrets": include_secrets})
            return web.json_response({"error": str(exc)}, status=400)
        _audit(
            "backup.export",
            ok=True,
            summary=f"Exported portable backup (secrets={'encrypted' if include_secrets else 'omitted'})",
            detail={"includes_secrets": include_secrets},
        )
        return web.json_response(bundle, headers={"Cache-Control": "no-store"})

    async def handle_backup_import(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        if "bundle" in body:
            raw_bundle = body.get("bundle")
            try:
                merge = _bool_field(body, "merge", default=True)
            except ValueError as exc:
                return web.json_response({"error": str(exc)}, status=400)
            passphrase = body.get("passphrase")
        else:
            raw_bundle = body
            merge = True
            passphrase = None

        if not isinstance(raw_bundle, dict):
            return web.json_response({"error": "bundle must be a JSON object"}, status=400)
        if passphrase is not None and not isinstance(passphrase, str):
            return web.json_response({"error": "passphrase must be a string"}, status=400)

        async with backup_import_lock:
            try:
                result = await asyncio.to_thread(
                    import_bundle,
                    instance_mgr.base_dir,
                    raw_bundle,
                    passphrase=passphrase,
                    merge=merge,
                    config_mgr=config_mgr,
                )
            except ValueError as exc:
                _audit("backup.import", ok=False, summary=f"Backup import rejected: {exc}", detail={"merge": merge})
                return web.json_response({"error": str(exc)}, status=400)

            if callable(getattr(choice_presets, "reload", None)):
                choice_presets.reload()
            elif callable(getattr(choice_presets, "_load", None)):
                choice_presets._presets = choice_presets._load()

            if callable(getattr(notify_mgr, "reload", None)):
                notify_mgr.reload()

            reloaded_instances = await instance_mgr.reload_from_disk_async()
            for inst_id in reloaded_instances["removed"]:
                sub_entry = proc_subscribers.pop(inst_id, None)
                if sub_entry:
                    old_pm, old_cb = sub_entry
                    with suppress(Exception):
                        old_pm.unsubscribe(old_cb)
                notify_mgr.forget_instance(inst_id)
                event = {"type": "instance_deleted", "instance": inst_id}
                for session in ws_clients.values():
                    if session.instance == inst_id:
                        session.instance = "default"
                        session.enqueue({**event, "fallback": "default"})
                    else:
                        session.enqueue(event)
            for inst_id in reloaded_instances["added"]:
                pm_added = instance_mgr.get_instance(inst_id)
                if pm_added is not None:
                    bind_proc_broadcast(inst_id, pm_added)
                info = instance_mgr.get_instance_info(inst_id)
                if info is not None:
                    data = info.to_dict()
                    for session in ws_clients.values():
                        session.enqueue({"type": "instance_created", "instance": inst_id, "data": data})
            for inst_id in reloaded_instances["updated"]:
                info = instance_mgr.get_instance_info(inst_id)
                if info is not None:
                    data = info.to_dict()
                    for session in ws_clients.values():
                        session.enqueue({"type": "instance_updated", "instance": inst_id, "data": data})

        _audit(
            "backup.import",
            ok=True,
            summary=f"Restored backup (merge={merge}, secrets_decrypted={bool(result.get('secrets_decrypted'))})",
            detail={
                "merge": merge,
                "secrets_decrypted": bool(result.get("secrets_decrypted")),
                "restored": result.get("restored"),
            },
        )
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def handle_healthz(request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"}, headers={"Cache-Control": "no-store"})

    def _parse_query_bool(raw: Optional[str], default: bool) -> bool:
        if raw is None or raw == "":
            return default
        lowered = raw.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no"):
            return False
        raise ValueError("Expected boolean query value ('true' or 'false')")

    def _has_inline_port(raw_host: str) -> bool:
        stripped = raw_host.strip()
        if stripped.startswith("["):
            _, bracket, suffix = stripped[1:].partition("]")
            return bool(bracket and suffix.startswith(":"))
        return stripped.count(":") == 1

    async def handle_network_egress(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        mc_status = get_mc_egress_status()
        auth_status = get_auth_egress_status()
        notify_status = get_network_status()
        return web.json_response(
            {
                "ok": True,
                **mc_status,
                "mc": mc_status,
                "auth": auth_status,
                "notifications": notify_status,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_ping(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        body, error = await _parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        raw_host = body.get("host", body.get("server_host"))
        if not isinstance(raw_host, str):
            return web.json_response({"ok": False, "error": "host must be a string"}, status=400)
        raw_port = body.get("port", body.get("server_port", 25565))
        try:
            host, port = parse_server_address(raw_host, raw_port)
            forge = _bool_field(body, "forge", default=True)
            timeout = float(_finite_number(body.get("timeout", 10.0), "timeout"))
            if not 0.2 <= timeout <= 30.0:
                raise ValueError("timeout must be between 0.2 and 30.0")
            if "explicit_port" in body:
                explicit_port = _bool_field(body, "explicit_port")
            else:
                explicit_port = _has_inline_port(raw_host)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        try:
            result = await ping_minecraft_server(
                host,
                port,
                forge=forge,
                timeout=timeout,
                explicit_port=explicit_port,
            )
        except (
            OSError,
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            ValueError,
            RuntimeError,
            StructError,
            IndexError,
        ) as exc:
            return web.json_response(
                {"ok": False, "error": f"Server ping failed ({type(exc).__name__}): {exc}"},
                status=502,
                headers={"Cache-Control": "no-store"},
            )
        return web.json_response({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    async def handle_instance_ping(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        inst_id = request.match_info["id"]
        meta = instance_mgr.instances_meta.get(inst_id)
        pm = instance_mgr.get_instance(inst_id)
        if meta is None or pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)

        host, port = instance_mgr._saved_server_address(meta)
        try:
            forge = _parse_query_bool(request.query.get("forge"), bool(getattr(pm, "forge", True)))
            raw_timeout = request.query.get("timeout")
            timeout = float(_finite_number(raw_timeout, "timeout")) if raw_timeout else 10.0
            if not 0.2 <= timeout <= 30.0:
                raise ValueError("timeout must be between 0.2 and 30.0")
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        try:
            result = await ping_minecraft_server(host, port, forge=forge, timeout=timeout)
        except (
            OSError,
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            ValueError,
            RuntimeError,
            StructError,
            IndexError,
        ) as exc:
            return web.json_response(
                {"ok": False, "error": f"Server ping failed ({type(exc).__name__}): {exc}"},
                status=502,
                headers={"Cache-Control": "no-store"},
            )

        baseline_mods = pm.known_mod_list() if callable(getattr(pm, "known_mod_list", None)) else {}
        remote_mods = result.get("modinfo", {}).get("mods", {})
        mod_diff = (
            compute_mod_diff(baseline_mods, remote_mods)
            if baseline_mods and isinstance(remote_mods, dict)
            else None
        )
        return web.json_response(
            {
                "ok": True,
                "instance": inst_id,
                **result,
                "mod_diff": mod_diff,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_instance_packet_tap_get(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        inst_id = request.match_info["id"]
        pm = instance_mgr.get_instance(inst_id)
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)

        raw_limit = request.query.get("limit", "100")
        if not re.fullmatch(r"[+-]?[0-9]+", raw_limit):
            return web.json_response({"error": "limit must be an integer"}, status=400)
        limit = int(raw_limit)
        if not 1 <= limit <= 500:
            return web.json_response({"error": "limit must be between 1 and 500"}, status=400)

        direction = (request.query.get("dir") or "all").strip().lower()
        if direction not in ("all", "s2c", "c2s"):
            return web.json_response({"error": "dir must be 'all', 's2c', or 'c2s'"}, status=400)

        channel = (request.query.get("channel") or "").strip()
        try:
            include_skipped = _parse_query_bool(request.query.get("include_skipped"), True)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        tap = getattr(pm, "packet_tap", None)
        if tap is not None:
            snap = tap.snapshot(
                limit=limit,
                direction=direction,
                channel=channel,
                include_skipped=include_skipped,
            )
        else:
            snap = {
                "stats": {
                    "total_rx": 0,
                    "total_tx": 0,
                    "skipped_rx": 0,
                    "bytes_rx": 0,
                    "bytes_tx": 0,
                    "bytes_skipped": 0,
                    "channel_counts": {},
                    "buffered": 0,
                    "capacity": 256,
                },
                "entries": [],
            }
        return web.json_response(snap, headers={"Cache-Control": "no-store"})

    async def handle_instance_packet_tap_clear(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        _, error = await _instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        pm = instance_mgr.get_instance(inst_id)
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        tap = getattr(pm, "packet_tap", None)
        if tap is not None:
            tap.clear()
            stats = tap.stats()
        else:
            stats = {}
        _audit("packet_tap.clear", instance=inst_id, ok=True, summary=f"Cleared packet tap for {inst_id}")
        return web.json_response({"ok": True, "stats": stats}, headers={"Cache-Control": "no-store"})

    async def handle_instance_waypoints_get(request: web.Request) -> web.Response:
        if not check_auth(request, config_mgr):
            return web.json_response({"error": "Unauthorized"}, status=401)
        inst_id = request.match_info["id"]
        pm = instance_mgr.get_instance(inst_id)
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)

        category = (request.query.get("category") or "").strip()
        if category and category not in VALID_WAYPOINT_CATEGORIES:
            return web.json_response(
                {"error": f"category must be one of {', '.join(VALID_WAYPOINT_CATEGORIES)}"},
                status=400,
            )
        store = getattr(pm, "waypoints", None)
        items = store.list_waypoints(category=category or None) if store is not None else []
        current_pos = (
            pm.current_position_snapshot()
            if callable(getattr(pm, "current_position_snapshot", None))
            else None
        )
        return web.json_response(
            {
                "waypoints": items,
                "known_seed": getattr(pm, "known_seed", None),
                "current_pos": current_pos,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_instance_waypoints_add(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await _instance_post_body(request, inst_id)
        if error is not None:
            return error
        assert body is not None

        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await _enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            store = getattr(pm, "waypoints", None)
            if store is None:
                return web.json_response({"ok": False, "error": "Instance does not support waypoints"}, status=400)

            try:
                label = _str_field(body, "label")
                category = _str_field(body, "category", default="custom")
                note = "" if body.get("note") is None else _str_field(body, "note", default="")

                coord_keys = ("x", "y", "z")
                present = [axis for axis in coord_keys if axis in body and body[axis] is not None]
                current_pos = (
                    pm.current_position_snapshot()
                    if callable(getattr(pm, "current_position_snapshot", None))
                    else None
                )
                if not present:
                    if current_pos is None:
                        return web.json_response(
                            {
                                "ok": False,
                                "code": "offline",
                                "error": "Instance is offline or position not yet synced; provide explicit x, y, z",
                            },
                            status=400,
                        )
                    x, y, z = current_pos["x"], current_pos["y"], current_pos["z"]
                    if "dim" in body and body["dim"] is not None:
                        dim = _int_field(body, "dim")
                    else:
                        dim = current_pos["dim"]
                elif len(present) < 3:
                    raise ValueError(
                        "Provide all three x, y, z coordinates, or omit all to use current online position"
                    )
                else:
                    x = _int_field(body, "x")
                    y = _int_field(body, "y")
                    z = _int_field(body, "z")
                    if "dim" in body and body["dim"] is not None:
                        dim = _int_field(body, "dim")
                    elif current_pos is not None:
                        dim = current_pos["dim"]
                    else:
                        dim = int(getattr(pm, "dimension", 0))

                wp = store.add_waypoint(
                    label=label,
                    x=x,
                    y=y,
                    z=z,
                    dim=dim,
                    category=category,
                    note=note,
                )
            except ValueError as exc:
                return web.json_response({"ok": False, "error": str(exc)}, status=400)

        _audit(
            "waypoint.create",
            instance=inst_id,
            ok=True,
            summary=f"Saved waypoint '{wp['label']}' ({wp['x']}, {wp['y']}, {wp['z']}) in DIM {wp['dim']}",
            detail={"waypoint_id": wp["id"], "category": wp["category"]},
        )
        return web.json_response(
            {"ok": True, "waypoint": wp},
            status=201,
            headers={"Cache-Control": "no-store"},
        )

    async def handle_instance_waypoints_delete(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        wp_id = request.match_info["wp_id"]
        body, error = await _instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        assert body is not None

        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await _enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            store = getattr(pm, "waypoints", None)
            if store is None or not store.delete_waypoint(wp_id):
                return web.json_response({"ok": False, "error": "Waypoint not found"}, status=404)

        _audit(
            "waypoint.delete",
            instance=inst_id,
            ok=True,
            summary=f"Deleted waypoint {wp_id}",
            detail={"waypoint_id": wp_id},
        )
        return web.json_response(
            {"ok": True, "deleted": wp_id},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_index(request: web.Request) -> web.StreamResponse:
        static_dir = os.path.join(os.path.dirname(__file__), "static")
        index_file = os.path.join(static_dir, "index.html")
        if os.path.exists(index_file):
            return web.FileResponse(
                index_file,
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"}
            )
        return web.Response(
            text="<!DOCTYPE html><html><head><meta charset='utf-8'><title>MCC Web Panel</title></head><body><h1>MCC Web Panel</h1><p>Static frontend not yet installed.</p></body></html>",
            content_type="text/html"
        )

    # Routes registration
    app.router.add_get("/healthz", handle_healthz)
    app.router.add_get("/", handle_index)
    app.router.add_post("/api/auth", handle_auth)
    app.router.add_get("/api/auth/check", handle_auth_check)
    app.router.add_post("/api/auth/password", handle_auth_password)
    app.router.add_post("/api/auth/logout", handle_logout)
    app.router.add_post("/api/logout", handle_logout)
    app.router.add_get("/api/status", handle_status)
    app.router.add_post("/api/start", handle_start)
    app.router.add_post("/api/stop", handle_stop)
    app.router.add_post("/api/send", handle_send)
    app.router.add_get("/api/network/egress", handle_network_egress)
    app.router.add_post("/api/ping", handle_ping)

    # Multi-instance routes
    app.router.add_get("/api/instances", handle_list_instances)
    app.router.add_post("/api/instances", handle_create_instance)
    app.router.add_post("/api/instances/{id}/start", handle_instance_start)
    app.router.add_post("/api/instances/{id}/stop", handle_instance_stop)
    app.router.add_post("/api/instances/{id}/command", handle_instance_command)
    app.router.add_get("/api/instances/{id}/config", handle_get_config)
    app.router.add_post("/api/instances/{id}/config", handle_save_config)
    app.router.add_post("/api/instances/{id}/mode", handle_instance_mode)
    app.router.add_get("/api/instances/{id}/afk", handle_instance_afk_get)
    app.router.add_post("/api/instances/{id}/afk", handle_instance_afk_save)
    app.router.add_get("/api/instances/{id}/telemetry", handle_instance_telemetry)
    app.router.add_get("/api/instances/{id}/ping", handle_instance_ping)
    app.router.add_get("/api/instances/{id}/packet-tap", handle_instance_packet_tap_get)
    app.router.add_post("/api/instances/{id}/packet-tap/clear", handle_instance_packet_tap_clear)
    app.router.add_get("/api/instances/{id}/waypoints", handle_instance_waypoints_get)
    app.router.add_post("/api/instances/{id}/waypoints", handle_instance_waypoints_add)
    app.router.add_delete("/api/instances/{id}/waypoints/{wp_id}", handle_instance_waypoints_delete)
    app.router.add_post("/api/instances/{id}/respawn", handle_instance_respawn)
    app.router.add_post("/api/instances/{id}/block/interact", handle_instance_block_interact)
    app.router.add_patch("/api/instances/{id}", handle_instance_update)
    app.router.add_delete("/api/instances/{id}", handle_instance_delete)

    # GTNH interactive routes
    app.router.add_get("/api/catalog/stats", handle_catalog_stats)
    app.router.add_get("/api/catalog/icon/{icon_key}", handle_catalog_icon)
    app.router.add_get("/api/instances/{id}/inventory", handle_inventory)
    app.router.add_post("/api/instances/{id}/inventory/click", handle_inventory_click)
    app.router.add_post("/api/instances/{id}/inventory/swap", handle_inventory_swap)
    app.router.add_post("/api/instances/{id}/inventory/hotbar", handle_inventory_hotbar)
    app.router.add_post("/api/instances/{id}/inventory/drop", handle_inventory_drop)
    app.router.add_post("/api/instances/{id}/inventory/use", handle_inventory_use)
    app.router.add_get("/api/instances/{id}/container", handle_container_get)
    app.router.add_post("/api/instances/{id}/container/open", handle_container_open)
    app.router.add_post("/api/instances/{id}/container/click", handle_container_click)
    app.router.add_post("/api/instances/{id}/container/close", handle_container_close)
    app.router.add_get("/api/instances/{id}/quests", handle_quests)
    app.router.add_post("/api/instances/{id}/quests/sync", handle_quests_sync)
    app.router.add_post("/api/instances/{id}/quests/choice", handle_quests_choice)
    app.router.add_post("/api/instances/{id}/quests/detect", handle_quests_detect)
    app.router.add_post("/api/instances/{id}/quests/claim", handle_quests_claim)
    app.router.add_post("/api/instances/{id}/quests/claim-all", handle_quests_claim_all)
    app.router.add_get("/api/instances/{id}/quests/choice-catalog", handle_quests_choice_catalog)
    app.router.add_post("/api/instances/{id}/quests/choice-preset", handle_quests_bind_choice_preset)
    app.router.add_post("/api/instances/{id}/quests/choice-preset/capture", handle_quests_capture_choice_preset)
    app.router.add_get("/api/quest-choice-presets", handle_choice_presets_list)
    app.router.add_post("/api/quest-choice-presets", handle_choice_presets_create)
    app.router.add_post("/api/quest-choice-presets/import", handle_choice_presets_import)
    app.router.add_get("/api/quest-choice-presets/{preset_id}", handle_choice_presets_get)
    app.router.add_patch("/api/quest-choice-presets/{preset_id}", handle_choice_presets_update)
    app.router.add_delete("/api/quest-choice-presets/{preset_id}", handle_choice_presets_delete)
    app.router.add_put("/api/quest-choice-presets/{preset_id}/entries", handle_choice_presets_set_entry)
    app.router.add_delete("/api/quest-choice-presets/{preset_id}/entries", handle_choice_presets_delete_entry)
    app.router.add_get("/api/quest-choice-presets/{preset_id}/export", handle_choice_presets_export)
    app.router.add_get("/api/instances/{id}/vending", handle_vending)
    app.router.add_post("/api/instances/{id}/vending/coords", handle_vending_coords)
    app.router.add_post("/api/instances/{id}/vending/locate", handle_vending_locate)
    app.router.add_post("/api/instances/{id}/vending/session/open", handle_vending_open)
    app.router.add_post("/api/instances/{id}/vending/session/close", handle_vending_close)
    app.router.add_post("/api/instances/{id}/vending/deposit", handle_vending_deposit)
    app.router.add_post("/api/instances/{id}/vending/collect", handle_vending_collect)
    app.router.add_post("/api/instances/{id}/vending/drop", handle_vending_drop)
    app.router.add_post("/api/instances/{id}/vending/buy", handle_vending_buy)
    app.router.add_get("/api/instances/{id}/vending/auto-buy", handle_vending_auto_buy_get)
    app.router.add_post("/api/instances/{id}/vending/auto-buy", handle_vending_auto_buy_save)
    app.router.add_post("/api/instances/{id}/vending/auto-buy/run", handle_vending_auto_buy_run)

    app.router.add_get("/api/notifications", handle_notifications_get)
    app.router.add_post("/api/notifications/channels", handle_notifications_create)
    app.router.add_patch("/api/notifications/channels/{id}", handle_notifications_update)
    app.router.add_delete("/api/notifications/channels/{id}", handle_notifications_delete)
    app.router.add_post("/api/notifications/channels/{id}/test", handle_notifications_test)
    app.router.add_get("/api/audit", handle_audit_list)
    app.router.add_post("/api/backup/export", handle_backup_export)
    app.router.add_post("/api/backup/import", handle_backup_import)
    app.router.add_get("/api/config", handle_get_config)
    app.router.add_post("/api/config", handle_save_config)
    app.router.add_post("/api/device/interact", handle_device_interact)
    app.router.add_get("/api/device/config", handle_get_device_config)
    app.router.add_post("/api/device/config", handle_save_device_config)
    app.router.add_get("/api/device/status", handle_device_status)
    app.router.add_get("/api/radar/status", handle_radar_status)
    app.router.add_post("/api/radar/interact", handle_radar_interact)
    app.router.add_post("/api/radar/config", handle_save_radar_config)
    app.router.add_get("/ws", handle_ws)

    static_dir = os.path.join(os.path.dirname(__file__), "static")
    if not os.path.exists(static_dir):
        try:
            os.makedirs(static_dir, exist_ok=True)
        except Exception:
            pass
    if os.path.exists(static_dir):
        app.router.add_static("/static/", static_dir)

    return app
