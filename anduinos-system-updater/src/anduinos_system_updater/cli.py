"""Headless CLI interface for `anduinos-system-updater` (zero GTK import)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from . import APP_NAME, __version__
from .apt_probe import collect_system_update_status
from .firmware_probe import collect_firmware_update_status
from .i18n import _
from .notifier import (
    dispatch_firmware_notification,
    dispatch_update_notification,
    reset_notify_state,
)
from .reboot import get_reboot_info, request_reboot
from .refresh import run_refresh_cache
from .runner import SystemUpdaterRunner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="anduinos-system-updater",
        description="AnduinOS System Updater — headless APT update checker, privileged upgrader, and notifier.",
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
        "--upgrade",
        action="store_true",
        help="Run Polkit-authorized online upgrade (`apt-get upgrade -y --with-new-pkgs`).",
    )
    mode.add_argument(
        "--admin-refresh",
        action="store_true",
        help="Run Polkit-authorized manual APT index refresh.",
    )
    mode.add_argument(
        "--set-unattended",
        choices=("on", "off"),
        default=None,
        help="Enable or disable automatic system updates via Polkit override file.",
    )
    mode.add_argument(
        "--reboot-status-json",
        action="store_true",
        help="Print JSON reboot requirement status and systemd-logind reboot capability.",
    )
    mode.add_argument(
        "--reboot",
        action="store_true",
        help="Request a system restart via systemd-logind (`org.freedesktop.login1`).",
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
        "--refresh",
        action="store_true",
        help="Used with --upgrade: run `apt-get update` immediately before upgrading.",
    )
    parser.add_argument(
        "--no-interactive",
        action="store_true",
        help="Used with --reboot: pass interactive=False to login1.Manager.Reboot.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON/JSONL output.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)

    if args.version:
        print(f"{_(APP_NAME)} (anduinos-system-updater) {__version__}")
        return 0

    if args.reboot_status_json:
        print(json.dumps(get_reboot_info(), ensure_ascii=False, indent=2))
        return 0

    if args.reboot:
        res = request_reboot(interactive=not args.no_interactive)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False))
        elif res.get("ok"):
            print("reboot: requested")
        else:
            print(f"reboot: failed ({res.get('error')})")
        return int(res.get("returncode", 0))

    if args.upgrade:
        runner = SystemUpdaterRunner()
        on_raw = (lambda ev: print(json.dumps(ev, ensure_ascii=False), flush=True)) if args.as_json else None
        res_u = runner.upgrade(refresh=args.refresh, on_raw_event=on_raw)
        if res_u.ok:
            try:
                reset_notify_state(reboot_required=res_u.reboot_required)
            except OSError:
                pass
        if args.as_json:
            print(json.dumps(res_u.to_done_dict(), ensure_ascii=False), flush=True)
        elif res_u.ok:
            print(f"upgrade: ok (reboot_required={res_u.reboot_required}, remaining={res_u.remaining_updates})")
        elif res_u.cancelled:
            print("upgrade: cancelled")
        else:
            print(f"upgrade: failed ({res_u.error_message})")
        return 0 if res_u.ok else (130 if res_u.cancelled else max(1, res_u.returncode))

    if args.admin_refresh:
        runner = SystemUpdaterRunner()
        on_raw = (lambda ev: print(json.dumps(ev, ensure_ascii=False), flush=True)) if args.as_json else None
        res_r = runner.refresh(on_raw_event=on_raw)
        if args.as_json:
            print(json.dumps(res_r.to_done_dict(), ensure_ascii=False), flush=True)
        elif res_r.ok:
            print(f"admin-refresh: ok (updates={res_r.update_count}, security={res_r.security_count})")
        else:
            print(f"admin-refresh: failed ({res_r.error_message})")
        return 0 if res_r.ok else (130 if res_r.cancelled else max(1, res_r.returncode))

    if args.set_unattended is not None:
        runner = SystemUpdaterRunner()
        res_s = runner.set_unattended(args.set_unattended == "on")
        if args.as_json:
            print(json.dumps(res_s.to_done_dict(), ensure_ascii=False))
        elif res_s.ok:
            print(f"set-unattended: {args.set_unattended} ({res_s.config_path})")
        else:
            print(f"set-unattended: failed ({res_s.error_message})")
        return 0 if res_s.ok else (130 if res_s.cancelled else max(1, res_s.returncode))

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
        try:
            fw_status = collect_firmware_update_status()
            fw_res = dispatch_firmware_notification(
                fw_status,
                environment=status.environment,
                force=args.force,
            )
        except Exception:
            fw_res = {"action": "skip", "reason": "fwupd_unavailable", "delivered": False}
        if args.as_json:
            payload = dict(res)
            payload["firmware"] = fw_res
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"check-and-notify: {res.get('action')} ({res.get('reason')})")
            if fw_res.get("action") != "skip":
                print(f"firmware-notify: {fw_res.get('action')} ({fw_res.get('reason')})")
        return 0

    # Default & `--status-json`: emit schema-v1 JSON snapshot cleanly
    status = collect_system_update_status()
    print(json.dumps(status.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
