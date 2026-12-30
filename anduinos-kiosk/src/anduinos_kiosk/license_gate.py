"""Offline Pro license gating for AnduinOS Kiosk Mode."""

from __future__ import annotations

import os
from pathlib import Path
import sys

from .i18n import N_, _

PRO_REQUIRED_MESSAGE = N_(
    "AnduinOS 2 Pro activation is required to configure Kiosk Mode. "
    "Open About AnduinOS (aosver) to activate."
)


def bypass_payment_notice() -> str:
    """Return the localized GPL-respecting notice shown when --bypass-payment is used."""
    return _(
        "Friend, using this option lets you skip payment and use AnduinOS's "
        "paid features directly, and doing so is completely legal. AnduinOS "
        "itself respects the GPL license. If you are going through hard times "
        "or urgently need these features, you are welcome to do this. "
        "However, it leaves our team without return for our development work. "
        "So if things go better for you in the future, please come back and "
        "purchase a Pro license (https://www.anduinos.com/pro). We truly "
        "thank you for choosing our system."
    )


def emit_bypass_payment_notice(stream=None) -> None:
    """Write the GPL bypass-payment notice to stderr (bold red on ANSI TTYs)."""
    target = sys.stderr if stream is None else stream
    notice = bypass_payment_notice()
    use_color = (
        hasattr(target, "isatty")
        and target.isatty()
        and os.environ.get("NO_COLOR") is None
        and os.environ.get("TERM") != "dumb"
    )
    if use_color:
        target.write(f"\033[1;31m{notice}\033[0m\n")
    else:
        target.write(f"{notice}\n")
    target.flush()


class LicenseError(RuntimeError):
    """Raised when a Pro-only Kiosk operation lacks a valid offline license."""


def _read_system_license(*, require_exact_hardware: bool = False):
    try:
        from anduinos_license.state import read_system_license
    except ModuleNotFoundError:
        license_src = Path(__file__).resolve().parents[3] / "anduinos-about" / "src"
        if str(license_src) not in sys.path:
            sys.path.insert(0, str(license_src))
        from anduinos_license.state import read_system_license
    return read_system_license(require_exact_hardware=require_exact_hardware)


def is_pro_activated(*, bypass_payment: bool = False) -> bool:
    """Layer 1 offline check (Ed25519 signature + board model) for UI/CLI."""
    if bypass_payment:
        return True
    try:
        return bool(_read_system_license(require_exact_hardware=False).licensed)
    except Exception:
        return False


def require_pro_license_exact(*, bypass_payment: bool = False) -> None:
    """Layer 2 offline check (exact hardware fingerprint) for root helper actions."""
    if bypass_payment:
        return
    if not _read_system_license(require_exact_hardware=True).licensed:
        raise LicenseError(_(PRO_REQUIRED_MESSAGE))
