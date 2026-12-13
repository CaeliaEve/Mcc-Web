"""HTTP/WebSocket application factory, security middleware, and lifecycle hooks.

Route handlers live in ``mcc_web.routes`` (`auth`, `instances`, `gtnh`, `ops`, `ws`)
and share runtime dependencies through :class:`mcc_web.context.AppContext`.
Module-level symbols and monkeypatch targets (`json`, `asyncio`, `monotonic`,
`__file__`, `_WS_QUEUE_SIZE`, `_WS_SEND_TIMEOUT`, `_FailureLimiter`, `_client_ip`,
`AppKey` constants, and `create_app`) remain anchored here for full compatibility.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from time import monotonic
from typing import Any, Callable, Optional

from aiohttp import web

from .audit import AuditLog
from .config import ConfigManager
from .context import (
    _AUTH_RATE_LIMIT_ERROR,
    _PIN_RATE_LIMIT_ERROR,
    _PIN_REQUIRED_ERROR,
    AppContext,
    _bearer_token,
    _check_cookie_origin,
    _client_ip,
    _is_https,
    _is_trusted_proxy,
    _parse_ip,
    _request_token,
    _set_security_headers,
    _trusted_proxy_networks,
    _url_origin,
    check_auth,
)
from .gtnh.choice_presets import ChoicePresetManager
from .instances import MultiInstanceManager
from .notifications import NotificationManager
from .routes import register_all_routes
from .routes.ws import _WebSocketSession

# Use web.AppKey when available (aiohttp >= 3.9) to follow official standard without warnings
if hasattr(web, "AppKey"):
    CONFIG_MGR_KEY: Any = web.AppKey("config_mgr", ConfigManager)
    PROC_MGR_KEY: Any = web.AppKey("proc_mgr", Any)
    INSTANCE_MGR_KEY: Any = web.AppKey("instance_mgr", MultiInstanceManager)
    NOTIFY_MGR_KEY: Any = web.AppKey("notify_mgr", NotificationManager)
    CHOICE_PRESETS_KEY: Any = web.AppKey("choice_presets", ChoicePresetManager)
    AUDIT_LOG_KEY: Any = web.AppKey("audit_log", AuditLog)
    WS_CLIENTS_KEY: Any = web.AppKey("ws_clients", dict)
    APP_CTX_KEY: Any = web.AppKey("app_ctx", AppContext)
else:
    CONFIG_MGR_KEY = "config_mgr"
    PROC_MGR_KEY = "proc_mgr"
    INSTANCE_MGR_KEY = "instance_mgr"
    NOTIFY_MGR_KEY = "notify_mgr"
    CHOICE_PRESETS_KEY = "choice_presets"
    AUDIT_LOG_KEY = "audit_log"
    WS_CLIENTS_KEY = "ws_clients"
    APP_CTX_KEY = "app_ctx"

_WS_QUEUE_SIZE = 384  # Allows a full 300-line history plus initial snapshots and live events.
_WS_SEND_TIMEOUT = 3.0


@web.middleware
async def security_headers_middleware(
    request: web.Request,
    handler: Callable[[web.Request], Any],
) -> web.StreamResponse:
    """Attach baseline browser hardening headers to every HTTP and error response."""
    try:
        response = await handler(request)
    except web.HTTPException as exc_response:
        _set_security_headers(exc_response)
        raise
    _set_security_headers(response)
    if request.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@dataclass
class _Attempts:
    failures: list[float] = field(default_factory=list)
    pending: int = 0


class _FailureLimiter:
    """Reserve attempts before yielding to a password or PIN verification worker."""

    def __init__(
        self,
        limit: int,
        *,
        window: float = 60,
        max_keys: int = 4096,
        max_pending: int = 8,
    ) -> None:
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

    async def verify(
        self,
        key: str,
        verify_secret: Callable[..., bool],
        *args: str,
    ) -> Optional[bool]:
        if self.is_limited(key) or self._pending >= self._max_pending:
            return None
        attempts = self._entries.setdefault(key, _Attempts())
        attempts.pending += 1
        self._pending += 1
        valid: Optional[bool] = None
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
        base_dir = getattr(proc_mgr, "cwd", "") or os.path.dirname(
            os.path.abspath(config_mgr.web_config_path)
        )
        instance_mgr = MultiInstanceManager(
            base_dir=base_dir,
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
        choice_presets = ChoicePresetManager(
            os.path.join(instance_mgr.base_dir, "quest_choice_presets.json")
        )
    app[CHOICE_PRESETS_KEY] = choice_presets

    if audit_log is None:
        audit_log = AuditLog(os.path.join(instance_mgr.base_dir, "audit_log.jsonl"))
    app[AUDIT_LOG_KEY] = audit_log

    ws_clients: dict[web.WebSocketResponse, _WebSocketSession] = {}
    app[WS_CLIENTS_KEY] = ws_clients

    proc_subscribers: dict[str, tuple[Any, Any]] = {}
    auth_failures = _FailureLimiter(10)
    pin_failures = _FailureLimiter(5)
    static_dir = os.path.join(os.path.dirname(__file__), "static")

    ctx = AppContext(
        app=app,
        config_mgr=config_mgr,
        proc_mgr=proc_mgr,
        instance_mgr=instance_mgr,
        notify_mgr=notify_mgr,
        choice_presets=choice_presets,
        audit_log=audit_log,
        ws_clients=ws_clients,
        proc_subscribers=proc_subscribers,
        auth_failures=auth_failures,
        pin_failures=pin_failures,
        static_dir=static_dir,
    )
    app[APP_CTX_KEY] = ctx

    @web.middleware
    async def rate_limit_middleware(
        request: web.Request,
        handler: Callable[[web.Request], Any],
    ) -> web.StreamResponse:
        path = request.path
        if path.startswith("/api/"):
            ip = _client_ip(request)
            if path == "/api/ping" or (path.startswith("/api/instances/") and path.endswith("/ping")):
                ok, retry = ctx.rate_limiter.check_ip_ping(ip)
            else:
                ok, retry = ctx.rate_limiter.check_ip_api(ip)
            if not ok:
                return web.json_response(
                    {"error": "Too many requests", "code": "rate_limited"},
                    status=429,
                    headers={"Retry-After": str(max(1, int(retry + 0.99)))},
                )
        return await handler(request)

    app.middlewares.append(rate_limit_middleware)

    fleet_digest_task: Optional[asyncio.Task[None]] = None

    async def _fleet_digest_loop() -> None:
        last_frame: Optional[str] = None
        last_sent_at = 0.0
        while True:
            await asyncio.sleep(2.0)
            if not ws_clients:
                last_frame = None
                continue
            try:
                all_items = ctx.build_fleet_digest()
                frame = json.dumps({"type": "fleet_digest", "items": all_items}, ensure_ascii=False)
                now = monotonic()
                if frame != last_frame or (now - last_sent_at) >= 10.0:
                    last_frame = frame
                    last_sent_at = now
                    for session in list(ws_clients.values()):
                        if session.close_reason is not None or session.ws.closed:
                            continue
                        principal = config_mgr.resolve_token(session.token)
                        if principal is None:
                            continue
                        if principal.is_admin or "*" in principal.allowed_instances:
                            session.enqueue_raw(frame)
                        else:
                            scoped = [it for it in all_items if principal.can_access_instance(it["id"])]
                            session.enqueue({"type": "fleet_digest", "items": scoped})
            except asyncio.CancelledError:
                raise
            except Exception:
                continue

    async def on_startup(_app: web.Application) -> None:
        nonlocal fleet_digest_task
        await notify_mgr.start()
        fleet_digest_task = asyncio.create_task(_fleet_digest_loop())

    async def on_shutdown(_app: web.Application) -> None:
        nonlocal fleet_digest_task
        if fleet_digest_task is not None:
            fleet_digest_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(fleet_digest_task, timeout=2.0)
            fleet_digest_task = None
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

    register_all_routes(app, ctx)
    return app


__all__ = [
    "APP_CTX_KEY",
    "AUDIT_LOG_KEY",
    "CHOICE_PRESETS_KEY",
    "CONFIG_MGR_KEY",
    "INSTANCE_MGR_KEY",
    "NOTIFY_MGR_KEY",
    "PROC_MGR_KEY",
    "WS_CLIENTS_KEY",
    "AppContext",
    "_AUTH_RATE_LIMIT_ERROR",
    "_FailureLimiter",
    "_PIN_RATE_LIMIT_ERROR",
    "_PIN_REQUIRED_ERROR",
    "_WS_QUEUE_SIZE",
    "_WS_SEND_TIMEOUT",
    "_WebSocketSession",
    "_bearer_token",
    "_check_cookie_origin",
    "_client_ip",
    "_is_https",
    "_is_trusted_proxy",
    "_parse_ip",
    "_request_token",
    "_set_security_headers",
    "_trusted_proxy_networks",
    "_url_origin",
    "check_auth",
    "create_app",
    "json",
    "security_headers_middleware",
]
