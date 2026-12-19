"""Unit tests for Glass Card v1.3 tokens, CSS parsing, thin-skin guardrails, and orphan-package policy."""

from __future__ import annotations

from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from anduinos_glass_card_demo.tokens import (
    ACCENT_COLORS,
    BASE_CSS,
    TIER_SPECS,
    VALID_ACCENTS,
    VALID_TIERS,
    GlassTuning,
    build_override_css,
    export_css_snippet,
)


def _parse_gtk_css(css: str) -> list[str]:
    errors: list[str] = []
    provider = Gtk.CssProvider()
    provider.connect(
        "parsing-error",
        lambda _p, section, err: errors.append(f"{section.to_string()}: {err.message}"),
    )
    provider.load_from_string(css)
    return errors


class GlassCardTokensTests(unittest.TestCase):
    def test_base_css_parses_with_zero_gtk4_errors(self):
        self.assertEqual(_parse_gtk_css(BASE_CSS), [])

    def test_v12_baseline_presets_match_specification(self):
        self.assertEqual(
            [GlassTuning.baseline(is_dark=True, tier=t).sidebar_pct for t in ("airy", "focus", "obsidian")],
            [24, 44, 64],
        )
        self.assertEqual(
            [GlassTuning.baseline(is_dark=False, tier=t).sidebar_pct for t in ("airy", "focus", "obsidian")],
            [4, 8, 74],
        )
        self.assertEqual(
            [GlassTuning.baseline(is_dark=True, tier=t).glint_pct for t in ("airy", "focus", "obsidian")],
            [18, 11, 25],
        )
        self.assertEqual(
            [GlassTuning.baseline(is_dark=False, tier=t).glint_pct for t in ("airy", "focus", "obsidian")],
            [4, 9, 14],
        )
        dark_focus = GlassTuning.baseline(is_dark=True, tier="focus")
        self.assertEqual((dark_focus.surface_pct, dark_focus.border_pct, dark_focus.glint_pct, dark_focus.card_radius_px), (5, 9, 11, 14))
        light_focus = GlassTuning.baseline(is_dark=False, tier="focus")
        self.assertEqual((light_focus.surface_pct, light_focus.border_pct, light_focus.glint_pct, light_focus.card_radius_px), (78, 8, 9, 14))

    def test_all_live_override_combinations_parse_cleanly(self):
        for is_dark in (True, False):
            for tier in VALID_TIERS:
                custom = GlassTuning(sidebar_pct=36, surface_pct=12, border_pct=11, glint_pct=8, card_radius_px=16)
                css = build_override_css(is_dark=is_dark, tier=tier, tuning=custom)
                self.assertEqual(_parse_gtk_css(css), [], f"Parse failed for dark={is_dark} tier={tier}")
                self.assertIn("36%", css)
                self.assertIn("16px", css)

    def test_export_snippet_contains_expected_tokens_and_clamps_bounds(self):
        extreme = GlassTuning(sidebar_pct=200, surface_pct=-5, border_pct=99, glint_pct=99, card_radius_px=50)
        snippet = export_css_snippet(is_dark=True, tier="focus", tuning=extreme)
        self.assertIn("rgb(0 0 0 / 90%)", snippet)
        self.assertIn("rgb(255 255 255 / 0%)", snippet)
        self.assertIn("24px", snippet)

    def test_nine_official_accents_and_three_tiers(self):
        self.assertEqual(len(ACCENT_COLORS), 9)
        self.assertEqual(len(VALID_ACCENTS), 9)
        self.assertEqual(set(TIER_SPECS), {"airy", "focus", "obsidian"})
        for _key, _label, bg, dark_fg, light_fg in ACCENT_COLORS:
            self.assertTrue(bg.startswith("oklch("))
            self.assertTrue(dark_fg.startswith("oklch("))
            self.assertTrue(light_fg.startswith("oklch("))

    def test_v13_thin_skin_and_oklch_safety_guardrails(self):
        # GTK 4.22 color-mix(in oklch, ..., transparent) rotates hues toward 0deg; guard against regressions.
        self.assertNotIn("color-mix(in oklch", BASE_CSS)
        # v1.3 Iron Guardrails: ZERO private/internal Libadwaita selectors — rely on official public CSS vars.
        self.assertNotIn("overlay-split-view > border", BASE_CSS)
        self.assertNotIn("popover > arrow", BASE_CSS)
        self.assertNotIn("popover > contents", BASE_CSS)
        self.assertNotIn("scale slider", BASE_CSS)
        self.assertNotIn("scale trough", BASE_CSS)
        self.assertIn("--popover-bg-color: oklch(22% 0.024 255);", BASE_CSS)
        self.assertIn("--popover-bg-color: oklch(99% 0.005 255);", BASE_CSS)
        self.assertIn("list.gcd-nav-list > row:selected", BASE_CSS)
        self.assertIn(".gcd-pill-error", BASE_CSS)

    def test_orphan_package_has_zero_reverse_dependencies_in_repo(self):
        repo_root = Path(__file__).resolve().parents[2]
        offenders: list[str] = []
        for proj in sorted(repo_root.glob("*/*.aosproj")):
            if proj.parent.name == "anduinos-glass-card-demo":
                continue
            root = ET.parse(proj).getroot()
            for tag in ("Dependency", "Recommend", "Suggest"):
                for elem in root.findall(f".//{tag}"):
                    inc = elem.get("Include", "")
                    if "anduinos-glass-card-demo" in inc:
                        offenders.append(f"{proj.relative_to(repo_root)} <{tag} Include='{inc}'>")
        self.assertEqual(offenders, [], "No package may depend on, recommend, or suggest anduinos-glass-card-demo")


if __name__ == "__main__":
    unittest.main()
