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


if __name__ == "__main__":
    unittest.main()
