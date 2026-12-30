"""Package contract tests for `anduinos-apt-apps-manager`."""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET

PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]


class AptAppsManagerPackageContractTests(unittest.TestCase):
    def test_aosproj_metadata_modes_scripts_and_polkit(self) -> None:
        tree = ET.parse(PKG_ROOT / "anduinos-apt-apps-manager.aosproj")
        root = tree.getroot()
        self.assertEqual(root.findtext(".//PackageName"), "anduinos-apt-apps-manager")
        self.assertEqual(root.findtext(".//TargetArchitectures"), "all")
        self.assertIsNone(root.find(".//Conflicts"))

        deps = {el.get("Include", "") for el in root.findall(".//Dependency")}
        for required in ("python3", "python3-apt", "python3-gi", "gir1.2-gtk-4.0", "gir1.2-adw-1", "apt", "dpkg", "pkexec"):
            self.assertIn(required, deps)

        # Every IncludeFile must declare explicit Mode="644"
        for inc in root.findall(".//IncludeFile"):
            self.assertEqual(inc.get("Mode"), "644", f"Missing Mode=644 on {inc.get('Include')}")

        # Every Python module in src/anduinos_apt_apps_manager/ must be listed in aosproj
        packaged = {el.get("Include", "") for el in root.findall(".//IncludeFile")}
        for py in sorted((PKG_ROOT / "src" / "anduinos_apt_apps_manager").glob("*.py")):
            rel = f"src/anduinos_apt_apps_manager/{py.name}"
            self.assertIn(rel, packaged, f"Unpackaged Python module: {rel}")

        self.assertIsNotNone(root.find(".//PostInstallScript"))
        self.assertIsNotNone(root.find(".//PreRemoveScript"))
        scripts = {el.get("Target", "") for el in root.findall(".//IncludeScript")}
        self.assertIn("/usr/bin/anduinos-apt-apps-manager", scripts)
        self.assertIn("/usr/libexec/anduinos-apt-apps-manager-helper", scripts)

        policy_xml = ET.parse(PKG_ROOT / "data" / "com.anduinos.AptAppsManager.policy").getroot()
        action = policy_xml.find(".//action")
        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual(action.get("id"), "com.anduinos.AptAppsManager.remove")
        annot = action.find(".//annotate[@key='org.freedesktop.policykit.exec.path']")
        self.assertIsNotNone(annot)
        assert annot is not None
        self.assertEqual(annot.text, "/usr/libexec/anduinos-apt-apps-manager-helper")

    def test_desktop_entry_and_svg_validate(self) -> None:
        desktop = PKG_ROOT / "data" / "com.anduinos.AptAppsManager.desktop"
        text = desktop.read_text(encoding="utf-8")
        self.assertIn("NoDisplay=true", text)
        self.assertIn("Exec=/usr/bin/anduinos-apt-apps-manager", text)
        self.assertIn("Name[zh_CN]=系统应用", text)

        if shutil.which("desktop-file-validate"):
            res = subprocess.run(["desktop-file-validate", str(desktop)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

        svg = ET.parse(PKG_ROOT / "data" / "com.anduinos.AptAppsManager.svg").getroot()
        self.assertTrue(svg.tag.endswith("svg"))

    def test_no_type_ignore_in_src(self) -> None:
        for py in (PKG_ROOT / "src").rglob("*.py"):
            content = py.read_text(encoding="utf-8")
            self.assertNotIn("type: ignore", content, f"Found type: ignore in {py}")

    def test_ngettext_package_pluralization(self) -> None:
        from anduinos_apt_apps_manager.i18n import ngettext, reload_translations

        reload_translations(locale_tag="en_US")
        self.assertEqual(ngettext("%d package", "%d packages", 1) % 1, "1 package")
        self.assertEqual(ngettext("%d package", "%d packages", 2) % 2, "2 packages")


if __name__ == "__main__":
    unittest.main()
