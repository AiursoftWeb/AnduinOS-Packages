"""Run with xvfb-run and CONTROL_PANEL_UI_TESTS=1; subprocesses are mocked."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))


def build_inspection(
    *,
    mode='automatic',
    seconds=None,
    bfd='unavailable',
    dual_boot=True,
    grub_cfg_status='synced',
    external_sections=(),
    safety_min=None,
    safety_menu=False,
    reboot_to_firmware='available',
    reboot_to_boot_menu='available',
    boot_state='normal',
    policy_engine_installed=True,
):
    entries = [
        {
            'section': '10_linux',
            'title': 'AnduinOS',
            'entry_id': 'gnulinux-simple-abc',
            'classes': ['anduinos', 'gnu-linux', 'os'],
            'is_foreign_os': False,
            'is_selectable_default': True,
            'index': 0,
            'conditional': False,
        }
    ]
    if dual_boot:
        entries.append(
            {
                'section': '30_os-prober',
                'title': 'Windows Boot Manager (on /dev/nvme0n1p1)',
                'entry_id': 'osprober-efi-1234',
                'classes': ['windows', 'os'],
                'is_foreign_os': True,
                'is_selectable_default': True,
                'index': 1,
                'conditional': False,
            }
        )
    return {
        'requested': {
            'mode': mode,
            'seconds': seconds,
            'explicit_style': 'menu' if mode == 'explicit' else None,
            'recordfail_timeout': 30,
            'legacy_style': None,
        },
        'capabilities': {
            'persistent_environment': bfd,
            'boot_failure_detection': bfd,
            'one_shot_boot': bfd,
            'reboot_to_firmware': reboot_to_firmware,
            'reboot_to_boot_menu': reboot_to_boot_menu,
        },
        'safety_constraints': {
            'min_timeout': safety_min,
            'require_menu': safety_menu,
            'sources': ['11_anduinos_intel_xe.cfg'] if safety_min else [],
        },
        'entries': entries if grub_cfg_status != 'unreadable' else [],
        'operating_systems_known': grub_cfg_status != 'unreadable',
        'grub_cfg_status': grub_cfg_status,
        'external_timeout_sections': list(external_sections),
        'config_externally_unsupported': False,
        'boot_state': boot_state,
        'policy_engine_installed': policy_engine_installed,
    }


class BootUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get('CONTROL_PANEL_UI_TESTS') != '1':
            raise RuntimeError('Run through the gui test profile with an isolated display.')
        from anduinos_control_panel import app
        cls.module = app
        app.Adw.init()
        cls.application = app.Adw.Application(application_id='com.anduinos.ControlPanel.BootTest')
        cls.application.register(None)

    def setUp(self):
        app = self.module
        self.initial_inspection = build_inspection(grub_cfg_status='unreadable')
        self.initial_display_state = {
            'configured_mode': 'automatic',
            'effective_mode': 'automatic',
            'effective_unlock_mode': 'graphical',
            'esp_mode': None,
            'encrypted_unlock': False,
            'legacy_stub': False,
            'out_of_band': None,
        }
        self.patches = [
            patch.object(app.ControlPanelWindow, '_rebuild_categories'),
            patch.object(app, '_', side_effect=lambda value: value),
            patch.object(app, 'inspect_boot_policy', side_effect=lambda: self.initial_inspection),
            patch.object(app, 'read_boot_display_state', side_effect=lambda: self.initial_display_state),
            patch.object(app, 'read_grub_display_mode', return_value='automatic'),
        ]
        for item in self.patches:
            item.start()
        self.window = app.ControlPanelWindow(self.application)

    @staticmethod
    def walk(widget):
        yield widget
        child = widget.get_first_child()
        while child:
            yield from BootUiTests.walk(child)
            child = child.get_next_sibling()

    def tearDown(self):
        for toplevel in list(self.module.Gtk.Window.list_toplevels()):
            if isinstance(toplevel, self.module.Adw.MessageDialog):
                toplevel.destroy()
        if self.window._boot_settings_window is not None:
            self.window._boot_settings_window.destroy()
        self.window.destroy()
        for item in reversed(self.patches):
            item.stop()

    def settle(self):
        deadline = time.monotonic() + 3
        while not self.buttons['Close'].get_sensitive():
            while self.module.GLib.MainContext.default().iteration(False):
                pass
            if time.monotonic() > deadline:
                self.fail('UI worker did not finish')
            time.sleep(.005)

    def info_value(self, title):
        row = self.action_rows[title]
        labels = [
            w.get_label()
            for w in self.walk(row)
            if isinstance(w, self.module.Gtk.Label)
            and w.get_label()
            and w.get_label() not in {row.get_title(), row.get_subtitle() or ''}
        ]
        self.assertEqual(len(labels), 1, f'Expected 1 suffix label on {title}, got {labels}')
        return labels[0]

    def load(self, current='gnulinux-simple-abc', return_code=0, inspection=None, boot_display=None):
        resolved_inspection = (
            inspection if inspection is not None else build_inspection()
        )
        entries = [
            {'id': 'gnulinux-simple-abc', 'title': 'AnduinOS'},
            *(
                [{'id': 'osprober-efi-1234', 'title': 'Windows Boot Manager (on /dev/nvme0n1p1)'}]
                if any(item.get('is_foreign_os') for item in resolved_inspection.get('entries', ()))
                else []
            ),
        ]
        data = {
            'entries': entries,
            'current': current,
            'inspection': resolved_inspection,
        }
        if boot_display is not None:
            data['boot_display'] = boot_display
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], return_code, json.dumps(data), '')) as run:
            if self.window._boot_settings_window is None:
                self.window._show_boot_settings()
                self.dialog = self.window._boot_settings_window
                widgets = list(self.walk(self.dialog))
                self.rows = {w.get_title(): w for w in widgets if isinstance(w, self.module.Adw.ComboRow)}
                self.action_rows = {
                    w.get_title(): w
                    for w in widgets
                    if isinstance(w, self.module.Adw.ActionRow)
                    and not isinstance(w, self.module.Adw.ComboRow)
                }
                self.buttons = {w.get_label(): w for w in widgets if isinstance(w, self.module.Gtk.Button)}
                self.warning_labels = [
                    w for w in widgets
                    if isinstance(w, self.module.Gtk.Label) and w.has_css_class('warning')
                ]
            else:
                self.buttons['Retry'].emit('clicked')
            self.assertFalse(self.buttons['Retry'].get_visible())
            self.assertFalse(self.buttons['Apply'].get_sensitive())
            self.settle()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'list-systems'])

    def select_timeout_label(self, label):
        row = self.rows['Boot menu wait time']
        model = row.get_model()
        choices = [model.get_string(i) for i in range(model.get_n_items())]
        row.set_selected(choices.index(label))

    def test_opening_window_automatically_loads_once_and_displays_automatic_summary(self):
        self.load()
        self.assertFalse(self.buttons['Retry'].get_visible())
        self.assertTrue(self.rows['Default operating system'].get_sensitive())
        timeout = self.rows['Boot menu wait time']
        self.assertEqual(timeout.get_selected_item().get_string(), 'Automatic')
        self.assertEqual(self.info_value('Operating systems'), 'Multiple detected')
        self.assertEqual(self.info_value('Boot failure detection'), 'Unavailable')
        self.assertEqual(self.info_value('Effective boot menu timeout'), '10 seconds')
        self.assertEqual(self.info_value('Menu visibility'), 'Visible')

        display = self.rows['Display mode']
        self.assertTrue(display.get_use_subtitle())
        self.assertEqual([display.get_model().get_string(i) for i in range(4)],
                         ['High resolution (if available)', 'Automatic', 'Large text mode', 'Text console (compatibility)'])
        self.assertEqual(display.get_selected(), 1)
        display_group = next(
            widget for widget in self.walk(self.dialog)
            if isinstance(widget, self.module.Adw.PreferencesGroup)
            and widget.get_title() == 'Boot display'
        )
        self.assertIn('text small on 4K displays', display_group.get_description())
        self.assertIn('native resolution is not guaranteed', display_group.get_description())
        with patch.object(self.module.subprocess, 'run') as run:
            self.window._show_boot_settings()
            run.assert_not_called()
        self.assertIs(self.dialog, self.window._boot_settings_window)

    def test_single_system_automatic_distinguishes_boot_failure_detection_capability(self):
        self.load(inspection=build_inspection(dual_boot=False, bfd='available'))
        self.assertEqual(self.info_value('Operating systems'), 'Single system')
        self.assertEqual(self.info_value('Boot failure detection'), 'Available')
        self.assertEqual(self.info_value('Effective boot menu timeout'), '3 seconds')
        self.assertEqual(self.info_value('Menu visibility'), 'Hidden')

    def test_explicit_zero_seconds_and_indefinite_are_allowed_on_dual_boot(self):
        self.load()
        self.select_timeout_label('0 seconds')
        self.assertEqual(self.info_value('Effective boot menu timeout'), '0 seconds')
        self.assertEqual(self.info_value('Menu visibility'), 'Hidden')
        self.assertTrue(self.warning_labels[0].get_visible())
        self.assertIn('other operating systems cannot be chosen', self.warning_labels[0].get_label())
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(
            run.call_args.args[0],
            ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', '0', 'automatic'],
        )

        self.select_timeout_label('Wait indefinitely')
        self.assertEqual(self.info_value('Effective boot menu timeout'), 'Wait indefinitely')
        self.assertEqual(self.info_value('Menu visibility'), 'Visible')
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(
            run.call_args.args[0],
            ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', 'indefinite', 'automatic'],
        )

    def test_legacy_pending_preserves_behavior_until_user_confirms(self):
        self.initial_inspection = build_inspection(mode='legacy-pending', grub_cfg_status='unreadable')
        self.load(inspection=build_inspection(mode='legacy-pending', dual_boot=True))
        timeout = self.rows['Boot menu wait time']
        self.assertEqual(timeout.get_selected_item().get_string(), 'Legacy setting (pending confirmation)')
        self.assertEqual(self.info_value('Effective boot menu timeout'), '10 seconds')
        self.assertTrue(self.warning_labels[0].get_visible())

        # Display-only save preserves legacy-pending ("unchanged").
        self.rows['Display mode'].set_selected(0)
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(
            run.call_args.args[0],
            ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', 'unchanged', 'high-resolution'],
        )
        self.assertEqual(timeout.get_selected_item().get_string(), 'Legacy setting (pending confirmation)')

        # Explicitly confirming Automatic removes the legacy placeholder.
        self.select_timeout_label('Automatic')
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(
            run.call_args.args[0],
            ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', 'automatic', 'high-resolution'],
        )
        choices = [timeout.get_model().get_string(i) for i in range(timeout.get_model().get_n_items())]
        self.assertNotIn('Legacy setting (pending confirmation)', choices)
        self.assertEqual(timeout.get_selected_item().get_string(), 'Automatic')

    def test_driver_safety_constraint_and_externally_managed_reporting(self):
        self.load(inspection=build_inspection(dual_boot=False, bfd='available', safety_min=5, safety_menu=True))
        self.assertEqual(self.info_value('Effective boot menu timeout'), '5 seconds')
        self.assertEqual(self.info_value('Menu visibility'), 'Visible')
        self.assertIn('at least 5 seconds', self.warning_labels[0].get_label())

        self.select_timeout_label('Wait indefinitely')
        self.assertEqual(self.info_value('Effective boot menu timeout'), 'Wait indefinitely')

        self.load(inspection=build_inspection(external_sections=('99_custom_timeout',)))
        self.assertEqual(self.info_value('Effective boot menu timeout'), 'Externally managed')
        self.assertEqual(self.info_value('Menu visibility'), 'Externally managed')

    def test_upstream_grub_stays_externally_managed_and_guides_to_secure_boot(self):
        self.load(
            inspection=build_inspection(
                grub_cfg_status='externally_managed',
                policy_engine_installed=False,
            )
        )
        self.assertEqual(self.info_value('Effective boot menu timeout'), 'Externally managed')
        self.assertEqual(self.info_value('Menu visibility'), 'Externally managed')
        self.assertTrue(self.warning_labels[0].get_visible())
        self.assertIn('Secure Boot Status', self.warning_labels[0].get_label())

        self.select_timeout_label('5 seconds')
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(
            run.call_args.args[0],
            ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', '5', 'automatic'],
        )
        self.assertEqual(self.info_value('Effective boot menu timeout'), 'Externally managed')
        self.assertEqual(self.info_value('Menu visibility'), 'Externally managed')
        self.assertIn('Secure Boot Status', self.warning_labels[0].get_label())

    def test_next_startup_escape_actions_reflect_capabilities_and_confirm_before_reboot(self):
        self.load(inspection=build_inspection(reboot_to_boot_menu='unavailable', reboot_to_firmware='available'))
        self.assertFalse(self.action_rows['Restart to Boot Loader Menu'].get_visible())
        firmware_row = self.action_rows['Restart to UEFI Firmware Settings']
        self.assertTrue(firmware_row.get_visible())
        self.assertIn('Does not open the GRUB recovery menu', firmware_row.get_subtitle())

        with patch.object(self.module, 'request_special_reboot', return_value=subprocess.CompletedProcess([], 0, '', '')) as reboot:
            firmware_row.emit('activated')
            confirm = next(
                w for w in self.module.Gtk.Window.list_toplevels()
                if isinstance(w, self.module.Adw.MessageDialog)
            )
            confirm.response('cancel')
            reboot.assert_not_called()

            firmware_row.emit('activated')
            confirm = next(
                w for w in self.module.Gtk.Window.list_toplevels()
                if isinstance(w, self.module.Adw.MessageDialog) and w is not confirm
            )
            confirm.response('restart')
            reboot.assert_called_once_with('firmware-setup')

    def test_high_resolution_selection_reaches_the_privileged_helper(self):
        self.load()
        self.rows['Display mode'].set_selected(0)
        self.assertTrue(self.buttons['Apply'].get_sensitive())
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(run.call_args.args[0], ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', 'automatic', 'high-resolution'])
        self.assertFalse(self.buttons['Apply'].get_sensitive())

    def test_load_select_save_and_later_timeout_edit(self):
        self.load()
        system = self.rows['Default operating system']
        self.assertEqual(system.get_selected(), 0)
        self.assertFalse(self.buttons['Apply'].get_sensitive())
        system.set_selected(1)
        self.assertTrue(self.buttons['Apply'].get_sensitive())
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
            self.assertEqual(run.call_args.args[0][-1], 'osprober-efi-1234')
            self.assertFalse(self.buttons['Apply'].get_sensitive())
            self.select_timeout_label('5 seconds')
            self.buttons['Apply'].emit('clicked')
            self.settle()
            self.assertEqual(
                run.call_args.args[0],
                ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', '5', 'automatic'],
            )

    def test_custom_default_is_preserved_until_explicit_selection(self):
        self.load(current=None)
        system = self.rows['Default operating system']
        self.assertEqual(system.get_selected_item().get_string(), 'Custom setting (unchanged)')
        system.set_selected(2)
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')):
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(system.get_model().get_n_items(), 2)
        self.assertEqual(system.get_selected(), 1)
        self.assertFalse(self.buttons['Apply'].get_sensitive())

    def test_cancelled_load_can_retry_shows_unknown_and_does_not_disable_other_settings(self):
        self.load(return_code=126)
        self.assertTrue(self.buttons['Retry'].get_sensitive())
        self.assertTrue(self.buttons['Retry'].get_visible())
        self.assertFalse(self.rows['Default operating system'].get_sensitive())
        self.assertEqual(self.info_value('Operating systems'), 'Unknown')
        self.assertEqual(self.info_value('Effective boot menu timeout'), 'Unknown')
        self.assertEqual(self.info_value('Menu visibility'), 'Unknown')
        self.select_timeout_label('5 seconds')
        self.assertTrue(self.buttons['Apply'].get_sensitive())
        self.load()

    def test_failed_save_keeps_selection_available_for_retry(self):
        self.load()
        system = self.rows['Default operating system']
        system.set_selected(1)
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', 'failed')):
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(system.get_selected(), 1)
        self.assertTrue(system.get_sensitive())
        self.assertTrue(self.buttons['Apply'].get_sensitive())

    def test_watchdog_text_drift_shows_notice_enables_apply_and_clears_on_save(self):
        self.load(
            boot_display={
                'configured_mode': 'large-text',
                'effective_mode': 'text-console',
                'effective_unlock_mode': 'text',
                'esp_mode': 'text',
                'encrypted_unlock': True,
                'legacy_stub': False,
                'out_of_band': 'watchdog_text',
            },
        )
        display = self.rows['Display mode']
        self.assertEqual(display.get_selected_item().get_string(), 'Text console (compatibility)')
        self.assertTrue(self.warning_labels[1].get_visible())
        self.assertIn('boot-time fallback', self.warning_labels[1].get_label())
        self.assertTrue(self.buttons['Apply'].get_sensitive())
        # Even switching back to the previously saved mode keeps Apply enabled so
        # the user can restore graphical unlock instead of staying stuck in text mode.
        display.set_selected(2)  # Large text mode
        self.assertTrue(self.buttons['Apply'].get_sensitive())
        display.set_selected(3)  # Text console (compatibility)
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(
            run.call_args.args[0],
            ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', 'automatic', 'text-console'],
        )
        self.assertFalse(self.warning_labels[1].get_visible())
        self.assertFalse(self.buttons['Apply'].get_sensitive())

    def test_boot_switch_graphical_drift_shows_notice_and_clears_on_apply(self):
        self.load(
            boot_display={
                'configured_mode': 'text-console',
                'effective_mode': 'automatic',
                'effective_unlock_mode': 'graphical',
                'esp_mode': 'graphical',
                'encrypted_unlock': True,
                'legacy_stub': False,
                'out_of_band': 'boot_switch_graphical',
            },
        )
        display = self.rows['Display mode']
        self.assertEqual(display.get_selected_item().get_string(), 'Automatic')
        self.assertTrue(self.warning_labels[1].get_visible())
        self.assertIn('restored from the boot menu', self.warning_labels[1].get_label())
        self.assertTrue(self.buttons['Apply'].get_sensitive())
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.buttons['Apply'].emit('clicked')
            self.settle()
        self.assertEqual(
            run.call_args.args[0],
            ['/usr/bin/pkexec', self.module.BOOT_SETTINGS_HELPER, 'set-settings', 'automatic', 'automatic'],
        )
        self.assertFalse(self.warning_labels[1].get_visible())
        self.assertFalse(self.buttons['Apply'].get_sensitive())


if __name__ == '__main__':
    unittest.main()


class RecommendedInstallTests(unittest.TestCase):
    def test_missing_network_editor_and_scanning_app_have_guarded_streaming_installs(self):
        from anduinos_control_panel import app
        from anduinos_control_panel.topics import get_topic
        app.Adw.init()
        application = app.Adw.Application(application_id='com.anduinos.ControlPanel.InstallTest')
        application.register(None)
        start = subprocess.Popen
        for topic_id, package in (("network.advanced", "network-manager-gnome"),
                                  ("hardware.scanners", "simple-scan")):
            for code in (0, 100, 126):
                with self.subTest(topic=topic_id, code=code):
                    commands = []
                    def child(command, **kwargs):
                        commands.append(command)
                        return start([sys.executable, '-u', '-c',
                            "import sys,time; print('Downloading support'); time.sleep(.15); "
                            f"print('Finished', file=sys.stderr); sys.exit({code})"], **kwargs)
                    with patch.object(app.ControlPanelWindow, '_rebuild_categories'), \
                         patch.object(app, '_', side_effect=lambda value: value), \
                         patch.object(app, 'command_available', return_value=False), \
                         patch.object(app.subprocess, 'Popen', side_effect=child):
                        parent = app.ControlPanelWindow(application)
                        operation = None
                        try:
                            with patch.object(parent, '_launch') as launch:
                                topic = get_topic(topic_id)
                                parent._offer_recommended_install(topic)
                                confirmation = next(w for w in app.Gtk.Window.list_toplevels()
                                    if isinstance(w, app.Adw.MessageDialog) and w.get_transient_for() == parent)
                                confirmation.response('install')
                                operation = next(w for w in app.Gtk.Window.list_toplevels()
                                    if isinstance(w, app.Adw.Window) and not isinstance(w, app.Adw.MessageDialog)
                                    and w.get_transient_for() == parent)
                                widgets = list(BootUiTests.walk(operation))
                                close = next(w for w in widgets if isinstance(w, app.Gtk.Button) and w.get_label() == 'Close')
                                self.assertFalse(close.get_sensitive())
                                self.assertTrue(operation.emit('close-request'))
                                self.assertTrue(parent.emit('close-request'))
                                with patch.object(app, 'command_available', return_value=True):
                                    deadline = time.monotonic() + 5
                                    while not close.get_sensitive() and time.monotonic() < deadline:
                                        app.GLib.MainContext.default().iteration(False)
                                        time.sleep(.005)
                                self.assertTrue(close.get_sensitive())
                                self.assertTrue(operation.get_deletable())
                                self.assertFalse(parent.emit('close-request'))
                                self.assertEqual(commands, [['/usr/bin/pkexec', '/usr/bin/apt-get', 'install', '--yes', package]])
                                output = next(w for w in widgets if isinstance(w, app.Gtk.Expander)).get_child().get_child().get_buffer()
                                log = output.get_text(*output.get_bounds(), False)
                                self.assertIn('Downloading support', log)
                                self.assertIn('Finished', log)
                                if code == 126:
                                    self.assertIn('Authentication was cancelled.', log)
                                if code == 0:
                                    launch.assert_called_once_with(list(topic.command))
                                else:
                                    launch.assert_not_called()
                                    self.assertTrue(next(w for w in widgets if isinstance(w, app.Gtk.Expander)).get_expanded())
                        finally:
                            if operation is not None:
                                operation.destroy()
                            parent.destroy()
