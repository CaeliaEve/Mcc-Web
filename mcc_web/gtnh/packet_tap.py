"""Bounded in-memory Play-phase packet metadata tap."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
import struct
import time
from typing import Any

from .protocol import PLAY_C2S_CUSTOM_PAYLOAD, decode_c17_custom_payload

_MAX_CHANNEL_STATS = 256


def _format_packet_hex(packet_id: int) -> str:
    if 0 <= packet_id <= 0xFF:
        return f"0x{packet_id:02X}"
    return f"0x{packet_id & 0xFFFFFFFF:X}"


def record_malformed_packet(
    packet_id: int,
    payload: bytes,
    error: Exception,
    *,
    cwd: str,
    bad_packet_log_ts: dict[int, float],
    log_fn: Callable[[str], None],
    monotonic_fn: Callable[[], float] = time.monotonic,
    time_fn: Callable[[], float] = time.time,
) -> None:
    """Rate-limit malformed packet warnings (60s per opcode) and retain up to 5 debug `.bin` dumps."""
    now = monotonic_fn()
    last = bad_packet_log_ts.get(packet_id, -60.0)
    if now - last >= 60.0:
        bad_packet_log_ts[packet_id] = now
        log_fn(
            f"Skipped malformed packet 0x{packet_id:02X} ({len(payload)} bytes): "
            f"{type(error).__name__}: {error}"
        )
    if not cwd:
        return
    try:
        debug_dir = Path(cwd) / "debug_packets"
        debug_dir.mkdir(parents=True, exist_ok=True)
        prefix = f"pkt_{packet_id:02x}_"
        target = debug_dir / f"{prefix}{int(time_fn() * 1000)}.bin"
        target.write_bytes(payload)
        for stale in sorted(debug_dir.glob(f"{prefix}*.bin"))[:-5]:
            stale.unlink(missing_ok=True)
    except OSError:
        pass


class PacketTap:
    """Bounded in-memory Play-phase packet metadata tap (never stores payload bytes or secrets)."""

    def __init__(self, maxlen: int = 256) -> None:
        if maxlen < 1:
            raise ValueError("PacketTap maxlen must be positive")
        self._entries: deque[dict[str, Any]] = deque(maxlen=int(maxlen))
        self._seq: int = 0
        self.total_rx: int = 0
        self.total_tx: int = 0
        self.skipped_rx: int = 0
        self.bytes_rx: int = 0
        self.bytes_tx: int = 0
        self.bytes_skipped: int = 0
        self.channel_counts: dict[str, int] = {}

    def _bump_channel(self, channel: str) -> None:
        if not channel:
            return
        if channel in self.channel_counts or len(self.channel_counts) < _MAX_CHANNEL_STATS:
            self.channel_counts[channel] = self.channel_counts.get(channel, 0) + 1

    def record_rx(
        self,
        packet_id: int,
        size: int,
        *,
        skipped: bool = False,
        channel: str | None = None,
        discriminator: int | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        pkt_size = max(0, int(size))
        is_skipped = bool(skipped)
        self.total_rx += 1
        self.bytes_rx += pkt_size
        if is_skipped:
            self.skipped_rx += 1
            self.bytes_skipped += pkt_size
        if channel:
            self._bump_channel(channel)
        entry: dict[str, Any] = {
            "seq": self._seq,
            "ts": time.time(),
            "dir": "s2c",
            "packet_id": int(packet_id),
            "packet_hex": _format_packet_hex(int(packet_id)),
            "size": pkt_size,
            "skipped": is_skipped,
            "channel": channel,
            "discriminator": discriminator,
        }
        self._entries.append(entry)
        return entry

    def annotate_channel(
        self,
        entry: dict[str, Any] | None,
        channel: str,
        discriminator: int | None,
    ) -> None:
        if entry is None:
            return
        if entry.get("channel") is None and channel:
            self._bump_channel(channel)
        entry["channel"] = channel
        entry["discriminator"] = discriminator

    def record_tx(
        self,
        packet_id: int,
        size: int,
        *,
        channel: str | None = None,
        discriminator: int | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        pkt_size = max(0, int(size))
        self.total_tx += 1
        self.bytes_tx += pkt_size
        if channel:
            self._bump_channel(channel)
        entry: dict[str, Any] = {
            "seq": self._seq,
            "ts": time.time(),
            "dir": "c2s",
            "packet_id": int(packet_id),
            "packet_hex": _format_packet_hex(int(packet_id)),
            "size": pkt_size,
            "skipped": False,
            "channel": channel,
            "discriminator": discriminator,
        }
        self._entries.append(entry)
        return entry

    def record_c2s_payload(self, packet_id: int, body_len: int, payload: bytes) -> dict[str, Any]:
        channel: str | None = None
        discriminator: int | None = None
        if packet_id == PLAY_C2S_CUSTOM_PAYLOAD:
            with suppress(ValueError, struct.error, IndexError):
                ch, data = decode_c17_custom_payload(payload)
                channel = ch
                discriminator = data[0] if data else None
        return self.record_tx(packet_id, body_len, channel=channel, discriminator=discriminator)

    def stats(self) -> dict[str, Any]:
        return {
            "total_rx": self.total_rx,
            "total_tx": self.total_tx,
            "skipped_rx": self.skipped_rx,
            "bytes_rx": self.bytes_rx,
            "bytes_tx": self.bytes_tx,
            "bytes_skipped": self.bytes_skipped,
            "channel_counts": dict(self.channel_counts),
            "buffered": len(self._entries),
            "capacity": self._entries.maxlen or 256,
        }

    def get_entries(
        self,
        *,
        limit: int = 100,
        direction: str = "all",
        channel: str = "",
        include_skipped: bool = True,
    ) -> list[dict[str, Any]]:
        norm_dir = direction.strip().lower() or "all"
        if norm_dir not in ("all", "s2c", "c2s"):
            raise ValueError("dir must be 'all', 's2c', or 'c2s'")
        if limit < 1:
            return []
        chan_filter = channel.strip()
        matched: list[dict[str, Any]] = []
        for item in self._entries:
            if norm_dir != "all" and item["dir"] != norm_dir:
                continue
            if not include_skipped and item["skipped"]:
                continue
            if chan_filter and item["channel"] != chan_filter:
                continue
            matched.append(dict(item))
        return matched[-limit:]

    def snapshot(
        self,
        *,
        limit: int = 100,
        direction: str = "all",
        channel: str = "",
        include_skipped: bool = True,
    ) -> dict[str, Any]:
        return {
            "stats": self.stats(),
            "entries": self.get_entries(
                limit=limit,
                direction=direction,
                channel=channel,
                include_skipped=include_skipped,
            ),
        }

    def clear(self) -> None:
        self._entries.clear()
        self._seq = 0
        self.total_rx = 0
        self.total_tx = 0
        self.skipped_rx = 0
        self.bytes_rx = 0
        self.bytes_tx = 0
        self.bytes_skipped = 0
        self.channel_counts.clear()


__all__ = [
    "PacketTap",
    "_MAX_CHANNEL_STATS",
    "_format_packet_hex",
    "record_malformed_packet",
]
