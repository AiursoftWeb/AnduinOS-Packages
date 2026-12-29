import pathlib
import unittest
import xml.etree.ElementTree as ET


ROOT = pathlib.Path(__file__).parents[1]
SCRIPT = ROOT / "assets" / "anduinos-oobe"
PROJECT = ROOT / "anduinos-oobe.aosproj"


class SecurityPageTests(unittest.TestCase):
    def test_oobe_does_not_ask_about_advanced_mdns_or_bash_preferences(self):
        source = SCRIPT.read_text()

        self.assertNotIn("Local Network Discovery (mDNS)", source)
        self.assertNotIn("Bash Command Predictions", source)
        self.assertNotIn("get_mdns_control_state", source)
        self.assertNotIn("bash_command_predictions_enabled", source)

    def test_package_has_no_oobe_specific_backends_for_removed_controls(self):
        project = ET.parse(PROJECT).getroot()
        includes = {
            node.attrib.get("Include")
            for node in project.findall(".//*[@Include]")
        }

        self.assertNotIn("../lib/bash_prediction_settings.py", includes)
        self.assertNotIn("scripts/network-service-helper", includes)
        self.assertNotIn("data/com.anduinos.oobe.policy", includes)
        self.assertFalse((ROOT / "scripts" / "network-service-helper").exists())
        self.assertFalse((ROOT / "data" / "com.anduinos.oobe.policy").exists())

    def test_firewall_info_button_and_truthful_privacy_pledge_in_source_and_locales(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn("Why is the firewall off by default?", source)
        self.assertIn("info-outline-symbolic", source)
        self.assertIn("oobe-info-btn", source)
        self.assertNotIn("your digital perimeter, defended", source)
        self.assertNotIn("Zero open ports by default", source)
        self.assertNotIn("listening on open ports by default", source)
        self.assertIn(
            "No remote-login servers enabled by default — built-in UFW firewall ready when needed",
            source,
        )

        po_files = sorted((ROOT / "po").glob("*.po"))
        self.assertEqual(len(po_files), 29)
        for po_file in po_files:
            text = po_file.read_text(encoding="utf-8")
            self.assertNotIn("your digital perimeter, defended", text, po_file.name)
            self.assertNotIn("Zero open ports by default", text, po_file.name)
            self.assertNotIn("listening on open ports by default", text, po_file.name)
            self.assertIn(
                'msgid "Why is the firewall off by default?"', text, po_file.name
            )
            self.assertIn(
                'msgid "✓ No remote-login servers enabled by default — built-in UFW firewall ready when needed"',
                text,
                po_file.name,
            )


if __name__ == "__main__":
    unittest.main()
