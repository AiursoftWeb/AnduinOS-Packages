"""GTK4 GUI tests for About AnduinOS (`aosver`) covering all 4 canonical states."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from anduinos_license import aosver_app
from anduinos_license.client import ActivationOutcome, ActivationResult
from anduinos_license.crypto import LicenseEnvelope
from anduinos_license.state import LicenseStatus, SystemLicenseState


def _descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _descendants(child)
        child = child.get_next_sibling()


def _all_labels(widget) -> list[str]:
    return [w.get_label() for w in _descendants(widget) if isinstance(w, Gtk.Label)]


class AosverGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()
        cls.app = Adw.Application(
            application_id="com.anduinos.AboutAnduinOS.Test",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        cls.app.register(None)
        cls.AboutAnduinOSWindow, _ = aosver_app._build_gtk_app()
        cls.overview = aosver_app.SystemOverview(
            os_name="AnduinOS",
            os_version="AnduinOS 2.0",
            kernel="6.14.0-generic",
            hardware_model="ASUS ROG STRIX Z790-E",
        )

    def _activated_status(self) -> LicenseStatus:
        env = LicenseEnvelope(
            schema_version=1,
            key_id="pro-2026-v1",
            product_edition="anduinos-2-pro",
            license_id=88,
            license_code_suffix="7XYZ",
            board_model_hash="a" * 64,
            hw_fingerprint_hash="ab12cd34" + "0" * 56,
            activated_at="2026-12-02T14:30:00Z",
            payload_b64="cA==",
            signature_b64="cw==",
        )
        return LicenseStatus(
            state=SystemLicenseState.PRO_ACTIVATED,
            licensed=True,
            is_pro_edition=True,
            envelope=env,
        )

    def test_state1_community_requires_privacy_consent_and_upgrades_in_place(self):
        state = {"current": LicenseStatus(SystemLicenseState.COMMUNITY, False, False)}
        activated = self._activated_status()

        def fake_activate(code: str) -> ActivationResult:
            self.assertEqual(code, "A1B2C-D3E4F-56789-7XYZ0")
            state["current"] = activated
            return ActivationResult(
                outcome=ActivationOutcome.ONLINE_ACTIVATED,
                granted=True,
                license_code_suffix="7XYZ",
            )

        with (
            patch.object(aosver_app, "_", side_effect=lambda s: s),
            patch.object(aosver_app.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
            patch.object(GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
        ):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=lambda: state["current"],
                overview_reader=lambda: self.overview,
                code_activator=fake_activate,
            )
            try:
                labels = _all_labels(win)
                self.assertIn("Community Edition", labels)
                self.assertTrue(any("Already have an activation code?" in t for t in labels))

                form = win.activation_form
                # Privacy consent checkbox MUST be unchecked by default (X-Plane style)
                self.assertFalse(form.consent_check.get_active())
                self.assertFalse(form.activate_button.get_sensitive())

                # Entering a valid 20-char code without checking consent still keeps button disabled
                form.code_entry.set_text("a1b2cd3e4f567897xyz0")
                self.assertEqual(form.code_entry.get_text(), "A1B2C-D3E4F-56789-7XYZ0")
                self.assertFalse(form.activate_button.get_sensitive())

                # Checking consent enables activation
                form.consent_check.set_active(True)
                self.assertTrue(form.activate_button.get_sensitive())

                # Clicking activates and transitions directly into State 4
                form.activate_button.emit("clicked")
                self.assertEqual(win.current_status.state, SystemLicenseState.PRO_ACTIVATED)
                labels_after = _all_labels(win)
                self.assertIn("Activated · Permanent Offline License", labels_after)
                self.assertIn("AB12CD34", labels_after)
            finally:
                win.destroy()

    def test_state2_offline_unsigned_supports_one_click_activation_with_consent(self):
        state = {
            "current": LicenseStatus(
                SystemLicenseState.PRO_OFFLINE_UNSIGNED,
                licensed=False,
                is_pro_edition=True,
                has_saved_code=True,
            )
        }
        activated = self._activated_status()

        def fake_saved() -> ActivationResult:
            state["current"] = activated
            return ActivationResult(
                outcome=ActivationOutcome.ONLINE_ACTIVATED,
                granted=True,
                license_code_suffix="7XYZ",
            )

        with (
            patch.object(aosver_app, "_", side_effect=lambda s: s),
            patch.object(aosver_app.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
            patch.object(GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
        ):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=lambda: state["current"],
                overview_reader=lambda: self.overview,
                saved_activator=fake_saved,
            )
            try:
                labels = _all_labels(win)
                self.assertIn("Not Activated · Code Saved", labels)
                self.assertFalse(win.saved_consent_check.get_active())
                self.assertFalse(win.activate_saved_button.get_sensitive())

                win.saved_consent_check.set_active(True)
                self.assertTrue(win.activate_saved_button.get_sensitive())

                win.activate_saved_button.emit("clicked")
                self.assertEqual(win.current_status.state, SystemLicenseState.PRO_ACTIVATED)
            finally:
                win.destroy()

    def test_state3_unactivated_shows_hardware_mismatch_and_handles_rejections(self):
        hw_mismatch_status = LicenseStatus(
            state=SystemLicenseState.PRO_UNACTIVATED,
            licensed=False,
            is_pro_edition=True,
            hardware_mismatch=True,
            error="Board model mismatch",
        )
        reject = ActivationResult(
            outcome=ActivationOutcome.SERVER_REJECTED,
            granted=False,
            error_code="ACTIVE_LIMIT_REACHED",
        )

        with (
            patch.object(aosver_app, "_", side_effect=lambda s: s),
            patch.object(aosver_app.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
            patch.object(GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
        ):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=lambda: hw_mismatch_status,
                overview_reader=lambda: self.overview,
                code_activator=lambda _code: reject,
            )
            try:
                labels = _all_labels(win)
                self.assertIn("Not Activated · Valid License Required", labels)
                self.assertTrue(any("hardware configuration changed" in t for t in labels))

                form = win.activation_form
                form.code_entry.set_text("A1B2C-D3E4F-56789-7XYZ0")
                form.consent_check.set_active(True)
                form.activate_button.emit("clicked")
                self.assertTrue(form.error_label.get_visible())
                self.assertIn("7 active devices", form.error_label.get_label())
            finally:
                win.destroy()

    def test_state4_activated_displays_masked_code_short_device_id_and_zero_jargon(self):
        activated = self._activated_status()
        with patch.object(aosver_app, "_", side_effect=lambda s: s):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=lambda: activated,
                overview_reader=lambda: self.overview,
            )
            try:
                labels = " ".join(_all_labels(win))
                self.assertIn("Activated · Permanent Offline License", labels)
                self.assertIn("7XYZ", labels)
                self.assertIn("AB12CD34", labels)
                for forbidden in ("Ed25519", "SHA-256", "digital signature", "certificate", "licenses.bin"):
                    self.assertNotIn(forbidden.lower(), labels.lower())
            finally:
                win.destroy()


if __name__ == "__main__":
    unittest.main()
