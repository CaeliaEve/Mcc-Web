import os
import unittest
from unittest.mock import MagicMock, patch

from mcc_web.main import main, parse_args


class TestMain(unittest.TestCase):
    def test_default_args(self):
        args = parse_args([])
        self.assertEqual(args.port, 8088)
        self.assertEqual(args.host, "0.0.0.0")
        self.assertEqual(args.data_dir, "/opt/mcc")
        self.assertEqual(args.mcc_bin, "")

    def test_custom_args(self):
        args = parse_args([
            "--port", "9999",
            "--host", "127.0.0.1",
            "--mcc-dir", "/custom/dir",
            "--mcc-bin", "/ignored/bin",
        ])
        self.assertEqual(args.port, 9999)
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.data_dir, "/custom/dir")
        self.assertEqual(args.mcc_bin, "/ignored/bin")

        args2 = parse_args(["--data-dir", "/alt/data"])
        self.assertEqual(args2.data_dir, "/alt/data")

    @patch("mcc_web.main.web.run_app")
    @patch("mcc_web.main.create_app")
    @patch("mcc_web.main.MultiInstanceManager")
    @patch("mcc_web.main.ConfigManager")
    def test_main_startup_wiring(self, mock_cfg_cls, mock_inst_cls, mock_create_app, mock_run_app):
        mock_cfg = MagicMock()
        mock_cfg.data = {"watchdog_enabled": True}
        mock_cfg_cls.return_value = mock_cfg

        mock_default_client = MagicMock()
        mock_inst = MagicMock()
        mock_inst.get_instance.return_value = mock_default_client
        mock_inst_cls.return_value = mock_inst

        mock_app = MagicMock()
        mock_create_app.return_value = mock_app

        main(["--port", "8089", "--host", "127.0.0.1", "--data-dir", "/data/mcc"])

        mock_cfg_cls.assert_called_once_with(
            web_config_path=os.path.join("/data/mcc", "web_config.json"),
            ini_path=os.path.join("/data/mcc", "MinecraftClient.ini"),
        )
        mock_inst_cls.assert_called_once_with(
            base_dir="/data/mcc",
            default_auto_restart=True,
            cfg_manager=mock_cfg,
        )
        mock_inst.get_instance.assert_called_once_with("default")
        mock_create_app.assert_called_once_with(mock_cfg, mock_default_client, instance_mgr=mock_inst)
        mock_run_app.assert_called_once_with(mock_app, host="127.0.0.1", port=8089, shutdown_timeout=5.0)
