"""Web authentication, session check, password change, and logout routes."""

from __future__ import annotations

import asyncio
import hmac
from typing import Optional

from aiohttp import web

from ..config import TOKEN_LIFETIME, _token_digest
from ..context import (
    _AUTH_RATE_LIMIT_ERROR,
    AppContext,
    _client_ip,
    _is_https,
    _request_token,
)


def register_routes(app: web.Application, ctx: AppContext) -> None:
    config_mgr = ctx.config_mgr

    def _auth_response(request: web.Request, token: str) -> web.Response:
        response = web.json_response(
            {
                "success": True,
                "token": token,
                "must_change_password": bool(config_mgr.data.get("must_change_password", False)),
            },
            headers={"Cache-Control": "no-store"},
        )
        response.set_cookie(
            "mcc_token",
            token,
            max_age=TOKEN_LIFETIME,
            httponly=True,
            samesite="Lax",
            secure=_is_https(request),
            path="/",
        )
        return response

    async def _verify_web_password(request: web.Request, password: str) -> Optional[web.Response]:
        valid = await ctx.auth_failures.verify(_client_ip(request), config_mgr.verify_password, password)
        if valid is None:
            return web.json_response({"success": False, "error": _AUTH_RATE_LIMIT_ERROR}, status=429)
        if not valid:
            return web.json_response({"success": False, "error": "密码错误"}, status=401)
        return None

    async def handle_auth_check(request: web.Request) -> web.Response:
        headers = {"Cache-Control": "no-store"}
        if not ctx.check_auth(request):
            return web.json_response({"authenticated": False}, status=401, headers=headers)
        return web.json_response(
            {
                "authenticated": True,
                "must_change_password": bool(config_mgr.data.get("must_change_password", False)),
            },
            headers=headers,
        )

    async def handle_auth(request: web.Request) -> web.Response:
        if (csrf_err := ctx.check_csrf(request)) is not None:
            return csrf_err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        password = body.get("password", "")
        if not isinstance(password, str):
            return web.json_response({"success": False, "error": "Invalid password format"}, status=400)
        password_hash = config_mgr.data.get("password_hash", "")
        error = await _verify_web_password(request, password)
        if error is not None:
            ctx.audit(
                "auth.login",
                ok=False,
                summary=f"Failed login from {_client_ip(request)}",
                detail={"status": error.status},
            )
            return error
        token = config_mgr.create_token(expected_password_hash=password_hash)
        if token is None:
            ctx.audit("auth.login", ok=False, summary="Login invalidated by concurrent password change")
            return web.json_response({"success": False, "error": "Password changed; sign in again"}, status=401)
        ctx.audit("auth.login", ok=True, summary=f"Console login from {_client_ip(request)}")
        return _auth_response(request, token)

    async def handle_auth_password(request: web.Request) -> web.Response:
        if (auth_err := ctx.require_auth(request, csrf=True)) is not None:
            return auth_err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        current = body.get("current_password")
        new = body.get("new_password")
        if not isinstance(current, str):
            return web.json_response({"error": "current_password must be a string"}, status=400)
        if not isinstance(new, str) or not 8 <= len(new) <= 128:
            return web.json_response({"error": "new_password must be 8–128 characters"}, status=400)

        password_hash = config_mgr.data.get("password_hash", "")
        error = await _verify_web_password(request, current)
        if error is not None:
            return error
        async with ctx.password_change_lock:
            if not ctx.check_auth(request):
                return web.json_response({"error": "Unauthorized"}, status=401)
            try:
                changed = await asyncio.to_thread(
                    config_mgr.set_password, new, expected_password_hash=password_hash
                )
            except UnicodeError:
                return web.json_response({"error": "Invalid new_password encoding"}, status=400)
            if not changed:
                return web.json_response({"error": "Password changed; sign in again"}, status=401)
            token = config_mgr.create_token()
            assert token is not None
            for session in ctx.ws_clients.values():
                if not config_mgr.validate_token(session.token):
                    session.close(4401, b"Password changed")
        ctx.audit("auth.password_change", ok=True, summary=f"Console password updated from {_client_ip(request)}")
        return _auth_response(request, token)

    async def handle_logout(request: web.Request) -> web.Response:
        if (csrf_err := ctx.check_csrf(request)) is not None:
            return csrf_err
        token = _request_token(request)
        if token and not config_mgr.revoke_token(token):
            resp = web.json_response({"success": False, "error": "Unauthorized"}, status=401)
        else:
            resp = web.json_response({"success": True})
            ctx.audit("auth.logout", ok=True, summary=f"Console logout from {_client_ip(request)}")
        if token:
            digest = _token_digest(token)
            for session in ctx.ws_clients.values():
                if hmac.compare_digest(session.token_hash, digest):
                    session.close(4401, b"Logged out")
        resp.del_cookie("mcc_token", path="/")
        return resp

    app.router.add_post("/api/auth", handle_auth)
    app.router.add_get("/api/auth/check", handle_auth_check)
    app.router.add_post("/api/auth/password", handle_auth_password)
    app.router.add_post("/api/auth/logout", handle_logout)
    app.router.add_post("/api/logout", handle_logout)
