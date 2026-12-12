"""End-to-end aiohttp web API & WebSocket tests for GTNH Interactive Mode routes."""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import tarfile
import tempfile
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.nbt import (
    NbtByte,
    NbtCompound,
    NbtInt,
    NbtList,
    NbtLong,
    NbtString,
    TAG_Compound,
    write_uuid_pair,
)
from mcc_web.gtnh.protocol import ItemStack
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import create_app
from scripts.build_gtnh_catalog import build_catalog


def _seed_catalog(base_dir: Path) -> tuple[Path, Path]:
    gtnh_dir = base_dir / "gtnh_data"
    gtnh_dir.mkdir(parents=True, exist_ok=True)
    items_gz = base_dir / "items.jsonl.gz"
    zh_gz = base_dir / "zh_CN.jsonl.gz"
    tar_path = gtnh_dir / "icons.tar"
    db_path = gtnh_dir / "gtnh_catalog.db"

    with gzip.open(items_gz, "wt", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "key": "minecraft:diamond@0",
                    "registry": "minecraft:diamond",
                    "meta": 0,
                    "modId": "minecraft",
                    "stackLimit": 64,
                    "durability": 0,
                    "iconKey": "i_diamond",
                }
            )
            + "\n"
        )
    with gzip.open(zh_gz, "wt", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "item", "key": "minecraft:diamond@0", "name": "钻石", "tooltip": ["钻石"]}) + "\n")

    png = b"\x89PNG\r\n\x1a\nDIAMOND_ICON"
    with tarfile.open(tar_path, "w:") as tf:
        info = tarfile.TarInfo("i_diamond.png")
        info.size = len(png)
        tf.addfile(info, io.BytesIO(png))

    build_catalog(items_gz, db_path, zh_locale_path=zh_gz, icons_tar_path=tar_path)
    return db_path, tar_path


class TestGtnhWebApi(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.db_path, self.tar_path = _seed_catalog(base)

        ini_path = base / "MinecraftClient.ini"
        ini_path.write_text("[ChatBot.AutoRelog]\nEnabled = false\n[ChatBot.AntiAFK]\nEnabled = false\n", encoding="utf-8")
        self.config_mgr = ConfigManager(str(base / "web_config.json"), str(ini_path))
        self.token = self.config_mgr.create_token()
        self.proc_mgr = GtnhClient(server_host="127.0.0.1", cwd=str(base), mode="afk", auto_restart=False)
        self.instance_mgr = MultiInstanceManager(
            base_dir=str(base),
            default_proc_mgr=self.proc_mgr,
            catalog_db_path=str(self.db_path),
            icons_tar_path=str(self.tar_path),
            cfg_manager=self.config_mgr,
        )
        return create_app(self.config_mgr, self.proc_mgr, self.instance_mgr)

    def tearDown(self):
        self.instance_mgr.close()
        super().tearDown()
        self.tmp.cleanup()

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}"}

    async def test_catalog_stats_and_icon_route(self):
        resp = await self.client.get("/api/catalog/stats", headers=self._headers())
        self.assertEqual(resp.status, 200)
        stats = await resp.json()
        self.assertTrue(stats["available"])
        self.assertTrue(stats["icons_available"])
        self.assertEqual(stats["item_count"], 1)

        icon_resp = await self.client.get("/api/catalog/icon/i_diamond", headers=self._headers())
        self.assertEqual(icon_resp.status, 200)
        self.assertEqual(icon_resp.content_type, "image/png")
        self.assertEqual(await icon_resp.read(), b"\x89PNG\r\n\x1a\nDIAMOND_ICON")

        miss = await self.client.get("/api/catalog/icon/nonexistent", headers=self._headers())
        self.assertEqual(miss.status, 404)

    async def test_quests_include_chapter_layout_and_quest_details(self):
        info = self.instance_mgr.create_instance(
            instance_id="quest_bot", name="Quest Bot", mode="gtnh_interactive", account_type="offline",
        )
        quests = self.instance_mgr.get_instance(info.id).quests
        quest_id, chapter_id = uuid.UUID(int=1), uuid.UUID(int=2)
        icon = NbtCompound(id=NbtString("minecraft:diamond"))
        layout = NbtCompound(x=NbtInt(-32), y=NbtInt(96), sizeX=NbtInt(32), sizeY=NbtInt(16))
        write_uuid_pair(layout, "questID", quest_id)
        chapter = NbtCompound(config=NbtCompound(
            properties=NbtCompound(betterquesting=NbtCompound(icon=icon)),
            quests=NbtList(TAG_Compound, [layout]),
        ))
        write_uuid_pair(chapter, "questLineID", chapter_id)
        quests._sync_chapters(NbtCompound(data=NbtList(TAG_Compound, [chapter])))

        quest = NbtCompound(config=NbtCompound(
            properties=NbtCompound(betterquesting=NbtCompound(icon=icon, isMain=NbtByte(1))),
        ))
        write_uuid_pair(quest, "questID", quest_id)
        quests._sync_quests(NbtCompound(data=NbtList(TAG_Compound, [quest])))

        resp = await self.client.get(
            f"/api/instances/{info.id}/quests?chapter={chapter_id}", headers=self._headers()
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        [chapter_data] = data["chapters"]
        self.assertEqual(chapter_data["id"], str(chapter_id))
        self.assertEqual(chapter_data["entries"], [
            {"quest_id": str(quest_id), "x": -32, "y": 96, "size_x": 32, "size_y": 16},
        ])
        [quest_data] = data["quests"]
        self.assertEqual(quest_data["id"], str(quest_id))
        self.assertEqual(quest_data["icon"]["registry"], "minecraft:diamond")
        self.assertEqual(quest_data["icon"]["icon_key"], "i_diamond")
        self.assertEqual(chapter_data["icon"], quest_data["icon"])
        self.assertIs(quest_data["is_main"], True)
        self.assertIs(quest_data["unlocked"], True)

    async def test_quest_page_returns_offset_limit_and_total_matches(self):
        await self.proc_mgr.set_mode("gtnh_interactive")
        entries = []
        for i, name in enumerate(("Find Ore", "Get Fuel", "Crush Ore", "Wash Ore", "Smelt Ore"), start=1):
            entry = NbtCompound(config=NbtCompound(properties=NbtCompound(name=NbtString(name))))
            write_uuid_pair(entry, "questID", uuid.UUID(int=i))
            entries.append(entry)
        self.proc_mgr.quests._sync_quests(NbtCompound(data=NbtList(TAG_Compound, entries)))
        path = "/api/instances/default/quests"
        resp = await self.client.get(f"{path}?search=Ore&offset=1&limit=2", headers=self._headers())
        self.assertEqual(resp.status, 200)
        page = await resp.json()
        self.assertEqual((page["total_quests"], page["matched_quests"], page["offset"], page["limit"]), (5, 4, 1, 2))
        self.assertEqual([quest["name"] for quest in page["quests"]], ["Crush Ore", "Wash Ore"])

        for query, offset, limit, size in (
            ("", 0, None, 5), ("?offset=1", 1, None, 4), ("?limit=500", 0, 500, 5), ("?offset=99&limit=1", 99, 1, 0),
        ):
            with self.subTest(query=query):
                resp = await self.client.get(path + query, headers=self._headers())
                self.assertEqual(resp.status, 200)
                data = await resp.json()
                self.assertEqual((data["matched_quests"], data["offset"], data["limit"]), (5, offset, limit))
                self.assertEqual(len(data["quests"]), size)

    async def test_quests_reject_invalid_pagination_parameters(self):
        await self.proc_mgr.set_mode("gtnh_interactive")
        for query in (
            "offset=-1", "offset=1.5", "offset=", "offset=1_0",
            "limit=-1", "limit=0", "limit=501", "limit=abc", "limit=3.0", "limit=",
        ):
            with self.subTest(query=query):
                async with self.client.get(f"/api/instances/default/quests?{query}", headers=self._headers()) as resp:
                    self.assertEqual(resp.status, 400)
                    self.assertIn(query.split("=")[0], (await resp.json())["error"])

    async def test_quest_claim_routes_forward_drop_after_claim(self):
        await self.proc_mgr.set_mode("gtnh_interactive")
        quest_id, chapter_id = str(uuid.UUID(int=1)), str(uuid.UUID(int=2))
        cases = (
            ("claim", "claim_quest", {"quest_id": quest_id}, (quest_id,), {"force_choice": False, "preset": None}),
            ("claim-all", "claim_all", {"chapter_id": chapter_id}, (), {
                "chapter_id": chapter_id, "force_choice": True, "preset": None, "preset_only": False,
            }),
        )
        for route, method, body, args, kwargs in cases:
            with self.subTest(route=route), patch.object(self.proc_mgr.quests, method) as claim:
                result = {"ok": True, "claimed_ids": [quest_id], "dropped_items": 4}
                claim.return_value = result
                path = f"/api/instances/default/quests/{route}"
                invalid = await self.client.post(
                    path, headers=self._headers(), json={**body, "drop_after_claim": "true"}
                )
                self.assertEqual(invalid.status, 400)
                self.assertIn("drop_after_claim", (await invalid.json())["error"])
                claim.assert_not_awaited()

                success = await self.client.post(
                    path, headers=self._headers(), json={**body, "drop_after_claim": True}
                )
                self.assertEqual(success.status, 200)
                self.assertEqual(await success.json(), result)
                claim.assert_awaited_once_with(*args, force=False, drop_after_claim=True, **kwargs)

    async def test_vending_buy_and_direct_drop(self):
        await self.proc_mgr.set_mode("gtnh_interactive")
        vending = self.proc_mgr.vending
        result = {"ok": True, "dropped_slots": 2, "dropped_items": 5}
        vending.buy_trade = AsyncMock(return_value={**result, "acknowledged": 1})
        vending.drop_output_items = AsyncMock(return_value=result)
        group_id = str(uuid.UUID(int=1))
        buy_path = "/api/instances/default/vending/buy"
        body = {"trade_group_id": group_id, "order": 0}

        invalid = await self.client.post(
            buy_path, headers=self._headers(), json={**body, "drop_output": 1}
        )
        self.assertEqual(invalid.status, 400)
        self.assertIn("drop_output", (await invalid.json())["error"])
        vending.buy_trade.assert_not_awaited()

        buy = await self.client.post(
            buy_path, headers=self._headers(), json={**body, "drop_output": True}
        )
        self.assertEqual(buy.status, 200)
        self.assertEqual(await buy.json(), {**result, "acknowledged": 1})
        vending.buy_trade.assert_awaited_once_with(
            group_id, 0, wallet_mode="personal", count=1,
            auto_collect=True, keep_session_open=False, drop_output=True,
        )

        drop = await self.client.post("/api/instances/default/vending/drop", headers=self._headers())
        self.assertEqual(drop.status, 200)
        self.assertEqual(await drop.json(), result)
        vending.drop_output_items.assert_awaited_once_with()

    async def test_vending_auto_buy_status_access(self):
        path = "/api/instances/default/vending/auto-buy"
        self.assertEqual((await self.client.get(path)).status, 401)
        self.assertEqual((await self.client.post(path, json={"enabled": True})).status, 401)
        missing = await self.client.get(
            "/api/instances/missing/vending/auto-buy", headers=self._headers()
        )
        self.assertEqual(missing.status, 404)

        with patch.object(self.instance_mgr, "get_instance", return_value=object()):
            unsupported = await self.client.get(path, headers=self._headers())
        self.assertEqual(unsupported.status, 400)
        self.assertEqual((await unsupported.json())["code"], "unsupported_engine")

        for mode in ("afk", "gtnh_interactive"):
            with self.subTest(mode=mode):
                await self.proc_mgr.set_mode(mode)
                resp = await self.client.get(path, headers=self._headers())
                self.assertEqual(resp.status, 200)
                self.assertEqual(await resp.json(), {
                    "ok": True, **self.proc_mgr.vending.get_auto_buy_status(),
                })

    async def test_vending_auto_buy_partial_updates_require_pin_and_same_origin(self):
        info = await self.instance_mgr.create_instance_async(
            instance_id="auto_buy_bot", name="Auto Buy", account_type="offline", pin="4321",
        )
        path = f"/api/instances/{info.id}/vending/auto-buy"
        target = {
            "trade_group_id": str(uuid.UUID(int=1)),
            "order": 0,
            "enabled": True,
            "max_per_cycle": 64,
            "label": "Diamonds",
        }
        expected = {
            "enabled": False,
            "drop_output": True,
            "wallet_mode": "team",
            "poll_interval_seconds": 60,
            "min_coin_reserve": 20,
            "targets": [target],
        }
        saved = await self.client.post(path, headers=self._headers(), json={**expected, "pin": "4321"})
        self.assertEqual(saved.status, 200)
        self.assertEqual((await saved.json())["config"], expected)

        no_pin = await self.client.post(path, headers=self._headers(), json={"enabled": True})
        self.assertEqual(no_pin.status, 403)
        self.assertTrue((await no_pin.json())["pin_required"])
        cross_origin = await self.client.post(
            path, cookies={"mcc_token": self.token}, headers={"Origin": "https://evil.example"},
            json={"enabled": True, "pin": "4321"},
        )
        self.assertEqual(cross_origin.status, 403)
        self.assertEqual(self.instance_mgr.get_vending_auto_buy_config(info.id), expected)

        headers = {**self._headers(), "X-Instance-Pin": "4321"}
        toggled = await self.client.post(path, headers=headers, json={"enabled": True})
        expected["enabled"] = True
        self.assertEqual(toggled.status, 200)
        self.assertEqual((await toggled.json())["config"], expected)

        new_target = {"trade_group_id": str(uuid.UUID(int=2)), "order": 1}
        updated = await self.client.post(path, headers=headers, json={"targets": [new_target]})
        expected["targets"] = [{**new_target, "enabled": True, "max_per_cycle": 0, "label": ""}]
        self.assertEqual(updated.status, 200)
        self.assertEqual((await updated.json())["config"], expected)
        self.assertEqual(self.instance_mgr.get_vending_auto_buy_config(info.id), expected)

        current = await self.client.get(path, headers=self._headers())
        self.assertEqual(current.status, 200)
        status = await current.json()
        self.assertIs(status["ok"], True)
        self.assertEqual(status["config"], expected)
        self.assertIs(status["active"], False)  # Settings may be saved while in AFK mode.

    async def test_vending_auto_buy_rejects_invalid_settings(self):
        path = "/api/instances/default/vending/auto-buy"
        initial = self.proc_mgr.vending.get_auto_buy_status()["config"]
        target = {"trade_group_id": str(uuid.UUID(int=1)), "order": 0}
        invalid_updates = {
            "enabled": ("true",),
            "drop_output": (1,),
            "wallet_mode": (1, "shared"),
            "poll_interval_seconds": (True, 60.0, 59, 3601),
            "min_coin_reserve": ("1", -1),
            "targets": (
                {},
                [None],
                [{"order": 0}],
                [{"trade_group_id": target["trade_group_id"]}],
                [{**target, "trade_group_id": "not-a-uuid"}],
                [{**target, "order": True}],
                [{**target, "order": -1}],
                [{**target, "enabled": "false"}],
                [{**target, "max_per_cycle": "1"}],
                [{**target, "max_per_cycle": -1}],
                [{**target, "max_per_cycle": 65}],
                [{**target, "label": 1}],
            ),
        }
        for field, values in invalid_updates.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    resp = await self.client.post(
                        path, headers=self._headers(), json={"enabled": True, field: value}
                    )
                    self.assertEqual(resp.status, 400)
        self.assertFalse((Path(self.tmp.name) / "vending_auto_buy.json").exists())
        self.assertEqual(self.proc_mgr.vending.auto_buy_config, initial)

    async def test_vending_auto_buy_save_rejects_instance_replaced_while_waiting_for_lock(self):
        info = self.instance_mgr.create_instance(instance_id="replace_bot", name="Original", account_type="offline")
        inst_id = info.id
        original = self.instance_mgr.get_instance(inst_id)
        path = f"/api/instances/{inst_id}/vending/auto-buy"
        lock = self.instance_mgr.get_instance_lock(inst_id)
        waiting = asyncio.Event()
        get_lock = self.instance_mgr.get_instance_lock

        def observe_lock(target):
            if target == inst_id and lock.locked():
                waiting.set()
            return get_lock(target)

        with (
            patch.object(self.instance_mgr, "get_instance_lock", side_effect=observe_lock),
            patch.dict(self.instance_mgr.proc_managers),
        ):
            async with lock:
                request = asyncio.create_task(self.client.post(
                    path, headers=self._headers(), json={"enabled": True}
                ))
                await asyncio.wait_for(waiting.wait(), 3)
                self.assertFalse(request.done())
                self.instance_mgr.proc_managers[inst_id] = self.proc_mgr
            resp = await asyncio.wait_for(request, 3)
        self.assertEqual(resp.status, 404)
        self.assertFalse(original.vending.auto_buy_config["enabled"])
        self.assertFalse(self.proc_mgr.vending.auto_buy_config["enabled"])
        self.assertFalse((Path(self.tmp.name) / "instances" / inst_id / "vending_auto_buy.json").exists())

    async def test_vending_auto_buy_run_action_response(self):
        path = "/api/instances/default/vending/auto-buy/run"
        success = {"ok": True, "bought": 3, "dropped_items": 6}
        failure = {"ok": False, "error": "Configure at least one enabled auto-buy target"}
        run = AsyncMock(side_effect=[success, failure])
        self.proc_mgr.vending.run_auto_buy_now = run

        afk = await self.client.post(path, headers=self._headers())
        self.assertEqual(afk.status, 409)
        self.assertEqual((await afk.json())["code"], "mode_afk")
        run.assert_not_awaited()

        await self.proc_mgr.set_mode("gtnh_interactive")
        for status, result in ((200, success), (400, failure)):
            with self.subTest(status=status):
                resp = await self.client.post(path, headers=self._headers())
                self.assertEqual(resp.status, status)
                self.assertEqual(await resp.json(), result)
        self.assertEqual(run.await_count, 2)
        run.assert_awaited_with()

    async def test_create_gtnh_instance_pin_guard_and_endpoints(self):
        # Default instance starts in AFK mode -> rejects GTNH endpoints with 409 mode_afk
        afk_inv = await self.client.get("/api/instances/default/inventory", headers=self._headers())
        self.assertEqual(afk_inv.status, 409)
        self.assertEqual((await afk_inv.json()).get("code"), "mode_afk")

        # Hot-switch default instance to GTNH interactive mode -> now inventory endpoint returns 200
        mode_resp = await self.client.post(
            "/api/instances/default/mode",
            headers=self._headers(),
            json={"mode": "gtnh_interactive"},
        )
        self.assertEqual(mode_resp.status, 200)
        mode_data = await mode_resp.json()
        self.assertTrue(mode_data["ok"])
        self.assertEqual(mode_data["mode"], "gtnh_interactive")
        ok_inv = await self.client.get("/api/instances/default/inventory", headers=self._headers())
        self.assertEqual(ok_inv.status, 200)

        # Verify AFK endpoints on default instance
        afk_get = await self.client.get("/api/instances/default/afk", headers=self._headers())
        self.assertEqual(afk_get.status, 200)
        afk_save = await self.client.post(
            "/api/instances/default/afk",
            headers=self._headers(),
            json={"anti_afk": {"enabled": True, "delay": 45.0, "command": "/tps"}},
        )
        self.assertEqual(afk_save.status, 200)
        self.assertEqual((await afk_save.json())["settings"]["anti_afk"]["command"], "/tps")

        # Switch back to AFK mode
        back_resp = await self.client.post(
            "/api/instances/default/mode",
            headers=self._headers(),
            json={"mode": "afk"},
        )
        self.assertEqual(back_resp.status, 200)
        self.assertEqual((await back_resp.json())["mode"], "afk")

        # Create PIN-locked GTNH interactive instance with vending coords
        create_resp = await self.client.post(
            "/api/instances",
            headers=self._headers(),
            json={
                "id": "gtnh_bot1",
                "name": "GTNH交互号",
                "server_host": "127.0.0.1",
                "server_port": 25565,
                "account_type": "offline",
                "login": "GtnhBot",
                "pin": "4321",
                "engine": "gtnh_interactive",
                "vending_coords": {"dim": 0, "x": 12, "y": 64, "z": -34},
            },
        )
        self.assertEqual(create_resp.status, 201)
        created = await create_resp.json()
        self.assertEqual(created["engine"], "gtnh_interactive")
        self.assertEqual(created["vending_coords"], {"dim": 0, "x": 12, "y": 64, "z": -34})

        pm = self.instance_mgr.get_instance("gtnh_bot1")
        self.assertIsInstance(pm, GtnhClient)

        # Seed inventory, quest, and vending state + mock network writes
        pm.in_game_status = "online"
        pm.player_uuid = "11111111222233334444555566667777"
        pm.inventory.item_registry[264] = "minecraft:diamond"
        for idx in range(9, 44):
            pm.inventory.player_slots[idx] = ItemStack(264, 1, 0)
        pm.send_packet = AsyncMock()
        pm.send_custom_payload = AsyncMock()
        pm.select_hotbar = AsyncMock(return_value={"ok": True, "held_slot": 2})
        pm.use_held_item = AsyncMock(return_value={"ok": True})

        # Seed 1 claimable quest requiring 2 slots (only 1 free -> triggers 409!)
        q_uuid = uuid.UUID("11111111-0000-0000-0000-000000000001")
        q_entry = NbtCompound(
            config=NbtCompound(
                properties=NbtCompound(betterquesting=NbtCompound(name=NbtString("钻石任务"), desc=NbtString("领取钻石"))),
                tasks=NbtList(TAG_Compound, []),
                rewards=NbtList(
                    TAG_Compound,
                    [
                        NbtCompound(
                            index=NbtInt(0),
                            rewardID=NbtString("bq_standard:item"),
                            rewards=NbtList(
                                TAG_Compound,
                                [
                                    NbtCompound(id=NbtString("minecraft:diamond"), Count=NbtInt(64), Damage=NbtInt(0)),
                                    NbtCompound(id=NbtString("minecraft:diamond"), Count=NbtInt(64), Damage=NbtInt(0)),
                                ],
                            ),
                        )
                    ],
                ),
            ),
            progress=NbtCompound(
                completed=NbtList(
                    TAG_Compound,
                    [NbtCompound(uuid=NbtString(pm.player_uuid), claimed=NbtByte(0), timestamp=NbtLong(1))],
                )
            ),
        )
        write_uuid_pair(q_entry, "questID", q_uuid)
        pm.quests._sync_quests(NbtCompound(merge=NbtByte(0), resetCompletion=NbtByte(0), data=NbtList(TAG_Compound, [q_entry])))
        pm.quests.synced = True

        # GET inventory returns Chinese name + icon flag from catalog
        inv_resp = await self.client.get("/api/instances/gtnh_bot1/inventory", headers=self._headers())
        self.assertEqual(inv_resp.status, 200)
        inv = await inv_resp.json()
        self.assertEqual(inv["free_slots"], 1)
        self.assertEqual(inv["main"][0]["name"], "钻石")
        self.assertTrue(inv["main"][0]["has_icon"])

        # Mutating inventory without PIN -> 403 pin_required
        no_pin = await self.client.post(
            "/api/instances/gtnh_bot1/inventory/hotbar",
            headers=self._headers(),
            json={"slot": 2},
        )
        self.assertEqual(no_pin.status, 403)
        self.assertTrue((await no_pin.json()).get("pin_required"))

        # Bool slot rejected with 400
        bool_slot = await self.client.post(
            "/api/instances/gtnh_bot1/inventory/hotbar",
            headers=self._headers(),
            json={"slot": True, "pin": "4321"},
        )
        self.assertEqual(bool_slot.status, 400)

        # Valid PIN succeeds
        ok_hotbar = await self.client.post(
            "/api/instances/gtnh_bot1/inventory/hotbar",
            headers=self._headers(),
            json={"slot": 2, "pin": "4321"},
        )
        self.assertEqual(ok_hotbar.status, 200)

        # Quests GET & 409 anti-overflow check & force override
        q_resp = await self.client.get("/api/instances/gtnh_bot1/quests?only_claimable=1", headers=self._headers())
        self.assertEqual(q_resp.status, 200)
        q_data = await q_resp.json()
        self.assertEqual(q_data["claimable_count"], 1)

        q_claim_409 = await self.client.post(
            "/api/instances/gtnh_bot1/quests/claim",
            headers=self._headers(),
            json={"quest_id": str(q_uuid), "pin": "4321"},
        )
        self.assertEqual(q_claim_409.status, 409)
        self.assertEqual((await q_claim_409.json()).get("code"), "inventory_full")

        q_claim_force = await self.client.post(
            "/api/instances/gtnh_bot1/quests/claim",
            headers=self._headers(),
            json={"quest_id": str(q_uuid), "force": True, "pin": "4321"},
        )
        self.assertEqual(q_claim_force.status, 200)

        # Vending coords update requires PIN and persists
        v_no_pin = await self.client.post(
            "/api/instances/gtnh_bot1/vending/coords",
            headers=self._headers(),
            json={"dim": 0, "x": 1, "y": 2, "z": 3},
        )
        self.assertEqual(v_no_pin.status, 403)

        v_coords = await self.client.post(
            "/api/instances/gtnh_bot1/vending/coords",
            headers=self._headers(),
            json={"dim": -1, "x": 50, "y": 70, "z": -80, "pin": "4321"},
        )
        self.assertEqual(v_coords.status, 200)
        self.assertEqual((await v_coords.json())["coords"], {"dim": -1, "x": 50, "y": 70, "z": -80})
        self.assertEqual(pm.vending.coords, {"dim": -1, "x": 50, "y": 70, "z": -80})

        # WebSocket initial push for GTNH instance includes inventory, quests, vending!
        ws = await self.client.ws_connect("/ws?instance=gtnh_bot1", headers=self._headers())
        try:
            seen_types = set()
            for _ in range(8):
                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                seen_types.add(msg["type"])
                if {"status", "inventory", "quests", "vending"}.issubset(seen_types):
                    break
            self.assertTrue({"status", "inventory", "quests", "vending"}.issubset(seen_types))
        finally:
            await ws.close()

        # Audit regression: case-insensitive duplicate ID rejected with 409
        dup = await self.client.post(
            "/api/instances",
            headers=self._headers(),
            json={
                "id": "GTNH_BOT1",
                "name": "Duplicate",
                "server_host": "127.0.0.1",
                "server_port": 25565,
                "account_type": "offline",
                "login": "DupBot",
                "engine": "gtnh_interactive",
            },
        )
        self.assertEqual(dup.status, 409)

        # Audit regression: string "false" must NOT coerce to True on boolean flags
        bad_bool = await self.client.post(
            "/api/instances/gtnh_bot1/quests/claim",
            headers=self._headers(),
            json={"quest_id": str(q_uuid), "force": "false", "pin": "4321"},
        )
        self.assertEqual(bad_bool.status, 400)

        # Audit regression: chapter_id: null in claim-all is accepted cleanly
        null_ch = await self.client.post(
            "/api/instances/gtnh_bot1/quests/claim-all",
            headers=self._headers(),
            json={"chapter_id": None, "force": True, "pin": "4321"},
        )
        self.assertEqual(null_ch.status, 200)

        # Audit regression: cross-origin Cookie-auth POST rejected with 403
        cross_origin = await self.client.post(
            "/api/instances/gtnh_bot1/inventory/use",
            cookies={"mcc_token": self.token},
            headers={"Origin": "https://evil.example"},
            json={"pin": "4321"},
        )
        self.assertEqual(cross_origin.status, 403)

        # Audit regression: cross-origin Cookie-auth WS rejected with 403
        ws_resp = await self.client.get(
            "/ws?instance=gtnh_bot1",
            cookies={"mcc_token": self.token},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(ws_resp.status, 403)
