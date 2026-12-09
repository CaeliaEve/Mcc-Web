"""Unit tests for AFK block interactions and disconnect cleanup."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from mcc_web.gtnh.afk import normalize_afk_config
from mcc_web.gtnh.client import GtnhClient


@pytest.mark.parametrize(("y", "expected"), [(-1, 0), (256, 255), (0, 0), (255, 255)])
def test_block_keeper_config_clamps_y(y, expected):
    assert normalize_afk_config({"block_keeper": {"y": y}})["block_keeper"]["y"] == expected


def test_afk_interact_block_checks_wire_coordinate_bounds():
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1")
        client.in_game_status = "online"
        client.right_click_block = AsyncMock()

        for coords in (
            (0, -1, 0), (0, 256, 0),
            (-2147483649, 1, 0), (2147483648, 1, 0),
            (0, 1, -2147483649), (0, 1, 2147483648),
        ):
            result = await client.interact_block(*coords, timeout=0)
            assert result["status"] == "error", coords
        client.right_click_block.assert_not_called()

        for coords in ((-2147483648, 0, 2147483647), (2147483647, 255, -2147483648)):
            result = await client.interact_block(*coords, timeout=0)
            assert result["status"] == "timeout"
            client.right_click_block.assert_awaited_with(*coords, direction=1)

    asyncio.run(exercise())


@pytest.mark.parametrize("explicit_stop", [False, True])
def test_afk_resolves_pending_block_interaction_when_disconnected(explicit_stop):
    async def exercise():
        client = GtnhClient(server_host="127.0.0.1")
        client.in_game_status = "online"
        clicked = asyncio.Event()

        async def right_click(*_args, **_kwargs):
            clicked.set()

        client.right_click_block = right_click
        interaction = asyncio.create_task(client.interact_block(5, 64, -10))
        await asyncio.wait_for(clicked.wait(), 1)
        if explicit_stop:
            await client.stop()
        else:
            client.afk._on_disconnect()

        result = await asyncio.wait_for(interaction, 1)
        assert result["status"] == "error"
        assert "disconnected" in result["error"]
        assert client.afk._pending_interaction is None

    asyncio.run(exercise())
