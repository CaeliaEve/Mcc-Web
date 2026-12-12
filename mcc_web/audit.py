"""Bounded, secret-scrubbing audit log with JSONL persistence."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import tempfile
import threading
from collections import deque
from contextlib import suppress
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

_SAFE_BOOL_META_KEYS = frozenset({
    "has_pin",
    "has_secret",
    "pin_required",
    "includes_secrets",
    "secrets_decrypted",
})

_SENSITIVE_SUBSTRINGS = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "webhook",
    "authorization",
    "cookie",
    "credential",
    "private_key",
    "api_key",
    "apikey",
    "bearer",
)
_PIN_KEY_RE = re.compile(r"(?:^|[_\-\s])pin(?:$|[_\-\s]|hash|code)", re.IGNORECASE)

_SCRUB_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"""https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[^\s"'<>]+""",
            re.IGNORECASE,
        ),
        "[REDACTED]",
    ),
    (
        re.compile(
            r"""https?://[^\s"'<>]*/bot\d+:[A-Za-z0-9_-]{20,}[^\s"'<>]*""",
            re.IGNORECASE,
        ),
        "[REDACTED]",
    ),
    (
        re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b"),
        "[REDACTED]",
    ),
    (
        re.compile(r"""https?://[^/\s:@"'<>]+:[^/\s@"'<>]+@[^\s"'<>]+""", re.IGNORECASE),
        "[REDACTED]",
    ),
    (
        re.compile(
            r"""https?://[^\s"'<>]*(?:/webhooks?/[^\s"'<>]+|\?[^\s"'<>]*(?:key|token|secret|pass|sig|auth)[^\s"'<>]*)""",
            re.IGNORECASE,
        ),
        "[REDACTED]",
    ),
    (
        re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
        r"\1 [REDACTED]",
    ),
    (
        re.compile(
            r"""\b(mcc_token|password|passwd|passphrase|bot_token|webhook_url|access_token|refresh_token|token|secret)\s*([:=])\s*[^\s,;'"&]+""",
            re.IGNORECASE,
        ),
        r"\1\2[REDACTED]",
    ),
)

_MAX_TEXT_LEN = 512
_MAX_SHORT_LEN = 128
_MAX_DETAIL_DEPTH = 6
_MAX_DETAIL_ITEMS = 32


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def scrub_text(text: str, *, limit: int = _MAX_TEXT_LEN) -> str:
    """Remove raw credentials, tokens, and webhook URLs from a string."""
    cleaned = text
    for pattern, replacement in _SCRUB_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return _clip(cleaned, limit)


def _is_sensitive_key(key: str, value: Any) -> bool:
    lowered = key.strip().lower()
    if lowered in _SAFE_BOOL_META_KEYS and isinstance(value, bool):
        return False
    if any(part in lowered for part in _SENSITIVE_SUBSTRINGS):
        return True
    if _PIN_KEY_RE.search(lowered):
        return True
    return False


def _sanitize_value(value: Any, *, depth: int = 0) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return scrub_text(value)
    if depth >= _MAX_DETAIL_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for index, (raw_key, raw_val) in enumerate(value.items()):
            if index >= _MAX_DETAIL_ITEMS:
                break
            key = scrub_text(str(raw_key), limit=_MAX_SHORT_LEN)
            if _is_sensitive_key(key, raw_val):
                result[key] = "[REDACTED]"
            else:
                result[key] = _sanitize_value(raw_val, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple, set)):
        items = list(value)[:_MAX_DETAIL_ITEMS]
        return [_sanitize_value(item, depth=depth + 1) for item in items]
    return scrub_text(str(value))


def _sanitize_detail(detail: Any) -> dict[str, Any] | None:
    if detail is None:
        return None
    if isinstance(detail, dict):
        return _sanitize_value(detail, depth=0)
    return {"value": _sanitize_value(detail, depth=1)}


class AuditLog:
    """Thread-safe bounded in-memory ring with JSONL persistence (0o600 on POSIX)."""

    def __init__(self, path: str | Path, max_entries: int = 500) -> None:
        if type(max_entries) is not int or max_entries < 1:
            raise ValueError("max_entries must be a positive integer")
        self._path = Path(path)
        self._max_entries = max_entries
        self._lock = threading.RLock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self._disk_lines = 0
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def _load(self) -> None:
        try:
            raw_lines = self._path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        loaded: deque[dict[str, Any]] = deque(maxlen=self._max_entries)
        for line in raw_lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                entry = json.loads(stripped)
            except (ValueError, RecursionError):
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get("action"), str):
                continue
            loaded.append(entry)
        self._entries = loaded
        self._disk_lines = len(raw_lines)

    def _rewrite_atomic(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._path.parent,
                prefix=f".{self._path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                if os.name == "posix":
                    with suppress(OSError):
                        os.fchmod(handle.fileno(), 0o600)
                for entry in self._entries:
                    handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._path)
            tmp_path = None
            self._disk_lines = len(self._entries)
        finally:
            if tmp_path is not None:
                with suppress(OSError):
                    tmp_path.unlink()

    def _append_line(self, entry: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        if os.name == "posix":
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            fd = os.open(self._path, flags, 0o600)
            try:
                with suppress(OSError):
                    os.fchmod(fd, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as handle:
                    fd = -1
                    handle.write(line)
                    handle.flush()
            finally:
                if fd >= 0:
                    with suppress(OSError):
                        os.close(fd)
        else:
            with open(self._path, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
        self._disk_lines += 1

    def record(
        self,
        action: str,
        *,
        actor: str = "web",
        instance: str | None = None,
        summary: str = "",
        ok: bool = True,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record a sanitized audit event in memory and on disk."""
        clean_action = scrub_text(str(action).strip() or "unknown", limit=_MAX_SHORT_LEN)
        clean_actor = scrub_text(str(actor).strip() or "web", limit=_MAX_SHORT_LEN)
        clean_instance = (
            None
            if instance is None or not str(instance).strip()
            else scrub_text(str(instance).strip(), limit=_MAX_SHORT_LEN)
        )
        clean_summary = scrub_text(str(summary) if summary is not None else "", limit=_MAX_TEXT_LEN)
        clean_detail = _sanitize_detail(detail)

        entry: dict[str, Any] = {
            "id": secrets.token_hex(6),
            "ts": _utc_timestamp(),
            "action": clean_action,
            "actor": clean_actor,
            "instance": clean_instance,
            "ok": bool(ok),
            "summary": clean_summary,
            "detail": clean_detail,
        }

        with self._lock:
            self._entries.append(entry)
            try:
                if self._disk_lines >= self._max_entries * 2:
                    self._rewrite_atomic()
                else:
                    self._append_line(entry)
            except OSError as exc:
                _LOGGER.warning("Failed to persist audit entry to %s: %s", self._path, exc)
        return deepcopy(entry)

    def list_entries(
        self,
        limit: int = 100,
        action: str | None = None,
        instance: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return newest-first copies of audit entries matching optional filters."""
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        if limit <= 0:
            return []
        capped = min(limit, self._max_entries)
        action_filter = action.strip() if isinstance(action, str) and action.strip() else None
        instance_filter = instance.strip() if isinstance(instance, str) and instance.strip() else None

        with self._lock:
            results: list[dict[str, Any]] = []
            for entry in reversed(self._entries):
                if action_filter is not None:
                    entry_action = entry.get("action", "")
                    if entry_action != action_filter and not entry_action.startswith(f"{action_filter}."):
                        continue
                if instance_filter is not None and entry.get("instance") != instance_filter:
                    continue
                results.append(deepcopy(entry))
                if len(results) >= capped:
                    break
            return results
