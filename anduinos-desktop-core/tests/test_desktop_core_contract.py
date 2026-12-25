#!/usr/bin/env python3
"""Contract tests for anduinos-desktop-core metapackage declarations."""

from __future__ import annotations

from pathlib import Path
import unittest
import xml.etree.ElementTree as ET


PACKAGE_ROOT = Path(__file__).resolve().parents[1]


class DesktopCoreContractTests(unittest.TestCase):
    def test_switcheroo_control_is_recommended_unconditionally(self):
        tree = ET.parse(PACKAGE_ROOT / "anduinos-desktop-core.aosproj")
        recommends = [
            elem
            for elem in tree.findall(".//Recommend")
            if elem.attrib.get("Include") == "switcheroo-control"
        ]
        self.assertEqual(
            len(recommends),
            1,
            "anduinos-desktop-core must declare switcheroo-control as a Recommend once",
        )
        self.assertNotIn(
            "Condition",
            recommends[0].attrib,
            "switcheroo-control should apply to all supported desktop suites",
        )
        dependencies = [
            elem.attrib.get("Include") for elem in tree.findall(".//Dependency")
        ]
        self.assertNotIn(
            "switcheroo-control",
            dependencies,
            "switcheroo-control should remain a Recommend so users can remove it",
        )

    def test_gamemode_is_recommended_only_outside_noble_and_resolute(self):
        tree = ET.parse(PACKAGE_ROOT / "anduinos-desktop-core.aosproj")
        recommends = [
            elem
            for elem in tree.findall(".//Recommend")
            if elem.attrib.get("Include") == "gamemode"
        ]
        self.assertEqual(
            len(recommends),
            1,
            "anduinos-desktop-core must declare gamemode as a Recommend once",
        )
        condition = recommends[0].attrib.get("Condition", "")
        self.assertIn("resolute-addon", condition)
        self.assertIn("noble-addon", condition)
        self.assertIn("!=", condition)
        dependencies = [
            elem.attrib.get("Include") for elem in tree.findall(".//Dependency")
        ]
        self.assertNotIn(
            "gamemode",
            dependencies,
            "gamemode should remain a Recommend so users can remove it",
        )

    def test_time_daemon_allows_alternative_ntp_implementations(self):
        tree = ET.parse(PACKAGE_ROOT / "anduinos-desktop-core.aosproj")
        dependencies = [
            elem.attrib.get("Include", "") for elem in tree.findall(".//Dependency")
        ]
        self.assertNotIn(
            "systemd-timesyncd",
            dependencies,
            "Hard-pinning systemd-timesyncd without '| time-daemon' breaks installing chrony/ntpsec",
        )
        self.assertIn(
            "systemd-timesyncd | time-daemon",
            dependencies,
            "anduinos-desktop-core must accept any virtual time-daemon while preferring systemd-timesyncd",
        )

    def test_audio_firmware_overrides_are_scoped_to_legacy_suites_only(self):
        tree = ET.parse(PACKAGE_ROOT / "anduinos-desktop-core.aosproj")
        expected_legacy_conditions = {
            "'$(Suite)' == 'noble-addon'",
            "'$(Suite)' == 'resolute-addon'",
            "'$(Suite)' == 'stonking-addon'",
        }

        for tag, include in (
            ("Dependency", "firmware-sof-anduinos | firmware-sof-signed"),
            ("Dependency", "alsa-ucm-conf-anduinos | alsa-ucm-conf"),
            ("Recommend", "firmware-sof-anduinos"),
            ("Recommend", "alsa-ucm-conf-anduinos"),
        ):
            elems = [
                elem
                for elem in tree.findall(f".//{tag}")
                if elem.attrib.get("Include") == include
            ]
            conditions = {elem.attrib.get("Condition", "") for elem in elems}
            self.assertEqual(
                conditions,
                expected_legacy_conditions,
                f"{tag} {include!r} must be scoped strictly to legacy suites "
                "(noble, resolute, stonking) so 27.04+ uses official Ubuntu packages",
            )
            self.assertEqual(
                len(elems),
                len(expected_legacy_conditions),
                f"{tag} {include!r} should have one single-clause Condition per legacy suite",
            )

        # Ensure every future suite beyond legacy explicitly gets official packages
        # if/when added to TargetSuites.
        target_suites = set(
            (tree.findtext(".//TargetSuites") or "").split()
        )
        future_suites = target_suites - {"noble-addon", "resolute-addon", "stonking-addon"}
        for suite in future_suites:
            cond = f"'$(Suite)' == '{suite}'"
            for tag, official in (
                ("Dependency", "firmware-sof-signed"),
                ("Dependency", "alsa-ucm-conf"),
                ("Recommend", "firmware-sof-signed"),
                ("Recommend", "alsa-ucm-conf"),
            ):
                matched = [
                    elem
                    for elem in tree.findall(f".//{tag}")
                    if elem.attrib.get("Include") == official
                    and elem.attrib.get("Condition") == cond
                ]
                self.assertEqual(
                    len(matched),
                    1,
                    f"Post-stonking suite {suite!r} must declare {tag} {official!r}",
                )


if __name__ == "__main__":
    unittest.main()
