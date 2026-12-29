"""Verify OOBE security firewall info button/popover and truthful privacy pledge."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


class _FakeSettings:
    def __init__(self, schema_id: str) -> None:
        self.schema_id = schema_id
        self._values: dict[str, object] = {}

    def get_boolean(self, key: str) -> bool:
        return bool(self._values.get(key, False))

    def set_boolean(self, key: str, value: bool) -> None:
        self._values[key] = bool(value)

    def get_string(self, key: str) -> str:
        return str(self._values.get(key, "nothing"))

    def set_string(self, key: str, value: str) -> None:
        self._values[key] = str(value)


SCRIPT = Path(__file__).resolve().parents[2] / "assets" / "anduinos-oobe"
loader = importlib.machinery.SourceFileLoader("oobe_security_privacy", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
oobe = importlib.util.module_from_spec(spec)
loader.exec_module(oobe)


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


class SecurityAndPrivacyPageGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not oobe.Gtk.init_check() or oobe.Gdk.Display.get_default() is None:
            raise unittest.SkipTest("GTK display unavailable; run with xvfb-run")
        oobe.Adw.init()

    def test_oobe_css_parses_with_zero_errors(self):
        errors = []
        provider = oobe.Gtk.CssProvider()
        provider.connect(
            "parsing-error",
            lambda _p, _sec, err: errors.append(str(err)),
        )
        provider.load_from_string(oobe._oobe_shell.OOBE_CSS)
        self.assertEqual(errors, [])

    def test_security_page_firewall_row_has_info_button_before_switch(self):
        with patch.object(
            oobe.Gio.Settings, "new", side_effect=lambda schema: _FakeSettings(schema)
        ):
            page = oobe.create_security_page()
        fw_rows = [
            w for w in _walk(page)
            if isinstance(w, oobe.Adw.ActionRow)
            and w.get_title() == oobe._("Network Firewall (UFW)")
        ]
        self.assertEqual(len(fw_rows), 1)
        fw_row = fw_rows[0]

        info_buttons = [
            w for w in _walk(fw_row)
            if isinstance(w, oobe.Gtk.MenuButton)
            and w.has_css_class("oobe-info-btn")
        ]
        self.assertEqual(len(info_buttons), 1)
        info_btn = info_buttons[0]
        self.assertEqual(info_btn.get_icon_name(), "info-outline-symbolic")
        self.assertTrue(info_btn.has_css_class("flat"))
        self.assertTrue(info_btn.has_css_class("circular"))
        self.assertTrue(info_btn.has_css_class("oobe-info-btn"))

        tooltip = info_btn.get_tooltip_text() or ""
        self.assertIn(oobe._("Why is the firewall off by default?"), tooltip)
        self.assertIn("remote-login or public server services", tooltip)
        self.assertNotIn("open ports by default", tooltip)

        popover = info_btn.get_popover()
        self.assertIsNotNone(popover)
        popover_labels = [
            w.get_label() for w in _walk(popover)
            if isinstance(w, oobe.Gtk.Label)
        ]
        self.assertTrue(
            any("Why is the firewall off by default?" in lbl for lbl in popover_labels)
        )
        self.assertTrue(
            any("remote-login or public server services" in lbl for lbl in popover_labels)
        )
        self.assertFalse(
            any("open ports by default" in lbl for lbl in popover_labels)
        )

        # Ensure the info button precedes the Switch so all 3 switches stay right-aligned.
        suffix_box = info_btn.get_parent()
        siblings = []
        child = suffix_box.get_first_child()
        while child is not None:
            siblings.append(type(child).__name__)
            child = child.get_next_sibling()
        self.assertLess(siblings.index("MenuButton"), siblings.index("Switch"))

    def test_privacy_page_uses_truthful_firewall_pledge(self):
        page = oobe.create_privacy_page()
        labels = [
            w.get_label() for w in _walk(page)
            if isinstance(w, oobe.Gtk.Label)
        ]
        self.assertTrue(
            any("No remote-login servers enabled by default" in lbl for lbl in labels),
            f"Expected truthful pledge in labels: {labels}",
        )
        self.assertFalse(
            any("Zero open ports" in lbl for lbl in labels),
            f"Stale Zero open ports claim still present in labels: {labels}",
        )
        self.assertFalse(
            any("defended" in lbl for lbl in labels),
            f"Stale defended claim still present in labels: {labels}",
        )

    def test_privacy_page_offline_pledge_has_info_popover(self):
        page = oobe.create_privacy_page()
        labels = [
            w.get_label() for w in _walk(page)
            if isinstance(w, oobe.Gtk.Label)
        ]
        self.assertTrue(
            any("No mandatory internet connection — works offline by default" in lbl for lbl in labels),
            f"Expected concise offline pledge in labels: {labels}",
        )
        self.assertFalse(
            any("does not contact AIURSOFT servers except for updates" in lbl for lbl in labels),
            f"Overbroad claim still present in labels: {labels}",
        )

        info_buttons = [
            w for w in _walk(page)
            if isinstance(w, oobe.Gtk.MenuButton)
            and w.has_css_class("oobe-info-btn")
        ]
        self.assertEqual(len(info_buttons), 1)
        info_btn = info_buttons[0]
        self.assertEqual(info_btn.get_icon_name(), "info-outline-symbolic")
        popover = info_btn.get_popover()
        self.assertIsNotNone(popover)
        popover_labels = [
            w.get_label() for w in _walk(popover)
            if isinstance(w, oobe.Gtk.Label)
        ]
        self.assertTrue(any("When does AnduinOS contact AIURSOFT?" in lbl for lbl in popover_labels))
        self.assertTrue(any("optional feedback" in lbl and "Pro activation" in lbl for lbl in popover_labels))


if __name__ == "__main__":
    unittest.main()
