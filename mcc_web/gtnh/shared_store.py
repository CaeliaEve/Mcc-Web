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
    _owners: set[object] = field(default_factory=set, repr=False)

    def clear(self) -> None:
        self.item_registry.clear()
        self.chapters.clear()
        self.chapter_order.clear()
        self.quest_configs.clear()
        self.trade_groups.clear()
        self.trade_db_version = None
        self._owners.clear()


class SharedServerStore:
    def __init__(self) -> None:
        self._buckets: dict[tuple[str, int], SharedServerData] = {}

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
        reclaim_memory()
