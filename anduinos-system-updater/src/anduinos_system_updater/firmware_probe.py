"""Read-only local Fwupd cache probe for `anduinos-system-updater` (zero GTK, zero network)."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any, Callable

# Stable fwupd D-Bus ABI device flags (identical across fwupd 1.9 and 2.x)
DEVICE_FLAG_UPDATABLE = 1 << 1
DEVICE_FLAG_SUPPORTED = 1 << 5

FWUPD_BUS_NAME = "org.freedesktop.fwupd"
FWUPD_OBJECT_PATH = "/"
FWUPD_INTERFACE = "org.freedesktop.fwupd"
FWUPD_DBUS_TIMEOUT_MS = 3000


@dataclass(frozen=True)
class FirmwareUpdateItem:
    """One locally cached pending firmware update reported by fwupd."""

    device_id: str
    device_name: str
    current_version: str
    candidate_version: str
    urgency: int = 0


@dataclass(frozen=True)
class FirmwareUpdateStatus:
    """Read-only snapshot of locally cached pending firmware updates."""

    updates: tuple[FirmwareUpdateItem, ...] = ()
    available: bool = True

    @property
    def update_count(self) -> int:
        return len(self.updates)

    def fingerprint(self) -> str:
        """Stable content hash of pending `(device_id, candidate_version)` pairs."""
        if not self.updates:
            return "empty"
        parts = [
            f"{item.device_id}={item.candidate_version}"
            for item in sorted(self.updates, key=lambda u: (u.device_id, u.candidate_version))
        ]
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def _load_fwupd_client() -> Any | None:
    """Return a fresh `Fwupd.Client` instance when `gir1.2-fwupd-2.0` is installed."""
    try:
        import gi

        gi.require_version("Fwupd", "2.0")
        from gi.repository import Fwupd

        return Fwupd.Client.new()
    except (ImportError, ValueError):
        return None


def _collect_from_fwupd_client(client: Any) -> FirmwareUpdateStatus:
    """Query local fwupd cache via `Fwupd.Client` (read-only, zero metadata refresh)."""
    try:
        raw_devices = client.get_devices(None) or []
    except Exception:
        return FirmwareUpdateStatus(updates=(), available=False)

    items: list[FirmwareUpdateItem] = []
    for dev in raw_devices:
        try:
            flags = int(dev.get_flags())
            if not (flags & (DEVICE_FLAG_UPDATABLE | DEVICE_FLAG_SUPPORTED)):
                continue
            dev_id = str(dev.get_id() or "").strip()
            if not dev_id:
                continue
            dev_name = str(dev.get_name() or "").strip() or dev_id
            cur_ver = str(dev.get_version() or "").strip()
        except Exception:
            continue

        try:
            releases = client.get_upgrades(dev_id, None) or []
        except Exception:
            # NOTHING_TO_DO / NOT_FOUND / NOT_SUPPORTED for one device must not hide others
            continue

        if not releases:
            continue
        rel = releases[0]
        try:
            cand_ver = str(rel.get_version() or "").strip()
            urgency = int(rel.get_urgency() or 0)
        except Exception:
            continue
        if not cand_ver or cand_ver == cur_ver:
            continue
        items.append(
            FirmwareUpdateItem(
                device_id=dev_id,
                device_name=dev_name,
                current_version=cur_ver,
                candidate_version=cand_ver,
                urgency=urgency,
            )
        )

    items.sort(key=lambda u: (u.device_name.lower(), u.device_id))
    return FirmwareUpdateStatus(updates=tuple(items), available=True)


def _collect_from_fwupd_dbus() -> FirmwareUpdateStatus:
    """Fallback read-only local query over system D-Bus `org.freedesktop.fwupd` (zero network)."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        dev_res = bus.call_sync(
            FWUPD_BUS_NAME,
            FWUPD_OBJECT_PATH,
            FWUPD_INTERFACE,
            "GetDevices",
            None,
            GLib.VariantType("(aa{sv})"),
            Gio.DBusCallFlags.NONE,
            FWUPD_DBUS_TIMEOUT_MS,
            None,
        )
        raw_devices = dev_res.unpack()[0]
    except Exception:
        return FirmwareUpdateStatus(updates=(), available=False)

    items: list[FirmwareUpdateItem] = []
    for dev in raw_devices:
        if not isinstance(dev, dict):
            continue
        flags = int(dev.get("Flags") or 0)
        if not (flags & (DEVICE_FLAG_UPDATABLE | DEVICE_FLAG_SUPPORTED)):
            continue
        dev_id = str(dev.get("DeviceId") or "").strip()
        if not dev_id:
            continue
        dev_name = str(dev.get("Name") or "").strip() or dev_id
        cur_ver = str(dev.get("Version") or "").strip()

        try:
            rel_res = bus.call_sync(
                FWUPD_BUS_NAME,
                FWUPD_OBJECT_PATH,
                FWUPD_INTERFACE,
                "GetUpgrades",
                GLib.Variant("(s)", (dev_id,)),
                GLib.VariantType("(aa{sv})"),
                Gio.DBusCallFlags.NONE,
                FWUPD_DBUS_TIMEOUT_MS,
                None,
            )
            releases = rel_res.unpack()[0]
        except Exception:
            continue

        if not releases:
            continue
        rel = releases[0]
        if not isinstance(rel, dict):
            continue
        cand_ver = str(rel.get("Version") or "").strip()
        urgency = int(rel.get("Urgency") or 0)
        if not cand_ver or cand_ver == cur_ver:
            continue
        items.append(
            FirmwareUpdateItem(
                device_id=dev_id,
                device_name=dev_name,
                current_version=cur_ver,
                candidate_version=cand_ver,
                urgency=urgency,
            )
        )

    items.sort(key=lambda u: (u.device_name.lower(), u.device_id))
    return FirmwareUpdateStatus(updates=tuple(items), available=True)


def collect_firmware_update_status(
    *,
    client: Any = None,
    dbus_collector: Callable[[], FirmwareUpdateStatus] | None = None,
) -> FirmwareUpdateStatus:
    """Inspect locally cached fwupd updates with zero network access and safe degradation."""
    if client is not None:
        return _collect_from_fwupd_client(client)

    fw_client = _load_fwupd_client()
    if fw_client is not None:
        return _collect_from_fwupd_client(fw_client)

    collector = _collect_from_fwupd_dbus if dbus_collector is None else dbus_collector
    try:
        return collector()
    except Exception:
        return FirmwareUpdateStatus(updates=(), available=False)
