"""HTTP API and event-bridging tests for the Notification Center."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.instances import MultiInstanceManager
from mcc_web.notifications import NotificationManager
from mcc_web.server import create_app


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


class TestNotificationsApi(AioHTTPTestCase):
    async def get_application(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.config = ConfigManager(str(base / "web_config.json"))
        self.token = self.config.create_token()
        self.bot = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login="NotifyBot",
            mode="afk",
            auto_restart=False,
            query_mod_list=False,
        )
        self.instances = MultiInstanceManager(
            base_dir=str(base),
            default_proc_mgr=self.bot,
            cfg_manager=self.config,
        )
        self.http = _FakeHttpSession(status=204)
        self.notify_mgr = NotificationManager(
            base / "notifications.json",
            http_session_factory=lambda: self.http,
        )
        return create_app(self.config, self.bot, self.instances, notify_mgr=self.notify_mgr)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def test_auth_and_csrf_enforced_on_notifications_routes(self):
        async with self.client.get("/api/notifications") as resp:
            self.assertEqual(resp.status, 401)
        async with self.client.post("/api/notifications/channels", json={"name": "x"}) as resp:
            self.assertEqual(resp.status, 401)
        # Cross-origin cookie mutation must be rejected with 403.
        async with self.client.post(
            "/api/notifications/channels",
            cookies={"mcc_token": self.token},
            headers={"Origin": "https://evil.example"},
            json={"name": "x"},
        ) as resp:
            self.assertEqual(resp.status, 403)

    async def test_channel_crud_secret_masking_and_test_delivery(self):
        async with self.client.get("/api/notifications", headers=self._headers()) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            snap = await resp.json()
            self.assertEqual(snap["channels"], [])
            self.assertIn("network", snap)
            self.assertIn("quest_claimable", snap["event_types"])

        webhook = "https://discord.com/api/webhooks/123456789/SuperSecretToken_ABC"
        async with self.client.post(
            "/api/notifications/channels",
            headers=self._headers(),
            json={
                "name": "Ops Discord",
                "type": "discord",
                "webhook_url": webhook,
                "events": ["offline", "ms_auth_code", "quest_claimable"],
                "lang": "en",
            },
        ) as resp:
            self.assertEqual(resp.status, 201)
            created = (await resp.json())["channel"]
            self.assertNotIn("webhook_url", created)
            self.assertTrue(created["has_secret"])
            self.assertEqual(created["masked_target"], "https://discord.com/api/webhooks/123456789/***")
            ch_id = created["id"]

        # PATCH omitting webhook_url preserves stored secret.
        async with self.client.patch(
            f"/api/notifications/channels/{ch_id}",
            headers=self._headers(),
            json={"name": "Ops Discord Updated", "lang": "zh-CN", "webhook_url": ""},
        ) as resp:
            self.assertEqual(resp.status, 200)
            updated = (await resp.json())["channel"]
            self.assertEqual(updated["name"], "Ops Discord Updated")
            self.assertEqual(updated["lang"], "zh-CN")
            self.assertTrue(updated["has_secret"])

        # Test delivery uses fake session and records history.
        async with self.client.post(
            f"/api/notifications/channels/{ch_id}/test",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["status_code"], 204)
            self.assertEqual(len(body["history"]), 1)
            self.assertEqual(self.http.calls[-1]["url"], webhook)

        # Invalid URL returns 400.
        async with self.client.post(
            "/api/notifications/channels",
            headers=self._headers(),
            json={"name": "Bad", "type": "discord", "webhook_url": "https://example.com/hook"},
        ) as resp:
            self.assertEqual(resp.status, 400)

        # Delete channel and verify 404 thereafter.
        async with self.client.delete(
            f"/api/notifications/channels/{ch_id}",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 200)
        async with self.client.delete(
            f"/api/notifications/channels/{ch_id}",
            headers=self._headers(),
        ) as resp:
            self.assertEqual(resp.status, 404)

    async def test_instance_events_bridge_to_notifications_without_ws_noise(self):
        webhook = "https://discord.com/api/webhooks/987654321/BridgeToken_XYZ"
        self.notify_mgr.create_channel({
            "name": "Keyword Watch",
            "type": "discord",
            "webhook_url": webhook,
            "events": ["chat_keyword", "relog_exhausted"],
            "keywords": ["Server restarting"],
            "cooldown_seconds": 0,
        })

        async with self.client.ws_connect("/ws?instance=default", headers=self._headers()) as ws:
            # Drain initial status and afk snapshots.
            first = await asyncio.wait_for(ws.receive_json(), timeout=2)
            self.assertEqual(first["type"], "status")
            second = await asyncio.wait_for(ws.receive_json(), timeout=2)
            self.assertEqual(second["type"], "afk")

            # Emit internal-only chat & relog_exhausted events on the client.
            self.bot.emit_event("chat", {"text": "§c[Notice] Server restarting in 5m", "raw": "§c[Notice] Server restarting in 5m"})
            self.bot.emit_event("relog_exhausted", {"max_retries": 3})

            # Wait for notification delivery queue to drain.
            await asyncio.wait_for(self.notify_mgr._queue.join(), timeout=2)
            self.assertEqual(len(self.http.calls), 2)

            # Confirm internal notify-only events were NOT sent over WebSocket.
            self.bot.emit_event("status", self.bot.get_status())
            next_ws = await asyncio.wait_for(ws.receive_json(), timeout=2)
            self.assertEqual(next_ws["type"], "status")
