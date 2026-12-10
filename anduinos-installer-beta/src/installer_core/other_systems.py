"""Read-only discovery of UEFI Windows loaders on target and other disks."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .bootloader import read_pe_machine
from .command import CommandRunner
from .model import Architecture, Firmware
from .steps import FailurePolicy, InstallContext, StepSkipped
from .storage_inventory import StorageInventory, probe_storage_inventory


WINDOWS_LOADER_RELATIVE = Path("EFI/Microsoft/Boot/bootmgfw.efi")
WINDOWS_LOADER_GRUB_PATH = "/EFI/Microsoft/Boot/bootmgfw.efi"
WINDOWS_GRUB_SCRIPT = Path("etc/grub.d/42_anduinos_windows")
WINDOWS_RTC_ADJTIME = Path("etc/adjtime")
WINDOWS_RTC_ADJTIME_CONTENT = "0.0 0 0\n0\nLOCAL\n"
FAT_UUID_RE = re.compile(r"^[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}$")
GPT_PARTUUID_RE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
)


@dataclass(frozen=True)
class WindowsBootloader:
    disk_stable_id: str
    partition_path: str
    partuuid: str
    filesystem_uuid: str


def discover_windows_bootloaders(
    inventory: StorageInventory,
    *,
    target_disk_id: str,
    architecture: Architecture,
    runner: CommandRunner,
    log: Callable[[str], None],
    scratch_root: Path = Path("/run/anduinos-installer"),
    target_esp: Path | None = None,
    target_esp_device: str = "",
) -> tuple[WindowsBootloader, ...]:
    """Find Windows loaders without writing or remounting existing ESPs."""

    expected_machine = (
        0x8664 if architecture is Architecture.AMD64 else 0xAA64
    )
    discovered: list[WindowsBootloader] = []
    scratch_root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def inspect_loader(disk, partition, mount_path):
        loader = mount_path / WINDOWS_LOADER_RELATIVE
        if not loader.is_file():
            return
        try:
            machine = read_pe_machine(loader)
        except (OSError, RuntimeError) as error:
            log(
                "Ignoring invalid Windows EFI loader on "
                f"{partition.identity.path}: {error}"
            )
            return
        if machine != expected_machine:
            log(
                "Ignoring Windows EFI loader for another "
                f"architecture on {partition.identity.path}"
            )
            return
        discovered.append(
            WindowsBootloader(
                disk_stable_id=disk.identity.stable_id,
                partition_path=partition.identity.path,
                partuuid=partition.identity.partuuid,
                filesystem_uuid=partition.filesystem_uuid.strip().upper(),
            )
        )

    for disk in inventory.disks:
        # The loader itself is the evidence: encrypted Windows data volumes
        # need not be recognizable as NTFS for an ESP to contain Windows.
        for partition in disk.partitions:
            filesystem_uuid = partition.filesystem_uuid.strip()
            if (
                not partition.is_efi_filesystem_candidate
                or not partition.identity.partuuid
                or not FAT_UUID_RE.fullmatch(filesystem_uuid)
            ):
                continue

            if partition.mountpoints:
                # Only read an existing mount when it is the installer's
                # verified target ESP. Never remount/unmount it or inspect an
                # unrelated user mount through this exception.
                if (
                    target_esp is not None
                    and disk.identity.stable_id == target_disk_id
                    and partition.identity.path == target_esp_device
                    and str(target_esp) in partition.mountpoints
                ):
                    try:
                        inspect_loader(disk, partition, target_esp)
                    except OSError as error:
                        log(f"Could not inspect target EFI System Partition: {error}")
                continue

            with tempfile.TemporaryDirectory(
                prefix="windows-esp-check-",
                dir=scratch_root,
            ) as directory:
                mounted = False
                try:
                    runner.run(
                        (
                            "mount",
                            "--read-only",
                            "--types",
                            "vfat",
                            "--options",
                            "nosuid,nodev,noexec",
                            partition.identity.path,
                            directory,
                        ),
                        timeout=30,
                    )
                    mounted = True
                    inspect_loader(disk, partition, Path(directory))
                except Exception as error:
                    log(
                        "Could not inspect EFI System Partition "
                        f"{partition.identity.path} read-only: {error}"
                    )
                finally:
                    if mounted:
                        runner.run(("umount", directory), timeout=30)

    uuid_counts: dict[str, int] = {}
    for item in discovered:
        uuid_counts[item.filesystem_uuid] = (
            uuid_counts.get(item.filesystem_uuid, 0) + 1
        )
    unique = tuple(
        item
        for item in discovered
        if uuid_counts[item.filesystem_uuid] == 1
    )
    if len(unique) != len(discovered):
        log(
            "Ignoring Windows EFI loaders with duplicate filesystem UUIDs"
        )
    return tuple(
        sorted(
            unique,
            key=lambda item: (
                item.disk_stable_id,
                item.partuuid.lower(),
            ),
        )
    )


def build_windows_grub_script(
    bootloaders: tuple[WindowsBootloader, ...],
    *,
    architecture: Architecture = Architecture.AMD64,
) -> str:
    """Generate a deterministic grub-mkconfig fragment for Windows EFI."""

    if not bootloaders:
        raise ValueError("No Windows bootloaders were supplied")
    suffix = "x64" if architecture is Architecture.AMD64 else "aa64"
    # Dual-bootloader compatibility: emit the legacy timeout fallback ONLY when
    # anduinos-grub's boot policy engine is absent (e.g., Ubuntu upstream GRUB),
    # so dual-boot Windows menus stay visible on stock GRUB while anduinos-grub
    # retains full unified timeout control.
    lines = [
        "#!/bin/sh",
        "# Generated by AnduinOS Installer; foreign disks are never written.",
        "if [ ! -f /usr/lib/python3/dist-packages/anduinos_boot_policy.py ]; then",
        "cat <<'ANDUINOS_WINDOWS_TIMEOUT_EOF'",
        'if [ "${timeout_style}" = hidden ]; then',
        "    set timeout_style=menu",
        "fi",
        'if [ "${timeout}" = 0 ]; then',
        "    set timeout=10",
        "fi",
        "ANDUINOS_WINDOWS_TIMEOUT_EOF",
        "fi",
        "cat <<'ANDUINOS_WINDOWS_EOF'",
    ]
    multiple = len(bootloaders) > 1
    for index, bootloader in enumerate(bootloaders, start=1):
        if not FAT_UUID_RE.fullmatch(bootloader.filesystem_uuid):
            raise ValueError("Invalid Windows EFI filesystem UUID")
        title = (
            f"Windows Boot Manager ({index})"
            if multiple
            else "Windows Boot Manager"
        )
        entry_lines = [
            f"# AnduinOS Windows entry: "
            f"{bootloader.filesystem_uuid}",
            f"menuentry '{title}' --class windows --class os {{",
            "    insmod part_gpt",
            "    insmod fat",
            "    insmod chain",
        ]
        partuuid = bootloader.partuuid.strip().lower()
        if GPT_PARTUUID_RE.fullmatch(partuuid):
            # Prefer a firmware-direct UEFI BootNext cold boot so Windows sees
            # pristine TPM PCR 7/4 (BitLocker). Falls back to chainloader below
            # if the helper is absent or no matching Boot#### NVRAM entry exists.
            entry_lines.extend(
                (
                    f'    if [ -n "${{fw_path}}" -a -f "${{fw_path}}/bootnext{suffix}.efi" ]; then',
                    f'        if chainloader "${{fw_path}}/bootnext{suffix}.efi" --partuuid {partuuid} --loader {WINDOWS_LOADER_GRUB_PATH}; then',
                    "            boot",
                    "        fi",
                    "    fi",
                )
            )
        entry_lines.extend(
            (
                "    search --no-floppy --fs-uuid --set=root "
                f"{bootloader.filesystem_uuid}",
                f"    chainloader {WINDOWS_LOADER_GRUB_PATH}",
                "}",
            )
        )
        lines.extend(entry_lines)
    lines.extend(("ANDUINOS_WINDOWS_EOF", ""))
    return "\n".join(lines)


@dataclass
class CheckOtherDiskSystemsStep:
    runner: CommandRunner
    inventory_probe: object = probe_storage_inventory
    windows_probe: object = discover_windows_bootloaders
    id: str = "check-other-disk-systems"
    title: str = "Check for Windows installations"
    failure_policy: FailurePolicy = FailurePolicy.WARNING
    progress_weight: int = 1
    destructive: bool = False

    def preflight(self, context: InstallContext) -> None:
        context.validate_plan()
        if context.plan.platform.firmware is not Firmware.UEFI:
            raise RuntimeError("Windows EFI detection requires UEFI")
        self.runner.require_commands(("mount", "umount", "chroot"))

    def execute(self, context: InstallContext) -> None:
        target = _target(context)
        inventory = self.inventory_probe()
        bootloaders = self.windows_probe(
            inventory,
            target_disk_id=context.plan.storage.disk.stable_id,
            target_esp=target / "boot/efi",
            target_esp_device=context.values.get("partition_devices", {}).get("efi-system", ""),
            architecture=context.plan.platform.architecture,
            runner=self.runner,
            log=context.log,
        )
        context.values["other_disk_windows_bootloaders"] = bootloaders
        script_path = target / WINDOWS_GRUB_SCRIPT
        if not bootloaders:
            if script_path.exists() or script_path.is_symlink():
                script_path.unlink()
                self.runner.run(
                    ("chroot", str(target), "update-grub"), timeout=300
                )
            raise StepSkipped("No UEFI Windows bootloader found")

        script = build_windows_grub_script(
            bootloaders,
            architecture=context.plan.platform.architecture,
        )
        _write_atomic(script_path, script, mode=0o755)
        context.values["other_disk_windows_script"] = script
        adjtime_path = target / WINDOWS_RTC_ADJTIME
        _write_atomic(adjtime_path, WINDOWS_RTC_ADJTIME_CONTENT, mode=0o644)
        for bootloader in bootloaders:
            context.log(
                "Adding Windows Boot Manager from EFI System "
                f"Partition {bootloader.partition_path}"
            )
        context.log(
            "Configuring hardware clock (RTC) in local time (/etc/adjtime) "
            "for Windows dual-boot compatibility"
        )
        self.runner.run(
            ("chroot", str(target), "update-grub"), timeout=300
        )

    def verify(self, context: InstallContext) -> None:
        target = _target(context)
        bootloaders = context.values.get("other_disk_windows_bootloaders")
        expected_script = context.values.get("other_disk_windows_script")
        if not isinstance(bootloaders, tuple) or not bootloaders:
            raise RuntimeError("Windows bootloader discovery did not execute")
        script_path = target / WINDOWS_GRUB_SCRIPT
        if (
            not script_path.is_file()
            or script_path.stat().st_mode & 0o777 != 0o755
            or script_path.read_text(encoding="utf-8") != expected_script
        ):
            raise RuntimeError("Windows GRUB source configuration is invalid")
        grub_cfg = target / "boot/grub/grub.cfg"
        if not grub_cfg.is_file():
            raise RuntimeError("GRUB configuration is missing")
        config = grub_cfg.read_text(encoding="utf-8", errors="replace")
        missing = tuple(
            item.filesystem_uuid
            for item in bootloaders
            if (
                f"# AnduinOS Windows entry: "
                f"{item.filesystem_uuid}"
            )
            not in config
        )
        if missing:
            raise RuntimeError(
                "Windows entries are missing from GRUB configuration: "
                + ", ".join(missing)
            )
        adjtime_path = target / WINDOWS_RTC_ADJTIME
        if (
            adjtime_path.is_symlink()
            or not adjtime_path.is_file()
            or adjtime_path.stat().st_mode & 0o777 != 0o644
            or adjtime_path.read_text(encoding="utf-8")
            != WINDOWS_RTC_ADJTIME_CONTENT
        ):
            raise RuntimeError(
                "Windows dual-boot RTC configuration (/etc/adjtime) is invalid"
            )

    def cleanup(self, context: InstallContext) -> None:
        return None


def _write_atomic(path: Path, content: str, *, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _target(context: InstallContext) -> Path:
    target = context.values.get("target")
    if not isinstance(target, Path):
        raise RuntimeError("Target filesystem is not mounted")
    if not context.values.get("chroot_environment_ready"):
        raise RuntimeError("Target chroot environment is not active")
    return target
