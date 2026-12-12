# Changelog

All notable changes to **MCC-web** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0] - 2026-12-13

First formal open-source release of **MCC-web**, a pure-Python headless client and Web console for **Minecraft 1.7.10 Forge / GT: New Horizons (GTNH)**.

### Core Engine
- Pure-Python `asyncio` Minecraft 1.7.10 + Forge FML handshake and Play-state protocol stack (`aiohttp` + `cryptography`), requiring no Java runtime (~33–50 MiB RSS per active instance).
- Zero-copy `memoryview` packet decoding, configurable Login vs. Play packet size guards, chat recursion depth cap, and deprecation-free AES-CFB8 stream encryption with pure-ECB shift-register fallback.
- Server-scoped `SharedServerDataStore` sharing static BetterQuesting definitions and catalog caches across multiple instances connected to the same server.
- Bounded 5-second graceful shutdown (`SIGTERM`/`SIGINT`) with clean network/task teardown and unauthenticated `/healthz` readiness probe.

### GTNH Interactive
- **Live Player Inventory & Safe Container Inspector**: Real-time synchronization of armor, main inventory, hotbar, and Backhand offhand slots with drag/click swapping, hotbar selection, single/stack item drop, right-click item use, and read-only generic container inspection (`0x2D`–`0x32`) strictly mutually exclusive with active VendingMachine sessions.
- **Dual-View BetterQuesting & 2D Choice-Reward Preset Workbench**: Chapter list view plus pan/zoom 2D quest canvas; full-screen **2D Choice-Reward Preset Workbench** featuring multi-choice spotlight filtering, 5-state node coloring, conflict counters, one-click jump to unbound quests, `Claim Preset Only` execution, drop-after-claim automation, and JSON preset import/export.
- **VendingMachine & Auto-Buy Subscriptions**: Nearby machine auto-discovery or manual coordinates, 14 GTNH coin tiers + ME Uplink balance inspection, held-coin deposit, drop-after-buy, team-online-scaled auto-buy subscriptions, and guaranteed block-keeper lock release on completion, error, or disconnect.
- **Offline GTNH Item Catalog**: `scripts/build_gtnh_catalog.py` converter turning [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) dumps into a compact read-only SQLite catalog + `icons.tar` bundle with graceful fallback to registry IDs.

### Survival Telemetry & AFK Guard
- Live hot-switching between lightweight `AFK` mode and full `GTNH Interactive` mode without restarting the Web panel, preserving `C08` interaction heartbeats for normal in-game and FTB Utilities playtime tracking.
- Real-time survival telemetry codecs (`0x03` Time Update TPS estimation, `0x06` Update Health/Food/Saturation, `0x1F` Set Experience, `0x38` Player List Item online roster).
- Configurable AFK survival guard with low-HP protection actions (auto-disconnect, alert, or `0x16` auto-respawn), reconnect backoff, and low-TPS alerting.

### Notifications & Telegram Remote Control
- Zero-extra-dependency background notification dispatcher supporting **Discord** embeds, **Telegram** HTML messages (with forum topic `thread_id`), and custom JSON **Webhooks** across 12 localized (`en` / `zh-CN`) event types with per-channel cooldowns and chat keyword matching.
- Host-operator-only outbound proxy (`MCC_NOTIFY_PROXY`) and relay base overrides (`MCC_TELEGRAM_API_BASE`, `MCC_DISCORD_API_BASE`) paired with DNS-pinned SSRF protection blocking private/loopback targets unless `MCC_NOTIFY_ALLOW_PRIVATE_URLS` is explicitly enabled.
- Opt-in **Telegram Long-Polling Remote Control** strictly gated by numeric `allowed_chat_ids` allowlists and constrained to six fixed commands (`/help`, `/status`, `/start`, `/stop`, `/relog`, and `/claim` for preset multi-choice quests), automatically rejecting mutations on PIN-locked instances.

### Backup, Audit & Security
- Portable whole-panel backup and restore (`mcc-web-backup` v1) exporting sanitized configurations by default, or encrypting credentials/tokens/webhooks via **PBKDF2-HMAC-SHA256 (200,000 iterations) + AES-256-GCM** when a passphrase is supplied.
- Bounded, secret-scrubbing audit log (`audit_log.jsonl`) recording authentication, instance lifecycle, preset, notification, backup, and remote-control operations.
- Loopback-first defaults, one-time random initial password generation with PBKDF2 password hashing, per-instance directory sandboxes and optional PIN locks, CSRF token validation, trusted-proxy-aware rate limiting, and atomic `0600` file writes.

### Web UI & PWA
- Minecraft 1.7.10 pixel-art console with dark and classic light themes, responsive desktop/mobile layout, and installable Progressive Web App (`manifest.json` + `sw.js`).
- Native `§0`–`§f` / `§k`–`§r` rich chat renderer with built-in Minecraft localization keys, obfuscated text animation, and safe clickable links.
- Microsoft OAuth device-code modal (with `?otc=` auto-prefill link), Yggdrasil external authentication, offline mode, and live English (default) / Simplified Chinese (`zh-CN`) switching.

### Packaging & Deployment
- Multi-stage non-root `Dockerfile` (UID `1000`, `linux/amd64` & `linux/arm64` published to GHCR) and loopback-bound `docker-compose.yml`.
- Hardened `deploy/mcc-web.service` (`TimeoutStopSec=15s`, `ProtectSystem=strict`, `UMask=0077`) and `deploy/deploy.py` automated SSH + Nginx HTTPS provisioner with pre-deploy configuration snapshots and `/healthz` verification.

[0.5.0]: https://github.com/CaeliaEve/Mcc-Web/releases/tag/v0.5.0
