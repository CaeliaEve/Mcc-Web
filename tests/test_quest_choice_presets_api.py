"""HTTP API tests for global Quest Choice Presets and per-instance binding/claiming."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.choice_presets import ChoicePresetManager, EXPORT_FORMAT, EXPORT_VERSION
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.nbt import (
    TAG_Compound,
    NbtByte,
    NbtCompound,
    NbtInt,
    NbtList,
    NbtShort,
    NbtString,
    write_uuid_pair,
)
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import create_app


def _uuid(n: int) -> str:
    return str(UUID(int=n))


def _item(reg: str, count: int = 1, meta: int = 0) -> NbtCompound:
    return NbtCompound(
        id=NbtString(reg),
        Count=NbtByte(count),
        Damage=NbtShort(meta),
    )


def _reward(index: int, *items: NbtCompound, choice: bool = True) -> NbtCompound:
    kind, key = ("choice", "choices") if choice else ("item", "rewards")
    return NbtCompound(
        index=NbtInt(index),
        rewardID=NbtString(f"bq_standard:{kind}"),
        **{key: NbtList(TAG_Compound, list(items))},
    )


def _add_quest(quests, number: int, *rewards: NbtCompound, name: str = "Quest", state: str = "claimable") -> str:
    quest_id = _uuid(number)
    data = NbtCompound(
        config=NbtCompound(
            properties=NbtCompound(name=NbtString(name), desc=NbtString("")),
            rewards=NbtList(TAG_Compound, list(rewards)),
        )
    )
    if state != "incomplete":
        data["progress"] = NbtCompound(
            completed=NbtList(
                TAG_Compound,
                [NbtCompound(uuid=NbtString(quests.client.player_uuid), claimed=NbtByte(state == "claimed"))],
            )
        )
    write_uuid_pair(data, "questID", UUID(quest_id))
    quests._sync_quests(NbtCompound(merge=NbtByte(1), data=NbtList(TAG_Compound, [data])))
    return quest_id


def _add_chapter(quests, number: int, name: str, *quest_ids: str) -> str:
    chapter_id = _uuid(number)
    refs = []
    for qid in quest_ids:
        ref = NbtCompound()
        write_uuid_pair(ref, "questID", UUID(qid))
        refs.append(ref)
    data = NbtCompound(
        config=NbtCompound(
            properties=NbtCompound(name=NbtString(name)),
            quests=NbtList(TAG_Compound, refs),
        )
    )
    write_uuid_pair(data, "questLineID", UUID(chapter_id))
    quests._sync_chapters(NbtCompound(merge=NbtByte(1), data=NbtList(TAG_Compound, [data])))
    return chapter_id


class TestQuestChoicePresetsApi(AioHTTPTestCase):
    async def get_application(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.config = ConfigManager(str(base / "web_config.json"))
        self.token = self.config.create_token()
        self.bot = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login="PresetBot",
            mode="gtnh_interactive",
            auto_restart=False,
            query_mod_list=False,
        )
        self.bot.in_game_status = "online"
        self.bot.player_uuid = "11111111-2222-3333-4444-555555555555"
        self.sent_packets: list[tuple[str, bytes]] = []

        async def _fake_send(channel: str, payload: bytes) -> None:
            self.sent_packets.append((channel, payload))

        self.bot.send_custom_payload = _fake_send  # type: ignore[method-assign]
        self.instances = MultiInstanceManager(
            base_dir=str(base),
            default_proc_mgr=self.bot,
            cfg_manager=self.config,
        )
        self.choice_presets = ChoicePresetManager(base / "quest_choice_presets.json")
        return create_app(
            self.config,
            self.bot,
            self.instances,
            choice_presets=self.choice_presets,
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _seed_quests(self) -> dict[str, str]:
        quests = self.bot.quests
        quests.synced = True
        q_choice_1 = _add_quest(
            quests,
            1,
            _reward(0, _item("minecraft:diamond"), _item("minecraft:emerald")),
            name="Gems Choice",
            state="claimable",
        )
        q_choice_2 = _add_quest(
            quests,
            2,
            _reward(0, _item("minecraft:iron_ingot"), _item("minecraft:gold_ingot")),
            name="Metals Choice",
            state="claimable",
        )
        q_plain = _add_quest(
            quests,
            3,
            _reward(0, _item("minecraft:apple"), choice=False),
            name="Plain Apple",
            state="claimable",
        )
        q_claimed = _add_quest(
            quests,
            4,
            _reward(1, _item("minecraft:coal"), _item("minecraft:redstone")),
            name="Already Claimed Choice",
            state="claimed",
        )
        ch1 = _add_chapter(quests, 10, "Chapter 1", q_choice_1, q_choice_2, q_plain, q_claimed)
        return {
            "q_choice_1": q_choice_1,
            "q_choice_2": q_choice_2,
            "q_plain": q_plain,
            "q_claimed": q_claimed,
            "ch1": ch1,
        }

    async def test_auth_csrf_and_pin_enforcement(self):
        # Unauthenticated requests -> 401
        async with self.client.get("/api/quest-choice-presets") as resp:
            self.assertEqual(resp.status, 401)
        async with self.client.post("/api/quest-choice-presets", json={"name": "P"}) as resp:
            self.assertEqual(resp.status, 401)
        async with self.client.get("/api/instances/default/quests/choice-catalog") as resp:
            self.assertEqual(resp.status, 401)

        # Cross-origin cookie mutation -> 403
        async with self.client.post(
            "/api/quest-choice-presets",
            cookies={"mcc_token": self.token},
            headers={"Origin": "https://evil.example"},
            json={"name": "CrossOrigin"},
        ) as resp:
            self.assertEqual(resp.status, 403)

        # PIN-protected instance requires PIN to bind preset
        await self.instances.create_instance_async(
            instance_id="pinned",
            name="Pinned Alt",
            server_host="127.0.0.1",
            account_type="offline",
            login="PinnedAlt",
            mode="afk",
            pin="1234",
        )
        created = self.choice_presets.create_preset({"name": "Shared"})
        async with self.client.post(
            "/api/instances/pinned/quests/choice-preset",
            headers=self._headers(),
            json={"preset_id": created["id"]},
        ) as resp:
            self.assertEqual(resp.status, 403)
            self.assertTrue((await resp.json()).get("pin_required"))
        async with self.client.post(
            "/api/instances/pinned/quests/choice-preset",
            headers=self._headers(),
            json={"preset_id": created["id"], "pin": "1234"},
        ) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertEqual(body["preset_id"], created["id"])

    async def test_preset_crud_entries_export_import_and_delete_unbinds_instance(self):
        ids = self._seed_quests()

        # List initially empty
        async with self.client.get("/api/quest-choice-presets", headers=self._headers()) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            self.assertEqual((await resp.json())["presets"], [])

        # Create preset
        async with self.client.post(
            "/api/quest-choice-presets",
            headers=self._headers(),
            json={"name": "GTNH Run 1", "unmatched_policy": "skip"},
        ) as resp:
            self.assertEqual(resp.status, 201)
            preset = (await resp.json())["preset"]
            preset_id = preset["id"]
            self.assertEqual(preset["name"], "GTNH Run 1")

        # Update preset
        async with self.client.patch(
            f"/api/quest-choice-presets/{preset_id}",
            headers=self._headers(),
            json={"name": "GTNH Run 1B", "unmatched_policy": "rule", "rules": ["gold"]},
        ) as resp:
            self.assertEqual(resp.status, 200)
            updated = (await resp.json())["preset"]
            self.assertEqual(updated["name"], "GTNH Run 1B")
            self.assertEqual(updated["unmatched_policy"], "rule")
            self.assertEqual(updated["rules"], ["gold"])

        # Put entry with instance_id auto-fills item fingerprint from pm.quests
        async with self.client.put(
            f"/api/quest-choice-presets/{preset_id}/entries",
            headers=self._headers(),
            json={
                "quest_id": ids["q_choice_1"],
                "reward_id": 0,
                "selection": 1,
                "instance_id": "default",
            },
        ) as resp:
            self.assertEqual(resp.status, 200)
            entry = (await resp.json())["preset"]["entries"][f"{ids['q_choice_1']}:0"]
            self.assertEqual(entry["selection"], 1)
            self.assertEqual(entry["registry"], "minecraft:emerald")
            self.assertEqual(entry["quest_name"], "Gems Choice")

        # Export preset
        async with self.client.get(
            f"/api/quest-choice-presets/{preset_id}/export",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 200)
            exported = await resp.json()
            self.assertEqual(exported["format"], EXPORT_FORMAT)
            self.assertEqual(exported["version"], EXPORT_VERSION)
            self.assertIn(f"{ids['q_choice_1']}:0", exported["preset"]["entries"])

        # Import as new preset
        async with self.client.post(
            "/api/quest-choice-presets/import",
            headers=self._headers(),
            json={"data": exported},
        ) as resp:
            self.assertEqual(resp.status, 201)
            imported = (await resp.json())["preset"]
            self.assertNotEqual(imported["id"], preset_id)
            self.assertIn(f"{ids['q_choice_1']}:0", imported["entries"])

        # Delete entry
        async with self.client.delete(
            f"/api/quest-choice-presets/{preset_id}/entries",
            headers=self._headers(),
            json={"quest_id": ids["q_choice_1"], "reward_id": 0},
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual((await resp.json())["preset"]["entries"], {})

        # Bind preset to default instance and verify deleting preset unbinds + broadcasts WS event
        async with self.client.ws_connect("/ws?instance=default", headers=self._headers()) as ws:
            async with self.client.post(
                "/api/instances/default/quests/choice-preset",
                headers=self._headers(),
                json={"preset_id": preset_id},
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual((await resp.json())["preset_id"], preset_id)

            # Delete bound preset -> unbinds default and emits instance_updated
            async with self.client.delete(
                f"/api/quest-choice-presets/{preset_id}",
                headers=self._headers(),
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual((await resp.json())["unbound_instances"], ["default"])

            self.assertIsNone(self.instances.get_quest_choice_preset_id("default"))
            seen_unbind = False
            for _ in range(12):
                msg = await asyncio.wait_for(ws.receive_json(), timeout=2)
                if msg.get("type") == "instance_updated" and msg["data"].get("quest_choice_preset_id") is None:
                    seen_unbind = True
                    break
            self.assertTrue(seen_unbind)

        # Deleting missing preset -> 404
        async with self.client.delete(
            f"/api/quest-choice-presets/{preset_id}",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 404)

    async def test_record_capture_catalog_and_preset_only_claiming(self):
        ids = self._seed_quests()
        preset = self.choice_presets.create_preset({"name": "Auto Alt", "unmatched_policy": "skip"})
        preset_id = preset["id"]

        # Bind preset to default instance
        async with self.client.post(
            "/api/instances/default/quests/choice-preset",
            headers=self._headers(),
            json={"preset_id": preset_id},
        ) as resp:
            self.assertEqual(resp.status, 200)

        # Select choice with record_to_preset=True -> records into bound preset
        async with self.client.post(
            "/api/instances/default/quests/choice",
            headers=self._headers(),
            json={
                "quest_id": ids["q_choice_1"],
                "reward_id": 0,
                "selection": 1,
                "record_to_preset": True,
            },
        ) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertEqual(body["recorded_to_preset"], preset_id)

        # Select another choice manually WITHOUT record_to_preset, then capture
        async with self.client.post(
            "/api/instances/default/quests/choice",
            headers=self._headers(),
            json={"quest_id": ids["q_claimed"], "reward_id": 1, "selection": 1, "record_to_preset": False},
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertNotIn("recorded_to_preset", await resp.json())

        async with self.client.post(
            "/api/instances/default/quests/choice-preset/capture",
            headers=self._headers(),
            json={},
        ) as resp:
            self.assertEqual(resp.status, 200)
            cap = await resp.json()
            self.assertEqual(cap["added"], 1)  # q_claimed newly captured; q_choice_1 already existed

        # Snapshot includes bound preset metadata & preset_status preview
        async with self.client.get("/api/instances/default/quests", headers=self._headers()) as resp:
            self.assertEqual(resp.status, 200)
            snap = await resp.json()
            self.assertEqual(snap["bound_preset_id"], preset_id)
            self.assertEqual(snap["bound_preset_name"], "Auto Alt")
            self.assertEqual(snap["bound_preset_policy"], "skip")
            self.assertEqual(snap["preset_id"], preset_id)
            q1 = next(q for q in snap["quests"] if q["id"] == ids["q_choice_1"])
            self.assertEqual(q1["rewards"][0]["preset_selection"], 1)
            self.assertEqual(q1["rewards"][0]["preset_status"], "exact")

        # Previewing another unbound preset via ?preset_id= keeps bound_preset_id intact
        alt_preset = self.choice_presets.create_preset({"name": "Preview Only", "unmatched_policy": "first"})
        async with self.client.get(
            f"/api/instances/default/quests?preset_id={alt_preset['id']}",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 200)
            preview_snap = await resp.json()
            self.assertEqual(preview_snap["bound_preset_id"], preset_id)
            self.assertEqual(preview_snap["preset_id"], alt_preset["id"])
            self.assertEqual(preview_snap["preset_policy"], "first")
            pq1 = next(q for q in preview_snap["quests"] if q["id"] == ids["q_choice_1"])
            self.assertEqual(pq1["rewards"][0]["preset_selection"], 0)
            self.assertEqual(pq1["rewards"][0]["preset_status"], "first")

        # Unknown ?preset_id= returns 404
        async with self.client.get(
            "/api/instances/default/quests?preset_id=nonexistent",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 404)

        # Choice catalog returns only choice quests (excludes q_plain), supports only_unbound
        async with self.client.get(
            "/api/instances/default/quests/choice-catalog",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 200)
            cat = await resp.json()
            self.assertEqual(cat["total_choice_quests"], 3)
            self.assertEqual(cat["bound_rewards"], 2)
            self.assertEqual(cat["total_choice_rewards"], 3)
            self.assertEqual(cat["conflict_rewards"], 0)
            self.assertNotIn(ids["q_plain"], [q["id"] for q in cat["quests"]])

        async with self.client.get(
            "/api/instances/default/quests/choice-catalog?only_unbound=1",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 200)
            unbound = await resp.json()
            self.assertEqual([q["id"] for q in unbound["quests"]], [ids["q_choice_2"]])

        # Simulate alt account with fresh session (no manual selected_choices)
        self.bot.quests.selected_choices.clear()
        self.sent_packets.clear()

        # claim-all with preset_only=True MUST claim ONLY q_choice_1, leaving q_plain and q_choice_2 untouched!
        async with self.client.post(
            "/api/instances/default/quests/claim-all",
            headers=self._headers(),
            json={"preset_only": True},
        ) as resp:
            self.assertEqual(resp.status, 200)
            res = await resp.json()
            self.assertEqual(res["claimed_ids"], [ids["q_choice_1"]])
            self.assertEqual(res["preset_applied_count"], 1)
            self.assertEqual(res["skipped_unmatched_count"], 1)  # q_choice_2 skipped
            self.assertNotIn(ids["q_plain"], res["claimed_ids"])
            self.assertNotIn(ids["q_choice_2"], res["claimed_ids"])

        # Introduce a fingerprint conflict on q_choice_2 -> single claim returns 409 preset_conflict
        self.choice_presets.set_entry(
            preset_id,
            ids["q_choice_2"],
            0,
            {"selection": 0, "registry": "minecraft:nether_star", "meta": 0, "name_en": "Nether Star"},
        )
        async with self.client.post(
            "/api/instances/default/quests/claim",
            headers=self._headers(),
            json={"quest_id": ids["q_choice_2"]},
        ) as resp:
            self.assertEqual(resp.status, 409)
            err = await resp.json()
            self.assertEqual(err["code"], "preset_conflict")
