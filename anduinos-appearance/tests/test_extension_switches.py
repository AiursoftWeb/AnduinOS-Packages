"""The extension switches must include system defaults, not just dconf overrides."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


class ExtensionSwitchTests(unittest.TestCase):
    def test_icon_choices_preserve_other_settings_and_follow_external_changes(self):
        with tempfile.TemporaryDirectory(prefix="appearance-icons-test-") as directory:
            schema_dir = Path(directory) / "schemas"
            schema_dir.mkdir()
            (schema_dir / "test.gschema.xml").write_text('''
                <schemalist>
                  <schema id="org.gnome.shell" path="/org/gnome/shell/">
                    <key name="enabled-extensions" type="as"><default>[]</default></key>
                  </schema>
                  <schema id="org.gnome.desktop.interface" path="/org/gnome/desktop/interface/">
                    <key name="icon-theme" type="s"><default>'Fluent-dark'</default></key>
                    <key name="gtk-theme" type="s"><default>'Fluent-round-Dark'</default></key>
                    <key name="cursor-theme" type="s"><default>'Fluent-dark-cursors'</default></key>
                  </schema>
                </schemalist>
            ''', encoding="utf-8")
            subprocess.run(["glib-compile-schemas", str(schema_dir)], check=True)
            environment = dict(os.environ, GSETTINGS_BACKEND="memory", LANGUAGE="C",
                               GSETTINGS_SCHEMA_DIR=str(schema_dir), PYTHONPATH=str(SRC),
                               GDK_BACKEND="x11")
            result = subprocess.run(
                ["dbus-run-session", "--", "xvfb-run", "-a", sys.executable,
                 "-c", textwrap.dedent('''
                    import runpy
                    from unittest import mock
                    from gi.repository import Gio, GLib

                    loaded = runpy.run_path('src/anduinos-appearance', run_name='test')
                    class Window:
                        messages = []
                        def _toast(self, message):
                            self.messages.append(message)
                    window = Window()
                    page = loaded['ThemeWallpaperPage'](window)
                    settings = Gio.Settings.new('org.gnome.desktop.interface')
                    buttons = page.icon_buttons
                    def drain():
                        while GLib.MainContext.default().pending():
                            GLib.MainContext.default().iteration(False)

                    assert settings.get_user_value('icon-theme') is None
                    assert buttons['Fluent-dark'].get_active()
                    buttons['Adwaita'].emit('clicked')
                    drain()
                    assert settings.get_string('icon-theme') == 'Adwaita'
                    assert buttons['Adwaita'].get_active()
                    assert not buttons['Fluent-dark'].get_active()
                    assert settings.get_user_value('gtk-theme') is None
                    assert settings.get_user_value('cursor-theme') is None

                    reopened = loaded['ThemeWallpaperPage'](object())
                    assert reopened.icon_buttons['Adwaita'].get_active()
                    buttons['Fluent-dark'].emit('clicked')
                    drain()
                    assert settings.get_string('icon-theme') == 'Fluent-dark'
                    assert reopened.icon_buttons['Fluent-dark'].get_active()

                    settings.set_string('icon-theme', 'Fluent-blue')
                    drain()
                    assert buttons['Fluent-dark'].get_active()
                    assert settings.get_string('icon-theme') == 'Fluent-blue'
                    settings.set_string('icon-theme', 'Papirus')
                    drain()
                    assert not any(button.get_active() for button in buttons.values())
                    assert settings.get_string('icon-theme') == 'Papirus'
                    settings.reset('icon-theme')
                    drain()
                    assert buttons['Fluent-dark'].get_active()
                    assert settings.get_user_value('icon-theme') is None
                    with mock.patch.object(page._interface_settings, 'set_string', return_value=False):
                        buttons['Adwaita'].emit('clicked')
                    assert window.messages == ['Failed to change icon theme.']
                    assert buttons['Fluent-dark'].get_active()
                    assert not buttons['Adwaita'].get_active()
                    assert settings.get_user_value('icon-theme') is None
                    with mock.patch.object(page._interface_settings, 'is_writable', return_value=False):
                        page._sync_icon_theme()
                        assert not any(button.get_sensitive() for button in buttons.values())
                ''')], env=environment, cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("Failed to set text", result.stderr)

    def test_live_default_and_external_changes_are_reflected(self):
        with tempfile.TemporaryDirectory(prefix="appearance-extensions-test-") as directory:
            schema_dir = Path(directory) / "schemas"
            schema_dir.mkdir()
            (schema_dir / "org.gnome.shell.gschema.xml").write_text(
                textwrap.dedent("""\
                    <schemalist>
                      <schema id="org.gnome.shell" path="/org/gnome/shell/">
                        <key name="enabled-extensions" type="as">
                          <default>['ding@rastersoft.com']</default>
                        </key>
                      </schema>
                    </schemalist>
                """), encoding="utf-8")
            subprocess.run(["glib-compile-schemas", str(schema_dir)], check=True)
            profile = Path(directory) / "profile"
            profile.write_text("user-db:user\n", encoding="utf-8")
            environment = dict(
                os.environ,
                DCONF_PROFILE=str(profile),
                GSETTINGS_SCHEMA_DIR=str(schema_dir),
                XDG_CONFIG_HOME=directory,
                PYTHONPATH=str(SRC),
            )
            result = subprocess.run(
                ["dbus-run-session", "--", "xvfb-run", "-a", sys.executable,
                 "-c", textwrap.dedent("""\
                    import runpy
                    import subprocess
                    from unittest import mock
                    from gi.repository import Gio, GLib
                    from pathlib import Path

                    app = runpy.run_path(
                        str(Path('src/anduinos-appearance').resolve()),
                        run_name='AnduinOSAppearanceTest'
                    )
                    globals_ = app['DesktopWindowsPage'].__init__.__globals__
                    with mock.patch.dict(globals_, {'extension_settings': lambda *_: None}):
                        page = app['DesktopWindowsPage'](object())
                    assert not page.layout_picker_row.get_sensitive(), \
                        'missing optional tiling settings must not crash Appearance'
                    assert not page.tiling_popup_row.get_sensitive()
                    ding = page._widget_rows['ding@rastersoft.com']
                    assert subprocess.run(
                        ['dconf', 'read', '/org/gnome/shell/enabled-extensions'],
                        capture_output=True, text=True, check=True
                    ).stdout.strip() == ''
                    assert ding.get_active(), 'system default must show DING as enabled'

                    settings = Gio.Settings.new('org.gnome.shell')
                    settings.set_strv('enabled-extensions', [])
                    while GLib.MainContext.default().pending():
                        GLib.MainContext.default().iteration(False)
                    assert not ding.get_active(), 'external disable must refresh the switch'

                    settings.reset('enabled-extensions')
                    while GLib.MainContext.default().pending():
                        GLib.MainContext.default().iteration(False)
                    assert ding.get_active(), 'reset must restore the system default'
                """)],
                env=environment,
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("Failed to set text", result.stderr)

    def test_layout_picker_default_user_choice_and_external_changes(self):
        with tempfile.TemporaryDirectory(prefix="appearance-tiling-test-") as directory:
            root = Path(directory)
            schemas = root / 'schemas'
            schemas.mkdir()
            (schemas / 'shell.gschema.xml').write_text('''\
                <schemalist>
                  <schema id="org.gnome.shell" path="/org/gnome/shell/">
                    <key name="enabled-extensions" type="as"><default>[]</default></key>
                  </schema>
                  <schema id="org.gnome.desktop.interface" path="/org/gnome/desktop/interface/">
                    <key name="icon-theme" type="s"><default>'Fluent-dark'</default></key>
                  </schema>
                </schemalist>
            ''')
            # Extension schemas are normally local to their install directory,
            # rather than registered in the global GSettings schema source.
            extension_schemas = root / 'share/gnome-shell/extensions/tiling-assistant@leleat-on-github/schemas'
            extension_schemas.mkdir(parents=True)
            (extension_schemas / 'tiling.gschema.xml').write_text('''\
                <schemalist>
                  <schema id="org.gnome.shell.extensions.tiling-assistant"
                          path="/org/gnome/shell/extensions/tiling-assistant/">
                    <key name="enable-layout-picker" type="b"><default>false</default></key>
                    <key name="enable-tiling-popup" type="b"><default>true</default></key>
                  </schema>
                </schemalist>
            ''')
            for path in (schemas, extension_schemas):
                subprocess.run(['glib-compile-schemas', str(path)], check=True)
            environment = dict(os.environ, GSETTINGS_BACKEND='memory',
                               GSETTINGS_SCHEMA_DIR=str(schemas),
                               XDG_DATA_HOME=str(root / 'share'),
                               XDG_DATA_DIRS=str(root / 'system-share'),
                               GDK_BACKEND='x11', LANGUAGE='C', PYTHONPATH=str(SRC))
            result = subprocess.run(
                ['dbus-run-session', '--', 'xvfb-run', '-a', sys.executable, '-c',
                 textwrap.dedent('''\
                    import runpy
                    from gi.repository import Gio, GLib
                    app = runpy.run_path('src/anduinos-appearance', run_name='test')
                    page = app['DesktopWindowsPage'](object())
                    row = page.layout_picker_row
                    popup_row = page.tiling_popup_row
                    settings = page._tiling_settings
                    key = 'enable-layout-picker'

                    def drain():
                        while GLib.MainContext.default().pending():
                            GLib.MainContext.default().iteration(False)

                    assert row.get_sensitive()
                    assert popup_row.get_sensitive() and popup_row.get_active()
                    popup_row.set_active(False)
                    drain()
                    assert not page._tiling_popup_settings.get_boolean('enable-tiling-popup')
                    assert not row.get_active(), 'show the effective system default'
                    assert settings.get_user_value(key) is None, \
                        'opening Appearance must not save a user override'
                    row.set_active(True)
                    drain()
                    assert settings.get_boolean(key), 'the switch must enable the real feature'
                    reopened = app['DesktopWindowsPage'](object())
                    assert reopened.layout_picker_row.get_active(), \
                        'an explicit user choice must survive reopening'
                    settings.set_boolean(key, False)
                    drain()
                    assert not row.get_active() and not reopened.layout_picker_row.get_active(), \
                        'changes from extension preferences must refresh both windows'
                    settings.reset(key)
                    drain()
                    assert not row.get_active()
                    assert settings.get_user_value(key) is None
                ''')], cwd=ROOT, env=environment, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("Failed to set text", result.stderr)

    def test_velvet_shell_five_tabs_accent_ding_and_windows_controls(self):
        with tempfile.TemporaryDirectory(prefix="appearance-velvet-test-") as directory:
            root = Path(directory)
            schema_dir = root / "schemas"
            schema_dir.mkdir()
            (schema_dir / "test.gschema.xml").write_text('''
                <schemalist>
                  <enum id="org.gnome.desktop.interface.AccentColor">
                    <value nick="blue" value="0"/>
                    <value nick="teal" value="1"/>
                    <value nick="green" value="2"/>
                    <value nick="yellow" value="3"/>
                    <value nick="orange" value="4"/>
                    <value nick="red" value="5"/>
                    <value nick="pink" value="6"/>
                    <value nick="purple" value="7"/>
                    <value nick="slate" value="8"/>
                  </enum>
                  <schema id="org.gnome.shell" path="/org/gnome/shell/">
                    <key name="enabled-extensions" type="as"><default>['ding@rastersoft.com']</default></key>
                    <key name="disabled-extensions" type="as"><default>[]</default></key>
                  </schema>
                  <schema id="org.gnome.desktop.interface" path="/org/gnome/desktop/interface/">
                    <key name="color-scheme" type="s"><default>'prefer-dark'</default></key>
                    <key name="accent-color" enum="org.gnome.desktop.interface.AccentColor"><default>'blue'</default></key>
                    <key name="gtk-theme" type="s"><default>'Fluent-round-Dark'</default></key>
                    <key name="icon-theme" type="s"><default>'Fluent-dark'</default></key>
                  </schema>
                  <schema id="org.gnome.desktop.wm.preferences" path="/org/gnome/desktop/wm/preferences/">
                    <key name="button-layout" type="s"><default>':minimize,maximize,close'</default></key>
                  </schema>
                  <schema id="org.gnome.mutter" path="/org/gnome/mutter/">
                    <key name="center-new-windows" type="b"><default>true</default></key>
                  </schema>
                </schemalist>
            ''', encoding="utf-8")
            ding_schemas = root / 'share/gnome-shell/extensions/ding@rastersoft.com/schemas'
            ding_schemas.mkdir(parents=True)
            (ding_schemas / 'ding.gschema.xml').write_text('''
                <schemalist>
                  <enum id="org.gnome.shell.extension.ding.ZoomLevel">
                    <value value="3" nick="tiny"/>
                    <value value="0" nick="small"/>
                    <value value="1" nick="standard"/>
                    <value value="2" nick="large"/>
                  </enum>
                  <schema id="org.gnome.shell.extensions.ding" path="/org/gnome/shell/extensions/ding/">
                    <key name="icon-size" enum="org.gnome.shell.extension.ding.ZoomLevel"><default>'standard'</default></key>
                    <key name="show-home" type="b"><default>true</default></key>
                    <key name="show-trash" type="b"><default>true</default></key>
                    <key name="show-volumes" type="b"><default>true</default></key>
                  </schema>
                </schemalist>
            ''', encoding="utf-8")
            for p in (schema_dir, ding_schemas):
                subprocess.run(["glib-compile-schemas", str(p)], check=True)
            environment = dict(os.environ, GSETTINGS_BACKEND="memory", LANGUAGE="C",
                               GSETTINGS_SCHEMA_DIR=str(schema_dir),
                               XDG_DATA_HOME=str(root / 'share'),
                               XDG_DATA_DIRS=str(root / 'system-share'),
                               PYTHONPATH=str(SRC),
                               GDK_BACKEND="x11", GSK_RENDERER="cairo")
            result = subprocess.run(
                ["dbus-run-session", "--", "xvfb-run", "-a", sys.executable,
                 "-c", textwrap.dedent('''
                    import runpy
                    from gi.repository import Gio, GLib

                    loaded = runpy.run_path('src/anduinos-appearance', run_name='test')
                    win = loaded['AppearanceWindow'](None)
                    win.present()
                    def drain():
                        loop = GLib.MainLoop()
                        GLib.timeout_add(90, lambda: (loop.quit(), False)[1])
                        loop.run()
                    drain()

                    assert win.has_css_class('appearance-window')
                    assert win.split_view.get_show_sidebar()
                    assert win.sidebar.get_width() >= 200
                    assert list(win._pages_by_key.keys()) == ['theme', 'layout', 'taskbar', 'desktop', 'advanced']
                    assert win.stack.get_visible_child_name() == 'theme'

                    # 9-color Accent Color live sync (painted natively via DrawingArea) + preserving Fluent accent.
                    settings = Gio.Settings.new('org.gnome.desktop.interface')
                    assert len(win.theme_page.accent_buttons) == 9
                    Gtk = loaded['Gtk']
                    assert isinstance(win.theme_page.accent_buttons['blue'].get_child(), Gtk.DrawingArea)
                    assert isinstance(win.sidebar._nav_list, Gtk.ListBox)
                    assert win.sidebar._nav_list.has_css_class('navigation-sidebar')
                    assert win.has_css_class('appearance-accent-blue')
                    assert win.theme_page.accent_buttons['blue'].get_active()
                    win.theme_page.accent_buttons['green'].set_active(True)
                    drain()
                    assert settings.get_string('accent-color') == 'green'
                    assert win.has_css_class('appearance-accent-green')
                    assert not win.has_css_class('appearance-accent-blue')

                    win.theme_page.btn_light.set_active(True)
                    drain()
                    assert settings.get_string('color-scheme') == 'prefer-light'
                    assert settings.get_string('gtk-theme') == 'Fluent-round-green-Light'
                    assert settings.get_string('icon-theme') == 'Fluent-green-light'

                    # Switching to default icons and back to AnduinOS preserves green + light!
                    win.theme_page.icon_buttons['Adwaita'].emit('clicked')
                    drain()
                    assert settings.get_string('icon-theme') == 'Adwaita'
                    win.theme_page.icon_buttons['Fluent-dark'].emit('clicked')
                    drain()
                    assert settings.get_string('icon-theme') == 'Fluent-green-light'

                    # Taskbar page: no raw UUIDs, flattened group_row without ExpanderRow,
                    # accurate default for activities_row (False when un-overridden),
                    # sync_state refreshes activities_row, and grouping routes via reconcile.
                    win.sidebar._nav_list.select_row(win.sidebar._rows['taskbar'])
                    drain()
                    assert win.stack.get_visible_child_name() == 'taskbar'
                    assert not hasattr(win.taskbar_page, 'group_expander')
                    assert not win.taskbar_page.activities_row.get_active(), \
                        'un-overridden show-activities-button must default to False, not True'
                    for uuid, row in win.taskbar_page._widget_rows.items():
                        assert '@' not in (row.get_subtitle() or ''), f'UUID leaked: {row.get_subtitle()}'

                    from unittest import mock
                    tp = win.taskbar_page
                    win.current_style = 'classic'
                    tp.sync_state()
                    drain()
                    assert tp.group_row.get_visible()
                    reconcile_calls = []
                    def fake_reconcile(state, **kwargs):
                        reconcile_calls.append((state, kwargs))
                        return True
                    with mock.patch.object(loaded['_reconcile'], 'reconcile_taskbar_state', side_effect=fake_reconcile):
                        tp.group_row.set_active(False)
                        drain()
                        assert tp.vista_row.get_visible()
                        tp.vista_row.set_active(True)
                        drain()
                    assert len(reconcile_calls) == 2
                    assert reconcile_calls[0][0].group_apps is False
                    assert reconcile_calls[0][1].get('include_grouping') is True
                    assert reconcile_calls[1][0].use_launchers is True
                    assert reconcile_calls[1][1].get('include_grouping') is True

                    # Failed grouping write rolls back cleanly instead of raising.
                    with mock.patch.object(loaded['_reconcile'], 'reconcile_taskbar_state', return_value=False):
                        tp.group_row.set_active(True)
                        drain()
                    win.current_style = 'eleven'
                    tp.sync_state()

                    # Desktop & Windows page: DING sub-controls + WM button layout + center-new-windows.
                    win.sidebar._nav_list.select_row(win.sidebar._rows['desktop'])
                    drain()
                    assert win.stack.get_visible_child_name() == 'desktop'
                    dp = win.desktop_page
                    assert dp.desktop_icons_row.get_active()
                    assert dp.show_home_row.get_sensitive() and dp.show_home_row.get_active()
                    dp.show_trash_row.set_active(False)
                    dp.ding_size_buttons['small'].set_active(True)
                    drain()
                    assert not dp._ding_settings.get_boolean('show-trash')
                    assert dp._ding_settings.get_string('icon-size') == 'small'

                    wm = Gio.Settings.new('org.gnome.desktop.wm.preferences')
                    mutter = Gio.Settings.new('org.gnome.mutter')
                    assert dp.window_button_buttons['right'].get_active()
                    dp.window_button_buttons['left'].set_active(True)
                    dp.center_windows_row.set_active(False)
                    drain()
                    assert wm.get_string('button-layout') == 'close,minimize,maximize:'
                    assert not mutter.get_boolean('center-new-windows')

                    # Simulating reset/import via reload_from_system syncs every page live.
                    wm.reset('button-layout')
                    settings.reset('accent-color')
                    win.reload_from_system()
                    drain()
                    assert dp.window_button_buttons['right'].get_active()
                    assert win.theme_page.accent_buttons['blue'].get_active()
                    win.destroy()
                ''')], cwd=ROOT, env=environment, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("Failed to set text", result.stderr)


if __name__ == "__main__":
    unittest.main()
