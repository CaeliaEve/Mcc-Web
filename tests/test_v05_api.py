"""End-to-end API, WebSocket, Shutdown, Audit, Backup, and Telegram Remote Control tests for v0.5.0."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.audit import AuditLog
from mcc_web.backup import BACKUP_FORMAT, BACKUP_VERSION
from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.instances import MultiInstanceManager
from mcc_web.notifications import NotificationManager
from mcc_web.server import AUDIT_LOG_KEY, CHOICE_PRESETS_KEY, INSTANCE_MGR_KEY, create_app


class _FakeResponse:
    def __init__(self, status: int = 200):
        self.status = status


class _FakeHttpSession:
    def __init__(self, status: int = 200):
        self.status = status
        self.calls: list[dict] = []
        self.closed = False

    @asynccontextmanager
    async def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        yield _FakeResponse(self.status)

    async def close(self):
        self.closed = True


class TestV05WebIntegration(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.config_mgr = ConfigManager(str(self.base / "web_config.json"))
        self.config_mgr.set_password("TestConsolePass123!")
        self.token = self.config_mgr.create_token()
        self.proc_mgr = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login="MainBot",
            cwd=str(self.base),
            mode="gtnh_interactive",
            auto_restart=False,
            query_mod_list=False,
        )
        self.instance_mgr = MultiInstanceManager(
            base_dir=str(self.base),
            default_proc_mgr=self.proc_mgr,
            cfg_manager=self.config_mgr,
        )
        self.http = _FakeHttpSession(status=204)
        self.notify_mgr = NotificationManager(
            self.base / "notifications.json",
            http_session_factory=lambda: self.http,
        )
        self.audit_log = AuditLog(self.base / "audit_log.jsonl")
        return create_app(
            self.config_mgr,
            self.proc_mgr,
            self.instance_mgr,
            notify_mgr=self.notify_mgr,
            audit_log=self.audit_log,
        )

    def tearDown(self):
        self.instance_mgr.close()
        super().tearDown()
        self.tmp.cleanup()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    # ------------------------------------------------------------------
    # 1. Graceful Shutdown: Concurrent & Bounded
    # ------------------------------------------------------------------
    async def test_shutdown_stops_instances_concurrently_with_bounded_timeouts(self):
        for idx in range(4):
            inst_id = f"slow_{idx}"
            self.instance_mgr.create_instance(instance_id=inst_id, name=f"Slow {idx}", account_type="offline")
            pm = self.instance_mgr.get_instance(inst_id)

            async def _slow_stop():
                await asyncio.sleep(0.25)
                return True

            pm.stop = AsyncMock(side_effect=_slow_stop)

        t0 = time.monotonic()
        await self.client.close()
        elapsed = time.monotonic() - t0
        # Sequential stop of 4 * 0.25s would take >= 1.0s; concurrent gather completes in ~0.25-0.6s.
        self.assertLess(elapsed, 0.85)
        for idx in range(4):
            self.instance_mgr.get_instance(f"slow_{idx}").stop.assert_awaited_once()

    async def test_shutdown_does_not_hang_on_stalled_instance_or_notify_close(self):
        async def _never_returns():
            await asyncio.sleep(90.0)

        self.proc_mgr.stop = AsyncMock(side_effect=_never_returns)
        self.notify_mgr.close = AsyncMock(side_effect=_never_returns)

        real_wait_for = asyncio.wait_for

        async def _fast_wait_for(coro, timeout):
            return await real_wait_for(coro, timeout=min(timeout, 0.15))

        t0 = time.monotonic()
        with patch("mcc_web.server.asyncio.wait_for", side_effect=_fast_wait_for):
            await self.client.close()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0)

    # ------------------------------------------------------------------
    # 2. Survival Telemetry, Respawn, Low-HP Guard & Notify Bridging
    # ------------------------------------------------------------------
    async def test_telemetry_endpoint_respawn_pin_and_ws_notify_bridging(self):
        # Create a PIN-protected AFK instance via HTTP API so server binds WS & notification subscribers.
        create_resp = await self.client.post(
            "/api/instances",
            headers=self._headers(),
            json={
                "id": "pin_bot",
                "name": "Pin Bot",
                "server_host": "127.0.0.1",
                "server_port": 25565,
                "account_type": "offline",
                "login": "PinBot",
                "mode": "afk",
                "pin": "2468",
            },
        )
        self.assertEqual(create_resp.status, 201)
        pin_pm = self.instance_mgr.get_instance("pin_bot")
        pin_pm.in_game_status = "online"
        pin_pm._in_play = True
        pin_pm._health = 0.0
        pin_pm._food = 14
        pin_pm._xp_level = 27
        pin_pm._online_players = {"MainBot": 42, "Steve": 85}
        pin_pm.respawn = AsyncMock(return_value={"ok": True, "respawned": True})

        # Unauthenticated telemetry rejected
        async with self.client.get("/api/instances/pin_bot/telemetry") as resp:
            self.assertEqual(resp.status, 401)

        # Authenticated telemetry returns full snapshot
        async with self.client.get("/api/instances/pin_bot/telemetry", headers=self._headers()) as resp:
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertEqual(data["health"], 0.0)
            self.assertTrue(data["is_dead"])
            self.assertEqual(data["food"], 14)
            self.assertEqual(data["xp_level"], 27)
            self.assertEqual(data["online_players"], {"MainBot": 42, "Steve": 85})
            self.assertEqual(data["online_count"], 2)

        # Respawn without PIN -> 403
        async with self.client.post("/api/instances/pin_bot/respawn", headers=self._headers(), json={}) as resp:
            self.assertEqual(resp.status, 403)
            pin_pm.respawn.assert_not_awaited()

        # Cross-origin cookie respawn -> 403
        async with self.client.post(
            "/api/instances/pin_bot/respawn",
            cookies={"mcc_token": self.token},
            headers={"Origin": "https://evil.example"},
            json={"pin": "2468"},
        ) as resp:
            self.assertEqual(resp.status, 403)

        # Respawn with valid PIN -> 200 + audit entry
        async with self.client.post(
            "/api/instances/pin_bot/respawn",
            headers=self._headers(),
            json={"pin": "2468"},
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(await resp.json(), {"ok": True, "respawned": True})
            pin_pm.respawn.assert_awaited_once()

        # Verify low_health_guard config save & validation
        bad_guard = await self.client.post(
            "/api/instances/default/afk",
            headers=self._headers(),
            json={"low_health_guard": {"action": "explode"}},
        )
        self.assertEqual(bad_guard.status, 400)

        good_guard = await self.client.post(
            "/api/instances/default/afk",
            headers=self._headers(),
            json={
                "low_health_guard": {
                    "enabled": True,
                    "threshold_hp": 7.5,
                    "action": "alert",
                    "auto_respawn": True,
                    "low_tps_threshold": 15.0,
                }
            },
        )
        self.assertEqual(good_guard.status, 200)
        saved_guard = (await good_guard.json())["settings"]["low_health_guard"]
        self.assertEqual(saved_guard["enabled"], True)
        self.assertEqual(saved_guard["threshold_hp"], 7.5)
        self.assertEqual(saved_guard["action"], "alert")
        self.assertEqual(saved_guard["auto_respawn"], True)
        self.assertEqual(saved_guard["low_tps_threshold"], 15.0)

        # Verify WS receives initial telemetry + live telemetry, while low_health/player_died/low_tps go ONLY to notify_mgr!
        webhook = "https://discord.com/api/webhooks/111222333/TelemetryHook_ABC"
        self.notify_mgr.create_channel({
            "name": "Survival Alerts",
            "type": "discord",
            "webhook_url": webhook,
            "events": ["low_health", "player_died", "low_tps"],
            "cooldown_seconds": 0,
        })

        async with self.client.ws_connect("/ws?instance=pin_bot", headers=self._headers()) as ws:
            initial_types = set()
            for _ in range(4):
                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                initial_types.add(msg["type"])
                if {"status", "afk", "telemetry"}.issubset(initial_types):
                    break
            self.assertTrue({"status", "afk", "telemetry"}.issubset(initial_types))

            # Emit internal survival notify events — MUST bridge to notify_mgr and MUST NOT appear on WS.
            pin_pm.emit_event("low_health", {"health": 4.0, "max_health": 20.0, "threshold_hp": 6.0, "action": "disconnect"})
            pin_pm.emit_event("player_died", {"health": 0.0, "auto_respawn": True, "reason": "lava"})
            pin_pm.emit_event("low_tps", {"estimated_tps": 11.2, "low_tps_threshold": 15.0})

            await asyncio.wait_for(self.notify_mgr._queue.join(), timeout=2.0)
            self.assertEqual(len(self.http.calls), 3)

            # Emit live telemetry event — MUST be the very next WS message (no internal notify noise leaked).
            pin_pm.emit_event("telemetry", {"health": 18.0, "food": 20, "is_dead": False})
            live_msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(live_msg["type"], "telemetry")
            self.assertEqual(live_msg["data"]["health"], 18.0)

    # ------------------------------------------------------------------
    # 3. Generic Container API, PIN, VendingMachine 409 Conflict & WS
    # ------------------------------------------------------------------
    async def test_generic_container_routes_vending_conflict_and_ws(self):
        create_resp = await self.client.post(
            "/api/instances",
            headers=self._headers(),
            json={
                "id": "chest_bot",
                "name": "Chest Bot",
                "server_host": "127.0.0.1",
                "server_port": 25565,
                "account_type": "offline",
                "login": "ChestBot",
                "mode": "gtnh_interactive",
                "pin": "9876",
            },
        )
        self.assertEqual(create_resp.status, 201)
        pm = self.instance_mgr.get_instance("chest_bot")
        pm.open_container = AsyncMock(return_value={
            "ok": True,
            "open": True,
            "window_id": 7,
            "window_type": 0,
            "title": "Iron Chest",
            "slot_count": 27,
            "container_slots": [],
            "player_slots": [],
            "cursor": None,
            "coords": {"dim": 0, "x": 10, "y": 64, "z": -20, "direction": 1},
        })
        pm.click_container_slot = AsyncMock(return_value={
            "ok": True,
            "window_id": 7,
            "slot": 3,
            "action_number": 1,
            "accepted": True,
            "container": {"open": True, "window_id": 7},
        })
        pm.close_container = AsyncMock(return_value={"ok": True, "open": False, "window_id": None})

        # GET /container
        async with self.client.get("/api/instances/chest_bot/container", headers=self._headers()) as resp:
            self.assertEqual(resp.status, 200)
            self.assertFalse((await resp.json())["open"])

        # POST /container/open without PIN -> 403
        async with self.client.post(
            "/api/instances/chest_bot/container/open",
            headers=self._headers(),
            json={"x": 10, "y": 64, "z": -20},
        ) as resp:
            self.assertEqual(resp.status, 403)

        # When VendingMachine session is open -> HTTP 409!
        pm.vending.session_open = True
        async with self.client.post(
            "/api/instances/chest_bot/container/open",
            headers=self._headers(),
            json={"x": 10, "y": 64, "z": -20, "pin": "9876"},
        ) as resp:
            self.assertEqual(resp.status, 409)
            self.assertEqual((await resp.json())["code"], "vending_session_open")
            pm.open_container.assert_not_awaited()

        async with self.client.post(
            "/api/instances/chest_bot/container/click",
            headers=self._headers(),
            json={"slot": 3, "pin": "9876"},
        ) as resp:
            self.assertEqual(resp.status, 409)
            self.assertEqual((await resp.json())["code"], "vending_session_open")

        pm.vending.session_open = False

        # Open, Shift-Click, and Close with valid PIN -> 200
        async with self.client.post(
            "/api/instances/chest_bot/container/open",
            headers=self._headers(),
            json={"x": 10, "y": 64, "z": -20, "direction": 1, "pin": "9876"},
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual((await resp.json())["title"], "Iron Chest")
            pm.open_container.assert_awaited_once_with(10, 64, -20, direction=1, timeout=4.0)

        async with self.client.post(
            "/api/instances/chest_bot/container/click",
            headers=self._headers(),
            json={"slot": 3, "button": 0, "mode": 1, "pin": "9876"},
        ) as resp:
            self.assertEqual(resp.status, 200)
            pm.click_container_slot.assert_awaited_once_with(3, button=0, mode=1, timeout=3.0)

        async with self.client.post(
            "/api/instances/chest_bot/container/close",
            headers=self._headers(),
            json={"pin": "9876"},
        ) as resp:
            self.assertEqual(resp.status, 200)
            pm.close_container.assert_awaited_once()

        # Verify container WS event broadcast
        async with self.client.ws_connect("/ws?instance=chest_bot", headers=self._headers()) as ws:
            seen = set()
            for _ in range(8):
                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                seen.add(msg["type"])
                if {"status", "afk", "telemetry", "inventory", "quests", "vending"}.issubset(seen):
                    break
            pm.emit_event("container", {"open": True, "window_id": 7, "title": "Iron Chest"})
            ev = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev["type"], "container")
            self.assertEqual(ev["data"]["title"], "Iron Chest")

        # Verify container actions audited without leaking PIN
        audit_entries = self.app[AUDIT_LOG_KEY].list_entries(limit=20, action="container")
        actions = {entry["action"] for entry in audit_entries}
        self.assertTrue({"container.open", "container.click", "container.close"}.issubset(actions))
        self.assertNotIn("9876", json.dumps(audit_entries))

    # ------------------------------------------------------------------
    # 4. Backup Export / Import + Clean Manager Reload + Audit Log
    # ------------------------------------------------------------------
    async def test_backup_export_import_reloads_managers_and_audits(self):
        # Auth & CSRF enforcement
        async with self.client.post("/api/backup/export", json={}) as resp:
            self.assertEqual(resp.status, 401)
        async with self.client.post(
            "/api/backup/export",
            cookies={"mcc_token": self.token},
            headers={"Origin": "https://evil.example"},
            json={},
        ) as resp:
            self.assertEqual(resp.status, 403)

        # Seed a choice preset, notification channel, and extra instance
        preset = self.app[CHOICE_PRESETS_KEY].create_preset({
            "name": "Starter Preset",
            "unmatched_policy": "skip",
            "rules": [],
            "entries": {},
        })
        self.notify_mgr.create_channel({
            "name": "TG Ops",
            "type": "telegram",
            "bot_token": "12345678:AABBCCDDEEFFGGHHIIJJKKLLMMNNOO",
            "chat_id": "99887766",
            "remote_control": True,
            "allowed_chat_ids": ["99887766"],
            "events": ["low_health", "player_died", "low_tps"],
        })
        self.instance_mgr.create_instance(
            instance_id="backup_bot",
            name="Backup Bot",
            server_host="mc.example.com",
            server_port=25565,
            account_type="yggdrasil",
            login="user@example.com",
            password="UltraSecretPassword123",
            auth_server_url="https://auth.example.com/api/yggdrasil",
            mode="afk",
        )

        # Export with include_secrets=True and short passphrase -> 400
        async with self.client.post(
            "/api/backup/export",
            headers=self._headers(),
            json={"include_secrets": True, "passphrase": "short"},
        ) as resp:
            self.assertEqual(resp.status, 400)

        # Export with encrypted secrets -> 200, zero plaintext secrets
        async with self.client.post(
            "/api/backup/export",
            headers=self._headers(),
            json={"include_secrets": True, "passphrase": "StrongPassphrase!2026"},
        ) as resp:
            self.assertEqual(resp.status, 200)
            bundle = await resp.json()
            self.assertEqual(bundle["format"], BACKUP_FORMAT)
            self.assertEqual(bundle["version"], BACKUP_VERSION)
            dumped = json.dumps(bundle)
            self.assertNotIn("UltraSecretPassword123", dumped)
            self.assertNotIn("AABBCCDDEEFFGGHHIIJJKKLLMMNNOO", dumped)

        # Delete the extra instance, preset, and channel locally to prove import restores & reloads them in memory!
        await self.instance_mgr.delete_instance_async("backup_bot")
        self.app[CHOICE_PRESETS_KEY].delete_preset(preset["id"])
        for ch in list(self.notify_mgr.list_channels()):
            self.notify_mgr.delete_channel(ch["id"])
        self.assertIsNone(self.instance_mgr.get_instance("backup_bot"))
        self.assertEqual(self.app[CHOICE_PRESETS_KEY].list_presets(), [])
        self.assertEqual(self.notify_mgr.list_channels(), [])

        # Import with wrong passphrase -> 400
        async with self.client.post(
            "/api/backup/import",
            headers=self._headers(),
            json={"bundle": bundle, "passphrase": "WrongPassphrase999", "merge": True},
        ) as resp:
            self.assertEqual(resp.status, 400)

        # Import with valid passphrase -> 200 & reloads everything in-memory without touching web auth!
        async with self.client.post(
            "/api/backup/import",
            headers=self._headers(),
            json={"bundle": bundle, "passphrase": "StrongPassphrase!2026", "merge": True},
        ) as resp:
            self.assertEqual(resp.status, 200)
            res = await resp.json()
            self.assertTrue(res["ok"])
            self.assertTrue(res["secrets_decrypted"])
            self.assertIn("backup_bot", res["restored"]["instances"])

        # Verify managers reloaded cleanly & console password/token untouched
        self.assertTrue(self.config_mgr.verify_password("TestConsolePass123!"))
        self.assertIsNotNone(self.app[INSTANCE_MGR_KEY].get_instance("backup_bot"))
        self.assertEqual(len(self.app[CHOICE_PRESETS_KEY].list_presets()), 1)
        self.assertEqual(len(self.notify_mgr.list_channels()), 1)

        # Verify GET /api/audit returns backup entries and scrubs secrets
        async with self.client.get("/api/audit?action=backup&limit=10", headers=self._headers()) as resp:
            self.assertEqual(resp.status, 200)
            entries = (await resp.json())["entries"]
            self.assertGreaterEqual(len(entries), 2)
            self.assertTrue(all(e["action"].startswith("backup") for e in entries))
            self.assertNotIn("StrongPassphrase!2026", json.dumps(entries))

        # Invalid limit rejected
        async with self.client.get("/api/audit?limit=9999", headers=self._headers()) as resp:
            self.assertEqual(resp.status, 400)

    # ------------------------------------------------------------------
    # 5. Telegram Remote Control: CRUD, Safe Commands, PIN Rejection & Audit
    # ------------------------------------------------------------------
    async def test_telegram_remote_control_commands_pin_protection_and_audit(self):
        # Create Telegram channel with remote_control + allowed_chat_ids via API
        async with self.client.post(
            "/api/notifications/channels",
            headers=self._headers(),
            json={
                "name": "Remote Bot",
                "type": "telegram",
                "bot_token": "99988877:ZZZZYYYYXXXXWWWWVVVVUUUUTTTTSSSS",
                "chat_id": "123456789",
                "remote_control": True,
                "allowed_chat_ids": [123456789],
                "events": ["low_health", "player_died", "low_tps"],
                "lang": "en",
            },
        ) as resp:
            self.assertEqual(resp.status, 201)
            ch = (await resp.json())["channel"]
            self.assertTrue(ch["remote_control"])
            self.assertEqual(ch["allowed_chat_ids"], ["123456789"])

        # Prepare one unlocked GTNH instance and one PIN-locked instance
        self.instance_mgr.create_instance(
            instance_id="open_bot",
            name="Open Bot",
            account_type="offline",
            mode="gtnh_interactive",
        )
        self.instance_mgr.create_instance(
            instance_id="locked_bot",
            name="Locked Bot",
            account_type="offline",
            mode="gtnh_interactive",
            pin="1357",
        )
        open_pm = self.instance_mgr.get_instance("open_bot")
        open_pm.start = AsyncMock(return_value=True)
        open_pm.stop = AsyncMock(return_value=True)
        open_pm.quests.claim_all = AsyncMock(return_value={"ok": True, "claimed_ids": [str(uuid.uuid4())]})

        locked_pm = self.instance_mgr.get_instance("locked_bot")
        locked_pm.start = AsyncMock(return_value=True)
        locked_pm.stop = AsyncMock(return_value=True)
        locked_pm.quests.claim_all = AsyncMock(return_value={"ok": True, "claimed_ids": []})

        handler = self.notify_mgr._command_handler
        self.assertIsNotNone(handler)
        ctx = {
            "channel_id": ch["id"],
            "channel_name": "Remote Bot",
            "chat_id": "123456789",
            "thread_id": None,
            "lang": "en",
            "from_user": "@ops",
        }

        # /status works globally and on PIN-locked instance (read-only)
        res_all = await handler("status", None, ctx)
        self.assertTrue(res_all["ok"])
        self.assertIn("open_bot", res_all["message"])
        self.assertIn("locked_bot", res_all["message"])

        res_locked_status = await handler("status", "locked_bot", ctx)
        self.assertTrue(res_locked_status["ok"])

        # Mutating commands on PIN-locked instance MUST be rejected safely!
        for cmd in ("start", "stop", "relog", "claim"):
            res = await handler(cmd, "locked_bot", ctx)
            self.assertFalse(res["ok"], cmd)
            self.assertIn("PIN", res["message"])
        locked_pm.start.assert_not_awaited()
        locked_pm.stop.assert_not_awaited()
        locked_pm.quests.claim_all.assert_not_awaited()

        # /start, /stop, /relog succeed on unlocked instance
        self.assertTrue((await handler("start", "open_bot", ctx))["ok"])
        self.assertTrue((await handler("stop", "open_bot", ctx))["ok"])
        self.assertTrue((await handler("relog", "open_bot", ctx))["ok"])
        self.assertEqual(open_pm.start.await_count, 2)
        self.assertEqual(open_pm.stop.await_count, 2)

        # /claim without bound preset MUST be rejected (preset-only!)
        no_preset_res = await handler("claim", "open_bot", ctx)
        self.assertFalse(no_preset_res["ok"])
        open_pm.quests.claim_all.assert_not_awaited()

        # Bind preset and invoke /claim -> executes with preset_only=True, force=False, force_choice=False!
        preset = self.app[CHOICE_PRESETS_KEY].create_preset({
            "name": "Safe Auto",
            "unmatched_policy": "skip",
            "rules": [],
            "entries": {},
        })
        self.instance_mgr.set_quest_choice_preset_id("open_bot", preset["id"])
        claim_res = await handler("claim", "open_bot", ctx)
        self.assertTrue(claim_res["ok"])
        open_pm.quests.claim_all.assert_awaited_once_with(
            force=False,
            force_choice=False,
            chapter_id=None,
            drop_after_claim=False,
            preset=preset,
            preset_only=True,
        )

        # Arbitrary/unsupported command rejected safely
        bad_cmd = await handler("exec", "open_bot", ctx)
        self.assertFalse(bad_cmd["ok"])

        # Every Telegram command is logged in AuditLog!
        tg_entries = self.app[AUDIT_LOG_KEY].list_entries(limit=50, action="telegram")
        self.assertGreaterEqual(len(tg_entries), 10)
        self.assertTrue(all(e["actor"] == "telegram:123456789" for e in tg_entries))
