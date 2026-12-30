import json
from pathlib import Path
import re
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
UUID = "dash-to-panel@jderose9.github.com"


def configured_extension_version() -> int:
    source = (ROOT / "dconf/14-dash-to-panel.conf").read_text(encoding="utf-8")
    matches = re.findall(r"^extension-version\s*=\s*(\d+)\s*$", source, re.MULTILINE)
    if len(matches) != 1:
        raise AssertionError(
            "dconf/14-dash-to-panel.conf must contain exactly one integer "
            "extension-version"
        )
    return int(matches[0])


def packaged_suites() -> tuple[str, ...]:
    project = ET.parse(
        ROOT / "gnome-shell-extension-dash-to-panel-anduinos.aosproj"
    )
    target_suites = project.findtext(".//TargetSuites")
    if not target_suites:
        raise AssertionError("The package does not declare TargetSuites")
    return tuple(suite.removesuffix("-addon") for suite in target_suites.split())


class ExtensionVersionTests(unittest.TestCase):
    def test_packaged_metadata_versions_match_dconf_default(self):
        expected = configured_extension_version()
        observed = {}
        for suite in packaged_suites():
            metadata_path = ROOT / "deploy" / suite / UUID / "metadata.json"
            self.assertTrue(
                metadata_path.is_file(),
                f"{suite}: generated metadata is missing; run download.sh first",
            )
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            version = metadata.get("version")
            self.assertIsInstance(version, int, f"{suite}: metadata version must be an integer")
            observed[suite] = version
            self.assertEqual(
                version,
                expected,
                f"{suite}: packaged Dash to Panel version {version} does not match "
                f"dconf extension-version={expected}",
            )
        self.assertTrue(observed)

    def test_cjk_terminal_translations_and_official_locale_coverage(self):
        import gettext

        expected_terminal = {
            "ja": "端末",
            "ko": "터미널",
            "zh_CN": "终端",
            "zh_TW": "終端機",
            "zh_HK": "終端機",
            "ar": "الطرفية",
            "da": "Terminal",
            "el": "Τερματικό",
            "fi": "Pääte",
            "hi": "टर्मिनल",
            "hr": "Terminal",
            "id": "Terminal",
            "pt": "Terminal",
            "ro": "Terminal",
            "th": "เทอร์มินัล",
            "vi": "Thiết bị đầu cuối",
        }
        for suite in packaged_suites():
            locale_dir = ROOT / "deploy" / suite / UUID / "locale"
            for lang, want in expected_terminal.items():
                mo_path = locale_dir / lang / "LC_MESSAGES" / "dash-to-panel.mo"
                self.assertTrue(mo_path.is_file(), f"{suite}: missing {mo_path}")
                with mo_path.open("rb") as fh:
                    trans = gettext.GNUTranslations(fh)
                self.assertEqual(
                    trans.gettext("Terminal"),
                    want,
                    f"{suite}/{lang}: Terminal translation mismatch",
                )
                self.assertNotEqual(
                    trans.gettext("Taskbar Settings"),
                    "Taskbar Settings" if lang not in ("en_GB",) else "",
                    f"{suite}/{lang}: missing Taskbar Settings translation",
                )


if __name__ == "__main__":
    unittest.main()
