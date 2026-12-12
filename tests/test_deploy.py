import io
import os
from contextlib import redirect_stderr
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from deploy import deploy


DEPLOY_DIR = Path(__file__).resolve().parents[1] / "deploy"


class DeployArgumentsTests(unittest.TestCase):
    def test_defaults_without_environment_variables(self):
        with patch.dict(os.environ, {}, clear=True):
            args = deploy.parse_args([])

        self.assertEqual(args.host, "")
        self.assertEqual(args.user, "root")
        self.assertEqual(args.ssh_key, "")
        self.assertEqual(args.https_port, 22322)
        self.assertFalse(args.setup_https)
        self.assertFalse(args.insecure_tls)
        self.assertFalse(args.trust_host_key)
        self.assertFalse(args.skip_public_check)

    def test_defaults_from_environment_variables(self):
        env = {
            "MCC_REMOTE_HOST": "panel.example.com",
            "MCC_REMOTE_USER": "deployer",
            "MCC_SSH_KEY": "/keys/deploy",
            "MCC_HTTPS_PORT": "24443",
            "MCC_INSECURE_TLS": "true",
            "MCC_SSH_TRUST_UNKNOWN_HOST": "yes",
        }
        with patch.dict(os.environ, env, clear=True):
            args = deploy.parse_args([])

        self.assertEqual(args.host, "panel.example.com")
        self.assertEqual(args.user, "deployer")
        self.assertEqual(args.ssh_key, "/keys/deploy")
        self.assertEqual(args.https_port, 24443)
        self.assertTrue(args.insecure_tls)
        self.assertTrue(args.trust_host_key)

    def test_rejects_invalid_https_ports(self):
        for port in ("0", "70000"):
            for source, argv, env in (
                ("command line", ["--https-port", port], {}),
                ("environment", [], {"MCC_HTTPS_PORT": port}),
            ):
                with self.subTest(port=port, source=source):
                    with patch.dict(os.environ, env, clear=True), redirect_stderr(io.StringIO()):
                        with self.assertRaises(SystemExit) as error:
                            deploy.parse_args(argv)
                    self.assertEqual(error.exception.code, 2)


class DeployConfigurationTests(unittest.TestCase):
    def test_nginx_https_and_websocket_proxy(self):
        config = deploy.render_nginx_conf(https_port=24443)
        for directive in (
            "listen 24443 ssl",
            "listen [::]:24443 ssl",
            "ssl_protocols TLSv1.2 TLSv1.3;",
            "add_header X-Content-Type-Options nosniff",
            "add_header X-Frame-Options SAMEORIGIN",
            "location /ws {",
        ):
            with self.subTest(directive=directive):
                self.assertIn(directive, config)

        ws_location = config.split("location /ws {", 1)[1].split("}", 1)[0]
        for directive in (
            "proxy_http_version 1.1;",
            "proxy_set_header Upgrade $http_upgrade;",
            "proxy_set_header Connection $mcc_connection_upgrade;",
            "proxy_set_header X-Forwarded-For $remote_addr;",
            "proxy_set_header X-Real-IP $remote_addr;",
            "proxy_set_header X-Forwarded-Proto https;",
        ):
            with self.subTest(directive=directive):
                self.assertIn(directive, ws_location)

    def test_nginx_rejects_invalid_ports(self):
        for port_name in ("https_port", "backend_port"):
            for port in (0, 70000):
                with self.subTest(port_name=port_name, port=port):
                    with self.assertRaises(ValueError):
                        deploy.render_nginx_conf(**{port_name: port})

    def test_openssl_san_for_ipv4_ipv6_and_dns(self):
        for host, expected in (
            ("192.0.2.10", "IP.1 = 192.0.2.10"),
            ("2001:db8::10", "IP.1 = 2001:db8::10"),
            ("panel.example.com", "DNS.1 = panel.example.com"),
        ):
            with self.subTest(host=host):
                self.assertIn(expected, deploy.render_openssl_ext(host).splitlines())

    def test_openssl_rejects_invalid_hosts(self):
        for host in (
            "panel.example.com\nDNS.2 = other.example.com",
            "panel.example.com\r",
            "",
            "https://panel.example.com",
            "panel.example.com:22322",
        ):
            with self.subTest(host=host):
                with self.assertRaises(ValueError):
                    deploy.render_openssl_ext(host)

    def test_ssh_key_takes_precedence_over_password(self):
        kwargs = deploy.build_ssh_connect_kwargs(
            "panel.example.com", "deployer", ssh_key="/keys/deploy", password="test-password"
        )
        self.assertEqual(kwargs["key_filename"], "/keys/deploy")
        self.assertNotIn("password", kwargs)

    def test_ssh_uses_password_without_key(self):
        kwargs = deploy.build_ssh_connect_kwargs(
            "panel.example.com", "deployer", password="test-password"
        )
        self.assertEqual(kwargs["password"], "test-password")
        self.assertNotIn("key_filename", kwargs)


class DeployFileTests(unittest.TestCase):
    def test_systemd_service_contract(self):
        service = (DEPLOY_DIR / "mcc-web.service").read_text(encoding="utf-8")
        lines = service.splitlines()
        for directive in (
            "User=mcc",
            "Group=mcc",
            "TimeoutStopSec=15s",
            "NoNewPrivileges=true",
            "ProtectSystem=strict",
            "ReadWritePaths=/opt/mcc",
            "EnvironmentFile=-/etc/mcc-web/env",
        ):
            with self.subTest(directive=directive):
                self.assertIn(directive, lines)
        exec_start = next((line for line in lines if line.startswith("ExecStart=")), "")
        self.assertIn("--host 127.0.0.1 --port 8088", exec_start)
        self.assertNotIn("User=root", lines)

    def test_permissions_and_backup_commands_and_healthz_check(self):
        perms_cmd = deploy.build_permissions_command()
        for path in (
            "/opt/mcc/web_config.json",
            "/opt/mcc/credentials.json",
            "/opt/mcc/ms_token.json",
            "/opt/mcc/notifications.json",
            "/opt/mcc/quest_choice_presets.json",
            "/opt/mcc/instances/instances.json",
            "/opt/mcc/instances/*/credentials.json",
            "/opt/mcc/instances/*/ms_token.json",
        ):
            with self.subTest(sensitive_path=path):
                self.assertIn(path, perms_cmd)
        self.assertIn("chmod 600", perms_cmd)
        self.assertIn("chmod 700 /opt/mcc/backups", perms_cmd)

        backup_cmd = deploy.build_predeploy_backup_command("/opt/mcc", keep=5)
        self.assertIn("umask 077", backup_cmd)
        self.assertIn("/opt/mcc", backup_cmd)
        self.assertIn("backups", backup_cmd)
        self.assertIn("ms_token.json", backup_cmd)
        self.assertIn("notifications.json", backup_cmd)
        self.assertIn("quest_choice_presets.json", backup_cmd)
        self.assertIn("vending_auto_buy.json", backup_cmd)
        self.assertIn("instances/*/vending_auto_buy.json", backup_cmd)
        self.assertIn("chmod 600", backup_cmd)
        self.assertIn("tail -n +6", backup_cmd)
        self.assertIn('while IFS= read -r d; do [ -n "$d" ] && rm -rf -- "$d"; done', backup_cmd)
        self.assertNotIn("xargs", backup_cmd)

        spaced_cmd = deploy.build_predeploy_backup_command("/opt/mcc panel", keep=3)
        self.assertIn("data_root='/opt/mcc panel'", spaced_cmd)

        for bad_dir in ("relative/path", "/opt/mcc\nrm -rf /", "/opt/mcc\r"):
            with self.subTest(bad_dir=bad_dir):
                with self.assertRaises(ValueError):
                    deploy.build_predeploy_backup_command(bad_dir)
        for bad_keep in (0, -1, True):
            with self.subTest(bad_keep=bad_keep):
                with self.assertRaises(ValueError):
                    deploy.build_predeploy_backup_command("/opt/mcc", keep=bad_keep)

        compile(deploy.BACKEND_CHECK, "BACKEND_CHECK", "exec")
        self.assertIn("'/healthz'", deploy.BACKEND_CHECK)
        self.assertIn("'/api/status'", deploy.BACKEND_CHECK)

    def test_deploy_source_has_no_legacy_credentials_or_plaintext_forwarding(self):
        source = (DEPLOY_DIR / "deploy.py").read_text(encoding="utf-8")
        for legacy in ("admin123456", "-A PREROUTING -p tcp --dport 80", "INI_CHECK", "MinecraftClient.ini"):
            with self.subTest(legacy=legacy):
                self.assertNotIn(legacy, source)
        ipv4_literals = set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", source))
        self.assertTrue(
            ipv4_literals <= {"127.0.0.1", "0.0.0.0"},
            f"Unexpected hardcoded IPv4 literals in deploy.py: {sorted(ipv4_literals)}",
        )
