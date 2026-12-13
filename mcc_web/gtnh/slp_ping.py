"""Minecraft 1.7.10 Server List Ping (SLP), FML mod diffing, and disk modinfo cache."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
import json
import math
import os
from pathlib import Path
import re
import socket
import struct
import time
from typing import Any

from .network import open_proxied_connection, resolve_minecraft_srv
from .protocol import (
    HANDSHAKE_C2S_HANDSHAKE,
    LOGIN_MAX_PACKET_SIZE,
    PacketStream,
    build_fml_client_hello,
    build_fml_handshake_ack,
    build_fml_mod_list,
    build_fml_register_payload,
    build_handshake,
    extract_chat_text,
    extract_item_registry,
    parse_fml_handshake,
    parse_login_disconnect,
)

_MC_STRIP_RE = re.compile(r"\u00a7.")


def _configure_socket(writer: asyncio.StreamWriter | Any) -> None:
    if writer is None or not hasattr(writer, "get_extra_info"):
        return
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 30)
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
    with suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)


def compute_mod_diff(
    baseline_mods: Mapping[str, str],
    remote_mods: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    added = {k: remote_mods[k] for k in sorted(remote_mods.keys() - baseline_mods.keys())}
    removed = {k: baseline_mods[k] for k in sorted(baseline_mods.keys() - remote_mods.keys())}
    changed = {
        k: {"from": baseline_mods[k], "to": remote_mods[k]}
        for k in sorted(baseline_mods.keys() & remote_mods.keys())
        if baseline_mods[k] != remote_mods[k]
    }
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
    }


def mod_cache_path(cwd: str | Path | None) -> Path | None:
    return Path(cwd) / "fml_mods_cache.json" if cwd else None


def load_fml_mod_cache(cwd: str | Path | None, target_server: str) -> dict[str, str]:
    cache_path = mod_cache_path(cwd)
    if cache_path is None or not cache_path.is_file():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    entry = data.get(target_server)
    if isinstance(entry, dict):
        mods = {str(k): str(v) for k, v in entry.items() if isinstance(k, str)}
        if mods:
            return mods
    return {}


def save_fml_mod_cache(
    cwd: str | Path | None,
    target_server: str,
    mods: Mapping[str, str],
) -> None:
    if not mods:
        return
    cache_path = mod_cache_path(cwd)
    if cache_path is None:
        return
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        data: dict[str, Any] = {}
        if cache_path.is_file():
            with suppress(OSError, ValueError):
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
        data[target_server] = dict(mods)
        tmp_path = cache_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, cache_path)
    except OSError:
        pass


def invalidate_fml_mod_cache(cwd: str | Path | None, target_server: str) -> None:
    cache_path = mod_cache_path(cwd)
    if cache_path is None or not cache_path.is_file():
        return
    try:
        loaded = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and target_server in loaded:
            del loaded[target_server]
            tmp_path = cache_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(loaded, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, cache_path)
    except (OSError, ValueError):
        pass


async def query_fml_mod_list(
    *,
    client_mods: Mapping[str, str],
    forge: bool,
    query_enabled: bool,
    load_cached: Callable[[], dict[str, str]],
    save_cached: Callable[[dict[str, str]], None],
    query_once: Callable[[], Awaitable[dict[str, str]]],
    log_fn: Callable[[str], None],
) -> tuple[dict[str, str], bool]:
    """Discover FML modinfo via client override, disk cache, or up to 3 SLP status attempts."""
    if client_mods:
        return dict(client_mods), True
    if not forge or not query_enabled:
        return {}, False
    cached = load_cached()
    if cached:
        return cached, True

    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            mods = await query_once()
        except Exception as error:
            last_error = error
            if attempt < 3:
                log_fn(f"Forge status ping attempt {attempt}/3 failed ({type(error).__name__}), retrying...")
                await asyncio.sleep(1.0)
            continue
        if mods:
            save_cached(mods)
        return mods, False

    raise ConnectionError(
        f"Forge status ping failed after 3 attempts ({type(last_error).__name__ if last_error else 'unknown'})"
    )


async def ping_minecraft_server(
    host: str,
    port: int = 25565,
    *,
    forge: bool = True,
    timeout: float = 10.0,
    proxy_url: str | None = None,
    proxy_alias: str | None = None,
    explicit_port: bool = False,
) -> dict[str, Any]:
    """Perform MC 1.7.10 Server List Ping (0x00 Status + 0x01 Ping/Pong) with SRV & proxy support."""
    if not isinstance(host, str) or not host.strip():
        raise ValueError("Server host is required")
    clean_host = host.strip()
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in clean_host):
        raise ValueError("Invalid server host")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Server port must be between 1 and 65535")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive")

    loop = asyncio.get_running_loop()
    total_timeout = float(timeout)
    deadline = loop.time() + total_timeout
    srv_budget = min(2.0, max(0.2, total_timeout * 0.35))
    resolved_host, resolved_port, used_srv = await resolve_minecraft_srv(
        clean_host,
        port,
        explicit_port=explicit_port,
        timeout=srv_budget,
    )

    conn_budget = max(0.2, deadline - loop.time())
    conn_kwargs: dict[str, Any] = {"proxy_url": proxy_url, "connect_timeout": conn_budget}
    if proxy_alias:
        conn_kwargs["proxy_alias"] = proxy_alias
    reader, writer = await open_proxied_connection(
        resolved_host,
        resolved_port,
        **conn_kwargs,
    )
    _configure_socket(writer)
    ping_stream = PacketStream(reader, writer, max_packet_size=LOGIN_MAX_PACKET_SIZE)
    try:
        io_budget = max(0.2, deadline - loop.time())
        await asyncio.wait_for(
            ping_stream.write_packet(
                HANDSHAKE_C2S_HANDSHAKE,
                build_handshake(clean_host, resolved_port, next_state=1, forge=bool(forge)),
            ),
            timeout=io_budget,
        )
        await asyncio.wait_for(
            ping_stream.write_packet(0x00, b""),
            timeout=max(0.2, deadline - loop.time()),
        )
        packet_id, payload = await asyncio.wait_for(
            ping_stream.read_packet(),
            timeout=max(0.2, deadline - loop.time()),
        )
        if packet_id != 0x00:
            raise ConnectionError(f"Unexpected status response packet id: {packet_id}")
        data = json.loads(parse_login_disconnect(payload))
        if not isinstance(data, dict):
            raise ConnectionError("Server status response is not a JSON object")

        ver_raw = data.get("version")
        if isinstance(ver_raw, dict):
            ver_name = str(ver_raw.get("name", ""))
            proto_val = ver_raw.get("protocol")
            ver_proto = (
                int(proto_val)
                if isinstance(proto_val, int) and not isinstance(proto_val, bool)
                else None
            )
        else:
            ver_name = ""
            ver_proto = None

        raw_desc = data.get("description")
        if isinstance(raw_desc, str):
            motd_raw = raw_desc
            motd = _MC_STRIP_RE.sub("", raw_desc)
        elif isinstance(raw_desc, (dict, list)):
            desc_json = json.dumps(raw_desc, ensure_ascii=False)
            motd = extract_chat_text(desc_json, strip_colors=True)
            motd_raw = extract_chat_text(desc_json, strip_colors=False)
        else:
            motd = ""
            motd_raw = ""

        players_raw = data.get("players")
        online_count = 0
        max_players = 0
        sample_names: list[str] = []
        if isinstance(players_raw, dict):
            raw_online = players_raw.get("online", 0)
            raw_max = players_raw.get("max", 0)
            if isinstance(raw_online, int) and not isinstance(raw_online, bool):
                online_count = max(0, raw_online)
            if isinstance(raw_max, int) and not isinstance(raw_max, bool):
                max_players = max(0, raw_max)
            raw_sample = players_raw.get("sample")
            if isinstance(raw_sample, list):
                for item in raw_sample[:100]:
                    if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]:
                        sample_names.append(item["name"])
                    elif isinstance(item, str) and item:
                        sample_names.append(item)

        has_favicon = bool(isinstance(data.get("favicon"), str) and data["favicon"].strip())

        modinfo_raw = data.get("modinfo")
        mod_type = ""
        mods: dict[str, str] = {}
        if isinstance(modinfo_raw, dict):
            if isinstance(modinfo_raw.get("type"), str):
                mod_type = modinfo_raw["type"]
            mod_list = modinfo_raw.get("modList")
            if isinstance(mod_list, list):
                for entry in mod_list:
                    if isinstance(entry, dict) and isinstance(entry.get("modid"), str):
                        mods[entry["modid"]] = str(entry.get("version", ""))

        latency_ms: int | None = None
        rem_ping = deadline - loop.time()
        if rem_ping > 0.05:
            ping_nonce = int(time.time() * 1000)
            ping_budget = min(3.0, rem_ping)
            try:
                t0 = time.perf_counter()
                await asyncio.wait_for(
                    ping_stream.write_packet(0x01, struct.pack(">q", ping_nonce)),
                    timeout=ping_budget,
                )
                pong_budget = min(3.0, max(0.05, deadline - loop.time()))
                pong_id, pong_payload = await asyncio.wait_for(
                    ping_stream.read_packet(),
                    timeout=pong_budget,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if pong_id == 0x01 and len(pong_payload) == 8:
                    echoed = struct.unpack(">q", pong_payload)[0]
                    if echoed == ping_nonce:
                        latency_ms = max(0, int(round(elapsed_ms)))
            except (
                OSError,
                asyncio.IncompleteReadError,
                asyncio.TimeoutError,
                ValueError,
                struct.error,
                RuntimeError,
            ):
                latency_ms = None

        return {
            "host": clean_host,
            "port": port,
            "resolved_host": resolved_host,
            "resolved_port": resolved_port,
            "used_srv": used_srv,
            "version": {
                "name": ver_name,
                "protocol": ver_proto,
            },
            "description": raw_desc,
            "motd": motd,
            "motd_raw": motd_raw,
            "players": {
                "online": online_count,
                "max": max_players,
                "sample": sample_names,
            },
            "has_favicon": has_favicon,
            "modinfo": {
                "mod_type": mod_type,
                "mod_count": len(mods),
                "mods": mods,
            },
            "latency_ms": latency_ms,
        }
    finally:
        with suppress(Exception):
            await asyncio.wait_for(ping_stream.close(), timeout=1.0)


def abort_stream(stream: Any) -> None:
    transport = getattr(stream, "transport", None)
    writer = getattr(stream, "_writer", None)
    if transport is None and writer is not None:
        transport = getattr(writer, "transport", None)
    if transport is None and writer is not None and hasattr(writer, "get_extra_info"):
        with suppress(Exception):
            transport = writer.get_extra_info("transport")
    if transport is not None and hasattr(transport, "abort"):
        with suppress(Exception):
            transport.abort()
    elif writer is not None and hasattr(writer, "close"):
        with suppress(Exception):
            writer.close()


async def probe_slp_mods(
    *,
    host: str,
    port: int,
    forge: bool,
    timeout: float,
    ping_fn: Callable[..., Awaitable[dict[str, Any]]],
    client_mods: Mapping[str, str],
    load_cached: Callable[[], dict[str, str]],
    save_cached: Callable[[dict[str, str]], None],
    log_fn: Callable[[str], None],
    proxy_alias: str = "",
) -> tuple[dict[str, str], bool]:
    """Run an SLP probe before authentication and extract or fallback FML modinfo."""
    try:
        ping_kwargs: dict[str, Any] = {"forge": forge, "timeout": timeout}
        if proxy_alias:
            ping_kwargs["proxy_alias"] = proxy_alias
        slp = await ping_fn(host, port, **ping_kwargs)
    except Exception as error:
        log_fn(f"Server SLP probe failed ({type(error).__name__}); skipping auth until server responds.")
        raise ConnectionError(f"SLP probe failed ({type(error).__name__})") from error
    modinfo = slp.get("modinfo") if isinstance(slp, dict) else None
    mods = modinfo.get("mods") if isinstance(modinfo, dict) else None
    if isinstance(mods, dict) and mods:
        save_cached(mods)
        return dict(mods), False
    if client_mods:
        return dict(client_mods), True
    return load_cached(), True


async def step_fml_handshake(client: Any, data: bytes, state: str) -> str:
    """Process one FML|HS plugin-channel frame and advance the Forge handshake state."""
    message = parse_fml_handshake(data)
    kind = message.get("type", "handshake_reset")
    if kind == "handshake_reset":
        client._log("FML handshake reset by proxy, re-negotiating...")
        client._reset_fml_state()
        return "HELLO"
    if kind == "server_hello":
        if "override_dimension" in message:
            client._fml_override_dimension = int(message["override_dimension"])
            if client._fml_override_dimension:
                client.dimension = client._fml_override_dimension
        client._log(
            f"FML handshake started (dim {client.dimension}, sending {len(client._handshake_mods)} mods)..."
        )
        channels_to_register = list(client._extra_channels)
        client._announced_channels.update(channels_to_register)
        await client.send_custom_payload("REGISTER", build_fml_register_payload(channels_to_register))
        await client.send_custom_payload("FML|HS", build_fml_client_hello(2))
        await client.send_custom_payload("FML|HS", build_fml_mod_list(client._handshake_mods))
        return "WAITINGSERVERDATA"
    if kind == "mod_list":
        client.server_mods = message["mods"]
        client._update_item_format(client.server_mods)
        if client.server_mods and not client.client_mods and client.server_mods != client._handshake_mods:
            client._save_cached_mod_list(client.server_mods)
        client._log(
            f"FML server mod list received ({len(client.server_mods)} mods), "
            "receiving item registry (may take 30-90s on large modpacks)..."
        )
        await client.send_custom_payload("FML|HS", build_fml_handshake_ack(2))
        return "WAITINGSERVERCOMPLETE"
    if kind == "mod_id_data":
        client.inventory.update_item_registry(extract_item_registry(message["mod_ids"]))
        client._log(
            f"FML item registry loaded ({len(client.inventory.item_registry)} items), finalizing join..."
        )
        await client.send_custom_payload("FML|HS", build_fml_handshake_ack(3))
        return "PENDINGCOMPLETE"
    if kind == "handshake_ack":
        if message["phase"] == 2:
            await client.send_custom_payload("FML|HS", build_fml_handshake_ack(4))
            return "COMPLETE"
        if message["phase"] == 3:
            await client.send_custom_payload("FML|HS", build_fml_handshake_ack(5))
            return "DONE"
    return state


__all__ = [
    "_configure_socket",
    "abort_stream",
    "compute_mod_diff",
    "invalidate_fml_mod_cache",
    "load_fml_mod_cache",
    "mod_cache_path",
    "ping_minecraft_server",
    "probe_slp_mods",
    "query_fml_mod_list",
    "save_fml_mod_cache",
    "step_fml_handshake",
]
