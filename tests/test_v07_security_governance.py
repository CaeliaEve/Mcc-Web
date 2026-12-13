"""Tests for v0.7.0 Phase 4: RBAC, stdlib RFC 6238 TOTP 2FA + QR SVG, named proxy pool, and dual rate limiter."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.network import (
    ProxyError,
    get_mc_egress_status,
    list_proxy_pool,
    resolve_proxy_alias,
    validate_proxy_alias,
)
from mcc_web.instances import MultiInstanceManager
from mcc_web.rate_limit import DualRateLimiter, TokenBucket
from mcc_web.server import APP_CTX_KEY, create_app
from mcc_web.totp import (
    build_otpauth_uri,
    encode_qr_matrix,
    generate_recovery_codes,
    generate_totp_secret,
    render_qr_svg,
    totp_code,
    verify_totp,
)


class TestTotpAndQrPureStdlib(unittest.TestCase):
    def test_rfc6238_sha1_vectors(self):
        # Official RFC 6238 Appendix B ASCII seed "12345678901234567890" in Base32
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        self.assertEqual(totp_code(secret, for_time=59, step=30, digits=8), "94287082")
        self.assertEqual(totp_code(secret, for_time=59, step=30, digits=6), "287082")
        self.assertEqual(totp_code(secret, for_time=1111111109, step=30, digits=6), "081804")
        self.assertEqual(totp_code(secret, for_time=1234567890, step=30, digits=6), "005924")
        self.assertEqual(totp_code(secret, for_time=2000000000, step=30, digits=6), "279037")

    def test_verify_totp_skew_and_anti_replay(self):
        secret = generate_totp_secret()
        t0 = 1_700_000_010.0  # step = 56666667
        c_prev = totp_code(secret, for_time=t0 - 30)
        c_curr = totp_code(secret, for_time=t0)
        c_next = totp_code(secret, for_time=t0 + 30)
        c_far = totp_code(secret, for_time=t0 + 90)

        ok, step_prev = verify_totp(secret, c_prev, for_time=t0, skew=1)
        self.assertTrue(ok)
        self.assertIsNotNone(step_prev)

        ok_curr, step_curr = verify_totp(secret, c_curr, for_time=t0, skew=1, last_verified_step=step_prev)
        self.assertTrue(ok_curr)
        self.assertEqual(step_curr, step_prev + 1)

        # Anti-replay: same step and older step must fail
        self.assertEqual(verify_totp(secret, c_curr, for_time=t0, skew=1, last_verified_step=step_curr), (False, None))
        self.assertEqual(verify_totp(secret, c_prev, for_time=t0, skew=1, last_verified_step=step_curr), (False, None))

        # Next step succeeds
        ok_next, step_next = verify_totp(secret, c_next, for_time=t0, skew=1, last_verified_step=step_curr)
        self.assertTrue(ok_next)
        self.assertEqual(step_next, step_curr + 1)

        # Out-of-skew code fails
        self.assertEqual(verify_totp(secret, c_far, for_time=t0, skew=1), (False, None))

    def test_qr_encoder_autosizes_v1_through_v8_and_renders_crisp_svg(self):
        short_mat = encode_qr_matrix("HELLO")
        self.assertEqual(len(short_mat), 21)  # Version 1

        secret = generate_totp_secret()
        uri = build_otpauth_uri(secret, "operator_alice", issuer="MCC-web")
        uri_mat = encode_qr_matrix(uri)
        self.assertGreaterEqual(len(uri_mat), 33)
        self.assertLessEqual(len(uri_mat), 49)
        # Top-left finder pattern 7x7 outer border must be dark
        self.assertTrue(all(uri_mat[0][c] == 1 for c in range(7)))
        self.assertTrue(all(uri_mat[6][c] == 1 for c in range(7)))
        # Dark module at (4*v + 9, 8) = (size - 8, 8)
        self.assertEqual(uri_mat[len(uri_mat) - 8][8], 1)

        long_mat = encode_qr_matrix("A" * 185)
        self.assertEqual(len(long_mat), 49)  # Version 8 (17 + 4*8)

        svg = render_qr_svg(uri)
        self.assertIn('<svg xmlns="http://www.w3.org/2000/svg"', svg)
        self.assertIn('shape-rendering="crispEdges"', svg)
        self.assertNotIn("<script", svg.lower())

        codes = generate_recovery_codes(8)
        self.assertEqual(len(codes), 8)
        self.assertTrue(all("-" in c and len(c) == 9 for c in codes))


class TestProxyPoolAndRateLimiterUnit(unittest.TestCase):
    def test_named_proxy_pool_validation_redaction_and_fail_closed(self):
        self.assertEqual(validate_proxy_alias(""), "")
        self.assertEqual(validate_proxy_alias("JP_1-main"), "JP_1-main")
        for bad in ("socks5h://127.0.0.1:1080", "http://evil.local", "../etc", "bad space", "a" * 33):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_proxy_alias(bad)

        env = {
            "MCC_PROXY_POOL_JP1": "socks5h://alice:supersecret@127.0.0.1:1080",
            "MCC_PROXY_POOL_HK1": "http://127.0.0.1:7890",
        }
        with patch.dict(os.environ, env, clear=False):
            pool = list_proxy_pool()
            aliases = {item["alias"]: item for item in pool}
            self.assertIn("JP1", aliases)
            self.assertEqual(aliases["JP1"]["scheme"], "socks5h")
            self.assertEqual(aliases["JP1"]["host"], "127.0.0.1:1080")
            self.assertTrue(aliases["JP1"]["valid"])
            self.assertNotIn("supersecret", str(pool))
            self.assertNotIn("alice", str(pool))

            self.assertEqual(resolve_proxy_alias("jp1"), "socks5h://alice:supersecret@127.0.0.1:1080")
            self.assertIsNone(resolve_proxy_alias(""))
            with self.assertRaises(ProxyError):
                resolve_proxy_alias("MISSING_ALIAS")

            egress = get_mc_egress_status()
            self.assertEqual(
                set(egress.keys()),
                {"proxy_configured", "proxy_scheme", "proxy_host", "srv_enabled"},
            )
            self.assertNotIn("supersecret", str(egress))

    def test_token_bucket_monotonic_refill(self):
        now = [100.0]
        limiter = DualRateLimiter(
            api_rate=10.0, api_burst=2.0,
            ping_rate=1.0, ping_burst=2.0,
            mc_write_rate=2.0, mc_write_burst=2.0,
            clock=lambda: now[0],
        )
        self.assertEqual(limiter.check_ip_ping("1.2.3.4")[0], True)
        self.assertEqual(limiter.check_ip_ping("1.2.3.4")[0], True)
        allowed, retry = limiter.check_ip_ping("1.2.3.4")
        self.assertFalse(allowed)
        self.assertGreater(retry, 0.0)
        now[0] += 1.0
        self.assertEqual(limiter.check_ip_ping("1.2.3.4")[0], True)


class TestSecurityGovernanceHTTP(AioHTTPTestCase):
    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.password = "AdminPass123!"
        with patch.dict(os.environ, {"MCC_INITIAL_PASSWORD": self.password}, clear=False):
            self.config_mgr = ConfigManager(os.path.join(self.tmpdir.name, "web_config.json"))
        self.instance_mgr = MultiInstanceManager(base_dir=self.tmpdir.name, cfg_manager=self.config_mgr)
        self.instance_mgr.create_instance(
            instance_id="bot2",
            name="Bot Two",
            server_host="127.0.0.1",
            server_port=25565,
            account_type="offline",
            login="BotTwo",
            mode="gtnh_interactive",
        )
        # Seed known_seed on default instance to verify Viewer redaction
        self.instance_mgr.get_instance("default").known_seed = "-888777666555"
        return create_app(self.config_mgr, instance_mgr=self.instance_mgr)

    async def tearDownAsync(self):
        await super().tearDownAsync()
        self.tmpdir.cleanup()

    async def _login(self, password: str, username: str | None = None) -> tuple[int, dict, str]:
        body: dict = {"password": password}
        if username is not None:
            body["username"] = username
        resp = await self.client.post("/api/auth", json=body)
        data = await resp.json()
        return resp.status, data, data.get("token", "")

    async def test_totp_setup_enable_mfa_challenge_anti_replay_recovery_and_disable(self):
        status, data, token = await self._login(self.password)
        self.assertEqual(status, 200)
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Setup returns secret + crisp inline QR SVG
        setup_resp = await self.client.post("/api/auth/totp/setup", headers=headers, json={})
        self.assertEqual(setup_resp.status, 200)
        setup = await setup_resp.json()
        secret = setup["secret"]
        self.assertIn("<svg", setup["qr_svg"])
        self.assertIn("otpauth://totp/", setup["otpauth_uri"])

        # 2. Enable rejects bad code, accepts valid code + password and returns 8 recovery codes
        bad_enable = await self.client.post(
            "/api/auth/totp/enable", headers=headers, json={"password": self.password, "code": "000000"}
        )
        self.assertEqual(bad_enable.status, 400)

        code_now = totp_code(secret)
        ok_enable = await self.client.post(
            "/api/auth/totp/enable", headers=headers, json={"password": self.password, "code": code_now}
        )
        self.assertEqual(ok_enable.status, 200)
        enabled_data = await ok_enable.json()
        self.assertTrue(enabled_data["enabled"])
        recovery_codes = enabled_data["recovery_codes"]
        self.assertEqual(len(recovery_codes), 8)

        # 3. Password login now triggers MFA challenge with NO session token/cookie
        self.client.session.cookie_jar.clear()
        st2, mfa_data, _ = await self._login(self.password)
        self.assertEqual(st2, 200)
        self.assertTrue(mfa_data["mfa_required"])
        self.assertFalse(mfa_data["success"])
        self.assertNotIn("token", mfa_data)
        mfa_token = mfa_data["mfa_token"]

        # 4. Replaying the exact same step used during enable must fail (anti-replay!)
        replay_resp = await self.client.post(
            "/api/auth/totp", json={"mfa_token": mfa_token, "code": code_now}
        )
        self.assertEqual(replay_resp.status, 401)

        # 5. One-time recovery code succeeds and grants a real session token
        rec_resp = await self.client.post(
            "/api/auth/totp", json={"mfa_token": mfa_token, "code": recovery_codes[0]}
        )
        self.assertEqual(rec_resp.status, 200)
        rec_data = await rec_resp.json()
        self.assertTrue(rec_data["success"])
        self.assertTrue(rec_data["token"])

        # 6. Same recovery code cannot be reused on a new login challenge
        _, mfa2, _ = await self._login(self.password)
        reuse_resp = await self.client.post(
            "/api/auth/totp", json={"mfa_token": mfa2["mfa_token"], "code": recovery_codes[0]}
        )
        self.assertEqual(reuse_resp.status, 401)

        # 7. Disable 2FA using another unused recovery code
        dis_resp = await self.client.post(
            "/api/auth/totp/disable",
            headers={"Authorization": f"Bearer {rec_data['token']}"},
            json={"password": self.password, "code": recovery_codes[1]},
        )
        self.assertEqual(dis_resp.status, 200)
        self.assertFalse((await dis_resp.json())["enabled"])

    async def test_rbac_viewer_and_operator_isolation_and_seed_redaction(self):
        _, _, admin_token = await self._login(self.password)
        admin_h = {"Authorization": f"Bearer {admin_token}"}

        # Admin creates Viewer (default only) and Operator (bot2 only)
        v_resp = await self.client.post(
            "/api/users",
            headers=admin_h,
            json={
                "username": "alice_view",
                "password": "ViewerPass123!",
                "role": "viewer",
                "allowed_instances": ["default"],
            },
        )
        self.assertEqual(v_resp.status, 201)
        viewer_id = (await v_resp.json())["user"]["id"]

        o_resp = await self.client.post(
            "/api/users",
            headers=admin_h,
            json={
                "username": "bob_ops",
                "password": "OperatorPass123!",
                "role": "operator",
                "allowed_instances": ["bot2"],
            },
        )
        self.assertEqual(o_resp.status, 201)

        # Viewer signs in
        st_v, v_login, v_tok = await self._login("ViewerPass123!", username="alice_view")
        self.assertEqual(st_v, 200)
        self.assertEqual(v_login["role"], "viewer")
        vh = {"Authorization": f"Bearer {v_tok}"}

        # Viewer sees ONLY default in /api/instances
        v_insts = await (await self.client.get("/api/instances", headers=vh)).json()
        self.assertEqual([i["id"] for i in v_insts], ["default"])

        # Viewer gets known_seed stripped to None across status, telemetry, waypoints
        wp_v = await (await self.client.get("/api/instances/default/waypoints", headers=vh)).json()
        self.assertIsNone(wp_v["known_seed"])
        wp_admin = await (await self.client.get("/api/instances/default/waypoints", headers=admin_h)).json()
        self.assertEqual(wp_admin["known_seed"], "-888777666555")

        # Viewer blocked (403) on unallowed instance, all writes, and admin endpoints
        self.assertEqual((await self.client.get("/api/instances/bot2/waypoints", headers=vh)).status, 403)
        self.assertEqual((await self.client.post("/api/instances/default/command", headers=vh, json={"command": "/list"})).status, 403)
        self.assertEqual((await self.client.post("/api/instances/default/start", headers=vh, json={})).status, 403)
        self.assertEqual((await self.client.get("/api/users", headers=vh)).status, 403)
        self.assertEqual((await self.client.get("/api/audit", headers=vh)).status, 403)
        self.assertEqual((await self.client.get("/api/notifications", headers=vh)).status, 403)
        self.assertEqual((await self.client.post("/api/backup/export", headers=vh, json={})).status, 403)

        # Viewer WS: allowed on default, blocked on bot2, blocked on WS 'send'
        self.assertEqual((await self.client.get("/ws?instance=bot2", headers=vh)).status, 403)
        async with self.client.ws_connect("/ws?instance=default", headers=vh) as ws:
            first = await ws.receive_json(timeout=5)
            self.assertEqual(first["type"], "status")
            self.assertIsNone(first["data"].get("known_seed"))
            await ws.send_json({"action": "send", "command": "/say blocked"})
            err_msg = None
            for _ in range(8):
                msg = await ws.receive_json(timeout=5)
                if msg.get("type") == "error":
                    err_msg = msg
                    break
            self.assertIsNotNone(err_msg)
            self.assertEqual(err_msg["code"], "forbidden")

        # Operator signs in: allowed on bot2, blocked on default & admin routes
        st_o, o_login, o_tok = await self._login("OperatorPass123!", username="bob_ops")
        self.assertEqual(st_o, 200)
        self.assertEqual(o_login["role"], "operator")
        oh = {"Authorization": f"Bearer {o_tok}"}
        o_insts = await (await self.client.get("/api/instances", headers=oh)).json()
        self.assertEqual([i["id"] for i in o_insts], ["bot2"])
        self.assertEqual((await self.client.get("/api/instances/default/waypoints", headers=oh)).status, 403)
        self.assertEqual((await self.client.get("/api/users", headers=oh)).status, 403)
        self.assertEqual((await self.client.delete("/api/instances/bot2", headers=oh)).status, 403)
        # Operator CAN write waypoints on their allowed instance bot2
        add_wp = await self.client.post(
            "/api/instances/bot2/waypoints",
            headers=oh,
            json={"label": "Copper Vein", "x": 10, "y": 64, "z": -20, "dim": 0, "category": "vein"},
        )
        self.assertEqual(add_wp.status, 201)

        # Admin deletes Viewer -> token immediately invalidated
        del_v = await self.client.delete(f"/api/users/{viewer_id}", headers=admin_h)
        self.assertEqual(del_v.status, 200)
        self.assertEqual((await self.client.get("/api/instances", headers=vh)).status, 401)

    async def test_proxy_alias_api_and_dual_rate_limiter_429(self):
        _, _, admin_token = await self._login(self.password)
        headers = {"Authorization": f"Bearer {admin_token}"}

        # Reject raw URL in proxy_alias on create & patch
        bad_create = await self.client.post(
            "/api/instances",
            headers=headers,
            json={
                "id": "badproxy",
                "name": "Bad Proxy",
                "server_host": "127.0.0.1",
                "server_port": 25565,
                "account_type": "offline",
                "login": "BadP",
                "proxy_alias": "socks5h://127.0.0.1:1080",
            },
        )
        self.assertEqual(bad_create.status, 400)

        with patch.dict(os.environ, {"MCC_PROXY_POOL_JP1": "socks5h://user:pw@127.0.0.1:1080"}, clear=False):
            egress = await (await self.client.get("/api/network/egress", headers=headers)).json()
            self.assertTrue(any(p["alias"] == "JP1" for p in egress["proxy_pool"]))
            self.assertNotIn("pw", str(egress))

            ok_patch = await self.client.patch(
                "/api/instances/bot2",
                headers=headers,
                json={"proxy_alias": "JP1"},
            )
            self.assertEqual(ok_patch.status, 200)
            patched = await ok_patch.json()
            self.assertEqual(patched["instance"]["proxy_alias"], "JP1")
            self.assertEqual(self.instance_mgr.get_instance("bot2").proxy_alias, "JP1")

        # Rate limiter: ping burst is 4 -> 5th rapid /api/ping returns 429 with Retry-After
        ctx = self.app[APP_CTX_KEY]
        ctx.rate_limiter = DualRateLimiter(
            api_rate=60.0, api_burst=120.0,
            ping_rate=0.01, ping_burst=2.0,
            mc_write_rate=0.01, mc_write_burst=2.0,
        )
        # 2 ping requests pass middleware (invalid body -> 400), 3rd hits 429
        self.assertEqual((await self.client.post("/api/ping", headers=headers, json={})).status, 400)
        self.assertEqual((await self.client.post("/api/ping", headers=headers, json={})).status, 400)
        rl_ping = await self.client.post("/api/ping", headers=headers, json={})
        self.assertEqual(rl_ping.status, 429)
        self.assertIn("Retry-After", rl_ping.headers)

        # 2 MC write commands pass rate limit, 3rd returns 429 with Retry-After
        self.assertEqual(
            (await self.client.post("/api/instances/default/command", headers=headers, json={"command": "/list"})).status,
            200,
        )
        self.assertEqual(
            (await self.client.post("/api/instances/default/command", headers=headers, json={"command": "/list"})).status,
            200,
        )
        rl_cmd = await self.client.post(
            "/api/instances/default/command", headers=headers, json={"command": "/list"}
        )
        self.assertEqual(rl_cmd.status, 429)
        self.assertIn("Retry-After", rl_cmd.headers)


if __name__ == "__main__":
    unittest.main()
