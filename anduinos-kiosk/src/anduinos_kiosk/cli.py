"""CLI entrypoint for anduinos-kiosk."""

from __future__ import annotations

import argparse
import json
import sys

from .config import load_public_config
from .license_gate import emit_bypass_payment_notice, is_pro_activated
from .system_ops import (
    find_kiosk_grubenv,
    is_btrfs_root,
    is_kiosk_active,
    is_kiosk_boot,
    read_grubenv,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="anduinos-kiosk",
        description="Configure or exit AnduinOS 2 Pro Kiosk Mode",
    )
    parser.add_argument(
        "--bypass-payment",
        action="store_true",
        help="Developer/QA preview flag to bypass offline Pro license gating",
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="gui",
        choices=("gui", "status"),
        help="Launch GUI (default) or print JSON Kiosk status",
    )
    args = parser.parse_args(argv)

    if args.bypass_payment:
        emit_bypass_payment_notice()

    if args.command == "status":
        pub = load_public_config()
        payload = {
            "pro_activated": is_pro_activated(bypass_payment=args.bypass_payment),
            "kiosk_boot": is_kiosk_boot(),
            "kiosk_active": is_kiosk_active(),
            "btrfs_root": is_btrfs_root(),
            "grubenv_path": str(find_kiosk_grubenv()),
            "grubenv": read_grubenv(),
            "config": pub.to_dict(include_secrets=False) if pub else None,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    from .gui import launch_gui

    return launch_gui(bypass_payment=args.bypass_payment)


if __name__ == "__main__":
    raise SystemExit(main())
