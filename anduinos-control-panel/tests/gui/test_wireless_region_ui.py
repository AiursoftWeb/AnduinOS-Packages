"""GTK4/Libadwaita widget tests for the Wireless Region built-in window."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


class WirelessRegionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("CONTROL_PANEL_UI_TESTS") != "1":
            raise RuntimeError("Run the gui test profile")
        from anduinos_control_panel import app, wireless_region
        cls.app = app
        cls.wr = wireless_region
        app.Adw.init()

    def setUp(self):
        self.owner = self.app.Adw.Window()
        self.owner._run_streaming_package_change = Mock()
        self.owner._rebuild_categories = Mock()
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.destroy()
        self.owner.destroy()

    def _make_state(self, **overrides):
        defaults = dict(
            package_installed=True,
            has_wifi_hardware=True,
            iw_available=True,
            live_country="CN",
            override_country=None,
            timezone_name="Asia/Shanghai",
            timezone_country="CN",
            path_unit_active=True,
        )
        defaults.update(overrides)
        return self.wr.WirelessRegionState(**defaults)

    def _open(self, state):
        with patch.object(self.wr, "inspect_wireless_region", return_value=state):
            win = self.wr.create_wireless_region_window(self.owner)
        self.windows.append(win)
        return win

    def _drain_busy(self, win):
        deadline = time.monotonic() + 5
        ctx = self.app.GLib.MainContext.default()
        while win.busy and time.monotonic() < deadline:
            while ctx.pending():
                ctx.iteration(False)
            time.sleep(0.01)

    def test_installed_automatic_state_and_switch_to_manual_apply(self):
        win = self._open(self._make_state())
        self.assertFalse(win.install_group.get_visible())
        self.assertTrue(win.auto_switch.get_active())
        self.assertFalse(win.country_row.get_sensitive())
        self.assertFalse(win.apply_button.get_sensitive())

        win.auto_switch.set_active(False)
        self.assertTrue(win.country_row.get_sensitive())
        self.assertTrue(win.apply_button.get_sensitive())

        jp_index = win.country_codes.index("JP")
        win.country_row.set_selected(jp_index)

        updated = self._make_state(live_country="JP", override_country="JP")
        fake_proc = Mock(returncode=0, stdout="Wireless region set to JP\n", stderr="")
        with (
            patch.object(self.wr.subprocess, "run", return_value=fake_proc) as run_mock,
            patch.object(self.wr, "inspect_wireless_region", return_value=updated),
        ):
            win._apply(None)
            self._drain_busy(win)

        run_mock.assert_called_once()
        self.assertEqual(
            run_mock.call_args.args[0],
            ["pkexec", self.wr.WIRELESS_REGION_HELPER, "set", "JP"],
        )
        self.assertFalse(win.auto_switch.get_active())
        self.assertFalse(win.apply_button.get_sensitive())

    def test_manual_override_reset_to_auto_and_cancel_handling(self):
        win = self._open(self._make_state(live_country="US", override_country="US"))
        self.assertFalse(win.auto_switch.get_active())
        self.assertTrue(win.country_row.get_sensitive())

        win.auto_switch.set_active(True)
        self.assertTrue(win.apply_button.get_sensitive())

        cancelled = Mock(returncode=126, stdout="", stderr="")
        with (
            patch.object(self.wr.subprocess, "run", return_value=cancelled) as run_mock,
            patch.object(
                self.wr,
                "inspect_wireless_region",
                return_value=self._make_state(live_country="US", override_country="US"),
            ),
        ):
            win._apply(None)
            self._drain_busy(win)
        self.assertEqual(
            run_mock.call_args.args[0],
            ["pkexec", self.wr.WIRELESS_REGION_HELPER, "auto"],
        )
        self.assertTrue(win.status_label.get_visible())

    def test_not_installed_shows_install_banner_and_triggers_package_install(self):
        win = self._open(
            self._make_state(
                package_installed=False,
                has_wifi_hardware=False,
                live_country=None,
                path_unit_active=False,
            )
        )
        self.assertTrue(win.install_group.get_visible())
        win._install_package(None)
        args = self.owner._run_streaming_package_change.call_args.args
        self.assertEqual(args[0], "anduinos-network-tweaks")
        with patch.object(self.wr, "inspect_wireless_region", return_value=self._make_state()):
            args[-2]()
        self.assertFalse(win.install_group.get_visible())
        self.owner._rebuild_categories.assert_called_once()

    def test_self_managed_phy_notice_visibility_and_summary(self):
        win_normal = self._open(self._make_state())
        self.assertFalse(win_normal.hardware_notice_group.get_visible())

        win_self = self._open(
            self._make_state(self_managed_phys=(("phy#0", "US"),))
        )
        self.assertTrue(win_self.hardware_notice_group.get_visible())
        self.assertIn("phy#0: US", win_self.hardware_notice_row.get_subtitle())

    def test_country_row_search_expression_and_substring_mode_configured(self):
        win = self._open(self._make_state())
        self.assertTrue(win.country_row.get_enable_search())
        self.assertIsNotNone(win.country_row.get_expression())
        self.assertEqual(
            win.country_row.get_search_match_mode(),
            self.app.Gtk.StringFilterMatchMode.SUBSTRING,
        )

    def test_apply_auto_reports_accurate_status_on_utc_or_missing_package(self):
        win_utc = self._open(
            self._make_state(timezone_name="Etc/UTC", timezone_country=None)
        )
        with patch.object(
            self.wr,
            "inspect_wireless_region",
            return_value=self._make_state(timezone_name="Etc/UTC", timezone_country=None),
        ):
            win_utc._apply_finished("", requested_auto=True)
        self.assertIn("no country mapping", win_utc.status_label.get_label())

        win_missing = self._open(self._make_state(package_installed=False))
        with patch.object(
            self.wr,
            "inspect_wireless_region",
            return_value=self._make_state(package_installed=False),
        ):
            win_missing._apply_finished("", requested_auto=True)
        self.assertIn("anduinos-network-tweaks", win_missing.status_label.get_label())


if __name__ == "__main__":
    unittest.main()
