# Security Policy

## Supported Versions

Security fixes are published for the latest `0.5.x` minor release series.

| Version | Supported |
| --- | --- |
| `0.5.x` | Yes |
| `< 0.5.0` | No |

## Reporting a Vulnerability

**Do not report security vulnerabilities through public GitHub Issues, Discussions, or Pull Requests.**

Please disclose suspected vulnerabilities privately via **GitHub Private Vulnerability Reporting**:

- <https://github.com/CaeliaEve/Mcc-Web/security/advisories/new>

When submitting a report, please include:

1. Affected version or commit SHA and deployment mode (Docker, `systemd`, or local Python).
2. Minimal reproduction steps or proof-of-concept request/packet flow.
3. Assessment of impact and any configuration prerequisites (e.g., network exposure, authentication state).

**Never include live panel passwords, instance PINs, Microsoft OAuth / Yggdrasil tokens, Discord/Telegram bot credentials, private server IPs, or unredacted runtime files in any report or issue.**

We aim to acknowledge reports within **72 hours** and coordinate remediation before public disclosure.

## Production Deployment Security Baseline

Operators running `MCC-web` outside a strictly local workstation should enforce the following baseline:

- **Loopback Binding + HTTPS Reverse Proxy**: Bind the application to `127.0.0.1:8088` (default in `docker-compose.yml` and `deploy/mcc-web.service`) and terminate TLS via Nginx or Caddy. Never expose plaintext HTTP port `8088` directly to untrusted networks, and restrict `MCC_TRUSTED_PROXIES` to the exact IP/CIDR of your reverse proxy.
- **Initial Password & Instance PINs**: Rotate any auto-generated one-time initial password immediately after first login, and protect shared or high-value accounts with per-instance PIN locks.
- **Filesystem Permissions & Non-Root Execution**: Run under an unprivileged account (container UID `1000` or dedicated `mcc` system user) with `0700` data/backup directories and `0600` permissions on runtime state files (`web_config.json`, `credentials.json`, `ms_token.json`, `notifications.json`, `quest_choice_presets.json`, `audit_log.jsonl`).
- **Telegram Remote-Control Allowlist**: Only enable Telegram Long-Polling remote control when paired with explicit numeric chat IDs in `allowed_chat_ids`. Keep sensitive accounts PIN-locked so bot commands cannot mutate their state.
- **Outbound SSRF & Proxy Isolation**: Keep `MCC_NOTIFY_ALLOW_PRIVATE_URLS=false` unless local-network webhook targets are explicitly required. Outbound proxies (`MCC_NOTIFY_PROXY`) and API relays (`MCC_TELEGRAM_API_BASE`, `MCC_DISCORD_API_BASE`) are intentionally restricted to host environment configuration and cannot be modified from the Web UI.
- **Encrypted Backups**: Backups omit secrets by default. Whenever exporting a backup bundle with `include_secrets` enabled, use a strong passphrase (encrypted via PBKDF2-HMAC-SHA256 + AES-256-GCM) and store `.mcc-backup.json` archives with `0600` permissions.
