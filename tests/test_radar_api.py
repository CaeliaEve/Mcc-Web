import os
import tempfile
import asyncio
import unittest
from unittest.mock import AsyncMock
from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.server import create_app


class TestRadarAPI(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ini_path = os.path.join(self.tmp.name, "MinecraftClient.ini")
        with open(self.ini_path, "w", encoding="utf-8") as f:
            f.write("")
        self.web_config_path = os.path.join(self.tmp.name, "web_config.json")
        self.config_mgr = ConfigManager(self.web_config_path, self.ini_path)
        self.proc_mgr = GtnhClient(
            server_host="127.0.0.1",
            cwd=self.tmp.name,
            mode="afk",
            auto_restart=False,
            cfg_manager=self.config_mgr,
        )
        self.token = self.config_mgr.create_token()
        return create_app(self.config_mgr, self.proc_mgr)

    def tearDown(self):
        super().tearDown()
        self.tmp.cleanup()

    async def test_radar_endpoints_unauthorized(self):
        """All radar endpoints should return 401 when unauthorized."""
        # 1. GET /api/radar/status
        resp_status = await self.client.get("/api/radar/status")
        self.assertEqual(resp_status.status, 401)
        data_status = await resp_status.json()
        self.assertEqual(data_status, {"error": "Unauthorized"})

        # 2. POST /api/radar/interact
        resp_interact = await self.client.post("/api/radar/interact", json={"direction": "front"})
        self.assertEqual(resp_interact.status, 401)
        data_interact = await resp_interact.json()
        self.assertEqual(data_interact, {"error": "Unauthorized"})

        # 3. POST /api/radar/config
        resp_cfg = await self.client.post("/api/radar/config", json={"enabled": True})
        self.assertEqual(resp_cfg.status, 401)
        data_cfg = await resp_cfg.json()
        self.assertEqual(data_cfg, {"error": "Unauthorized"})

    async def test_radar_status_authorized(self):
        """GET /api/radar/status returns correct radar status with 6 cards."""
        # Baseline state (offline, no last_radar_status)
        resp = await self.client.get(
            "/api/radar/status",
            headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()

        self.assertEqual(data["status"], "ok")
        self.assertFalse(data["enabled"])
        self.assertEqual(data["interval_seconds"], 300)
        self.assertEqual(data["selected_target"], "front")
        self.assertEqual(data["anchor"], {"x": 55.5, "y": 37.0, "z": -434.5})
        self.assertFalse(data["bot_online"])
        self.assertEqual(data["last_status"], {})

        cards = data["cards"]
        self.assertEqual(len(cards), 6)
        card_ids = [c["id"] for c in cards]
        self.assertEqual(set(card_ids), {"front", "back", "left", "right", "up", "down"})

        front_card = next(c for c in cards if c["id"] == "front")
        self.assertTrue(front_card["is_selected"])
        self.assertEqual(front_card["name"], "正前方装置")
        self.assertEqual(front_card["face"], 3)
        self.assertEqual(front_card["coords"], [55, 37, -436])

        # Test with online status and existing last_radar_status
        self.proc_mgr.in_game_status = "online"
        mock_last = {
            "status": "success",
            "direction": "front",
            "name": "正前方装置",
            "time": "12:00:00"
        }
        self.proc_mgr.last_radar_status = mock_last

        resp2 = await self.client.get(
            "/api/radar/status",
            headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(resp2.status, 200)
        data2 = await resp2.json()
        self.assertTrue(data2["bot_online"])
        self.assertEqual(data2["last_status"], mock_last)

    async def test_radar_config_post_and_persistence(self):
        """POST /api/radar/config updates configuration and persists to storage."""
        update_payload = {
            "enabled": True,
            "interval_seconds": 60,
            "selected_target": "up",
            "anchor": {"x": 100.5, "y": 64.0, "z": -200.5},
            "directions": {
                "front": {"name": "主反应堆"},
                "up": {"name": "顶部冷凝塔"}
            }
        }

        resp = await self.client.post(
            "/api/radar/config",
            headers={"Authorization": f"Bearer {self.token}"},
            json=update_payload
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "ok")
        config = data["config"]

        self.assertTrue(config["enabled"])
        self.assertEqual(config["interval_seconds"], 60)
        self.assertEqual(config["selected_target"], "up")
        self.assertEqual(config["anchor"]["x"], 100.5)
        self.assertEqual(config["directions"]["front"]["name"], "主反应堆")
        self.assertEqual(config["directions"]["up"]["name"], "顶部冷凝塔")

        # Verify disk persistence via a fresh ConfigManager
        persisted_mgr = ConfigManager(self.web_config_path, self.ini_path)
        persisted_cfg = persisted_mgr.get_radar_config()
        self.assertTrue(persisted_cfg["enabled"])
        self.assertEqual(persisted_cfg["interval_seconds"], 60)
        self.assertEqual(persisted_cfg["selected_target"], "up")
        self.assertEqual(persisted_cfg["anchor"]["x"], 100.5)
        self.assertEqual(persisted_cfg["directions"]["front"]["name"], "主反应堆")

        # Verify cards recalculation based on updated anchor
        persisted_cards = persisted_mgr.get_radar_cards()
        up_card = next(c for c in persisted_cards if c["id"] == "up")
        self.assertTrue(up_card["is_selected"])
        self.assertEqual(up_card["name"], "顶部冷凝塔")
        # floor(100.5)=100, floor(64.0)=64, floor(-200.5)=-201; offset up [0, 1, 0] -> [100, 65, -201]
        self.assertEqual(up_card["coords"], [100, 65, -201])

    async def test_radar_config_ws_broadcast(self):
        """POST /api/radar/config broadcasts {type: 'radar_config', data: updated} via WebSocket."""
        ws = await self.client.ws_connect(f"/ws?token={self.token}")

        # Consume initial status + afk messages
        msg_init = await ws.receive_json()
        self.assertEqual(msg_init["type"], "status")
        msg_afk = await ws.receive_json()
        self.assertEqual(msg_afk["type"], "afk")

        # Trigger radar config update
        update_payload = {"enabled": True, "selected_target": "back"}
        resp = await self.client.post(
            "/api/radar/config",
            headers={"Authorization": f"Bearer {self.token}"},
            json=update_payload
        )
        self.assertEqual(resp.status, 200)

        # Receive broadcast message on WebSocket
        ws_msg = await ws.receive_json()
        self.assertEqual(ws_msg["type"], "radar_config")
        self.assertTrue(ws_msg["data"]["enabled"])
        self.assertEqual(ws_msg["data"]["selected_target"], "back")

        await ws.close()

    async def test_radar_interact_offline(self):
        """POST /api/radar/interact returns status 'error' when bot is offline."""
        self.proc_mgr.in_game_status = "offline"
        self.proc_mgr.process = None

        resp = await self.client.post(
            "/api/radar/interact",
            headers={"Authorization": f"Bearer {self.token}"},
            json={"direction": "front"}
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "error")
        self.assertIn("未在线", data["error"])

    async def test_radar_interact_online_success(self):
        """POST /api/radar/interact invokes interact_radar and returns success result."""
        mock_result = {
            "status": "success",
            "direction": "up",
            "name": "顶部装置",
            "coords": [55, 38, -435],
            "face": 1,
            "time": "12:00:00",
            "message": "已向 [顶部装置] (55, 38, -435) 发送右键交互包"
        }
        self.proc_mgr.interact_radar = AsyncMock(return_value=mock_result)

        resp = await self.client.post(
            "/api/radar/interact",
            headers={"Authorization": f"Bearer {self.token}"},
            json={"direction": "up"}
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data, mock_result)
        self.proc_mgr.interact_radar.assert_awaited_once_with("up")

    async def test_radar_interact_default_direction_fallback(self):
        """POST /api/radar/interact falls back to 'front' when direction is missing or body is empty."""
        mock_result = {
            "status": "success",
            "direction": "front",
            "name": "正前方装置",
            "coords": [55, 37, -436],
            "face": 3,
            "time": "12:00:00",
            "message": "已向 [正前方装置] (55, 37, -436) 发送右键交互包"
        }
        self.proc_mgr.interact_radar = AsyncMock(return_value=mock_result)

        # 1. Empty JSON object
        resp1 = await self.client.post(
            "/api/radar/interact",
            headers={"Authorization": f"Bearer {self.token}"},
            json={}
        )
        self.assertEqual(resp1.status, 200)
        self.proc_mgr.interact_radar.assert_awaited_with("front")

    async def test_radar_rejects_invalid_anchors_and_targets_outside_block_bounds(self):
        headers = {"Authorization": f"Bearer {self.token}"}
        baseline = self.config_mgr.get_radar_config()["anchor"].copy()
        for invalid in (
            {"x": float("nan")}, {"y": float("inf")}, {"z": float("-inf")},
            {"x": 2**31}, {"z": -(2**31) - 1}, {"y": -1}, {"y": 256},
        ):
            with self.subTest(anchor=invalid):
                resp = await self.client.post("/api/radar/config", headers=headers, json={
                    "anchor": invalid, "enabled": True,
                })
                self.assertEqual(resp.status, 400)
        self.assertEqual(self.config_mgr.get_radar_config()["anchor"], baseline)
        self.assertFalse(self.config_mgr.get_radar_config()["enabled"])
        resp = await self.client.post("/api/radar/config", headers=headers, json={
            "anchor": {"y": 255}, "selected_target": "up",
        })
        self.assertEqual(resp.status, 400)
        resp = await self.client.post("/api/radar/config", headers=headers, json={"anchor": {"y": 255}})
        self.assertEqual(resp.status, 200)
        self.proc_mgr.interact_radar = AsyncMock(return_value={"status": "success"})
        resp = await self.client.post("/api/radar/interact", headers=headers, json={"direction": "up"})
        self.assertEqual(resp.status, 400)
        self.proc_mgr.interact_radar.assert_not_called()
        resp = await self.client.post("/api/radar/interact", headers=headers, json={"direction": "front"})
        self.assertEqual(resp.status, 200)
        self.proc_mgr.interact_radar.assert_awaited_once_with("front")


if __name__ == "__main__":
    unittest.main()
