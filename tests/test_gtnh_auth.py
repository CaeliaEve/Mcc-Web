"""Unit tests for Minecraft 1.7.10 authentication (Offline, Yggdrasil, Microsoft)."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import aiohttp
from aiohttp import web
import pytest
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from mcc_web.gtnh import auth as auth_mod
from mcc_web.gtnh.auth import (
    AuthError,
    AuthSession,
    authenticate_from_config,
    authenticate_microsoft,
    authenticate_offline,
    authenticate_yggdrasil,
    encrypt_login_secrets,
    join_minecraft_server,
    minecraft_server_hash,
)


def test_minecraft_server_hash_known_vectors():
    # Official wiki.vg Minecraft 1.7.10 SHA-1 test vectors
    assert minecraft_server_hash("", b"Notch", b"") == "4ed1f46bbe04bc756bcb17c0c7ce3e4632f06a48"
    assert minecraft_server_hash("", b"jeb_", b"") == "-7c9d5b0044c130109a5d7b5fb5c317c02b4e28c1"
    assert minecraft_server_hash("", b"simon", b"") == "88e16a1019277b15d58faf0541e11910eb756f6"


def test_rsa_encrypt_login_secrets():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    pub_der = private_key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    secret = b"\x11" * 16
    token = b"\x22\x33\x44\x55"
    enc_secret, enc_token = encrypt_login_secrets(pub_der, secret, token)
    assert private_key.decrypt(enc_secret, padding.PKCS1v15()) == secret
    assert private_key.decrypt(enc_token, padding.PKCS1v15()) == token


def test_offline_auth_uuid_v3():
    sess = authenticate_offline("Steve")
    assert sess.username == "Steve"
    assert sess.auth_mode == "offline"
    assert sess.access_token == ""
    assert len(sess.uuid) == 32
    assert uuid.UUID(sess.uuid).version == 3
    assert sess.formatted_uuid == str(uuid.UUID(sess.uuid))


def test_yggdrasil_auth_and_session_join_against_local_mock():
    async def _run() -> None:
        join_calls: list[dict] = []

        async def root_handler(request: web.Request) -> web.Response:
            return web.Response(
                text="{}",
                headers={"X-Authlib-Injector-API-Location": "/api/yggdrasil"},
            )

        async def auth_handler(request: web.Request) -> web.Response:
            body = await request.json()
            if body["password"] != "super-secret-pass":
                return web.json_response({"error": "Forbidden"}, status=403)
            return web.json_response(
                {
                    "accessToken": "tok-ygg-12345",
                    "selectedProfile": {
                        "id": "0123456789abcdef0123456789abcdef",
                        "name": "PlayerGTNH",
                    },
                }
            )

        async def join_handler(request: web.Request) -> web.Response:
            join_calls.append(await request.json())
            return web.Response(status=204)

        app = web.Application()
        app.router.add_get("/", root_handler)
        app.router.add_post("/api/yggdrasil/authserver/authenticate", auth_handler)
        app.router.add_post("/api/yggdrasil/sessionserver/session/minecraft/join", join_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        try:
            async with aiohttp.ClientSession() as http:
                sess = await authenticate_yggdrasil("player@example.com", "super-secret-pass", base, session=http)
                assert sess.username == "PlayerGTNH"
                assert sess.uuid == "0123456789abcdef0123456789abcdef"
                assert sess.access_token == "tok-ygg-12345"
                assert "tok-ygg-12345" not in repr(sess)

                await join_minecraft_server(sess, "-7c9d5b00", session=http)
                assert join_calls == [
                    {
                        "accessToken": "tok-ygg-12345",
                        "selectedProfile": "0123456789abcdef0123456789abcdef",
                        "serverId": "-7c9d5b00",
                    }
                ]

                with pytest.raises(AuthError) as exc_info:
                    await authenticate_yggdrasil("player@example.com", "wrong-pass", base, session=http)
                assert "wrong-pass" not in str(exc_info.value)
        finally:
            await runner.cleanup()

    asyncio.run(_run())


def test_microsoft_device_code_and_refresh_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cache_file = tmp_path / "ms_token.json"

    async def _run() -> None:
        prompts: list[tuple[str, str]] = []
        poll_count = 0
        refresh_used = 0

        async def devicecode_handler(request: web.Request) -> web.Response:
            return web.json_response(
                {
                    "device_code": "dev-code-1",
                    "user_code": "ABCD-1234",
                    "verification_uri": "https://microsoft.com/link",
                    "expires_in": 60,
                    "interval": 0.01,
                }
            )

        async def token_handler(request: web.Request) -> web.Response:
            nonlocal poll_count, refresh_used
            form = await request.post()
            if form.get("grant_type") == "refresh_token":
                refresh_used += 1
                return web.json_response({"access_token": "ms-at-refreshed", "refresh_token": "ms-rt-2"})
            poll_count += 1
            if poll_count == 1:
                return web.json_response({"error": "authorization_pending"}, status=400)
            return web.json_response({"access_token": "ms-at-1", "refresh_token": "ms-rt-1"})

        async def xbl_handler(request: web.Request) -> web.Response:
            return web.json_response(
                {"Token": "xbl-tok", "DisplayClaims": {"xui": [{"uhs": "uhs-999"}]}}
            )

        async def xsts_handler(request: web.Request) -> web.Response:
            return web.json_response(
                {"Token": "xsts-tok", "DisplayClaims": {"xui": [{"uhs": "uhs-999"}]}}
            )

        async def mc_login_handler(request: web.Request) -> web.Response:
            return web.json_response({"access_token": "mc-jwt-secret"})

        async def mc_profile_handler(request: web.Request) -> web.Response:
            return web.json_response({"id": "abcdef0123456789abcdef0123456789", "name": "MsPlayer"})

        app = web.Application()
        app.router.add_post("/oauth/devicecode", devicecode_handler)
        app.router.add_post("/oauth/token", token_handler)
        app.router.add_post("/xbl", xbl_handler)
        app.router.add_post("/xsts", xsts_handler)
        app.router.add_post("/mc/authentication/login_with_xbox", mc_login_handler)
        app.router.add_get("/mc/minecraft/profile", mc_profile_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"

        monkeypatch.setattr(auth_mod, "_MS_OAUTH", f"{base}/oauth")
        monkeypatch.setattr(auth_mod, "_MINECRAFT_SERVICES", f"{base}/mc")

        orig_request = auth_mod._request

        async def patched_request(request_fn, url: str, stage: str, **kwargs):
            if url == "https://user.auth.xboxlive.com/user/authenticate":
                url = f"{base}/xbl"
            elif url == "https://xsts.auth.xboxlive.com/xsts/authorize":
                url = f"{base}/xsts"
            return await orig_request(request_fn, url, stage, **kwargs)

        monkeypatch.setattr(auth_mod, "_request", patched_request)

        try:
            async with aiohttp.ClientSession() as http:
                sess1 = await authenticate_microsoft(
                    cache_file,
                    on_auth_prompt=lambda uri, code: prompts.append((uri, code)),
                    session=http,
                    poll_timeout=5.0,
                )
                assert prompts == [("https://microsoft.com/link", "ABCD-1234")]
                assert sess1.username == "MsPlayer"
                assert sess1.auth_mode == "microsoft"
                assert cache_file.exists()
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                assert cached["refresh_token"] == "ms-rt-1"

                # Second call should silently refresh without re-prompting!
                prompts.clear()
                sess2 = await authenticate_from_config(
                    "microsoft",
                    "unused",
                    token_cache_path=cache_file,
                    on_auth_prompt=lambda uri, code: prompts.append((uri, code)),
                    session=http,
                )
                assert prompts == []
                assert refresh_used == 1
                assert sess2.username == "MsPlayer"
                assert json.loads(cache_file.read_text(encoding="utf-8"))["refresh_token"] == "ms-rt-2"
        finally:
            await runner.cleanup()

    asyncio.run(_run())


def test_default_ms_client_id_and_env_override_and_error_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert auth_mod.DEFAULT_MS_CLIENT_ID == "54fd49e4-2103-4044-9603-2b028c814ec3"
    seen_client_ids: list[str] = []

    async def _run() -> None:
        async def devicecode_handler(request: web.Request) -> web.Response:
            form = await request.post()
            seen_client_ids.append(str(form.get("client_id", "")))
            return web.json_response(
                {"error": "unauthorized_client", "error_description": "AADSTS700016: App not found\r\nTrace ID: xyz"},
                status=400,
            )

        app = web.Application()
        app.router.add_post("/oauth/devicecode", devicecode_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setattr(auth_mod, "_MS_OAUTH", f"http://127.0.0.1:{port}/oauth")
        monkeypatch.setenv("MCC_MS_CLIENT_ID", "custom-client-id-1234")
        try:
            async with aiohttp.ClientSession() as http:
                with pytest.raises(AuthError) as exc_info:
                    await authenticate_microsoft(tmp_path / "ms_token.json", session=http)
                assert "AADSTS700016" in str(exc_info.value)
                assert "\n" not in str(exc_info.value)
                assert seen_client_ids == ["custom-client-id-1234"]
        finally:
            await runner.cleanup()

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (429, "HTTP 429"),
        (500, "HTTP 500"),
        (503, "HTTP 503"),
        (aiohttp.ClientConnectionError("connection dropped"), "network/timeout"),
        (asyncio.TimeoutError(), "network/timeout"),
    ],
)
def test_microsoft_refresh_transient_failure_is_retryable(tmp_path, monkeypatch, failure, message):
    cache = tmp_path / "ms_token.json"
    cache.write_text('{"refresh_token": "cached"}', encoding="utf-8")
    http = MagicMock(spec=aiohttp.ClientSession)
    if isinstance(failure, int):
        response = http.post.return_value.__aenter__.return_value
        response.status = failure
        response.json = AsyncMock(return_value={"error_description": "", "error": "unavailable"})
    else:
        http.post.side_effect = failure
    device_sign_in = AsyncMock()
    monkeypatch.setattr(auth_mod, "_device_sign_in", device_sign_in)

    with pytest.raises(AuthError, match=f"Microsoft token refresh.*{message}") as exc:
        asyncio.run(authenticate_microsoft(cache, session=http))

    assert exc.value.retryable
    assert http.post.call_args.kwargs["data"]["grant_type"] == "refresh_token"
    device_sign_in.assert_not_called()
    assert json.loads(cache.read_text(encoding="utf-8"))["refresh_token"] == "cached"


@pytest.mark.parametrize("status", [400, 401])
def test_microsoft_refresh_oauth_rejection_falls_back_to_device_sign_in(tmp_path, monkeypatch, status):
    cache = tmp_path / "ms_token.json"
    cache.write_text('{"refresh_token": "expired"}', encoding="utf-8")
    http = MagicMock(spec=aiohttp.ClientSession)
    response = http.post.return_value.__aenter__.return_value
    response.status = status
    response.json = AsyncMock(return_value={"error": "invalid_grant"})
    device_sign_in = AsyncMock(return_value={"access_token": "new-access", "refresh_token": "new-refresh"})
    minecraft = AsyncMock(return_value=authenticate_offline("Player"))
    monkeypatch.setattr(auth_mod, "_device_sign_in", device_sign_in)
    monkeypatch.setattr(auth_mod, "_minecraft_session", minecraft)

    assert asyncio.run(authenticate_microsoft(cache, session=http)).username == "Player"

    device_sign_in.assert_awaited_once()
    minecraft.assert_awaited_once_with(http, "new-access")
    assert json.loads(cache.read_text(encoding="utf-8"))["refresh_token"] == "new-refresh"


@pytest.mark.parametrize(("status", "body"), [(403, {}), (200, {"refresh_token": "new-refresh"})])
def test_microsoft_refresh_non_oauth_failure_does_not_prompt(tmp_path, monkeypatch, status, body):
    cache = tmp_path / "ms_token.json"
    cache.write_text('{"refresh_token": "cached"}', encoding="utf-8")
    http = MagicMock(spec=aiohttp.ClientSession)
    response = http.post.return_value.__aenter__.return_value
    response.status = status
    response.json = AsyncMock(return_value=body)
    device_sign_in = AsyncMock()
    monkeypatch.setattr(auth_mod, "_device_sign_in", device_sign_in)

    with pytest.raises(AuthError, match="Microsoft token refresh"):
        asyncio.run(authenticate_microsoft(cache, session=http))

    device_sign_in.assert_not_called()


@pytest.mark.parametrize(
    ("account_type", "login", "password", "authlib_server", "match"),
    [
        ("yggdrasil", "Steve", "", "", "Authlib API URL"),
        ("mojang", "Steve", "", "", "Authlib API URL"),
        ("yggdrasil", "Steve", "", "https://auth.example.com", "password"),
        ("yggdrasil", "", "secret", "https://auth.example.com", "login"),
        ("unknown", "Steve", "", "", "Unsupported"),
        ("", "Steve", "", "", "Unsupported"),
    ],
)
def test_non_offline_account_types_never_downgrade_to_offline(
    account_type: str, login: str, password: str, authlib_server: str, match: str
):
    with pytest.raises(AuthError, match=match) as exc:
        asyncio.run(
            authenticate_from_config(
                account_type,
                login,
                password=password,
                authlib_server=authlib_server,
            )
        )
    assert not exc.value.retryable


def test_explicit_offline_account_type_authenticates_offline():
    sess = asyncio.run(authenticate_from_config("offline", "Steve"))
    assert sess.auth_mode == "offline"
    assert sess.username == "Steve"
