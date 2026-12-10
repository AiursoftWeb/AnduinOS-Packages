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


if __name__ == "__main__":
    unittest.main()
