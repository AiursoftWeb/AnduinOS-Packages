"""Package contract tests for `anduinos-deb-installer`."""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET


PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]


class DebInstallerPackageContractTests(unittest.TestCase):
    def test_aosproj_metadata_modes_and_scripts(self) -> None:
        tree = ET.parse(PKG_ROOT / "anduinos-deb-installer.aosproj")
        root = tree.getroot()
        self.assertEqual(root.findtext(".//PackageName"), "anduinos-deb-installer")
        self.assertEqual(root.findtext(".//TargetArchitectures"), "all")
        self.assertIsNone(root.find(".//Conflicts"))

        deps = {el.get("Include", "") for el in root.findall(".//Dependency")}
        for required in ("python3", "python3-apt", "python3-gi", "gir1.2-gtk-4.0", "gir1.2-adw-1", "apt", "dpkg"):
            self.assertIn(required, deps)

        # Every IncludeFile must set explicit Mode="644"
        for inc in root.findall(".//IncludeFile"):
            self.assertEqual(inc.get("Mode"), "644", f"Missing Mode=644 on {inc.get('Include')}")

        # Both postinst and prerm must be wired, plus Polkit helper & policy
        self.assertIsNotNone(root.find(".//PostInstallScript"))
        self.assertIsNotNone(root.find(".//PreRemoveScript"))
        scripts = {el.get("Target", "") for el in root.findall(".//IncludeScript")}
        self.assertIn("/usr/libexec/anduinos-deb-installer-helper", scripts)
        files = {el.get("Target", "") for el in root.findall(".//IncludeFile")}
        self.assertIn("/usr/share/polkit-1/actions/com.anduinos.DebInstaller.policy", files)

        policy_xml = ET.parse(PKG_ROOT / "data" / "com.anduinos.DebInstaller.policy").getroot()
        action = policy_xml.find(".//action")
        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual(action.get("id"), "com.anduinos.DebInstaller.manage")
        annot = action.find(".//annotate[@key='org.freedesktop.policykit.exec.path']")
        self.assertIsNotNone(annot)
        assert annot is not None
        self.assertEqual(annot.text, "/usr/libexec/anduinos-deb-installer-helper")

    def test_desktop_entry_matches_mimeapps_and_validates(self) -> None:
        desktop = PKG_ROOT / "data" / "com.anduinos.DebInstaller.desktop"
        text = desktop.read_text(encoding="utf-8")
        self.assertIn("NoDisplay=true", text)
        self.assertIn("Exec=/usr/bin/anduinos-deb-installer -- %f", text)
        self.assertIn("application/vnd.debian.binary-package", text)
        self.assertIn("application/x-deb", text)
        self.assertIn("Name[zh_CN]=软件包安装器", text)

        if shutil.which("desktop-file-validate"):
            res = subprocess.run(["desktop-file-validate", str(desktop)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_no_type_ignore_in_src(self) -> None:
        for py in (PKG_ROOT / "src").rglob("*.py"):
            content = py.read_text(encoding="utf-8")
            self.assertNotIn("type: ignore", content, f"Found type: ignore in {py}")


if __name__ == "__main__":
    unittest.main()
