"""GUI test verifying the Control Panel top-right menu exposes About AnduinOS."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


class MainMenuUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("CONTROL_PANEL_UI_TESTS") != "1":
            raise RuntimeError("Run the gui test profile")
        from anduinos_control_panel import app

        cls.app_module = app
        app.Adw.init()
        cls.application = app.Adw.Application(
            application_id="com.anduinos.ControlPanel.MenuTest"
        )
        cls.application.register(None)

    def test_top_right_dropdown_menu_includes_about_anduinos_and_about_control_panel(self):
        app = self.app_module
        with (
            patch.object(app.ControlPanelWindow, "_rebuild_categories"),
            patch.object(app, "_", side_effect=lambda value: value),
        ):
            window = app.ControlPanelWindow(self.application)
            try:
                menu = window.main_menu
                items = [
                    (
                        menu.get_item_attribute_value(i, "label", None).unpack(),
                        menu.get_item_attribute_value(i, "action", None).unpack(),
                    )
                    for i in range(menu.get_n_items())
                ]
                self.assertEqual(
                    items,
                    [
                        ("About AnduinOS", "app.about_anduinos"),
                        ("About Control Panel", "app.about"),
                    ],
                )
            finally:
                window.destroy()


if __name__ == "__main__":
    unittest.main()
