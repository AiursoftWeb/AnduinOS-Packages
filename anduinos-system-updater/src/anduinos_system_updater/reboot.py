"""Headless systemd-logind (`org.freedesktop.login1`) reboot status & request helpers."""

from __future__ import annotations

import pathlib
from typing import Any, Callable

from .environment import REBOOT_REQUIRED_PATH, REBOOT_REQUIRED_PKGS_PATH, get_reboot_status

_LOGIN1_BUS = "org.freedesktop.login1"
_LOGIN1_PATH = "/org/freedesktop/login1"
_LOGIN1_IFACE = "org.freedesktop.login1.Manager"


def _query_login1_can_reboot() -> str:
    """Query `org.freedesktop.login1.Manager.CanReboot()` over the system D-Bus."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        res = bus.call_sync(
            _LOGIN1_BUS,
            _LOGIN1_PATH,
            _LOGIN1_IFACE,
            "CanReboot",
            None,
            GLib.VariantType("(s)"),
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        unpacked = res.unpack()
        if unpacked and isinstance(unpacked[0], str):
            return unpacked[0].strip().lower()
    except Exception:
        return "unknown"
    return "unknown"


def _call_login1_reboot(interactive: bool) -> tuple[bool, str]:
    """Call `org.freedesktop.login1.Manager.Reboot(interactive)` over the system D-Bus."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        bus.call_sync(
            _LOGIN1_BUS,
            _LOGIN1_PATH,
            _LOGIN1_IFACE,
            "Reboot",
            GLib.Variant("(b)", (bool(interactive),)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
        )
        return True, ""
    except Exception as exc:
        return False, str(exc)


def can_reboot(*, probe_fn: Callable[[], str] | None = None) -> str:
    """Return login1 reboot capability (`yes`, `challenge`, `no`, `na`, or `unknown`)."""
    fn = _query_login1_can_reboot if probe_fn is None else probe_fn
    try:
        val = (fn() or "").strip().lower()
        return val if val in ("yes", "challenge", "no", "na") else "unknown"
    except Exception:
        return "unknown"


def get_reboot_info(
    *,
    flag_path: pathlib.Path = REBOOT_REQUIRED_PATH,
    pkgs_path: pathlib.Path = REBOOT_REQUIRED_PKGS_PATH,
    can_reboot_probe: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """Combine `/var/run/reboot-required` status with `login1.Manager.CanReboot()`."""
    required, packages = get_reboot_status(flag_path=flag_path, pkgs_path=pkgs_path)
    return {
        "reboot_required": required,
        "reboot_packages": list(packages),
        "can_reboot": can_reboot(probe_fn=can_reboot_probe),
    }


def request_reboot(
    *,
    interactive: bool = True,
    can_reboot_probe: Callable[[], str] | None = None,
    reboot_call: Callable[[bool], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Request a clean system reboot via `org.freedesktop.login1.Manager.Reboot`."""
    cap = can_reboot(probe_fn=can_reboot_probe)
    if cap in ("no", "na"):
        return {
            "ok": False,
            "can_reboot": cap,
            "error": f"System reboot is not permitted by systemd-logind ({cap}).",
            "returncode": 1,
        }
    call_fn = _call_login1_reboot if reboot_call is None else reboot_call
    ok, err = call_fn(bool(interactive))
    return {
        "ok": ok,
        "can_reboot": cap,
        "error": err,
        "returncode": 0 if ok else 1,
    }
