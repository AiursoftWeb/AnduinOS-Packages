"""Unprivileged GTK-to-executor boundary."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

try:
    from anduinos_license.code import try_normalize_code
    from anduinos_license.crypto import verify_signed_license
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[2] / "anduinos-about" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license.code import try_normalize_code
    from anduinos_license.crypto import verify_signed_license
from collections.abc import Callable
from dataclasses import replace
from enum import Enum

from installer_core.executor import describe_installation_pipeline
from installer_core.encryption import EncryptionCredentials
from installer_core.destructive_test import (
    ALLOWED_TEST_VIRTUALIZATIONS, GUIDED_TEST_ENVIRONMENT, GUIDED_TEST_FLAG,
    detect_virtualization,
)
from installer_core.btrfs import BtrfsCompression
from installer_core.manual_layout import (
    ManualPartitionRole,
    apply_manual_storage_options,
)
from installer_core.model import (
    EncryptionMode,
    Filesystem,
    Firmware,
    InstallMode,
    InstallPlan,
    StorageSpec,
    SwapEncryption,
    EspReplacement,
)
from installer_core.ntfs_resize import (
    GIB,
    MIB,
    NtfsResizeBlockReason,
    NtfsResizeInspection,
)
from installer_core.passwords import hash_password
from installer_core.planning import build_plan
from installer_core.probe import PlatformProbe, probe_platform
from installer_core.storage_inventory import (
    StorageInventory,
    bind_disk_topology,
    probe_storage_inventory as _probe_storage_inventory,
)
from installer_core.storage_ui import (
    GuidedStoragePreview,
    ManualStoragePreview,
    StorageDiskChoice,
    build_guided_storage_preview,
    build_manual_storage_preview,
    build_storage_workflow,
)
from installer_core.validation import validate_plan


class FrontendPlanError(RuntimeError):
    pass


_STORAGE_PROBE_HELPER = "/usr/bin/anduinos-installer-storage-probe"
_PARTED_READ_ONLY_SUFFIX = ("unit", "B", "print", "free")
# The Polkit helper runs both lsblk and parted as root (30s each); keep the
# outer pkexec deadline wider so inner timeouts fire as root rather than making
# unprivileged subprocess.run() SIGKILL setuid-root pkexec with EPERM.
_PKEXEC_PARTED_MIN_TIMEOUT_SECONDS = 75
# The Polkit helper runs lsblk (30s) + ntfs-3g.probe (30s) + ntfsresize --check
# (300s) + ntfsresize --info (300s) = 660s worst-case; keep the outer pkexec
# deadline wider so inner root timeouts fire cleanly instead of hitting EPERM
# and leaving an orphaned root ntfsresize scanning a slow disk.
_PKEXEC_NTFS_INSPECT_TIMEOUT_SECONDS = 720
# The Polkit helper runs lsblk (30s) + dumpe2fs/e2fsck/resize2fs (3 * 1800s) = 5430s.
_PKEXEC_EXT4_INSPECT_TIMEOUT_SECONDS = 5500


def _run_pkexec(
    command: list[str],
    *,
    min_timeout: float | None = None,
    **kwargs: object,
) -> subprocess.CompletedProcess[str]:
    """Run a fixed helper via pkexec when unprivileged.

    When an unprivileged ``subprocess.run()`` times out against setuid-root
    ``pkexec``, Python's internal ``SIGKILL`` fails with ``EPERM`` and masks
    the underlying ``TimeoutExpired`` exception. Translate that back so
    callers see the real timeout rather than "Operation not permitted".
    """

    if os.geteuid() == 0:
        return subprocess.run(command, **kwargs)
    pkexec_kwargs = dict(kwargs)
    timeout = pkexec_kwargs.get("timeout")
    if min_timeout is not None and isinstance(timeout, (int, float)):
        pkexec_kwargs["timeout"] = max(timeout, min_timeout)
    try:
        return subprocess.run(
            ["pkexec", *command],
            **pkexec_kwargs,
        )
    except PermissionError as error:
        if isinstance(error.__context__, subprocess.TimeoutExpired):
            raise error.__context__ from error
        raise


def _run_privileged_parted(
    command: list[str], **kwargs: object
) -> subprocess.CompletedProcess[str]:
    """Run only the fixed read-only geometry probe across the root boundary."""

    if (
        len(command) != 8
        or command[:3] != ["parted", "--machine", "--script"]
        or tuple(command[4:]) != _PARTED_READ_ONLY_SUFFIX
    ):
        raise ValueError("Refusing a non-read-only privileged storage command")
    disk = command[3]
    if os.geteuid() == 0:
        return subprocess.run(command, **kwargs)
    return _run_pkexec(
        [_STORAGE_PROBE_HELPER, disk],
        min_timeout=_PKEXEC_PARTED_MIN_TIMEOUT_SECONDS,
        **kwargs,
    )


def probe_storage_inventory():
    """Probe storage while keeping the GTK process unprivileged.

    ``lsblk`` remains in the desktop process. Only exact, read-only partition
    geometry is delegated to the Polkit-authorized helper.
    """

    return _probe_storage_inventory(parted_run=_run_privileged_parted)


def probe_esp_occupied(partition, *, development_mode=False) -> bool:
    return probe_esp_replacement(partition, development_mode=development_mode) is not None


def probe_esp_replacement(partition, *, development_mode=False):
    """Check the vendor namespace, without granting storage write authority."""
    if development_mode:
        return None
    command = [_STORAGE_PROBE_HELPER, "--esp-inspect", partition.identity.path]
    try:
        result = _run_pkexec(command, capture_output=True, text=True,
                             timeout=600, check=False)
        if result.returncode:
            raise FrontendPlanError(result.stderr.strip() or "ESP inspection failed")
        payload = json.loads(result.stdout)
        if (payload["partuuid"].lower() != partition.identity.partuuid.lower()
                or payload["filesystem_uuid"].upper() != partition.filesystem_uuid.upper()
                or type(payload["occupied"]) is not bool):
            raise ValueError("ESP identity changed; rescan storage")
        if not payload["occupied"]:
            return None
        digest = payload["vendor_digest"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid EFI boot-file fingerprint")
        return EspReplacement(partition.identity.partuuid, partition.filesystem_uuid, digest)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError) as error:
        raise FrontendPlanError(f"Cannot inspect the selected ESP: {error}") from error


def probe_partition_resize(
    partition: str,
    *,
    development_mode: bool = False,
    current_size_bytes: int = 0,
    filesystem: str = "ntfs",
) -> NtfsResizeInspection:
    """Ask the fixed Polkit helper for a read-only NTFS/ext4 assessment."""

    if filesystem not in {"ntfs", "ext4"}:
        raise FrontendPlanError("Only plain NTFS and ext4 shrinking is supported")

    if development_mode:
        if current_size_bytes <= 24 * GIB:
            raise FrontendPlanError(
                "The simulated volume is too small to shrink"
            )
        return NtfsResizeInspection(
            device=partition,
            filesystem=filesystem,
            current_size_bytes=current_size_bytes,
            minimum_size_bytes=24 * GIB,
            maximum_size_bytes=(current_size_bytes - MIB) // MIB * MIB,
            block_reason=NtfsResizeBlockReason.NONE,
            message="Simulated volume passed every read-only check.",
            probe_exit_code=0,
        )
    command = [
        _STORAGE_PROBE_HELPER,
        "--ext4-inspect" if filesystem == "ext4" else "--ntfs-inspect",
        partition,
    ]
    try:
        result = _run_pkexec(
            command,
            capture_output=True,
            text=True,
            timeout=(
                _PKEXEC_EXT4_INSPECT_TIMEOUT_SECONDS
                if filesystem == "ext4"
                else _PKEXEC_NTFS_INSPECT_TIMEOUT_SECONDS
            ),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise FrontendPlanError(
            f"Cannot inspect the {filesystem} volume: {error}"
        ) from error
    if result.returncode != 0:
        raise FrontendPlanError(
            result.stderr.strip() or f"{filesystem} inspection failed"
        )
    try:
        inspection = NtfsResizeInspection.from_json(result.stdout)
    except ValueError as error:
        raise FrontendPlanError(str(error)) from error
    if inspection.device != partition or inspection.filesystem != filesystem:
        raise FrontendPlanError("Resize inspection returned another device or filesystem")
    return inspection


# Keep the existing NTFS entry point for callers; the page uses the neutral name.
probe_ntfs_resize = probe_partition_resize


class StorageStrategy(str, Enum):
    ERASE_BTRFS = "erase-btrfs"
    ERASE_EXT4 = "erase-ext4"
    ALONGSIDE_WINDOWS = "alongside-windows"
    ADVANCED = "advanced-manual"


def clear_guided_storage_selection(state: dict[str, object]) -> None:
    state.pop("esp_replacement", None)
    state["guided_extent_id"] = ""
    state["guided_esp_partuuid"] = ""
    state["guided_storage_preview_model"] = None
    state["_guided_storage_workflow_model"] = None


def clear_manual_storage_selection(state: dict[str, object]) -> None:
    state.pop("esp_replacement", None)
    state["manual_storage_selection_model"] = None
    state["manual_storage_preview_model"] = None
    state["_manual_storage_workflow_model"] = None


def clear_storage_strategy(state: dict[str, object]) -> None:
    """Clear choices whose meaning depends on one exact target topology."""

    clear_disk_credentials(state)
    state["storage_strategy"] = ""
    state["storage_mode"] = InstallMode.ERASE_DISK.value
    state["filesystem"] = Filesystem.BTRFS.value
    clear_guided_storage_selection(state)
    clear_manual_storage_selection(state)


def clear_storage_target(state: dict[str, object]) -> None:
    for key in (
        "disk",
        "disk_size",
        "disk_model",
        "disk_stable_id",
        "disk_topology_digest",
    ):
        state[key] = ""
    state["disk_size_bytes"] = 0
    state["disk_external"] = False
    state["disk_windows_detected"] = False
    state["disk_bitlocker_detected"] = False
    state["disk_has_existing_partitions"] = False
    state["disk_erase_available"] = False
    clear_storage_strategy(state)


def bind_storage_target(
    state: dict[str, object],
    choice: StorageDiskChoice,
) -> bool:
    """Bind one disk and invalidate every choice from another topology."""

    disk = choice.disk.identity
    changed = (
        str(state.get("disk_stable_id") or "") != disk.stable_id
        or int(state.get("disk_size_bytes") or 0)
        != disk.expected_size_bytes
        or (
            bool(state.get("disk_topology_digest"))
            and state.get("disk_topology_digest")
            != choice.disk.topology_digest
        )
    )
    if changed:
        clear_storage_strategy(state)
    state["disk"] = disk.path
    state["disk_size"] = _human_size(disk.expected_size_bytes)
    state["disk_size_bytes"] = disk.expected_size_bytes
    state["disk_model"] = disk.model
    state["disk_stable_id"] = disk.stable_id
    state["disk_topology_digest"] = choice.disk.topology_digest
    state["disk_external"] = choice.disk.external
    state["disk_windows_detected"] = choice.coexistence.windows_detected
    state["disk_bitlocker_detected"] = choice.coexistence.bitlocker_detected
    state["disk_has_existing_partitions"] = bool(choice.disk.partitions)
    state["disk_erase_available"] = choice.erase_available
    return changed


def apply_storage_strategy(
    state: dict[str, object],
    strategy: StorageStrategy,
) -> None:
    if not isinstance(strategy, StorageStrategy):
        raise ValueError("Invalid storage strategy")
    changed = state.get("storage_strategy") != strategy.value
    if changed:
        clear_disk_credentials(state)
        clear_guided_storage_selection(state)
        clear_manual_storage_selection(state)
        state.pop("swap_size_mib", None)
        state.pop("include_recovery", None)
    state["storage_strategy"] = strategy.value
    if strategy is StorageStrategy.ERASE_BTRFS:
        state["storage_mode"] = InstallMode.ERASE_DISK.value
        state["filesystem"] = Filesystem.BTRFS.value
    elif strategy is StorageStrategy.ERASE_EXT4:
        state["storage_mode"] = InstallMode.ERASE_DISK.value
        state["filesystem"] = Filesystem.EXT4.value
    else:
        state["storage_mode"] = InstallMode.MANUAL.value
        if changed or state.get("filesystem") not in {
            Filesystem.BTRFS.value,
            Filesystem.EXT4.value,
        }:
            state["filesystem"] = Filesystem.BTRFS.value


def _human_size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size_bytes} B"


def clear_disk_credentials(state: dict[str, object]) -> None:
    """Drop wizard references and clear entries without leaving a UI copy."""
    for name in ("disk_password", "disk_password_confirmation", "disk_recovery_key"):
        state[name] = ""
    state["disk_recovery_key_saved"] = False
    state["swap_encryption"] = "auto"
    clear_ui = state.pop("_clear_disk_password_ui", None)
    if callable(clear_ui):
        clear_ui()


def disposable_encryption_preview() -> bool:
    """Reuse the existing VM-only executor opt-in for M1 installation tests.

    This only exposes controls. The privileged executor independently requires
    both opt-ins, root, QEMU/KVM and its exact disposable /dev/vda target.
    Ordinary launches and --development retain their existing behavior.
    """
    return (os.environ.get(GUIDED_TEST_ENVIRONMENT) == "1"
            and detect_virtualization() in ALLOWED_TEST_VIRTUALIZATIONS)


def prepare_encryption_credentials(state: dict[str, object]) -> EncryptionCredentials | None:
    """Validate the wizard inputs without serializing them into the plan."""
    password = str(state.get("disk_password") or "")
    confirmation = str(state.get("disk_password_confirmation") or "")
    if not password and not confirmation:
        return None
    if not state.get("has_pro_entitlement"):
        raise FrontendPlanError("Encrypted installation is not available yet")
    if state.get("storage_mode", "erase-disk") not in {"erase-disk", "manual"}:
        raise FrontendPlanError("Disk encryption requires a supported installation mode")
    credentials = EncryptionCredentials(password, str(state.get("disk_recovery_key") or ""))
    try:
        # Validate printable ASCII and layout mappability on the first box
        # before comparing against confirmation so invalid characters surface
        # immediately while typing.
        if password:
            credentials.validate(
                keyboard_layout=str(state.get("keyboard") or "us"),
                keyboard_variant=str(state.get("keyboard_variant") or ""),
            )
        if password != confirmation:
            raise FrontendPlanError("The disk passwords do not match")
        if not password:
            credentials.validate(
                keyboard_layout=str(state.get("keyboard") or "us"),
                keyboard_variant=str(state.get("keyboard_variant") or ""),
            )
        if not state.get("disk_recovery_key_saved"):
            raise FrontendPlanError("Save the emergency recovery key before continuing")
    except Exception:
        credentials.clear()
        raise
    return credentials


def _validate_executor_credentials(plan: InstallPlan, credentials: EncryptionCredentials | None) -> None:
    encrypted = plan.storage.encryption is EncryptionMode.LUKS2
    if encrypted != (credentials is not None):
        raise ValueError("Disk credentials do not match the installation plan")
    if credentials is not None:
        keyboard = plan.regional.keyboard
        credentials.validate(
            keyboard_layout=keyboard.layout,
            keyboard_variant=keyboard.variant,
        )


def clear_plaintext_passwords(state: dict[str, object]) -> None:
    """Erase account secrets from both shared state and the visible entries."""

    clear_disk_credentials(state)
    state["password"] = ""
    state["password_confirmation"] = ""
    clear_ui = state.pop("_clear_password_ui", None)
    if callable(clear_ui):
        clear_ui()


def create_install_plan(
    state: dict[str, object],
    *,
    inventory: StorageInventory | None = None,
    platform: PlatformProbe | None = None,
    clear_passwords: bool = True,
) -> InstallPlan:
    try:
        storage_mode = InstallMode(
            str(state.get("storage_mode", InstallMode.ERASE_DISK.value))
        )
    except ValueError as error:
        if clear_passwords:
            clear_plaintext_passwords(state)
        raise FrontendPlanError("Unsupported storage mode") from error
    if storage_mode not in {
        InstallMode.ERASE_DISK,
        InstallMode.GUIDED_COEXISTENCE,
        InstallMode.MANUAL,
    }:
        if clear_passwords:
            clear_plaintext_passwords(state)
        raise FrontendPlanError("Unsupported storage mode")

    swap_encryption = str(state.get("swap_encryption", "auto"))
    encryption = EncryptionMode.NONE
    try:
        credentials = prepare_encryption_credentials(state)
        if credentials is not None:
            encryption = EncryptionMode.LUKS2
            credentials.clear()
    except Exception:
        if clear_passwords:
            clear_plaintext_passwords(state)
        raise
    password = str(state.get("password") or "")
    confirmation = str(state.get("password_confirmation") or "")
    try:
        if not password or not confirmation:
            raise FrontendPlanError("A password is required")
        if password != confirmation:
            raise FrontendPlanError("The two passwords do not match")
        password_hash = hash_password(password)
    finally:
        # One-shot callers clear immediately. The GTK confirmation flow keeps
        # the entries only until the user accepts the already validated plan,
        # so cancelling the confirmation does not force password re-entry.
        if clear_passwords:
            clear_plaintext_passwords(state)

    selected_path = str(state.get("disk") or "")
    selected_id = str(state.get("disk_stable_id") or "")
    selected_size = int(state.get("disk_size_bytes") or 0)
    if inventory is None:
        inventory = probe_storage_inventory()
    selected = next(
        (
            item
            for item in inventory.disks
            if item.identity.stable_id == selected_id
            and item.identity.expected_size_bytes == selected_size
        ),
        None,
    )
    if selected is None:
        raise FrontendPlanError(
            "The selected disk changed or disappeared; select it again"
        )
    selected_topology = str(state.get("disk_topology_digest") or "")
    if (
        selected_topology
        and selected.topology_digest != selected_topology
    ):
        raise FrontendPlanError(
            "The selected disk topology changed; select it again"
        )
    # The path selected by GTK is a display hint only. Stable identity and
    # topology authorize the target; the executor resolves the current path.
    if selected_path != selected.identity.path:
        state["disk"] = selected.identity.path
    if platform is None:
        platform = probe_platform()
    if encryption is EncryptionMode.LUKS2 and platform.firmware is not Firmware.UEFI:
        raise FrontendPlanError("Disk encryption requires UEFI")
    base_choices = dict(state, encryption=encryption.value, swap_encryption=swap_encryption)
    storage_override = None
    if storage_mode is InstallMode.MANUAL:
        base_choices = dict(base_choices)
        base_choices.pop("swap_size_mib", None)
        previous_preview = state.get("manual_storage_preview_model")
        if not isinstance(previous_preview, ManualStoragePreview):
            raise FrontendPlanError(
                "Manual storage selection is missing; rescan and review it again"
            )
        try:
            filesystem = Filesystem(
                str(state.get("filesystem") or "btrfs")
            )
            selection = replace(
                previous_preview.selection,
                filesystem=filesystem,
            )
            has_explicit_aux = any(
                item.role in {ManualPartitionRole.SWAP, ManualPartitionRole.RECOVERY}
                for item in selection.new_partitions
            )
            if not has_explicit_aux:
                requested_swap = state.get("swap_size_mib")
                requested_swap_mib = (
                    0 if requested_swap is None else int(requested_swap)
                )
                requested_recovery = (
                    bool(state.get("has_pro_entitlement"))
                    and bool(state.get("include_recovery", False))
                )
                if requested_swap_mib > 0 or requested_recovery or encryption is EncryptionMode.LUKS2:
                    selection = apply_manual_storage_options(
                        selection,
                        swap_size_mib=requested_swap_mib,
                        include_recovery=requested_recovery,
                        encrypted=encryption is EncryptionMode.LUKS2,
                    )
            current_preview = build_manual_storage_preview(
                build_storage_workflow(inventory, platform),
                selection,
                encryption=encryption,
                swap_encryption=SwapEncryption(swap_encryption),
            )
        except (KeyError, ValueError) as error:
            raise FrontendPlanError(
                "The manual disk layout changed; rescan and review it again"
            ) from error
        swap_size_mib = next(
            (
                item.end_mib - item.start_mib
                for item in current_preview.graph.partitions
                if item.name == "swap"
            ),
            0,
        )
        include_recovery = any(
            item.name == "recovery"
            for item in current_preview.graph.partitions
        )
        storage_override = StorageSpec(
            mode=InstallMode.MANUAL,
            disk=selected.identity,
            filesystem=filesystem,
            swap_size_mib=swap_size_mib,
            graph=current_preview.graph,
            btrfs_compression=BtrfsCompression(
                state.get("btrfs_compression", "balanced")
            ),
            encryption=encryption,
            include_recovery=include_recovery,
        )

    plan = build_plan(
        base_choices,
        selected.identity,
        platform,
        password_hash,
        disk_binding=bind_disk_topology(inventory, selected_id),
        inventory_digest=inventory.digest,
        storage_override=storage_override,
    )
    if storage_mode is InstallMode.ERASE_DISK:
        return plan

    if storage_mode is InstallMode.MANUAL:
        plan = replace(
            plan,
            boot=replace(plan.boot,
                         esp_replacement=_confirmed_esp_replacement(state, current_preview)),
        )
        validate_plan(plan)
        state["manual_storage_preview_model"] = current_preview
        return plan

    previous_preview = state.get("guided_storage_preview_model")
    if not isinstance(previous_preview, GuidedStoragePreview):
        raise FrontendPlanError(
            "Guided storage selection is missing; rescan and select it again"
        )
    try:
        filesystem = Filesystem(str(state.get("filesystem") or "btrfs"))
        selection = replace(
            previous_preview.selection,
            filesystem=filesystem,
        )
        current_preview = build_guided_storage_preview(
            build_storage_workflow(inventory, platform),
            selection,
            swap_size_mib=(
                state.get("swap_size_mib")
                if isinstance(state.get("swap_size_mib"), int)
                else None
            ),
        )
    except (KeyError, ValueError) as error:
        raise FrontendPlanError(
            "The selected unallocated space or EFI partition changed; "
            "rescan and select it again"
        ) from error

    plan = replace(
        plan,
        storage=replace(
            plan.storage,
            mode=InstallMode.GUIDED_COEXISTENCE,
            filesystem=filesystem,
            swap_size_mib=current_preview.swap_size_mib,
            graph=current_preview.graph,
        ),
        boot=replace(plan.boot, install_fallback_path=current_preview.graph.creates_esp,
                     esp_replacement=_confirmed_esp_replacement(state, current_preview)),
    )
    validate_plan(plan)
    state["guided_storage_preview_model"] = current_preview
    return plan


def _confirmed_esp_replacement(state, preview):
    authorization = state.get("esp_replacement")
    if authorization is None:
        return None
    esp = next((p for p in preview.disk.partitions
                if p.identity.partuuid == preview.selection.reused_esp_partuuid), None)
    if (not isinstance(authorization, EspReplacement)
            or esp is None
            or authorization.partuuid != esp.identity.partuuid
            or authorization.filesystem_uuid.upper() != esp.filesystem_uuid.upper()):
        raise FrontendPlanError("The selected ESP changed; review replacement again")
    return authorization


class ExecutorClient:
    """Stream one immutable plan to the privileged helper as JSON events."""

    def __init__(
        self, helper: str = "/usr/bin/anduinos-installer-executor", *,
        destructive_test: bool = False,
        has_pro_entitlement: bool = False,
    ):
        self.helper = helper
        self.destructive_test = destructive_test
        self.has_pro_entitlement = has_pro_entitlement

    def run(
        self,
        plan: InstallPlan,
        log: Callable[[str], None],
        progress: Callable[[str, int, int], None],
        step_status: Callable[[str, str, str], None] | None = None,
        *,
        encryption_credentials: EncryptionCredentials | None = None,
        signed_license: dict[str, str] | None = None,
        pro_activation_code: str | None = None,
    ) -> tuple[bool, str]:
        step_status = step_status or (
            lambda _step, _status, _message: None
        )
        verified_license = None
        normalized_code = None
        try:
            validate_plan(plan)
            _validate_executor_credentials(plan, encryption_credentials)
            if pro_activation_code is not None:
                if not self.has_pro_entitlement:
                    raise ValueError("Pro activation code requires Pro entitlement")
                normalized_code = try_normalize_code(pro_activation_code)
                if normalized_code is None:
                    raise ValueError("Invalid Pro activation code format")
            elif signed_license is not None:
                if not self.has_pro_entitlement:
                    raise ValueError("Signed license requires Pro entitlement")
                verified_license = verify_signed_license(signed_license).to_dict()
        except Exception as error:
            if encryption_credentials is not None:
                encryption_credentials.clear()
            return False, str(error)
        inhibited_helper = [
            "/usr/bin/systemd-inhibit",
            "--what=shutdown:sleep:idle",
            "--mode=block",
            "--why=Installing AnduinOS",
            self.helper,
        ]
        if self.destructive_test:
            # Carry both existing executor opt-ins across sudo explicitly;
            # sudo's environment filtering must not turn a VM test into a
            # release invocation. Keep the public no-arguments launcher intact:
            # only this explicitly selected VM path calls the internal CLI.
            # That CLI independently verifies root, virtualization and target.
            inhibited_helper[-1:] = [
                "/usr/bin/env", f"{GUIDED_TEST_ENVIRONMENT}=1",
                "/usr/bin/python3",
                "/usr/lib/anduinos-installer-beta/executor_cli.py",
                GUIDED_TEST_FLAG,
            ]
        if self.has_pro_entitlement:
            inhibited_helper.append("--pro-entitlement")
        # The inhibitor protects the privileged executor's destructive
        # lifetime, so acquire it inside the same privilege boundary. Asking
        # the unprivileged GTK process for a block inhibitor is unreliable when
        # its helper was launched outside the graphical session scope and can
        # fail with a non-interactive polkit challenge before sudo is reached.
        command = inhibited_helper
        if os.geteuid() != 0:
            command = ["/usr/bin/sudo", "--non-interactive", *inhibited_helper]
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert process.stdin is not None
            assert process.stdout is not None
            process.stdin.write(json.dumps(plan.to_dict()) + "\n")
            if encryption_credentials is not None:
                # The executor reads this second private line separately. It
                # never enters the immutable plan, argv or progress stream.
                process.stdin.write(json.dumps({
                    "passphrase": encryption_credentials.passphrase,
                    "recovery_key": encryption_credentials.recovery_key,
                }) + "\n")
            if normalized_code is not None:
                process.stdin.write(
                    json.dumps({"pro_activation_code": normalized_code}) + "\n"
                )
            elif verified_license is not None:
                process.stdin.write(
                    json.dumps({"signed_license": verified_license}) + "\n"
                )
            process.stdin.close()
            if encryption_credentials is not None:
                encryption_credentials.clear()

            final_error = ""
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    log(f"Malformed executor event: {line.rstrip()}")
                    continue
                kind = event.get("event")
                if kind == "log":
                    log(str(event.get("message", "")))
                elif kind == "progress":
                    progress(
                        str(event.get("step", "")),
                        int(event.get("done", 0)),
                        int(event.get("total", 1)),
                    )
                elif kind == "step-status":
                    step_status(
                        str(event.get("step", "")),
                        str(event.get("status", "")),
                        str(event.get("message", "")),
                    )
                elif kind == "complete":
                    final_error = str(event.get("error", ""))
            stderr = process.stderr.read() if process.stderr else ""
            returncode = process.wait()
            if returncode != 0:
                return False, final_error or stderr.strip() or "Executor failed"
            return True, ""
        except OSError as error:
            return False, f"Could not start privileged executor: {error}"
        finally:
            if encryption_credentials is not None:
                encryption_credentials.clear()


class DevelopmentExecutorClient:
    """Exercise the frontend contract without starting privileged code."""

    def run(
        self,
        plan: InstallPlan,
        log: Callable[[str], None],
        progress: Callable[[str, int, int], None],
        step_status: Callable[[str, str, str], None] | None = None,
        *,
        encryption_credentials: EncryptionCredentials | None = None,
        signed_license: dict[str, str] | None = None,
        pro_activation_code: str | None = None,
    ) -> tuple[bool, str]:
        step_status = step_status or (
            lambda _step, _status, _message: None
        )
        try:
            validate_plan(plan)
            _validate_executor_credentials(plan, encryption_credentials)
            if pro_activation_code is not None:
                if try_normalize_code(pro_activation_code) is None:
                    raise ValueError("Invalid Pro activation code format")
            elif signed_license is not None:
                verify_signed_license(signed_license)
        except Exception as error:
            if encryption_credentials is not None:
                encryption_credentials.clear()
            return False, str(error)

        if encryption_credentials is not None:
            encryption_credentials.clear()
        pipeline = describe_installation_pipeline(plan)
        total = sum(weight for _step, weight in pipeline)
        completed = 0
        log("DEVELOPMENT MODE: the privileged executor is disabled.")
        log("The immutable installation plan passed schema validation.")
        log(f"Architecture: {plan.platform.architecture.value}")
        log(
            "Firmware mode: "
            + (
                "UEFI"
                if plan.platform.firmware.value == "uefi"
                else "Legacy BIOS"
            )
        )
        log(
            "Secure Boot: "
            + plan.platform.secure_boot.value.replace("-", " ")
        )
        log(f"Selected target disk: {plan.storage.disk.path}")
        log("Other disks and EFI System Partitions are excluded")
        log(f"Target filesystem: {plan.storage.filesystem.value}")
        if plan.storage.filesystem is Filesystem.BTRFS:
            log(
                "Disk Snapshots Manager policy: retain the package copied from the Live "
                "system, verify it, and use the repository only as a legacy "
                "fallback"
            )
        else:
            log(
                "Disk Snapshots Manager policy: remove the live payload from the "
                f"{plan.storage.filesystem.value} target"
            )
        for step, weight in pipeline:
            progress(step, completed, total)
            step_status(step, "running", "")
            log(f"[{step}] simulated; no command was executed")
            for second in range(4):
                log(f"sleep {second}")
                time.sleep(1)
            completed += weight
            step_status(step, "succeeded", "")
        progress("complete", total, total)
        log("Simulation complete. No disk, mount, firmware, or target changed.")
        return True, ""
