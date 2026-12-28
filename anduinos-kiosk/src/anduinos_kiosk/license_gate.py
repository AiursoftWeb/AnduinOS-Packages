"""Offline Pro license gating for AnduinOS Kiosk Mode."""

from __future__ import annotations

from pathlib import Path
import sys

from .i18n import N_

PRO_REQUIRED_MESSAGE = N_(
    "AnduinOS 2 Pro activation is required to configure Kiosk Mode. "
    "Open About AnduinOS (aosver) to activate."
)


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
        raise LicenseError(PRO_REQUIRED_MESSAGE)
