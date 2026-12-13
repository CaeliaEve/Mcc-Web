"""Tests for MCC-web v0.7.0 Phase 2A runtime optimizations."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
import pytest

from mcc_web.config import ConfigManager
from mcc_web.gtnh import auth as auth_mod
from mcc_web.gtnh.auth import AuthError, authenticate_yggdrasil, reset_auth_rate_limits
from mcc_web.gtnh.catalog import ItemCatalog
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.protocol import ItemStack
from mcc_web.gtnh.shared_store import SharedServerStore
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import APP_CTX_KEY, create_app


def test_auth_single_flight_min_interval_and_429_backoff(monkeypatch: pytest.MonkeyPatch):
    reset_auth_rate_limits()
    monkeypatch.setattr(auth_mod, "_AUTH_MIN_INTERVAL", 0.08)

    async def _run() -> None:
        in_flight = 0
        max_concurrent = 0
        auth_calls = 0
        timestamps: list[float] = []
        mode = {"status": 200, "retry_after": None}

        async def auth_handler(request: web.Request) -> web.Response:
            nonlocal in_flight, max_concurrent, auth_calls
            in_flight += 1
            max_concurrent = max(max_concurrent, in_flight)
            auth_calls += 1
            timestamps.append(time.monotonic())
            await asyncio.sleep(0.05)
            in_flight -= 1
            if mode["status"] == 429:
                headers = {}
                if mode["retry_after"] is not None:
                    headers["Retry-After"] = mode["retry_after"]
                return web.json_response({"error": "rate_limited"}, status=429, headers=headers)
            return web.json_response({
                "accessToken": "tok-1",
                "selectedProfile": {
                    "id": "0123456789abcdef0123456789abcdef",
                    "name": "RateBot",
                },
            })

        async def root_handler(_req: web.Request) -> web.Response:
            return web.Response(text="{}")

        app = web.Application()
        app.router.add_get("/", root_handler)
        app.router.add_post("/authserver/authenticate", auth_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        try:
            async with aiohttp.ClientSession() as http:
                # 1. Single-flight lock serializes concurrent auth attempts and enforces min gap
                s1, s2 = await asyncio.gather(
                    authenticate_yggdrasil("same@example.com", "pw", base, session=http),
                    authenticate_yggdrasil("same@example.com", "pw", base, session=http),
                )
                assert s1.username == "RateBot" and s2.username == "RateBot"
                assert max_concurrent == 1
                assert len(timestamps) == 2
                assert timestamps[1] - timestamps[0] >= 0.07

                # 2. HTTP 429 with numeric Retry-After clamps to [30, 900] and sets active cooldown
                mode["status"] = 429
                mode["retry_after"] = "12"
                with pytest.raises(AuthError) as exc1:
                    await authenticate_yggdrasil("same@example.com", "pw", base, session=http)
                assert exc1.value.retryable is True
                assert exc1.value.retry_after == 30.0
                calls_after_429 = auth_calls

                # Subsequent call during cooldown fails fast without making an HTTP call
                with pytest.raises(AuthError) as exc_cached:
                    await authenticate_yggdrasil("same@example.com", "pw", base, session=http)
                assert exc_cached.value.retryable is True
                assert exc_cached.value.retry_after is not None and exc_cached.value.retry_after > 0
                assert auth_calls == calls_after_429

                # 3. Tiered backoff when Retry-After is absent: 60 -> 180 -> 360 -> 600
                reset_auth_rate_limits()
                monkeypatch.setattr(auth_mod, "_AUTH_MIN_INTERVAL", 0.0)
                mode["retry_after"] = None
                observed_tiers: list[float] = []
                for _ in range(4):
                    # Expire active cooldown between iterations while keeping consecutive_429 counter
                    for st in auth_mod._AUTH_RATE_STATES.values():
                        st.cooldown_until = 0.0
                    with pytest.raises(AuthError) as tier_exc:
                        await authenticate_yggdrasil("tier@example.com", "pw", base, session=http)
                    assert tier_exc.value.retry_after is not None
                    observed_tiers.append(tier_exc.value.retry_after)
                assert observed_tiers == [60.0, 180.0, 360.0, 600.0]

                # 4. HTTP-date Retry-After parses and clamps to max 900s
                future_date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=1800))
                parsed_clamped = auth_mod._parse_retry_after(future_date)
                assert parsed_clamped == 900.0

                # 5. Recovery resets 429 tier counter
                for st in auth_mod._AUTH_RATE_STATES.values():
                    st.cooldown_until = 0.0
                mode["status"] = 200
                recovered = await authenticate_yggdrasil("tier@example.com", "pw", base, session=http)
                assert recovered.username == "RateBot"
                key = auth_mod._auth_rate_key("yggdrasil", f"127.0.0.1:{port}", "tier@example.com")
                assert auth_mod._AUTH_RATE_STATES[key].consecutive_429 == 0
        finally:
            reset_auth_rate_limits()
            await runner.cleanup()

    asyncio.run(_run())


def test_slp_gated_reconnect_skips_auth_when_offline_and_falls_back_to_mod_cache(tmp_path: Path, monkeypatch):
    async def _run() -> None:
        auth_mock = AsyncMock()
        monkeypatch.setattr("mcc_web.gtnh.client.authenticate_from_config", auth_mock)
        monkeypatch.setattr(
            "mcc_web.gtnh.client.resolve_minecraft_srv",
            AsyncMock(return_value=("127.0.0.1", 25565, False)),
        )
        ping_mock = AsyncMock(side_effect=OSError("Connection refused"))
        monkeypatch.setattr("mcc_web.gtnh.client.ping_minecraft_server", ping_mock)

        # 1. Offline server during SLP probe -> zero auth API calls, transitions through probing_slp
        seen_states: list[str] = []
        bot = GtnhClient(
            server_host="127.0.0.1",
            server_port=25565,
            account_type="microsoft",
            login="ProbeBot",
            cwd=str(tmp_path),
            auto_restart=False,
            query_mod_list=True,
            slp_gate=True,
        )
        bot.subscribe(lambda ev: seen_states.append(ev["data"]["state"]) if ev.get("type") == "status" else None)

        with pytest.raises(ConnectionError, match="SLP probe failed"):
            await bot._connect_once()

        assert ping_mock.await_count == 1
        assert auth_mock.await_count == 0
        assert "probing_slp" in seen_states

        # 2. Online server with proxy-stripped modinfo -> falls back to fml_mods_cache.json
        bot._save_cached_mod_list({"gregtech": "MC1710", "FML": "7.10.99.99"})
        bot._cached_mod_list.clear()  # Force reload from disk cache
        ping_mock.side_effect = None
        ping_mock.return_value = {"online": True, "modinfo": {"type": "VANILLA", "mods": {}}}
        auth_mock.return_value = auth_mod.authenticate_offline("ProbeBot")
        open_conn = AsyncMock(side_effect=ConnectionRefusedError("stop after handshake setup"))
        monkeypatch.setattr("mcc_web.gtnh.client.open_proxied_connection", open_conn)

        with pytest.raises(ConnectionRefusedError):
            await bot._connect_once()

        assert auth_mock.await_count == 1
        assert bot._handshake_mods == {"gregtech": "MC1710", "FML": "7.10.99.99"}

        # 3. Default slp_gate=None automatically gates reconnects (_retry_count > 0) without auth calls
        auth_mock.reset_mock()
        ping_mock.reset_mock()
        ping_mock.side_effect = OSError("still restarting")
        reconnecting_bot = GtnhClient(
            server_host="127.0.0.1",
            server_port=25565,
            account_type="yggdrasil",
            login="ReconnectBot",
            cwd=str(tmp_path),
            auto_restart=False,
            query_mod_list=True,
        )
        reconnecting_bot._retry_count = 1
        with pytest.raises(ConnectionError, match="SLP probe failed"):
            await reconnecting_bot._connect_once()
        assert ping_mock.await_count == 1
        assert auth_mock.await_count == 0

    asyncio.run(_run())


def test_reconnect_exponential_backoff_and_429_retry_after(monkeypatch: pytest.MonkeyPatch):
    async def _run() -> None:
        sleeps: list[float] = []
        real_sleep = asyncio.sleep

        async def fake_sleep(delay: float) -> None:
            sleeps.append(float(delay))
            await real_sleep(0)

        monkeypatch.setattr("mcc_web.gtnh.client.asyncio.sleep", fake_sleep)

        bot = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login="BackoffBot",
            restart_delay=5.0,
            max_retries=4,
            auto_restart=True,
            query_mod_list=False,
        )
        attempts = 0

        async def fail_connect():
            nonlocal attempts
            attempts += 1
            if attempts == 3:
                raise AuthError("Rate limited", retryable=True, retry_after=90.0, status_code=429)
            raise OSError("server restarting")

        bot._connect_once = fail_connect  # type: ignore[method-assign]
        await bot.start()
        await asyncio.wait_for(bot._runner_task, timeout=3.0)
        # Filter out AFK loop's 1.0s sleeps; reconnect delays must be: 5 -> 10 -> max(20, 90)=90 -> 40
        reconnect_sleeps = [d for d in sleeps if d >= 5.0]
        assert reconnect_sleeps == [5.0, 10.0, 90.0, 40.0]

    asyncio.run(_run())


def test_srv_normalized_shared_server_store(monkeypatch: pytest.MonkeyPatch):
    async def _run() -> None:
        store = SharedServerStore()
        monkeypatch.setattr(
            "mcc_web.gtnh.client.resolve_minecraft_srv",
            AsyncMock(return_value=("backend.gtnh.internal", 25577, True)),
        )
        monkeypatch.setattr(
            "mcc_web.gtnh.client.open_proxied_connection",
            AsyncMock(side_effect=OSError("stop after SRV normalization")),
        )

        bot_a = GtnhClient(
            server_host="play-a.gtnh.example",
            server_port=25565,
            account_type="offline",
            login="BotA",
            mode="gtnh_interactive",
            shared_store=store,
            query_mod_list=False,
            auto_restart=False,
        )
        bot_b = GtnhClient(
            server_host="play-b.gtnh.example",
            server_port=25565,
            account_type="offline",
            login="BotB",
            mode="gtnh_interactive",
            shared_store=store,
            query_mod_list=False,
            auto_restart=False,
        )
        assert bot_a._shared_data is not bot_b._shared_data

        with pytest.raises(OSError):
            await bot_a._connect_once()
        with pytest.raises(OSError):
            await bot_b._connect_once()

        assert bot_a._shared_data is not None
        assert bot_a._shared_data is bot_b._shared_data
        assert store.active_owner_count("backend.gtnh.internal", 25577) == 2
        assert store.stats()["servers"] == 1

        await bot_a.stop()
        await bot_b.stop()
        assert store.stats()["servers"] == 0

    asyncio.run(_run())


def test_start_many_applies_staggered_startup_jitter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async def _run() -> None:
        mgr = MultiInstanceManager(base_dir=str(tmp_path), default_server="127.0.0.1:25565")
        try:
            mgr.create_instance("alt1", "Alt 1", server_host="127.0.0.1", account_type="offline")
            mgr.create_instance("alt2", "Alt 2", server_host="127.0.0.1", account_type="offline")
            delays: dict[str, float] = {}
            for inst_id, pm in mgr.proc_managers.items():
                async def _fake_start(*, start_delay: float = 0.0, _id: str = inst_id) -> bool:
                    delays[_id] = start_delay
                    return True

                monkeypatch.setattr(pm, "start", _fake_start)

            results = await mgr.start_many(["default", "alt1", "alt2"], jitter_min=0.4, jitter_max=2.2)
            assert results == {"default": True, "alt1": True, "alt2": True}
            assert delays["default"] == 0.0
            assert 0.4 <= delays["alt1"] <= 2.2
            assert 0.4 <= (delays["alt2"] - delays["alt1"]) <= 2.2
        finally:
            mgr.close()

    asyncio.run(_run())


def test_item_catalog_reuses_persistent_icons_handle(tmp_path: Path):
    db_path = tmp_path / "catalog.sqlite"
    tar_path = tmp_path / "icons.tar"
    png_a = b"\x89PNG\r\n\x1a\nAAAA"
    png_b = b"\x89PNG\r\n\x1a\nBBBBBBBB"
    tar_bytes = b"\x00" * 16 + png_a + b"\x00" * 8 + png_b
    tar_path.write_bytes(tar_bytes)

    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE items (item_key TEXT, registry TEXT, meta INT, mod_id TEXT, "
        "name_zh TEXT, name_en TEXT, tooltip_zh TEXT, stack_limit INT, durability INT, icon_key TEXT)"
    )
    conn.execute("CREATE TABLE icon_offsets (icon_key TEXT, tar_offset INT, tar_size INT)")
    conn.execute(
        "INSERT INTO items VALUES ('a@0', 'mod:a', 0, 'mod', 'A', 'A', '[]', 64, 0, 'icon_a')"
    )
    conn.execute("INSERT INTO icon_offsets VALUES ('icon_a', ?, ?)", (16, len(png_a)))
    conn.execute("INSERT INTO icon_offsets VALUES ('icon_b', ?, ?)", (16 + len(png_a) + 8, len(png_b)))
    conn.commit()
    conn.close()

    cat = ItemCatalog(db_path=db_path, icons_tar_path=tar_path)
    try:
        assert cat.icons_available is True
        if hasattr(os, "pread"):
            initial_handle = cat._icons_fd
            assert initial_handle is not None
        else:
            initial_handle = cat._icons_fh
            assert initial_handle is not None and not initial_handle.closed

        with patch.object(Path, "open", side_effect=AssertionError("icons.tar must not be reopened per icon read")):
            assert cat.get_icon_png("icon_a") == png_a
            assert cat.get_icon_png("icon_b") == png_b
            assert cat.get_icon_png("icon_a") == png_a

        if hasattr(os, "pread"):
            assert cat._icons_fd == initial_handle
        else:
            assert cat._icons_fh is initial_handle
    finally:
        cat.close()

    assert cat._icons_fd is None
    assert cat._icons_fh is None


class TestWebSocketLazyAndFleetDigest(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.cfg = ConfigManager(str(base / "web_config.json"))
        self.token = self.cfg.create_token()
        self.bot = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login="LazyBot",
            cwd=str(base),
            mode="gtnh_interactive",
            auto_restart=False,
            query_mod_list=False,
        )
        self.bot.inventory.on_set_slot(0, 9, ItemStack(item_id=1, count=16, damage=0))
        self.mgr = MultiInstanceManager(base_dir=str(base), default_proc_mgr=self.bot, cfg_manager=self.cfg)
        return create_app(self.cfg, self.bot, self.mgr)

    async def _drain_until(self, ws, target_types: set[str], timeout: float = 2.0) -> list[dict]:
        seen: list[dict] = []
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            remaining = max(0.05, deadline - asyncio.get_running_loop().time())
            try:
                msg = await asyncio.wait_for(ws.receive_json(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            seen.append(msg)
            if target_types.issubset({m.get("type") for m in seen}):
                break
        return seen

    async def test_lazy_ws_defers_inventory_slots_until_subscribe_view_and_builds_fleet_digest(self):
        headers = {"Authorization": f"Bearer {self.token}"}

        # 1. Lazy WS on tab=terminal receives inventory_summary, NOT full inventory slots
        async with self.client.ws_connect("/ws?instance=default&lazy=1&tab=terminal", headers=headers) as ws:
            initial = await self._drain_until(ws, {"status", "inventory_summary"})
            types = [m.get("type") for m in initial]
            assert "inventory_summary" in types
            assert "inventory" not in types
            summary = next(m["data"] for m in initial if m.get("type") == "inventory_summary")
            assert summary["occupied_slots"] == 1
            assert summary["free_slots"] == 35

            # Live inventory update while on terminal still sends lightweight inventory_summary
            self.bot._emit_inventory()
            live = await self._drain_until(ws, {"inventory_summary"})
            assert any(m.get("type") == "inventory_summary" for m in live)
            assert not any(m.get("type") == "inventory" for m in live)

            # Switching to inventory tab via subscribe_view immediately delivers full inventory snapshot
            await ws.send_json({"action": "subscribe_view", "tab": "inventory"})
            full = await self._drain_until(ws, {"inventory"})
            inv_msg = next(m for m in full if m.get("type") == "inventory")
            assert isinstance(inv_msg["data"].get("main"), list)
            assert len(inv_msg["data"]["main"]) == 27

        # 2. Non-lazy WS keeps backwards-compatible full inventory on connect
        async with self.client.ws_connect("/ws?instance=default", headers=headers) as ws:
            initial_full = await self._drain_until(ws, {"status", "inventory"})
            assert any(m.get("type") == "inventory" for m in initial_full)

        # 3. Fleet digest helper includes live compact summary for every instance
        ctx = self.app[APP_CTX_KEY]
        digest = ctx.build_fleet_digest()
        assert len(digest) == 1
        entry = digest[0]
        assert entry["id"] == "default"
        assert entry["mode"] == "gtnh_interactive"
        assert entry["free_slots"] == 35
