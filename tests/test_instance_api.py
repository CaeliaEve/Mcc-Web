import os
import shutil
import tempfile
import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import create_app


SAMPLE_INI = """[Main]
[ChatBot.AutoRelog]
Enabled = false
[ChatBot.AntiAFK]
Enabled = false
"""


class DummyProcManager(GtnhClient):
    """Subclass of GtnhClient for testing without connecting to a real server."""
    def __init__(self, **kwargs):
        target_server = kwargs.pop("target_server", "mc.example.com:25565")
        host, _, port_str = target_server.rpartition(":")
        kwargs.setdefault("server_host", host or target_server)
        kwargs.setdefault("server_port", int(port_str) if port_str.isdigit() else 25565)
        kwargs.setdefault("mode", "afk")
        kwargs.setdefault("auto_restart", False)
        super().__init__(**kwargs)
        self.sent_commands = []
        self._mock_running = False

    def get_status(self):
        status = super().get_status()
        if self._mock_running:
            status["state"] = "running"
            status["in_game"] = "online"
            status["pid"] = 12345
        return status

    async def start(self) -> bool:
        self.desired_online = True
        self._mock_running = True
        self._state = "running"
        self.in_game_status = "online"
        item = self.ring_buffer.append("[Web控制台] 客户端已启动 (Mock)")
        self._broadcast(item)
        return True

    async def stop(self) -> bool:
        self.desired_online = False
        self._mock_running = False
        self._state = "stopped"
        self.in_game_status = "offline"
        item = self.ring_buffer.append("[Web控制台] 客户端已停止 (Mock)")
        self._broadcast(item)
        return True

    async def send_input(self, text: str) -> bool:
        self.sent_commands.append(text)
        item = self.ring_buffer.append(f"> {text}")
        self._broadcast(item)
        return True


class TestInstanceAPI(AioHTTPTestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.ini_path = os.path.join(self.tmp_dir, "MinecraftClient.ini")
        with open(self.ini_path, "w", encoding="utf-8") as f:
            f.write(SAMPLE_INI)
        self.cfg_path = os.path.join(self.tmp_dir, "web_config.json")
        self.config_mgr = ConfigManager(web_config_path=self.cfg_path, ini_path=self.ini_path)

        self.proc_mgr = DummyProcManager(
            cwd=self.tmp_dir,
            target_server="mc.example.com:25565",
            player="Player"
        )
        self.instance_mgr = MultiInstanceManager(
            base_dir=self.tmp_dir,
            mcc_bin=os.path.join(self.tmp_dir, "fake_mcc"),
            default_player="Player",
            default_server="mc.example.com:25565",
            default_proc_mgr=self.proc_mgr
        )
        self.token = self.config_mgr.create_token()
        self.headers = {"Authorization": f"Bearer {self.token}"}
        super().setUp()

    def tearDown(self):
        super().tearDown()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    async def get_application(self):
        return create_app(self.config_mgr, self.proc_mgr, instance_mgr=self.instance_mgr)

    async def test_list_instances(self):
        # Without auth should fail
        resp_unauth = await self.client.get("/api/instances")
        self.assertEqual(resp_unauth.status, 401)

        # With auth should return list with default instance
        resp = await self.client.get("/api/instances", headers=self.headers)
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIsInstance(data, list)
        self.assertTrue(len(data) >= 1)
        default_inst = next((item for item in data if item["id"] == "default"), None)
        self.assertIsNotNone(default_inst)
        self.assertEqual(default_inst["player"], "Player")
        self.assertFalse(default_inst["has_pin"])

    async def test_create_instance_requires_an_explicit_server_host(self):
        with patch.dict(os.environ, {"MCC_DEFAULT_SERVER": "mc2.example.com:25570"}):
            for fields in ({}, {"server_host": ""}, {"server_host": "  "}, {"server_host": ":25565"}):
                with self.subTest(fields=fields):
                    async with self.client.post("/api/instances", headers=self.headers, json={
                        "name": "Missing host", "account_type": "offline", **fields,
                    }) as response:
                        self.assertEqual(response.status, 400)
                        self.assertEqual((await response.json())["error"], "Server host is required")

    async def test_create_yggdrasil_instance_requires_auth_url_without_environment_default(self):
        with patch.dict(os.environ):
            os.environ.pop("MCC_DEFAULT_AUTH_URL", None)
            for fields in ({}, {"auth_server_url": ""}, {"auth_server_url": "  "}):
                with self.subTest(fields=fields):
                    async with self.client.post("/api/instances", headers=self.headers, json={
                        "name": "Missing URL", "server_host": "mc.example.com",
                        "account_type": "yggdrasil", "login": "alex@example.com", "password": "test-password",
                        **fields,
                    }) as response:
                        self.assertEqual(response.status, 400)
                        self.assertEqual((await response.json())["error"], "Yggdrasil auth_server_url is required")
        self.assertNotIn("missing_url", self.instance_mgr.instances_meta)

    async def test_create_yggdrasil_instance_uses_environment_url_and_prefers_explicit_url(self):
        env_url = "https://auth.example.com/api/yggdrasil"
        payload = {"server_host": "mc.example.com", "account_type": "yggdrasil", "login": "alex@example.com"}
        with patch.dict(os.environ, {"MCC_DEFAULT_AUTH_URL": f"  {env_url}  "}):
            for name, fields, expected_url in (
                ("Configured URL", {}, env_url),
                ("Explicit URL", {"auth_server_url": " http://skin.example.com/api/yggdrasil "},
                 "http://skin.example.com/api/yggdrasil"),
            ):
                with self.subTest(name=name):
                    async with self.client.post("/api/instances", headers=self.headers, json={
                        **payload, "name": name, **fields,
                    }) as response:
                        self.assertEqual(response.status, 201)
                        instance_id = (await response.json())["id"]
                    self.assertEqual(self.instance_mgr.get_instance(instance_id).authlib_server, expected_url)
                    self.assertEqual(self.instance_mgr.instances_meta[instance_id]["auth_server_url"], expected_url)

            for url in ("ftp://auth.example.com/api/yggdrasil", "auth.example.com", "https://"):
                with self.subTest(url=url):
                    async with self.client.post("/api/instances", headers=self.headers, json={
                        **payload, "name": "Invalid URL", "auth_server_url": url,
                    }) as response:
                        self.assertEqual(response.status, 400)
                        self.assertIn("http:// or https://", (await response.json())["error"])

    async def test_create_instance_and_pin_protection(self):
        payload = {
            "id": "friend_alex",
            "name": "Alex",
            "server_host": "mc.example.com",
            "server_port": 25565,
            "account_type": "yggdrasil",
            "login": "alex@example.com",
            "password": "mypassword123",
            "pin": "7788",
            "auth_server_url": "https://auth.example.com/api/yggdrasil"
        }
        resp = await self.client.post("/api/instances", json=payload, headers=self.headers)
        self.assertIn(resp.status, (200, 201))
        created = await resp.json()
        self.assertEqual(created["id"], "friend_alex")
        self.assertEqual(created["name"], "Alex")
        self.assertTrue(created["has_pin"])
        self.assertNotIn("password", created)

        # Replace created instance proc_mgr with a DummyProcManager for mock execution
        dummy_alex = DummyProcManager(cwd=self.tmp_dir, target_server="mc.example.com:25565", player="Alex")
        self.instance_mgr.proc_managers["friend_alex"] = dummy_alex

        # Test command without PIN -> 403 Forbidden
        cmd_no_pin = await self.client.post(
            "/api/instances/friend_alex/command",
            json={"command": "/say hello"},
            headers=self.headers
        )
        self.assertEqual(cmd_no_pin.status, 403)
        res_no_pin = await cmd_no_pin.json()
        self.assertTrue(res_no_pin.get("pin_required"))

        # Test command with wrong PIN -> 403 Forbidden
        cmd_wrong_pin = await self.client.post(
            "/api/instances/friend_alex/command",
            json={"command": "/say hello", "pin": "0000"},
            headers=self.headers
        )
        self.assertEqual(cmd_wrong_pin.status, 403)

        # Test command with correct PIN -> 200 OK
        cmd_ok = await self.client.post(
            "/api/instances/friend_alex/command",
            json={"command": "/say hello", "pin": "7788"},
            headers=self.headers
        )
        self.assertEqual(cmd_ok.status, 200)
        self.assertIn("/say hello", dummy_alex.sent_commands)

        for method, suffix, fields in (
            ("POST", "/start", {"json": {"pin": "7788"}}),
            ("POST", "/stop", {"json": {"pin": "7788"}}),
            ("DELETE", "", {}),
        ):
            path = f"/api/instances/friend_alex{suffix}"
            for bad_body, status in (("", 403), ("{}", 403), ('{"pin":"0000"}', 403), ("[]", 400), ("{", 400)):
                with self.subTest(path=path, body=bad_body):
                    rejected = await self.client.request(method, path, headers={
                        **self.headers, "Content-Type": "application/json",
                    }, data=bad_body)
                    self.assertEqual(rejected.status, status)
                    if status == 403:
                        self.assertTrue((await rejected.json())["pin_required"])
                    self.assertIn("friend_alex", self.instance_mgr.instances_meta)
                    self.assertEqual(dummy_alex._mock_running, suffix == "/stop")
            headers = self.headers if fields else {**self.headers, "X-Instance-Pin": "7788"}
            success = await self.client.request(method, path, headers=headers, **fields)
            self.assertEqual(success.status, 200)
            self.assertEqual(dummy_alex._mock_running, suffix == "/start")
        self.assertNotIn("friend_alex", self.instance_mgr.instances_meta)

    async def test_legacy_lifecycle_enforces_default_pin_and_waits_for_lock(self):
        self.instance_mgr.instances_meta["default"]["pin_hash"] = self.instance_mgr._hash_pin("2468")
        lock = self.instance_mgr.get_instance_lock("default")
        contending = asyncio.Event()
        get_lock = self.instance_mgr.get_instance_lock

        def observe_lock(inst_id):
            self.assertEqual(inst_id, "default")
            if lock.locked():
                contending.set()
            return get_lock(inst_id)

        for action in ("start", "stop"):
            path = f"/api/{action}"
            for payload in ({}, {"pin": "0000"}):
                resp = await self.client.post(path, headers=self.headers, json=payload)
                self.assertEqual(resp.status, 403)
                self.assertEqual(self.proc_mgr._mock_running, action == "stop")

            contending.clear()
            with patch.object(self.instance_mgr, "get_instance_lock", side_effect=observe_lock):
                async with lock:
                    pending = asyncio.create_task(self.client.post(
                        path, headers={**self.headers, "X-Instance-Pin": "2468"}
                    ))
                    await asyncio.wait_for(contending.wait(), 3)
                    self.assertFalse(pending.done())
                    self.assertEqual(self.proc_mgr._mock_running, action == "stop")
                response = await asyncio.wait_for(pending, 3)
            self.assertEqual(response.status, 200)
            self.assertEqual(self.proc_mgr._mock_running, action == "start")

    async def test_pin_hashing_and_verification_use_worker_threads(self):
        loop_thread = threading.get_ident()
        hash_pin = self.instance_mgr._hash_pin
        verify_pin = self.instance_mgr.verify_pin
        workers = []

        def record(call):
            def wrapped(*args):
                workers.append(threading.get_ident())
                return call(*args)
            return wrapped

        with (
            patch.object(self.instance_mgr, "_hash_pin", side_effect=record(hash_pin)),
            patch.object(self.instance_mgr, "verify_pin", side_effect=record(verify_pin)),
        ):
            created = await self.client.post("/api/instances", headers=self.headers, json={
                "id": "pin_worker", "name": "PIN worker", "pin": "1122",
                "server_host": "mc.example.com", "account_type": "offline",
            })
            self.assertEqual(created.status, 201)
            deleted = await self.client.delete("/api/instances/pin_worker", headers=self.headers, json={"pin": "1122"})
            self.assertEqual(deleted.status, 200)
        self.assertEqual(len(workers), 2)
        self.assertNotIn(loop_thread, workers)

    async def test_instance_config_routes_isolate_child_settings(self):
        create_resp = await self.client.post(
            "/api/instances", headers=self.headers, json={
                "id": "cfg_bot", "name": "Config bot",
                "server_host": "mc.example.com", "account_type": "offline",
            },
        )
        self.assertEqual(create_resp.status, 201)

        async def get_config(url):
            resp = await self.client.get(url, headers=self.headers)
            self.assertEqual(resp.status, 200, url)
            return await resp.json()

        default_url = "/api/config"
        instance_url = "/api/instances/cfg_bot/config"
        query_url = "/api/config?instance=cfg_bot"
        default_settings = await get_config(default_url)
        initial_settings = await get_config(instance_url)
        self.assertNotEqual(initial_settings, default_settings)
        self.assertEqual(await get_config(query_url), initial_settings)

        default_watchdog = default_settings["watchdog_enabled"]
        updates = {
            instance_url: {
                "auto_relog": {"enabled": False, "delay": 15.0, "retries": 3, "ignore_kick": False},
                "anti_afk": {"enabled": False, "delay": 45.0, "command": "/list"},
                "watchdog_enabled": not default_watchdog,
            },
            query_url: {
                "auto_relog": {"enabled": True, "delay": 25.0, "retries": 5, "ignore_kick": True},
                "anti_afk": {"enabled": True, "delay": 90.0, "command": "/spawn"},
                "watchdog_enabled": not default_watchdog,
            },
        }
        for url, settings in updates.items():
            with self.subTest(url=url):
                # Each POST must change the child watchdog to a value different from the default.
                self.instance_mgr.update_instance_config(
                    "cfg_bot", {"watchdog_enabled": default_watchdog}, self.config_mgr
                )
                resp = await self.client.post(url, json=settings, headers=self.headers)
                self.assertEqual(resp.status, 200)
                saved = await resp.json()
                expected = {**initial_settings, **settings}
                self.assertTrue(saved["success"])
                self.assertEqual(saved["settings"], expected)
                self.assertEqual(await get_config(instance_url), expected)
                self.assertEqual(await get_config(query_url), expected)
                self.assertEqual(await get_config(default_url), default_settings)

    async def test_missing_instance_config_routes_return_404(self):
        for url in ("/api/instances/missing_bot/config", "/api/config?instance=missing_bot"):
            for method in ("GET", "POST"):
                with self.subTest(url=url, method=method):
                    kwargs = {"json": {"watchdog_enabled": False}} if method == "POST" else {}
                    resp = await self.client.request(method, url, headers=self.headers, **kwargs)
                    self.assertEqual(resp.status, 404)

    async def test_default_afk_and_legacy_device_routes_persist_the_same_settings(self):
        result = await self.client.post("/api/instances/default/afk", headers=self.headers, json={
            "watchdog_enabled": False,
            "block_keeper": {"x": 101, "y": 64, "z": -90, "enabled": True},
        })
        self.assertEqual(result.status, 200)
        settings = (await result.json())["settings"]
        self.assertFalse(settings["auto_relog"]["enabled"])

        device = await self.client.get("/api/device/config", headers=self.headers)
        self.assertEqual((await device.json())["config"]["target_x"], 101)
        result = await self.client.post("/api/device/config", headers=self.headers, json={
            "target_z": -300, "interval_seconds": 98,
        })
        self.assertEqual(result.status, 200)
        settings["block_keeper"].update(z=-300, interval_seconds=98)

        for path in ("/api/config", "/api/instances/default/config"):
            response = await self.client.get(path, headers=self.headers)
            self.assertEqual(await response.json(), settings)
        mirror = json.loads((Path(self.tmp_dir) / "afk_config.json").read_text(encoding="utf-8"))
        web_config = json.loads(Path(self.cfg_path).read_text(encoding="utf-8"))
        self.assertEqual(mirror, settings)
        self.assertEqual({**web_config["afk_settings"], "watchdog_enabled": web_config["watchdog_enabled"]}, settings)
        self.assertEqual(web_config["device_keeper"]["target_z"], -300)
        self.assertEqual(self.proc_mgr.afk.get_config()["block_keeper"], settings["block_keeper"])

    async def test_delete_instance(self):
        # Create a bot to delete
        payload = {
            "id": "bot_to_delete",
            "name": "Deletable",
            "server_host": "mc.example.com",
            "server_port": 25565,
            "account_type": "offline",
            "login": "Deletable"
        }
        await self.client.post("/api/instances", json=payload, headers=self.headers)

        # Delete non-existent instance -> 404
        del_404 = await self.client.delete("/api/instances/non_existent", headers=self.headers)
        self.assertEqual(del_404.status, 404)

        # Delete default instance -> 400
        del_default = await self.client.delete("/api/instances/default", headers=self.headers)
        self.assertEqual(del_default.status, 400)

        # Delete created instance -> 200
        del_ok = await self.client.delete("/api/instances/bot_to_delete", headers=self.headers)
        self.assertEqual(del_ok.status, 200)

        # Ensure deleted
        get_res = await self.client.get("/api/instances", headers=self.headers)
        all_insts = await get_res.json()
        self.assertIsNone(next((x for x in all_insts if x["id"] == "bot_to_delete"), None))

    async def test_delete_saved_instance_even_if_no_client_was_built(self):
        instance_id = "metadata_only"
        info = self.instance_mgr.create_instance(instance_id=instance_id, name="Saved bot", account_type="offline")
        self.instance_mgr.proc_managers.pop(info.id)
        response = await self.client.delete(f"/api/instances/{instance_id}", headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertNotIn(instance_id, self.instance_mgr.instances_meta)

    async def test_delete_serializes_with_afk_and_vending_writes_even_when_id_is_reused(self):
        inst_id = "concurrent_bot"
        root = f"/api/instances/{inst_id}"
        self.instance_mgr.create_instance(
            instance_id=inst_id, name="Concurrent", mode="gtnh_interactive", account_type="offline",
        )
        proc = self.instance_mgr.get_instance(inst_id)
        stopping = asyncio.Event()
        release = asyncio.Event()
        coords = {"x": 10, "y": 64, "z": -20, "dim": 0}

        async def stop():
            stopping.set()
            await release.wait()
            return True

        proc.stop = AsyncMock(side_effect=stop)
        proc.vending.locate_nearby = AsyncMock(return_value={"ok": True, "coords": coords})

        lock = self.instance_mgr.get_instance_lock(inst_id)
        waiters = asyncio.Queue()
        get_lock = self.instance_mgr.get_instance_lock

        def observe_lock(target):
            if target == inst_id and lock.locked():
                waiters.put_nowait(target)
            return get_lock(target)

        bodies = {
            "config": {"watchdog_enabled": False},
            "afk": {"block_keeper": {"x": 77}},
            "vending/coords": coords,
            "vending/locate": {},
        }
        with patch.object(self.instance_mgr, "get_instance_lock", side_effect=observe_lock):
            delete = asyncio.create_task(self.client.delete(root, headers=self.headers))
            recreate = None
            updates = []
            try:
                await asyncio.wait_for(stopping.wait(), 3)
                recreate = asyncio.create_task(self.client.post("/api/instances", headers=self.headers, json={
                    "id": inst_id, "name": "Replacement", "mode": "gtnh_interactive",
                    "server_host": "mc.example.com", "account_type": "offline",
                }))
                await asyncio.wait_for(waiters.get(), 3)
                updates = [asyncio.create_task(
                    self.client.post(f"{root}/{path}", headers=self.headers, json=body)
                ) for path, body in bodies.items()]
                for _ in updates:
                    await asyncio.wait_for(waiters.get(), 3)
                self.assertTrue(all(not update.done() for update in updates))
            finally:
                release.set()
                response = await asyncio.wait_for(delete, 3)
                if recreate is not None:
                    replacement = await asyncio.wait_for(recreate, 3)
                results = await asyncio.gather(*updates)
        self.assertEqual(response.status, 200)
        self.assertEqual(replacement.status, 201)
        self.assertEqual([result.status for result in results], [404] * len(bodies))
        self.assertIsNot(self.instance_mgr.get_instance(inst_id), proc)
        self.assertEqual(self.instance_mgr.get_instance_config(inst_id, self.config_mgr)["block_keeper"]["x"], 55)
        self.assertIsNone(self.instance_mgr.get_instance_info(inst_id).vending_coords)

    async def test_delete_instance_waits_and_notifies_websocket(self):
        create_resp = await self.client.post(
            "/api/instances", headers=self.headers, json={
                "id": "del_bot", "name": "Delete bot",
                "server_host": "mc.example.com", "account_type": "offline",
            },
        )
        self.assertEqual(create_resp.status, 201)
        inst_dir = os.path.join(self.tmp_dir, "instances", "del_bot")
        directory_at_stop = []

        async def stop():
            await asyncio.sleep(0.05)
            directory_at_stop.append(os.path.isdir(inst_dir))
            return True

        proc = DummyProcManager(cwd=inst_dir, player="Delete bot")
        proc.stop = AsyncMock(side_effect=stop)
        self.instance_mgr.proc_managers["del_bot"] = proc

        async with self.client.ws_connect(f"/ws?token={self.token}&instance=del_bot") as ws:
            initial = await ws.receive_json(timeout=5)
            self.assertEqual(initial["type"], "status")
            self.assertEqual(initial["instance"], "del_bot")
            self.assertEqual(initial["data"]["player"], "Delete bot")
            self.assertEqual((await ws.receive_json(timeout=5))["type"], "afk")

            resp = await self.client.delete("/api/instances/del_bot", headers=self.headers)
            self.assertEqual(resp.status, 200)
            proc.stop.assert_awaited_once_with()
            self.assertEqual(directory_at_stop, [True])
            self.assertFalse(os.path.exists(inst_dir))
            self.assertEqual(await resp.json(), {"success": True})

            self.assertEqual(await ws.receive_json(timeout=5), {
                "type": "instance_deleted", "instance": "del_bot", "fallback": "default"
            })
            await ws.send_json({"action": "get_status"})
            status = await ws.receive_json(timeout=5)
            self.assertEqual(status["type"], "status")
            self.assertEqual(status["instance"], "default")
            self.assertEqual(status["data"]["player"], self.proc_mgr.player)

    async def test_websocket_instance_routing(self):
        # Create an instance
        payload = {
            "id": "ws_bot",
            "name": "WsBot",
            "server_host": "mc.example.com",
            "server_port": 25565,
            "account_type": "offline",
            "login": "WsBot"
        }
        await self.client.post("/api/instances", json=payload, headers=self.headers)
        dummy_ws_bot = DummyProcManager(cwd=self.tmp_dir, target_server="mc.example.com:25565", player="WsBot")
        dummy_ws_bot.ring_buffer.append("WsBot Log Entry 1")
        self.instance_mgr.proc_managers["ws_bot"] = dummy_ws_bot

        # Connect websocket to ws_bot
        ws = await self.client.ws_connect(f"/ws?token={self.token}&instance=ws_bot")
        
        # Should receive status and log from ws_bot
        msg1 = await ws.receive_json()
        self.assertEqual(msg1.get("type"), "status")
        
        msg2 = await ws.receive_json()
        self.assertEqual(msg2.get("type"), "log")
        data = msg2.get("data")
        text = data.get("text") if isinstance(data, dict) else data
        self.assertIn("WsBot Log Entry 1", text)

        await ws.close()

    async def test_unknown_instance_returns_404_or_websocket_error_without_switching(self):
        self.instance_mgr.create_instance(instance_id="real_bot", name="Real bot", account_type="offline")
        response = await self.client.get("/api/status?instance=real_bot", headers=self.headers)
        self.assertEqual((await response.json())["player"], "Real bot")
        response = await self.client.get("/api/status?instance=missing", headers=self.headers)
        self.assertEqual(response.status, 404)

        async with self.client.ws_connect("/ws?instance=missing", headers=self.headers) as ws:
            close = await ws.receive(timeout=5)
            self.assertEqual((close.type, close.data), (web.WSMsgType.CLOSE, 4404))

        async with self.client.ws_connect("/ws?instance=real_bot", headers=self.headers) as ws:
            self.assertEqual((await ws.receive_json(timeout=5))["instance"], "real_bot")
            self.assertEqual((await ws.receive_json(timeout=5))["type"], "afk")
            for payload in (
                {"action": "get_status", "instance": "missing"},
                {"action": "switch_instance", "target_instance": "missing"},
                {"type": "switch_instance", "instance_id": "missing"},
            ):
                await ws.send_json(payload)
                self.assertEqual(await ws.receive_json(timeout=5), {
                    "type": "error", "instance": "missing", "code": "instance_not_found", "error": "Instance not found",
                })
            await ws.send_json([])
            self.assertEqual((await ws.receive_json(timeout=5))["code"], "invalid_payload")
            await ws.send_json({"action": "get_status"})
            status = await ws.receive_json(timeout=5)
            self.assertEqual((status["type"], status["instance"], status["data"]["player"]), (
                "status", "real_bot", "Real bot",
            ))

    async def test_instance_creation_and_deletion_are_broadcast_to_all_subscriptions(self):
        self.instance_mgr.create_instance(instance_id="viewer", name="Viewer", account_type="offline")
        async with (
            self.client.ws_connect("/ws?instance=default", headers=self.headers) as tab1,
            self.client.ws_connect("/ws?instance=viewer", headers=self.headers) as tab2,
        ):
            for ws in (tab1, tab2):
                for event in ("status", "afk"):
                    self.assertEqual((await ws.receive_json(timeout=5))["type"], event)
            resp = await self.client.post("/api/instances", headers=self.headers, json={
                "id": "new_bot", "name": "New", "server_host": "mc.example.com", "account_type": "offline",
            })
            self.assertEqual(resp.status, 201)
            created = await resp.json()
            resp = await self.client.delete("/api/instances/new_bot", headers=self.headers)
            self.assertEqual(resp.status, 200)
            for ws in (tab1, tab2):
                self.assertEqual(await ws.receive_json(timeout=5), {
                    "type": "instance_created", "instance": "new_bot", "data": created,
                })
                self.assertEqual(await ws.receive_json(timeout=5), {"type": "instance_deleted", "instance": "new_bot"})

    async def test_auth_prompt_broadcasts_before_ws_switches_instance(self):
        async with self.client.ws_connect("/ws?instance=default", headers=self.headers) as ws:
            for event in ("status", "afk"):
                self.assertEqual((await ws.receive_json(timeout=5))["type"], event)
            resp = await self.client.post("/api/instances", headers=self.headers, json={
                "id": "ms_alt", "name": "MS Alt", "server_host": "mc.example.com", "account_type": "microsoft",
            })
            self.assertEqual(resp.status, 201)
            created_msg = await ws.receive_json(timeout=5)
            self.assertEqual(created_msg["type"], "instance_created")

            pm = self.instance_mgr.get_instance("ms_alt")
            assert pm is not None
            pm._on_auth_prompt("https://www.microsoft.com/link", "ABCD1234")
            prompt_msg = await ws.receive_json(timeout=5)
            self.assertEqual(prompt_msg, {
                "type": "auth_prompt",
                "instance": "ms_alt",
                "data": {"type": "microsoft_device_code", "url": "https://www.microsoft.com/link", "code": "ABCD1234"},
            })

    async def test_create_instance_accepts_bracketed_ipv6_with_or_without_port(self):
        for inst_id, literal, host, port, separate_port in (
            ("loopback", "[::1]:25565", "::1", 25565, 12345),
            ("ipv6_bot", "[2001:db8::1]", "2001:db8::1", 25565, 25565),
        ):
            resp = await self.client.post("/api/instances", headers=self.headers, json={
                "id": inst_id, "name": "IPv6 bot", "server_host": literal, "server_port": separate_port,
                "account_type": "offline",
            })
            self.assertEqual(resp.status, 201)
            result = await resp.json()
            self.assertEqual((result["server_host"], result["server_port"], result["target_server"]), (
                host, port, f"[{host}]:{port}",
            ))
            self.assertEqual(self.instance_mgr.get_instance(inst_id).server_host, host)
        for invalid in ("[::1", "[::1]:nan", "[not-an-ip]:25565", "[::1]:65536"):
            resp = await self.client.post("/api/instances", headers=self.headers, json={
                "name": "Invalid host", "server_host": invalid, "account_type": "offline",
            })
            self.assertEqual(resp.status, 400)

    async def test_websocket_pin_errors_and_shared_rate_limit(self):
        instance_id = "ws_pin_bot"
        pin = "7788"
        create_resp = await self.client.post(
            "/api/instances",
            json={"id": instance_id, "name": "PIN bot", "pin": pin,
                  "server_host": "mc.example.com", "account_type": "offline"},
            headers=self.headers,
        )
        self.assertEqual(create_resp.status, 201)
        dummy = DummyProcManager(cwd=self.tmp_dir)
        self.instance_mgr.proc_managers[instance_id] = dummy

        ws = await self.client.ws_connect(f"/ws?token={self.token}&instance={instance_id}")
        self.assertEqual((await ws.receive_json(timeout=5))["type"], "status")
        self.assertEqual((await ws.receive_json(timeout=5))["type"], "afk")
        send = {"action": "send", "command": "/say hello"}
        pin_required = {
            "type": "error",
            "instance": instance_id,
            "code": "pin_required",
            "pin_required": True,
            "error": "PIN required or incorrect",
        }

        await ws.send_json(send)
        self.assertEqual(await ws.receive_json(timeout=5), pin_required)
        self.assertEqual(dummy.sent_commands, [])
        await ws.send_json({**send, "pin": "  "})
        self.assertEqual(await ws.receive_json(timeout=5), pin_required)
        for attempt in range(1, 6):
            with self.subTest(wrong_pin_attempt=attempt):
                await ws.send_json({**send, "pin": "0000"})
                self.assertEqual(await ws.receive_json(timeout=5), pin_required)
                self.assertEqual(dummy.sent_commands, [])

        await ws.send_json({**send, "pin": pin})
        self.assertEqual(await ws.receive_json(timeout=5), {
            "type": "error",
            "instance": instance_id,
            "code": "pin_rate_limited",
            "pin_required": True,
            "error": "PIN 验证错误次数过多，请 1 分钟后再试",
        })
        self.assertEqual(dummy.sent_commands, [])
        await ws.close()

        for payload in ({"command": "/say hello", "pin": pin}, {"command": "/say hello"}):
            resp = await self.client.post(
                f"/api/instances/{instance_id}/command", json=payload, headers=self.headers
            )
            self.assertEqual(resp.status, 429)
        self.assertEqual(dummy.sent_commands, [])

    async def test_instance_security_validation_and_pin_ratelimit(self):
        """Reject path traversal IDs, duplicate IDs, invalid ports, and rate-limit wrong PINs."""
        # Path traversal ID
        bad_id = await self.client.post(
            "/api/instances",
            json={"id": "../../etc", "name": "Bad"},
            headers=self.headers
        )
        self.assertEqual(bad_id.status, 400)

        # Overwrite default rejected
        def_id = await self.client.post(
            "/api/instances",
            json={"id": "default", "name": "FakeDefault"},
            headers=self.headers
        )
        self.assertEqual(def_id.status, 400)

        # Invalid port rejected
        bad_port = await self.client.post(
            "/api/instances",
            json={"id": "port_bot", "name": "PortBot", "server_host": "mc.example.com", "server_port": 70000},
            headers=self.headers
        )
        self.assertEqual(bad_port.status, 400)

        # Create pinned instance & test duplicate 409 + PIN rate limit 429
        create_resp = await self.client.post(
            "/api/instances",
            json={"id": "rate_bot", "name": "RateBot", "server_host": "mc.example.com",
                  "account_type": "offline", "login": "RateBot", "pin": "9988"},
            headers=self.headers
        )
        self.assertEqual(create_resp.status, 201)

        dup_resp = await self.client.post(
            "/api/instances",
            json={"id": "rate_bot", "name": "RateBot", "server_host": "mc.example.com", "account_type": "offline"},
            headers=self.headers
        )
        self.assertEqual(dup_resp.status, 409)

        for _ in range(5):
            r = await self.client.post(
                "/api/instances/rate_bot/command",
                json={"command": "/ping", "pin": "0000"},
                headers=self.headers
            )
            self.assertEqual(r.status, 403)

        r_locked = await self.client.post(
            "/api/instances/rate_bot/command",
            json={"command": "/ping", "pin": "9988"},
            headers=self.headers
        )
        self.assertEqual(r_locked.status, 429)

    async def test_config_save_requires_pin_for_locked_instance(self):
        create_resp = await self.client.post(
            "/api/instances",
            json={"id": "pin_cfg_bot", "name": "PinCfg", "pin": "2468",
                  "server_host": "mc.example.com", "account_type": "offline"},
            headers=self.headers
        )
        self.assertEqual(create_resp.status, 201)

        payload = {
            "anti_afk": {"enabled": True, "delay": 30.0, "command": "/op attacker"}
        }
        r_no_pin = await self.client.post(
            "/api/instances/pin_cfg_bot/config", json=payload, headers=self.headers
        )
        self.assertEqual(r_no_pin.status, 403)
        self.assertTrue((await r_no_pin.json()).get("pin_required"))

        r_wrong_pin = await self.client.post(
            "/api/instances/pin_cfg_bot/config", json={**payload, "pin": "0000"}, headers=self.headers
        )
        self.assertEqual(r_wrong_pin.status, 403)

        r_ok = await self.client.post(
            "/api/instances/pin_cfg_bot/config", json={**payload, "pin": "2468"}, headers=self.headers
        )
        self.assertEqual(r_ok.status, 200)
        self.assertEqual((await r_ok.json())["settings"]["anti_afk"]["command"], "/op attacker")

    async def test_websocket_send_missing_or_deleting_instance_never_falls_back_to_default(self):
        ws = await self.client.ws_connect(f"/ws?token={self.token}&instance=default")
        self.assertEqual((await ws.receive_json(timeout=5))["type"], "status")
        self.assertEqual((await ws.receive_json(timeout=5))["type"], "afk")

        # Nonexistent instance must return instance_not_found and not send to default
        await ws.send_json({"action": "send", "instance": "ghost_bot_999", "command": "/say ghost", "pin": "1234"})
        err = await ws.receive_json(timeout=5)
        self.assertEqual(err["type"], "error")
        self.assertEqual(err["code"], "instance_not_found")
        self.assertEqual(self.proc_mgr.sent_commands, [])
        await ws.close()

    async def test_websocket_switch_instance_supports_action_and_legacy_type(self):
        create_resp = await self.client.post(
            "/api/instances",
            json={"id": "sw_bot", "name": "SwitchBot", "server_host": "mc.example.com",
                  "account_type": "offline", "login": "SwitchBot"},
            headers=self.headers,
        )
        self.assertEqual(create_resp.status, 201)
        sw_pm = self.instance_mgr.get_instance("sw_bot")
        sw_pm.ring_buffer.append("Switched Bot Hello")

        ws = await self.client.ws_connect(f"/ws?token={self.token}&instance=default")
        self.assertEqual((await ws.receive_json(timeout=5))["type"], "status")
        self.assertEqual((await ws.receive_json(timeout=5))["type"], "afk")

        await ws.send_json({"action": "switch_instance", "target_instance": "sw_bot", "instance": "sw_bot"})
        msg_status = await ws.receive_json(timeout=5)
        self.assertEqual(msg_status["type"], "status")
        self.assertEqual(msg_status["instance"], "sw_bot")
        msg_log = await ws.receive_json(timeout=5)
        self.assertEqual(msg_log["type"], "log")
        self.assertEqual(msg_log["instance"], "sw_bot")
        self.assertIn("Switched Bot Hello", msg_log["data"]["text"])
        msg_afk = await ws.receive_json(timeout=5)
        self.assertEqual(msg_afk["type"], "afk")

        # Also verify legacy type="switch_instance" dialect works
        await ws.send_json({"type": "switch_instance", "instance": "default", "instance_id": "default"})
        back_status = await ws.receive_json(timeout=5)
        self.assertEqual(back_status["type"], "status")
        self.assertEqual(back_status["instance"], "default")
        await ws.close()

    async def test_patch_instance_updates_server_shared_store_vending_and_pin(self):
        create_resp = await self.client.post(
            "/api/instances",
            json={
                "id": "edit_bot",
                "name": "OldName",
                "server_host": "alpha.example.com",
                "server_port": 25565,
                "account_type": "yggdrasil",
                "login": "alex@example.com",
                "password": "secret-password",
                "auth_server_url": "https://skin.example.com/api/yggdrasil",
                "mode": "gtnh_interactive",
                "pin": "4321",
                "vending_coords": {"dim": 0, "x": 10, "y": 64, "z": -20},
            },
            headers=self.headers,
        )
        self.assertEqual(create_resp.status, 201)
        proc = self.instance_mgr.get_instance("edit_bot")
        old_shared = proc._shared_data
        self.assertIsNotNone(old_shared)
        proc.vending.set_auto_buy_config({"enabled": True, "targets": []})

        # Editing a PIN-locked instance without PIN must return 403.
        denied = await self.client.patch(
            "/api/instances/edit_bot",
            json={"name": "NoPin"},
            headers=self.headers,
        )
        self.assertEqual(denied.status, 403)

        # Update name, server, and PIN using current PIN header; vending coords should reset and SharedServerStore should swap.
        updated = await self.client.patch(
            "/api/instances/edit_bot",
            json={
                "name": "NewName",
                "server_host": "beta.example.com",
                "server_port": 25577,
                "new_pin": "9876",
                "reset_vending_on_server_change": True,
            },
            headers={**self.headers, "X-Instance-Pin": "4321"},
        )
        self.assertEqual(updated.status, 200)
        payload = await updated.json()
        self.assertTrue(payload["success"])
        self.assertTrue(payload["vending_reset"])
        self.assertTrue(payload["pin_changed"])
        self.assertEqual(payload["instance"]["name"], "NewName")
        self.assertEqual(payload["instance"]["server_host"], "beta.example.com")
        self.assertEqual(payload["instance"]["server_port"], 25577)
        self.assertEqual(payload["instance"]["auth_server_url"], "https://skin.example.com/api/yggdrasil")
        self.assertIsNone(payload["instance"]["vending_coords"])
        self.assertFalse(proc.vending.auto_buy_config["enabled"])
        self.assertIsNot(proc._shared_data, old_shared)
        self.assertEqual(proc._shared_server_key, ("beta.example.com", 25577))

        # Old PIN must now fail; new PIN succeeds and can clear PIN.
        old_pin = await self.client.patch(
            "/api/instances/edit_bot",
            json={"clear_pin": True},
            headers={**self.headers, "X-Instance-Pin": "4321"},
        )
        self.assertEqual(old_pin.status, 403)

        cleared = await self.client.patch(
            "/api/instances/edit_bot",
            json={"clear_pin": True},
            headers={**self.headers, "X-Instance-Pin": "9876"},
        )
        self.assertEqual(cleared.status, 200)
        self.assertFalse((await cleared.json())["instance"]["has_pin"])

        # Default instance also supports editing server address.
        default_edit = await self.client.patch(
            "/api/instances/default",
            json={"name": "Main Bot", "server_host": "main.example.com:25599"},
            headers=self.headers,
        )
        self.assertEqual(default_edit.status, 200)
        default_data = (await default_edit.json())["instance"]
        self.assertEqual(default_data["name"], "Main Bot")
        self.assertEqual(default_data["server_host"], "main.example.com")
        self.assertEqual(default_data["server_port"], 25599)

    async def test_patch_instance_clears_ms_token_on_auth_switch_and_handles_reconnect(self):
        create_resp = await self.client.post(
            "/api/instances",
            json={
                "id": "ms_bot",
                "name": "MsBot",
                "server_host": "ms1.example.com",
                "account_type": "microsoft",
                "login": "ms_user",
            },
            headers=self.headers,
        )
        self.assertEqual(create_resp.status, 201)
        proc = self.instance_mgr.get_instance("ms_bot")
        token_file = os.path.join(proc.cwd, "ms_token.json")
        with open(token_file, "w", encoding="utf-8") as fh:
            fh.write('{"refresh_token": "old"}')

        # Simulate running instance with stubbed stop/start to test reconnect=True vs reconnect=False.
        proc.desired_online = True
        calls = []

        async def fake_stop():
            calls.append("stop")
            proc.desired_online = False
            return True

        async def fake_start():
            calls.append("start")
            proc.desired_online = True
            return True

        proc.stop = fake_stop
        proc.start = fake_start

        # Without reconnect: flags restart_required and does not interrupt connection.
        no_reconn = await self.client.patch(
            "/api/instances/ms_bot",
            json={"server_host": "ms2.example.com", "reconnect": False},
            headers=self.headers,
        )
        self.assertEqual(no_reconn.status, 200)
        body1 = await no_reconn.json()
        self.assertTrue(body1["restart_required"])
        self.assertFalse(body1["reconnected"])
        self.assertEqual(calls, [])

        # Switching to offline with reconnect=True stops, deletes ms_token.json, and starts again.
        switched = await self.client.patch(
            "/api/instances/ms_bot",
            json={"account_type": "offline", "login": "OfflineAlex", "reconnect": True},
            headers=self.headers,
        )
        self.assertEqual(switched.status, 200)
        body2 = await switched.json()
        self.assertTrue(body2["reconnected"])
        self.assertFalse(body2["restart_required"])
        self.assertEqual(calls, ["stop", "start"])
        self.assertFalse(os.path.exists(token_file))
