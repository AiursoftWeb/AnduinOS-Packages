"""GUI tests for Control Panel Glass Card split-view shell, drill-down, and search."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


class GlassCardViewsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("CONTROL_PANEL_UI_TESTS") != "1":
            raise RuntimeError("Run the gui test profile")
        from anduinos_control_panel import app

        cls.app_module = app
        app.Adw.init()
        cls.application = app.Adw.Application(
            application_id="com.anduinos.ControlPanel.GlassCardTest"
        )
        cls.application.register(None)

    def _build_window(self):
        app = self.app_module
        return app.ControlPanelWindow(self.application)

    def _children(self, container):
        items = []
        child = container.get_first_child()
        while child is not None:
            items.append(child)
            child = child.get_next_sibling()
        return items

    def test_home_categories_drill_down_and_large_icons_switch(self):
        app = self.app_module
        with (
            patch.object(app, "_", side_effect=lambda value: value),
            patch.object(app, "is_system_licensed", return_value=True),
            patch.object(app, "package_installed", return_value=True),
            patch.object(app, "flatpak_installed", return_value=True),
            patch.object(app, "command_available", return_value=True),
        ):
            window = self._build_window()
            try:
                self.assertTrue(window.has_css_class("cp-window"))
                self.assertTrue(
                    window.has_css_class("cp-dark")
                    or window.has_css_class("cp-light")
                )
                self.assertEqual(window.active_page, "home")
                self.assertEqual(window.view_mode, "category")

                cat_cards = self._children(window.grid)
                self.assertEqual(len(cat_cards), 10)
                expected_titles = [
                    "System and Security",
                    "System Components",
                    "Backup and Recovery",
                    "User Applications",
                    "Hardware and Drivers",
                    "Network and Internet",
                    "AI Stack",
                    "Compatibility and Performance",
                    "Appearance",
                    "User Accounts",
                ]
                actual_titles = [
                    window._category_pages[f"cat:{i}"][0]
                    for i in range(len(cat_cards))
                ]
                self.assertEqual(actual_titles, expected_titles)
                # System and Security omits the duplicate About AnduinOS item (kept in top banner)
                sec_titles = [
                    str(rec["title"])
                    for rec in window._all_item_records
                    if str(rec["category_title"]) == "System and Security"
                ]
                self.assertNotIn("About AnduinOS", sec_titles)
                self.assertEqual(sec_titles[0], "System Settings")
                self.assertEqual(len(sec_titles), 6)
                with patch.object(window, "_launch") as launch:
                    window._activate_topic("system.about")
                launch.assert_called_once_with(["aosver"])
                # Search and every detail clamp align to 790px (matching Home)
                self.assertEqual(window.search_clamp.get_maximum_size(), 790)
                for i in range(len(cat_cards)):
                    detail_scroll = window._category_pages[f"cat:{i}"][1]
                    viewport_or_clamp = detail_scroll.get_child()
                    detail_clamp = (
                        viewport_or_clamp.get_child()
                        if isinstance(viewport_or_clamp, app.Gtk.Viewport)
                        else viewport_or_clamp
                    )
                    self.assertEqual(detail_clamp.get_maximum_size(), 790)
                self.assertIsInstance(window._nav_list, app.Gtk.ListBox)
                self.assertTrue(window._nav_list.has_css_class("navigation-sidebar"))
                self.assertEqual(len(window._nav_rows), len(expected_titles) + 1)
                for card in cat_cards:
                    self.assertTrue(card.has_css_class("cp-cat-card"))
                    self.assertGreaterEqual(len(card._task_buttons), 2)

                # Clicking a Home category card header drills straight into its workbench page
                first_card = cat_cards[0]
                first_card._head_btn.emit("clicked")
                self.assertEqual(window.active_page, "cat:0")
                self.assertIs(window._nav_list.get_selected_row(), window._nav_rows["cat:0"])

                # Selecting Home in sidebar returns to Home
                window._nav_list.select_row(window._nav_rows["home"])
                self.assertEqual(window.active_page, "home")
                self.assertIs(window._nav_list.get_selected_row(), window._nav_rows["home"])

                # Large Icons toggle switches cleanly
                window.set_view_mode("icons")
                self.assertEqual(window.view_mode, "icons")
                icon_cards = self._children(window.icons_grid)
                self.assertGreaterEqual(len(icon_cards), 20)
                for applet in icon_cards:
                    self.assertTrue(applet.has_css_class("cp-applet-card"))
                    # Large Icons must request 26px (>24px) so Fluent resolves
                    # scalable full-color icons instead of 24px monochrome panel glyphs.
                    row = applet.get_child()
                    icon_well = row.get_first_child()
                    icon_img = icon_well.get_center_widget()
                    icon_name = icon_img.get_icon_name()
                    if icon_name is None or not icon_name.endswith("-symbolic"):
                        self.assertEqual(icon_img.get_pixel_size(), 26)
            finally:
                window.destroy()

    def test_sidebar_search_shows_ranked_cards_and_restores_previous_page(self):
        app = self.app_module
        with (
            patch.object(app, "_", side_effect=lambda value: value),
            patch.object(app, "is_system_licensed", return_value=False),
            patch.object(app, "package_installed", return_value=True),
            patch.object(app, "flatpak_installed", return_value=False),
            patch.object(app, "command_available", return_value=True),
        ):
            window = self._build_window()
            try:
                window.navigate_to("cat:1")
                self.assertEqual(window.active_page, "cat:1")

                window.search.set_text("Virtual Memory")
                window._search_changed(window.search)
                self.assertEqual(window.active_page, "search")
                results = self._children(window.search_results_box)
                self.assertEqual(len(results), 1)
                self.assertTrue(results[0].has_css_class("cp-detail-card"))
                self.assertFalse(window.empty.get_visible())

                # No matches shows empty status page
                window.search.set_text("zzzz-does-not-exist-setting")
                window._search_changed(window.search)
                self.assertFalse(window.search_results_box.get_visible())
                self.assertTrue(window.empty.get_visible())

                # Clearing search returns to the category page we came from
                window.search.set_text("")
                window._search_changed(window.search)
                self.assertEqual(window.active_page, "cat:1")
            finally:
                window.destroy()

    def test_each_tab_applies_unique_subtle_canvas_tint_and_search_resets_to_neutral(self):
        app = self.app_module
        from anduinos_control_panel.glass import TAB_TINT_SLUGS

        with (
            patch.object(app, "_", side_effect=lambda value: value),
            patch.object(app, "is_system_licensed", return_value=True),
            patch.object(app, "package_installed", return_value=True),
            patch.object(app, "flatpak_installed", return_value=False),
            patch.object(app, "command_available", return_value=True),
        ):
            window = self._build_window()
            try:
                expected_sequence = [
                    ("home", "home"),
                    ("cat:0", "security"),
                    ("cat:1", "components"),
                    ("cat:2", "recovery"),
                    ("cat:3", "programs"),
                    ("cat:4", "hardware"),
                    ("cat:5", "network"),
                    ("cat:6", "ai"),
                    ("cat:7", "compatibility"),
                    ("cat:8", "appearance"),
                    ("cat:9", "accounts"),
                ]
                seen_tints: set[str] = set()
                for page_key, expected_slug in expected_sequence:
                    window.navigate_to(page_key)
                    self.assertEqual(window.active_tab_tint, expected_slug)
                    seen_tints.add(expected_slug)
                    active_classes = [
                        f"cp-tab-{slug}"
                        for slug in TAB_TINT_SLUGS
                        if window.has_css_class(f"cp-tab-{slug}")
                    ]
                    self.assertEqual(active_classes, [f"cp-tab-{expected_slug}"])
                self.assertEqual(len(seen_tints), len(expected_sequence))

                # Searching uses neutral home tint; clearing search restores prior tab tint.
                window.navigate_to("cat:6")
                self.assertEqual(window.active_tab_tint, "ai")
                window.search.set_text("Voice")
                window._search_changed(window.search)
                self.assertEqual(window.active_page, "search")
                self.assertEqual(window.active_tab_tint, "home")
                self.assertTrue(window.has_css_class("cp-tab-home"))
                self.assertFalse(window.has_css_class("cp-tab-ai"))

                window.search.set_text("")
                window._search_changed(window.search)
                self.assertEqual(window.active_page, "cat:6")
                self.assertEqual(window.active_tab_tint, "ai")
                self.assertTrue(window.has_css_class("cp-tab-ai"))
            finally:
                window.destroy()

    def test_pro_encryption_and_recovery_visibility_matches_license_state(self):
        app = self.app_module
        for licensed in (False, True):
            with (
                self.subTest(licensed=licensed),
                patch.object(app, "_", side_effect=lambda value: value),
                patch.object(app, "is_system_licensed", return_value=licensed),
                patch.object(app, "package_installed", return_value=True),
                patch.object(app, "flatpak_installed", return_value=False),
                patch.object(app, "command_available", return_value=True),
            ):
                window = self._build_window()
                try:
                    titles = [str(rec["title"]) for rec in window._all_item_records]
                    security_titles = [
                        str(rec["title"])
                        for rec in window._all_item_records
                        if rec["category_title"] == "System and Security"
                    ]
                    recovery_titles = [
                        str(rec["title"])
                        for rec in window._all_item_records
                        if rec["category_title"] == "Backup and Recovery"
                    ]
                    if licensed:
                        self.assertIn("Disk Encryption", security_titles)
                        self.assertIn("Recovery Environment", recovery_titles)
                        self.assertEqual(
                            window._action_badges.get("Disk Encryption"),
                            ("PRO", "cp-pill-pro"),
                        )
                        self.assertEqual(
                            window._action_badges.get("Recovery Environment"),
                            ("PRO", "cp-pill-pro"),
                        )
                        window.search.set_text("Disk Encryption")
                        window._search_changed(window.search)
                        self.assertEqual(
                            len(self._children(window.search_results_box)), 1
                        )
                        window.search.set_text("Recovery Environment")
                        window._search_changed(window.search)
                        self.assertEqual(
                            len(self._children(window.search_results_box)), 1
                        )
                    else:
                        self.assertNotIn("Disk Encryption", titles)
                        self.assertNotIn("Recovery Environment", titles)
                        window.search.set_text("LUKS")
                        window._search_changed(window.search)
                        self.assertTrue(window.empty.get_visible())
                        window.search.set_text("aos_recovery")
                        window._search_changed(window.search)
                        self.assertTrue(window.empty.get_visible())
                finally:
                    window.destroy()

    def test_sidebar_hosts_start_window_controls_when_buttons_are_on_left(self):
        app = self.app_module
        gtk_settings = app.Gtk.Settings.get_default()
        orig_layout = gtk_settings.get_property("gtk-decoration-layout")
        try:
            gtk_settings.set_property("gtk-decoration-layout", "menu:minimize,maximize,close")
            with (
                patch.object(app, "_", side_effect=lambda value: value),
                patch.object(app, "is_system_licensed", return_value=False),
                patch.object(app, "package_installed", return_value=False),
                patch.object(app, "flatpak_installed", return_value=False),
                patch.object(app, "command_available", return_value=False),
            ):
                window = self._build_window()
                try:
                    self.assertFalse(window.sidebar_controls_handle.get_visible())
                    self.assertFalse(window.sidebar.has_css_class("has-start-controls"))

                    gtk_settings.set_property(
                        "gtk-decoration-layout", "close,minimize,maximize:menu"
                    )
                    ctx = app.GLib.MainContext.default()
                    while ctx.pending():
                        ctx.iteration(False)
                    self.assertTrue(window.sidebar_controls_handle.get_visible())
                    self.assertTrue(window.sidebar.has_css_class("has-start-controls"))
                finally:
                    window.destroy()
        finally:
            gtk_settings.set_property("gtk-decoration-layout", orig_layout)

    def test_applet_icon_widget_prefers_color_then_symbolic_then_bundled_fallback(self):
        app = self.app_module

        class _FakeTheme:
            def __init__(self, available: set[str]):
                self._available = available

            def has_icon(self, name: str) -> bool:
                return name in self._available

        display = app.Gdk.Display.get_default()

        with patch.object(
            app.Gtk.IconTheme,
            "get_for_display",
            return_value=_FakeTheme({"system-reboot", "system-reboot-symbolic"}),
        ):
            img = app._applet_icon_widget(
                "system-reboot", "preferences-system.svg", display, size=26
            )
            self.assertEqual(img.get_icon_name(), "system-reboot")
            self.assertEqual(img.get_pixel_size(), 26)

        with patch.object(
            app.Gtk.IconTheme,
            "get_for_display",
            return_value=_FakeTheme({"system-reboot-symbolic"}),
        ):
            img = app._applet_icon_widget(
                "system-reboot", "preferences-system.svg", display, size=26
            )
            self.assertEqual(img.get_icon_name(), "system-reboot-symbolic")
            self.assertEqual(img.get_pixel_size(), 20)

        with patch.object(
            app.Gtk.IconTheme,
            "get_for_display",
            return_value=_FakeTheme(set()),
        ):
            img = app._applet_icon_widget(
                "system-reboot", "preferences-system.svg", display, size=26
            )
            self.assertIsNone(img.get_icon_name())
            self.assertIsNotNone(img.get_paintable())
            self.assertEqual(img.get_pixel_size(), 26)

    def test_bottles_entry_hidden_on_arm64_unless_installed(self):
        app = self.app_module
        for x86_host, bottles_installed, expect_visible in (
            (False, False, False),
            (False, True, True),
            (True, False, True),
        ):
            with (
                self.subTest(x86_host=x86_host, bottles_installed=bottles_installed),
                patch.object(app, "_", side_effect=lambda value: value),
                patch.object(app, "is_system_licensed", return_value=False),
                patch.object(app, "package_installed", return_value=False),
                patch.object(app, "flatpak_installed", return_value=bottles_installed),
                patch.object(app, "command_available", return_value=False),
                patch.object(app, "is_x86_64_host", return_value=x86_host),
            ):
                window = self._build_window()
                try:
                    titles = [str(rec["title"]) for rec in window._all_item_records]
                    if expect_visible:
                        self.assertIn("Configure Bottles", titles)
                    else:
                        self.assertNotIn("Configure Bottles", titles)
                        window.search.set_text("bottles")
                        window._search_changed(window.search)
                        self.assertTrue(window.empty.get_visible())
                        with patch.object(window, "_show_error") as show_err:
                            window._activate_topic("compatibility.windows")
                        show_err.assert_called_once()
                finally:
                    window.destroy()

    def test_system_apps_entry_tracks_command_availability_in_programs_and_search(self):
        app = self.app_module
        for installed in (False, True):
            with (
                self.subTest(installed=installed),
                patch.object(app, "_", side_effect=lambda value: value),
                patch.object(app, "is_system_licensed", return_value=False),
                patch.object(app, "package_installed", return_value=False),
                patch.object(app, "flatpak_installed", return_value=False),
                patch.object(
                    app,
                    "command_available",
                    side_effect=lambda cmd, ok=installed: ok and cmd == "anduinos-apt-apps-manager",
                ),
            ):
                window = self._build_window()
                try:
                    records = [
                        rec for rec in window._all_item_records
                        if str(rec["title"]) == "System Apps"
                    ]
                    if installed:
                        self.assertEqual(len(records), 1)
                        self.assertEqual(str(records[0]["category_title"]), "System Components")
                        window.search.set_text("System Apps")
                        window._search_changed(window.search)
                        self.assertEqual(window.active_page, "search")
                        self.assertFalse(window.empty.get_visible())
                        with patch.object(window, "_launch") as launch:
                            window._activate_topic("programs.system-apps")
                        launch.assert_called_once_with(["anduinos-apt-apps-manager"])
                    else:
                        self.assertEqual(records, [])
                        window.search.set_text("System Apps")
                        window._search_changed(window.search)
                        self.assertTrue(window.empty.get_visible())
                        with patch.object(window, "_show_error") as show_err:
                            window._activate_topic("programs.system-apps")
                        show_err.assert_called_once()
                finally:
                    window.destroy()


if __name__ == "__main__":
    unittest.main()
