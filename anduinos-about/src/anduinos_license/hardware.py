"""Hardware identity probing that remains stable across OS reinstalls.

Dual-layer design matching ``architecture-blueprint-v1.md``:
- Layer 1 (unprivileged, mode ``0444``): ``collect_board_model_identity`` reads
  non-unique motherboard/product model fields without Polkit or root.
- Layer 2 (privileged root only): ``collect_hardware_identity_privileged``
  computes the exact domain-separated SHA-256 ``hw_fingerprint_hash`` using a strict stability
  fallback chain that NEVER uses ``/etc/machine-id`` or root partition UUIDs.

Raw serials, UUIDs, and MACs are hashed immediately and never transmitted.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess

from .protocol import HARDWARE_PROBE_HELPER

_DMI_DIR = Path("/sys/devices/virtual/dmi/id")
_DT_DIR = Path("/proc/device-tree")
_NET_DIR = Path("/sys/class/net")

_PLACEHOLDER_VALUES = frozenset({
    "",
    "none",
    "n/a",
    "na",
    "unknown",
    "default string",
    "system product name",
    "system manufacturer",
    "system serial number",
    "base board serial number",
    "chassis serial number",
    "to be filled by o.e.m.",
    "to be filled by oem",
    "not specified",
    "not available",
    "empty",
    "123456789",
    "0123456789",
    "00000000-0000-0000-0000-000000000000",
    "ffffffff-ffff-ffff-ffff-ffffffffffff",
    "01234567-89ab-cdef-0123-456789abcdef",
})

_ALL_ZERO_OR_F_RE = re.compile(r"^[0f\-:\s]+$")
_MAC_RE = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$")


@dataclass(frozen=True)
class BoardModelIdentity:
    """World-readable non-unique board/product model identity (Layer 1)."""

    motherboard_model: str
    board_model_hash: str


@dataclass(frozen=True)
class HardwareIdentity:
    """Hashed hardware identity plus friendly motherboard display name."""

    motherboard_model: str
    board_model_hash: str
    hw_fingerprint_hash: str
    hostname: str

    @property
    def short_device_id(self) -> str:
        """Return the 8-character short Device ID matching licenses.anduinos.com."""
        return self.hw_fingerprint_hash[:8].upper()

    def to_dict(self) -> dict[str, str]:
        return {
            "motherboard_model": self.motherboard_model,
            "board_model_hash": self.board_model_hash,
            "hw_fingerprint_hash": self.hw_fingerprint_hash,
            "hostname": self.hostname,
        }


def _read_clean_text(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    text = raw.replace(b"\x00", b"").decode("utf-8", errors="ignore").strip()
    text = " ".join(text.split())
    lower = text.lower()
    if lower in _PLACEHOLDER_VALUES:
        return ""
    if _ALL_ZERO_OR_F_RE.fullmatch(lower):
        return ""
    return text


def _sha256_hex(domain: str, material: str) -> str:
    return hashlib.sha256(f"{domain}:{material}".encode("utf-8")).hexdigest()


def _compose_motherboard_model(dmi_dir: Path, dt_dir: Path) -> str:
    board_vendor = _read_clean_text(dmi_dir / "board_vendor")
    board_name = _read_clean_text(dmi_dir / "board_name")
    sys_vendor = _read_clean_text(dmi_dir / "sys_vendor")
    product_name = _read_clean_text(dmi_dir / "product_name")

    if board_vendor and board_name:
        if board_name.lower().startswith(board_vendor.lower()):
            model = board_name
        else:
            model = f"{board_vendor} {board_name}"
    elif board_name:
        model = board_name
    elif sys_vendor and product_name:
        if product_name.lower().startswith(sys_vendor.lower()):
            model = product_name
        else:
            model = f"{sys_vendor} {product_name}"
    elif product_name:
        model = product_name
    else:
        dt_model = _read_clean_text(dt_dir / "model")
        model = dt_model or "Unknown"

    return model[:256]


def collect_board_model_identity(
    *,
    dmi_dir: Path = _DMI_DIR,
    dt_dir: Path = _DT_DIR,
) -> BoardModelIdentity:
    """Collect world-readable (0444) motherboard/product model hash without root.

    Used by unprivileged UIs (``aosver`` and Driver Center browse) for Layer 1
    offline license verification without triggering Polkit or reading serials.
    """
    board_vendor = _read_clean_text(dmi_dir / "board_vendor")
    board_name = _read_clean_text(dmi_dir / "board_name")
    sys_vendor = _read_clean_text(dmi_dir / "sys_vendor")
    product_name = _read_clean_text(dmi_dir / "product_name")
    dt_model = _read_clean_text(dt_dir / "model")

    motherboard_model = _compose_motherboard_model(dmi_dir, dt_dir)
    parts = [
        f"bv={board_vendor.lower()}",
        f"bn={board_name.lower()}",
        f"sv={sys_vendor.lower()}",
        f"pn={product_name.lower()}",
    ]
    if not any((board_vendor, board_name, sys_vendor, product_name)) and dt_model:
        parts.append(f"dt={dt_model.lower()}")
    board_model_hash = _sha256_hex("AnduinOS-BoardModel-v1", "|".join(parts))
    return BoardModelIdentity(
        motherboard_model=motherboard_model,
        board_model_hash=board_model_hash,
    )


def _collect_onboard_pci_nic_macs(net_dir: Path) -> list[str]:
    """Return sorted permanent MAC addresses of onboard PCI physical NICs.

    Excludes loopback, virtual interfaces (no ``device`` symlink), USB devices,
    and locally administered / random MACs.
    """
    if not net_dir.is_dir():
        return []
    macs: set[str] = set()
    try:
        entries = sorted(net_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for iface in entries:
        if iface.name == "lo":
            continue
        device_link = iface / "device"
        if not device_link.exists():
            continue
        try:
            resolved = str(device_link.resolve()).lower()
        except OSError:
            continue
        # Only onboard PCI physical NICs; exclude USB and virtual devices.
        if "/pci" not in resolved or "/usb" in resolved or "/virtual/" in resolved:
            continue
        # Exclude non-permanent (randomly generated / software-assigned) MACs
        # when addr_assign_type is exposed by the kernel (0 == permanent).
        assign_type_path = iface / "addr_assign_type"
        if assign_type_path.is_file():
            try:
                if assign_type_path.read_text(encoding="utf-8").strip() != "0":
                    continue
            except OSError:
                pass
        addr_path = iface / "address"
        try:
            mac = addr_path.read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        if not _MAC_RE.fullmatch(mac):
            continue
        if mac in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
            continue
        # Skip locally-administered MACs (bit 1 of first octet set).
        first_octet = int(mac[:2], 16)
        if first_octet & 0x02:
            continue
        macs.add(mac)
    return sorted(macs)


def collect_hardware_identity_privileged(
    *,
    dmi_dir: Path = _DMI_DIR,
    dt_dir: Path = _DT_DIR,
    net_dir: Path = _NET_DIR,
    hostname: str | None = None,
) -> HardwareIdentity:
    """Collect stable hardware identity hashes directly from sysfs/device-tree.

    Intended to run as root (installer executor, ``hardware-probe``,
    ``license-helper``, or ``driver-helper``) so ``board_serial`` and
    ``product_uuid`` (mode ``0400``) are readable.

    Strict fallback chain (NEVER uses ``/etc/machine-id`` or root UUID):
    1. Valid ``board_serial`` paired with ``board_vendor`` + ``board_name``
       (omitting ``product_uuid`` so BIOS updates do not invalidate activation).
    2. First valid value from ``product_serial`` -> ``product_uuid`` ->
       ``chassis_serial`` (stable across reinstalls in VMs and OEM boards).
    3. ``/proc/device-tree/serial-number`` -> sorted onboard PCI physical NIC
       permanent MAC addresses (ARM64 / non-DMI boards).
    4. Board model hash fallback for synthetic containers without DMI/DT/NIC.
    """
    board = collect_board_model_identity(dmi_dir=dmi_dir, dt_dir=dt_dir)
    board_vendor = _read_clean_text(dmi_dir / "board_vendor")
    board_name = _read_clean_text(dmi_dir / "board_name")

    hw_material = ""
    board_serial = _read_clean_text(dmi_dir / "board_serial")
    if board_serial:
        # Priority 1: physical motherboard serial + board vendor/name.
        hw_material = (
            f"p1:board_serial={board_serial.lower()}"
            f"|bv={board_vendor.lower()}|bn={board_name.lower()}"
        )
    else:
        # Priority 2: VMs and boards without a usable board_serial.
        for field_name in ("product_serial", "product_uuid", "chassis_serial"):
            value = _read_clean_text(dmi_dir / field_name)
            if value:
                hw_material = f"p2:{field_name}={value.lower()}"
                break

    if not hw_material:
        # Priority 3: ARM64 device-tree serial or onboard PCI physical NIC MACs.
        dt_serial = _read_clean_text(dt_dir / "serial-number")
        if dt_serial:
            hw_material = f"p3:dt_serial={dt_serial.lower()}"
        else:
            macs = _collect_onboard_pci_nic_macs(net_dir)
            if macs:
                hw_material = "p3:pci_macs=" + ",".join(macs)

    if not hw_material:
        # Absolute fallback (never /etc/machine-id, never root partition UUID).
        hw_material = f"p4:board_model={board.board_model_hash}"

    hw_fingerprint_hash = _sha256_hex("AnduinOS-HWFP-v1", hw_material)

    resolved_host = (hostname if hostname is not None else socket.gethostname()).strip()
    if not resolved_host:
        resolved_host = "anduinos"

    return HardwareIdentity(
        motherboard_model=board.motherboard_model,
        board_model_hash=board.board_model_hash,
        hw_fingerprint_hash=hw_fingerprint_hash,
        hostname=resolved_host[:256],
    )


def probe_hardware_identity(
    *,
    helper_path: str = HARDWARE_PROBE_HELPER,
    hostname_override: str | None = None,
) -> HardwareIdentity:
    """Obtain hashed hardware identity, using the read-only Polkit helper if unprivileged."""
    if os.geteuid() == 0:
        return collect_hardware_identity_privileged(hostname=hostname_override)

    if Path(helper_path).is_file():
        try:
            result = subprocess.run(
                ["pkexec", helper_path],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                data = json.loads(result.stdout)
                if (
                    isinstance(data, dict)
                    and isinstance(data.get("motherboard_model"), str)
                    and isinstance(data.get("board_model_hash"), str)
                    and isinstance(data.get("hw_fingerprint_hash"), str)
                    and len(data["board_model_hash"]) == 64
                    and len(data["hw_fingerprint_hash"]) == 64
                ):
                    resolved_host = (
                        hostname_override.strip()
                        if hostname_override and hostname_override.strip()
                        else str(data.get("hostname") or socket.gethostname()).strip()
                        or "anduinos"
                    )
                    return HardwareIdentity(
                        motherboard_model=data["motherboard_model"][:256],
                        board_model_hash=data["board_model_hash"],
                        hw_fingerprint_hash=data["hw_fingerprint_hash"],
                        hostname=resolved_host[:256],
                    )
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    return collect_hardware_identity_privileged(hostname=hostname_override)
