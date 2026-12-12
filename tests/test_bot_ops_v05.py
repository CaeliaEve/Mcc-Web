"""Comprehensive tests for v0.5.0 Bot & Ops Suite:
- Notification events (low_health, player_died, low_tps)
- Telegram long-polling safe remote controller
- AuditLog bounded ring, JSONL persistence, and secret scrubbing
- Backup & restore with PBKDF2 + AES-GCM secret encryption
- PWA manifest, Service Worker safety, and GHCR Docker workflow
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import os
import shutil
import stat
import subprocess
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcc_web import notifications
from mcc_web.audit import AuditLog
from mcc_web.backup import (
    BACKUP_FORMAT,
    BACKUP_VERSION,
    export_bundle,
    import_bundle,
)
from mcc_web.config import ConfigManager, _write_json_atomic
from mcc_web.gtnh.choice_presets import ChoicePresetManager
from mcc_web.notifications import (
    NotificationManager,
    SAFE_TELEGRAM_COMMANDS,
    VALID_EVENT_TYPES,
    parse_telegram_command,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BOT_TOKEN = "987654321:ABCDEFghijklmnOPQRST_-0123"
DISCORD_URL = "https://discord.com/api/webhooks/123456789/SecretWebhookToken_ABC"
WEBHOOK_URL = "https://alerts.example/hook?key=topsecret123"
PROXY_URL = "http://botuser:proxypass@proxy.example:8080"


class _FakeTelegramResponse:
    def __init__(self, status: int = 200, payload: dict | None = None):
        self.status = status
        self._payload = payload if payload is not None else {"ok": True, "result": []}

    async def json(self, content_type=None):
        return self._payload


class _FakeTelegramSession:
    def __init__(self, poll_batches: list[list[dict]] | None = None):
        self.poll_batches: deque[list[dict]] = deque(poll_batches or [])
        self.poll_calls: list[tuple[str, dict]] = []
        self.send_calls: list[tuple[str, dict]] = []
        self.close_count = 0
        self.all_batches_consumed = asyncio.Event()
        self.stall_after_batches = False

    @asynccontextmanager
    async def post(self, url: str, **options):
        assert self.close_count == 0
        if url.endswith("/getUpdates"):
            self.poll_calls.append((url, options))
            if self.poll_batches:
                batch = self.poll_batches.popleft()
                if not self.poll_batches:
                    self.all_batches_consumed.set()
                yield _FakeTelegramResponse(200, {"ok": True, "result": batch})
                return
            self.all_batches_consumed.set()
            if self.stall_after_batches:
                await asyncio.Future()
            yield _FakeTelegramResponse(200, {"ok": True, "result": []})
        else:
            self.send_calls.append((url, options))
            yield _FakeTelegramResponse(200, {"ok": True, "result": {"message_id": 1}})

    async def close(self):
        self.close_count += 1


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in (
        "MCC_NOTIFY_PROXY",
        "MCC_DISCORD_API_BASE",
        "MCC_TELEGRAM_API_BASE",
        "MCC_NOTIFY_ALLOW_PRIVATE_URLS",
    ):
        monkeypatch.delenv(var, raising=False)


# ---------------------------------------------------------------------------
# 1. New notification events: low_health, player_died, low_tps
# ---------------------------------------------------------------------------


def test_new_survival_events_are_registered_localized_and_respect_cooldown(tmp_path, monkeypatch):
    for event_name in ("low_health", "player_died", "low_tps"):
        assert event_name in VALID_EVENT_TYPES

    http = _FakeTelegramSession()
    mgr = NotificationManager(tmp_path / "notifications.json", http_session_factory=lambda: http)
    mgr.create_channel({
        "type": "telegram",
        "name": "Survival EN",
        "bot_token": BOT_TOKEN,
        "chat_id": "-1001234",
        "lang": "en",
        "events": ["low_health", "player_died", "low_tps"],
        "cooldown_seconds": 60,
    })
    mgr.create_channel({
        "type": "telegram",
        "name": "Survival ZH",
        "bot_token": BOT_TOKEN,
        "chat_id": "-1005678",
        "lang": "zh-CN",
        "events": ["low_health", "player_died", "low_tps"],
        "cooldown_seconds": 60,
    })

    now = 100.0
    monkeypatch.setattr(notifications, "time", SimpleNamespace(monotonic=lambda: now))

    # Emit exact payload shapes produced by GtnhClient, including NaN/bool edge values.
    mgr.handle_instance_event("main", "GTNH-Main", "low_health", {
        "health": 4.25, "max_health": 20.0, "threshold_hp": 6.0, "food": 12, "action": "disconnect",
    })
    # Duplicate within cooldown window should be suppressed.
    now = 110.0
    mgr.handle_instance_event("main", "GTNH-Main", "low_health", {
        "health": 3.0, "threshold_hp": 6.0, "action": "disconnect",
    })
    # Different event types still deliver independently.
    mgr.handle_instance_event("main", "GTNH-Main", "player_died", {
        "health": 0.0, "auto_respawn": True, "reason": "Fell from a high place",
    })
    mgr.handle_instance_event("main", "GTNH-Main", "low_tps", {
        "estimated_tps": 11.5, "low_tps_threshold": 15.0,
    })
    # After cooldown expires, low_health delivers again.
    now = 165.0
    mgr.handle_instance_event("main", "GTNH-Main", "low_health", {
        "health": float("nan"), "threshold_hp": True, "action": "alert",
    })

    async def run():
        await mgr.start()
        try:
            await asyncio.wait_for(mgr._queue.join(), timeout=2)
        finally:
            await mgr.close()

    asyncio.run(run())

    # 4 delivered events * 2 channels = 8 sendMessage calls (suppressed duplicate excluded).
    assert len(http.send_calls) == 8
    en_texts = [opts["json"]["text"] for _, opts in http.send_calls if opts["json"]["chat_id"] == "-1001234"]
    zh_texts = [opts["json"]["text"] for _, opts in http.send_calls if opts["json"]["chat_id"] == "-1005678"]

    assert "<b>Low health alert</b>" in en_texts[0]
    assert "<b>Health:</b> 4.25" in en_texts[0]
    assert "<b>Threshold:</b> 6.0" in en_texts[0]
    assert "<b>Food:</b> 12" in en_texts[0]
    assert "<b>Action:</b> disconnect" in en_texts[0]

    assert "<b>低血量告警</b>" in zh_texts[0]
    assert "<b>生命值:</b> 4.25" in zh_texts[0]
    assert "<b>饥饿值:</b> 12" in zh_texts[0]

    assert "<b>Player died</b>" in en_texts[1]
    assert "<b>Auto respawn:</b> Yes" in en_texts[1]
    assert "<b>角色已死亡</b>" in zh_texts[1]
    assert "<b>自动重生:</b> 是" in zh_texts[1]

    assert "<b>Low server TPS</b>" in en_texts[2]
    assert "<b>Estimated TPS:</b> 11.5" in en_texts[2]
    assert "<b>服务器 TPS 偏低</b>" in zh_texts[2]
    assert "<b>估算 TPS:</b> 11.5" in zh_texts[2]

    # NaN health and bool threshold were filtered safely.
    assert "nan" not in en_texts[3].lower()
    assert "<b>Action:</b> alert" in en_texts[3]


# ---------------------------------------------------------------------------
# 2. Telegram remote control validation, parsing, allowlist & polling lifecycle
# ---------------------------------------------------------------------------


def test_parse_telegram_command_strict_enum():
    assert SAFE_TELEGRAM_COMMANDS == ("help", "status", "start", "stop", "relog", "claim")
    assert parse_telegram_command("hello everyone") == ("", None, None)
    assert parse_telegram_command("   ") == ("", None, None)
    assert parse_telegram_command("/help") == ("help", None, None)
    assert parse_telegram_command("/help@MyMccBot") == ("help", None, None)
    assert parse_telegram_command("/help extra") == ("help", None, "invalid_arg")
    assert parse_telegram_command("/status") == ("status", None, None)
    assert parse_telegram_command("/status default") == ("status", "default", None)
    assert parse_telegram_command("/status@MyBot farm_1-a") == ("status", "farm_1-a", None)
    assert parse_telegram_command("/start farm1") == ("start", "farm1", None)
    assert parse_telegram_command("/stop farm1") == ("stop", "farm1", None)
    assert parse_telegram_command("/relog farm1") == ("relog", "farm1", None)
    assert parse_telegram_command("/claim farm1") == ("claim", "farm1", None)

    # Disallowed / free-form / shell / chat injection attempts MUST NEVER parse as executable.
    for bad in (
        "/say hi",
        "/chat /op me",
        "/exec ls -la",
        "/shell whoami",
        "/op Steve",
        "/ban all",
        "/!@#",
    ):
        assert parse_telegram_command(bad) == ("", None, "unsupported")

    # Missing or unsafe instance IDs.
    for bad_arg in (
        "/start",
        "/stop",
        "/relog",
        "/claim",
        "/start ../etc",
        "/stop a;rm",
        "/claim one two",
        "/status bad/id",
    ):
        cmd, inst_id, err = parse_telegram_command(bad_arg)
        assert inst_id is None and err == "invalid_arg"


def test_telegram_remote_control_fields_validation_and_backwards_compat(tmp_path):
    path = tmp_path / "notifications.json"
    # Legacy Telegram config without remote_control / allowed_chat_ids loads cleanly with safe defaults.
    path.write_text(json.dumps({
        "channels": [{
            "id": "aabbccddeeff",
            "name": "Legacy TG",
            "type": "telegram",
            "enabled": True,
            "lang": "en",
            "instances": [],
            "events": ["offline"],
            "keywords": [],
            "cooldown_seconds": 30,
            "bot_token": BOT_TOKEN,
            "chat_id": "-1001234",
            "thread_id": None,
        }]
    }), encoding="utf-8")

    mgr = NotificationManager(path)
    loaded = mgr.list_channels()
    assert len(loaded) == 1
    assert loaded[0]["remote_control"] is False
    assert loaded[0]["allowed_chat_ids"] == []

    # Normalize int/str allowed_chat_ids and deduplicate.
    updated = mgr.update_channel("aabbccddeeff", {
        "remote_control": True,
        "allowed_chat_ids": [123456, "123456", "-100999"],
    })
    assert updated["remote_control"] is True
    assert updated["allowed_chat_ids"] == ["123456", "-100999"]

    # Reject invalid remote_control and allowed_chat_ids.
    for bad in (
        {"remote_control": "yes"},
        {"allowed_chat_ids": "12345"},
        {"allowed_chat_ids": [True]},
        {"allowed_chat_ids": ["@username"]},
        {"allowed_chat_ids": ["not_a_number"]},
        {"allowed_chat_ids": [str(i) for i in range(33)]},
    ):
        with pytest.raises(ValueError):
            mgr.update_channel("aabbccddeeff", bad)

    # Non-telegram channels must never expose remote_control / allowed_chat_ids.
    dc = mgr.create_channel({"type": "discord", "name": "DC", "webhook_url": DISCORD_URL})
    assert "remote_control" not in dc and "allowed_chat_ids" not in dc

    # Switching from telegram to discord strips remote_control / allowed_chat_ids on disk.
    switched = mgr.update_channel("aabbccddeeff", {"type": "discord", "webhook_url": DISCORD_URL})
    assert "remote_control" not in switched and "allowed_chat_ids" not in switched
    raw = json.loads(path.read_text(encoding="utf-8"))["channels"]
    tg_switched = next(ch for ch in raw if ch["id"] == "aabbccddeeff")
    assert "remote_control" not in tg_switched and "allowed_chat_ids" not in tg_switched


def test_telegram_polling_only_for_opted_in_channels_and_enforces_allowlist_and_commands(tmp_path, monkeypatch):
    monkeypatch.setattr(notifications, "_TELEGRAM_POLL_IDLE_DELAY", 0.01)
    monkeypatch.setattr(notifications, "_TELEGRAM_POLL_ERROR_BACKOFF", 0.01)
    monkeypatch.setenv("MCC_NOTIFY_PROXY", PROXY_URL)
    monkeypatch.setenv("MCC_TELEGRAM_API_BASE", "https://tg-relay.example/custom")

    updates_batch = [
        # 1. Unauthorized chat -> MUST be silently ignored (no handler call, no reply).
        {"update_id": 1, "message": {"chat": {"id": 999999}, "text": "/status"}},
        # 2. Normal chat text from allowlisted chat -> silently ignored.
        {"update_id": 2, "message": {"chat": {"id": 12345}, "text": "just chatting"}},
        # 3. /help -> handled internally without invoking handler.
        {"update_id": 3, "message": {"chat": {"id": 12345}, "text": "/help"}},
        # 4. Disallowed slash command -> refused without invoking handler.
        {"update_id": 4, "message": {"chat": {"id": 12345}, "text": "/say /op hacker"}},
        # 5. Missing instance_id -> usage hint without invoking handler.
        {"update_id": 5, "message": {"chat": {"id": 12345}, "text": "/start"}},
        # 6. Valid /status with no instance_id.
        {"update_id": 6, "message": {"chat": {"id": 12345}, "text": "/status", "from": {"username": "ops"}}},
        # 7. Valid /claim with thread_id and secret/HTML in handler reply (must redact & escape!).
        {
            "update_id": 7,
            "message": {
                "chat": {"id": -1001234},
                "message_thread_id": 42,
                "text": "/claim@MyBot farm1",
                "from": {"id": 777},
            },
        },
        # 8. Handler raises exception -> caught safely without leaking secrets.
        {"update_id": 8, "message": {"chat": {"id": 12345}, "text": "/relog crash1"}},
    ]

    http = _FakeTelegramSession(poll_batches=[updates_batch])
    http.stall_after_batches = True
    mgr = NotificationManager(tmp_path / "notifications.json", http_session_factory=lambda: http)

    # Channel A: remote_control=False -> must NOT poll.
    mgr.create_channel({
        "type": "telegram",
        "name": "AlertOnly",
        "bot_token": "111111111:AAAAAAAAAAAAAAAAAAAAAA",
        "chat_id": "-1001",
        "remote_control": False,
        "allowed_chat_ids": ["12345"],
    })
    # Channel B: remote_control=True but empty allowed_chat_ids -> must NOT poll.
    mgr.create_channel({
        "type": "telegram",
        "name": "NoAllowlist",
        "bot_token": "222222222:BBBBBBBBBBBBBBBBBBBBBB",
        "chat_id": "-1002",
        "remote_control": True,
        "allowed_chat_ids": [],
    })
    # Channel C: disabled -> must NOT poll.
    mgr.create_channel({
        "type": "telegram",
        "name": "Disabled",
        "bot_token": "333333333:CCCCCCCCCCCCCCCCCCCCCC",
        "chat_id": "-1003",
        "enabled": False,
        "remote_control": True,
        "allowed_chat_ids": ["12345"],
    })
    # Channel D: enabled + remote_control=True + allowlist -> ONLY channel that polls!
    ch_d = mgr.create_channel({
        "type": "telegram",
        "name": "RemoteBot",
        "bot_token": BOT_TOKEN,
        "chat_id": "-1001234",
        "lang": "en",
        "remote_control": True,
        "allowed_chat_ids": ["12345", -1001234],
    })

    handled: list[tuple[str, str | None, dict]] = []

    async def handler(cmd: str, inst_id: str | None, ctx: dict):
        handled.append((cmd, inst_id, ctx))
        if cmd == "status":
            return {"ok": True, "message": "All 2 instances online"}
        if cmd == "claim":
            return f"Claimed <3> quests! leak={BOT_TOKEN} proxy={PROXY_URL}"
        if cmd == "relog":
            raise RuntimeError(f"boom {BOT_TOKEN}")
        return "ok"

    mgr.set_command_handler(handler)

    async def run():
        await mgr.start()
        try:
            await asyncio.wait_for(http.all_batches_consumed.wait(), timeout=2)
            # Wait for all 6 replies AND the subsequent long-poll getUpdates(offset=9) to enter stalled wait.
            deadline = time.monotonic() + 2.0
            while (len(http.send_calls) < 6 or len(http.poll_calls) < 2) and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert len(http.poll_calls) >= 2
            assert http.poll_calls[1][1]["json"]["offset"] == 9
        finally:
            t0 = time.monotonic()
            await mgr.close()
            elapsed = time.monotonic() - t0
            # Bounded clean shutdown (strictly <= 2s, typically milliseconds).
            assert elapsed < 1.5

    asyncio.run(run())

    # Only Channel D polled, using configured relay + proxy + allow_redirects=False.
    assert all(url == f"https://tg-relay.example/custom/bot{BOT_TOKEN}/getUpdates" for url, _ in http.poll_calls)
    assert all(opts["proxy"] == PROXY_URL and opts["allow_redirects"] is False for _, opts in http.poll_calls)

    # Handler called ONLY for the 3 valid safe commands (never for unauthorized chat, /help, /say, or /start).
    assert [(cmd, inst) for cmd, inst, _ in handled] == [
        ("status", None),
        ("claim", "farm1"),
        ("relog", "crash1"),
    ]
    assert handled[0][2]["chat_id"] == "12345"
    assert handled[0][2]["from_user"] == "@ops"
    assert handled[0][2]["channel_id"] == ch_d["id"]
    assert handled[1][2]["thread_id"] == 42

    # Verify all 6 replies (never any reply to chat 999999).
    assert len(http.send_calls) == 6
    assert all(opts["json"]["chat_id"] != 999999 for _, opts in http.send_calls)
    reply_texts = [opts["json"]["text"] for _, opts in http.send_calls]
    assert "/claim &lt;instance_id&gt;" in reply_texts[0]  # /help
    assert "Unsupported command" in reply_texts[1]  # /say
    assert "Usage: /start &lt;instance_id&gt;" in reply_texts[2]  # /start missing arg
    assert reply_texts[3] == "All 2 instances online"  # /status
    # /claim reply HTML-escaped and redacted secrets, preserving thread_id=42.
    assert "Claimed &lt;3&gt; quests!" in reply_texts[4]
    assert BOT_TOKEN not in reply_texts[4]
    assert PROXY_URL not in reply_texts[4]
    assert "[REDACTED]" in reply_texts[4]
    assert http.send_calls[4][1]["json"]["message_thread_id"] == 42
    # Handler exception returned generic error without leaking token.
    assert reply_texts[5] == "Command execution failed."
    assert BOT_TOKEN not in reply_texts[5]
    assert http.close_count == 1


def test_telegram_poller_reconciles_on_update_delete_and_reload(tmp_path, monkeypatch):
    monkeypatch.setattr(notifications, "_TELEGRAM_POLL_IDLE_DELAY", 0.01)
    http = _FakeTelegramSession()
    http.stall_after_batches = True
    path = tmp_path / "notifications.json"
    mgr = NotificationManager(path, http_session_factory=lambda: http)

    async def run():
        await mgr.start()
        try:
            assert len(mgr._poll_tasks) == 0
            ch = mgr.create_channel({
                "type": "telegram",
                "name": "DynamicBot",
                "bot_token": BOT_TOKEN,
                "chat_id": "-1001234",
                "remote_control": True,
                "allowed_chat_ids": ["12345"],
            })
            assert ch["id"] in mgr._poll_tasks

            # Disabling remote_control cancels poller.
            mgr.update_channel(ch["id"], {"remote_control": False})
            assert ch["id"] not in mgr._poll_tasks

            # Re-enabling starts poller again.
            mgr.update_channel(ch["id"], {"remote_control": True})
            assert ch["id"] in mgr._poll_tasks

            # Clearing file on disk and calling reload() stops pollers.
            path.write_text(json.dumps({"channels": []}), encoding="utf-8")
            assert mgr.reload() == []
            assert len(mgr._poll_tasks) == 0
        finally:
            await mgr.close()

    asyncio.run(run())


def test_telegram_remote_control_zh_cn_and_unconfigured_handler(tmp_path, monkeypatch):
    monkeypatch.setattr(notifications, "_TELEGRAM_POLL_IDLE_DELAY", 0.01)
    batch = [
        {"update_id": 10, "message": {"chat": {"id": 555}, "text": "/help"}},
        {"update_id": 11, "message": {"chat": {"id": 555}, "text": "/exec id"}},
        {"update_id": 12, "message": {"chat": {"id": 555}, "text": "/stop"}},
        {"update_id": 13, "message": {"chat": {"id": 555}, "text": "/status"}},
    ]
    http = _FakeTelegramSession(poll_batches=[batch])
    http.stall_after_batches = True
    mgr = NotificationManager(tmp_path / "notifications.json", http_session_factory=lambda: http)
    mgr.create_channel({
        "type": "telegram",
        "name": "中文机器人",
        "bot_token": BOT_TOKEN,
        "chat_id": "555",
        "lang": "zh-CN",
        "remote_control": True,
        "allowed_chat_ids": ["555"],
    })
    # Deliberately leave command handler unset!

    async def run():
        await mgr.start()
        try:
            deadline = time.monotonic() + 2.0
            while len(http.send_calls) < 4 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
        finally:
            await mgr.close()

    asyncio.run(run())
    texts = [opts["json"]["text"] for _, opts in http.send_calls]
    assert len(texts) == 4
    assert "远程控制" in texts[0]
    assert "不支持的命令" in texts[1]
    assert "用法：/stop" in texts[2]
    assert "尚未配置" in texts[3]


# ---------------------------------------------------------------------------
# 3. AuditLog tests
# ---------------------------------------------------------------------------


def test_audit_log_ring_persistence_filtering_compaction_and_scrubbing(tmp_path):
    audit_path = tmp_path / "audit_log.jsonl"
    log = AuditLog(audit_path, max_entries=5)

    # Record sensitive data in summary and nested detail — NONE may persist!
    first = log.record(
        "notify.create",
        actor="web",
        instance="farm1",
        summary=f"Created hook {DISCORD_URL} bot={BOT_TOKEN} Bearer supersecrettoken12345",
        ok=True,
        detail={
            "password": "MyRawPassword!",
            "passphrase": "MySecretPassphrase",
            "pin": "9876",
            "pin_hash": "pbkdf2_sha256$200000$salt$hash",
            "bot_token": BOT_TOKEN,
            "webhook_url": WEBHOOK_URL,
            "nested": {"authorization": "Bearer xyz987654321", "ping": 42, "has_pin": True},
            "proxy": PROXY_URL,
            "raw_url": WEBHOOK_URL,
        },
    )
    assert first["detail"]["password"] == "[REDACTED]"
    assert first["detail"]["passphrase"] == "[REDACTED]"
    assert first["detail"]["pin"] == "[REDACTED]"
    assert first["detail"]["pin_hash"] == "[REDACTED]"
    assert first["detail"]["bot_token"] == "[REDACTED]"
    assert first["detail"]["webhook_url"] == "[REDACTED]"
    assert first["detail"]["nested"]["authorization"] == "[REDACTED]"
    assert first["detail"]["nested"]["ping"] == 42  # must NOT false-match 'pin'
    assert first["detail"]["nested"]["has_pin"] is True  # safe bool meta preserved

    raw_disk = audit_path.read_text(encoding="utf-8")
    for secret in (
        "MyRawPassword!",
        "MySecretPassphrase",
        "9876",
        BOT_TOKEN,
        DISCORD_URL,
        WEBHOOK_URL,
        PROXY_URL,
        "supersecrettoken12345",
        "xyz987654321",
    ):
        assert secret not in raw_disk
        assert secret not in json.dumps(first)

    if os.name == "posix":
        assert stat.S_IMODE(audit_path.stat().st_mode) == 0o600

    # Add 11 more entries so ring wraps (max_entries=5) AND triggers disk compaction (>10 lines).
    for i in range(11):
        action = "instance.start" if i % 2 == 0 else "telegram.claim"
        inst = "farm1" if i % 3 == 0 else "default"
        log.record(action, actor="telegram:12345" if "telegram" in action else "web", instance=inst, summary=f"ev-{i}")

    assert len(log) == 5
    newest = log.list_entries(limit=10)
    assert [e["summary"] for e in newest] == ["ev-10", "ev-9", "ev-8", "ev-7", "ev-6"]

    # Prefix & exact action filtering + instance filtering.
    assert [e["summary"] for e in log.list_entries(action="instance")] == ["ev-10", "ev-8", "ev-6"]
    assert [e["summary"] for e in log.list_entries(action="telegram.claim")] == ["ev-9", "ev-7"]
    assert [e["summary"] for e in log.list_entries(instance="farm1")] == ["ev-9", "ev-6"]
    assert log.list_entries(limit=0) == []

    # Mutating returned entries must not affect internal ring.
    newest[0]["summary"] = "mutated"
    assert log.list_entries(limit=1)[0]["summary"] == "ev-10"

    # Compaction kept JSONL file bounded, and corrupt lines are ignored on reload.
    disk_lines = audit_path.read_text(encoding="utf-8").splitlines()
    assert len(disk_lines) <= 10
    with open(audit_path, "a", encoding="utf-8") as handle:
        handle.write("{corrupt-json\n\n")
    reloaded = AuditLog(audit_path, max_entries=5)
    assert [e["summary"] for e in reloaded.list_entries()] == ["ev-10", "ev-9", "ev-8", "ev-7", "ev-6"]


# ---------------------------------------------------------------------------
# 4. Backup & Restore tests
# ---------------------------------------------------------------------------


def _seed_workspace(base: Path) -> ConfigManager:
    cfg = ConfigManager(str(base / "web_config.json"))
    cfg.set_password("InitialWebPass_2026!")
    token = cfg.create_token()
    assert token and cfg.validate_token(token)
    cfg.bind_default_afk_config(str(base / "afk_config.json"))
    cfg.update_afk_settings({
        "anti_afk": {"enabled": True, "delay": 45.0, "command": "/afkcheck"},
        "block_keeper": {"enabled": True, "x": 10, "y": 64, "z": -20},
        "low_health_guard": {
            "enabled": True,
            "threshold_hp": 7.5,
            "action": "disconnect",
            "auto_respawn": True,
            "low_tps_threshold": 14.0,
        },
    })

    # Instances metadata (default + farm1 with PIN & Yggdrasil password + ms_token).
    _write_json_atomic(str(base / "instances" / "instances.json"), {
        "default": {
            "id": "default",
            "name": "MainBot",
            "server_host": "mc.example.org",
            "server_port": 25565,
            "account_type": "microsoft",
            "login": "MainBot",
            "player": "MainBot",
            "auth_server_url": "",
            "pin_hash": "pbkdf2_sha256$200000$defaultsalt$00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff",
            "mode": "gtnh_interactive",
            "engine": "gtnh_interactive",
            "vending_coords": {"x": 100, "y": 70, "z": -200, "dim": 0},
            "watchdog_enabled": True,
            "quest_choice_preset_id": None,
        },
        "farm1": {
            "id": "farm1",
            "name": "GTNH Farm",
            "server_host": "gtnh.example.org",
            "server_port": 25566,
            "account_type": "yggdrasil",
            "login": "farmer@example.org",
            "player": "FarmerSteve",
            "auth_server_url": "https://auth.example.org/api/yggdrasil",
            "pin_hash": "pbkdf2_sha256$200000$farmsalt$ffeeddccbbaa99887766554433221100ffeeddccbbaa99887766554433221100",
            "mode": "afk",
            "engine": "afk",
            "vending_coords": None,
            "watchdog_enabled": False,
        },
    })
    _write_json_atomic(str(base / "ms_token.json"), {"refresh_token": "ms-refresh-secret-xyz"})
    _write_json_atomic(str(base / "instances" / "farm1" / "credentials.json"), {"password": "YggdrasilPassword!99"})
    _write_json_atomic(str(base / "instances" / "farm1" / "afk_config.json"), {
        "auto_relog": {"enabled": False, "delay": 12.0, "retries": 5, "ignore_kick": False},
        "anti_afk": {"enabled": False, "delay": 120.0, "command": "/ping"},
        "block_keeper": {"enabled": False, "interval_seconds": 300, "x": 1, "y": 2, "z": 3, "direction": 1, "auto_close_delay": 1.5, "interaction_timeout": 4.0},
    })
    _write_json_atomic(str(base / "vending_auto_buy.json"), {
        "enabled": True,
        "wallet_mode": "team",
        "drop_output": False,
        "poll_interval_seconds": 600,
        "min_coin_reserve": 50,
        "targets": [],
    })

    presets = ChoicePresetManager(base / "quest_choice_presets.json")
    preset = presets.create_preset({
        "name": "Lootbags",
        "unmatched_policy": "rule",
        "rules": ["Lootbag", "/^gregtech:/"],
        "entries": {},
    })
    presets.set_entry(preset["id"], "00000000-0000-0000-0000-000000000001", 0, {
        "selection": 1, "registry": "minecraft:diamond", "meta": 0, "name_en": "Diamond",
    })

    notify = NotificationManager(base / "notifications.json")
    notify.create_channel({
        "type": "telegram",
        "name": "Ops TG",
        "bot_token": BOT_TOKEN,
        "chat_id": "-1001234",
        "remote_control": True,
        "allowed_chat_ids": ["12345"],
        "events": ["low_health", "player_died", "low_tps"],
    })
    notify.create_channel({
        "type": "discord",
        "name": "Ops DC",
        "webhook_url": DISCORD_URL,
        "events": ["offline"],
    })
    return cfg


def test_backup_export_without_secrets_sanitizes_everything_and_imports_safely(tmp_path):
    src = tmp_path / "src"
    cfg = _seed_workspace(src)

    bundle = export_bundle(src, include_secrets=False, config_mgr=cfg)
    assert bundle["format"] == BACKUP_FORMAT
    assert bundle["version"] == BACKUP_VERSION
    assert bundle["includes_secrets"] is False
    assert bundle["secrets_encrypted"] is None

    serialized = json.dumps(bundle)
    for forbidden in (
        "InitialWebPass_2026!",
        cfg.data["password_hash"],
        "YggdrasilPassword!99",
        "ms-refresh-secret-xyz",
        "defaultsalt",
        "farmsalt",
        BOT_TOKEN,
        DISCORD_URL,
    ):
        assert forbidden not in serialized

    # Import into fresh destination with its own web_config.json auth credentials.
    dst = tmp_path / "dst"
    dst_cfg = ConfigManager(str(dst / "web_config.json"))
    dst_cfg.set_password("DestAdminPass_999!")
    dst_token = dst_cfg.create_token()
    orig_pw_hash = dst_cfg.data["password_hash"]
    orig_tokens = copy.deepcopy(dst_cfg.data["tokens"])

    # Even if a tampered bundle injects web_config keys, auth credentials MUST stay untouched.
    bundle_with_extra = {**bundle, "web_config": {"password_hash": "evil", "tokens": []}}
    summary = import_bundle(dst, bundle_with_extra, merge=True, config_mgr=dst_cfg)
    assert summary["ok"] is True
    assert summary["secrets_decrypted"] is False
    assert set(summary["restored"]["instances"]) == {"default", "farm1"}
    assert summary["restored"]["quest_choice_presets"] == 1
    # Channels had no secrets and didn't exist in dst, so they were cleanly skipped.
    assert summary["restored"]["notification_channels"] == 0
    assert len(summary["skipped_channels"]) == 2
    assert all(ch["reason"] == "missing_secret" for ch in summary["skipped_channels"])

    # Destination web_config auth MUST NOT be overwritten!
    assert dst_cfg.data["password_hash"] == orig_pw_hash
    assert dst_cfg.data["tokens"] == orig_tokens
    assert dst_cfg.verify_password("DestAdminPass_999!")
    assert dst_cfg.validate_token(dst_token)

    # Restored presets, AFK, vending configs load cleanly.
    reloaded_presets = ChoicePresetManager(dst / "quest_choice_presets.json")
    assert len(reloaded_presets.list_presets()) == 1
    assert reloaded_presets.list_presets()[0]["name"] == "Lootbags"
    assert dst_cfg.get_afk_settings()["anti_afk"]["command"] == "/afkcheck"
    assert dst_cfg.get_afk_settings()["low_health_guard"] == {
        "enabled": True,
        "threshold_hp": 7.5,
        "action": "disconnect",
        "auto_respawn": True,
        "low_tps_threshold": 14.0,
    }
    assert json.loads((dst / "vending_auto_buy.json").read_text(encoding="utf-8"))["wallet_mode"] == "team"


def test_backup_encrypted_secrets_roundtrip_wrong_passphrase_and_web_auth_protection(tmp_path):
    src = tmp_path / "src"
    cfg = _seed_workspace(src)

    # Short / missing / whitespace passphrase rejected when include_secrets=True.
    for bad_pass in (None, "", "1234567", "        "):
        with pytest.raises(ValueError, match="passphrase"):
            export_bundle(src, include_secrets=True, passphrase=bad_pass, config_mgr=cfg)

    passphrase = "correct-horse-battery-staple"
    bundle1 = export_bundle(src, include_secrets=True, passphrase=passphrase, config_mgr=cfg)
    bundle2 = export_bundle(src, include_secrets=True, passphrase=passphrase, config_mgr=cfg)

    assert bundle1["includes_secrets"] is True
    enc1, enc2 = bundle1["secrets_encrypted"], bundle2["secrets_encrypted"]
    assert enc1["kdf"] == "pbkdf2_hmac_sha256"
    assert enc1["cipher"] == "aes-256-gcm"
    # Fresh random salt & nonce every export.
    assert enc1["salt"] != enc2["salt"]
    assert enc1["nonce"] != enc2["nonce"]
    assert enc1["ciphertext"] != enc2["ciphertext"]

    # Zero plaintext secrets anywhere in serialized output!
    serialized = json.dumps(bundle1)
    for secret in (
        "YggdrasilPassword!99",
        "ms-refresh-secret-xyz",
        "defaultsalt",
        "farmsalt",
        BOT_TOKEN,
        DISCORD_URL,
        cfg.data["password_hash"],
    ):
        assert secret not in serialized

    dst = tmp_path / "dst"
    dst_web_cfg = ConfigManager(str(dst / "web_config.json"))
    dst_web_cfg.set_password("KeepMeSafe_123!")
    dst_tok = dst_web_cfg.create_token()
    saved_hash = dst_web_cfg.data["password_hash"]

    # Missing passphrase fails cleanly without writing instances.json.
    with pytest.raises(ValueError, match="Passphrase is required"):
        import_bundle(dst, bundle1, passphrase=None)
    assert not (dst / "instances" / "instances.json").exists()

    # Wrong passphrase fails cleanly with ValueError.
    with pytest.raises(ValueError, match="Invalid passphrase"):
        import_bundle(dst, bundle1, passphrase="wrong-passphrase-1234")
    assert not (dst / "instances" / "instances.json").exists()

    # Tampered ciphertext fails AES-GCM authentication with ValueError.
    tampered = copy.deepcopy(bundle1)
    raw_ct = bytearray(base64.b64decode(tampered["secrets_encrypted"]["ciphertext"]))
    raw_ct[0] ^= 0xFF
    tampered["secrets_encrypted"]["ciphertext"] = base64.b64encode(bytes(raw_ct)).decode("ascii")
    with pytest.raises(ValueError, match="Invalid passphrase"):
        import_bundle(dst, tampered, passphrase=passphrase)

    # Valid passphrase restores EVERYTHING (without config_mgr passed -> tests standalone disk web_config preservation too!).
    summary = import_bundle(dst, bundle1, passphrase=passphrase, merge=False)
    assert summary["ok"] is True
    assert summary["secrets_decrypted"] is True
    assert summary["restored"]["notification_channels"] == 2
    assert summary["skipped_channels"] == []

    # Verify restored secrets on disk.
    assert json.loads((dst / "instances" / "farm1" / "credentials.json").read_text(encoding="utf-8")) == {
        "password": "YggdrasilPassword!99"
    }
    assert json.loads((dst / "ms_token.json").read_text(encoding="utf-8")) == {
        "refresh_token": "ms-refresh-secret-xyz"
    }
    restored_meta = json.loads((dst / "instances" / "instances.json").read_text(encoding="utf-8"))
    assert "farmsalt" in restored_meta["farm1"]["pin_hash"]

    # Verify restored notifications load cleanly with remote_control & allowed_chat_ids intact.
    restored_notify = NotificationManager(dst / "notifications.json")
    channels = {ch["name"]: ch for ch in restored_notify.list_channels()}
    assert channels["Ops TG"]["remote_control"] is True
    assert channels["Ops TG"]["allowed_chat_ids"] == ["12345"]
    assert channels["Ops TG"]["has_secret"] is True
    assert channels["Ops DC"]["has_secret"] is True

    # Verify web_config.json auth password_hash & tokens were NEVER overwritten!
    reloaded_web_cfg = ConfigManager(str(dst / "web_config.json"))
    assert reloaded_web_cfg.data["password_hash"] == saved_hash
    assert reloaded_web_cfg.verify_password("KeepMeSafe_123!")
    assert reloaded_web_cfg.validate_token(dst_tok)
    assert reloaded_web_cfg.get_afk_settings()["anti_afk"]["command"] == "/afkcheck"


def test_backup_import_strict_validation_and_merge_behavior(tmp_path):
    base = tmp_path / "work"
    _seed_workspace(base)

    # Invalid format / version / path traversal / SSRF private webhook rejected BEFORE mutating disk.
    for bad_bundle in (
        {"format": "wrong", "version": 1},
        {"format": BACKUP_FORMAT, "version": 99},
        {"format": BACKUP_FORMAT, "version": True},
        {"format": BACKUP_FORMAT, "version": 1, "includes_secrets": True, "secrets_encrypted": None},
        {"format": BACKUP_FORMAT, "version": 1, "instances": {"../escape": {"meta": {"name": "x"}}}},
        {"format": BACKUP_FORMAT, "version": 1, "quest_choice_presets": {"not-hex": {"name": "x"}}},
        {
            "format": BACKUP_FORMAT,
            "version": 1,
            "notifications": {
                "channels": [{
                    "id": "112233445566",
                    "name": "SSRF",
                    "type": "webhook",
                    "webhook_url": "https://127.0.0.1/internal",
                    "events": ["offline"],
                }]
            },
        },
    ):
        with pytest.raises(ValueError):
            import_bundle(base, bad_bundle)

    # Sanitized import over existing workspace with matching channel ID preserves local secrets!
    sanitized = export_bundle(base, include_secrets=False)
    for ch in sanitized["notifications"]["channels"]:
        if ch["type"] == "telegram":
            ch["name"] = "Ops TG Renamed"
    summary = import_bundle(base, sanitized, merge=True)
    assert summary["restored"]["notification_channels"] == 2
    assert summary["skipped_channels"] == []
    reloaded = NotificationManager(base / "notifications.json")
    assert any(ch["name"] == "Ops TG Renamed" and ch["has_secret"] for ch in reloaded.list_channels())

    # Replace mode (merge=False) without "default" still preserves existing "default" instance.
    only_extra = {
        "format": BACKUP_FORMAT,
        "version": 1,
        "instances": {
            "alt2": {
                "meta": {
                    "name": "Alt 2",
                    "server_host": "play.example.org",
                    "server_port": 25565,
                    "account_type": "offline",
                    "login": "AltTwo",
                    "mode": "afk",
                },
            }
        },
        "quest_choice_presets": {},
        "notifications": {"channels": []},
    }
    import_bundle(base, only_extra, merge=False)
    meta = json.loads((base / "instances" / "instances.json").read_text(encoding="utf-8"))
    assert set(meta) == {"default", "alt2"}
    assert ChoicePresetManager(base / "quest_choice_presets.json").list_presets() == []
    assert NotificationManager(base / "notifications.json").list_channels() == []


# ---------------------------------------------------------------------------
# 5. PWA manifest, Service Worker & GHCR Docker Workflow
# ---------------------------------------------------------------------------


def test_pwa_manifest_and_service_worker_safety():
    manifest_path = REPO_ROOT / "mcc_web" / "static" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["name"] == "MCC-web"
    assert manifest["short_name"] == "MCC-web"
    assert manifest["theme_color"] == "#11131a"
    assert manifest["display"] == "standalone"
    assert any(icon.get("src") == "/static/logo.svg" for icon in manifest.get("icons", []))

    sw_path = REPO_ROOT / "mcc_web" / "static" / "sw.js"
    sw_source = sw_path.read_text(encoding="utf-8")
    assert "/static/" in sw_source
    assert "/api/" in sw_source
    assert "/ws" in sw_source

    node = shutil.which("node")
    if node:
        # Syntax check sw.js
        check = subprocess.run([node, "--check", str(sw_path)], capture_output=True, text=True)
        assert check.returncode == 0, check.stderr

        # Execute sw.js in an isolated mock ServiceWorkerGlobalScope to verify routing rules!
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const listeners = {};
const sandbox = {
  URL,
  Promise,
  Response: { error: () => ({ ok: false, type: 'error' }) },
  caches: {
    keys: async () => [],
    delete: async () => true,
    open: async () => ({ put: async () => {} }),
    match: async () => null,
  },
  fetch: async () => ({ ok: true, type: 'basic', clone: () => ({}) }),
};
sandbox.self = {
  location: { origin: 'https://panel.example' },
  addEventListener: (ev, fn) => { listeners[ev] = fn; },
  skipWaiting: async () => {},
  clients: { claim: async () => {} },
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
function intercepted(method, url) {
  let responded = false;
  listeners.fetch({
    request: { method, url },
    respondWith: () => { responded = true; },
  });
  return responded;
}
const cases = [
  ['GET', 'https://panel.example/static/app.js', true],
  ['GET', 'https://panel.example/static/logo.svg', true],
  ['GET', 'https://panel.example/static/manifest.json', true],
  ['GET', 'https://panel.example/static/sw.js', false],
  ['GET', 'https://panel.example/api/status', false],
  ['GET', 'https://panel.example/api/audit', false],
  ['POST', 'https://panel.example/api/backup/export', false],
  ['GET', 'https://panel.example/ws?instance=default', false],
  ['GET', 'https://panel.example/healthz', false],
  ['GET', 'https://panel.example/', false],
  ['POST', 'https://panel.example/static/app.js', false],
  ['GET', 'https://evil.example/static/app.js', false],
];
for (const [method, url, expected] of cases) {
  const actual = intercepted(method, url);
  if (actual !== expected) {
    console.error(`Mismatch for ${method} ${url}: got ${actual}, expected ${expected}`);
    process.exit(1);
  }
}
"""
        run = subprocess.run([node, "-e", harness, str(sw_path)], capture_output=True, text=True)
        assert run.returncode == 0, run.stderr


def test_github_docker_workflow_publishes_multiarch_ghcr_on_tags_and_dispatch():
    wf_path = REPO_ROOT / ".github" / "workflows" / "docker.yml"
    wf = wf_path.read_text(encoding="utf-8")
    for required in (
        'tags: ["v*"]',
        "workflow_dispatch:",
        "registry: ghcr.io",
        "platforms: linux/amd64,linux/arm64",
        "context: .",
        "packages: write",
    ):
        assert required in wf
