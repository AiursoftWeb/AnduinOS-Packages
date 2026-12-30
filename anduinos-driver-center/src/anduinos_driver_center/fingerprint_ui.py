"""GTK4/Adwaita page for fingerprint reader detection and support status."""

from __future__ import annotations

import gettext
from typing import Any

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .fingerprint import (
    LIBFPRINT_SUPPORTED_URL,
    LIBFPRINT_UNSUPPORTED_URL,
    FingerprintDevice,
    FingerprintState,
    driver_search_query,
    linux_hardware_url,
)

_ = gettext.gettext


def fingerprint_navigation_summary(state: FingerprintState) -> str:
    if state.has_supported:
        return _("Fingerprint support ready") if state.ready else _("Support needs attention")
    if state.has_unverified:
        return _("Support needs attention")
    if state.has_unsupported:
        return _("Unsupported hardware")
    return _("Not detected")


def fingerprint_navigation_tone(state: FingerprintState) -> str | None:
    if state.needs_attention:
        return "warning"
    return None


def _open_uri(window: Any, url: str) -> None:
    launcher = Gtk.UriLauncher.new(url)
    launcher.launch(window, None, None)


def _open_user_settings(window: Any) -> None:
    try:
        Gio.Subprocess.new(
            ["gnome-control-center", "system", "users"],
            Gio.SubprocessFlags.NONE,
        )
    except GLib.Error as error:
        if hasattr(window, "_toast"):
            window._toast(str(error))


def _copy_text(button: Gtk.Button, text: str) -> None:
    display = Gdk.Display.get_default()
    if display is not None:
        display.get_clipboard().set(text)
    original_label = _("Copy USB ID")
    button.set_label(_("Copied to clipboard"))

    def _restore() -> bool:
        button.set_label(original_label)
        return False

    GLib.timeout_add(2000, _restore)


def _service_subtitle(state: FingerprintState) -> str:
    if not state.service_unit_present:
        return _("Not installed")
    if state.service_state == "active":
        return _("Running")
    if state.service_state == "failed":
        return _("Failed")
    return _("Available (on-demand)")


def _escape(text: str) -> str:
    return GLib.markup_escape_text(text)


def _add_link_row(
    group: Adw.PreferencesGroup,
    window: Any,
    title: str,
    subtitle: str,
    url: str,
) -> None:
    row = Adw.ActionRow(title=_escape(title), subtitle=_escape(subtitle))
    row.set_activatable(True)
    icon = Gtk.Image.new_from_icon_name("adw-external-link-symbolic")
    icon.add_css_class("dim-label")
    row.add_suffix(icon)
    row.connect("activated", lambda _r, target=url: _open_uri(window, target))
    group.add(row)


def _copy_to_clipboard(window: Any, text: str) -> None:
    display = Gdk.Display.get_default()
    if display is not None:
        display.get_clipboard().set(text)
    if hasattr(window, "_toast"):
        window._toast(_("Copied to clipboard"))


def _add_copy_row(
    group: Adw.PreferencesGroup,
    window: Any,
    title: str,
    text: str,
) -> None:
    row = Adw.ActionRow(title=_escape(title), subtitle=_escape(text))
    row.set_activatable(True)
    icon = Gtk.Image.new_from_icon_name("edit-copy-symbolic")
    icon.add_css_class("dim-label")
    row.add_suffix(icon)
    row.connect("activated", lambda _r, value=text: _copy_to_clipboard(window, value))
    group.add(row)


def _build_unsupported_section(
    window: Any,
    content: Gtk.Box,
    devices: tuple[FingerprintDevice, ...],
) -> None:
    notice_group = Adw.PreferencesGroup(
        title=_escape(_("Unsupported Fingerprint Hardware")),
        description=_escape(_(
            "This fingerprint reader is not recognized by libfprint. Most unsupported "
            "sensors use a proprietary or encrypted protocol without an official Linux "
            "driver from the manufacturer — this is not caused by missing AnduinOS packages."
        )),
    )
    content.append(notice_group)

    for device in devices:
        subtitle_parts = [part for part in (device.manufacturer, device.usb_id) if part]
        row = Adw.ActionRow(
            title=_escape(device.name),
            subtitle=_escape(
                " · ".join(subtitle_parts) if subtitle_parts else _("Unsupported hardware")
            ),
        )
        if device.usb_id:
            copy_button = Gtk.Button(label=_("Copy USB ID"), valign=Gtk.Align.CENTER)
            copy_button.add_css_class("flat")
            copy_button.connect(
                "clicked",
                lambda btn, uid=device.usb_id: _copy_text(btn, uid),
            )
            row.add_suffix(copy_button)
        notice_group.add(row)

    guidance = Adw.PreferencesGroup(
        title=_escape(_("Options & References")),
        description=_escape(_(
            "You can continue using your password or an external USB fingerprint reader "
            "supported by libfprint. If you choose to investigate unofficial community or "
            "reverse-engineered drivers, proceed at your own risk — they may be unstable "
            "or fail to provide a reliable security barrier."
        )),
    )
    content.append(guidance)

    for device in devices:
        _add_copy_row(
            guidance,
            window,
            _("Copy Driver Search Terms"),
            driver_search_query(device),
        )
        hw_url = linux_hardware_url(device.usb_id) if device.usb_id else None
        if hw_url:
            _add_link_row(
                guidance,
                window,
                _("Linux Hardware Database"),
                f"usb:{device.usb_id}",
                hw_url,
            )

    _add_link_row(
        guidance,
        window,
        _("libfprint Unsupported Devices"),
        _("Upstream list of fingerprint sensors without official Linux drivers"),
        LIBFPRINT_UNSUPPORTED_URL,
    )
    _add_link_row(
        guidance,
        window,
        _("libfprint Supported Devices"),
        _("Upstream list of fingerprint readers supported out of the box"),
        LIBFPRINT_SUPPORTED_URL,
    )


def create_fingerprint_page(window: Any, state: FingerprintState) -> Gtk.Widget:
    page, content = window._page_shell(
        _("Fingerprint Reader"),
        _(
            "Inspect detected fingerprint hardware, required system packages, and "
            "upstream driver compatibility."
        ),
        "fingerprint.svg",
    )

    if state.has_supported or state.has_unverified:
        devices_group = Adw.PreferencesGroup(title=_("Detected Fingerprint Readers"))
        content.append(devices_group)
        for device in state.supported_devices:
            subtitle = device.usb_id if device.usb_id else _("Supported by libfprint")
            row = Adw.ActionRow(title=_escape(device.name), subtitle=_escape(subtitle))
            if state.ready:
                open_settings = Gtk.Button(
                    label=_("Open User Settings"),
                    valign=Gtk.Align.CENTER,
                )
                open_settings.add_css_class("suggested-action")
                open_settings.connect(
                    "clicked",
                    lambda _b: _open_user_settings(window),
                )
                row.add_suffix(open_settings)
            devices_group.add(row)
        for device in state.unverified_devices:
            subtitle_parts = [part for part in (device.manufacturer, device.usb_id) if part]
            row = Adw.ActionRow(
                title=_escape(device.name),
                subtitle=_escape(
                    " · ".join(subtitle_parts) if subtitle_parts else _("Support needs attention")
                ),
            )
            devices_group.add(row)

        packages_group = Adw.PreferencesGroup(title=_("Support packages"))
        content.append(packages_group)
        fp_action = (
            ["install-fingerprint"]
            if not state.packages_installed
            else ["repair-fingerprint"]
        )
        fp_action_label = (
            _("Install Fingerprint Support")
            if not state.packages_installed
            else _("Repair & Reinstall")
        )

        def repair_fingerprint(button: Gtk.Button) -> None:
            window._run_action(button, fp_action)

        for pkg in state.packages:
            window._add_state_row(
                packages_group,
                pkg.name,
                pkg.version if pkg.installed else _("Not installed"),
                pkg.installed,
                fp_action_label if not pkg.installed else None,
                repair_fingerprint if not pkg.installed else None,
            )

        runtime_group = Adw.PreferencesGroup(title=_("Runtime status"))
        content.append(runtime_group)
        window._add_state_row(
            runtime_group,
            _("Fingerprint service (fprintd)"),
            _service_subtitle(state),
            state.service_healthy,
            _("Repair & Reinstall") if not state.service_healthy else None,
            repair_fingerprint if not state.service_healthy else None,
        )

    if state.has_unsupported:
        _build_unsupported_section(window, content, state.unsupported_devices)

    return page
