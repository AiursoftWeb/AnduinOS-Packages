"""Offline Pro license gating for AnduinOS Offline Updater."""
from pathlib import Path
import sys

from .native import BundleError

PRO_REQUIRED_MESSAGE = (
    "A valid AnduinOS 2 Pro activation is required on this device. "
    "Open About AnduinOS (aosver) to activate."
)


def _read_system_license(*, require_exact_hardware: bool = False):
    try:
        from anduinos_license.state import read_system_license
    except ModuleNotFoundError:
        license_src = Path(__file__).resolve().parents[3] / "anduinos-about" / "src"
        if str(license_src) not in sys.path:
            sys.path.insert(0, str(license_src))
        from anduinos_license.state import read_system_license
    return read_system_license(require_exact_hardware=require_exact_hardware)


def is_pro_activated() -> bool:
    """Layer 1 offline check (Ed25519 signature + board model) for unprivileged UI/CLI."""
    return bool(_read_system_license(require_exact_hardware=False).licensed)


def require_pro_license_exact() -> None:
    """Layer 2 offline check (exact hardware fingerprint) for root helper actions."""
    if not _read_system_license(require_exact_hardware=True).licensed:
        raise BundleError(PRO_REQUIRED_MESSAGE)
