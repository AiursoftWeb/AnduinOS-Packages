"""Consumer-friendly AnduinOS Pro activation UI for the installer."""

from __future__ import annotations

from pathlib import Path
import sys
import threading
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from i18n import _, N_

try:
    from anduinos_license import (
        ActivationOutcome,
        ActivationResult,
        PURCHASE_URL,
        activate_for_installer,
        format_code_partial,
        try_normalize_code,
    )
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[2] / "anduinos-license-client" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license import (
        ActivationOutcome,
        ActivationResult,
        PURCHASE_URL,
        activate_for_installer,
        format_code_partial,
        try_normalize_code,
    )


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
        "This activation code has reached its 7-device limit. Visit licenses.anduinos.com to remove an older device."
    ),
    "LIFETIME_LIMIT_REACHED": N_(
        "This activation code has reached its maximum number of device activations."
    ),
}

_FALLBACK_ERROR_MESSAGE = N_(
    "Activation could not be completed. Please check your code or visit licenses.anduinos.com."
)


def activation_error_message(result: ActivationResult, lang: str) -> str:
    """Return a clear, jargon-free error message for a rejected activation."""
    if result.outcome in (
        ActivationOutcome.INVALID_FORMAT,
        ActivationOutcome.NOT_IN_ARCHIVE,
    ):
        return _(_ERROR_MESSAGES["INVALID_CODE"], lang)
    template = _ERROR_MESSAGES.get(result.error_code, _FALLBACK_ERROR_MESSAGE)
    return _(template, lang)


def apply_activation_result(shared: dict[str, object], result: ActivationResult) -> bool:
    """Apply a verified activation result to installer ``shared`` state."""
    if result.outcome is ActivationOutcome.ONLINE_ACTIVATED and result.signed_license:
        shared["has_pro_entitlement"] = True
        shared["pro_activation_mode"] = "online"
        shared["pro_signed_license"] = dict(result.signed_license)
        shared["pro_license_suffix"] = result.license_code_suffix or ""
        return True
    if result.outcome is ActivationOutcome.OFFLINE_APPROVED:
        shared["has_pro_entitlement"] = True
        shared["pro_activation_mode"] = "offline"
        shared["pro_signed_license"] = None
        shared["pro_license_suffix"] = result.license_code_suffix or ""
        return True
    return False


def clear_pro_activation(shared: dict[str, object]) -> None:
    """Return installer state to Community Edition unless --bypass-payment is active."""
    if shared.get("pro_bypass_payment"):
        shared["has_pro_entitlement"] = True
        shared["pro_activation_mode"] = "bypass"
        shared["pro_signed_license"] = None
        shared["pro_license_suffix"] = ""
        return
    shared["has_pro_entitlement"] = False
    shared["pro_activation_mode"] = "community"
    shared["pro_signed_license"] = None
    shared["pro_license_suffix"] = ""


def _wire_code_entry(entry: Gtk.Entry) -> None:
    """Auto-format activation code entry as XXXXX-XXXXX-XXXXX-XXXXX."""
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


def build_activation_widget(
    shared: dict[str, object],
    lang: str,
    *,
    on_state_changed: Callable[[], None] | None = None,
    compact: bool = False,
    activator: Callable[..., ActivationResult] | None = None,
) -> tuple[Gtk.Box, Callable[[], bool]]:
    """Build the interactive Community / Pro activation card.

    Returns ``(container, can_continue)`` where ``can_continue()`` reports
    whether the wizard can advance from this step.
    """
    container = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=14 if compact else 16,
    )
    busy = {"active": False}

    status_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=8,
    )
    status_title = Gtk.Label(xalign=0, wrap=True)
    status_title.add_css_class("heading")
    status_title.add_css_class("success")
    status_detail = Gtk.Label(xalign=0, wrap=True)
    status_detail.add_css_class("dim-label")
    change_button = Gtk.Button(
        label=_("Change activation code", lang),
        halign=Gtk.Align.START,
    )
    status_box.append(status_title)
    status_box.append(status_detail)
    status_box.append(change_button)
    container.append(status_box)

    chooser_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=12,
    )

    community_radio = Gtk.CheckButton(
        label=_("Continue with AnduinOS Community (Free)", lang)
    )
    community_detail = Gtk.Label(
        label=_(
            "Free and open-source desktop experience. You can activate AnduinOS Pro later in Driver Center.",
            lang,
        ),
        xalign=0,
        wrap=True,
        margin_start=28,
    )
    community_detail.add_css_class("dim-label")

    pro_radio = Gtk.CheckButton(
        label=_("Activate AnduinOS Pro", lang),
        group=community_radio,
    )
    pro_detail = Gtk.Label(
        label=_(
            "Unlocks full-disk encryption and the emergency recovery environment during installation.",
            lang,
        ),
        xalign=0,
        wrap=True,
        margin_start=28,
    )
    pro_detail.add_css_class("dim-label")

    if not compact:
        chooser_box.append(community_radio)
        chooser_box.append(community_detail)
        chooser_box.append(pro_radio)
        chooser_box.append(pro_detail)
    else:
        chooser_box.append(pro_detail)

    code_panel = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=10,
        margin_start=0 if compact else 28,
        margin_top=4,
    )
    code_label = Gtk.Label(label=_("Activation code", lang), xalign=0)
    code_label.add_css_class("heading")
    input_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    code_entry = Gtk.Entry(
        placeholder_text="XXXXX-XXXXX-XXXXX-XXXXX",
        hexpand=True,
    )
    code_entry.add_css_class("monospace")
    _wire_code_entry(code_entry)
    activate_btn = Gtk.Button(label=_("Activate", lang), sensitive=False)
    activate_btn.add_css_class("suggested-action")
    input_row.append(code_entry)
    input_row.append(activate_btn)

    progress_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    spinner = Gtk.Spinner()
    progress_label = Gtk.Label(
        label=_("Checking activation code…", lang),
        xalign=0,
        wrap=True,
    )
    progress_label.add_css_class("dim-label")
    progress_row.append(spinner)
    progress_row.append(progress_label)
    progress_row.set_visible(False)

    feedback_label = Gtk.Label(xalign=0, wrap=True)
    feedback_label.add_css_class("error")
    feedback_label.set_visible(False)

    purchase_link = Gtk.LinkButton.new_with_label(
        PURCHASE_URL,
        _("Learn more about AnduinOS Pro", lang),
    )
    purchase_link.set_halign(Gtk.Align.START)

    code_panel.append(code_label)
    code_panel.append(input_row)
    code_panel.append(progress_row)
    code_panel.append(feedback_label)
    code_panel.append(purchase_link)
    chooser_box.append(code_panel)
    container.append(chooser_box)

    if compact:
        pro_radio.set_active(True)
    else:
        community_radio.set_active(True)

    def _notify() -> None:
        if on_state_changed is not None:
            on_state_changed()

    def _refresh_ui() -> None:
        has_pro = bool(shared.get("has_pro_entitlement"))
        mode = str(shared.get("pro_activation_mode") or ("bypass" if has_pro else "community"))
        if has_pro:
            chooser_box.set_visible(False)
            status_box.set_visible(True)
            if mode == "online":
                suffix = str(shared.get("pro_license_suffix") or "")
                heading = _("AnduinOS Pro is activated", lang)
                if suffix:
                    heading = f"{heading} (••••-{suffix})"
                status_title.set_label(heading)
                status_detail.set_label(
                    _(
                        "Disk encryption and the emergency recovery environment are unlocked for this installation.",
                        lang,
                    )
                )
                change_button.set_visible(True)
            elif mode == "offline":
                status_title.set_label(
                    _("AnduinOS Pro unlocked for offline installation", lang)
                )
                status_detail.set_label(
                    _(
                        "Disk encryption and the emergency recovery environment are unlocked. Connect to the Internet after installation to finish activating your device.",
                        lang,
                    )
                )
                change_button.set_visible(True)
            else:
                status_title.set_label(
                    _("AnduinOS Pro is enabled for this session", lang)
                )
                status_detail.set_label(
                    _(
                        "Disk encryption and the emergency recovery environment are unlocked for this installation.",
                        lang,
                    )
                )
                change_button.set_visible(False)
        else:
            status_box.set_visible(False)
            chooser_box.set_visible(True)
            want_pro = compact or pro_radio.get_active()
            code_panel.set_visible(want_pro)
            can_activate = (
                want_pro
                and not busy["active"]
                and try_normalize_code(code_entry.get_text()) is not None
            )
            activate_btn.set_sensitive(can_activate)
            code_entry.set_sensitive(not busy["active"])
            community_radio.set_sensitive(not busy["active"])
            pro_radio.set_sensitive(not busy["active"])
            progress_row.set_visible(busy["active"])
            if busy["active"]:
                spinner.start()
            else:
                spinner.stop()
        _notify()

    def _start_activation(*_args) -> None:
        if busy["active"]:
            return
        raw_code = code_entry.get_text()
        if try_normalize_code(raw_code) is None:
            feedback_label.set_label(
                _(
                    "This activation code is not valid. Please check it and try again.",
                    lang,
                )
            )
            feedback_label.set_visible(True)
            return
        busy["active"] = True
        feedback_label.set_visible(False)
        _refresh_ui()
        hostname = str(shared.get("hostname") or "") or None

        def _worker() -> None:
            result = (activator or activate_for_installer)(raw_code, hostname_override=hostname)

            def _finish() -> bool:
                busy["active"] = False
                if apply_activation_result(shared, result):
                    code_entry.set_text("")
                    feedback_label.set_visible(False)
                else:
                    feedback_label.set_label(activation_error_message(result, lang))
                    feedback_label.set_visible(True)
                _refresh_ui()
                return False

            GLib.idle_add(_finish)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_change_code(_btn: Gtk.Button) -> None:
        clear_pro_activation(shared)
        pro_radio.set_active(True)
        feedback_label.set_visible(False)
        _refresh_ui()
        code_entry.grab_focus()

    community_radio.connect("toggled", lambda _b: _refresh_ui())
    pro_radio.connect("toggled", lambda _b: _refresh_ui())
    code_entry.connect("changed", lambda _e: _refresh_ui())
    code_entry.connect("activate", _start_activation)
    activate_btn.connect("clicked", _start_activation)
    change_button.connect("clicked", _on_change_code)

    def can_continue() -> bool:
        if busy["active"]:
            return False
        if bool(shared.get("has_pro_entitlement")):
            return True
        return not compact and community_radio.get_active()

    _refresh_ui()
    container.code_entry = code_entry
    container.activate_button = activate_btn
    container.community_radio = community_radio
    container.pro_radio = pro_radio
    container.feedback_label = feedback_label
    container.status_title = status_title
    return container, can_continue


def open_pro_activation_dialog(
    parent: Gtk.Window | None,
    shared: dict[str, object],
    lang: str,
    on_activated: Callable[[], None],
    *,
    activator: Callable[..., ActivationResult] | None = None,
) -> Adw.Window:
    """Open a compact modal dialog to activate AnduinOS Pro from the storage page."""
    dialog = Adw.Window(
        transient_for=parent,
        modal=True,
        default_width=520,
        title=_("Activate AnduinOS Pro", lang),
    )
    box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=16,
        margin_top=24,
        margin_bottom=24,
        margin_start=24,
        margin_end=24,
    )
    heading = Gtk.Label(label=_("Activate AnduinOS Pro", lang), xalign=0)
    heading.add_css_class("title-2")
    box.append(heading)

    def _on_changed() -> None:
        if shared.get("has_pro_entitlement"):
            dialog.close()
            on_activated()

    widget, _can_continue = build_activation_widget(
        shared,
        lang,
        on_state_changed=_on_changed,
        compact=True,
        activator=activator,
    )
    box.append(widget)

    footer = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=10,
        halign=Gtk.Align.END,
    )
    close_btn = Gtk.Button(label=_("Cancel", lang))
    close_btn.connect("clicked", lambda _b: dialog.close())
    footer.append(close_btn)
    box.append(footer)

    dialog.set_content(box)
    dialog.activation_widget = widget
    dialog.present()
    return dialog
