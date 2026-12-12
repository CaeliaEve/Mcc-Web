import argparse
import os
from typing import Optional, List
from aiohttp import web
from mcc_web.config import ConfigManager
from mcc_web.instances import MultiInstanceManager
from mcc_web.server import create_app


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MCC Web Panel Server")
    parser.add_argument("--port", type=int, default=8088, help="Port to listen on (default: 8088)")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Host to bind to (default: 0.0.0.0)")
    parser.add_argument("--data-dir", "--mcc-dir", dest="data_dir", default="/opt/mcc", help="Panel data directory")
    # Keep accepting the old flag so existing startup commands remain valid.
    parser.add_argument("--mcc-bin", default="", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None):
    args = parse_args(argv)
    cfg_mgr = ConfigManager(
        web_config_path=os.path.join(args.data_dir, "web_config.json"),
        ini_path=os.path.join(args.data_dir, "MinecraftClient.ini"),
    )
    instance_mgr = MultiInstanceManager(
        base_dir=args.data_dir,
        default_auto_restart=bool(cfg_mgr.data.get("watchdog_enabled", True)),
        cfg_manager=cfg_mgr,
    )
    default_client = instance_mgr.get_instance("default")
    app = create_app(cfg_mgr, default_client, instance_mgr=instance_mgr)
    web.run_app(app, host=args.host, port=args.port, shutdown_timeout=5.0)


if __name__ == "__main__":
    main()
