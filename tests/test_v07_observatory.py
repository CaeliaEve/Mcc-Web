"""Tests for the 0x03 zero-packet GTNH Observatory and moon_phase notifications."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from mcc_web.gtnh.client import GtnhClient
from mcc_web.gtnh.telemetry import MOON_PHASES, TelemetryTracker, compute_astronomy
from mcc_web.notifications import DEFAULT_EVENTS, VALID_EVENT_TYPES, NotificationManager, _format_payload


def test_compute_astronomy_day_clock_tps_scaling_and_all_8_moon_phases():
    assert compute_astronomy(None, 20.0) is None

    # Day 1, 0 tick == 06:00, Full Moon day (phase 0), 12000 ticks to sunset/full moon night
    a0 = compute_astronomy(0, 20.0)
    assert a0 is not None
    assert a0["day"] == 1
    assert a0["clock"] == "06:00"
    assert a0["is_day"] is True
    assert a0["daylight_frozen"] is False
    assert a0["next_transition"] == "sunset"
    assert a0["next_transition_sec"] == 600
    assert a0["moon_phase"] == 0
    assert a0["moon_phase_key"] == "full_moon"
    assert a0["moon_phase_emoji"] == "🌕"
    assert a0["is_full_moon_night"] is False
    assert a0["full_moon_epoch"] == 0
    assert a0["full_moon_eta_sec"] == 600

    # Degraded 10 TPS doubles real-time countdowns cleanly
    a_slow = compute_astronomy(6000, 10.0)
    assert a_slow is not None
    assert a_slow["clock"] == "12:00"
    assert a_slow["next_transition"] == "sunset"
    assert a_slow["next_transition_sec"] == 600
    assert a_slow["full_moon_eta_sec"] == 600

    # Full Moon night (day 1, 12000..23999)
    a_fm_night = compute_astronomy(18000, 20.0)
    assert a_fm_night is not None
    assert a_fm_night["clock"] == "00:00"
    assert a_fm_night["is_day"] is False
    assert a_fm_night["next_transition"] == "sunrise"
    assert a_fm_night["next_transition_sec"] == 300
    assert a_fm_night["is_full_moon_night"] is True
    assert a_fm_night["full_moon_epoch"] == 0
    assert a_fm_night["full_moon_eta_sec"] == 0

    # Verify all 8 moon phases and cycle rollover
    for phase_idx, (expected_key, expected_emoji) in enumerate(MOON_PHASES):
        tod = phase_idx * 24000 + 6000
        a = compute_astronomy(tod, 20.0)
        assert a is not None
        assert a["day"] == phase_idx + 1
        assert a["moon_phase"] == phase_idx
        assert a["moon_phase_key"] == expected_key
        assert a["moon_phase_emoji"] == expected_emoji
        expected_epoch = 0 if phase_idx == 0 else 1
        assert a["full_moon_epoch"] == expected_epoch

    # Day 8 (phase 7, Waxing Gibbous) at tick 18000 -> 18000 ticks (900s @ 20 TPS) until Day 9 (epoch 1) Full Moon night
    day8_night = 7 * 24000 + 18000
    a8 = compute_astronomy(day8_night, 20.0)
    assert a8 is not None
    assert a8["day"] == 8
    assert a8["moon_phase"] == 7
    assert a8["moon_phase_key"] == "waxing_gibbous"
    assert a8["full_moon_epoch"] == 1
    assert a8["full_moon_eta_sec"] == 900


def test_frozen_daylight_detection_negative_and_zero_streak():
    now = [100.0]
    tracker = TelemetryTracker(monotonic_fn=lambda: now[0])

    # Negative time_of_day immediately marks daylight_frozen
    tracker.on_time_update(1000, -6000)
    astro = tracker.astronomy()
    assert astro is not None
    assert astro["daylight_frozen"] is True
    assert astro["clock"] == "12:00"
    assert astro["next_transition"] is None
    assert astro["next_transition_sec"] is None
    assert astro["full_moon_eta_sec"] is None

    # Resuming positive time clears freeze
    now[0] = 101.0
    tracker.on_time_update(1020, 6020)
    astro_live = tracker.astronomy()
    assert astro_live is not None and astro_live["daylight_frozen"] is False

    # Consecutive packets where world_age advances while time_of_day stays 0 marks frozen on 2nd advancing packet
    tracker.reset()
    now[0] = 200.0
    tracker.on_time_update(500, 0)
    assert tracker.daylight_frozen is False
    now[0] = 201.0
    tracker.on_time_update(520, 0)
    assert tracker.daylight_frozen is False
    now[0] = 202.0
    tracker.on_time_update(540, 0)
    assert tracker.daylight_frozen is True
    astro_zero = tracker.astronomy()
    assert astro_zero is not None
    assert astro_zero["daylight_frozen"] is True
    assert astro_zero["full_moon_eta_sec"] is None


def test_client_emits_moon_phase_only_when_unfrozen_and_in_window():
    events: list[tuple[str, dict]] = []
    bot = GtnhClient(
        server_host="127.0.0.1",
        account_type="offline",
        login="AstroBot",
        auto_restart=False,
        query_mod_list=False,
    )
    bot.subscribe(lambda ev: events.append((ev["type"], ev["data"])) if isinstance(ev, dict) and "type" in ev else None)

    # Frozen negative time -> NO moon_phase event
    bot._handle_time_update(1000, -11000)
    assert not any(ev_type == "moon_phase" for ev_type, _ in events)

    # Active day 1 tick 6000 (12:00 -> 6000 ticks / 20 TPS = 300s before Full Moon night)
    bot._handle_time_update(1020, 6000)
    moon_events = [data for ev_type, data in events if ev_type == "moon_phase"]
    assert len(moon_events) == 1
    assert moon_events[0]["full_moon_epoch"] == 0
    assert moon_events[0]["full_moon_eta_sec"] == 300


def test_moon_phase_notification_config_dedup_under_tps_jitter_and_bilingual_payload(tmp_path: Path):
    assert "moon_phase" in VALID_EVENT_TYPES
    assert "moon_phase" not in DEFAULT_EVENTS

    async def _run() -> None:
        mgr = NotificationManager(tmp_path / "notifications.json")
        delivered: list[tuple[dict, dict]] = []

        async def fake_deliver(channel: dict, event) -> dict:
            delivered.append((dict(channel), _format_payload(channel, event)))
            return {"ok": True, "status_code": 200, "error": None}

        mgr._deliver = fake_deliver  # type: ignore[method-assign]

        # Validation of moon_lead_minutes bounds (1..60)
        with pytest.raises(ValueError, match="moon_lead_minutes"):
            mgr.create_channel({
                "name": "Bad Lead",
                "type": "discord",
                "webhook_url": "https://discord.com/api/webhooks/12345/abcdef123456",
                "events": ["moon_phase"],
                "moon_lead_minutes": 0,
            })
        with pytest.raises(ValueError, match="moon_lead_minutes"):
            mgr.create_channel({
                "name": "Bad Lead High",
                "type": "discord",
                "webhook_url": "https://discord.com/api/webhooks/12345/abcdef123456",
                "events": ["moon_phase"],
                "moon_lead_minutes": 61,
            })

        ch_en = mgr.create_channel({
            "name": "EN Moon",
            "type": "discord",
            "lang": "en",
            "webhook_url": "https://discord.com/api/webhooks/12345/abcdef123456",
            "events": ["moon_phase"],
            "moon_lead_minutes": 10,
        })
        ch_zh = mgr.create_channel({
            "name": "ZH Moon",
            "type": "discord",
            "lang": "zh-CN",
            "webhook_url": "https://discord.com/api/webhooks/12345/abcdef654321",
            "events": ["moon_phase"],
            "moon_lead_minutes": 5,
        })
        assert ch_en["moon_lead_minutes"] == 10
        assert ch_zh["moon_lead_minutes"] == 5

        await mgr.start()
        try:
            # 1. Frozen clock -> never delivered
            mgr.handle_instance_event("default", "Main", "moon_phase", compute_astronomy(-11000, 20.0))
            await mgr._queue.join()
            assert delivered == []

            # 2. 8 minutes before Full Moon (epoch 1) -> triggers EN (lead=10m), NOT ZH (lead=5m)
            mgr.handle_instance_event("default", "Main", "moon_phase", {
                "day": 9, "clock": "10:00", "moon_phase": 0, "moon_phase_key": "full_moon",
                "moon_phase_emoji": "🌕", "daylight_frozen": False, "is_full_moon_night": False,
                "full_moon_epoch": 1, "full_moon_eta_sec": 480,
            })
            await mgr._queue.join()
            assert len(delivered) == 1
            assert delivered[0][0]["id"] == ch_en["id"]
            assert "Full Moon" in delivered[0][1]["embeds"][0]["description"]

            # 3. TPS fluctuates so ETA drops to 3m (180s), still epoch 1 -> triggers ZH, EN is DEDUPLICATED!
            mgr.handle_instance_event("default", "Main", "moon_phase", {
                "day": 9, "clock": "15:00", "moon_phase": 0, "moon_phase_key": "full_moon",
                "moon_phase_emoji": "🌕", "daylight_frozen": False, "is_full_moon_night": False,
                "full_moon_epoch": 1, "full_moon_eta_sec": 180,
            })
            await mgr._queue.join()
            assert len(delivered) == 2
            assert delivered[1][0]["id"] == ch_zh["id"]
            assert "满月" in delivered[1][1]["embeds"][0]["description"]

            # 4. Further TPS jitter in epoch 1 (ETA bounces back to 240s, then 0s) -> ZERO duplicate deliveries
            for jitter_eta in (240, 60, 0):
                mgr.handle_instance_event("default", "Main", "moon_phase", {
                    "day": 9, "clock": "18:00", "moon_phase": 0, "moon_phase_key": "full_moon",
                    "moon_phase_emoji": "🌕", "daylight_frozen": False, "is_full_moon_night": jitter_eta == 0,
                    "full_moon_epoch": 1, "full_moon_eta_sec": jitter_eta,
                })
            await mgr._queue.join()
            assert len(delivered) == 2

            # 5. Next lunar cycle (epoch 2) -> both channels deliver once again!
            mgr.handle_instance_event("default", "Main", "moon_phase", {
                "day": 17, "clock": "16:00", "moon_phase": 0, "moon_phase_key": "full_moon",
                "moon_phase_emoji": "🌕", "daylight_frozen": False, "is_full_moon_night": False,
                "full_moon_epoch": 2, "full_moon_eta_sec": 180,
            })
            await mgr._queue.join()
            assert len(delivered) == 4
        finally:
            await mgr.close()

    asyncio.run(_run())
