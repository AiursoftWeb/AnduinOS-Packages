"""About AnduinOS (`aosver`) — GTK4/libadwaita system version & Pro activation tool.

Deliberately NOT listed in the Start Menu / application launcher.
Launched from Control Panel's top-right menu ("About AnduinOS") or via `aosver`.

Implements all 4 local states from ``architecture-blueprint-v1.md`` §3 & §4:
- State 1: AnduinOS (Community Edition) with Learn/Purchase + subtle in-place
  upgrade ("Already have an activation code? Activate AnduinOS 2 Pro").
- State 2: AnduinOS 2 Pro (Not Activated · Code Saved) with one-click online
  activation (reads ``license-unsigned.bin`` via ``pkexec``) + "Use a different
  activation code" escape hatch.
- State 3: AnduinOS 2 Pro (Not Activated · Valid License Required) with code
  entry, hardware-change guidance, and purchase link.
- State 4: AnduinOS 2 Pro (Activated · Permanent Offline License) with masked
  code suffix, activation date, copyable 8-char Short Device ID, and
  ``licenses.anduinos.com/MyLicenses`` device management link.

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
import sys
import threading
from typing import Callable

from .client import (
    ActivationOutcome,
    ActivationResult,
    activate_code_privileged,
    activate_saved_privileged,
)
from .code import format_code_partial, try_normalize_code
from .hardware import BoardModelIdentity, collect_board_model_identity
from .i18n import N_, _
from .protocol import (
    PORTAL_MY_LICENSES_URL,
    PORTAL_URL,
    PURCHASE_URL,
    SYSTEM_ETC_DIR,
)
from .state import (
    LicenseInstallError,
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
    return SystemOverview(
        os_name=os_name,
        os_version=pretty,
        kernel=kernel,
        hardware_model=board_info.motherboard_model,
    )


def format_activated_timestamp(raw_iso: str) -> str:
    """Format an ISO 8601 UTC activation timestamp for display."""
    text = (raw_iso or "").strip()
    if not text:
        return ""
    try:
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        parsed = datetime.fromisoformat(normalized)
        return parsed.strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return text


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
            })
        print(json.dumps(payload, indent=2))
        return 0

    if status.state is SystemLicenseState.PRO_ACTIVATED and status.envelope:
        print("AnduinOS 2 Pro — Activated (Permanent Offline License)")
        print(f"License: {format_masked_code(status.envelope.license_code_suffix)}")
        print(f"Device ID: {status.envelope.short_device_id}")
        print(f"Activated: {format_activated_timestamp(status.envelope.activated_at)}")
    elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
        print("AnduinOS 2 Pro — Not Activated (Activation Code Saved)")
    elif status.state is SystemLicenseState.PRO_UNACTIVATED:
        print("AnduinOS 2 Pro — Not Activated (Valid License Required)")
    else:
        print("AnduinOS — Community Edition")
    print(f"Version: {overview.os_version}")
    print(f"Kernel: {overview.kernel}")
    print(f"Hardware: {overview.hardware_model}")
    return 0


def _build_gtk_app():
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    _CSS = b"""
    .aosver-hero-title {
        font-size: 24px;
        font-weight: 800;
        letter-spacing: -0.02em;
    }
    .aosver-pill {
        border-radius: 999px;
        padding: 4px 12px;
        font-size: 12px;
        font-weight: 700;
    }
    .aosver-pill-community {
        background-color: alpha(@accent_bg_color, 0.14);
        color: @accent_color;
    }
    .aosver-pill-activated {
        background-color: alpha(@success_bg_color, 0.16);
        color: @success_color;
    }
    .aosver-pill-warning {
        background-color: alpha(@warning_bg_color, 0.18);
        color: @warning_color;
    }
    .aosver-privacy-box {
        background-color: alpha(@window_fg_color, 0.045);
        border: 1px solid alpha(@window_fg_color, 0.10);
        border-radius: 10px;
        padding: 12px 14px;
    }
    .aosver-notice-card {
        background-color: alpha(@warning_bg_color, 0.10);
        border: 1px solid alpha(@warning_color, 0.30);
        border-radius: 12px;
        padding: 14px 16px;
    }
    .aosver-code-entry {
        font-family: monospace;
        font-size: 15px;
        font-weight: 600;
        letter-spacing: 0.06em;
    }
    .aosver-device-id {
        font-family: monospace;
        font-weight: 700;
        letter-spacing: 0.06em;
    }
    """

    def _wire_code_entry(entry: Gtk.Entry) -> None:
        updating = {"active": False}

        def _on_changed(widget: Gtk.Entry) -> None:
            if updating["active"]:
                return
            raw = widget.get_text()
            formatted = format_code_partial(raw)
            if formatted != raw:
                updating["active"] = True
                widget.set_text(formatted)
                widget.set_position(-1)
                updating["active"] = False

        entry.connect("changed", _on_changed)

    class AboutAnduinOSWindow(Adw.ApplicationWindow):
        """Main window for `aosver` ("About AnduinOS")."""

        def __init__(
            self,
            app: Adw.Application,
            *,
            etc_dir: Path | None = None,
            status_reader: Callable[[], LicenseStatus] | None = None,
            overview_reader: Callable[[], SystemOverview] | None = None,
            code_activator: Callable[[str], ActivationResult] | None = None,
            saved_activator: Callable[[], ActivationResult] | None = None,
        ):
            super().__init__(application=app, title=_("About AnduinOS"))
            self.set_default_size(520, 680)
            self.set_size_request(440, 520)

            self._etc_dir = etc_dir or _default_etc_dir()
            self._status_reader = status_reader or (lambda: read_system_license(self._etc_dir))
            self._overview_reader = overview_reader or collect_system_overview
            self._code_activator = code_activator or (
                lambda code: activate_code_privileged(code, etc_dir=self._etc_dir)
            )
            self._saved_activator = saved_activator or (
                lambda: activate_saved_privileged(etc_dir=self._etc_dir)
            )
            self._busy = False
            self.current_status: LicenseStatus | None = None

            self._install_css()

            self.toast_overlay = Adw.ToastOverlay()
            self.set_content(self.toast_overlay)

            toolbar = Adw.ToolbarView()
            self.toast_overlay.set_child(toolbar)

            header = Adw.HeaderBar()
            header.set_title_widget(Adw.WindowTitle.new(_("About AnduinOS"), ""))
            toolbar.add_top_bar(header)

            scroll = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            )
            toolbar.set_content(scroll)

            clamp = Adw.Clamp(maximum_size=460, tightening_threshold=420)
            scroll.set_child(clamp)

            self.content_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=20,
                margin_top=22,
                margin_bottom=26,
                margin_start=20,
                margin_end=20,
            )
            clamp.set_child(self.content_box)

            self.refresh_view()

        def _install_css(self) -> None:
            provider = Gtk.CssProvider()
            provider.load_from_string(_CSS.decode("utf-8"))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display,
                    provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )

        def _clear_content(self) -> None:
            child = self.content_box.get_first_child()
            while child is not None:
                next_child = child.get_next_sibling()
                self.content_box.remove(child)
                child = next_child

        def _open_url(self, url: str) -> None:
            try:
                Gtk.show_uri(self, url, 0)
            except Exception:
                pass

        def _copy_to_clipboard(self, text: str, toast_text: str) -> None:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(text)
            self.toast_overlay.add_toast(Adw.Toast.new(toast_text))

        def refresh_view(self, *, success_banner: str | None = None) -> None:
            self._clear_content()
            status = self._status_reader()
            overview = self._overview_reader()
            self.current_status = status

            self._append_hero(status)
            if success_banner:
                banner_label = Gtk.Label(
                    label=success_banner,
                    xalign=0,
                    wrap=True,
                )
                banner_label.add_css_class("success")
                banner_label.add_css_class("heading")
                self.content_box.append(banner_label)

            self._append_system_details(status, overview)

            if status.state is SystemLicenseState.PRO_ACTIVATED:
                self._append_state_activated(status)
            elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
                self._append_state_offline_unsigned()
            elif status.state is SystemLicenseState.PRO_UNACTIVATED:
                self._append_state_unactivated(status)
            else:
                self._append_state_community()

            self._append_footer()

        def _append_hero(self, status: LicenseStatus) -> None:
            hero = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=10,
                halign=Gtk.Align.CENTER,
            )

            icon_file = _icon_path()
            if icon_file is not None:
                image = Gtk.Image.new_from_file(str(icon_file))
            else:
                image = Gtk.Image.new_from_icon_name("distributor-logo")
            image.set_pixel_size(68)
            hero.append(image)

            if status.is_pro_edition:
                edition_heading = _("AnduinOS 2 Pro")
            else:
                edition_heading = _("AnduinOS")
            title_label = Gtk.Label(label=edition_heading)
            title_label.add_css_class("aosver-hero-title")
            hero.append(title_label)

            if status.state is SystemLicenseState.PRO_ACTIVATED:
                pill_text = _("Activated · Permanent Offline License")
                pill_class = "aosver-pill-activated"
            elif status.state is SystemLicenseState.PRO_OFFLINE_UNSIGNED:
                pill_text = _("Not Activated · Code Saved")
                pill_class = "aosver-pill-warning"
            elif status.state is SystemLicenseState.PRO_UNACTIVATED:
                pill_text = _("Not Activated · Valid License Required")
                pill_class = "aosver-pill-warning"
            else:
                pill_text = _("Community Edition")
                pill_class = "aosver-pill-community"

            pill = Gtk.Label(label=pill_text, halign=Gtk.Align.CENTER)
            pill.add_css_class("aosver-pill")
            pill.add_css_class(pill_class)
            hero.append(pill)

            self.content_box.append(hero)

        def _append_system_details(
            self,
            status: LicenseStatus,
            overview: SystemOverview,
        ) -> None:
            group = Adw.PreferencesGroup(title=_("System Information"))

            edition_value = (
                _("AnduinOS 2 Pro") if status.is_pro_edition else _("AnduinOS Community")
            )
            for label, value in (
                (_("Edition"), edition_value),
                (_("OS Version"), overview.os_version),
                (_("Kernel"), overview.kernel),
                (_("Hardware"), overview.hardware_model),
            ):
                row = Adw.ActionRow(title=label, subtitle=value, use_markup=False)
                row.add_css_class("property")
                group.add(row)

            self.content_box.append(group)

        def _build_privacy_consent_block(
            self,
            on_toggled: Callable[[], None],
        ) -> tuple[Gtk.Box, Gtk.CheckButton]:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

            disclosure_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            disclosure_box.add_css_class("aosver-privacy-box")
            disclosure_title = Gtk.Label(
                label=_("Activation & Privacy Notice"),
                xalign=0,
            )
            disclosure_title.add_css_class("caption-heading")
            disclosure_body = Gtk.Label(
                label=_(PRIVACY_DISCLOSURE_TEXT),
                xalign=0,
                wrap=True,
            )
            disclosure_body.add_css_class("caption")
            disclosure_body.add_css_class("dim-label")
            disclosure_box.append(disclosure_title)
            disclosure_box.append(disclosure_body)
            box.append(disclosure_box)

            consent_check = Gtk.CheckButton()
            consent_label = Gtk.Label(
                label=_(PRIVACY_CONSENT_LABEL),
                xalign=0,
                wrap=True,
            )
            consent_check.set_child(consent_label)
            consent_check.set_active(False)
            consent_check.connect("toggled", lambda _btn: on_toggled())
            box.append(consent_check)
            return box, consent_check

        def _build_code_activation_form(
            self,
            *,
            button_label: str,
            honest_luks_note: bool = False,
            show_purchase_button: bool = False,
        ) -> Gtk.Box:
            form = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
                margin_top=8,
                margin_bottom=8,
                margin_start=4,
                margin_end=4,
            )

            if honest_luks_note:
                note = Gtk.Label(
                    label=_(
                        "Pro features and official support activate immediately after online activation. Full-disk encryption requires enabling it during a fresh installation."
                    ),
                    xalign=0,
                    wrap=True,
                )
                note.add_css_class("caption")
                note.add_css_class("dim-label")
                form.append(note)

            code_label = Gtk.Label(label=_("Activation code"), xalign=0)
            code_label.add_css_class("heading")
            form.append(code_label)

            entry = Gtk.Entry(
                placeholder_text="XXXXX-XXXXX-XXXXX-XXXXX",
                max_length=23,
            )
            entry.add_css_class("aosver-code-entry")
            _wire_code_entry(entry)
            form.append(entry)

            error_label = Gtk.Label(xalign=0, wrap=True, visible=False)
            error_label.add_css_class("error")

            manage_btn = Gtk.Button(
                label=_("Manage Devices on licenses.anduinos.com"),
                halign=Gtk.Align.START,
                visible=False,
            )
            manage_btn.add_css_class("link")
            manage_btn.connect("clicked", lambda _b: self._open_url(PORTAL_MY_LICENSES_URL))

            activate_btn = Gtk.Button(label=button_label)
            activate_btn.add_css_class("suggested-action")
            activate_btn.add_css_class("pill")

            spinner = Gtk.Spinner(spinning=False, visible=False)

            def _update_sensitivity() -> None:
                valid = try_normalize_code(entry.get_text()) is not None
                consented = consent_check.get_active()
                activate_btn.set_sensitive((not self._busy) and valid and consented)
                entry.set_sensitive(not self._busy)
                consent_check.set_sensitive(not self._busy)

            privacy_box, consent_check = self._build_privacy_consent_block(_update_sensitivity)
            form.append(privacy_box)
            form.append(error_label)
            form.append(manage_btn)

            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            actions.append(activate_btn)
            actions.append(spinner)
            if show_purchase_button:
                purchase_btn = Gtk.Button(label=_("Purchase AnduinOS 2 Pro"))
                purchase_btn.connect("clicked", lambda _b: self._open_url(PURCHASE_URL))
                actions.append(purchase_btn)
            form.append(actions)

            def _on_activate(_widget) -> None:
                if self._busy:
                    return
                code = entry.get_text().strip()
                if try_normalize_code(code) is None or not consent_check.get_active():
                    return
                self._busy = True
                error_label.set_visible(False)
                manage_btn.set_visible(False)
                spinner.set_visible(True)
                spinner.start()
                _update_sensitivity()

                def _worker() -> None:
                    try:
                        res = self._code_activator(code)
                        err_msg = None
                    except LicenseInstallError as exc:
                        res = None
                        err_msg = str(exc)
                    except Exception as exc:
                        res = None
                        err_msg = str(exc)
                    GLib.idle_add(_finish, res, err_msg)

                def _finish(res: ActivationResult | None, err_msg: str | None) -> bool:
                    self._busy = False
                    spinner.stop()
                    spinner.set_visible(False)
                    if res is not None and res.granted:
                        self.refresh_view(
                            success_banner=_("AnduinOS 2 Pro is now permanently activated on this device.")
                        )
                        return GLib.SOURCE_REMOVE
                    if err_msg:
                        error_label.set_text(err_msg)
                    elif res is not None:
                        error_label.set_text(aosver_error_message(res))
                        if res.error_code == "ACTIVE_LIMIT_REACHED":
                            manage_btn.set_visible(True)
                    else:
                        error_label.set_text(_(_FALLBACK_ERROR_MESSAGE))
                    error_label.set_visible(True)
                    _update_sensitivity()
                    return GLib.SOURCE_REMOVE

                threading.Thread(target=_worker, daemon=True).start()

            entry.connect("changed", lambda _e: _update_sensitivity())
            entry.connect("activate", _on_activate)
            activate_btn.connect("clicked", _on_activate)
            _update_sensitivity()

            # Attach references for automated GUI tests
            form.code_entry = entry  # type: ignore[attr-defined]
            form.consent_check = consent_check  # type: ignore[attr-defined]
            form.activate_button = activate_btn  # type: ignore[attr-defined]
            form.error_label = error_label  # type: ignore[attr-defined]
            return form

        def _append_state_community(self) -> None:
            pro_group = Adw.PreferencesGroup(title=_("Upgrade to AnduinOS 2 Pro"))

            promo_row = Adw.ActionRow(
                title=_("Unlock Pro capabilities"),
                subtitle=_(
                    "Full-disk encryption, emergency recovery environment, and 1 year of official priority support."
                ),
            )
            buy_btn = Gtk.Button(
                label=_("Learn More & Purchase"),
                valign=Gtk.Align.CENTER,
            )
            buy_btn.add_css_class("suggested-action")
            buy_btn.connect("clicked", lambda _b: self._open_url(PURCHASE_URL))
            promo_row.add_suffix(buy_btn)
            pro_group.add(promo_row)

            expander = Adw.ExpanderRow(
                title=_("Already have an activation code?"),
                subtitle=_("Activate AnduinOS 2 Pro on this computer"),
            )
            form = self._build_code_activation_form(
                button_label=_("Activate AnduinOS 2 Pro"),
                honest_luks_note=True,
                show_purchase_button=False,
            )
            wrapper = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                margin_top=6,
                margin_bottom=10,
                margin_start=12,
                margin_end=12,
            )
            wrapper.append(form)
            expander.add_row(wrapper)
            pro_group.add(expander)

            self.community_expander = expander
            self.activation_form = form
            self.content_box.append(pro_group)

        def _append_state_offline_unsigned(self) -> None:
            notice = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            notice.add_css_class("aosver-notice-card")
            n_title = Gtk.Label(
                label=_("Activation code saved from offline installation"),
                xalign=0,
                wrap=True,
            )
            n_title.add_css_class("heading")
            n_body = Gtk.Label(
                label=_(
                    "This computer was installed offline with AnduinOS 2 Pro. Connect to the internet and activate online to unlock Pro management features. Your saved code will be used automatically."
                ),
                xalign=0,
                wrap=True,
            )
            n_body.add_css_class("dim-label")
            notice.append(n_title)
            notice.append(n_body)
            self.content_box.append(notice)

            error_label = Gtk.Label(xalign=0, wrap=True, visible=False)
            error_label.add_css_class("error")

            manage_btn = Gtk.Button(
                label=_("Manage Devices on licenses.anduinos.com"),
                halign=Gtk.Align.START,
                visible=False,
            )
            manage_btn.add_css_class("link")
            manage_btn.connect("clicked", lambda _b: self._open_url(PORTAL_MY_LICENSES_URL))

            activate_saved_btn = Gtk.Button(label=_("Activate Online Now"))
            activate_saved_btn.add_css_class("suggested-action")
            activate_saved_btn.add_css_class("pill")

            spinner = Gtk.Spinner(spinning=False, visible=False)

            def _update_saved_sensitivity() -> None:
                activate_saved_btn.set_sensitive((not self._busy) and consent_check.get_active())
                consent_check.set_sensitive(not self._busy)

            privacy_box, consent_check = self._build_privacy_consent_block(_update_saved_sensitivity)
            self.content_box.append(privacy_box)
            self.content_box.append(error_label)
            self.content_box.append(manage_btn)

            btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            btn_row.append(activate_saved_btn)
            btn_row.append(spinner)
            self.content_box.append(btn_row)

            def _on_activate_saved(_button) -> None:
                if self._busy or not consent_check.get_active():
                    return
                self._busy = True
                error_label.set_visible(False)
                manage_btn.set_visible(False)
                spinner.set_visible(True)
                spinner.start()
                _update_saved_sensitivity()

                def _worker() -> None:
                    try:
                        res = self._saved_activator()
                        err_msg = None
                    except LicenseInstallError as exc:
                        res = None
                        err_msg = str(exc)
                    except Exception as exc:
                        res = None
                        err_msg = str(exc)
                    GLib.idle_add(_finish, res, err_msg)

                def _finish(res: ActivationResult | None, err_msg: str | None) -> bool:
                    self._busy = False
                    spinner.stop()
                    spinner.set_visible(False)
                    if res is not None and res.granted:
                        self.refresh_view(
                            success_banner=_("AnduinOS 2 Pro is now permanently activated on this device.")
                        )
                        return GLib.SOURCE_REMOVE
                    if err_msg:
                        error_label.set_text(err_msg)
                    elif res is not None:
                        error_label.set_text(aosver_error_message(res))
                        if res.error_code == "ACTIVE_LIMIT_REACHED":
                            manage_btn.set_visible(True)
                    else:
                        error_label.set_text(_(_FALLBACK_ERROR_MESSAGE))
                    error_label.set_visible(True)
                    _update_saved_sensitivity()
                    return GLib.SOURCE_REMOVE

                threading.Thread(target=_worker, daemon=True).start()

            activate_saved_btn.connect("clicked", _on_activate_saved)
            _update_saved_sensitivity()

            self.saved_consent_check = consent_check
            self.activate_saved_button = activate_saved_btn
            self.saved_error_label = error_label

            # Secondary escape hatch: switch to a different activation code.
            alt_group = Adw.PreferencesGroup()
            alt_expander = Adw.ExpanderRow(
                title=_("Use a different activation code"),
                subtitle=_("Replace the saved code and activate online"),
            )
            alt_form = self._build_code_activation_form(
                button_label=_("Activate with This Code"),
                honest_luks_note=False,
                show_purchase_button=False,
            )
            wrapper = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                margin_top=6,
                margin_bottom=10,
                margin_start=12,
                margin_end=12,
            )
            wrapper.append(alt_form)
            alt_expander.add_row(wrapper)
            alt_group.add(alt_expander)
            self.alt_code_expander = alt_expander
            self.activation_form = alt_form
            self.content_box.append(alt_group)

        def _append_state_unactivated(self, status: LicenseStatus) -> None:
            notice = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            notice.add_css_class("aosver-notice-card")
            n_title = Gtk.Label(
                label=_("Online activation required"),
                xalign=0,
                wrap=True,
            )
            n_title.add_css_class("heading")
            if status.hardware_mismatch:
                body_text = _(
                    "Your hardware configuration changed (for example, after replacing the motherboard). Please activate online again to bind this computer. Your files and system remain fully accessible."
                )
            else:
                body_text = _(
                    "No valid license was found for AnduinOS 2 Pro on this computer. Enter your activation code below to activate online. Your files and system remain fully accessible."
                )
            n_body = Gtk.Label(label=body_text, xalign=0, wrap=True)
            n_body.add_css_class("dim-label")
            notice.append(n_title)
            notice.append(n_body)
            self.content_box.append(notice)

            form = self._build_code_activation_form(
                button_label=_("Activate Online"),
                honest_luks_note=False,
                show_purchase_button=True,
            )
            self.activation_form = form
            self.content_box.append(form)

        def _append_state_activated(self, status: LicenseStatus) -> None:
            assert status.envelope is not None
            env = status.envelope

            lic_group = Adw.PreferencesGroup(title=GLib.markup_escape_text(_("License & Device")))

            status_row = Adw.ActionRow(
                title=_("Activation Status"),
                subtitle=_("Activated · Permanently valid offline"),
            )
            status_row.add_css_class("property")
            lic_group.add(status_row)

            code_row = Adw.ActionRow(
                title=_("Activation Code"),
                subtitle=format_masked_code(env.license_code_suffix),
            )
            code_row.add_css_class("property")
            lic_group.add(code_row)

            date_row = Adw.ActionRow(
                title=_("Activated On"),
                subtitle=format_activated_timestamp(env.activated_at),
            )
            date_row.add_css_class("property")
            lic_group.add(date_row)

            device_row = Adw.ActionRow(
                title=_("Device ID"),
                subtitle=_("Matches your device list at licenses.anduinos.com"),
            )
            device_id_label = Gtk.Label(label=env.short_device_id)
            device_id_label.add_css_class("aosver-device-id")
            copy_btn = Gtk.Button(
                icon_name="edit-copy-symbolic",
                tooltip_text=_("Copy Device ID"),
                valign=Gtk.Align.CENTER,
            )
            copy_btn.add_css_class("flat")
            copy_btn.connect(
                "clicked",
                lambda _b, did=env.short_device_id: self._copy_to_clipboard(
                    did, _("Device ID copied")
                ),
            )
            device_row.add_suffix(device_id_label)
            device_row.add_suffix(copy_btn)
            lic_group.add(device_row)

            portal_row = Adw.ActionRow(
                title=_("Manage Your Devices"),
                subtitle="licenses.anduinos.com/MyLicenses",
                activatable=True,
            )
            open_icon = Gtk.Image.new_from_icon_name("adw-external-link-symbolic")
            portal_row.add_suffix(open_icon)
            portal_row.connect("activated", lambda _r: self._open_url(PORTAL_MY_LICENSES_URL))
            lic_group.add(portal_row)

            self.device_id_label = device_id_label
            self.content_box.append(lic_group)

        def _append_footer(self) -> None:
            footer = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=12,
                halign=Gtk.Align.CENTER,
                margin_top=6,
            )
            copyright_label = Gtk.Label(label="© 2026 AIURSOFT LIMITED")
            copyright_label.add_css_class("caption")
            copyright_label.add_css_class("dim-label")
            footer.append(copyright_label)

            portal_link = Gtk.LinkButton.new_with_label(
                PORTAL_URL, "licenses.anduinos.com"
            )
            portal_link.add_css_class("caption")
            footer.append(portal_link)
            self.content_box.append(footer)

    class AboutAnduinOSApplication(Adw.Application):
        def __init__(self, *, etc_dir: Path | None = None):
            super().__init__(
                application_id=APP_ID,
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            self._etc_dir = etc_dir

        def do_activate(self) -> None:
            window = self.get_active_window()
            if window is None:
                window = AboutAnduinOSWindow(self, etc_dir=self._etc_dir)
            window.present()

    return AboutAnduinOSWindow, AboutAnduinOSApplication


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="aosver",
        description="About AnduinOS — view OS version and manage AnduinOS 2 Pro activation.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print system version and license status as JSON without opening a window.",
    )
    parser.add_argument(
        "--text",
        action="store_true",
        help="Print system version and license status as plain text without opening a window.",
    )
    parser.add_argument(
        "--etc-dir",
        default="",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)
    etc_dir = Path(args.etc_dir) if args.etc_dir else _default_etc_dir()

    if args.json or args.text:
        return _print_cli_status(etc_dir, as_json=args.json)

    import gi

    gi.require_version("Adw", "1")
    from gi.repository import Adw

    Adw.init()
    _window_cls, app_cls = _build_gtk_app()
    app = app_cls(etc_dir=etc_dir)
    return app.run([sys.argv[0]])
