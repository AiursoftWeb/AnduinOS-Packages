"""Verify OOBE velvet shell, 6-stage sidebar navigation, and Pro visual differentiation."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / "assets" / "anduinos-oobe"
loader = importlib.machinery.SourceFileLoader("oobe_velvet_shell", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
oobe = importlib.util.module_from_spec(spec)
loader.exec_module(oobe)


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


class VelvetShellAndProTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not oobe.Gtk.init_check() or oobe.Gdk.Display.get_default() is None:
            raise unittest.SkipTest("GTK display unavailable; run with xvfb-run")
        oobe.Adw.init()

    def settle(self):
        loop = oobe.GLib.MainLoop()
        oobe.GLib.timeout_add(80, lambda: (loop.quit(), False)[1])
        loop.run()

    def _build_window(self, *, is_oobe: bool, is_pro: bool):
        with (
            patch.object(oobe._oobe_shell, "detect_pro_edition", return_value=is_pro),
            patch.object(oobe, "internet_connection_ready", return_value=True),
            patch.object(oobe, "is_chinese_locale", return_value=False),
            patch.object(oobe, "is_arm64", return_value=False),
        ):
            win = oobe.OobeWindow(None, is_oobe)
        self.addCleanup(win.destroy)
        win.present()
        self.settle()
        return win

    def test_standard_shell_has_six_stage_sidebar_and_pro_upsell_link(self):
        win = self._build_window(is_oobe=True, is_pro=False)
        self.assertTrue(win.has_css_class("oobe-window"))
        self.assertFalse(win.has_css_class("oobe-pro"))
        self.assertTrue(win.split_view.get_show_sidebar())
        self.assertGreaterEqual(win.sidebar.get_width(), 220)
        self.assertEqual(len(win.sidebar._rows), 6)
        sidebar_labels = [
            w.get_label()
            for w in _walk(win.sidebar)
            if isinstance(w, oobe.Gtk.Label)
        ]
        self.assertIn("AnduinOS", sidebar_labels)
        self.assertIn(oobe._("Welcome Center"), sidebar_labels)
        self.assertNotIn(oobe._("AnduinOS Setup"), sidebar_labels)
        appearance_page = oobe.create_appearance_page()
        theme_cards = [
            w for w in _walk(appearance_page)
            if isinstance(w, oobe.Gtk.ToggleButton) and w.has_css_class("oobe-theme-card")
        ]
        self.assertEqual(len(theme_cards), 2)
        self.assertFalse(hasattr(win, "dots"))
        self.assertFalse(win.bottom_bar.get_visible())

        support_page = oobe.create_support_page(is_pro=False)
        titles = [
            w.get_title()
            for w in _walk(support_page)
            if isinstance(w, oobe.Adw.ActionRow)
        ]
        self.assertIn(oobe._("Buy AnduinOS 2 Pro"), titles)
        self.assertNotIn("Buy AnduinOS Enterprise Edition", titles)
        open_buttons = [
            w for w in _walk(support_page)
            if isinstance(w, oobe.Gtk.Button) and w.get_label() == oobe._("Open")
        ]
        self.assertEqual(open_buttons, [])

        finish_page = oobe.create_finish_page(lambda: None, is_pro=False)
        self.assertTrue(getattr(finish_page, "_hide_next", False))

    def test_pro_edition_uses_pro_shell_hides_upsell_and_shows_pro_welcome(self):
        win = self._build_window(is_oobe=True, is_pro=True)
        self.assertTrue(win.has_css_class("oobe-pro"))

        welcome_page = win._content_page(win._pages[0])
        labels = [
            w.get_label()
            for w in _walk(welcome_page)
            if isinstance(w, oobe.Gtk.Label)
        ]
        self.assertIn("AnduinOS 2 Pro", labels)
        self.assertIn(oobe._("Welcome to AnduinOS 2 Pro."), labels)
        self.assertTrue(Path(oobe._icon("welcome-pro.svg")).is_file())

        support_page = oobe.create_support_page(is_pro=True)
        titles = [
            w.get_title()
            for w in _walk(support_page)
            if isinstance(w, oobe.Adw.ActionRow)
        ]
        self.assertNotIn(oobe._("Buy AnduinOS 2 Pro"), titles)

    def test_welcome_center_sidebar_jumps_directly_to_any_stage(self):
        win = self._build_window(is_oobe=False, is_pro=False)
        # Click stage 4 (Privacy & Community) directly from page 0.
        landed = []
        win.carousel.connect("page-changed", lambda _c, idx: landed.append(idx))
        win.sidebar._rows[4][1].emit("clicked")
        for _ in range(25):
            self.settle()
            if landed:
                break
        idx = int(round(win.carousel.get_position()))
        current = win._content_page(win._pages[idx])
        self.assertEqual(getattr(current, "_oobe_page_name", None), "privacy")

    def test_bypass_payment_forces_pro_mode_without_license(self):
        with (
            patch.object(oobe._oobe_shell, "detect_pro_edition", return_value=False),
            patch.object(oobe, "internet_connection_ready", return_value=True),
            patch.object(oobe, "is_chinese_locale", return_value=False),
            patch.object(oobe, "is_arm64", return_value=False),
        ):
            win = oobe.OobeWindow(None, True, bypass_payment=True)
        self.addCleanup(win.destroy)
        win.present()
        self.settle()
        self.assertTrue(win.is_pro)
        self.assertTrue(win.has_css_class("oobe-pro"))
        welcome_page = win._content_page(win._pages[0])
        labels = [
            w.get_label()
            for w in _walk(welcome_page)
            if isinstance(w, oobe.Gtk.Label)
        ]
        self.assertIn("AnduinOS 2 Pro", labels)
        self.assertIn(oobe._("Welcome to AnduinOS 2 Pro."), labels)
        self.assertTrue(Path(oobe._icon("welcome-pro.svg")).is_file())

    def test_sidebar_shows_start_window_controls_when_buttons_on_left(self):
        win = self._build_window(is_oobe=False, is_pro=False)
        gtk_settings = oobe.Gtk.Settings.get_default()
        orig_layout = gtk_settings.get_property("gtk-decoration-layout")
        try:
            gtk_settings.set_property("gtk-decoration-layout", "close,minimize,maximize:")
            self.settle()
            self.assertFalse(win.sidebar._start_controls.get_empty())
            self.assertTrue(win.sidebar._start_controls_handle.get_visible())
            self.assertTrue(win.sidebar.has_css_class("has-start-controls"))

            gtk_settings.set_property("gtk-decoration-layout", ":minimize,maximize,close")
            self.settle()
            self.assertTrue(win.sidebar._start_controls.get_empty())
            self.assertFalse(win.sidebar._start_controls_handle.get_visible())
            self.assertFalse(win.sidebar.has_css_class("has-start-controls"))
        finally:
            gtk_settings.set_property("gtk-decoration-layout", orig_layout)

    def test_appearance_page_cards_align_vertically_and_highlight_active_layout(self):
        win = self._build_window(is_oobe=False, is_pro=True)
        # Jump to Appearance & System stage (stage index 1 -> appearance page).
        win.sidebar._rows[1][1].emit("clicked")
        for _ in range(25):
            self.settle()
        idx = int(round(win.carousel.get_position()))
        page = win._content_page(win._pages[idx])
        self.assertEqual(getattr(page, "_oobe_page_name", None), "appearance")

        # All 4 card bands must share the exact same left edge and width.
        ok0, b_theme = page._theme_box.compute_bounds(win)
        ok1, b_scale = page._display_scaling_group.compute_bounds(win)
        ok2, b_prev = page._preview_card.compute_bounds(win)
        ok3, b_layout = page._layout_group.compute_bounds(win)
        self.assertTrue(ok0 and ok1 and ok2 and ok3)
        for bounds in (b_scale, b_prev, b_layout):
            self.assertAlmostEqual(b_theme.get_x(), bounds.get_x(), delta=1.0)
            self.assertAlmostEqual(b_theme.get_width(), bounds.get_width(), delta=1.0)

        # Active layout toggle must carry suggested-action highlight; inactive must not.
        active_btns = [
            b for b in (page._btn_classic, page._btn_modern) if b.get_active()
        ]
        inactive_btns = [
            b for b in (page._btn_classic, page._btn_modern) if not b.get_active()
        ]
        self.assertEqual(len(active_btns), 1)
        self.assertEqual(len(inactive_btns), 1)
        self.assertTrue(active_btns[0].has_css_class("suggested-action"))
        self.assertFalse(inactive_btns[0].has_css_class("suggested-action"))

    def test_bottom_bar_hairline_is_full_width_with_symmetric_button_padding(self):
        win = self._build_window(is_oobe=True, is_pro=False)
        win._nav_next()
        for _ in range(25):
            self.settle()
            if win.bottom_bar.get_visible() and win.back_btn.get_visible():
                break

        self.assertTrue(win.bottom_bar.get_visible())
        self.assertTrue(win.bottom_bar.has_css_class("oobe-bottom-bar"))
        self.assertEqual(win.bottom_bar.get_margin_top(), 0)
        self.assertEqual(win.bottom_bar.get_margin_bottom(), 0)
        self.assertEqual(win.bottom_bar.get_margin_start(), 0)
        self.assertEqual(win.bottom_bar.get_margin_end(), 0)

        content_width = win.split_view.get_content().get_width()
        self.assertGreater(content_width, 400)
        self.assertAlmostEqual(win.bottom_bar.get_width(), content_width, delta=1.0)

        bar_height = win.bottom_bar.get_height()
        for btn in (win.back_btn, win.next_btn):
            self.assertTrue(btn.get_visible())
            ok, bounds = btn.compute_bounds(win.bottom_bar)
            self.assertTrue(ok)
            top_gap = bounds.get_y()
            bottom_gap = bar_height - (bounds.get_y() + bounds.get_height())
            self.assertGreaterEqual(top_gap, 15.0)
            self.assertGreaterEqual(bottom_gap, 15.0)


if __name__ == "__main__":
    unittest.main()
