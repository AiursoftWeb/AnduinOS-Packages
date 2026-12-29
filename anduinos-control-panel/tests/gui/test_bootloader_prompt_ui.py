"""GUI tests for the Control Panel startup bootloader upgrade prompt."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


class BootloaderPromptUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("CONTROL_PANEL_UI_TESTS") != "1":
            raise RuntimeError("Run the gui test profile")
        from anduinos_control_panel import app

        cls.app_module = app
        app.Adw.init()
        cls.application = app.Adw.Application(
            application_id="com.anduinos.ControlPanel.BootloaderPromptTest"
        )
        cls.application.register(None)

    def test_prompt_shows_docs_link_and_fix_opens_driver_center_secure_boot(self):
        app = self.app_module
        with (
            patch.object(app.ControlPanelWindow, "_rebuild_categories"),
            patch.object(app, "_", side_effect=lambda value: value),
            patch.object(app, "legacy_bootloader_upgrade_recommended", return_value=True),
        ):
            window = app.ControlPanelWindow(self.application)
            try:
                with patch.object(window, "_activate_topic") as activate_topic:
                    self.assertTrue(window.maybe_prompt_bootloader_upgrade())
                    dialog = window._bootloader_prompt_dialog
                    self.assertIsNotNone(dialog)
                    self.assertEqual(
                        dialog.get_heading(), "Bootloader Upgrade Recommended"
                    )
                    self.assertIn("Btrfs", dialog.get_body())
                    link = dialog.get_extra_child()
                    self.assertIsInstance(link, app.Gtk.LinkButton)
                    self.assertEqual(
                        link.get_uri(), app.BOOTLOADER_UPGRADE_DOCS_URL
                    )
                    self.assertEqual(dialog.get_default_response(), "fix")
                    self.assertEqual(dialog.get_close_response(), "cancel")

                    dialog.emit("response", "fix")
                    dialog.destroy()
                    activate_topic.assert_called_once_with("security.secure-boot")
                    self.assertIsNone(window._bootloader_prompt_dialog)
            finally:
                window.destroy()

    def test_cancel_dismisses_prompt_without_launching_driver_center(self):
        app = self.app_module
        with (
            patch.object(app.ControlPanelWindow, "_rebuild_categories"),
            patch.object(app, "_", side_effect=lambda value: value),
            patch.object(app, "legacy_bootloader_upgrade_recommended", return_value=True),
        ):
            window = app.ControlPanelWindow(self.application)
            try:
                with patch.object(window, "_activate_topic") as activate_topic:
                    self.assertTrue(window.maybe_prompt_bootloader_upgrade())
                    dialog = window._bootloader_prompt_dialog
                    self.assertIsNotNone(dialog)
                    dialog.emit("response", "cancel")
                    dialog.destroy()
                    activate_topic.assert_not_called()
                    self.assertIsNone(window._bootloader_prompt_dialog)
            finally:
                window.destroy()

    def test_prompt_is_skipped_when_bootloader_is_up_to_date(self):
        app = self.app_module
        with (
            patch.object(app.ControlPanelWindow, "_rebuild_categories"),
            patch.object(app, "legacy_bootloader_upgrade_recommended", return_value=False),
        ):
            window = app.ControlPanelWindow(self.application)
            try:
                self.assertFalse(window.maybe_prompt_bootloader_upgrade())
                self.assertIsNone(window._bootloader_prompt_dialog)
            finally:
                window.destroy()

    def test_application_do_activate_prompts_once_and_respects_suppression(self):
        app = self.app_module
        with (
            patch.object(app.ControlPanelWindow, "_rebuild_categories"),
            patch.object(app.ControlPanelWindow, "maybe_prompt_bootloader_upgrade") as maybe_prompt,
        ):
            application = app.ControlPanelApplication()
            application.set_application_id(
                "com.anduinos.ControlPanel.ActivatePromptTest"
            )
            application.register(None)
            application.do_activate()
            try:
                maybe_prompt.assert_called_once_with()
                # Re-activating with an existing window does not re-prompt.
                application.do_activate()
                maybe_prompt.assert_called_once_with()
            finally:
                for win in list(application.get_windows()):
                    win.destroy()

        with (
            patch.object(app.ControlPanelWindow, "_rebuild_categories"),
            patch.object(app.ControlPanelWindow, "maybe_prompt_bootloader_upgrade") as maybe_prompt,
        ):
            application = app.ControlPanelApplication()
            application.set_application_id(
                "com.anduinos.ControlPanel.SuppressPromptTest"
            )
            application.register(None)
            application._suppress_startup_prompt = True
            application.do_activate()
            try:
                maybe_prompt.assert_not_called()
            finally:
                for win in list(application.get_windows()):
                    win.destroy()

    def test_run_when_surface_ready_defers_until_mapped_and_sized(self):
        app = self.app_module
        with patch.object(app.ControlPanelWindow, "_rebuild_categories"):
            window = app.ControlPanelWindow(self.application)
            try:
                # Immediate path when already mapped with non-zero dimensions.
                calls: list[str] = []
                with (
                    patch.object(window, "get_mapped", return_value=True),
                    patch.object(window, "get_width", return_value=1166),
                    patch.object(window, "get_height", return_value=762),
                ):
                    window.run_when_surface_ready(lambda: calls.append("now"))
                self.assertEqual(calls, ["now"])

                # Deferred path when not yet mapped / 0x0 on cold Wayland start.
                deferred_calls: list[str] = []
                captured_ticks = []
                captured_idles = []
                state = {"mapped": False, "w": 0, "h": 0}
                with (
                    patch.object(window, "get_mapped", side_effect=lambda: state["mapped"]),
                    patch.object(window, "get_width", side_effect=lambda: state["w"]),
                    patch.object(window, "get_height", side_effect=lambda: state["h"]),
                    patch.object(window, "add_tick_callback", side_effect=lambda cb: captured_ticks.append(cb) or 1),
                    patch.object(app.GLib, "idle_add", side_effect=lambda cb: captured_idles.append(cb) or 1),
                ):
                    window.run_when_surface_ready(lambda: deferred_calls.append("later"))
                    self.assertEqual(deferred_calls, [])
                    self.assertEqual(len(captured_ticks), 1)
                    tick = captured_ticks[0]
                    # Still unmapped -> keep waiting
                    self.assertTrue(tick(window, None))
                    self.assertEqual(captured_idles, [])
                    # Frame 1 mapped & sized -> wait one more frame
                    state.update(mapped=True, w=1166, h=762)
                    self.assertTrue(tick(window, None))
                    self.assertEqual(captured_idles, [])
                    # Frame 2 mapped & sized -> schedule idle & disconnect tick
                    self.assertFalse(tick(window, None))
                    self.assertEqual(len(captured_idles), 1)
                    # Firing idle invokes callback once and returns False
                    self.assertFalse(captured_idles[0]())
                    self.assertEqual(deferred_calls, ["later"])
            finally:
                window.destroy()

    def test_do_command_line_defers_topic_and_error_via_surface_readiness(self):
        app = self.app_module
        from unittest.mock import MagicMock

        for topic_id, expected_rc, expected_method in (
            ("network.wireless-region", 0, "_activate_topic"),
            ("nonexistent.topic", 2, "_show_error"),
        ):
            with (
                patch.object(app.ControlPanelWindow, "_rebuild_categories"),
                patch.object(app.ControlPanelWindow, "run_when_surface_ready") as run_ready,
                patch.object(app.ControlPanelWindow, "_activate_topic") as activate_topic,
                patch.object(app.ControlPanelWindow, "_show_error") as show_error,
            ):
                application = app.ControlPanelApplication()
                application.set_application_id(
                    f"com.anduinos.ControlPanel.CliTest.Code{expected_rc}"
                )
                application.register(None)
                cmd = MagicMock()
                opts = MagicMock()
                opts.lookup_value.side_effect = (
                    lambda key, _vtype, tid=topic_id: app.GLib.Variant("s", tid)
                    if key == "topic"
                    else None
                )
                cmd.get_options_dict.return_value = opts
                try:
                    rc = application.do_command_line(cmd)
                    self.assertEqual(rc, expected_rc)
                    # Must not open modal synchronously before surface readiness.
                    activate_topic.assert_not_called()
                    show_error.assert_not_called()
                    run_ready.assert_called_once()
                    # Invoking the scheduled callback calls the target method.
                    run_ready.call_args.args[0]()
                    if expected_method == "_activate_topic":
                        activate_topic.assert_called_once_with(topic_id)
                    else:
                        show_error.assert_called_once()
                finally:
                    for win in list(application.get_windows()):
                        win.destroy()


if __name__ == "__main__":
    unittest.main()
