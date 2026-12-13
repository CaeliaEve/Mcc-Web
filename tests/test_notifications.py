"""Notification Center tests with fake HTTP and DNS."""

import asyncio
import json
import os
import re
import socket
import stat
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

import aiohttp
import pytest

from mcc_web import notifications
from mcc_web.notifications import DEFAULT_EVENTS, VALID_EVENT_TYPES, NotificationManager, redact_secrets


DISCORD_URL = "https://canary.discord.com/api/webhooks/123456789/notify_test.secret-123/"
BOT_TOKEN = "987654321:ABCDEFghijklmnOPQRST_-0123"
WEBHOOK_URL = "https://alerts.example/private-hook?key=secret"
PROXY_URL = "http://notify-user:proxy-password@proxy.example:8080"
ENV_NAMES = ("MCC_NOTIFY_PROXY", "MCC_DISCORD_API_BASE", "MCC_TELEGRAM_API_BASE", "MCC_NOTIFY_ALLOW_PRIVATE_URLS")


def discord(**kwargs):
    return {"type": "discord", "name": "Discord alerts", "webhook_url": DISCORD_URL, **kwargs}


def telegram(**kwargs):
    return {"type": "telegram", "name": "Telegram alerts", "bot_token": BOT_TOKEN, "chat_id": "-1001234", **kwargs}


def webhook(**kwargs):
    return {"type": "webhook", "name": "Web alerts", "webhook_url": WEBHOOK_URL, **kwargs}


class FakeSession:
    def __init__(self, *outcomes):
        self.calls = []
        self.outcomes = deque(outcomes)
        self.close_count = 0

    @asynccontextmanager
    async def post(self, url, **options):
        assert self.close_count == 0
        self.calls.append((url, options))
        outcome = self.outcomes.popleft() if self.outcomes else 204
        if isinstance(outcome, Exception):
            raise outcome
        yield SimpleNamespace(status=outcome)

    async def close(self):
        self.close_count += 1


def fake_dns(monkeypatch, *ip_addresses):
    answers = [
        (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443, 0, 0))
        if ":" in ip else (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))
        for ip in ip_addresses
    ]
    lookup = AsyncMock(return_value=answers)
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    return lookup


@pytest.fixture(autouse=True)
def clean_notification_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def delivery(tmp_path):
    http = FakeSession()
    return NotificationManager(tmp_path / "notifications.json", http_session_factory=lambda: http), http


def test_crud_persistence_atomic_replace_and_public_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "config" / "notifications.json"
    manager = NotificationManager(str(path))
    assert manager.list_channels() == []
    assert not path.exists()

    replacements = []
    real_replace = os.replace

    def inspect_replace(source, destination):
        assert Path(source).parent == destination.parent == path.parent
        assert source != destination
        assert isinstance(json.loads(Path(source).read_text(encoding="utf-8"))["channels"], list)
        replacements.append(destination)
        real_replace(source, destination)

    monkeypatch.setattr(notifications.os, "replace", inspect_replace)
    channel = manager.create_channel(discord(name="  主频道  ", instances=["one"], keywords=["urgent"]))
    channel_id = channel["id"]
    assert re.fullmatch(r"[a-f0-9]{12}", channel_id)
    assert channel == {
        "id": channel_id, "name": "主频道", "type": "discord", "enabled": True,
        "lang": "en", "instances": ["one"], "events": DEFAULT_EVENTS,
        "keywords": ["urgent"], "cooldown_seconds": 30, "moon_lead_minutes": 10, "has_secret": True,
        "masked_target": "https://discord.com/api/webhooks/123456789/***", "masked_secret": "***",
    }
    assert NotificationManager(path).list_channels() == [channel]
    assert DISCORD_URL in path.read_text(encoding="utf-8")
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    channel["events"].clear()
    channel["instances"].append("two")
    snapshot = manager.get_snapshot()
    assert snapshot["channels"][0]["events"] == DEFAULT_EVENTS
    assert snapshot["channels"][0]["instances"] == ["one"]
    assert snapshot["event_types"] == list(VALID_EVENT_TYPES)
    assert snapshot["history"] == []

    updated = manager.update_channel(channel_id, {"enabled": False, "lang": "zh-CN", "id": "ignored"})
    assert updated == {**snapshot["channels"][0], "enabled": False, "lang": "zh-CN"}
    assert NotificationManager(path).list_channels() == [updated]
    assert manager.update_channel("missing", {}) is None
    assert not manager.delete_channel("missing")
    assert manager.delete_channel(channel_id)
    assert NotificationManager(path).list_channels() == []
    assert replacements == [path, path, path]
    assert list(path.parent.iterdir()) == [path]


def test_failed_atomic_replace_preserves_disk_and_memory(tmp_path, monkeypatch):
    path = tmp_path / "notifications.json"
    manager = NotificationManager(path)
    channel = manager.create_channel(webhook())
    original = path.read_bytes()
    monkeypatch.setattr(notifications.os, "replace", Mock(side_effect=OSError("replace failed")))

    with pytest.raises(OSError, match="replace failed"):
        manager.update_channel(channel["id"], {"name": "Should not be committed"})

    assert path.read_bytes() == original
    assert manager.list_channels() == [channel]
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("content", [b"{truncated", b"null", b'{"channels": {}}', b"\xff"])
def test_corrupt_config_loads_empty_and_can_be_replaced(tmp_path, content):
    path = tmp_path / "notifications.json"
    path.write_bytes(content)
    manager = NotificationManager(path)
    assert manager.list_channels() == []
    created = manager.create_channel(telegram())
    assert NotificationManager(path).list_channels() == [created]


@pytest.mark.parametrize(
    ("settings", "key", "target", "mask"),
    [
        (discord(), "webhook_url", "https://discord.com/api/webhooks/123456789/***", "***"),
        (telegram(thread_id=9), "bot_token", "-1001234", "987654321:***0123"),
        (webhook(), "webhook_url", "https://alerts.example/***", "***"),
    ],
)
def test_partial_patch_retains_secrets_and_all_public_reads_are_masked(tmp_path, settings, key, target, mask):
    path = tmp_path / "notifications.json"
    manager = NotificationManager(path)
    channel = manager.create_channel(settings)
    assert channel["masked_target"] == target
    assert channel["masked_secret"] == mask
    if settings["type"] == "telegram":
        assert (channel["chat_id"], channel["thread_id"]) == ("-1001234", 9)
    else:
        assert "chat_id" not in channel and "thread_id" not in channel
    for patch in ({"name": "Renamed"}, {key: ""}, {key: "  "}, {key: None}):
        channel = manager.update_channel(channel["id"], patch)
        assert channel["has_secret"]
        assert channel["masked_target"] == target
        assert channel["masked_secret"] == mask
        assert "webhook_url" not in channel and "bot_token" not in channel
        assert settings[key] in path.read_text(encoding="utf-8")
    assert settings[key] not in json.dumps(manager.get_snapshot())


def test_changing_channel_type_requires_new_credentials_and_discards_old_ones(tmp_path):
    path = tmp_path / "notifications.json"
    manager = NotificationManager(path)
    channel_id = manager.create_channel(discord())["id"]

    with pytest.raises(ValueError):
        manager.update_channel(channel_id, {"type": "webhook"})
    with pytest.raises(ValueError):
        manager.update_channel(channel_id, {"type": "telegram", "chat_id": "@server_chat", "bot_token": ""})

    changed = manager.update_channel(channel_id, {"type": "telegram", "chat_id": -1234, "bot_token": BOT_TOKEN})
    assert changed["id"] == channel_id
    assert changed["chat_id"] == -1234
    assert changed["thread_id"] is None
    stored = json.loads(path.read_text(encoding="utf-8"))["channels"][0]
    assert "webhook_url" not in stored and stored["bot_token"] == BOT_TOKEN

    changed = manager.update_channel(channel_id, {"type": "webhook", "webhook_url": WEBHOOK_URL})
    assert changed["type"] == "webhook"
    stored = json.loads(path.read_text(encoding="utf-8"))["channels"][0]
    assert all(key not in stored for key in ("chat_id", "thread_id", "bot_token"))


def test_channel_limit_and_generated_id_collision(tmp_path, monkeypatch):
    manager = NotificationManager(tmp_path / "notifications.json")
    ids = [f"{index:012x}" for index in range(20)]
    generate = Mock(side_effect=[ids[0], *ids])
    monkeypatch.setattr(notifications.secrets, "token_hex", generate)
    assert [manager.create_channel(webhook())["id"] for _ in ids] == ids
    assert generate.call_count == 21
    with pytest.raises(ValueError, match="20"):
        manager.create_channel(webhook())


@pytest.mark.parametrize(
    "settings",
    [
        {"type": "email"}, {"name": ""}, {"name": "x" * 65}, {"lang": "fr"},
        {"cooldown_seconds": -1}, {"cooldown_seconds": 3601}, {"cooldown_seconds": True},
        {"cooldown_seconds": "30"}, {"enabled": "false"}, {"events": ["test"]},
        {"events": "offline"}, {"instances": [5]}, {"keywords": [""]},
        {"keywords": ["word"] * 33}, {"keywords": ["x" * 121]}, {"keywords": ["/[/"]},
    ],
)
def test_rejects_bad_channel_settings_without_writing(tmp_path, settings):
    path = tmp_path / "notifications.json"
    manager = NotificationManager(path)
    with pytest.raises(ValueError):
        manager.create_channel(webhook(**settings))
    assert not path.exists()


@pytest.mark.parametrize(
    "url",
    [
        "http://discord.com/api/webhooks/123/abc", "https://discord.com.example/api/webhooks/123/abc",
        "https://discord.com@example.net/api/webhooks/123/abc",
        "https://user:pass@discord.com/api/webhooks/123/abc",
        "https://discord.com/api/webhooks/abc/abc", "https://discord.com/api/webhooks/123/token!x",
        "https://discord.com/api/webhooks/123/abc/extra", "https://discord.com/api/webhooks/123/abc?wait=1",
        "https://discord.com/api/webhooks/123/abc?", "https://discord.com/api/webhooks/123/abc#anchor",
    ],
)
def test_rejects_invalid_discord_webhooks(tmp_path, url):
    manager = NotificationManager(tmp_path / "notifications.json")
    with pytest.raises(ValueError):
        manager.create_channel(discord(webhook_url=url))


def test_accepts_all_supported_discord_hosts(tmp_path):
    manager = NotificationManager(tmp_path / "notifications.json")
    for host in ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"):
        channel = manager.create_channel(discord(webhook_url=f"https://{host}/api/webhooks/123/token"))
        assert channel["masked_target"] == "https://discord.com/api/webhooks/123/***"


@pytest.mark.parametrize(
    "settings",
    [
        {"bot_token": "123:short"}, {"bot_token": "not-a-number:abcdefghijklmnopqrstuvwxyz"},
        {"bot_token": "123:abcdefghijklmnopqrstuvwxyz!"}, {"chat_id": ""}, {"chat_id": "chat"},
        {"chat_id": "@abc"}, {"chat_id": True}, {"chat_id": 1.2},
        {"thread_id": 0}, {"thread_id": -1}, {"thread_id": True}, {"thread_id": "9"},
    ],
)
def test_rejects_invalid_telegram_credentials_and_identifiers(tmp_path, settings):
    manager = NotificationManager(tmp_path / "notifications.json")
    with pytest.raises(ValueError):
        manager.create_channel(telegram(**settings))


@pytest.mark.parametrize(
    "url",
    [
        "http://alerts.example/hook", "file:///tmp/notifications", "https:///path",
        "https://user:pass@alerts.example/hook", "https://@alerts.example/hook",
        "https://alerts.example:abc/hook", "https://alerts.example\\elsewhere/path",
    ],
)
def test_rejects_malformed_or_insecure_custom_webhooks(tmp_path, url):
    manager = NotificationManager(tmp_path / "notifications.json")
    with pytest.raises(ValueError):
        manager.create_channel(webhook(webhook_url=url))


def test_private_literals_need_operator_opt_in_on_create_update_and_delivery(tmp_path, monkeypatch):
    path = tmp_path / "notifications.json"
    manager = NotificationManager(path)
    public_id = manager.create_channel(webhook())["id"]
    hosts = ("127.0.0.1", "10.0.0.1", "169.254.169.254", "[::1]", "[::ffff:127.0.0.1]")
    for host in hosts:
        settings = webhook(webhook_url=f"https://{host}/hook", allow_private_urls=True)
        with pytest.raises(ValueError, match="public IP"):
            manager.create_channel(settings)
        with pytest.raises(ValueError, match="public IP"):
            manager.update_channel(public_id, settings)

    monkeypatch.setenv("MCC_NOTIFY_ALLOW_PRIVATE_URLS", "TrUe")
    channels = [manager.create_channel(webhook(webhook_url=f"http://{host}/hook")) for host in hosts]
    assert channels[3]["masked_target"] == "http://[::1]/***"
    with pytest.raises(ValueError, match="username or password"):
        manager.create_channel(webhook(webhook_url="http://user:password@127.0.0.1/hook"))

    async def run():
        dns = fake_dns(monkeypatch)
        http = FakeSession()
        reloaded = NotificationManager(path, http_session_factory=lambda: http)
        try:
            for channel in channels:
                assert (await reloaded.send_test(channel["id"]))["ok"]
            monkeypatch.setenv("MCC_NOTIFY_ALLOW_PRIVATE_URLS", "false")
            assert not reloaded.get_network_status()["allow_private_urls"]
            assert len(NotificationManager(path).list_channels()) == 1 + len(hosts)
            for channel in channels:
                result = await reloaded.send_test(channel["id"])
                assert result == {"ok": False, "status_code": None, "error": "Custom webhooks require HTTPS"}
            assert [url for url, _ in http.calls] == [f"http://{host}/hook" for host in hosts]
            dns.assert_not_awaited()
        finally:
            await reloaded.close()

    asyncio.run(run())


@pytest.mark.parametrize("value", ("1", "true", "YeS", " true "))
def test_private_url_flag_is_read_dynamically(delivery, monkeypatch, value):
    manager, _ = delivery
    assert not manager.get_network_status()["allow_private_urls"]
    monkeypatch.setenv("MCC_NOTIFY_ALLOW_PRIVATE_URLS", value)
    assert manager.get_network_status()["allow_private_urls"]


def test_dns_checks_every_answer_and_fails_closed(delivery, monkeypatch):
    manager, http = delivery
    monkeypatch.setenv("MCC_NOTIFY_PROXY", PROXY_URL)
    channel_id = manager.create_channel(webhook(webhook_url="https://alerts.example:8443/hook"))["id"]

    async def run():
        try:
            for ip in (
                "127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1",
                "::ffff:100.64.0.1", "224.0.0.1", "240.0.0.1", "0.0.0.0", "fe80::1",
            ):
                dns = fake_dns(monkeypatch, "8.8.8.8", ip)
                result = await manager.send_test(channel_id)
                assert result["ok"] is False and result["status_code"] is None, ip
                assert "public IP" in result["error"]
                dns.assert_awaited_once_with("alerts.example", 8443, type=socket.SOCK_STREAM)
            dns = fake_dns(monkeypatch)
            assert not (await manager.send_test(channel_id))["ok"]
            dns.side_effect = socket.gaierror("lookup failed")
            assert "could not be resolved" in (await manager.send_test(channel_id))["error"]
            assert not http.calls

            fake_dns(monkeypatch, "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.4.4")
            assert await manager.send_test(channel_id) == {"ok": True, "status_code": 204, "error": None}
            assert len(http.calls) == 1
            assert http.calls[0][1]["proxy"] == PROXY_URL
        finally:
            await manager.close()

    asyncio.run(run())


def test_direct_connector_uses_only_the_checked_dns_answers(tmp_path, monkeypatch):
    class ConnectorSession(FakeSession):
        def __init__(self, *, connector, **kwargs):
            super().__init__()
            self.resolver = connector["resolver"]
            assert connector["force_close"] and not connector["use_dns_cache"]

        @asynccontextmanager
        async def post(self, url, **options):
            origin = urlsplit(url)
            answers = await self.resolver.resolve(origin.hostname, 443)
            assert [answer["host"] for answer in answers] == ["8.8.8.8", "2606:4700:4700::1111"]
            async with super().post(url, **options) as response:
                yield response

    monkeypatch.setattr(notifications.aiohttp, "TCPConnector", lambda **kwargs: kwargs)
    monkeypatch.setattr(notifications.aiohttp, "ClientSession", ConnectorSession)
    manager = NotificationManager(tmp_path / "notifications.json")
    channel = manager.create_channel(webhook())

    async def run():
        dns = fake_dns(monkeypatch, "8.8.8.8", "2606:4700:4700::1111")
        try:
            assert (await manager.send_test(channel["id"]))["ok"]
            dns.assert_awaited_once_with("alerts.example", 443, type=socket.SOCK_STREAM)
        finally:
            await manager.close()

    asyncio.run(run())


def test_operator_proxy_and_relays_are_dynamic_and_cannot_be_set_in_a_channel(delivery, monkeypatch, tmp_path):
    manager, http = delivery
    spoof = {
        "proxy": "http://not-the-proxy.example",
        "api_base": "https://not-the-relay.example",
        "MCC_NOTIFY_PROXY": "http://not-the-proxy.example",
        "allow_private_urls": True,
    }
    d = manager.create_channel(discord(**spoof))["id"]
    t = manager.create_channel(telegram(**spoof))["id"]
    assert all(name not in (tmp_path / "notifications.json").read_text(encoding="utf-8") for name in spoof)
    assert manager.get_network_status() == dict.fromkeys(
        ("proxy_configured", "telegram_relay_configured", "discord_relay_configured", "allow_private_urls"), False,
    )

    async def run():
        try:
            assert (await manager.send_test(d))["ok"]
            assert (await manager.send_test(t))["ok"]
            monkeypatch.setenv("MCC_NOTIFY_PROXY", f" {PROXY_URL} ")
            monkeypatch.setenv("MCC_DISCORD_API_BASE", " http://dc-relay.example:8000/unused-prefix/ ")
            monkeypatch.setenv("MCC_TELEGRAM_API_BASE", "https://tg-relay.example/bots/")
            monkeypatch.setenv("MCC_NOTIFY_ALLOW_PRIVATE_URLS", "yes")
            assert (await manager.send_test(d))["ok"]
            assert (await manager.send_test(t))["ok"]

            snapshot = manager.get_snapshot()
            assert snapshot["network"] == dict.fromkeys(
                ("proxy_configured", "telegram_relay_configured", "discord_relay_configured", "allow_private_urls"), True,
            )
            assert not any(value in json.dumps(snapshot) for value in (
                PROXY_URL, "proxy-password", "dc-relay.example", "tg-relay.example", DISCORD_URL, BOT_TOKEN,
            ))
        finally:
            await manager.close()

    asyncio.run(run())
    assert [url for url, _ in http.calls] == [
        DISCORD_URL, f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        f"http://dc-relay.example:8000{urlsplit(DISCORD_URL).path}",
        f"https://tg-relay.example/bots/bot{BOT_TOKEN}/sendMessage",
    ]
    assert all("proxy" not in options for _, options in http.calls[:2])
    assert all(options["proxy"] == PROXY_URL for _, options in http.calls[2:])
    for _, options in http.calls:
        assert isinstance(options["timeout"], aiohttp.ClientTimeout) and options["timeout"].total == 12
        assert options["allow_redirects"] is False
    assert http.close_count == 1


@pytest.mark.parametrize("value", ["ftp://relay.example", "https:///no-host", "http://relay.example:bad"])
def test_invalid_relay_overrides_fall_back_to_defaults(delivery, monkeypatch, value):
    manager, http = delivery
    monkeypatch.setenv("MCC_DISCORD_API_BASE", value)
    monkeypatch.setenv("MCC_TELEGRAM_API_BASE", value)
    d = manager.create_channel(discord())["id"]
    t = manager.create_channel(telegram(chat_id="@server_chat"))["id"]

    async def run():
        try:
            await manager.send_test(d)
            await manager.send_test(t)
        finally:
            await manager.close()

    asyncio.run(run())
    assert [url for url, _ in http.calls] == [DISCORD_URL, f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"]
    assert not manager.get_network_status()["discord_relay_configured"]
    assert not manager.get_network_status()["telegram_relay_configured"]


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_all_event_types_use_localized_webhook_payloads(delivery, monkeypatch, lang):
    manager, http = delivery
    channel = manager.create_channel(webhook(
        events=list(VALID_EVENT_TYPES), lang=lang, cooldown_seconds=0, keywords=["rare"],
    ))

    # The test delivery uses the same open HTTP session as the worker.
    async def run():
        fake_dns(monkeypatch, "8.8.8.8")
        await manager.start()
        try:
            for event, data in (
                ("status", {"in_game": "offline"}),
                ("status", {"in_game": "connecting"}),
                ("status", {"in_game": "online"}),
                ("status", {"in_game": "online"}),
                ("disconnect_reason", {"reason": "Server restart", "kicked": True}),
                ("status", {"in_game": "offline"}),
                ("status", {"in_game": "offline"}),
                ("relog_exhausted", {"reason": "No route", "max_retries": 4}),
                ("auth_prompt", {"type": "auth_error", "code": "ignored"}),
                ("auth_prompt", {"type": "microsoft_device_code", "code": "ABCD", "url": "https://example.com"}),
                ("vending_auto_buy_round", {"ok": True, "bought": 0}),
                ("vending_auto_buy_round", {"ok": True, "bought": "3"}),
                ("vending_auto_buy_round", {"ok": False, "error": "Out of stock"}),
                ("quests", {"synced": True, "claimable_count": 2}),
                ("device_gui", {"status": "success"}),
                ("device_gui", {"status": "timeout", "error": "GUI did not open"}),
                ("chat", {"text": "A §aRARE §Ritem"}),
                ("low_health", {"health": 4.5, "threshold": 6.0, "action": "disconnect"}),
                ("player_died", {"health": 0.0, "auto_respawn": True, "reason": "Slain"}),
                ("low_tps", {"tps": 11.2, "threshold": 15.0}),
                ("nearby_player", {"player": "Alex", "dim": 0, "x": 120, "y": 64, "z": -80, "distance": 14.5}),
                ("moon_phase", {
                    "day": 9, "clock": "16:00", "moon_phase_key": "full_moon", "moon_phase_emoji": "🌕",
                    "daylight_frozen": False, "is_full_moon_night": False,
                    "full_moon_epoch": 1, "full_moon_eta_sec": 300,
                }),
            ):
                manager.handle_instance_event("one", "Survival", event, data)
            await asyncio.wait_for(manager._queue.join(), timeout=1)
            assert (await manager.send_test(channel["id"]))["ok"]
        finally:
            await manager.close()

    asyncio.run(run())
    payloads = [options["json"] for _, options in http.calls]
    assert [p["event"] for p in payloads] == [*VALID_EVENT_TYPES, "test"]
    assert [p["severity"] for p in payloads] == [
        "success", "warning", "error", "warning", "success", "error", "info", "warning", "info",
        "warning", "error", "warning", "warning", "info", "info",
    ]
    assert [p["fields"] for p in payloads] == [
        {}, {"reason": "Server restart"}, {"reason": "No route", "attempts": 4},
        {"code": "ABCD", "url": "https://example.com"}, {"bought": 3}, {"error": "Out of stock"},
        {"count": 2, "delta": 2}, {"status": "timeout", "error": "GUI did not open"},
        {"text": "A RARE item", "keyword": "rare"},
        {"health": 4.5, "threshold": 6.0, "action": "disconnect"},
        {"health": 0.0, "auto_respawn": True, "reason": "Slain"},
        {"tps": 11.2, "threshold": 15.0},
        {"player": "Alex", "dim": 0, "x": 120, "y": 64, "z": -80, "distance": 14.5},
        {
            "day": 9, "clock": "16:00", "moon_phase": "🌕 full_moon", "eta": "5m",
            "full_moon_eta_sec": 300, "full_moon_epoch": 1, "is_full_moon_night": False,
        },
        {},
    ]
    for payload in payloads:
        assert payload["source"] == "mcc-web"
        assert datetime.fromisoformat(payload["timestamp"]).utcoffset() == timedelta(0)
        assert (payload["instance_id"], payload["instance_name"]) == (
            (None, None) if payload["event"] == "test" else ("one", "Survival")
        )
        for field in ("title", "message"):
            assert payload[field]
            assert bool(re.search(r"[\u4e00-\u9fff]", payload[field])) == (lang == "zh-CN")


def test_login_kick_alerts_once_and_disconnect_reason_is_cleared(delivery, monkeypatch):
    manager, http = delivery
    manager.create_channel(webhook(events=["offline"], cooldown_seconds=0))

    async def run():
        fake_dns(monkeypatch, "8.8.8.8")
        events = [
            ("status", {"in_game": "offline"}),
            ("disconnect_reason", {"reason": "Login rejected", "kicked": True}),
            ("status", {"in_game": "offline"}),
            ("status", {"in_game": "offline"}),
            ("status", {"in_game": "online"}),
            ("disconnect_reason", {"reason": "Graceful restart", "kicked": False}),
            ("status", {"in_game": "offline"}),
            ("status", {"in_game": "online"}),
            ("status", {"in_game": "offline"}),
        ]
        for kind, payload in events:
            manager.handle_instance_event("one", "One", kind, payload)
        await manager.start()
        await manager.close()

    asyncio.run(run())
    assert [options["json"]["fields"] for _, options in http.calls] == [
        {"reason": "Login rejected"}, {"reason": "Graceful restart"}, {},
    ]


def test_cooldown_is_per_channel_instance_and_event_and_applies_at_event_time(delivery, monkeypatch):
    manager, http = delivery
    manager.create_channel(webhook(events=["vending_autobuy", "block_keeper_error"]))
    manager.create_channel(webhook(webhook_url="https://other.example/hook", events=["vending_autobuy"],
                                   cooldown_seconds=60, instances=["one"]))
    now = 100
    monkeypatch.setattr(notifications, "time", SimpleNamespace(monotonic=lambda: now))

    def buy(inst_id, amount):
        manager.handle_instance_event(inst_id, inst_id, "vending_auto_buy_round", {"bought": amount})

    buy("one", 1)
    now = 101
    buy("one", 2)
    buy("two", 3)
    manager.handle_instance_event("one", "one", "device_gui", {"status": "error"})
    now = 129
    buy("one", 4)
    now = 130
    buy("one", 5)
    now = 160
    buy("one", 6)

    async def run():
        fake_dns(monkeypatch, "8.8.8.8")
        await manager.start()
        await manager.close()

    asyncio.run(run())
    assert [
        (url, data["instance_id"], data["event"], data["fields"].get("bought"))
        for url, options in http.calls if (data := options["json"])
    ] == [
        (WEBHOOK_URL, "one", "vending_autobuy", 1),
        ("https://other.example/hook", "one", "vending_autobuy", 1),
        (WEBHOOK_URL, "two", "vending_autobuy", 3),
        (WEBHOOK_URL, "one", "block_keeper_error", None),
        (WEBHOOK_URL, "one", "vending_autobuy", 5),
        (WEBHOOK_URL, "one", "vending_autobuy", 6),
        ("https://other.example/hook", "one", "vending_autobuy", 6),
    ]


def test_device_code_dedup_and_relog_exhausted_bypass_cooldown(delivery, monkeypatch):
    manager, http = delivery
    manager.create_channel(webhook(events=["ms_auth_code", "relog_exhausted"], cooldown_seconds=3600))

    def auth(code, inst_id="one"):
        manager.handle_instance_event(inst_id, inst_id, "auth_prompt", {
            "type": "microsoft_device_code", "code": code,
        } if code else None)

    auth("CODE-A")
    auth("CODE-A")
    auth("CODE-B")
    auth("CODE-B", inst_id="two")
    auth(None)
    auth("CODE-B")
    manager.forget_instance("one")
    auth("CODE-B")
    manager.handle_instance_event("one", "One", "relog_exhausted", None)
    manager.handle_instance_event("one", "One", "relog_exhausted", None)

    async def run():
        fake_dns(monkeypatch, "8.8.8.8")
        await manager.start()
        await manager.close()

    asyncio.run(run())
    payloads = [options["json"] for _, options in http.calls]
    assert [(p["instance_id"], p["fields"]["code"]) for p in payloads if p["event"] == "ms_auth_code"] == [
        ("one", "CODE-A"), ("one", "CODE-B"), ("two", "CODE-B"), ("one", "CODE-B"), ("one", "CODE-B"),
    ]
    assert [p["event"] for p in payloads[-2:]] == ["relog_exhausted", "relog_exhausted"]
    assert "CODE-A" not in json.dumps(manager.get_snapshot())


def test_quests_alert_on_increases_and_reset_on_disconnect_and_forget(delivery, monkeypatch):
    manager, http = delivery
    manager.create_channel(webhook(events=["quest_claimable"], cooldown_seconds=0))

    def emit(kind, data):
        manager.handle_instance_event("one", "One", kind, data)

    def quests(count, synced=True):
        emit("quests", {"claimable_count": count, "synced": synced})

    emit("status", {"in_game": "online"})
    quests(200, synced=False)
    quests(2)
    quests(2)
    quests(1)
    quests(2)
    quests(5)
    quests(0)
    quests(2)
    emit("status", {"in_game": "offline"})
    quests(2)
    emit("disconnect_reason", {"reason": "Kicked", "kicked": True})
    quests(2)
    manager.forget_instance("one")
    quests(2)

    async def run():
        fake_dns(monkeypatch, "8.8.8.8")
        await manager.start()
        await manager.close()

    asyncio.run(run())
    assert [options["json"]["fields"] for _, options in http.calls] == [
        {"count": count, "delta": delta} for count, delta in [(2, 2), (2, 1), (5, 3), (2, 2), (2, 2), (2, 2), (2, 2)]
    ]


def test_chat_keyword_routing_considers_channel_filters_and_strips_mc_colors(delivery, monkeypatch):
    manager, http = delivery
    settings = {"events": ["chat_keyword"], "cooldown_seconds": 0}
    manager.create_channel(webhook(**settings, keywords=["ALARM", "market", "42"]))
    manager.create_channel(webhook(**settings, webhook_url="https://regex.example/hook",
                                   instances=["one"], keywords=[r"/^Market: \d+$/"]))
    manager.create_channel(webhook(**settings, webhook_url="https://disabled.example/hook",
                                   enabled=False, keywords=["market"]))
    manager.create_channel(webhook(webhook_url="https://unsubscribed.example/hook", events=["online"], keywords=["market"]))

    for inst, message in [
        ("one", "§CMar§aket: 42§r"), ("two", "Market: 11"),
        ("one", "§oALaRm"), ("one", "Unrelated text"), ("one", "§f"),
    ]:
        manager.handle_instance_event(inst, inst, "chat", {"text": message})

    async def run():
        fake_dns(monkeypatch, "8.8.8.8")
        await manager.start()
        await manager.close()

    asyncio.run(run())
    assert [(url, options["json"]["fields"]) for url, options in http.calls] == [
        (WEBHOOK_URL, {"text": "Market: 42", "keyword": "market"}),
        ("https://regex.example/hook", {"text": "Market: 42", "keyword": r"/^Market: \d+$/"}),
        (WEBHOOK_URL, {"text": "Market: 11", "keyword": "market"}),
        (WEBHOOK_URL, {"text": "ALaRm", "keyword": "ALARM"}),
    ]


def test_discord_embed_and_telegram_html_with_thread_id(delivery):
    manager, http = delivery
    d = manager.create_channel(discord(events=["ms_auth_code"]))["id"]
    t = manager.create_channel(telegram(lang="zh-CN", events=["ms_auth_code"], thread_id=9))["id"]
    manager.create_channel(telegram(name="Unthreaded", chat_id="@global_alerts", events=["ms_auth_code"]))
    manager.handle_instance_event("one", '<Steve & "Alex">', "auth_prompt", {
        "type": "microsoft_device_code", "code": "<A&B>", "url": "https://example.com/?x=1&y=2",
    })

    async def run():
        await manager.start()
        try:
            await asyncio.wait_for(manager._queue.join(), timeout=1)
            await manager.send_test(d)
            await manager.send_test(t)
        finally:
            await manager.close()

    asyncio.run(run())
    embed = http.calls[0][1]["json"]["embeds"][0]
    assert embed["title"] == "Microsoft sign-in required"
    assert embed["description"] and type(embed["color"]) is int
    assert embed["footer"] == {"text": "MCC-web"}
    assert datetime.fromisoformat(embed["timestamp"]).utcoffset() == timedelta(0)
    assert {field["name"]: field["value"] for field in embed["fields"]} == {
        "Instance": '<Steve & "Alex">', "Device code": "<A&B>", "Verification page": "https://example.com/?x=1&y=2",
    }
    message = http.calls[1][1]["json"]
    assert message["chat_id"] == "-1001234" and message["message_thread_id"] == 9
    assert message["parse_mode"] == "HTML" and message["disable_web_page_preview"] is True
    assert "<b>需要登录 Microsoft 账户</b>" in message["text"]
    assert "<b>设备代码:</b> &lt;A&amp;B&gt;" in message["text"]
    assert "&lt;Steve &amp; &quot;Alex&quot;&gt;" in message["text"]
    assert "?x=1&amp;y=2" in message["text"]
    assert "message_thread_id" not in http.calls[2][1]["json"]
    assert http.calls[3][1]["json"]["embeds"][0]["title"] == "Notification test"
    assert "<b>通知测试</b>" in http.calls[4][1]["json"]["text"]


def test_redaction_replaces_complete_overlapping_secrets():
    assert redact_secrets(f"Error at https://example.com/bot{BOT_TOKEN}: {BOT_TOKEN}", (
        BOT_TOKEN, "", f"https://example.com/bot{BOT_TOKEN}",
    )) == "Error at [REDACTED]: [REDACTED]"


def test_event_and_test_errors_do_not_expose_targets_or_proxy_credentials(delivery, monkeypatch):
    manager, http = delivery
    relay = "http://discord-relay.example"
    monkeypatch.setenv("MCC_DISCORD_API_BASE", relay)
    monkeypatch.setenv("MCC_NOTIFY_PROXY", PROXY_URL)
    discord_token = urlsplit(DISCORD_URL).path.rstrip("/").rsplit("/", 1)[-1]
    relay_target = relay + urlsplit(DISCORD_URL).path
    error = RuntimeError(f"failed: {relay_target}, {DISCORD_URL}, {BOT_TOKEN}, {WEBHOOK_URL}, {PROXY_URL}, {discord_token}")
    http.outcomes.extend([error, error, 204])

    manager.create_channel(telegram(enabled=False))
    manager.create_channel(webhook(enabled=False))
    channel = manager.create_channel(discord(name=PROXY_URL))
    manager.handle_instance_event("one", WEBHOOK_URL, "relog_exhausted", {})

    async def run():
        await manager.start()
        try:
            await asyncio.wait_for(manager._queue.join(), timeout=1)
            assert await manager.send_test("missing") is None
            response = await manager.send_test(channel["id"])
            assert response["error"].count("[REDACTED]") == 6
            assert not response["ok"] and response["status_code"] is None
            assert (await manager.send_test(channel["id"]))["ok"]
            return response
        finally:
            await manager.close()

    response = asyncio.run(run())
    snapshot = manager.get_snapshot()
    assert [result["event"] for result in snapshot["history"]] == ["test", "test", "relog_exhausted"]
    assert snapshot["history"][1]["error"] == response["error"]
    assert snapshot["history"][2]["instance_name"] == "[REDACTED]"
    assert snapshot["history"][2]["channel_name"] == "[REDACTED]"
    for value in (DISCORD_URL, BOT_TOKEN, WEBHOOK_URL, PROXY_URL, "proxy-password", discord_token, relay):
        assert value not in json.dumps({"result": response, "snapshot": snapshot})


def test_custom_webhook_error_redacts_a_url_normalized_by_http_client(delivery, monkeypatch):
    manager, http = delivery
    channel_id = manager.create_channel(webhook(
        webhook_url="https://ALERTS.example:443/private-hook?key=secret",
    ))["id"]
    http.outcomes.append(RuntimeError(f"Request failed for {WEBHOOK_URL}"))

    async def run():
        fake_dns(monkeypatch, "8.8.8.8")
        try:
            return await manager.send_test(channel_id)
        finally:
            await manager.close()

    result = asyncio.run(run())
    assert result == {"ok": False, "status_code": None, "error": "Request failed for [REDACTED]"}
    assert manager.get_snapshot()["history"][0]["error"] == result["error"]


def test_send_test_reports_http_failures_and_timeouts_even_for_disabled_channel(delivery):
    manager, http = delivery
    channel_id = manager.create_channel(telegram(enabled=False))["id"]
    http.outcomes.extend([302, 429, asyncio.TimeoutError(), 200])

    async def run():
        try:
            for status in [302, 429]:
                assert await manager.send_test(channel_id) == {"ok": False, "status_code": status, "error": f"HTTP {status}"}
            assert await manager.send_test(channel_id) == {
                "ok": False, "status_code": None, "error": "Notification delivery timed out",
            }
            assert await manager.send_test(channel_id) == {"ok": True, "status_code": 200, "error": None}
        finally:
            await manager.close()

    asyncio.run(run())
    assert len(http.calls) == 4 and http.close_count == 1
    assert all(not options["allow_redirects"] for _, options in http.calls)


def test_queue_is_bounded_and_close_drains_deliveries_and_retains_twenty_results(tmp_path):
    sessions = []

    def factory():
        sessions.append(FakeSession())
        return sessions[-1]

    manager = NotificationManager(tmp_path / "notifications.json", http_session_factory=factory)
    manager.create_channel(discord(events=["relog_exhausted"]))
    for index in range(150):
        manager.handle_instance_event(str(index), str(index), "relog_exhausted", None)
    assert manager._queue.qsize() == 128 and sessions == []

    async def run():
        await manager.start()
        await manager.start()
        await manager.close()
        await manager.close()
        assert len(sessions) == 1 and sessions[0].close_count == 1
        assert len(sessions[0].calls) == 128
        assert [item["instance_id"] for item in manager.get_snapshot()["history"]] == [
            str(index) for index in range(127, 107, -1)
        ]
        await manager.start()
        manager.handle_instance_event("next", "Next", "relog_exhausted", None)
        await manager.close()

    asyncio.run(run())
    assert len(sessions) == 2 and sessions[1].close_count == 1
    assert len(sessions[1].calls) == 1
    assert manager.get_snapshot()["history"][0]["instance_id"] == "next"


def test_close_cancels_stalled_deliveries_before_closing_http(delivery, monkeypatch):
    manager, http = delivery
    channel = manager.create_channel(discord(events=["relog_exhausted"]))
    monkeypatch.setattr(notifications, "_SHUTDOWN_GRACE_SECONDS", 0)

    async def run():
        both_started = asyncio.Event()
        active = 0

        @asynccontextmanager
        async def stalled_post(*args, **kwargs):
            nonlocal active
            active += 1
            if active == 2:
                both_started.set()
            try:
                await asyncio.Future()
                yield
            finally:
                active -= 1

        async def close_http():
            assert active == 0

        monkeypatch.setattr(http, "post", stalled_post)
        close = AsyncMock(side_effect=close_http)
        monkeypatch.setattr(http, "close", close)
        await manager.start()
        manager.handle_instance_event("one", "One", "relog_exhausted", None)
        test_task = asyncio.create_task(manager.send_test(channel["id"]))
        await asyncio.wait_for(both_started.wait(), timeout=1)
        manager.handle_instance_event("two", "Two", "relog_exhausted", None)
        await asyncio.wait_for(manager.close(), timeout=1)
        with pytest.raises(asyncio.CancelledError):
            await test_task
        assert manager._queue.empty()
        close.assert_awaited_once()

    asyncio.run(run())
