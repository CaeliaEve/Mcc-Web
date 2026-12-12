import unittest
import tempfile
import os
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from mcc_web.config import ConfigManager, TOKEN_LIFETIME

SAMPLE_INI = """
[Main]
[Main.General]
Server = { Host = "mc.example.com" }
[ChatBot.AutoRelog]
Enabled = false
Delay = { min = 3.0, max = 3.0 }
Retries = -1
Ignore_Kick_Message = false
Kick_Messages = [ "Connection has been lost", ]
[ChatBot.AntiAFK]
Enabled = false
Delay = { min = 60.0, max = 60.0 }
Command = "/ping"
"""

class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.ini_path = os.path.join(self.tmp_dir.name, "MinecraftClient.ini")
        with open(self.ini_path, "w", encoding="utf-8") as f:
            f.write(SAMPLE_INI)
        self.web_config_path = os.path.join(self.tmp_dir.name, "web_config.json")
        with patch.dict(os.environ, {"MCC_INITIAL_PASSWORD": ""}):
            with self.assertLogs("mcc_web.config", level="WARNING") as logs:
                self.mgr = ConfigManager(self.web_config_path, self.ini_path)
        self.initial_password_log = logs.output[0]

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_blank_or_unset_initial_password_is_random_and_only_logged_once(self):
        password = self.mgr.generated_initial_password
        self.assertRegex(password, r"^[A-Za-z0-9_-]{16}$")
        self.assertIn(password, self.initial_password_log)
        self.assertTrue(self.mgr.verify_password(password))
        self.assertFalse(self.mgr.verify_password("admin123456"))
        raw = Path(self.web_config_path).read_text(encoding="utf-8")
        self.assertNotIn(password, raw)
        self.assertTrue(json.loads(raw)["must_change_password"])
        self.assertRegex(self.mgr.data["password_hash"], r"^pbkdf2_sha256\$")

        with patch.dict(os.environ):
            os.environ.pop("MCC_INITIAL_PASSWORD", None)
            other_path = Path(self.tmp_dir.name) / "other" / "web_config.json"
            other = ConfigManager(str(other_path))
            self.assertNotEqual(other.generated_initial_password, password)
            with self.assertNoLogs("mcc_web.config", level="WARNING"):
                reopened = ConfigManager(self.web_config_path)
        self.assertIsNone(reopened.generated_initial_password)
        self.assertTrue(reopened.data["must_change_password"])
        self.assertTrue(reopened.verify_password(password))

    def test_auth_verify(self):
        self.mgr.set_password("my_secret_123")
        self.assertTrue(self.mgr.verify_password("my_secret_123"))
        self.assertFalse(self.mgr.verify_password("wrong_password"))

    def test_new_password_hash_uses_pbkdf2(self):
        self.mgr.set_password("new_password")
        self.assertRegex(
            self.mgr.data["password_hash"], r"^pbkdf2_sha256\$200000\$[0-9a-f]{32}\$[0-9a-f]{64}$"
        )
        self.assertTrue(self.mgr.verify_password("new_password"))
        self.assertIs(self.mgr.verify_password("wrong_password"), False)

    def test_legacy_salted_password_compatibility(self):
        salt = "0123456789abcdef"
        digest = hashlib.sha256((salt + "old_pwd").encode("utf-8")).hexdigest()
        self.mgr.data["password_hash"] = f"{salt}${digest}"
        self.assertTrue(self.mgr.verify_password("old_pwd"))
        self.assertFalse(self.mgr.verify_password("wrong_pwd"))

    def test_malformed_pbkdf2_password_hash_is_rejected(self):
        for iterations in ("not-a-number", "0", "99999999999999999999"):
            with self.subTest(iterations=iterations):
                self.mgr.data["password_hash"] = f"pbkdf2_sha256${iterations}$salt$" + "0" * 64
                self.assertIs(self.mgr.verify_password("any_password"), False)

    def test_initial_password_environment_applies_only_to_new_config(self):
        config_path = os.path.join(self.tmp_dir.name, "initial", "web_config.json")
        self.assertFalse(os.path.exists(config_path))
        with patch.dict(os.environ, {"MCC_INITIAL_PASSWORD": "  initial_secret  \t"}):
            mgr = ConfigManager(config_path, self.ini_path)
        self.assertTrue(os.path.isfile(config_path))
        self.assertTrue(mgr.verify_password("initial_secret"))
        self.assertFalse(mgr.verify_password("admin123456"))
        self.assertFalse(mgr.data["must_change_password"])
        self.assertIsNone(mgr.generated_initial_password)

        with patch.dict(os.environ, {"MCC_INITIAL_PASSWORD": "different_secret"}):
            reloaded = ConfigManager(config_path, self.ini_path)
        self.assertTrue(reloaded.verify_password("initial_secret"))
        self.assertFalse(reloaded.verify_password("different_secret"))

    def test_legacy_unsalted_password_compatibility(self):
        legacy_hash = hashlib.sha256("old_pwd".encode("utf-8")).hexdigest()
        self.mgr.data["password_hash"] = legacy_hash
        self.assertTrue(self.mgr.verify_password("old_pwd"))
        self.assertFalse(self.mgr.verify_password("wrong_pwd"))

    def test_token_creation_and_check(self):
        with patch("mcc_web.config.time.time", return_value=1000):
            token = self.mgr.create_token()
            self.assertTrue(self.mgr.validate_token(token))
        raw = Path(self.web_config_path).read_text(encoding="utf-8")
        self.assertNotIn(token, raw)
        self.assertEqual(json.loads(raw)["tokens"], [{
            "hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "expires_at": 1000 + TOKEN_LIFETIME,
        }])
        self.assertFalse(self.mgr.validate_token("invalid_token_xyz"))
        self.assertFalse(self.mgr.validate_token("无效"))
        self.assertFalse(self.mgr.revoke_token("无效"))

    def test_legacy_tokens_migrate_to_hashes_and_remain_revocable(self):
        legacy = ("legacy_token", "旧会话")
        path = Path(self.web_config_path)
        path.write_text(json.dumps({**self.mgr.data, "tokens": list(legacy)}), encoding="utf-8")
        with patch("mcc_web.config.time.time", return_value=1000):
            reloaded = ConfigManager(self.web_config_path)
            for token in legacy:
                self.assertTrue(reloaded.validate_token(token))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["tokens"], [
                {"hash": hashlib.sha256(token.encode("utf-8")).hexdigest(), "expires_at": 1000 + TOKEN_LIFETIME}
                for token in legacy
            ])
            self.assertTrue(reloaded.revoke_token(legacy[1]))
            self.assertFalse(reloaded.validate_token(legacy[1]))

    def test_expired_tokens_are_pruned_by_load_create_validate_and_revoke(self):
        path = Path(self.web_config_path)
        for operation in ("load", "create", "validate", "revoke"):
            with self.subTest(operation=operation):
                with patch("mcc_web.config.time.time", return_value=1000):
                    expiring = self.mgr.create_token()
                with patch("mcc_web.config.time.time", return_value=1000 + TOKEN_LIFETIME):
                    if operation == "load":
                        self.mgr = ConfigManager(self.web_config_path)
                    elif operation == "create":
                        token = self.mgr.create_token()
                        self.assertTrue(self.mgr.validate_token(token))
                    else:
                        self.assertFalse(getattr(self.mgr, f"{operation}_token")(expiring))
                    stored = json.loads(path.read_text(encoding="utf-8"))["tokens"]
                    self.assertNotIn(hashlib.sha256(expiring.encode()).hexdigest(), [entry["hash"] for entry in stored])
                    self.assertEqual(len(stored), 1 if operation == "create" else 0)
                    if operation == "create":
                        self.mgr.revoke_token(token)

    def test_token_limit_evicts_the_oldest_session(self):
        tokens = [self.mgr.create_token() for _ in range(51)]
        self.assertEqual(len(self.mgr.data["tokens"]), 50)
        self.assertFalse(self.mgr.validate_token(tokens[0]))
        self.assertTrue(all(self.mgr.validate_token(token) for token in tokens[1:]))

    def test_password_change_persists_flag_and_revocation_together(self):
        old_password = self.mgr.generated_initial_password
        token = self.mgr.create_token()
        with patch.object(self.mgr, "_save_web_config", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.mgr.set_password("new-password")
        self.assertTrue(self.mgr.verify_password(old_password))
        self.assertTrue(self.mgr.validate_token(token))
        self.assertTrue(self.mgr.data["must_change_password"])

        self.mgr.set_password("new-password")
        reloaded = ConfigManager(self.web_config_path)
        self.assertFalse(reloaded.verify_password(old_password))
        self.assertTrue(reloaded.verify_password("new-password"))
        self.assertFalse(reloaded.validate_token(token))
        self.assertFalse(reloaded.data["must_change_password"])

    def test_revoke_token_persists(self):
        token = self.mgr.create_token()
        other = self.mgr.create_token()
        self.assertTrue(self.mgr.validate_token(token))
        self.assertTrue(self.mgr.revoke_token(token))
        self.assertFalse(self.mgr.validate_token(token))
        self.assertIs(self.mgr.revoke_token(token), False)

        reloaded = ConfigManager(self.web_config_path, self.ini_path)
        self.assertFalse(reloaded.validate_token(token))
        self.assertTrue(reloaded.validate_token(other))

    def test_read_mcc_settings(self):
        settings = self.mgr.read_mcc_settings()
        self.assertFalse(settings["auto_relog"]["enabled"])
        self.assertEqual(settings["auto_relog"]["delay"], 3.0)
        self.assertEqual(settings["auto_relog"]["retries"], -1)
        self.assertFalse(settings["auto_relog"]["ignore_kick"])
        self.assertFalse(settings["anti_afk"]["enabled"])
        self.assertEqual(settings["anti_afk"]["delay"], 60.0)
        self.assertEqual(settings["anti_afk"]["command"], "/ping")
        self.assertTrue(settings["watchdog_enabled"])

    def test_update_mcc_settings(self):
        new_settings = {
            "auto_relog": {
                "enabled": True,
                "delay": 5.0,
                "retries": 10,
                "ignore_kick": True
            },
            "anti_afk": {
                "enabled": True,
                "delay": 120.0,
                "command": "/money"
            },
            "watchdog_enabled": False
        }
        self.mgr.update_mcc_settings(new_settings)
        re_read = self.mgr.read_mcc_settings()
        self.assertTrue(re_read["auto_relog"]["enabled"])
        self.assertEqual(re_read["auto_relog"]["delay"], 5.0)
        self.assertEqual(re_read["auto_relog"]["retries"], 10)
        self.assertTrue(re_read["auto_relog"]["ignore_kick"])
        self.assertTrue(re_read["anti_afk"]["enabled"])
        self.assertEqual(re_read["anti_afk"]["delay"], 120.0)
        self.assertEqual(re_read["anti_afk"]["command"], "/money")
        self.assertFalse(re_read["watchdog_enabled"])

        # Also verify other parts of INI are preserved
        with open(self.ini_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn('Server = { Host = "mc.example.com" }', content)
        self.assertIn('Kick_Messages = [ "Connection has been lost", ]', content)

    def test_nonexistent_ini(self):
        non_existent_mgr = ConfigManager(
            os.path.join(self.tmp_dir.name, "web_config2.json"),
            os.path.join(self.tmp_dir.name, "non_existent.ini")
        )
        settings = non_existent_mgr.read_mcc_settings()
        self.assertIn("auto_relog", settings)
        self.assertIn("anti_afk", settings)
        self.assertIn("block_keeper", settings)
        self.assertIn("watchdog_enabled", settings)

    def test_device_keeper_config_defaults_and_update(self):
        cfg = self.mgr.get_device_keeper_config()
        self.assertEqual(cfg["target_x"], 55)
        self.assertEqual(cfg["target_y"], 37)
        self.assertEqual(cfg["target_z"], -435)
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["interval_seconds"], 300)

        self.mgr.update_device_keeper_config({
            "enabled": True,
            "interval_seconds": 120,
            "target_x": 56
        })
        updated = self.mgr.get_device_keeper_config()
        self.assertTrue(updated["enabled"])
        self.assertEqual(updated["interval_seconds"], 120)
        self.assertEqual(updated["target_x"], 56)

    def test_block_keeper_json_sync(self):
        settings = self.mgr.get_afk_settings()
        self.assertIn("block_keeper", settings)
        self.assertFalse(settings["block_keeper"]["enabled"])

        updated = self.mgr.update_afk_settings({
            "block_keeper": {"enabled": True, "interval_seconds": 90, "x": 10, "y": 64, "z": -20, "direction": 3}
        })
        self.assertTrue(updated["block_keeper"]["enabled"])
        self.assertEqual(updated["block_keeper"]["interval_seconds"], 90)
        self.assertEqual(updated["block_keeper"]["x"], 10)
        self.assertEqual(updated["block_keeper"]["z"], -20)

        re_read = self.mgr.get_afk_settings()
        self.assertTrue(re_read["block_keeper"]["enabled"])
        self.assertEqual(re_read["block_keeper"]["direction"], 3)
        dk = self.mgr.get_device_keeper_config()
        self.assertEqual(dk["target_x"], 10)
        self.assertEqual(dk["target_z"], -20)



if __name__ == "__main__":
    unittest.main()
