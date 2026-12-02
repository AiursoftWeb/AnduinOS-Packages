"""Consumer-friendly AnduinOS Edition & Pro precheck UI for the installer.

Implements ``architecture-blueprint-v1.md`` §3 & §5 Step 0 + Step A:
- Step 0: Community AnduinOS (skips code/precheck/activation, zero network)
  vs AnduinOS 2 Pro.
- Step A (Pro only): formatted 20-char code input (Ctrl+V auto-split) +
  X-Plane 12 style transparent privacy disclosure & unchecked-by-default
  consent checkbox + read-only ``precheck_for_installer`` (authoritative
  ``POST /api/pro/precheck`` when online without consuming a slot; strict
  signed ``licenses.bin`` fallback when genuinely offline).
"""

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
        PORTAL_MY_LICENSES_URL,
        PURCHASE_URL,
        format_code_partial,
        precheck_for_installer,
        try_normalize_code,
    )
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[2] / "anduinos-license-client" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license import (
        ActivationOutcome,
        ActivationResult,
        PORTAL_MY_LICENSES_URL,
        PURCHASE_URL,
        format_code_partial,
        precheck_for_installer,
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
        "This activation code is already used on 7 active devices. Visit licenses.anduinos.com/MyLicenses to remove an older device (if you purchased without an account, redeem your code first)."
    ),
    "LIFETIME_LIMIT_REACHED": N_(
        "This activation code has reached its device activation limit. Please contact leadership@aiursoft.com or use a new activation code."
    ),
}

_FALLBACK_ERROR_MESSAGE = N_(
    "Verification could not be completed. Please check your code or visit licenses.anduinos.com."
)

PRIVACY_DISCLOSURE_TEXT = N_(
    "To activate AnduinOS 2 Pro online, AIURSOFT LIMITED receives your activation code, connection IP address, motherboard model, computer name, and a local one-way hashed hardware identifier. This information is used solely to verify your license, manage bound devices, and prevent abuse. It is never sold or shared, and includes no background telemetry. AnduinOS Community collects none of this information."
)

PRIVACY_CONSENT_LABEL = N_(
    "I authorize AIURSOFT LIMITED to process the above activation details to activate AnduinOS 2 Pro"
)


def activation_error_message(result: ActivationResult, lang: str) -> str:
    """Return a clear, jargon-free error message for a rejected precheck/activation."""
    if result.outcome in (
        ActivationOutcome.INVALID_FORMAT,
        ActivationOutcome.NOT_IN_ARCHIVE,
    ):
        return _(_ERROR_MESSAGES["INVALID_CODE"], lang)
    template = _ERROR_MESSAGES.get(result.error_code, _FALLBACK_ERROR_MESSAGE)
    return _(template, lang)


def apply_activation_result(
    shared: dict[str, object],
    result: ActivationResult,
    *,
    normalized_code: str | None = None,
) -> bool:
    """Apply a verified precheck or activation result to installer ``shared`` state."""
    if result.outcome is ActivationOutcome.ONLINE_ELIGIBLE:
        shared["has_pro_entitlement"] = True
        shared["pro_activation_mode"] = "online"
        shared["pro_activation_code"] = normalized_code
        shared["pro_signed_license"] = None
        shared["pro_license_suffix"] = result.license_code_suffix or ""
        return True
    if result.outcome is ActivationOutcome.ONLINE_ACTIVATED and result.signed_license:
        shared["has_pro_entitlement"] = True
        shared["pro_activation_mode"] = "online"
        shared["pro_activation_code"] = normalized_code
        shared["pro_signed_license"] = dict(result.signed_license)
        shared["pro_license_suffix"] = result.license_code_suffix or ""
        return True
    if result.outcome is ActivationOutcome.OFFLINE_APPROVED:
        shared["has_pro_entitlement"] = True
        shared["pro_activation_mode"] = "offline"
        shared["pro_activation_code"] = normalized_code
        shared["pro_signed_license"] = None
        shared["pro_license_suffix"] = result.license_code_suffix or ""
        return True
    return False


def clear_pro_activation(shared: dict[str, object]) -> None:
    """Return installer state to Community Edition unless --bypass-payment is active."""
    if shared.get("pro_bypass_payment"):
        shared["has_pro_entitlement"] = True
        shared["pro_activation_mode"] = "bypass"
        shared["pro_activation_code"] = None
        shared["pro_signed_license"] = None
        shared["pro_license_suffix"] = ""
        return
    shared["has_pro_entitlement"] = False
    shared["pro_activation_mode"] = "community"
    shared["pro_activation_code"] = None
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
    """Build the interactive Community / Pro edition chooser and Step A code precheck.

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
            "Free and open-source desktop experience. You can activate AnduinOS 2 Pro later in About AnduinOS.",
            lang,
        ),
        xalign=0,
        wrap=True,
        margin_start=28,
    )
    community_detail.add_css_class("dim-label")

    pro_radio = Gtk.CheckButton(
        label=_("Install AnduinOS 2 Pro", lang),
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
        container.append(chooser_box)

    code_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=10,
        margin_start=0 if compact else 28,
        margin_top=4,
    )
    code_label = Gtk.Label(
        label=_("Activation code", lang),
        xalign=0,
    )
    code_label.add_css_class("heading")
    code_entry = Gtk.Entry(
        placeholder_text="XXXXX-XXXXX-XXXXX-XXXXX",
        max_length=23,
    )
    code_entry.add_css_class("monospace")
    _wire_code_entry(code_entry)

    # X-Plane 12 style transparent privacy disclosure & manual consent checkbox
    privacy_frame = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=4,
        margin_top=4,
    )
    privacy_frame.add_css_class("card")
    privacy_inner = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=4,
        margin_top=10,
        margin_bottom=10,
        margin_start=12,
        margin_end=12,
    )
    privacy_heading = Gtk.Label(
        label=_("Activation & Privacy Notice", lang),
        xalign=0,
    )
    privacy_heading.add_css_class("caption-heading")
    privacy_body = Gtk.Label(
        label=_(PRIVACY_DISCLOSURE_TEXT, lang),
        xalign=0,
        wrap=True,
    )
    privacy_body.add_css_class("caption")
    privacy_body.add_css_class("dim-label")
    privacy_inner.append(privacy_heading)
    privacy_inner.append(privacy_body)
    privacy_frame.append(privacy_inner)

    consent_check = Gtk.CheckButton()
    consent_label = Gtk.Label(
        label=_(PRIVACY_CONSENT_LABEL, lang),
        xalign=0,
        wrap=True,
    )
    consent_check.set_child(consent_label)
    consent_check.set_active(False)

    actions_row = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=10,
    )
    activate_button = Gtk.Button(
        label=_("Verify Code", lang),
    )
    activate_button.add_css_class("suggested-action")
    spinner = Gtk.Spinner(spinning=False, visible=False)
    purchase_link = Gtk.LinkButton.new_with_label(
        PURCHASE_URL,
        _("Purchase AnduinOS 2 Pro", lang),
    )
    purchase_link.set_halign(Gtk.Align.START)

    actions_row.append(activate_button)
    actions_row.append(spinner)
    actions_row.append(purchase_link)

    error_label = Gtk.Label(xalign=0, wrap=True, visible=False)
    error_label.add_css_class("error")

    portal_link = Gtk.LinkButton.new_with_label(
        PORTAL_MY_LICENSES_URL,
        _("Manage Devices on licenses.anduinos.com", lang),
    )
    portal_link.set_halign(Gtk.Align.START)
    portal_link.set_visible(False)

    code_box.append(code_label)
    code_box.append(code_entry)
    code_box.append(privacy_frame)
    code_box.append(consent_check)
    code_box.append(actions_row)
    code_box.append(error_label)
    code_box.append(portal_link)
    container.append(code_box)

    def _notify() -> None:
        if on_state_changed is not None:
            on_state_changed()

    def _refresh_ui() -> None:
        has_pro = bool(shared.get("has_pro_entitlement"))
        mode = str(shared.get("pro_activation_mode") or "community")
        suffix = str(shared.get("pro_license_suffix") or "")

        if has_pro:
            status_box.set_visible(True)
            chooser_box.set_visible(False)
            code_box.set_visible(False)
            if mode == "bypass":
                status_title.set_text(_("AnduinOS 2 Pro unlocked (development bypass)", lang))
                status_detail.set_text(
                    _("Full-disk encryption and the emergency recovery environment are available.", lang)
                )
                change_button.set_visible(False)
            elif mode == "offline":
                status_title.set_text(_("AnduinOS 2 Pro verified for offline installation", lang))
                status_detail.set_text(
                    _(
                        "Your activation code will be saved securely so you can finish online activation in About AnduinOS once connected.",
                        lang,
                    )
                )
                change_button.set_visible(True)
            else:
                if suffix:
                    status_title.set_text(
                        _("AnduinOS 2 Pro verified (ending {suffix})", lang).format(suffix=suffix)
                    )
                else:
                    status_title.set_text(_("AnduinOS 2 Pro verified", lang))
                status_detail.set_text(
                    _(
                        "Online activation will finish automatically once your computer name is configured.",
                        lang,
                    )
                )
                change_button.set_visible(True)
        else:
            status_box.set_visible(False)
            chooser_box.set_visible(not compact)
            show_code = compact or pro_radio.get_active()
            code_box.set_visible(show_code)
            code_ok = try_normalize_code(code_entry.get_text()) is not None
            consented = consent_check.get_active()
            activate_button.set_sensitive((not busy["active"]) and code_ok and consented)
            code_entry.set_sensitive(not busy["active"])
            consent_check.set_sensitive(not busy["active"])
            if not compact:
                community_radio.set_sensitive(not busy["active"])
                pro_radio.set_sensitive(not busy["active"])

        _notify()

    def _on_radio_toggled(_button: Gtk.CheckButton) -> None:
        if community_radio.get_active():
            error_label.set_visible(False)
            portal_link.set_visible(False)
        _refresh_ui()

    def _on_code_changed(_entry: Gtk.Entry) -> None:
        error_label.set_visible(False)
        portal_link.set_visible(False)
        _refresh_ui()

    def _on_consent_toggled(_button: Gtk.CheckButton) -> None:
        _refresh_ui()

    def _on_change_clicked(_button: Gtk.Button) -> None:
        clear_pro_activation(shared)
        if not compact:
            pro_radio.set_active(True)
        code_entry.set_text("")
        consent_check.set_active(False)
        error_label.set_visible(False)
        portal_link.set_visible(False)
        _refresh_ui()
        code_entry.grab_focus()

    def _on_activate_clicked(_button: Gtk.Widget) -> None:
        if busy["active"]:
            return
        raw_code = code_entry.get_text().strip()
        normalized = try_normalize_code(raw_code)
        if normalized is None:
            error_label.set_text(_(_ERROR_MESSAGES["INVALID_CODE"], lang))
            error_label.set_visible(True)
            _notify()
            return
        if not consent_check.get_active():
            return

        busy["active"] = True
        error_label.set_visible(False)
        portal_link.set_visible(False)
        spinner.set_visible(True)
        spinner.start()
        _refresh_ui()

        run_precheck = activator or precheck_for_installer

        def _worker() -> None:
            try:
                result = run_precheck(normalized)
            except Exception:
                result = ActivationResult(
                    outcome=ActivationOutcome.NETWORK_ERROR,
                    granted=False,
                    error_code="NETWORK_UNREACHABLE",
                )
            GLib.idle_add(_finish, result, normalized)

        def _finish(result: ActivationResult, code_str: str) -> bool:
            busy["active"] = False
            spinner.stop()
            spinner.set_visible(False)
            if apply_activation_result(shared, result, normalized_code=code_str):
                error_label.set_visible(False)
                portal_link.set_visible(False)
            else:
                error_label.set_text(activation_error_message(result, lang))
                error_label.set_visible(True)
                if result.error_code == "ACTIVE_LIMIT_REACHED":
                    portal_link.set_visible(True)
            _refresh_ui()
            return GLib.SOURCE_REMOVE

        threading.Thread(target=_worker, daemon=True).start()

    community_radio.set_active(True)
    community_radio.connect("toggled", _on_radio_toggled)
    pro_radio.connect("toggled", _on_radio_toggled)
    code_entry.connect("changed", _on_code_changed)
    code_entry.connect("activate", _on_activate_clicked)
    consent_check.connect("toggled", _on_consent_toggled)
    activate_button.connect("clicked", _on_activate_clicked)
    change_button.connect("clicked", _on_change_clicked)

    def can_continue() -> bool:
        if busy["active"]:
            return False
        if bool(shared.get("has_pro_entitlement")):
            return True
        if compact:
            return False
        return bool(community_radio.get_active())

    _refresh_ui()

    # Expose widgets for automated GUI tests
    container.community_radio = community_radio  # type: ignore[attr-defined]
    container.pro_radio = pro_radio  # type: ignore[attr-defined]
    container.code_entry = code_entry  # type: ignore[attr-defined]
    container.consent_check = consent_check  # type: ignore[attr-defined]
    container.activate_button = activate_button  # type: ignore[attr-defined]
    container.error_label = error_label  # type: ignore[attr-defined]
    container.status_title = status_title  # type: ignore[attr-defined]
    container.change_button = change_button  # type: ignore[attr-defined]
    return container, can_continue


def show_pro_activation_dialog(
    parent: Gtk.Widget | None,
    shared: dict[str, object],
    lang: str,
    *,
    on_activated: Callable[[], None] | None = None,
    activator: Callable[..., ActivationResult] | None = None,
) -> Adw.Dialog:
    """Present an inline modal dialog to verify a Pro code from the disk step."""
    dialog = Adw.Dialog(
        title=_("Install AnduinOS 2 Pro", lang),
        content_width=520,
    )

    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar()
    toolbar.add_top_bar(header)

    body = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=16,
        margin_top=20,
        margin_bottom=24,
        margin_start=24,
        margin_end=24,
    )
    intro = Gtk.Label(
        label=_(
            "Enter your AnduinOS 2 Pro activation code to unlock full-disk encryption and the emergency recovery environment.",
            lang,
        ),
        xalign=0,
        wrap=True,
    )
    intro.add_css_class("dim-label")
    body.append(intro)

    def _on_changed() -> None:
        if shared.get("has_pro_entitlement"):
            if on_activated is not None:
                on_activated()
            dialog.close()

    widget, _can_continue = build_activation_widget(
        shared,
        lang,
        on_state_changed=_on_changed,
        compact=True,
        activator=activator,
    )
    body.append(widget)

    toolbar.set_content(body)
    dialog.set_child(toolbar)
    dialog.present(parent)
    return dialog


open_pro_activation_dialog = show_pro_activation_dialog
