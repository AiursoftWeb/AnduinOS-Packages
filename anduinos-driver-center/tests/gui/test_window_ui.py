"""Build the complete scan result twice, without inspecting or changing the host."""

from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from anduinos_driver_center import app
from anduinos_driver_center.recovery import RecoveryState
from anduinos_driver_center.core import (
    AudioState, DriverOption, HardwareDevice, GraphicsScan, PackageState, PrintingState, XboxState, XboxStatus,
)
from anduinos_secureboot.model import DkmsState, GrubState, SecureBootState, SecureBootStatus
from anduinos_secureboot.identity import IdentityStatus


class WindowScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()
        try:
            import gi
            gi.require_version("Fwupd", "2.0")
            from gi.repository import Fwupd  # noqa: F401
        except (ValueError, ImportError, RuntimeError):
            cls._fwupd_patcher = patch("anduinos_driver_center.firmware._fwupd_bindings")
            mock = cls._fwupd_patcher.start()
            mock.return_value.Client.new.return_value = Mock()
        cls.application = Adw.Application(
            application_id="com.anduinos.DriverCenter.WindowTest",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        cls.application.register(None)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "_fwupd_patcher"):
            cls._fwupd_patcher.stop()

    @staticmethod
    def _ready_secure_boot() -> SecureBootState:
        return SecureBootState(
            False, True, True, True, "serial", boot_loader="shim", setup_mode=False,
            signing_identity=IdentityStatus(
                purpose="unified", enrollment="enrolled",
                key_present=True, key_valid=True, defaults_ready=True,
            ),
            grub=GrubState(
                installed=True, signature="valid", enrollment="enrolled",
                deployment="ready", active_chain="trusted",
            ),
        )

    def test_recovery_page_distinguishes_missing_update_and_unknown_states(self):
        from dataclasses import replace
        ready_sb = self._ready_secure_boot()
        missing = RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None),
                                None, False, False)
        cases = (
            (missing, ["Ready", "Recovery partition not found", "Not installed", "Recovery menu entry not found"]),
            (replace(missing, partition=None, grub_entry=None,
                     package=PackageState("anduinos-recovery-env", True, "1"),
                     candidate="2", up_to_date=False),
             ["Ready", "Unknown", "Update available · 1 → 2", "Unable to read the GRUB menu"]),
            (replace(missing, package=PackageState("anduinos-recovery-env", True, "1"),
                     up_to_date=None),
             ["Ready", "Recovery partition not found", "Unknown · 1", "Recovery menu entry not found"]),
        )
        for state, expected in cases:
            with self.subTest(expected=expected), patch.object(app, "_", side_effect=lambda text: text):
                content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                window = Mock()
                window._page_shell.return_value = (Gtk.ScrolledWindow(), content)
                app.DriverCenterWindow._recovery_page(window, state, ready_sb)
                rows = []

                def visit(widget):
                    if isinstance(widget, Adw.ActionRow):
                        rows.append(widget)
                    child = widget.get_first_child()
                    while child:
                        visit(child)
                        child = child.get_next_sibling()

                visit(content)
                self.assertEqual([row.get_subtitle() for row in rows], expected)

    def test_encryption_page_shows_mixed_coverage_without_offering_ext4_snapshot_repair(self):
        from anduinos_driver_center.encryption import EncryptionState, VolumeState
        from anduinos_driver_center.encryption_ui import create_encryption_page
        missing = RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None),
                                None, False, False)
        encrypted = EncryptionState(
            VolumeState("/dev/mapper/system", "ext4", True),
            VolumeState("/dev/vda3", "ext4", False),
            (VolumeState("/dev/vda2", "swap", False), VolumeState("/dev/zram0", memory=True)), True,
        )
        ready = replace(missing, partition=True, grub_entry=True,
                        package=PackageState("anduinos-recovery-env", True, "1"))
        cases = (
            (encrypted, missing, ["Encrypted · ext4", "Not encrypted · ext4",
                                 "Unencrypted disk swap is active", "Memory-based swap; not a disk partition",
                                 "Not applicable to ext4. Use Rescue Center from the Live USB."], False),
            (replace(encrypted, root=VolumeState("/dev/mapper/system", "btrfs", True)),
             ready, ["Encrypted · btrfs", "Not encrypted · ext4", "Unencrypted disk swap is active",
                     "Memory-based swap; not a disk partition", "Configured"], True),
            (replace(encrypted, root=VolumeState("/dev/vda1", "ext4", False)),
             missing, ["Not encrypted · ext4", "Not encrypted · ext4",
                       "Unencrypted disk swap is active", "Memory-based swap; not a disk partition",
                       "Not applicable to ext4. Use Rescue Center from the Live USB."], False),
            (EncryptionState(), missing, ["Unknown", "Unknown", "Unknown", "Unknown"], False),
        )
        with patch.object(app.DriverCenterWindow, "refresh"), patch.object(app.FirmwareManager, "start"):
            window = app.DriverCenterWindow(self.application)
            try:
                for state, recovery, expected, navigation in cases:
                    with self.subTest(state=state):
                        with (
                            patch.object(window, "_add_state_row", wraps=window._add_state_row) as add_row,
                            patch("anduinos_driver_center.encryption_ui._should_show_keymap_upgrade", return_value=True),
                        ):
                            page = create_encryption_page(window, state, recovery)
                        self.assertEqual([call.args[2] for call in add_row.call_args_list], expected)
                        self.assertTrue(all(call.args[3] is not False for call in add_row.call_args_list))
                        buttons = []

                        def visit(widget):
                            if isinstance(widget, Gtk.Button):
                                buttons.append(widget)
                            child = widget.get_first_child()
                            while child:
                                visit(child)
                                child = child.get_next_sibling()

                        visit(page)
                        self.assertEqual([button.get_label() for button in buttons],
                                         (["Recovery Environment"] if navigation else [])
                                         + (["Upgrade", "Open", "Open", "Open"] if state.root.encrypted is True else []))
                        labels = []
                        def collect_labels(widget):
                            if isinstance(widget, Gtk.Label):
                                labels.append(widget.get_label())
                            child = widget.get_first_child()
                            while child:
                                collect_labels(child)
                                child = child.get_next_sibling()
                        collect_labels(page)
                        reinstall = [text for text in labels if "Reinstall using the latest" in text]
                        self.assertEqual(bool(reinstall), state.root.encrypted is False)
                        if reinstall:
                            self.assertIn("not supported yet", reinstall[0])
                        if navigation:
                            with patch.object(window, "_select_page") as select:
                                buttons[0].emit("clicked")
                                select.assert_called_once_with("recovery")
            finally:
                window.destroy()

    def test_keymap_migration_dialog_handles_in_place_and_unmappable_fallback(self):
        import json
        from anduinos_driver_center.encryption_ui import HELPER, KeymapMigrationDialog

        with patch.object(app.DriverCenterWindow, "refresh"), patch.object(app.FirmwareManager, "start"):
            window = app.DriverCenterWindow(self.application)
            try:
                responses = iter([
                    Mock(returncode=0, stdout=json.dumps({
                        "managed": True,
                        "pending": False,
                        "needs_keymap_migration": True,
                        "target_layout": "de",
                    })),
                    Mock(returncode=1, stdout=json.dumps({
                        "error": "unmappable-characters",
                        "unmappable_chars": ["<", ">"],
                    }), stderr=""),
                    Mock(returncode=0, stdout=json.dumps({"changed": "password"})),
                ])
                with (
                    patch("anduinos_driver_center.encryption_ui.threading.Thread") as thread,
                    patch("anduinos_driver_center.encryption_ui.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)),
                    patch("anduinos_driver_center.encryption_ui.subprocess.run", side_effect=lambda *a, **kw: next(responses)) as run,
                ):
                    thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                    dialog = KeymapMigrationDialog(window)
                    try:
                        self.assertFalse(dialog.apply.get_sensitive())
                        dialog.current.set_text("Pass<Word>1")
                        self.assertTrue(dialog.apply.get_sensitive())
                        dialog.apply.emit("clicked")
                        self.assertEqual(run.call_args.args[0], ["pkexec", HELPER, "encryption-migrate-keymap"])
                        # Fallback expands new password fields and names exact unmappable chars.
                        self.assertTrue(dialog.needs_new_password)
                        self.assertTrue(dialog.replacement.get_visible())
                        self.assertIn("< >", dialog.message.get_label())
                        dialog.replacement.set_text("Bad<New1")
                        dialog.confirmation.set_text("Bad<New1")
                        self.assertFalse(dialog.apply.get_sensitive())
                        self.assertTrue(dialog.validation_note.get_visible())
                        dialog.replacement.set_text("Yolo-Zebra1!")
                        dialog.confirmation.set_text("Yolo-Zebra1!")
                        self.assertTrue(dialog.apply.get_sensitive())
                        dialog.apply.emit("clicked")
                        self.assertEqual(run.call_args.args[0], ["pkexec", HELPER, "encryption-change"])
                    finally:
                        dialog.clear()
                        dialog.destroy()
            finally:
                window.destroy()

    def test_should_show_keymap_upgrade_tolerates_corrupted_xkb_layout(self):
        from anduinos_driver_center.encryption_ui import _should_show_keymap_upgrade
        with (
            patch("anduinos_driver_center.encryption_ui.read_legacy_unlock_keyboard", return_value=""),
            patch("anduinos_driver_center.encryption_ui._gnome_input_source_layout", return_value=None),
            patch("anduinos_driver_center.encryption_ui.detect_system_xkb_layout", return_value=("nonexistent_layout_xyz", "")),
        ):
            self.assertFalse(_should_show_keymap_upgrade())

    def test_detect_user_xkb_layout_prefers_gnome_input_sources_and_forwards_to_helper(self):
        import json
        from anduinos_driver_center.encryption_ui import (
            CredentialDialog, _gnome_input_source_layout, detect_user_xkb_layout,
        )

        class FakeSettings:
            def __init__(self, sources, mru=()):
                self._values = {
                    "sources": GLib.Variant("a(ss)", list(sources)),
                    "mru-sources": GLib.Variant("a(ss)", list(mru)),
                }

            def get_value(self, key):
                return self._values[key]

        fake_schema_source = Mock(lookup=Mock(return_value=object()))
        with (
            patch("anduinos_driver_center.encryption_ui.Gio.SettingsSchemaSource.get_default", return_value=fake_schema_source),
            patch("anduinos_driver_center.encryption_ui.Gio.Settings.new", return_value=FakeSettings([("ibus", "rime"), ("xkb", "de"), ("xkb", "fr")], [("xkb", "fr")])),
            patch("anduinos_driver_center.encryption_ui.detect_system_xkb_layout", return_value=("de", "")),
        ):
            self.assertEqual(_gnome_input_source_layout(), ("fr", ""))
            self.assertEqual(detect_user_xkb_layout(), ("fr", ""))

        # GNOME '+' variants parse cleanly into (layout, variant) and ibus-only sources ignore stale MRU.
        for gnome_id, expected in (
            ("de+nodeadkeys", ("de", "nodeadkeys")),
            ("fr+oss", ("fr", "oss")),
            ("us+intl", ("us", "intl")),
        ):
            with (
                self.subTest(gnome_id=gnome_id),
                patch("anduinos_driver_center.encryption_ui.Gio.SettingsSchemaSource.get_default", return_value=fake_schema_source),
                patch("anduinos_driver_center.encryption_ui.Gio.Settings.new", return_value=FakeSettings([("xkb", gnome_id)])),
            ):
                self.assertEqual(_gnome_input_source_layout(), expected)

        with (
            patch("anduinos_driver_center.encryption_ui.Gio.SettingsSchemaSource.get_default", return_value=fake_schema_source),
            patch("anduinos_driver_center.encryption_ui.Gio.Settings.new", return_value=FakeSettings([("ibus", "rime")], [("xkb", "fr")])),
            patch("anduinos_driver_center.encryption_ui.detect_system_xkb_layout", return_value=("us", "")),
        ):
            self.assertIsNone(_gnome_input_source_layout())
            self.assertEqual(detect_user_xkb_layout(), ("us", ""))

        # Verify CredentialDialog forwards canonical layout(variant) and passes closed stdin "" when payload is None.
        with patch.object(app.DriverCenterWindow, "refresh"), patch.object(app.FirmwareManager, "start"):
            window = app.DriverCenterWindow(self.application)
            try:
                with (
                    patch("anduinos_driver_center.encryption_ui.detect_user_xkb_layout", return_value=("de", "nodeadkeys")),
                    patch("anduinos_driver_center.encryption_ui.threading.Thread") as thread,
                    patch("anduinos_driver_center.encryption_ui.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)),
                    patch("anduinos_driver_center.encryption_ui.subprocess.run", return_value=Mock(
                        returncode=0,
                        stdout=json.dumps({"managed": True, "pending": False, "target_layout": "de(nodeadkeys)"}),
                    )) as run,
                ):
                    thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                    dialog = CredentialDialog(window, "password")
                    try:
                        inspect_payload = json.loads(run.call_args.kwargs["input"])
                        self.assertEqual(inspect_payload, {"keyboard_layout": "de(nodeadkeys)"})
                        dialog.current.set_text("old-password")
                        dialog.replacement.set_text("Yolo-Zebra1!")
                        dialog.confirmation.set_text("Yolo-Zebra1!")
                        dialog.apply.emit("clicked")
                        change_payload = json.loads(run.call_args.kwargs["input"])
                        self.assertEqual(change_payload["keyboard_layout"], "de(nodeadkeys)")
                    finally:
                        dialog.clear()
                        dialog.destroy()

                # When desktop layout is invalid/empty, inspect sends input="" (never None) so stdin closes cleanly.
                with (
                    patch("anduinos_driver_center.encryption_ui.detect_user_xkb_layout", return_value=("nonexistent_layout_xyz", "")),
                    patch("anduinos_driver_center.encryption_ui.threading.Thread") as thread,
                    patch("anduinos_driver_center.encryption_ui.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)),
                    patch("anduinos_driver_center.encryption_ui.subprocess.run", return_value=Mock(
                        returncode=0,
                        stdout=json.dumps({"managed": True, "pending": False}),
                    )) as run,
                ):
                    thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                    dialog = CredentialDialog(window, "password")
                    try:
                        self.assertEqual(run.call_args.kwargs["input"], "")
                    finally:
                        dialog.clear()
                        dialog.destroy()
            finally:
                window.destroy()

    def test_non_latin_layouts_show_visible_error_for_non_ascii_input(self):
        import json
        from anduinos_driver_center.encryption_ui import CredentialDialog, KeymapMigrationDialog

        with patch.object(app.DriverCenterWindow, "refresh"), patch.object(app.FirmwareManager, "start"):
            window = app.DriverCenterWindow(self.application)
            try:
                for layout, sample in (("ru", "привет123"), ("ara", "مرحبا123"), ("ru", "Pass€Word1")):
                    with self.subTest(layout=layout, sample=sample), \
                         patch("anduinos_driver_center.encryption_ui.detect_user_xkb_layout", return_value=(layout, "")), \
                         patch("anduinos_driver_center.encryption_ui.threading.Thread") as thread, \
                         patch("anduinos_driver_center.encryption_ui.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)), \
                         patch("anduinos_driver_center.encryption_ui.subprocess.run", return_value=Mock(
                             returncode=0,
                             stdout=json.dumps({"managed": True, "pending": False, "target_layout": layout, "needs_keymap_migration": True}),
                         )):
                        thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                        dialog = CredentialDialog(window, "password")
                        try:
                            dialog.current.set_text("old-password")
                            dialog.replacement.set_text(sample)
                            dialog.confirmation.set_text(sample)
                            self.assertFalse(dialog.apply.get_sensitive())
                            self.assertTrue(dialog.validation_note.get_visible())
                            self.assertIn("ASCII", dialog.validation_note.get_label())
                        finally:
                            dialog.clear()
                            dialog.destroy()

                        mig = KeymapMigrationDialog(window)
                        try:
                            mig.current.set_text(sample)
                            self.assertFalse(mig.apply.get_sensitive())
                            self.assertTrue(mig.validation_note.get_visible())
                            self.assertIn("ASCII", mig.validation_note.get_label())
                        finally:
                            mig.clear()
                            mig.destroy()
            finally:
                window.destroy()

    def test_password_and_recovery_forms_validate_before_sending_secrets(self):
        from anduinos_driver_center.encryption_ui import CredentialDialog
        import json
        with patch.object(app.DriverCenterWindow, "refresh"), patch.object(app.FirmwareManager, "start"):
            window = app.DriverCenterWindow(self.application)
            try:
                for role in ("password", "recovery"):
                    with self.subTest(role=role), \
                         patch("anduinos_driver_center.encryption_ui.threading.Thread") as thread, \
                         patch("anduinos_driver_center.encryption_ui.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)), \
                         patch("anduinos_driver_center.encryption_ui.subprocess.run", return_value=Mock(returncode=0, stdout=json.dumps({"managed": True, "pending": False}))) as run:
                        thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                        dialog = CredentialDialog(window, role)
                        try:
                            self.assertFalse(dialog.apply.get_sensitive())
                            dialog.current.set_text("old-password")
                            if role == "password":
                                dialog.replacement.set_text("new-password")
                                dialog.confirmation.set_text("different")
                                self.assertFalse(dialog.apply.get_sensitive())
                                dialog.confirmation.set_text("new-password")
                            else:
                                self.assertEqual(len(dialog.replacement.get_text()), 48)
                                self.assertFalse(dialog.apply.get_sensitive())
                                dialog.saved.set_active(True)
                            self.assertTrue(dialog.apply.get_sensitive())
                            run.return_value = Mock(returncode=1, stdout=json.dumps({"error": "wrong-password"}), stderr="private diagnostic")
                            dialog.apply.emit("clicked")
                            command = run.call_args.args[0]
                            self.assertEqual(command, ["pkexec", "/usr/libexec/anduinos-driver-center/encryption-helper", "encryption-change"])
                            self.assertNotIn("old-password", " ".join(command))
                            self.assertEqual(json.loads(run.call_args.kwargs["input"])["current"], "old-password")
                            self.assertIn("incorrect", dialog.message.get_label())
                            self.assertNotIn("private diagnostic", dialog.message.get_label())
                            self.assertFalse(window._operation_running)
                        finally:
                            dialog.clear()
                            dialog.destroy()
            finally:
                window.destroy()

    def test_slow_credential_operation_keeps_progress_visible_and_releases_every_outcome(self):
        import json
        import threading
        import time
        from anduinos_driver_center.encryption_ui import CredentialDialog

        def pump_until(predicate):
            deadline = time.monotonic() + 5
            while not predicate() and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(.005)
            self.assertTrue(predicate())

        for code, response in ((0, {}), (1, {"error": "wrong-password"}), (126, {})):
            with self.subTest(code=code), \
                 patch.object(app.DriverCenterWindow, "refresh"), \
                 patch.object(app.FirmwareManager, "start"):
                release = threading.Event()
                started = threading.Event()
                changes = []

                def helper(command, **kwargs):
                    if command[-1] == "encryption-inspect":
                        return Mock(returncode=0, stdout='{"managed": true}')
                    changes.append(command)
                    started.set()
                    release.wait(5)
                    return Mock(returncode=code, stdout=json.dumps(response))

                with patch("anduinos_driver_center.encryption_ui.subprocess.run", side_effect=helper):
                    window = app.DriverCenterWindow(self.application)
                    window.refresh.reset_mock()
                    dialog = CredentialDialog(window, "password")
                    try:
                        pump_until(lambda: dialog.ready)
                        dialog.current.set_text("old-password")
                        dialog.replacement.set_text("new-password")
                        dialog.confirmation.set_text("new-password")
                        dialog.apply.emit("clicked")
                        pump_until(started.is_set)
                        progress = dialog.operation
                        self.assertTrue(progress.get_visible())
                        self.assertTrue(progress.get_modal())
                        self.assertTrue(progress.emit("close-request"))
                        self.assertTrue(dialog.emit("close-request"))
                        self.assertTrue(window.emit("close-request"))
                        self.assertFalse(dialog.apply.get_sensitive())
                        self.assertFalse(dialog.cancel.get_sensitive())
                        self.assertLess(progress.progress.get_fraction(), 1)
                        buffer = progress.log.get_buffer()
                        self.assertEqual(buffer.get_char_count(), 0)
                        # A UI timer still runs while the privileged boundary waits.
                        ticks = []
                        GLib.timeout_add(30, lambda: ticks.append(True) and False)
                        pump_until(lambda: bool(ticks))
                        self.assertTrue(dialog.busy)
                        dialog.submit(None)
                        self.assertEqual(len(changes), 1)
                        release.set()
                        pump_until(lambda: not dialog.busy)
                        self.assertIsNone(dialog.operation)
                        self.assertFalse(window._operation_running)
                        self.assertFalse(window.emit("close-request"))
                        if code:
                            self.assertTrue(dialog.apply.get_sensitive())
                            self.assertTrue(dialog.cancel.get_sensitive())
                            self.assertIn("incorrect" if code == 1 else "cancelled",
                                          dialog.message.get_label())
                        else:
                            self.assertEqual(dialog.current.get_text(), "")
                            window.refresh.assert_called_once()
                    finally:
                        release.set()
                        pump_until(lambda: not dialog.busy)
                        dialog.destroy()
                        window.destroy()

    def test_emergency_reset_form_needs_key_and_new_password_only(self):
        from anduinos_driver_center.encryption_ui import CredentialDialog
        import json
        with patch.object(app.DriverCenterWindow, "refresh"), patch.object(app.FirmwareManager, "start"):
            window = app.DriverCenterWindow(self.application)
            try:
                for managed in (False, True):
                    with self.subTest(managed=managed), \
                         patch("anduinos_driver_center.encryption_ui.threading.Thread") as thread, \
                         patch("anduinos_driver_center.encryption_ui.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)), \
                         patch("anduinos_driver_center.encryption_ui.subprocess.run", return_value=Mock(returncode=0, stdout=json.dumps({"managed": managed, "pending": False}))) as run:
                        thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                        dialog = CredentialDialog(window, "password", "recovery")
                        try:
                            self.assertEqual(dialog.current.get_title(), "Emergency recovery key")
                            self.assertFalse(dialog.recovery.get_visible())
                            self.assertIn("do not need the forgotten password", dialog.message.get_label())
                            dialog.current.set_text("a" * 48)
                            dialog.replacement.set_text("new-password")
                            dialog.confirmation.set_text("new-password")
                            self.assertTrue(dialog.apply.get_sensitive())
                            run.return_value = Mock(returncode=1, stdout=json.dumps({"error": "wrong-recovery-key"}))
                            dialog.apply.emit("clicked")
                            payload = json.loads(run.call_args.kwargs["input"])
                            self.assertEqual(payload["authentication"], "recovery")
                            self.assertEqual(payload["current"], "a" * 48)
                            self.assertEqual(payload["legacy_recovery"], "")
                            self.assertNotIn("a" * 48, " ".join(run.call_args.args[0]))
                            self.assertIn("emergency recovery key is incorrect", dialog.message.get_label())
                            self.assertFalse(window._operation_running)
                        finally:
                            dialog.clear()
                            dialog.destroy()
            finally:
                window.destroy()

    def test_credential_and_migration_dialogs_close_on_escape_when_idle_including_focused_entry(self):
        import json
        from gi.repository import Gdk
        from anduinos_driver_center.encryption_ui import CredentialDialog, KeymapMigrationDialog

        def pump():
            while GLib.MainContext.default().iteration(False):
                pass

        inspect_ok = Mock(returncode=0, stdout=json.dumps({
            "managed": True,
            "pending": False,
            "needs_keymap_migration": True,
            "target_layout": "us",
        }))

        factories = (
            ("credential", lambda win: CredentialDialog(win, "password")),
            ("migration", lambda win: KeymapMigrationDialog(win)),
        )
        for name, make_dialog in factories:
            for focus_entry in (False, True):
                with self.subTest(dialog=name, focus_entry=focus_entry), \
                     patch.object(app.DriverCenterWindow, "refresh"), \
                     patch.object(app.FirmwareManager, "start"), \
                     patch("anduinos_driver_center.encryption_ui.threading.Thread") as thread, \
                     patch("anduinos_driver_center.encryption_ui.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)), \
                     patch("anduinos_driver_center.encryption_ui.subprocess.run", return_value=inspect_ok):
                    thread.side_effect = lambda *, target, **kwargs: Mock(start=target)
                    window = app.DriverCenterWindow(self.application)
                    dialog = make_dialog(window)
                    try:
                        dialog.present()
                        pump()
                        self.assertTrue(dialog.get_visible())
                        self.assertEqual(
                            dialog._escape_controller.get_propagation_phase(),
                            Gtk.PropagationPhase.CAPTURE,
                        )
                        dialog.current.set_text("secret-pass")
                        if focus_entry:
                            dialog.current.grab_focus()
                        else:
                            dialog.cancel.grab_focus()
                        pump()

                        # Modified Escape (Ctrl+Esc) must not close the dialog.
                        self.assertFalse(
                            dialog._escape_controller.emit(
                                "key-pressed", Gdk.KEY_Escape, 0, Gdk.ModifierType.CONTROL_MASK
                            )
                        )
                        pump()
                        self.assertTrue(dialog.get_visible())

                        # Escape while busy must be swallowed without closing or clearing secrets.
                        dialog.busy = True
                        self.assertTrue(
                            dialog._escape_controller.emit(
                                "key-pressed", Gdk.KEY_Escape, 0, Gdk.ModifierType(0)
                            )
                        )
                        pump()
                        self.assertTrue(dialog.get_visible())
                        self.assertEqual(dialog.current.get_text(), "secret-pass")
                        dialog.busy = False

                        # Plain Escape when idle closes the dialog and wipes entered secrets.
                        self.assertTrue(
                            dialog._escape_controller.emit(
                                "key-pressed", Gdk.KEY_Escape, 0, Gdk.ModifierType(0)
                            )
                        )
                        pump()
                        self.assertFalse(dialog.get_visible())
                        self.assertEqual(dialog.current.get_text(), "")
                    finally:
                        dialog.destroy()
                        window.destroy()

    def test_credential_and_migration_dialogs_close_on_cancelled_initial_polkit_auth(self):
        import threading
        import time
        from anduinos_driver_center.encryption_ui import CredentialDialog, KeymapMigrationDialog

        def pump_until(predicate):
            deadline = time.monotonic() + 5
            while not predicate() and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.005)
            self.assertTrue(predicate())

        factories = (
            ("credential", lambda win: CredentialDialog(win, "password")),
            ("migration", lambda win: KeymapMigrationDialog(win)),
        )
        for name, make_dialog in factories:
            for returncode in (126, 127):
                with self.subTest(dialog=name, returncode=returncode), \
                     patch.object(app.DriverCenterWindow, "refresh"), \
                     patch.object(app.FirmwareManager, "start"):
                    release = threading.Event()
                    started = threading.Event()

                    def cancelled_inspect(*_args, **_kwargs):
                        started.set()
                        release.wait(5)
                        return Mock(returncode=returncode, stdout="", stderr="Error executing command as another user: Request dismissed")

                    with patch("anduinos_driver_center.encryption_ui.subprocess.run", side_effect=cancelled_inspect):
                        window = app.DriverCenterWindow(self.application)
                        dialog = make_dialog(window)
                        try:
                            dialog.present()
                            pump_until(started.is_set)
                            self.assertTrue(dialog.busy)
                            release.set()
                            pump_until(lambda: not dialog.busy)
                            while GLib.MainContext.default().iteration(False):
                                pass
                            self.assertTrue(dialog._dismissed)
                            self.assertFalse(dialog.get_visible())
                            self.assertIsNone(dialog.operation)
                            self.assertFalse(window._operation_running)
                            self.assertFalse(window.emit("close-request"))
                            # Re-presenting a dismissed dialog remains a safe no-op.
                            dialog.present()
                            self.assertFalse(dialog.get_visible())
                        finally:
                            release.set()
                            dialog.destroy()
                            window.destroy()

    def test_missing_or_small_swap_disables_preparation_and_explains_the_blocker(self):
        messages = {
            "no-swap": "no ordinary swap partition",
            "small-swap": "smaller than 512 MiB",
        }
        for reason, message in messages.items():
            with self.subTest(reason=reason), patch.object(app, "_", side_effect=lambda text: text):
                state = RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None),
                                      None, False, False, {"reason": reason})
                content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                app.DriverCenterWindow._append_recovery_repair(Mock(), content, state, self._ready_secure_boot())
                labels, buttons = [], []

                def visit(widget):
                    if isinstance(widget, Gtk.Label): labels.append(widget.get_label())
                    if isinstance(widget, Gtk.Button): buttons.append(widget)
                    child = widget.get_first_child()
                    while child:
                        visit(child)
                        child = child.get_next_sibling()

                visit(content)
                self.assertIn(message, "\n".join(labels))
                self.assertEqual(len(buttons), 1)
                self.assertFalse(buttons[0].get_sensitive())
                self.assertEqual(buttons[0].get_label(), "Shrink swap partition and create recovery partition")

    def test_eligible_preparation_opens_confirmation_instead_of_running_a_command(self):
        with patch.object(app, "_", side_effect=lambda text: text):
            window = Mock()
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            state = RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None),
                                  None, False, False, {"reason": "ready", "plan": {"disk": "/dev/vda"}})
            app.DriverCenterWindow._append_recovery_repair(window, content, state, self._ready_secure_boot())
            button = content.get_first_child().get_last_child()
            self.assertTrue(button.get_sensitive())
            button.emit("clicked")
            window._confirm_recovery_repair.assert_called_once_with(button, "prepare", state)
            window._run_action.assert_not_called()

    def test_recovery_page_gates_all_steps_behind_anduinos_bootloader(self):
        def collect(widget):
            rows, labels, buttons = [], [], []
            def visit(node):
                if isinstance(node, Adw.ActionRow):
                    rows.append(node)
                if isinstance(node, Gtk.Label):
                    labels.append(node.get_label())
                if isinstance(node, Gtk.Button) and node.get_label():
                    buttons.append(node)
                child = node.get_first_child()
                while child:
                    visit(child)
                    child = child.get_next_sibling()
            visit(widget)
            return rows, labels, buttons

        ready_plan = RecoveryState(
            False, (), PackageState("anduinos-recovery-env", False, None),
            "2", False, False, {"reason": "ready", "plan": {"disk": "/dev/vda"}},
            PackageState("anduinos-grub", False, None),
        )

        # UEFI without AnduinOS Bootloader: blocks prepare and routes to Secure Boot.
        with patch.object(app, "_", side_effect=lambda text: text):
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            window = Mock()
            window._page_shell.return_value = (Gtk.ScrolledWindow(), content)
            window._append_recovery_repair = lambda box, st, sb: app.DriverCenterWindow._append_recovery_repair(window, box, st, sb)
            sb = SecureBootState(True, True, True, True, "serial", grub=GrubState())
            app.DriverCenterWindow._recovery_page(window, ready_plan, sb)
            rows, labels, buttons = collect(content)
            self.assertEqual(rows[0].get_title(), "AnduinOS Bootloader")
            self.assertEqual(rows[0].get_subtitle(), "Not installed")
            self.assertIn("1. Switch to AnduinOS Bootloader in Secure Boot", "\n".join(labels))
            self.assertEqual([b.get_label() for b in buttons], ["Open Secure Boot"])
            self.assertTrue(buttons[0].get_sensitive())
            buttons[0].emit("clicked")
            window._select_page.assert_called_once_with("secure-boot")
            window._confirm_recovery_repair.assert_not_called()

        # UEFI with AnduinOS Bootloader installed but pending MOK enrollment: Action required.
        with patch.object(app, "_", side_effect=lambda text: text):
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            window = Mock()
            window._page_shell.return_value = (Gtk.ScrolledWindow(), content)
            window._append_recovery_repair = lambda box, st, sb: app.DriverCenterWindow._append_recovery_repair(window, box, st, sb)
            sb = SecureBootState(
                True, True, True, True, "serial",
                grub=GrubState(installed=True, signature="valid", enrollment="pending",
                               deployment="ready", active_chain="trusted"),
            )
            app.DriverCenterWindow._recovery_page(window, ready_plan, sb)
            rows, _labels, buttons = collect(content)
            self.assertEqual(rows[0].get_subtitle(), "Action required")
            self.assertEqual([b.get_label() for b in buttons], ["Open Secure Boot"])

        # Legacy BIOS without anduinos-grub: Not available and no Secure Boot button.
        with patch.object(app, "_", side_effect=lambda text: text):
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            window = Mock()
            window._page_shell.return_value = (Gtk.ScrolledWindow(), content)
            window._append_recovery_repair = lambda box, st, sb: app.DriverCenterWindow._append_recovery_repair(window, box, st, sb)
            legacy_sb = SecureBootState(
                False, False, False, False, None,
                status=SecureBootStatus.UNSUPPORTED, firmware_reason="legacy-bios",
            )
            app.DriverCenterWindow._recovery_page(window, ready_plan, legacy_sb)
            rows, labels, buttons = collect(content)
            self.assertEqual(rows[0].get_subtitle(), "Not available")
            self.assertIn("cannot be switched online", "\n".join(labels))
            self.assertEqual(buttons, [])

        # Legacy BIOS with anduinos-grub installed: Ready and preparation allowed.
        with patch.object(app, "_", side_effect=lambda text: text):
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            window = Mock()
            window._page_shell.return_value = (Gtk.ScrolledWindow(), content)
            window._append_recovery_repair = lambda box, st, sb: app.DriverCenterWindow._append_recovery_repair(window, box, st, sb)
            legacy_sb = SecureBootState(
                False, False, False, False, None,
                status=SecureBootStatus.UNSUPPORTED, firmware_reason="legacy-bios",
            )
            legacy_ready = replace(ready_plan, bootloader_package=PackageState("anduinos-grub", True, "2.1.0-7"))
            app.DriverCenterWindow._recovery_page(window, legacy_ready, legacy_sb)
            rows, _labels, buttons = collect(content)
            self.assertEqual(rows[0].get_subtitle(), "Ready")
            self.assertEqual([b.get_label() for b in buttons], ["Shrink swap partition and create recovery partition"])

        # Unknown Secure Boot probe: Unknown and Scan again.
        with patch.object(app, "_", side_effect=lambda text: text):
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            window = Mock()
            window._page_shell.return_value = (Gtk.ScrolledWindow(), content)
            window._append_recovery_repair = lambda box, st, sb: app.DriverCenterWindow._append_recovery_repair(window, box, st, sb)
            unknown_sb = SecureBootState(False, False, False, False, None, status=SecureBootStatus.UNKNOWN)
            app.DriverCenterWindow._recovery_page(window, ready_plan, unknown_sb)
            rows, _labels, buttons = collect(content)
            self.assertEqual(rows[0].get_subtitle(), "Unknown")
            self.assertEqual([b.get_label() for b in buttons], ["Scan again"])
            buttons[0].emit("clicked")
            window.refresh.assert_called_once_with()

        # Home page overview card reflects bootloader-required state for entitled Pro users.
        from anduinos_driver_center.encryption import EncryptionState, VolumeState
        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application, has_pro_entitlement=True)
            try:
                audio = AudioState(PackageState("firmware-sof-anduinos", True, "1"),
                                   PackageState("alsa-ucm-conf-anduinos", True, "1"), True, True, (), ())
                printing = PrintingState(True, True, (), (), None, (), (), (), ())
                xbox = XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False)
                btrfs = EncryptionState(root=VolumeState("/dev/vda3", "btrfs", False))
                with patch.object(window, "_overview_card", wraps=window._overview_card) as card:
                    window._home_page(
                        GraphicsScan(),
                        SecureBootState(True, True, True, True, "serial", grub=GrubState()),
                        xbox, audio, printing, DkmsState(), ready_plan, btrfs,
                    )
                rec_call = next(c for c in card.call_args_list if c.args[1] == "Recovery Environment")
                self.assertEqual(rec_call.args[2], "Action required")
                self.assertEqual(rec_call.args[3], "Switch to AnduinOS Bootloader in Secure Boot")
                self.assertEqual(rec_call.args[4], "warning-pill")
            finally:
                window.destroy()

    def test_graphics_subtitle_reports_driver_state_without_vendor_information(self):
        device = HardwareDevice("gpu", "", "", driver_state_known=True,
                                active_driver="nouveau", active_driver_healthy=True)
        option = DriverOption("nvidia-driver", "fixture", recommended=True, installed=True)
        cases = (
            (device, "Ready"),
            (replace(device, vendor="NVIDIA"), "Ready"),
            (replace(device, driver_state_known=False), "Unknown"),
            (replace(device, active_driver_healthy=None), "Unknown"),
            (replace(device, active_driver=None, active_driver_healthy=False), "Support needs attention"),
            (replace(device, restart_required=True, active_driver_healthy=False), "Reboot Required"),
            (replace(device, options=(replace(option, installed=False),)), "Not installed"),
            (replace(device, options=(replace(option, update_available=True),)), "Update available"),
            (replace(device, active_driver_healthy=False,
                     options=(replace(option, update_available=True),)), "Support needs attention"),
        )
        with patch.object(app, "_", side_effect=lambda text: text):
            for state, expected in cases:
                with self.subTest(expected=expected, state=state):
                    self.assertEqual(app.DriverCenterWindow._graphics_navigation_summary(state),
                                     f"Driver status: {expected}")

    def test_community_pro_cards_and_bypass_management_survive_rescan(self):
        from anduinos_driver_center.encryption import EncryptionState, VolumeState
        scan = (GraphicsScan(), self._ready_secure_boot(),
                XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False), DkmsState(),
                AudioState(PackageState("firmware-sof-anduinos", True, "1"),
                           PackageState("alsa-ucm-conf-anduinos", True, "1"), True, True, (), ()),
                PrintingState(True, True, (), (), None, (), (), (), ()),
                RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None),
                              None, False, False, {"reason": "ready", "plan": {}}))
        plaintext = EncryptionState(root=VolumeState("/dev/vda3", "btrfs", False))
        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        for entitled in (False, True):
            with self.subTest(entitled=entitled), \
                 patch.object(app.DriverCenterWindow, "refresh"), \
                 patch.object(app.FirmwareManager, "start"), patch.object(app.ComputerPage, "reload"), \
                 patch.object(app, "_", side_effect=lambda text: text):
                window = app.DriverCenterWindow(self.application, has_pro_entitlement=entitled)
                try:
                    for refresh in range(2):
                        window._apply_scan(*scan, plaintext)
                        home = window.stack.get_child_by_name("home")
                        flow = next(widget for widget in descendants(home)
                                    if isinstance(widget, Gtk.FlowBox) and any(
                                        isinstance(label, Gtk.Label) and label.get_label() == "Recovery Environment"
                                        for label in descendants(widget)))
                        self.assertIsNone(flow.get_child_at_index(8))
                        cards = [flow.get_child_at_index(index).get_child() for index in range(8)]
                        for target, title in (("recovery", "Recovery Environment"),
                                              ("encryption", "Disk Encryption")):
                            card = next(card for card in cards if any(isinstance(label, Gtk.Label)
                                        and label.get_label() == title for label in descendants(card)))
                            with patch.object(window, "_open_about_anduinos") as launch_aosver:
                                card.emit("clicked")
                            if entitled:
                                launch_aosver.assert_not_called()
                                self.assertEqual(window.stack.get_visible_child_name(), target)
                                self.assertIsNotNone(window.stack.get_child_by_name(target))
                            else:
                                labels = [label.get_label() for label in descendants(card)
                                          if isinstance(label, Gtk.Label)]
                                self.assertIn("👑 Pro feature", labels)
                                self.assertIn("Purchase AnduinOS 2 Pro", labels)
                                launch_aosver.assert_called_once_with()
                                self.assertIsNone(window.stack.get_child_by_name(target))
                                self.assertEqual(window.stack.get_visible_child_name(), "home")
                                rows = [window.device_list.get_row_at_index(i)
                                        for i in range(window.stack.get_pages().get_n_items())]
                                self.assertNotIn(target, [row.page_name for row in rows])
                        if entitled:
                            recovery = window.stack.get_child_by_name("recovery")
                            self.assertTrue(any(isinstance(button, Gtk.Button) and button.get_label()
                                == "Shrink swap partition and create recovery partition"
                                for button in descendants(recovery)))
                            encryption = window.stack.get_child_by_name("encryption")
                            self.assertTrue(any(isinstance(label, Gtk.Label) and
                                "Reinstall using the latest AnduinOS ISO" in label.get_label()
                                for label in descendants(encryption)))
                finally:
                    window.destroy()

    def test_initial_scan_and_rescan_build_all_pages_and_preserve_selection(self):
        scan = (
            GraphicsScan(devices=(HardwareDevice("gpu", "", ""),)),
            SecureBootState(False, True, True, True, "serial", boot_loader="shim",
                            setup_mode=False,
                            signing_identity=IdentityStatus(purpose="unified", enrollment="enrolled",
                                key_present=True, key_valid=True, defaults_ready=True),
                            grub=GrubState(installed=True, signature="valid", enrollment="enrolled", deployment="ready", active_chain="trusted")),
            XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False),
            DkmsState(),
            AudioState(PackageState("firmware-sof-anduinos", True, "1"),
                       PackageState("alsa-ucm-conf-anduinos", True, "1"),
                       True, True, (), ()),
            PrintingState(True, True, (), (), None, (), (), (), ()),
            RecoveryState(True, ("/dev/vda4",),
                          PackageState("anduinos-recovery-env", True, "2.0.5-6+resolute"),
                          "2.0.5-6+resolute", True, True),
        )
        # Keep the real page builders, but isolate all background discovery.
        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start") as firmware_start, \
             patch.object(app.ComputerPage, "reload") as computer_reload, \
             patch.object(app, "scan_system") as scan_system, \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application, has_pro_entitlement=True)
            try:
                for selected in ("home", "graphics-0", "secure-boot", "encryption", "recovery"):
                    with self.subTest(selected=selected):
                        window._selected_page_name = selected
                        window._show_loading()
                        self.assertEqual(window.stack.get_visible_child_name(), "loading")
                        self.assertEqual(window._apply_scan(*scan), GLib.SOURCE_REMOVE)
                        def descendants(widget):
                            yield widget
                            child = widget.get_first_child()
                            while child:
                                yield from descendants(child)
                                child = child.get_next_sibling()

                        for target, title in (("recovery", "Recovery Environment"),
                                              ("encryption", "Disk Encryption")):
                            home = window.stack.get_child_by_name("home")
                            card = next(widget for widget in descendants(home)
                                        if isinstance(widget, Gtk.Button)
                                        and any(isinstance(label, Gtk.Label)
                                                and label.get_label() == title
                                                for label in descendants(widget)))
                            card.emit("clicked")
                            self.assertEqual(window.stack.get_visible_child_name(), target)
                        window._select_page(selected)
                        self.assertEqual(window.stack.get_visible_child_name(), selected)
                        expected = ("home", "computer", "graphics-0", "audio", "printing", "xbox",
                                    "firmware", "secure-boot", "encryption", "recovery")
                        self.assertEqual(window.stack.get_pages().get_n_items(), len(expected))
                        for index, page_name in enumerate(expected):
                            self.assertIsNotNone(window.stack.get_child_by_name(page_name))
                            self.assertEqual(window.device_list.get_row_at_index(index).page_name,
                                             page_name)
                        self.assertIsNone(window.device_list.get_row_at_index(len(expected)))
                        secure_row = window.device_list.get_row_at_index(7)
                        self.assertEqual(secure_row.subtitle_label.get_label(), "Disabled")
                        graphics_row = window.device_list.get_row_at_index(2)
                        self.assertEqual(graphics_row.subtitle_label.get_label(), "Driver status: Unknown")
                        self.assertTrue(window.refresh_button.get_sensitive())
                        self.assertFalse(window._rebuilding_navigation)
                        page = window.stack.get_child_by_name("recovery")
                        rows = []

                        def visit(widget):
                            if isinstance(widget, Adw.ActionRow):
                                rows.append(widget)
                            child = widget.get_first_child()
                            while child:
                                visit(child)
                                child = child.get_next_sibling()

                        visit(page)
                        self.assertEqual([row.get_title() for row in rows],
                                         ["AnduinOS Bootloader", "Recovery partition", "Recovery package", "GRUB menu entry"])
                        self.assertEqual(rows[0].get_subtitle(), "Ready")
                        self.assertIn("Up to date", rows[2].get_subtitle())
                        self.assertEqual(rows[3].get_subtitle(), "Present")
            finally:
                window.destroy()
            firmware_start.assert_called_once()
            computer_reload.assert_called()
            scan_system.assert_not_called()

    def test_intel_overview_requires_every_gpu_to_have_a_native_driver(self):
        from anduinos_driver_center.intel_graphics import IntelDevice, IntelSnapshot

        secure_boot = SecureBootState(False, True, True, True, "serial")
        audio = AudioState(PackageState("firmware-sof-signed", True, "1"),
                           PackageState("alsa-ucm-conf", True, "1"), True, True, (), ())
        printing = PrintingState(True, True, (), (), None, (), (), (), ())
        xbox = XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False)
        cases = (
            (("i915",), None, "Ready", "success-pill"),
            (("xe",), None, "Ready", "success-pill"),
            (("i915", "xe"), None, "Ready", "success-pill"),
            (("",), None, "Kernel module", "installed-pill"),
            (("vfio-pci",), None, "Kernel module", "installed-pill"),
            (("i915", ""), None, "Kernel module", "installed-pill"),
            (("i915",), "Scan failed", "Action required", "warning-pill"),
        )
        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application)
            try:
                for drivers, error, expected, css_class in cases:
                    with self.subTest(drivers=drivers, error=error):
                        devices = [IntelDevice(f"0000:00:0{index}.0", "1234", "Intel Graphics",
                                               driver, "", False)
                                   for index, driver in enumerate(drivers)]
                        scan = GraphicsScan(intel=IntelSnapshot(devices=devices), error=error)
                        with patch.object(window, "_overview_card", wraps=window._overview_card) as card:
                            page = window._home_page(
                                scan, secure_boot, xbox, audio, printing, DkmsState(),
                                RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None),
                                              None, False, False),
                                app.EncryptionState(),
                            )
                        self.assertEqual(card.call_args_list[0].args[2], expected)
                        self.assertEqual(card.call_args_list[0].args[4], css_class)
                        if not error:
                            self.assertEqual(card.call_args_list[0].args[5], "intel-graphics")
                        labels = []

                        def visit(widget):
                            if isinstance(widget, Gtk.Label) and widget.has_css_class(css_class):
                                labels.append(widget.get_label())
                            child = widget.get_first_child()
                            while child:
                                visit(child)
                                child = child.get_next_sibling()

                        visit(page)
                        self.assertIn(expected, labels)
            finally:
                window.destroy()

    def test_narrow_window_split_view_collapses_and_avoids_overflow(self):
        scan = (
            GraphicsScan(devices=(HardwareDevice("gpu", "NVIDIA RTX 4090", "PCI:10de:2684", driver_state_known=True, active_driver="nvidia", active_driver_healthy=True, options=(DriverOption("nvidia-driver-550", "NVIDIA driver", recommended=True, installed=True),)),)),
            SecureBootState(False, True, True, True, "serial", boot_loader="shim", setup_mode=False,
                            signing_identity=IdentityStatus(purpose="unified", enrollment="enrolled", key_present=True, key_valid=True, defaults_ready=True),
                            grub=GrubState(installed=True, signature="valid", enrollment="enrolled", deployment="ready", active_chain="trusted")),
            XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False),
            DkmsState(),
            AudioState(PackageState("firmware-sof-anduinos", True, "1"), PackageState("alsa-ucm-conf-anduinos", True, "1"), True, True, (), ()),
            PrintingState(True, True, ("Office_Printer", "Design_Lab"), (), "Office_Printer", (), (), (), ()),
            RecoveryState(True, ("/dev/vda4",), PackageState("anduinos-recovery-env", True, "2.0.5-6+resolute"), "2.0.5-6+resolute", True, True),
        )
        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app.ComputerPage, "reload"):
            window = app.DriverCenterWindow(self.application)
            try:
                self.assertFalse(window.stack.get_hhomogeneous())
                self.assertEqual(window.get_size_request(), (380, 500))
                window._apply_scan(*scan)
                split_min_w = window.split.get_preferred_size()[0].width
                self.assertLessEqual(split_min_w, 720)
                window.split.set_collapsed(True)
                window.split.set_show_sidebar(False)
                content_min_w = window.split.get_content().get_preferred_size()[0].width
                self.assertLessEqual(content_min_w, 385)
            finally:
                window.destroy()


    def test_pro_unactivated_states_hide_sidebar_tabs_and_launch_aosver(self):
        from anduinos_license.state import SystemLicenseState

        scan = (
            GraphicsScan(),
            SecureBootState(False, True, False, False, None),
            XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False),
            DkmsState(),
            AudioState(
                PackageState("firmware-sof-anduinos", True, "1"),
                PackageState("alsa-ucm-conf-anduinos", True, "1"),
                True, True, (), (),
            ),
            PrintingState(True, True, (), (), None, (), (), (), ()),
            RecoveryState(False, (), PackageState("anduinos-recovery-env", False, None), None, False, False),
        )

        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        for lic_state in (
            SystemLicenseState.PRO_OFFLINE_UNSIGNED,
            SystemLicenseState.PRO_UNACTIVATED,
        ):
            with (
                self.subTest(state=lic_state),
                patch.object(app.DriverCenterWindow, "refresh"),
                patch.object(app.FirmwareManager, "start"),
                patch.object(app.ComputerPage, "reload"),
                patch.object(app, "_", side_effect=lambda s: s),
            ):
                window = app.DriverCenterWindow(
                    self.application,
                    has_pro_entitlement=False,
                    license_state=lic_state,
                )
                try:
                    window._apply_scan(*scan)
                    # Driver Center MUST NOT expose any activation code Gtk.Entry!
                    self.assertEqual(
                        [w for w in descendants(window) if isinstance(w, Gtk.Entry)],
                        [],
                    )
                    # Both Pro tabs MUST be hidden from the left sidebar & stack
                    sidebar_pages = []
                    idx = 0
                    while (row := window.device_list.get_row_at_index(idx)) is not None:
                        sidebar_pages.append(row.page_name)
                        idx += 1
                    self.assertNotIn("encryption", sidebar_pages)
                    self.assertNotIn("recovery", sidebar_pages)
                    self.assertIsNone(window.stack.get_child_by_name("encryption"))
                    self.assertIsNone(window.stack.get_child_by_name("recovery"))

                    # Home page still shows Pro feature cards; clicking opens aosver
                    home = window.stack.get_child_by_name("home")
                    for title in ("Recovery Environment", "Disk Encryption"):
                        card = next(
                            w for w in descendants(home)
                            if isinstance(w, Gtk.Button)
                            and any(
                                isinstance(lbl, Gtk.Label) and lbl.get_label() == title
                                for lbl in descendants(w)
                            )
                        )
                        labels = [lbl.get_label() for lbl in descendants(card) if isinstance(lbl, Gtk.Label)]
                        self.assertIn("👑 Pro feature", labels)
                        self.assertIn("Activate AnduinOS 2 Pro", labels)
                        with patch.object(window, "_open_about_anduinos") as launch_aosver:
                            card.emit("clicked")
                            launch_aosver.assert_called_once_with()
                finally:
                    window.destroy()


    def test_missing_nvidia_module_reports_attention_instead_of_reboot_and_offers_repair(self):
        from anduinos_driver_center.encryption import EncryptionState
        ready_sb = self._ready_secure_boot()
        xbox = XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False)
        dkms = DkmsState()
        audio = AudioState(
            PackageState("firmware-sof-anduinos", True, "1"),
            PackageState("alsa-ucm-conf-anduinos", True, "1"),
            True, True, (), (),
        )
        printing = PrintingState(True, True, (), (), None, (), (), (), ())
        recovery = RecoveryState(
            False, (), PackageState("anduinos-recovery-env", False, None), None, False, False
        )

        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app.ComputerPage, "reload"), \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application)
            try:
                for update_available in (False, True):
                    with self.subTest(update_available=update_available):
                        option = DriverOption(
                            "nvidia-driver-595-open",
                            "distro non-free recommended",
                            recommended=True,
                            installed=True,
                            installed_version="595.58.03",
                            candidate_version="595.112.07" if update_available else "595.58.03",
                            update_available=update_available,
                        )
                        device = HardwareDevice(
                            "/sys/devices/pci0000:00/0000:01:00.0",
                            "NVIDIA Corporation",
                            "TU106 [GeForce RTX 2060 SUPER]",
                            active_driver=None,
                            driver_state_known=True,
                            active_driver_healthy=False,
                            active_driver_error="NVIDIA kernel module is missing for the running kernel",
                            nvidia_module_available=False,
                            options=(option,),
                        )
                        home = window._home_page(
                            GraphicsScan(devices=(device,)),
                            ready_sb, xbox, audio, printing, dkms, recovery, EncryptionState(),
                        )
                        labels = [w.get_label() for w in descendants(home) if isinstance(w, Gtk.Label)]
                        self.assertIn("Support needs attention", labels)
                        self.assertIn("NVIDIA kernel module is missing for the running kernel", labels)
                        self.assertNotIn("Reboot Required", labels)

                        gpu_page = window._graphics_page(device, ready_sb)
                        banners = [w for w in descendants(gpu_page) if isinstance(w, Adw.Banner)]
                        self.assertEqual(len(banners), 1)
                        self.assertEqual(banners[0].get_button_label(), "Repair & Reinstall")
                        self.assertIn("Missing", banners[0].get_title())
                        with patch.object(window, "_run_action") as run_action:
                            banners[0].emit("button-clicked")
                            run_action.assert_called_once()
                            self.assertEqual(
                                run_action.call_args.args[1],
                                ["repair-nvidia", "nvidia-driver-595-open"],
                            )
                            self.assertEqual(
                                run_action.call_args.kwargs.get("success_message"),
                                "Restart required after installation",
                            )

                # When the module IS present for the running kernel, rebooting is still recommended.
                reboot_option = DriverOption(
                    "nvidia-driver-595-open",
                    "distro non-free recommended",
                    recommended=True,
                    installed=True,
                )
                reboot_device = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:01:00.0",
                    "NVIDIA Corporation",
                    "TU106 [GeForce RTX 2060 SUPER]",
                    active_driver=None,
                    driver_state_known=True,
                    active_driver_healthy=False,
                    active_driver_error="No kernel driver is bound to this device",
                    nvidia_module_available=True,
                    options=(reboot_option,),
                )
                reboot_home = window._home_page(
                    GraphicsScan(devices=(reboot_device,)),
                    ready_sb, xbox, audio, printing, dkms, recovery, EncryptionState(),
                )
                reboot_labels = [w.get_label() for w in descendants(reboot_home) if isinstance(w, Gtk.Label)]
                self.assertIn("Reboot Required", reboot_labels)

                # Two co-installed NVIDIA variants refuse to guess which package to repair.
                ambiguous_device = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:01:00.0",
                    "NVIDIA Corporation",
                    "TU106 [GeForce RTX 2060 SUPER]",
                    active_driver=None,
                    driver_state_known=True,
                    active_driver_healthy=False,
                    active_driver_error="NVIDIA kernel module is missing for the running kernel",
                    nvidia_module_available=False,
                    options=(
                        DriverOption("nvidia-driver-595-open", "distro non-free recommended", recommended=True, installed=True),
                        DriverOption("nvidia-driver-580-open", "distro non-free", installed=True),
                    ),
                )
                ambiguous_page = window._graphics_page(ambiguous_device, ready_sb)
                ambiguous_banners = [w for w in descendants(ambiguous_page) if isinstance(w, Adw.Banner)]
                self.assertEqual(len(ambiguous_banners), 1)
                self.assertEqual(ambiguous_banners[0].get_button_label(), "Apply Changes")
            finally:
                window.destroy()


    def test_broken_nvidia_beats_secure_boot_and_new_recommendation_and_repairs_unlisted_branch(self):
        from anduinos_driver_center.encryption import EncryptionState
        unready_sb = SecureBootState(True, False, False, False, None)
        xbox = XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False)
        dkms = DkmsState()
        audio = AudioState(
            PackageState("firmware-sof-anduinos", True, "1"),
            PackageState("alsa-ucm-conf-anduinos", True, "1"),
            True, True, (), (),
        )
        printing = PrintingState(True, True, (), (), None, (), (), (), ())
        recovery = RecoveryState(
            False, (), PackageState("anduinos-recovery-env", False, None), None, False, False
        )

        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app.ComputerPage, "reload"), \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application)
            try:
                # Case 1: old branch (595-open) installed, 620-open is newly recommended, Secure Boot MOK unready.
                old_branch_device = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:01:00.0",
                    "NVIDIA Corporation",
                    "TU106 [GeForce RTX 2060 SUPER]",
                    active_driver=None,
                    driver_state_known=True,
                    active_driver_healthy=False,
                    active_driver_error="NVIDIA kernel module is missing for the running kernel",
                    nvidia_module_available=False,
                    options=(
                        DriverOption("nvidia-driver-620-open", "distro non-free recommended", recommended=True, installed=False),
                        DriverOption("nvidia-driver-595-open", "distro non-free", installed=True),
                    ),
                )
                self.assertEqual(
                    app.DriverCenterWindow._graphics_navigation_summary(old_branch_device),
                    "Driver status: Support needs attention",
                )
                home = window._home_page(
                    GraphicsScan(devices=(old_branch_device,)),
                    unready_sb, xbox, audio, printing, dkms, recovery, EncryptionState(),
                )
                labels = [w.get_label() for w in descendants(home) if isinstance(w, Gtk.Label)]
                self.assertIn("Support needs attention", labels)
                self.assertIn("NVIDIA kernel module is missing for the running kernel", labels)
                hero_button = next(
                    w for w in descendants(home)
                    if isinstance(w, Gtk.Button) and w.get_label() == "Available drivers"
                )
                with patch.object(window, "_select_page") as select_page:
                    hero_button.emit("clicked")
                    select_page.assert_called_once_with("graphics-0")

                gpu_page = window._graphics_page(old_branch_device, unready_sb)
                banners = [w for w in descendants(gpu_page) if isinstance(w, Adw.Banner)]
                repair_banner = next(b for b in banners if b.get_button_label() == "Repair & Reinstall")
                with patch.object(window, "_run_action") as run_action:
                    repair_banner.emit("button-clicked")
                    run_action.assert_called_once()
                    self.assertEqual(run_action.call_args.args[1], ["repair-nvidia", "nvidia-driver-595-open"])

                # Case 2: obsolete transitional branch (e.g. 615-open) dropped from ubuntu-drivers devices.
                unlisted_device = replace(
                    old_branch_device,
                    options=(
                        DriverOption("nvidia-driver-620-open", "distro non-free recommended", recommended=True, installed=False),
                    ),
                )
                unlisted_page = window._graphics_page(unlisted_device, unready_sb)
                unlisted_banners = [w for w in descendants(unlisted_page) if isinstance(w, Adw.Banner)]
                unlisted_repair = next(b for b in unlisted_banners if b.get_button_label() == "Repair & Reinstall")
                with patch.object(window, "_run_action") as run_action:
                    unlisted_repair.emit("button-clicked")
                    run_action.assert_called_once()
                    self.assertEqual(run_action.call_args.args[1], ["repair-nvidia", "nvidia-driver-620-open"])

                # Case 3: fresh install on nouveau (healthy, no NVIDIA installed) still prompts Secure Boot first.
                fresh_device = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:01:00.0",
                    "NVIDIA Corporation",
                    "TU106 [GeForce RTX 2060 SUPER]",
                    active_driver="nouveau",
                    driver_state_known=True,
                    active_driver_healthy=True,
                    options=(
                        DriverOption("nvidia-driver-620-open", "distro non-free recommended", recommended=True, installed=False),
                    ),
                )
                fresh_home = window._home_page(
                    GraphicsScan(devices=(fresh_device,)),
                    unready_sb, xbox, audio, printing, dkms, recovery, EncryptionState(),
                )
                fresh_hero = next(w for w in descendants(fresh_home) if w.has_css_class("hero-card"))
                fresh_hero_labels = [w.get_label() for w in descendants(fresh_hero) if isinstance(w, Gtk.Label)]
                self.assertIn("Secure Boot", fresh_hero_labels)
                self.assertNotIn("Support needs attention", fresh_hero_labels)
            finally:
                window.destroy()

    def test_home_health_spotlight_prioritizes_issues_and_goes_all_green_for_community(self):
        from anduinos_driver_center.encryption import EncryptionState
        from anduinos_driver_center.intel_graphics import IntelDevice, IntelSnapshot

        ready_sb = self._ready_secure_boot()
        xbox = XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False)
        dkms = DkmsState()
        audio_ok = AudioState(
            PackageState("firmware-sof-anduinos", True, "1"),
            PackageState("alsa-ucm-conf-anduinos", True, "1"),
            True, True, (), (),
        )
        audio_bad = AudioState(
            PackageState("firmware-sof-anduinos", False, None),
            PackageState("alsa-ucm-conf-anduinos", True, "1"),
            False, True, (), (),
        )
        printing_ok = PrintingState(True, True, (), (), None, (), (), (), ())
        uninstalled_recovery = RecoveryState(
            False, (), PackageState("anduinos-recovery-env", False, None), None, False, False
        )

        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app.ComputerPage, "reload"), \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application, has_pro_entitlement=False)
            try:
                # 1. All-healthy Community system (even with BIOS SB disabled + paused printer queue):
                #    NEVER nags about Pro Recovery/Encryption, disabled SB, or paused print queue -> All Green!
                paused_queue_printing = PrintingState(True, True, ("Office",), ("Office",), None, (), (), (), ())
                ok_home = window._home_page(
                    GraphicsScan(), ready_sb, xbox, audio_ok, paused_queue_printing,
                    dkms, uninstalled_recovery, EncryptionState(),
                )
                ok_hero = next(w for w in descendants(ok_home) if w.has_css_class("hero-card"))
                self.assertTrue(ok_hero.has_css_class("hero-healthy"))
                ok_labels = [w.get_label() for w in descendants(ok_hero) if isinstance(w, Gtk.Label)]
                self.assertIn("No Action Needed", ok_labels)
                self.assertNotIn("Recovery Environment", ok_labels)
                apply_btn = next(
                    w for w in descendants(ok_home)
                    if isinstance(w, Gtk.Button) and w.get_label() == "Apply Changes"
                )
                self.assertFalse(apply_btn.has_css_class("suggested-action"))

                # 2. Broken Audio + missing Intel acceleration packages -> Audio surfaces first, Intel chip second!
                intel_scan = GraphicsScan(
                    intel=IntelSnapshot(devices=(IntelDevice("0000:00:02.0", "Intel Iris Xe", "i915", "8086:9a49", True, ()),)),
                    intel_acceleration_packages=(PackageState("intel-media-va-driver-non-free:amd64", False, None),),
                )
                bad_home = window._home_page(
                    intel_scan, ready_sb, xbox, audio_bad, printing_ok,
                    dkms, uninstalled_recovery, EncryptionState(),
                )
                bad_hero = next(w for w in descendants(bad_home) if w.has_css_class("hero-card"))
                self.assertTrue(bad_hero.has_css_class("hero-warning"))
                bad_labels = [w.get_label() for w in descendants(bad_hero) if isinstance(w, Gtk.Label)]
                self.assertIn("Audio Support", bad_labels)
                self.assertIn("Intel Graphics", bad_labels)

                # 3. Printing enabled but CUPS stopped -> triggers Hero warning.
                stopped_printing = PrintingState(False, True, (), (), None, (), (), (), ())
                print_home = window._home_page(
                    GraphicsScan(), ready_sb, xbox, audio_ok, stopped_printing,
                    dkms, uninstalled_recovery, EncryptionState(),
                )
                print_hero = next(w for w in descendants(print_home) if w.has_css_class("hero-card"))
                self.assertTrue(print_hero.has_css_class("hero-warning"))
                self.assertIn(
                    "Printing Support",
                    [w.get_label() for w in descendants(print_hero) if isinstance(w, Gtk.Label)],
                )

                # 4. Selecting Secure Boot exposes its status ("Trusted") visibly in the header subtitle
                #    so AnduinOS-2's verify_secure_boot_green AT-SPI oracle remains satisfied.
                enabled_sb = replace(ready_sb, enabled=True, status=SecureBootStatus.ENABLED)
                window._selected_page_name = "secure-boot"
                window._apply_scan(
                    GraphicsScan(), enabled_sb, xbox, dkms, audio_ok, printing_ok,
                    uninstalled_recovery, EncryptionState(),
                )
                self.assertEqual(window.page_title.get_subtitle(), "Trusted")
            finally:
                window.destroy()

    def test_xbox_page_shows_universal_controller_rules_card_and_install_action(self):
        from anduinos_driver_center.encryption import EncryptionState
        from anduinos_driver_center.recovery import RecoveryState

        secure = self._ready_secure_boot()
        audio_ok = AudioState(
            PackageState("firmware-sof-anduinos", True, "1"),
            PackageState("alsa-ucm-conf-anduinos", True, "1"),
            True, True, (), (),
        )
        printing_ok = PrintingState(True, True, (), (), None, (), (), (), ())
        dkms = DkmsState()
        recovery = RecoveryState(
            False, (), PackageState("anduinos-recovery-env", False, None), None, False, False
        )

        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app.ComputerPage, "reload"), \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application, has_pro_entitlement=False)
            try:
                # Installed state: green status, no Install Rules button.
                installed_xbox = XboxState(
                    XboxStatus.NOT_INSTALLED, False, False, False, None, False,
                    controller_rules_installed=True,
                )
                page_ok = window._xbox_page(installed_xbox, secure)
                buttons_ok = [
                    w.get_label() for w in descendants(page_ok)
                    if isinstance(w, Gtk.Button)
                ]
                self.assertNotIn("Install Rules", buttons_ok)
                rows_ok = [
                    w for w in descendants(page_ok)
                    if isinstance(w, app.Adw.ActionRow)
                    and w.get_title() == "Controller udev rules"
                ]
                self.assertEqual(len(rows_ok), 1)
                self.assertEqual(rows_ok[0].get_subtitle(), "Installed")

                # Uninstalled state: offers Install Rules button without disturbing Home No Action Needed.
                missing_xbox = XboxState(
                    XboxStatus.NOT_INSTALLED, False, False, False, None, False,
                    controller_rules_installed=False,
                )
                page_missing = window._xbox_page(missing_xbox, secure)
                install_btn = next(
                    w for w in descendants(page_missing)
                    if isinstance(w, Gtk.Button) and w.get_label() == "Install Rules"
                )
                with patch.object(window, "_run_action") as run_action:
                    install_btn.emit("clicked")
                run_action.assert_called_once_with(install_btn, ["install-controller-rules"])

                home = window._home_page(
                    GraphicsScan(), secure, missing_xbox, audio_ok, printing_ok,
                    dkms, recovery, EncryptionState(),
                )
                hero = next(w for w in descendants(home) if w.has_css_class("hero-card"))
                self.assertTrue(hero.has_css_class("hero-healthy"))
                hero_labels = [
                    w.get_label() for w in descendants(hero) if isinstance(w, Gtk.Label)
                ]
                self.assertIn("No Action Needed", hero_labels)
                self.assertIn(
                    "No pending driver, firmware, or configuration issues were detected.",
                    hero_labels,
                )
            finally:
                window.destroy()

    def test_graphics_page_diagnoses_secure_boot_block_unbound_and_allows_open_source_switch(self):
        from anduinos_driver_center.encryption import EncryptionState
        from anduinos_driver_center.recovery import RecoveryState

        ready_sb = self._ready_secure_boot()
        unready_sb = replace(ready_sb, enabled=True, enrolled=False, status=SecureBootStatus.ENABLED)
        audio_ok = AudioState(
            PackageState("firmware-sof-anduinos", True, "1"),
            PackageState("alsa-ucm-conf-anduinos", True, "1"),
            True, True, (), (),
        )
        printing_ok = PrintingState(True, True, (), (), None, (), (), (), ())
        xbox = XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False)
        dkms = DkmsState()
        recovery = RecoveryState(
            False, (), PackageState("anduinos-recovery-env", False, None), None, False, False
        )
        options = (
            DriverOption("nvidia-driver-595-open", "distro non-free recommended", recommended=True, installed=True),
            DriverOption("xserver-xorg-video-nouveau", "distro free builtin", free=True, builtin=True),
        )

        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app.ComputerPage, "reload"), \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application, has_pro_entitlement=False)
            try:
                # 1. Secure-Boot-blocked NVIDIA must show Support needs attention (NOT Reboot Required),
                #    show a single Secure Boot banner, AND still allow switching to built-in open source!
                blocked_device = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:01:00.0",
                    "NVIDIA Corporation",
                    "GA107 [GeForce RTX 3050 6GB]",
                    active_driver=None,
                    driver_state_known=True,
                    active_driver_healthy=False,
                    active_driver_error="NVIDIA kernel module is blocked by Secure Boot",
                    nvidia_module_available=True,
                    nvidia_load_issue="secure-boot-blocked",
                    options=options,
                )
                home = window._home_page(
                    GraphicsScan(devices=(blocked_device,)),
                    unready_sb, xbox, audio_ok, printing_ok, dkms, recovery, EncryptionState(),
                )
                labels = [w.get_label() for w in descendants(home) if isinstance(w, Gtk.Label)]
                self.assertIn("Support needs attention", labels)
                self.assertIn("NVIDIA kernel module is blocked by Secure Boot", labels)
                self.assertNotIn("Reboot Required", labels)

                gpu_page = window._graphics_page(blocked_device, unready_sb)
                banners = [w for w in descendants(gpu_page) if isinstance(w, Adw.Banner)]
                self.assertEqual(len(banners), 1)
                self.assertEqual(banners[0].get_button_label(), "Secure Boot")
                self.assertIn("Blocked", banners[0].get_title())
                with patch.object(window, "_select_page") as select_page:
                    banners[0].emit("button-clicked")
                    select_page.assert_called_once_with("secure-boot")

                # Built-in open-source option stays selectable and enables Apply Changes even when Secure Boot is unready.
                apply_btn = next(
                    w for w in descendants(gpu_page)
                    if isinstance(w, Gtk.Button) and w.get_label() == "Apply Changes"
                )
                self.assertFalse(apply_btn.get_sensitive())
                nouveau_row = next(
                    w for w in descendants(gpu_page)
                    if isinstance(w, app.Adw.ActionRow) and w.get_title() == "xserver-xorg-video-nouveau"
                )
                nouveau_radio = next(
                    w for w in descendants(nouveau_row) if isinstance(w, Gtk.CheckButton)
                )
                nouveau_radio.set_active(True)
                self.assertTrue(apply_btn.get_sensitive())
                with patch.object(window, "_run_action") as run_action:
                    apply_btn.emit("clicked")
                run_action.assert_called_once()
                self.assertEqual(run_action.call_args.args[1], ["install", "xserver-xorg-video-nouveau"])

                # 2. Unbound NVIDIA when Secure Boot is unready offers Switch to Open Source directly.
                unbound_device = replace(
                    blocked_device,
                    nvidia_load_issue="unbound-driver",
                    active_driver_error="NVIDIA driver is installed, but no kernel driver is bound to this device",
                )
                unbound_page = window._graphics_page(unbound_device, unready_sb)
                unbound_banners = [w for w in descendants(unbound_page) if isinstance(w, Adw.Banner)]
                switch_banner = next(b for b in unbound_banners if b.get_button_label() == "Switch to Open Source")
                self.assertIn("Not loaded", switch_banner.get_title())
                with patch.object(window, "_run_action") as run_action:
                    switch_banner.emit("button-clicked")
                run_action.assert_called_once()
                self.assertEqual(run_action.call_args.args[1], ["install", "xserver-xorg-video-nouveau"])

                # 3. Unbound NVIDIA when Secure Boot is ready offers Repair & Reinstall.
                unbound_ready_page = window._graphics_page(unbound_device, ready_sb)
                repair_banner = next(
                    b for b in descendants(unbound_ready_page)
                    if isinstance(b, Adw.Banner) and b.get_button_label() == "Repair & Reinstall"
                )
                with patch.object(window, "_run_action") as run_action:
                    repair_banner.emit("button-clicked")
                run_action.assert_called_once()
                self.assertEqual(run_action.call_args.args[1], ["repair-nvidia", "nvidia-driver-595-open"])

                # 4. Immediately after purging NVIDIA before reboot (nvidia still in RAM, packages removed):
                #    Home and Graphics page calmly show Reboot Required, NOT a fake driver error!
                post_purge = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:01:00.0",
                    "NVIDIA Corporation",
                    "GA107 [GeForce RTX 3050 6GB]",
                    active_driver="nvidia",
                    driver_state_known=True,
                    active_driver_healthy=True,
                    restart_required=True,
                    nvidia_module_available=False,
                    options=(
                        DriverOption("nvidia-driver-595-open", "distro non-free recommended", recommended=True, installed=False),
                        DriverOption("xserver-xorg-video-nouveau", "distro free builtin", free=True, builtin=True),
                    ),
                )
                home_post_purge = window._home_page(
                    GraphicsScan(devices=(post_purge,)),
                    ready_sb, xbox, audio_ok, printing_ok, dkms, recovery, EncryptionState(),
                )
                post_labels = [w.get_label() for w in descendants(home_post_purge) if isinstance(w, Gtk.Label)]
                self.assertIn("Reboot Required", post_labels)
                self.assertNotIn("Support needs attention", post_labels)
                self.assertNotIn("Recommended", post_labels)

                post_page = window._graphics_page(post_purge, ready_sb)
                post_banners = [w for w in descendants(post_page) if isinstance(w, Adw.Banner)]
                self.assertEqual(len(post_banners), 1)
                self.assertIn("Restart required", post_banners[0].get_title())
            finally:
                window.destroy()

    def test_single_non_nvidia_device_uses_clean_state_card_and_coexists_with_intel_graphics(self):
        from anduinos_driver_center.core import DeviceKind
        from anduinos_driver_center.encryption import EncryptionState
        from anduinos_driver_center.intel_graphics import IntelDevice, IntelSnapshot

        ready_sb = self._ready_secure_boot()
        unready_sb = replace(ready_sb, enabled=True, enrolled=False, status=SecureBootStatus.ENABLED)
        audio_ok = AudioState(
            PackageState("firmware-sof-anduinos", True, "1"),
            PackageState("alsa-ucm-conf-anduinos", True, "1"),
            True, True, (), (),
        )
        printing_ok = PrintingState(True, True, (), (), None, (), (), (), ())
        xbox = XboxState(XboxStatus.NOT_INSTALLED, False, False, False, None, False)
        dkms = DkmsState()
        recovery = RecoveryState(
            False, (), PackageState("anduinos-recovery-env", False, None), None, False, False
        )
        intel_snap = IntelSnapshot(
            devices=(IntelDevice("0000:00:02.0", "46d4", "Intel Alder Lake-N", "i915", "", True),)
        )

        def descendants(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from descendants(child)
                child = child.get_next_sibling()

        with patch.object(app.DriverCenterWindow, "refresh"), \
             patch.object(app.FirmwareManager, "start"), \
             patch.object(app.ComputerPage, "reload"), \
             patch.object(app, "_", side_effect=lambda text: text):
            window = app.DriverCenterWindow(self.application, has_pro_entitlement=False)
            try:
                # 1. Intel Graphics + installed & active Intel IPU6 camera coexist cleanly.
                ipu6_active = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:00:05.0",
                    "Intel Corporation",
                    "",
                    modalias="pci:v00008086d0000462Esv00008086sd00007270bc04sc80i00",
                    active_driver="intel-ipu6",
                    driver_state_known=True,
                    active_driver_healthy=True,
                    options=(
                        DriverOption(
                            "intel-ipu6-dkms", "distro free",
                            free=True, installed=True, installed_version="0~git20260327", active=True,
                        ),
                    ),
                    kind=DeviceKind.CAMERA,
                )
                scan = GraphicsScan(devices=(ipu6_active,), intel=intel_snap)
                window._apply_scan(scan, ready_sb, xbox, dkms, audio_ok, printing_ok, recovery, EncryptionState())

                # Sidebar puts Intel Graphics before Intel Camera (IPU6) and uses graphics-0 page id.
                nav_names = []
                idx = 0
                while (row := window.device_list.get_row_at_index(idx)) is not None:
                    nav_names.append((row.page_name, row.page_title))
                    idx += 1
                intel_idx = next(i for i, (p, _t) in enumerate(nav_names) if p == "intel-graphics")
                cam_idx = next(i for i, (p, _t) in enumerate(nav_names) if p == "graphics-0")
                self.assertLess(intel_idx, cam_idx)
                self.assertEqual(nav_names[cam_idx][1], "Intel Camera (IPU6)")

                # Home card shows BOTH Intel Graphics and Intel Camera (IPU6), and Hero is No Action Needed.
                home = window.stack.get_child_by_name("home")
                home_labels = [w.get_label() for w in descendants(home) if isinstance(w, Gtk.Label)]
                self.assertIn("No Action Needed", home_labels)
                self.assertIn("Intel Graphics · Intel Camera (IPU6)", home_labels)

                # Active single-driver page has ZERO buttons and ZERO warning banners.
                cam_page = window.stack.get_child_by_name("graphics-0")
                self.assertEqual([w for w in descendants(cam_page) if isinstance(w, Gtk.Button)], [])
                self.assertEqual([w for w in descendants(cam_page) if isinstance(w, Adw.Banner)], [])

                # 2. Uninstalled IPU6 (SB ready) offers single Install Driver button -> ["install", "intel-ipu6-dkms"].
                ipu6_uninstalled = replace(
                    ipu6_active,
                    options=(DriverOption("intel-ipu6-dkms", "distro free", free=True, installed=False),),
                )
                page_uninstalled = window._single_driver_page(ipu6_uninstalled, ready_sb)
                install_btn = next(
                    w for w in descendants(page_uninstalled)
                    if isinstance(w, Gtk.Button) and w.get_label() == "Install Driver"
                )
                with patch.object(window, "_run_action") as run_action:
                    install_btn.emit("clicked")
                run_action.assert_called_once_with(install_btn, ["install", "intel-ipu6-dkms"])

                # 3. Uninstalled IPU6 (SB unready) shows Secure Boot banner and hides Install Driver.
                page_sb_blocked = window._single_driver_page(ipu6_uninstalled, unready_sb)
                self.assertEqual(
                    [w for w in descendants(page_sb_blocked) if isinstance(w, Gtk.Button) and w.get_label() == "Install Driver"],
                    [],
                )
                sb_banners = [w for w in descendants(page_sb_blocked) if isinstance(w, Adw.Banner)]
                self.assertEqual(len(sb_banners), 1)
                self.assertEqual(sb_banners[0].get_button_label(), "Secure Boot")

                # 4. Installed IPU6 with missing DKMS module offers Repair & Reinstall directly on Kernel module row.
                ipu6_missing_dkms = replace(
                    ipu6_active,
                    active_driver_healthy=False,
                    missing_module="intel-ipu6-psys",
                    options=(replace(ipu6_active.options[0], active=False),),
                )
                page_broken = window._single_driver_page(ipu6_missing_dkms, ready_sb)
                repair_btns = [
                    w for w in descendants(page_broken)
                    if isinstance(w, Gtk.Button) and w.get_label() == "Repair & Reinstall"
                ]
                self.assertEqual(len(repair_btns), 1)
                self.assertEqual([w for w in descendants(page_broken) if isinstance(w, Adw.Banner)], [])
                with patch.object(window, "_run_action") as run_action:
                    repair_btns[0].emit("clicked")
                run_action.assert_called_once()
                self.assertEqual(run_action.call_args.args[1], ["install", "intel-ipu6-dkms"])

                # 5. Userspace DMI OEM package with SB unready is NOT blocked and hides Kernel module row.
                lenovo_dmi = HardwareDevice(
                    "/sys/devices/virtual/dmi/id",
                    "LENOVO",
                    "ThinkPad X1 Carbon Gen 12",
                    modalias="dmi:bvnLENOVO:bvrN3AET:pvrThinkPadX1",
                    active_driver=None,
                    driver_state_known=True,
                    active_driver_healthy=True,
                    options=(
                        DriverOption(
                            "lenovo-cfgservice", "distro free",
                            free=True, installed=False, requires_secure_boot=False,
                        ),
                    ),
                    kind=DeviceKind.SYSTEM,
                )
                dmi_page = window._single_driver_page(lenovo_dmi, unready_sb)
                self.assertEqual([w for w in descendants(dmi_page) if isinstance(w, Adw.Banner)], [])
                dmi_rows = [w.get_title() for w in descendants(dmi_page) if isinstance(w, Adw.ActionRow)]
                self.assertEqual(dmi_rows, ["Driver package"])
                dmi_btn = next(
                    w for w in descendants(dmi_page)
                    if isinstance(w, Gtk.Button) and w.get_label() == "Install Driver"
                )
                with patch.object(window, "_run_action") as run_action:
                    dmi_btn.emit("clicked")
                run_action.assert_called_once_with(dmi_btn, ["install", "lenovo-cfgservice"])

                # 6. Multi-option uninstalled non-recommended device NEVER hides options in Advanced expander.
                multi_non_nv = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:02:00.0",
                    "Broadcom Inc.",
                    "BCM4360",
                    modalias="pci:v000014E4d000043A0bc02sc80i00",
                    active_driver="bcma-pci-bridge",
                    driver_state_known=True,
                    active_driver_healthy=True,
                    options=(
                        DriverOption("bcmwl-kernel-source", "distro non-free", installed=False),
                        DriverOption("broadcom-sta-dkms", "distro non-free", installed=False),
                    ),
                    kind=DeviceKind.WIRELESS,
                )
                multi_page = window._graphics_page(multi_non_nv, ready_sb)
                action_titles = [w.get_title() for w in descendants(multi_page) if isinstance(w, Adw.ActionRow)]
                self.assertIn("bcmwl-kernel-source", action_titles)
                self.assertIn("broadcom-sta-dkms", action_titles)
                self.assertEqual([w for w in descendants(multi_page) if isinstance(w, Adw.ExpanderRow)], [])
                # No dead warning banner when neither option is installed and device is healthy.
                self.assertEqual([w for w in descendants(multi_page) if isinstance(w, Adw.Banner)], [])

                # 7. Multi-package DMI OEM device (e.g. ThinkPad lenovo-cfgservice + lenovo-fccunlock):
                #    renders independent state rows with ZERO warning banner when both or one is installed.
                thinkpad_dmi = HardwareDevice(
                    "/sys/devices/virtual/dmi/id",
                    "LENOVO",
                    "ThinkPad X1 Carbon Gen 12",
                    modalias="dmi:bvnLENOVO:bvrN3AET:pvrThinkPadX1",
                    active_driver=None,
                    driver_state_known=True,
                    active_driver_healthy=True,
                    options=(
                        DriverOption("lenovo-cfgservice", "distro free", free=True, installed=True, active=True, requires_secure_boot=False),
                        DriverOption("lenovo-fccunlock", "distro free", free=True, installed=False, active=False, requires_secure_boot=False),
                    ),
                    kind=DeviceKind.SYSTEM,
                )
                window._apply_scan(
                    GraphicsScan(devices=(thinkpad_dmi,), intel=intel_snap),
                    unready_sb, xbox, dkms, audio_ok, printing_ok, recovery, EncryptionState(),
                )
                tp_page = window.stack.get_child_by_name("graphics-0")
                self.assertEqual([w for w in descendants(tp_page) if isinstance(w, Adw.Banner)], [])
                self.assertEqual(
                    [w.get_title() for w in descendants(tp_page) if isinstance(w, Adw.ActionRow)],
                    ["lenovo-cfgservice", "lenovo-fccunlock"],
                )
                tp_btns = [w for w in descendants(tp_page) if isinstance(w, Gtk.Button) and w.get_label() == "Install Driver"]
                self.assertEqual(len(tp_btns), 1)
                with patch.object(window, "_run_action") as run_action:
                    tp_btns[0].emit("clicked")
                run_action.assert_called_once_with(tp_btns[0], ["install", "lenovo-fccunlock"])

                # 8. Uninstalled Broadcom Wi-Fi with no bound kernel driver shows ONLY ONE Install Driver button.
                bcm_unbound = HardwareDevice(
                    "/sys/devices/pci0000:00/0000:02:00.0",
                    "Broadcom Inc.",
                    "BCM4360",
                    modalias="pci:v000014E4d000043A0bc02sc80i00",
                    active_driver=None,
                    driver_state_known=True,
                    active_driver_healthy=False,
                    active_driver_error="No kernel driver is bound to this device",
                    options=(DriverOption("bcmwl-kernel-source", "distro non-free", installed=False),),
                    kind=DeviceKind.WIRELESS,
                )
                bcm_page = window._single_driver_page(bcm_unbound, ready_sb)
                bcm_btns = [w.get_label() for w in descendants(bcm_page) if isinstance(w, Gtk.Button)]
                self.assertEqual(bcm_btns, ["Install Driver"])

                # 9. Installed IPU6 with missing DKMS module AND unready Secure Boot shows ONLY ONE Secure Boot button.
                broken_sb_page = window._single_driver_page(ipu6_missing_dkms, unready_sb)
                self.assertEqual([w for w in descendants(broken_sb_page) if isinstance(w, Adw.Banner)], [])
                sb_row_btns = [w.get_label() for w in descendants(broken_sb_page) if isinstance(w, Gtk.Button)]
                self.assertEqual(sb_row_btns, ["Secure Boot"])
            finally:
                window.destroy()
