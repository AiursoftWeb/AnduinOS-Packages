"""GTK4 GUI tests for About AnduinOS (`aosver`) covering all 4 canonical states."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from anduinos_license import aosver_app
from anduinos_license.client import ActivationOutcome, ActivationResult
from anduinos_license.crypto import LicenseEnvelope
from anduinos_license.entitlements import PackageInstallResult, ProEntitlements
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
            kernel="Linux 6.14.0-generic",
            hardware_model="ASUS ROG STRIX Z790-E",
        )

    def _activated_status(
        self,
        *,
        expires_at: str | None = "2126-12-14T14:30:00Z",
        license_type: str | None = "standard",
        schema_version: int = 1,
        suffix: str = "7XYZ",
    ) -> LicenseStatus:
        env = LicenseEnvelope(
            schema_version=schema_version,
            key_id="pro-2026-v1",
            product_edition="anduinos-2-pro",
            license_id=88,
            license_code_suffix=suffix,
            board_model_hash="a" * 64,
            hw_fingerprint_hash="ab12cd34" + "0" * 56,
            activated_at="2026-12-02T14:30:00Z",
            expires_at=expires_at,
            license_type=license_type,
            payload_b64="cA==",
            signature_b64="cw==",
        )
        return LicenseStatus(
            state=SystemLicenseState.PRO_ACTIVATED,
            licensed=True,
            is_pro_edition=True,
            envelope=env,
        )

    def test_state1_community_is_compact_horizontal_and_upgrades_via_dialog(self):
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
                activate_code_fn=fake_activate,
            )
            try:
                # Landscape winver proportions & clean title
                self.assertEqual(win.get_title(), "About AnduinOS")
                w, h = win.get_default_size()
                self.assertGreater(w, h)
                # Main window stays uncluttered (no inline Gtk.Entry or Gtk.MenuButton)
                self.assertEqual(
                    [w for w in _descendants(win) if isinstance(w, Gtk.Entry)],
                    [],
                )
                self.assertEqual(
                    [w for w in _descendants(win) if isinstance(w, Gtk.MenuButton)],
                    [],
                )
                self.assertIsNotNone(win.upgrade_button)
                self.assertIsNotNone(win.ok_button)
                labels = _all_labels(win)
                self.assertIn("AnduinOS 2", labels)
                self.assertTrue(any("GPLv3 open source" in t for t in labels))
                self.assertTrue(any("security updates" in t for t in labels))

                # Clicking Upgrade opens the focused modal activation dialog
                dialog = win.open_activation_dialog()
                try:
                    form = dialog.activation_form
                    # Privacy consent checkbox MUST be unchecked by default (X-Plane style)
                    self.assertFalse(form.consent_check.get_active())
                    self.assertFalse(form.activate_button.get_sensitive())

                    # Entering valid 20-char code without consent still keeps button disabled
                    form.code_entry.set_text("a1b2cd3e4f567897xyz0")
                    self.assertEqual(form.code_entry.get_text(), "A1B2C-D3E4F-56789-7XYZ0")
                    self.assertFalse(form.activate_button.get_sensitive())

                    # Checking consent enables activation
                    form.consent_check.set_active(True)
                    self.assertTrue(form.activate_button.get_sensitive())

                    # Clicking activates and refreshes main window into State 4
                    form.activate_button.emit("clicked")
                    self.assertEqual(win.current_status.state, SystemLicenseState.PRO_ACTIVATED)
                    labels_after = _all_labels(win)
                    self.assertIn("AnduinOS 2", labels_after)
                    self.assertIn("PRO", labels_after)
                    self.assertIn("Activated", labels_after)
                    self.assertIn("AB12CD34", labels_after)
                    self.assertIsNotNone(win.license_revealer)
                    self.assertFalse(win.license_revealer.get_reveal_child())
                    self.assertIsNotNone(win.oss_button)
                finally:
                    dialog.destroy()
            finally:
                win.destroy()

    def test_state2_offline_unsigned_supports_one_click_activation_via_dialog(self):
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
                activate_saved_fn=fake_saved,
            )
            try:
                labels = _all_labels(win)
                self.assertIn("Not Activated", labels)
                self.assertIsNotNone(win.activate_button)

                dialog = win.open_activation_dialog()
                try:
                    form = dialog.activation_form
                    self.assertTrue(form.saved_box.get_visible())
                    self.assertFalse(form.code_box.get_visible())
                    self.assertFalse(form.consent_check.get_active())
                    self.assertFalse(form.activate_button.get_sensitive())

                    form.consent_check.set_active(True)
                    self.assertTrue(form.activate_button.get_sensitive())

                    form.activate_button.emit("clicked")
                    self.assertEqual(win.current_status.state, SystemLicenseState.PRO_ACTIVATED)
                finally:
                    dialog.destroy()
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
                activate_code_fn=lambda _code: reject,
            )
            try:
                labels = _all_labels(win)
                self.assertIn("Not Activated", labels)
                self.assertTrue(any("Major hardware changes" in t for t in labels))

                dialog = win.open_activation_dialog()
                try:
                    form = dialog.activation_form
                    form.code_entry.set_text("A1B2C-D3E4F-56789-7XYZ0")
                    form.consent_check.set_active(True)
                    form.activate_button.emit("clicked")
                    self.assertTrue(form.status_box.get_visible())
                    self.assertIn("active device limit", form.status_label.get_label())
                finally:
                    dialog.destroy()
            finally:
                win.destroy()

    def test_state4_activated_displays_masked_code_device_id_and_no_crypto_jargon(self):
        with patch.object(aosver_app, "_", side_effect=lambda s: s):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=self._activated_status,
                overview_reader=lambda: self.overview,
            )
            try:
                labels = _all_labels(win)
                self.assertIn("AnduinOS 2", labels)
                self.assertIn("PRO", labels)
                self.assertIn("Activated", labels)
                self.assertIn("•••••-•••••-•••••-•7XYZ", labels)
                self.assertIn("AB12CD34", labels)
                self.assertIn("Valid Until", labels)
                self.assertIn("Permanently activated", labels)
                self.assertIsNotNone(win.license_revealer)
                self.assertFalse(win.license_revealer.get_reveal_child())
                win.license_toggle_button.emit("clicked")
                self.assertTrue(win.license_revealer.get_reveal_child())
                self.assertIsNotNone(win.oss_button)
                with patch.object(Gtk, "show_uri") as show_uri:
                    win.oss_button.emit("clicked")
                    show_uri.assert_called_once_with(
                        win,
                        aosver_app.OSS_URL,
                        aosver_app.Gdk.CURRENT_TIME if hasattr(aosver_app, "Gdk") else unittest.mock.ANY,
                    )
                self.assertIsNotNone(win.manage_button)
                self.assertIsNotNone(win.support_button)
                self.assertIsNotNone(win.ok_button)
                self.assertIsNone(win.change_code_button)
                self.assertNotIn("Change Code…", labels)
                all_text = " ".join(labels).lower()
                self.assertNotIn("all rights reserved", all_text)
                for forbidden in ("ed25519", "rsa", "signature", "certificate", "public key", "sha-256"):
                    self.assertNotIn(forbidden, all_text)
            finally:
                win.destroy()

    def test_state4_short_term_license_uses_unified_activated_ui_until_expiry(self):
        exp = (datetime.now(timezone.utc) + timedelta(days=20)).strftime("%Y-%m-%dT12:00:00Z")
        short_status = self._activated_status(
            expires_at=exp,
            license_type="preview",
            schema_version=2,
            suffix="1111",
        )
        community = LicenseStatus(SystemLicenseState.COMMUNITY, False, False)
        full_pro = self._activated_status()
        state = {"current": short_status}

        def fake_activate(code: str) -> ActivationResult:
            self.assertEqual(code, "A1B2C-D3E4F-56789-7XYZ0")
            state["current"] = full_pro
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
                activate_code_fn=fake_activate,
            )
            try:
                labels = _all_labels(win)
                # Unified Activated UI: no Preview pill, no Preview notice, no re-activate button
                self.assertIn("Activated", labels)
                self.assertNotIn("Preview", labels)
                self.assertIn("•••••-•••••-•••••-•1111", labels)
                self.assertIn("Valid Until", labels)
                self.assertTrue(any("days left" in t for t in labels))
                self.assertFalse(any("Permanently activated" in t for t in labels))
                self.assertFalse(any("Public Preview" in t for t in labels))
                self.assertIsNone(win.activate_button)
                self.assertIsNotNone(win.change_code_button)
                self.assertEqual(win.change_code_button.get_label(), "Change Code…")
                self.assertIsNotNone(win.manage_button)
                self.assertIsNotNone(win.support_button)
                self.assertTrue(win.ok_button.has_css_class("aosver-pro-cta"))

                # Once expired, state returns to COMMUNITY and allows activating a new code
                state["current"] = community
                win.refresh()
                self.assertIsNotNone(win.upgrade_button)
                dialog = win.open_activation_dialog()
                try:
                    form = dialog.activation_form
                    # Holding down '1' / pasting >20 chars auto-caps cleanly at 20 chars (max_length=23)
                    self.assertEqual(form.code_entry.get_max_length(), 23)
                    form.consent_check.set_active(True)
                    form.code_entry.set_text("1" * 25)
                    self.assertEqual(form.code_entry.get_text(), "11111-11111-11111-11111")
                    self.assertFalse(form.status_box.get_visible())
                    self.assertTrue(form.activate_button.get_sensitive())

                    # Valid 20-char code activates with unified wording (no 'permanently')
                    form.code_entry.set_text("A1B2C-D3E4F-56789-7XYZ0")
                    self.assertFalse(form.status_box.get_visible())
                    self.assertTrue(form.activate_button.get_sensitive())
                    form.activate_button.emit("clicked")
                    self.assertNotIn("permanently", form.status_label.get_label().lower())
                    labels_after = _all_labels(win)
                    self.assertIn("Activated", labels_after)
                    self.assertIn("Permanently activated", labels_after)
                    self.assertIsNotNone(win.manage_button)
                    self.assertIsNotNone(win.support_button)
                finally:
                    dialog.destroy()
            finally:
                win.destroy()

    def test_state4_short_term_license_allows_changing_code_in_place(self):
        exp_20d = (datetime.now(timezone.utc) + timedelta(days=20)).strftime("%Y-%m-%dT12:00:00Z")
        exp_365d = (datetime.now(timezone.utc) + timedelta(days=365)).strftime("%Y-%m-%dT12:00:00Z")
        preview_status = self._activated_status(
            expires_at=exp_20d,
            license_type="preview",
            schema_version=2,
            suffix="1111",
        )
        one_year_status = self._activated_status(
            expires_at=exp_365d,
            license_type="standard",
            schema_version=1,
            suffix="9ABC",
        )
        permanent_status = self._activated_status(suffix="7XYZ")
        state = {"current": preview_status}
        submitted_codes: list[str] = []

        def fake_activate(code: str) -> ActivationResult:
            submitted_codes.append(code)
            if code == "BAD11-BAD11-BAD11-BAD11":
                return ActivationResult(
                    outcome=ActivationOutcome.SERVER_REJECTED,
                    granted=False,
                    error_code="INVALID_CODE",
                )
            if code == "YEAR1-YEAR1-YEAR1-9ABC0":
                state["current"] = one_year_status
                return ActivationResult(
                    outcome=ActivationOutcome.ONLINE_ACTIVATED,
                    granted=True,
                    license_code_suffix="9ABC",
                )
            if code == "A1B2C-D3E4F-56789-7XYZ0":
                state["current"] = permanent_status
                return ActivationResult(
                    outcome=ActivationOutcome.ONLINE_ACTIVATED,
                    granted=True,
                    license_code_suffix="7XYZ",
                )
            raise AssertionError(f"Unexpected code: {code}")

        with (
            patch.object(aosver_app, "_", side_effect=lambda s: s),
            patch.object(aosver_app.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
            patch.object(GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
        ):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=lambda: state["current"],
                overview_reader=lambda: self.overview,
                activate_code_fn=fake_activate,
            )
            toasts: list[str] = []
            orig_add_toast = win.toast_overlay.add_toast

            def record_toast(toast: Adw.Toast) -> None:
                toasts.append(toast.get_title())
                orig_add_toast(toast)

            try:
                with patch.object(win.toast_overlay, "add_toast", side_effect=record_toast):
                    self.assertIsNotNone(win.change_code_button)
                    self.assertEqual(win.change_code_button.get_label(), "Change Code…")

                    # Click Change Code… on the license card
                    win.change_code_button.emit("clicked")
                    dialog = win._active_dialog
                    self.assertIsNotNone(dialog)
                    try:
                        self.assertEqual(dialog.get_title(), "Change Activation Code")
                        form = dialog.activation_form
                        self.assertEqual(form.activate_button.get_label(), "Activate New Code")
                        self.assertIsNotNone(form.notice_label)
                        self.assertIn(
                            "current license stays active",
                            form.notice_label.get_label(),
                        )
                        self.assertFalse(form.consent_check.get_active())
                        self.assertFalse(form.activate_button.get_sensitive())
                        self.assertIn("Purchase a license", _all_labels(dialog))

                        # Invalid code fails cleanly without touching existing license
                        form.code_entry.set_text("BAD11-BAD11-BAD11-BAD11")
                        form.consent_check.set_active(True)
                        form.activate_button.emit("clicked")
                        self.assertTrue(form.status_box.get_visible())
                        self.assertIn("not valid", form.status_label.get_label())
                        self.assertEqual(
                            win.current_status.envelope.license_code_suffix,
                            "1111",
                        )
                        self.assertIsNotNone(win.change_code_button)
                        self.assertEqual(toasts, [])

                        # Replacing with another time-limited key updates suffix & keeps Change Code…
                        form.code_entry.set_text("YEAR1-YEAR1-YEAR1-9ABC0")
                        form.activate_button.emit("clicked")
                        self.assertEqual(
                            win.current_status.envelope.license_code_suffix,
                            "9ABC",
                        )
                        self.assertIsNotNone(win.change_code_button)
                        self.assertEqual(toasts, ["Activation code updated"])
                    finally:
                        dialog.destroy()

                    # Replacing with a permanent key removes Change Code… automatically
                    win.change_code_button.emit("clicked")
                    dialog2 = win._active_dialog
                    self.assertIsNotNone(dialog2)
                    try:
                        form2 = dialog2.activation_form
                        form2.code_entry.set_text("A1B2C-D3E4F-56789-7XYZ0")
                        form2.consent_check.set_active(True)
                        form2.activate_button.emit("clicked")
                        labels_final = _all_labels(win)
                        self.assertIn("•••••-•••••-•••••-•7XYZ", labels_final)
                        self.assertIn("Permanently activated", labels_final)
                        self.assertIsNone(win.change_code_button)
                        self.assertNotIn("Change Code…", labels_final)
                        self.assertEqual(
                            toasts,
                            ["Activation code updated", "Activation code updated"],
                        )
                    finally:
                        dialog2.destroy()
            finally:
                win.destroy()

        self.assertEqual(
            submitted_codes,
            [
                "BAD11-BAD11-BAD11-BAD11",
                "YEAR1-YEAR1-YEAR1-9ABC0",
                "A1B2C-D3E4F-56789-7XYZ0",
            ],
        )

    def test_preview_ended_error_renders_cleanly_in_dialog(self):
        community = LicenseStatus(SystemLicenseState.COMMUNITY, False, False)
        reject = ActivationResult(
            outcome=ActivationOutcome.SERVER_REJECTED,
            granted=False,
            error_code="PREVIEW_ENDED",
        )
        with (
            patch.object(aosver_app, "_", side_effect=lambda s: s),
            patch.object(aosver_app.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
            patch.object(GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
        ):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=lambda: community,
                overview_reader=lambda: self.overview,
                activate_code_fn=lambda _code: reject,
            )
            try:
                dialog = win.open_activation_dialog()
                try:
                    form = dialog.activation_form
                    form.code_entry.set_text("11111-11111-11111-11111")
                    form.consent_check.set_active(True)
                    form.activate_button.emit("clicked")
                    self.assertTrue(form.status_box.get_visible())
                    self.assertIn("Public Preview has ended", form.status_label.get_label())
                    self.assertIn("www.anduinos.com/pro", form.status_label.get_label())
                finally:
                    dialog.destroy()
            finally:
                win.destroy()

    def test_state4_pro_features_all_ready_launch_expected_apps(self):
        launched: list[list[str]] = []
        ready = ProEntitlements(
            wallpapers_ready=True,
            offline_updater_installed=True,
            recovery_ready=True,
            disk_encrypted=True,
            kiosk_installed=True,
        )
        with patch.object(aosver_app, "_", side_effect=lambda s: s):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=self._activated_status,
                overview_reader=lambda: self.overview,
                entitlements_reader=lambda: ready,
                launch_app_fn=lambda cmd: (launched.append(list(cmd)) or True),
            )
            try:
                labels = _all_labels(win)
                self.assertIn("Pro Features", labels)
                self.assertIn("Exclusive Wallpapers", labels)
                self.assertIn("Offline Updater", labels)
                self.assertIn("Recovery Environment", labels)
                self.assertIn("Full-Disk Encryption", labels)
                self.assertIn("Kiosk Mode", labels)
                self.assertIn("Enabled", labels)
                self.assertNotIn("Requires a fresh installation to configure", labels)

                self.assertEqual(
                    set(win.entitlement_buttons.keys()),
                    {"wallpapers", "offline-updater", "recovery", "encryption", "kiosk"},
                )
                win.entitlement_buttons["wallpapers"].emit("clicked")
                win.entitlement_buttons["offline-updater"].emit("clicked")
                win.entitlement_buttons["recovery"].emit("clicked")
                win.entitlement_buttons["encryption"].emit("clicked")
                win.entitlement_buttons["kiosk"].emit("clicked")
                self.assertEqual(
                    launched,
                    [
                        ["gnome-control-center", "background"],
                        ["anduinos-offline-updater"],
                        ["anduinos-driver-center", "--page", "recovery"],
                        ["anduinos-driver-center", "--page", "encryption"],
                        ["anduinos-kiosk"],
                    ],
                )
            finally:
                win.destroy()

    def test_state4_upgraded_pro_shows_encryption_warning_and_installs_wallpapers(self):
        ent_state = {
            "current": ProEntitlements(
                wallpapers_ready=False,
                offline_updater_installed=False,
                recovery_ready=False,
                disk_encrypted=False,
            )
        }
        installed_pkgs: list[str] = []

        def fake_install(pkg: str) -> PackageInstallResult:
            installed_pkgs.append(pkg)
            if pkg == "anduinos-wallpapers-pro":
                ent_state["current"] = ProEntitlements(
                    wallpapers_ready=True,
                    offline_updater_installed=False,
                    recovery_ready=False,
                    disk_encrypted=False,
                )
            return PackageInstallResult(ok=True, package=pkg)

        with (
            patch.object(aosver_app, "_", side_effect=lambda s: s),
            patch.object(aosver_app.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
            patch.object(GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
        ):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=self._activated_status,
                overview_reader=lambda: self.overview,
                entitlements_reader=lambda: ent_state["current"],
                install_package_fn=fake_install,
            )
            try:
                labels = _all_labels(win)
                self.assertIn("Requires a fresh installation to configure", labels)
                self.assertNotIn("encryption", win.entitlement_buttons)
                self.assertEqual(win.entitlement_buttons["wallpapers"].get_label(), "Install…")
                self.assertEqual(win.entitlement_buttons["offline-updater"].get_label(), "Install…")
                self.assertEqual(win.entitlement_buttons["recovery"].get_label(), "Set Up…")

                warning_icons = [
                    w for w in _descendants(win)
                    if isinstance(w, Gtk.Image)
                    and w.get_icon_name() == "dialog-warning-symbolic"
                    and w.has_css_class("warning")
                ]
                self.assertEqual(len(warning_icons), 1)

                # Clicking Install… installs anduinos-wallpapers-pro and refreshes UI
                win.entitlement_buttons["wallpapers"].emit("clicked")
                self.assertEqual(installed_pkgs, ["anduinos-wallpapers-pro"])
                self.assertEqual(win.entitlement_buttons["wallpapers"].get_tooltip_text(), "Open Settings")
            finally:
                win.destroy()

    def test_package_install_dialog_streams_progress_and_expands_output_on_failure(self):
        from anduinos_license.entitlements import InstallProgressEvent

        ent = ProEntitlements(
            wallpapers_ready=False,
            offline_updater_installed=False,
            recovery_ready=True,
            disk_encrypted=True,
        )

        def failing_stream_install(pkg: str, *, on_progress=None) -> PackageInstallResult:
            if on_progress is not None:
                on_progress(InstallProgressEvent(phase="update"))
                on_progress(
                    InstallProgressEvent(
                        phase="download",
                        fraction=0.44,
                        status="Retrieving file 1 of 1",
                    )
                )
                on_progress(
                    InstallProgressEvent(
                        log_line="Err:1 https://packages.anduinos.com Connection timed out"
                    )
                )
            return PackageInstallResult(
                ok=False,
                package=pkg,
                error="Connection timed out",
            )

        with (
            patch.object(aosver_app, "_", side_effect=lambda s: s),
            patch.object(aosver_app.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
            patch.object(GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
        ):
            win = self.AboutAnduinOSWindow(
                self.app,
                status_reader=self._activated_status,
                overview_reader=lambda: self.overview,
                entitlements_reader=lambda: ent,
                install_package_fn=failing_stream_install,
            )
            try:
                win.entitlement_buttons["wallpapers"].emit("clicked")
                dlg = win._active_install_dialog
                self.assertIsNotNone(dlg)
                self.assertTrue(dlg.expander.get_expanded())
                self.assertTrue(dlg.close_button.get_visible())
                buf = dlg.log_view.get_buffer()
                text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
                self.assertIn("Connection timed out", text)
                self.assertAlmostEqual(dlg.progress_bar.get_fraction(), 0.44, places=2)
                dlg.close()
            finally:
                win.destroy()


if __name__ == "__main__":
    unittest.main()
