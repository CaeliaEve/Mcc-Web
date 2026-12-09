"""Bounded console history shared by the Minecraft clients."""

from datetime import datetime, timedelta, timezone
from typing import Any

CST = timezone(timedelta(hours=8))


class RingBuffer:
    def __init__(self, max_len: int = 300) -> None:
        self.max_len = max_len
        self.buffer: list[dict[str, Any]] = []

    def append(self, text: str, raw: str | None = None) -> dict[str, Any]:
        item = {"time": datetime.now(CST).strftime("%H:%M:%S"), "text": text}
        if raw is not None and raw != text:
            item["raw"] = raw
        self.buffer.append(item)
        if len(self.buffer) > self.max_len:
            self.buffer.pop(0)
        return item

    def get_all(self) -> list[dict[str, Any]]:
        return list(self.buffer)
