"""Persist notification channels and deliver instance events in the background."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import tempfile
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, urlsplit

import aiohttp

VALID_CHANNEL_TYPES = ("discord", "telegram", "webhook")
VALID_EVENT_TYPES = (
    "online", "offline", "relog_exhausted", "ms_auth_code", "vending_autobuy",
    "vending_error", "quest_claimable", "block_keeper_error", "chat_keyword",
    "low_health", "player_died", "low_tps", "nearby_player", "moon_phase",
)
EVENT_TYPES = VALID_EVENT_TYPES
DEFAULT_EVENTS = [ev for ev in VALID_EVENT_TYPES if ev not in ("online", "nearby_player", "moon_phase")]
VALID_LANGS = ("en", "zh-CN")
SAFE_TELEGRAM_COMMANDS = ("help", "status", "start", "stop", "relog", "claim")

CommandHandler = Callable[[str, str | None, dict[str, Any]], Awaitable[str | dict[str, Any]]]

_DISCORD_BASE = "https://discord.com"
_TELEGRAM_BASE = "https://api.telegram.org"
_DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
_DISCORD_PATH = re.compile(r"/api/webhooks/(\d+)/([A-Za-z0-9._-]+)/?", re.ASCII)
_BOT_TOKEN = re.compile(r"\d+:[A-Za-z0-9_-]{20,}", re.ASCII)
_CHAT_ID = re.compile(r"(?:-?\d+|@[A-Za-z0-9_]{4,})", re.ASCII)
_NUMERIC_CHAT_ID = re.compile(r"-?\d+", re.ASCII)
_SAFE_INSTANCE_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$", re.ASCII)
_TELEGRAM_CMD_TOKEN = re.compile(r"^/([a-zA-Z]+)(?:@[A-Za-z0-9_]+)?$", re.ASCII)
_MC_COLORS = re.compile(r"§[0-9a-fklmnor]", re.IGNORECASE)
_INVALID_URL_CHAR = re.compile(r"[\x00-\x20\x7f\\]")
_URL_IN_ERROR = re.compile(r"""https?://[^\s<>"']+""", re.IGNORECASE)
_QUEUE_SIZE = 128
_MAX_CHANNELS = 20
_MAX_ALLOWED_CHAT_IDS = 32
_REQUEST_TIMEOUT = 12
_SHUTDOWN_GRACE_SECONDS = 2
_POLL_SHUTDOWN_TIMEOUT = 2.0
_TELEGRAM_POLL_TIMEOUT = 25
_TELEGRAM_POLL_HTTP_TIMEOUT = 35
_TELEGRAM_POLL_ERROR_BACKOFF = 2.0
_TELEGRAM_POLL_IDLE_DELAY = 0.2
_BYPASS_COOLDOWN = {"ms_auth_code", "relog_exhausted"}


def _allow_private_urls() -> bool:
    return os.getenv("MCC_NOTIFY_ALLOW_PRIVATE_URLS", "").strip().lower() in {"1", "true", "yes"}


def _http_url(url: str) -> SplitResult:
    try:
        parts = urlsplit(url)
        if (
            _INVALID_URL_CHAR.search(url)
            or parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.port == 0
        ):
            raise ValueError
    except ValueError:
        raise ValueError("Expected an HTTP(S) URL with a valid host and port") from None
    return parts


def _api_base(value: str, default: str, *, origin_only: bool = False) -> str:
    try:
        parts = _http_url(value)
    except ValueError:
        return default
    return parts._replace(path="" if origin_only else parts.path.rstrip("/"), query="", fragment="").geturl()


@dataclass(frozen=True)
class _NetworkConfig:
    proxy: str | None
    telegram_base: str
    discord_base: str
    allow_private_urls: bool
    sensitive_urls: tuple[str, ...]


def _network_config() -> _NetworkConfig:
    proxy = os.getenv("MCC_NOTIFY_PROXY", "").strip()
    telegram = os.getenv("MCC_TELEGRAM_API_BASE", "").strip()
    discord = os.getenv("MCC_DISCORD_API_BASE", "").strip()
    telegram_base = _api_base(telegram, _TELEGRAM_BASE)
    discord_base = _api_base(discord, _DISCORD_BASE, origin_only=True)
    return _NetworkConfig(
        proxy or None, telegram_base, discord_base, _allow_private_urls(),
        (proxy, telegram, discord),
    )


def get_network_status() -> dict[str, bool]:
    config = _network_config()
    return {
        "proxy_configured": config.proxy is not None,
        "telegram_relay_configured": config.telegram_base != _TELEGRAM_BASE,
        "discord_relay_configured": config.discord_base != _DISCORD_BASE,
        "allow_private_urls": config.allow_private_urls,
    }


def _require_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        not address.is_global or address.is_private or address.is_loopback or address.is_link_local
        or address.is_multicast or address.is_reserved or address.is_unspecified
    ):
        raise ValueError("Webhook host must resolve only to public IP addresses")


async def _validate_public_host(hostname: str, port: int) -> list[tuple] | None:
    """Check every DNS answer and return the addresses safe for this request."""
    if _allow_private_urls():
        return None
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("Webhook host could not be resolved") from None
    if not addresses:
        raise ValueError("Webhook host could not be resolved")
    for _, _, _, _, sockaddr in addresses:
        _require_public_address(ipaddress.ip_address(sockaddr[0]))
    return addresses


# Reuse the checked DNS answers for the connection. The operator's proxy, when
# configured, controls its own connection after the local DNS check.
_checked_addresses: ContextVar[list[tuple] | None] = ContextVar("notification_addresses", default=None)


class _DeliveryResolver(aiohttp.ThreadedResolver):
    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_UNSPEC) -> list[dict]:
        addresses = _checked_addresses.get()
        if addresses is None:
            return await super().resolve(host, port, family)
        return [
            {
                "hostname": host, "host": sockaddr[0], "port": sockaddr[1], "family": af,
                "proto": proto, "flags": socket.AI_NUMERICHOST | socket.AI_NUMERICSERV,
            }
            for af, _, proto, _, sockaddr in addresses
        ]


def _custom_webhook_parts(url: str, allow_private_urls: bool) -> SplitResult:
    parts = _http_url(url)
    if parts.username is not None or parts.password is not None:
        raise ValueError("Webhook URLs cannot contain a username or password")
    if not allow_private_urls:
        if parts.scheme != "https":
            raise ValueError("Custom webhooks require HTTPS")
        try:
            address = ipaddress.ip_address(parts.hostname)
        except ValueError:
            pass  # DNS names are checked at delivery time.
        else:
            _require_public_address(address)
    return parts


def _channel_secret(channel: dict) -> str:
    return channel.get("bot_token" if channel["type"] == "telegram" else "webhook_url", "")


def mask_channel_target(channel: dict) -> str:
    if channel["type"] == "telegram":
        return str(channel.get("chat_id", ""))
    if not (url := channel.get("webhook_url")):
        return ""
    parts = _http_url(url)
    if channel["type"] == "discord":
        match = _DISCORD_PATH.fullmatch(parts.path)
        return f"{_DISCORD_BASE}/api/webhooks/{match[1]}/***" if match else ""
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}/***"


def redact_secrets(text: str, secrets_list: Iterable[str]) -> str:
    values = sorted({value for value in secrets_list if value}, key=len, reverse=True)
    if not values:
        return text
    return re.sub("|".join(map(re.escape, values)), "[REDACTED]", text)


def to_public_channel(channel: dict) -> dict:
    kind = channel["type"]
    secret = _channel_secret(channel)
    sensitive = (secret, *_network_config().sensitive_urls)
    public = {
        "id": channel["id"],
        "name": redact_secrets(channel["name"], sensitive),
        "type": kind,
        "enabled": channel["enabled"],
        "lang": channel["lang"],
        "instances": [redact_secrets(value, sensitive) for value in channel["instances"]],
        "events": list(channel["events"]),
        "keywords": [redact_secrets(value, sensitive) for value in channel["keywords"]],
        "cooldown_seconds": channel["cooldown_seconds"],
        "moon_lead_minutes": channel.get("moon_lead_minutes", 10),
        "has_secret": bool(secret),
        "masked_target": mask_channel_target(channel),
        "masked_secret": "***" if secret else "",
    }
    if kind == "telegram":
        public.update(
            chat_id=channel["chat_id"],
            thread_id=channel["thread_id"],
            remote_control=bool(channel.get("remote_control", False)),
            allowed_chat_ids=[redact_secrets(value, sensitive) for value in channel.get("allowed_chat_ids", ())],
        )
        if secret:
            public["masked_secret"] = f"{secret.split(':', 1)[0]}:***{secret[-4:]}"
    return public


def _strings(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{name} must be a list of non-empty strings")
    return [item.strip() for item in value]


def _normalize_allowed_chat_ids(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("allowed_chat_ids must be a list of numeric Telegram chat IDs")
    if len(value) > _MAX_ALLOWED_CHAT_IDS:
        raise ValueError(f"Use at most {_MAX_ALLOWED_CHAT_IDS} allowed_chat_ids")
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if isinstance(item, bool):
            raise ValueError("Invalid Telegram allowed chat ID")
        if isinstance(item, int):
            text = str(item)
        elif isinstance(item, str):
            text = item.strip()
        else:
            raise ValueError("Invalid Telegram allowed chat ID")
        if not _NUMERIC_CHAT_ID.fullmatch(text):
            raise ValueError("Invalid Telegram allowed chat ID")
        canonical = str(int(text))
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return result


def _is_regex(keyword: str) -> bool:
    return len(keyword) >= 2 and keyword.startswith("/") and keyword.endswith("/")


def _normalize_channel(raw: dict, *, allow_private_urls: bool) -> dict:
    kind = raw.get("type")
    if kind not in VALID_CHANNEL_TYPES:
        raise ValueError("Unknown notification channel type")
    name = raw.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
        raise ValueError("Channel name must be 1–64 characters")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    lang = raw.get("lang", "en")
    if lang not in VALID_LANGS:
        raise ValueError("Unknown notification language")
    cooldown = raw.get("cooldown_seconds", 30)
    if type(cooldown) is not int or not 0 <= cooldown <= 3600:
        raise ValueError("cooldown_seconds must be an integer from 0 to 3600")
    moon_lead = raw.get("moon_lead_minutes", 10)
    if type(moon_lead) is not int or not 1 <= moon_lead <= 60:
        raise ValueError("moon_lead_minutes must be an integer from 1 to 60")
    events = _strings(raw.get("events", DEFAULT_EVENTS), "events")
    if any(event not in VALID_EVENT_TYPES for event in events):
        raise ValueError("Unknown notification event type")
    keywords = _strings(raw.get("keywords", []), "keywords")
    if len(keywords) > 32 or any(len(keyword) > 120 for keyword in keywords):
        raise ValueError("Use at most 32 keywords of at most 120 characters each")
    for keyword in keywords:
        if _is_regex(keyword):
            try:
                re.compile(keyword[1:-1])
            except (re.error, OverflowError):
                raise ValueError("Invalid chat keyword regex") from None

    channel = {
        "name": name.strip(), "type": kind, "enabled": enabled, "lang": lang,
        "instances": _strings(raw.get("instances", []), "instances"),
        "events": events, "keywords": keywords, "cooldown_seconds": cooldown,
        "moon_lead_minutes": moon_lead,
    }
    if kind == "telegram":
        token = raw.get("bot_token")
        if not isinstance(token, str) or not _BOT_TOKEN.fullmatch(token.strip()):
            raise ValueError("Invalid Telegram bot token")
        chat_id = raw.get("chat_id")
        if isinstance(chat_id, str):
            chat_id = chat_id.strip()
        if type(chat_id) not in (str, int) or not _CHAT_ID.fullmatch(str(chat_id)):
            raise ValueError("Invalid Telegram chat ID")
        thread_id = raw.get("thread_id")
        if thread_id is not None and (type(thread_id) is not int or thread_id <= 0):
            raise ValueError("thread_id must be a positive integer or null")
        remote_control = raw.get("remote_control", False)
        if not isinstance(remote_control, bool):
            raise ValueError("remote_control must be a boolean")
        allowed_chat_ids = _normalize_allowed_chat_ids(raw.get("allowed_chat_ids", []))
        channel.update(
            bot_token=token.strip(),
            chat_id=chat_id,
            thread_id=thread_id,
            remote_control=remote_control,
            allowed_chat_ids=allowed_chat_ids,
        )
    else:
        url = raw.get("webhook_url")
        if not isinstance(url, str) or not (url := url.strip()):
            raise ValueError("webhook_url is required")
        if kind == "discord":
            parts = _http_url(url)
            if (
                parts.scheme != "https" or parts.hostname not in _DISCORD_HOSTS
                or parts.username is not None or parts.password is not None
                or "?" in url or "#" in url or not _DISCORD_PATH.fullmatch(parts.path)
            ):
                raise ValueError("Invalid Discord webhook URL")
        else:
            _custom_webhook_parts(url, allow_private_urls)
        channel["webhook_url"] = url
    return channel


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class NotificationEvent:
    event_type: str
    severity: str
    instance_id: str | None = None
    instance_name: str | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=_utc_timestamp)
    occurred_at: float = field(default_factory=lambda: time.monotonic())


@dataclass
class _InstanceState:
    online: bool | None = None
    last_disconnect_reason: str = ""
    kick_pending: bool = False
    last_ms_code: str = ""
    last_quest_claimable: int | None = None


# Each pair of strings contains a title and short explanation for that language.
_MESSAGES = {
    "online": (
        ("Instance online", "The instance connected to the Minecraft server."),
        ("实例已上线", "实例已连接到 Minecraft 服务器。"),
    ),
    "offline": (
        ("Instance offline", "The instance disconnected from the Minecraft server."),
        ("实例已离线", "实例已与 Minecraft 服务器断开连接。"),
    ),
    "relog_exhausted": (
        ("Reconnect attempts exhausted", "Automatic reconnection reached its retry limit."),
        ("重连次数已用尽", "自动重连已达到重试上限。"),
    ),
    "ms_auth_code": (
        ("Microsoft sign-in required", "Open the verification page and enter the device code."),
        ("需要登录 Microsoft 账户", "请打开验证页面并输入设备代码。"),
    ),
    "vending_autobuy": (
        ("Vending purchase complete", "The instance completed an automatic vending purchase."),
        ("自动购买成功", "实例已通过售货机自动购买物品。"),
    ),
    "vending_error": (
        ("Vending auto-buy failed", "The automatic purchase round reported an error."),
        ("自动购买失败", "本轮自动购买时发生错误。"),
    ),
    "quest_claimable": (
        ("Quest rewards available", "New quest rewards are ready to claim."),
        ("有任务奖励可领取", "有新的任务奖励可以领取。"),
    ),
    "block_keeper_error": (
        ("Block keeper needs attention", "The block keeper could not complete the interaction."),
        ("方块保持器需要检查", "方块保持器未能完成交互。"),
    ),
    "chat_keyword": (
        ("Chat keyword matched", "A Minecraft chat message matched a configured keyword."),
        ("聊天关键词命中", "Minecraft 聊天消息匹配了已配置的关键词。"),
    ),
    "low_health": (
        ("Low health alert", "Player health dropped below the safety threshold."),
        ("低血量告警", "角色生命值已降至安全阈值以下。"),
    ),
    "player_died": (
        ("Player died", "The player died in-game."),
        ("角色已死亡", "角色在游戏中已死亡。"),
    ),
    "low_tps": (
        ("Low server TPS", "Estimated server TPS dropped below the configured threshold."),
        ("服务器 TPS 偏低", "估算的服务器 TPS 已低于设定阈值。"),
    ),
    "nearby_player": (
        ("Nearby player detected", "Another player entered your visual range."),
        ("发现周边玩家", "有其他玩家进入了当前视距范围。"),
    ),
    "moon_phase": (
        ("Full Moon approaching", "A Minecraft Full Moon night is arriving soon."),
        ("满月即将到来", "游戏内满月之夜即将降临。"),
    ),
    "test": (
        ("Notification test", "This is a test message from MCC-web."),
        ("通知测试", "这是一条来自 MCC-web 的测试消息。"),
    ),
}
_FIELD_LABELS = {
    "instance": ("Instance", "实例"), "reason": ("Reason", "原因"),
    "error": ("Error", "错误"), "attempts": ("Attempts", "尝试次数"),
    "code": ("Device code", "设备代码"), "url": ("Verification page", "验证页面"),
    "bought": ("Items bought", "购买数量"), "count": ("Claimable", "可领取数量"),
    "delta": ("Newly claimable", "新增可领取"), "status": ("Status", "状态"),
    "keyword": ("Keyword", "关键词"), "text": ("Chat message", "聊天消息"),
    "health": ("Health", "生命值"), "threshold": ("Threshold", "阈值"),
    "action": ("Action", "触发动作"), "tps": ("Estimated TPS", "估算 TPS"),
    "food": ("Food", "饥饿值"), "auto_respawn": ("Auto respawn", "自动重生"),
    "player": ("Player", "玩家"), "uuid": ("UUID", "UUID"),
    "dim": ("Dimension", "维度"), "coords": ("Coordinates", "坐标"),
    "x": ("X", "X"), "y": ("Y", "Y"), "z": ("Z", "Z"),
    "distance": ("Distance", "距离"),
    "day": ("Game Day", "游戏天数"), "clock": ("World Time", "世界时间"),
    "moon_phase": ("Moon Phase", "月相"), "eta": ("Full Moon ETA", "距满月入夜"),
}
_SEVERITY_COLORS = {"info": 0x3498DB, "success": 0x2ECC71, "warning": 0xF1C40F, "error": 0xE74C3C}

_TELEGRAM_HELP = (
    (
        "MCC-web Remote Control (safe commands only):\n"
        "/help - Show this help\n"
        "/status [instance_id] - Show instance status\n"
        "/start <instance_id> - Start an instance\n"
        "/stop <instance_id> - Stop an instance\n"
        "/relog <instance_id> - Restart an instance\n"
        "/claim <instance_id> - Claim preset quest rewards"
    ),
    (
        "MCC-web 远程控制（仅限固定安全命令）：\n"
        "/help - 显示此帮助\n"
        "/status [instance_id] - 查看实例状态\n"
        "/start <instance_id> - 启动实例\n"
        "/stop <instance_id> - 停止实例\n"
        "/relog <instance_id> - 重连实例\n"
        "/claim <instance_id> - 使用预设领取任务奖励"
    ),
)
_TELEGRAM_UNSUPPORTED = (
    "Unsupported command. Only fixed safe commands are allowed; send /help for usage.",
    "不支持的命令。仅允许固定安全命令，请发送 /help 查看用法。",
)
_TELEGRAM_USAGE = {
    "help": ("Usage: /help", "用法：/help"),
    "status": ("Usage: /status [instance_id]", "用法：/status [instance_id]"),
    "start": ("Usage: /start <instance_id>", "用法：/start <instance_id>"),
    "stop": ("Usage: /stop <instance_id>", "用法：/stop <instance_id>"),
    "relog": ("Usage: /relog <instance_id>", "用法：/relog <instance_id>"),
    "claim": ("Usage: /claim <instance_id>", "用法：/claim <instance_id>"),
}
_TELEGRAM_NO_HANDLER = (
    "Remote command handler is not configured.",
    "远程命令处理器尚未配置。",
)
_TELEGRAM_HANDLER_ERROR = (
    "Command execution failed.",
    "命令执行失败。",
)


def parse_telegram_command(text: str) -> tuple[str, str | None, str | None]:
    """Parse a Telegram message into (command, instance_id, error_code).

    Non-command text returns ("", None, None).
    Only the fixed SAFE_TELEGRAM_COMMANDS enum is accepted; free-form chat
    and shell commands are never returned as executable commands.
    """
    if not isinstance(text, str):
        return "", None, None
    stripped = text.strip()
    if not stripped.startswith("/"):
        return "", None, None
    parts = stripped.split()
    match = _TELEGRAM_CMD_TOKEN.fullmatch(parts[0])
    if not match:
        return "", None, "unsupported"
    cmd = match.group(1).lower()
    if cmd not in SAFE_TELEGRAM_COMMANDS:
        return "", None, "unsupported"
    if cmd == "help":
        if len(parts) != 1:
            return "help", None, "invalid_arg"
        return "help", None, None
    if cmd == "status":
        if len(parts) == 1:
            return "status", None, None
        if len(parts) == 2 and _SAFE_INSTANCE_ID.fullmatch(parts[1]):
            return "status", parts[1], None
        return "status", None, "invalid_arg"
    if len(parts) == 2 and _SAFE_INSTANCE_ID.fullmatch(parts[1]):
        return cmd, parts[1], None
    return cmd, None, "invalid_arg"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _format_field_value(value: Any, language: int) -> str:
    if isinstance(value, bool):
        return ("Yes", "是")[language] if value else ("No", "否")[language]
    return _clip(str(value), 512)


def _format_event_message(event: NotificationEvent, language: int) -> tuple[str, str]:
    title, body = _MESSAGES[event.event_type][language]
    f = event.fields
    has_xyz = all(k in f and f[k] is not None for k in ("x", "y", "z"))
    dim = f.get("dim")
    if event.event_type == "player_died":
        if has_xyz and dim is not None:
            body = (
                f"The player died in-game at ({f['x']}, {f['y']}, {f['z']}) [DIM {dim}].",
                f"角色已在游戏中死亡，死亡坐标：({f['x']}, {f['y']}, {f['z']}) [维度 {dim}]。",
            )[language]
        elif has_xyz:
            body = (
                f"The player died in-game at ({f['x']}, {f['y']}, {f['z']}).",
                f"角色已在游戏中死亡，死亡坐标：({f['x']}, {f['y']}, {f['z']})。",
            )[language]
        elif dim is not None:
            body = (
                f"The player died in-game [DIM {dim}].",
                f"角色已在游戏中死亡 [维度 {dim}]。",
            )[language]
    elif event.event_type == "nearby_player":
        player = _clip(_text(f.get("player")) or "Unknown", 64)
        dist = f.get("distance")
        if language == 0:
            parts = [f"Player {player} entered visual range"]
            if dist is not None:
                parts.append(f"({dist}m away)")
            if has_xyz:
                parts.append(f"at ({f['x']}, {f['y']}, {f['z']})")
            if dim is not None:
                parts.append(f"[DIM {dim}]")
            body = " ".join(parts) + "."
        else:
            details_zh: list[str] = []
            if dist is not None:
                details_zh.append(f"距离 {dist}m")
            if dim is not None:
                details_zh.append(f"维度 {dim}")
            if has_xyz:
                details_zh.append(f"坐标 ({f['x']}, {f['y']}, {f['z']})")
            if details_zh:
                body = f"玩家 {player} 进入了当前视距范围（{'，'.join(details_zh)}）。"
            else:
                body = f"玩家 {player} 进入了当前视距范围。"
    elif event.event_type == "moon_phase":
        day = f.get("day")
        clock = _text(f.get("clock"))
        eta_sec = f.get("full_moon_eta_sec")
        if f.get("is_full_moon_night") is True or eta_sec == 0:
            body = (
                f"Full Moon night has begun (Day {day}, {clock}).",
                f"满月之夜已降临（第 {day} 天，{clock}）。",
            )[language]
        elif isinstance(eta_sec, (int, float)) and eta_sec > 0:
            mins = max(1, round(eta_sec / 60))
            body = (
                f"Full Moon night arrives in ~{mins} min (Day {day}, {clock}).",
                f"距离满月入夜约 {mins} 分钟（第 {day} 天，{clock}）。",
            )[language]
    return title, body


def _format_payload(channel: dict, event: NotificationEvent) -> dict:
    language = VALID_LANGS.index(channel["lang"])
    title, body = _format_event_message(event, language)
    kind = channel["type"]
    if kind == "webhook":
        return {
            "source": "mcc-web", "event": event.event_type, "severity": event.severity,
            "instance_id": event.instance_id, "instance_name": event.instance_name,
            "title": title, "message": body, "fields": event.fields, "timestamp": event.timestamp,
        }

    raw_fields = event.fields
    has_xyz = all(k in raw_fields and raw_fields[k] is not None for k in ("x", "y", "z"))
    fields: dict[str, Any] = {"instance": event.instance_name or event.instance_id}
    for key, value in raw_fields.items():
        if key in ("full_moon_epoch", "full_moon_eta_sec", "is_full_moon_night"):
            continue
        if has_xyz and key in ("y", "z"):
            continue
        if has_xyz and key == "x":
            fields["coords"] = f"({raw_fields['x']}, {raw_fields['y']}, {raw_fields['z']})"
        elif key == "distance" and value is not None:
            fields["distance"] = f"{value}m"
        else:
            fields[key] = value
    display_fields = [
        (_FIELD_LABELS.get(key, (key, key))[language], _format_field_value(value, language))
        for key, value in fields.items() if value is not None and value != ""
    ]
    if kind == "discord":
        return {"embeds": [{
            "title": title, "description": body, "color": _SEVERITY_COLORS[event.severity],
            "fields": [{"name": name, "value": value, "inline": False} for name, value in display_fields],
            "footer": {"text": "MCC-web"}, "timestamp": event.timestamp,
        }]}

    text = "\n".join(
        [f"<b>{escape(title)}</b>", escape(body)]
        + [f"<b>{escape(name)}:</b> {escape(value)}" for name, value in display_fields]
    )
    payload = {
        "chat_id": channel["chat_id"], "text": text, "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if channel["thread_id"] is not None:
        payload["message_thread_id"] = channel["thread_id"]
    return payload


def _delivery_url(channel: dict, config: _NetworkConfig) -> str:
    if channel["type"] == "telegram":
        return f"{config.telegram_base}/bot{channel['bot_token']}/sendMessage"
    url = channel["webhook_url"]
    if channel["type"] == "discord" and config.discord_base != _DISCORD_BASE:
        relay = urlsplit(config.discord_base)
        return urlsplit(url)._replace(scheme=relay.scheme, netloc=relay.netloc).geturl()
    return url


def _subscribed(channel: dict, instance_id: str | None, event_type: str) -> bool:
    return (
        channel["enabled"] and event_type in channel["events"]
        and (not channel["instances"] or instance_id in channel["instances"])
    )


def _match_keyword(keywords: list[str], text: str) -> str | None:
    folded_text = text.casefold()
    for keyword in keywords:
        if _is_regex(keyword):
            if re.search(keyword[1:-1], text):
                return keyword
        elif keyword.casefold() in folded_text:
            return keyword
    return None


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _metric(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, 2)


def _coord_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return math.floor(number)


class NotificationManager:
    """Single event loop owner for channel configuration, delivery and history."""

    def __init__(self, config_path: str | Path, *, http_session_factory=None):
        self._config_path = Path(config_path)
        self._channels = self._load()
        self._history: deque[dict] = deque(maxlen=20)
        self._instance_state: dict[str, _InstanceState] = {}
        self._last_delivery: dict[tuple[Any, ...], float] = {}
        self._moon_notified_epochs: set[tuple[str, str | None, int]] = set()
        self._queue: asyncio.Queue[NotificationEvent] = asyncio.Queue(maxsize=_QUEUE_SIZE)
        self._http_session_factory = http_session_factory
        self._session: aiohttp.ClientSession | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._test_tasks: set[asyncio.Task[dict]] = set()
        self._poll_tasks: dict[str, asyncio.Task[None]] = {}
        self._poll_signatures: dict[str, str] = {}
        self._command_handler: CommandHandler | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._closing = False

    def set_command_handler(self, handler: CommandHandler | None) -> None:
        """Register the async callback that executes allowlisted Telegram remote commands."""
        if handler is not None and not callable(handler):
            raise TypeError("command handler must be callable or None")
        self._command_handler = handler

    def _load(self) -> dict[str, dict]:
        try:
            root = json.loads(self._config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return {}
        if not isinstance(root, dict) or not isinstance(root.get("channels"), list):
            return {}
        channels = {}
        for raw in root["channels"]:
            if not isinstance(raw, dict) or not isinstance(channel_id := raw.get("id"), str):
                continue
            if not channel_id or channel_id in channels:
                continue
            try:
                # Keep saved private targets visible even when the operator turns off egress to them.
                channel = _normalize_channel(raw, allow_private_urls=True)
            except ValueError:
                continue
            channels[channel_id] = {**channel, "id": channel_id}
            if len(channels) >= _MAX_CHANNELS:
                break
        return channels

    def _save(self, channels: dict[str, dict]) -> None:
        path = self._config_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                prefix=f".{path.name}.", suffix=".tmp", delete=False,
            ) as file:
                tmp = Path(file.name)
                json.dump({"channels": list(channels.values())}, file, ensure_ascii=False, indent=2)
                file.flush()
                os.fsync(file.fileno())
            if os.name == "posix":
                with suppress(OSError):
                    tmp.chmod(0o600)
            os.replace(tmp, path)
            tmp = None
        finally:
            if tmp is not None:
                with suppress(FileNotFoundError):
                    tmp.unlink()
        self._channels = channels

    @staticmethod
    def get_network_status() -> dict[str, bool]:
        return get_network_status()

    def list_channels(self) -> list[dict]:
        return [to_public_channel(channel) for channel in self._channels.values()]

    def get_snapshot(self) -> dict:
        return {
            "network": self.get_network_status(), "channels": self.list_channels(),
            "history": [dict(entry) for entry in self._history], "event_types": list(VALID_EVENT_TYPES),
        }

    def create_channel(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("Channel settings must be an object")
        if len(self._channels) >= _MAX_CHANNELS:
            raise ValueError("At most 20 notification channels are supported")
        channel = _normalize_channel(raw, allow_private_urls=_allow_private_urls())
        channel_id = secrets.token_hex(6)
        while channel_id in self._channels:
            channel_id = secrets.token_hex(6)
        channel["id"] = channel_id
        self._save({**self._channels, channel_id: channel})
        self._sync_pollers()
        return to_public_channel(channel)

    def update_channel(self, channel_id: str, raw: dict) -> dict | None:
        if (previous := self._channels.get(channel_id)) is None:
            return None
        if not isinstance(raw, dict):
            raise ValueError("Channel settings must be an object")
        merged = {**previous, **raw}
        if merged["type"] != previous["type"]:
            for key in ("webhook_url", "bot_token", "chat_id", "thread_id", "remote_control", "allowed_chat_ids"):
                if key not in raw:
                    merged.pop(key, None)
        else:
            key = "bot_token" if previous["type"] == "telegram" else "webhook_url"
            value = merged.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                merged[key] = previous[key]
        channel = _normalize_channel(merged, allow_private_urls=_allow_private_urls())
        channel["id"] = channel_id
        self._save({**self._channels, channel_id: channel})
        self._sync_pollers()
        return to_public_channel(channel)

    def delete_channel(self, channel_id: str) -> bool:
        if channel_id not in self._channels:
            return False
        self._save({key: value for key, value in self._channels.items() if key != channel_id})
        self._last_delivery = {key: stamp for key, stamp in self._last_delivery.items() if key[0] != channel_id}
        self._moon_notified_epochs = {item for item in self._moon_notified_epochs if item[0] != channel_id}
        self._sync_pollers()
        return True

    def reload(self) -> list[dict]:
        """Reload channels from disk and reconcile Telegram long-polling tasks."""
        self._channels = self._load()
        valid_ids = set(self._channels)
        self._last_delivery = {
            key: stamp for key, stamp in self._last_delivery.items() if key[0] in valid_ids
        }
        self._moon_notified_epochs = {item for item in self._moon_notified_epochs if item[0] in valid_ids}
        self._sync_pollers()
        return self.list_channels()

    def forget_instance(self, inst_id: str) -> None:
        self._instance_state.pop(inst_id, None)
        self._last_delivery = {key: stamp for key, stamp in self._last_delivery.items() if key[1] != inst_id}
        self._moon_notified_epochs = {item for item in self._moon_notified_epochs if item[1] != inst_id}

    def handle_instance_event(self, inst_id: str, instance_name: str, event_type: str, data: Any) -> None:
        def emit(kind: str, severity: str, **fields: Any) -> None:
            self.enqueue_event(NotificationEvent(kind, severity, inst_id, instance_name, fields))

        payload = data if isinstance(data, dict) else {}
        if event_type in ("disconnect_reason", "status", "auth_prompt", "quests"):
            state = self._instance_state.setdefault(inst_id, _InstanceState())
            if event_type == "disconnect_reason":
                state.last_disconnect_reason = _text(payload.get("reason", data))
                state.kick_pending = payload.get("kicked", bool(state.last_disconnect_reason)) is True
                state.last_quest_claimable = None
            elif event_type == "status" and "in_game" in payload:
                was_online = state.online
                state.online = payload["in_game"] == "online"
                if state.online:
                    if was_online is not True:
                        state.last_disconnect_reason = ""
                        state.kick_pending = False
                        emit("online", "success")
                else:
                    state.last_quest_claimable = None
                    if was_online is True or state.kick_pending:
                        reason, state.last_disconnect_reason = state.last_disconnect_reason, ""
                        state.kick_pending = False
                        emit("offline", "warning", **({"reason": reason} if reason else {}))
            elif event_type == "auth_prompt":
                if data is None:
                    state.last_ms_code = ""
                elif payload.get("type") == "microsoft_device_code":
                    code = _text(payload.get("code"))
                    if code and code != state.last_ms_code:
                        state.last_ms_code = code
                        emit("ms_auth_code", "warning", code=code, url=_text(payload.get("url")))
            elif event_type == "quests" and payload.get("synced") is True:
                count = _count(payload.get("claimable_count"))
                delta = count - (state.last_quest_claimable or 0)
                state.last_quest_claimable = count
                if delta > 0:
                    emit("quest_claimable", "info", count=count, delta=delta)
        elif event_type == "relog_exhausted":
            emit(
                "relog_exhausted", "error",
                reason=_text(payload.get("reason") or payload.get("error") or payload.get("message") or data),
                attempts=payload.get("attempts", payload.get("max_retries")),
            )
        elif event_type == "vending_auto_buy_round" and isinstance(data, dict):
            if payload.get("ok") is False:
                emit("vending_error", "error", error=_text(payload.get("error") or payload.get("message")))
            elif (bought := _count(payload.get("bought"))) > 0:
                emit("vending_autobuy", "success", bought=bought)
        elif event_type == "device_gui" and payload.get("status") in ("timeout", "error", "failed"):
            emit("block_keeper_error", "warning", status=payload["status"], error=_text(payload.get("error")))
        elif event_type == "chat":
            text = _MC_COLORS.sub("", _text(payload.get("text")))
            if text.strip() and any(
                channel["keywords"] and _subscribed(channel, inst_id, "chat_keyword")
                for channel in self._channels.values()
            ):
                emit("chat_keyword", "info", text=text)
        elif event_type == "low_health":
            fields: dict[str, Any] = {}
            if (hp := _metric(payload.get("health", payload.get("hp")))) is not None:
                fields["health"] = hp
            if (threshold := _metric(payload.get("threshold", payload.get("threshold_hp")))) is not None:
                fields["threshold"] = threshold
            if (food := _metric(payload.get("food"))) is not None:
                fields["food"] = food
            if (action := _text(payload.get("action"))):
                fields["action"] = action
            emit("low_health", "warning", **fields)
        elif event_type == "player_died":
            fields = {}
            if (hp := _metric(payload.get("health", payload.get("hp")))) is not None:
                fields["health"] = hp
            if (dim := _coord_int(payload.get("dim", payload.get("dimension")))) is not None:
                fields["dim"] = dim
            x = _coord_int(payload.get("x"))
            y = _coord_int(payload.get("y"))
            z = _coord_int(payload.get("z"))
            if x is not None and y is not None and z is not None:
                fields["x"] = x
                fields["y"] = y
                fields["z"] = z
            if isinstance(payload.get("auto_respawn"), bool):
                fields["auto_respawn"] = payload["auto_respawn"]
            if (reason := _text(payload.get("reason"))):
                fields["reason"] = reason
            emit("player_died", "error", **fields)
        elif event_type == "low_tps":
            fields = {}
            if (tps := _metric(payload.get("tps", payload.get("estimated_tps")))) is not None:
                fields["tps"] = tps
            if (threshold := _metric(payload.get("threshold", payload.get("low_tps_threshold")))) is not None:
                fields["threshold"] = threshold
            emit("low_tps", "warning", **fields)
        elif event_type == "nearby_player":
            player_name = _MC_COLORS.sub("", _text(payload.get("player") or payload.get("name"))).strip()
            if not player_name:
                return
            fields = {"player": player_name}
            if (player_uuid := _text(payload.get("uuid")).strip()):
                fields["uuid"] = player_uuid
            if (dim := _coord_int(payload.get("dim", payload.get("dimension")))) is not None:
                fields["dim"] = dim
            x = _coord_int(payload.get("x"))
            y = _coord_int(payload.get("y"))
            z = _coord_int(payload.get("z"))
            if x is not None and y is not None and z is not None:
                fields["x"] = x
                fields["y"] = y
                fields["z"] = z
            if (dist := _metric(payload.get("distance"))) is not None:
                fields["distance"] = dist
            emit("nearby_player", "warning", **fields)
        elif event_type == "moon_phase":
            if payload.get("daylight_frozen") is True:
                return
            eta = _metric(payload.get("full_moon_eta_sec"))
            epoch = payload.get("full_moon_epoch")
            if eta is None or eta < 0 or eta > 3600 or type(epoch) is not int:
                return
            eligible = any(
                _subscribed(ch, inst_id, "moon_phase")
                and eta <= ch.get("moon_lead_minutes", 10) * 60
                and (cid, inst_id, epoch) not in self._moon_notified_epochs
                for cid, ch in self._channels.items()
            )
            if not eligible:
                return
            eta_sec = int(round(eta))
            is_now = bool(payload.get("is_full_moon_night")) or eta_sec == 0
            eta_label = "Now" if is_now else f"{max(1, round(eta_sec / 60))}m"
            phase_text = f"{_text(payload.get('moon_phase_emoji'))} {_text(payload.get('moon_phase_key'))}".strip()
            fields = {
                "day": _count(payload.get("day")) or 1,
                "clock": _text(payload.get("clock")) or "06:00",
                "moon_phase": phase_text or "full_moon",
                "eta": eta_label,
                "full_moon_eta_sec": eta_sec,
                "full_moon_epoch": epoch,
                "is_full_moon_night": is_now,
            }
            emit("moon_phase", "info", **fields)

    def enqueue_event(self, event: NotificationEvent) -> None:
        if not self._closing:
            with suppress(asyncio.QueueFull):
                self._queue.put_nowait(event)

    @staticmethod
    def _is_pollable(channel: dict | None) -> bool:
        return bool(
            channel is not None
            and channel.get("type") == "telegram"
            and channel.get("enabled") is True
            and channel.get("remote_control") is True
            and channel.get("allowed_chat_ids")
        )

    def _sync_pollers(self) -> None:
        if self._closing or self._worker_task is None or self._worker_task.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return

        desired: dict[str, str] = {}
        for channel_id, channel in self._channels.items():
            if self._is_pollable(channel):
                desired[channel_id] = channel["bot_token"]

        for channel_id in list(self._poll_tasks):
            task = self._poll_tasks[channel_id]
            if channel_id not in desired or self._poll_signatures.get(channel_id) != desired[channel_id] or task.done():
                task.cancel()
                self._poll_tasks.pop(channel_id, None)
                self._poll_signatures.pop(channel_id, None)

        for channel_id, token in desired.items():
            if channel_id not in self._poll_tasks:
                task = asyncio.create_task(self._poll_telegram_channel(channel_id))
                self._poll_tasks[channel_id] = task
                self._poll_signatures[channel_id] = token

    async def start(self) -> None:
        async with self._lifecycle_lock:
            if self._worker_task is None or self._worker_task.done():
                self._worker_task = asyncio.create_task(self._worker())
            self._sync_pollers()

    async def close(self) -> None:
        async with self._lifecycle_lock:
            self._closing = True
            worker = self._worker_task
            poll_tasks = list(self._poll_tasks.values())
            self._poll_tasks.clear()
            self._poll_signatures.clear()
            try:
                for task in poll_tasks:
                    task.cancel()
                if poll_tasks:
                    with suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(
                            asyncio.gather(*poll_tasks, return_exceptions=True),
                            timeout=_POLL_SHUTDOWN_TIMEOUT,
                        )
                try:
                    if worker is not None and not worker.done():
                        with suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(self._queue.join(), _SHUTDOWN_GRACE_SECONDS)
                finally:
                    tasks = self._test_tasks.copy()
                    if worker is not None:
                        tasks.add(worker)
                    for task in tasks:
                        task.cancel()
                    if tasks:
                        with suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(
                                asyncio.gather(*tasks, return_exceptions=True),
                                timeout=_POLL_SHUTDOWN_TIMEOUT,
                            )
                    self._worker_task = None
                    while not self._queue.empty():
                        self._queue.get_nowait()
                        self._queue.task_done()
                    self._queue = asyncio.Queue(maxsize=_QUEUE_SIZE)
                    session, self._session = self._session, None
                    if session is not None:
                        await session.close()
            finally:
                self._closing = False

    def _sensitive_values(self, channel: dict | None = None, config: _NetworkConfig | None = None) -> list[str]:
        cfg = config or _network_config()
        sensitive = [*cfg.sensitive_urls, cfg.telegram_base, cfg.discord_base]
        if channel is not None:
            sensitive.append(_channel_secret(channel))
        sensitive.extend(_channel_secret(item) for item in self._channels.values())
        return sensitive

    async def _send_telegram_reply(
        self,
        channel: dict,
        chat_id: int | str,
        text: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        config = _network_config()
        sensitive = self._sensitive_values(channel, config)
        url = f"{config.telegram_base}/bot{channel['bot_token']}/sendMessage"
        sensitive.append(url)
        clean_text = _clip(redact_secrets(text, sensitive), 4000)
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": escape(clean_text),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if thread_id is not None:
            payload["message_thread_id"] = thread_id
        proxy_option = {"proxy": config.proxy} if config.proxy else {}
        with suppress(Exception):
            async with self._get_session().post(
                url,
                json=payload,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT),
                **proxy_option,
            ):
                pass

    async def _handle_telegram_update(self, channel_id: str, update: dict[str, Any]) -> None:
        channel = self._channels.get(channel_id)
        if not self._is_pollable(channel):
            return
        assert channel is not None

        message = update.get("message")
        if not isinstance(message, dict):
            return
        chat = message.get("chat")
        if not isinstance(chat, dict):
            return
        raw_chat_id = chat.get("id")
        if isinstance(raw_chat_id, bool) or not isinstance(raw_chat_id, (int, str)):
            return
        raw_chat_str = str(raw_chat_id).strip()
        if not _NUMERIC_CHAT_ID.fullmatch(raw_chat_str):
            return
        chat_id_str = str(int(raw_chat_str))
        if chat_id_str not in set(channel.get("allowed_chat_ids", ())):
            return

        text = message.get("text")
        if not isinstance(text, str):
            return

        cmd, instance_id, err = parse_telegram_command(text)
        if not cmd and err is None:
            return

        language = VALID_LANGS.index(channel["lang"])
        raw_thread = message.get("message_thread_id")
        if type(raw_thread) is int and raw_thread > 0:
            reply_thread = raw_thread
        elif chat_id_str == str(channel["chat_id"]) and channel.get("thread_id") is not None:
            reply_thread = channel["thread_id"]
        else:
            reply_thread = None

        if err == "unsupported":
            await self._send_telegram_reply(
                channel, raw_chat_id, _TELEGRAM_UNSUPPORTED[language], thread_id=reply_thread,
            )
            return
        if err == "invalid_arg":
            await self._send_telegram_reply(
                channel, raw_chat_id, _TELEGRAM_USAGE[cmd][language], thread_id=reply_thread,
            )
            return
        if cmd == "help":
            await self._send_telegram_reply(
                channel, raw_chat_id, _TELEGRAM_HELP[language], thread_id=reply_thread,
            )
            return

        handler = self._command_handler
        if handler is None:
            await self._send_telegram_reply(
                channel, raw_chat_id, _TELEGRAM_NO_HANDLER[language], thread_id=reply_thread,
            )
            return

        sender = message.get("from")
        if isinstance(sender, dict):
            uname = _text(sender.get("username"))
            uid = sender.get("id")
            from_user = f"@{uname}" if uname else (str(uid) if type(uid) is int else chat_id_str)
        else:
            from_user = chat_id_str

        context = {
            "channel_id": channel["id"],
            "channel_name": channel["name"],
            "chat_id": chat_id_str,
            "thread_id": reply_thread,
            "lang": channel["lang"],
            "from_user": from_user,
        }
        try:
            result = await handler(cmd, instance_id, context)
            if isinstance(result, dict):
                reply_text = _text(result.get("message")) or _text(result.get("error")) or ("OK" if result.get("ok") else _TELEGRAM_HANDLER_ERROR[language])
            elif isinstance(result, str):
                reply_text = result or "OK"
            else:
                reply_text = str(result)
        except asyncio.CancelledError:
            raise
        except Exception:
            reply_text = _TELEGRAM_HANDLER_ERROR[language]

        await self._send_telegram_reply(channel, raw_chat_id, reply_text, thread_id=reply_thread)

    async def _poll_telegram_channel(self, channel_id: str) -> None:
        offset: int | None = None
        while not self._closing:
            channel = self._channels.get(channel_id)
            if not self._is_pollable(channel):
                return
            assert channel is not None
            config = _network_config()
            url = f"{config.telegram_base}/bot{channel['bot_token']}/getUpdates"
            payload: dict[str, Any] = {
                "timeout": _TELEGRAM_POLL_TIMEOUT,
                "allowed_updates": ["message"],
            }
            if offset is not None:
                payload["offset"] = offset
            proxy_option = {"proxy": config.proxy} if config.proxy else {}
            try:
                async with self._get_session().post(
                    url,
                    json=payload,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=_TELEGRAM_POLL_HTTP_TIMEOUT),
                    **proxy_option,
                ) as response:
                    if response.status != 200:
                        await asyncio.sleep(_TELEGRAM_POLL_ERROR_BACKOFF)
                        continue
                    body = await response.json(content_type=None)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(_TELEGRAM_POLL_ERROR_BACKOFF)
                continue

            if not isinstance(body, dict) or body.get("ok") is not True or not isinstance(body.get("result"), list):
                await asyncio.sleep(_TELEGRAM_POLL_ERROR_BACKOFF)
                continue

            for update in body["result"]:
                if self._closing:
                    return
                if not isinstance(update, dict):
                    continue
                update_id = update.get("update_id")
                if type(update_id) is int:
                    offset = max(offset or 0, update_id + 1)
                await self._handle_telegram_update(channel_id, update)

            if _TELEGRAM_POLL_IDLE_DELAY > 0:
                await asyncio.sleep(_TELEGRAM_POLL_IDLE_DELAY)

    async def _worker(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                for channel_id in tuple(self._channels):
                    channel = self._channels.get(channel_id)
                    if channel is None or not _subscribed(channel, event.instance_id, event.event_type):
                        continue
                    if event.event_type == "moon_phase":
                        eta_sec = event.fields.get("full_moon_eta_sec")
                        epoch = event.fields.get("full_moon_epoch")
                        lead_sec = channel.get("moon_lead_minutes", 10) * 60
                        if (
                            not isinstance(eta_sec, (int, float))
                            or eta_sec < 0
                            or eta_sec > lead_sec
                            or type(epoch) is not int
                        ):
                            continue
                        moon_key = (channel_id, event.instance_id, epoch)
                        if moon_key in self._moon_notified_epochs:
                            continue
                        if len(self._moon_notified_epochs) >= 2048:
                            self._moon_notified_epochs.clear()
                        self._moon_notified_epochs.add(moon_key)
                        await self._deliver(channel, event)
                        continue
                    if event.event_type == "nearby_player":
                        key: tuple[Any, ...] = (
                            channel_id,
                            event.instance_id,
                            event.event_type,
                            _text(event.fields.get("player")).casefold(),
                        )
                    else:
                        key = (channel_id, event.instance_id, event.event_type)
                    cooldown = channel["cooldown_seconds"] if event.event_type not in _BYPASS_COOLDOWN else 0
                    last_delivery = self._last_delivery.get(key)
                    if cooldown and last_delivery is not None and event.occurred_at - last_delivery < cooldown:
                        continue
                    delivery = event
                    if event.event_type == "chat_keyword":
                        text = _text(event.fields.get("text"))
                        keyword = _match_keyword(channel["keywords"], text) if text else None
                        if keyword is None:
                            continue
                        delivery = replace(event, fields={**event.fields, "keyword": keyword})
                    self._last_delivery[key] = event.occurred_at
                    await self._deliver(channel, delivery)
            finally:
                self._queue.task_done()

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            if self._http_session_factory is not None:
                self._session = self._http_session_factory()
            else:
                # Connections and DNS results for trusted relays must not be
                # reused for custom webhooks that require a public destination.
                connector = aiohttp.TCPConnector(
                    resolver=_DeliveryResolver(), force_close=True, use_dns_cache=False,
                )
                self._session = aiohttp.ClientSession(
                    connector=connector, cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                )
        return self._session

    async def send_test(self, channel_id: str) -> dict | None:
        if (channel := self._channels.get(channel_id)) is None:
            return None
        if self._closing:
            return {"ok": False, "status_code": None, "error": "Notification manager is shutting down"}
        task = asyncio.create_task(self._deliver(channel, NotificationEvent("test", "info")))
        self._test_tasks.add(task)
        try:
            return await task
        finally:
            self._test_tasks.discard(task)

    async def _deliver(self, channel: dict, event: NotificationEvent) -> dict:
        config = _network_config()
        sensitive = [*config.sensitive_urls, config.telegram_base, config.discord_base, _channel_secret(channel)]
        sensitive.extend(_channel_secret(item) for item in self._channels.values())
        if channel["type"] == "discord":
            sensitive.append(urlsplit(channel["webhook_url"]).path.rstrip("/").rsplit("/", 1)[-1])
        if event.event_type == "ms_auth_code":
            sensitive.append(_text(event.fields.get("code")))
        status = None
        error = None
        resolver_token = None
        try:
            url = _delivery_url(channel, config)
            sensitive.append(url)
            if channel["type"] == "webhook":
                parts = _custom_webhook_parts(url, config.allow_private_urls)
                addresses = await asyncio.wait_for(
                    _validate_public_host(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)),
                    _REQUEST_TIMEOUT,
                )
                if config.proxy is None:
                    resolver_token = _checked_addresses.set(addresses)

            proxy_option = {"proxy": config.proxy} if config.proxy else {}
            async with self._get_session().post(
                url, json=_format_payload(channel, event), allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT), **proxy_option,
            ) as response:
                status = response.status
                if not 200 <= status < 300:
                    error = f"HTTP {status}"
        except asyncio.TimeoutError:
            error = "Notification delivery timed out"
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            # The HTTP client can reformat a URL before including it in an error.
            error = _clip(redact_secrets(message, (*sensitive, *_URL_IN_ERROR.findall(message))), 512)
        finally:
            if resolver_token is not None:
                _checked_addresses.reset(resolver_token)

        result = {"ok": error is None, "status_code": status, "error": error}
        self._history.appendleft({
            **result, "timestamp": _utc_timestamp(), "event": event.event_type,
            "channel_id": channel["id"], "channel_type": channel["type"],
            "channel_name": redact_secrets(channel["name"], sensitive),
            "instance_id": None if event.instance_id is None else redact_secrets(event.instance_id, sensitive),
            "instance_name": None if event.instance_name is None else redact_secrets(event.instance_name, sensitive),
        })
        return result
