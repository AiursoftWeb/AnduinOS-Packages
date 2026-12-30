import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class UiContainerStructureTests(unittest.TestCase):
    def test_entry_rows_are_not_nested_inside_action_rows(self):
        """AdwEntryRow is a GtkListBoxRow subclass and must not be added as a prefix/suffix."""
        entry_row_vars = re.compile(r"let\s+(\w+)\s*=\s*adw::EntryRow::")
        violations = []
        for source in (ROOT / "src").rglob("*.rs"):
            content = source.read_text(encoding="utf-8")
            for match in entry_row_vars.finditer(content):
                var = re.escape(match.group(1))
                nested = re.search(rf"\.add_(?:prefix|suffix)\(\s*&{var}\s*\)", content)
                if nested:
                    line = content.count("\n", 0, nested.start()) + 1
                    violations.append(f"{source.relative_to(ROOT)}:{line} ({match.group(1)})")
        self.assertEqual([], violations)

    def test_live_traffic_dns_privacy_and_lazy_auditor_startup(self):
        audit_view = (ROOT / "src" / "views" / "network_audit_view.rs").read_text(encoding="utf-8")
        # Resolve Domains switch must default to off (no unsolicited reverse DNS queries)
        switch_match = re.search(
            r"let\s+resolve_dns_switch\s*=\s*gtk::Switch::builder\(\).*?\.build\(\);",
            audit_view,
            re.DOTALL,
        )
        self.assertIsNotNone(switch_match, "resolve_dns_switch definition missing")
        self.assertIn(".active(false)", switch_match.group(0))
        self.assertNotIn(".active(true)", switch_match.group(0))

        # setup_ui must not eagerly spawn ufwall-auditor on window startup
        setup_ui_start = audit_view.index("fn setup_ui(")
        setup_ui_body = audit_view[setup_ui_start:]
        self.assertNotIn("TrafficMonitor::start_monitoring", setup_ui_body)
        self.assertIn("pub fn ensure_monitoring_started", audit_view)
        self.assertIn("pub fn stop_monitoring", audit_view)

        # Window must lazily start on entering Live Traffic and stop on close/dispose
        window_rs = (ROOT / "src" / "window.rs").read_text(encoding="utf-8")
        self.assertIn("ensure_monitoring_started", window_rs)
        self.assertIn("stop_monitoring", window_rs)

    def test_live_traffic_block_guards_ufw_active_and_accurate_copy_in_all_locales(self):
        audit_view = (ROOT / "src" / "views" / "network_audit_view.rs").read_text(encoding="utf-8")
        window_rs = (ROOT / "src" / "window.rs").read_text(encoding="utf-8")

        self.assertIn("set_ufw_active(active)", window_rs)
        self.assertIn(".sensitive(ufw_is_active)", audit_view)
        self.assertIn("if !ufw_active_for_click.get()", audit_view)
        self.assertNotIn('"Block Connection?"', audit_view)
        self.assertNotIn("sending any packets", audit_view)

        expected_keys = [
            "Enable the firewall in Overview to block IPs",
            "Add IP Deny Rule?",
            "Deny new inbound connections from",
            "Deny new outbound connections to",
            "Applies system-wide to this IP for new connections only. Existing connections and earlier allow rules are unaffected.",
            "Deny rule added",
            "Deny Rule Added",
        ]
        po_files = sorted((ROOT / "po").glob("*.po"))
        self.assertEqual(len(po_files), 29)
        for po_file in po_files:
            text = po_file.read_text(encoding="utf-8")
            for key in expected_keys:
                self.assertIn(f'msgid "{key}"', text, f"Missing {key!r} in {po_file.name}")

    def test_firewall_log_filtering_error_states_and_event_badges_in_all_locales(self):
        stats_rs = (ROOT / "src" / "ufw" / "stats.rs").read_text(encoding="utf-8")
        ports_view = (ROOT / "src" / "views" / "ports_logs_view.rs").read_text(encoding="utf-8")
        window_rs = (ROOT / "src" / "window.rs").read_text(encoding="utf-8")

        self.assertIn(r'r"\[UFW (BLOCK|ALLOW)\]"', stats_rs)
        self.assertIn('"-g"', stats_rs)
        self.assertNotIn('"Recent Blocked Events"', ports_view)
        self.assertIn('"Recent Firewall Events"', ports_view)
        self.assertIn("event_action_badge_label", ports_view)
        self.assertIn("set_logging_state(active, logging_enabled)", window_rs)

        expected_keys = [
            "Recent Firewall Events",
            "BLOCK",
            "ALLOW",
            "Logging Off",
            "Unavailable",
            "No permission to read system firewall logs",
            "System firewall logs are unavailable",
            "Firewall logging is turned off",
            "Enable logging in Overview to record firewall events.",
            "Failed to read system journal",
        ]
        po_files = sorted((ROOT / "po").glob("*.po"))
        self.assertEqual(len(po_files), 29)
        for po_file in po_files:
            text = po_file.read_text(encoding="utf-8")
            for key in expected_keys:
                self.assertIn(f'msgid "{key}"', text, f"Missing {key!r} in {po_file.name}")


if __name__ == "__main__":
    unittest.main()
