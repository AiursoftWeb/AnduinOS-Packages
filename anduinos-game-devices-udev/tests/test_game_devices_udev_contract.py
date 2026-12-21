"""Contract tests for anduinos-game-devices-udev."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
RULES_DIR = ROOT / "assets" / "rules.d"

EXPECTED_RULES = (
    "71-8bitdo-gdu.rules",
    "71-alpha_imaging_technology_co-gdu.rules",
    "71-astro_gaming-gdu.rules",
    "71-betop-gdu.rules",
    "71-bigscreen-gdu.rules",
    "71-cypress_semiconductor_corp-gdu.rules",
    "71-google-gdu.rules",
    "71-hori-gdu.rules",
    "71-htc-gdu.rules",
    "71-logitech-gdu.rules",
    "71-mad_catz-gdu.rules",
    "71-microsoft-gdu.rules",
    "71-nacon-gdu.rules",
    "71-nintendo-gdu.rules",
    "71-nvidia-gdu.rules",
    "71-pdp-gdu.rules",
    "71-personal_communication_systems_inc-gdu.rules",
    "71-pid_codes-gdu.rules",
    "71-powera-gdu.rules",
    "71-raspberry_pi_ltd-gdu.rules",
    "71-razer-gdu.rules",
    "71-sony-gdu.rules",
    "71-thrustmaster-gdu.rules",
    "71-uinput-dev-early-creation.rules",
    "71-valve-gdu.rules",
    "71-vkb_sim-gdu.rules",
    "71-zeroplus_technology_corporation-gdu.rules",
)


class GameDevicesUdevContractTests(unittest.TestCase):
    def test_aosproj_metadata_and_packaging_layout(self):
        project = ET.parse(ROOT / "anduinos-game-devices-udev.aosproj").getroot()
        self.assertEqual(project.findtext(".//PackageName"), "anduinos-game-devices-udev")
        self.assertEqual(project.findtext(".//LicenseType"), "MIT")
        self.assertEqual(project.findtext(".//Component"), "main")
        self.assertEqual(project.findtext(".//TargetArchitectures"), "all")
        suites = (project.findtext(".//TargetSuites") or "").split()
        self.assertEqual(suites, ["noble-addon", "resolute-addon", "stonking-addon"])
        self.assertIsNone(project.find(".//Conflicts"))
        self.assertIsNone(project.find(".//Replaces"))

        folders = {
            elem.attrib.get("Include"): elem.attrib.get("Target")
            for elem in project.findall(".//IncludeFolder")
        }
        self.assertEqual(folders.get("assets/rules.d"), "/usr/lib/udev/rules.d")

        files = {
            elem.attrib.get("Include"): elem.attrib.get("Target")
            for elem in project.findall(".//IncludeFile")
        }
        self.assertEqual(
            files.get("LICENSE"),
            "/usr/share/doc/anduinos-game-devices-udev/LICENSE",
        )
        self.assertTrue((ROOT / "LICENSE").is_file())

    def test_expected_27_rules_exist_with_no_overlap_with_steam_devices(self):
        actual = tuple(sorted(p.name for p in RULES_DIR.glob("*.rules")))
        self.assertEqual(actual, EXPECTED_RULES)
        for reserved in ("60-steam-input.rules", "60-steam-vr.rules"):
            self.assertNotIn(reserved, actual)
        for rule in RULES_DIR.glob("*.rules"):
            self.assertTrue(rule.name.startswith("71-"), rule.name)
            self.assertGreater(rule.stat().st_size, 0, rule.name)

    def test_all_rules_pass_udevadm_verify(self):
        if not shutil.which("udevadm"):
            self.skipTest("udevadm not installed on test host")
        rule_paths = [str(p) for p in sorted(RULES_DIR.glob("*.rules"))]
        result = subprocess.run(
            ["udevadm", "verify", *rule_paths],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"udevadm verify failed:\n{result.stdout}\n{result.stderr}",
        )

    def test_security_invariants_and_key_controller_rules(self):
        world_writable = re.compile(r'MODE\s*=\s*"0?[67][67][67]"|MODE\s*=\s*"0?666"')
        custom_owner = re.compile(r'\b(OWNER|GROUP)\s*=')
        for rule_path in sorted(RULES_DIR.glob("*.rules")):
            body = rule_path.read_text(encoding="utf-8")
            active_lines = [
                line.strip()
                for line in body.splitlines()
                if line.strip() and not line.strip().startswith("#")
            ]
            self.assertTrue(active_lines, f"{rule_path.name} has no active rules")
            for line in active_lines:
                self.assertIsNone(
                    world_writable.search(line),
                    f"World-writable MODE forbidden in {rule_path.name}: {line}",
                )
                self.assertIsNone(
                    custom_owner.search(line),
                    f"Hardcoded OWNER/GROUP forbidden in {rule_path.name}: {line}",
                )

        # Flatpak Steam checks /dev/uinput RW access; keep uinput rule intact.
        uinput_body = (RULES_DIR / "71-uinput-dev-early-creation.rules").read_text(encoding="utf-8")
        self.assertIn('KERNEL=="uinput"', uinput_body)
        self.assertIn('TAG+="uaccess"', uinput_body)
        self.assertIn('OPTIONS+="static_node=uinput"', uinput_body)

        # Nintendo Switch Pro + Joy-Con + anti-screen-rotation rules.
        nintendo_body = (RULES_DIR / "71-nintendo-gdu.rules").read_text(encoding="utf-8")
        self.assertIn('057e', nintendo_body)
        self.assertIn('2009', nintendo_body)
        self.assertIn('2006', nintendo_body)
        self.assertIn('2007', nintendo_body)
        self.assertIn('ENV{IIO_SENSOR_PROXY_TYPE}=""', nintendo_body)

        # PS5 DualSense & DualSense Edge + 8BitDo coverage.
        sony_body = (RULES_DIR / "71-sony-gdu.rules").read_text(encoding="utf-8")
        self.assertIn('0ce6', sony_body)
        self.assertIn('0df2', sony_body)

        eightbitdo_body = (RULES_DIR / "71-8bitdo-gdu.rules").read_text(encoding="utf-8")
        self.assertIn('2dc8', eightbitdo_body)

    def test_maintainer_scripts_valid_sh_and_guard_udev_socket(self):
        for name in ("postinst.sh", "postrm.sh"):
            script_path = ROOT / "scripts" / name
            body = script_path.read_text(encoding="utf-8")
            self.assertIn("[ -S /run/udev/control ]", body)
            self.assertIn("udevadm control --reload-rules", body)
            result = subprocess.run(
                ["sh", "-n", str(script_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_recommended_by_desktop_and_xbox_driver_without_hard_dependency(self):
        for pkg in ("anduinos-desktop", "anduinos-xbox-controller-driver"):
            proj = ET.parse(REPO_ROOT / pkg / f"{pkg}.aosproj").getroot()
            recommends = {elem.attrib.get("Include") for elem in proj.findall(".//Recommend")}
            depends = {elem.attrib.get("Include") for elem in proj.findall(".//Dependency")}
            self.assertIn("anduinos-game-devices-udev", recommends, pkg)
            self.assertNotIn("anduinos-game-devices-udev", depends, pkg)


if __name__ == "__main__":
    unittest.main()
