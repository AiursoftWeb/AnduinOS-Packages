import unittest
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from anduinos_driver_center.core import PackageState
from anduinos_driver_center.fingerprint import FingerprintDevice, FingerprintState
from anduinos_driver_center.fingerprint_ui import (
    create_fingerprint_page,
    fingerprint_navigation_summary,
    fingerprint_navigation_tone,
)


class _DummyWindow:
    def __init__(self):
        self.toasts: list[str] = []

    def _toast(self, message: str):
        self.toasts.append(message)

    def _page_shell(self, title: str, subtitle: str, icon: str):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.append(content)
        return page, content

    def _add_state_row(self, group, title, subtitle, ok, action_label=None, callback=None):
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        if action_label and callback:
            button = Gtk.Button(label=action_label)
            button.connect("clicked", callback)
            row.add_suffix(button)
        group.add(row)

    def _run_action(self, button, action):
        self.last_action = action


def _collect_texts(widget: Gtk.Widget) -> list[str]:
    texts: list[str] = []
    if isinstance(widget, Gtk.Label):
        text = widget.get_text()
        if text:
            texts.append(text)
    if isinstance(widget, Gtk.Button):
        label = widget.get_label()
        if label:
            texts.append(label)
    if isinstance(widget, Adw.PreferencesGroup):
        if widget.get_title():
            texts.append(widget.get_title())
        if widget.get_description():
            texts.append(widget.get_description())
    if isinstance(widget, Adw.ActionRow):
        if widget.get_title():
            texts.append(widget.get_title())
        if widget.get_subtitle():
            texts.append(widget.get_subtitle())
    child = widget.get_first_child()
    while child is not None:
        texts.extend(_collect_texts(child))
        child = child.get_next_sibling()
    return texts


class FingerprintUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Adw.init()

    def test_supported_ready_page_renders_open_user_settings_and_packages(self):
        state = FingerprintState(
            supported_devices=(
                FingerprintDevice("Synaptics Sensors", supported=True, usb_id="06cb:00bd"),
            ),
            packages=(
                PackageState("fprintd", True, "1.94.5-4"),
                PackageState("libpam-fprintd", True, "1.94.5-4"),
                PackageState("libfprint-2-2", True, "1:1.95.1+tod1-0ubuntu2"),
                PackageState("libfprint-2-tod1", True, "1:1.95.1+tod1-0ubuntu2"),
            ),
            service_state="inactive",
            service_unit_present=True,
        )
        self.assertEqual(fingerprint_navigation_summary(state), "Fingerprint support ready")
        self.assertIsNone(fingerprint_navigation_tone(state))

        page = create_fingerprint_page(_DummyWindow(), state)
        texts = "\n".join(_collect_texts(page))
        self.assertIn("Synaptics Sensors", texts)
        self.assertIn("Open User Settings", texts)
        self.assertIn("fprintd", texts)
        self.assertIn("Available (on-demand)", texts)

    def test_unsupported_page_renders_goodix_notice_and_search_links(self):
        state = FingerprintState(
            unsupported_devices=(
                FingerprintDevice(
                    name="Goodix Fingerprint Device",
                    supported=False,
                    usb_id="27c6:5335",
                    manufacturer="Shenzhen Goodix Technology Co.,Ltd.",
                ),
            ),
            packages=(PackageState("fprintd", True, "1.94.5-4"),),
            service_state="inactive",
            service_unit_present=True,
        )
        self.assertEqual(fingerprint_navigation_summary(state), "Unsupported hardware")
        self.assertIsNone(fingerprint_navigation_tone(state))

        page = create_fingerprint_page(_DummyWindow(), state)
        texts = "\n".join(_collect_texts(page))
        self.assertIn("Goodix Fingerprint Device", texts)
        self.assertIn("27c6:5335", texts)
        self.assertIn("Copy USB ID", texts)
        self.assertIn("Search Web for Linux Driver", texts)
        self.assertIn("Linux Hardware Database", texts)
        self.assertIn("libfprint Unsupported Devices", texts)
        self.assertIn("at your own risk", texts)

    def test_supported_missing_packages_shows_warning_tone_and_install_button(self):
        state = FingerprintState(
            supported_devices=(
                FingerprintDevice("Synaptics Sensors", supported=True, usb_id="06cb:00bd"),
            ),
            packages=(
                PackageState("fprintd", False, None),
                PackageState("libpam-fprintd", False, None),
            ),
            service_state="not-found",
            service_unit_present=False,
        )
        self.assertEqual(fingerprint_navigation_summary(state), "Support needs attention")
        self.assertEqual(fingerprint_navigation_tone(state), "warning")

        win = _DummyWindow()
        page = create_fingerprint_page(win, state)
        texts = "\n".join(_collect_texts(page))
        self.assertIn("Install Fingerprint Support", texts)

    def test_unverified_usb_reader_shows_repair_instead_of_unsupported_claim(self):
        state = FingerprintState(
            unverified_devices=(
                FingerprintDevice("Synaptics Fingerprint Reader", supported=False, usb_id="06cb:00bd"),
            ),
            packages=(
                PackageState("fprintd", False, None),
                PackageState("libpam-fprintd", False, None),
            ),
            service_state="not-found",
            service_unit_present=False,
        )
        self.assertEqual(fingerprint_navigation_summary(state), "Support needs attention")
        self.assertEqual(fingerprint_navigation_tone(state), "warning")

        win = _DummyWindow()
        page = create_fingerprint_page(win, state)
        texts = "\n".join(_collect_texts(page))
        self.assertIn("Synaptics Fingerprint Reader", texts)
        self.assertIn("Install Fingerprint Support", texts)
        self.assertNotIn("Unsupported Fingerprint Hardware", texts)

    def test_copy_usb_id_updates_button_label_non_blocking(self):
        from anduinos_driver_center.fingerprint_ui import _copy_text

        button = Gtk.Button(label="Copy USB ID")
        _copy_text(button, "27c6:5335")
        self.assertEqual(button.get_label(), "Copied to clipboard")


if __name__ == "__main__":
    unittest.main()
