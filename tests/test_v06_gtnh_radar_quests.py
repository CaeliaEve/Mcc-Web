"""Wave 3A tests: BQ repeat quest cooldowns, death coordinate history + waypoints, and nearby player radar."""

from __future__ import annotations

import asyncio
import math
import socket
import struct
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import AioHTTPTestCase
import pytest

from mcc_web import notifications
from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import (
    HANDLED_PLAY_PACKET_IDS,
    GtnhClient,
    WaypointStore,
)
from mcc_web.gtnh.nbt import (
    NbtByte,
    NbtCompound,
    NbtInt,
    NbtList,
    NbtLong,
    NbtString,
    TAG_Compound,
    write_uuid_pair,
)
from mcc_web.gtnh.protocol import (
    PLAY_S2C_DESTROY_ENTITIES,
    PLAY_S2C_DISCONNECT,
    PLAY_S2C_ENTITY_TELEPORT,
    PLAY_S2C_JOIN_GAME,
    PLAY_S2C_PLAYER_POS_LOOK,
    PLAY_S2C_RESPAWN,
    PLAY_S2C_SPAWN_PLAYER,
    PLAY_S2C_UPDATE_HEALTH,
    BufferWriter,
    PacketStream,
    encode_packet,
    parse_destroy_entities,
    parse_entity_teleport,
    parse_spawn_player,
)
from mcc_web.gtnh.quests import QuestManager
from mcc_web.instances import MultiInstanceManager
from mcc_web.notifications import (
    DEFAULT_EVENTS,
    EVENT_TYPES,
    VALID_EVENT_TYPES,
    NotificationManager,
)
from mcc_web.server import create_app


# ---------------------------------------------------------------------------
# Packet builders & fake HTTP helpers
# ---------------------------------------------------------------------------


def _quest_entry(quest_id: uuid.UUID, **fields: Any) -> NbtCompound:
    entry = NbtCompound(fields)
    write_uuid_pair(entry, "questID", quest_id)
    return entry


def _item_rewards(reg: str = "minecraft:diamond", count: int = 1) -> NbtList:
    return NbtList(
        TAG_Compound,
        [
            NbtCompound(
                index=NbtInt(0),
                rewardID=NbtString("bq_standard:item"),
                rewards=NbtList(
                    TAG_Compound,
                    [NbtCompound(id=NbtString(reg), Count=NbtInt(count), Damage=NbtInt(0))],
                ),
            )
        ],
    )


def _build_join_game(entity_id: int = 10, dimension: int = 0) -> bytes:
    w = BufferWriter()
    w.write_int(entity_id)
    w.write_ubyte(0)
    w.write_byte(dimension if -128 <= dimension <= 127 else 0)
    w.write_ubyte(2)
    w.write_ubyte(60)
    w.write_string("default")
    w.write_int(dimension)
    return w.getvalue()


def _build_respawn(dimension: int = 0) -> bytes:
    w = BufferWriter()
    w.write_int(dimension)
    w.write_ubyte(2)
    w.write_ubyte(0)
    w.write_string("default")
    return w.getvalue()


def _build_pos_look(
    x: float,
    eye_y: float,
    z: float,
    yaw: float = 0.0,
    pitch: float = 0.0,
    on_ground: bool = True,
) -> bytes:
    return struct.pack(">dddff?", x, eye_y, z, yaw, pitch, on_ground)


def _build_update_health(health: float, food: int = 20, saturation: float = 5.0) -> bytes:
    return struct.pack(">fhf", health, food, saturation)


def _build_spawn_player(
    entity_id: int,
    player_uuid: str,
    name: str,
    x: float,
    y: float,
    z: float,
    *,
    props: list[tuple[str, str, str]] | None = None,
    yaw: int = 0,
    pitch: int = 0,
    current_item: int = 0,
    trailing_metadata: bytes = b"\x7f",
) -> bytes:
    w = BufferWriter()
    w.write_varint(entity_id)
    w.write_string(player_uuid, 36)
    w.write_string(name, 16)
    prop_list = props or []
    w.write_varint(len(prop_list))
    for p_name, p_val, p_sig in prop_list:
        w.write_string(p_name)
        w.write_string(p_val)
        w.write_string(p_sig)
    w.write_int(math.floor(x * 32.0))
    w.write_int(math.floor(y * 32.0))
    w.write_int(math.floor(z * 32.0))
    w.write_byte(yaw)
    w.write_byte(pitch)
    w.write_short(current_item)
    w.write_bytes(trailing_metadata)
    return w.getvalue()


def _build_destroy_entities(entity_ids: list[int]) -> bytes:
    w = BufferWriter()
    w.write_ubyte(len(entity_ids))
    for eid in entity_ids:
        w.write_int(eid)
    return w.getvalue()


def _build_entity_teleport(
    entity_id: int,
    x: float,
    y: float,
    z: float,
    yaw: int = 0,
    pitch: int = 0,
) -> bytes:
    w = BufferWriter()
    w.write_int(entity_id)
    w.write_int(math.floor(x * 32.0))
    w.write_int(math.floor(y * 32.0))
    w.write_int(math.floor(z * 32.0))
    w.write_byte(yaw)
    w.write_byte(pitch)
    return w.getvalue()


class _DummyWriter:
    def __init__(self) -> None:
        self.buffer = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return default


class _FakeHttpResponse:
    def __init__(self, status: int = 200, body: Any = None) -> None:
        self.status = status
        self._body = body if body is not None else {"ok": True}

    async def __aenter__(self) -> _FakeHttpResponse:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def json(self, content_type: Any = None) -> Any:
        return self._body


class _FakeHttpSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    def post(self, url: str, **kwargs: Any) -> _FakeHttpResponse:
        self.calls.append((url, kwargs))
        return _FakeHttpResponse(200)

    async def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# Module 1: BetterQuesting Repeatable Quest Cooldowns
# ---------------------------------------------------------------------------


def test_quest_manager_repeatable_cooldown_info_snapshot_and_summary() -> None:
    player_uuid = uuid.UUID("11111111-2222-3333-4444-555555555555")
    client = GtnhClient(server_host="127.0.0.1")
    client.player_uuid = str(player_uuid)
    quests = QuestManager(client)

    q_once = uuid.UUID(int=1)          # repeat_time = -1 (non-repeatable)
    q_instant = uuid.UUID(int=2)       # repeat_time = 0 (instant repeatable, claimed)
    q_unclaimed = uuid.UUID(int=3)     # repeat_time = 1200 (60s), completed & unclaimed
    q_cooling_a = uuid.UUID(int=4)     # repeat_time = 1200 (60s), claimed at t=1_700_000_000_000
    q_cooling_b = uuid.UUID(int=5)     # repeat_time = 72000 (3600s), claimed at t=1_700_000_000_000
    q_expired = uuid.UUID(int=6)       # repeat_time = 200 (10s), claimed long ago

    base_ms = 1_700_000_000_000
    now_ms = base_ms + 19_100  # 19.1s after base_ms -> q_cooling_a has 40.9s -> ceil = 41s left!

    def make_quest(
        qid: uuid.UUID,
        name: str,
        repeat_time: int,
        *,
        claimed: bool,
        ts: int,
        task_done: bool = False,
    ) -> NbtCompound:
        task_users = NbtList(4 + 4, [])  # unused placeholder replaced below
        del task_users
        tasks_progress = (
            [NbtCompound(index=NbtInt(0), completeUsers=NbtList(8, [NbtString(str(player_uuid))]))]
            if task_done
            else []
        )
        return _quest_entry(
            qid,
            config=NbtCompound(
                properties=NbtCompound(
                    betterquesting=NbtCompound(
                        name=NbtString(name),
                        repeattime=NbtInt(repeat_time),
                    )
                ),
                tasks=NbtList(
                    TAG_Compound,
                    [NbtCompound(index=NbtInt(0), taskID=NbtString("bq_standard:retrieval"))],
                ),
                rewards=_item_rewards(),
            ),
            progress=NbtCompound(
                completed=NbtList(
                    TAG_Compound,
                    [
                        NbtCompound(
                            uuid=NbtString(str(player_uuid)),
                            claimed=NbtByte(int(claimed)),
                            timestamp=NbtLong(ts),
                        )
                    ],
                ),
                tasks=NbtList(TAG_Compound, tasks_progress),
            ),
        )

    quests._sync_quests(
        NbtCompound(
            data=NbtList(
                TAG_Compound,
                [
                    make_quest(q_once, "One-Shot Quest", -1, claimed=True, ts=base_ms),
                    make_quest(q_instant, "Instant Coin Trade", 0, claimed=True, ts=base_ms),
                    make_quest(q_unclaimed, "Ready Repeat Quest", 1200, claimed=False, ts=base_ms, task_done=True),
                    make_quest(q_cooling_a, "Hourly Supply", 1200, claimed=True, ts=base_ms),
                    make_quest(q_cooling_b, "Daily Lootbag", 72000, claimed=True, ts=base_ms),
                    make_quest(q_expired, "Expired Cooldown", 200, claimed=True, ts=base_ms - 50_000),
                ],
            ),
            merge=NbtByte(0),
            resetCompletion=NbtByte(0),
        )
    )
    quests.synced = True

    # 1. Non-repeatable returns None for interval / cooldown / next_claim_at
    info_once = quests.repeat_cooldown_info(quests.quests[str(q_once)], now_ms=now_ms)
    assert info_once == {
        "repeatable": False,
        "repeat_time_ticks": -1,
        "repeat_interval_seconds": None,
        "repeat_cooldown_seconds": None,
        "next_claim_at": None,
    }

    # 2. Instant repeatable (repeat_time = 0) -> cooldown = 0, next_claim_at = None
    info_instant = quests.repeat_cooldown_info(quests.quests[str(q_instant)], now_ms=now_ms)
    assert info_instant == {
        "repeatable": True,
        "repeat_time_ticks": 0,
        "repeat_interval_seconds": 0,
        "repeat_cooldown_seconds": 0,
        "next_claim_at": None,
    }

    # 3. Repeatable & unclaimed -> cooldown = 0, can_claim = True
    info_unclaimed = quests.repeat_cooldown_info(quests.quests[str(q_unclaimed)], now_ms=now_ms)
    assert info_unclaimed == {
        "repeatable": True,
        "repeat_time_ticks": 1200,
        "repeat_interval_seconds": 60,
        "repeat_cooldown_seconds": 0,
        "next_claim_at": None,
    }
    assert quests.can_claim(quests.quests[str(q_unclaimed)]) is True

    # 4. Repeatable & cooling down -> math.ceil((1_700_000_060_000 - 1_700_000_019_100) / 1000) = 41s
    info_cooling_a = quests.repeat_cooldown_info(quests.quests[str(q_cooling_a)], now_ms=now_ms)
    assert info_cooling_a == {
        "repeatable": True,
        "repeat_time_ticks": 1200,
        "repeat_interval_seconds": 60,
        "repeat_cooldown_seconds": 41,
        "next_claim_at": 1_700_000_060,
    }
    info_cooling_b = quests.repeat_cooldown_info(quests.quests[str(q_cooling_b)], now_ms=now_ms)
    assert info_cooling_b == {
        "repeatable": True,
        "repeat_time_ticks": 72000,
        "repeat_interval_seconds": 3600,
        "repeat_cooldown_seconds": 3581,
        "next_claim_at": 1_700_003_600,
    }

    # 5. Repeatable & cooldown expired -> clamped to 0, next_claim_at = None
    info_expired = quests.repeat_cooldown_info(quests.quests[str(q_expired)], now_ms=now_ms)
    assert info_expired == {
        "repeatable": True,
        "repeat_time_ticks": 200,
        "repeat_interval_seconds": 10,
        "repeat_cooldown_seconds": 0,
        "next_claim_at": None,
    }

    # 6. Summary & snapshot expose repeatable_cooldown_count, next_repeat_ready_in, and 5 per-quest fields
    summary = quests.summary(now_ms=now_ms)
    assert summary["repeatable_cooldown_count"] == 2
    assert summary["next_repeat_ready_in"] == 41
    assert summary["claimable_count"] == 1

    snap = quests.snapshot(now_ms=now_ms)
    assert snap["repeatable_cooldown_count"] == 2
    assert snap["next_repeat_ready_in"] == 41
    by_id = {q["id"]: q for q in snap["quests"]}
    for field in (
        "repeatable",
        "repeat_time_ticks",
        "repeat_interval_seconds",
        "repeat_cooldown_seconds",
        "next_claim_at",
    ):
        assert by_id[str(q_cooling_a)][field] == info_cooling_a[field]
        assert by_id[str(q_once)][field] == info_once[field]

    # Once all cooldowns expire, repeatable_cooldown_count == 0 and next_repeat_ready_in is None
    later_summary = quests.summary(now_ms=base_ms + 4_000_000)
    assert later_summary["repeatable_cooldown_count"] == 0
    assert later_summary["next_repeat_ready_in"] is None


# ---------------------------------------------------------------------------
# Module 2: Death Coordinate History + WaypointStore Persistence + Notifications
# ---------------------------------------------------------------------------


def test_death_history_cap_reverse_order_and_waypoint_persistence(tmp_path: Path) -> None:
    async def _run() -> None:
        bot = GtnhClient(
            server_host="127.0.0.1",
            login="SurvivalBot",
            cwd=str(tmp_path),
            afk_config={"low_health_guard": {"enabled": True, "auto_respawn": True}},
            player_tick_interval=0,
            handshake_timeout=0,
        )
        events: list[dict[str, Any]] = []
        bot.subscribe(events.append)

        reader = asyncio.StreamReader()
        writer = _DummyWriter()

        # Join game in Nether (dim -1), sync eye position (100.8, 65.62, -200.2) -> feet (100, 64, -201)
        reader.feed_data(encode_packet(PLAY_S2C_JOIN_GAME, _build_join_game(entity_id=42, dimension=-1)))
        reader.feed_data(encode_packet(PLAY_S2C_PLAYER_POS_LOOK, _build_pos_look(100.8, 65.62, -200.2)))
        reader.feed_data(encode_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(20.0, 20, 5.0)))
        # First death -> triggers death history + waypoint + auto_respawn
        reader.feed_data(encode_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(0.0, 10, 0.0)))
        # Duplicate 0.0 health packet while already dead -> must NOT duplicate death record!
        reader.feed_data(encode_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(0.0, 10, 0.0)))

        # Simulate 24 more respawn + death cycles (total 25 deaths -> bounded to 20 in _death_history)
        for idx in range(1, 25):
            reader.feed_data(encode_packet(PLAY_S2C_RESPAWN, _build_respawn(dimension=idx % 2)))
            reader.feed_data(
                encode_packet(PLAY_S2C_PLAYER_POS_LOOK, _build_pos_look(float(idx * 10), 71.62, float(-idx * 5)))
            )
            reader.feed_data(encode_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(20.0, 20, 5.0)))
            reader.feed_data(encode_packet(PLAY_S2C_UPDATE_HEALTH, _build_update_health(0.0, 8, 0.0)))

        reader.feed_data(encode_packet(PLAY_S2C_DISCONNECT, b'\x07"done!"'))
        reader.feed_eof()

        stream = bot._stream = PacketStream(reader, writer)  # type: ignore[arg-type]
        bot._in_play = True
        await bot._play_loop(stream)

        died_events = [ev["data"] for ev in events if ev.get("type") == "player_died"]
        assert len(died_events) == 25
        assert died_events[0]["dim"] == -1
        assert (died_events[0]["x"], died_events[0]["y"], died_events[0]["z"]) == (100, 64, -201)
        assert died_events[0]["health"] == 0.0
        assert died_events[0]["auto_respawn"] is True

        # Bounded deque maxlen=20 & reverse order (most recent first)
        assert len(bot._death_history) == 20
        snap = bot.telemetry_snapshot()
        assert snap["death_count"] == 20
        assert len(snap["death_history"]) == 20
        assert snap["last_death"] == snap["death_history"][0]
        # Most recent death was idx=24 -> x=240, feet_y=70, z=-120, dim=0
        assert (snap["last_death"]["dim"], snap["last_death"]["x"], snap["last_death"]["y"], snap["last_death"]["z"]) == (
            0,
            240,
            70,
            -120,
        )
        # Oldest retained in 20-cap is idx=5 -> x=50, feet_y=70, z=-25, dim=1
        assert snap["death_history"][-1]["x"] == 50
        assert bot.get_status()["telemetry"]["death_count"] == 20
        assert bot.get_status()["telemetry"]["last_death"] == snap["last_death"]

        # Persistent waypoints.json contains all 25 category="death" waypoints on disk
        reloaded_store = WaypointStore(tmp_path / "waypoints.json")
        death_wps = reloaded_store.list_waypoints(category="death")
        assert len(death_wps) == 25
        assert death_wps[0]["label"] == "Death (100, 64, -201)"
        assert (death_wps[0]["dim"], death_wps[0]["x"], death_wps[0]["y"], death_wps[0]["z"]) == (-1, 100, 64, -201)
        assert death_wps[-1]["label"] == "Death (240, 70, -120)"

        # Waypoint disk failure must never crash _handle_update_health
        bot._is_dead = False
        bot.afk._death_alerted = False
        bot._pos_synced = True
        bot.position = (1.0, 65.62, 2.0)
        bot._raw_eye_y = 65.62
        with patch.object(bot.waypoints, "add_waypoint", side_effect=OSError("Disk full")):
            await bot._handle_update_health(0.0, 0, 0.0)
        assert bot.telemetry_snapshot()["last_death"]["x"] == 1

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Module 3: 0x0C / 0x13 / 0x18 Codecs + Nearby Player Radar + 60s Debounce
# ---------------------------------------------------------------------------


def test_spawn_player_destroy_and_teleport_wire_codecs_and_errors() -> None:
    # 0x0C Spawn Player with multiple Mojang skin properties & trailing DataWatcher metadata
    raw_spawn = _build_spawn_player(
        entity_id=777,
        player_uuid="550e8400-e29b-41d4-a716-446655440000",
        name="GregoriusT",
        x=128.5,
        y=64.0,
        z=-512.25,
        props=[
            ("textures", "eyJ0aW1lc3RhbXAiOjF9", "sig_base64"),
            ("cape", "gtnh_cape", ""),
        ],
        yaw=-32,
        pitch=16,
        current_item=276,
        trailing_metadata=b"\x00\x00\x06\x02\x41\xa0\x00\x00\x7f",
    )
    parsed = parse_spawn_player(raw_spawn)
    assert parsed == {
        "entity_id": 777,
        "uuid": "550e8400-e29b-41d4-a716-446655440000",
        "name": "GregoriusT",
        "x": 128.5,
        "y": 64.0,
        "z": -512.25,
        "current_item": 276,
    }

    # Reject excessive property count > 64 or negative property count
    bad_props = BufferWriter()
    bad_props.write_varint(1)
    bad_props.write_string("550e8400-e29b-41d4-a716-446655440000", 36)
    bad_props.write_string("BadProp", 16)
    bad_props.write_varint(65)
    with pytest.raises(ValueError, match="property count"):
        parse_spawn_player(bad_props.getvalue())

    # Truncated 0x0C raises ValueError
    with pytest.raises(ValueError):
        parse_spawn_player(raw_spawn[:12])

    # 0x13 Destroy Entities (including UByte count > 127)
    ids_200 = list(range(1000, 1200))
    assert parse_destroy_entities(_build_destroy_entities(ids_200)) == ids_200
    with pytest.raises(ValueError):
        parse_destroy_entities(b"\x03\x00\x00\x00\x01")

    # 0x18 Entity Teleport
    tp = parse_entity_teleport(_build_entity_teleport(777, -32.125, 80.5, 16.0, yaw=64, pitch=-12))
    assert tp == {
        "entity_id": 777,
        "x": -32.125,
        "y": 80.5,
        "z": 16.0,
        "yaw": 64,
        "pitch": -12,
    }
    with pytest.raises(ValueError):
        parse_entity_teleport(b"\x00\x00\x00\x01")

    # Whitelist discipline: 0x0C, 0x13, 0x18 are handled; high-frequency 0x15/0x17 MUST NOT be handled!
    assert PLAY_S2C_SPAWN_PLAYER in HANDLED_PLAY_PACKET_IDS
    assert PLAY_S2C_DESTROY_ENTITIES in HANDLED_PLAY_PACKET_IDS
    assert PLAY_S2C_ENTITY_TELEPORT in HANDLED_PLAY_PACKET_IDS
    assert 0x15 not in HANDLED_PLAY_PACKET_IDS
    assert 0x16 not in HANDLED_PLAY_PACKET_IDS
    assert 0x17 not in HANDLED_PLAY_PACKET_IDS


def test_nearby_player_radar_tracking_sorting_cooldown_and_dimension_reset() -> None:
    async def _run() -> None:
        clock = [1000.0]
        fake_time = SimpleNamespace(
            monotonic=lambda: clock[0],
            time=lambda: 1_700_000_000.0 + clock[0],
            perf_counter=lambda: clock[0],
        )
        bot = GtnhClient(
            server_host="127.0.0.1",
            login="RadarBot",
            player="RadarBot",
            player_tick_interval=0,
            handshake_timeout=0,
        )
        bot.player_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        events: list[dict[str, Any]] = []
        bot.subscribe(events.append)

        with patch("mcc_web.gtnh.client.time", fake_time):
            bot._on_play_join_game(_build_join_game(entity_id=100, dimension=0))
            dummy_stream = PacketStream(asyncio.StreamReader(), _DummyWriter())  # type: ignore[arg-type]
            # Local player at (0.0, feet 64.0 [eye 65.62], 0.0)
            await bot._on_play_player_pos_look(dummy_stream, _build_pos_look(0.0, 65.62, 0.0))

            # 1. Self packets (matching entity_id OR case-insensitive name) must be ignored
            bot._on_play_spawn_player(
                PLAY_S2C_SPAWN_PLAYER,
                _build_spawn_player(100, "00000000-0000-0000-0000-000000000001", "OtherName", 2.0, 64.0, 0.0),
            )
            bot._on_play_spawn_player(
                PLAY_S2C_SPAWN_PLAYER,
                _build_spawn_player(101, "00000000-0000-0000-0000-000000000002", "radarbot", 2.0, 64.0, 0.0),
            )
            assert bot.telemetry_snapshot()["nearby_player_count"] == 0
            assert [e for e in events if e.get("type") == "nearby_player"] == []

            # 2. Spawn FarPlayer at (30, 64, 40) -> distance 50.0, then NearPlayer at (3, 64, 4) -> distance 5.0
            bot._on_play_spawn_player(
                PLAY_S2C_SPAWN_PLAYER,
                _build_spawn_player(
                    201,
                    "11111111-1111-1111-1111-111111111111",
                    "FarPlayer",
                    30.0,
                    64.0,
                    40.0,
                    props=[("textures", "abc", "sig")],
                ),
            )
            clock[0] = 1002.0
            bot._on_play_spawn_player(
                PLAY_S2C_SPAWN_PLAYER,
                _build_spawn_player(202, "22222222-2222-2222-2222-222222222222", "NearPlayer", 3.0, 64.0, 4.0),
            )

            snap = bot.telemetry_snapshot()
            assert snap["nearby_player_count"] == 2
            assert bot.get_status()["telemetry"]["nearby_player_count"] == 2
            assert [p["name"] for p in snap["nearby_players"]] == ["NearPlayer", "FarPlayer"]
            assert [p["distance"] for p in snap["nearby_players"]] == [5.0, 50.0]

            radar_events = [e["data"] for e in events if e.get("type") == "nearby_player"]
            assert len(radar_events) == 2
            assert radar_events[0] == {
                "player": "FarPlayer",
                "uuid": "11111111-1111-1111-1111-111111111111",
                "dim": 0,
                "x": 30,
                "y": 64,
                "z": 40,
                "distance": 50.0,
            }

            # 3. 0x18 Entity Teleport updates tracked player O(1) and ignores non-player mob entity 9999
            clock[0] = 1005.0
            tel_before = len([e for e in events if e.get("type") == "telemetry"])
            bot._on_play_entity_teleport(
                PLAY_S2C_ENTITY_TELEPORT,
                _build_entity_teleport(9999, 1.0, 64.0, 1.0),
            )
            assert len([e for e in events if e.get("type") == "telemetry"]) == tel_before

            # Teleport FarPlayer (201) to (0, 64, 2) -> distance 2.0 -> now closest!
            bot._on_play_entity_teleport(
                PLAY_S2C_ENTITY_TELEPORT,
                _build_entity_teleport(201, 0.0, 64.0, 2.0),
            )
            snap_after_tp = bot.telemetry_snapshot()
            assert [p["name"] for p in snap_after_tp["nearby_players"]] == ["FarPlayer", "NearPlayer"]
            assert [p["distance"] for p in snap_after_tp["nearby_players"]] == [2.0, 5.0]

            # 4. 0x13 Destroy Entities removes FarPlayer (201); re-entering within 60s cooldown does NOT re-alert!
            clock[0] = 1020.0
            bot._on_play_destroy_entities(PLAY_S2C_DESTROY_ENTITIES, _build_destroy_entities([201, 8888]))
            assert [p["name"] for p in bot.telemetry_snapshot()["nearby_players"]] == ["NearPlayer"]

            clock[0] = 1040.0  # Only 40s since FarPlayer's first alert at 1000.0 (< 60s)
            bot._on_play_spawn_player(
                PLAY_S2C_SPAWN_PLAYER,
                _build_spawn_player(203, "11111111-1111-1111-1111-111111111111", "FarPlayer", 6.0, 64.0, 8.0),
            )
            assert bot.telemetry_snapshot()["nearby_player_count"] == 2
            assert len([e for e in events if e.get("type") == "nearby_player"]) == 2  # Debounced!

            # Leave and re-enter after 60s cooldown expires -> emits new nearby_player alert!
            bot._on_play_destroy_entities(PLAY_S2C_DESTROY_ENTITIES, _build_destroy_entities([203]))
            clock[0] = 1061.0  # 61s >= 60s
            bot._on_play_spawn_player(
                PLAY_S2C_SPAWN_PLAYER,
                _build_spawn_player(204, "11111111-1111-1111-1111-111111111111", "FarPlayer", 6.0, 64.0, 8.0),
            )
            radar_events = [e["data"] for e in events if e.get("type") == "nearby_player"]
            assert len(radar_events) == 3
            assert radar_events[-1]["distance"] == 10.0

            # 5. Dimension change (RESPAWN) clears nearby players; disconnect also clears
            await bot._on_play_respawn(_build_respawn(dimension=7))
            assert bot.telemetry_snapshot()["nearby_player_count"] == 0
            assert bot.telemetry_snapshot()["nearby_players"] == []

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Notifications (Discord / Telegram / Webhook, EN + zh-CN) & Server WS Routing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_notifications_player_died_coords_and_nearby_player_all_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    assert "nearby_player" in VALID_EVENT_TYPES
    assert EVENT_TYPES == VALID_EVENT_TYPES
    # nearby_player defaults to unchecked (False) in DEFAULT_EVENTS so upgrading users aren't spammed
    assert "nearby_player" not in DEFAULT_EVENTS

    http = _FakeHttpSession()
    mgr = NotificationManager(tmp_path / "notifications.json", http_session_factory=lambda: http)

    mgr.create_channel(
        {
            "name": f"Discord-{lang}",
            "type": "discord",
            "webhook_url": "https://discord.com/api/webhooks/123456789/ValidDiscordToken_XYZ",
            "lang": lang,
            "events": ["player_died", "nearby_player"],
            "cooldown_seconds": 30,
        }
    )
    mgr.create_channel(
        {
            "name": f"Telegram-{lang}",
            "type": "telegram",
            "bot_token": "123456789:AABBCCDDEEFFGGHHIIJJKKLLMMNNOOPP",
            "chat_id": "-100987654",
            "lang": lang,
            "events": ["player_died", "nearby_player"],
            "cooldown_seconds": 30,
        }
    )
    mgr.create_channel(
        {
            "name": f"Webhook-{lang}",
            "type": "webhook",
            "webhook_url": "https://hooks.example.com/mcc-alerts",
            "lang": lang,
            "events": ["player_died", "nearby_player"],
            "cooldown_seconds": 30,
        }
    )

    now = [500.0]
    monkeypatch.setattr(notifications, "time", SimpleNamespace(monotonic=lambda: now[0]))

    async def _run() -> None:
        monkeypatch.setattr(
            asyncio.get_running_loop(),
            "getaddrinfo",
            AsyncMock(
                return_value=[
                    (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))
                ]
            ),
        )
        await mgr.start()
        try:
            mgr.handle_instance_event(
                "main",
                "GTNH-Main",
                "player_died",
                {"health": 0.0, "dim": -1, "x": 128, "y": 64, "z": -512, "auto_respawn": False},
            )
            mgr.handle_instance_event(
                "main",
                "GTNH-Main",
                "nearby_player",
                {
                    "player": "IntruderA",
                    "uuid": "11111111-2222-3333-4444-555555555555",
                    "dim": 0,
                    "x": 42,
                    "y": 70,
                    "z": -99,
                    "distance": 12.5,
                },
            )
            # Distinct player IntruderB 2s later MUST still alert even with channel cooldown_seconds=30!
            now[0] = 502.0
            mgr.handle_instance_event(
                "main",
                "GTNH-Main",
                "nearby_player",
                {"player": "IntruderB", "dim": 0, "x": 10, "y": 70, "z": 10, "distance": 6.2},
            )
            # Duplicate IntruderA within 30s channel cooldown IS suppressed
            mgr.handle_instance_event(
                "main",
                "GTNH-Main",
                "nearby_player",
                {"player": "IntruderA", "dim": 0, "x": 41, "y": 70, "z": -98, "distance": 11.0},
            )
            await asyncio.wait_for(mgr._queue.join(), timeout=2.0)
        finally:
            await mgr.close()

    asyncio.run(_run())

    # 3 distinct events * 3 channels = 9 HTTP calls
    assert len(http.calls) == 9

    discord_embeds = [opts["json"]["embeds"][0] for url, opts in http.calls if "discord.com" in url]
    tg_texts = [opts["json"]["text"] for url, opts in http.calls if "api.telegram.org" in url]
    wh_payloads = [opts["json"] for url, opts in http.calls if "hooks.example.com" in url]

    # Check player_died coordinates embedded directly in notification message body across all 3 channels
    assert "(128, 64, -512)" in discord_embeds[0]["description"]
    assert "(128, 64, -512)" in tg_texts[0]
    assert "(128, 64, -512)" in wh_payloads[0]["message"]
    assert wh_payloads[0]["fields"]["x"] == 128
    assert wh_payloads[0]["fields"]["dim"] == -1

    # Check nearby_player formatting in EN and zh-CN
    assert "IntruderA" in discord_embeds[1]["description"]
    assert "12.5m" in discord_embeds[1]["description"]
    assert "(42, 70, -99)" in discord_embeds[1]["description"]
    assert "IntruderA" in tg_texts[1]
    assert "12.5m" in tg_texts[1]
    assert "(42, 70, -99)" in tg_texts[1]
    assert wh_payloads[1]["event"] == "nearby_player"
    assert wh_payloads[1]["fields"]["player"] == "IntruderA"
    assert wh_payloads[1]["fields"]["distance"] == 12.5
    assert wh_payloads[2]["fields"]["player"] == "IntruderB"
    if lang == "zh-CN":
        assert "发现周边玩家" in tg_texts[1]
        assert "死亡坐标" in tg_texts[0]
    else:
        assert "Nearby player detected" in tg_texts[1]
        assert "died in-game at" in tg_texts[0]


class TestWave3AServerRoutingAndTelemetry(AioHTTPTestCase):
    async def get_application(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base_dir = Path(temp.name)
        self.config_mgr = ConfigManager(str(self.base_dir / "web_config.json"))
        self.token = self.config_mgr.create_token()
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.http = _FakeHttpSession()
        self.notify_mgr = NotificationManager(
            self.base_dir / "notifications.json",
            http_session_factory=lambda: self.http,
        )
        self.bot = GtnhClient(
            server_host="127.0.0.1",
            server_port=25565,
            account_type="offline",
            login="Wave3Bot",
            cwd=str(self.base_dir),
            mode="gtnh_interactive",
            auto_restart=False,
            query_mod_list=False,
        )
        self.instance_mgr = MultiInstanceManager(
            base_dir=str(self.base_dir),
            default_proc_mgr=self.bot,
            cfg_manager=self.config_mgr,
        )
        return create_app(self.config_mgr, self.bot, self.instance_mgr, notify_mgr=self.notify_mgr)

    async def test_nearby_player_ws_isolation_and_rest_telemetry_death_waypoints(self) -> None:
        self.notify_mgr.create_channel(
            {
                "name": "Radar Discord",
                "type": "discord",
                "webhook_url": "https://discord.com/api/webhooks/999888777/RadarHookToken_123",
                "lang": "zh-CN",
                "events": ["nearby_player", "player_died"],
                "cooldown_seconds": 0,
            }
        )

        # Bring bot online at (0, feet 64, 0) in dim 0
        self.bot._on_play_join_game(_build_join_game(entity_id=10, dimension=0))
        dummy_stream = PacketStream(asyncio.StreamReader(), _DummyWriter())  # type: ignore[arg-type]
        await self.bot._on_play_player_pos_look(dummy_stream, _build_pos_look(0.0, 65.62, 0.0))

        async with self.client.ws_connect("/ws?instance=default", headers=self.headers) as ws:
            # Drain initial handshake frames (status, afk, telemetry, inventory, container, logs...)
            while True:
                try:
                    init_msg = await asyncio.wait_for(ws.receive_json(), timeout=0.15)
                    self.assertNotEqual(init_msg.get("type"), "nearby_player")
                except asyncio.TimeoutError:
                    break

            # Spawn nearby player -> nearby_player MUST route to notify_mgr and MUST NOT leak as raw WS frame!
            self.bot._last_telemetry_emit = 0.0
            self.bot._on_play_spawn_player(
                PLAY_S2C_SPAWN_PLAYER,
                _build_spawn_player(55, "33333333-3333-3333-3333-333333333333", "ScoutPlayer", 6.0, 64.0, 8.0),
            )
            ws_msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ws_msg["type"], "telemetry")
            self.assertEqual(ws_msg["data"]["nearby_player_count"], 1)
            self.assertEqual(ws_msg["data"]["nearby_players"][0]["name"], "ScoutPlayer")
            self.assertEqual(ws_msg["data"]["nearby_players"][0]["distance"], 10.0)

            await asyncio.wait_for(self.notify_mgr._queue.join(), timeout=2.0)
            self.assertEqual(len(self.http.calls), 1)
            embed = self.http.calls[0][1]["json"]["embeds"][0]
            self.assertIn("ScoutPlayer", embed["description"])

        # Trigger death -> check GET /api/instances/default/telemetry & GET /api/instances/default/waypoints?category=death
        await self.bot._on_play_update_health(PLAY_S2C_UPDATE_HEALTH, _build_update_health(0.0, 5, 0.0))
        await asyncio.wait_for(self.notify_mgr._queue.join(), timeout=2.0)
        self.assertEqual(len(self.http.calls), 2)

        telem_resp = await self.client.get("/api/instances/default/telemetry", headers=self.headers)
        self.assertEqual(telem_resp.status, 200)
        telem_json = await telem_resp.json()
        self.assertEqual(telem_json["death_count"], 1)
        self.assertEqual(telem_json["last_death"]["x"], 0)
        self.assertEqual(telem_json["last_death"]["y"], 64)
        self.assertEqual(telem_json["last_death"]["z"], 0)
        self.assertEqual(len(telem_json["death_history"]), 1)
        self.assertEqual(telem_json["nearby_player_count"], 1)

        wp_resp = await self.client.get(
            "/api/instances/default/waypoints?category=death",
            headers=self.headers,
        )
        self.assertEqual(wp_resp.status, 200)
        wp_json = await wp_resp.json()
        self.assertEqual(len(wp_json["waypoints"]), 1)
        self.assertEqual(wp_json["waypoints"][0]["label"], "Death (0, 64, 0)")
