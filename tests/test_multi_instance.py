import os
import shutil
import tempfile
import unittest
import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from mcc_web.config import ConfigManager
from mcc_web.gtnh.client import GtnhClient
from mcc_web.instances import MultiInstanceManager, InstanceInfo


class TestMultiInstanceManager(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.mcc_bin = os.path.join(self.tmp_dir, "fake_mcc")
        with open(self.mcc_bin, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        self.manager = MultiInstanceManager(
            base_dir=self.tmp_dir,
            mcc_bin=self.mcc_bin,
            default_player="Player",
            default_server="mc.example.com:25565",
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_default_instance_exists(self):
        """Default instance should automatically exist and be listed."""
        instances = self.manager.list_instances()
        self.assertTrue(len(instances) >= 1)
        self.assertIsNotNone(self.manager.get_instance("default"))
        default_info = self.manager.get_instance_info("default")
        self.assertIsNotNone(default_info)
        self.assertEqual(default_info.player, "Player")
        self.assertEqual(default_info.target_server, "mc.example.com:25565")
        self.assertFalse(default_info.has_pin)

    def test_fresh_defaults_and_environment_override(self):
        with patch.dict(os.environ):
            os.environ.pop("MCC_DEFAULT_SERVER", None)
            os.environ.pop("MCC_DEFAULT_AUTH_URL", None)
            fresh = MultiInstanceManager(base_dir=os.path.join(self.tmp_dir, "fresh"))
            self.assertEqual(fresh.get_instance_info("default").target_server, "127.0.0.1:25565")
            self.assertEqual(fresh.get_instance_info("default").player, "Player")
            self.assertEqual(fresh.get_instance("default").authlib_server, "")
            with self.assertRaisesRegex(ValueError, "Yggdrasil auth_server_url is required"):
                fresh.create_instance("missing_url", "Missing URL", account_type="yggdrasil")
            self.assertFalse(Path(fresh.instances_dir, "missing_url").exists())

        auth_url = "https://auth.example.com/api/yggdrasil"
        with patch.dict(os.environ, {
            "MCC_DEFAULT_SERVER": " [2001:db8::1]:25570 ",
            "MCC_DEFAULT_AUTH_URL": f" {auth_url} ",
        }):
            configured = MultiInstanceManager(base_dir=os.path.join(self.tmp_dir, "configured"))
            self.assertEqual(configured.get_instance_info("default").target_server, "[2001:db8::1]:25570")
            self.assertEqual(configured.get_instance("default").authlib_server, "")
            child = configured.create_instance("configured_bot", "Configured bot", account_type="yggdrasil")
            self.assertEqual(child.target_server, "[2001:db8::1]:25570")
            self.assertEqual(configured.get_instance(child.id).authlib_server, auth_url)
            override = configured.create_instance("other_port", "Other port", server_port=25571, account_type="offline")
            self.assertEqual(override.target_server, "[2001:db8::1]:25571")

    def test_create_yggdrasil_instance(self):
        """Test creating an instance with an explicit Yggdrasil URL and custom server."""
        info = self.manager.create_instance(
            instance_id="friend_bob",
            name="Bob",
            server_host="mc2.example.com",
            server_port=25565,
            account_type="yggdrasil",
            login="bob@example.com",
            password="secret_password_123",
            auth_server_url="https://auth.example.com/api/yggdrasil",
            pin="1234",
        )
        self.assertEqual(info.id, "friend_bob")
        self.assertEqual(info.name, "Bob")
        self.assertEqual(info.target_server, "mc2.example.com:25565")
        self.assertEqual(info.account_type, "yggdrasil")
        self.assertTrue(info.has_pin)

        # Verify sandbox directory and pure-Python JSON credential/AFK storage (no MinecraftClient.ini)
        inst_dir = os.path.join(self.tmp_dir, "instances", "friend_bob")
        self.assertTrue(os.path.isdir(inst_dir))
        self.assertFalse(os.path.exists(os.path.join(inst_dir, "MinecraftClient.ini")))
        creds_file = os.path.join(inst_dir, "credentials.json")
        afk_file = os.path.join(inst_dir, "afk_config.json")
        self.assertTrue(os.path.isfile(creds_file))
        self.assertTrue(os.path.isfile(afk_file))

        client = self.manager.get_instance("friend_bob")
        self.assertEqual(client.account_type, "yggdrasil")
        self.assertEqual(client.authlib_server, "https://auth.example.com/api/yggdrasil")
        self.assertEqual(client.server_host, "mc2.example.com")
        self.assertEqual(client._login_name, "bob@example.com")
        self.assertEqual(client._password, "secret_password_123")
        self.assertEqual(client.mode, "afk")

        # Verify password is not leaked in info
        self.assertFalse(hasattr(info, "password") and info.password == "secret_password_123")

    def test_create_microsoft_instance(self):
        """Test creating an instance with Microsoft account type."""
        info = self.manager.create_instance(
            instance_id="alice_ms",
            name="Alice",
            server_host="mc.example.com",
            server_port=25565,
            account_type="microsoft",
            login="alice@example.com",
        )
        self.assertEqual(info.account_type, "microsoft")
        self.assertEqual(info.mode, "afk")
        client = self.manager.get_instance("alice_ms")
        self.assertEqual(client.account_type, "microsoft")
        self.assertEqual(client._login_name, "alice@example.com")

    def test_pin_lock_verification(self):
        """Test 4-digit PIN verification logic."""
        self.manager.create_instance(
            instance_id="locked_bot",
            name="Locked",
            server_host="mc.example.com",
            server_port=25565,
            account_type="offline",
            pin="6688",
        )
        # Without correct PIN should fail
        self.assertFalse(self.manager.verify_pin("locked_bot", "1111"))
        self.assertFalse(self.manager.verify_pin("locked_bot", ""))
        self.assertFalse(self.manager.verify_pin("locked_bot", None))
        # With correct PIN should pass
        self.assertTrue(self.manager.verify_pin("locked_bot", "6688"))

        # Instance without PIN always passes
        self.assertTrue(self.manager.verify_pin("default", None))
        self.assertTrue(self.manager.verify_pin("default", "anything"))

    def test_new_pin_hash_and_legacy_compatibility(self):
        info = self.manager.create_instance(instance_id="pbkdf2_bot", name="Locked", pin="6688", account_type="offline")
        with open(self.manager.meta_file, encoding="utf-8") as f:
            stored_hash = json.load(f)[info.id]["pin_hash"]
        self.assertRegex(stored_hash, r"^pbkdf2_sha256\$200000\$[0-9a-f]{32}\$[0-9a-f]{64}$")
        self.assertTrue(self.manager.verify_pin(info.id, "6688"))

        meta = self.manager.instances_meta[info.id]
        salt = "0123456789abcdef"
        salted_digest = hashlib.sha256((salt + "6688").encode("utf-8")).hexdigest()
        unsalted_digest = hashlib.sha256(b"6688").hexdigest()
        for legacy_hash in (f"{salt}${salted_digest}", unsalted_digest):
            with self.subTest(legacy_hash=legacy_hash):
                meta["pin_hash"] = legacy_hash
                self.assertTrue(self.manager.verify_pin(info.id, "6688"))
                self.assertFalse(self.manager.verify_pin(info.id, "0000"))

    def test_delete_instance(self):
        """Test deleting an instance and preventing deletion of default."""
        self.manager.create_instance(
            instance_id="temp_bot",
            name="Temp",
            server_host="127.0.0.1",
            server_port=25565,
            account_type="offline",
        )
        self.assertIsNotNone(self.manager.get_instance("temp_bot"))
        ok = self.manager.delete_instance("temp_bot")
        self.assertTrue(ok)
        self.assertIsNone(self.manager.get_instance("temp_bot"))

        # Cannot delete default
        ok_default = self.manager.delete_instance("default")
        self.assertFalse(ok_default)

    def test_engine_build_failure_leaves_no_metadata_or_directory(self):
        meta = Path(self.manager.meta_file)
        original = meta.read_bytes()
        with patch.object(self.manager, "_build_engine_manager", side_effect=RuntimeError("engine unavailable")):
            with self.assertRaisesRegex(RuntimeError, "engine unavailable"):
                self.manager.create_instance(
                    instance_id="failed", name="Failed", password="private", account_type="offline",
                )
        self.assertEqual(meta.read_bytes(), original)
        self.assertNotIn("failed", self.manager.instances_meta)
        self.assertIsNone(self.manager.get_instance("failed"))
        self.assertFalse((Path(self.tmp_dir) / "instances" / "failed").exists())
        self.assertEqual(
            self.manager.create_instance(instance_id="failed", name="Retry", account_type="offline").id, "failed",
        )

    def test_delete_instance_async_waits_for_process_stop(self):
        inst_id = self.manager.create_instance(instance_id="async_bot", name="Async", account_type="offline").id
        inst_dir = Path(self.tmp_dir) / "instances" / inst_id
        meta_path = Path(self.manager.meta_file)
        manager = self.manager

        class DelayedProc:
            stopped = False

            async def stop(self):
                await asyncio.sleep(0.05)
                self.directory_existed = inst_dir.is_dir()
                self.metadata_existed = inst_id in manager.instances_meta
                self.saved_metadata_existed = inst_id in json.loads(meta_path.read_text(encoding="utf-8"))
                self.stopped = True
                return True

        proc = DelayedProc()
        self.manager.proc_managers[inst_id] = proc

        rmtree = shutil.rmtree

        def remove_files(path):
            self.assertNotIn(inst_id, json.loads(meta_path.read_text(encoding="utf-8")))
            rmtree(path)

        with patch("mcc_web.instances.shutil.rmtree", side_effect=remove_files):
            self.assertTrue(asyncio.run(self.manager.delete_instance_async(inst_id)))

        self.assertTrue(proc.stopped)
        self.assertTrue(proc.directory_existed)
        self.assertTrue(proc.metadata_existed)
        self.assertTrue(proc.saved_metadata_existed)
        self.assertFalse(inst_dir.exists())
        self.assertIsNone(self.manager.get_instance(inst_id))
        self.assertNotIn(inst_id, self.manager.instances_meta)
        self.assertNotIn(inst_id, json.loads(meta_path.read_text(encoding="utf-8")))

    def test_failed_metadata_save_does_not_delete_instance_files(self):
        inst_id = self.manager.create_instance(instance_id="disk_error", name="Disk error", account_type="offline").id
        inst_dir = Path(self.tmp_dir) / "instances" / inst_id
        metadata = Path(self.manager.meta_file)
        original = metadata.read_bytes()
        proc = self.manager.get_instance(inst_id)
        with (
            patch.object(self.manager, "_save_meta", side_effect=PermissionError("metadata is read only")) as save,
            patch("mcc_web.instances.shutil.rmtree") as remove,
        ):
            with self.assertRaises(PermissionError):
                asyncio.run(self.manager.delete_instance_async(inst_id))
        save.assert_called_once_with(strict=True)
        remove.assert_not_called()
        self.assertEqual(metadata.read_bytes(), original)
        self.assertTrue((inst_dir / "afk_config.json").exists())
        self.assertIn(inst_id, self.manager.instances_meta)
        self.assertIs(self.manager.get_instance(inst_id), proc)

    def test_delete_preserves_lock_identity_for_waiters_and_case_variants(self):
        inst_id = self.manager.create_instance(instance_id="locked", name="Locked", account_type="offline").id

        async def check_waiter():
            lock = self.manager.get_instance_lock(inst_id)
            stopping = asyncio.Event()
            release_delete = asyncio.Event()
            waiting = asyncio.Event()
            acquired = asyncio.Event()
            release_waiter = asyncio.Event()

            class Proc:
                async def stop(self):
                    stopping.set()
                    await release_delete.wait()

            async def wait_for_lock():
                waiting.set()
                async with self.manager.get_instance_lock(inst_id):
                    acquired.set()
                    await release_waiter.wait()

            self.manager.proc_managers[inst_id] = Proc()
            delete = asyncio.create_task(self.manager.delete_instance_async(inst_id))
            await stopping.wait()
            waiter = asyncio.create_task(wait_for_lock())
            await waiting.wait()
            try:
                release_delete.set()
                self.assertTrue(await delete)
                await acquired.wait()
                self.assertIs(self.manager.get_instance_lock(inst_id.upper()), lock)
                self.assertTrue(lock.locked())
            finally:
                release_waiter.set()
                await waiter

        asyncio.run(check_waiter())

    def test_persistence_across_restart(self):
        """Saved non-default instances should be reloaded into proc_managers on startup."""
        self.manager.create_instance(
            instance_id="persisted_bot",
            name="Persisted",
            server_host="mc2.example.com",
            server_port=25565,
            account_type="yggdrasil",
            login="persisted@example.com",
            password="pw",
            auth_server_url="https://auth.example.com/api/yggdrasil",
            pin="4321",
        )
        reloaded = MultiInstanceManager(
            base_dir=self.tmp_dir,
            mcc_bin=self.mcc_bin,
            default_player="Player",
            default_server="mc.example.com:25565",
        )
        self.assertIsNotNone(reloaded.get_instance("persisted_bot"))
        self.assertTrue(reloaded.verify_pin("persisted_bot", "4321"))
        self.assertFalse(reloaded.verify_pin("persisted_bot", "0000"))

    def test_vending_auto_buy_config_persists_per_instance_across_restart(self):
        inst_id = self.manager.create_instance(
            instance_id="auto_buy_bot", name="Auto Buy", mode="gtnh_interactive", account_type="offline",
        ).id
        self.assertIsNone(self.manager.get_vending_auto_buy_config("missing"))
        self.assertIsNone(self.manager.update_vending_auto_buy_config("missing", {"enabled": True}))
        self.assertEqual(
            self.manager.get_vending_auto_buy_config(inst_id),
            self.manager.get_instance(inst_id).vending.auto_buy_config,
        )

        base_dir = Path(self.tmp_dir)
        default_path = base_dir / "vending_auto_buy.json"
        child_path = base_dir / "instances" / inst_id / "vending_auto_buy.json"
        default_raw = {"enabled": True, "poll_interval_seconds": 900}
        child_raw = {
            "enabled": True,
            "wallet_mode": "team",
            "drop_output": True,
            "min_coin_reserve": 50,
            "targets": [{"trade_group_id": "ABCDEF00000000000000000000000001", "order": 2}],
        }
        self.assertFalse(default_path.exists())
        self.assertFalse(child_path.exists())
        default_cfg = self.manager.update_vending_auto_buy_config("default", default_raw)
        child_cfg = self.manager.update_vending_auto_buy_config(inst_id, child_raw)
        self.assertEqual(child_cfg["targets"], [{
            "trade_group_id": "abcdef00-0000-0000-0000-000000000001",
            "order": 2, "enabled": True, "max_per_cycle": 0, "label": "",
        }])

        reloaded = MultiInstanceManager(base_dir=self.tmp_dir)
        self.addCleanup(reloaded.close)
        for key, path, cfg in (("default", default_path, default_cfg), (inst_id, child_path, child_cfg)):
            with self.subTest(instance=key):
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), cfg)
                self.assertEqual(self.manager.get_instance(key).vending.auto_buy_config, cfg)
                self.assertEqual(reloaded.get_vending_auto_buy_config(key), cfg)
                self.assertEqual(reloaded.get_instance(key).vending.auto_buy_config, cfg)

        supplied_client = GtnhClient(server_host="127.0.0.1", cwd=self.tmp_dir, mode="afk")
        supplied = MultiInstanceManager(base_dir=self.tmp_dir, default_proc_mgr=supplied_client)
        self.addCleanup(supplied.close)
        self.assertEqual(supplied_client.vending.auto_buy_config, default_cfg)

    def test_child_watchdog_inheritance_and_persistence(self):
        base_dir = Path(self.tmp_dir)
        default_ini = base_dir / "MinecraftClient.ini"
        default_ini.write_text("[ChatBot.AutoRelog]\nEnabled = true\n", encoding="utf-8")
        config_mgr = ConfigManager(str(base_dir / "web_config.json"), str(default_ini))
        config_mgr.update_mcc_settings({"watchdog_enabled": False})
        default_settings = config_mgr.read_mcc_settings()
        default_ini_bytes = default_ini.read_bytes()

        manager_args = {"base_dir": self.tmp_dir, "mcc_bin": self.mcc_bin, "cfg_manager": config_mgr}
        manager = MultiInstanceManager(**manager_args, default_auto_restart=False)
        inst_id = manager.create_instance(instance_id="watchdog_bot", name="Watchdog", account_type="offline").id
        self.assertIs(manager.get_instance(inst_id).auto_restart, False)

        # A different startup default proves the inherited False was saved.
        reloaded = MultiInstanceManager(**manager_args, default_auto_restart=True)
        self.assertIs(reloaded.get_instance(inst_id).auto_restart, False)

        auto_relog = {"enabled": True, "delay": 15.0, "retries": 3, "ignore_kick": False}
        manager.update_instance_config(
            inst_id, {"watchdog_enabled": True, "auto_relog": auto_relog}, config_mgr
        )
        child_cfg = base_dir / "instances" / inst_id / "afk_config.json"
        self.assertEqual(config_mgr.get_afk_settings(config_path=str(child_cfg))["auto_relog"], auto_relog)
        self.assertIs(manager.get_instance(inst_id).auto_restart, True)
        self.assertEqual(default_ini.read_bytes(), default_ini_bytes)
        self.assertEqual(manager.get_instance_config("default", config_mgr), default_settings)
        self.assertIs(manager.get_instance("default").auto_restart, False)

        reloaded = MultiInstanceManager(**manager_args, default_auto_restart=False)
        self.assertIs(reloaded.get_instance_config(inst_id, config_mgr)["watchdog_enabled"], True)
        self.assertIs(reloaded.get_instance(inst_id).auto_restart, True)

    def test_default_afk_file_is_migrated_once_and_repaired_from_web_config(self):
        base = Path(self.tmp_dir)
        mirror = base / "afk_config.json"
        web_path = base / "web_config.json"
        mirror.write_text(json.dumps({
            "anti_afk": {"enabled": True, "command": "/old"},
            "auto_relog": {"enabled": False},
            "block_keeper": {"x": 25},
        }), encoding="utf-8")
        self.manager.instances_meta["default"]["watchdog_enabled"] = True
        self.manager._save_meta(strict=True)

        config = ConfigManager(str(web_path))
        manager = MultiInstanceManager(base_dir=self.tmp_dir, cfg_manager=config)
        migrated = manager.get_instance_config("default", config)
        self.assertEqual(migrated["anti_afk"]["command"], "/old")
        self.assertFalse(migrated["auto_relog"]["enabled"])
        self.assertTrue(migrated["watchdog_enabled"])
        self.assertEqual(config.get_device_keeper_config()["target_x"], 25)
        updated = manager.update_instance_config("default", {
            "watchdog_enabled": False, "anti_afk": {"command": "/new"},
        }, config)
        self.assertEqual(json.loads(mirror.read_text(encoding="utf-8")), updated)

        mirror.write_text(json.dumps(migrated), encoding="utf-8")
        reopened = ConfigManager(str(web_path))
        reloaded = MultiInstanceManager(base_dir=self.tmp_dir, cfg_manager=reopened)
        self.assertEqual(reloaded.get_instance_config("default", reopened), updated)
        self.assertEqual(json.loads(mirror.read_text(encoding="utf-8")), updated)
        self.assertEqual(reloaded.get_instance("default").afk.config["anti_afk"]["command"], "/new")

    def test_path_traversal_blocked_and_legacy_mcc_migration(self):
        """Invalid instance IDs must be rejected and legacy engine='mcc' migrates to 'afk'."""
        with self.assertRaises(ValueError):
            self.manager.create_instance(
                instance_id="../outside",
                name="Evil",
                server_host="127.0.0.1",
                server_port=25565
            )
        info = self.manager.create_instance(
            instance_id="legacy_bot",
            name="Legacy",
            server_host="mc.example.com",
            server_port=25565,
            account_type="yggdrasil",
            login="user@example.com",
            password="pw",
            auth_server_url="https://auth.example.com/api/yggdrasil",
            engine="mcc",
        )
        self.assertEqual(info.mode, "afk")
        self.assertEqual(info.engine, "afk")

    def test_microsoft_blank_login_fallback(self):
        """Microsoft instance with blank login populates fallback login and AFK JSON defaults."""
        info = self.manager.create_instance(
            instance_id="ms_blank",
            name="MSBot",
            server_host="mc.example.com",
            server_port=25565,
            account_type="microsoft",
            login=""
        )
        self.assertEqual(info.login, "ms_blank")
        afk_file = os.path.join(self.tmp_dir, "instances", "ms_blank", "afk_config.json")
        self.assertTrue(os.path.isfile(afk_file))
        client = self.manager.get_instance("ms_blank")
        self.assertTrue(client.afk.config["auto_relog"]["ignore_kick"])
        self.assertEqual(client.afk.config["auto_relog"]["delay"], 5.0)

    def test_mode_switch_persists_across_reload(self):
        info = self.manager.create_instance(instance_id="mode_bot", name="ModeBot", mode="afk", account_type="offline")
        self.assertEqual(info.mode, "afk")
        res = asyncio.run(self.manager.switch_instance_mode("mode_bot", "gtnh_interactive"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "gtnh_interactive")

        reloaded = MultiInstanceManager(base_dir=self.tmp_dir)
        self.assertEqual(reloaded.get_instance_info("mode_bot").mode, "gtnh_interactive")
        self.assertEqual(reloaded.get_instance("mode_bot").mode, "gtnh_interactive")

    def test_delete_instance_async_preserves_meta_if_rmtree_fails(self):
        inst_id = self.manager.create_instance(instance_id="locked_dir_bot", name="LockedDir", account_type="offline").id
        with patch("mcc_web.instances.shutil.rmtree", side_effect=PermissionError("locked")):
            ok = asyncio.run(self.manager.delete_instance_async(inst_id))
        self.assertFalse(ok)
        self.assertIn(inst_id, self.manager.instances_meta)
        self.assertIn(inst_id, json.loads(Path(self.manager.meta_file).read_text(encoding="utf-8")))
        self.assertIsNotNone(self.manager.get_instance(inst_id))

    def test_gtnh_player_name_persisted_and_visible_while_starting(self):
        info = self.manager.create_instance(
            instance_id="ygg_bot",
            name="YggBot",
            server_host="mc.example.com",
            server_port=25565,
            account_type="yggdrasil",
            login="alex@example.com",
            password="secret",
            auth_server_url="https://auth.example.com/api/yggdrasil",
            engine="gtnh_interactive",
        )
        client = self.manager.get_instance(info.id)
        client._state = "starting"
        client.player = "Alex"
        client._on_player_resolved("Alex")

        live_info = self.manager.get_instance_info(info.id)
        self.assertEqual(live_info.player, "Alex")
        self.assertEqual(self.manager.instances_meta[info.id]["player"], "Alex")



if __name__ == "__main__":
    unittest.main()
