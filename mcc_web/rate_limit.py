"""Pure-stdlib dual-layer TokenBucket rate limiter for HTTP API and Minecraft write actions."""

from __future__ import annotations

from dataclasses import dataclass
import os
from time import monotonic
from typing import Callable


@dataclass
class TokenBucket:
    """Monotonic token bucket with continuous refill."""

    rate: float
    burst: float
    tokens: float
    updated_at: float

    @classmethod
    def create(cls, rate: float, burst: float, now: float) -> "TokenBucket":
        return cls(rate=float(rate), burst=float(burst), tokens=float(burst), updated_at=float(now))

    def consume(self, cost: float = 1.0, *, now: float) -> tuple[bool, float]:
        elapsed = max(0.0, now - self.updated_at)
        self.updated_at = now
        self.tokens = min(self.burst, self.tokens + elapsed * self.rate)
        if self.tokens >= cost:
            self.tokens -= cost
            return True, 0.0
        deficit = cost - self.tokens
        retry_after = deficit / self.rate if self.rate > 0 else 1.0
        return False, max(0.1, retry_after)


class _KeyedBuckets:
    def __init__(
        self,
        *,
        rate: float,
        burst: float,
        max_keys: int = 4096,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.rate = float(rate)
        self.burst = float(burst)
        self.max_keys = int(max_keys)
        self._clock = clock
        self._buckets: dict[str, TokenBucket] = {}

    def check(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        now = self._clock()
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self.max_keys:
                self._evict(now)
            bucket = TokenBucket.create(self.rate, self.burst, now)
            self._buckets[key] = bucket
        return bucket.consume(cost, now=now)

    def _evict(self, now: float) -> None:
        # Remove idle fully-refilled buckets first, then oldest entries.
        idle_cutoff = (self.burst / self.rate) if self.rate > 0 else 60.0
        stale = [k for k, b in self._buckets.items() if (now - b.updated_at) >= idle_cutoff]
        for k in stale:
            self._buckets.pop(k, None)
        if len(self._buckets) >= self.max_keys:
            drop_n = max(1, self.max_keys // 4)
            oldest = sorted(self._buckets.items(), key=lambda item: item[1].updated_at)[:drop_n]
            for k, _ in oldest:
                self._buckets.pop(k, None)


class DualRateLimiter:
    """Two-tier limiter: per-IP API/SLP buckets + per-(token, instance) MC write bucket."""

    def __init__(
        self,
        *,
        api_rate: float = 60.0,
        api_burst: float = 120.0,
        ping_rate: float = 2.0,
        ping_burst: float = 4.0,
        mc_write_rate: float = 8.0,
        mc_write_burst: float = 16.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.ip_api = _KeyedBuckets(rate=api_rate, burst=api_burst, clock=clock)
        self.ip_ping = _KeyedBuckets(rate=ping_rate, burst=ping_burst, clock=clock)
        self.mc_write = _KeyedBuckets(rate=mc_write_rate, burst=mc_write_burst, clock=clock)

    @staticmethod
    def is_disabled() -> bool:
        return os.environ.get("MCC_DISABLE_RATE_LIMIT", "").strip().lower() in {"1", "true", "yes"}

    def check_ip_api(self, ip: str) -> tuple[bool, float]:
        if self.is_disabled():
            return True, 0.0
        return self.ip_api.check(ip)

    def check_ip_ping(self, ip: str) -> tuple[bool, float]:
        if self.is_disabled():
            return True, 0.0
        return self.ip_ping.check(ip)

    def check_mc_write(self, token_hash: str, instance_id: str) -> tuple[bool, float]:
        if self.is_disabled():
            return True, 0.0
        return self.mc_write.check(f"{token_hash}:{instance_id}")
