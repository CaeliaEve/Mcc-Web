import os
import tempfile
import asyncio
import unittest
from unittest.mock import AsyncMock
from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.server import create_app


class TestDeviceAPI(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ini_path = os.path.join(self.tmp.name, "MinecraftClient.ini")
        with open(self.ini_path, "w", encoding="utf-8") as f:
            f.write("")
        self.web_config_path = os.path.join(self.tmp.name, "web_config.json")
        self.config_mgr = ConfigManager(self.web_config_path, self.ini_path)
        self.proc_mgr = GtnhClient(server_host="127.0.0.1", cwd=self.tmp.name, mode="afk", auto_restart=False)
        self.token = self.config_mgr.create_token()
        return create_app(self.config_mgr, self.proc_mgr)

    def tearDown(self):
        super().tearDown()
        self.tmp.cleanup()

    async def test_device_interact_unauthorized(self):
        # POST /api/device/interact without auth -> 401
        resp = await self.client.post("/api/device/interact", json={"x": 55, "y": 37, "z": -435})
        self.assertEqual(resp.status, 401)

    async def test_device_interact_offline(self):
        # POST /api/device/interact with auth when proc_mgr is offline -> 400 with {"error": "..."} containing "未在线"
        self.proc_mgr.in_game_status = "offline"
        self.proc_mgr.process = None

        resp = await self.client.post(
            "/api/device/interact",
            headers={"Authorization": f"Bearer {self.token}"},
            json={"x": 55, "y": 37, "z": -435}
        )
        self.assertEqual(resp.status, 400)
        data = await resp.json()
        self.assertIn("error", data)
        self.assertIn("未在线", data["error"])

    async def test_device_interact_success(self):
        # proc_mgr online, mock interact_block returning {"status": "success", "container_id": 1, "title": "GTNH Centrifuge"} -> 200 with result
        mock_result = {
            "status": "success",
            "container_id": 1,
            "title": "GTNH Centrifuge",
            "slots": 27,
            "time": "12:00:00"
        }
        interact_called_with = []

        async def mock_interact_block(x, y, z, timeout=4.0):
            interact_called_with.append((x, y, z, timeout))
            return mock_result

        self.proc_mgr.interact_block = mock_interact_block

        resp = await self.client.post(
            "/api/device/interact",
            headers={"Authorization": f"Bearer {self.token}"},
            json={"x": 55, "y": 37, "z": -435, "timeout": 2.5}
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["container_id"], 1)
        self.assertEqual(data["title"], "GTNH Centrifuge")
        self.assertEqual(interact_called_with[0], (55, 37, -435, 2.5))

    async def test_device_interact_coords_fallback(self):
        # When body coords not provided, falls back to config_mgr.get_device_keeper_config() coords (55, 37, -435)
        interact_called_with = []

        async def mock_interact_block(x, y, z, timeout=4.0):
            interact_called_with.append((x, y, z, timeout))
            return {"status": "success", "container_id": 1, "title": "GTNH Centrifuge"}

        self.proc_mgr.interact_block = mock_interact_block

        # 1. No body / empty JSON body
        resp = await self.client.post(
            "/api/device/interact",
            headers={"Authorization": f"Bearer {self.token}"},
            json={}
        )
        self.assertEqual(resp.status, 200)
        self.assertEqual(interact_called_with[-1][:3], (55, 37, -435))

        # 2. Update config coords and test fallback with updated coords
        self.config_mgr.update_device_keeper_config({"target_x": 100, "target_y": 64, "target_z": -200})
        resp2 = await self.client.post(
            "/api/device/interact",
            headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(resp2.status, 200)
        self.assertEqual(interact_called_with[-1][:3], (100, 64, -200))

    async def test_device_config_get_and_post(self):
        # GET /api/device/config returns {"config": {...}, "last_gui_status": ...}
        self.proc_mgr.last_gui_status = {"status": "success", "container_id": 1, "title": "GTNH Centrifuge"}

        # Unauthorized GET
        unauth_resp = await self.client.get("/api/device/config")
        self.assertEqual(unauth_resp.status, 401)

        # Authorized GET
        resp = await self.client.get(
            "/api/device/config",
            headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIn("config", data)
        self.assertEqual(data["config"]["target_x"], 55)
        self.assertEqual(data["config"]["target_y"], 37)
        self.assertEqual(data["config"]["target_z"], -435)
        self.assertEqual(data["last_gui_status"], {"status": "success", "container_id": 1, "title": "GTNH Centrifuge"})

        # Unauthorized POST
        unauth_post = await self.client.post("/api/device/config", json={"enabled": True})
        self.assertEqual(unauth_post.status, 401)

        # Invalid JSON POST
        bad_post = await self.client.post(
            "/api/device/config",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            data="not-a-json"
        )
        self.assertEqual(bad_post.status, 400)

        # Authorized POST
        update_payload = {
            "enabled": True,
            "interval_seconds": 180,
            "auto_close_delay": 2.0,
            "target_x": 56,
            "target_y": 38,
            "target_z": -430
        }
        post_resp = await self.client.post(
            "/api/device/config",
            headers={"Authorization": f"Bearer {self.token}"},
            json=update_payload
        )
        self.assertEqual(post_resp.status, 200)
        post_data = await post_resp.json()
        self.assertTrue(post_data["success"])
        self.assertEqual(post_data["config"]["enabled"], True)
        self.assertEqual(post_data["config"]["interval_seconds"], 180)
        self.assertEqual(post_data["config"]["auto_close_delay"], 2.0)
        self.assertEqual(post_data["config"]["target_x"], 56)

        # Verify proc_mgr.afk block_keeper config is synced
        bk = self.proc_mgr.afk.config["block_keeper"]
        self.assertEqual(bk["enabled"], True)
        self.assertEqual(bk["interval_seconds"], 180)
        self.assertEqual(bk["auto_close_delay"], 2.0)
        self.assertEqual((bk["x"], bk["y"], bk["z"]), (56, 38, -430))

    async def test_invalid_device_coordinates_do_not_run_or_persist(self):
        headers = {"Authorization": f"Bearer {self.token}"}
        legacy = self.config_mgr.get_device_keeper_config().copy()
        self.proc_mgr.interact_block = AsyncMock(return_value={"status": "success"})
        for axis, invalid in (
            ("x", float("nan")), ("y", float("inf")), ("z", float("-inf")),
            ("x", 2**31), ("z", -(2**31) - 1), ("y", -1), ("y", 256),
        ):
            for path, payload in (
                ("/api/device/interact", {axis: invalid}),
                ("/api/device/config", {f"target_{axis}": invalid}),
                ("/api/instances/default/block/interact", {axis: invalid}),
                ("/api/instances/default/afk", {"block_keeper": {axis: invalid}}),
            ):
                with self.subTest(path=path, axis=axis, value=invalid):
                    response = await self.client.post(path, headers=headers, json=payload)
                    self.assertEqual(response.status, 400)
        self.proc_mgr.interact_block.assert_not_called()
        self.assertEqual(self.config_mgr.get_device_keeper_config(), legacy)
        reloaded = ConfigManager(self.web_config_path, self.ini_path)
        self.assertEqual(reloaded.get_device_keeper_config(), legacy)

    async def test_device_ws_broadcast(self):
        # WebSocket receives {"type": "device_gui", "data": ...} directly when proc_mgr._broadcast emits a dict with type "device_gui"
        ws = await self.client.ws_connect(f"/ws?token={self.token}")

        # Initial messages are status + afk
        msg_status = await ws.receive_json()
        self.assertEqual(msg_status["type"], "status")
        msg_afk = await ws.receive_json()
        self.assertEqual(msg_afk["type"], "afk")

        # Standard log broadcast is wrapped in type: "log"
        self.proc_mgr._broadcast({"time": "12:00:00", "text": "normal log message"})
        msg_log = await ws.receive_json()
        self.assertEqual(msg_log["type"], "log")
        self.assertEqual(msg_log["data"]["text"], "normal log message")

        # device_gui broadcast should NOT be wrapped in type "log", but sent directly as type: "device_gui"
        gui_event = {
            "type": "device_gui",
            "data": {
                "status": "success",
                "container_id": 5,
                "title": "GT Machine",
                "slots": 18,
                "time": "12:00:01"
            }
        }
        self.proc_mgr._broadcast(gui_event)

        msg_gui = await ws.receive_json()
        self.assertEqual(msg_gui["type"], "device_gui")
        self.assertEqual(msg_gui["data"]["container_id"], 5)
        self.assertEqual(msg_gui["data"]["title"], "GT Machine")

        await ws.close()


if __name__ == "__main__":
    unittest.main()
