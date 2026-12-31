"""Zero-daemon 29-language desktop notification router with tiered 72h/24h cooldown."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import tempfile
from typing import Any, Callable

from .environment import now_unix
from .firmware_probe import FirmwareUpdateStatus
from .i18n import _
from .models import EnvironmentStatus, NotificationDecision, SystemUpdateStatus, format_bytes

STORE_APP_ID = "com.anduinos.AppCenter"
STORE_NOTIF_ID = "system-updates-available"
DRIVER_CENTER_APP_ID = "com.anduinos.DriverCenter"
FIRMWARE_NOTIF_ID = "firmware-updates-available"
NORMAL_COOLDOWN_SECONDS = 72 * 3600
URGENT_COOLDOWN_SECONDS = 24 * 3600
FIRMWARE_COOLDOWN_SECONDS = 7 * 24 * 3600
NOTIFICATION_ICON = "software-update-available-symbolic"


def default_state_path() -> pathlib.Path:
    xdg = (os.environ.get("XDG_CACHE_HOME") or "").strip()
    base = pathlib.Path(xdg) if xdg else (pathlib.Path.home() / ".cache")
    return base / "anduinos-system-updater" / "notify-state.json"


def default_firmware_state_path() -> pathlib.Path:
    xdg = (os.environ.get("XDG_CACHE_HOME") or "").strip()
    base = pathlib.Path(xdg) if xdg else (pathlib.Path.home() / ".cache")
    return base / "anduinos-system-updater" / "firmware-notify-state.json"


def load_notify_state(state_path: pathlib.Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {}
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_notify_state(state: dict[str, Any], state_path: pathlib.Path) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".notify-", suffix=".tmp", dir=str(state_path.parent))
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


def _compose_notification_copy(
    status: SystemUpdateStatus,
    *,
    has_store: bool,
    clickable: bool = True,
) -> tuple[str, str, str]:
    """Return `(kind, title, body)` in active locale, tailored for App Center vs headless CLI."""
    if status.environment.reboot_required:
        title = _("Restart Required to Complete Updates")
        body = _("System updates were installed. Restart your computer to apply them.")
        return "reboot", title, body

    count = status.update_count
    sec = status.security_count
    size_str = format_bytes(status.total_download_bytes)
    title = _("System Updates Available")

    if has_store and clickable:
        if count == 1 and sec > 0:
            body = (
                _("1 security update is ready (%(size)s). Click to review in App Center.")
                % {"size": size_str}
            )
        elif sec > 0:
            body = (
                _("%(count)d system updates are ready (%(security)d security · %(size)s). Click to review in App Center.")
                % {"count": count, "security": sec, "size": size_str}
            )
        elif count == 1:
            body = (
                _("1 system update is ready (%(size)s). Click to review in App Center.")
                % {"size": size_str}
            )
        else:
            body = (
                _("%(count)d system updates are ready (%(size)s). Click to review in App Center.")
                % {"count": count, "size": size_str}
            )
    elif has_store:
        if count == 1 and sec > 0:
            body = (
                _("1 security update is ready (%(size)s).")
                % {"size": size_str}
            )
        elif sec > 0:
            body = (
                _("%(count)d system updates are ready (%(security)d security · %(size)s).")
                % {"count": count, "security": sec, "size": size_str}
            )
        elif count == 1:
            body = (
                _("1 system update is ready (%(size)s).")
                % {"size": size_str}
            )
        else:
            body = (
                _("%(count)d system updates are ready (%(size)s).")
                % {"count": count, "size": size_str}
            )
    else:
        if count == 1 and sec > 0:
            body = _("1 security update is ready. Run 'sudo apt upgrade' in Terminal to install.")
        elif sec > 0:
            body = (
                _("%(count)d system updates are ready (%(security)d security). Run 'sudo apt upgrade' in Terminal to install.")
                % {"count": count, "security": sec}
            )
        elif count == 1:
            body = _("1 system update is ready. Run 'sudo apt upgrade' in Terminal to install.")
        else:
            body = (
                _("%(count)d system updates are ready. Run 'sudo apt upgrade' in Terminal to install.")
                % {"count": count}
            )
    return "updates", title, body


def evaluate_notification(
    status: SystemUpdateStatus,
    prev_state: dict[str, Any],
    *,
    has_store: bool,
    force: bool = False,
    now_ts: int | None = None,
    normal_cooldown_seconds: int = NORMAL_COOLDOWN_SECONDS,
    urgent_cooldown_seconds: int = URGENT_COOLDOWN_SECONDS,
) -> NotificationDecision:
    """Decide whether to notify, clear an obsolete notification, or skip cleanly."""
    now = now_unix() if now_ts is None else now_ts
    env = status.environment
    fp = status.fingerprint()

    # Nothing actionable: clear any stale persistent notification if previously displayed
    if not env.reboot_required and status.update_count == 0:
        if prev_state.get("active"):
            return NotificationDecision(action="clear", reason="up_to_date", fingerprint=fp)
        return NotificationDecision(action="skip", reason="up_to_date", fingerprint=fp)

    # Respect metered network & low battery for non-reboot notifications unless forced
    if not force and not env.reboot_required:
        if env.on_metered_network:
            return NotificationDecision(action="skip", reason="metered_network", fingerprint=fp)
        if env.low_battery:
            return NotificationDecision(action="skip", reason="low_battery", fingerprint=fp)

    # Tiered anti-spam cooldown (72h normal / 24h security or reboot) with instant
    # escalation for newly appearing reboot-required or higher security update count
    last_sent = int(prev_state.get("last_sent_at") or 0)
    last_fp = str(prev_state.get("fingerprint") or "")
    last_sec = int(prev_state.get("security_count") or 0)
    last_reboot = bool(prev_state.get("reboot_required", False))

    escalated = (env.reboot_required and not last_reboot) or (status.security_count > last_sec)
    if not force and not escalated and last_sent > 0:
        elapsed = now - last_sent
        cooldown = (
            urgent_cooldown_seconds
            if (status.security_count > 0 or env.reboot_required)
            else normal_cooldown_seconds
        )
        if elapsed < cooldown:
            reason = "deduplicated_cooldown" if last_fp == fp else "cooldown_active"
            return NotificationDecision(action="skip", reason=reason, fingerprint=fp)

    kind, title, body = _compose_notification_copy(status, has_store=has_store)
    route = "store_gtk" if has_store else "fdo_terminal"
    return NotificationDecision(
        action="notify",
        reason="escalated" if escalated else ("forced" if force else "updates_ready"),
        kind=kind,
        title=title,
        body=body,
        route=route,
        fingerprint=fp,
    )


def send_gtk_store_notification(title: str, body: str, *, urgent: bool = False) -> bool:
    """Send persistent GNOME `org.gtk.Notifications` targeting `com.anduinos.AppCenter` (0 daemon!)."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        icon_variant = GLib.Variant("(sv)", ("themed", GLib.Variant("as", [NOTIFICATION_ICON])))
        button_entry = {
            "label": GLib.Variant("s", _("View Updates")),
            "action": GLib.Variant("s", "app.open-updates"),
        }
        notif_dict: dict[str, GLib.Variant] = {
            "title": GLib.Variant("s", title),
            "body": GLib.Variant("s", body),
            "icon": icon_variant,
            "priority": GLib.Variant("s", "high" if urgent else "normal"),
            "default-action": GLib.Variant("s", "app.open-updates"),
            "buttons": GLib.Variant("aa{sv}", [button_entry]),
        }
        bus.call_sync(
            "org.gtk.Notifications",
            "/org/gtk/Notifications",
            "org.gtk.Notifications",
            "AddNotification",
            GLib.Variant("(ssa{sv})", (STORE_APP_ID, STORE_NOTIF_ID, notif_dict)),
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        return True
    except Exception:
        return False


def clear_gtk_store_notification() -> bool:
    """Withdraw our persistent GNOME notification once the system is up to date."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            "org.gtk.Notifications",
            "/org/gtk/Notifications",
            "org.gtk.Notifications",
            "RemoveNotification",
            GLib.Variant("(ss)", (STORE_APP_ID, STORE_NOTIF_ID)),
            None,
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        return True
    except Exception:
        return False


def send_fdo_notification(title: str, body: str, *, urgent: bool = False) -> bool:
    """Send a restrained `org.freedesktop.Notifications` toast (no `libnotify-bin` dependency)."""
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
                    _("System Updates"),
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


def reset_notify_state(
    *,
    reboot_required: bool = False,
    state_path: pathlib.Path | None = None,
    gtk_clearer: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Reset notification cooldown state after a completed upgrade while preserving schema."""
    spath = default_state_path() if state_path is None else state_path
    prev_state = load_notify_state(spath)
    if prev_state.get("active"):
        clear_fn = clear_gtk_store_notification if gtk_clearer is None else gtk_clearer
        clear_fn()
    new_state: dict[str, Any] = {
        "active": False,
        "fingerprint": "",
        "last_sent_at": 0,
        "security_count": 0,
        "reboot_required": bool(reboot_required),
    }
    save_notify_state(new_state, spath)
    return new_state


def dispatch_update_notification(
    status: SystemUpdateStatus,
    *,
    force: bool = False,
    state_path: pathlib.Path | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    gtk_sender: Callable[[str, str, bool], bool] | None = None,
    gtk_clearer: Callable[[], bool] | None = None,
    fdo_sender: Callable[[str, str, bool], bool] | None = None,
    now_fn: Callable[[], int] = now_unix,
) -> dict[str, Any]:
    """Evaluate and dispatch the right desktop notification, persisting dedup state cleanly."""
    spath = default_state_path() if state_path is None else state_path
    prev_state = load_notify_state(spath)
    has_store = bool(which_fn("anduinos-app-center"))
    now_ts = now_fn()

    decision = evaluate_notification(
        status,
        prev_state,
        has_store=has_store,
        force=force,
        now_ts=now_ts,
    )

    if decision.action == "clear":
        clear_fn = clear_gtk_store_notification if gtk_clearer is None else gtk_clearer
        clear_fn()
        save_notify_state(
            {
                "active": False,
                "fingerprint": decision.fingerprint,
                "last_sent_at": 0,
                "security_count": 0,
                "reboot_required": False,
            },
            spath,
        )
        return {"action": "clear", "reason": decision.reason, "delivered": True}

    if decision.action == "skip":
        return {"action": "skip", "reason": decision.reason, "delivered": False}

    urgent = status.environment.reboot_required or status.security_count > 0
    g_send = (
        (lambda t, b, u: send_gtk_store_notification(t, b, urgent=u))
        if gtk_sender is None
        else gtk_sender
    )
    f_send = (
        (lambda t, b, u: send_fdo_notification(t, b, urgent=u))
        if fdo_sender is None
        else fdo_sender
    )

    delivered = False
    actual_route = decision.route
    if decision.route == "store_gtk":
        delivered = g_send(decision.title, decision.body, urgent)
        if not delivered:
            _kind, fb_title, fb_body = _compose_notification_copy(
                status, has_store=has_store, clickable=False
            )
            delivered = f_send(fb_title, fb_body, urgent)
            actual_route = "fdo_fallback" if delivered else "store_gtk"
    else:
        delivered = f_send(decision.title, decision.body, urgent)

    if delivered:
        save_notify_state(
            {
                "active": True,
                "fingerprint": decision.fingerprint,
                "last_sent_at": now_ts,
                "security_count": status.security_count,
                "reboot_required": status.environment.reboot_required,
                "route": actual_route,
            },
            spath,
        )

    return {
        "action": "notify",
        "reason": decision.reason,
        "kind": decision.kind,
        "route": actual_route,
        "title": decision.title,
        "body": decision.body,
        "delivered": delivered,
    }


def _compose_firmware_notification_copy(
    fw_status: FirmwareUpdateStatus,
    *,
    has_driver_center: bool,
    clickable: bool = True,
) -> tuple[str, str]:
    """Return `(title, body)` in active locale for cached firmware updates."""
    count = fw_status.update_count
    title = _("Firmware Updates Available")
    first_name = fw_status.updates[0].device_name if fw_status.updates else ""

    if has_driver_center and clickable:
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
    elif has_driver_center:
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
    else:
        if count == 1:
            body = (
                _("A firmware update for %(device)s is ready. Run 'fwupdmgr update' in Terminal to install.")
                % {"device": first_name}
            )
        else:
            body = (
                _("%(count)d firmware updates are ready. Run 'fwupdmgr update' in Terminal to install.")
                % {"count": count}
            )
    return title, body


def evaluate_firmware_notification(
    fw_status: FirmwareUpdateStatus,
    prev_state: dict[str, Any],
    *,
    has_driver_center: bool,
    environment: EnvironmentStatus | None = None,
    force: bool = False,
    now_ts: int | None = None,
    cooldown_seconds: int = FIRMWARE_COOLDOWN_SECONDS,
) -> NotificationDecision:
    """Decide whether to notify, clear, or skip for locally cached fwupd firmware updates."""
    if not fw_status.available:
        return NotificationDecision(action="skip", reason="fwupd_unavailable", fingerprint="")

    now = now_unix() if now_ts is None else now_ts
    fp = fw_status.fingerprint()

    if fw_status.update_count == 0:
        if prev_state.get("active"):
            return NotificationDecision(action="clear", reason="up_to_date", fingerprint=fp)
        return NotificationDecision(action="skip", reason="up_to_date", fingerprint=fp)

    if not force and environment is not None:
        if environment.on_metered_network:
            return NotificationDecision(action="skip", reason="metered_network", fingerprint=fp)
        if environment.low_battery:
            return NotificationDecision(action="skip", reason="low_battery", fingerprint=fp)

    last_sent = int(prev_state.get("last_sent_at") or 0)
    last_fp = str(prev_state.get("fingerprint") or "")
    if not force and last_sent > 0 and last_fp == fp and (now - last_sent) < cooldown_seconds:
        return NotificationDecision(action="skip", reason="deduplicated_cooldown", fingerprint=fp)

    title, body = _compose_firmware_notification_copy(
        fw_status,
        has_driver_center=has_driver_center,
        clickable=True,
    )
    route = "driver_center_gtk" if has_driver_center else "fdo_terminal"
    if force:
        reason = "forced"
    elif last_sent > 0 and last_fp and last_fp != fp:
        reason = "new_firmware_version"
    else:
        reason = "firmware_ready"

    return NotificationDecision(
        action="notify",
        reason=reason,
        kind="firmware",
        title=title,
        body=body,
        route=route,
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
            GLib.Variant("(ssa{sv})", (DRIVER_CENTER_APP_ID, FIRMWARE_NOTIF_ID, notif_dict)),
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        return True
    except Exception:
        return False


def clear_gtk_firmware_notification() -> bool:
    """Withdraw persistent GNOME firmware notification once all firmware updates are installed."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            "org.gtk.Notifications",
            "/org/gtk/Notifications",
            "org.gtk.Notifications",
            "RemoveNotification",
            GLib.Variant("(ss)", (DRIVER_CENTER_APP_ID, FIRMWARE_NOTIF_ID)),
            None,
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        return True
    except Exception:
        return False


def dispatch_firmware_notification(
    fw_status: FirmwareUpdateStatus,
    *,
    environment: EnvironmentStatus | None = None,
    force: bool = False,
    state_path: pathlib.Path | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    gtk_sender: Callable[[str, str, bool], bool] | None = None,
    gtk_clearer: Callable[[], bool] | None = None,
    fdo_sender: Callable[[str, str, bool], bool] | None = None,
    now_fn: Callable[[], int] = now_unix,
) -> dict[str, Any]:
    """Evaluate and dispatch desktop firmware notification with 7-day per-fingerprint dedup."""
    spath = default_firmware_state_path() if state_path is None else state_path
    prev_state = load_notify_state(spath)
    has_driver_center = bool(which_fn("anduinos-driver-center"))
    now_ts = now_fn()

    decision = evaluate_firmware_notification(
        fw_status,
        prev_state,
        has_driver_center=has_driver_center,
        environment=environment,
        force=force,
        now_ts=now_ts,
    )

    if decision.action == "clear":
        clear_fn = clear_gtk_firmware_notification if gtk_clearer is None else gtk_clearer
        clear_fn()
        save_notify_state(
            {
                "active": False,
                "fingerprint": decision.fingerprint,
                "last_sent_at": 0,
                "count": 0,
            },
            spath,
        )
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
        (lambda t, b, u: send_fdo_notification(t, b, urgent=u))
        if fdo_sender is None
        else fdo_sender
    )

    delivered = False
    actual_route = decision.route
    if decision.route == "driver_center_gtk":
        delivered = g_send(decision.title, decision.body, urgent)
        if not delivered:
            fb_title, fb_body = _compose_firmware_notification_copy(
                fw_status,
                has_driver_center=has_driver_center,
                clickable=False,
            )
            delivered = f_send(fb_title, fb_body, urgent)
            actual_route = "fdo_fallback" if delivered else "driver_center_gtk"
    else:
        delivered = f_send(decision.title, decision.body, urgent)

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
        "kind": decision.kind,
        "route": actual_route,
        "title": decision.title,
        "body": decision.body,
        "delivered": delivered,
    }
