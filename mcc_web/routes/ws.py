"""WebSocket session writer, `/ws` handler, process broadcast binding, and Telegram command execution."""

from __future__ import annotations

import asyncio
import sys
from typing import Any, Optional

from aiohttp import web

from ..config import ConfigManager, _token_digest
from ..context import (
    _PIN_RATE_LIMIT_ERROR,
    _PIN_REQUIRED_ERROR,
    AppContext,
    _check_cookie_origin,
    _request_token,
    _set_security_headers,
    parse_query_bool,
    parse_since_seq,
)
from ..gtnh.client import GtnhClient

_DEFAULT_WS_QUEUE_SIZE = 384
_DEFAULT_WS_SEND_TIMEOUT = 3.0


def _ws_queue_size() -> int:
    server_mod = sys.modules.get("mcc_web.server")
    return int(getattr(server_mod, "_WS_QUEUE_SIZE", _DEFAULT_WS_QUEUE_SIZE))


def _ws_send_timeout() -> float:
    server_mod = sys.modules.get("mcc_web.server")
    return float(getattr(server_mod, "_WS_SEND_TIMEOUT", _DEFAULT_WS_SEND_TIMEOUT))


class _WebSocketSession:
    def __init__(
        self,
        ws: web.WebSocketResponse,
        request: web.Request,
        config: ConfigManager,
        instance: str,
        *,
        lazy: bool = False,
        active_tab: str = "terminal",
    ) -> None:
        self.ws = ws
        self.instance = instance
        self.lazy = bool(lazy)
        self.active_tab = str(active_tab or "terminal")
        self.token = _request_token(request)
        self.token_hash = _token_digest(self.token)
        self._transport = request.transport
        self._config = config
        self._queue: asyncio.Queue[Optional[dict[str, Any] | str]] = asyncio.Queue(_ws_queue_size())
        self.close_reason: Optional[tuple[int, bytes]] = None
        self.writer = asyncio.create_task(self._write())

    def enqueue(self, payload: dict[str, Any]) -> None:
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
                send_timeout = _ws_send_timeout()
                if isinstance(payload, str):
                    await asyncio.wait_for(self.ws.send_str(payload), send_timeout)
                else:
                    await asyncio.wait_for(self.ws.send_json(payload), send_timeout)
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


def bind_proc_broadcast(ctx: AppContext, inst_id: str, pm: Any) -> None:
    ctx.bind_proc_broadcast(inst_id, pm)


def build_telegram_command_handler(ctx: AppContext):
    instance_mgr = ctx.instance_mgr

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
            ctx.audit(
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
                lines: list[str] = []
                for info in items:
                    pm_item = instance_mgr.get_instance(info["id"])
                    telem = (
                        pm_item.telemetry_snapshot()
                        if callable(getattr(pm_item, "telemetry_snapshot", None))
                        else {}
                    )
                    hp = telem.get("health")
                    tps = telem.get("estimated_tps")
                    extras: list[str] = []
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
                ctx.audit(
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
                ctx.audit(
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
            telem = (
                pm_target.telemetry_snapshot()
                if callable(getattr(pm_target, "telemetry_snapshot", None))
                else {}
            )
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
            ctx.audit(
                "telegram.status",
                actor=actor,
                instance=instance_id,
                ok=True,
                summary=f"Queried status for {instance_id}",
                detail={"from_user": from_user, "state": info["state"], "in_game": info["in_game"]},
            )
            return {"ok": True, "message": " · ".join(parts)}

        if not instance_id:
            ctx.audit(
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
                ctx.audit(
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
                ctx.audit(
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
                ctx.broadcast_instance_event(
                    instance_id, {"type": "status", "instance": instance_id, "data": pm_target.get_status()}
                )
                ctx.audit(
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
                ctx.broadcast_instance_event(
                    instance_id, {"type": "status", "instance": instance_id, "data": pm_target.get_status()}
                )
                ctx.audit(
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
                ctx.broadcast_instance_event(
                    instance_id, {"type": "status", "instance": instance_id, "data": pm_target.get_status()}
                )
                ctx.audit(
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

            if not isinstance(pm_target, GtnhClient) or getattr(pm_target, "mode", "afk") != "gtnh_interactive":
                ctx.audit(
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
            preset = ctx.bound_choice_preset(instance_id)
            if preset is None:
                ctx.audit(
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
            ctx.audit(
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

    return _handle_telegram_command


def register_routes(app: web.Application, ctx: AppContext) -> None:
    config_mgr = ctx.config_mgr
    instance_mgr = ctx.instance_mgr
    ws_clients = ctx.ws_clients

    for inst_id, pm in instance_mgr.proc_managers.items():
        bind_proc_broadcast(ctx, inst_id, pm)

    if callable(getattr(ctx.notify_mgr, "set_command_handler", None)):
        ctx.notify_mgr.set_command_handler(build_telegram_command_handler(ctx))

    async def handle_ws(request: web.Request) -> web.StreamResponse:
        principal = ctx.auth_principal(request)
        if principal is None:
            return web.Response(status=401, text="Unauthorized WebSocket")
        if not _check_cookie_origin(request):
            return web.Response(status=403, text="Cross-origin WebSocket rejected")

        inst_id = request.query.get("instance", "default")
        if not principal.can_access_instance(inst_id):
            return web.Response(status=403, text="Forbidden WebSocket instance")

        ws = web.WebSocketResponse(heartbeat=20.0, timeout=2.0, max_msg_size=64 * 1024)
        _set_security_headers(ws)
        await ws.prepare(request)

        pm = instance_mgr.get_instance(inst_id)
        if not ctx.check_auth(request):
            await ws.close(code=4401, message=b"Session expired or revoked", drain=False)
            return ws
        if pm is None:
            await ws.close(code=4404, message=b"Instance not found", drain=False)
            return ws

        try:
            lazy_mode = parse_query_bool(request.query.get("lazy"), False)
        except ValueError:
            lazy_mode = False
        initial_tab = (request.query.get("tab") or "terminal").strip() or "terminal"
        session = ws_clients[ws] = _WebSocketSession(
            ws, request, config_mgr, inst_id, lazy=lazy_mode, active_tab=initial_tab,
        )

        def unknown_instance(instance: Any) -> None:
            session.enqueue({
                "type": "error",
                "instance": instance if isinstance(instance, str) else None,
                "code": "instance_not_found",
                "error": "Instance not found",
            })

        def still_authenticated() -> bool:
            if session.close_reason is not None:
                return False
            if not config_mgr.validate_token(session.token):
                session.close(4401, b"Session expired or revoked")
                return False
            return True

        try:
            initial_since = parse_since_seq(request.query.get("since_seq"))
            ctx.enqueue_initial_state(session, inst_id, pm, since_seq=initial_since)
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
                    cur_principal = config_mgr.resolve_token(session.token)
                    if cur_principal is None:
                        session.close(4401, b"Session expired or revoked")
                        break
                    if not isinstance(target, str) or not cur_principal.can_access_instance(target):
                        session.enqueue({
                            "type": "error",
                            "instance": target if isinstance(target, str) else None,
                            "code": "forbidden",
                            "error": "Forbidden: instance access denied",
                        })
                        continue
                    pm = instance_mgr.get_instance(target)
                    if pm is None:
                        unknown_instance(target)
                        continue
                    session.instance = target
                    if isinstance(data.get("tab"), str) and data["tab"].strip():
                        session.active_tab = data["tab"].strip()
                    switch_since = parse_since_seq(data.get("since_seq"))
                    ctx.enqueue_initial_state(session, target, pm, since_seq=switch_since)
                elif action == "subscribe_view":
                    raw_tab = data.get("tab")
                    if isinstance(raw_tab, str) and raw_tab.strip():
                        session.active_tab = raw_tab.strip()
                    target_id = data.get("instance", session.instance)
                    cur_principal = config_mgr.resolve_token(session.token)
                    if cur_principal is None or not isinstance(target_id, str) or not cur_principal.can_access_instance(target_id):
                        session.enqueue({"type": "error", "code": "forbidden", "error": "Forbidden"})
                        continue
                    pm = instance_mgr.get_instance(target_id)
                    if pm is None:
                        unknown_instance(target_id)
                        continue
                    ctx.enqueue_view_snapshot(session, target_id, pm, session.active_tab)
                elif action in ("get_status", "send"):
                    cur_principal = config_mgr.resolve_token(session.token)
                    if cur_principal is None:
                        session.close(4401, b"Session expired or revoked")
                        break
                    if not isinstance(current, str) or not cur_principal.can_access_instance(current):
                        session.enqueue({"type": "error", "code": "forbidden", "error": "Forbidden"})
                        continue
                    pm = instance_mgr.get_instance(current)
                    if pm is None:
                        unknown_instance(current)
                        continue
                    if action == "get_status":
                        session.enqueue({
                            "type": "status",
                            "instance": current,
                            "data": ctx.redact_for_principal(pm.get_status(), cur_principal),
                        })
                        continue
                    if not cur_principal.can_write:
                        session.enqueue({
                            "type": "error",
                            "instance": current,
                            "code": "forbidden",
                            "error": "Forbidden: read-only viewer role",
                        })
                        continue
                    allowed_rl, _ = ctx.rate_limiter.check_mc_write(session.token_hash, current)
                    if not allowed_rl:
                        session.enqueue({
                            "type": "error",
                            "instance": current,
                            "code": "rate_limited",
                            "error": "Rate limit exceeded for game actions",
                        })
                        continue
                    command = data.get("command")
                    if not isinstance(command, str) or not command.strip():
                        continue
                    async with instance_mgr.get_instance_lock(current):
                        if instance_mgr.get_instance(current) is not pm:
                            unknown_instance(current)
                            continue
                        error = await ctx.enforce_instance_pin(request, current, data)
                        if not still_authenticated():
                            break
                        if error is not None:
                            limited = error.status == 429
                            session.enqueue({
                                "type": "error",
                                "instance": current,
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

    app.router.add_get("/ws", handle_ws)
