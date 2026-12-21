"""Pure-Python Minecraft player skin head extractor & cached avatar fetcher.

Supports:
- Microsoft accounts (official Mojang sessionserver + textures.minecraft.net)
- Yggdrasil / Authlib-Injector skin sites (e.g. LittleSkin / Blessing Skin)
- Offline accounts return None (UI retains default pixel SVG; zero network I/O)

Zero extra third-party dependencies: PNG decoding/encoding uses stdlib `zlib` + `struct`.
Handles classic 1.7.10 (64x32), modern (64x64), and HD skins (128x128..1024x1024),
compositing face + Minecraft 9:8 outer hat/hair overlay into a crisp ~1-2 KiB PNG.
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import suppress
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import struct
import tempfile
import time
from typing import Any
from urllib.parse import urljoin, urlsplit
from uuid import UUID
import zlib

import aiohttp

from .auth import _authlib_base, _discover_authlib, get_auth_proxy

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_PNG_DIM = 2048
_MAX_PNG_RAW_BYTES = 32 * 1024 * 1024
_MAX_SKIN_DOWNLOAD_BYTES = 2 * 1024 * 1024
_MAX_JSON_DOWNLOAD_BYTES = 256 * 1024
_HTTP_TIMEOUT_SECONDS = 8.0
_MAX_REDIRECTS = 3

_AVATAR_POSITIVE_TTL = 21600.0  # 6 hours
_AVATAR_NEGATIVE_TTL = 300.0    # 5 minutes

_MC_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,16}$")
_MOJANG_PROFILE_API = "https://api.mojang.com/users/profiles/minecraft"
_MOJANG_SESSION_API = "https://sessionserver.mojang.com/session/minecraft/profile"

# Adam7 interlace pass parameters: (x_start, y_start, x_step, y_step)
_ADAM7_PASSES: tuple[tuple[int, int, int, int], ...] = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)

_SAMPLES_PER_PIXEL: dict[int, int] = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_VALID_BIT_DEPTHS: dict[int, tuple[int, ...]] = {
    0: (1, 2, 4, 8, 16),
    2: (8, 16),
    3: (1, 2, 4, 8),
    4: (8, 16),
    6: (8, 16),
}


# ---------------------------------------------------------------------------
# Pure-Python PNG Codec (stdlib only, zero Pillow dependency)
# ---------------------------------------------------------------------------


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_scanlines(raw: memoryview, width: int, height: int, bpp: int, stride: int) -> tuple[bytearray, int]:
    """Unfilter `height` scanlines starting at `raw[0]`, returning (pixels, bytes_consumed)."""
    expected = height * (1 + stride)
    if len(raw) < expected:
        raise ValueError("Truncated PNG image data")
    out = bytearray(height * stride)
    pos = 0
    for y in range(height):
        flt = raw[pos]
        pos += 1
        row_start = y * stride
        prev_start = (y - 1) * stride
        if flt == 0:
            out[row_start : row_start + stride] = raw[pos : pos + stride]
        elif flt == 1:
            for i in range(stride):
                left = out[row_start + i - bpp] if i >= bpp else 0
                out[row_start + i] = (raw[pos + i] + left) & 0xFF
        elif flt == 2:
            if y == 0:
                out[row_start : row_start + stride] = raw[pos : pos + stride]
            else:
                for i in range(stride):
                    out[row_start + i] = (raw[pos + i] + out[prev_start + i]) & 0xFF
        elif flt == 3:
            for i in range(stride):
                left = out[row_start + i - bpp] if i >= bpp else 0
                up = out[prev_start + i] if y > 0 else 0
                out[row_start + i] = (raw[pos + i] + ((left + up) >> 1)) & 0xFF
        elif flt == 4:
            for i in range(stride):
                left = out[row_start + i - bpp] if i >= bpp else 0
                up = out[prev_start + i] if y > 0 else 0
                up_left = out[prev_start + i - bpp] if (y > 0 and i >= bpp) else 0
                out[row_start + i] = (raw[pos + i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            raise ValueError(f"Unsupported PNG filter type: {flt}")
        pos += stride
    return out, pos


def _unpack_row_rgba(
    row: memoryview,
    width: int,
    color_type: int,
    bit_depth: int,
    palette: bytes,
    trns: bytes,
) -> bytearray:
    """Convert one unfiltered scanline of `width` pixels into RGBA8."""
    out = bytearray(width * 4)
    if color_type == 6 and bit_depth == 8:
        out[:] = row[: width * 4]
        return out
    if color_type == 2 and bit_depth == 8:
        trns_rgb = (
            (struct.unpack(">HHH", trns)[0] & 0xFF, struct.unpack(">HHH", trns)[1] & 0xFF, struct.unpack(">HHH", trns)[2] & 0xFF)
            if len(trns) == 6
            else None
        )
        for x in range(width):
            r, g, b = row[x * 3], row[x * 3 + 1], row[x * 3 + 2]
            a = 0 if (trns_rgb is not None and (r, g, b) == trns_rgb) else 255
            o = x * 4
            out[o] = r
            out[o + 1] = g
            out[o + 2] = b
            out[o + 3] = a
        return out
    if color_type == 3:
        if not palette or len(palette) % 3 != 0:
            raise ValueError("Indexed PNG missing valid PLTE chunk")
        num_colors = len(palette) // 3
        mask = (1 << bit_depth) - 1
        per_byte = 8 // bit_depth
        for x in range(width):
            byte_val = row[x // per_byte]
            shift = 8 - bit_depth * ((x % per_byte) + 1)
            idx = (byte_val >> shift) & mask
            if idx >= num_colors:
                idx = 0
            p = idx * 3
            o = x * 4
            out[o] = palette[p]
            out[o + 1] = palette[p + 1]
            out[o + 2] = palette[p + 2]
            out[o + 3] = trns[idx] if idx < len(trns) else 255
        return out
    if color_type == 0:
        trns_gray = struct.unpack(">H", trns)[0] if len(trns) == 2 else None
        if bit_depth == 16:
            for x in range(width):
                raw_val = (row[x * 2] << 8) | row[x * 2 + 1]
                v = raw_val >> 8
                a = 0 if (trns_gray is not None and raw_val == trns_gray) else 255
                o = x * 4
                out[o] = out[o + 1] = out[o + 2] = v
                out[o + 3] = a
        else:
            mask = (1 << bit_depth) - 1
            per_byte = 8 // bit_depth
            for x in range(width):
                shift = 8 - bit_depth * ((x % per_byte) + 1)
                raw_val = (row[x // per_byte] >> shift) & mask
                v = raw_val if bit_depth == 8 else (raw_val * 255) // mask
                a = 0 if (trns_gray is not None and raw_val == trns_gray) else 255
                o = x * 4
                out[o] = out[o + 1] = out[o + 2] = v
                out[o + 3] = a
        return out
    if color_type == 4:
        step = 4 if bit_depth == 16 else 2
        alpha_off = 2 if bit_depth == 16 else 1
        for x in range(width):
            v = row[x * step]
            a = row[x * step + alpha_off]
            o = x * 4
            out[o] = out[o + 1] = out[o + 2] = v
            out[o + 3] = a
        return out
    if color_type == 2 and bit_depth == 16:
        trns_rgb16 = struct.unpack(">HHH", trns) if len(trns) == 6 else None
        for x in range(width):
            r16, g16, b16 = struct.unpack_from(">HHH", row, x * 6)
            a = 0 if (trns_rgb16 is not None and (r16, g16, b16) == trns_rgb16) else 255
            o = x * 4
            out[o] = r16 >> 8
            out[o + 1] = g16 >> 8
            out[o + 2] = b16 >> 8
            out[o + 3] = a
        return out
    if color_type == 6 and bit_depth == 16:
        for x in range(width):
            o = x * 4
            out[o] = row[x * 8]
            out[o + 1] = row[x * 8 + 2]
            out[o + 2] = row[x * 8 + 4]
            out[o + 3] = row[x * 8 + 6]
        return out
    raise ValueError(f"Unsupported PNG format: color_type={color_type}, bit_depth={bit_depth}")


def decode_png_rgba(data: bytes) -> tuple[int, int, bytearray]:
    """Decode a PNG byte buffer into `(width, height, rgba8_bytearray)`."""
    if len(data) < 33 or data[:8] != _PNG_SIGNATURE:
        raise ValueError("Not a valid PNG image")

    pos = 8
    width = height = bit_depth = color_type = interlace = -1
    palette = b""
    trns = b""
    idat_parts: list[bytes] = []

    while pos + 12 <= len(data):
        length, ctype = struct.unpack_from(">I4s", data, pos)
        pos += 8
        if pos + length + 4 > len(data):
            raise ValueError("Truncated PNG chunk")
        chunk_data = data[pos : pos + length]
        pos += length + 4  # skip chunk data + CRC

        if ctype == b"IHDR":
            if length != 13:
                raise ValueError("Invalid IHDR length")
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(">IIBBBBB", chunk_data)
            if not (1 <= width <= _MAX_PNG_DIM and 1 <= height <= _MAX_PNG_DIM):
                raise ValueError(f"PNG dimensions out of range: {width}x{height}")
            if comp != 0 or flt != 0 or interlace not in (0, 1):
                raise ValueError("Unsupported PNG compression, filter, or interlace method")
            if color_type not in _VALID_BIT_DEPTHS or bit_depth not in _VALID_BIT_DEPTHS[color_type]:
                raise ValueError(f"Invalid PNG color_type={color_type} bit_depth={bit_depth}")
        elif ctype == b"PLTE":
            palette = chunk_data
        elif ctype == b"tRNS":
            trns = chunk_data
        elif ctype == b"IDAT":
            idat_parts.append(chunk_data)
        elif ctype == b"IEND":
            break

    if width <= 0 or height <= 0 or not idat_parts:
        raise ValueError("Incomplete PNG data")

    samples = _SAMPLES_PER_PIXEL[color_type]
    bpp = max(1, (samples * bit_depth + 7) // 8)
    decomp = zlib.decompressobj()
    try:
        raw = decomp.decompress(b"".join(idat_parts), _MAX_PNG_RAW_BYTES + 1)
    except zlib.error as exc:
        raise ValueError("Corrupt PNG zlib stream") from exc
    if len(raw) > _MAX_PNG_RAW_BYTES or decomp.unconsumed_tail:
        raise ValueError("PNG decompressed stream exceeds safety limit")

    raw_view = memoryview(raw)
    rgba = bytearray(width * height * 4)

    if interlace == 0:
        stride = (width * samples * bit_depth + 7) // 8
        unfiltered, _ = _unfilter_scanlines(raw_view, width, height, bpp, stride)
        uview = memoryview(unfiltered)
        for y in range(height):
            row_rgba = _unpack_row_rgba(
                uview[y * stride : (y + 1) * stride], width, color_type, bit_depth, palette, trns
            )
            rgba[y * width * 4 : (y + 1) * width * 4] = row_rgba
    else:
        offset = 0
        for x0, y0, xstep, ystep in _ADAM7_PASSES:
            pw = (width - x0 + xstep - 1) // xstep
            ph = (height - y0 + ystep - 1) // ystep
            if pw <= 0 or ph <= 0:
                continue
            stride = (pw * samples * bit_depth + 7) // 8
            unfiltered, consumed = _unfilter_scanlines(raw_view[offset:], pw, ph, bpp, stride)
            offset += consumed
            uview = memoryview(unfiltered)
            for py in range(ph):
                row_rgba = _unpack_row_rgba(
                    uview[py * stride : (py + 1) * stride], pw, color_type, bit_depth, palette, trns
                )
                dy = y0 + py * ystep
                for px in range(pw):
                    dx = x0 + px * xstep
                    dst = (dy * width + dx) * 4
                    src = px * 4
                    rgba[dst : dst + 4] = row_rgba[src : src + 4]

    return width, height, rgba


def _png_chunk(ctype: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(ctype)
    crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)


def encode_png_rgba(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    """Encode an RGBA8 buffer into a compact PNG file."""
    if len(rgba) != width * height * 4:
        raise ValueError("RGBA buffer size mismatch")
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row_bytes = width * 4
    scanlines = bytearray(height * (1 + row_bytes))
    for y in range(height):
        dst = y * (1 + row_bytes)
        scanlines[dst] = 0  # filter=None
        src = y * row_bytes
        scanlines[dst + 1 : dst + 1 + row_bytes] = rgba[src : src + row_bytes]
    compressed = zlib.compress(bytes(scanlines), level=6)
    return (
        _PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


# ---------------------------------------------------------------------------
# Minecraft Skin Head + 9:8 Hat Layer Extractor
# ---------------------------------------------------------------------------


def _crop_region(
    rgba: bytearray, img_w: int, rx: int, ry: int, size: int
) -> bytearray:
    out = bytearray(size * size * 4)
    for y in range(size):
        src = ((ry + y) * img_w + rx) * 4
        dst = y * size * 4
        out[dst : dst + size * 4] = rgba[src : src + size * 4]
    return out


def _sample_pixel(buf: bytearray, src_dim: int, dst_x: int, dst_y: int, dst_dim: int) -> tuple[int, int, int, int]:
    """Sample a square RGBA region into a target square (nearest-neighbor for pixel art, box average for HD)."""
    if src_dim <= dst_dim:
        sx = (dst_x * src_dim) // dst_dim
        sy = (dst_y * src_dim) // dst_dim
        idx = (sy * src_dim + sx) * 4
        return buf[idx], buf[idx + 1], buf[idx + 2], buf[idx + 3]

    # Box-filter downsampling for ultra-HD skins (e.g. 512x512 -> 32x32)
    x0 = (dst_x * src_dim) // dst_dim
    x1 = max(x0 + 1, ((dst_x + 1) * src_dim) // dst_dim)
    y0 = (dst_y * src_dim) // dst_dim
    y1 = max(y0 + 1, ((dst_y + 1) * src_dim) // dst_dim)
    r_sum = g_sum = b_sum = a_sum = weight_sum = count = 0
    for sy in range(y0, y1):
        row = sy * src_dim
        for sx in range(x0, x1):
            idx = (row + sx) * 4
            a = buf[idx + 3]
            a_sum += a
            r_sum += buf[idx] * a
            g_sum += buf[idx + 1] * a
            b_sum += buf[idx + 2] * a
            weight_sum += a
            count += 1
    avg_a = a_sum // count if count else 0
    if weight_sum == 0:
        return 0, 0, 0, 0
    return r_sum // weight_sum, g_sum // weight_sum, b_sum // weight_sum, avg_a


def _hat_layer_visible(hat: bytearray, dim: int) -> bool:
    """Return True if hat region has real overlay pixels (skipping empty or solid-fill 1.7.10 RGB artifacts)."""
    total = dim * dim
    any_visible = False
    all_opaque = True
    first_rgb: tuple[int, int, int] | None = None
    all_same_rgb = True
    for i in range(0, total * 4, 4):
        a = hat[i + 3]
        if a > 0:
            any_visible = True
        if a < 255:
            all_opaque = False
        rgb = (hat[i], hat[i + 1], hat[i + 2])
        if first_rgb is None:
            first_rgb = rgb
        elif rgb != first_rgb:
            all_same_rgb = False
    if not any_visible:
        return False
    if all_opaque and all_same_rgb:
        return False
    return True


def _blend_over(dst: bytearray, offset: int, sr: int, sg: int, sb: int, sa: int) -> None:
    if sa <= 0:
        return
    if sa >= 255 or dst[offset + 3] == 0:
        dst[offset] = sr
        dst[offset + 1] = sg
        dst[offset + 2] = sb
        dst[offset + 3] = sa
        return
    da = dst[offset + 3]
    inv_sa = 255 - sa
    out_a = sa + (da * inv_sa + 127) // 255
    if out_a <= 0:
        return
    dst[offset] = (sr * sa + dst[offset] * da * inv_sa // 255) // out_a
    dst[offset + 1] = (sg * sa + dst[offset + 1] * da * inv_sa // 255) // out_a
    dst[offset + 2] = (sb * sa + dst[offset + 2] * da * inv_sa // 255) // out_a
    dst[offset + 3] = out_a


def extract_skin_head_png(skin_png_bytes: bytes) -> bytes:
    """Extract a crisp launcher-style player head PNG (face + 9:8 hat layer) from a Minecraft skin PNG."""
    width, height, rgba = decode_png_rgba(skin_png_bytes)
    scale = width // 64
    if scale < 1 or width < 64 or height < 32 or (48 * scale) > width or (16 * scale) > height:
        raise ValueError(f"Invalid Minecraft skin dimensions: {width}x{height}")

    face_dim = 8 * scale
    face = _crop_region(rgba, width, 8 * scale, 8 * scale, face_dim)
    hat = _crop_region(rgba, width, 40 * scale, 8 * scale, face_dim)
    has_hat = _hat_layer_visible(hat, face_dim)

    if has_hat:
        # Minecraft ModelBiped exact 9:8 ratio: 32x32 inner face centered inside 36x36 outer hat layer
        out_dim = 36
        face_out = 32
        pad = 2
        canvas = bytearray(out_dim * out_dim * 4)
        for y in range(face_out):
            for x in range(face_out):
                r, g, b, _a = _sample_pixel(face, face_dim, x, y, face_out)
                dst = ((y + pad) * out_dim + (x + pad)) * 4
                canvas[dst] = r
                canvas[dst + 1] = g
                canvas[dst + 2] = b
                canvas[dst + 3] = 255
        for y in range(out_dim):
            for x in range(out_dim):
                r, g, b, a = _sample_pixel(hat, face_dim, x, y, out_dim)
                if a > 0:
                    _blend_over(canvas, (y * out_dim + x) * 4, r, g, b, a)
        return encode_png_rgba(out_dim, out_dim, canvas)

    # Flat-face skin with no hat overlay: render full-bleed 32x32 crisp face
    out_dim = 32
    canvas = bytearray(out_dim * out_dim * 4)
    for y in range(out_dim):
        for x in range(out_dim):
            r, g, b, _a = _sample_pixel(face, face_dim, x, y, out_dim)
            dst = (y * out_dim + x) * 4
            canvas[dst] = r
            canvas[dst + 1] = g
            canvas[dst + 2] = b
            canvas[dst + 3] = 255
    return encode_png_rgba(out_dim, out_dim, canvas)


# ---------------------------------------------------------------------------
# Upstream Skin Fetcher & Disk Cache Service
# ---------------------------------------------------------------------------


def _normalize_uuid_hex(value: str | None) -> str:
    if not value or not isinstance(value, str):
        return ""
    try:
        return UUID(value.strip()).hex
    except (ValueError, AttributeError):
        return ""


def _read_ms_token_uuid(inst_dir: str) -> str:
    if not inst_dir:
        return ""
    token_path = Path(inst_dir) / "ms_token.json"
    try:
        raw = json.loads(token_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return _normalize_uuid_hex(raw.get("uuid"))
    except (OSError, ValueError):
        pass
    return ""


def _parse_textures_skin_url(profile: Any) -> str:
    if not isinstance(profile, dict):
        return ""
    props = profile.get("properties")
    if not isinstance(props, list):
        return ""
    for prop in props:
        if not isinstance(prop, dict) or prop.get("name") != "textures":
            continue
        val = prop.get("value")
        if not isinstance(val, str) or not val:
            continue
        try:
            padded = val + "=" * (-len(val) % 4)
            decoded = json.loads(base64.b64decode(padded).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        skin = decoded.get("textures", {}).get("SKIN") if isinstance(decoded, dict) else None
        url = skin.get("url") if isinstance(skin, dict) else None
        if isinstance(url, str) and url.strip():
            return url.strip()
    return ""


def _is_public_ip(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
        return addr.is_global
    except ValueError:
        return False


async def _validate_external_url(
    url: str,
    *,
    allowed_hosts: tuple[str, ...] | None = None,
    trusted_host: str = "",
) -> str:
    """Validate an HTTP(S) URL and reject SSRF targets (private/loopback/link-local IPs)."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Invalid URL scheme or host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Credentials in URL are not allowed")
    host = parts.hostname.lower().rstrip(".")
    if allowed_hosts is not None:
        if host not in allowed_hosts:
            raise ValueError(f"Host {host!r} is not in allowlist")
        if parts.scheme == "http" and host == "textures.minecraft.net":
            return parts._replace(scheme="https").geturl()
        return url.strip()

    # For Yggdrasil skin URLs: allow same host as admin-configured authlib server;
    # otherwise require globally routable IP (blocks SSRF to 127.0.0.1 / 169.254.x.x / RFC1918).
    if trusted_host and host == trusted_host.lower().rstrip("."):
        return url.strip()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise ValueError("Private/local texture host rejected")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise ValueError("Non-global IP texture host rejected")
        return url.strip()
    except ValueError as exc:
        if "rejected" in str(exc):
            raise
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve texture host {host}") from exc
    if not infos:
        raise ValueError(f"No DNS records for texture host {host}")
    for info in infos:
        ip_str = info[4][0]
        if not _is_public_ip(ip_str):
            raise ValueError(f"Texture host {host} resolved to non-global IP")
    return url.strip()


async def _safe_http_get_bytes(
    client: aiohttp.ClientSession,
    url: str,
    *,
    max_bytes: int,
    allowed_hosts: tuple[str, ...] | None = None,
    trusted_host: str = "",
) -> tuple[int, bytes]:
    proxy = get_auth_proxy()
    current = await _validate_external_url(url, allowed_hosts=allowed_hosts, trusted_host=trusted_host)
    for _ in range(_MAX_REDIRECTS + 1):
        req_kw: dict[str, Any] = {"allow_redirects": False, "raise_for_status": False}
        if proxy:
            req_kw["proxy"] = proxy
        async with client.get(current, **req_kw) as resp:
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location", "").strip()
                if not loc:
                    return resp.status, b""
                current = await _validate_external_url(
                    urljoin(current, loc), allowed_hosts=allowed_hosts, trusted_host=trusted_host
                )
                continue
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.content.iter_chunked(16384):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Response exceeds maximum allowed byte size")
                chunks.append(chunk)
            return resp.status, b"".join(chunks)
    raise ValueError("Too many redirects")


async def _safe_http_post_json(
    client: aiohttp.ClientSession,
    url: str,
    payload: Any,
    *,
    trusted_host: str = "",
) -> tuple[int, Any]:
    proxy = get_auth_proxy()
    validated = await _validate_external_url(url, trusted_host=trusted_host)
    req_kw: dict[str, Any] = {"allow_redirects": False, "raise_for_status": False, "json": payload}
    if proxy:
        req_kw["proxy"] = proxy
    async with client.post(validated, **req_kw) as resp:
        raw = await resp.content.read(_MAX_JSON_DOWNLOAD_BYTES + 1)
        if len(raw) > _MAX_JSON_DOWNLOAD_BYTES:
            raise ValueError("JSON response too large")
        try:
            return resp.status, json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return resp.status, None


async def fetch_skin_head_for_account(
    *,
    account_type: str,
    player: str,
    player_uuid: str = "",
    auth_server_url: str = "",
    inst_dir: str = "",
    session: aiohttp.ClientSession | None = None,
) -> bytes | None:
    """Fetch player's skin PNG from Mojang or Yggdrasil skin site and return cropped head PNG."""
    mode = (account_type or "").strip().lower()
    if mode not in ("microsoft", "yggdrasil"):
        return None

    uuid_hex = _normalize_uuid_hex(player_uuid)
    if not uuid_hex and mode == "microsoft":
        uuid_hex = _read_ms_token_uuid(inst_dir)

    clean_player = (player or "").strip()

    async def _run(client: aiohttp.ClientSession) -> bytes | None:
        resolved_uuid = uuid_hex
        if mode == "microsoft":
            if not resolved_uuid:
                if not _MC_USERNAME_RE.fullmatch(clean_player):
                    return None
                st, raw = await _safe_http_get_bytes(
                    client,
                    f"{_MOJANG_PROFILE_API}/{clean_player}",
                    max_bytes=_MAX_JSON_DOWNLOAD_BYTES,
                    allowed_hosts=("api.mojang.com",),
                )
                if st != 200:
                    return None
                try:
                    resolved_uuid = _normalize_uuid_hex(json.loads(raw.decode("utf-8")).get("id"))
                except (ValueError, UnicodeDecodeError, AttributeError):
                    return None
            if not resolved_uuid:
                return None

            st, raw = await _safe_http_get_bytes(
                client,
                f"{_MOJANG_SESSION_API}/{resolved_uuid}",
                max_bytes=_MAX_JSON_DOWNLOAD_BYTES,
                allowed_hosts=("sessionserver.mojang.com",),
            )
            if st != 200:
                return None
            try:
                skin_url = _parse_textures_skin_url(json.loads(raw.decode("utf-8")))
            except (ValueError, UnicodeDecodeError):
                return None
            if not skin_url:
                return None

            st_img, skin_bytes = await _safe_http_get_bytes(
                client,
                skin_url,
                max_bytes=_MAX_SKIN_DOWNLOAD_BYTES,
                allowed_hosts=("textures.minecraft.net",),
            )
            if st_img != 200 or not skin_bytes:
                return None
            return extract_skin_head_png(skin_bytes)

        # Yggdrasil / Authlib-Injector skin site
        if not auth_server_url.strip():
            return None
        base = _authlib_base(auth_server_url)
        api_base = await _discover_authlib(client, base)
        api_host = (urlsplit(api_base).hostname or "").lower()

        if not resolved_uuid:
            # Skip email addresses (before first login Yggdrasil login may be user@example.com)
            if not clean_player or "@" in clean_player or len(clean_player) > 32:
                return None
            st, body = await _safe_http_post_json(
                client,
                f"{api_base}/api/profiles/minecraft",
                [clean_player],
                trusted_host=api_host,
            )
            if st == 200 and isinstance(body, list) and body:
                first = body[0]
                if isinstance(first, dict):
                    resolved_uuid = _normalize_uuid_hex(first.get("id"))
        if not resolved_uuid:
            return None

        st, raw = await _safe_http_get_bytes(
            client,
            f"{api_base}/sessionserver/session/minecraft/profile/{resolved_uuid}",
            max_bytes=_MAX_JSON_DOWNLOAD_BYTES,
            trusted_host=api_host,
        )
        if st != 200:
            return None
        try:
            skin_url = _parse_textures_skin_url(json.loads(raw.decode("utf-8")))
        except (ValueError, UnicodeDecodeError):
            return None
        if not skin_url:
            return None

        st_img, skin_bytes = await _safe_http_get_bytes(
            client,
            skin_url,
            max_bytes=_MAX_SKIN_DOWNLOAD_BYTES,
            trusted_host=api_host,
        )
        if st_img != 200 or not skin_bytes:
            return None
        return extract_skin_head_png(skin_bytes)

    try:
        if session is not None:
            return await _run(session)
        timeout = aiohttp.ClientTimeout(total=_HTTP_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as owned:
            return await _run(owned)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, RuntimeError):
        return None


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fh:
            tmp = Path(fh.name)
            fh.write(data)
            fh.flush()
        os.replace(tmp, path)
    except OSError:
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)


def invalidate_avatar_cache(inst_dir: str) -> None:
    """Remove cached avatar files when an instance's account settings change."""
    if not inst_dir:
        return
    base = Path(inst_dir)
    for name in ("avatar.png", "avatar_meta.json"):
        with suppress(OSError):
            (base / name).unlink(missing_ok=True)


class AvatarService:
    """Per-instance single-flight disk-cached player head avatar service (~0 KiB RAM overhead)."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, inst_id: str) -> asyncio.Lock:
        lock = self._locks.get(inst_id)
        if lock is None:
            lock = self._locks[inst_id] = asyncio.Lock()
        return lock

    @staticmethod
    def compute_cache_key(
        account_type: str, player: str, player_uuid: str, auth_server_url: str, inst_dir: str = ""
    ) -> str:
        mode = (account_type or "").strip().lower()
        uid = _normalize_uuid_hex(player_uuid)
        if not uid and mode == "microsoft":
            uid = _read_ms_token_uuid(inst_dir)
        raw = f"{mode}|{uid}|{(player or '').strip().lower()}|{(auth_server_url or '').strip().rstrip('/').lower()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _read_cached(inst_dir: str, cache_key: str) -> tuple[str, bytes | None, str]:
        """Return `(state, png_bytes, etag)` where state in `('hit', 'neg_hit', 'miss')`."""
        if not inst_dir:
            return "miss", None, ""
        base = Path(inst_dir)
        meta_path = base / "avatar_meta.json"
        png_path = base / "avatar.png"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "miss", None, ""
        if not isinstance(meta, dict) or meta.get("key") != cache_key:
            return "miss", None, ""
        fetched_at = meta.get("fetched_at")
        if not isinstance(fetched_at, (int, float)):
            return "miss", None, ""
        age = time.time() - float(fetched_at)
        status = meta.get("status")
        if status == "ok" and 0 <= age < _AVATAR_POSITIVE_TTL:
            try:
                png = png_path.read_bytes()
                if png.startswith(_PNG_SIGNATURE):
                    etag = str(meta.get("etag") or hashlib.sha256(png).hexdigest()[:16])
                    return "hit", png, etag
            except OSError:
                return "miss", None, ""
        if status == "missing" and 0 <= age < _AVATAR_NEGATIVE_TTL:
            return "neg_hit", None, ""
        return "miss", None, ""

    @staticmethod
    def _write_cache(inst_dir: str, cache_key: str, png: bytes | None) -> str:
        if not inst_dir:
            return hashlib.sha256(png).hexdigest()[:16] if png else ""
        base = Path(inst_dir)
        meta_path = base / "avatar_meta.json"
        png_path = base / "avatar.png"
        if png:
            etag = hashlib.sha256(png).hexdigest()[:16]
            _atomic_write_bytes(png_path, png)
            meta = {"key": cache_key, "status": "ok", "fetched_at": time.time(), "etag": etag}
            _atomic_write_bytes(meta_path, json.dumps(meta).encode("utf-8"))
            return etag
        meta = {"key": cache_key, "status": "missing", "fetched_at": time.time(), "etag": ""}
        _atomic_write_bytes(meta_path, json.dumps(meta).encode("utf-8"))
        return ""

    async def get_avatar_png(
        self,
        *,
        inst_id: str,
        account_type: str,
        player: str,
        player_uuid: str = "",
        auth_server_url: str = "",
        inst_dir: str = "",
        force_refresh: bool = False,
        session: aiohttp.ClientSession | None = None,
    ) -> tuple[bytes | None, str]:
        mode = (account_type or "").strip().lower()
        if mode not in ("microsoft", "yggdrasil"):
            return None, ""

        cache_key = self.compute_cache_key(mode, player, player_uuid, auth_server_url, inst_dir)
        if not force_refresh:
            state, cached_png, etag = await asyncio.to_thread(self._read_cached, inst_dir, cache_key)
            if state == "hit":
                return cached_png, etag
            if state == "neg_hit":
                return None, ""

        async with self._lock_for(inst_id):
            if not force_refresh:
                state, cached_png, etag = await asyncio.to_thread(self._read_cached, inst_dir, cache_key)
                if state == "hit":
                    return cached_png, etag
                if state == "neg_hit":
                    return None, ""

            png = await fetch_skin_head_for_account(
                account_type=mode,
                player=player,
                player_uuid=player_uuid,
                auth_server_url=auth_server_url,
                inst_dir=inst_dir,
                session=session,
            )
            etag = await asyncio.to_thread(self._write_cache, inst_dir, cache_key, png)
            return png, etag
