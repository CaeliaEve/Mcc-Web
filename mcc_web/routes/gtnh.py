"""GTNH catalog, inventory, container, BetterQuesting, choice presets, and vending routes."""

from __future__ import annotations

import asyncio
import re
from typing import Any, Optional
from uuid import UUID

from aiohttp import web

from ..config import _block_coordinate, _finite_number
from ..context import AppContext, bool_field, int_field, parse_query_bool, str_field, validate_vending_coords
from ..gtnh.afk import DEFAULT_AFK_CONFIG
from ..gtnh.client import GtnhClient
from ..gtnh.server_utilities import is_valid_resource_location


def _vending_auto_buy_updates(body: dict[str, Any]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for field_name in ("enabled", "drop_output"):
        if field_name in body:
            updates[field_name] = bool_field(body, field_name)
    if "wallet_mode" in body:
        wallet_mode = str_field(body, "wallet_mode")
        if wallet_mode not in ("personal", "team"):
            raise ValueError("wallet_mode must be personal or team")
        updates["wallet_mode"] = wallet_mode
    if "poll_interval_seconds" in body:
        interval = int_field(body, "poll_interval_seconds")
        if not 60 <= interval <= 3600:
            raise ValueError("poll_interval_seconds must be between 60 and 3600")
        updates["poll_interval_seconds"] = interval
    if "min_coin_reserve" in body:
        reserve = int_field(body, "min_coin_reserve")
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
                UUID(str_field(target, "trade_group_id"))
            except ValueError:
                raise ValueError("trade_group_id must be a UUID string") from None
            if int_field(target, "order") < 0:
                raise ValueError("order must be non-negative")
            if "enabled" in target:
                bool_field(target, "enabled")
            if "max_per_cycle" in target and not 0 <= int_field(target, "max_per_cycle") <= 64:
                raise ValueError("max_per_cycle must be between 0 and 64")
            if "label" in target:
                str_field(target, "label")
        updates["targets"] = targets
    return updates


def register_routes(app: web.Application, ctx: AppContext) -> None:
    instance_mgr = ctx.instance_mgr
    choice_presets = ctx.choice_presets
    ws_clients = ctx.ws_clients
    block_keeper_defaults = DEFAULT_AFK_CONFIG["block_keeper"]
    gtnh_post = ctx.gtnh_post

    async def handle_catalog_stats(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request)) is not None:
            return err
        return web.json_response(instance_mgr.catalog.stats())

    async def handle_catalog_icon(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request)) is not None:
            return err
        icon_key = request.match_info["icon_key"]
        png = await asyncio.to_thread(instance_mgr.catalog.get_icon_png, icon_key)
        if png is None:
            return web.json_response({"error": "Icon not found"}, status=404)
        return web.Response(
            body=png, content_type="image/png", headers={"Cache-Control": "private, max-age=86400"}
        )

    async def handle_inventory(request: web.Request) -> web.Response:
        _, pm, error = ctx.get_gtnh_client(request)
        if error is not None:
            return error
        assert pm is not None
        return web.json_response(pm.inventory.snapshot())

    @gtnh_post()
    async def handle_inventory_click(pm: GtnhClient, body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.click_slot(
            int_field(body, "slot"),
            button=int_field(body, "button", default=0),
            mode=int_field(body, "mode", default=0),
            window_id=int_field(body, "window_id", default=0),
        )

    @gtnh_post()
    async def handle_inventory_swap(pm: GtnhClient, body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.swap_or_move(int_field(body, "from_slot"), int_field(body, "to_slot"))

    @gtnh_post()
    async def handle_inventory_hotbar(pm: GtnhClient, body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.select_hotbar(int_field(body, "slot"))

    @gtnh_post()
    async def handle_inventory_drop(pm: GtnhClient, body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.drop_slot(int_field(body, "slot"), drop_all=bool_field(body, "drop_all", False))

    @gtnh_post(allow_empty=True)
    async def handle_inventory_use(pm: GtnhClient, _body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.use_held_item()

    async def handle_container_get(request: web.Request) -> web.Response:
        _, pm, error = ctx.get_gtnh_client(request)
        if error is not None:
            return error
        assert pm is not None
        return web.json_response(pm.container_snapshot(), headers={"Cache-Control": "no-store"})

    @gtnh_post(allow_empty=True)
    async def handle_container_open(pm: GtnhClient, body: dict[str, Any], inst_id: str) -> dict[str, Any]:
        if getattr(pm, "vending", None) is not None and getattr(pm.vending, "session_open", False):
            res = {
                "ok": False,
                "code": "vending_session_open",
                "error": "Vending Machine session is open; close it before opening a container",
                "open": False,
            }
            ctx.audit(
                "container.open",
                instance=inst_id,
                ok=False,
                summary="Blocked by active VendingMachine session",
                detail={"code": "vending_session_open"},
            )
            return res

        keeper = pm.afk.config["block_keeper"] if hasattr(pm, "afk") else block_keeper_defaults
        coord_keys = ("x", "y", "z")
        present = [axis for axis in coord_keys if axis in body and body[axis] is not None]
        if present and len(present) < 3:
            raise ValueError("Provide all three x, y, z coordinates, or omit all to use Block Keeper coordinates")
        if present:
            x, y, z = (int(_block_coordinate(int_field(body, axis), axis)) for axis in coord_keys)
        else:
            x, y, z = (int(_block_coordinate(keeper[axis], axis)) for axis in coord_keys)

        if "dim" in body and body["dim"] is not None:
            req_dim = int_field(body, "dim")
            if getattr(pm, "in_game_status", "offline") == "online" and req_dim != getattr(pm, "dimension", 0):
                return {
                    "ok": False,
                    "code": "wrong_dimension",
                    "error": f"Player is in DIM {pm.dimension}, not target DIM {req_dim}",
                    "open": False,
                }

        direction = int_field(body, "direction", default=int(keeper["direction"]))
        if not 0 <= direction <= 5:
            raise ValueError("direction must be between 0 and 5")
        timeout = float(_finite_number(body.get("timeout", 4.0), "timeout"))
        if not 0.1 <= timeout <= 30.0:
            raise ValueError("timeout must be between 0.1 and 30.0")

        res = await pm.open_container(x, y, z, direction=direction, timeout=timeout)
        ctx.audit(
            "container.open",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Open container ({x}, {y}, {z})",
            detail={"x": x, "y": y, "z": z, "direction": direction, "code": res.get("code")},
        )
        return res

    @gtnh_post()
    async def handle_container_click(pm: GtnhClient, body: dict[str, Any], inst_id: str) -> dict[str, Any]:
        if getattr(pm, "vending", None) is not None and getattr(pm.vending, "session_open", False):
            return {
                "ok": False,
                "code": "vending_session_open",
                "error": "Vending Machine session is open; close it before interacting with another container",
            }
        slot = int_field(body, "slot")
        button = int_field(body, "button", default=0)
        mode = int_field(body, "mode", default=0)
        timeout = float(_finite_number(body.get("timeout", 3.0), "timeout"))
        if not 0.1 <= timeout <= 30.0:
            raise ValueError("timeout must be between 0.1 and 30.0")
        res = await pm.click_container_slot(slot, button=button, mode=mode, timeout=timeout)
        ctx.audit(
            "container.click",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Container click slot {slot} (mode={mode}, button={button})",
            detail={"slot": slot, "button": button, "mode": mode, "accepted": res.get("accepted")},
        )
        return res

    @gtnh_post(allow_empty=True)
    async def handle_container_close(pm: GtnhClient, _body: dict[str, Any], inst_id: str) -> dict[str, Any]:
        if getattr(pm, "vending", None) is not None and getattr(pm.vending, "session_open", False):
            return {
                "ok": False,
                "code": "vending_session_open",
                "error": "Vending Machine session is open; close it from the Vending panel",
            }
        res = await pm.close_container()
        ctx.audit("container.close", instance=inst_id, ok=bool(res.get("ok")), summary="Close container")
        return res

    async def handle_quests(request: web.Request) -> web.Response:
        inst_id, pm, error = ctx.get_gtnh_client(request)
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
        bound_preset = ctx.bound_choice_preset(inst_id)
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

    @gtnh_post(allow_empty=True)
    async def handle_quests_sync(pm: GtnhClient, body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        await pm.quests.request_sync(
            config=bool_field(body, "config", True), progress=bool_field(body, "progress", True)
        )
        return {"ok": True}

    @gtnh_post()
    async def handle_quests_choice(pm: GtnhClient, body: dict[str, Any], inst_id: str) -> dict[str, Any]:
        res = await pm.quests.select_choice(
            str_field(body, "quest_id"),
            int_field(body, "reward_id"),
            int_field(body, "selection"),
        )
        if res.get("ok") is True and bool_field(body, "record_to_preset", False):
            preset_id = instance_mgr.get_quest_choice_preset_id(inst_id)
            if preset_id and choice_presets.get_preset(preset_id) is not None:
                entry = pm.quests.build_choice_entry(res["quest_id"], res["reward_id"], res["selection"])
                if entry is not None:
                    choice_presets.set_entry(preset_id, entry["quest_id"], entry["reward_id"], entry)
                    res["recorded_to_preset"] = preset_id
        return res

    @gtnh_post(allow_empty=True)
    async def handle_quests_detect(pm: GtnhClient, body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        quest_ids = body.get("quest_ids")
        if quest_ids is not None and (
            not isinstance(quest_ids, list) or not all(isinstance(qid, str) for qid in quest_ids)
        ):
            raise ValueError("quest_ids must be a list of strings")
        return await pm.quests.detect_quests(quest_ids=quest_ids)

    @gtnh_post()
    async def handle_quests_claim(pm: GtnhClient, body: dict[str, Any], inst_id: str) -> dict[str, Any]:
        use_preset = bool_field(body, "use_preset", True)
        preset = ctx.bound_choice_preset(inst_id) if use_preset else None
        quest_id = str_field(body, "quest_id")
        res = await pm.quests.claim_quest(
            quest_id,
            force=bool_field(body, "force", False),
            force_choice=bool_field(body, "force_choice", False),
            drop_after_claim=bool_field(body, "drop_after_claim", False),
            preset=preset,
        )
        ctx.audit(
            "quest.claim",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Claim quest {quest_id}",
            detail={"quest_id": quest_id, "code": res.get("code")},
        )
        return res

    @gtnh_post(allow_empty=True)
    async def handle_quests_claim_all(pm: GtnhClient, body: dict[str, Any], inst_id: str) -> dict[str, Any]:
        raw_chapter = body.get("chapter_id")
        chapter_id = None if raw_chapter is None else str_field(body, "chapter_id")
        use_preset = bool_field(body, "use_preset", True)
        preset = ctx.bound_choice_preset(inst_id) if use_preset else None
        preset_only = bool_field(body, "preset_only", False)
        default_force_choice = preset is None
        force_choice = bool_field(body, "force_choice", default_force_choice)
        res = await pm.quests.claim_all(
            force=bool_field(body, "force", False),
            force_choice=force_choice,
            chapter_id=chapter_id,
            drop_after_claim=bool_field(body, "drop_after_claim", False),
            preset=preset,
            preset_only=preset_only,
        )
        claimed_count = len(res.get("claimed_ids") or [])
        ctx.audit(
            "quest.claim_all",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Claimed {claimed_count} quest(s)",
            detail={"chapter_id": chapter_id, "claimed_count": claimed_count, "preset_only": preset_only},
        )
        return res

    async def handle_quests_choice_catalog(request: web.Request) -> web.Response:
        inst_id, pm, error = ctx.get_gtnh_client(request)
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
            preset = ctx.bound_choice_preset(inst_id)
        catalog = pm.quests.choice_catalog(
            preset=preset,
            chapter_id=request.query.get("chapter") or None,
            search=request.query.get("search", ""),
            only_unbound=request.query.get("only_unbound") in ("1", "true"),
        )
        catalog["preset_id"] = preset["id"] if preset else None
        catalog["preset_name"] = preset["name"] if preset else None
        return web.json_response(catalog, headers={"Cache-Control": "no-store"})

    @gtnh_post(allow_empty=True, allow_afk=True, rate_limit=False)
    async def handle_quests_bind_choice_preset(
        _pm: GtnhClient, body: dict[str, Any], inst_id: str
    ) -> Optional[dict[str, Any]]:
        raw_id = body.get("preset_id")
        if raw_id is None or (isinstance(raw_id, str) and not raw_id.strip()):
            preset_id = None
            preset = None
        else:
            preset_id = str_field(body, "preset_id").strip()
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

    @gtnh_post(allow_empty=True)
    async def handle_quests_capture_choice_preset(
        pm: GtnhClient, body: dict[str, Any], inst_id: str
    ) -> dict[str, Any]:
        raw_id = body.get("preset_id")
        preset_id = (
            str_field(body, "preset_id").strip()
            if raw_id is not None and str(raw_id).strip()
            else instance_mgr.get_quest_choice_preset_id(inst_id)
        )
        if not preset_id:
            raise ValueError("No choice preset specified or bound")
        overwrite = bool_field(body, "overwrite", True)
        entries = pm.quests.capture_selected_choices()
        captured = choice_presets.capture_entries(preset_id, entries, overwrite=overwrite)
        if captured is None:
            raise ValueError("Choice preset not found")
        return {"ok": True, **captured}

    async def handle_choice_presets_list(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request)) is not None:
            return err
        return web.json_response(
            {"presets": choice_presets.list_presets()}, headers={"Cache-Control": "no-store"}
        )

    async def handle_choice_presets_create(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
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
        if (err := ctx.require_auth(request)) is not None:
            return err
        preset = choice_presets.get_preset(request.match_info["preset_id"])
        if preset is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response({"preset": preset}, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_update(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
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
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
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
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        preset_id = request.match_info["preset_id"]
        try:
            quest_id = str_field(body, "quest_id")
            reward_id = int_field(body, "reward_id")
            selection = int_field(body, "selection")
            entry_payload = dict(body)
            inst_id = body.get("instance_id")
            if isinstance(inst_id, str) and inst_id.strip():
                pm = instance_mgr.get_instance(inst_id.strip())
                if isinstance(pm, GtnhClient) and getattr(pm, "quests", None) is not None:
                    built = pm.quests.build_choice_entry(quest_id, reward_id, selection)
                    if built is not None:
                        entry_payload = {
                            **built,
                            **{
                                k: v
                                for k, v in body.items()
                                if k in ("registry", "meta", "name_en", "name_zh", "quest_name") and v is not None
                            },
                        }
            preset = choice_presets.set_entry(preset_id, quest_id, reward_id, entry_payload)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if preset is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response({"status": "ok", "preset": preset}, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_delete_entry(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        preset_id = request.match_info["preset_id"]
        try:
            quest_id = str_field(body, "quest_id")
            reward_id = int_field(body, "reward_id")
            preset = choice_presets.delete_entry(preset_id, quest_id, reward_id)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if preset is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response({"status": "ok", "preset": preset}, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_export(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request)) is not None:
            return err
        exported = choice_presets.export_preset(request.match_info["preset_id"])
        if exported is None:
            return web.json_response({"error": "Choice preset not found"}, status=404)
        return web.json_response(exported, headers={"Cache-Control": "no-store"})

    async def handle_choice_presets_import(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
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
        _, pm, error = ctx.get_gtnh_client(request)
        if error is not None:
            return error
        assert pm is not None
        return web.json_response(
            pm.vending.snapshot(
                category=request.query.get("category") or None,
                search=request.query.get("search", ""),
                only_available=request.query.get("only_available") in ("1", "true"),
            )
        )

    @gtnh_post(allow_afk=True, rate_limit=False)
    async def handle_vending_coords(
        pm: GtnhClient, body: dict[str, Any], inst_id: str
    ) -> Optional[dict[str, Any]]:
        validate_vending_coords(body)
        async with instance_mgr.get_instance_lock(inst_id):
            if instance_mgr.get_instance(inst_id) is not pm:
                return None
            return {"ok": True, "coords": instance_mgr.update_vending_coords(inst_id, body)}

    @gtnh_post(allow_empty=True)
    async def handle_vending_locate(
        pm: GtnhClient, body: dict[str, Any], inst_id: str
    ) -> Optional[dict[str, Any]]:
        result = await pm.vending.locate_nearby(
            wallet_mode=str_field(body, "wallet_mode", default="personal"),
        )
        if result.get("ok") and isinstance(result.get("coords"), dict):
            async with instance_mgr.get_instance_lock(inst_id):
                if instance_mgr.get_instance(inst_id) is not pm:
                    return None
                instance_mgr.update_vending_coords(inst_id, result["coords"])
        return result

    @gtnh_post(allow_empty=True)
    async def handle_vending_open(pm: GtnhClient, body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.vending.open_session(wallet_mode=str_field(body, "wallet_mode", default="personal"))

    @gtnh_post(allow_empty=True)
    async def handle_vending_close(pm: GtnhClient, _body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.vending.close_session()

    @gtnh_post(allow_empty=True)
    async def handle_vending_deposit(pm: GtnhClient, body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        raw_slot = body.get("slot")
        slot = None if raw_slot is None else int_field(body, "slot")
        return await pm.vending.deposit_held_coins(
            wallet_mode=str_field(body, "wallet_mode", default="personal"),
            slot=slot,
        )

    @gtnh_post(allow_empty=True)
    async def handle_vending_collect(pm: GtnhClient, _body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.vending.collect_output_items()

    @gtnh_post(allow_empty=True)
    async def handle_vending_drop(pm: GtnhClient, _body: dict[str, Any], _inst_id: str) -> dict[str, Any]:
        return await pm.vending.drop_output_items()

    @gtnh_post()
    async def handle_vending_buy(pm: GtnhClient, body: dict[str, Any], inst_id: str) -> dict[str, Any]:
        trade_group_id = str_field(body, "trade_group_id")
        order = int_field(body, "order")
        count = int_field(body, "count", default=1)
        res = await pm.vending.buy_trade(
            trade_group_id,
            order,
            wallet_mode=str_field(body, "wallet_mode", default="personal"),
            count=count,
            auto_collect=bool_field(body, "auto_collect", True),
            keep_session_open=bool_field(body, "keep_session_open", False),
            drop_output=bool_field(body, "drop_output", False),
        )
        ctx.audit(
            "vending.buy",
            instance=inst_id,
            ok=bool(res.get("ok")),
            summary=f"Vending buy {trade_group_id} #{order} x{count}",
            detail={"trade_group_id": trade_group_id, "order": order, "count": count},
        )
        return res

    async def handle_vending_auto_buy_get(request: web.Request) -> web.Response:
        _, pm, error = ctx.get_gtnh_client(request, allow_afk=True)
        if error is not None:
            return error
        assert pm is not None
        return web.json_response({"ok": True, **pm.vending.get_auto_buy_status()})

    @gtnh_post(allow_afk=True, rate_limit=False)
    async def handle_vending_auto_buy_save(
        pm: GtnhClient, body: dict[str, Any], inst_id: str
    ) -> Optional[dict[str, Any]]:
        updates = _vending_auto_buy_updates(body)
        async with instance_mgr.get_instance_lock(inst_id):
            if instance_mgr.get_instance(inst_id) is not pm:
                return None
            merged = {**pm.vending.auto_buy_config, **updates}
            if instance_mgr.update_vending_auto_buy_config(inst_id, merged) is None:
                return None
            return {"ok": True, **pm.vending.get_auto_buy_status()}

    @gtnh_post(allow_empty=True)
    async def handle_vending_auto_buy_run(
        pm: GtnhClient, _body: dict[str, Any], _inst_id: str
    ) -> dict[str, Any]:
        return await pm.vending.run_auto_buy_now()

    async def handle_ftb_stats(request: web.Request) -> web.Response:
        _, pm, error = ctx.get_gtnh_client(request, allow_afk=True)
        if error is not None:
            return error
        assert pm is not None
        try:
            refresh = parse_query_bool(request.query.get("refresh"), False)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        su = pm.server_utilities
        if refresh or (su.stats_synced_at is None and pm.in_game_status == "online"):
            res = await su.refresh_stats(timeout=5.0)
            return web.json_response(res)
        return web.json_response({"ok": True, **su.get_stats_snapshot()})

    async def handle_ftb_leaderboards(request: web.Request) -> web.Response:
        _, pm, error = ctx.get_gtnh_client(request, allow_afk=True)
        if error is not None:
            return error
        assert pm is not None
        try:
            refresh = parse_query_bool(request.query.get("refresh"), False)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        res = await pm.server_utilities.fetch_leaderboard_list(force=refresh, timeout=6.0)
        return web.json_response(res)

    async def handle_ftb_leaderboard(request: web.Request) -> web.Response:
        _, pm, error = ctx.get_gtnh_client(request, allow_afk=True)
        if error is not None:
            return error
        assert pm is not None
        lb_id = (request.query.get("id") or "").strip()
        if not lb_id or not is_valid_resource_location(lb_id):
            return web.json_response({"ok": False, "error": "Valid leaderboard id query parameter is required"}, status=400)
        try:
            refresh = parse_query_bool(request.query.get("refresh"), False)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        res = await pm.server_utilities.fetch_leaderboard(lb_id, force=refresh, timeout=6.0)
        principal = ctx.auth_principal(request)
        managed_players: list[str] = []
        for meta_id, meta in instance_mgr.instances_meta.items():
            if principal is not None and not principal.can_access_instance(meta_id):
                continue
            inst_pm = instance_mgr.get_instance(meta_id)
            pname = (getattr(inst_pm, "player", "") or meta.get("player") or "").strip()
            if pname and pname not in managed_players:
                managed_players.append(pname)
        res["managed_players"] = managed_players
        return web.json_response(res)

    async def handle_ftb_team(request: web.Request) -> web.Response:
        _, pm, error = ctx.get_gtnh_client(request, allow_afk=True)
        if error is not None:
            return error
        assert pm is not None
        try:
            include_members = parse_query_bool(request.query.get("members"), True)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        res = await pm.server_utilities.fetch_team(include_members=include_members, timeout=6.0)
        return web.json_response(res)

    async def handle_ftb_claims(request: web.Request) -> web.Response:
        _, pm, error = ctx.get_gtnh_client(request, allow_afk=True)
        if error is not None:
            return error
        assert pm is not None
        raw_sx = request.query.get("start_x")
        raw_sz = request.query.get("start_z")
        start_x: Optional[int] = None
        start_z: Optional[int] = None
        try:
            if raw_sx is not None and raw_sx != "":
                start_x = int(raw_sx)
                if not -2_000_000 <= start_x <= 2_000_000:
                    raise ValueError("start_x out of bounds")
            if raw_sz is not None and raw_sz != "":
                start_z = int(raw_sz)
                if not -2_000_000 <= start_z <= 2_000_000:
                    raise ValueError("start_z out of bounds")
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        res = await pm.server_utilities.fetch_claimed_chunks(
            start_x=start_x, start_z=start_z, timeout=6.0,
        )
        return web.json_response(res)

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
    app.router.add_get("/api/instances/{id}/ftb/stats", handle_ftb_stats)
    app.router.add_get("/api/instances/{id}/ftb/leaderboards", handle_ftb_leaderboards)
    app.router.add_get("/api/instances/{id}/ftb/leaderboard", handle_ftb_leaderboard)
    app.router.add_get("/api/instances/{id}/ftb/team", handle_ftb_team)
    app.router.add_get("/api/instances/{id}/ftb/claims", handle_ftb_claims)
