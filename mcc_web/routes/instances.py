"""Multi-instance lifecycle, ping, packet-tap, waypoints, AFK, device, radar, and legacy routes."""

from __future__ import annotations

import asyncio
import re
import secrets
from struct import error as StructError
from typing import Any, Optional

from aiohttp import web

from ..config import _block_coordinate, _block_keeper_settings, _finite_number
from ..context import (
    AppContext,
    bool_field,
    has_inline_port,
    int_field,
    parse_query_bool,
    str_field,
    validate_vending_coords,
)
from ..gtnh.afk import DEFAULT_AFK_CONFIG
from ..gtnh.auth import get_auth_egress_status
from ..gtnh.client import (
    VALID_MODES,
    VALID_WAYPOINT_CATEGORIES,
    compute_mod_diff,
    empty_telemetry_snapshot,
    ping_minecraft_server,
)
from ..gtnh.network import get_mc_egress_status, list_proxy_pool, validate_proxy_alias
from ..instances import (
    SAFE_ID_PATTERN,
    VALID_ACCOUNT_TYPES,
    parse_server_address,
    resolve_auth_server_url,
)
from ..notifications import get_network_status

_PING_ERRORS = (
    OSError,
    asyncio.TimeoutError,
    asyncio.IncompleteReadError,
    ValueError,
    RuntimeError,
    StructError,
    IndexError,
)


def register_routes(app: web.Application, ctx: AppContext) -> None:
    config_mgr = ctx.config_mgr
    instance_mgr = ctx.instance_mgr
    notify_mgr = ctx.notify_mgr
    ws_clients = ctx.ws_clients
    block_keeper_defaults = DEFAULT_AFK_CONFIG["block_keeper"]

    async def handle_status(request: web.Request) -> web.Response:
        inst_id = request.query.get("instance", "default")
        if (err := ctx.require_auth(request, instance_id=inst_id)) is not None:
            return err
        pm, not_found = ctx.get_instance_or_404(inst_id)
        if not_found is not None:
            return not_found
        return web.json_response(ctx.redact_for_principal(pm.get_status(), ctx.auth_principal(request)))

    async def _handle_instance_lifecycle(request: web.Request, inst_id: str, *, start: bool) -> web.Response:
        body, error = await ctx.instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        assert body is not None
        expected = instance_mgr.get_instance(inst_id)
        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None or pm is not expected:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await ctx.enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            ok = await (pm.start() if start else pm.stop())
            status = pm.get_status()
            ctx.broadcast_instance_event(inst_id, {"type": "status", "instance": inst_id, "data": status})
        ctx.audit(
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
        body, error = await ctx.instance_post_body(request, inst_id, mc_write=True)
        if error is not None:
            return error
        assert body is not None
        command = body.get("command")
        if not isinstance(command, str) or not command.strip():
            return web.json_response({"error": "Empty command"}, status=400)
        expected = instance_mgr.get_instance(inst_id)
        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None or pm is not expected:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await ctx.enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            ok = await pm.send_input(command)
        return web.json_response({"success": ok})

    async def handle_send(request: web.Request) -> web.Response:
        return await _handle_command(request, "default")

    async def handle_list_instances(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request)) is not None:
            return err
        principal = ctx.auth_principal(request)
        items = instance_mgr.list_instances()
        if principal is not None and not principal.is_admin:
            items = [it for it in items if principal.can_access_instance(it["id"])]
        return web.json_response(items)

    async def handle_create_instance(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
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
                return web.json_response(
                    {"error": "Invalid instance id: only [a-zA-Z0-9_-] (1-64 chars) allowed"},
                    status=400,
                )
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
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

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
            proxy_alias = validate_proxy_alias(body.get("proxy_alias"))
            if vending_coords is not None:
                validate_vending_coords(vending_coords)
            async with instance_mgr.get_instance_lock(inst_id):
                if any(existing.casefold() == inst_id.casefold() for existing in instance_mgr.instances_meta):
                    return web.json_response({"error": f"Instance '{inst_id}' already exists"}, status=409)
                info = await instance_mgr.create_instance_async(
                    instance_id=inst_id,
                    name=name,
                    server_host=server_host,
                    server_port=server_port,
                    account_type=account_type,
                    login=login,
                    password=password,
                    pin=clean_pin,
                    auth_server_url=auth_server_url,
                    mode=mode,
                    vending_coords=vending_coords,
                    proxy_alias=proxy_alias,
                )
                new_pm = instance_mgr.get_instance(inst_id)
                if new_pm is not None:
                    ctx.bind_proc_broadcast(inst_id, new_pm)
                data = info.to_dict()
                ctx.broadcast_all_sessions({"type": "instance_created", "instance": inst_id, "data": data})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        ctx.audit(
            "instance.create",
            instance=inst_id,
            ok=True,
            summary=f"Created instance {inst_id} ({name})",
            detail={
                "mode": data.get("mode"),
                "account_type": account_type,
                "has_pin": bool(data.get("has_pin")),
            },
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
        body, error = await ctx.instance_post_body(request, inst_id, role="admin")
        if error is not None:
            return error
        assert body is not None
        if inst_id not in instance_mgr.instances_meta:
            return web.json_response({"error": "Instance not found"}, status=404)
        error = await ctx.enforce_instance_pin(request, inst_id, body)
        if error is not None:
            return error

        kwargs: dict[str, Any] = {}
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
        if "proxy_alias" in body:
            kwargs["proxy_alias"] = body.get("proxy_alias")
        if "new_pin" in body:
            kwargs["new_pin"] = body.get("new_pin")
        for bflag in ("clear_pin", "reset_vending_on_server_change", "reconnect"):
            if bflag in body:
                if not isinstance(body[bflag], bool):
                    return web.json_response({"error": f"{bflag} must be boolean"}, status=400)
                kwargs[bflag] = body[bflag]

        try:
            result = await instance_mgr.update_instance_async(inst_id, **kwargs)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if result is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        ctx.broadcast_all_sessions({"type": "instance_updated", "instance": inst_id, "data": result["instance"]})
        ctx.audit(
            "instance.update",
            instance=inst_id,
            ok=True,
            summary=f"Updated instance {inst_id}",
            detail={
                "reconnected": bool(result.get("reconnected")),
                "pin_changed": bool(result.get("pin_changed")),
            },
        )
        return web.json_response({"success": True, **result})

    async def handle_instance_delete(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await ctx.instance_post_body(request, inst_id, allow_empty=True, role="admin")
        if error is not None:
            return error
        assert body is not None
        meta = instance_mgr.instances_meta.get(inst_id)
        if meta is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        if inst_id == "default":
            return web.json_response({"error": "Cannot delete default instance"}, status=400)
        error = await ctx.enforce_instance_pin(request, inst_id, body)
        if error is not None:
            return error
        ok = await instance_mgr.delete_instance_async(inst_id, expected_meta=meta)
        if not ok:
            if instance_mgr.instances_meta.get(inst_id) is not meta:
                return web.json_response({"error": "Instance not found"}, status=404)
            return web.json_response({"success": False, "error": "Failed to delete instance"}, status=500)
        ctx.unbind_proc_broadcast(inst_id)
        ctx.gtnh_refresh_locks.pop(inst_id, None)
        notify_mgr.forget_instance(inst_id)
        event = {"type": "instance_deleted", "instance": inst_id}
        for session in ws_clients.values():
            if session.instance == inst_id:
                session.instance = "default"
                session.enqueue({**event, "fallback": "default"})
            else:
                session.enqueue(event)
        ctx.audit("instance.delete", instance=inst_id, ok=True, summary=f"Deleted instance {inst_id}")
        return web.json_response({"success": True})

    async def handle_get_config(request: web.Request) -> web.Response:
        inst_id = request.match_info.get("id", request.query.get("instance", "default"))
        if (err := ctx.require_auth(request, instance_id=inst_id)) is not None:
            return err
        settings = instance_mgr.get_instance_config(inst_id, config_mgr)
        if settings is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        return web.json_response(settings)

    async def _save_instance_settings(
        request: web.Request, inst_id: str, *, device_keeper: bool = False
    ) -> tuple[Optional[dict[str, Any]], Optional[web.Response]]:
        body, error = await ctx.instance_post_body(request, inst_id)
        if error is not None:
            return None, error
        assert body is not None
        expected = instance_mgr.instances_meta.get(inst_id)
        async with instance_mgr.get_instance_lock(inst_id):
            if instance_mgr.instances_meta.get(inst_id) is not expected:
                return None, web.json_response({"error": "Instance not found"}, status=404)
            error = await ctx.enforce_instance_pin(request, inst_id, body)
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
                except ValueError as exc:
                    return None, web.json_response({"error": str(exc)}, status=400)
            try:
                updated = instance_mgr.update_instance_config(inst_id, body, config_mgr)
            except ValueError as exc:
                return None, web.json_response({"error": str(exc)}, status=400)
        ctx.audit("instance.afk_config", instance=inst_id, ok=True, summary=f"Updated AFK config for {inst_id}")
        return updated, None

    async def handle_save_config(request: web.Request) -> web.Response:
        inst_id = request.match_info.get("id", request.query.get("instance", "default"))
        updated, error = await _save_instance_settings(request, inst_id)
        if error is not None:
            return error
        return web.json_response({"success": True, "settings": updated})

    async def handle_instance_mode(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await ctx.instance_post_body(request, inst_id)
        if error is not None:
            return error
        assert body is not None
        error = await ctx.enforce_instance_pin(request, inst_id, body)
        if error is not None:
            return error
        mode = body.get("mode")
        if not isinstance(mode, str) or mode not in VALID_MODES:
            return web.json_response({"error": "Invalid mode"}, status=400)

        res = await instance_mgr.switch_instance_mode(inst_id, mode)
        if res is None:
            return web.json_response({"error": "Instance not found"}, status=404)

        ctx.broadcast_instance_event(inst_id, {"type": "mode_changed", "instance": inst_id, "data": res})
        pm = instance_mgr.get_instance(inst_id)
        if pm is not None:
            ctx.broadcast_instance_event(inst_id, {"type": "status", "instance": inst_id, "data": pm.get_status()})
            if mode == "gtnh_interactive":
                for event in ctx.gtnh_snapshot_events(inst_id, pm):
                    ctx.broadcast_instance_event(inst_id, event)
        ctx.audit(
            "instance.mode",
            instance=inst_id,
            ok=True,
            summary=f"Switched {inst_id} mode to {mode}",
            detail={"mode": mode},
        )
        return web.json_response(res)

    async def handle_instance_afk_get(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        if (err := ctx.require_auth(request, instance_id=inst_id)) is not None:
            return err
        pm, not_found = ctx.get_instance_or_404(inst_id)
        if not_found is not None:
            return not_found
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
        body, error = await ctx.instance_post_body(request, inst_id, allow_empty=True, mc_write=True)
        if error is not None:
            return error
        assert body is not None
        error = await ctx.enforce_instance_pin(request, inst_id, body)
        if error is not None:
            return error
        pm, not_found = ctx.get_instance_or_404(inst_id)
        if not_found is not None:
            return not_found

        keeper = pm.afk.config["block_keeper"] if hasattr(pm, "afk") else block_keeper_defaults
        try:
            x, y, z = (
                int(_block_coordinate(int_field(body, axis, keeper[axis]), axis)) for axis in ("x", "y", "z")
            )
            direction = int_field(body, "direction", keeper["direction"])
            if not 0 <= direction <= 5:
                raise ValueError("direction must be between 0 and 5")
            timeout = float(_finite_number(body.get("timeout", keeper["interaction_timeout"]), "timeout"))
            if timeout < 0:
                raise ValueError("timeout must be a finite, non-negative number")
            res = await pm.interact_block(x, y, z, direction=direction, timeout=timeout)
        except (ValueError, RuntimeError, OverflowError, StructError) as exc:
            return web.json_response({"status": "error", "error": str(exc)}, status=400)
        return web.json_response(res, status=400 if res.get("status") == "error" else 200)

    async def handle_instance_telemetry(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        if (err := ctx.require_auth(request, instance_id=inst_id)) is not None:
            return err
        pm, not_found = ctx.get_instance_or_404(inst_id)
        if not_found is not None:
            return not_found
        snap = (
            pm.telemetry_snapshot()
            if callable(getattr(pm, "telemetry_snapshot", None))
            else empty_telemetry_snapshot()
        )
        return web.json_response(
            ctx.redact_for_principal(snap, ctx.auth_principal(request)),
            headers={"Cache-Control": "no-store"},
        )

    async def handle_instance_avatar(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        if (err := ctx.require_auth(request, instance_id=inst_id)) is not None:
            return err
        meta = instance_mgr.instances_meta.get(inst_id)
        pm, not_found = ctx.get_instance_or_404(inst_id)
        if not_found is not None or meta is None:
            return web.json_response({"error": "Instance not found"}, status=404)
        account_type = str(meta.get("account_type", getattr(pm, "account_type", "offline")) or "offline").lower()
        if account_type not in ("microsoft", "yggdrasil"):
            return web.Response(status=404, headers={"Cache-Control": "private, max-age=300"})
        try:
            force_refresh = parse_query_bool(request.query.get("refresh"), False)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        player = str(getattr(pm, "player", "") or meta.get("player") or meta.get("login") or "").strip()
        player_uuid = str(getattr(pm, "player_uuid", "") or meta.get("player_uuid") or "").strip()
        auth_url = str(meta.get("auth_server_url") or getattr(pm, "authlib_server", "") or "").strip()
        inst_dir = instance_mgr._instance_data_dir(inst_id)
        png, etag = await ctx.avatar_service.get_avatar_png(
            inst_id=inst_id,
            account_type=account_type,
            player=player,
            player_uuid=player_uuid,
            auth_server_url=auth_url,
            inst_dir=inst_dir,
            force_refresh=force_refresh,
        )
        if not png:
            return web.Response(status=404, headers={"Cache-Control": "private, max-age=60"})
        etag_hdr = f'"{etag}"' if etag else ""
        headers = {"Cache-Control": "private, max-age=300"}
        if etag_hdr:
            headers["ETag"] = etag_hdr
            if request.headers.get("If-None-Match", "").strip() == etag_hdr:
                return web.Response(status=304, headers=headers)
        return web.Response(body=png, content_type="image/png", headers=headers)

    async def handle_instance_respawn(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await ctx.instance_post_body(request, inst_id, allow_empty=True, mc_write=True)
        if error is not None:
            return error
        assert body is not None
        expected = instance_mgr.get_instance(inst_id)
        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None or pm is not expected:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await ctx.enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            if not callable(getattr(pm, "respawn", None)):
                return web.json_response({"ok": False, "error": "Instance does not support respawn"}, status=400)
            try:
                res = await pm.respawn()
            except (ValueError, RuntimeError, OverflowError, StructError) as exc:
                return web.json_response({"ok": False, "error": str(exc)}, status=400)
        ctx.audit(
            "instance.respawn",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Respawn requested for {inst_id}",
            detail={"code": res.get("code")},
        )
        return ctx.action_response(res)

    async def handle_network_egress(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request)) is not None:
            return err
        mc_status = get_mc_egress_status()
        pool = list_proxy_pool()
        return web.json_response(
            {
                "ok": True,
                **mc_status,
                "proxy_pool": pool,
                "mc": {**mc_status, "proxy_pool": pool},
                "auth": get_auth_egress_status(),
                "notifications": get_network_status(),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_ping(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, write=True)) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        raw_host = body.get("host", body.get("server_host"))
        if not isinstance(raw_host, str):
            return web.json_response({"ok": False, "error": "host must be a string"}, status=400)
        raw_port = body.get("port", body.get("server_port", 25565))
        try:
            host, port = parse_server_address(raw_host, raw_port)
            forge = bool_field(body, "forge", default=True)
            proxy_alias = validate_proxy_alias(body.get("proxy_alias"))
            timeout = float(_finite_number(body.get("timeout", 10.0), "timeout"))
            if not 0.2 <= timeout <= 30.0:
                raise ValueError("timeout must be between 0.2 and 30.0")
            explicit_port = (
                bool_field(body, "explicit_port") if "explicit_port" in body else has_inline_port(raw_host)
            )
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        try:
            ping_kw: dict[str, Any] = {"forge": forge, "timeout": timeout, "explicit_port": explicit_port}
            if proxy_alias:
                ping_kw["proxy_alias"] = proxy_alias
            result = await ping_minecraft_server(host, port, **ping_kw)
        except _PING_ERRORS as exc:
            return web.json_response(
                {"ok": False, "error": f"Server ping failed ({type(exc).__name__}): {exc}"},
                status=502,
                headers={"Cache-Control": "no-store"},
            )
        return web.json_response({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    async def handle_instance_ping(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        if (err := ctx.require_auth(request, instance_id=inst_id)) is not None:
            return err
        meta = instance_mgr.instances_meta.get(inst_id)
        pm = instance_mgr.get_instance(inst_id)
        if meta is None or pm is None:
            return web.json_response({"error": "Instance not found"}, status=404)

        host, port = instance_mgr._saved_server_address(meta)
        inst_proxy_alias = str(meta.get("proxy_alias", "") or "")
        try:
            forge = parse_query_bool(request.query.get("forge"), bool(getattr(pm, "forge", True)))
            raw_timeout = request.query.get("timeout")
            timeout = float(_finite_number(raw_timeout, "timeout")) if raw_timeout else 10.0
            if not 0.2 <= timeout <= 30.0:
                raise ValueError("timeout must be between 0.2 and 30.0")
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        try:
            ping_kw: dict[str, Any] = {"forge": forge, "timeout": timeout}
            if inst_proxy_alias:
                ping_kw["proxy_alias"] = inst_proxy_alias
            result = await ping_minecraft_server(host, port, **ping_kw)
        except _PING_ERRORS as exc:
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
            {"ok": True, "instance": inst_id, **result, "mod_diff": mod_diff},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_instance_packet_tap_get(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        if (err := ctx.require_auth(request, instance_id=inst_id)) is not None:
            return err
        pm, not_found = ctx.get_instance_or_404(inst_id)
        if not_found is not None:
            return not_found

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
            include_skipped = parse_query_bool(request.query.get("include_skipped"), True)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        tap = getattr(pm, "packet_tap", None)
        if tap is not None:
            snap = tap.snapshot(
                limit=limit, direction=direction, channel=channel, include_skipped=include_skipped,
            )
        else:
            snap = {
                "stats": {
                    "total_rx": 0, "total_tx": 0, "skipped_rx": 0,
                    "bytes_rx": 0, "bytes_tx": 0, "bytes_skipped": 0,
                    "channel_counts": {}, "buffered": 0, "capacity": 256,
                },
                "entries": [],
            }
        return web.json_response(snap, headers={"Cache-Control": "no-store"})

    async def handle_instance_packet_tap_clear(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        _, error = await ctx.instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        pm, not_found = ctx.get_instance_or_404(inst_id)
        if not_found is not None:
            return not_found
        tap = getattr(pm, "packet_tap", None)
        if tap is not None:
            tap.clear()
            stats = tap.stats()
        else:
            stats = {}
        ctx.audit("packet_tap.clear", instance=inst_id, ok=True, summary=f"Cleared packet tap for {inst_id}")
        return web.json_response({"ok": True, "stats": stats}, headers={"Cache-Control": "no-store"})

    async def handle_instance_waypoints_get(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        if (err := ctx.require_auth(request, instance_id=inst_id)) is not None:
            return err
        pm, not_found = ctx.get_instance_or_404(inst_id)
        if not_found is not None:
            return not_found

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
        principal = ctx.auth_principal(request)
        seed_val = None if (principal is not None and principal.role == "viewer") else getattr(pm, "known_seed", None)
        return web.json_response(
            {
                "waypoints": items,
                "known_seed": seed_val,
                "current_pos": current_pos,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_instance_waypoints_add(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        body, error = await ctx.instance_post_body(request, inst_id)
        if error is not None:
            return error
        assert body is not None

        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await ctx.enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            store = getattr(pm, "waypoints", None)
            if store is None:
                return web.json_response({"ok": False, "error": "Instance does not support waypoints"}, status=400)

            try:
                label = str_field(body, "label")
                category = str_field(body, "category", default="custom")
                note = "" if body.get("note") is None else str_field(body, "note", default="")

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
                    dim = (
                        int_field(body, "dim")
                        if "dim" in body and body["dim"] is not None
                        else current_pos["dim"]
                    )
                elif len(present) < 3:
                    raise ValueError(
                        "Provide all three x, y, z coordinates, or omit all to use current online position"
                    )
                else:
                    x, y, z = int_field(body, "x"), int_field(body, "y"), int_field(body, "z")
                    if "dim" in body and body["dim"] is not None:
                        dim = int_field(body, "dim")
                    elif current_pos is not None:
                        dim = current_pos["dim"]
                    else:
                        dim = int(getattr(pm, "dimension", 0))

                wp = store.add_waypoint(label=label, x=x, y=y, z=z, dim=dim, category=category, note=note)
            except ValueError as exc:
                return web.json_response({"ok": False, "error": str(exc)}, status=400)

        ctx.audit(
            "waypoint.create",
            instance=inst_id,
            ok=True,
            summary=f"Saved waypoint '{wp['label']}' ({wp['x']}, {wp['y']}, {wp['z']}) in DIM {wp['dim']}",
            detail={"waypoint_id": wp["id"], "category": wp["category"]},
        )
        return web.json_response({"ok": True, "waypoint": wp}, status=201, headers={"Cache-Control": "no-store"})

    async def handle_instance_waypoints_delete(request: web.Request) -> web.Response:
        inst_id = request.match_info["id"]
        wp_id = request.match_info["wp_id"]
        body, error = await ctx.instance_post_body(request, inst_id, allow_empty=True)
        if error is not None:
            return error
        assert body is not None

        async with instance_mgr.get_instance_lock(inst_id):
            pm = instance_mgr.get_instance(inst_id)
            if pm is None:
                return web.json_response({"error": "Instance not found"}, status=404)
            error = await ctx.enforce_instance_pin(request, inst_id, body)
            if error is not None:
                return error
            store = getattr(pm, "waypoints", None)
            if store is None or not store.delete_waypoint(wp_id):
                return web.json_response({"ok": False, "error": "Waypoint not found"}, status=404)

        ctx.audit(
            "waypoint.delete",
            instance=inst_id,
            ok=True,
            summary=f"Deleted waypoint {wp_id}",
            detail={"waypoint_id": wp_id},
        )
        return web.json_response({"ok": True, "deleted": wp_id}, headers={"Cache-Control": "no-store"})

    async def handle_device_interact(request: web.Request) -> web.Response:
        body, error = await ctx.instance_post_body(request, "default", allow_empty=True, mc_write=True)
        if error is not None:
            return error
        assert body is not None
        error = await ctx.enforce_instance_pin(request, "default", body)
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
        except (ValueError, OverflowError) as exc:
            return web.json_response({"status": "error", "error": str(exc)}, status=400)

        res = await ctx.proc_mgr.interact_block(x, y, z, timeout=timeout)
        if isinstance(res, dict) and res.get("status") == "error":
            return web.json_response(res, status=400)
        return web.json_response(res, status=200)

    async def handle_get_device_config(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, instance_id="default")) is not None:
            return err
        return web.json_response({
            "config": config_mgr.get_device_keeper_config(),
            "last_gui_status": ctx.proc_mgr.last_gui_status,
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
        if (err := ctx.require_auth(request, instance_id="default")) is not None:
            return err
        return web.json_response({
            "last_gui_status": ctx.proc_mgr.last_gui_status,
            "config": config_mgr.get_device_keeper_config(),
        })

    async def handle_radar_status(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, instance_id="default")) is not None:
            return err
        radar_cfg = config_mgr.get_radar_config()
        try:
            cards = config_mgr.get_radar_cards()
        except ValueError as exc:
            return web.json_response({"status": "error", "error": str(exc)}, status=400)
        return web.json_response({
            "status": "ok",
            "enabled": radar_cfg.get("enabled", False),
            "interval_seconds": radar_cfg.get("interval_seconds", 300),
            "selected_target": radar_cfg.get("selected_target", "front"),
            "anchor": radar_cfg.get("anchor", {}),
            "cards": cards,
            "last_status": getattr(ctx.proc_mgr, "last_radar_status", {}),
            "bot_online": ctx.proc_mgr.in_game_status == "online",
        })

    async def handle_radar_interact(request: web.Request) -> web.Response:
        body, error = await ctx.instance_post_body(request, "default", allow_empty=True, mc_write=True)
        if error is not None:
            return error
        assert body is not None
        error = await ctx.enforce_instance_pin(request, "default", body)
        if error is not None:
            return error
        try:
            direction = str_field(body, "direction", default="front")
            card = next((c for c in config_mgr.get_radar_cards() if c["id"] == direction), None)
            if card is None:
                raise ValueError("Unknown radar direction")
            for axis, coord in zip(("x", "y", "z"), card["coords"]):
                _block_coordinate(coord, axis)
        except ValueError as exc:
            return web.json_response({"status": "error", "error": str(exc)}, status=400)
        result = await ctx.proc_mgr.interact_radar(direction)
        return web.json_response(result)

    async def handle_save_radar_config(request: web.Request) -> web.Response:
        body, error = await ctx.instance_post_body(request, "default")
        if error is not None:
            return error
        assert body is not None
        async with instance_mgr.get_instance_lock("default"):
            error = await ctx.enforce_instance_pin(request, "default", body)
            if error is not None:
                return error
            try:
                updated = config_mgr.update_radar_config(body)
            except ValueError as exc:
                return web.json_response({"status": "error", "error": str(exc)}, status=400)
        ctx.broadcast_instance_event("default", {"type": "radar_config", "instance": "default", "data": updated})
        return web.json_response({"status": "ok", "config": updated})

    app.router.add_get("/api/status", handle_status)
    app.router.add_post("/api/start", handle_start)
    app.router.add_post("/api/stop", handle_stop)
    app.router.add_post("/api/send", handle_send)
    app.router.add_get("/api/network/egress", handle_network_egress)
    app.router.add_post("/api/ping", handle_ping)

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
    app.router.add_get("/api/instances/{id}/avatar", handle_instance_avatar)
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

    app.router.add_get("/api/config", handle_get_config)
    app.router.add_post("/api/config", handle_save_config)
    app.router.add_post("/api/device/interact", handle_device_interact)
    app.router.add_get("/api/device/config", handle_get_device_config)
    app.router.add_post("/api/device/config", handle_save_device_config)
    app.router.add_get("/api/device/status", handle_device_status)
    app.router.add_get("/api/radar/status", handle_radar_status)
    app.router.add_post("/api/radar/interact", handle_radar_interact)
    app.router.add_post("/api/radar/config", handle_save_radar_config)
