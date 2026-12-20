"""Glass Card v1.3 thin-skin & CSS parse safety tests for anduinos-control-panel."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from anduinos_control_panel.glass import GLASS_CSS


class ControlPanelGlassCardV13Tests(unittest.TestCase):
    def test_glass_css_parses_with_zero_gtk4_errors(self):
        errors: list[str] = []
        provider = Gtk.CssProvider()
        provider.connect(
            "parsing-error",
            lambda _p, section, err: errors.append(f"{section.to_string()}: {err.message}"),
        )
        provider.load_from_string(GLASS_CSS)
        self.assertEqual(errors, [])

    def test_v13_thin_skin_guardrails(self):
        for banned in (
            "overlay-split-view > border",
            "popover > arrow",
            "popover > contents",
            "scale slider",
            "scale trough",
            "color-mix(in oklch",
            "--accent-bg-color:",
            "cp-accent-blue",
        ):
            self.assertNotIn(banned, GLASS_CSS)
        self.assertIn("list.cp-nav-list > row:selected", GLASS_CSS)
        self.assertIn("--popover-bg-color:", GLASS_CSS)


if __name__ == "__main__":
    unittest.main()
