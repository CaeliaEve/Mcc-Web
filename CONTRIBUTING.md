# Contributing to MCC-web

Thank you for your interest in contributing to **MCC-web**. The guidelines below keep the codebase lightweight, auditable, and easy to deploy.

## Local Development Setup

Requires **Python 3.10+** (tested on Python `3.10`–`3.13`) and **Node.js 20+** (used strictly for frontend JavaScript syntax validation).

```sh
git clone https://github.com/CaeliaEve/Mcc-Web.git
cd Mcc-Web
python -m venv .venv
# Linux / macOS:      source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev,deploy]"

# Run locally on loopback
mcc-web --host 127.0.0.1 --port 8088 --data-dir ./data
```

## Core Engineering Principles

1. **Zero Extra Runtime Dependencies**: Production runtime dependencies in `pyproject.toml` and `requirements.txt` are intentionally limited to **`aiohttp`** and **`cryptography`**. Do not add third-party runtime packages when Python's standard library suffices, and do not introduce a frontend build step or Java dependency.
2. **Bilingual `i18n` Parity (`en` & `zh-CN`)**: English (`en`) is the default UI language, paired with Simplified Chinese (`zh-CN`). Every new or modified translation key in `mcc_web/static/i18n.js` (and localized notification/bot templates in `mcc_web/notifications.py`) must exist in **both** locales with matching placeholders.
3. **DOM & Security Discipline**:
   - Keep element IDs referenced via `$()` / `document.getElementById()` in `app.js` and `gtnh_views.js` synchronized with `mcc_web/static/index.html` (`tests/test_frontend.py` enforces this contract).
   - Escape untrusted player/server/chat strings before inserting HTML, enforce CSRF checks on state-mutating HTTP endpoints, write sensitive files atomically with `0600` permissions, and never commit real server IPs, tokens, or credentials.

## Pre-Submission Checks

Run both checks locally before opening a Pull Request—CI runs the exact same commands across Python `3.10`–`3.13`:

```sh
# 1. Validate syntax of all four static JavaScript files
node --check mcc_web/static/i18n.js mcc_web/static/app.js mcc_web/static/gtnh_views.js mcc_web/static/sw.js

# 2. Run the full test suite (530+ unit and contract tests)
python -m pytest
```

## Pull Request Process

1. Create a focused branch from `main` addressing a single bug fix or cohesive feature.
2. Add or update unit/API/frontend contract tests under `tests/` covering your change.
3. Update `README.md`, `README.en.md`, `.env.example`, or `CHANGELOG.md` if configuration flags or user-visible behavior changed.
4. Ensure `node --check` and `python -m pytest` pass with zero failures and zero warnings.

## License

By contributing to `MCC-web`, you agree that your contributions will be licensed under the **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)**, matching [LICENSE](LICENSE).
