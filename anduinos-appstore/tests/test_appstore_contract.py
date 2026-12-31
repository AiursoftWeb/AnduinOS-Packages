#!/usr/bin/env python3
"""Packaging contract tests for the anduinos-appstore metapackage."""

from __future__ import annotations

from pathlib import Path
import re
import unittest
import xml.etree.ElementTree as ET


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_PATH = PACKAGE_ROOT / "anduinos-appstore.aosproj"
LEGACY_SUITES = frozenset({"noble-addon", "resolute-addon", "stonking-addon"})
FWUPD_LEGACY_SUITES = frozenset({"resolute-addon", "stonking-addon"})
LEGACY_STORE_DEP = "gnome-software | anduinos-app-center"
FUTURE_STORE_DEP = "anduinos-app-center | gnome-software"


def _is_negated_legacy_exclusion(condition: str) -> bool:
    """Return True when condition excludes all three legacy suites with 'and' + '!='."""
    if not condition:
        return False
    # Split on case-insensitive ' and ' (top-level conjunction)
    clauses = [c.strip() for c in re.split(r"\s+and\s+", condition.strip(), flags=re.IGNORECASE)]
    if len(clauses) != len(LEGACY_SUITES):
        return False
    excluded: set[str] = set()
    for clause in clauses:
        match = re.fullmatch(r"'\$\(Suite\)'\s*!=\s*'([^']+)'", clause, flags=re.IGNORECASE)
        if not match:
            return False
        excluded.add(match.group(1).lower())
    return excluded == LEGACY_SUITES


class AppstoreContractTests(unittest.TestCase):
    def test_flatpak_is_recommended_unconditionally(self):
        tree = ET.parse(PROJECT_PATH)
        flatpak_recs = [
            elem
            for elem in tree.findall(".//Recommend")
            if elem.attrib.get("Include") == "flatpak"
        ]
        self.assertEqual(len(flatpak_recs), 1)
        self.assertNotIn(
            "Condition",
            flatpak_recs[0].attrib,
            "flatpak must remain an unconditional Recommend across all suites",
        )

    def test_legacy_suites_depend_on_store_or_clause_and_recommend_gnome_software(self):
        tree = ET.parse(PROJECT_PATH)
        expected_legacy_conds = {f"'$(Suite)' == '{suite}'" for suite in LEGACY_SUITES}
        expected_fwupd_conds = {f"'$(Suite)' == '{suite}'" for suite in FWUPD_LEGACY_SUITES}

        # Single-clause Condition per legacy suite ensures compatibility across
        # all Apkg 10.0.x versions and keeps legacy suites explicitly bounded.
        for tag, include, expected_conds in (
            ("Dependency", LEGACY_STORE_DEP, expected_legacy_conds),
            ("Recommend", "gnome-software", expected_legacy_conds),
            ("Recommend", "gnome-software-plugin-flatpak", expected_legacy_conds),
            ("Recommend", "gnome-software-plugin-fwupd", expected_fwupd_conds),
        ):
            elems = [
                elem
                for elem in tree.findall(f".//{tag}")
                if elem.attrib.get("Include") == include
            ]
            conds = [elem.attrib.get("Condition", "") for elem in elems]
            self.assertEqual(
                set(conds),
                expected_conds,
                f"{tag} {include!r} must use one single-clause Condition per expected legacy suite",
            )
            self.assertEqual(
                len(conds),
                len(expected_conds),
                f"{tag} {include!r} must not declare duplicate suite entries",
            )

    def test_no_unconditional_or_leaking_gnome_software_entries(self):
        tree = ET.parse(PROJECT_PATH)
        allowed_legacy_conds = {f"'$(Suite)' == '{suite}'" for suite in LEGACY_SUITES}

        for tag in ("Dependency", "Recommend"):
            for elem in tree.findall(f".//{tag}"):
                include = elem.attrib.get("Include", "")
                cond = elem.attrib.get("Condition", "")
                if include == LEGACY_STORE_DEP or include in (
                    "gnome-software",
                    "gnome-software-plugin-flatpak",
                    "gnome-software-plugin-fwupd",
                ):
                    self.assertIn(
                        cond,
                        allowed_legacy_conds,
                        f"{tag} {include!r} must be scoped strictly to legacy suites, got {cond!r}",
                    )

    def test_post_stonking_suites_must_default_to_anduinos_app_center_via_negated_condition(self):
        tree = ET.parse(PROJECT_PATH)
        target_suites = set((tree.findtext(".//TargetSuites") or "").split())
        future_suites = target_suites - LEGACY_SUITES
        if not future_suites:
            return

        # Once any Ubuntu 27.04+ suite (e.g. tenacious-addon) enters TargetSuites,
        # require negated-legacy rules so 27.04, 27.10, 28.04... all default to
        # anduinos-app-center automatically without per-release Condition duplication.
        future_deps = [
            elem
            for elem in tree.findall(".//Dependency")
            if elem.attrib.get("Include") == FUTURE_STORE_DEP
            and _is_negated_legacy_exclusion(elem.attrib.get("Condition", ""))
        ]
        self.assertEqual(
            len(future_deps),
            1,
            f"Post-stonking suites {sorted(future_suites)} require "
            f"<Dependency Include=\"{FUTURE_STORE_DEP}\" "
            "Condition=\"'$(Suite)' != 'noble-addon' and '$(Suite)' != 'resolute-addon' and '$(Suite)' != 'stonking-addon'\" />",
        )

        future_recs = [
            elem
            for elem in tree.findall(".//Recommend")
            if elem.attrib.get("Include") == "anduinos-app-center"
            and _is_negated_legacy_exclusion(elem.attrib.get("Condition", ""))
        ]
        self.assertEqual(
            len(future_recs),
            1,
            f"Post-stonking suites {sorted(future_suites)} require "
            "<Recommend Include=\"anduinos-app-center\" "
            "Condition=\"'$(Suite)' != 'noble-addon' and '$(Suite)' != 'resolute-addon' and '$(Suite)' != 'stonking-addon'\" />",
        )

    def test_negated_legacy_exclusion_matcher(self):
        self.assertTrue(
            _is_negated_legacy_exclusion(
                "'$(Suite)' != 'noble-addon' and '$(Suite)' != 'resolute-addon' and '$(Suite)' != 'stonking-addon'"
            )
        )
        self.assertTrue(
            _is_negated_legacy_exclusion(
                "'$(Suite)' != 'stonking-addon' And '$(Suite)' != 'noble-addon' And '$(Suite)' != 'resolute-addon'"
            )
        )
        self.assertFalse(_is_negated_legacy_exclusion("'$(Suite)' == 'tenacious-addon'"))
        self.assertFalse(
            _is_negated_legacy_exclusion(
                "'$(Suite)' != 'noble-addon' and '$(Suite)' != 'resolute-addon'"
            )
        )
        self.assertFalse(_is_negated_legacy_exclusion(""))


if __name__ == "__main__":
    unittest.main()
