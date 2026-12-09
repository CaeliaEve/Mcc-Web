<div align="center">
  <img src="mcc_web/static/logo.svg" alt="MCC-web Logo" width="96" height="96">
  <h1>MCC-web</h1>
  <p>A lightweight pure-Python headless client and Web console for <strong>Minecraft 1.7.10 Forge / GT: New Horizons (GTNH)</strong></p>
  <p>
    <a href="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml"><img src="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
    <a href="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml"><img src="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml/badge.svg" alt="Docker"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-blue.svg" alt="License: GPL v3"></a>
    <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+"></a>
  </p>
  <p><a href="README.md">简体中文</a> | <strong>English</strong></p>
</div>

Manage multi-account AFK sessions, live player inventories, a 2D BetterQuesting canvas, claim-and-drop automation, and VendingMachine auto-buying right from your browser.

## Features

- **Lightweight Pure-Python Engine**: No Java client required. Hot-switch between **AFK** and **GTNH Interactive** modes with auto-reconnect and proper in-game / FTB playtime tracking. Uses ~**65 MiB** private memory per active interactive instance, and automatically shares static server data across instances on the same server.
- **Live Player Inventory**: Real-time sync of 4 armor slots, 27 main slots, and 9 hotbar slots with drag-and-drop / click swapping, hotbar switching, single or stack dropping, and right-click item use (e.g., opening loot bags).
- **Dual-View Quest Book (List + 2D Canvas)**: Browse quests by chapter or navigate an in-game-style **`Quests 2D`** pan/zoom canvas; supports choice rewards, overflow protection, claim-all, and **drop-after-claim** for in-world item collectors.
- **VendingMachine Interaction & Auto-Buy**: Auto-locate nearby machines or set coordinates manually, inspect all 14 coin balances (including ME Uplink), deposit held coins, drop purchased outputs directly, and configure **custom auto-buy subscriptions** scaled by online team size—with guaranteed lock release on completion or disconnect.
- **Multi-Instance Isolation & Security**: Supports Microsoft device-code login, Yggdrasil external auth servers, and offline mode; per-instance sandboxes and optional PIN locks; generates a one-time random initial password with Web UI password rotation, CSRF checks, and trusted-proxy rate limiting.
- **Dual-Theme Pixel UI**: Dark and classic light Minecraft-inspired pixel themes tailored for both desktop and mobile viewports.

## Quick Start

### Docker Compose (Recommended)

Official multi-arch images (`linux/amd64` and `linux/arm64`) are published to GHCR at `ghcr.io/caeliaeve/mcc-web:latest`, running as a non-root user with a built-in `/healthz` health check.

```sh
# 1. Download docker-compose.yml
curl -fsSLO https://raw.githubusercontent.com/CaeliaEve/Mcc-Web/main/docker-compose.yml

# 2. Start (leave MCC_INITIAL_PASSWORD blank to auto-generate a one-time random password)
MCC_INITIAL_PASSWORD="replace-with-a-strong-password" docker compose up -d

# 3. View logs (retrieve the generated initial password if you did not set one)
docker compose logs -f mcc-web
```

Open `http://127.0.0.1:8088` in your browser. Update to the latest release with `docker compose pull && docker compose up -d`.

### Local Python Setup

Requires **Python 3.10+**.

```sh
git clone https://github.com/CaeliaEve/Mcc-Web.git
cd Mcc-Web
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -e .
mcc-web --host 127.0.0.1 --port 8088 --data-dir ./data
```

Open `http://127.0.0.1:8088` and sign in with `MCC_INITIAL_PASSWORD` or the one-time password printed in the startup logs.

## Offline GTNH Item Catalog & Icons (Optional)

To display localized GTNH item names, tooltips, and pixel icons in the inventory, quest book, and vending machine views, build a compact read-only SQLite database from a [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) dump directory:

```sh
python scripts/build_gtnh_catalog.py \
  --dumps-dir "/path/to/neonei-exporter/dumps/<dump-id>" \
  --output ./gtnh_data/gtnh_catalog.db
```

- **Docker**: Uncomment `./gtnh_data:/gtnh_data:ro` along with `MCC_GTNH_CATALOG_DB` / `MCC_GTNH_ICONS_TAR` in `docker-compose.yml` and restart the container.
- **Local Python**: Place `gtnh_catalog.db` and `icons.tar` under `<data-dir>/gtnh_data/` and restart (falls back gracefully to registry IDs when omitted).

## Advanced Configuration & Deployment

<details>
<summary>Environment Variables Reference</summary>

#### Panel Runtime

| Variable | Description |
| --- | --- |
| `MCC_INITIAL_PASSWORD` | Initial panel password used when creating `web_config.json` for the first time (stored hashed). When unset, a random one-time password is generated and logged. Changing this variable does not overwrite an existing password. |
| `MCC_TRUSTED_PROXIES` | Comma-separated trusted reverse-proxy IPs or CIDRs (default: `127.0.0.1,::1`). |
| `MCC_DEFAULT_SERVER` | Default server address for new instances (e.g. `mc.example.com:25565`, default: `127.0.0.1:25565`). |
| `MCC_DEFAULT_AUTH_URL` | Default Yggdrasil API URL for new external-auth instances (e.g. `https://skin.example.com/api/yggdrasil`, default: empty). |
| `MCC_MS_CLIENT_ID` | Optional custom Microsoft OAuth application Client ID. |
| `MCC_GTNH_CATALOG_DB` | Optional path to `gtnh_catalog.db` (default: `<data-dir>/gtnh_data/gtnh_catalog.db`). |
| `MCC_GTNH_ICONS_TAR` | Optional path to `icons.tar` (default: `<data-dir>/gtnh_data/icons.tar`). |

#### SSH Deployment Script (`deploy/deploy.py`)

| Variable | Description |
| --- | --- |
| `MCC_REMOTE_HOST` | SSH target host and public HTTPS IP/domain (overridden by `--host`). |
| `MCC_REMOTE_USER` | SSH username (default: `root`, overridden by `--user`). |
| `MCC_REMOTE_PASS` | SSH password when no private key is supplied. |
| `MCC_SSH_KEY` | Path to SSH private key (overridden by `--ssh-key`). |
| `MCC_HTTPS_PORT` | Public Nginx HTTPS port (default: `22322`, overridden by `--https-port`). |
| `MCC_WEB_PASS` | Optional existing panel password for authenticated post-deploy smoke checks. |
| `MCC_INSECURE_TLS` | Set to `1`/`true`/`yes` for `--insecure-tls`. |
| `MCC_SSH_TRUST_UNKNOWN_HOST` | Set to `1`/`true`/`yes` for `--trust-host-key`. |

</details>

<details>
<summary>One-line <code>docker run</code> &amp; Local Image Build</summary>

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

To build the image locally, uncomment `build: .` in `docker-compose.yml` and run `docker compose up -d --build`.

</details>

<details>
<summary>Linux systemd + Nginx HTTPS Deployment</summary>

Target servers need `systemd`, Nginx (`sites-available`/`sites-enabled`), OpenSSL, Python 3.10+, and `aiohttp>=3.9` + `cryptography>=42.0` (on Debian 12 / Ubuntu LTS, using a dedicated `/opt/mcc/.venv` is recommended).

1. Create `/etc/mcc-web/env` owned by `root` with permissions `0600`:
   ```sh
   MCC_INITIAL_PASSWORD=replace-with-a-strong-password
   ```
2. Run the deployment script locally:
   ```sh
   pip install -e ".[deploy]"
   python deploy/deploy.py --host <IP_OR_DOMAIN> --setup-https
   ```

The script provisions a non-privileged `mcc` service user, installs a hardened loopback-only `systemd` unit (`127.0.0.1:8088`), generates a SAN self-signed TLS certificate if absent, and configures Nginx HTTPS proxying (default port `22322`). Only expose the HTTPS port publicly—never expose port `8088` directly.

</details>

<details>
<summary>Project Structure &amp; Local Testing</summary>

```text
Mcc-Web/
├── mcc_web/             # Web backend, multi-instance manager, 1.7.10 Forge/GTNH engine & pixel UI
├── scripts/             # Offline NeoNEI-Exporter catalog builder
├── deploy/              # Hardened systemd unit & SSH + Nginx HTTPS deployment script
├── Dockerfile           # Multi-stage non-root container image definition
├── docker-compose.yml   # Out-of-the-box Docker Compose setup
└── tests/               # Unit and contract test suites
```

```sh
pip install -e ".[dev,deploy]"
pytest
node --check mcc_web/static/app.js mcc_web/static/gtnh_views.js
```

</details>

## Acknowledgements

- [Minecraft-Console-Client](https://github.com/MCCTeam/Minecraft-Console-Client) — Thank you for the early inspiration.
- [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) — Offline GTNH item catalog and icon export support.
- [GT: New Horizons](https://github.com/GTNewHorizons) — Thank you to the GTNH community and maintainers of BetterQuesting, VendingMachine, and ModularUI2.

## Disclaimer

- This project is intended for educational use and personal server management. Always follow the rules of the Minecraft servers you play on; the author is not responsible for account bans, data loss, or other consequences resulting from violating server policies.
- This is an independent open-source project and is not affiliated with or endorsed by Mojang AB, Microsoft, MCCTeam, or the GT: New Horizons team.
- Keep your panel password, instance PINs, and account credentials secure. When hosting on a public network, always place the panel behind an HTTPS reverse proxy and never expose unencrypted ports directly.

## License

Released under the **GNU General Public License v3.0 (GPL-3.0)**. See [LICENSE](LICENSE) for details.

`Copyright (C) 2026 CaeliaEve`
