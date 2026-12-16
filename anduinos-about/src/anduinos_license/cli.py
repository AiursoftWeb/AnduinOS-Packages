"""Command-line interface for AnduinOS Pro licensing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .archive import lookup_code_in_archive
from .client import (
    activate_code_privileged,
    activate_installed_system,
    activate_saved_privileged,
    precheck_online,
)
from .hardware import collect_board_model_identity, probe_hardware_identity
from .protocol import DEFAULT_ARCHIVE_DIR, DEFAULT_SERVER_URL, SYSTEM_ETC_DIR
from .state import LicenseInstallError, read_system_license


def _cmd_status(args: argparse.Namespace) -> int:
    status = read_system_license(
        Path(args.path),
        require_exact_hardware=bool(args.exact_hardware),
    )
    payload: dict[str, object] = {
        "state": status.state.value,
        "licensed": status.licensed,
        "is_pro_edition": status.is_pro_edition,
        "has_saved_code": status.has_saved_code,
        "hardware_mismatch": status.hardware_mismatch,
    }
    if status.envelope is not None:
        payload.update({
            "product_edition": status.envelope.product_edition,
            "license_id": status.envelope.license_id,
            "license_code_suffix": status.envelope.license_code_suffix,
            "short_device_id": status.envelope.short_device_id,
            "activated_at": status.envelope.activated_at,
            "expires_at": status.envelope.expires_at,
            "license_type": status.envelope.license_type,
            "is_preview": status.envelope.is_preview,
            "permanent_display": status.envelope.is_permanent_display(),
        })
    elif status.error:
        payload["error"] = status.error

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        if status.licensed and status.envelope:
            env = status.envelope
            if env.is_permanent_display():
                print(
                    f"AnduinOS 2 Pro — Activated (code ending {env.license_code_suffix}, "
                    f"device {env.short_device_id})"
                )
            else:
                exp_date = (env.expires_at or "")[:10]
                days = env.remaining_days()
                label = "AnduinOS 2 Pro (Preview)" if env.is_preview else "AnduinOS 2 Pro"
                print(
                    f"{label} — Activated until {exp_date} ({days} days remaining, "
                    f"code ending {env.license_code_suffix}, device {env.short_device_id})"
                )
        elif status.has_saved_code:
            print("AnduinOS 2 Pro — Not Activated (activation code saved; run 'aosver' to activate online)")
        elif status.is_pro_edition:
            print("AnduinOS 2 Pro — Not Activated (run 'aosver' to activate online)")
        else:
            print("AnduinOS 2")
    return 0


def _cmd_precheck(args: argparse.Namespace) -> int:
    hw_fp = None
    if args.with_hardware:
        hw_fp = probe_hardware_identity().hw_fingerprint_hash
    result = precheck_online(
        args.code,
        hw_fp,
        server_url=args.server_url,
    )
    print(json.dumps(result.to_dict(), indent=2))
    return 0 if result.granted else 1


def _cmd_activate(args: argparse.Namespace) -> int:
    try:
        if args.saved:
            result = activate_saved_privileged(server_url=args.server_url)
        elif args.no_save:
            result = activate_installed_system(
                args.code,
                server_url=args.server_url,
                persist=False,
            )
        else:
            result = activate_code_privileged(
                args.code,
                server_url=args.server_url,
            )
    except LicenseInstallError as error:
        print(str(error), file=sys.stderr)
        return 1

    print(json.dumps(result.to_dict(), indent=2))
    return 0 if result.granted else 1


def _cmd_check_archive(args: argparse.Namespace) -> int:
    found = lookup_code_in_archive(
        args.code,
        archive_dir=Path(args.archive_dir),
        verify_signature=True,
    )
    if found is None:
        print("Archive missing or signature verification failed.", file=sys.stderr)
        return 2
    print("FOUND" if found else "NOT_FOUND")
    return 0 if found else 1


def _cmd_hardware(args: argparse.Namespace) -> int:
    if args.board_only:
        board = collect_board_model_identity()
        print(json.dumps({
            "motherboard_model": board.motherboard_model,
            "board_model_hash": board.board_model_hash,
        }, indent=2))
        return 0
    identity = probe_hardware_identity()
    data = identity.to_dict()
    data["short_device_id"] = identity.short_device_id
    print(json.dumps(data, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="anduinos-license",
        description="AnduinOS Pro licensing and offline verification CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Inspect local AnduinOS edition and license status offline.")
    p_status.add_argument("--path", default=str(SYSTEM_ETC_DIR))
    p_status.add_argument("--exact-hardware", action="store_true")
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=_cmd_status)

    p_precheck = sub.add_parser("precheck", help="Check whether an activation code is eligible online without consuming a slot.")
    p_precheck.add_argument("code")
    p_precheck.add_argument("--server-url", default=DEFAULT_SERVER_URL)
    p_precheck.add_argument("--with-hardware", action="store_true")
    p_precheck.set_defaults(func=_cmd_precheck)

    p_activate = sub.add_parser("activate", help="Activate AnduinOS 2 Pro online.")
    p_activate.add_argument("code", nargs="?", default="")
    p_activate.add_argument("--saved", action="store_true", help="Activate using the saved offline installation code.")
    p_activate.add_argument("--server-url", default=DEFAULT_SERVER_URL)
    p_activate.add_argument("--no-save", action="store_true")
    p_activate.set_defaults(func=_cmd_activate)

    p_archive = sub.add_parser("check-archive", help="Verify an activation code against a signed offline archive.")
    p_archive.add_argument("code")
    p_archive.add_argument("--archive-dir", default=str(DEFAULT_ARCHIVE_DIR))
    p_archive.set_defaults(func=_cmd_check_archive)

    p_hw = sub.add_parser("hardware", help="Print hashed hardware identity.")
    p_hw.add_argument("--board-only", action="store_true")
    p_hw.set_defaults(func=_cmd_hardware)

    args = parser.parse_args(argv)
    if args.command == "activate" and not args.saved and not args.code:
        parser.error("Provide an activation code or --saved")
    return args.func(args)
