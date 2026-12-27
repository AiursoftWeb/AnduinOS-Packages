"""Packaging contract tests for the anduinos-gnome-extensions metapackage."""

from pathlib import Path
import unittest
import xml.etree.ElementTree as ET


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_PATH = PACKAGE_ROOT / "anduinos-gnome-extensions.aosproj"
LEGACY_SUITES = {"noble-addon", "resolute-addon", "stonking-addon"}
DING_GTK3 = "gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos"
DING_GTK4 = "gnome-shell-extension-desktop-icons-ng-anduinos"


class GnomeExtensionsContractTests(unittest.TestCase):
    def test_ding_gtk3_alternatives_are_scoped_to_legacy_suites_only(self):
        tree = ET.parse(PROJECT_PATH)
        recommends = tree.findall(".//Recommend")

        gtk3_first = f"{DING_GTK3} | {DING_GTK4}"
        gtk4_first = f"{DING_GTK4} | {DING_GTK3}"

        gtk3_first_conds = [
            elem.attrib.get("Condition", "")
            for elem in recommends
            if elem.attrib.get("Include") == gtk3_first
        ]
        self.assertEqual(
            set(gtk3_first_conds),
            {"'$(Suite)' == 'noble-addon'", "'$(Suite)' == 'resolute-addon'"},
            "GTK 3-first DING Recommends must be scoped strictly to noble and resolute",
        )
        self.assertEqual(len(gtk3_first_conds), 2)

        gtk4_first_conds = [
            elem.attrib.get("Condition", "")
            for elem in recommends
            if elem.attrib.get("Include") == gtk4_first
        ]
        self.assertEqual(
            gtk4_first_conds,
            ["'$(Suite)' == 'stonking-addon'"],
            "Stonking keeps GTK 4-first with GTK 3 fallback for Resolute -> Stonking upgrades",
        )

        # No unconditional or negated-suite Recommend may pull in GTK 3 DING.
        for elem in recommends:
            include = elem.attrib.get("Include", "")
            if DING_GTK3 in include:
                cond = elem.attrib.get("Condition", "")
                self.assertIn(
                    cond,
                    {f"'$(Suite)' == '{suite}'" for suite in LEGACY_SUITES},
                    f"GTK 3 DING Recommend {include!r} must use an explicit legacy suite condition, got {cond!r}",
                )

        # Any future suite beyond stonking-addon (Ubuntu 27.04+) must declare
        # GTK 4-only DING explicitly.
        target_suites = set((tree.findtext(".//TargetSuites") or "").split())
        future_suites = target_suites - LEGACY_SUITES
        for suite in future_suites:
            cond = f"'$(Suite)' == '{suite}'"
            matched = [
                elem
                for elem in recommends
                if elem.attrib.get("Include") == DING_GTK4
                and elem.attrib.get("Condition") == cond
            ]
            self.assertEqual(
                len(matched),
                1,
                f"Post-stonking suite {suite!r} must recommend GTK 4 DING ({DING_GTK4}) only",
            )

    def test_retired_brgvos_accent_extensions_are_not_recommended(self):
        tree = ET.parse(PROJECT_PATH)
        includes = {elem.attrib.get("Include", "") for elem in tree.findall(".//Recommend")}
        for retired in (
            "gnome-shell-extension-accent-gtk-theme",
            "gnome-shell-extension-accent-icons-theme",
            "gnome-shell-extension-accent-user-theme",
        ):
            self.assertNotIn(retired, includes)


if __name__ == "__main__":
    unittest.main()
