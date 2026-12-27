import json
import os
from pathlib import Path
import stat
import subprocess
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
UUID = "ding@rastersoft.com"


class DingGtk3PackageTests(unittest.TestCase):
    def test_target_suites_remain_frozen_to_legacy_suites(self):
        project = ET.parse(ROOT / "gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos.aosproj")
        suites = set((project.findtext(".//TargetSuites") or "").split())
        self.assertEqual(
            suites,
            {"noble-addon", "resolute-addon", "stonking-addon"},
            "GTK 3 DING is retired for Ubuntu 27.04+; do not add post-stonking suites",
        )

    def test_suites_downloaded_with_expected_version_and_permissions(self):
        project = ET.parse(ROOT / "gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos.aosproj")
        suites = project.findtext(".//TargetSuites").split()
        for suite_name in suites:
            suite = suite_name.removesuffix("-addon")
            ext_dir = ROOT / "deploy" / suite / UUID
            self.assertTrue(ext_dir.is_dir(), f"{suite}: missing {ext_dir}")
            meta = json.loads((ext_dir / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["uuid"], UUID)
            self.assertEqual(meta["version"], 85)
            self.assertTrue((ext_dir / "schemas/gschemas.compiled").is_file())
            ding_mode = stat.S_IMODE((ext_dir / "app/ding.js").stat().st_mode)
            self.assertEqual(ding_mode, 0o755)
            meta_mode = stat.S_IMODE((ext_dir / "metadata.json").stat().st_mode)
            self.assertEqual(meta_mode, 0o644)

    def test_v85_javascript_syntax(self):
        for suite in ("noble", "resolute", "stonking"):
            ext_dir = ROOT / "deploy" / suite / UUID
            for rel in ("app/dbusUtils.js", "app/desktopManager.js", "emulateX11WindowType.js"):
                js_file = ext_dir / rel
                with self.subTest(suite=suite, file=rel):
                    res = subprocess.run(
                        ["node", "--check", str(js_file)],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)

    def test_settings_activation_behavioral_harness(self):
        for suite in ("noble", "resolute", "stonking"):
            ext_dir = ROOT / "deploy" / suite / UUID
            with self.subTest(suite=suite):
                res = subprocess.run(
                    ["gjs", str(ROOT / "tests/ding-v85-settings-activation-behavior.js"), str(ext_dir)],
                    env={**os.environ, "GSETTINGS_BACKEND": "memory"},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("4 v85 DING settings activation behavioral cases passed", res.stdout)

    def test_switcheroo_dual_gpu_behavioral_harness(self):
        for suite in ("noble", "resolute", "stonking"):
            ext_dir = ROOT / "deploy" / suite / UUID
            with self.subTest(suite=suite):
                res = subprocess.run(
                    ["gjs", str(ROOT / "tests/ding-v85-switcheroo-behavior.js"), str(ext_dir)],
                    env={**os.environ, "GSETTINGS_BACKEND": "memory"},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("6 v85 DING switcheroo-control behavioral cases passed", res.stdout)


if __name__ == "__main__":
    unittest.main()
