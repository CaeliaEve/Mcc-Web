import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, make_mocked_request
from multidict import CIMultiDict

from mcc_web.config import ConfigManager, TOKEN_LIFETIME
from mcc_web.gtnh.client import GtnhClient
from mcc_web.server import INSTANCE_MGR_KEY, WS_CLIENTS_KEY, _FailureLimiter, _client_ip, create_app

SAMPLE_INI = """[Main]
[ChatBot.AutoRelog]
Enabled = false
Delay = { min = 3.0, max = 3.0 }
Retries = -1
Ignore_Kick_Message = false
[ChatBot.AntiAFK]
Enabled = false
Delay = { min = 60.0, max = 60.0 }
Command = "/ping"
"""


class DummyProcManager(GtnhClient):
    """Subclass of GtnhClient for testing without connecting to a real server."""
    def __init__(self, **kwargs):
        kwargs.setdefault("server_host", "mc.example.com")
        kwargs.setdefault("player", "TestPlayer")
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
        return True


class TestWebServer(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ini_path = os.path.join(self.tmp.name, "MinecraftClient.ini")
        with open(self.ini_path, "w", encoding="utf-8") as f:
            f.write(SAMPLE_INI)
        self.web_config_path = os.path.join(self.tmp.name, "web_config.json")
        with patch.dict(os.environ, {"MCC_INITIAL_PASSWORD": ""}):
            self.config_mgr = ConfigManager(self.web_config_path, self.ini_path)
        self.password = self.config_mgr.generated_initial_password
        self.proc_mgr = DummyProcManager(cwd=self.tmp.name)
        return create_app(self.config_mgr, self.proc_mgr)

    def tearDown(self):
        super().tearDown()
        self.tmp.cleanup()

    async def _get_valid_token(self) -> str:
        resp = await self.client.post("/api/auth", json={"password": self.password})
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        return data["token"]

    async def test_auth_failure_and_bad_request(self):
        # 1. Wrong password
        resp = await self.client.post("/api/auth", json={"password": "wrong_password"})
        self.assertEqual(resp.status, 401)
        data = await resp.json()
        self.assertFalse(data.get("success"))

        # 2. Invalid JSON payload
        resp_bad = await self.client.post(
            "/api/auth",
            data="not-a-json",
            headers={"Content-Type": "application/json"}
        )
        self.assertEqual(resp_bad.status, 400)

    async def test_auth_success_and_cookie(self):
        resp = await self.client.post("/api/auth", json={"password": self.password})
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data.get("success"))
        self.assertTrue(data["must_change_password"])
        token = data.get("token")
        self.assertTrue(token)
        self.assertTrue(self.config_mgr.validate_token(token))
        self.assertIn("mcc_token", resp.cookies)
        self.assertEqual(resp.cookies["mcc_token"].value, token)

    async def test_auth_cookie_security_and_response_headers(self):
        headers = {"X-Forwarded-Proto": "https"}
        for trusted_proxies, secure in (("127.0.0.1,::1", True), ("10.0.0.0/8", False)):
            with self.subTest(trusted_proxies=trusted_proxies):
                with patch.dict(os.environ, {"MCC_TRUSTED_PROXIES": trusted_proxies}):
                    resp = await self.client.post(
                        "/api/auth", json={"password": self.password}, headers=headers
                    )
                self.assertEqual(resp.status, 200)
                cookie = resp.cookies["mcc_token"]
                self.assertTrue(cookie["httponly"])
                self.assertEqual(bool(cookie["secure"]), secure)
                self.assertEqual(cookie["max-age"], str(86400 * 30))
                self.assertEqual(cookie["samesite"], "Lax")
                self.assertEqual(cookie["path"], "/")
                self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(resp.headers["X-Frame-Options"], "SAMEORIGIN")
                self.assertEqual(resp.headers["Referrer-Policy"], "no-referrer")

    async def test_logout_revokes_token_and_clears_cookie(self):
        for auth_method in ("bearer", "cookie", "query"):
            with self.subTest(auth_method=auth_method):
                token = self.config_mgr.create_token()
                auth = {
                    "bearer": {"headers": {"Authorization": f"Bearer {token}"}},
                    "cookie": {"cookies": {"mcc_token": token}},
                    "query": {"params": {"token": token}},
                }[auth_method]
                async with self.client.get("/api/status", **auth) as before_logout:
                    self.assertEqual(before_logout.status, 200)

                resp = await self.client.post("/api/auth/logout", **auth)
                self.assertEqual(resp.status, 200)
                self.assertEqual(await resp.json(), {"success": True})
                cookie = resp.cookies["mcc_token"]
                self.assertEqual(cookie.value, "")
                self.assertEqual(cookie["max-age"], "0")
                self.assertEqual(cookie["path"], "/")

                denied = await self.client.get("/api/status", **auth)
                self.assertEqual(denied.status, 401)

    async def test_client_ip_respects_proxy_chain(self):
        cases = (
            ("127.0.0.1", [("X-Forwarded-For", "1.2.3.4, 203.0.113.9")], "203.0.113.9"),
            ("10.0.0.4", [
                ("X-Forwarded-For", "198.51.100.15"),
                ("X-Forwarded-For", "203.0.113.42, 10.0.0.5, invalid"),
            ], "203.0.113.42"),
            ("10.0.0.4", [("X-Forwarded-For", "invalid, 10.0.0.5, 10.0.0.6")], "10.0.0.5"),
            ("10.0.0.4", [
                ("X-Forwarded-For", "invalid"),
                ("X-Real-IP", "2001:db8::1"),
            ], "2001:db8::1"),
            ("203.0.113.42", [
                ("X-Forwarded-For", "198.51.100.15"),
                ("X-Real-IP", "198.51.100.16"),
            ], "203.0.113.42"),
        )
        with patch.dict(os.environ, {"MCC_TRUSTED_PROXIES": "invalid, 127.0.0.1, 10.0.0.0/8, ::1"}):
            for remote, headers, expected in cases:
                with self.subTest(remote=remote, headers=headers):
                    req = make_mocked_request("GET", "/", headers=CIMultiDict(headers)).clone(remote=remote)
                    self.assertEqual(_client_ip(req), expected)

    async def test_login_rate_limit_respects_proxy_trust(self):
        def forwarded_headers(spoofed, client):
            return {
                "X-Forwarded-For": f"198.51.100.{spoofed}, {client}, 10.0.0.5",
                "X-Real-IP": f"198.51.100.{spoofed}",
            }

        for proxies, other_client_status in (("127.0.0.1,::1,10.0.0.0/8", 200), ("10.0.0.0/8", 429)):
            with self.subTest(proxies=proxies):
                with patch.dict(os.environ, {"MCC_TRUSTED_PROXIES": proxies}):
                    for spoofed in range(1, 11):
                        resp = await self.client.post(
                            "/api/auth", json={"password": "wrong"},
                            headers=forwarded_headers(spoofed, "203.0.113.42"),
                        )
                        self.assertEqual(resp.status, 401)

                    resp = await self.client.post(
                        "/api/auth", json={"password": self.password},
                        headers=forwarded_headers(11, "203.0.113.42"),
                    )
                    self.assertEqual(resp.status, 429)

                    other_client = await self.client.post(
                        "/api/auth", json={"password": self.password},
                        headers=forwarded_headers(12, "203.0.113.43"),
                    )
                    self.assertEqual(other_client.status, other_client_status)

    async def test_unauthorized_endpoints(self):
        endpoints = [
            ("GET", "/api/status", None),
            ("POST", "/api/start", None),
            ("POST", "/api/stop", None),
            ("POST", "/api/send", {"command": "test"}),
            ("GET", "/api/config", None),
            ("POST", "/api/config", {"watchdog_enabled": False}),
        ]
        for method, path, json_data in endpoints:
            if method == "GET":
                resp = await self.client.get(path)
            else:
                resp = await self.client.post(path, json=json_data)
            self.assertEqual(resp.status, 401, f"{method} {path} should return 401 unauthorized")

    async def test_auth_methods(self):
        token = await self._get_valid_token()

        # 1. Bearer header
        resp = await self.client.get("/api/status", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(resp.status, 200)

        # 2. Cookie
        self.client.session.cookie_jar.update_cookies({"mcc_token": token})
        resp = await self.client.get("/api/status")
        self.assertEqual(resp.status, 200)
        self.client.session.cookie_jar.clear()

        # 3. Query param
        resp = await self.client.get(f"/api/status?token={token}")
        self.assertEqual(resp.status, 200)

        # 4. Invalid token
        resp = await self.client.get("/api/status?token=bad_token_123")
        self.assertEqual(resp.status, 401)

    async def test_password_change_replaces_cookie_and_closes_old_sessions(self):
        self.assertEqual((await self.client.get("/api/auth/check")).status, 401)
        new_password = "new-panel-password"
        payload = {"current_password": self.password, "new_password": new_password}
        self.assertEqual((await self.client.post("/api/auth/password", json=payload)).status, 401)
        token = await self._get_valid_token()
        other = self.config_mgr.create_token()
        check = await self.client.get("/api/auth/check")
        self.assertEqual(await check.json(), {"authenticated": True, "must_change_password": True})

        wrong = await self.client.post("/api/auth/password", json={**payload, "current_password": "wrong"})
        self.assertEqual(wrong.status, 401)
        for invalid in ("short", "x" * 129, 12345678):
            resp = await self.client.post("/api/auth/password", json={**payload, "new_password": invalid})
            self.assertEqual(resp.status, 400)
        self.assertTrue(self.config_mgr.validate_token(token))

        async with (
            self.client.ws_connect(f"/ws?token={token}", headers={"Authorization": f"Bearer {token}"}) as ws1,
            self.client.ws_connect("/ws", headers={"Authorization": f"Bearer {other}"}) as ws2,
        ):
            for ws in (ws1, ws2):
                self.assertEqual((await ws.receive_json(timeout=5))["type"], "status")
                self.assertEqual((await ws.receive_json(timeout=5))["type"], "afk")
            response = await self.client.post("/api/auth/password", json=payload)
            self.assertEqual(response.status, 200)
            data = await response.json()
            new_token = data["token"]
            self.assertEqual(data, {"success": True, "must_change_password": False, "token": new_token})
            cookie = response.cookies["mcc_token"]
            self.assertEqual(cookie.value, new_token)
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Lax")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            for ws in (ws1, ws2):
                msg = await ws.receive(timeout=5)
                self.assertEqual((msg.type, msg.data), (web.WSMsgType.CLOSE, 4401))

        for revoked in (token, other):
            stale = await self.client.get("/api/auth/check", headers={"Authorization": f"Bearer {revoked}"})
            self.assertEqual(stale.status, 401)
        self.assertNotIn(new_token, (token, other))
        check = await self.client.get("/api/auth/check")  # Relies on the replacement cookie.
        self.assertEqual(await check.json(), {"authenticated": True, "must_change_password": False})
        for password, expected in ((self.password, 401), (new_password, 200)):
            login = await self.client.post("/api/auth", json={"password": password})
            self.assertEqual(login.status, expected)
        self.assertFalse((await login.json())["must_change_password"])

    async def test_password_change_and_login_share_the_failure_budget(self):
        token = self.config_mgr.create_token()
        headers = {"Authorization": f"Bearer {token}"}
        payload = {"current_password": "wrong", "new_password": "strong-password"}
        for _ in range(5):
            login = await self.client.post("/api/auth", json={"password": "wrong"})
            self.assertEqual(login.status, 401)
            change = await self.client.post("/api/auth/password", headers=headers, json=payload)
            self.assertEqual(change.status, 401)
        denied = await self.client.post(
            "/api/auth/password", headers=headers, json={**payload, "current_password": self.password}
        )
        self.assertEqual(denied.status, 429)
        denied = await self.client.post("/api/auth", json={"password": self.password})
        self.assertEqual(denied.status, 429)

    async def test_password_rotation_cannot_issue_token_for_old_in_flight_login(self):
        token = self.config_mgr.create_token()
        headers = {"Authorization": f"Bearer {token}"}
        verified_old = asyncio.Event()
        release_old = threading.Event()
        loop = asyncio.get_running_loop()
        main_thread = threading.get_ident()
        threads = []
        verify = self.config_mgr.verify_password
        set_password = self.config_mgr.set_password

        def verify_on_worker(password):
            threads.append(threading.get_ident())
            valid = verify(password)
            if len(threads) == 1:
                loop.call_soon_threadsafe(verified_old.set)
                release_old.wait(5)
            return valid

        def set_on_worker(*args, **kwargs):
            threads.append(threading.get_ident())
            return set_password(*args, **kwargs)

        with (
            patch.object(self.config_mgr, "verify_password", side_effect=verify_on_worker),
            patch.object(self.config_mgr, "set_password", side_effect=set_on_worker),
        ):
            stale_login = asyncio.create_task(self.client.post("/api/auth", json={"password": self.password}))
            try:
                await asyncio.wait_for(verified_old.wait(), 3)
                change = await asyncio.wait_for(self.client.post("/api/auth/password", headers=headers, json={
                    "current_password": self.password, "new_password": "rotated-password",
                }), 3)
                self.assertEqual(change.status, 200)
            finally:
                release_old.set()
                stale = await stale_login
            self.assertEqual(stale.status, 401)
        self.assertEqual(len(threads), 3)
        self.assertNotIn(main_thread, threads)
        self.assertEqual(len(self.config_mgr.data["tokens"]), 1)

    async def test_cookie_csrf_checks_apply_to_logout_and_other_writes(self):
        token = self.config_mgr.create_token()
        cookie = {"mcc_token": token}
        origin = str(self.client.make_url("/")).rstrip("/")
        unsafe_headers = (
            {"Origin": "https://outside.example"},
            {"Origin": "https://outside.example", "Authorization": "Bearer   "},
            {"Origin": f"{origin}/not-an-origin"},
            {"Sec-Fetch-Site": "cross-site", "Referer": f"{origin}/dashboard"},
            {"Referer": "http://outside.example/dashboard"},
        )
        for path, payload in (
            ("/api/start", {}),
            ("/api/auth/password", {"current_password": self.password, "new_password": "rotated-password"}),
            ("/api/auth/logout", {}),
            ("/api/logout", {}),
        ):
            for headers in unsafe_headers:
                with self.subTest(path=path, headers=headers):
                    resp = await self.client.post(path, json=payload, headers=headers, cookies=cookie)
                    self.assertEqual(resp.status, 403)
                    self.assertTrue(self.config_mgr.validate_token(token))
                    self.assertNotIn("mcc_token", resp.cookies)
        self.assertFalse(self.proc_mgr.desired_online)

        for headers in (
            {"Origin": origin},
            {"Referer": f"{origin}/dashboard?tab=setup", "Sec-Fetch-Site": "same-origin"},
            {"Origin": "https://outside.example", "Authorization": f"Bearer {token}"},
        ):
            resp = await self.client.post("/api/start", cookies=cookie, headers=headers)
            self.assertEqual(resp.status, 200)
        logged_out = await self.client.post("/api/logout", cookies=cookie, headers={"Origin": origin})
        self.assertEqual(logged_out.status, 200)
        self.assertFalse(self.config_mgr.validate_token(token))

    async def test_expired_and_non_ascii_tokens_are_unauthorized(self):
        for auth in (
            {"params": {"token": "无效令牌"}},
            {"headers": {"Authorization": "Bearer 无效令牌"}},
        ):
            self.assertEqual((await self.client.get("/api/status", **auth)).status, 401)
            self.assertEqual((await self.client.post("/api/logout", **auth)).status, 401)
        with patch("mcc_web.config.time.time", return_value=1000):
            token = self.config_mgr.create_token()
            ws = await self.client.ws_connect(f"/ws?token={token}")
            for event in ("status", "afk"):
                self.assertEqual((await ws.receive_json(timeout=5))["type"], event)
        with patch("mcc_web.config.time.time", return_value=1000 + TOKEN_LIFETIME):
            resp = await self.client.get("/api/status", headers={"Authorization": f"Bearer {token}"})
            self.assertEqual(resp.status, 401)
            await ws.send_json({"action": "get_status"})
            close = await ws.receive(timeout=5)
            self.assertEqual((close.type, close.data), (web.WSMsgType.CLOSE, 4401))
        await ws.close()

    async def test_json_endpoints_reject_non_objects_and_malformed_bodies(self):
        token = self.config_mgr.create_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        for path in (
            "/api/auth", "/api/auth/password", "/api/send", "/api/config", "/api/instances",
            "/api/instances/default/command", "/api/instances/default/afk", "/api/instances/default/mode",
            "/api/instances/default/block/interact", "/api/device/interact", "/api/device/config",
            "/api/radar/interact", "/api/radar/config",
        ):
            for body in ("[]", "null", '"text"', "{"):
                with self.subTest(path=path, body=body):
                    resp = await self.client.post(path, headers=headers, data=body)
                    self.assertEqual(resp.status, 400)

    async def test_status_endpoint(self):
        token = await self._get_valid_token()
        resp = await self.client.get("/api/status", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(resp.status, 200)
        status = await resp.json()
        self.assertEqual(status["state"], "stopped")
        self.assertFalse(status["desired_online"])
        self.assertEqual(status["target_server"], "mc.example.com:25565")
        self.assertEqual(status["player"], "TestPlayer")

    async def test_start_and_stop_endpoints(self):
        token = await self._get_valid_token()
        headers = {"Authorization": f"Bearer {token}"}

        # Start
        resp_start = await self.client.post("/api/start", headers=headers)
        self.assertEqual(resp_start.status, 200)
        data_start = await resp_start.json()
        self.assertTrue(data_start["success"])
        self.assertEqual(data_start["status"]["state"], "running")

        # Stop
        resp_stop = await self.client.post("/api/stop", headers=headers)
        self.assertEqual(resp_stop.status, 200)
        data_stop = await resp_stop.json()
        self.assertTrue(data_stop["success"])
        self.assertEqual(data_stop["status"]["state"], "stopped")

    async def test_send_command_endpoint(self):
        token = await self._get_valid_token()
        headers = {"Authorization": f"Bearer {token}"}

        # Valid command
        resp = await self.client.post("/api/send", headers=headers, json={"command": "/say hello"})
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["success"])
        self.assertIn("/say hello", self.proc_mgr.sent_commands)

        # Empty command
        resp_empty = await self.client.post("/api/send", headers=headers, json={"command": "   "})
        self.assertEqual(resp_empty.status, 400)

        # Missing command key
        resp_missing = await self.client.post("/api/send", headers=headers, json={})
        self.assertEqual(resp_missing.status, 400)

    async def test_config_endpoints(self):
        token = await self._get_valid_token()
        headers = {"Authorization": f"Bearer {token}"}

        # GET config
        resp = await self.client.get("/api/config", headers=headers)
        self.assertEqual(resp.status, 200)
        cfg = await resp.json()
        self.assertIn("auto_relog", cfg)
        self.assertIn("anti_afk", cfg)
        self.assertTrue(cfg.get("watchdog_enabled", False))

        # POST config
        new_payload = {
            "watchdog_enabled": False,
            "auto_relog": {
                "enabled": False,
                "delay": 12.0,
                "retries": 5,
                "ignore_kick": True
            },
            "anti_afk": {
                "enabled": True,
                "delay": 90.0,
                "command": "/afk_check"
            }
        }
        resp_post = await self.client.post("/api/config", headers=headers, json=new_payload)
        self.assertEqual(resp_post.status, 200)
        post_data = await resp_post.json()
        self.assertTrue(post_data["success"])
        self.assertEqual(post_data["settings"]["auto_relog"]["delay"], 12.0)
        self.assertEqual(post_data["settings"]["anti_afk"]["command"], "/afk_check")
        self.assertFalse(post_data["settings"]["watchdog_enabled"])
        # Verify proc_mgr.auto_restart was updated
        self.assertFalse(self.proc_mgr.auto_restart)

    async def test_websocket_unauthorized(self):
        resp = await self.client.get("/ws")
        self.assertEqual(resp.status, 401)

    async def test_websocket_flow_and_broadcast(self):
        token = await self._get_valid_token()

        # Append preliminary log
        self.proc_mgr.ring_buffer.append("Existing historical log 1")

        # Connect WebSocket
        ws = await self.client.ws_connect(f"/ws?token={token}")

        # 1. First message should be status
        msg1 = await ws.receive_json(timeout=5)
        self.assertEqual(msg1["type"], "status")
        self.assertEqual(msg1["data"]["state"], "stopped")

        # 2. Second message should be historical log, third is initial afk snapshot
        msg2 = await ws.receive_json(timeout=5)
        self.assertEqual(msg2["type"], "log")
        self.assertIn("Existing historical log 1", msg2["data"]["text"])
        msg_afk = await ws.receive_json(timeout=5)
        self.assertEqual(msg_afk["type"], "afk")

        # 3. Test sending command via WS
        await ws.send_json({"action": "send", "command": "/spawn"})

        # 4. The status reply confirms the earlier command has been processed.
        await ws.send_json({"action": "get_status"})
        msg_status = await ws.receive_json(timeout=5)
        self.assertEqual(msg_status["type"], "status")
        self.assertIn("/spawn", self.proc_mgr.sent_commands)

        # 5. Test real-time broadcast
        new_item = self.proc_mgr.ring_buffer.append("Live incoming broadcast log")
        self.proc_mgr._broadcast(new_item)
        msg_live = await ws.receive_json(timeout=5)
        self.assertEqual(msg_live["type"], "log")
        self.assertEqual(msg_live["data"]["text"], "Live incoming broadcast log")

        await ws.close()

    async def test_logout_closes_websockets_for_revoked_token(self):
        token1 = self.config_mgr.create_token()
        token2 = self.config_mgr.create_token()

        ws1 = await self.client.ws_connect(f"/ws?token={token1}")
        ws2 = await self.client.ws_connect(f"/ws?token={token2}")
        self.assertEqual((await ws1.receive_json(timeout=5))["type"], "status")
        self.assertEqual((await ws1.receive_json(timeout=5))["type"], "afk")
        self.assertEqual((await ws2.receive_json(timeout=5))["type"], "status")
        self.assertEqual((await ws2.receive_json(timeout=5))["type"], "afk")

        resp = await self.client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token1}"})
        self.assertEqual(resp.status, 200)

        msg = await ws1.receive(timeout=5)
        self.assertEqual((msg.type, msg.data), (web.WSMsgType.CLOSE, 4401))

        # Session for token2 stays active
        await ws2.send_json({"action": "get_status"})
        status2 = await ws2.receive_json(timeout=5)
        self.assertEqual(status2["type"], "status")
        await ws1.close()
        await ws2.close()

    async def test_websocket_queue_preserves_order_and_disconnects_only_slow_consumer(self):
        token = self.config_mgr.create_token()
        path = f"/ws?token={token}"
        with patch("mcc_web.server._WS_QUEUE_SIZE", 4), patch("mcc_web.server._WS_SEND_TIMEOUT", 0.5):
            async with self.client.ws_connect(path) as slow:
                self.assertEqual((await slow.receive_json(timeout=5))["type"], "status")
                self.assertEqual((await slow.receive_json(timeout=5))["type"], "afk")
                slow_session = next(iter(self.app[WS_CLIENTS_KEY].values()))
                async with self.client.ws_connect(path) as fast:
                    self.assertEqual((await fast.receive_json(timeout=5))["type"], "status")
                    self.assertEqual((await fast.receive_json(timeout=5))["type"], "afk")
                    entered = asyncio.Event()
                    cancelled = asyncio.Event()
                    send_str = web.WebSocketResponse.send_str

                    async def stall_slow_socket(ws, payload, compress=None):
                        if ws is slow_session.ws:
                            entered.set()
                            try:
                                await asyncio.Future()
                            finally:
                                cancelled.set()
                        else:
                            await send_str(ws, payload, compress=compress)

                    with patch.object(web.WebSocketResponse, "send_str", stall_slow_socket):
                        for batch in ((0,), (1, 2, 3, 4), (5, 6)):
                            for position in batch:
                                self.proc_mgr._broadcast({"type": "test_event", "data": position})
                            await asyncio.wait_for(entered.wait(), 3)
                            for expected in batch:
                                event = await fast.receive_json(timeout=5)
                                self.assertEqual(event, {"type": "test_event", "data": expected, "instance": "default"})
                        self.assertEqual(slow_session.close_reason[0], 1013)
                        close = await slow.receive(timeout=5)
                        self.assertEqual((close.type, close.data), (web.WSMsgType.CLOSE, 1013))
                        self.assertTrue(cancelled.is_set())
                        await fast.send_json({"action": "get_status"})
                        self.assertEqual((await fast.receive_json(timeout=5))["type"], "status")

    async def test_shutdown_stops_snapshot_when_instance_map_changes(self):
        manager = self.app[INSTANCE_MGR_KEY]
        manager.create_instance(instance_id="child", name="Child", account_type="offline")
        child = manager.get_instance("child")
        child.stop = AsyncMock(return_value=True)

        async def stop_default():
            manager.proc_managers.pop("child", None)
            await asyncio.sleep(0)
            return True

        self.proc_mgr.stop = AsyncMock(side_effect=stop_default)
        await self.client.close()
        self.proc_mgr.stop.assert_awaited_once()
        child.stop.assert_awaited_once()

    async def test_index_and_static_fallback(self):
        package_dir = Path(self.tmp.name) / "test_package"
        static_dir = package_dir / "static"
        static_dir.mkdir(parents=True)

        with patch("mcc_web.server.__file__", str(package_dir / "server.py")):
            async with self.client.get("/") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.content_type, "text/html")
                self.assertIn("Static frontend not yet installed", await resp.text())

            test_html = "<!DOCTYPE html><title>Test dashboard</title>"
            (static_dir / "index.html").write_text(test_html, encoding="utf-8")

            async with self.client.get("/") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.content_type, "text/html")
                self.assertEqual(resp.headers.get("Cache-Control"), "no-cache")
                self.assertEqual(await resp.text(), test_html)

            versioned_html = (
                "<!DOCTYPE html><html><head><title>Test</title>"
                '<link rel="stylesheet" href="/static/mc-theme.css"></head><body></body></html>'
            )
            (static_dir / "index.html").write_text(versioned_html, encoding="utf-8")
            async with self.client.get("/") as resp:
                body = await resp.text()
                self.assertEqual(resp.headers.get("Cache-Control"), "no-cache")
                self.assertRegex(body, r'<meta name="mcc-asset-v" content="[0-9a-f]{8}">')
                self.assertRegex(body, r'href="/static/mc-theme\.css\?v=[0-9a-f]{8}"')

    async def test_healthz_endpoint_is_unauthenticated_and_minimal(self):
        async with self.client.get("/healthz") as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            self.assertEqual(await resp.json(), {"status": "ok"})


class TestFailureLimiter(unittest.IsolatedAsyncioTestCase):
    async def test_sweep_frees_capacity_for_new_clients(self):
        for attempts in (5, 10):
            clock = 1000
            limiter = _FailureLimiter(attempts, max_keys=2)
            with patch("mcc_web.server.monotonic", side_effect=lambda: clock):
                self.assertFalse(await limiter.verify("old_a", lambda: False))
                self.assertFalse(await limiter.verify("old_b", lambda: False))
                self.assertIsNone(await limiter.verify("new", lambda: True))
                clock += 60
                self.assertTrue(await limiter.verify("new", lambda: True))
                for _ in range(attempts):
                    self.assertFalse(await limiter.verify("old_a", lambda: False))
                self.assertIsNone(await limiter.verify("old_a", lambda: True))


if __name__ == "__main__":
    unittest.main()
