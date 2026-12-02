"""Hardware identity probing that remains stable across OS reinstalls.

Raw serials and UUIDs are hashed immediately inside the privileged probe and
are never returned to unprivileged callers or transmitted to the server.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess

from .protocol import HARDWARE_PROBE_HELPER

_DMI_DIR = Path("/sys/devices/virtual/dmi/id")
_DT_DIR = Path("/proc/device-tree")
_MACHINE_ID_PATH = Path("/etc/machine-id")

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
    "to be filled by o.e.m.",
    "to be filled by oem",
    "not specified",
    "not available",
    "00000000-0000-0000-0000-000000000000",
    "ffffffff-ffff-ffff-ffff-ffffffffffff",
    "01234567-89ab-cdef-0123-456789abcdef",
})


@dataclass(frozen=True)
class HardwareIdentity:
    """Hashed hardware identity plus friendly motherboard display name."""

    motherboard_model: str
    board_model_hash: str
    hw_fingerprint_hash: str
    hostname: str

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
    if text.lower() in _PLACEHOLDER_VALUES:
        return ""
    return text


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


def _sha256_hex(domain: str, material: str) -> str:
    return hashlib.sha256(f"{domain}:{material}".encode("utf-8")).hexdigest()


def collect_hardware_identity_privileged(
    *,
    dmi_dir: Path = _DMI_DIR,
    dt_dir: Path = _DT_DIR,
    machine_id_path: Path = _MACHINE_ID_PATH,
    hostname: str | None = None,
) -> HardwareIdentity:
    """Collect stable hardware identity hashes directly from sysfs/device-tree.

    Intended to run as root inside ``/usr/libexec/anduinos-license/hardware-probe``
    so ``product_uuid`` and ``board_serial`` (mode ``0400``) are readable and
    reinstalling AnduinOS on the same machine produces the exact same
    ``hw_fingerprint_hash``.
    """
    motherboard_model = _compose_motherboard_model(dmi_dir, dt_dir)
    board_model_hash = _sha256_hex(
        "AnduinOS-BoardModel-v1",
        motherboard_model.lower(),
    )

    hw_parts: list[str] = []
    for name in ("product_uuid", "board_serial", "chassis_serial", "product_serial"):
        value = _read_clean_text(dmi_dir / name)
        if value:
            hw_parts.append(f"dmi:{name}={value.lower()}")

    dt_serial = _read_clean_text(dt_dir / "serial-number")
    if dt_serial:
        hw_parts.append(f"dt:serial={dt_serial.lower()}")

    if not hw_parts:
        machine_id = _read_clean_text(machine_id_path)
        if machine_id:
            hw_parts.append(f"machine-id={machine_id.lower()}")
        hw_parts.append(f"board={motherboard_model.lower()}")

    hw_fingerprint_hash = _sha256_hex(
        "AnduinOS-HWFP-v1",
        "|".join(hw_parts),
    )

    resolved_host = (hostname if hostname is not None else socket.gethostname()).strip()
    if not resolved_host:
        resolved_host = "anduinos"

    return HardwareIdentity(
        motherboard_model=motherboard_model,
        board_model_hash=board_model_hash,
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
