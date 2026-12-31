"""Headless GTK4/Libadwaita GUI & Glass Card v1.3 gate tests for anduinos-kiosk."""

from __future__ import annotations

import gettext
from pathlib import Path
import unittest
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

import anduinos_kiosk.i18n as kiosk_i18n  # noqa: E402
from anduinos_kiosk.exit_dialog import EXIT_DIALOG_CSS, KioskExitDialogApp  # noqa: E402
from anduinos_kiosk.gui import GLASS_CSS, WIZARD_STAGES, KioskApplication, KioskWindow  # noqa: E402
from anduinos_kiosk.system_ops import InstalledApp  # noqa: E402

BANNED_V13_SELECTORS = (
    "overlay-split-view > border",
    "popover > contents",
    "popover > arrow",
    "scale trough",
    "scale highlight",
    "scale slider",
    "color-mix(in oklch",
)


class KioskGuiTests(unittest.TestCase):
    def setUp(self) -> None:
        Adw.init()

    def _make_app(self, *, bypass_payment: bool) -> KioskApplication:
        app = KioskApplication(bypass_payment=bypass_payment)
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        suffix = "".join(c for c in self._testMethodName if c.isalnum())
        app.set_application_id(f"com.anduinos.Kiosk.T{suffix}")
        app.register(None)
        return app

    def test_glass_card_v13_css_parses_zero_errors_and_no_banned_selectors(self) -> None:
        for name, css in (("gui.GLASS_CSS", GLASS_CSS), ("exit_dialog.EXIT_DIALOG_CSS", EXIT_DIALOG_CSS)):
            for banned in BANNED_V13_SELECTORS:
                self.assertNotIn(banned, css, f"Banned v1.3 selector {banned!r} found in {name}")

            errors: list[str] = []
            provider = Gtk.CssProvider()
            provider.connect("parsing-error", lambda _p, _sec, err: errors.append(err.message))
            provider.load_from_string(css)
            self.assertEqual(errors, [], f"CSS parse errors in {name}: {errors}")

    def test_pro_gate_window_renders_when_unlicensed(self) -> None:
        app = self._make_app(bypass_payment=False)
        with mock.patch("anduinos_kiosk.gui.is_pro_activated", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False):
            win = KioskWindow(app, bypass_payment=False, force_active_view=False)
            self.assertFalse(win._pro_ok)
            self.assertFalse(win._active)
            self.assertTrue(win.has_css_class("kiosk-window"))
            win.close()

    def test_oobe_split_shell_sidebar_dark_light_and_presets(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_btrfs_root", return_value=True), \
             mock.patch("anduinos_kiosk.gui.has_separate_home_mount", return_value=True):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            self.assertTrue(win._pro_ok)
            self.assertIsInstance(win._split_view, Adw.OverlaySplitView)
            self.assertIsInstance(win._nav_list, Gtk.ListBox)
            self.assertTrue(win._nav_list.has_css_class("navigation-sidebar"))
            self.assertEqual(len(win._nav_rows), len(WIZARD_STAGES))
            self.assertEqual(len(WIZARD_STAGES), 5)
            self.assertEqual(len(win._preset_buttons), 4)
            self.assertEqual(len(win._launch_buttons), 8)
            self.assertTrue(win._preset_buttons[win.cfg.preset].has_css_class("is-selected"))
            # Card grids must never stretch vertically when window is maximized/fullscreened
            self.assertFalse(win._preset_grid.get_vexpand())
            self.assertFalse(win._launch_grid.get_vexpand())

            # Dark / Light dynamic theme classes
            win._sync_color_scheme(force_dark=True)
            self.assertTrue(win.has_css_class("kiosk-dark"))
            self.assertFalse(win.has_css_class("kiosk-light"))
            win._sync_color_scheme(force_dark=False)
            self.assertTrue(win.has_css_class("kiosk-light"))
            self.assertFalse(win.has_css_class("kiosk-dark"))

            # Sidebar row navigation updates step stack & Done badges
            win._go_step(1)
            self.assertEqual(win._step_index, 1)
            self.assertTrue(win._nav_icons[0].has_css_class("is-done"))

            # Selecting Gaming Console keeps collapsed drawers collapsed & configures desktop+once+normal sleep
            win._on_select_preset(win._preset_buttons["gaming_console"], "gaming_console")
            self.assertEqual(win.cfg.storage.system_protection, "none")
            self.assertEqual(win.cfg.session, "desktop")
            self.assertEqual(win.cfg.launch_mode, "once")
            self.assertFalse(win.cfg.power.inhibit_idle_ac)
            self.assertFalse(win._adv_expander.get_expanded())
            self.assertFalse(win._primitives_expander.get_expanded())
            self.assertTrue(win._preset_buttons["gaming_console"].has_css_class("is-selected"))

            # Manually expanding the advanced drawer MUST NOT auto-collapse when comparing presets
            win._adv_expander.set_expanded(True)
            win._on_select_preset(win._preset_buttons["digital_signage"], "digital_signage")
            self.assertTrue(win._adv_expander.get_expanded())
            win._on_select_preset(win._preset_buttons["public_terminal"], "public_terminal")
            self.assertTrue(win._adv_expander.get_expanded())
            self.assertEqual(win.cfg.storage.system_protection, "overlayfs")
            self.assertTrue(win.cfg.storage.rollback_home)

            # Selecting Advanced Mode automatically expands BOTH storage and primitive drawers & picks custom card
            win._on_select_preset(win._preset_buttons["advanced"], "advanced")
            self.assertTrue(win._adv_expander.get_expanded())
            self.assertTrue(win._primitives_expander.get_expanded())
            self.assertTrue(win._launch_buttons["custom"].has_css_class("is-selected"))
            self.assertFalse(win._target_stack.get_visible())

            # Step 3 -> Step 4: 7-card launch picker + details live compilation (Photo Slideshow)
            win._go_step(2)
            with mock.patch("anduinos_kiosk.gui.detect_mpv_installed", return_value=True):
                win._on_select_launch_type(win._launch_buttons["photo"], "photo")
            self.assertTrue(win._launch_buttons["photo"].has_css_class("is-selected"))
            self.assertTrue(win._target_stack.get_visible())
            win._go_step(3)
            win._media_dir_row.set_text("/home/kiosk/Photos")
            win._photo_seconds_row.set_value(10)
            self.assertEqual(win.cfg.session, "kiosk")
            self.assertEqual(win.cfg.launch_mode, "keepalive")
            self.assertIn("--image-display-duration=10", win.cfg.command)
            self.assertIn("/home/kiosk/Photos", win._prim_cmd_row.get_text())

            # Step 3 -> Step 4: Presentation (PPT) compiles live copyable anduinos-kiosk-ppt CLI
            win._go_step(2)
            with mock.patch("anduinos_kiosk.gui.detect_libreoffice_installed", return_value=True):
                win._on_select_launch_type(win._launch_buttons["ppt"], "ppt")
            self.assertTrue(win._launch_buttons["ppt"].has_css_class("is-selected"))
            win._go_step(3)
            win._ppt_file_row.set_text("")
            win._on_next(win._next_btn)
            self.assertEqual(win._step_index, 3)
            self.assertTrue(win._ppt_file_row.has_css_class("error"))

            win._ppt_file_row.set_text("/home/kiosk/Slides/demo.pptx")
            win._ppt_seconds_row.set_value(12)
            self.assertEqual(
                win.cfg.command,
                ["anduinos-kiosk-ppt", "--seconds", "12", "--loop", "/home/kiosk/Slides/demo.pptx"],
            )
            self.assertEqual(
                win._prim_cmd_row.get_text(),
                "anduinos-kiosk-ppt --seconds 12 --loop /home/kiosk/Slides/demo.pptx",
            )
            win._ppt_loop_row.set_active(False)
            self.assertIn("--no-loop", win._prim_cmd_row.get_text())

            # Declining missing LibreOffice prompt reverts Step 3 card back to previous selection
            win._on_select_launch_type(win._launch_buttons["web"], "web")
            self.assertEqual(win.cfg.recipe.kind, "web")
            with mock.patch("anduinos_kiosk.gui.detect_libreoffice_installed", return_value=False), \
                 mock.patch.object(win, "_prompt_install_dep") as mock_prompt:
                win._on_select_launch_type(win._launch_buttons["ppt"], "ppt")
                mock_prompt.assert_called_once_with(
                    "libreoffice", "LibreOffice Impress", revert_kind="web"
                )

            # Selecting Custom Command hides redundant recipe stack & auto-expands Execution Primitives
            win._on_select_launch_type(win._launch_buttons["custom"], "custom")
            self.assertFalse(win._target_stack.get_visible())
            self.assertTrue(win._primitives_expander.get_expanded())
            win._prim_cmd_row.set_text("/usr/games/gnome-chess")
            self.assertEqual(win.cfg.command, ["/usr/games/gnome-chess"])
            self.assertEqual(win.cfg.recipe.custom_command, "/usr/games/gnome-chess")

            # Manual primitive override: selecting Desktop Only forces desktop session & disables command entry
            win._launch_mode_combo.set_selected(win._launch_mode_keys.index("none"))
            self.assertEqual(win.cfg.session, "desktop")
            self.assertEqual(win.cfg.launch_mode, "none")
            self.assertFalse(win._prim_cmd_row.get_sensitive())
            win.close()

    def test_sleep_policy_combo_hides_battery_option_on_desktops(self) -> None:
        app = self._make_app(bypass_payment=True)
        # Desktop without battery -> only 2 options (normal, never), gaming_console maps to normal
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_btrfs_root", return_value=True), \
             mock.patch("anduinos_kiosk.gui.has_battery", return_value=False):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            self.assertEqual(win._sleep_policy_keys, ["normal", "never"])
            win._on_select_preset(win._preset_buttons["gaming_console"], "gaming_console")
            self.assertEqual(win._sleep_policy_keys[win._sleep_policy_combo.get_selected()], "normal")
            win._on_select_preset(win._preset_buttons["digital_signage"], "digital_signage")
            self.assertEqual(win._sleep_policy_keys[win._sleep_policy_combo.get_selected()], "never")
            win._sleep_policy_combo.set_selected(win._sleep_policy_keys.index("normal"))
            cfg = win._collect_cfg_from_ui(require_pw=False)
            self.assertFalse(cfg.power.inhibit_idle_ac)
            self.assertTrue(cfg.power.allow_battery_sleep)
            win.close()

        # Laptop / handheld with battery -> 3 options including ac_only
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.has_battery", return_value=True):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            self.assertEqual(win._sleep_policy_keys, ["normal", "ac_only", "never"])
            win._on_select_preset(win._preset_buttons["gaming_console"], "gaming_console")
            self.assertEqual(win._sleep_policy_keys[win._sleep_policy_combo.get_selected()], "normal")
            win._sleep_policy_combo.set_selected(win._sleep_policy_keys.index("ac_only"))
            cfg = win._collect_cfg_from_ui(require_pw=False)
            self.assertTrue(cfg.power.inhibit_idle_ac)
            self.assertTrue(cfg.power.allow_battery_sleep)
            win.close()

    def test_step4_inline_validation_auto_https_and_step5_ux_polish(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.list_non_sudo_users", return_value=[]):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)

            # Step 5 hides greyed-out user dropdown when no non-sudo users exist
            self.assertFalse(win._user_combo.get_visible())
            self.assertTrue(win._create_user_expander.get_expanded())

            # Step 4 blocks Next on empty URL, then auto-prepends https:// for bare hostname
            win._on_select_launch_type(win._launch_buttons["web"], "web")
            win._go_step(3)
            win._url_row.set_text("")
            win._on_next(win._next_btn)
            self.assertEqual(win._step_index, 3)
            self.assertTrue(win._url_row.has_css_class("error"))

            win._url_row.set_text("grafana.local:3000")
            self.assertFalse(win._url_row.has_css_class("error"))
            # Toggling Auto-Maximize Webpage Video updates live CLI primitive to anduinos-kiosk-web
            win._web_fs_video_row.set_active(True)
            self.assertIn("anduinos-kiosk-web --fullscreen-video --browser firefox", win._prim_cmd_row.get_text())
            win._web_fs_video_row.set_active(False)
            self.assertIn("firefox --kiosk", win._prim_cmd_row.get_text())
            win._on_next(win._next_btn)
            self.assertEqual(win._step_index, 4)
            self.assertEqual(win._url_row.get_text(), "https://grafana.local:3000")

            # Step 5 exit password hint switches accurately between fullscreen kiosk and desktop sessions
            win._on_select_launch_type(win._launch_buttons["web"], "web")
            self.assertIn("keyboard", win._pw_grp.get_description().lower())
            self.assertNotIn("app menu", win._pw_grp.get_description().lower())
            win._on_select_launch_type(win._launch_buttons["desktop"], "desktop")
            self.assertIn("app menu", win._pw_grp.get_description().lower())

            # Live password length & match icons on Step 5
            win._exit_pw_row.set_text("12")
            self.assertTrue(win._pw_len_icon.get_visible())
            self.assertTrue(win._pw_len_icon.has_css_class("kiosk-err-icon"))
            win._exit_pw_row.set_text("123456")
            self.assertTrue(win._pw_len_icon.has_css_class("kiosk-ok-icon"))
            win._exit_pw_confirm_row.set_text("1234")
            self.assertTrue(win._pw_match_icon.has_css_class("kiosk-err-icon"))
            win._exit_pw_confirm_row.set_text("123456")
            self.assertTrue(win._pw_match_icon.has_css_class("kiosk-ok-icon"))
            win.close()

    def test_steam_big_picture_switch_only_visible_for_steam_app(self) -> None:
        app = self._make_app(bypass_payment=True)
        fake_apps = [
            InstalledApp("nm-connection-editor.desktop", "Advanced Network Configuration", ("nm-connection-editor",), ""),
            InstalledApp("com.valvesoftware.Steam.desktop", "Steam", ("flatpak", "run", "com.valvesoftware.Steam"), "", True),
            InstalledApp("org.gnome.Chess.desktop", "GNOME Chess", ("/usr/games/gnome-chess",), ""),
        ]
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.list_installed_apps", return_value=fake_apps):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            win._on_select_launch_type(win._launch_buttons["app"], "app")
            win._go_step(3)

            # Non-Steam app -> Steam Big Picture switch MUST be hidden
            win._app_combo.set_selected(0)
            self.assertFalse(win._steam_tenfoot_row.get_visible())
            self.assertEqual(win.cfg.command, ["nm-connection-editor"])

            # Steam app -> Steam Big Picture switch visible & appends -tenfoot
            win._app_combo.set_selected(1)
            self.assertTrue(win._steam_tenfoot_row.get_visible())
            self.assertIn("-tenfoot", win.cfg.command)

            # Switching back to GNOME Chess hides it again
            win._app_combo.set_selected(2)
            self.assertFalse(win._steam_tenfoot_row.get_visible())
            self.assertEqual(win.cfg.command, ["/usr/games/gnome-chess"])

            # Gaming Device preset auto-selects Steam when installed
            win._on_select_preset(win._preset_buttons["gaming_console"], "gaming_console")
            self.assertEqual(win._app_combo.get_selected(), 1)
            self.assertTrue(win._steam_tenfoot_row.get_visible())
            win.close()

    def test_zero_css_graceful_degradation(self) -> None:
        # Instantiate KioskWindow directly without loading GLASS_CSS (pure stock Libadwaita)
        app = Adw.Application(
            application_id="com.anduinos.Kiosk.ZeroCssTest",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        app.register(None)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            sidebar = win._split_view.get_sidebar()
            self.assertIsNotNone(sidebar)
            # Structural outer margins live on GTK widgets, never exclusively in CSS padding
            self.assertGreater(sidebar.get_margin_start(), 0)
            self.assertGreater(sidebar.get_margin_end(), 0)
            win._go_step(4)
            self.assertTrue(win._enable_btn.get_visible())
            win.close()

    def test_active_kiosk_status_exit_view_renders(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_boot", return_value=True), \
             mock.patch("anduinos_kiosk.gui.read_grubenv", return_value={"anduinos_kiosk": "1", "anduinos_kiosk_overlay": "1"}):
            win = KioskWindow(app, bypass_payment=True, force_active_view=True)
            self.assertTrue(win._active)
            win.close()

    def test_exit_dialog_instantiates_without_error(self) -> None:
        dialog_app = KioskExitDialogApp()
        self.assertEqual(dialog_app.get_application_id(), "com.anduinos.Kiosk.ExitDialog")

    def test_application_id_and_desktop_entry_preserve_taskbar_icon_matching(self) -> None:
        # Both normal and --bypass-payment launches MUST keep com.anduinos.Kiosk as
        # application_id so Wayland/GNOME Shell matches com.anduinos.Kiosk.desktop
        # and displays our Fluent Acrylic taskbar icon instead of a generic gear.
        normal_app = KioskApplication(bypass_payment=False)
        self.assertEqual(normal_app.get_application_id(), "com.anduinos.Kiosk")
        bypass_app = KioskApplication(bypass_payment=True)
        self.assertEqual(bypass_app.get_application_id(), "com.anduinos.Kiosk")
        self.assertTrue(bool(bypass_app.get_flags() & Gio.ApplicationFlags.NON_UNIQUE))

        desktop_text = (
            Path(__file__).resolve().parents[1] / "data" / "com.anduinos.Kiosk.desktop"
        ).read_text(encoding="utf-8")
        self.assertIn("Icon=com.anduinos.Kiosk\n", desktop_text)
        self.assertIn("StartupWMClass=com.anduinos.Kiosk\n", desktop_text)
        self.assertIn("NoDisplay=true\n", desktop_text)

    def test_hide_cursor_switch_syncs_with_presets_and_config(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_btrfs_root", return_value=True), \
             mock.patch("anduinos_kiosk.gui.has_separate_home_mount", return_value=True):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            # Default digital_signage preset enables auto-hide mouse cursor
            self.assertTrue(win._hide_cursor_switch.get_active())
            self.assertTrue(win.cfg.behavior.hide_cursor)
            # Gaming console disables it
            win._on_select_preset(win._preset_buttons["gaming_console"], "gaming_console")
            self.assertFalse(win._hide_cursor_switch.get_active())
            self.assertFalse(win.cfg.behavior.hide_cursor)
            # Manual override in advanced drawer updates cfg cleanly
            win._hide_cursor_switch.set_active(True)
            win._read_mode_controls_into_cfg()
            self.assertTrue(win.cfg.behavior.hide_cursor)
            win.close()

    def test_all_compiled_locales_render_without_pango_markup_warnings(self) -> None:
        locale_root = Path(__file__).resolve().parents[1] / "locale"
        if not locale_root.is_dir():
            self.skipTest("Compiled locale/ directory not built yet")
        locales = sorted(p.parent.parent.name for p in locale_root.glob("*/LC_MESSAGES/anduinos-kiosk.mo"))
        self.assertGreaterEqual(len(locales), 28)

        warnings: list[str] = []

        def _log_handler(_domain, _level, message, *_args):
            warnings.append(message)

        handler_id = GLib.log_set_handler("Gtk", GLib.LogLevelFlags.LEVEL_WARNING, _log_handler)
        orig_trans = kiosk_i18n._translation
        try:
            app = self._make_app(bypass_payment=True)
            for lang in locales:
                kiosk_i18n._translation = gettext.translation(
                    "anduinos-kiosk", localedir=str(locale_root), languages=[lang]
                )
                with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False):
                    win = KioskWindow(app, bypass_payment=True, force_active_view=False)
                    for step_idx in (1, 2, 3, 4):
                        win._go_step(step_idx)
                    win.close()
        finally:
            kiosk_i18n._translation = orig_trans
            GLib.log_remove_handler("Gtk", handler_id)

        markup_warnings = [w for w in warnings if "markup" in w.lower() or "pango" in w.lower()]
        self.assertEqual(markup_warnings, [], f"Pango markup warnings across locales: {markup_warnings}")

    def test_non_btrfs_single_partition_ext4_disables_public_and_signage_and_shows_summary(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_btrfs_root", return_value=False), \
             mock.patch("anduinos_kiosk.gui.has_separate_home_mount", return_value=False):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            self.assertFalse(win._preset_buttons["public_terminal"].get_sensitive())
            self.assertFalse(win._preset_buttons["digital_signage"].get_sensitive())
            self.assertTrue(win._preset_buttons["gaming_console"].get_sensitive())
            self.assertTrue(win._preset_buttons["advanced"].get_sensitive())
            self.assertEqual(win.cfg.preset, "gaming_console")
            self.assertEqual(win.cfg.storage.system_protection, "none")
            self.assertFalse(win.cfg.storage.rollback_home)
            self.assertEqual(win._sys_prot_keys, ["none"])
            self.assertFalse(win._sys_prot_combo.get_sensitive())
            self.assertFalse(win._home_data_combo.get_sensitive())
            # Defensive guard: programmatic call to disabled presets must be ignored
            win._on_select_preset(win._preset_buttons["public_terminal"], "public_terminal")
            self.assertEqual(win.cfg.preset, "gaming_console")
            self.assertFalse(win.cfg.storage.rollback_home)
            # Step 5 summary explicitly displays user data persistence policy
            self.assertIn("User Data: Kept across reboots", win._summary_body.get_text())
            win.close()

    def test_non_btrfs_separate_home_disables_public_only_and_btrfs_shows_wipe_summary(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_btrfs_root", return_value=False), \
             mock.patch("anduinos_kiosk.gui.has_separate_home_mount", return_value=True):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)
            self.assertFalse(win._preset_buttons["public_terminal"].get_sensitive())
            self.assertTrue(win._preset_buttons["digital_signage"].get_sensitive())
            self.assertEqual(win.cfg.preset, "digital_signage")
            self.assertEqual(win._sys_prot_keys, ["none", "overlayfs"])
            self.assertTrue(win._sys_prot_combo.get_sensitive())
            self.assertFalse(win._home_data_combo.get_sensitive())
            self.assertIn("User Data: Kept across reboots", win._summary_body.get_text())
            win.close()

        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_btrfs_root", return_value=True), \
             mock.patch("anduinos_kiosk.gui.has_separate_home_mount", return_value=True):
            win_btrfs = KioskWindow(app, bypass_payment=True, force_active_view=False)
            self.assertTrue(win_btrfs._preset_buttons["public_terminal"].get_sensitive())
            win_btrfs._on_select_preset(win_btrfs._preset_buttons["public_terminal"], "public_terminal")
            self.assertTrue(win_btrfs.cfg.storage.rollback_home)
            self.assertIn("User Data: Wiped on every reboot", win_btrfs._summary_body.get_text())
            win_btrfs.close()

    def test_cross_page_clamp_widths_are_aligned(self) -> None:
        app = self._make_app(bypass_payment=True)
        with mock.patch("anduinos_kiosk.gui.is_kiosk_active", return_value=False), \
             mock.patch("anduinos_kiosk.gui.is_btrfs_root", return_value=True), \
             mock.patch("anduinos_kiosk.gui.has_separate_home_mount", return_value=True):
            win = KioskWindow(app, bypass_payment=True, force_active_view=False)

            pro_scroll = win._build_pro_gate_view()
            pro_clamp = pro_scroll.get_child()
            if isinstance(pro_clamp, Gtk.Viewport):
                pro_clamp = pro_clamp.get_child()
            self.assertIsInstance(pro_clamp, Adw.Clamp)
            self.assertEqual((pro_clamp.get_maximum_size(), pro_clamp.get_tightening_threshold()), (540, 540))

            with mock.patch("anduinos_kiosk.gui.is_kiosk_boot", return_value=False), \
                 mock.patch("anduinos_kiosk.gui.load_public_config", return_value={}), \
                 mock.patch("anduinos_kiosk.gui.read_grubenv", return_value={}):
                active_scroll = win._build_active_kiosk_view()
            active_clamp = active_scroll.get_child()
            if isinstance(active_clamp, Gtk.Viewport):
                active_clamp = active_clamp.get_child()
            self.assertIsInstance(active_clamp, Adw.Clamp)
            self.assertEqual((active_clamp.get_maximum_size(), active_clamp.get_tightening_threshold()), (620, 620))

            for idx, (stage_key, *_rest) in enumerate(WIZARD_STAGES):
                page = win._stack.get_child_by_name(stage_key)
                self.assertIsNotNone(page, f"Missing wizard page {stage_key}")
                child = page.get_child() if hasattr(page, "get_child") else None
                if isinstance(child, Gtk.Viewport):
                    child = child.get_child()
                self.assertIsInstance(child, Adw.Clamp, f"Step {idx + 1} ({stage_key}) root is not Adw.Clamp")
                self.assertEqual(
                    (child.get_maximum_size(), child.get_tightening_threshold()),
                    (680, 680),
                    f"Step {idx + 1} ({stage_key}) clamp mismatch",
                )
            win.close()


if __name__ == "__main__":
    unittest.main()
