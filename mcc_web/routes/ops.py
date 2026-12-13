"""Healthz, SPA index, static assets, notifications, audit log, and backup routes."""

from __future__ import annotations

import asyncio
import os
import re

from aiohttp import web

from ..backup import export_bundle, import_bundle
from ..context import AppContext, bool_field


def register_routes(app: web.Application, ctx: AppContext) -> None:
    config_mgr = ctx.config_mgr
    instance_mgr = ctx.instance_mgr
    notify_mgr = ctx.notify_mgr
    choice_presets = ctx.choice_presets
    audit_log = ctx.audit_log

    async def handle_healthz(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"}, headers={"Cache-Control": "no-store"})

    async def handle_index(_request: web.Request) -> web.StreamResponse:
        static_dir = ctx.resolve_static_dir()
        index_file = os.path.join(static_dir, "index.html")
        if os.path.exists(index_file):
            return web.FileResponse(
                index_file,
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )
        return web.Response(
            text=(
                "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                "<title>MCC Web Panel</title></head><body><h1>MCC Web Panel</h1>"
                "<p>Static frontend not yet installed.</p></body></html>"
            ),
            content_type="text/html",
        )

    async def handle_notifications_get(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request)) is not None:
            return err
        return web.json_response(notify_mgr.get_snapshot(), headers={"Cache-Control": "no-store"})

    async def handle_notifications_create(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        try:
            channel = notify_mgr.create_channel(body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        ctx.audit(
            "notification.create",
            ok=True,
            summary=f"Created notification channel {channel.get('name', '')} ({channel.get('type', '')})",
            detail={"channel_id": channel.get("id"), "type": channel.get("type")},
        )
        return web.json_response(
            {"status": "ok", "channel": channel}, status=201, headers={"Cache-Control": "no-store"}
        )

    async def handle_notifications_update(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        ch_id = request.match_info["id"]
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        try:
            channel = notify_mgr.update_channel(ch_id, body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if channel is None:
            return web.json_response({"error": "Channel not found"}, status=404)
        ctx.audit(
            "notification.update",
            ok=True,
            summary=f"Updated notification channel {channel.get('name', ch_id)}",
            detail={"channel_id": ch_id, "type": channel.get("type")},
        )
        return web.json_response({"status": "ok", "channel": channel}, headers={"Cache-Control": "no-store"})

    async def handle_notifications_delete(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        ch_id = request.match_info["id"]
        if not notify_mgr.delete_channel(ch_id):
            return web.json_response({"error": "Channel not found"}, status=404)
        ctx.audit(
            "notification.delete",
            ok=True,
            summary=f"Deleted notification channel {ch_id}",
            detail={"channel_id": ch_id},
        )
        return web.json_response({"status": "ok"}, headers={"Cache-Control": "no-store"})

    async def handle_notifications_test(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        ch_id = request.match_info["id"]
        result = await notify_mgr.send_test(ch_id)
        if result is None:
            return web.json_response({"error": "Channel not found"}, status=404)
        return web.json_response(
            {**result, "history": notify_mgr.get_snapshot()["history"]},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_audit_list(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request)) is not None:
            return err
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
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        body, error = await ctx.parse_json_dict(request, allow_empty=True)
        if error is not None:
            return error
        assert body is not None
        try:
            include_secrets = bool_field(body, "include_secrets", default=False)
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
            ctx.audit(
                "backup.export",
                ok=False,
                summary=f"Backup export failed: {exc}",
                detail={"includes_secrets": include_secrets},
            )
            return web.json_response({"error": str(exc)}, status=400)
        ctx.audit(
            "backup.export",
            ok=True,
            summary=f"Exported portable backup (secrets={'encrypted' if include_secrets else 'omitted'})",
            detail={"includes_secrets": include_secrets},
        )
        return web.json_response(bundle, headers={"Cache-Control": "no-store"})

    async def handle_backup_import(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        if "bundle" in body:
            raw_bundle = body.get("bundle")
            try:
                merge = bool_field(body, "merge", default=True)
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

        async with ctx.backup_import_lock:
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
                ctx.audit(
                    "backup.import",
                    ok=False,
                    summary=f"Backup import rejected: {exc}",
                    detail={"merge": merge},
                )
                return web.json_response({"error": str(exc)}, status=400)

            if callable(getattr(choice_presets, "reload", None)):
                choice_presets.reload()
            elif callable(getattr(choice_presets, "_load", None)):
                choice_presets._presets = choice_presets._load()

            if callable(getattr(notify_mgr, "reload", None)):
                notify_mgr.reload()

            reloaded_instances = await instance_mgr.reload_from_disk_async()
            ctx.proc_mgr = instance_mgr.get_instance("default") or ctx.proc_mgr
            for inst_id in reloaded_instances["removed"]:
                ctx.unbind_proc_broadcast(inst_id)
                notify_mgr.forget_instance(inst_id)
                event = {"type": "instance_deleted", "instance": inst_id}
                for session in ctx.ws_clients.values():
                    if session.instance == inst_id:
                        session.instance = "default"
                        session.enqueue({**event, "fallback": "default"})
                    else:
                        session.enqueue(event)
            for inst_id in reloaded_instances["added"]:
                pm_added = instance_mgr.get_instance(inst_id)
                if pm_added is not None:
                    ctx.bind_proc_broadcast(inst_id, pm_added)
                info = instance_mgr.get_instance_info(inst_id)
                if info is not None:
                    data = info.to_dict()
                    for session in ctx.ws_clients.values():
                        session.enqueue({"type": "instance_created", "instance": inst_id, "data": data})
            for inst_id in reloaded_instances["updated"]:
                info = instance_mgr.get_instance_info(inst_id)
                if info is not None:
                    data = info.to_dict()
                    for session in ctx.ws_clients.values():
                        session.enqueue({"type": "instance_updated", "instance": inst_id, "data": data})

        ctx.audit(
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

    app.router.add_get("/healthz", handle_healthz)
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/notifications", handle_notifications_get)
    app.router.add_post("/api/notifications/channels", handle_notifications_create)
    app.router.add_patch("/api/notifications/channels/{id}", handle_notifications_update)
    app.router.add_delete("/api/notifications/channels/{id}", handle_notifications_delete)
    app.router.add_post("/api/notifications/channels/{id}/test", handle_notifications_test)
    app.router.add_get("/api/audit", handle_audit_list)
    app.router.add_post("/api/backup/export", handle_backup_export)
    app.router.add_post("/api/backup/import", handle_backup_import)

    if not os.path.exists(ctx.static_dir):
        try:
            os.makedirs(ctx.static_dir, exist_ok=True)
        except Exception:
            pass
    if os.path.exists(ctx.static_dir):
        app.router.add_static("/static/", ctx.static_dir)
