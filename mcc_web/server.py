import os
import re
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

from .config import (
    ConfigManager,
    TOKEN_LIFETIME,
    _block_coordinate,
    _block_keeper_settings,
    _finite_number,
    _token_digest,
)
from .gtnh.afk import DEFAULT_AFK_CONFIG
from .gtnh.client import GtnhClient, VALID_MODES
from .instances import (
    MultiInstanceManager,
    SAFE_ID_PATTERN,
    VALID_ACCOUNT_TYPES,
    parse_server_address,
    resolve_auth_server_url,
)

# Use web.AppKey when available (aiohttp >= 3.9) to follow official standard without warnings
if hasattr(web, "AppKey"):
    CONFIG_MGR_KEY: Any = web.AppKey("config_mgr", ConfigManager)
    PROC_MGR_KEY: Any = web.AppKey("proc_mgr", Any)
    INSTANCE_MGR_KEY: Any = web.AppKey("instance_mgr", MultiInstanceManager)
    WS_CLIENTS_KEY: Any = web.AppKey("ws_clients", dict)
else:
    CONFIG_MGR_KEY = "config_mgr"
    PROC_MGR_KEY = "proc_mgr"
    INSTANCE_MGR_KEY = "instance_mgr"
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
        self._queue: asyncio.Queue[Optional[dict]] = asyncio.Queue(_WS_QUEUE_SIZE)
        self.close_reason: Optional[tuple[int, bytes]] = None
        self.writer = asyncio.create_task(self._write())

    def enqueue(self, payload: dict) -> None:
        if self.close_reason is not None or self.ws.closed:
            return
        try:
            self._queue.put_nowait(payload)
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

    ws_clients: dict[web.WebSocketResponse, _WebSocketSession] = {}
    app[WS_CLIENTS_KEY] = ws_clients

    block_keeper_defaults = DEFAULT_AFK_CONFIG["block_keeper"]

    # Process manager subscribers map to clean up on shutdown
    proc_subscribers: Dict[str, Any] = {}
    auth_failures = _FailureLimiter(10)
    pin_failures = _FailureLimiter(5)
    password_change_lock = asyncio.Lock()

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
        if res.get("code") in ("inventory_full", "choice_required"):
            return web.json_response(res, status=409)
        return web.json_response(res, status=400)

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
        if getattr(pm, "quests", None) is not None:
            yield {"type": "quests", "instance": inst_id, "data": pm.quests.summary()}
        if getattr(pm, "vending", None) is not None:
            yield {"type": "vending", "instance": inst_id, "data": pm.vending._summary()}

    def _enqueue_initial_state(session: _WebSocketSession, inst_id: str, pm: Any) -> None:
        session.enqueue({"type": "status", "instance": inst_id, "data": pm.get_status()})
        for item in pm.ring_buffer.get_all():
            session.enqueue({"type": "log", "instance": inst_id, "data": item})
        if hasattr(pm, "afk"):
            session.enqueue({"type": "afk", "instance": inst_id, "data": pm.afk.get_status()})
        for event in _gtnh_snapshot_events(inst_id, pm):
            session.enqueue(event)
        if getattr(pm, "pending_auth", None):
            session.enqueue({"type": "auth_prompt", "instance": inst_id, "data": pm.pending_auth})

    def _broadcast_instance_event(inst_id: str, payload: Dict[str, Any]):
        for session in ws_clients.values():
            if session.instance == inst_id:
                session.enqueue(payload)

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
                data = dict(item)
                data.setdefault("instance", inst_id)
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

    async def on_shutdown(_app: web.Application):
        for pm, cb in list(proc_subscribers.values()):
            with suppress(Exception):
                pm.unsubscribe(cb)
        sessions = list(ws_clients.values())
        for session in sessions:
            session.close(web.WSCloseCode.GOING_AWAY, b"Server shutdown")
        await asyncio.gather(*(session.finish() for session in sessions))
        for _inst_id, pm in list(instance_mgr.proc_managers.items()):
            with suppress(Exception):
                await pm.stop()
        with suppress(Exception):
            instance_mgr.close()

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
            return error
        token = config_mgr.create_token(expected_password_hash=password_hash)
        if token is None:
            return web.json_response({"success": False, "error": "Password changed; sign in again"}, status=401)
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
        return _auth_response(request, token)

    async def handle_logout(request: web.Request) -> web.Response:
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        token = _request_token(request)
        if token and not config_mgr.revoke_token(token):
            resp = web.json_response({"success": False, "error": "Unauthorized"}, status=401)
        else:
            resp = web.json_response({"success": True})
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
        return web.json_response(data, status=201)

    async def handle_instance_start(request: web.Request) -> web.Response:
        return await _handle_instance_lifecycle(request, request.match_info["id"], start=True)

    async def handle_instance_stop(request: web.Request) -> web.Response:
        return await _handle_instance_lifecycle(request, request.match_info["id"], start=False)

    async def handle_instance_command(request: web.Request) -> web.Response:
        return await _handle_command(request, request.match_info["id"])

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
        event = {"type": "instance_deleted", "instance": inst_id}
        for session in ws_clients.values():
            if session.instance == inst_id:
                session.instance = "default"
                session.enqueue({**event, "fallback": "default"})
            else:
                session.enqueue(event)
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
            try:
                updated = instance_mgr.update_instance_config(inst_id, body, config_mgr)
            except ValueError as e:
                return None, web.json_response({"error": str(e)}, status=400)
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
        _, pm, error = _get_gtnh_client(request)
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
        return web.json_response(pm.quests.snapshot(
            chapter_id=request.query.get("chapter") or None,
            only_claimable=request.query.get("only_claimable") in ("1", "true"),
            search=request.query.get("search", ""),
            offset=offset,
            limit=limit,
        ))

    @_gtnh_post(allow_empty=True)
    async def handle_quests_sync(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        await pm.quests.request_sync(
            config=_bool_field(body, "config", True), progress=_bool_field(body, "progress", True)
        )
        return {"ok": True}

    @_gtnh_post()
    async def handle_quests_choice(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        return await pm.quests.select_choice(
            _str_field(body, "quest_id"),
            _int_field(body, "reward_id"),
            _int_field(body, "selection"),
        )

    @_gtnh_post(allow_empty=True)
    async def handle_quests_detect(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        quest_ids = body.get("quest_ids")
        if quest_ids is not None and (
            not isinstance(quest_ids, list) or not all(isinstance(quest_id, str) for quest_id in quest_ids)
        ):
            raise ValueError("quest_ids must be a list of strings")
        return await pm.quests.detect_quests(quest_ids=quest_ids)

    @_gtnh_post()
    async def handle_quests_claim(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        return await pm.quests.claim_quest(
            _str_field(body, "quest_id"),
            force=_bool_field(body, "force", False),
            force_choice=_bool_field(body, "force_choice", False),
            drop_after_claim=_bool_field(body, "drop_after_claim", False),
        )

    @_gtnh_post(allow_empty=True)
    async def handle_quests_claim_all(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        raw_chapter = body.get("chapter_id")
        chapter_id = None if raw_chapter is None else _str_field(body, "chapter_id")
        return await pm.quests.claim_all(
            force=_bool_field(body, "force", False),
            force_choice=_bool_field(body, "force_choice", True),
            chapter_id=chapter_id,
            drop_after_claim=_bool_field(body, "drop_after_claim", False),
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
    async def handle_vending_buy(pm: GtnhClient, body: dict, _inst_id: str) -> dict:
        return await pm.vending.buy_trade(
            _str_field(body, "trade_group_id"),
            _int_field(body, "order"),
            wallet_mode=_str_field(body, "wallet_mode", default="personal"),
            count=_int_field(body, "count", default=1),
            auto_collect=_bool_field(body, "auto_collect", True),
            keep_session_open=_bool_field(body, "keep_session_open", False),
            drop_output=_bool_field(body, "drop_output", False),
        )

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
            _enqueue_initial_state(session, inst_id, pm)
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
                    _enqueue_initial_state(session, target, pm)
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

    async def handle_healthz(request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"}, headers={"Cache-Control": "no-store"})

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
    app.router.add_post("/api/instances/{id}/block/interact", handle_instance_block_interact)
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
    app.router.add_get("/api/instances/{id}/quests", handle_quests)
    app.router.add_post("/api/instances/{id}/quests/sync", handle_quests_sync)
    app.router.add_post("/api/instances/{id}/quests/choice", handle_quests_choice)
    app.router.add_post("/api/instances/{id}/quests/detect", handle_quests_detect)
    app.router.add_post("/api/instances/{id}/quests/claim", handle_quests_claim)
    app.router.add_post("/api/instances/{id}/quests/claim-all", handle_quests_claim_all)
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
