"""GTK4/Libadwaita widget tests for the Control Panel Gaming 2-tab window."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


class GamingUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("CONTROL_PANEL_UI_TESTS") != "1":
            raise RuntimeError("Run the gui test profile")
        from anduinos_control_panel import app, gaming
        cls.app = app
        cls.gaming = gaming
        app.Adw.init()

    def setUp(self):
        self.owner = self.app.Adw.Window()
        self.owner._run_streaming_commands = Mock()
        self.owner._rebuild_categories = Mock()
        self.owner._launch = Mock()
        self.owner.toast_overlay = Mock()
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.destroy()
        self.owner.destroy()

    def _make_state(self, **overrides):
        defaults = dict(
            arch="amd64",
            gpus=(self.gaming.GpuInfo("NVIDIA GeForce RTX 3050", True, True),),
            nvidia_using_nouveau=False,
            ntsync_available=True,
            ntsync_world_rw=True,
            max_map_count=2147483642,
            controller_rules_installed=True,
            controller_package="steam-devices",
            xbox_driver_installed=False,
            steam_flatpak_installed=False,
            bottles_flatpak_installed=False,
            protonup_flatpak_installed=False,
            gamemode_installed=False,
            gamemode_in_group=False,
            gamemode_group_active=False,
            gamemode_daemon_state="unavailable",
            split_lock_supported=True,
            split_lock_live_mitigate=1,
            split_lock_override_disabled=False,
            uresourced_installed=True,
        )
        defaults.update(overrides)
        return self.gaming.GamingState(**defaults)

    def _open(self, state):
        with patch.object(self.gaming, "inspect_gaming", return_value=state):
            win = self.gaming.create_gaming_window(self.owner)
        self.windows.append(win)
        return win

    def _drain_busy(self, win):
        deadline = time.monotonic() + 5
        ctx = self.app.GLib.MainContext.default()
        while win.busy and time.monotonic() < deadline:
            while ctx.pending():
                ctx.iteration(False)
            time.sleep(0.01)

    def test_ready_state_and_two_tab_navigation(self):
        win = self._open(self._make_state(xbox_driver_installed=True))
        self.assertTrue(win.spotlight_box.has_css_class("cp-gaming-spotlight-ready"))
        self.assertEqual(win.view_stack.get_visible_child_name(), "readiness")
        # All-green readiness rows use clean checkmarks with no cluttering buttons
        self.assertTrue(win.gpu_icon.get_visible())
        self.assertTrue(win.gpu_icon.has_css_class("success"))
        self.assertFalse(win.gpu_button.get_visible())
        self.assertTrue(win.controller_icon.has_css_class("success"))
        self.assertFalse(win.controller_fix_button.get_visible())
        self.assertTrue(win.xbox_icon.get_visible())
        self.assertTrue(win.xbox_icon.has_css_class("success"))
        self.assertFalse(win.xbox_pill.get_visible())
        self.assertFalse(win.xbox_button.get_visible())
        self.assertTrue(win.kernel_icon.get_visible())
        self.assertTrue(win.kernel_icon.has_css_class("success"))
        self.assertFalse(win.kernel_pill.get_visible())
        self.assertTrue(win.steam_button.get_sensitive())
        self.assertTrue(win.split_lock_switch.get_sensitive())
        self.assertFalse(win.split_lock_switch.get_active())
        self.assertIn("Not recommended", win.split_lock_switch.get_title())

        win.select_page("game-mode")
        self.assertEqual(win.view_stack.get_visible_child_name(), "game-mode")
        self.assertTrue(win.gamemode_primary_button.get_visible())
        self.assertFalse(hasattr(win, "gamemode_remove_button"))
        self.assertTrue(win.uresourced_icon.get_visible())
        self.assertTrue(win.uresourced_icon.has_css_class("success"))
        self.assertFalse(win.uresourced_pill.get_visible())
        self.assertFalse(win.uresourced_fix_button.get_visible())

    def test_attention_states_for_nouveau_and_missing_controller_rules(self):
        win_gpu = self._open(self._make_state(nvidia_using_nouveau=True))
        self.assertTrue(win_gpu.spotlight_box.has_css_class("cp-gaming-spotlight-attention"))
        self.assertTrue(win_gpu.gpu_button.get_visible())
        self.assertTrue(win_gpu.gpu_icon.has_css_class("warning"))
        self.assertTrue(win_gpu.xbox_button.get_visible())
        self.assertTrue(win_gpu.xbox_pill.get_visible())
        self.assertFalse(win_gpu.xbox_icon.get_visible())
        win_gpu._on_spotlight_clicked(None)
        self.owner._launch.assert_called_once_with(["anduinos-driver-center"])

        self.owner._launch.reset_mock()
        win_gpu.gpu_button.emit("clicked")
        self.owner._launch.assert_called_once_with(["anduinos-driver-center"])

        self.owner._launch.reset_mock()
        win_gpu.xbox_button.emit("clicked")
        self.owner._launch.assert_called_once_with(
            ["anduinos-driver-center", "--page", "xbox"]
        )

        win_ctrl = self._open(
            self._make_state(controller_rules_installed=False, controller_package=None)
        )
        self.assertTrue(win_ctrl.spotlight_box.has_css_class("cp-gaming-spotlight-attention"))
        self.assertTrue(win_ctrl.controller_icon.has_css_class("warning"))
        self.assertTrue(win_ctrl.controller_fix_button.get_visible())
        win_ctrl._on_spotlight_clicked(None)
        cmds = self.owner._run_streaming_commands.call_args.args[0]
        self.assertEqual(
            cmds,
            [["/usr/bin/pkexec", self.gaming.GAMING_HELPER, "install-controller-rules"]],
        )

    def test_arm64_gracefully_disables_x86_only_items(self):
        win = self._open(
            self._make_state(
                arch="arm64",
                split_lock_supported=False,
                split_lock_live_mitigate=None,
            )
        )
        self.assertFalse(win.steam_button.get_sensitive())
        self.assertFalse(win.protonup_button.get_sensitive())
        self.assertFalse(win.bottles_button.get_sensitive())
        self.assertEqual(win.bottles_pill.get_label(), "x86_64 only")
        self.assertFalse(win.split_lock_switch.get_visible())
        self.assertFalse(win.split_lock_switch.get_sensitive())

        # ARM64 copy must not mention i386 / 32-bit / 64-bit or assume Flatpak Steam.
        tools_desc = win.tools_group.get_description()
        self.assertNotIn("32-bit", tools_desc)
        self.assertNotIn("i386", tools_desc)
        self.assertIn("x86_64", tools_desc)

        gm_sub = win.gamemode_row.get_subtitle()
        self.assertNotIn("i386", gm_sub)
        self.assertNotIn("64-bit", gm_sub)
        self.assertIn("GameMode", gm_sub)

        tip_sub = win.gm_tip_row.get_subtitle()
        self.assertNotIn("Steam", tip_sub)
        self.assertIn("gamemoderun %command%", tip_sub)
        self.assertNotIn("automatically", tip_sub)

        tuning_desc = win.tuning_group.get_description()
        self.assertNotIn("reversible configuration files", tuning_desc)

        # ARM64 keeps calm green styling without harsh warning, while stating x86_64 limits honestly.
        self.assertTrue(win.spotlight_box.has_css_class("cp-gaming-spotlight-ready"))
        self.assertIn("ARM64", win.spotlight_title.get_text())
        self.assertIn("x86_64", win.spotlight_subtitle.get_text())

    def test_partial_kernel_and_empty_gpu_avoid_false_green_claims(self):
        win_partial = self._open(self._make_state(ntsync_available=False, ntsync_world_rw=False))
        self.assertTrue(win_partial.spotlight_box.has_css_class("cp-gaming-spotlight-ready"))
        self.assertEqual(win_partial.spotlight_title.get_text(), "Ready for Gaming")
        self.assertIn("not active on this kernel", win_partial.spotlight_subtitle.get_text())
        self.assertNotIn("kernel performance optimizations are active", win_partial.spotlight_subtitle.get_text())
        self.assertTrue(win_partial.kernel_pill.get_visible())
        self.assertTrue(win_partial.spotlight_button.get_visible())

        win_no_gpu = self._open(self._make_state(gpus=()))
        self.assertTrue(win_no_gpu.gpu_icon.has_css_class("dim-label"))
        self.assertFalse(win_no_gpu.gpu_icon.has_css_class("success"))
        self.assertTrue(win_no_gpu.gpu_button.get_visible())

    def test_x86_64_keeps_split_lock_and_i386_free_copy(self):
        win = self._open(
            self._make_state(
                arch="amd64",
                split_lock_supported=False,
                split_lock_live_mitigate=None,
            )
        )
        self.assertTrue(win.split_lock_switch.get_visible())
        self.assertFalse(win.split_lock_switch.get_sensitive())
        self.assertIn("32-bit", win.tools_group.get_description())
        self.assertIn("i386", win.gamemode_row.get_subtitle())
        tip_x86 = win.gm_tip_row.get_subtitle()
        self.assertIn("Steam", tip_x86)
        self.assertIn("gamemoderun %command%", tip_x86)
        self.assertNotIn("automatically", tip_x86)
        self.assertIn("reversible configuration files", win.tuning_group.get_description())

    def test_split_lock_toggle_applies_and_reverts_on_polkit_cancel(self):
        win = self._open(self._make_state())
        cancelled = Mock(returncode=126, stdout="", stderr="")
        with (
            patch.object(self.gaming.subprocess, "run", return_value=cancelled) as run_mock,
            patch.object(self.gaming, "inspect_gaming", return_value=self._make_state()),
        ):
            win.split_lock_switch.set_active(True)
            self._drain_busy(win)
        self.assertEqual(
            run_mock.call_args.args[0],
            ["/usr/bin/pkexec", self.gaming.GAMING_HELPER, "set-split-lock", "off"],
        )
        # Reverted back to False after Polkit cancel
        self.assertFalse(win.split_lock_switch.get_active())
        self.assertTrue(win.status_label.get_visible())

    def test_gamemode_permission_and_active_states(self):
        win_perm = self._open(
            self._make_state(
                gamemode_installed=True,
                gamemode_in_group=False,
                gamemode_group_active=False,
            )
        )
        self.assertTrue(win_perm.gamemode_primary_button.get_visible())
        self.assertTrue(win_perm.gamemode_icon.get_visible())
        self.assertTrue(win_perm.gamemode_icon.has_css_class("warning"))
        self.assertFalse(win_perm.gamemode_pill.get_visible())

        win_ready = self._open(
            self._make_state(
                gamemode_installed=True,
                gamemode_in_group=True,
                gamemode_group_active=True,
                gamemode_daemon_state="inactive",
            )
        )
        self.assertFalse(win_ready.gamemode_primary_button.get_visible())
        self.assertTrue(win_ready.gamemode_icon.get_visible())
        self.assertTrue(win_ready.gamemode_icon.has_css_class("success"))
        self.assertFalse(win_ready.gamemode_pill.get_visible())

        with patch.object(
            self.gaming.shutil, "which", return_value="/usr/bin/gnome-session-quit"
        ):
            win_signout = self._open(
                self._make_state(
                    gamemode_installed=True,
                    gamemode_in_group=True,
                    gamemode_group_active=False,
                    gamemode_daemon_state="inactive",
                )
            )
        self.assertTrue(win_signout.gamemode_primary_button.get_visible())
        self.assertTrue(win_signout.gamemode_pill.get_visible())
        self.assertFalse(win_signout.gamemode_icon.get_visible())
        self.owner._launch.reset_mock()
        win_signout.gamemode_primary_button.emit("clicked")
        self.owner._launch.assert_called_once_with(["gnome-session-quit", "--logout"])

    def test_uresourced_installed_but_inactive_shows_warning_and_fix_button(self):
        win = self._open(
            self._make_state(
                uresourced_installed=True,
                uresourced_active=False,
            )
        )
        self.assertFalse(win.uresourced_icon.get_visible())
        self.assertTrue(win.uresourced_pill.get_visible())
        self.assertEqual(win.uresourced_pill.get_label(), "Inactive")
        self.assertIn("not running", win.uresourced_row.get_subtitle())
        self.assertTrue(win.uresourced_fix_button.get_visible())
        with patch.object(win, "_run_quick_helper") as quick:
            win.uresourced_fix_button.emit("clicked")
        quick.assert_called_once()
        self.assertEqual(
            quick.call_args.args[0],
            ["/usr/bin/pkexec", self.gaming.GAMING_HELPER, "start-uresourced"],
        )


if __name__ == "__main__":
    unittest.main()
