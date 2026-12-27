"""GTK4/Adwaita Displays tab UI for AnduinOS Driver Center."""

from __future__ import annotations

import gettext
from typing import Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk

from .displays import DisplayInfo, DisplaysState, open_display_settings

_ = gettext.gettext


def _escape(text: str) -> str:
    return GLib.markup_escape_text(text)


def _status_pill(text: str, css_class: str) -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.add_css_class("caption")
    label.add_css_class("status-pill")
    label.add_css_class(css_class)
    label.set_valign(Gtk.Align.CENTER)
    return label


def displays_navigation_tone(state: DisplaysState) -> str | None:
    if state.has_refresh_rate_warning:
        return "warning"
    return None


def displays_navigation_summary(state: DisplaysState) -> str:
    warnings = state.warning_displays
    if warnings:
        if len(warnings) == 1:
            d = warnings[0]
            return _("{current} (supports {maximum})").format(
                current=d.current_hz_label,
                maximum=d.max_hz_label,
            )
        return _("{count} displays below 75 Hz").format(count=len(warnings))
    if len(state.displays) == 1:
        d = state.displays[0]
        return f"{d.resolution_label} · {d.current_hz_label}"
    if state.displays:
        return _("{count} displays").format(count=len(state.displays))
    return _("No displays detected")


def displays_overview_description(state: DisplaysState) -> str:
    warnings = state.warning_displays
    if not warnings:
        return ""
    if len(warnings) == 1:
        d = warnings[0]
        return _(
            "{name} supports up to {maximum}, but is currently running at {current}. "
            "Open Display Settings to raise the refresh rate."
        ).format(
            name=d.display_name,
            maximum=d.max_hz_label,
            current=d.current_hz_label,
        )
    names = ", ".join(d.display_name for d in warnings)
    return _(
        "{count} high-refresh-rate displays ({names}) are currently running below 75 Hz. "
        "Open Display Settings to raise the refresh rate."
    ).format(count=len(warnings), names=names)


def _display_group(display: DisplayInfo) -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup()
    subtitle_parts: list[str] = []
    if display.product and display.product not in display.display_name:
        subtitle_parts.append(display.product)
    if display.connector:
        subtitle_parts.append(display.connector)
    if display.is_primary:
        subtitle_parts.append(_("Primary"))
    subtitle_parts.append(_("Built-in display") if display.is_builtin else _("External monitor"))
    group.set_title(_escape(display.display_name))
    group.set_description(_escape(" · ".join(subtitle_parts)))

    res_row = Adw.ActionRow(title=_escape(_("Resolution")))
    res_value = (
        f"{display.resolution_label} ({display.scale_label})"
        if abs(display.scale - 1.0) >= 0.01
        else display.resolution_label
    )
    res_label = Gtk.Label(label=res_value, valign=Gtk.Align.CENTER)
    res_label.add_css_class("dim-label")
    res_row.add_suffix(res_label)
    group.add(res_row)

    hz_row = Adw.ActionRow(title=_escape(_("Current Refresh Rate")))
    if display.refresh_rate_warning:
        hz_row.set_subtitle(
            _escape(
                _("Supports up to {maximum} at this resolution").format(
                    maximum=display.max_hz_label
                )
            )
        )
    hz_row.add_suffix(
        _status_pill(
            display.current_hz_label,
            "warning-pill" if display.refresh_rate_warning else "success-pill",
        )
    )
    group.add(hz_row)

    max_row = Adw.ActionRow(title=_escape(_("Maximum Supported Refresh Rate")))
    if len(display.supported_refresh_rates) > 1:
        max_row.set_subtitle(_escape(display.rates_summary_label))
    max_label = Gtk.Label(label=display.max_hz_label, valign=Gtk.Align.CENTER)
    max_label.add_css_class("dim-label")
    max_row.add_suffix(max_label)
    group.add(max_row)

    if display.vrr_supported:
        vrr_row = Adw.ActionRow(title=_escape(_("Variable Refresh Rate (VRR)")))
        if display.min_refresh_hz:
            vrr_row.set_subtitle(
                _escape(f"{display.min_refresh_hz}–{round(display.max_refresh_hz)} Hz")
            )
        vrr_row.add_suffix(_status_pill(_("Supported"), "installed-pill"))
        group.add(vrr_row)

    if display.hdr_supported:
        hdr_row = Adw.ActionRow(title=_escape(_("High Dynamic Range (HDR)")))
        hdr_row.add_suffix(
            _status_pill(
                _("On") if display.hdr_enabled else _("Supported"),
                "success-pill" if display.hdr_enabled else "installed-pill",
            )
        )
        group.add(hdr_row)

    return group


def create_displays_page(window: Any, state: DisplaysState) -> Gtk.Widget:
    page, content = window._page_shell(
        _("Displays"),
        _(
            "Inspect connected monitors, refresh rates, and display capabilities. "
            "High-refresh-rate displays running below 75 Hz are highlighted here."
        ),
    )

    if not state.displays:
        empty = Adw.StatusPage(
            icon_name="video-display-symbolic",
            title=_("Displays"),
            description=_(
                "No active displays could be read from the desktop session. "
                "You can still configure monitors in GNOME Display Settings."
            ),
        )
        btn = Gtk.Button(label=_("Open Display Settings"))
        btn.add_css_class("pill")
        btn.set_halign(Gtk.Align.CENTER)
        btn.connect("clicked", lambda _b: open_display_settings())
        empty.set_child(btn)
        content.append(empty)
        return page

    if state.has_refresh_rate_warning:
        banner_group = Adw.PreferencesGroup()
        banner_row = Adw.ActionRow(
            title=_escape(_("Refresh rate may be set too low")),
            subtitle=_escape(displays_overview_description(state)),
        )
        warn_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        warn_icon.add_css_class("warning")
        banner_row.add_prefix(warn_icon)
        open_btn = Gtk.Button(label=_("Open Display Settings"), valign=Gtk.Align.CENTER)
        open_btn.add_css_class("suggested-action")
        open_btn.connect("clicked", lambda _b: open_display_settings())
        banner_row.add_suffix(open_btn)
        banner_group.add(banner_row)
        content.append(banner_group)

    for display in state.displays:
        content.append(_display_group(display))

    actions_group = Adw.PreferencesGroup()
    settings_row = Adw.ActionRow(
        title=_escape(_("GNOME Display Settings")),
        subtitle=_escape(
            _("Adjust resolution, refresh rate, scaling, HDR, and variable refresh rate (VRR).")
        ),
    )
    settings_btn = Gtk.Button(label=_("Open Display Settings"), valign=Gtk.Align.CENTER)
    settings_btn.connect("clicked", lambda _b: open_display_settings())
    settings_row.add_suffix(settings_btn)
    actions_group.add(settings_row)
    content.append(actions_group)

    return page
