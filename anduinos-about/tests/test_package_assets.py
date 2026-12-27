"""Verify desktop entry, app icon, and AppStream preview assets for anduinos-about."""

from __future__ import annotations

from pathlib import Path
import gettext
import re
import subprocess
import tempfile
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

    def test_every_supported_locale_is_complete_and_matches_the_ui(self):
        expected_locales = {
            "ar", "da", "de", "el", "en_GB", "en_US", "es", "fi", "fr",
            "hi", "hr", "id", "it", "ja", "ko", "nl", "pl", "pt", "pt_BR",
            "ro", "ru", "sv", "th", "tr", "uk", "vi", "zh_CN", "zh_HK",
            "zh_TW",
        }
        po_dir = ROOT / "po"
        pot_file = po_dir / "anduinos-about.pot"
        po_files = sorted(po_dir.glob("*.po"))
        self.assertEqual({path.stem for path in po_files}, expected_locales)

        with tempfile.TemporaryDirectory() as temporary_directory:
            extracted = Path(temporary_directory) / "messages.pot"
            subprocess.run(
                [
                    "xgettext",
                    "--language=Python",
                    "--keyword=_",
                    "--keyword=N_",
                    "--from-code=UTF-8",
                    "--no-wrap",
                    f"--output={extracted}",
                    *map(str, sorted((ROOT / "src" / "anduinos_license").glob("*.py"))),
                ],
                check=True,
            )
            extracted_ids = re.findall(r'^msgid ".+"', extracted.read_text(encoding="utf-8"), re.M)
            self.assertGreater(len(extracted_ids), 50)
            for definition, reference in ((pot_file, extracted), (extracted, pot_file)):
                subprocess.run(
                    [
                        "msgcmp",
                        "--use-untranslated",
                        "--no-fuzzy-matching",
                        str(definition),
                        str(reference),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )

        for po_file in po_files:
            subprocess.run(
                ["msgfmt", "--check", "--check-format", "--output-file=/dev/null", str(po_file)],
                check=True,
            )
            mo_file = ROOT / "locale" / po_file.stem / "LC_MESSAGES" / "anduinos-about.mo"
            self.assertTrue(mo_file.is_file(), f"Missing compiled catalog {mo_file}")
            if po_file.stem != "en_US":
                subprocess.run(
                    [
                        "msgcmp",
                        "--use-untranslated",
                        "--no-fuzzy-matching",
                        str(po_file),
                        str(pot_file),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                for selector in ("--untranslated", "--only-fuzzy"):
                    result = subprocess.run(
                        ["msgattrib", selector, "--no-obsolete", str(po_file)],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    remaining = re.findall(r'^msgid ".+"', result.stdout, re.M)
                    self.assertEqual(
                        remaining,
                        [],
                        f"{po_file.name} has {selector} entries: {remaining}",
                    )

        zh_cn = gettext.translation(
            "anduinos-about", localedir=str(ROOT / "locale"), languages=["zh_CN"]
        )
        self.assertEqual(zh_cn.gettext("About AnduinOS"), "关于 AnduinOS")
        self.assertEqual(zh_cn.gettext("Change Code…"), "更换激活码…")
        zh_tw = gettext.translation(
            "anduinos-about", localedir=str(ROOT / "locale"), languages=["zh_TW"]
        )
        self.assertEqual(zh_tw.gettext("Change Code…"), "更換啟用碼…")


if __name__ == "__main__":
    unittest.main()
