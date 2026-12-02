"""Consumer-friendly AnduinOS Pro online activation dialog for Driver Center."""

from __future__ import annotations

import gettext
from pathlib import Path
import sys
import threading

from gi.repository import Adw, GLib, Gtk

try:
    from anduinos_license import (
        ActivationOutcome,
        ActivationResult,
        LicenseInstallError,
        PURCHASE_URL,
        activate_installed_system,
        format_code_partial,
        try_normalize_code,
    )
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[3] / "anduinos-license-client" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license import (
        ActivationOutcome,
        ActivationResult,
        LicenseInstallError,
        PURCHASE_URL,
        activate_installed_system,
        format_code_partial,
        try_normalize_code,
    )

_ = gettext.gettext


def activation_error_text(result: ActivationResult) -> str:
    """Translate an activation failure into clear, jargon-free consumer text."""
    if result.outcome is ActivationOutcome.INVALID_FORMAT:
        return _("This activation code is not valid. Please check it and try again.")
    if result.outcome is ActivationOutcome.NETWORK_ERROR:
        return _(
            "Unable to reach the activation server. Please check your Internet connection and try again."
        )
    mapping = {
        "INVALID_CODE": _(
            "This activation code is not valid. Please check it and try again."
        ),
        "INVALID_REQUEST": _(
            "This activation code is not valid. Please check it and try again."
        ),
        "NOT_ISSUED": _(
            "This activation code is not active yet. Please check your purchase confirmation."
        ),
        "REVOKED": _(
            "This activation code has been revoked and cannot be used."
        ),
        "REFUNDED": _(
            "This activation code was refunded and is no longer active."
        ),
        "ACTIVE_LIMIT_REACHED": _(
            "This activation code has reached its 7-device limit. Visit licenses.anduinos.com to remove an older device."
        ),
        "LIFETIME_LIMIT_REACHED": _(
            "This activation code has reached its maximum number of device activations."
        ),
    }
    return mapping.get(
        result.error_code,
        _("Activation could not be completed. Please try again."),
    )


class ActivationDialog(Adw.Window):
    """Modal dialog to activate AnduinOS Pro online from Driver Center."""

    def __init__(
        self,
        window,
        target_page: str = "encryption",
        *,
        activator=None,
    ):
        super().__init__(
            transient_for=window,
            modal=True,
            default_width=520,
            title=_("Activate AnduinOS Pro"),
        )
        self.window = window
        self.target_page = target_page
        self._activator = activator
        self.busy = False
        self._formatting = False

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        for edge in ("top", "bottom", "start", "end"):
            getattr(box, "set_margin_" + edge)(24)
        self.set_content(box)

        heading = Gtk.Label(label=_("Activate AnduinOS Pro"), xalign=0)
        heading.add_css_class("title-2")
        box.append(heading)

        description = Gtk.Label(
            label=_(
                "Your system is not yet activated online. Enter your AnduinOS Pro activation code to unlock Disk Encryption and Emergency Recovery management on this computer."
            ),
            wrap=True,
            xalign=0,
        )
        description.add_css_class("dim-label")
        box.append(description)

        code_label = Gtk.Label(label=_("Activation code"), xalign=0)
        code_label.add_css_class("heading")
        box.append(code_label)

        self.code_entry = Gtk.Entry(placeholder_text="XXXXX-XXXXX-XXXXX-XXXXX")
        self.code_entry.add_css_class("monospace")
        box.append(self.code_entry)

        self.progress_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.spinner = Gtk.Spinner()
        self.progress_label = Gtk.Label(
            label=_("Activating AnduinOS Pro…"),
            xalign=0,
            wrap=True,
        )
        self.progress_label.add_css_class("dim-label")
        self.progress_row.append(self.spinner)
        self.progress_row.append(self.progress_label)
        self.progress_row.set_visible(False)
        box.append(self.progress_row)

        self.message = Gtk.Label(wrap=True, xalign=0)
        self.message.add_css_class("error")
        self.message.set_visible(False)
        box.append(self.message)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.purchase_link = Gtk.LinkButton.new_with_label(
            PURCHASE_URL,
            _("Purchase AnduinOS Pro"),
        )
        self.purchase_link.set_halign(Gtk.Align.START)
        self.purchase_link.set_hexpand(True)
        footer.append(self.purchase_link)

        self.cancel_button = Gtk.Button(label=_("Cancel"))
        self.cancel_button.connect("clicked", lambda *_: self.close())
        footer.append(self.cancel_button)

        self.activate_button = Gtk.Button(
            label=_("Activate"),
            sensitive=False,
        )
        self.activate_button.add_css_class("suggested-action")
        self.activate_button.connect("clicked", self._on_activate)
        footer.append(self.activate_button)
        box.append(footer)

        self.code_entry.connect("changed", self._on_code_changed)
        self.code_entry.connect("activate", self._on_activate)
        self.connect("close-request", lambda *_: self.busy)

    def _on_code_changed(self, _entry: Gtk.Entry) -> None:
        if self._formatting:
            return
        raw = self.code_entry.get_text()
        formatted = format_code_partial(raw)
        if formatted != raw:
            self._formatting = True
            self.code_entry.set_text(formatted)
            self.code_entry.set_position(-1)
            self._formatting = False
        self._update_sensitivity()

    def _update_sensitivity(self) -> None:
        valid = try_normalize_code(self.code_entry.get_text()) is not None
        self.activate_button.set_sensitive(not self.busy and valid)
        self.code_entry.set_sensitive(not self.busy)
        self.cancel_button.set_sensitive(not self.busy)
        self.progress_row.set_visible(self.busy)
        if self.busy:
            self.spinner.start()
        else:
            self.spinner.stop()

    def _on_activate(self, *_args) -> None:
        if self.busy:
            return
        raw = self.code_entry.get_text()
        if try_normalize_code(raw) is None:
            self.message.set_label(
                _("This activation code is not valid. Please check it and try again.")
            )
            self.message.set_visible(True)
            return

        self.busy = True
        self.message.set_visible(False)
        self._update_sensitivity()

        def worker() -> None:
            result: ActivationResult | None = None
            install_error: LicenseInstallError | None = None
            try:
                result = (self._activator or activate_installed_system)(raw, persist=True)
            except LicenseInstallError as error:
                install_error = error
            except Exception:
                install_error = LicenseInstallError(
                    _("Activation could not be completed. Please try again.")
                )
            GLib.idle_add(self._finish, result, install_error)

        threading.Thread(target=worker, daemon=True).start()

    def _finish(
        self,
        result: ActivationResult | None,
        install_error: LicenseInstallError | None,
    ) -> bool:
        self.busy = False
        self._update_sensitivity()

        if install_error is not None:
            if install_error.cancelled:
                self.message.set_label(
                    _("Administrator authorization was cancelled. Activation was not saved.")
                )
            else:
                self.message.set_label(
                    _("Activation could not be completed. Please try again.")
                )
            self.message.set_visible(True)
            return GLib.SOURCE_REMOVE

        if result is not None and result.outcome is ActivationOutcome.ONLINE_ACTIVATED:
            self.window.has_pro_entitlement = True
            app = self.window.get_application()
            if app is not None and hasattr(app, "has_pro_entitlement"):
                app.has_pro_entitlement = True
            self.window._selected_page_name = self.target_page
            self.close()
            self.window.refresh()
            self.window._toast(
                _("AnduinOS Pro has been activated on this computer.")
            )
            return GLib.SOURCE_REMOVE

        self.message.set_label(
            activation_error_text(result)
            if result is not None
            else _("Activation could not be completed. Please try again.")
        )
        self.message.set_visible(True)
        return GLib.SOURCE_REMOVE
