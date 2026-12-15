"""About AnduinOS (`aosver`) — GTK4/libadwaita system version & Pro activation tool.

Packaged as ``anduinos-about``; deliberately NOT listed in the Start Menu /
application launcher. Launched from Control Panel's top-right menu
("About AnduinOS"), from Driver Center's Pro cards, or via ``aosver``.

Designed with a compact horizontal ``winver``-style layout:
- Main window stays uncluttered and landscape-proportioned across all 4 states.
- Action buttons at the bottom ("Upgrade to Pro…", "Activate Online…",
  "Manage Devices", "OK") open a focused modal activation dialog only when the
  user explicitly chooses to activate or upgrade.

Zero background daemon, zero network calls on open, zero cryptographic jargon.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
from typing import Callable, Sequence

from .client import (
    ActivationOutcome,
    ActivationResult,
    activate_code_privileged,
    activate_saved_privileged,
)
from .code import format_code, format_code_partial, try_normalize_code
from .crypto import LicenseEnvelope, LicenseVerificationError, parse_utc_timestamp
from .entitlements import (
    PackageInstallResult,
    ProEntitlements,
    detect_pro_entitlements,
    install_pro_package_privileged,
)
from .hardware import BoardModelIdentity, collect_board_model_identity
from .i18n import N_, _
from .protocol import (
    PORTAL_MY_LICENSES_URL,
    PORTAL_MY_SUPPORT_URL,
    PURCHASE_URL,
    SYSTEM_ETC_DIR,
)
from .state import (
    LicenseStatus,
    SystemLicenseState,
    read_system_license,
)

APP_ID = "com.anduinos.AboutAnduinOS"
_SYSTEM_ICON_PATH = Path("/usr/share/anduinos-license/icons/anduinos-logo.svg")
_REPO_ICON_PATH = Path(__file__).resolve().parents[2] / "resources" / "anduinos-logo.svg"


_ERROR_MESSAGES: dict[str, str] = {
    "INVALID_FORMAT": N_(
        "This activation code is not valid. Please check it and try again."
    ),
    "INVALID_CODE": N_(
        "This activation code is not valid. Please check it and try again."
    ),
    "INVALID_REQUEST": N_(
        "This activation code is not valid. Please check it and try again."
    ),
    "NOT_ISSUED": N_(
        "This activation code is not active yet. Please check your purchase confirmation."
    ),
    "REVOKED": N_(
        "This activation code has been revoked and cannot be used."
    ),
    "REFUNDED": N_(
        "This activation code was refunded and is no longer active."
    ),
    "ACTIVE_LIMIT_REACHED": N_(
        "This activation code is already used on 7 active devices. Visit licenses.anduinos.com to remove an older device and try again (if you purchased without an account, redeem your code first)."
    ),
    "LIFETIME_LIMIT_REACHED": N_(
        "This activation code has reached its device activation limit. Please contact official support at leadership@aiursoft.com or use a new activation code."
    ),
    "PREVIEW_ENDED": N_(
        "The AnduinOS 2 Pro Public Preview has ended. Visit www.anduinos.com/pro to get a permanent license."
    ),
    "PREVIEW_ALREADY_USED": N_(
        "This device has already completed its free AnduinOS 2 Pro Preview. Visit www.anduinos.com/pro to get a permanent license."
    ),
    "NETWORK_UNREACHABLE": N_(
        "Could not reach licenses.anduinos.com. Please check your internet connection and try again."
    ),
    "NO_SAVED_CODE": N_(
        "No saved activation code was found on this device. Enter an activation code below."
    ),
}

_FALLBACK_ERROR_MESSAGE = N_(
    "Activation could not be completed. Please check your internet connection or visit licenses.anduinos.com."
)

PRIVACY_DISCLOSURE_TEXT = N_(
    "To activate AnduinOS 2 Pro online, AIURSOFT LIMITED receives your activation code, connection IP address, motherboard model, computer name, and a local one-way hashed hardware identifier. This information is used solely to verify your license, manage bound devices, and prevent abuse. It is never sold or shared, and includes no background telemetry. AnduinOS Community collects none of this information."
)

PRIVACY_CONSENT_LABEL = N_(
    "I authorize AIURSOFT LIMITED to process the above activation details to activate AnduinOS 2 Pro"
)


@dataclass(frozen=True)
class SystemOverview:
    """Read-only system metadata displayed in About AnduinOS."""

    os_name: str
    os_version: str
    kernel: str
    hardware_model: str
    os_major: str = ""


def format_banner_brand(overview: SystemOverview) -> str:
    """Build the winver-style brand wordmark with major version, e.g. ``AnduinOS 2``."""
    major = overview.os_major.strip()
    if not major:
        match = re.search(r"\b(\d+)(?:\.\d+)*\b", overview.os_version)
        if match:
            major = match.group(1)
    if major and not re.search(rf"\b{re.escape(major)}\b", overview.os_name):
        return f"{overview.os_name} {major}"
    return overview.os_name


def read_os_release(os_release_path: Path = Path("/etc/os-release")) -> dict[str, str]:
    """Parse key=value entries from ``/etc/os-release`` without raising."""
    values: dict[str, str] = {}
    try:
        for raw_line in os_release_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, raw_value = line.split("=", 1)
            value = raw_value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            values[key.strip()] = value
    except OSError:
        pass
    return values


def collect_system_overview(
    *,
    os_release_path: Path = Path("/etc/os-release"),
    board: BoardModelIdentity | None = None,
) -> SystemOverview:
    """Collect lightweight unprivileged OS & hardware facts for About AnduinOS."""
    release = read_os_release(os_release_path)
    os_name = release.get("NAME") or "AnduinOS"
    version_id = release.get("VERSION_ID") or release.get("VERSION") or "2"
    pretty = release.get("PRETTY_NAME") or f"{os_name} {version_id}"
    board_info = board or collect_board_model_identity()
    kernel = f"Linux {platform.release()}"
    major_match = re.match(r"(\d+)", version_id.strip())
    os_major = major_match.group(1) if major_match else ""
    return SystemOverview(
        os_name=os_name,
        os_version=pretty,
        kernel=kernel,
        hardware_model=board_info.motherboard_model,
        os_major=os_major,
    )


def format_activated_timestamp(raw_iso: str) -> str:
    """Format an ISO 8601 UTC activation timestamp for display."""
    text = (raw_iso or "").strip()
    if not text:
        return ""
    try:
        parsed = parse_utc_timestamp(text)
        return parsed.strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, LicenseVerificationError):
        return text


def format_expiration_display(
    envelope: LicenseEnvelope,
    *,
    now: datetime | None = None,
) -> str:
    """Format license expiration for ``aosver``.

    Licenses with no expiry or an expiry more than 30 years away display as
    permanently activated. Shorter licenses display their UTC expiration date
    and remaining days.
    """
    if envelope.is_permanent_display(now=now):
        return _("Permanently activated")
    exp_dt = envelope.expires_at_dt
    if exp_dt is None:
        return _("Permanently activated")
    date_str = exp_dt.strftime("%Y-%m-%d")
    days = envelope.remaining_days(now=now)
    if days is not None:
        return _("{date} ({days} days left)").format(date=date_str, days=days)
    return date_str


def format_masked_code(suffix: str) -> str:
    """Format a masked license suffix cleanly as ``•••••-•••••-•••••-WXYZ``."""
    clean = (suffix or "").strip()
    tail = clean.split("-")[-1] if clean else ""
    if tail:
        return f"•••••-•••••-•••••-{tail}"
    return "•••••-•••••-•••••-•••••"


def aosver_error_message(result: ActivationResult) -> str:
    """Return a clear consumer-facing error message for an activation failure."""
    if result.outcome is ActivationOutcome.CANCELLED:
        return _("Administrator authorization was cancelled.")
    if result.outcome in (
        ActivationOutcome.INVALID_FORMAT,
        ActivationOutcome.NOT_IN_ARCHIVE,
    ):
        return _(_ERROR_MESSAGES["INVALID_CODE"])
    if result.outcome is ActivationOutcome.NETWORK_ERROR:
        return _(_ERROR_MESSAGES["NETWORK_UNREACHABLE"])
    template = _ERROR_MESSAGES.get(result.error_code, _FALLBACK_ERROR_MESSAGE)
    return _(template)


def _icon_path() -> Path | None:
    if _SYSTEM_ICON_PATH.is_file():
        return _SYSTEM_ICON_PATH
    if _REPO_ICON_PATH.is_file():
        return _REPO_ICON_PATH
    return None


def _default_etc_dir() -> Path:
    override = os.environ.get("AOSVER_ETC_DIR", "").strip()
    return Path(override) if override else SYSTEM_ETC_DIR


def _print_cli_status(etc_dir: Path, *, as_json: bool) -> int:
    status = read_system_license(etc_dir)
    overview = collect_system_overview()
    if as_json:
        payload: dict[str, object] = {
            "state": status.state.value,
            "licensed": status.licensed,
            "is_pro_edition": status.is_pro_edition,
            "has_saved_code": status.has_saved_code,
            "hardware_mismatch": status.hardware_mismatch,
            "os_version": overview.os_version,
            "kernel": overview.kernel,
            "hardware_model": overview.hardware_model,
        }
        if status.envelope is not None:
            payload.update({
                "product_edition": status.envelope.product_edition,
                "license_id": status.envelope.license_id,
                "license_code_suffix": status.envelope.license_code_suffix,
                "short_device_id": status.envelope.short_device_id,
                "activated_at": status.envelope.activated_at,
                "expires_at": status.envelope.expires_at,
                "license_type": status.envelope.license_type,
                "is_preview": status.envelope.is_preview,
                "permanent_display": status.envelope.is_permanent_display(),
            })
        print(json.dumps(payload, indent=2))
        return 0

    if status.state is SystemLicenseState.PRO_ACTIVATED and status.envelope:
        env = status.envelope
        if env.is_permanent_display():
            print("AnduinOS 2 Pro — Activated (Permanent Offline License)")
        elif env.is_preview:
            print(f"AnduinOS 2 Pro (Preview) — {format_expiration_display(env)}")
        else:
            print(f"AnduinOS 2 Pro — Activated ({format_expiration_display(env)})")
        print(f"License: {format_masked_code(env.license_code_suffix)}")
        print(f"Device ID: {env.short_device_id}")
        print(f"Activated: {format_activated_timestamp(env.activated_at)}")
        print(f"Valid Until: {format_expiration_display(env)}")
    elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
        print("AnduinOS 2 Pro — Not Activated (Activation Code Saved)")
    elif status.state is SystemLicenseState.PRO_UNACTIVATED:
        print("AnduinOS 2 Pro — Not Activated (Valid License Required)")
    else:
        print("AnduinOS 2")
    print(f"Version: {overview.os_version}")
    print(f"Kernel: {overview.kernel}")
    print(f"Hardware: {overview.hardware_model}")
    return 0


def _build_gtk_app():
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    _CSS = """
    .aosver-brand {
        font-size: 32px;
        font-weight: 700;
        letter-spacing: -0.6px;
    }
    .aosver-pro-word {
        font-size: 30px;
        font-weight: 300;
        color: @accent_color;
        letter-spacing: -0.3px;
    }
    .aosver-pill {
        border-radius: 999px;
        padding: 3px 10px;
        font-size: 11px;
        font-weight: 700;
    }
    .aosver-pill-success {
        background: alpha(@success_color, 0.16);
        color: @success_color;
    }
    .aosver-pill-accent {
        background: alpha(@accent_color, 0.16);
        color: @accent_color;
    }
    .aosver-pill-warning {
        background: alpha(@warning_color, 0.18);
        color: @warning_color;
    }
    .aosver-meta-bar {
        background: alpha(@window_fg_color, 0.045);
        border: 1px solid alpha(@window_fg_color, 0.08);
        border-radius: 10px;
        padding: 7px 12px;
    }
    .aosver-meta-key {
        font-size: 11px;
        opacity: 0.65;
    }
    .aosver-meta-val {
        font-size: 12.5px;
        font-weight: 600;
    }
    .aosver-section-title {
        font-size: 11px;
        font-weight: 700;
        opacity: 0.68;
        letter-spacing: 0.03em;
    }
    .aosver-entitlement-tile {
        background: alpha(@window_fg_color, 0.045);
        border: 1px solid alpha(@window_fg_color, 0.08);
        border-radius: 10px;
        padding: 6px 10px;
    }
    .aosver-entitlement-title {
        font-size: 12.5px;
        font-weight: 600;
    }
    .aosver-entitlement-sub {
        font-size: 11px;
        opacity: 0.72;
    }
    .aosver-entitlement-warn {
        font-size: 11px;
        color: @warning_color;
    }
    .aosver-entitlement-btn {
        min-height: 24px;
        padding: 1px 9px;
        font-size: 11.5px;
    }
    .aosver-code-entry {
        font-family: monospace;
        font-size: 15px;
        letter-spacing: 0.06em;
    }
    .aosver-privacy-box {
        background: alpha(@window_fg_color, 0.045);
        border: 1px solid alpha(@window_fg_color, 0.08);
        border-radius: 10px;
        padding: 12px 14px;
    }
    .aosver-status-error {
        background: alpha(@error_color, 0.10);
        border: 1px solid alpha(@error_color, 0.28);
        border-radius: 10px;
        padding: 10px 12px;
        color: @error_color;
    }
    .aosver-status-success {
        background: alpha(@success_color, 0.10);
        border: 1px solid alpha(@success_color, 0.28);
        border-radius: 10px;
        padding: 10px 12px;
        color: @success_color;
    }
    """

    def _install_css() -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _open_url(window: Gtk.Window, url: str) -> None:
        try:
            Gtk.show_uri(window, url, Gdk.CURRENT_TIME)
        except Exception:
            pass

    def _default_launch_app(argv: Sequence[str]) -> bool:
        try:
            subprocess.Popen(
                list(argv),
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            return False

    def _make_pill(text: str, css_class: str) -> Gtk.Label:
        label = Gtk.Label(label=text)
        label.add_css_class("aosver-pill")
        label.add_css_class(css_class)
        label.set_valign(Gtk.Align.CENTER)
        return label

    def _make_logo(pixel_size: int = 48) -> Gtk.Widget:
        logo_path = _icon_path()
        if logo_path is not None:
            img = Gtk.Image.new_from_file(str(logo_path))
            img.set_pixel_size(pixel_size)
            img.set_valign(Gtk.Align.CENTER)
            return img
        img = Gtk.Image.new_from_icon_name("computer-symbolic")
        img.set_pixel_size(pixel_size)
        return img

    class ActivationForm(Gtk.Box):
        """Reusable online activation widget with X-Plane 12 style privacy consent."""

        def __init__(
            self,
            *,
            parent_window: Gtk.Window,
            on_activated: Callable[[ActivationResult], None],
            on_cancel: Callable[[], None] | None = None,
            activate_code_fn: Callable[[str], ActivationResult] = activate_code_privileged,
            activate_saved_fn: Callable[[], ActivationResult] = activate_saved_privileged,
            button_label: str,
            saved_code_mode: bool = False,
            show_purchase_link: bool = False,
        ) -> None:
            super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self._parent_window = parent_window
            self._on_activated = on_activated
            self._on_cancel = on_cancel
            self._activate_code_fn = activate_code_fn
            self._activate_saved_fn = activate_saved_fn
            self._saved_code_mode = saved_code_mode
            self._use_different_code = False
            self._busy = False
            self._formatting = False

            # Optional saved-code notice (State 2)
            self.saved_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                valign=Gtk.Align.CENTER,
            )
            self.saved_box.add_css_class("aosver-meta-bar")
            saved_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
            saved_icon.set_pixel_size(18)
            saved_icon.add_css_class("success")
            self.saved_box.append(saved_icon)
            saved_note = Gtk.Label(
                label=_(
                    "Your activation code from installation is already saved on this device."
                ),
                xalign=0,
                wrap=True,
                hexpand=True,
            )
            saved_note.add_css_class("caption")
            self.saved_box.append(saved_note)
            self.different_code_button = Gtk.Button(
                label=_("Use another code"),
                valign=Gtk.Align.CENTER,
            )
            self.different_code_button.add_css_class("flat")
            self.different_code_button.connect("clicked", self._toggle_different_code)
            self.saved_box.append(self.different_code_button)
            self.saved_box.set_visible(saved_code_mode)
            self.append(self.saved_box)

            # Code entry box (always visible in States 1 & 3, toggled in State 2)
            self.code_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            code_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            code_label = Gtk.Label(
                label=_("Activation Code"),
                xalign=0,
                hexpand=True,
            )
            code_label.add_css_class("heading")
            code_header.append(code_label)
            if show_purchase_link:
                buy_link = Gtk.Button(label=_("Purchase a license"))
                buy_link.add_css_class("flat")
                buy_link.add_css_class("accent")
                buy_link.connect(
                    "clicked", lambda _b: _open_url(self._parent_window, PURCHASE_URL)
                )
                code_header.append(buy_link)
            self.code_box.append(code_header)

            self.code_entry = Gtk.Entry(
                placeholder_text="XXXXX-XXXXX-XXXXX-XXXXX",
                hexpand=True,
            )
            self.code_entry.add_css_class("aosver-code-entry")
            self.code_entry.connect("changed", self._on_code_changed)
            self.code_entry.connect("activate", lambda _e: self._start_activation())
            self.code_box.append(self.code_entry)
            self.code_box.set_visible(not saved_code_mode)
            self.append(self.code_box)

            # X-Plane 12 style transparent privacy disclosure (unchecked by default!)
            privacy_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            privacy_box.add_css_class("aosver-privacy-box")
            privacy_title = Gtk.Label(
                label=_("Online Activation & Privacy"),
                xalign=0,
            )
            privacy_title.add_css_class("heading")
            privacy_box.append(privacy_title)

            privacy_body = Gtk.Label(
                label=_(PRIVACY_DISCLOSURE_TEXT),
                xalign=0,
                wrap=True,
            )
            privacy_body.add_css_class("caption")
            privacy_body.add_css_class("dim-label")
            privacy_box.append(privacy_body)

            self.consent_check = Gtk.CheckButton()
            consent_label = Gtk.Label(
                label=_(PRIVACY_CONSENT_LABEL),
                xalign=0,
                wrap=True,
            )
            self.consent_check.set_child(consent_label)
            self.consent_check.set_active(False)
            self.consent_check.connect("toggled", lambda _b: self._sync_button_state())
            privacy_box.append(self.consent_check)
            self.append(privacy_box)

            # Inline status / error box
            self.status_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=8,
            )
            self.status_box.set_visible(False)
            self.status_label = Gtk.Label(xalign=0, wrap=True, hexpand=True)
            self.status_box.append(self.status_label)
            self.append(self.status_box)

            # Horizontal action bar at bottom of dialog
            action_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                margin_top=4,
            )
            self.spinner = Gtk.Spinner()
            self.spinner.set_visible(False)
            action_row.append(self.spinner)
            action_row.append(Gtk.Box(hexpand=True))

            if on_cancel is not None:
                self.cancel_button = Gtk.Button(label=_("Cancel"))
                self.cancel_button.connect("clicked", lambda _b: on_cancel())
                action_row.append(self.cancel_button)
            else:
                self.cancel_button = None

            self.activate_button = Gtk.Button(label=button_label)
            self.activate_button.add_css_class("suggested-action")
            self.activate_button.connect("clicked", lambda _b: self._start_activation())
            action_row.append(self.activate_button)
            self.append(action_row)

            self._sync_button_state()

        def _toggle_different_code(self, _btn: Gtk.Button) -> None:
            self._use_different_code = not self._use_different_code
            self.code_box.set_visible(self._use_different_code)
            if self._use_different_code:
                self.different_code_button.set_label(_("Use saved code"))
                self.code_entry.grab_focus()
            else:
                self.different_code_button.set_label(_("Use another code"))
            self._sync_button_state()

        def _on_code_changed(self, entry: Gtk.Entry) -> None:
            if self._formatting:
                return
            raw = entry.get_text()
            formatted = format_code_partial(raw)
            if formatted != raw:
                self._formatting = True
                entry.set_text(formatted)
                entry.set_position(len(formatted))
                self._formatting = False
            self._clear_status()
            self._sync_button_state()

        def _using_saved_code(self) -> bool:
            return self._saved_code_mode and not self._use_different_code

        def _sync_button_state(self) -> None:
            if self._busy:
                self.activate_button.set_sensitive(False)
                return
            consented = self.consent_check.get_active()
            if self._using_saved_code():
                ready = consented
            else:
                ready = consented and try_normalize_code(self.code_entry.get_text()) is not None
            self.activate_button.set_sensitive(ready)

        def _clear_status(self) -> None:
            self.status_box.set_visible(False)
            self.status_box.remove_css_class("aosver-status-error")
            self.status_box.remove_css_class("aosver-status-success")

        def _show_error(self, message: str) -> None:
            self._clear_status()
            self.status_box.add_css_class("aosver-status-error")
            self.status_label.set_label(message)
            self.status_box.set_visible(True)

        def _show_success(self, message: str) -> None:
            self._clear_status()
            self.status_box.add_css_class("aosver-status-success")
            self.status_label.set_label(message)
            self.status_box.set_visible(True)

        def _set_busy(self, busy: bool) -> None:
            self._busy = busy
            self.code_entry.set_sensitive(not busy)
            self.consent_check.set_sensitive(not busy)
            self.different_code_button.set_sensitive(not busy)
            if self.cancel_button is not None:
                self.cancel_button.set_sensitive(not busy)
            self.spinner.set_visible(busy)
            if busy:
                self.spinner.start()
            else:
                self.spinner.stop()
            self._sync_button_state()

        def _start_activation(self) -> None:
            if self._busy or not self.activate_button.get_sensitive():
                return
            use_saved = self._using_saved_code()
            normalized = "" if use_saved else (try_normalize_code(self.code_entry.get_text()) or "")
            if not use_saved and not normalized:
                self._show_error(_(_ERROR_MESSAGES["INVALID_FORMAT"]))
                return
            self._clear_status()
            self._set_busy(True)

            def _worker() -> None:
                try:
                    if use_saved:
                        result = self._activate_saved_fn()
                    else:
                        result = self._activate_code_fn(format_code(normalized))
                except Exception as exc:
                    result = ActivationResult(
                        outcome=ActivationOutcome.NETWORK_ERROR,
                        granted=False,
                        error_code="NETWORK_UNREACHABLE",
                        server_message=str(exc),
                    )
                GLib.idle_add(self._finish_activation, result)

            threading.Thread(target=_worker, daemon=True).start()

        def _finish_activation(self, result: ActivationResult) -> bool:
            self._set_busy(False)
            if result.granted and result.outcome is ActivationOutcome.ONLINE_ACTIVATED:
                self._show_success(_("AnduinOS 2 Pro is now permanently activated on this device."))
                self._on_activated(result)
            else:
                self._show_error(aosver_error_message(result))
                if result.error_code == "NO_SAVED_CODE" and self._saved_code_mode:
                    self._use_different_code = True
                    self.code_box.set_visible(True)
                    self.saved_box.set_visible(False)
                    self._sync_button_state()
            return False

    class ActivationDialog(Adw.Window):
        """Focused modal dialog for online Pro activation or Community -> Pro upgrade."""

        def __init__(
            self,
            parent: Gtk.Window,
            *,
            title: str,
            button_label: str,
            saved_code_mode: bool,
            show_purchase_link: bool,
            on_activated: Callable[[ActivationResult], None],
            activate_code_fn: Callable[[str], ActivationResult],
            activate_saved_fn: Callable[[], ActivationResult],
        ) -> None:
            super().__init__(
                transient_for=parent,
                modal=True,
                title=title,
                default_width=520,
                resizable=False,
            )
            toolbar = Adw.ToolbarView()
            self.set_content(toolbar)
            header = Adw.HeaderBar()
            header.set_title_widget(Adw.WindowTitle.new(title, ""))
            toolbar.add_top_bar(header)

            body = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
                margin_start=24,
                margin_end=24,
                margin_top=14,
                margin_bottom=20,
            )
            self.activation_form = ActivationForm(
                parent_window=self,
                on_activated=self._handle_activated,
                on_cancel=self.close,
                activate_code_fn=activate_code_fn,
                activate_saved_fn=activate_saved_fn,
                button_label=button_label,
                saved_code_mode=saved_code_mode,
                show_purchase_link=show_purchase_link,
            )
            self._on_activated_cb = on_activated
            body.append(self.activation_form)
            toolbar.set_content(body)

        def _handle_activated(self, result: ActivationResult) -> None:
            self._on_activated_cb(result)
            self.close()

    class AboutAnduinOSWindow(Adw.ApplicationWindow):
        """Compact horizontal ``winver``-style About AnduinOS window (`aosver`)."""

        def __init__(
            self,
            app: Adw.Application,
            *,
            etc_dir: Path | None = None,
            status_reader: Callable[[], LicenseStatus] | None = None,
            overview_reader: Callable[[], SystemOverview] | None = None,
            entitlements_reader: Callable[[], ProEntitlements] | None = None,
            activate_code_fn: Callable[[str], ActivationResult] = activate_code_privileged,
            activate_saved_fn: Callable[[], ActivationResult] = activate_saved_privileged,
            install_package_fn: Callable[[str], PackageInstallResult] = install_pro_package_privileged,
            launch_app_fn: Callable[[Sequence[str]], bool] | None = None,
        ) -> None:
            super().__init__(
                application=app,
                title=_("About AnduinOS"),
                default_width=640,
                default_height=340,
                resizable=False,
            )
            _install_css()
            self._etc_dir = etc_dir or _default_etc_dir()
            self._status_reader = status_reader or (
                lambda: read_system_license(self._etc_dir)
            )
            self._overview_reader = overview_reader or collect_system_overview
            self._entitlements_reader = entitlements_reader or detect_pro_entitlements
            self._activate_code_fn = activate_code_fn
            self._activate_saved_fn = activate_saved_fn
            self._install_package_fn = install_package_fn
            self._launch_app_fn = launch_app_fn or _default_launch_app
            self._active_dialog: ActivationDialog | None = None
            self._installing_pkg: str | None = None
            self.current_status: LicenseStatus | None = None
            self.current_entitlements: ProEntitlements | None = None

            # Public widget references for clean inspection & tests
            self.upgrade_button: Gtk.Button | None = None
            self.activate_button: Gtk.Button | None = None
            self.manage_button: Gtk.Button | None = None
            self.support_button: Gtk.Button | None = None
            self.learn_button: Gtk.Button | None = None
            self.ok_button: Gtk.Button | None = None
            self.entitlement_buttons: dict[str, Gtk.Button] = {}
            self._install_buttons: dict[str, tuple[Gtk.Button, Gtk.Spinner, str]] = {}

            self.toast_overlay = Adw.ToastOverlay()
            self.set_content(self.toast_overlay)

            toolbar = Adw.ToolbarView()
            self.toast_overlay.set_child(toolbar)

            header = Adw.HeaderBar()
            header.set_title_widget(Adw.WindowTitle.new(_("About AnduinOS"), ""))
            toolbar.add_top_bar(header)

            self.content_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=0,
            )
            clamp = Adw.Clamp(
                maximum_size=640,
                tightening_threshold=640,
                child=self.content_box,
            )
            toolbar.set_content(clamp)
            self.refresh()

        def _clear_content(self) -> None:
            self.set_default_widget(None)
            child = self.content_box.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                self.content_box.remove(child)
                child = nxt
            self.upgrade_button = None
            self.activate_button = None
            self.manage_button = None
            self.support_button = None
            self.learn_button = None
            self.ok_button = None
            self.entitlement_buttons = {}
            self._install_buttons = {}

        def open_activation_dialog(self) -> ActivationDialog:
            """Open the focused modal activation/upgrade dialog for the current state."""
            status = self.current_status or self._status_reader()
            if status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
                title = _("Activate AnduinOS 2 Pro")
                button_label = _("Activate Online")
                saved_code_mode = status.has_saved_code
                show_purchase_link = False
            elif status.state is SystemLicenseState.PRO_UNACTIVATED:
                title = _("Activate AnduinOS 2 Pro")
                button_label = _("Activate Online")
                saved_code_mode = False
                show_purchase_link = True
            else:
                title = _("Upgrade to AnduinOS 2 Pro")
                button_label = _("Activate & Upgrade")
                saved_code_mode = False
                show_purchase_link = True

            dialog = ActivationDialog(
                self,
                title=title,
                button_label=button_label,
                saved_code_mode=saved_code_mode,
                show_purchase_link=show_purchase_link,
                on_activated=self._handle_activated,
                activate_code_fn=self._activate_code_fn,
                activate_saved_fn=self._activate_saved_fn,
            )
            self._active_dialog = dialog
            dialog.present()
            return dialog

        def _copy_device_id(self, short_id: str) -> None:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(short_id)
                self.toast_overlay.add_toast(Adw.Toast(title=_("Device ID copied")))

        def _handle_activated(self, _result: ActivationResult) -> None:
            self.refresh()
            self.toast_overlay.add_toast(
                Adw.Toast(title=_("AnduinOS 2 Pro activated"))
            )

        def _launch_feature_app(self, argv: Sequence[str], feature_name: str) -> None:
            if not self._launch_app_fn(argv):
                self.toast_overlay.add_toast(
                    Adw.Toast(
                        title=_("Could not open {feature}.").format(feature=feature_name)
                    )
                )

        def _start_package_install(self, package: str, feature_name: str) -> None:
            if self._installing_pkg is not None:
                return
            self._installing_pkg = package
            for pkg_name, (btn, spinner, _fname) in self._install_buttons.items():
                btn.set_sensitive(False)
                if pkg_name == package:
                    btn.set_label(_("Installing…"))
                    spinner.set_visible(True)
                    spinner.start()

            def _worker() -> None:
                try:
                    result = self._install_package_fn(package)
                except Exception as exc:
                    result = PackageInstallResult(ok=False, package=package, error=str(exc))
                GLib.idle_add(self._finish_package_install, result, feature_name)

            threading.Thread(target=_worker, daemon=True).start()

        def _finish_package_install(
            self, result: PackageInstallResult, feature_name: str
        ) -> bool:
            self._installing_pkg = None
            if result.ok:
                self.refresh()
                self.toast_overlay.add_toast(
                    Adw.Toast(
                        title=_("{feature} installed").format(feature=feature_name)
                    )
                )
                return False

            for _pkg_name, (btn, spinner, _fname) in self._install_buttons.items():
                btn.set_sensitive(True)
                btn.set_label(_("Install…"))
                spinner.stop()
                spinner.set_visible(False)

            if result.cancelled:
                msg = _("Administrator authorization was cancelled.")
            else:
                msg = _(
                    "Could not install {feature}. Please check your internet connection."
                ).format(feature=feature_name)
            self.toast_overlay.add_toast(Adw.Toast(title=msg))
            return False

        def _build_entitlements_section(
            self, entitlements: ProEntitlements
        ) -> Gtk.Box:
            section = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=5,
                margin_top=2,
            )
            title = Gtk.Label(label=_("Pro Features"), xalign=0)
            title.add_css_class("aosver-section-title")
            section.append(title)

            grid = Gtk.Grid(
                column_spacing=8,
                row_spacing=8,
                column_homogeneous=True,
            )

            def _add_tile(
                col: int,
                row_idx: int,
                key: str,
                *,
                icon_name: str,
                icon_class: str,
                label: str,
                subtitle: str,
                subtitle_warning: bool = False,
                action_label: str | None = None,
                on_click: Callable[[], None] | None = None,
                install_package: str | None = None,
                flat_action: bool = True,
            ) -> None:
                tile = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=2,
                    hexpand=True,
                )
                tile.add_css_class("aosver-entitlement-tile")

                top_row = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=8,
                    valign=Gtk.Align.CENTER,
                )
                icon = Gtk.Image.new_from_icon_name(icon_name)
                icon.set_pixel_size(15)
                icon.add_css_class(icon_class)
                icon.set_valign(Gtk.Align.CENTER)
                top_row.append(icon)

                t_lbl = Gtk.Label(
                    label=label,
                    xalign=0,
                    hexpand=True,
                    wrap=True,
                    max_width_chars=24,
                )
                t_lbl.add_css_class("aosver-entitlement-title")
                top_row.append(t_lbl)
                tile.append(top_row)

                bottom_row = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=6,
                    valign=Gtk.Align.CENTER,
                    margin_start=23,
                )
                s_lbl = Gtk.Label(
                    label=subtitle,
                    xalign=0,
                    hexpand=True,
                    wrap=True,
                    max_width_chars=26,
                    valign=Gtk.Align.CENTER,
                )
                s_lbl.add_css_class(
                    "aosver-entitlement-warn" if subtitle_warning else "aosver-entitlement-sub"
                )
                bottom_row.append(s_lbl)

                if action_label and on_click is not None:
                    spinner: Gtk.Spinner | None = None
                    if install_package is not None:
                        spinner = Gtk.Spinner()
                        spinner.set_visible(False)
                        bottom_row.append(spinner)

                    btn = Gtk.Button(label=action_label, valign=Gtk.Align.CENTER)
                    btn.add_css_class("aosver-entitlement-btn")
                    if flat_action:
                        btn.add_css_class("flat")
                    btn.connect("clicked", lambda _b, cb=on_click: cb())
                    bottom_row.append(btn)
                    self.entitlement_buttons[key] = btn
                    if install_package is not None and spinner is not None:
                        self._install_buttons[install_package] = (btn, spinner, label)

                tile.append(bottom_row)
                grid.attach(tile, col, row_idx, 1, 1)

            wp_name = _("Exclusive Wallpapers")
            if entitlements.wallpapers_ready:
                _add_tile(
                    0,
                    0,
                    "wallpapers",
                    icon_name="object-select-symbolic",
                    icon_class="success",
                    label=wp_name,
                    subtitle=_("Installed"),
                    action_label=_("Open Settings"),
                    on_click=lambda: self._launch_feature_app(
                        ["gnome-control-center", "background"], wp_name
                    ),
                )
            else:
                _add_tile(
                    0,
                    0,
                    "wallpapers",
                    icon_name="window-close-symbolic",
                    icon_class="dim-label",
                    label=wp_name,
                    subtitle=_("Not installed"),
                    action_label=_("Install…"),
                    on_click=lambda: self._start_package_install(
                        "anduinos-wallpapers-pro", wp_name
                    ),
                    install_package="anduinos-wallpapers-pro",
                    flat_action=False,
                )

            upd_name = _("Offline Updater")
            if entitlements.offline_updater_installed:
                _add_tile(
                    1,
                    0,
                    "offline-updater",
                    icon_name="object-select-symbolic",
                    icon_class="success",
                    label=upd_name,
                    subtitle=_("Installed"),
                    action_label=_("Open"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-offline-updater"], upd_name
                    ),
                )
            else:
                _add_tile(
                    1,
                    0,
                    "offline-updater",
                    icon_name="window-close-symbolic",
                    icon_class="dim-label",
                    label=upd_name,
                    subtitle=_("Not installed"),
                    action_label=_("Install…"),
                    on_click=lambda: self._start_package_install(
                        "anduinos-offline-updater", upd_name
                    ),
                    install_package="anduinos-offline-updater",
                    flat_action=False,
                )

            rec_name = _("Recovery Environment")
            if entitlements.recovery_ready:
                _add_tile(
                    0,
                    1,
                    "recovery",
                    icon_name="object-select-symbolic",
                    icon_class="success",
                    label=rec_name,
                    subtitle=_("Ready"),
                    action_label=_("Manage…"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-driver-center", "--page", "recovery"], rec_name
                    ),
                )
            else:
                _add_tile(
                    0,
                    1,
                    "recovery",
                    icon_name="window-close-symbolic",
                    icon_class="dim-label",
                    label=rec_name,
                    subtitle=_("Not set up"),
                    action_label=_("Set Up…"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-driver-center", "--page", "recovery"], rec_name
                    ),
                    flat_action=False,
                )

            enc_name = _("Full-Disk Encryption")
            if entitlements.disk_encrypted:
                _add_tile(
                    1,
                    1,
                    "encryption",
                    icon_name="object-select-symbolic",
                    icon_class="success",
                    label=enc_name,
                    subtitle=_("Enabled"),
                    action_label=_("Manage…"),
                    on_click=lambda: self._launch_feature_app(
                        ["anduinos-driver-center", "--page", "encryption"], enc_name
                    ),
                )
            else:
                _add_tile(
                    1,
                    1,
                    "encryption",
                    icon_name="dialog-warning-symbolic",
                    icon_class="warning",
                    label=enc_name,
                    subtitle=_("Requires a fresh installation to configure"),
                    subtitle_warning=True,
                )

            section.append(grid)
            return section

        def refresh(self) -> None:
            """Re-read local license files (zero network calls) and rebuild UI."""
            self._clear_content()
            status = self._status_reader()
            overview = self._overview_reader()
            self.current_status = status

            # 1. Top Horizontal Brand Banner (winver style: Logo + Wordmark)
            banner = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=14,
                margin_start=28,
                margin_end=28,
                margin_top=8,
                margin_bottom=8,
                valign=Gtk.Align.CENTER,
            )
            banner.append(_make_logo(48))

            wordmark_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                hexpand=True,
                valign=Gtk.Align.CENTER,
            )
            brand = Gtk.Label(label=format_banner_brand(overview), xalign=0)
            brand.add_css_class("aosver-brand")
            wordmark_row.append(brand)

            if status.is_pro_edition or status.licensed:
                pro_word = Gtk.Label(label="Pro", xalign=0)
                pro_word.add_css_class("aosver-pro-word")
                wordmark_row.append(pro_word)

            banner.append(wordmark_row)

            if status.state is SystemLicenseState.PRO_ACTIVATED:
                if status.envelope and status.envelope.is_preview:
                    banner.append(_make_pill(_("Preview"), "aosver-pill-accent"))
                else:
                    banner.append(_make_pill(_("Activated"), "aosver-pill-success"))
            elif status.state in (
                SystemLicenseState.PRO_OFFLINE_UNSIGNED,
                SystemLicenseState.PRO_UNACTIVATED,
            ):
                banner.append(_make_pill(_("Not Activated"), "aosver-pill-warning"))

            self.content_box.append(banner)

            # 2. Classic Horizontal Divider
            sep = Gtk.Separator(
                orientation=Gtk.Orientation.HORIZONTAL,
                margin_start=28,
                margin_end=28,
            )
            self.content_box.append(sep)

            # 3. Indented Middle Info Block (winver typography)
            info = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=7,
                margin_start=30,
                margin_end=30,
                margin_top=10,
                margin_bottom=8,
                vexpand=True,
            )

            # OS version + kernel + hardware + copyright
            sys_block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            version_text = overview.os_version
            if (status.is_pro_edition or status.licensed) and "pro" not in version_text.lower():
                version_text = f"{version_text} · Pro"
            ver_label = Gtk.Label(label=version_text, xalign=0, wrap=True)
            ver_label.add_css_class("heading")
            sys_block.append(ver_label)

            hw_line = f"{overview.kernel}  ·  {overview.hardware_model}"
            hw_label = Gtk.Label(label=hw_line, xalign=0, wrap=True)
            hw_label.add_css_class("caption")
            hw_label.add_css_class("dim-label")
            sys_block.append(hw_label)

            copy_label = Gtk.Label(
                label=_("Copyright © AnduinOS Contributors. All rights reserved."),
                xalign=0,
                wrap=True,
                margin_top=2,
            )
            copy_label.add_css_class("caption")
            copy_label.add_css_class("dim-label")
            sys_block.append(copy_label)
            info.append(sys_block)

            # License state statement
            if status.state is SystemLicenseState.COMMUNITY:
                body_text = _(
                    "AnduinOS is free and open-source software, licensed under the GNU General Public License. Enjoy complete security updates, full system performance, and snapshot capabilities."
                )
            elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
                body_text = _(
                    "AnduinOS 2 Pro is installed on this device, and your activation code has been saved. Connect to the internet and activate online to unlock Disk Encryption and Recovery Environment."
                )
            elif status.state is SystemLicenseState.PRO_UNACTIVATED:
                if status.hardware_mismatch:
                    body_text = _(
                        "Major hardware changes were detected on this device. Visit licenses.anduinos.com to transfer your license, or activate online again with your activation code."
                    )
                else:
                    body_text = _(
                        "AnduinOS 2 Pro is installed on this device, but online activation has not been completed yet. Activate online to unlock Disk Encryption and Recovery Environment."
                    )
            else:
                env = status.envelope
                if env is not None and env.is_preview:
                    body_text = _(
                        "This device is running the AnduinOS 2 Pro Public Preview. Official support tickets are not included during preview. When the preview ends, this device returns to AnduinOS 2 while keeping everything you installed."
                    )
                elif env is not None and not env.is_permanent_display():
                    body_text = _(
                        "This copy of AnduinOS 2 Pro is activated on this device until {date}."
                    ).format(date=format_expiration_display(env))
                else:
                    body_text = _(
                        "This copy of AnduinOS 2 Pro is permanently activated on this device."
                    )

            license_label = Gtk.Label(
                label=body_text,
                xalign=0,
                wrap=True,
                width_chars=1,
                max_width_chars=62,
                margin_top=2,
            )
            info.append(license_label)

            # State 4 compact 2x2 license metadata grid (fits cleanly in 580px across all 28 locales)
            if status.state is SystemLicenseState.PRO_ACTIVATED and status.envelope:
                env = status.envelope
                meta_bar = Gtk.Grid(
                    column_spacing=24,
                    row_spacing=6,
                    margin_top=2,
                )
                meta_bar.add_css_class("aosver-meta-bar")

                def _meta_col(
                    key: str,
                    value: str,
                    *,
                    monospace: bool = False,
                    selectable: bool = False,
                ) -> Gtk.Box:
                    col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                    k_lbl = Gtk.Label(label=key, xalign=0)
                    k_lbl.add_css_class("aosver-meta-key")
                    v_lbl = Gtk.Label(label=value, xalign=0, selectable=selectable)
                    v_lbl.add_css_class("aosver-meta-val")
                    if monospace:
                        v_lbl.add_css_class("monospace")
                    col.append(k_lbl)
                    col.append(v_lbl)
                    return col

                meta_bar.attach(
                    _meta_col(
                        _("Activation Code"),
                        format_masked_code(env.license_code_suffix),
                        monospace=True,
                    ),
                    0,
                    0,
                    1,
                    1,
                )

                dev_box = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=4,
                    valign=Gtk.Align.CENTER,
                )
                dev_box.append(
                    _meta_col(_("Device ID"), env.short_device_id, monospace=True)
                )
                copy_btn = Gtk.Button(
                    icon_name="edit-copy-symbolic",
                    tooltip_text=_("Copy Device ID"),
                    valign=Gtk.Align.END,
                )
                copy_btn.add_css_class("flat")
                copy_btn.connect(
                    "clicked",
                    lambda _b, sid=env.short_device_id: self._copy_device_id(sid),
                )
                dev_box.append(copy_btn)
                meta_bar.attach(dev_box, 1, 0, 1, 1)

                meta_bar.attach(
                    _meta_col(
                        _("Activated On"),
                        format_activated_timestamp(env.activated_at),
                    ),
                    0,
                    1,
                    1,
                    1,
                )
                meta_bar.attach(
                    _meta_col(
                        _("Valid Until"),
                        format_expiration_display(env),
                    ),
                    1,
                    1,
                    1,
                    1,
                )
                info.append(meta_bar)

                entitlements = self._entitlements_reader()
                self.current_entitlements = entitlements
                info.append(self._build_entitlements_section(entitlements))
            else:
                self.current_entitlements = None

            self.content_box.append(info)

            # 4. Bottom Horizontal Button Bar (winver-style OK on right, actions on left)
            footer = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                margin_start=28,
                margin_end=28,
                margin_top=2,
                margin_bottom=14,
            )

            if status.state is SystemLicenseState.COMMUNITY:
                self.upgrade_button = Gtk.Button(label=_("Upgrade to Pro…"))
                self.upgrade_button.connect(
                    "clicked", lambda _b: self.open_activation_dialog()
                )
                footer.append(self.upgrade_button)

                self.learn_button = Gtk.Button(label=_("Learn More"))
                self.learn_button.add_css_class("flat")
                self.learn_button.connect(
                    "clicked", lambda _b: _open_url(self, PURCHASE_URL)
                )
                footer.append(self.learn_button)
            elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
                self.activate_button = Gtk.Button(label=_("Activate Online…"))
                self.activate_button.add_css_class("suggested-action")
                self.activate_button.connect(
                    "clicked", lambda _b: self.open_activation_dialog()
                )
                footer.append(self.activate_button)
            elif status.state is SystemLicenseState.PRO_UNACTIVATED:
                self.activate_button = Gtk.Button(label=_("Activate Pro…"))
                self.activate_button.add_css_class("suggested-action")
                self.activate_button.connect(
                    "clicked", lambda _b: self.open_activation_dialog()
                )
                footer.append(self.activate_button)

                self.manage_button = Gtk.Button(label=_("Manage Devices"))
                self.manage_button.add_css_class("flat")
                self.manage_button.connect(
                    "clicked", lambda _b: _open_url(self, PORTAL_MY_LICENSES_URL)
                )
                footer.append(self.manage_button)
            else:
                if status.envelope and status.envelope.is_preview:
                    self.activate_button = Gtk.Button(label=_("Activate Full Pro…"))
                    self.activate_button.connect(
                        "clicked", lambda _b: self.open_activation_dialog()
                    )
                    footer.append(self.activate_button)

                    self.learn_button = Gtk.Button(label=_("Learn More"))
                    self.learn_button.add_css_class("flat")
                    self.learn_button.connect(
                        "clicked", lambda _b: _open_url(self, PURCHASE_URL)
                    )
                    footer.append(self.learn_button)
                else:
                    self.manage_button = Gtk.Button(label=_("Manage Devices"))
                    self.manage_button.connect(
                        "clicked", lambda _b: _open_url(self, PORTAL_MY_LICENSES_URL)
                    )
                    footer.append(self.manage_button)

                    self.support_button = Gtk.Button(label=_("Official Support"))
                    self.support_button.add_css_class("flat")
                    self.support_button.connect(
                        "clicked", lambda _b: _open_url(self, PORTAL_MY_SUPPORT_URL)
                    )
                    footer.append(self.support_button)

            footer.append(Gtk.Box(hexpand=True))

            self.ok_button = Gtk.Button(label=_("OK"))
            self.ok_button.set_size_request(88, -1)
            if status.state in (
                SystemLicenseState.COMMUNITY,
                SystemLicenseState.PRO_ACTIVATED,
            ):
                self.ok_button.add_css_class("suggested-action")
            self.ok_button.connect("clicked", lambda _b: self.close())
            footer.append(self.ok_button)
            self.set_default_widget(self.ok_button)

            self.content_box.append(footer)
            if status.state is SystemLicenseState.PRO_ACTIVATED:
                self.set_default_size(640, -1)
            else:
                self.set_default_size(640, 340)
            self.ok_button.grab_focus()

    class AboutAnduinOSApplication(Adw.Application):
        def __init__(self, etc_dir: Path | None = None) -> None:
            super().__init__(
                application_id=APP_ID,
                flags=Gio.ApplicationFlags.FLAGS_NONE,
            )
            self._etc_dir = etc_dir
            self._window: AboutAnduinOSWindow | None = None

        def do_activate(self) -> None:
            Gtk.Window.set_default_icon_name(APP_ID)
            if self._window is None:
                self._window = AboutAnduinOSWindow(self, etc_dir=self._etc_dir)
            else:
                self._window.refresh()
            self._window.present()

    return AboutAnduinOSWindow, AboutAnduinOSApplication


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``aosver`` command."""
    parser = argparse.ArgumentParser(
        prog="aosver",
        description="About AnduinOS — view system version and manage AnduinOS 2 Pro activation.",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Print system & license status in the terminal without opening the window.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON status in the terminal without opening the window.",
    )
    parser.add_argument(
        "--etc-dir",
        type=Path,
        default=None,
        help="Override /etc/anduinos path (testing only).",
    )
    args = parser.parse_args(argv)
    etc_dir = args.etc_dir or _default_etc_dir()

    if args.cli or args.json:
        return _print_cli_status(etc_dir, as_json=args.json)

    try:
        _, app_cls = _build_gtk_app()
    except Exception as exc:
        print(f"aosver: could not start graphical interface ({exc}); falling back to CLI.", file=sys.stderr)
        return _print_cli_status(etc_dir, as_json=False)

    app = app_cls(etc_dir=etc_dir)
    return int(app.run([]))


if __name__ == "__main__":
    raise SystemExit(main())
