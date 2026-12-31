"""Headless read-only Fwupd cache notifier for AnduinOS Driver Center (zero GUI toolkit imports)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import gettext
import hashlib
import json
import os
import pathlib
import tempfile
import time
from typing import Any, Callable, Sequence

from .firmware import Fwupd, is_managed_device_flags

APP_ID = "com.anduinos.DriverCenter"
FIRMWARE_NOTIF_ID = "firmware-updates-available"
FIRMWARE_COOLDOWN_SECONDS = 7 * 24 * 3600
NOTIFICATION_ICON = "software-update-available-symbolic"
LOW_BATTERY_THRESHOLD_PERCENT = 20
TEXTDOMAIN = "anduinos-driver-center"
DEFAULT_LOCALE_DIR = pathlib.Path("/usr/share/locale")

_translator: gettext.NullTranslations = gettext.translation(
    TEXTDOMAIN,
    localedir=str(DEFAULT_LOCALE_DIR),
    fallback=True,
)


def reload_translations(
    locale_tag: str | None = None,
    locale_dir: pathlib.Path | None = None,
) -> None:
    """Reload gettext catalog (supports hermetic multi-locale unit tests)."""
    global _translator
    target_dir = DEFAULT_LOCALE_DIR if locale_dir is None else locale_dir
    languages: list[str] | None = None
    if locale_tag:
        clean = locale_tag.split(".", 1)[0]
        languages = [clean]
        if "_" in clean:
            languages.append(clean.split("_", 1)[0])
    _translator = gettext.translation(
        TEXTDOMAIN,
        localedir=str(target_dir),
        languages=languages,
        fallback=True,
    )


def _(message: str) -> str:
    return _translator.gettext(message)


@dataclass(frozen=True)
class FirmwareUpdateItem:
    """One locally cached pending firmware update reported by fwupd."""

    device_id: str
    device_name: str
    current_version: str
    candidate_version: str
    urgency: int = 0


@dataclass(frozen=True)
class FirmwareNotifyStatus:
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


@dataclass(frozen=True)
class HostGuards:
    """Lightweight host runtime guards checked before notifying."""

    on_metered_network: bool = False
    low_battery: bool = False


@dataclass(frozen=True)
class FirmwareNotificationDecision:
    """Outcome of evaluating whether to notify, clear, or skip."""

    action: str  # "notify", "clear", "skip"
    reason: str
    title: str = ""
    body: str = ""
    route: str = ""  # "driver_center_gtk", "fdo_fallback", ""
    fingerprint: str = ""


def default_state_path() -> pathlib.Path:
    xdg = (os.environ.get("XDG_CACHE_HOME") or "").strip()
    base = pathlib.Path(xdg) if xdg else (pathlib.Path.home() / ".cache")
    return base / "anduinos-driver-center" / "firmware-notify-state.json"


def load_notify_state(state_path: pathlib.Path) -> dict[str, Any]:
    if state_path.is_symlink() or not state_path.is_file():
        return {}
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_notify_state(state: dict[str, Any], state_path: pathlib.Path) -> None:
    if state_path.is_symlink() or state_path.parent.is_symlink():
        raise ValueError(f"Refusing to write firmware notify state through symlink: {state_path}")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".fw-notify-", suffix=".tmp", dir=str(state_path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_path, state_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def is_metered_network() -> bool:
    """Return True if the active default route is metered (via `Gio.NetworkMonitor`)."""
    try:
        from gi.repository import Gio

        monitor = Gio.NetworkMonitor.get_default()
        return bool(monitor.get_network_metered())
    except Exception:
        return False


def is_low_battery(
    power_supply_dir: pathlib.Path = pathlib.Path("/sys/class/power_supply"),
    *,
    threshold_percent: int = LOW_BATTERY_THRESHOLD_PERCENT,
) -> bool:
    """Return True if host is running on battery and remaining capacity <= threshold."""
    if not power_supply_dir.is_dir():
        return False
    capacities: list[int] = []
    discharging_any = False
    ac_online = False
    try:
        for entry in power_supply_dir.iterdir():
            if not entry.is_dir():
                continue
            type_file = entry / "type"
            if not type_file.is_file():
                continue
            supply_type = type_file.read_text(encoding="utf-8", errors="replace").strip().lower()
            if supply_type == "mains":
                online_file = entry / "online"
                if online_file.is_file() and online_file.read_text(encoding="utf-8", errors="replace").strip() == "1":
                    ac_online = True
            elif supply_type == "battery":
                status_file = entry / "status"
                cap_file = entry / "capacity"
                status = (
                    status_file.read_text(encoding="utf-8", errors="replace").strip().lower()
                    if status_file.is_file()
                    else ""
                )
                if status == "discharging":
                    discharging_any = True
                if cap_file.is_file():
                    try:
                        capacities.append(int(cap_file.read_text(encoding="utf-8", errors="replace").strip()))
                    except ValueError:
                        pass
    except OSError:
        return False

    if ac_online or not discharging_any or not capacities:
        return False
    return max(capacities) <= threshold_percent


def probe_host_guards() -> HostGuards:
    return HostGuards(
        on_metered_network=is_metered_network(),
        low_battery=is_low_battery(),
    )


def collect_firmware_updates(*, client: Any = None) -> FirmwareNotifyStatus:
    """Read locally cached fwupd updates via native `gir1.2-fwupd-2.0` (0 network, 0 metadata refresh)."""
    active_client = client
    if active_client is None:
        if Fwupd is None:
            return FirmwareNotifyStatus(updates=(), available=False)
        try:
            active_client = Fwupd.Client.new()
        except Exception:
            return FirmwareNotifyStatus(updates=(), available=False)

    try:
        raw_devices = active_client.get_devices(None) or []
    except Exception:
        return FirmwareNotifyStatus(updates=(), available=False)

    items: list[FirmwareUpdateItem] = []
    for dev in raw_devices:
        try:
            if not is_managed_device_flags(dev.get_flags()):
                continue
            dev_id = str(dev.get_id() or "").strip()
            if not dev_id:
                continue
            dev_name = str(dev.get_name() or "").strip() or dev_id
            cur_ver = str(dev.get_version() or "").strip()
        except Exception:
            continue

        try:
            releases = active_client.get_upgrades(dev_id, None) or []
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
    return FirmwareNotifyStatus(updates=tuple(items), available=True)


def _compose_firmware_copy(
    fw_status: FirmwareNotifyStatus,
    *,
    clickable: bool = True,
) -> tuple[str, str]:
    """Return `(title, body)` in active locale."""
    count = fw_status.update_count
    title = _("Firmware Updates Available")
    first_name = fw_status.updates[0].device_name if fw_status.updates else ""

    if clickable:
        if count == 1:
            body = (
                _("A firmware update for %(device)s is ready. Click to review in Driver Center.")
                % {"device": first_name}
            )
        else:
            body = (
                _("%(count)d firmware updates are ready. Click to review in Driver Center.")
                % {"count": count}
            )
    else:
        if count == 1:
            body = (
                _("A firmware update for %(device)s is ready. Open Driver Center to review.")
                % {"device": first_name}
            )
        else:
            body = (
                _("%(count)d firmware updates are ready. Open Driver Center to review.")
                % {"count": count}
            )
    return title, body


def evaluate_firmware_notification(
    fw_status: FirmwareNotifyStatus,
    prev_state: dict[str, Any],
    *,
    guards: HostGuards | None = None,
    force: bool = False,
    now_ts: int | None = None,
    cooldown_seconds: int = FIRMWARE_COOLDOWN_SECONDS,
) -> FirmwareNotificationDecision:
    """Decide whether to notify, clear an obsolete notification, or skip cleanly."""
    if not fw_status.available:
        return FirmwareNotificationDecision(action="skip", reason="fwupd_unavailable", fingerprint="")

    now = int(time.time()) if now_ts is None else now_ts
    fp = fw_status.fingerprint()

    if fw_status.update_count == 0:
        if prev_state.get("active"):
            return FirmwareNotificationDecision(action="clear", reason="up_to_date", fingerprint=fp)
        return FirmwareNotificationDecision(action="skip", reason="up_to_date", fingerprint=fp)

    if not force and guards is not None:
        if guards.on_metered_network:
            return FirmwareNotificationDecision(action="skip", reason="metered_network", fingerprint=fp)
        if guards.low_battery:
            return FirmwareNotificationDecision(action="skip", reason="low_battery", fingerprint=fp)

    last_sent = int(prev_state.get("last_sent_at") or 0)
    last_fp = str(prev_state.get("fingerprint") or "")
    if not force and last_sent > 0 and last_fp == fp and (now - last_sent) < cooldown_seconds:
        return FirmwareNotificationDecision(action="skip", reason="deduplicated_cooldown", fingerprint=fp)

    title, body = _compose_firmware_copy(fw_status, clickable=True)
    if force:
        reason = "forced"
    elif last_sent > 0 and last_fp and last_fp != fp:
        reason = "new_firmware_version"
    else:
        reason = "firmware_ready"

    return FirmwareNotificationDecision(
        action="notify",
        reason=reason,
        title=title,
        body=body,
        route="driver_center_gtk",
        fingerprint=fp,
    )


def send_gtk_firmware_notification(title: str, body: str, *, urgent: bool = False) -> bool:
    """Send persistent GNOME `org.gtk.Notifications` targeting `com.anduinos.DriverCenter` (`app.open-firmware`)."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        icon_variant = GLib.Variant("(sv)", ("themed", GLib.Variant("as", [NOTIFICATION_ICON])))
        button_entry = {
            "label": GLib.Variant("s", _("Open Driver Center")),
            "action": GLib.Variant("s", "app.open-firmware"),
        }
        notif_dict: dict[str, GLib.Variant] = {
            "title": GLib.Variant("s", title),
            "body": GLib.Variant("s", body),
            "icon": icon_variant,
            "priority": GLib.Variant("s", "high" if urgent else "normal"),
            "default-action": GLib.Variant("s", "app.open-firmware"),
            "buttons": GLib.Variant("aa{sv}", [button_entry]),
        }
        bus.call_sync(
            "org.gtk.Notifications",
            "/org/gtk/Notifications",
            "org.gtk.Notifications",
            "AddNotification",
            GLib.Variant("(ssa{sv})", (APP_ID, FIRMWARE_NOTIF_ID, notif_dict)),
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        return True
    except Exception:
        return False


def clear_gtk_firmware_notification() -> bool:
    """Withdraw our persistent GNOME notification once all firmware updates are installed."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            "org.gtk.Notifications",
            "/org/gtk/Notifications",
            "org.gtk.Notifications",
            "RemoveNotification",
            GLib.Variant("(ss)", (APP_ID, FIRMWARE_NOTIF_ID)),
            None,
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        return True
    except Exception:
        return False


def send_fdo_firmware_notification(title: str, body: str, *, urgent: bool = False) -> bool:
    """Fallback `org.freedesktop.Notifications` toast for non-GNOME sessions."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        hints = {
            "urgency": GLib.Variant("y", 2 if urgent else 1),
            "category": GLib.Variant("s", "transfer.complete"),
        }
        bus.call_sync(
            "org.freedesktop.Notifications",
            "/org/freedesktop/Notifications",
            "org.freedesktop.Notifications",
            "Notify",
            GLib.Variant(
                "(susssasa{sv}i)",
                (
                    _("AnduinOS Driver Center"),
                    0,
                    NOTIFICATION_ICON,
                    title,
                    body,
                    [],
                    hints,
                    -1,
                ),
            ),
            GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        return True
    except Exception:
        return False


def clear_firmware_notification(
    *,
    state_path: pathlib.Path | None = None,
    gtk_clearer: Callable[[], bool] | None = None,
) -> bool:
    """Withdraw any active firmware notification and reset `last_sent_at=0` cleanly.

    Called both when the periodic oneshot sees zero pending updates AND directly from
    `DriverCenterWindow._firmware_state_changed()` as soon as an update/refresh finishes
    with zero remaining updates so stale top-bar banners disappear immediately.
    """
    spath = default_state_path() if state_path is None else state_path
    prev_state = load_notify_state(spath)
    had_active = bool(prev_state.get("active"))
    had_ts = int(prev_state.get("last_sent_at") or 0) > 0
    cleared = False
    if had_active:
        clear_fn = clear_gtk_firmware_notification if gtk_clearer is None else gtk_clearer
        cleared = bool(clear_fn())
    if had_active or had_ts:
        try:
            save_notify_state(
                {
                    "active": False,
                    "fingerprint": "empty",
                    "last_sent_at": 0,
                    "count": 0,
                },
                spath,
            )
        except OSError:
            pass
    return cleared


def dispatch_firmware_notification(
    fw_status: FirmwareNotifyStatus,
    *,
    guards: HostGuards | None = None,
    force: bool = False,
    state_path: pathlib.Path | None = None,
    gtk_sender: Callable[[str, str, bool], bool] | None = None,
    gtk_clearer: Callable[[], bool] | None = None,
    fdo_sender: Callable[[str, str, bool], bool] | None = None,
    now_fn: Callable[[], int] = lambda: int(time.time()),
) -> dict[str, Any]:
    """Evaluate and dispatch desktop firmware notification with 7-day per-fingerprint dedup."""
    spath = default_state_path() if state_path is None else state_path
    prev_state = load_notify_state(spath)
    now_ts = now_fn()

    decision = evaluate_firmware_notification(
        fw_status,
        prev_state,
        guards=guards,
        force=force,
        now_ts=now_ts,
    )

    if decision.action == "clear":
        clear_firmware_notification(state_path=spath, gtk_clearer=gtk_clearer)
        return {"action": "clear", "reason": decision.reason, "delivered": True}

    if decision.action == "skip":
        return {"action": "skip", "reason": decision.reason, "delivered": False}

    urgent = any(item.urgency >= 3 for item in fw_status.updates)
    g_send = (
        (lambda t, b, u: send_gtk_firmware_notification(t, b, urgent=u))
        if gtk_sender is None
        else gtk_sender
    )
    f_send = (
        (lambda t, b, u: send_fdo_firmware_notification(t, b, urgent=u))
        if fdo_sender is None
        else fdo_sender
    )

    delivered = g_send(decision.title, decision.body, urgent)
    actual_route = "driver_center_gtk"
    if not delivered:
        fb_title, fb_body = _compose_firmware_copy(fw_status, clickable=False)
        delivered = f_send(fb_title, fb_body, urgent)
        actual_route = "fdo_fallback" if delivered else "driver_center_gtk"

    if delivered:
        save_notify_state(
            {
                "active": True,
                "fingerprint": decision.fingerprint,
                "last_sent_at": now_ts,
                "count": fw_status.update_count,
                "route": actual_route,
            },
            spath,
        )

    return {
        "action": "notify",
        "reason": decision.reason,
        "route": actual_route,
        "title": decision.title,
        "body": decision.body,
        "delivered": delivered,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="firmware-notify",
        description="Read-only local fwupd cache firmware update notifier for AnduinOS Driver Center.",
    )
    parser.add_argument("--force", action="store_true", help="Bypass metered/battery/cooldown guards.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    fw_status = collect_firmware_updates()
    guards = probe_host_guards()
    res = dispatch_firmware_notification(fw_status, guards=guards, force=args.force)
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(f"firmware-notify: {res.get('action')} ({res.get('reason')})")
    return 0
