"""Web authentication, TOTP 2FA, session check, password change, logout, and RBAC user routes."""

from __future__ import annotations

import asyncio
import hmac
import secrets
import time
from typing import Any, Optional

from aiohttp import web

from ..config import AuthPrincipal, ROOT_USER_ID, TOKEN_LIFETIME, _token_digest
from ..context import (
    _AUTH_RATE_LIMIT_ERROR,
    AppContext,
    _client_ip,
    _is_https,
    _request_token,
)

_MFA_CHALLENGE_TTL = 180.0
_MFA_MAX_CHALLENGES = 256
_MFA_MAX_ATTEMPTS = 5


def register_routes(app: web.Application, ctx: AppContext) -> None:
    config_mgr = ctx.config_mgr

    def _prune_mfa_challenges(now: float) -> None:
        expired = [tok for tok, rec in ctx.mfa_challenges.items() if rec["expires_at"] <= now]
        for tok in expired:
            ctx.mfa_challenges.pop(tok, None)
        if len(ctx.mfa_challenges) > _MFA_MAX_CHALLENGES:
            oldest = sorted(ctx.mfa_challenges.items(), key=lambda item: item[1]["expires_at"])
            for tok, _ in oldest[: len(ctx.mfa_challenges) - _MFA_MAX_CHALLENGES]:
                ctx.mfa_challenges.pop(tok, None)

    def _auth_response(
        request: web.Request,
        token: str,
        principal: Optional[AuthPrincipal] = None,
        *,
        include_profile: bool = True,
    ) -> web.Response:
        if principal is None:
            principal = config_mgr.resolve_token(token)
        must_change = (
            bool(config_mgr.data.get("must_change_password", False))
            if (principal is None or principal.user_id == ROOT_USER_ID)
            else False
        )
        payload: dict[str, Any] = {
            "success": True,
            "token": token,
            "must_change_password": must_change,
        }
        if include_profile:
            payload["multi_user"] = config_mgr.has_multi_users()
            if principal is not None:
                payload["user"] = principal.to_public_dict()
                payload["role"] = principal.role
                payload["username"] = principal.username
        response = web.json_response(payload, headers={"Cache-Control": "no-store"})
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

    async def _verify_credentials(
        request: web.Request, username: Optional[str], password: str
    ) -> tuple[Optional[AuthPrincipal], Optional[web.Response]]:
        result_box: list[Optional[AuthPrincipal]] = [None]

        def _check(u: str, p: str) -> bool:
            principal = config_mgr.authenticate_user(u or None, p)
            result_box[0] = principal
            return principal is not None

        valid = await ctx.auth_failures.verify(_client_ip(request), _check, username or "", password)
        if valid is None:
            return None, web.json_response({"success": False, "error": _AUTH_RATE_LIMIT_ERROR}, status=429)
        if not valid or result_box[0] is None:
            return None, web.json_response({"success": False, "error": "密码错误"}, status=401)
        return result_box[0], None

    async def _verify_user_pw(request: web.Request, user_id: str, password: str) -> Optional[web.Response]:
        valid = await ctx.auth_failures.verify(
            _client_ip(request), config_mgr.verify_user_password, user_id, password
        )
        if valid is None:
            return web.json_response({"success": False, "error": _AUTH_RATE_LIMIT_ERROR}, status=429)
        if not valid:
            return web.json_response({"success": False, "error": "密码错误"}, status=401)
        return None

    async def handle_auth_check(request: web.Request) -> web.Response:
        headers = {"Cache-Control": "no-store"}
        principal = ctx.auth_principal(request)
        if principal is None:
            return web.json_response({"authenticated": False}, status=401, headers=headers)
        must_change = (
            bool(config_mgr.data.get("must_change_password", False))
            if principal.user_id == ROOT_USER_ID
            else False
        )
        return web.json_response(
            {
                "authenticated": True,
                "must_change_password": must_change,
            },
            headers=headers,
        )

    async def handle_auth_me(request: web.Request) -> web.Response:
        headers = {"Cache-Control": "no-store"}
        principal = ctx.auth_principal(request)
        if principal is None:
            return web.json_response(
                {"authenticated": False, "multi_user": config_mgr.has_multi_users()},
                status=401,
                headers=headers,
            )
        must_change = (
            bool(config_mgr.data.get("must_change_password", False))
            if principal.user_id == ROOT_USER_ID
            else False
        )
        return web.json_response(
            {
                "authenticated": True,
                "must_change_password": must_change,
                "multi_user": config_mgr.has_multi_users(),
                "user": principal.to_public_dict(),
                "role": principal.role,
                "username": principal.username,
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
        raw_username = body.get("username")
        if raw_username is not None and not isinstance(raw_username, str):
            return web.json_response({"success": False, "error": "Invalid username format"}, status=400)

        root_password_hash = config_mgr.data.get("password_hash", "")
        principal, error = await _verify_credentials(request, raw_username, password)
        if error is not None or principal is None:
            ctx.audit(
                "auth.login",
                ok=False,
                summary=f"Failed login from {_client_ip(request)}",
                detail={"status": error.status if error else 401},
            )
            return error or web.json_response({"success": False, "error": "密码错误"}, status=401)

        if principal.totp_enabled:
            now = time.monotonic()
            _prune_mfa_challenges(now)
            mfa_token = secrets.token_urlsafe(24)
            ctx.mfa_challenges[mfa_token] = {
                "user_id": principal.user_id,
                "username": principal.username,
                "ip": _client_ip(request),
                "expected_root_hash": root_password_hash if principal.user_id == ROOT_USER_ID else None,
                "expires_at": now + _MFA_CHALLENGE_TTL,
                "attempts": 0,
            }
            return web.json_response(
                {
                    "success": False,
                    "mfa_required": True,
                    "mfa_token": mfa_token,
                    "username": principal.username,
                },
                headers={"Cache-Control": "no-store"},
            )

        expected_hash = root_password_hash if principal.user_id == ROOT_USER_ID else None
        token = config_mgr.create_token(expected_password_hash=expected_hash, user_id=principal.user_id)
        if token is None:
            ctx.audit("auth.login", ok=False, summary="Login invalidated by concurrent password change")
            return web.json_response({"success": False, "error": "Password changed; sign in again"}, status=401)
        ctx.audit(
            "auth.login",
            actor=f"web:{principal.username}" if principal.user_id != ROOT_USER_ID else "web",
            ok=True,
            summary=f"Console login ({principal.username}) from {_client_ip(request)}",
        )
        return _auth_response(request, token, principal, include_profile=True)

    async def handle_auth_totp_verify(request: web.Request) -> web.Response:
        if (csrf_err := ctx.check_csrf(request)) is not None:
            return csrf_err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        mfa_token = body.get("mfa_token")
        code = body.get("code")
        if not isinstance(mfa_token, str) or not mfa_token.strip():
            return web.json_response({"success": False, "error": "mfa_token is required"}, status=400)
        if not isinstance(code, str) or not code.strip():
            return web.json_response({"success": False, "error": "2FA code is required"}, status=400)

        now = time.monotonic()
        _prune_mfa_challenges(now)
        challenge = ctx.mfa_challenges.get(mfa_token)
        if challenge is None or challenge["expires_at"] <= now:
            ctx.mfa_challenges.pop(mfa_token, None)
            return web.json_response(
                {"success": False, "error": "2FA challenge expired; please sign in again"}, status=401
            )

        user_id = str(challenge["user_id"])
        valid = await ctx.auth_failures.verify(
            _client_ip(request), config_mgr.verify_user_totp_or_recovery, user_id, code
        )
        if valid is None:
            return web.json_response({"success": False, "error": _AUTH_RATE_LIMIT_ERROR}, status=429)
        if not valid:
            challenge["attempts"] = int(challenge.get("attempts", 0)) + 1
            if challenge["attempts"] >= _MFA_MAX_ATTEMPTS:
                ctx.mfa_challenges.pop(mfa_token, None)
            ctx.audit("auth.totp_login", ok=False, summary=f"Invalid 2FA code for {challenge['username']}")
            return web.json_response({"success": False, "error": "Invalid or replayed 2FA code"}, status=401)

        ctx.mfa_challenges.pop(mfa_token, None)
        principal = config_mgr.get_principal(user_id)
        if principal is None:
            return web.json_response({"success": False, "error": "Account unavailable"}, status=401)
        token = config_mgr.create_token(
            expected_password_hash=challenge.get("expected_root_hash"), user_id=user_id
        )
        if token is None:
            return web.json_response({"success": False, "error": "Password changed; sign in again"}, status=401)
        ctx.audit(
            "auth.totp_login",
            actor=f"web:{principal.username}" if user_id != ROOT_USER_ID else "web",
            ok=True,
            summary=f"Console 2FA login ({principal.username}) from {_client_ip(request)}",
        )
        return _auth_response(request, token, principal, include_profile=True)

    async def handle_totp_status(request: web.Request) -> web.Response:
        principal = ctx.auth_principal(request)
        if principal is None:
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response(
            {"ok": True, **config_mgr.get_totp_status(principal.user_id), "username": principal.username},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_totp_setup(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        principal = ctx.auth_principal(request)
        assert principal is not None
        setup = config_mgr.begin_totp_setup(principal.user_id)
        if setup is None:
            return web.json_response({"error": "Account unavailable"}, status=404)
        return web.json_response({"ok": True, **setup}, headers={"Cache-Control": "no-store"})

    async def handle_totp_enable(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        principal = ctx.auth_principal(request)
        assert principal is not None
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        password = body.get("password")
        code = body.get("code")
        if not isinstance(password, str) or not password:
            return web.json_response({"error": "password is required"}, status=400)
        if not isinstance(code, str) or not code.strip():
            return web.json_response({"error": "6-digit TOTP code is required"}, status=400)
        if (pw_err := await _verify_user_pw(request, principal.user_id, password)) is not None:
            return pw_err
        recovery_codes = await asyncio.to_thread(config_mgr.enable_totp, principal.user_id, code)
        if recovery_codes is None:
            return web.json_response({"error": "Invalid TOTP code or setup session expired"}, status=400)
        ctx.audit(
            "auth.totp_enable",
            actor=ctx.actor_label(request),
            ok=True,
            summary=f"Enabled TOTP 2FA for {principal.username}",
        )
        return web.json_response(
            {"ok": True, "enabled": True, "recovery_codes": recovery_codes},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_totp_disable(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True)) is not None:
            return err
        principal = ctx.auth_principal(request)
        assert principal is not None
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None

        password = body.get("password")
        code = body.get("code")
        if not isinstance(password, str) or not password:
            return web.json_response({"error": "password is required"}, status=400)
        if not isinstance(code, str) or not code.strip():
            return web.json_response({"error": "Current 2FA or recovery code is required"}, status=400)
        if (pw_err := await _verify_user_pw(request, principal.user_id, password)) is not None:
            return pw_err
        valid_totp = await asyncio.to_thread(
            config_mgr.verify_user_totp_or_recovery, principal.user_id, code
        )
        if not valid_totp:
            return web.json_response({"error": "Invalid 2FA or recovery code"}, status=401)
        config_mgr.disable_totp(principal.user_id)
        ctx.audit(
            "auth.totp_disable",
            actor=ctx.actor_label(request),
            ok=True,
            summary=f"Disabled TOTP 2FA for {principal.username}",
        )
        return web.json_response({"ok": True, "enabled": False}, headers={"Cache-Control": "no-store"})

    async def handle_auth_password(request: web.Request) -> web.Response:
        if (auth_err := ctx.require_auth(request, csrf=True)) is not None:
            return auth_err
        principal = ctx.auth_principal(request)
        assert principal is not None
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

        root_hash = config_mgr.data.get("password_hash", "")
        if (pw_err := await _verify_user_pw(request, principal.user_id, current)) is not None:
            return pw_err
        async with ctx.password_change_lock:
            if not ctx.check_auth(request):
                return web.json_response({"error": "Unauthorized"}, status=401)
            try:
                if principal.user_id == ROOT_USER_ID:
                    changed = await asyncio.to_thread(
                        config_mgr.set_password, new, expected_password_hash=root_hash
                    )
                else:
                    changed = await asyncio.to_thread(
                        config_mgr.set_user_password, principal.user_id, new
                    )
            except UnicodeError:
                return web.json_response({"error": "Invalid new_password encoding"}, status=400)
            if not changed:
                return web.json_response({"error": "Password changed; sign in again"}, status=401)
            token = config_mgr.create_token(user_id=principal.user_id)
            assert token is not None
            for session in ctx.ws_clients.values():
                if not config_mgr.validate_token(session.token):
                    session.close(4401, b"Password changed")
        ctx.audit(
            "auth.password_change",
            actor=ctx.actor_label(request),
            ok=True,
            summary=f"Password updated for {principal.username} from {_client_ip(request)}",
        )
        return _auth_response(request, token, principal, include_profile=False)

    async def handle_logout(request: web.Request) -> web.Response:
        if (csrf_err := ctx.check_csrf(request)) is not None:
            return csrf_err
        actor = ctx.actor_label(request)
        token = _request_token(request)
        if token and not config_mgr.revoke_token(token):
            resp = web.json_response({"success": False, "error": "Unauthorized"}, status=401)
        else:
            resp = web.json_response({"success": True})
            ctx.audit("auth.logout", actor=actor, ok=True, summary=f"Console logout from {_client_ip(request)}")
        if token:
            digest = _token_digest(token)
            for session in ctx.ws_clients.values():
                if hmac.compare_digest(session.token_hash, digest):
                    session.close(4401, b"Logged out")
        resp.del_cookie("mcc_token", path="/")
        return resp

    # --- Admin-only RBAC user management ---
    async def handle_users_list(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, role="admin")) is not None:
            return err
        return web.json_response({"users": config_mgr.list_users()}, headers={"Cache-Control": "no-store"})

    async def handle_users_create(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        try:
            user = await asyncio.to_thread(
                config_mgr.create_user,
                username=body.get("username"),
                password=body.get("password"),
                role=body.get("role", "viewer"),
                allowed_instances=body.get("allowed_instances"),
            )
        except ValueError as exc:
            status = 409 if "already exists" in str(exc) else 400
            return web.json_response({"error": str(exc)}, status=status)
        ctx.audit(
            "user.create",
            actor=ctx.actor_label(request),
            ok=True,
            summary=f"Created {user['role']} user '{user['username']}'",
            detail={"user_id": user["id"], "role": user["role"]},
        )
        return web.json_response({"ok": True, "user": user}, status=201, headers={"Cache-Control": "no-store"})

    async def handle_users_update(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        user_id = request.match_info["user_id"]
        body, error = await ctx.parse_json_dict(request)
        if error is not None:
            return error
        assert body is not None
        if "disabled" in body and not isinstance(body["disabled"], bool):
            return web.json_response({"error": "disabled must be a boolean"}, status=400)
        if "reset_totp" in body and not isinstance(body["reset_totp"], bool):
            return web.json_response({"error": "reset_totp must be a boolean"}, status=400)
        try:
            updated = await asyncio.to_thread(
                config_mgr.update_user,
                user_id,
                role=body.get("role") if "role" in body else None,
                allowed_instances=body.get("allowed_instances") if "allowed_instances" in body else None,
                disabled=body.get("disabled") if "disabled" in body else None,
                password=body.get("password") if "password" in body and body.get("password") else None,
                reset_totp=bool(body.get("reset_totp", False)),
            )
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if updated is None:
            return web.json_response({"error": "User not found"}, status=404)
        for session in ctx.ws_clients.values():
            if not config_mgr.validate_token(session.token):
                session.close(4401, b"Account updated")
        ctx.audit(
            "user.update",
            actor=ctx.actor_label(request),
            ok=True,
            summary=f"Updated user '{updated['username']}' (role={updated['role']}, disabled={updated['disabled']})",
            detail={"user_id": user_id, "role": updated["role"]},
        )
        return web.json_response({"ok": True, "user": updated}, headers={"Cache-Control": "no-store"})

    async def handle_users_delete(request: web.Request) -> web.Response:
        if (err := ctx.require_auth(request, csrf=True, role="admin")) is not None:
            return err
        user_id = request.match_info["user_id"]
        if not config_mgr.delete_user(user_id):
            return web.json_response({"error": "User not found"}, status=404)
        for session in ctx.ws_clients.values():
            if not config_mgr.validate_token(session.token):
                session.close(4401, b"Account deleted")
        ctx.audit("user.delete", actor=ctx.actor_label(request), ok=True, summary=f"Deleted user {user_id}")
        return web.json_response({"ok": True, "deleted": user_id}, headers={"Cache-Control": "no-store"})

    app.router.add_post("/api/auth", handle_auth)
    app.router.add_post("/api/auth/totp", handle_auth_totp_verify)
    app.router.add_get("/api/auth/totp/status", handle_totp_status)
    app.router.add_post("/api/auth/totp/setup", handle_totp_setup)
    app.router.add_post("/api/auth/totp/enable", handle_totp_enable)
    app.router.add_post("/api/auth/totp/disable", handle_totp_disable)
    app.router.add_get("/api/auth/check", handle_auth_check)
    app.router.add_get("/api/auth/me", handle_auth_me)
    app.router.add_post("/api/auth/password", handle_auth_password)
    app.router.add_post("/api/auth/logout", handle_logout)
    app.router.add_post("/api/logout", handle_logout)
    app.router.add_get("/api/users", handle_users_list)
    app.router.add_post("/api/users", handle_users_create)
    app.router.add_patch("/api/users/{user_id}", handle_users_update)
    app.router.add_delete("/api/users/{user_id}", handle_users_delete)
