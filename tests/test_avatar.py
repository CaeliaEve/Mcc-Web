"""Tests for pure-Python Minecraft skin head extractor, SSRF safety, disk cache, and avatar HTTP/RBAC API."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import zlib

from aiohttp.test_utils import AioHTTPTestCase

from mcc_web.config import ConfigManager
from mcc_web.gtnh.avatar import (
    AvatarService,
    _parse_textures_skin_url,
    _png_chunk,
    _validate_external_url,
    decode_png_rgba,
    encode_png_rgba,
    extract_skin_head_png,
    invalidate_avatar_cache,
)
from mcc_web.gtnh.client import GtnhClient
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import create_app


def _make_skin_png(
    width: int = 64,
    height: int = 64,
    *,
    face_rgba: tuple[int, int, int, int] = (200, 150, 110, 255),
    hat_rgba: tuple[int, int, int, int] | None = (30, 120, 240, 255),
    hat_partial: bool = True,
) -> bytes:
    """Create a synthetic Minecraft skin PNG with distinct face and hat pixels."""
    rgba = bytearray(width * height * 4)
    s = width // 64
    # Paint face (8s..16s, 8s..16s)
    for y in range(8 * s, 16 * s):
        for x in range(8 * s, 16 * s):
            i = (y * width + x) * 4
            rgba[i : i + 4] = bytes(face_rgba)
    # Paint hat (40s..48s, 8s..16s)
    if hat_rgba is not None:
        for y in range(8 * s, 16 * s):
            for x in range(40 * s, 48 * s):
                # If partial, only paint top 2*s rows (like bangs/hat) leaving rest transparent
                if hat_partial and y >= 10 * s:
                    continue
                i = (y * width + x) * 4
                rgba[i : i + 4] = bytes(hat_rgba)
    return encode_png_rgba(width, height, rgba)


def _make_indexed_skin_png() -> bytes:
    """Create a 64x32 color_type=3 indexed PNG (PLTE + tRNS) with Paeth/Sub scanline filters."""
    w, h = 64, 32
    # Palette: 0 = transparent, 1 = face beige, 2 = hat emerald
    plte = bytes([0, 0, 0, 210, 160, 120, 40, 220, 90])
    trns = bytes([0, 255, 255])
    grid = bytearray(w * h)
    for y in range(8, 16):
        for x in range(8, 16):
            grid[y * w + x] = 1
    for y in range(8, 10):
        for x in range(40, 48):
            grid[y * w + x] = 2

    # Encode scanlines with Sub filter (1) on even rows and Up filter (2) on odd rows
    scanlines = bytearray()
    prev = bytearray(w)
    for y in range(h):
        row = grid[y * w : (y + 1) * w]
        if y % 2 == 0:
            scanlines.append(1)  # Sub
            for x in range(w):
                left = row[x - 1] if x > 0 else 0
                scanlines.append((row[x] - left) & 0xFF)
        else:
            scanlines.append(2)  # Up
            for x in range(w):
                scanlines.append((row[x] - prev[x]) & 0xFF)
        prev = row
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 3, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"PLTE", plte)
        + _png_chunk(b"tRNS", trns)
        + _png_chunk(b"IDAT", zlib.compress(bytes(scanlines)))
        + _png_chunk(b"IEND", b"")
    )


def _make_rgb_legacy_solid_hat_skin() -> bytes:
    """Create a legacy 64x32 RGB (color_type=2, no alpha) skin where hat is solid opaque black."""
    w, h = 64, 32
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        for x in range(w):
            if 8 <= x < 16 and 8 <= y < 16:
                rows.extend((180, 120, 80))
            else:
                rows.extend((0, 0, 0))  # solid black background including hat region
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(rows)))
        + _png_chunk(b"IEND", b"")
    )


class TestPurePythonSkinHeadExtractor(unittest.TestCase):
    def test_extracts_36x36_face_and_9_to_8_hat_from_64x64_and_64x32(self):
        for dims in ((64, 64), (64, 32), (128, 128), (512, 512)):
            with self.subTest(dims=dims):
                skin = _make_skin_png(
                    dims[0],
                    dims[1],
                    face_rgba=(200, 150, 110, 255),
                    hat_rgba=(30, 120, 240, 255),
                    hat_partial=True,
                )
                head_png = extract_skin_head_png(skin)
                w, h, rgba = decode_png_rgba(head_png)
                self.assertEqual((w, h), (36, 36))
                # Top-left outer brim (0, 0) should be the blue hat pixel
                self.assertEqual(tuple(rgba[0:4]), (30, 120, 240, 255))
                # Lower-center face pixel (18, 26) should be the base face pixel
                idx = (26 * w + 18) * 4
                self.assertEqual(tuple(rgba[idx : idx + 4]), (200, 150, 110, 255))

    def test_indexed_plte_trns_filtered_skin_decodes_cleanly(self):
        skin = _make_indexed_skin_png()
        head_png = extract_skin_head_png(skin)
        w, h, rgba = decode_png_rgba(head_png)
        self.assertEqual((w, h), (36, 36))
        self.assertEqual(tuple(rgba[0:4]), (40, 220, 90, 255))  # emerald hat
        idx = (24 * w + 16) * 4
        self.assertEqual(tuple(rgba[idx : idx + 4]), (210, 160, 120, 255))  # beige face

    def test_legacy_rgb_solid_opaque_hat_is_skipped_for_clean_32x32_face(self):
        skin = _make_rgb_legacy_solid_hat_skin()
        head_png = extract_skin_head_png(skin)
        w, h, rgba = decode_png_rgba(head_png)
        self.assertEqual((w, h), (32, 32))
        self.assertEqual(tuple(rgba[0:4]), (180, 120, 80, 255))

    def test_flat_skin_without_hat_produces_full_bleed_32x32(self):
        skin = _make_skin_png(64, 64, face_rgba=(90, 180, 70, 255), hat_rgba=None)
        head_png = extract_skin_head_png(skin)
        w, h, rgba = decode_png_rgba(head_png)
        self.assertEqual((w, h), (32, 32))
        self.assertEqual(tuple(rgba[0:4]), (90, 180, 70, 255))

    def test_invalid_png_and_small_dimensions_rejected(self):
        with self.assertRaises(ValueError):
            extract_skin_head_png(b"not a png")
        tiny = encode_png_rgba(16, 16, bytes(16 * 16 * 4))
        with self.assertRaises(ValueError):
            extract_skin_head_png(tiny)

    def test_parse_textures_skin_url(self):
        payload = {"textures": {"SKIN": {"url": "http://textures.minecraft.net/texture/deadbeef"}}}
        b64 = base64.b64encode(json.dumps(payload).encode()).decode()
        profile = {"id": "0" * 32, "name": "Steve", "properties": [{"name": "textures", "value": b64}]}
        self.assertEqual(_parse_textures_skin_url(profile), "http://textures.minecraft.net/texture/deadbeef")
        self.assertEqual(_parse_textures_skin_url({"properties": []}), "")


class TestAvatarUrlValidation(unittest.IsolatedAsyncioTestCase):
    async def test_ssrf_and_allowlist_rules(self):
        # Mojang http texture upgraded to https
        upgraded = await _validate_external_url(
            "http://textures.minecraft.net/texture/abc123",
            allowed_hosts=("textures.minecraft.net",),
        )
        self.assertEqual(upgraded, "https://textures.minecraft.net/texture/abc123")

        # Non-allowlisted host blocked for Microsoft
        with self.assertRaises(ValueError):
            await _validate_external_url(
                "https://evil.example/skin.png",
                allowed_hosts=("textures.minecraft.net",),
            )

        # Loopback / link-local / credentials blocked for Yggdrasil external texture URLs
        for bad in (
            "http://127.0.0.1/skin.png",
            "http://169.254.169.254/latest/meta-data",
            "http://localhost/skin.png",
            "https://user:pass@textures.minecraft.net/x.png",
            "file:///etc/passwd",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    await _validate_external_url(bad, trusted_host="littleskin.cn")

        # Admin-configured Yggdrasil host itself is trusted
        ok_self = await _validate_external_url(
            "https://littleskin.cn/textures/abc",
            trusted_host="littleskin.cn",
        )
        self.assertEqual(ok_self, "https://littleskin.cn/textures/abc")


class TestAvatarHttpRbacAndDiskCache(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.password = "AdminPass1234!"
        with patch.dict(os.environ, {"MCC_INITIAL_PASSWORD": self.password}, clear=False):
            self.cfg = ConfigManager(f"{self._tmpdir.name}/web_config.json")
        self.bot_default = GtnhClient(
            server_host="127.0.0.1",
            account_type="microsoft",
            login="MainAlpha",
            mode="afk",
            auto_restart=False,
            query_mod_list=False,
        )
        self.bot_default.player_uuid = "11111111222233334444555566667777"
        self.inst_mgr = MultiInstanceManager(
            base_dir=self._tmpdir.name,
            default_proc_mgr=self.bot_default,
            cfg_manager=self.cfg,
        )
        # Ensure default metadata uses microsoft account_type
        self.inst_mgr.instances_meta["default"]["account_type"] = "microsoft"
        self.inst_mgr.instances_meta["default"]["player"] = "MainAlpha"
        self.inst_mgr.instances_meta["default"]["player_uuid"] = "11111111222233334444555566667777"
        self.inst_mgr._save_meta()

        self.inst_mgr.create_instance(
            instance_id="off_bot",
            name="Offline Bot",
            server_host="127.0.0.1",
            account_type="offline",
            login="SteveOff",
            mode="afk",
        )
        self.inst_mgr.create_instance(
            instance_id="ygg_bot",
            name="SkinSite Bot",
            server_host="127.0.0.1",
            account_type="yggdrasil",
            login="skin@example.com",
            password="secret",
            auth_server_url="https://littleskin.cn/api/yggdrasil",
            mode="afk",
        )
        self.inst_mgr.instances_meta["ygg_bot"]["player"] = "SkinPlayer"
        self.inst_mgr.instances_meta["ygg_bot"]["player_uuid"] = "aaaa1111bbbb2222cccc3333dddd4444"
        self.inst_mgr._save_meta()

        return create_app(self.cfg, self.bot_default, self.inst_mgr)

    async def _login(self, password: str, username: str | None = None) -> dict[str, str]:
        body = {"password": password}
        if username:
            body["username"] = username
        resp = await self.client.post("/api/auth", json=body)
        self.assertEqual(resp.status, 200)
        return {"Authorization": f"Bearer {(await resp.json())['token']}"}

    async def test_avatar_route_offline_cache_etag_yggdrasil_and_rbac(self):
        # 1. Unauthenticated -> 401
        r_unauth = await self.client.get("/api/instances/default/avatar")
        self.assertEqual(r_unauth.status, 401)

        admin_h = await self._login(self.password)
        # Viewer scoped strictly to `default`
        v_resp = await self.client.post(
            "/api/users",
            headers=admin_h,
            json={
                "username": "av_viewer",
                "password": "ViewerPass123!",
                "role": "viewer",
                "allowed_instances": ["default"],
            },
        )
        self.assertEqual(v_resp.status, 201)
        viewer_h = await self._login("ViewerPass123!", username="av_viewer")

        sample_head = extract_skin_head_png(_make_skin_png(64, 64))
        mock_fetch = AsyncMock(return_value=sample_head)

        with patch("mcc_web.gtnh.avatar.fetch_skin_head_for_account", mock_fetch):
            # 2. Offline instance returns 404 with ZERO upstream fetches
            r_off = await self.client.get("/api/instances/off_bot/avatar", headers=admin_h)
            self.assertEqual(r_off.status, 404)
            self.assertEqual(mock_fetch.await_count, 0)

            # 3. Microsoft instance fetches once, writes disk cache, serves PNG + ETag
            r1 = await self.client.get("/api/instances/default/avatar", headers=viewer_h)
            self.assertEqual(r1.status, 200)
            self.assertEqual(r1.content_type, "image/png")
            body1 = await r1.read()
            self.assertEqual(body1, sample_head)
            etag = r1.headers.get("ETag")
            self.assertTrue(etag)
            self.assertEqual(mock_fetch.await_count, 1)
            self.assertTrue((Path(self._tmpdir.name) / "avatar.png").exists())

            # 4. Second request hits disk cache (0 additional upstream fetches)
            r2 = await self.client.get("/api/instances/default/avatar", headers=viewer_h)
            self.assertEqual(r2.status, 200)
            self.assertEqual(await r2.read(), sample_head)
            self.assertEqual(mock_fetch.await_count, 1)

            # 5. Matching If-None-Match returns 304 Not Modified
            r304 = await self.client.get(
                "/api/instances/default/avatar",
                headers={**viewer_h, "If-None-Match": etag},
            )
            self.assertEqual(r304.status, 304)

            # 6. Viewer cannot read unauthorized ygg_bot avatar -> 403
            r_forbid = await self.client.get("/api/instances/ygg_bot/avatar", headers=viewer_h)
            self.assertEqual(r_forbid.status, 403)

            # 7. Admin can read ygg_bot avatar -> 200
            r_ygg = await self.client.get("/api/instances/ygg_bot/avatar", headers=admin_h)
            self.assertEqual(r_ygg.status, 200)
            self.assertEqual(r_ygg.content_type, "image/png")
            self.assertEqual(mock_fetch.await_count, 2)

            # 8. Cache invalidation forces clean re-fetch
            invalidate_avatar_cache(self._tmpdir.name)
            self.assertFalse((Path(self._tmpdir.name) / "avatar.png").exists())
            r_refetch = await self.client.get("/api/instances/default/avatar", headers=admin_h)
            self.assertEqual(r_refetch.status, 200)
            self.assertEqual(mock_fetch.await_count, 3)

        # 9. /api/instances exposes player_uuid so frontend cache-busts on login resolution
        r_list = await self.client.get("/api/instances", headers=admin_h)
        self.assertEqual(r_list.status, 200)
        items = {it["id"]: it for it in await r_list.json()}
        self.assertEqual(items["default"]["player_uuid"], "11111111222233334444555566667777")
        self.assertEqual(items["ygg_bot"]["player_uuid"], "aaaa1111bbbb2222cccc3333dddd4444")


if __name__ == "__main__":
    unittest.main()
