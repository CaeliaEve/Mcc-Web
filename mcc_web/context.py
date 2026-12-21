"""Application runtime context and shared HTTP/WebSocket guard helpers."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from functools import wraps
import ipaddress
import json
import os
import re
from struct import error as StructError
import sys
from typing import Any, Optional
from urllib.parse import urlsplit

from aiohttp import web

from .audit import AuditLog
from .config import AuthPrincipal, ConfigManager, ROOT_USER_ID, _block_coordinate, _token_digest
from .gtnh.avatar import AvatarService
from .gtnh.choice_presets import ChoicePresetManager
from .gtnh.client import GtnhClient
from .instances import MultiInstanceManager
from .notifications import NotificationManager
from .rate_limit import DualRateLimiter

_PIN_REQUIRED_ERROR = "PIN required or incorrect"
_PIN_RATE_LIMIT_ERROR = "PIN 验证错误次数过多，请 1 分钟后再试"
_AUTH_RATE_LIMIT_ERROR = "尝试次数过多，请 1 分钟后再试"

_INTERNAL_NOTIFY_EVENTS: frozenset[str] = frozenset({
    "chat",
    "disconnect_reason",
    "relog_exhausted",
    "vending_auto_buy_round",
    "low_health",
    "player_died",
    "low_tps",
    "nearby_player",
    "moon_phase",
})

_IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
_IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _bearer_token(request: web.Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _request_token(request: web.Request) -> str:
    return _bearer_token(request) or request.cookies.get("mcc_token") or request.query.get("token", "")


def check_auth(request: web.Request, config_mgr: ConfigManager) -> bool:
    """Validate token from Bearer header, Cookie 'mcc_token', or Query param 'token'."""
    token = _request_token(request)
    return bool(token) and config_mgr.validate_token(token)


def _trusted_proxy_networks() -> list[_IPNetwork]:
    networks: list[_IPNetwork] = []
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
        len(origins) == 1
        and expected is not None
        and _url_origin(origins[0], origin_header=has_origin) == expected
    )


def _set_security_headers(response: web.StreamResponse) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")


def int_field(body: dict[str, Any], field_name: str, default: Optional[int] = None) -> int:
    value = body.get(field_name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    return value


def bool_field(body: dict[str, Any], field_name: str, default: bool = False) -> bool:
    value = body.get(field_name, default)
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a boolean")
    return value


def str_field(body: dict[str, Any], field_name: str, default: Optional[str] = None) -> str:
    value = body.get(field_name, default)
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    return value


def validate_vending_coords(coords: Any) -> None:
    if not isinstance(coords, dict):
        raise ValueError("vending_coords must be a JSON object")
    for axis in ("x", "y", "z"):
        _block_coordinate(int_field(coords, axis), axis)
    int_field(coords, "dim", default=0)


def parse_query_bool(raw: Optional[str], default: bool) -> bool:
    if raw is None or raw == "":
        return default
    lowered = raw.strip().lower()
    if lowered in ("true", "1", "yes"):
        return True
    if lowered in ("false", "0", "no"):
        return False
    raise ValueError("Expected boolean query value ('true' or 'false')")


def parse_since_seq(raw: Any) -> int:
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


def has_inline_port(raw_host: str) -> bool:
    stripped = raw_host.strip()
    if stripped.startswith("["):
        _, bracket, suffix = stripped[1:].partition("]")
        return bool(bracket and suffix.startswith(":"))
    return stripped.count(":") == 1


def _serialize_ws_payload(payload: dict[str, Any]) -> str:
    server_mod = sys.modules.get("mcc_web.server")
    json_mod = getattr(server_mod, "json", json) if server_mod is not None else json
    return json_mod.dumps(payload, ensure_ascii=False)


@dataclass(slots=True)
class AppContext:
    """Shared runtime state and security/broadcast helpers across route modules."""

    app: web.Application
    config_mgr: ConfigManager
    proc_mgr: Any
    instance_mgr: MultiInstanceManager
    notify_mgr: NotificationManager
    choice_presets: ChoicePresetManager
    audit_log: AuditLog
    ws_clients: dict[web.WebSocketResponse, Any]
    proc_subscribers: dict[str, tuple[Any, Any]]
    auth_failures: Any
    pin_failures: Any
    static_dir: str
    gtnh_refresh_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    password_change_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    backup_import_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rate_limiter: DualRateLimiter = field(default_factory=DualRateLimiter)
    mfa_challenges: dict[str, dict[str, Any]] = field(default_factory=dict)
    avatar_service: AvatarService = field(default_factory=AvatarService)

    def resolve_static_dir(self) -> str:
        server_mod = sys.modules.get("mcc_web.server")
        server_file = getattr(server_mod, "__file__", None) if server_mod is not None else None
        if isinstance(server_file, str) and server_file:
            return os.path.join(os.path.dirname(server_file), "static")
        return self.static_dir

    def get_gtnh_refresh_lock(self, inst_id: str) -> asyncio.Lock:
        lock = self.gtnh_refresh_locks.get(inst_id)
        if lock is None:
            lock = asyncio.Lock()
            self.gtnh_refresh_locks[inst_id] = lock
        return lock

    def check_auth(self, request: web.Request) -> bool:
        return check_auth(request, self.config_mgr)

    def auth_principal(self, request: web.Request) -> Optional[AuthPrincipal]:
        token = _request_token(request)
        return self.config_mgr.resolve_token(token) if token else None

    def actor_label(self, request: web.Request) -> str:
        principal = self.auth_principal(request)
        if principal is None or principal.user_id == ROOT_USER_ID:
            return "web"
        return f"web:{principal.username}"

    @staticmethod
    def redact_for_principal(payload: dict[str, Any], principal: Optional[AuthPrincipal]) -> dict[str, Any]:
        if principal is not None and principal.role == "viewer" and "known_seed" in payload:
            copy = dict(payload)
            copy["known_seed"] = None
            return copy
        return payload

    def check_csrf(self, request: web.Request) -> Optional[web.Response]:
        if not _check_cookie_origin(request):
            return web.json_response({"error": "Cross-origin request rejected"}, status=403)
        return None

    def check_mc_write_limit(self, request: web.Request, inst_id: str) -> Optional[web.Response]:
        token = _request_token(request)
        key = _token_digest(token) if token else _client_ip(request)
        allowed, retry_after = self.rate_limiter.check_mc_write(key, inst_id)
        if not allowed:
            return web.json_response(
                {"error": "Rate limit exceeded for game actions", "code": "rate_limited"},
                status=429,
                headers={"Retry-After": str(max(1, int(retry_after + 0.99)))},
            )
        return None

    def require_auth(
        self,
        request: web.Request,
        *,
        csrf: bool = False,
        role: Optional[str] = None,
        write: bool = False,
        instance_id: Optional[str] = None,
    ) -> Optional[web.Response]:
        principal = self.auth_principal(request)
        if principal is None:
            return web.json_response({"error": "Unauthorized"}, status=401)
        if csrf:
            if (csrf_err := self.check_csrf(request)) is not None:
                return csrf_err
        if role == "admin" and not principal.is_admin:
            return web.json_response({"error": "Forbidden: admin role required"}, status=403)
        if write and not principal.can_write:
            return web.json_response({"error": "Forbidden: read-only viewer role"}, status=403)
        if instance_id is not None and not principal.can_access_instance(instance_id):
            return web.json_response({"error": "Forbidden: instance access denied"}, status=403)
        return None

    async def parse_json_dict(
        self, request: web.Request, *, allow_empty: bool = False
    ) -> tuple[Optional[dict[str, Any]], Optional[web.Response]]:
        try:
            if allow_empty and not await request.read():
                return {}, None
            body = await request.json()
        except (ValueError, LookupError, RecursionError):
            return None, web.json_response({"error": "Invalid JSON"}, status=400)
        if not isinstance(body, dict):
            return None, web.json_response({"error": "Expected a JSON object"}, status=400)
        return body, None

    def get_instance_or_404(self, inst_id: str) -> tuple[Any, Optional[web.Response]]:
        pm = self.instance_mgr.get_instance(inst_id)
        if pm is None:
            return None, web.json_response({"error": "Instance not found"}, status=404)
        return pm, None

    async def enforce_instance_pin(
        self, request: web.Request, inst_id: str, body: dict[str, Any]
    ) -> Optional[web.Response]:
        meta = self.instance_mgr.instances_meta.get(inst_id)
        if meta is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        if not meta.get("pin_hash"):
            return None

        pin_key = f"{_client_ip(request)}:{inst_id}"
        if self.pin_failures.is_limited(pin_key):
            return web.json_response({"error": _PIN_RATE_LIMIT_ERROR, "pin_required": True}, status=429)

        pin = body.get("pin")
        if pin is None:
            pin = request.headers.get("X-Instance-Pin")
        pin_str = str(pin).strip() if isinstance(pin, (str, int)) else ""
        valid = (
            await self.pin_failures.verify(pin_key, self.instance_mgr.verify_pin, inst_id, pin_str)
            if pin_str
            else False
        )
        if self.instance_mgr.instances_meta.get(inst_id) is not meta:
            return web.json_response({"error": "Instance not found"}, status=404)
        if valid is None:
            return web.json_response({"error": _PIN_RATE_LIMIT_ERROR, "pin_required": True}, status=429)
        if not valid:
            return web.json_response({"error": _PIN_REQUIRED_ERROR, "pin_required": True}, status=403)
        return None

    async def instance_post_body(
        self,
        request: web.Request,
        inst_id: str,
        *,
        allow_empty: bool = False,
        role: Optional[str] = None,
        mc_write: bool = False,
    ) -> tuple[Optional[dict[str, Any]], Optional[web.Response]]:
        if (err := self.require_auth(request, csrf=True, role=role, write=True, instance_id=inst_id)) is not None:
            return None, err
        if inst_id not in self.instance_mgr.instances_meta:
            return None, web.json_response({"error": "Instance not found"}, status=404)
        body, error = await self.parse_json_dict(request, allow_empty=allow_empty)
        if error is not None:
            return None, error
        if mc_write:
            if (rl_err := self.check_mc_write_limit(request, inst_id)) is not None:
                return None, rl_err
        return body, None

    def gtnh_access_error(self, pm: Any, *, allow_afk: bool = False) -> Optional[web.Response]:
        if pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        if not isinstance(pm, GtnhClient):
            return web.json_response(
                {
                    "error": "Instance does not use GTNH interactive engine",
                    "code": "unsupported_engine",
                },
                status=400,
            )
        if not allow_afk and getattr(pm, "mode", "gtnh_interactive") != "gtnh_interactive":
            return web.json_response(
                {
                    "ok": False,
                    "error": "当前实例处于纯净挂机模式，请先一键切换至 GTNH 交互模式",
                    "code": "mode_afk",
                },
                status=409,
            )
        return None

    def get_gtnh_client(
        self, request: web.Request, *, allow_afk: bool = False
    ) -> tuple[str, Optional[GtnhClient], Optional[web.Response]]:
        inst_id = request.match_info.get("id", "")
        if (err := self.require_auth(request, instance_id=inst_id)) is not None:
            return "", None, err
        pm = self.instance_mgr.get_instance(inst_id)
        error = self.gtnh_access_error(pm, allow_afk=allow_afk)
        if error is not None:
            return inst_id, None, error
        return inst_id, pm, None

    @staticmethod
    def action_response(res: dict[str, Any]) -> web.Response:
        if res.get("ok") is True:
            return web.json_response(res, status=200)
        if res.get("code") in ("inventory_full", "choice_required", "preset_conflict", "vending_session_open"):
            return web.json_response(res, status=409)
        return web.json_response(res, status=400)

    def bound_choice_preset(self, inst_id: str) -> Optional[dict[str, Any]]:
        preset_id = self.instance_mgr.get_quest_choice_preset_id(inst_id)
        return self.choice_presets.get_preset(preset_id) if preset_id else None

    def gtnh_post(self, *, allow_empty: bool = False, allow_afk: bool = False, rate_limit: bool = True):
        def decorate(action):
            @wraps(action)
            async def handler(request: web.Request) -> web.Response:
                inst_id = request.match_info.get("id", "")
                if (err := self.require_auth(request, csrf=True, write=True, instance_id=inst_id)) is not None:
                    return err
                body, error = await self.parse_json_dict(request, allow_empty=allow_empty)
                if error is not None:
                    return error
                assert body is not None
                if rate_limit:
                    if (rl_err := self.check_mc_write_limit(request, inst_id)) is not None:
                        return rl_err
                pm = self.instance_mgr.get_instance(inst_id)
                error = self.gtnh_access_error(pm, allow_afk=allow_afk)
                if error is not None:
                    return error
                error = await self.enforce_instance_pin(request, inst_id, body)
                if error is not None:
                    return error
                if self.instance_mgr.get_instance(inst_id) is not pm:
                    return web.json_response({"error": "Instance not found"}, status=404)
                try:
                    res = await action(pm, body, inst_id)
                except (ValueError, RuntimeError, OverflowError, StructError) as exc:
                    return web.json_response({"ok": False, "error": str(exc)}, status=400)
                if res is None:
                    return web.json_response({"error": "Instance not found"}, status=404)
                return self.action_response(res)

            return handler

        return decorate

    def audit(
        self,
        action: str,
        *,
        actor: str = "web",
        instance: Optional[str] = None,
        summary: str = "",
        ok: bool = True,
        detail: Optional[dict[str, Any]] = None,
    ) -> None:
        with suppress(Exception):
            self.audit_log.record(
                action,
                actor=actor,
                instance=instance,
                summary=summary,
                ok=ok,
                detail=detail,
            )

    def build_fleet_digest(self) -> list[dict[str, Any]]:
        """Build compact per-instance live summary for 2.0s fleet_digest WS pushes."""
        items: list[dict[str, Any]] = []
        for info in self.instance_mgr.list_instances():
            inst_id = info["id"]
            pm = self.instance_mgr.get_instance(inst_id)
            telem = (
                pm.telemetry_summary()
                if callable(getattr(pm, "telemetry_summary", None))
                else (
                    pm.telemetry_snapshot()
                    if callable(getattr(pm, "telemetry_snapshot", None))
                    else {}
                )
            )
            items.append({
                "id": inst_id,
                "name": info["name"],
                "state": info["state"],
                "in_game": info["in_game"],
                "mode": info["mode"],
                "player": info["player"],
                "dimension": info.get("dimension", 0),
                "free_slots": info.get("free_slots", 36),
                "uptime_seconds": info.get("uptime_seconds", 0),
                "desired_online": bool(info.get("desired_online", False)),
                "has_pin": bool(info.get("has_pin", False)),
                "quest_choice_preset_id": info.get("quest_choice_preset_id"),
                "health": telem.get("health"),
                "max_health": telem.get("max_health"),
                "is_dead": bool(telem.get("is_dead", False)),
                "estimated_tps": telem.get("estimated_tps"),
                "online_count": telem.get("online_count", 0),
                "nearby_player_count": telem.get("nearby_player_count", 0),
                "astronomy": telem.get("astronomy"),
                "ftb_stats": (
                    pm.server_utilities.get_compact_summary()
                    if getattr(pm, "server_utilities", None) is not None
                    else None
                ),
            })
        return items

    @staticmethod
    def _inventory_summary_payload(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {"free_slots": 0, "occupied_slots": 0, "cursor_empty": True}
        free_slots = int(data.get("free_slots", 0) or 0)
        groups = [
            group for key in ("main", "hotbar")
            if isinstance((group := data.get(key)), list)
        ]
        if groups:
            occupied = sum(
                1 for group in groups for slot in group
                if isinstance(slot, dict) and not slot.get("empty", True)
            )
        else:
            occupied = max(0, 36 - free_slots)
        return {
            "free_slots": free_slots,
            "occupied_slots": occupied,
            "cursor_empty": data.get("cursor") is None,
        }

    def broadcast_all_sessions(self, payload: dict[str, Any]) -> None:
        inst_id = payload.get("instance")
        ev_type = payload.get("type")
        targets = []
        for session in self.ws_clients.values():
            if session.close_reason is not None or session.ws.closed:
                continue
            principal = self.config_mgr.resolve_token(session.token)
            if principal is None:
                continue
            if isinstance(inst_id, str) and not principal.can_access_instance(inst_id):
                continue
            if ev_type == "auth_prompt" and not principal.can_write:
                continue
            targets.append(session)
        if not targets:
            return
        frame = _serialize_ws_payload(payload)
        for session in targets:
            session.enqueue_raw(frame)

    def broadcast_instance_event(self, inst_id: str, payload: dict[str, Any]) -> None:
        targets = []
        for session in self.ws_clients.values():
            if session.instance != inst_id or session.close_reason is not None or session.ws.closed:
                continue
            principal = self.config_mgr.resolve_token(session.token)
            if principal is None or not principal.can_access_instance(inst_id):
                continue
            targets.append((session, principal))
        if not targets:
            return
        ev_type = payload.get("type")
        if ev_type in ("inventory", "container"):
            full_targets = [
                s for s, _ in targets
                if not getattr(s, "lazy", False) or getattr(s, "active_tab", "terminal") == "inventory"
            ]
            lazy_targets = [
                s for s, _ in targets
                if getattr(s, "lazy", False) and getattr(s, "active_tab", "terminal") != "inventory"
            ]
            if full_targets:
                frame = _serialize_ws_payload(payload)
                for session in full_targets:
                    session.enqueue_raw(frame)
            if ev_type == "inventory" and lazy_targets:
                summary_frame = _serialize_ws_payload({
                    "type": "inventory_summary",
                    "instance": inst_id,
                    "data": self._inventory_summary_payload(payload.get("data")),
                })
                for session in lazy_targets:
                    session.enqueue_raw(summary_frame)
            return
        if ev_type in ("status", "telemetry") and isinstance(payload.get("data"), dict):
            raw_frame: Optional[str] = None
            viewer_frame: Optional[str] = None
            for session, principal in targets:
                if principal.role == "viewer" and "known_seed" in payload["data"]:
                    if viewer_frame is None:
                        redacted = {**payload, "data": self.redact_for_principal(payload["data"], principal)}
                        viewer_frame = _serialize_ws_payload(redacted)
                    session.enqueue_raw(viewer_frame)
                else:
                    if raw_frame is None:
                        raw_frame = _serialize_ws_payload(payload)
                    session.enqueue_raw(raw_frame)
            return
        frame = _serialize_ws_payload(payload)
        for session, _ in targets:
            session.enqueue_raw(frame)

    def unbind_proc_broadcast(self, inst_id: str) -> None:
        old = self.proc_subscribers.pop(inst_id, None)
        if old:
            old_pm, old_cb = old
            with suppress(Exception):
                old_pm.unsubscribe(old_cb)

    def bind_proc_broadcast(self, inst_id: str, pm: Any) -> None:
        self.unbind_proc_broadcast(inst_id)

        def on_log(item: Any) -> None:
            if isinstance(item, dict) and "type" in item:
                ev_type = item["type"]
                inst_name = self.instance_mgr.instances_meta.get(inst_id, {}).get("name") or inst_id
                with suppress(Exception):
                    self.notify_mgr.handle_instance_event(inst_id, inst_name, ev_type, item.get("data"))
                if ev_type in _INTERNAL_NOTIFY_EVENTS:
                    return
                data = dict(item)
                data.setdefault("instance", inst_id)
                if ev_type == "auth_prompt":
                    self.broadcast_all_sessions(data)
                else:
                    self.broadcast_instance_event(inst_id, data)
            else:
                self.broadcast_instance_event(
                    inst_id, {"type": "log", "instance": inst_id, "data": item}
                )

        if callable(getattr(pm, "subscribe", None)):
            pm.subscribe(on_log)
            self.proc_subscribers[inst_id] = (pm, on_log)

    @classmethod
    def gtnh_snapshot_events(
        cls, inst_id: str, pm: Any, *, lazy: bool = False, active_tab: str = "terminal"
    ):
        if not isinstance(pm, GtnhClient) or pm.mode != "gtnh_interactive":
            return
        include_full_inventory = not lazy or active_tab == "inventory"
        if include_full_inventory:
            yield {"type": "inventory", "instance": inst_id, "data": pm.inventory.snapshot()}
            if callable(getattr(pm, "container_snapshot", None)):
                container = pm.container_snapshot()
                if isinstance(container, dict) and container.get("open") is True:
                    yield {"type": "container", "instance": inst_id, "data": container}
        else:
            yield {
                "type": "inventory_summary",
                "instance": inst_id,
                "data": cls._inventory_summary_payload(pm.inventory.snapshot()),
            }
        if getattr(pm, "quests", None) is not None:
            yield {"type": "quests", "instance": inst_id, "data": pm.quests.summary()}
        if getattr(pm, "vending", None) is not None:
            yield {"type": "vending", "instance": inst_id, "data": pm.vending._summary()}

    def enqueue_view_snapshot(self, session: Any, inst_id: str, pm: Any, tab: str) -> None:
        if not isinstance(pm, GtnhClient) or pm.mode != "gtnh_interactive":
            return
        if tab == "inventory":
            session.enqueue({"type": "inventory", "instance": inst_id, "data": pm.inventory.snapshot()})
            if callable(getattr(pm, "container_snapshot", None)):
                container = pm.container_snapshot()
                if isinstance(container, dict) and container.get("open") is True:
                    session.enqueue({"type": "container", "instance": inst_id, "data": container})
        elif tab in ("quests", "quests-2d") and getattr(pm, "quests", None) is not None:
            session.enqueue({"type": "quests", "instance": inst_id, "data": pm.quests.summary()})
        elif tab == "vending" and getattr(pm, "vending", None) is not None:
            session.enqueue({"type": "vending", "instance": inst_id, "data": pm.vending._summary()})

    def enqueue_initial_state(
        self, session: Any, inst_id: str, pm: Any, *, since_seq: int = 0
    ) -> None:
        principal = self.config_mgr.resolve_token(session.token)
        session.enqueue({
            "type": "status",
            "instance": inst_id,
            "data": self.redact_for_principal(pm.get_status(), principal),
        })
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
        su = getattr(pm, "server_utilities", None)
        if su is not None and (
            su.stats_synced_at is not None
            or su.team_name is not None
            or su.claimed_chunks is not None
        ):
            session.enqueue({
                "type": "ftb_stats",
                "instance": inst_id,
                "data": su.get_stats_snapshot(),
            })
        if callable(getattr(pm, "telemetry_snapshot", None)) and (
            getattr(pm, "in_game_status", "offline") == "online"
            or getattr(pm, "mode", "afk") == "gtnh_interactive"
        ):
            session.enqueue({
                "type": "telemetry",
                "instance": inst_id,
                "data": self.redact_for_principal(pm.telemetry_snapshot(), principal),
            })
        for event in self.gtnh_snapshot_events(
            inst_id,
            pm,
            lazy=bool(getattr(session, "lazy", False)),
            active_tab=str(getattr(session, "active_tab", "terminal")),
        ):
            session.enqueue(event)
        if getattr(pm, "pending_auth", None) and (principal is None or principal.can_write):
            session.enqueue({"type": "auth_prompt", "instance": inst_id, "data": pm.pending_auth})
