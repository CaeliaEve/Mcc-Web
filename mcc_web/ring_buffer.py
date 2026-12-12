"""Bounded console history shared by the Minecraft clients."""

from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any

CST = timezone(timedelta(hours=8))


class RingBuffer:
    def __init__(self, max_len: int = 300) -> None:
        self.max_len = max_len
        self.buffer: deque[dict[str, Any]] = deque(maxlen=max_len)
        self._latest_seq: int = 0

    @property
    def latest_seq(self) -> int:
        return self._latest_seq

    def append(self, text: str, raw: str | None = None) -> dict[str, Any]:
        self._latest_seq += 1
        item: dict[str, Any] = {
            "seq": self._latest_seq,
            "time": datetime.now(CST).strftime("%H:%M:%S"),
            "text": text,
        }
        if raw is not None and raw != text:
            item["raw"] = raw
        self.buffer.append(item)
        return item

    def get_all(self) -> list[dict[str, Any]]:
        return list(self.buffer)

    def get_since(self, since_seq: int) -> tuple[list[dict[str, Any]], bool]:
        if since_seq <= 0:
            return list(self.buffer), False
        if since_seq >= self._latest_seq:
            return [], False
        if not self.buffer:
            return [], True
        oldest_seq = int(self.buffer[0]["seq"])
        if since_seq < oldest_seq:
            return list(self.buffer), True
        return [item for item in self.buffer if int(item["seq"]) > since_seq], False
