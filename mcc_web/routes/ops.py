"""Healthz, SPA index, static assets, notifications, audit log, and backup routes."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import os
from pathlib import Path
import re
from typing import Any, Callable

from aiohttp import web
from aiohttp import web_fileresponse

from ..backup import export_bundle, import_bundle
from ..context import AppContext, bool_field

# Ensure Windows and minimal environments serve ES Module `.mjs` files with JavaScript MIME type.
mimetypes.add_type("text/javascript", ".mjs")
_aiohttp_mime = getattr(web_fileresponse, "CONTENT_TYPES", None)
if _aiohttp_mime is not None and callable(getattr(_aiohttp_mime, "add_type", None)):
    _aiohttp_mime.add_type("text/javascript", ".mjs")

_ASSET_HASH_CACHE: dict[str, tuple[Any, str]] = {}
_INDEX_RENDER_CACHE: dict[str, tuple[int, int, str, str]] = {}

_STATIC_ATTR_RE = re.compile(
    r"""(\b(?:href|src)\s*=\s*)(['"])(/static/[^'"?#\s]+)(\?[^'"#]*)?(#[^'"]*)?\2""",
    re.IGNORECASE,
)
_META_ASSET_V_RE = re.compile(
    r"""<meta\b[^>]*\bname\s*=\s*(['"])mcc-asset-v\1[^>]*>""",
    re.IGNORECASE,
)
_HEAD_CLOSE_RE = re.compile(r"(</head\s*>)", re.IGNORECASE)


def _scan_static_tree(root: Path) -> tuple[tuple[tuple[str, int], ...], list[tuple[str, int, int, str]]]:
    dir_mtimes: list[tuple[str, int]] = []
    files: list[tuple[str, int, int, str]] = []

    def _walk(current: Path, rel_prefix: str) -> None:
        try:
            dir_st = current.stat()
            dir_mtimes.append((rel_prefix, dir_st.st_mtime_ns))
            entries = sorted(os.scandir(current), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    _walk(Path(entry.path), rel)
                elif entry.is_file(follow_symlinks=False):
                    st = entry.stat(follow_symlinks=False)
                    files.append((rel, st.st_mtime_ns, st.st_size, entry.path))
            except OSError:
                continue

    _walk(root, "")
    files.sort(key=lambda item: item[0])
    return tuple(dir_mtimes), files


def compute_static_asset_hash(static_dir: Path | str) -> str:
    """Compute 8-hex-char SHA-256 fingerprint across all files in ``static_dir``."""
    root = Path(static_dir)
    if not root.is_dir():
        return "00000000"
    cache_key = os.path.abspath(str(root))
    dir_mtimes, files = _scan_static_tree(root)
    signature = (dir_mtimes, tuple((rel, mtime, size) for rel, mtime, size, _ in files))
    cached = _ASSET_HASH_CACHE.get(cache_key)
    if cached is not None and cached[0] == signature:
        return cached[1]

    hasher = hashlib.sha256()
    for rel, _mtime, _size, full_path in files:
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        try:
            hasher.update(Path(full_path).read_bytes())
        except OSError:
            continue
        hasher.update(b"\x00")
    digest = hasher.hexdigest()[:8]
    _ASSET_HASH_CACHE[cache_key] = (signature, digest)
    return digest


def _inject_asset_version(raw_html: str, asset_hash: str) -> str:
    def _replace_attr(match: re.Match[str]) -> str:
        prefix, quote, path, query, fragment = match.groups()
        if path == "/static/sw.js":
            return match.group(0)
        query_str = query or ""
        if re.search(r"(?:^\?|&)v=", query_str):
            return match.group(0)
        sep = "&" if query_str else "?"
        new_query = f"{query_str}{sep}v={asset_hash}"
        return f"{prefix}{quote}{path}{new_query}{fragment or ''}{quote}"

    updated = _STATIC_ATTR_RE.sub(_replace_attr, raw_html)
    meta_tag = f'<meta name="mcc-asset-v" content="{asset_hash}">'
    if _META_ASSET_V_RE.search(updated):
        updated = _META_ASSET_V_RE.sub(meta_tag, updated, count=1)
    elif _HEAD_CLOSE_RE.search(updated):
        updated = _HEAD_CLOSE_RE.sub(rf"  {meta_tag}\n\1", updated, count=1)
    return updated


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
            asset_hash = compute_static_asset_hash(Path(static_dir))
            abs_index = os.path.abspath(index_file)
            st = os.stat(index_file)
            cached = _INDEX_RENDER_CACHE.get(abs_index)
            if cached is not None and cached[:3] == (st.st_mtime_ns, st.st_size, asset_hash):
                rendered = cached[3]
            else:
                with open(index_file, "r", encoding="utf-8") as fh:
                    raw_html = fh.read()
                rendered = _inject_asset_version(raw_html, asset_hash)
                _INDEX_RENDER_CACHE[abs_index] = (st.st_mtime_ns, st.st_size, asset_hash, rendered)
            return web.Response(
                text=rendered,
                content_type="text/html",
                headers={"Cache-Control": "no-cache"},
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
        if (err := ctx.require_auth(request, role="admin")) is not None:
            return err
        return web.json_response(notify_mgr.get_snapshot(), headers={"Cache-Control": "no-store"})

    async def handle_notifications_create(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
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
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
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
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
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
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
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
        if (err := ctx.require_auth(request, role="admin")) is not None:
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
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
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
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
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

    @web.middleware
    async def static_cache_middleware(
        request: web.Request,
        handler: Callable[[web.Request], Any],
    ) -> web.StreamResponse:
        response = await handler(request)
        if not request.path.startswith("/static/"):
            return response
        if 200 <= response.status < 400 and request.path.lower().endswith(".mjs"):
            ctype = (response.headers.get("Content-Type") or "").lower()
            if "javascript" not in ctype:
                response.headers["Content-Type"] = "text/javascript; charset=utf-8"
        if request.path == "/static/sw.js" or response.status >= 400:
            response.headers["Cache-Control"] = "no-cache"
            return response
        req_v = request.query.get("v", "")
        if req_v and req_v == compute_static_asset_hash(Path(ctx.resolve_static_dir())):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.middlewares.append(static_cache_middleware)
