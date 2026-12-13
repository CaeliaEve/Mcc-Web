<div align="center">
  <img src="mcc_web/static/logo.svg" alt="MCC-web Logo" width="96" height="96">
  <h1>MCC-web</h1>
  <p>A pure-Python lightweight headless client and Web console for <strong>Minecraft 1.7.10 Forge / GT: New Horizons (GTNH)</strong></p>
  <p>
    <a href="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml"><img src="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
    <a href="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml"><img src="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml/badge.svg" alt="Docker"></a>
    <a href="https://github.com/CaeliaEve/Mcc-Web/releases"><img src="https://img.shields.io/github/v/release/CaeliaEve/Mcc-Web" alt="GitHub Release"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-blue.svg" alt="License: GPL v3"></a>
    <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+"></a>
  </p>
  <p><a href="README.md">简体中文</a> | <strong>English</strong></p>
</div>

<p align="center">
  Pure Python, No Java · Zero-Bundler Native ESM + 4-Breakpoint Touch Pixel UI · 0x03 Zero-Packet GTNH Observatory · Stdlib RBAC &amp; TOTP 2FA · Named Proxy Pool · 590+ Automated Tests
</p>

## Core Capabilities

### 1. GTNH Deep Interaction
- **Live Inventory & Safe Container Inspector**: Real-time sync across 4 armor, 27 main, and 9 hotbar slots (plus Backhand offhand), supporting drag/click slot swaps, hotbar selection, single/stack dropping, and right-click item use; includes a read-only generic container inspector (`0x2D`–`0x32`) strictly mutually exclusive with VendingMachine sessions to prevent window ID collisions.
- **Dual-View Quest Book, Repeatable Cooldowns & 2D Choice-Preset Workbench**: Provides both a chapter list and a pan/zoom **`Quests 2D`** canvas with live 1-second repeatable quest cooldown badges (`Cooldown · 2h 15m` / `Repeatable · Ready`) and toolbar summary pills, plus a **full-screen 2D Choice-Reward Preset Workbench** featuring multi-choice spotlight filtering, 5-state node coloring, conflict counters, one-click jump to unbound quests, `Claim Preset Only` batch claiming, drop-after-claim automation, and JSON preset import/export.
- **VendingMachine & Auto-Buy Subscriptions**: Auto-locates nearby machines or binds manual coordinates, inspects all 14 GTNH coin tiers plus ME Uplink balances, deposits held coins, drops purchased items directly, and runs **auto-buy subscriptions dynamically scaled by online team size** with guaranteed block-keeper lock release on finish, error, or disconnect.

### 2. AFK Guard, Survival Telemetry & Radar Waypoints
- **Streaming Packet Skipper & Live Mode Hot-Switching**: Drains high-volume unused world/chunk/particle packets directly from the TCP stream without payload allocation, paired with a **Protocol Packet Tap** modal reporting skipped byte savings and Forge channel traffic; hot-switches live between **AFK** and **GTNH Interactive** modes while keeping `C08` playtime heartbeats active.
- **Survival Probes, 0x03 Zero-Packet GTNH Observatory, Nearby Radar & Waypoints**: Decodes HP, hunger, XP level, TPS, and the Tab roster in real time; computes in-game Day, sunrise/sunset ETA, 8 lunar phases, TPS-scaled Full Moon ETA, and frozen-daylight state passively from `0x03` packets (with opt-in `moon_phase` pre-alerts); includes a **Nearby Player Entity Radar** plus per-instance **Waypoints & Automatic Death History**.
- **Low-HP Protection & Anomaly Alerts**: Configurable low-HP survival actions (auto-disconnect, alert notification, or `0x16` auto-respawn), exponential-backoff reconnect, and low-TPS threshold alerts.

### 3. Network Tunneling, Notifications & Guarded Remote Control
- **Loginless SLP Probe, DNS SRV & Outbound Proxy Tunneling**: Test 1.7.10 server status and true RTT without starting an instance (online/max players, player sample, Forge mod count & local `mod_diff`, SRV badge), backed by pure-Python `_minecraft._tcp` DNS SRV resolution and host-managed `SOCKS5` / `SOCKS5h` / `HTTP CONNECT` game and auth proxies.
- **Zero-Extra-Dependency Multi-Channel Alerts**: Native `aiohttp` delivery to **Discord / Telegram / Custom Webhooks** covering 14 localized events (online, offline, relog exhausted, Microsoft device code, auto-buy, vending/keeper errors, claimable quests, chat keywords, low HP, death, low TPS, nearby player radar, and **Full Moon pre-alerts**), protected by DNS-pinned SSRF blocking.
- **Telegram Numeric-Allowlist Remote Control**: Opt-in Telegram Long-Polling bot gated by a strict numeric `allowed_chat_ids` allowlist, exposing only six fixed safe commands (`/help`, `/status`, `/start`, `/stop`, `/relog`, and preset multi-choice `/claim`) while refusing state mutations on PIN-locked instances.
- **Encrypted Backups & Scrubbed Audit Trail**: Whole-panel configuration and preset backup/restore (sanitized by default, or encrypted with **PBKDF2-SHA256 + AES-256-GCM** when secrets are included) alongside a bounded, secret-scrubbing `audit_log.jsonl` audit log.

### 4. Multi-Instance Auth & Console UX
- **Multi-Account Auth, Lightweight RBAC & Pure-Stdlib TOTP 2FA**: Supports Microsoft OAuth device-code sign-in, Yggdrasil external servers, and offline mode; adds backwards-compatible **RBAC (`Admin` / `Operator` / `Viewer` with per-instance scoping and Viewer `known_seed` redaction)** plus zero-dependency **RFC 6238 TOTP 2FA** (inline pure-Python QR SVG, anti-replay tracking, and 8 one-time recovery codes).
- **4-Breakpoint Touch Pixel UI, Colored Chat & Dual-Theme PWA**: Adaptive touch-native layouts across phone portrait (5-slot bottom bar + keyboard dock), phone landscape (52px left icon rail), tablet (64px expandable avatar rail + 2D quest slide-out inspector), and desktop, with 2-finger pinch-to-zoom on 2D quests, long-press slot action sheets, `§0`–`§f` rich chat, English/Chinese live switching, and Dark/Classic themes.

## 2-Minute Quick Start

### Docker Compose (Recommended)

Multi-arch images (`linux/amd64` and `linux/arm64`) are published on GHCR at `ghcr.io/caeliaeve/mcc-web:latest`, running as a non-root user (UID `1000`) with a built-in `/healthz` readiness probe.

```sh
# 1. Download docker-compose.yml (optionally fetch .env.example for all env flags)
curl -fsSLO https://raw.githubusercontent.com/CaeliaEve/Mcc-Web/main/docker-compose.yml

# 2. Start the container (leave MCC_INITIAL_PASSWORD empty to generate a one-time random password)
MCC_INITIAL_PASSWORD="replace-with-a-strong-password" docker compose up -d

# 3. Inspect logs (retrieve the one-time initial password here if unset)
docker compose logs -f mcc-web
```

Open `http://127.0.0.1:8088` to sign in. Upgrade anytime via `docker compose pull && docker compose up -d`.

### Local Python Source

Requires **Python 3.10+** (runtime depends solely on `aiohttp` and `cryptography`; no Java required).

```sh
git clone https://github.com/CaeliaEve/Mcc-Web.git
cd Mcc-Web
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -e .
mcc-web --host 127.0.0.1 --port 8088 --data-dir ./data
```

### Optional: Build Offline GTNH Item Catalog & Icons

Convert a [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) dump directory into a compact read-only SQLite database and icon archive to render localized item names, tooltips, and pixel icons (gracefully falls back to registry IDs when omitted):

```sh
python scripts/build_gtnh_catalog.py \
  --dumps-dir "/path/to/neonei-exporter/dumps/<dump-id>" \
  --output ./gtnh_data/gtnh_catalog.db
```

- **Docker**: Uncomment `./gtnh_data:/gtnh_data:ro` and `MCC_GTNH_CATALOG_DB` / `MCC_GTNH_ICONS_TAR` in `docker-compose.yml`, then restart the container.
- **Local Source**: Place `gtnh_catalog.db` and `icons.tar` inside `<data-dir>/gtnh_data/` and restart.

## Security Model

- **Loopback-First Binding**: Both `docker-compose.yml` and `deploy/mcc-web.service` bind exclusively to `127.0.0.1:8088` by default; expose public deployments through an Nginx or Caddy HTTPS reverse proxy.
- **One-Time Random Password & PBKDF2 Hashing**: Generates a high-entropy one-time password with a rotation prompt when `MCC_INITIAL_PASSWORD` is unset; both panel passwords and instance PINs are stored as PBKDF2-HMAC-SHA256 hashes.
- **Instance Sandboxes & PIN Locks**: Per-instance configs, tokens, and runtime files are confined to validated subdirectories; PIN locks block unauthorized lifecycle actions, config edits, and bot mutations.
- **CSRF & Trusted-Proxy Rate Limiting**: Every state-mutating HTTP endpoint enforces session CSRF tokens; login and PIN rate limiters honor forwarded client IP headers only from `MCC_TRUSTED_PROXIES`.
- **Atomic Writes & `0600` Permissions**: Credentials, Microsoft tokens, notification configs, choice presets, and audit logs are written via atomic temp-file replacement with `0600` file permissions.
- **Webhook SSRF & Host-Only Proxy Isolation**: Custom Webhooks validate every resolved DNS answer against private/loopback/link-local ranges by default; outbound proxy and API relay variables are read exclusively from the host environment and never exposed to the Web UI.
- **Encrypted Backups & Constrained Bot Surface**: Backups strip secrets by default and enforce PBKDF2-SHA256 + AES-256-GCM encryption (`>= 8` char passphrase) when secrets are included; Telegram remote control only accepts numeric allowlisted chat IDs and six fixed commands.

To report a vulnerability privately, follow [SECURITY.md](SECURITY.md) via GitHub Private Vulnerability Reporting.

## Advanced Reference

<details>
<summary>Complete Environment Variables Reference (aligned with code &amp; <code>.env.example</code>)</summary>

#### 1. Panel Runtime

| Variable | Default | Description |
| --- | --- | --- |
| `MCC_INITIAL_PASSWORD` | Empty (auto-generated) | Initial password when creating `web_config.json` for the first time (stored hashed); never overwrites an existing password. |
| `MCC_TRUSTED_PROXIES` | `127.0.0.1,::1` | Comma-separated trusted reverse-proxy IPs or CIDRs for client rate limiting. |
| `MCC_DEFAULT_SERVER` | `127.0.0.1:25565` | Default Minecraft server address prefilled for new instances (e.g. `mc.example.com:25565`). |
| `MCC_DEFAULT_AUTH_URL` | Empty | Default Yggdrasil API root URL for new external-auth instances. |
| `MCC_MS_CLIENT_ID` | Built-in public ID | Optional custom Microsoft OAuth application Client ID. |
| `MCC_GTNH_CATALOG_DB` | `<data-dir>/gtnh_data/gtnh_catalog.db` | Path to the offline GTNH SQLite item catalog. |
| `MCC_GTNH_ICONS_TAR` | `<data-dir>/gtnh_data/icons.tar` | Path to the offline GTNH item icon tar archive. |

#### 2. Outbound Game / Auth Proxies, DNS SRV & Notification Relays (Host / Operator Layer Only)

| Variable | Default | Description |
| --- | --- | --- |
| `MCC_MC_PROXY` | Empty | Outbound proxy URL for Minecraft TCP connections and loginless SLP probes (`socks5://`, `socks5h://`, or `http://`; HTTP proxy is also inherited by auth requests when `MCC_AUTH_PROXY` is unset). |
| `MCC_PROXY_POOL_<ALIAS>` | Empty | Host-managed named proxy pool entries (e.g. `MCC_PROXY_POOL_JP1=socks5h://127.0.0.1:1080`); instances bind aliases only, preventing arbitrary URL SSRF. |
| `MCC_DISABLE_RATE_LIMIT` | `false` | Set to `true`/`1` to disable dual-layer TokenBucket (IP API/SLP + MC write) rate limiting. |
| `MCC_AUTH_PROXY` | Empty | Dedicated outbound HTTP(S) proxy URL for Microsoft / Mojang / Yggdrasil authentication (overrides `MCC_MC_PROXY`). |
| `MCC_DNS_SERVERS` | System resolvers | Comma-separated DNS server endpoints (e.g. `127.0.0.1:53,[::1]:53`) for `_minecraft._tcp` SRV lookups. |
| `MCC_DISABLE_SRV` | `false` | Set to `1`/`true`/`yes` to disable `_minecraft._tcp` DNS SRV auto-discovery. |
| `MCC_NOTIFY_PROXY` | Empty | Outbound HTTP(S) proxy URL for Discord, Telegram, and custom Webhooks. |
| `MCC_TELEGRAM_API_BASE` | `https://api.telegram.org` | Reverse-proxy or relay base URL for the Telegram Bot API. |
| `MCC_DISCORD_API_BASE` | `https://discord.com` | Reverse-proxy or relay base URL for Discord Webhooks. |
| `MCC_NOTIFY_ALLOW_PRIVATE_URLS` | `false` | Set to `1`/`true`/`yes` to allow notification targets resolving to private/loopback IPs (blocked by default against SSRF). |

#### 3. SSH Deployment Script (`deploy/deploy.py`)

| Variable | Default | Description |
| --- | --- | --- |
| `MCC_REMOTE_HOST` | Required (or `--host`) | Target SSH host and public HTTPS hostname or IP. |
| `MCC_REMOTE_USER` | `root` | SSH login user (overridden by `--user`). |
| `MCC_REMOTE_PASS` | Empty | SSH password fallback when no private key is used. |
| `MCC_SSH_KEY` | Empty | Path to SSH private key (overridden by `--ssh-key`). |
| `MCC_HTTPS_PORT` | `22322` | Public Nginx HTTPS port configured by `--setup-https` (overridden by `--https-port`). |
| `MCC_WEB_PASS` | Empty | Optional existing panel password for post-deploy authenticated smoke checks. |
| `MCC_INSECURE_TLS` | `false` | Set to `1`/`true`/`yes` for `--insecure-tls` when verifying self-signed TLS. |
| `MCC_SSH_TRUST_UNKNOWN_HOST` | `false` | Set to `1`/`true`/`yes` for `--trust-host-key`. |

</details>

<details>
<summary>One-Line <code>docker run</code> &amp; Local Image Build</summary>

```sh
docker run -d \
  --name mcc-web \
  --restart unless-stopped \
  --init \
  --security-opt no-new-privileges:true \
  -p 127.0.0.1:8088:8088 \
  -v mcc-data:/data \
  -e MCC_INITIAL_PASSWORD="replace-with-a-strong-password" \
  ghcr.io/caeliaeve/mcc-web:latest
```

Local build: uncomment `build: .` in `docker-compose.yml` and run `docker compose up -d --build`.

</details>

<details>
<summary>Linux <code>systemd</code> + Nginx HTTPS Automated Deployment</summary>

Target hosts require `systemd`, Nginx (`sites-available`/`sites-enabled`), OpenSSL, and Python 3.10+ (using `/opt/mcc/.venv` is recommended on Debian / Ubuntu).

1. Create `/etc/mcc-web/env` on the server (`root`-owned, mode `0600`):
   ```sh
   MCC_INITIAL_PASSWORD=replace-with-a-strong-password
   ```
2. Run the provisioning script locally:
   ```sh
   pip install -e ".[deploy]"
   python deploy/deploy.py --host <IP_OR_DOMAIN> --setup-https
   ```

Before uploading code, the script **automatically snapshots existing runtime configs and instance state into `/opt/mcc/backups`** (`0700`, retaining the latest 10 snapshots), installs a least-privilege loopback-only `systemd` service (`TimeoutStopSec=15s`), and verifies public HTTPS `/` and `/healthz` readiness after restart.

</details>

<details>
<summary>Project Structure &amp; Local Verification</summary>

```text
Mcc-Web/
├── mcc_web/             # Web backend (server.py, context.py, config.py, totp.py, rate_limit.py, etc.)
│   ├── routes/          # Modular auth/RBAC, instance, GTNH, ops, and WebSocket route handlers
│   ├── gtnh/            # 1.7.10 Forge protocol, observatory, SLP probe, proxy tunnel, tap, radar, inventory/quests/vending
│   └── static/          # Zero-bundler native ESM + CSS @layer bilingual 4-breakpoint pixel UI (css/*, js/*, index.html, sw.js)
├── scripts/             # Offline NeoNEI-Exporter SQLite catalog builder
├── deploy/              # Hardened systemd unit & SSH + Nginx HTTPS deployment script
├── tests/               # 590+ protocol, API, security governance, frontend, and packaging contract tests
├── Dockerfile           # Multi-stage non-root container image definition
└── docker-compose.yml   # Loopback-first Docker Compose configuration
```

```sh
pip install -e ".[dev,deploy]"
node --check mcc_web/static/i18n.js mcc_web/static/app.js mcc_web/static/gtnh_views.js mcc_web/static/sw.js
find mcc_web/static/js -name '*.mjs' -print0 | xargs -0 -n1 node --check
python -m pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for contributor guidelines and [CHANGELOG.md](CHANGELOG.md) for release notes.

</details>

## Acknowledgements

- [Minecraft-Console-Client](https://github.com/MCCTeam/Minecraft-Console-Client) — Thank you for the early inspiration.
- [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) — Offline GTNH item catalog and icon export support.
- [GT: New Horizons](https://github.com/GTNewHorizons) — Thank you to the GTNH community and maintainers of BetterQuesting, VendingMachine, and ModularUI2.

## Disclaimer

- This project is intended for educational use and personal server administration. Always comply with the rules of the Minecraft servers you connect to; the author assumes no liability for account bans, data loss, or other consequences resulting from violating server policies.
- This is an independent open-source software project and is not affiliated with or endorsed by Mojang AB, Microsoft, MCCTeam, or the GT: New Horizons team.
- Always place public deployments behind an HTTPS reverse proxy and safeguard panel passwords, instance PINs, backup passphrases, and third-party credentials.

## License

Released under the **GNU General Public License v3.0 (GPL-3.0)**. See [LICENSE](LICENSE) for details.

`Copyright (C) 2026 CaeliaEve`
