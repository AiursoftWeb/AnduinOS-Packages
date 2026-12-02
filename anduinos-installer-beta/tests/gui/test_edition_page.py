"""GTK4 GUI tests for the installer AnduinOS Pro Step A precheck page."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

import license_ui
import pages
from anduinos_license.client import ActivationOutcome, ActivationResult


def _settle():
    context = GLib.MainContext.default()
    while context.pending():
        context.iteration(False)


def _descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _descendants(child)
        child = child.get_next_sibling()


class EditionPageGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()

    def _base_shared(self, **overrides):
        shared = {
            "lang": "en_US",
            "hostname": "test-pc",
            "has_pro_entitlement": False,
            "pro_bypass_payment": False,
            "pro_activation_mode": "community",
            "pro_activation_code": None,
            "pro_signed_license": None,
            "pro_license_suffix": "",
            "_page_route_initialized": True,
            "_network_page_planned": False,
        }
        shared.update(overrides)
        return shared

    def test_community_default_allows_one_click_next_to_disk(self):
        nav = Adw.NavigationView()
        shared = self._base_shared()
        page = pages.build_edition_page(shared, nav)
        nav.add(page)
        _settle()

        footer = next(w for w in _descendants(page) if w.has_css_class("wizard-navigation"))
        self.assertTrue(footer.next_button.get_sensitive())
        self.assertFalse(shared["has_pro_entitlement"])

        disk_page = Adw.NavigationPage(title="Disk")
        with patch("pages.build_disk_page", return_value=disk_page):
            footer.next_button.emit("clicked")
        _settle()
        self.assertIs(nav.get_visible_page(), disk_page)

    def test_pro_step_a_requires_privacy_consent_and_handles_all_precheck_outcomes(self):
        cases = (
            (
                "rejected-revoked",
                ActivationResult(
                    outcome=ActivationOutcome.SERVER_REJECTED,
                    granted=False,
                    error_code="REVOKED",
                ),
                False,
                "community",
                None,
                "revoked",
            ),
            (
                "rejected-limit",
                ActivationResult(
                    outcome=ActivationOutcome.SERVER_REJECTED,
                    granted=False,
                    error_code="ACTIVE_LIMIT_REACHED",
                ),
                False,
                "community",
                None,
                "7 active devices",
            ),
            (
                "offline-approved",
                ActivationResult(
                    outcome=ActivationOutcome.OFFLINE_APPROVED,
                    granted=True,
                    signed_license=None,
                    license_code_suffix="XYZ0",
                ),
                True,
                "offline",
                "A1B2CD3E4F567897XYZ0",
                "",
            ),
            (
                "online-eligible",
                ActivationResult(
                    outcome=ActivationOutcome.ONLINE_ELIGIBLE,
                    granted=True,
                    signed_license=None,
                    license_code_suffix="XYZ0",
                ),
                True,
                "online",
                "A1B2CD3E4F567897XYZ0",
                "",
            ),
        )

        for label, result, expected_pro, expected_mode, expected_code, expected_err in cases:
            with self.subTest(label=label):
                shared = self._base_shared()
                nav = Adw.NavigationView()
                with (
                    patch.object(license_ui, "precheck_for_installer", return_value=result),
                    patch.object(license_ui.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
                    patch.object(license_ui.GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
                ):
                    page = pages.build_edition_page(shared, nav)
                    nav.add(page)
                    widget = page.activation_widget
                    footer = next(w for w in _descendants(page) if w.has_css_class("wizard-navigation"))

                    widget.pro_radio.set_active(True)
                    self.assertFalse(footer.next_button.get_sensitive())
                    self.assertFalse(widget.consent_check.get_active())
                    self.assertFalse(widget.activate_button.get_sensitive())

                    # Auto-formatting applies hyphens & uppercase, but consent is still required!
                    widget.code_entry.set_text("a1b2cd3e4f567897xyz0")
                    self.assertEqual(widget.code_entry.get_text(), "A1B2C-D3E4F-56789-7XYZ0")
                    self.assertFalse(widget.activate_button.get_sensitive())

                    # Ticking privacy consent enables verification
                    widget.consent_check.set_active(True)
                    self.assertTrue(widget.activate_button.get_sensitive())

                    widget.activate_button.emit("clicked")

                    self.assertEqual(shared["has_pro_entitlement"], expected_pro)
                    self.assertEqual(shared["pro_activation_mode"], expected_mode)
                    self.assertEqual(shared["pro_activation_code"], expected_code)
                    self.assertIsNone(shared["pro_signed_license"])
                    self.assertEqual(footer.next_button.get_sensitive(), expected_pro)
                    if expected_err:
                        self.assertTrue(widget.error_label.get_visible())
                        self.assertIn(expected_err, widget.error_label.get_label())
                    else:
                        self.assertFalse(widget.error_label.get_visible())


if __name__ == "__main__":
    unittest.main()
