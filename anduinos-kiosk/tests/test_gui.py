"""Headless GTK4/Libadwaita GUI smoke tests for anduinos-kiosk."""

from __future__ import annotations

import unittest
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib  # noqa: E402

from anduinos_kiosk.exit_dialog import KioskExitDialogApp  # noqa: E402
from anduinos_kiosk.gui import KioskApplication, KioskWindow  # noqa: E402


class KioskGuiTests(unittest.TestCase):
    def setUp(self) -> None:
        Adw.init()

    def _make_app(self, *, bypass_payment: bool) -> KioskApplication:
        app = KioskApplication(bypass_payment=bypass_payment)
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        suffix = "".join(c for c in self._testMethodName if c.isalnum())
        app.set_application_id(f"com.anduinos.Kiosk.T{suffix}")
        app.register(None)
        return app

    def test_pro_gate_window_renders_when_unlicensed(self) -> None:
        app = self._make_app(bypass_payment=False)
        with mock.patch("anduinos_kiosk.gui.is_pro_activated", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False):
            win = KioskWindow(app, bypass_payment=False, force_active_view=False)
            self.assertFalse(win._pro_ok)
            self.assertFalse(win._active)
            win.close()

    def test_wizard_presets_and_advanced_auto_expand(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            self.assertTrue(win._pro_ok)
            self.assertEqual(len(win._preset_buttons), 5)

            # Selecting Gaming Console keeps advanced drawer collapsed & system writable
            win._on_select_preset(win._preset_buttons["gaming_console"], "gaming_console")
            self.assertEqual(win.cfg.storage.system_protection, "none")
            self.assertFalse(win._adv_expander.get_expanded())

            # Selecting Advanced Mode automatically expands all advanced controls flat
            win._on_select_preset(win._preset_buttons["advanced"], "advanced")
            self.assertTrue(win._adv_expander.get_expanded())
            win.close()

    def test_active_kiosk_status_exit_view_renders(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_boot", return_value=True), \
             mock.patch("anduinos_kiosk.gui.read_grubenv", return_value={"anduinos_kiosk": "1", "anduinos_kiosk_overlay": "1"}):
            win = KioskWindow(app, bypass_payment=True, force_active_view=True)
            self.assertTrue(win._active)
            win.close()

    def test_exit_dialog_instantiates_without_error(self) -> None:
        dialog_app = KioskExitDialogApp()
        self.assertEqual(dialog_app.get_application_id(), "com.anduinos.Kiosk.ExitDialog")


if __name__ == "__main__":
    unittest.main()
