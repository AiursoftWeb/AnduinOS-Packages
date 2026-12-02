"""Command-line interface for AnduinOS Pro licensing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .archive import verify_archive_integrity
from .client import ActivationOutcome, activate_installed_system
from .protocol import DEFAULT_ARCHIVE_DIR, DEFAULT_SERVER_URL, SYSTEM_LICENSE_PATH
from .state import LicenseInstallError, read_system_license


def _cmd_status(args: argparse.Namespace) -> int:
    status = read_system_license(Path(args.path))
    if args.json:
        payload: dict[str, object] = {"licensed": status.licensed}
        if status.envelope is not None:
            payload.update({
                "product_edition": status.envelope.product_edition,
                "license_id": status.envelope.license_id,
                "license_code_suffix": status.envelope.license_code_suffix,
                "activated_at": status.envelope.activated_at,
            })
        elif status.error:
            payload["error"] = status.error
        print(json.dumps(payload, indent=2))
    else:
        if status.licensed and status.envelope is not None:
            print(
                f"AnduinOS Pro is active (code ending in {status.envelope.license_code_suffix})."
            )
        else:
            print("AnduinOS Pro is not activated on this system.")
    return 0 if status.licensed else 1


def _cmd_activate(args: argparse.Namespace) -> int:
    try:
        result = activate_installed_system(
            args.code,
            server_url=args.server,
            persist=True,
        )
    except LicenseInstallError as error:
        print(str(error), file=sys.stderr)
        return 1

    if result.outcome is ActivationOutcome.ONLINE_ACTIVATED:
        print(
            f"AnduinOS Pro activated successfully (code ending in {result.license_code_suffix})."
        )
        return 0
    if result.outcome is ActivationOutcome.INVALID_FORMAT:
        print("Invalid activation code format.", file=sys.stderr)
        return 2
    if result.outcome is ActivationOutcome.SERVER_REJECTED:
        message = result.server_message or result.error_code or "Activation rejected."
        print(message, file=sys.stderr)
        return 3
    print("Could not reach the activation server. Please check your Internet connection.", file=sys.stderr)
    return 4


def _cmd_verify(args: argparse.Namespace) -> int:
    status = read_system_license(Path(args.path))
    if status.licensed and status.envelope is not None:
        print(f"OK: valid license #{status.envelope.license_id} ({status.envelope.product_edition})")
        return 0
    print(f"INVALID: {status.error or 'license file not found'}", file=sys.stderr)
    return 1


def _cmd_verify_archive(args: argparse.Namespace) -> int:
    result = verify_archive_integrity(Path(args.directory))
    if result.valid:
        print(
            f"OK: verified archive ({result.total_codes} codes, key={result.key_id}, sha256={result.archive_sha256[:16]}...)"
        )
        return 0
    print(f"INVALID: {result.reason}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="anduinos-license",
        description="Inspect and activate AnduinOS Pro on this computer.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    status_p = sub.add_parser("status", help="Show current AnduinOS Pro activation status")
    status_p.add_argument("--path", default=str(SYSTEM_LICENSE_PATH))
    status_p.add_argument("--json", action="store_true")
    status_p.set_defaults(func=_cmd_status)

    activate_p = sub.add_parser("activate", help="Activate AnduinOS Pro online")
    activate_p.add_argument("code", help="20-character AnduinOS Pro activation code")
    activate_p.add_argument("--server", default=DEFAULT_SERVER_URL)
    activate_p.set_defaults(func=_cmd_activate)

    verify_p = sub.add_parser("verify", help="Verify a license file offline")
    verify_p.add_argument("path", nargs="?", default=str(SYSTEM_LICENSE_PATH))
    verify_p.set_defaults(func=_cmd_verify)

    archive_p = sub.add_parser("verify-archive", help="Verify licenses.bin and licenses.bin.sig")
    archive_p.add_argument("directory", nargs="?", default=str(DEFAULT_ARCHIVE_DIR))
    archive_p.set_defaults(func=_cmd_verify_archive)

    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    raise SystemExit(main())
