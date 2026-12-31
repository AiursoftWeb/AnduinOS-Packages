"""Exercise real GTK shrinking controls, with no device or Polkit access."""

import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

import pages
from gi.repository import Adw, Gdk, Gtk
from installer_core.model import Architecture, Firmware, SecureBoot
from installer_core.probe import PlatformProbe
from installer_core.storage_inventory import StorageInventory
from installer_core.storage_ui import build_storage_workflow
from installer_core.ext4_resize import inspect_ext4_resize
from test_ext4_resize import readonly_run
from test_esp_storage_page import descendants, dispatch_refresh
from test_frontend import state
from test_manual_layout import manual_disk, selection


class DiskEncryptionPageTests(unittest.TestCase):
    def test_free_session_hides_pro_controls_and_displays_chinese_message(self):
        disk = manual_disk()
        manual_sel = replace(selection(), new_partitions=selection().new_partitions[:1])
        for mode_updates in (
            {"storage_mode": "erase-disk"},
            {"storage_mode": "manual", "manual_storage_selection_model": manual_sel,
             "disk": disk.identity.path, "disk_size_bytes": disk.identity.expected_size_bytes},
        ):
            with self.subTest(mode_updates=mode_updates):
                shared = state()
                shared.update(lang="zh_CN", development_mode=False,
                              has_pro_entitlement=False,
                              _platform_probe_result=PlatformProbe(
                                  Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED))
                shared.update(mode_updates)
                with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
                    page = pages.build_disk_layout_page(shared, Mock())
                widgets = list(descendants(page))
                self.assertFalse(any(w.has_css_class("installer-hero") for w in widgets))
                self.assertTrue(any(w.has_css_class("installer-page-header") for w in widgets))
                self.assertTrue(any(
                    isinstance(w, Gtk.Label) and w.has_css_class("installer-page-header-title")
                    and w.get_text() == "配置存储和交换空间"
                    for w in widgets
                ))
                self.assertFalse(any(isinstance(w, Adw.PasswordEntryRow) for w in widgets))
                self.assertFalse(any(isinstance(w, Gtk.CheckButton) for w in widgets))
                self.assertFalse(shared["include_recovery"])
                self.assertFalse(any(isinstance(w, Gtk.LinkButton) for w in widgets))
        self.assertEqual(pages._manual_role_choices("en_US"), ["ESP", "Root"])

    def test_unencrypted_next_requires_confirmation_and_encrypted_next_does_not(self):
        for filesystem in ("btrfs", "ext4"):
            with self.subTest(filesystem=filesystem):
                shared = state()
                shared.update(
                    development_mode=True, has_pro_entitlement=True, filesystem=filesystem,
                    _platform_probe_result=PlatformProbe(
                        Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED),
                )
                window = Gtk.Window()
                self.addCleanup(window.destroy)
                nav = Mock()
                nav.get_root.return_value = window
                with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3), \
                        patch("pages.build_user_page", return_value=Adw.NavigationPage()):
                    page = pages.build_disk_layout_page(shared, nav)
                    window.set_child(page)
                    window.present()
                    dispatch_refresh()
                    widgets = list(descendants(page))
                    footer = next(w for w in widgets if w.has_css_class("wizard-navigation"))

                    # Cancelling does not acknowledge future attempts to proceed.
                    for response in ("cancel", "continue"):
                        footer.next_button.emit("clicked")
                        dispatch_refresh()
                        dialog = next(w for w in Gtk.Window.get_toplevels()
                                      if isinstance(w, Adw.MessageDialog) and w.get_visible())
                        self.addCleanup(dialog.destroy)
                        nav.push.assert_not_called()
                        self.assertEqual(dialog.get_default_response(), "cancel")
                        self.assertEqual(dialog.get_close_response(), "cancel")
                        self.assertEqual(dialog.get_response_label("continue"), "Continue")
                        self.assertEqual(dialog.get_response_appearance("continue"),
                                         Adw.ResponseAppearance.DESTRUCTIVE)
                        self.assertIn("physical access", dialog.get_body())
                        dialog.response(response)
                        dispatch_refresh()
                        if response == "cancel":
                            nav.push.assert_not_called()
                        else:
                            nav.push.assert_called_once()
                        dialog.destroy()

                    nav.push.reset_mock()
                    entries = [w for w in widgets if isinstance(w, Adw.PasswordEntryRow)]
                    entries[0].set_text("example-disk-password")
                    entries[1].set_text("example-disk-password")
                    next(w for w in widgets if isinstance(w, Gtk.CheckButton)).set_active(True)
                    footer.next_button.emit("clicked")
                    nav.push.assert_called_once()
                    self.assertFalse(any(isinstance(w, Adw.MessageDialog) and w.get_visible()
                                         for w in Gtk.Window.get_toplevels()))
                window.destroy()

    def test_native_vm_preview_exposes_credentials_without_development_mode(self):
        shared = state()
        shared.update(
            development_mode=False,
            has_pro_entitlement=True,
            _encryption_preview=True,
            _platform_probe_result=PlatformProbe(
                Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
            ),
        )
        with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
            page = pages.build_disk_layout_page(shared, Mock())

        entries = [
            widget for widget in descendants(page)
            if isinstance(widget, Adw.PasswordEntryRow)
        ]
        self.assertEqual(len(entries), 2)

    def test_blank_mismatch_and_saved_key_control_continuation_for_both_filesystems(self):
        from frontend import clear_disk_credentials
        for filesystem in ("btrfs", "ext4"):
            with self.subTest(filesystem=filesystem):
                shared = state()
                shared.update(development_mode=True, has_pro_entitlement=True, filesystem=filesystem,
                    swap_size_mib=4096, _platform_probe_result=PlatformProbe(
                        Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED))
                with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
                    page = pages.build_disk_layout_page(shared, Mock())
                    widgets = list(descendants(page))
                    entries = [w for w in widgets if isinstance(w, Adw.PasswordEntryRow)]
                    saved = next(w for w in widgets if isinstance(w, Gtk.CheckButton))
                    swap = next(w for w in widgets if isinstance(w, Adw.SwitchRow))
                    footer = next(w for w in widgets if w.has_css_class("wizard-navigation"))
                    self.assertTrue(footer.next_button.get_sensitive())
                    entries[0].set_text("example-disk-password")
                    entries[1].set_text("does-not-match")
                    self.assertFalse(footer.next_button.get_sensitive())
                    entries[1].set_text("example-disk-password")
                    self.assertFalse(footer.next_button.get_sensitive())
                    self.assertEqual(len(shared["disk_recovery_key"]), 48)
                    saved.set_active(True)
                    self.assertTrue(footer.next_button.get_sensitive())
                    swap.set_active(False)
                    self.assertEqual(shared["swap_encryption"], "plain")
                    self.assertTrue(any(isinstance(w, Gtk.Label) and w.get_visible()
                        and "without encryption" in w.get_text() for w in widgets))
                    clear_disk_credentials(shared)
                    self.assertTrue(all(not row.get_text() for row in entries))
                    self.assertFalse(saved.get_active())
                    self.assertEqual(shared["disk_recovery_key"], "")

    def test_german_unmappable_disk_password_blocks_next_and_names_character(self):
        shared = state()
        shared.update(
            development_mode=True,
            has_pro_entitlement=True,
            keyboard="de",
            keyboard_variant="",
            filesystem="btrfs",
            swap_size_mib=4096,
            _platform_probe_result=PlatformProbe(
                Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED,
            ),
        )
        with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
            page = pages.build_disk_layout_page(shared, Mock())
            widgets = list(descendants(page))
            entries = [w for w in widgets if isinstance(w, Adw.PasswordEntryRow)]
            saved = next(w for w in widgets if isinstance(w, Gtk.CheckButton))
            footer = next(w for w in widgets if w.has_css_class("wizard-navigation"))
            # Typing unmappable char in the first box alone surfaces immediately before mismatch.
            entries[0].set_text("Pass<")
            first_box_errors = [
                w.get_text() for w in widgets
                if isinstance(w, Gtk.Label) and w.get_visible() and w.has_css_class("error")
            ]
            self.assertTrue(any("<" in text and "keyboard layout" in text for text in first_box_errors), first_box_errors)
            self.assertFalse(footer.next_button.get_sensitive())
            entries[0].set_text("Pass<Word>1")
            entries[1].set_text("Pass<Word>1")
            saved.set_active(True)
            self.assertFalse(footer.next_button.get_sensitive())
            error_labels = [
                w.get_text() for w in widgets
                if isinstance(w, Gtk.Label) and w.get_visible() and w.has_css_class("error")
            ]
            self.assertTrue(any("< >" in text for text in error_labels), error_labels)
            entries[0].set_text("Yolo-Zebra1!")
            entries[1].set_text("Yolo-Zebra1!")
            self.assertTrue(footer.next_button.get_sensitive())

    def test_non_pro_and_bios_hide_encryption_controls_while_pro_manual_exposes_them(self):
        for updates in (
            {"has_pro_entitlement": False},
            {"has_pro_entitlement": True, "_platform_probe_result": PlatformProbe(
                Architecture.AMD64, Firmware.BIOS, SecureBoot.DISABLED)},
        ):
            with self.subTest(updates=updates):
                shared = state()
                shared.update(development_mode=True, _platform_probe_result=PlatformProbe(
                    Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED))
                shared.update(updates)
                with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
                    page = pages.build_disk_layout_page(shared, Mock())
                widgets = list(descendants(page))
                self.assertFalse(any(isinstance(w, Adw.PasswordEntryRow)
                                     for w in widgets))
                bios_notice = [
                    w for w in widgets
                    if isinstance(w, Adw.ActionRow)
                    and w.get_title() == "Disk encryption requires UEFI boot"
                ]
                if updates.get("has_pro_entitlement"):
                    self.assertEqual(len(bios_notice), 1)
                    self.assertIn("Legacy BIOS (CSM)", bios_notice[0].get_subtitle())
                    self.assertFalse(bios_notice[0].get_activatable())
                else:
                    self.assertEqual(bios_notice, [])

        disk = manual_disk()
        manual_sel = replace(selection(), new_partitions=selection().new_partitions[:1])
        for filesystem in ("btrfs", "ext4"):
            with self.subTest(manual_pro_filesystem=filesystem):
                shared = state()
                shared.update(
                    development_mode=True,
                    has_pro_entitlement=True,
                    storage_mode="manual",
                    filesystem=filesystem,
                    disk=disk.identity.path,
                    disk_size_bytes=disk.identity.expected_size_bytes,
                    manual_storage_selection_model=manual_sel,
                    _platform_probe_result=PlatformProbe(
                        Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
                    ),
                )
                with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
                    page = pages.build_disk_layout_page(shared, Mock())
                widgets = list(descendants(page))
                self.assertEqual(
                    sum(isinstance(w, Adw.PasswordEntryRow) for w in widgets), 2
                )
                self.assertEqual(
                    any(isinstance(w, Adw.ComboRow) and w.get_title() == "Btrfs file compression" for w in widgets),
                    filesystem == "btrfs",
                )
                self.assertTrue(shared["include_recovery"])
                re_row = next(
                    w for w in widgets
                    if isinstance(w, Adw.ActionRow)
                    and w.get_title() == "Create emergency recovery environment (RE)"
                )
                re_check = re_row.get_activatable_widget()
                self.assertTrue(re_check.get_active())
                re_check.set_active(False)
                self.assertFalse(shared["include_recovery"])
                re_check.set_active(True)
                self.assertTrue(shared["include_recovery"])

    def test_pro_bios_shows_localized_uefi_notice_and_proceeds_without_unencrypted_warning(self):
        shared = state()
        shared.update(
            lang="zh_CN",
            development_mode=False,
            has_pro_entitlement=True,
            _platform_probe_result=PlatformProbe(
                Architecture.AMD64, Firmware.BIOS, SecureBoot.NOT_APPLICABLE
            ),
        )
        nav = Mock()
        with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3), \
                patch("pages.build_user_page", return_value=Adw.NavigationPage()):
            page = pages.build_disk_layout_page(shared, nav)
            widgets = list(descendants(page))
            self.assertFalse(any(isinstance(w, Adw.PasswordEntryRow) for w in widgets))
            notice = next(
                w for w in widgets
                if isinstance(w, Adw.ActionRow)
                and w.get_title() == "磁盘加密需要 UEFI 启动"
            )
            self.assertIn("BIOS (CSM)", notice.get_subtitle())
            footer = next(w for w in widgets if w.has_css_class("wizard-navigation"))
            footer.next_button.emit("clicked")
            nav.push.assert_called_once()

    def test_manual_minimal_6gib_root_recovers_when_pro_unchecks_recovery(self):
        from installer_core.manual_layout import HARD_MINIMUM_ROOT_MIB, ManualPartitionRequest, ManualPartitionRole
        disk = manual_disk()
        small_sel = replace(
            selection(),
            new_partitions=(ManualPartitionRequest(ManualPartitionRole.ROOT, 81 * 1024, 81 * 1024 + HARD_MINIMUM_ROOT_MIB),),
        )
        shared = state()
        shared.update(
            development_mode=True,
            has_pro_entitlement=True,
            storage_mode="manual",
            filesystem="btrfs",
            disk=disk.identity.path,
            disk_size_bytes=disk.identity.expected_size_bytes,
            manual_storage_selection_model=small_sel,
            _platform_probe_result=PlatformProbe(
                Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED
            ),
        )
        with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
            page = pages.build_disk_layout_page(shared, Mock())
        widgets = list(descendants(page))
        footer = next(w for w in widgets if w.has_css_class("wizard-navigation"))
        # 6 GiB Root + 256 MiB RE cannot fit -> Next disabled until RE is unchecked.
        self.assertFalse(footer.next_button.get_sensitive())
        re_row = next(
            w for w in widgets
            if isinstance(w, Adw.ActionRow)
            and w.get_title() == "Create emergency recovery environment (RE)"
        )
        re_row.get_activatable_widget().set_active(False)
        self.assertTrue(footer.next_button.get_sensitive())
        self.assertEqual(shared["swap_size_mib"], 0)

    def test_encrypted_summary_shows_policy_without_credentials(self):
        shared = state()
        shared.update(development_mode=True, has_pro_entitlement=True, include_recovery=True,
            disk_password="example-disk-password",
            disk_password_confirmation="example-disk-password",
            disk_recovery_key="bcdefghjknprstuv" * 3, disk_recovery_key_saved=True,
            swap_size_mib=4096, _platform_probe_result=PlatformProbe(
                Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED))
        with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
            page = pages.build_summary_page(shared, Mock())
        text = "\n".join(w.get_text() for w in descendants(page) if isinstance(w, Gtk.Label))
        self.assertIn("LUKS2", text)
        self.assertIn("Emergency recovery key saved", text)
        self.assertIn("Emergency recovery environment", text)
        self.assertIn("crypto_LUKS", text)
        self.assertNotIn(shared["disk_password"], text)
        self.assertNotIn(shared["disk_recovery_key"], text)

    def test_manual_encrypted_summary_shows_carved_swap_re_and_mapper(self):
        from installer_core.storage_ui import build_manual_storage_preview
        disk = manual_disk()
        platform = PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.ENABLED)
        workflow = build_storage_workflow(
            StorageInventory((disk,), "e" * 64),
            platform,
            physical_memory_probe=lambda: 8 * 1024**3,
        )
        base_sel = replace(selection(), new_partitions=selection().new_partitions[:1])
        preview = build_manual_storage_preview(workflow, base_sel)
        shared = state()
        shared.update(
            development_mode=True,
            has_pro_entitlement=True,
            storage_mode="manual",
            filesystem="btrfs",
            disk=disk.identity.path,
            disk_size_bytes=disk.identity.expected_size_bytes,
            manual_storage_preview_model=preview,
            _manual_storage_workflow_model=workflow,
            include_recovery=True,
            swap_size_mib=4096,
            disk_password="example-disk-password",
            disk_password_confirmation="example-disk-password",
            disk_recovery_key="bcdefghjknprstuv" * 3,
            disk_recovery_key_saved=True,
            _platform_probe_result=platform,
        )
        with patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
            page = pages.build_summary_page(shared, Mock())
        text = "\n".join(w.get_text() for w in descendants(page) if isinstance(w, Gtk.Label))
        self.assertIn("LUKS2", text)
        self.assertIn("/dev/mapper/anduinos-install-root", text)
        self.assertIn("/dev/mapper/anduinos-install-swap", text)
        self.assertIn("recovery", text)
        self.assertIn("Emergency recovery key saved", text)
        self.assertNotIn(shared["disk_password"], text)
        self.assertNotIn(shared["disk_recovery_key"], text)


class Ext4StoragePageTests(unittest.TestCase):
    def test_ext4_requires_backup_ack_and_only_records_a_plan_then_can_undo(self):
        self.addCleanup(dispatch_refresh)
        disk = manual_disk()
        workflow = build_storage_workflow(StorageInventory((disk,), "e" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3)
        shared = state()
        shared.update(disk_stable_id=disk.identity.stable_id,
            disk_topology_digest=disk.topology_digest,
            disk_size_bytes=disk.identity.expected_size_bytes,
            manual_storage_selection_model=selection())
        requests, resize_requests = Mock(), Mock()
        window = Gtk.Window(default_width=1200, default_height=1000)
        self.addCleanup(window.destroy)
        nav = Mock()
        nav.get_root.return_value = window
        def current_dialog():
            instance = next(w for w in Gtk.Window.get_toplevels()
                            if isinstance(w, Adw.MessageDialog) and w.get_visible())
            self.addCleanup(instance.destroy)
            return instance
        partition = disk.partitions[1]
        inspection = inspect_ext4_resize(partition.identity.path,
            partition.identity.size_bytes, run=readonly_run)
        with patch("pages.LatestBackgroundRequest", side_effect=(requests, resize_requests)), \
                patch("pages.bind_storage_target", return_value=False), \
                patch("pages.probe_partition_resize", return_value=inspection) as probe:
            page = pages.build_advanced_storage_page(shared, nav)
            window.set_child(page)
            window.present()
            dispatch_refresh()
            requests.start.call_args.args[1](workflow, None)
            dispatch_refresh()
            self.assertEqual(sum(isinstance(w, Gtk.Button) and w.get_label() == "Change Size"
                                 for w in descendants(page)), 1)
            button = next(w for w in descendants(page)
                          if isinstance(w, Gtk.Button) and w.get_label() == "Change Size")
            button.emit("clicked")
            worker, complete = resize_requests.start.call_args.args
            complete(worker(), None)
            dispatch_refresh()
            probe.assert_called_once_with(partition.identity.path, filesystem="ext4",
                development_mode=False, current_size_bytes=partition.identity.size_bytes)
            popup = current_dialog()
            self.assertFalse(popup.get_response_enabled("apply"))
            self.assertEqual(shared["manual_storage_selection_model"].resized_partitions, ())
            form = popup.get_extra_child()
            labels = [w.get_text() for w in descendants(form) if isinstance(w, Gtk.Label)]
            self.assertTrue(any("estimate" in text for text in labels))
            self.assertFalse(any("Windows" in text for text in labels))
            next(w for w in descendants(form) if isinstance(w, Gtk.SpinButton)).set_value(40 * 1024)
            ack = next(w for w in descendants(form) if isinstance(w, Gtk.CheckButton))
            ack.set_active(True)
            self.assertTrue(popup.get_response_enabled("apply"))
            popup.response("apply")
            popup.destroy()
            dispatch_refresh()
            planned = shared["manual_storage_selection_model"].resized_partitions
            self.assertEqual(len(planned), 1)
            self.assertEqual(planned[0].target_size_mib, 40 * 1024)
            button = next(w for w in descendants(page)
                          if isinstance(w, Gtk.Button) and w.get_label() == "Change Size")
            button.emit("clicked")
            worker, complete = resize_requests.start.call_args.args
            complete(worker(), None)
            dispatch_refresh()
            popup = current_dialog()
            popup.response("remove")
            popup.destroy()
            dispatch_refresh()
            self.assertEqual(shared["manual_storage_selection_model"].resized_partitions, ())

    def test_btrfs_has_no_shrink_action_and_explains_why(self):
        self.addCleanup(dispatch_refresh)
        original = manual_disk()
        disk = replace(original, partitions=(original.partitions[0],
            replace(original.partitions[1], filesystem_type="btrfs")))
        workflow = build_storage_workflow(StorageInventory((disk,), "e" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3)
        request = Mock()
        shared = state()
        shared.update(disk_stable_id=disk.identity.stable_id,
            disk_size_bytes=disk.identity.expected_size_bytes,
            disk_topology_digest=disk.topology_digest,
            manual_storage_selection_model=selection())
        with patch("pages.LatestBackgroundRequest", return_value=request), \
                patch("pages.bind_storage_target", return_value=False):
            page = pages.build_advanced_storage_page(shared, Mock())
            window = Gtk.Window()
            self.addCleanup(window.destroy)
            window.set_child(page)
            window.present()
            dispatch_refresh()
            request.start.call_args.args[1](workflow, None)
            dispatch_refresh()
            self.assertFalse(any(isinstance(w, Gtk.Button) and w.get_label() == "Change Size"
                                 for w in descendants(page)))
            widgets = list(descendants(page))
            self.assertFalse(any(w.has_css_class("installer-hero") for w in widgets))
            self.assertTrue(any(w.has_css_class("installer-page-header") for w in widgets))
            self.assertTrue(any(
                isinstance(w, Gtk.Label) and w.has_css_class("installer-page-header-title")
                and w.get_text() == "Advanced: Manual Partitioning"
                for w in widgets
            ))
            self.assertTrue(any(isinstance(w, Gtk.Label) and "Btrfs shrinking is not supported" in w.get_text()
                                for w in widgets))

    def test_resize_spin_guards_against_space_and_blank_focus_out_clamp(self):
        self.addCleanup(dispatch_refresh)
        disk = manual_disk()
        workflow = build_storage_workflow(StorageInventory((disk,), "e" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3)
        shared = state()
        shared.update(disk_stable_id=disk.identity.stable_id,
            disk_topology_digest=disk.topology_digest,
            disk_size_bytes=disk.identity.expected_size_bytes,
            manual_storage_selection_model=selection())
        requests, resize_requests = Mock(), Mock()
        window = Gtk.Window(default_width=1200, default_height=1000)
        self.addCleanup(window.destroy)
        nav = Mock()
        nav.get_root.return_value = window

        def current_dialog():
            instance = next(w for w in Gtk.Window.get_toplevels()
                            if isinstance(w, Adw.MessageDialog) and w.get_visible())
            self.addCleanup(instance.destroy)
            return instance

        partition = disk.partitions[1]
        inspection = inspect_ext4_resize(partition.identity.path,
            partition.identity.size_bytes, run=readonly_run)
        with patch("pages.LatestBackgroundRequest", side_effect=(requests, resize_requests)), \
                patch("pages.bind_storage_target", return_value=False), \
                patch("pages.probe_partition_resize", return_value=inspection):
            page = pages.build_advanced_storage_page(shared, nav)
            window.set_child(page)
            window.present()
            dispatch_refresh()
            requests.start.call_args.args[1](workflow, None)
            dispatch_refresh()

            # Verify manual partition creator spinbuttons (including Start MiB
            # inside the advanced expander) reject blank clamp.
            for exp in descendants(page):
                if isinstance(exp, Gtk.Expander):
                    exp.set_expanded(True)
            dispatch_refresh()
            creator_spins = [w for w in descendants(page) if isinstance(w, Gtk.SpinButton)]
            self.assertEqual(len(creator_spins), 2)
            for spin in creator_spins:
                self.assertTrue(spin.get_numeric())

            button = next(w for w in descendants(page)
                          if isinstance(w, Gtk.Button) and w.get_label() == "Change Size")
            button.emit("clicked")
            worker, complete = resize_requests.start.call_args.args
            complete(worker(), None)
            dispatch_refresh()

            popup = current_dialog()
            form = popup.get_extra_child()
            size_spin = next(w for w in descendants(form) if isinstance(w, Gtk.SpinButton))
            ack = next(w for w in descendants(form) if isinstance(w, Gtk.CheckButton))
            size_spin.set_value(40 * 1024)
            dispatch_refresh()

            # Key controller must block non-digit printable keys (Space, letters)
            # while allowing digits, navigation/editing keys, and Ctrl shortcuts.
            controllers = size_spin.observe_controllers()
            key_ctrl = next(
                controllers.get_item(i)
                for i in range(controllers.get_n_items())
                if isinstance(controllers.get_item(i), Gtk.EventControllerKey)
            )
            self.assertTrue(key_ctrl.emit("key-pressed", Gdk.KEY_space, 0, Gdk.ModifierType(0)))
            self.assertTrue(key_ctrl.emit("key-pressed", Gdk.KEY_a, 0, Gdk.ModifierType(0)))
            self.assertFalse(key_ctrl.emit("key-pressed", Gdk.KEY_3, 0, Gdk.ModifierType(0)))
            self.assertFalse(key_ctrl.emit("key-pressed", Gdk.KEY_KP_4, 0, Gdk.ModifierType(0)))
            self.assertFalse(key_ctrl.emit("key-pressed", Gdk.KEY_Tab, 0, Gdk.ModifierType(0)))
            self.assertFalse(key_ctrl.emit("key-pressed", Gdk.KEY_BackSpace, 0, Gdk.ModifierType(0)))
            self.assertFalse(key_ctrl.emit("key-pressed", Gdk.KEY_a, 0, Gdk.ModifierType.CONTROL_MASK))

            # Clearing the field and moving focus away must restore 40960 instead
            # of parsing "" as 0 and clamping to the filesystem minimum.
            size_spin.grab_focus()
            dispatch_refresh()
            size_spin.set_text("")
            ack.grab_focus()
            dispatch_refresh()
            self.assertEqual(size_spin.get_value_as_int(), 40 * 1024)
            self.assertEqual(size_spin.get_text(), str(40 * 1024))

            # Pressing Enter on blank text must also restore 40960.
            size_spin.grab_focus()
            dispatch_refresh()
            size_spin.set_text("")
            key_ctrl.emit("key-pressed", Gdk.KEY_Return, 0, Gdk.ModifierType(0))
            dispatch_refresh()
            self.assertEqual(size_spin.get_value_as_int(), 40 * 1024)
            self.assertEqual(size_spin.get_text(), str(40 * 1024))

            # Pressing Up/Down on blank text must restore 40960 before stepping.
            size_spin.set_text("")
            key_ctrl.emit("key-pressed", Gdk.KEY_Up, 0, Gdk.ModifierType(0))
            dispatch_refresh()
            self.assertEqual(size_spin.get_value_as_int(), 40 * 1024)
            self.assertEqual(size_spin.get_text(), str(40 * 1024))

            # Applying while the field is whitespace-only must still plan 40960.
            size_spin.set_text("   ")
            ack.set_active(True)
            popup.response("apply")
            popup.destroy()
            dispatch_refresh()
            planned = shared["manual_storage_selection_model"].resized_partitions
            self.assertEqual(len(planned), 1)
            self.assertEqual(planned[0].target_size_mib, 40 * 1024)

            # Valid numeric typing still updates the planned target cleanly.
            button = next(w for w in descendants(page)
                          if isinstance(w, Gtk.Button) and w.get_label() == "Change Size")
            button.emit("clicked")
            worker, complete = resize_requests.start.call_args.args
            complete(worker(), None)
            dispatch_refresh()
            popup = current_dialog()
            form = popup.get_extra_child()
            size_spin = next(w for w in descendants(form) if isinstance(w, Gtk.SpinButton))
            ack = next(w for w in descendants(form) if isinstance(w, Gtk.CheckButton))
            size_spin.grab_focus()
            dispatch_refresh()
            size_spin.set_text("30000")
            ack.grab_focus()
            dispatch_refresh()
            self.assertEqual(size_spin.get_value_as_int(), 30000)
            ack.set_active(True)
            popup.response("apply")
            popup.destroy()
            dispatch_refresh()
            planned = shared["manual_storage_selection_model"].resized_partitions
            self.assertEqual(len(planned), 1)
            self.assertEqual(planned[0].target_size_mib, 30000)

    def test_manual_creator_slider_human_size_collapsed_start_and_clean_copy(self):
        self.addCleanup(dispatch_refresh)
        disk = manual_disk()
        workflow = build_storage_workflow(
            StorageInventory((disk,), "e" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3,
        )
        request = Mock()
        shared = state()
        shared.update(
            disk_stable_id=disk.identity.stable_id,
            disk_size_bytes=disk.identity.expected_size_bytes,
            disk_topology_digest=disk.topology_digest,
            manual_storage_selection_model=selection(),
        )
        with patch("pages.LatestBackgroundRequest", return_value=request), \
                patch("pages.bind_storage_target", return_value=False):
            page = pages.build_advanced_storage_page(shared, Mock())
            window = Gtk.Window(default_width=1200, default_height=1000)
            self.addCleanup(window.destroy)
            window.set_child(page)
            window.present()
            dispatch_refresh()
            request.start.call_args.args[1](workflow, None)
            dispatch_refresh()

            widgets = list(descendants(page))
            labels = [w.get_text() for w in widgets if isinstance(w, Gtk.Label)]
            # Non-Btrfs disk should show the reassuring subtitle, not Btrfs warning.
            self.assertTrue(any("Customize partitions below" in text for text in labels))
            self.assertFalse(any("Btrfs shrinking is not supported" in text for text in labels))

            # Start (MiB) is tucked inside a collapsed Gtk.Expander.
            expander = next(w for w in widgets if isinstance(w, Gtk.Expander))
            self.assertEqual(expander.get_label(), "Exact start position (advanced)")
            self.assertFalse(expander.get_expanded())

            # Size slider syncs with SpinButton and updates human-readable preview.
            scale = next(w for w in widgets if isinstance(w, Gtk.Scale))
            size_spin = next(w for w in widgets if isinstance(w, Gtk.SpinButton))
            target_mib = size_spin.get_value_as_int() - 1024
            scale.set_value(target_mib)
            dispatch_refresh()
            self.assertEqual(size_spin.get_value_as_int(), target_mib)
            labels_after = [w.get_text() for w in descendants(page) if isinstance(w, Gtk.Label)]
            self.assertTrue(any(text.startswith("≈ ") for text in labels_after))

            # Valid layout shows user-facing copy (no 'privileged executor').
            status_labels = [w.get_text() for w in descendants(page) if isinstance(w, Gtk.Label)]
            self.assertTrue(any(
                "Only the listed changes will be applied when installation begins." in text
                for text in status_labels
            ))
            self.assertFalse(any("privileged executor" in text for text in status_labels))
