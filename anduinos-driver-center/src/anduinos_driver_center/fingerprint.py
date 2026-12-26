"""Fingerprint reader detection and status inspection for AnduinOS Driver Center."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import quote_plus

from .core import PackageState, Runner, SubprocessRunner, package_state


FINGERPRINT_PACKAGES = (
    "fprintd",
    "libpam-fprintd",
    "libfprint-2-2",
    "libfprint-2-tod1",
)

LIBFPRINT_SUPPORTED_URL = "https://fprint.freedesktop.org/supported-devices.html"
LIBFPRINT_UNSUPPORTED_URL = (
    "https://gitlab.freedesktop.org/libfprint/wiki/-/wikis/Unsupported-Devices"
)

_FINGERPRINT_KEYWORDS = ("fingerprint", "biometric")
_USB_ID_PATTERN = re.compile(r"^[0-9a-f]{4}:[0-9a-f]{4}$")
_LSUSB_LINE_PATTERN = re.compile(
    r"^Bus\s+\d+\s+Device\s+\d+:\s+ID\s+([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\s*(.*)$"
)
_BUSCTL_OBJECT_PATH_PATTERN = re.compile(r'"(/net/reactivated/Fprint/Device/[^"]+)"')
_BUSCTL_STRING_PATTERN = re.compile(r'^s\s+"(.*)"$')


@dataclass(frozen=True)
class FingerprintDevice:
    name: str
    supported: bool
    usb_id: str | None = None
    manufacturer: str | None = None
    object_path: str | None = None


@dataclass(frozen=True)
class FingerprintState:
    supported_devices: tuple[FingerprintDevice, ...] = ()
    unverified_devices: tuple[FingerprintDevice, ...] = ()
    unsupported_devices: tuple[FingerprintDevice, ...] = ()
    packages: tuple[PackageState, ...] = ()
    service_state: str = "not-found"
    service_unit_present: bool = False

    @property
    def detected(self) -> bool:
        return bool(
            self.supported_devices or self.unverified_devices or self.unsupported_devices
        )

    @property
    def has_supported(self) -> bool:
        return bool(self.supported_devices)

    @property
    def has_unverified(self) -> bool:
        return bool(self.unverified_devices)

    @property
    def has_unsupported(self) -> bool:
        return bool(self.unsupported_devices)

    @property
    def packages_installed(self) -> bool:
        return bool(self.packages) and all(pkg.installed for pkg in self.packages)

    @property
    def missing_packages(self) -> tuple[PackageState, ...]:
        return tuple(pkg for pkg in self.packages if not pkg.installed)

    @property
    def service_healthy(self) -> bool:
        return self.service_unit_present and self.service_state != "failed"

    @property
    def needs_attention(self) -> bool:
        return (self.has_supported or self.has_unverified) and (
            not self.packages_installed or not self.service_healthy
        )

    @property
    def ready(self) -> bool:
        return self.has_supported and self.packages_installed and self.service_healthy


def normalize_usb_id(usb_id: str | None) -> str | None:
    if not usb_id:
        return None
    cleaned = usb_id.strip().lower()
    return cleaned if _USB_ID_PATTERN.fullmatch(cleaned) else None


def linux_hardware_url(usb_id: str) -> str | None:
    normalized = normalize_usb_id(usb_id)
    if not normalized:
        return None
    return f"https://linux-hardware.org/?id=usb:{normalized.replace(':', '-')}"


def google_driver_search_url(device: FingerprintDevice) -> str:
    parts: list[str] = []
    if device.usb_id:
        parts.append(device.usb_id)
    if device.name:
        parts.append(device.name)
    parts.append("linux ubuntu fingerprint driver")
    query = " ".join(parts)
    return f"https://www.google.com/search?q={quote_plus(query)}"


def _is_fingerprint_text(text: str) -> bool:
    lowered = text.lower()
    return any(keyword in lowered for keyword in _FINGERPRINT_KEYWORDS)


def _read_sysfs_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _parse_lsusb_descriptions(runner: Runner) -> dict[str, str]:
    result = runner.run(["lsusb"])
    if result.returncode != 0:
        return {}
    descriptions: dict[str, str] = {}
    for line in result.stdout.splitlines():
        match = _LSUSB_LINE_PATTERN.match(line.strip())
        if not match:
            continue
        usb_id = match.group(1).lower()
        desc = match.group(2).strip()
        if desc and usb_id not in descriptions:
            descriptions[usb_id] = desc
    return descriptions


def discover_usb_fingerprint_devices(
    runner: Runner | None = None,
    sysfs_root: Path = Path("/sys/bus/usb/devices"),
) -> tuple[FingerprintDevice, ...]:
    active_runner = runner or SubprocessRunner()
    lsusb_map = _parse_lsusb_descriptions(active_runner)
    discovered: list[FingerprintDevice] = []
    seen_ids: set[str] = set()

    if sysfs_root.is_dir():
        try:
            entries = sorted(sysfs_root.iterdir(), key=lambda item: item.name)
        except OSError:
            entries = []
        for entry in entries:
            vendor = _read_sysfs_text(entry / "idVendor").lower()
            product_id = _read_sysfs_text(entry / "idProduct").lower()
            usb_id = normalize_usb_id(f"{vendor}:{product_id}" if vendor and product_id else None)
            if not usb_id or usb_id in seen_ids:
                continue
            product = _read_sysfs_text(entry / "product")
            manufacturer = _read_sysfs_text(entry / "manufacturer")
            lsusb_desc = lsusb_map.get(usb_id, "")
            combined = " ".join(part for part in (manufacturer, product, lsusb_desc) if part)
            if not _is_fingerprint_text(combined):
                continue
            name = product or lsusb_desc or f"Fingerprint Reader ({usb_id})"
            discovered.append(
                FingerprintDevice(
                    name=name,
                    supported=False,
                    usb_id=usb_id,
                    manufacturer=manufacturer or None,
                )
            )
            seen_ids.add(usb_id)

    for usb_id, desc in sorted(lsusb_map.items()):
        if usb_id in seen_ids or not _is_fingerprint_text(desc):
            continue
        discovered.append(
            FingerprintDevice(
                name=desc,
                supported=False,
                usb_id=usb_id,
            )
        )
        seen_ids.add(usb_id)

    return tuple(discovered)


def query_fprintd_devices(runner: Runner | None = None) -> tuple[FingerprintDevice, ...]:
    active_runner = runner or SubprocessRunner()
    result = active_runner.run(
        [
            "busctl",
            "call",
            "net.reactivated.Fprint",
            "/net/reactivated/Fprint/Manager",
            "net.reactivated.Fprint.Manager",
            "GetDevices",
        ]
    )
    if result.returncode != 0:
        return ()
    paths = _BUSCTL_OBJECT_PATH_PATTERN.findall(result.stdout)
    devices: list[FingerprintDevice] = []
    for path in paths:
        prop = active_runner.run(
            [
                "busctl",
                "get-property",
                "net.reactivated.Fprint",
                path,
                "net.reactivated.Fprint.Device",
                "name",
            ]
        )
        name = ""
        if prop.returncode == 0:
            match = _BUSCTL_STRING_PATTERN.match(prop.stdout.strip())
            if match:
                name = match.group(1).replace('\\"', '"').strip()
        devices.append(
            FingerprintDevice(
                name=name or "Fingerprint Reader",
                supported=True,
                object_path=path,
            )
        )
    return tuple(devices)


def _service_status(runner: Runner) -> tuple[bool, str]:
    result = runner.run(
        [
            "systemctl",
            "show",
            "-p",
            "LoadState",
            "-p",
            "ActiveState",
            "--value",
            "fprintd.service",
        ]
    )
    if result.returncode != 0:
        return False, "not-found"
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return False, "not-found"
    load_state, active_state = lines[0], lines[1]
    unit_present = load_state == "loaded"
    return unit_present, active_state if unit_present else "not-found"


def _match_usb_to_fprintd(
    fprintd_devices: tuple[FingerprintDevice, ...],
    usb_devices: tuple[FingerprintDevice, ...],
) -> tuple[tuple[FingerprintDevice, ...], tuple[FingerprintDevice, ...]]:
    if not fprintd_devices:
        return (), usb_devices
    if not usb_devices:
        return fprintd_devices, ()

    remaining_usb = list(usb_devices)
    enriched_supported: list[FingerprintDevice] = []

    if len(fprintd_devices) == 1 and len(remaining_usb) == 1:
        fdev = fprintd_devices[0]
        udev = remaining_usb.pop(0)
        enriched_supported.append(
            FingerprintDevice(
                name=fdev.name or udev.name,
                supported=True,
                usb_id=udev.usb_id,
                manufacturer=udev.manufacturer,
                object_path=fdev.object_path,
            )
        )
        return tuple(enriched_supported), ()

    for fdev in fprintd_devices:
        f_tokens = {
            token
            for token in re.findall(r"[a-z0-9]{3,}", fdev.name.lower())
            if token not in {"fingerprint", "sensor", "device", "reader", "usb"}
        }
        matched_index: int | None = None
        for idx, udev in enumerate(remaining_usb):
            u_text = " ".join(
                part for part in (udev.name, udev.manufacturer or "", udev.usb_id or "") if part
            ).lower()
            if f_tokens and any(token in u_text for token in f_tokens):
                matched_index = idx
                break
        if matched_index is not None:
            udev = remaining_usb.pop(matched_index)
            enriched_supported.append(
                FingerprintDevice(
                    name=fdev.name or udev.name,
                    supported=True,
                    usb_id=udev.usb_id,
                    manufacturer=udev.manufacturer,
                    object_path=fdev.object_path,
                )
            )
        else:
            enriched_supported.append(fdev)

    return tuple(enriched_supported), tuple(remaining_usb)


def fingerprint_state(
    runner: Runner | None = None,
    sysfs_root: Path = Path("/sys/bus/usb/devices"),
) -> FingerprintState:
    active_runner = runner or SubprocessRunner()
    packages = tuple(package_state(pkg, active_runner) for pkg in FINGERPRINT_PACKAGES)
    unit_present, active_state = _service_status(active_runner)
    packages_installed = bool(packages) and all(pkg.installed for pkg in packages)
    service_healthy = unit_present and active_state != "failed"
    usb_devices = discover_usb_fingerprint_devices(active_runner, sysfs_root=sysfs_root)
    fprintd_devices = (
        query_fprintd_devices(active_runner)
        if unit_present and active_state != "failed"
        else ()
    )
    supported, remaining_usb = _match_usb_to_fprintd(fprintd_devices, usb_devices)
    if packages_installed and service_healthy:
        unverified: tuple[FingerprintDevice, ...] = ()
        unsupported = remaining_usb
    else:
        unverified = remaining_usb
        unsupported = ()
    return FingerprintState(
        supported_devices=supported,
        unverified_devices=unverified,
        unsupported_devices=unsupported,
        packages=packages,
        service_state=active_state,
        service_unit_present=unit_present,
    )
