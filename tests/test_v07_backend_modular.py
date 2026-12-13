"""Structural and re-export contract tests for v0.7.0 Phase 1A backend modularization."""

from __future__ import annotations

from dataclasses import is_dataclass
import importlib
from pathlib import Path
import pkgutil
import re

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_backend_modules_import_independently() -> None:
    from mcc_web.context import AppContext
    from mcc_web.gtnh import packet_tap, slp_ping, telemetry, waypoints
    from mcc_web.routes import auth, gtnh, instances, ops, register_all_routes, ws

    assert is_dataclass(AppContext)
    assert hasattr(AppContext, "__slots__")
    assert callable(register_all_routes)

    for route_mod in (auth, instances, gtnh, ops, ws):
        assert callable(getattr(route_mod, "register_routes", None))

    assert hasattr(packet_tap, "PacketTap")
    assert hasattr(waypoints, "WaypointStore")
    assert hasattr(slp_ping, "ping_minecraft_server")
    assert hasattr(telemetry, "TelemetryTracker")


def test_server_and_gtnh_client_line_budgets() -> None:
    server_lines = len((REPO_ROOT / "mcc_web" / "server.py").read_text(encoding="utf-8").splitlines())
    client_lines = len(
        (REPO_ROOT / "mcc_web" / "gtnh" / "client.py").read_text(encoding="utf-8").splitlines()
    )

    assert 200 <= server_lines <= 380, f"server.py expected 200..380 lines, got {server_lines}"
    assert client_lines <= 1700, f"gtnh/client.py expected <= 1700 lines, got {client_lines}"


def test_server_and_gtnh_reexport_identity_contracts() -> None:
    server_mod = importlib.import_module("mcc_web.server")
    ctx_mod = importlib.import_module("mcc_web.context")
    ws_mod = importlib.import_module("mcc_web.routes.ws")

    assert server_mod.AppContext is ctx_mod.AppContext
    assert server_mod._WebSocketSession is ws_mod._WebSocketSession
    assert server_mod._client_ip is ctx_mod._client_ip
    assert server_mod.check_auth is ctx_mod.check_auth
    assert callable(server_mod.create_app)
    assert hasattr(server_mod, "_FailureLimiter")
    assert hasattr(server_mod, "_WS_QUEUE_SIZE")
    assert hasattr(server_mod, "_WS_SEND_TIMEOUT")
    for key_name in (
        "CONFIG_MGR_KEY",
        "PROC_MGR_KEY",
        "INSTANCE_MGR_KEY",
        "NOTIFY_MGR_KEY",
        "CHOICE_PRESETS_KEY",
        "AUDIT_LOG_KEY",
        "WS_CLIENTS_KEY",
    ):
        assert hasattr(server_mod, key_name)

    gtnh_pkg = importlib.import_module("mcc_web.gtnh")
    client_mod = importlib.import_module("mcc_web.gtnh.client")
    tap_mod = importlib.import_module("mcc_web.gtnh.packet_tap")
    wp_mod = importlib.import_module("mcc_web.gtnh.waypoints")
    slp_mod = importlib.import_module("mcc_web.gtnh.slp_ping")
    telem_mod = importlib.import_module("mcc_web.gtnh.telemetry")

    assert client_mod.PacketTap is tap_mod.PacketTap
    assert client_mod._format_packet_hex is tap_mod._format_packet_hex
    assert client_mod.WaypointStore is wp_mod.WaypointStore
    assert client_mod.VALID_WAYPOINT_CATEGORIES is wp_mod.VALID_WAYPOINT_CATEGORIES
    assert client_mod.MAX_WAYPOINTS is wp_mod.MAX_WAYPOINTS
    assert client_mod.ping_minecraft_server is slp_mod.ping_minecraft_server
    assert client_mod.compute_mod_diff is slp_mod.compute_mod_diff
    assert client_mod._configure_socket is slp_mod._configure_socket
    assert client_mod.TelemetryTracker is telem_mod.TelemetryTracker
    assert isinstance(client_mod.HANDLED_PLAY_PACKET_IDS, frozenset)

    assert gtnh_pkg.GtnhClient is client_mod.GtnhClient
    assert gtnh_pkg.PacketTap is tap_mod.PacketTap
    assert gtnh_pkg.WaypointStore is wp_mod.WaypointStore
    assert gtnh_pkg.TelemetryTracker is telem_mod.TelemetryTracker
    assert gtnh_pkg.ping_minecraft_server is slp_mod.ping_minecraft_server
    assert gtnh_pkg.compute_mod_diff is slp_mod.compute_mod_diff


def test_setuptools_package_discovery_includes_routes_and_gtnh() -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'include\s*=\s*\[\s*"mcc_web\*"\s*\]', pyproject)

    root_pkg = importlib.import_module("mcc_web")
    discovered = {"mcc_web"}
    for modinfo in pkgutil.walk_packages(root_pkg.__path__, prefix="mcc_web."):
        if modinfo.ispkg:
            discovered.add(modinfo.name)
    assert {"mcc_web", "mcc_web.gtnh", "mcc_web.routes"}.issubset(discovered)
    for rel in (
        Path("mcc_web/__init__.py"),
        Path("mcc_web/gtnh/__init__.py"),
        Path("mcc_web/routes/__init__.py"),
    ):
        assert (REPO_ROOT / rel).is_file()
