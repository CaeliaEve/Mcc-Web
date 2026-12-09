from pathlib import Path
import re
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]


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


if __name__ == "__main__":
    unittest.main()
