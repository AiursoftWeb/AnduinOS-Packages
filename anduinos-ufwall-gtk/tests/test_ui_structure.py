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


if __name__ == "__main__":
    unittest.main()
