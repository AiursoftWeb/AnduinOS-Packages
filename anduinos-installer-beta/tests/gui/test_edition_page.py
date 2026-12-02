"""GTK4 GUI tests for the installer AnduinOS Pro activation page."""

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

    def test_pro_activation_handles_rejected_offline_and_online_outcomes(self):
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
                "7-device limit",
            ),
            (
                "offline-approved",
                ActivationResult(
                    outcome=ActivationOutcome.OFFLINE_APPROVED,
                    granted=True,
                    signed_license=None,
                    license_code_suffix="7XYZ",
                ),
                True,
                "offline",
                None,
                "",
            ),
            (
                "online-activated",
                ActivationResult(
                    outcome=ActivationOutcome.ONLINE_ACTIVATED,
                    granted=True,
                    signed_license={"payload": "abc", "signature": "def"},
                    license_code_suffix="7XYZ",
                ),
                True,
                "online",
                {"payload": "abc", "signature": "def"},
                "",
            ),
        )

        for label, result, expected_pro, expected_mode, expected_lic, expected_err in cases:
            with self.subTest(label=label):
                shared = self._base_shared()
                nav = Adw.NavigationView()
                with (
                    patch.object(license_ui, "activate_for_installer", return_value=result),
                    patch.object(license_ui.threading, "Thread", side_effect=lambda *, target, **kw: Mock(start=target)),
                    patch.object(license_ui.GLib, "idle_add", side_effect=lambda fn, *a: fn(*a)),
                ):
                    page = pages.build_edition_page(shared, nav)
                    nav.add(page)
                    widget = page.activation_widget
                    footer = next(w for w in _descendants(page) if w.has_css_class("wizard-navigation"))

                    widget.pro_radio.set_active(True)
                    self.assertFalse(footer.next_button.get_sensitive())
                    self.assertFalse(widget.activate_button.get_sensitive())

                    # Auto-formatting applies hyphens & uppercase
                    widget.code_entry.set_text("a1b2cd3e4f567897xyz0")
                    self.assertEqual(widget.code_entry.get_text(), "A1B2C-D3E4F-56789-7XYZ0")
                    self.assertTrue(widget.activate_button.get_sensitive())

                    widget.activate_button.emit("clicked")

                    self.assertEqual(shared["has_pro_entitlement"], expected_pro)
                    self.assertEqual(shared["pro_activation_mode"], expected_mode)
                    self.assertEqual(shared["pro_signed_license"], expected_lic)
                    self.assertEqual(footer.next_button.get_sensitive(), expected_pro)
                    if expected_err:
                        self.assertTrue(widget.feedback_label.get_visible())
                        self.assertIn(expected_err, widget.feedback_label.get_label())
                    else:
                        self.assertFalse(widget.feedback_label.get_visible())


if __name__ == "__main__":
    unittest.main()
