"""GUI behavior tests for AnduinOS Glass Card Showcase."""

from __future__ import annotations

import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from anduinos_glass_card_demo.app import GlassCardShowcaseApp, GlassCardShowcaseWindow
from anduinos_glass_card_demo.tokens import GlassTuning


def _pump() -> None:
    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)


class GlassCardShowcaseGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Adw.init()
        cls.app = GlassCardShowcaseApp()
        cls.app.set_application_id(None)
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        self.win = GlassCardShowcaseWindow(self.app)
        _pump()

    def tearDown(self):
        self.win.close()
        _pump()

    def test_tiers_accents_and_theme_classes_switch_cleanly(self):
        self.win.set_dark_mode(True)
        _pump()
        self.assertTrue(self.win.has_css_class("gcd-dark"))

        for tier in ("airy", "focus", "obsidian"):
            self.win.set_tier(tier)
            _pump()
            self.assertTrue(self.win.has_css_class(f"gcd-tier-{tier}"))
            self.assertEqual(self.win.current_tier, tier)

        self.win.set_accent("purple")
        _pump()
        self.assertTrue(self.win.has_css_class("gcd-accent-purple"))

        self.win.set_dark_mode(False)
        _pump()
        self.assertTrue(self.win.has_css_class("gcd-light"))

    def test_obsidian_locks_unified_palette_and_restores_accents_on_focus(self):
        self.win.set_tier("obsidian")
        _pump()
        self.assertEqual(self.win._accent_stack.get_visible_child_name(), "obsidian")

        self.win.set_tier("focus")
        _pump()
        self.assertEqual(self.win._accent_stack.get_visible_child_name(), "dots")

    def test_live_token_lab_sliders_override_and_reset_baseline(self):
        self.win.set_dark_mode(True)
        self.win.set_tier("focus")
        self.win.select_page("lab")
        _pump()

        self.win._sliders["sidebar"].set_value(38)
        self.win._sliders["surface"].set_value(8)
        self.win._sliders["radius"].set_value(18)
        _pump()

        self.assertEqual(self.win.current_tuning.sidebar_pct, 38)
        self.assertEqual(self.win.current_tuning.surface_pct, 8)
        self.assertEqual(self.win.current_tuning.card_radius_px, 18)
        buf = self.win._code_buffer
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        self.assertIn("rgb(0 0 0 / 38%)", text)
        self.assertIn("18px", text)

        self.win.reset_current_tuning()
        _pump()
        self.assertEqual(self.win.current_tuning, GlassTuning.baseline(is_dark=True, tier="focus"))

    def test_sidebar_uses_standard_navigation_listbox_and_filters_sections(self):
        self.assertIsInstance(self.win._nav_list, Gtk.ListBox)
        self.assertTrue(self.win._nav_list.has_css_class("navigation-sidebar"))
        self.assertIsInstance(self.win._accent_dots["blue"].get_child(), Gtk.DrawingArea)

        self.win._nav_list.select_row(self.win._nav_rows["components"])
        _pump()
        self.assertEqual(self.win._stack.get_visible_child_name(), "components")

        self.win._search_entry.set_text("token")
        _pump()
        self.assertTrue(self.win._nav_rows["lab"].get_visible())
        self.assertFalse(self.win._nav_rows["overview"].get_visible())

        self.win._search_entry.set_text("")
        _pump()
        self.assertTrue(self.win._nav_rows["overview"].get_visible())

        modal = self.win.build_single_page_preview()
        self.assertIsInstance(modal, Adw.Window)
        self.assertTrue(modal.has_css_class("gcd-modal"))
        modal.destroy()

    def test_start_window_controls_hosted_in_sidebar(self):
        self.assertIsInstance(self.win._start_controls, Gtk.WindowControls)
        self.assertEqual(self.win._start_controls.get_side(), Gtk.PackType.START)

    def test_window_minimum_width_never_exceeds_default_width(self):
        for page in ("overview", "components", "lab"):
            self.win.select_page(page)
            _pump()
            min_w, _nat_w, _b1, _b2 = self.win.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(
                min_w,
                1000,
                f"Page {page!r} minimum window width {min_w}px risks right-edge clipping",
            )


if __name__ == "__main__":
    unittest.main()
