"""Read-only shared-ESP and EFI-variable preflight inspection."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .command import CommandRunner
from .storage_inventory import PartitionInventory
from .model import EspReplacement


MIB = 1024 * 1024
GUIDED_ESP_MINIMUM_FREE_BYTES = 64 * MIB
EFI_BOOT_ENTRY_RE = re.compile(
    r"^Boot(?P<number>[0-9A-Fa-f]{4})\*?\s+(?P<label>.*?)\s+"
    r"HD\(\d+,GPT,(?P<partuuid>[^,]+),[^)]*\)/"
    r"(?:File\()?(?P<loader>\\[^)\s]+)\)?"
)
EFI_BOOT_ORDER_RE = re.compile(
    r"^BootOrder:\s*(?P<order>[0-9A-Fa-f]{4}(?:,[0-9A-Fa-f]{4})*)\s*$"
)
LEGACY_UEFI_MAX_VERSION = (2, 31)
LEGACY_BIOS_YEAR_CUTOFF = 2015
EFI_SPEC_VERSION_RE = re.compile(r"\bEFI\s+v(?P<major>\d+)\.(?P<minor>\d+)\b")
BIOS_DATE_RE = re.compile(r"^\d{2}/\d{2}/(?P<year>\d{4})$")


@dataclass(frozen=True)
class EspReuseInspection:
    partuuid: str
    filesystem_uuid: str
    healthy: bool
    free_bytes: int
    reason: str = ""
    preserved_entries: tuple["EspTreeEntry", ...] = ()
    vendor_entries: tuple["EspTreeEntry", ...] = ()


@dataclass(frozen=True)
class EspTreeEntry:
    relative_path: str
    kind: str
    size_bytes: int
    sha256: str = ""


@dataclass(frozen=True)
class NvramInspection:
    available: bool
    reason: str = ""


def esp_vendor_digest(entries: tuple[EspTreeEntry, ...]) -> str:
    """Bind consent to every old file, name and directory (including empties)."""
    payload = [(e.relative_path, e.kind, e.size_bytes, e.sha256)
               for e in sorted(entries, key=lambda e: e.relative_path)]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=True,
                                    separators=(",", ":")).encode()).hexdigest()


def validate_esp_replacement(inspection, authorization):
    """A directory's existence is never implicit permission to overwrite it."""
    if authorization is None:
        if inspection.vendor_entries:
            raise RuntimeError(
                "The selected EFI System Partition already contains an "
                "EFI/AnduinOS directory. Select another EFI System Partition, "
                "create a new one in unallocated space, or explicitly confirm "
                "replacement of the existing AnduinOS boot files."
            )
        return
    if (not isinstance(authorization, EspReplacement)
            or authorization.partuuid.lower() != inspection.partuuid.lower()
            or authorization.filesystem_uuid.upper() != inspection.filesystem_uuid.upper()
            or not inspection.vendor_entries
            or authorization.vendor_digest != esp_vendor_digest(inspection.vendor_entries)):
        raise RuntimeError("AnduinOS EFI files or ESP identity changed; review replacement again")


def inspect_esp_for_reuse(
    partition: PartitionInventory,
    runner: CommandRunner,
    *,
    scratch_root: Path = Path("/run/anduinos-installer"),
    statvfs: Callable[[str], os.statvfs_result] = os.statvfs,
) -> EspReuseInspection:
    """Check FAT consistency and capacity without modifying the ESP."""

    if not partition.is_efi_filesystem_candidate:
        raise ValueError("Selected partition is not a FAT EFI System Partition")
    if partition.mountpoints:
        raise ValueError("Selected EFI System Partition is already mounted")
    if not partition.identity.partuuid or not partition.filesystem_uuid:
        raise ValueError("Selected EFI System Partition has no stable identity")

    runner.require_commands(("fsck.fat", "mount", "umount"))
    check = runner.run(
        ("fsck.fat", "-n", partition.identity.path),
        check=False,
        timeout=120,
        log_output=False,
    )
    if check.returncode != 0:
        reason = check.stderr.strip() or check.stdout.strip()
        return EspReuseInspection(
            partuuid=partition.identity.partuuid,
            filesystem_uuid=partition.filesystem_uuid,
            healthy=False,
            free_bytes=0,
            reason=reason or "FAT consistency check failed",
        )

    scratch_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="esp-check-",
        dir=scratch_root,
    ) as directory:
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
        try:
            status = statvfs(directory)
            free_bytes = status.f_bavail * status.f_frsize
            preserved_entries = capture_preserved_esp_tree(Path(directory))
            vendor_entries = capture_esp_vendor_tree(Path(directory))
        finally:
            runner.run(("umount", directory), timeout=30)

    return EspReuseInspection(
        partuuid=partition.identity.partuuid,
        filesystem_uuid=partition.filesystem_uuid,
        healthy=True,
        free_bytes=free_bytes,
        preserved_entries=preserved_entries,
        vendor_entries=vendor_entries,
    )


def capture_preserved_esp_tree(root: Path) -> tuple[EspTreeEntry, ...]:
    """Hash everything except the installer-owned EFI/AnduinOS subtree."""

    if not root.is_dir():
        raise RuntimeError(f"EFI System Partition is not mounted: {root}")
    entries: list[EspTreeEntry] = []
    for directory, directories, files in os.walk(root, followlinks=False):
        parent = Path(directory)
        directories[:] = sorted(
            name
            for name in directories
            if not _is_vendor_path((parent / name).relative_to(root))
        )
        for name in directories:
            path = parent / name
            if path.is_symlink():
                raise RuntimeError(f"Unexpected symlink on ESP: {path}")
            entries.append(
                EspTreeEntry(
                    relative_path=path.relative_to(root).as_posix(),
                    kind="directory",
                    size_bytes=0,
                )
            )
        for name in sorted(files):
            path = parent / name
            relative = path.relative_to(root)
            if _is_vendor_path(relative):
                continue
            if path.is_symlink() or not path.is_file():
                raise RuntimeError(f"Unexpected non-file on ESP: {path}")
            size_bytes, digest = _hash_file(path)
            entries.append(
                EspTreeEntry(
                    relative_path=relative.as_posix(),
                    kind="file",
                    size_bytes=size_bytes,
                    sha256=digest,
                )
            )
    return tuple(sorted(entries, key=lambda item: item.relative_path))


def verify_preserved_esp_tree(
    expected: tuple[EspTreeEntry, ...],
    mounted_esp: Path,
) -> None:
    actual = capture_preserved_esp_tree(mounted_esp)
    if actual == expected:
        return
    # An empty FAT ESP may have no EFI directory. Installing the first
    # vendor loader necessarily creates that parent as well as EFI/AnduinOS.
    extra = set(actual).difference(expected)
    if len(extra) == 1 and set(expected).issubset(actual):
        entry = extra.pop()
        if (entry.kind == "directory" and entry.relative_path.casefold() == "efi"
                and capture_esp_vendor_tree(mounted_esp)):
            return
    raise RuntimeError("Shared EFI System Partition changed outside EFI/AnduinOS")


def capture_esp_vendor_tree(root: Path) -> tuple[EspTreeEntry, ...]:
    """Capture the occupied AnduinOS namespace, including an empty directory.

    Match FAT names case-insensitively even on case-sensitive test mounts.
    Missing entries are allowed; unreadable or ambiguous entries are not.
    """

    vendor = root
    for component in ("EFI", "AnduinOS"):
        matches = [
            path for path in vendor.iterdir()
            if path.name.casefold() == component.casefold()
        ]
        if not matches:
            return ()
        if len(matches) != 1:
            raise RuntimeError(f"Ambiguous EFI directory: {vendor / component}")
        vendor = matches[0]
        if vendor.is_symlink() or not vendor.is_dir():
            raise RuntimeError(f"Invalid EFI directory: {vendor}")

    entries = [EspTreeEntry(
        relative_path=vendor.relative_to(root).as_posix(),
        kind="directory",
        size_bytes=0,
    )]

    def scan_failed(error):
        raise error

    for directory, directories, files in os.walk(
        vendor, followlinks=False, onerror=scan_failed
    ):
        parent = Path(directory)
        directories[:] = sorted(directories)
        for name in directories:
            path = parent / name
            if path.is_symlink():
                raise RuntimeError(f"Unexpected symlink on ESP: {path}")
            entries.append(
                EspTreeEntry(
                    relative_path=path.relative_to(root).as_posix(),
                    kind="directory",
                    size_bytes=0,
                )
            )
        for name in sorted(files):
            path = parent / name
            if path.is_symlink() or not path.is_file():
                raise RuntimeError(f"Unexpected non-file on ESP: {path}")
            size_bytes, digest = _hash_file(path)
            entries.append(
                EspTreeEntry(
                    relative_path=path.relative_to(root).as_posix(),
                    kind="file",
                    size_bytes=size_bytes,
                    sha256=digest,
                )
            )
    return tuple(sorted(entries, key=lambda item: item.relative_path))


def _is_vendor_path(relative: Path) -> bool:
    parts = tuple(item.casefold() for item in relative.parts)
    return len(parts) >= 2 and parts[:2] == ("efi", "anduinos")


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size_bytes = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            size_bytes += len(chunk)
            digest.update(chunk)
    return size_bytes, digest.hexdigest()


def inspect_nvram(runner: CommandRunner) -> NvramInspection:
    """Confirm that UEFI boot variables are readable before storage writes."""

    runner.require_commands(("efibootmgr",))
    result = runner.run(
        ("efibootmgr", "--verbose"),
        check=False,
        timeout=30,
        log_output=False,
    )
    if result.returncode == 0:
        return NvramInspection(available=True)
    reason = result.stderr.strip() or result.stdout.strip()
    return NvramInspection(
        available=False,
        reason=reason or "UEFI boot variables are unavailable",
    )


def verify_nvram_entry(
    output: str,
    *,
    label: str,
    partuuid: str,
    loader: str,
    require_first: bool = False,
) -> str:
    """Require an exact GPT partition and loader in efibootmgr output."""

    expected_uuid = partuuid.strip("{}").lower()
    expected_loader = loader.replace("/", "\\").lower()
    matching_number = ""
    for line in output.splitlines():
        match = EFI_BOOT_ENTRY_RE.match(line.strip())
        if match is None or match.group("label") != label:
            continue
        actual_uuid = match.group("partuuid").strip("{}").lower()
        actual_loader = match.group("loader").replace("/", "\\").lower()
        if actual_uuid == expected_uuid and actual_loader == expected_loader:
            matching_number = match.group("number").upper()
            break
    if not matching_number:
        raise RuntimeError(
            "The AnduinOS UEFI boot entry was not created for the selected ESP"
        )
    if require_first:
        order = nvram_boot_order(output)
        if not order or order[0] != matching_number:
            raise RuntimeError(
                "The AnduinOS UEFI boot entry is not first in BootOrder"
            )
    return matching_number


def nvram_boot_order(output: str) -> tuple[str, ...]:
    """Parse the firmware boot order reported by efibootmgr."""

    for line in output.splitlines():
        match = EFI_BOOT_ORDER_RE.match(line.strip())
        if match:
            return tuple(
                item.upper() for item in match.group("order").split(",")
            )
    raise RuntimeError(
        "UEFI BootOrder was not reported by efibootmgr"
    )


def stale_vendor_nvram_entries(
    output: str,
    existing_partuuids: set[str] | frozenset[str],
    *,
    label: str = "AnduinOS",
) -> tuple[str, ...]:
    """Return Boot#### numbers for vendor entries pointing at missing GPT PARTUUIDs.

    Safety rule: require a non-empty set of live PARTUUIDs from the host before
    marking anything stale, and never touch entries with another label.
    """
    live = {item.strip("{}").lower() for item in existing_partuuids if item.strip()}
    if not live:
        return ()
    stale: list[str] = []
    for line in output.splitlines():
        match = EFI_BOOT_ENTRY_RE.match(line.strip())
        if match is None or match.group("label") != label:
            continue
        actual_uuid = match.group("partuuid").strip("{}").lower()
        if actual_uuid and actual_uuid not in live:
            stale.append(match.group("number").upper())
    return tuple(stale)


def parse_efi_spec_version(kernel_log: str) -> tuple[int, int] | None:
    """Parse the UEFI specification revision (e.g., EFI v2.31 -> (2, 31))."""
    match = EFI_SPEC_VERSION_RE.search(kernel_log)
    if match is None:
        return None
    major = int(match.group("major"))
    minor_text = match.group("minor")
    minor = int(minor_text) * 10 if len(minor_text) == 1 else int(minor_text)
    return (major, minor)


def parse_bios_year(bios_date: str) -> int | None:
    """Parse standard SMBIOS MM/DD/YYYY BIOS date strings."""
    match = BIOS_DATE_RE.fullmatch(bios_date.strip())
    return int(match.group("year")) if match else None


def should_default_text_unlock(
    efi_version: tuple[int, int] | None,
    bios_year: int | None,
) -> bool:
    """Return whether firmware predates modern EDK II GOP-only UEFI (<= 2.31 or < 2015)."""
    if efi_version is not None and efi_version <= LEGACY_UEFI_MAX_VERSION:
        return True
    if bios_year is not None and bios_year < LEGACY_BIOS_YEAR_CUTOFF:
        return True
    return False


def detect_legacy_uefi_graphics(
    runner: CommandRunner | None = None,
    *,
    dmi_bios_date: Path = Path("/sys/class/dmi/id/bios_date"),
) -> tuple[bool, str]:
    """Best-effort probe for legacy UEFI firmware prone to blank GRUB 2.14 gfxterm."""
    efi_version: tuple[int, int] | None = None
    if runner is not None:
        try:
            dmesg = runner.run(("dmesg",), check=False, timeout=10, log_output=False)
            if dmesg.returncode == 0 and dmesg.stdout:
                efi_version = parse_efi_spec_version(dmesg.stdout)
        except (OSError, RuntimeError):
            efi_version = None
    bios_year: int | None = None
    try:
        bios_year = parse_bios_year(dmi_bios_date.read_text(encoding="utf-8", errors="ignore"))
    except OSError:
        bios_year = None
    if efi_version is not None and efi_version <= LEGACY_UEFI_MAX_VERSION:
        return True, f"EFI v{efi_version[0]}.{efi_version[1]:02d}"
    if bios_year is not None and bios_year < LEGACY_BIOS_YEAR_CUTOFF:
        return True, f"BIOS date {bios_year}"
    return False, ""
