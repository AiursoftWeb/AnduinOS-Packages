"""Headless CLI interface for `anduinos-system-updater` (zero GTK import)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from . import APP_NAME, __version__
from .apt_probe import collect_system_update_status
from .i18n import _
from .notifier import dispatch_update_notification
from .refresh import run_refresh_cache


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="anduinos-system-updater",
        description="AnduinOS System Updater — headless APT update checker and notifier.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--status-json",
        action="store_true",
        help="Print read-only schema-v1 JSON status of pending APT updates and host guards.",
    )
    mode.add_argument(
        "--check-and-notify",
        action="store_true",
        help="Check pending APT updates and send a restrained desktop notification if warranted.",
    )
    mode.add_argument(
        "--refresh-cache",
        action="store_true",
        help="Refresh APT package lists as root while respecting metered network, battery, and locks.",
    )
    mode.add_argument(
        "--version",
        action="store_true",
        help="Print version information and exit.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass metered-network, low-battery, freshness, or notification cooldown guards.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output for --check-and-notify or --refresh-cache.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)

    if args.version:
        print(f"{_(APP_NAME)} (anduinos-system-updater) {__version__}")
        return 0

    if args.refresh_cache:
        res = run_refresh_cache(force=args.force)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(f"refresh-cache: {res.get('action')} ({res.get('reason')})")
        return int(res.get("returncode", 0))

    if args.check_and_notify:
        status = collect_system_update_status()
        res = dispatch_update_notification(status, force=args.force)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(f"check-and-notify: {res.get('action')} ({res.get('reason')})")
        return 0

    # Default & `--status-json`: emit schema-v1 JSON snapshot cleanly
    status = collect_system_update_status()
    print(json.dumps(status.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
