"""Verify desktop entry, app icon, and AppStream preview assets for anduinos-about."""

from __future__ import annotations

from pathlib import Path
import re
import unittest
import xml.etree.ElementTree as ET

from anduinos_license.aosver_app import APP_ID


ROOT = Path(__file__).resolve().parents[1]


class PackageAssetsTests(unittest.TestCase):
    def test_desktop_entry_icon_and_screenshots_exist_and_match_app_id(self):
        desktop = ROOT / "data" / f"{APP_ID}.desktop"
        icon = ROOT / "data" / f"{APP_ID}.svg"
        self.assertTrue(desktop.is_file())
        self.assertTrue(icon.is_file())

        text = desktop.read_text(encoding="utf-8")
        self.assertIn("Name=About AnduinOS", text)
        self.assertIn("Name[zh_CN]=关于 AnduinOS", text)
        self.assertIn("Exec=aosver", text)
        self.assertIn(f"Icon={APP_ID}", text)
        self.assertIn(f"StartupWMClass={APP_ID}", text)
        self.assertIn("NoDisplay=true", text)

        ET.fromstring(icon.read_text(encoding="utf-8"))

        for shot in ("about-anduinos.png", "about-anduinos-community.png"):
            path = ROOT / "screenshots" / shot
            self.assertTrue(path.is_file(), f"Missing screenshot {shot}")
            self.assertTrue(path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

    def test_all_aosver_css_classes_referenced_in_ui_are_defined(self):
        source = (ROOT / "src" / "anduinos_license" / "aosver_app.py").read_text(
            encoding="utf-8"
        )
        css_start = source.index('_CSS = """')
        css_end = source.index('"""', css_start + 10)
        css = source[css_start:css_end]
        used = set(re.findall(r'add_css_class\(["\'](aosver-[a-z0-9-]+)["\']\)', source))
        defined = set(re.findall(r"\.(aosver-[a-z0-9-]+)", css))
        self.assertEqual(sorted(used - defined), [])


if __name__ == "__main__":
    unittest.main()
