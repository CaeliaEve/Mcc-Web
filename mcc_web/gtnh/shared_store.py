"""Static GTNH data shared by interactive clients on the same server."""

from dataclasses import dataclass, field
from typing import Any

from .nbt import reclaim_memory


def make_server_key(host: str, port: int) -> tuple[str, int]:
    return host.strip().casefold(), int(port)


@dataclass(slots=True)
class SharedServerData:
    server_key: tuple[str, int]
    item_registry: dict[int, str] = field(default_factory=dict)
    chapters: dict[str, Any] = field(default_factory=dict)
    chapter_order: list[str] = field(default_factory=list)
    quest_configs: dict[str, Any] = field(default_factory=dict)
    trade_groups: dict[str, dict] = field(default_factory=dict)
    trade_db_version: int | None = None
    su_leaderboards_list: list[dict[str, str]] = field(default_factory=list)
    su_leaderboards_list_at: float = 0.0
    su_leaderboards_cache: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)
    _owners: set[object] = field(default_factory=set, repr=False)

    def clear(self) -> None:
        self.item_registry.clear()
        self.chapters.clear()
        self.chapter_order.clear()
        self.quest_configs.clear()
        self.trade_groups.clear()
        self.trade_db_version = None
        self.su_leaderboards_list.clear()
        self.su_leaderboards_list_at = 0.0
        self.su_leaderboards_cache.clear()
        self._owners.clear()


@dataclass(slots=True)
class SharedSuCache:
    """Lightweight per-server ServerUtilities leaderboard cache (works across AFK & GTNH modes)."""

    leaderboards_list: list[dict[str, str]] = field(default_factory=list)
    leaderboards_list_at: float = 0.0
    leaderboards_cache: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)

    def clear(self) -> None:
        self.leaderboards_list.clear()
        self.leaderboards_list_at = 0.0
        self.leaderboards_cache.clear()


class SharedServerStore:
    def __init__(self) -> None:
        self._buckets: dict[tuple[str, int], SharedServerData] = {}
        self._su_caches: dict[tuple[str, int], SharedSuCache] = {}

    def get_su_cache(self, host: str, port: int) -> SharedSuCache:
        key = make_server_key(host, port)
        cache = self._su_caches.get(key)
        if cache is None:
            cache = self._su_caches[key] = SharedSuCache()
        return cache

    def acquire(self, host: str, port: int, owner: object) -> SharedServerData:
        key = make_server_key(host, port)
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = SharedServerData(key)
        bucket._owners.add(owner)
        return bucket

    def release(self, host: str, port: int, owner: object) -> bool:
        key = make_server_key(host, port)
        bucket = self._buckets.get(key)
        if bucket is None or owner not in bucket._owners:
            return False
        bucket._owners.remove(owner)
        if bucket._owners:
            return False
        del self._buckets[key]
        bucket.clear()
        reclaim_memory()
        return True

    def active_owner_count(self, host: str, port: int) -> int:
        bucket = self._buckets.get(make_server_key(host, port))
        return len(bucket._owners) if bucket is not None else 0

    def stats(self) -> dict:
        return {
            "servers": len(self._buckets),
            "buckets": {
                f"{host}:{port}": {
                    "owners": len(bucket._owners),
                    "items": len(bucket.item_registry),
                    "quests": len(bucket.quest_configs),
                    "chapters": len(bucket.chapters),
                    "trade_groups": len(bucket.trade_groups),
                }
                for (host, port), bucket in self._buckets.items()
            },
        }

    def clear(self) -> None:
        for bucket in self._buckets.values():
            bucket.clear()
        self._buckets.clear()
        for cache in self._su_caches.values():
            cache.clear()
        self._su_caches.clear()
        reclaim_memory()
