"""Step B: End-of-installation Pro online activation with graceful offline fallback.

Runs AFTER ``ConfigureSystemStep`` so the user's real target ``hostname`` is
already finalized. Never blocks installation:
- Online success -> writes ``/target/etc/anduinos/pro-edition`` (0644) and
  ``/target/etc/anduinos/license-signed.json`` (0644) -> State 4 on first boot.
- Offline / timeout / error -> writes ``/target/etc/anduinos/pro-edition``
  (0644) and ``/target/etc/anduinos/license-unsigned.bin`` (0600 root:root) ->
  State 2 on first boot for one-click activation in ``aosver``.
- Pro execution without an activation code (e.g. ``--bypass-payment``) ->
  writes ``/target/etc/anduinos/pro-edition`` (0644) only -> State 3
  (``pro_unactivated``) on first boot so ``aosver`` prompts for activation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Callable

try:
    from anduinos_license.client import ActivationOutcome, activate_online
    from anduinos_license.hardware import collect_hardware_identity_privileged
    from anduinos_license.protocol import (
        PRO_EDITION_MARKER_NAME,
        SIGNED_LICENSE_NAME,
        UNSIGNED_LICENSE_NAME,
    )
    from anduinos_license.state import (
        SystemLicenseState,
        read_system_license,
        write_pro_edition_marker,
        write_unsigned_license,
        write_verified_license,
    )
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[3] / "anduinos-about" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license.client import ActivationOutcome, activate_online
    from anduinos_license.hardware import collect_hardware_identity_privileged
    from anduinos_license.protocol import (
        PRO_EDITION_MARKER_NAME,
        SIGNED_LICENSE_NAME,
        UNSIGNED_LICENSE_NAME,
    )
    from anduinos_license.state import (
        SystemLicenseState,
        read_system_license,
        write_pro_edition_marker,
        write_unsigned_license,
        write_verified_license,
    )

from .steps import FailurePolicy, InstallContext, StepSkipped, StepWarning
from .validation import ExecutionPolicy


@dataclass
class ActivateProLicenseStep:
    """Activate AnduinOS 2 Pro online after target hostname is configured."""

    activator: Callable[..., object] = activate_online
    hardware_collector: Callable[..., object] = collect_hardware_identity_privileged
    id: str = "activate-pro-license"
    title: str = "Activate AnduinOS online"
    failure_policy: FailurePolicy = FailurePolicy.WARNING
    progress_weight: int = 2
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        return None

    def execute(self, context: InstallContext) -> None:
        target = context.values["target"]
        etc_dir = target / "etc/anduinos"

        # Pre-signed envelope (optional direct pass-through).
        if context.signed_license is not None:
            write_verified_license(
                context.signed_license,
                target_path=etc_dir,
                remove_unsigned=True,
            )
            context.values["pro_license_written"] = "signed"
            context.log("AnduinOS 2 Pro license installed")
            return

        code = context.pro_activation_code
        if not code:
            if context.execution_policy in (
                ExecutionPolicy.PRO,
                ExecutionPolicy.GUIDED_DESTRUCTIVE_TEST_PRO,
            ):
                write_pro_edition_marker(etc_dir=etc_dir)
                context.values["pro_license_written"] = "unactivated"
                context.log(
                    "Installed AnduinOS 2 Pro without an activation code; "
                    "target will boot in unactivated Pro state until activated in About AnduinOS"
                )
                return
            raise StepSkipped("No Pro activation code provided for this installation")

        network_online = context.values.get("network_online", True)
        if not network_online:
            write_unsigned_license(code, etc_dir=etc_dir)
            context.values["pro_license_written"] = "unsigned"
            context.log(
                "Offline installation; saved AnduinOS 2 Pro activation code for one-click activation in About AnduinOS"
            )
            raise StepSkipped(
                "Offline installation; saved activation code for online activation in About AnduinOS"
            )

        hostname = context.plan.identity.hostname
        try:
            hardware = self.hardware_collector(hostname=hostname)
            result = self.activator(
                code,
                hardware,
                hostname_override=hostname,
            )
        except Exception:
            write_unsigned_license(code, etc_dir=etc_dir)
            context.values["pro_license_written"] = "unsigned"
            context.log(
                "Online activation could not be completed; saved activation code securely for About AnduinOS"
            )
            raise StepWarning(
                "Could not activate online during installation; your code was saved securely so you can finish activation in About AnduinOS after reboot."
            ) from None

        if (
            getattr(result, "outcome", None) is ActivationOutcome.ONLINE_ACTIVATED
            and getattr(result, "signed_license", None)
        ):
            write_verified_license(
                result.signed_license,
                target_path=etc_dir,
                remove_unsigned=True,
            )
            context.values["pro_license_written"] = "signed"
            context.log("AnduinOS 2 Pro activated online")
            return

        # Graceful fallback: NEVER fail installation. Boot into State 2 so user
        # clicks Activate Online Now inside About AnduinOS (aosver).
        write_unsigned_license(code, etc_dir=etc_dir)
        context.values["pro_license_written"] = "unsigned"
        context.log(
            "Online activation did not finish during installation; saved activation code securely for About AnduinOS"
        )
        raise StepWarning(
            "Online activation did not finish during installation; your code was saved securely so you can activate in About AnduinOS after reboot."
        )

    def verify(self, context: InstallContext) -> None:
        mode = context.values.get("pro_license_written")
        if not mode:
            return
        etc_dir = context.values["target"] / "etc/anduinos"
        marker = etc_dir / PRO_EDITION_MARKER_NAME
        if (
            marker.is_symlink()
            or not marker.is_file()
            or (marker.stat().st_mode & 0o777) != 0o644
        ):
            raise RuntimeError("AnduinOS Pro edition marker verification failed")

        if mode == "signed":
            signed_file = etc_dir / SIGNED_LICENSE_NAME
            if (
                signed_file.is_symlink()
                or not signed_file.is_file()
                or (signed_file.stat().st_mode & 0o777) != 0o644
                or not read_system_license(etc_dir, verify_board_model=False).licensed
            ):
                raise RuntimeError("AnduinOS 2 Pro signed license verification failed")
        elif mode == "unsigned":
            unsigned_file = etc_dir / UNSIGNED_LICENSE_NAME
            if (
                unsigned_file.is_symlink()
                or not unsigned_file.is_file()
                or (unsigned_file.stat().st_mode & 0o777) != 0o600
            ):
                raise RuntimeError("AnduinOS 2 Pro saved activation code verification failed")
        elif mode == "unactivated":
            status = read_system_license(etc_dir, verify_board_model=False)
            if (
                (etc_dir / SIGNED_LICENSE_NAME).exists()
                or (etc_dir / UNSIGNED_LICENSE_NAME).exists()
                or status.state is not SystemLicenseState.PRO_UNACTIVATED
            ):
                raise RuntimeError("AnduinOS 2 Pro unactivated edition verification failed")

    def cleanup(self, context: InstallContext) -> None:
        return None
