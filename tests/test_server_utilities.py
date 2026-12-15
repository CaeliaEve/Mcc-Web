"""Tests for pure read-only FTB / ServerUtilities wire codecs, manager caching, and HTTP/WS/RBAC APIs."""

from __future__ import annotations

import asyncio
import os
import struct
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.protocol import BufferWriter, PLAY_C2S_CLIENT_STATUS, parse_statistics
from mcc_web.gtnh.server_utilities import (
    DISC_CLAIMS_REQUEST,
    DISC_CLAIMS_UPDATE,
    DISC_GENERAL_UPDATE_PLAY_TIME,
    DISC_MY_TEAM_ACTION_REQ,
    DISC_MY_TEAM_GUI_REQ,
    DISC_MY_TEAM_GUI_RESP,
    DISC_MY_TEAM_PLAYER_LIST_RESP,
    DISC_MY_TEAM_SELECT_GUI,
    DISC_STATS_LEADERBOARD_LIST_REQ,
    DISC_STATS_LEADERBOARD_LIST_RESP,
    DISC_STATS_LEADERBOARD_REQ,
    DISC_STATS_LEADERBOARD_RESP,
    SU_CHANNEL_CLAIMS,
    SU_CHANNEL_GENERAL,
    SU_CHANNEL_MY_TEAM,
    SU_CHANNEL_STATS,
    SuReader,
    SuWriter,
    build_claimed_chunks_request,
    build_leaderboard_list_request,
    build_leaderboard_request,
    build_my_team_action_request,
    build_my_team_gui_request,
    parse_claimed_chunks_update,
    parse_leaderboard_list_response,
    parse_leaderboard_response,
    parse_my_team_gui_response,
    parse_my_team_player_list,
    parse_select_team_gui,
    parse_update_play_time,
)
from mcc_web.gtnh.shared_store import SharedServerStore
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import create_app


def _write_su_json(w: SuWriter, value) -> None:
    """Test helper matching ServerUtilities DataOut.writeJson binary tags 0..10."""
    if value is None:
        w.write_ubyte(0)
    elif isinstance(value, bool):
        w.write_ubyte(5 if value else 6)
    elif isinstance(value, int):
        if value == 0:
            w.write_ubyte(4)
        else:
            w.write_ubyte(7)
            w.write_varlong(value)
    elif isinstance(value, float):
        w.write_ubyte(9)
        w.write_bytes(struct.pack(">d", value))
    elif isinstance(value, str):
        if value == "":
            w.write_ubyte(10)
        else:
            w.write_ubyte(3)
            w.write_string(value)
    elif isinstance(value, list):
        w.write_ubyte(2)
        w.write_varint(len(value))
        for item in value:
            _write_su_json(w, item)
    elif isinstance(value, dict):
        w.write_ubyte(1)
        w.write_varint(len(value))
        for k, v in value.items():
            w.write_string(str(k))
            _write_su_json(w, v)
    else:
        raise TypeError(f"Unsupported test JSON value: {value!r}")


def _build_vanilla_statistics_payload(stats: dict[str, int]) -> bytes:
    w = BufferWriter()
    w.write_varint(len(stats))
    for k, v in stats.items():
        w.write_string(k)
        w.write_varint(v)
    return w.getvalue()


def _build_lb_list_payload(items: list[tuple[str, object]], *, negative_len: bool = False) -> bytes:
    w = SuWriter()
    w.write_ubyte(DISC_STATS_LEADERBOARD_LIST_RESP)
    w.write_varint(-len(items) if negative_len else len(items))
    for lb_id, title_obj in items:
        w.write_resource_location(lb_id)
        _write_su_json(w, title_obj)
    return w.to_bytes()


def _build_lb_board_payload(
    title_obj: object,
    entries: list[tuple[str, object, int]],
) -> bytes:
    w = SuWriter()
    w.write_ubyte(DISC_STATS_LEADERBOARD_RESP)
    _write_su_json(w, title_obj)
    w.write_varint(len(entries))
    for username, val_obj, color_idx in entries:
        w.write_string(username)
        _write_su_json(w, val_obj)
        w.write_ubyte(color_idx)
    return w.to_bytes()


def _build_my_team_gui_payload(title: str, actions: list[tuple[str, str, bool, bool, int]]) -> bytes:
    w = SuWriter()
    w.write_ubyte(DISC_MY_TEAM_GUI_RESP)
    _write_su_json(w, {"text": title})
    w.write_varint(-len(actions))  # negative length = Set
    for act_id, act_title, confirm, enabled, order in actions:
        w.write_resource_location(act_id)
        _write_su_json(w, {"text": act_title})
        w.write_bool(confirm)
        _write_su_json(w, None)  # icon
        w.write_bool(enabled)
        w.write_varint(order)
    return w.to_bytes()


def _build_select_team_gui_payload(teams: list[tuple[str, str, str, int, int]], can_create: bool = True) -> bytes:
    w = SuWriter()
    w.write_ubyte(DISC_MY_TEAM_SELECT_GUI)
    w.write_varint(len(teams))
    for tid, name, desc, color_idx, type_idx in teams:
        w.write_string(tid)
        _write_su_json(w, {"text": name})
        w.write_string(desc)
        w.write_varint(color_idx)
        _write_su_json(w, None)
        w.write_ubyte(type_idx)
    w.write_bool(can_create)
    return w.to_bytes()


def _build_team_members_payload(list_id: str, members: list[tuple[str, str, int, bool]]) -> bytes:
    w = SuWriter()
    w.write_ubyte(DISC_MY_TEAM_PLAYER_LIST_RESP)
    w.write_resource_location(list_id)
    w.write_varint(len(members))
    for uid_str, name, status_idx, requesting in members:
        u = UUID(uid_str)
        msb = (u.int >> 64) & 0xFFFFFFFFFFFFFFFF
        lsb = u.int & 0xFFFFFFFFFFFFFFFF
        if msb >= (1 << 63):
            msb -= 1 << 64
        if lsb >= (1 << 63):
            lsb -= 1 << 64
        w.write_long(msb)
        w.write_long(lsb)
        w.write_string(name)
        w.write_varint(status_idx)
        w.write_bool(requesting)
    return w.to_bytes()


def _build_claims_update_payload(
    start_x: int,
    start_z: int,
    claimed: int,
    loaded: int,
    max_claimed: int,
    max_loaded: int,
    teams: list[dict],
) -> bytes:
    w = SuWriter()
    w.write_ubyte(DISC_CLAIMS_UPDATE)
    w.write_varint(start_x)
    w.write_varint(start_z)
    w.write_varint(claimed)
    w.write_varint(loaded)
    w.write_varint(max_claimed)
    w.write_varint(max_loaded)
    w.write_varint(len(teams))
    for t in teams:
        w.write_short(t["uid"])
        _write_su_json(w, {"text": t["name"]})
        w.write_varint(t["color_idx"])
        w.write_bool(t.get("is_ally", False))
        w.write_bool(t.get("is_member", False))
        pos_map = t.get("chunk_pos", {})
        w.write_varint(len(pos_map))
        for (cx, cz, dim), flags in pos_map.items():
            w.write_varint(cx)
            w.write_varint(cz)
            w.write_varint(dim)
            w.write_int(flags)
        chunks_map = t.get("chunks", {})
        w.write_varint(len(chunks_map))
        for idx, flags in chunks_map.items():
            w.write_int(idx)
            w.write_int(flags)
    return w.to_bytes()


class TestServerUtilitiesWireCodec(unittest.TestCase):
    def test_su_varint_and_varlong_sentinel_boundaries(self):
        int_values = [
            0, 1, -1, 120, 121, 122, 123, 124, 125, 127, -128,
            128, -129, 32767, -32768, 32768, -32769, 2147483647, -2147483648,
        ]
        w = SuWriter()
        for v in int_values:
            w.write_varint(v)
        r = SuReader(w.to_bytes())
        self.assertEqual([r.read_varint() for _ in int_values], int_values)
        self.assertEqual(r.remaining(), 0)

        long_values = int_values + [1 << 40, -(1 << 40), (1 << 62) - 1, -(1 << 62)]
        wl = SuWriter()
        for v in long_values:
            wl.write_varlong(v)
        rl = SuReader(wl.to_bytes())
        self.assertEqual([rl.read_varlong() for _ in long_values], long_values)
        self.assertEqual(rl.remaining(), 0)

    def test_su_binary_json_all_tags(self):
        w = SuWriter()
        sample = {
            "none": None,
            "zero": 0,
            "t": True,
            "f": False,
            "empty": "",
            "text": "hello GTNH",
            "big": 123456789012,
            "dbl": 3.5,
            "arr": [1, "two", False],
        }
        _write_su_json(w, sample)
        r = SuReader(w.to_bytes())
        decoded = r.read_json()
        self.assertEqual(decoded, sample)
        self.assertEqual(r.remaining(), 0)

    def test_vanilla_statistics_0x37_and_playtime_packet(self):
        raw = _build_vanilla_statistics_payload({
            "stat.playOneMinute": 72000,
            "serverutilities.stat.time_afk": 14400,
            "stat.deaths": 3,
        })
        parsed = parse_statistics(raw)
        self.assertEqual(parsed["stat.playOneMinute"], 72000)
        self.assertEqual(parsed["serverutilities.stat.time_afk"], 14400)
        self.assertEqual(parsed["stat.deaths"], 3)

        w = SuWriter()
        w.write_ubyte(DISC_GENERAL_UPDATE_PLAY_TIME)
        w.write_varint(987654)
        self.assertEqual(parse_update_play_time(w.to_bytes()), 987654)
        self.assertIsNone(parse_update_play_time(bytes([7, 10])))

    def test_leaderboard_list_and_response_codecs(self):
        self.assertEqual(build_leaderboard_list_request(), bytes([DISC_STATS_LEADERBOARD_LIST_REQ]))
        list_raw = _build_lb_list_payload([
            ("serverutilities:time_active", {"translate": "serverutilities.stat.time_active"}),
            ("serverutilities:deaths", {"translate": "stat.deaths"}),
        ], negative_len=True)
        boards = parse_leaderboard_list_response(list_raw)
        self.assertEqual(len(boards), 2)
        self.assertEqual(boards[0]["id"], "serverutilities:time_active")
        self.assertEqual(boards[0]["title"], "Active Playtime")
        self.assertEqual(boards[1]["title"], "Deaths")

        req = build_leaderboard_request("serverutilities:time_active")
        self.assertEqual(req[0], DISC_STATS_LEADERBOARD_REQ)
        with self.assertRaises(ValueError):
            build_leaderboard_request("invalid id with spaces!")

        resp_raw = _build_lb_board_payload(
            {"translate": "serverutilities.stat.time_active"},
            [
                ("Alice", {"text": "42h 10m"}, 15),   # white
                ("CaeliaEve", {"text": "18h 05m"}, 2),  # dark_green -> is_self=True
            ],
        )
        board = parse_leaderboard_response(resp_raw)
        self.assertEqual(board["title"], "Active Playtime")
        self.assertEqual(board["total"], 2)
        self.assertEqual(board["entries"][0]["rank"], 1)
        self.assertFalse(board["entries"][0]["is_self"])
        self.assertEqual(board["entries"][1]["rank"], 2)
        self.assertTrue(board["entries"][1]["is_self"])
        self.assertEqual(board["entries"][1]["color"], "dark_green")

    def test_team_and_claims_codecs(self):
        self.assertEqual(build_my_team_gui_request(), bytes([DISC_MY_TEAM_GUI_REQ]))
        act_req = build_my_team_action_request("serverutilities:members")
        self.assertEqual(act_req[0], DISC_MY_TEAM_ACTION_REQ)
        self.assertTrue(act_req.endswith(b"\x0a\x00\x00\x00"))

        gui_raw = _build_my_team_gui_payload(
            "GTNH Pioneers",
            [("serverutilities:members", "Members", False, True, 1)],
        )
        gui = parse_my_team_gui_response(gui_raw)
        self.assertTrue(gui["has_team"])
        self.assertEqual(gui["title"], "GTNH Pioneers")
        self.assertTrue(gui["can_read_members"])

        select_raw = _build_select_team_gui_payload(
            [("team_a", "Team Alpha", "Public base", 2, 1)],
            can_create=True,
        )
        sel = parse_select_team_gui(select_raw)
        self.assertFalse(sel["has_team"])
        self.assertEqual(sel["public_teams"][0]["color"], "green")
        self.assertEqual(sel["public_teams"][0]["type"], "can_join")

        plist_raw = _build_team_members_payload(
            "serverutilities:members",
            [
                ("11111111-1111-1111-1111-111111111111", "OwnerBob", 6, False),
                ("22222222-2222-2222-2222-222222222222", "ModSue", 5, False),
            ],
        )
        plist = parse_my_team_player_list(plist_raw)
        self.assertEqual(plist["entries"][0]["status"], "owner")
        self.assertEqual(plist["entries"][1]["status"], "mod")

        claims_req = build_claimed_chunks_request(-10, 5)
        self.assertEqual(claims_req[0], DISC_CLAIMS_REQUEST)
        claims_raw = _build_claims_update_payload(
            start_x=-10,
            start_z=5,
            claimed=12,
            loaded=4,
            max_claimed=100,
            max_loaded=25,
            teams=[{
                "uid": 7,
                "name": "GTNH Pioneers",
                "color_idx": 0,  # blue
                "is_member": True,
                "is_ally": False,
                "chunks": {7 + 7 * 15: 3, 8 + 7 * 15: 2},  # flags bit 0 = force-loaded
                "chunk_pos": {(-9, 5, 0): 1},  # fallback cell at rel (1, 0), loaded=True
            }],
        )
        claims = parse_claimed_chunks_update(claims_raw)
        self.assertEqual(claims["claimed_chunks"], 12)
        self.assertEqual(claims["loaded_chunks"], 4)
        self.assertEqual(claims["teams"][0]["color"], "blue")
        by_rel = {(c["rel_x"], c["rel_z"]): c for c in claims["cells"]}
        self.assertTrue(by_rel[(7, 7)]["loaded"])
        self.assertEqual((by_rel[(7, 7)]["chunk_x"], by_rel[(7, 7)]["chunk_z"]), (-3, 12))
        self.assertFalse(by_rel[(8, 7)]["loaded"])
        self.assertTrue(by_rel[(1, 0)]["loaded"])


class TestServerUtilitiesManagerBehavior(unittest.IsolatedAsyncioTestCase):
    def _make_online_client(
        self, *, login: str = "TestBot", shared_store: SharedServerStore | None = None
    ) -> GtnhClient:
        c = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login=login,
            mode="afk",
            auto_restart=False,
            query_mod_list=False,
            shared_store=shared_store,
        )
        c._in_play = True
        c.in_game_status = "online"
        c.forge = True
        c.position = (160.0, 64.0, -32.0)  # chunk (10, -2) -> start (3, -9)
        c.dimension = 0
        c.send_packet = AsyncMock()
        c.send_custom_payload = AsyncMock()
        return c

    async def test_memory_pruning_and_ftbutilities_afk_fallback(self):
        client = self._make_online_client()
        raw_stats = {f"stat.mineBlock.{i}": i for i in range(500)}
        raw_stats.update({
            "stat.playOneMinute": 20 * 3600 * 10,       # 10 hours
            "ftbutilities.stat.time_afk": 20 * 3600 * 2,  # 2 hours
            "stat.deaths": 5,
            "stat.walkOneCm": 125_400,                  # 1254 blocks
        })
        client.server_utilities.on_statistics_packet(_build_vanilla_statistics_payload(raw_stats))

        # Memory budget: must discard all 500 non-core stats immediately
        self.assertLessEqual(len(client.server_utilities.core_stats), 12)
        self.assertNotIn("stat.mineBlock.0", client.server_utilities.core_stats)

        snap = client.server_utilities.get_stats_snapshot()
        self.assertTrue(snap["synced"])
        self.assertTrue(snap["server_utilities_detected"])
        self.assertEqual(snap["play_time_seconds"], 36000)
        self.assertEqual(snap["afk_time_seconds"], 7200)
        self.assertEqual(snap["active_time_seconds"], 28800)
        self.assertEqual(snap["afk_percent"], 20.0)
        self.assertEqual(snap["deaths"], 5)
        self.assertEqual(snap["distance_blocks"]["walk"], 1254)

        # Compact status summary embedded in get_status()
        status = client.get_status()
        self.assertEqual(status["ftb_stats"]["play_time_seconds"], 36000)
        self.assertEqual(status["ftb_stats"]["afk_percent"], 20.0)

    async def test_shared_server_leaderboard_cache_and_on_demand_queries(self):
        store = SharedServerStore()
        client_a = self._make_online_client(login="BotA", shared_store=store)
        client_b = self._make_online_client(login="BotB", shared_store=store)

        async def _reply_a(channel: str, payload: bytes) -> None:
            if channel == SU_CHANNEL_STATS and payload[0] == DISC_STATS_LEADERBOARD_LIST_REQ:
                client_a.server_utilities._on_stats_packet(
                    _build_lb_list_payload([("serverutilities:time_active", {"translate": "serverutilities.stat.time_active"})])
                )
            elif channel == SU_CHANNEL_STATS and payload[0] == DISC_STATS_LEADERBOARD_REQ:
                client_a.server_utilities._on_stats_packet(
                    _build_lb_board_payload(
                        {"translate": "serverutilities.stat.time_active"},
                        [("BotA", {"text": "10h"}, 2), ("BotB", {"text": "5h"}, 15)],
                    )
                )
            elif channel == SU_CHANNEL_MY_TEAM and payload[0] == DISC_MY_TEAM_GUI_REQ:
                client_a.server_utilities._on_my_team_packet(
                    _build_my_team_gui_payload("TeamAlpha", [("serverutilities:members", "Members", False, True, 0)])
                )
            elif channel == SU_CHANNEL_MY_TEAM and payload[0] == DISC_MY_TEAM_ACTION_REQ:
                client_a.server_utilities._on_my_team_packet(
                    _build_team_members_payload(
                        "serverutilities:members",
                        [
                            ("00000000-0000-0000-0000-000000000003", "Stranger", 1, False),  # none -> filtered out
                            ("00000000-0000-0000-0000-000000000002", "MemberZ", 4, False),
                            ("00000000-0000-0000-0000-000000000001", "OwnerA", 6, False),
                        ],
                    )
                )
            elif channel == SU_CHANNEL_CLAIMS and payload[0] == DISC_CLAIMS_REQUEST:
                r = SuReader(payload[1:])
                sx, sz = r.read_varint(), r.read_varint()
                client_a.server_utilities._on_claims_packet(
                    _build_claims_update_payload(
                        sx, sz, 9, 3, 50, 10,
                        [{"uid": 1, "name": "TeamAlpha", "color_idx": 2, "is_member": True, "chunks": {112: 1}}],
                    )
                )

        client_a.send_custom_payload.side_effect = _reply_a

        # Client A fetches live; Client B hits SharedServerData cache with ZERO wire send
        lb_list_a = await client_a.server_utilities.fetch_leaderboard_list()
        self.assertTrue(lb_list_a["ok"])
        self.assertFalse(lb_list_a["cached"])
        lb_list_b = await client_b.server_utilities.fetch_leaderboard_list()
        self.assertTrue(lb_list_b["ok"])
        self.assertTrue(lb_list_b["cached"])
        self.assertEqual(client_b.send_custom_payload.await_count, 0)

        board_a = await client_a.server_utilities.fetch_leaderboard("serverutilities:time_active")
        self.assertTrue(board_a["ok"])
        self.assertFalse(board_a["cached"])
        board_b = await client_b.server_utilities.fetch_leaderboard("serverutilities:time_active")
        self.assertTrue(board_b["ok"])
        self.assertTrue(board_b["cached"])
        self.assertEqual(client_b.send_custom_payload.await_count, 0)

        # Team read-only query sorts owner first and filters out status='none'
        team = await client_a.server_utilities.fetch_team(include_members=True)
        self.assertTrue(team["ok"])
        self.assertTrue(team["has_team"])
        self.assertTrue(team["members_available"])
        self.assertEqual([m["name"] for m in team["members"]], ["OwnerA", "MemberZ"])

        # Claims read-only query centers around player chunk (10, -2) -> start (3, -9)
        claims = await client_a.server_utilities.fetch_claimed_chunks()
        self.assertTrue(claims["ok"])
        self.assertEqual((claims["start_x"], claims["start_z"]), (3, -9))
        self.assertEqual(claims["claimed_chunks"], 9)
        self.assertEqual(claims["loaded_chunks"], 3)
        self.assertFalse(hasattr(client_a.server_utilities, "modify_claimed_chunks"))

    async def test_refresh_stats_and_disconnect_cancellation(self):
        client = self._make_online_client()

        async def _reply_stats(pkt_id: int, payload: bytes) -> None:
            self.assertEqual(pkt_id, PLAY_C2S_CLIENT_STATUS)
            self.assertEqual(payload, b"\x01")
            client.server_utilities.on_statistics_packet(
                _build_vanilla_statistics_payload({"stat.playOneMinute": 1200})
            )

        client.send_packet.side_effect = _reply_stats
        res = await client.server_utilities.refresh_stats(timeout=2.0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["play_time_seconds"], 60)

        # Pending query cancels gracefully on disconnect
        client.send_custom_payload.side_effect = None
        task = asyncio.create_task(client.server_utilities.fetch_team(timeout=5.0))
        await asyncio.sleep(0.02)
        client.server_utilities._on_disconnect()
        cancelled = await task
        self.assertFalse(cancelled["ok"])
        self.assertIn("Disconnected", cancelled["error"])


class TestServerUtilitiesHttpAndRbacApi(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.password = "AdminPass1234!"
        with patch.dict(os.environ, {"MCC_INITIAL_PASSWORD": self.password}, clear=False):
            self.cfg = ConfigManager(f"{self._tmpdir.name}/web_config.json")
        self.bot_default = GtnhClient(
            server_host="127.0.0.1",
            account_type="offline",
            login="MainAlpha",
            mode="afk",
            auto_restart=False,
            query_mod_list=False,
        )
        self.inst_mgr = MultiInstanceManager(
            base_dir=self._tmpdir.name,
            default_proc_mgr=self.bot_default,
            cfg_manager=self.cfg,
        )
        created = self.inst_mgr.create_instance(
            instance_id="bot2",
            name="Alt Beta",
            server_host="127.0.0.1",
            account_type="offline",
            login="SecretAltBeta",
            mode="gtnh_interactive",
        )
        self.bot2_id = created.id
        self.bot2 = self.inst_mgr.get_instance(self.bot2_id)
        self._wire_mock_online(self.bot_default, "MainAlpha")
        self._wire_mock_online(self.bot2, "SecretAltBeta")
        return create_app(self.cfg, self.bot_default, self.inst_mgr)

    def _wire_mock_online(self, client: GtnhClient, player: str) -> None:
        client._in_play = True
        client.in_game_status = "online"
        client.forge = True
        client.position = (0.0, 64.0, 0.0)
        client.dimension = 0
        client.server_utilities.on_statistics_packet(
            _build_vanilla_statistics_payload({
                "stat.playOneMinute": 20 * 7200,
                "serverutilities.stat.time_afk": 20 * 1800,
            })
        )

        async def _send_pkt(pkt_id: int, payload: bytes) -> None:
            if pkt_id == PLAY_C2S_CLIENT_STATUS:
                client.server_utilities.on_statistics_packet(
                    _build_vanilla_statistics_payload({
                        "stat.playOneMinute": 20 * 7260,
                        "serverutilities.stat.time_afk": 20 * 1800,
                    })
                )

        async def _send_custom(channel: str, payload: bytes) -> None:
            if channel == SU_CHANNEL_STATS and payload[0] == DISC_STATS_LEADERBOARD_LIST_REQ:
                client.server_utilities._on_stats_packet(
                    _build_lb_list_payload([("serverutilities:time_active", {"translate": "serverutilities.stat.time_active"})])
                )
            elif channel == SU_CHANNEL_STATS and payload[0] == DISC_STATS_LEADERBOARD_REQ:
                client.server_utilities._on_stats_packet(
                    _build_lb_board_payload(
                        {"translate": "serverutilities.stat.time_active"},
                        [(player, {"text": "2h"}, 2), ("Other", {"text": "1h"}, 15)],
                    )
                )
            elif channel == SU_CHANNEL_MY_TEAM and payload[0] == DISC_MY_TEAM_GUI_REQ:
                client.server_utilities._on_my_team_packet(
                    _build_my_team_gui_payload("BaseTeam", [("serverutilities:members", "Members", False, True, 0)])
                )
            elif channel == SU_CHANNEL_MY_TEAM and payload[0] == DISC_MY_TEAM_ACTION_REQ:
                client.server_utilities._on_my_team_packet(
                    _build_team_members_payload(
                        "serverutilities:members",
                        [("00000000-0000-0000-0000-000000000010", player, 6, False)],
                    )
                )
            elif channel == SU_CHANNEL_CLAIMS and payload[0] == DISC_CLAIMS_REQUEST:
                r = SuReader(payload[1:])
                sx, sz = r.read_varint(), r.read_varint()
                client.server_utilities._on_claims_packet(
                    _build_claims_update_payload(
                        sx, sz, 5, 2, 100, 25,
                        [{"uid": 1, "name": "BaseTeam", "color_idx": 0, "is_member": True, "chunks": {112: 1}}],
                    )
                )

        client.send_packet = AsyncMock(side_effect=_send_pkt)
        client.send_custom_payload = AsyncMock(side_effect=_send_custom)

    async def _login(self, password: str, username: str | None = None) -> dict[str, str]:
        body = {"password": password}
        if username:
            body["username"] = username
        resp = await self.client.post("/api/auth", json=body)
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        return {"Authorization": f"Bearer {data['token']}"}

    async def test_all_five_readonly_endpoints_rbac_and_validation(self):
        # 1. Unauthenticated must get 401
        unauth = await self.client.get("/api/instances/default/ftb/stats")
        self.assertEqual(unauth.status, 401)

        admin_h = await self._login(self.password)
        # Create a Viewer restricted exclusively to `default`
        v_resp = await self.client.post(
            "/api/users",
            headers=admin_h,
            json={
                "username": "ftb_viewer",
                "password": "ViewerPass123!",
                "role": "viewer",
                "allowed_instances": ["default"],
            },
        )
        self.assertEqual(v_resp.status, 201)
        viewer_h = await self._login("ViewerPass123!", username="ftb_viewer")

        # 2. Viewer CAN read all 5 endpoints on `default` (even though `default` is in AFK mode!)
        r_stats = await self.client.get("/api/instances/default/ftb/stats?refresh=1", headers=viewer_h)
        self.assertEqual(r_stats.status, 200)
        d_stats = await r_stats.json()
        self.assertTrue(d_stats["ok"])
        self.assertEqual(d_stats["play_time_seconds"], 7260)
        self.assertEqual(d_stats["afk_time_seconds"], 1800)

        r_lbs = await self.client.get("/api/instances/default/ftb/leaderboards", headers=viewer_h)
        self.assertEqual(r_lbs.status, 200)
        self.assertEqual((await r_lbs.json())["leaderboards"][0]["id"], "serverutilities:time_active")

        r_lb = await self.client.get(
            "/api/instances/default/ftb/leaderboard?id=serverutilities:time_active", headers=viewer_h
        )
        self.assertEqual(r_lb.status, 200)
        d_lb = await r_lb.json()
        self.assertTrue(d_lb["ok"])
        # Viewer scoped to `default` MUST NOT see `SecretAltBeta` in managed_players!
        self.assertIn("MainAlpha", d_lb["managed_players"])
        self.assertNotIn("SecretAltBeta", d_lb["managed_players"])

        r_team = await self.client.get("/api/instances/default/ftb/team?members=1", headers=viewer_h)
        self.assertEqual(r_team.status, 200)
        d_team = await r_team.json()
        self.assertTrue(d_team["has_team"])
        self.assertEqual(d_team["title"], "BaseTeam")

        r_claims = await self.client.get("/api/instances/default/ftb/claims?start_x=-7&start_z=-7", headers=viewer_h)
        self.assertEqual(r_claims.status, 200)
        d_claims = await r_claims.json()
        self.assertEqual(d_claims["claimed_chunks"], 5)
        self.assertEqual(d_claims["loaded_chunks"], 2)

        # 3. Viewer is blocked (403) from reading unauthorized `bot2`
        for path in (
            f"/api/instances/{self.bot2_id}/ftb/stats",
            f"/api/instances/{self.bot2_id}/ftb/leaderboards",
            f"/api/instances/{self.bot2_id}/ftb/leaderboard?id=serverutilities:time_active",
            f"/api/instances/{self.bot2_id}/ftb/team",
            f"/api/instances/{self.bot2_id}/ftb/claims",
        ):
            blocked = await self.client.get(path, headers=viewer_h)
            self.assertEqual(blocked.status, 403, path)

        # 4. Admin can read `bot2` (gtnh_interactive mode) and sees both managed players
        r_lb_admin = await self.client.get(
            f"/api/instances/{self.bot2_id}/ftb/leaderboard?id=serverutilities:time_active",
            headers=admin_h,
        )
        self.assertEqual(r_lb_admin.status, 200)
        d_lb_admin = await r_lb_admin.json()
        self.assertIn("MainAlpha", d_lb_admin["managed_players"])
        self.assertIn("SecretAltBeta", d_lb_admin["managed_players"])

        # 5. Query validation returns 400 on malformed inputs
        bad_lb = await self.client.get("/api/instances/default/ftb/leaderboard?id=bad+space!", headers=admin_h)
        self.assertEqual(bad_lb.status, 400)
        bad_claims = await self.client.get("/api/instances/default/ftb/claims?start_x=notanint", headers=admin_h)
        self.assertEqual(bad_claims.status, 400)
        oob_claims = await self.client.get("/api/instances/default/ftb/claims?start_x=99999999", headers=admin_h)
        self.assertEqual(oob_claims.status, 400)

        # 6. Strict read-only: POST to /ftb/claims is not registered (405 Method Not Allowed)
        post_claims = await self.client.post("/api/instances/default/ftb/claims", headers=admin_h, json={})
        self.assertEqual(post_claims.status, 405)

    async def test_ws_initial_state_delivers_ftb_stats_event(self):
        admin_h = await self._login(self.password)
        seen_ftb = None
        async with self.client.ws_connect("/ws?instance=default&lazy=1", headers=admin_h) as ws:
            for _ in range(12):
                msg = await ws.receive_json(timeout=2.0)
                if msg.get("type") == "ftb_stats":
                    seen_ftb = msg
                    break
        self.assertIsNotNone(seen_ftb)
        self.assertEqual(seen_ftb["instance"], "default")
        self.assertEqual(seen_ftb["data"]["play_time_seconds"], 7200)
        self.assertEqual(seen_ftb["data"]["afk_time_seconds"], 1800)


if __name__ == "__main__":
    unittest.main()
