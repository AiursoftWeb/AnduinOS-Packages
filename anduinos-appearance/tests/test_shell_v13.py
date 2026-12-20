"""Glass Card v1.3 thin-skin & CSS parse safety tests for anduinos-appearance."""

from __future__ import annotations

import unittest

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from anduinos_appearance.shell import ACCENT_COLORS, APPEARANCE_CSS


class AppearanceGlassCardV13Tests(unittest.TestCase):
    def test_appearance_css_parses_with_zero_gtk4_errors(self):
        errors: list[str] = []
        provider = Gtk.CssProvider()
        provider.connect(
            'parsing-error',
            lambda _p, section, err: errors.append(f'{section.to_string()}: {err.message}'),
        )
        provider.load_from_string(APPEARANCE_CSS)
        self.assertEqual(errors, [])

    def test_v13_thin_skin_bans_private_internal_selectors(self):
        for banned in (
            'overlay-split-view > border',
            'popover > arrow',
            'popover > contents',
            'scale slider',
            'scale trough',
            'color-mix(in oklch',
        ):
            self.assertNotIn(banned, APPEARANCE_CSS)
        self.assertIn('list.appearance-nav-list > row:selected', APPEARANCE_CSS)
        self.assertIn('--popover-bg-color:', APPEARANCE_CSS)
        self.assertEqual(len(ACCENT_COLORS), 9)

    def test_accent_dots_declare_accessible_labels_for_atspi(self):
        import inspect
        from anduinos_appearance.shell import build_accent_color_dots

        source = inspect.getsource(build_accent_color_dots)
        self.assertIn('Gtk.AccessibleProperty.LABEL', source)


if __name__ == '__main__':
    unittest.main()
