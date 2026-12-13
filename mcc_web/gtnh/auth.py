"""Authentication and session joins for Minecraft 1.7.10."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import os
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from inspect import isawaitable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from uuid import UUID
from weakref import WeakKeyDictionary

import aiohttp
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_der_public_key

from .network import ProxyError, _parse_proxy_url, redact_proxy_status

DEFAULT_MS_CLIENT_ID = "54fd49e4-2103-4044-9603-2b028c814ec3"
_MS_OAUTH = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
_MS_SCOPE = "XboxLive.signin offline_access"
_MINECRAFT_SERVICES = "https://api.minecraftservices.com"
_SESSION_SERVER = "https://sessionserver.mojang.com"
_HTTP_ERRORS = (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, RuntimeError)
_AuthPrompt = Callable[[str, str], Awaitable[None] | None]

_AUTH_MIN_INTERVAL = 3.0
_AUTH_429_TIERS: tuple[float, ...] = (60.0, 180.0, 360.0, 600.0)
_AUTH_RETRY_AFTER_MIN = 30.0
_AUTH_RETRY_AFTER_MAX = 900.0


@dataclass
class _AuthRateState:
    last_attempt_at: float = 0.0
    cooldown_until: float = 0.0
    consecutive_429: int = 0


_AUTH_RATE_STATES: dict[tuple[str, str, str], _AuthRateState] = {}
_AUTH_LOOP_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str, str], asyncio.Lock]] = (
    WeakKeyDictionary()
)
_LAST_RETRY_AFTER: ContextVar[float | None] = ContextVar("_last_retry_after", default=None)


def reset_auth_rate_limits() -> None:
    """Clear per-account auth single-flight timing and 429 cooldown state (primarily for tests)."""
    _AUTH_RATE_STATES.clear()
    _AUTH_LOOP_LOCKS.clear()


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        seconds = (dt - datetime.now(timezone.utc)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return max(_AUTH_RETRY_AFTER_MIN, min(_AUTH_RETRY_AFTER_MAX, float(seconds)))


def _auth_rate_key(account_type: str, auth_host: str, identity: str) -> tuple[str, str, str]:
    return (
        account_type.strip().lower(),
        auth_host.strip().lower(),
        identity.strip().casefold(),
    )


def _get_auth_lock(key: tuple[str, str, str]) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    bucket = _AUTH_LOOP_LOCKS.get(loop)
    if bucket is None:
        bucket = {}
        _AUTH_LOOP_LOCKS[loop] = bucket
    lock = bucket.get(key)
    if lock is None:
        lock = asyncio.Lock()
        bucket[key] = lock
    return lock


def _record_429_backoff(key: tuple[str, str, str], header_retry_after: float | None) -> float:
    state = _AUTH_RATE_STATES.setdefault(key, _AuthRateState())
    tier_idx = min(state.consecutive_429, len(_AUTH_429_TIERS) - 1)
    state.consecutive_429 += 1
    delay = header_retry_after if header_retry_after is not None else _AUTH_429_TIERS[tier_idx]
    delay = max(_AUTH_RETRY_AFTER_MIN, min(_AUTH_RETRY_AFTER_MAX, float(delay)))
    state.cooldown_until = max(state.cooldown_until, time.monotonic() + delay)
    return delay


@asynccontextmanager
async def _auth_single_flight(key: tuple[str, str, str]) -> AsyncIterator[None]:
    """Serialize auth attempts per account key, enforce min spacing, and honor active 429 cooldown."""
    lock = _get_auth_lock(key)
    async with lock:
        state = _AUTH_RATE_STATES.setdefault(key, _AuthRateState())
        now = time.monotonic()
        if state.cooldown_until > now:
            remaining = max(1.0, state.cooldown_until - now)
            raise AuthError(
                f"Authentication rate-limited (HTTP 429 cooldown: {int(math.ceil(remaining))}s remaining).",
                retryable=True,
                retry_after=remaining,
            )
        min_gap = max(0.0, float(_AUTH_MIN_INTERVAL))
        if min_gap > 0.0 and state.last_attempt_at > 0.0:
            elapsed = now - state.last_attempt_at
            if elapsed < min_gap:
                await asyncio.sleep(min_gap - elapsed)
        state.last_attempt_at = time.monotonic()
        try:
            yield
        except AuthError as err:
            if err.status_code == 429:
                delay = _record_429_backoff(key, err.retry_after)
                err.retry_after = delay
                err.retryable = True
            raise
        else:
            state.consecutive_429 = 0
            state.cooldown_until = 0.0


def _default_ms_client_id() -> str:
    return os.environ.get("MCC_MS_CLIENT_ID", "").strip() or DEFAULT_MS_CLIENT_ID


def get_auth_proxy() -> str:
    """Return outbound HTTP(S) proxy URL for authentication requests, or empty string."""
    auth_raw = os.environ.get("MCC_AUTH_PROXY", "").strip()
    if auth_raw:
        try:
            _parse_proxy_url(auth_raw, allowed_schemes=("http", "https"))
        except ProxyError:
            raise AuthError("The configured MCC_AUTH_PROXY URL is invalid.") from None
        return auth_raw

    mc_raw = os.environ.get("MCC_MC_PROXY", "").strip()
    if mc_raw:
        try:
            parsed = _parse_proxy_url(mc_raw, allowed_schemes=("http", "https"))
        except ProxyError:
            return ""
        if parsed.scheme in ("http", "https"):
            return mc_raw
    return ""


def get_auth_egress_status() -> dict[str, Any]:
    auth_raw = os.environ.get("MCC_AUTH_PROXY", "").strip()
    if auth_raw:
        return {
            **redact_proxy_status(auth_raw, allowed_schemes=("http", "https")),
            "source": "MCC_AUTH_PROXY",
        }
    mc_raw = os.environ.get("MCC_MC_PROXY", "").strip()
    if mc_raw and mc_raw.lower().startswith(("http://", "https://")):
        return {
            **redact_proxy_status(mc_raw, allowed_schemes=("http", "https")),
            "source": "MCC_MC_PROXY",
        }
    return {
        "proxy_configured": False,
        "proxy_scheme": "",
        "proxy_host": "",
        "source": "",
    }


class AuthError(Exception):
    """An authentication failure safe to display to the user."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = bool(retryable)
        self.retry_after: float | None = float(retry_after) if retry_after is not None else None
        self.status_code: int | None = int(status_code) if status_code is not None else None


@dataclass
class AuthSession:
    username: str
    uuid: str
    access_token: str = field(repr=False)
    session_server_url: str
    auth_mode: str

    def __post_init__(self) -> None:
        try:
            self.uuid = UUID(self.uuid).hex
        except (ValueError, TypeError, AttributeError):
            raise AuthError("The Minecraft profile returned an invalid UUID.") from None

    @property
    def formatted_uuid(self) -> str:
        return str(UUID(self.uuid))


def minecraft_server_hash(server_id: str, shared_secret: bytes, public_key_der: bytes) -> str:
    digest = hashlib.sha1(
        server_id.encode("ascii") + shared_secret + public_key_der, usedforsecurity=False
    ).digest()
    return format(int.from_bytes(digest, "big", signed=True), "x")


def encrypt_login_secrets(
    public_key_der: bytes, shared_secret: bytes, verify_token: bytes
) -> tuple[bytes, bytes]:
    """Encrypt the client's 16-byte random secret and the server's verify token."""
    if len(shared_secret) != 16:
        raise AuthError("The Minecraft shared secret must be 16 bytes.")
    try:
        key = load_der_public_key(public_key_der)
        if not isinstance(key, rsa.RSAPublicKey):
            raise AuthError("The Minecraft server public key must be RSA.")
        scheme = padding.PKCS1v15()
        return key.encrypt(shared_secret, scheme), key.encrypt(verify_token, scheme)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise AuthError("Could not encrypt the Minecraft login secrets.") from None


@asynccontextmanager
async def _http_session(session: aiohttp.ClientSession | None) -> AsyncIterator[aiohttp.ClientSession]:
    if session is not None:
        yield session
    else:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as client:
            yield client


async def _request(request, url: str, stage: str, *, read_json: bool = True, **kwargs) -> tuple[int, dict]:
    proxy = get_auth_proxy()
    if proxy:
        kwargs.setdefault("proxy", proxy)
    _LAST_RETRY_AFTER.set(None)
    try:
        async with request(url, allow_redirects=False, raise_for_status=False, **kwargs) as response:
            headers = getattr(response, "headers", None)
            raw_retry_after = headers.get("Retry-After") if isinstance(headers, Mapping) else None
            _LAST_RETRY_AFTER.set(_parse_retry_after(raw_retry_after))
            data = None
            if read_json:
                try:
                    data = await response.json(content_type=None)
                except ValueError:
                    pass
            return response.status, data if isinstance(data, dict) else {}
    except _HTTP_ERRORS:
        raise AuthError(f"{stage} request failed (network/timeout).", retryable=True) from None


def _error_detail(data: object) -> str:
    if not isinstance(data, dict):
        return ""
    for key in ("error_description", "errorMessage", "message", "error"):
        value = data.get(key)
        if isinstance(value, str) and value:
            line = " ".join(value.splitlines()[0].split())
            if line:
                return line[:160]
    return ""


def _ok(status: int, stage: str, data: object = None) -> None:
    if not 200 <= status < 300:
        detail = _error_detail(data)
        suffix = f": {detail}" if detail else "."
        retry_after = _LAST_RETRY_AFTER.get() if status == 429 else None
        raise AuthError(
            f"{stage} failed (HTTP {status}){suffix}",
            retryable=status >= 500 or status == 429,
            retry_after=retry_after,
            status_code=status,
        )


def _required_string(data: object, key: str, stage: str) -> str:
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value:
        raise AuthError(f"{stage} returned an incomplete response.")
    return value


async def join_minecraft_server(
    auth: AuthSession, server_hash: str, *, session: aiohttp.ClientSession | None = None
) -> None:
    if not auth.session_server_url or not auth.access_token:
        raise AuthError("Session server join requires an online session.")
    stage = "Minecraft session server join"
    async with _http_session(session) as client:
        status, _ = await _request(
            client.post, f"{auth.session_server_url.rstrip('/')}/session/minecraft/join",
            stage, read_json=False, json={
                "accessToken": auth.access_token,
                "selectedProfile": auth.uuid,
                "serverId": server_hash,
            },
        )
    if status not in (200, 204):
        raise AuthError(
            f"{stage} failed (HTTP {status}).",
            retryable=status >= 500 or status == 429,
        )


def authenticate_offline(username: str) -> AuthSession:
    digest = hashlib.md5(b"OfflinePlayer:" + username.encode("utf-8"), usedforsecurity=False).digest()
    return AuthSession(username, UUID(bytes=digest, version=3).hex, "", "", "offline")


def _authlib_base(url: str) -> str:
    base = url.strip().rstrip("/")
    try:
        parts = urlsplit(base)
        if (parts.scheme in ("http", "https") and parts.hostname
                and parts.username is None and not parts.query and not parts.fragment):
            return base
    except ValueError:
        pass
    raise AuthError("The Authlib API URL must be an HTTP or HTTPS base URL.")


async def _discover_authlib(client: aiohttp.ClientSession, url: str) -> str:
    proxy = get_auth_proxy()
    req_kwargs: dict[str, Any] = {
        "raise_for_status": False,
        "timeout": aiohttp.ClientTimeout(total=5),
    }
    if proxy:
        req_kwargs["proxy"] = proxy
    try:
        async with client.get(url, **req_kwargs) as response:
            location = response.headers.get("X-Authlib-Injector-API-Location", "").strip()
            discovered = urljoin(str(response.url), location) if location else None
    except _HTTP_ERRORS:
        return url
    return _authlib_base(discovered) if discovered else url


async def authenticate_yggdrasil(
    login: str, password: str, authlib_server: str, *, session: aiohttp.ClientSession | None = None
) -> AuthSession:
    base = _authlib_base(authlib_server)
    stage = "Yggdrasil authentication"
    auth_host = urlsplit(base).netloc or base
    key = _auth_rate_key("yggdrasil", auth_host, login)
    async with _auth_single_flight(key):
        async with _http_session(session) as client:
            base = await _discover_authlib(client, base)
            status, data = await _request(
                client.post, f"{base}/authserver/authenticate", stage, json={
                    "agent": {"name": "Minecraft", "version": 1},
                    "username": login, "password": password, "requestUser": False,
                },
            )
        _ok(status, stage, data)
        profile = data.get("selectedProfile")
        return AuthSession(
            _required_string(profile, "name", stage), _required_string(profile, "id", stage),
            _required_string(data, "accessToken", stage), f"{base}/sessionserver", "yggdrasil",
        )


def _read_refresh_token(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        token = data.get("refresh_token") if isinstance(data, dict) else None
        return token if isinstance(token, str) else ""
    except (FileNotFoundError, ValueError):
        return ""
    except OSError:
        raise AuthError("Could not read the Microsoft token cache.") from None


def _write_token_cache(path: Path, refresh_token: str, auth: AuthSession) -> None:
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            if os.name == "posix":
                os.fchmod(file.fileno(), 0o600)
            json.dump({"refresh_token": refresh_token, "username": auth.username, "uuid": auth.uuid}, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except OSError:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        raise AuthError("Could not save the Microsoft token cache.") from None


async def _poll_device_token(client: aiohttp.ClientSession, form: dict, interval: float) -> dict:
    stage = "Microsoft device sign-in"
    while True:
        await asyncio.sleep(interval)
        status, data = await _request(client.post, f"{_MS_OAUTH}/token", stage, data=form)
        if status == 200:
            return data
        error = data.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        if error == "expired_token":
            raise AuthError("The Microsoft device code expired.")
        if error in ("access_denied", "authorization_declined"):
            raise AuthError("Microsoft device sign-in was denied.")
        _ok(status, stage, data)


async def _device_sign_in(
    client: aiohttp.ClientSession, client_id: str, on_auth_prompt: _AuthPrompt | None, poll_timeout: float
) -> dict:
    stage = "Microsoft device code"
    status, data = await _request(
        client.post, f"{_MS_OAUTH}/devicecode", stage, data={"client_id": client_id, "scope": _MS_SCOPE}
    )
    _ok(status, stage, data)
    now = asyncio.get_running_loop().time
    try:
        interval = float(data.get("interval", 5))
        lifetime = min(float(data.get("expires_in", poll_timeout)), poll_timeout)
        if not (math.isfinite(interval) and interval >= 0 and math.isfinite(lifetime) and lifetime > 0):
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise AuthError("Microsoft device sign-in has an invalid polling window.") from None
    deadline = now() + lifetime
    form = {
        "client_id": client_id,
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "device_code": _required_string(data, "device_code", stage),
    }
    uri = _required_string(data, "verification_uri", stage)
    code = _required_string(data, "user_code", stage)
    if on_auth_prompt is not None:
        try:
            result = on_auth_prompt(uri, code)
            if isawaitable(result):
                await result
        except Exception:
            raise AuthError("Could not display the Microsoft device sign-in prompt.") from None
    try:
        return await asyncio.wait_for(_poll_device_token(client, form, interval), deadline - now())
    except asyncio.TimeoutError:
        raise AuthError("Microsoft device sign-in timed out.") from None


def _user_hash(data: dict) -> str:
    try:
        value = data["DisplayClaims"]["xui"][0]["uhs"]
        return value if isinstance(value, str) else ""
    except (KeyError, IndexError, TypeError):
        return ""


async def _minecraft_session(client: aiohttp.ClientSession, access_token: str) -> AuthSession:
    accept = {"Accept": "application/json"}
    stage = "Xbox Live authentication"
    status, xbox = await _request(
        client.post, "https://user.auth.xboxlive.com/user/authenticate", stage, headers=accept, json={
            "Properties": {
                "AuthMethod": "RPS", "SiteName": "user.auth.xboxlive.com", "RpsTicket": f"d={access_token}",
            },
            "RelyingParty": "http://auth.xboxlive.com", "TokenType": "JWT",
        },
    )
    _ok(status, stage, xbox)
    xbox_token = _required_string(xbox, "Token", stage)
    stage = "Xbox XSTS authorization"
    status, xsts = await _request(
        client.post, "https://xsts.auth.xboxlive.com/xsts/authorize", stage, headers=accept, json={
            "Properties": {"SandboxId": "RETAIL", "UserTokens": [xbox_token]},
            "RelyingParty": "rp://api.minecraftservices.com/", "TokenType": "JWT",
        },
    )
    xerr = str(xsts.get("XErr"))
    if xerr == "2148916233":
        raise AuthError("This Microsoft account needs an Xbox profile. Sign in to Xbox to create one.")
    if xerr == "2148916238":
        raise AuthError("This Xbox child account must be added to a Microsoft family by an adult.")
    _ok(status, stage, xsts)
    xsts_token = _required_string(xsts, "Token", stage)
    user_hash = _user_hash(xsts) or _user_hash(xbox)
    if not user_hash:
        raise AuthError("Xbox authorization did not return a user hash.")
    stage = "Minecraft Services authentication"
    status, minecraft = await _request(
        client.post, f"{_MINECRAFT_SERVICES}/authentication/login_with_xbox", stage,
        json={"identityToken": f"XBL3.0 x={user_hash};{xsts_token}"},
    )
    _ok(status, stage, minecraft)
    token = _required_string(minecraft, "access_token", stage)
    stage = "Minecraft profile lookup"
    status, profile = await _request(
        client.get, f"{_MINECRAFT_SERVICES}/minecraft/profile", stage,
        headers={"Authorization": f"Bearer {token}"},
    )
    if status == 404:
        raise AuthError("This account does not have a Minecraft Java Edition profile.")
    _ok(status, stage, profile)
    return AuthSession(
        _required_string(profile, "name", stage), _required_string(profile, "id", stage),
        token, _SESSION_SERVER, "microsoft",
    )


async def authenticate_microsoft(
    token_cache_path: Path, *, on_auth_prompt: _AuthPrompt | None = None,
    client_id: str | None = None, session: aiohttp.ClientSession | None = None,
    poll_timeout: float = 300.0,
) -> AuthSession:
    resolved_client_id = (client_id or "").strip() or _default_ms_client_id()
    identity = str(Path(token_cache_path).resolve())
    key = _auth_rate_key("microsoft", "login.microsoftonline.com", identity)
    async with _auth_single_flight(key):
        cached = await asyncio.to_thread(_read_refresh_token, token_cache_path)
        async with _http_session(session) as client:
            oauth = {}
            if cached:
                stage = "Microsoft token refresh"
                status, data = await _request(
                    client.post, f"{_MS_OAUTH}/token", stage, data={
                        "grant_type": "refresh_token", "client_id": resolved_client_id,
                        "refresh_token": cached, "scope": _MS_SCOPE,
                    },
                )
                oauth_error = data.get("error")
                if not (status in (400, 401) and isinstance(oauth_error, str) and oauth_error):
                    _ok(status, stage, data)
                    _required_string(data, "access_token", stage)
                    oauth = data
            if oauth and not oauth.get("refresh_token"):
                oauth["refresh_token"] = cached
            if not oauth:
                oauth = await _device_sign_in(client, resolved_client_id, on_auth_prompt, poll_timeout)
            stage = "Microsoft token exchange"
            refresh = _required_string(oauth, "refresh_token", stage)
            auth = await _minecraft_session(client, _required_string(oauth, "access_token", stage))
        await asyncio.to_thread(_write_token_cache, token_cache_path, refresh, auth)
        return auth


async def authenticate_from_config(
    account_type: str, login: str, password: str = "", authlib_server: str = "",
    token_cache_path: Path | None = None, on_auth_prompt: _AuthPrompt | None = None,
    session: aiohttp.ClientSession | None = None,
) -> AuthSession:
    mode = account_type.strip().lower()
    if mode == "microsoft":
        if token_cache_path is None:
            raise AuthError("Microsoft authentication requires a token cache path.")
        return await authenticate_microsoft(token_cache_path, on_auth_prompt=on_auth_prompt, session=session)
    if mode == "offline":
        return authenticate_offline(login)
    if mode in ("yggdrasil", "mojang"):
        if not authlib_server.strip():
            raise AuthError("Yggdrasil authentication requires an Authlib API URL.")
        if not login.strip():
            raise AuthError("Yggdrasil authentication requires a login username or email.")
        if not password:
            raise AuthError("Yggdrasil authentication requires a password.")
        return await authenticate_yggdrasil(login, password, authlib_server, session=session)
    raise AuthError("Unsupported Minecraft account type.")
