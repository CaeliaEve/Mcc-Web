from pathlib import Path
import re
import unittest

import mcc_web


REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_ENV_VARS = (
    "MCC_INITIAL_PASSWORD",
    "MCC_TRUSTED_PROXIES",
    "MCC_DEFAULT_SERVER",
    "MCC_DEFAULT_AUTH_URL",
    "MCC_MS_CLIENT_ID",
    "MCC_GTNH_CATALOG_DB",
    "MCC_GTNH_ICONS_TAR",
    "MCC_MC_PROXY",
    "MCC_AUTH_PROXY",
    "MCC_DNS_SERVERS",
    "MCC_DISABLE_SRV",
    "MCC_NOTIFY_PROXY",
    "MCC_TELEGRAM_API_BASE",
    "MCC_DISCORD_API_BASE",
    "MCC_NOTIFY_ALLOW_PRIVATE_URLS",
    "MCC_REMOTE_HOST",
    "MCC_REMOTE_USER",
    "MCC_REMOTE_PASS",
    "MCC_SSH_KEY",
    "MCC_HTTPS_PORT",
    "MCC_WEB_PASS",
    "MCC_INSECURE_TLS",
    "MCC_SSH_TRUST_UNKNOWN_HOST",
)


class DockerPackagingTests(unittest.TestCase):
    def test_dockerfile_multistage_non_root_and_healthcheck_contract(self):
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        for expected in (
            "FROM python:3.12-slim AS builder",
            "FROM python:3.12-slim AS runtime",
            'org.opencontainers.image.licenses="GPL-3.0-or-later"',
            'org.opencontainers.image.source="https://github.com/CaeliaEve/Mcc-Web"',
            "useradd --uid 1000 --gid mcc",
            "chmod 700 /data",
            "COPY --from=builder /opt/venv /opt/venv",
            'VOLUME ["/data"]',
            "USER mcc",
            "EXPOSE 8088",
            "STOPSIGNAL SIGTERM",
            "http://127.0.0.1:8088/healthz",
            'ENTRYPOINT ["python", "-m", "mcc_web.main"]',
            'CMD ["--host", "0.0.0.0", "--port", "8088", "--data-dir", "/data"]',
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, dockerfile)
        self.assertNotIn("USER root", dockerfile)

    def test_dockerignore_excludes_secrets_runtime_data_and_tests(self):
        entries = {
            line.strip()
            for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        for required in (
            ".git",
            ".github",
            ".venv",
            "scratch",
            "data",
            "instances",
            "gtnh_data",
            "tests",
            "web_config.json",
            "credentials.json",
            "ms_token.json",
            "*.db",
            "*.tar",
        ):
            with self.subTest(entry=required):
                self.assertIn(required, entries)

    def test_docker_compose_uses_ghcr_non_privileged_loopback_and_named_volume(self):
        compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertNotRegex(compose, r"(?m)^version:")
        for expected in (
            "image: ghcr.io/caeliaeve/mcc-web:latest",
            "restart: unless-stopped",
            "init: true",
            "no-new-privileges:true",
            '"127.0.0.1:8088:8088"',
            "mcc-data:/data",
            "MCC_INITIAL_PASSWORD: ${MCC_INITIAL_PASSWORD:-}",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, compose)
        ipv4_literals = set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", compose))
        self.assertTrue(
            ipv4_literals <= {"127.0.0.1", "0.0.0.0"},
            f"Unexpected hardcoded IPv4 literals in docker-compose.yml: {sorted(ipv4_literals)}",
        )

    def test_docker_workflow_smoke_tests_before_multi_arch_ghcr_publish(self):
        workflow = (REPO_ROOT / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
        for expected in (
            "smoke-test:",
            "publish:",
            "needs: smoke-test",
            "if: github.event_name != 'pull_request'",
            "packages: write",
            "registry: ghcr.io",
            "platforms: linux/amd64,linux/arm64",
            "http://127.0.0.1:18088/healthz",
            "http://127.0.0.1:18088/api/status",
            "docker/setup-qemu-action@v3",
            "docker/build-push-action@v6",
            "provenance: false",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, workflow)

    def test_version_alignment_across_pyproject_package_and_frontend_badges(self):
        pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"\s*$', pyproject)
        self.assertIsNotNone(match, "Missing version field in pyproject.toml")
        pyproject_version = match.group(1)

        self.assertEqual(pyproject_version, mcc_web.__version__)
        for metadata_snippet in (
            'license = {text = "GPL-3.0-or-later"}',
            '"Programming Language :: Python :: 3.13"',
            "keywords = [",
            'Changelog = "https://github.com/CaeliaEve/Mcc-Web/blob/main/CHANGELOG.md"',
        ):
            with self.subTest(metadata=metadata_snippet):
                self.assertIn(metadata_snippet, pyproject)

        index_html = (REPO_ROOT / "mcc_web" / "static" / "index.html").read_text(encoding="utf-8")
        badge_tag = f"v{mcc_web.__version__}"
        self.assertIn(f'<span class="mc-badge">{badge_tag}</span>', index_html)
        self.assertIn(f'<span class="mc-about-tag">{badge_tag}</span>', index_html)

    def test_gitignore_and_dockerignore_cover_v05_runtime_secrets_without_breaking_build(self):
        gitignore_entries = {
            line.strip()
            for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        dockerignore_entries = {
            line.strip()
            for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        sensitive_runtime_files = (
            "notifications.json",
            "quest_choice_presets.json",
            "audit_log.jsonl",
            "afk_config.json",
            "vending_auto_buy.json",
            "waypoints.json",
            "*.mcc-backup.json",
        )
        for entry in sensitive_runtime_files:
            with self.subTest(entry=entry):
                self.assertIn(entry, gitignore_entries)
                self.assertIn(entry, dockerignore_entries)

        self.assertIn("!.env.example", gitignore_entries)
        self.assertIn("backups/", gitignore_entries)
        self.assertIn("backups", dockerignore_entries)

        for build_required in (
            "README.md",
            "LICENSE",
            "pyproject.toml",
            "requirements.txt",
            "mcc_web",
        ):
            with self.subTest(build_required=build_required):
                self.assertNotIn(build_required, dockerignore_entries)
                self.assertNotIn(f"{build_required}/", dockerignore_entries)

    def test_open_source_governance_env_template_and_ci_release_contracts(self):
        required_files = (
            "README.md",
            "README.en.md",
            "CHANGELOG.md",
            "SECURITY.md",
            "CONTRIBUTING.md",
            ".env.example",
            ".github/dependabot.yml",
            ".github/PULL_REQUEST_TEMPLATE.md",
            ".github/ISSUE_TEMPLATE/bug_report.yml",
            ".github/ISSUE_TEMPLATE/feature_request.yml",
            ".github/ISSUE_TEMPLATE/config.yml",
            ".github/workflows/release.yml",
        )
        for rel_path in required_files:
            with self.subTest(path=rel_path):
                target = REPO_ROOT / rel_path
                self.assertTrue(target.is_file(), f"Missing required file: {rel_path}")
                self.assertGreater(len(target.read_text(encoding="utf-8").strip()), 0)

        env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        readme_zh = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        readme_en = (REPO_ROOT / "README.en.md").read_text(encoding="utf-8")
        for var_name in EXPECTED_ENV_VARS:
            with self.subTest(env_var=var_name):
                self.assertIn(var_name, env_example)
                self.assertIn(var_name, readme_zh)
                self.assertIn(var_name, readme_en)

        ipv4_literals = set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", env_example))
        self.assertTrue(
            ipv4_literals <= {"127.0.0.1", "0.0.0.0"},
            f"Unexpected hardcoded IPv4 literals in .env.example: {sorted(ipv4_literals)}",
        )

        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertRegex(changelog, rf"(?m)^## \[{re.escape(mcc_web.__version__)}\]\s+-")

        ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("branches: [main]", ci_yml)
        self.assertNotIn("master", ci_yml)
        for py_ver in ("3.10", "3.11", "3.12", "3.13"):
            with self.subTest(python_version=py_ver):
                self.assertIn(f'"{py_ver}"', ci_yml)
        for js_file in (
            "mcc_web/static/i18n.js",
            "mcc_web/static/app.js",
            "mcc_web/static/gtnh_views.js",
            "mcc_web/static/sw.js",
        ):
            with self.subTest(js_file=js_file):
                self.assertIn(js_file, ci_yml)

        release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        for snippet in ("tags:", '"v*"', "contents: write", "CHANGELOG.md", "softprops/action-gh-release@v2"):
            with self.subTest(release_snippet=snippet):
                self.assertIn(snippet, release_yml)


if __name__ == "__main__":
    unittest.main()
