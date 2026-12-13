# Changelog

All notable changes to **MCC-web** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.7.0] - 2026-12-13

### Zero-Dependency Architecture Modularization
- **Backend Route & Engine Modularization**: Decomposed `mcc_web/server.py` (~355 lines) into `mcc_web/context.py` and dedicated route modules (`routes/{auth,instances,gtnh,ops,ws}.py`), and split `GtnhClient` protocol helpers into `gtnh/{packet_tap,waypoints,slp_ping,telemetry}.py` with zero new runtime dependencies.
- **Zero-Bundler Native ES Modules & CSS `@layer` Architecture**: Split `app.js` and `gtnh_views.js` into 26 native `.mjs`/`.js` ES modules (`static/js/{core,app,gtnh}/*.mjs`) and `mc-theme.css` into 6 layered stylesheets (`tokens`, `base`, `layout`, `components`, `views`, `responsive`) served with automatic `?v=<sha8>` asset fingerprinting, immutable long-term caching, and clean `sw.js` cache invalidation.

### Runtime Optimization & Zero-Packet GTNH Observatory
- **SLP-Gated Smart Reconnect & Auth Single-Flight Rate Guard**: Reconnect attempts probe SLP before running OAuth/Yggdrasil authentication (`probing_slp` -> `authenticating` -> `connecting` -> `online`), backed by per-account async single-flight locking, HTTP 429 `Retry-After` / tiered backoff, staggered multi-instance startup jitter, SRV-normalized `SharedServerStore`, and persistent read-only `icons.tar` file-descriptor reuse (`os.pread`).
- **Lazy WebSocket View Subscription & `fleet_digest` Broadcast**: Clients connect with `?lazy=1&tab=...`, streaming lightweight `inventory_summary` badges while off the Inventory tab and full snapshots on `subscribe_view`, paired with a 2.0-second single-serialized `fleet_digest` summary broadcast.
- **`0x03` Zero-Packet GTNH Observatory & Full Moon Pre-Alert**: Derives in-game Day count, clock, sunrise/sunset ETA, 8 lunar phases, TPS-scaled Full Moon ETA, and frozen-daylight detection (`doDaylightCycle=false`) purely from passive `0x03` Time Update packets; adds the Observatory badge/popover in the telemetry bar and an opt-in `moon_phase` pre-alert notification event with per-cycle deduplication.

### Touch-Native 4-Breakpoint Mobile & Tablet Pixel UI
- **4-Breakpoint Adaptive Pixel Shell**: Full desktop (`>1180px`), tablet (`768px–1180px`) with a 64px expandable avatar rail + 320px slide-out 2D Quest Inspector, phone landscape (`640px–768px`) with a 52px left vertical icon rail, and phone portrait (`<640px`) with a compact single-row top capsule + 5-slot mode-aware Bottom Tab Bar, safe-area insets (`viewport-fit=cover`), `visualViewport` keyboard docking, and Bottom Sheet modals.
- **Native Multi-Pointer Touch Interactions**: 2-finger pinch-to-zoom + damped momentum pan on the 2D Quest canvas with floating 44×44px FABs and 3-snap Bottom Sheet Inspector (`collapsed`/`half`/`full`), two-tap swap + 450ms long-press Touch Action Sheet for Backpack & Container slots, horizontal `scroll-snap` Vending coin strip, and `visibilitychange`-paused background timers.

### Team Security Governance (Zero Extra Dependencies)
- **Lightweight RBAC (`Admin` / `Operator` / `Viewer`)**: Fully backwards-compatible with legacy single-password `web_config.json`; supports scoped multi-user accounts (`allowed_instances`), strict API/WS permission enforcement, and automatic `known_seed` stripping for read-only `Viewer` accounts.
- **Pure-Stdlib RFC 6238 TOTP 2FA & Inline QR SVG**: 30-second HMAC-SHA1 TOTP with ±1 skew window, persistent anti-replay step tracking, 8 PBKDF2-hashed one-time recovery codes, and a built-in pure-Python auto-sizing ISO/IEC 18004 QR Code SVG encoder (Versions 1–8 ECC-L) with zero external libraries or image requests.
- **Host-Only Named Proxy Pool (`MCC_PROXY_POOL_<ALIAS>`) & Dual-Layer TokenBucket Rate Limiting**: Per-instance proxy selection restricted strictly to host-defined alias names (forbidding raw URL SSRF), paired with monotonic per-IP API/SLP and per-`(token, instance)` Minecraft-write `TokenBucket` rate limiters.

## [0.6.0] - 2026-12-13

### Protocol Engine & Memory Optimization
- **Streaming Zero-Allocation Play Packet Skipper**: High-volume unused Play-state packets (`0x21` Chunk Data, `0x26` Map Chunk Bulk, `0x22` Multi Block Change, `0x23` Block Change, `0x2A` Particle, `0x35` Update Tile Entity, etc.) are drained directly from the decrypted TCP stream without allocating payload buffers or decompressing unused zlib frames, cutting sustained GTNH base bandwidth and GC pressure dramatically.
- **Protocol Packet Tap Ring Buffer (`#packet-tap-modal`)**: Bounded 256-entry diagnostic ring buffer (`GET /api/instances/{id}/packet-tap`, `POST /api/instances/{id}/packet-tap/clear`) tracking RX/TX packet & byte counters, streaming-skipped packet/byte savings, top Forge `0x3F` / `0x17` custom channels, FML discriminators, and filterable live packet inspection in the Web UI.

### Outbound Networking, DNS SRV & Loginless Server Probe
- **Pure-Python `_minecraft._tcp` DNS SRV Resolver**: RFC 2782 priority/weight-aware UDP + TCP fallback SRV resolution reading system resolvers or `MCC_DNS_SERVERS`, toggleable via `MCC_DISABLE_SRV`.
- **SOCKS5 / SOCKS5h / HTTP CONNECT Outbound Tunneling**: Host-operator-only `MCC_MC_PROXY` (`socks5://`, `socks5h://`, `http://`) for Minecraft TCP & SLP probes and `MCC_AUTH_PROXY` (`http://`, `https://`) for Microsoft / Mojang / Yggdrasil authentication, surfaced as sanitized scheme + host badges via `GET /api/network/egress`.
- **Loginless 1.7.10 SLP Status & RTT Probe**: `GET /api/instances/{id}/ping` and `POST /api/ping` (`0x00` status handshake + `0x01` ping/pong) with DNS-pinned SSRF protection on ad-hoc hosts, inline `Test` buttons in Add/Edit Instance modals, and a collapsible probe card showing online status, true RTT ms, player count/sample, protocol version, Forge `modinfo` count / local `mod_diff`, and SRV indicator.

### GTNH Radar, Waypoints & Repeatable Quests
- **Nearby Player Entity Radar & Alert Event**: Tracks `0x0C` Spawn Player, `0x13` Destroy Entities, and movement packets (`0x14`–`0x18`) to maintain real-time nearby player distances and coordinates in the telemetry bar popover, paired with a new `nearby_player` notification event across Discord, Telegram, and Webhooks.
- **Waypoints, Automatic Death History & Compliant Seed Capture (`#waypoints-modal`)**: Per-instance atomic `0600` `waypoints.json` store (`GET`/`POST`/`DELETE /api/instances/{id}/waypoints`) with automatic death-coordinate recording, category filters (`All` / `Death` / `Vein` / `Machine` / `Vending` / `Custom`), current-position quick save, one-click coordinate copy, and passive `/seed` chat capture.
- **BetterQuesting Repeatable Quest Cooldowns**: Computes exact `repeatable`, `repeat_cooldown_seconds`, `next_claim_at`, `repeatable_cooldown_count`, and `next_repeat_ready_in` from BQ completion timestamps and `repeattime` ticks, rendered as live 1-second pixel countdown badges (`Cooldown · 2h 15m` / `Repeatable · Ready`) in both Quest List and 2D Quest Inspector views plus toolbar summary pills.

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

[0.6.0]: https://github.com/CaeliaEve/Mcc-Web/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/CaeliaEve/Mcc-Web/releases/tag/v0.5.0
