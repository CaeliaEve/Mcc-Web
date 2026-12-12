import os
import json
import tempfile
import pytest
from mcc_web.config import ConfigManager, DEFAULT_WEB_CONFIG, DEFAULT_RADAR_CONFIG

def test_default_radar_config():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "web_config.json")
        cm = ConfigManager(web_config_path=cfg_path, ini_path=os.path.join(tmpdir, "mcc.ini"))
        radar = cm.get_radar_config()
        assert radar["enabled"] is False
        assert radar["interval_seconds"] == 300
        assert radar["selected_target"] == "front"
        assert radar["anchor"]["x"] == 55.5
        assert radar["anchor"]["y"] == 37.0
        assert radar["anchor"]["z"] == -434.5
        assert set(radar["directions"].keys()) == {"front", "right", "back", "left", "down", "up"}
        assert radar["directions"]["front"]["face"] == 3
        assert radar["directions"]["right"]["face"] == 4
        assert radar["directions"]["back"]["face"] == 2
        assert radar["directions"]["left"]["face"] == 5
        assert radar["directions"]["down"]["face"] == 1
        assert radar["directions"]["up"]["face"] == 0

def test_calculate_direction_coords():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "web_config.json")
        cm = ConfigManager(web_config_path=cfg_path, ini_path=os.path.join(tmpdir, "mcc.ini"))
        
        cards = cm.get_radar_cards()
        assert len(cards) == 6
        
        card_map = {c["id"]: c for c in cards}

        # front: [0, 0, -1], face 3
        assert card_map["front"]["coords"] == [55, 37, -436]
        assert card_map["front"]["face"] == 3
        assert card_map["front"]["is_selected"] is True
        assert card_map["front"]["name"] == "正前方装置"

        # right: [1, 0, 0], face 4
        assert card_map["right"]["coords"] == [56, 37, -435]
        assert card_map["right"]["face"] == 4
        assert card_map["right"]["is_selected"] is False

        # back: [0, 0, 1], face 2
        assert card_map["back"]["coords"] == [55, 37, -434]
        assert card_map["back"]["face"] == 2
        assert card_map["back"]["is_selected"] is False

        # left: [-1, 0, 0], face 5
        assert card_map["left"]["coords"] == [54, 37, -435]
        assert card_map["left"]["face"] == 5
        assert card_map["left"]["is_selected"] is False

        # down: [0, -1, 0], face 1
        assert card_map["down"]["coords"] == [55, 36, -435]
        assert card_map["down"]["face"] == 1
        assert card_map["down"]["is_selected"] is False

        # up: [0, 1, 0], face 0
        assert card_map["up"]["coords"] == [55, 38, -435]
        assert card_map["up"]["face"] == 0
        assert card_map["up"]["is_selected"] is False

def test_update_radar_config():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "web_config.json")
        cm = ConfigManager(web_config_path=cfg_path, ini_path=os.path.join(tmpdir, "mcc.ini"))
        
        updated = cm.update_radar_config({
            "enabled": True,
            "interval_seconds": 120,
            "selected_target": "right",
            "anchor": {
                "x": 100.2,
                "y": 64.0,
                "z": 200.8
            },
            "directions": {
                "front": {"name": "高炉主控"},
                "right": {"name": "真空冷冻机"}
            }
        })
        assert updated["enabled"] is True
        assert updated["interval_seconds"] == 120
        assert updated["selected_target"] == "right"
        assert updated["anchor"]["x"] == 100.2
        assert updated["directions"]["front"]["name"] == "高炉主控"
        assert updated["directions"]["right"]["name"] == "真空冷冻机"

        # Verify cards recalculation with new anchor and selected_target
        cards = cm.get_radar_cards()
        card_map = {c["id"]: c for c in cards}
        assert card_map["right"]["is_selected"] is True
        assert card_map["front"]["is_selected"] is False
        # base coords: floor(100.2)=100, floor(64.0)=64, floor(200.8)=200
        # right offset: [1, 0, 0] -> [101, 64, 200]
        assert card_map["right"]["coords"] == [101, 64, 200]
        assert card_map["right"]["name"] == "真空冷冻机"

def test_interval_seconds_minimum_limit():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "web_config.json")
        cm = ConfigManager(web_config_path=cfg_path, ini_path=os.path.join(tmpdir, "mcc.ini"))
        
        updated = cm.update_radar_config({"interval_seconds": 2})
        assert updated["interval_seconds"] == 5

def test_radar_config_persistence():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "web_config.json")
        cm1 = ConfigManager(web_config_path=cfg_path, ini_path=os.path.join(tmpdir, "mcc.ini"))
        cm1.update_radar_config({
            "enabled": True,
            "interval_seconds": 45,
            "selected_target": "down",
            "directions": {
                "down": {"name": "量子生成器"}
            }
        })

        # Reload from same file
        cm2 = ConfigManager(web_config_path=cfg_path, ini_path=os.path.join(tmpdir, "mcc.ini"))
        radar2 = cm2.get_radar_config()
        assert radar2["enabled"] is True
        assert radar2["interval_seconds"] == 45
        assert radar2["selected_target"] == "down"
        assert radar2["directions"]["down"]["name"] == "量子生成器"
