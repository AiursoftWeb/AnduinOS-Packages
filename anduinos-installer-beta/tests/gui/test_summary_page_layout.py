"""Long disk identities must not push installation controls off screen."""

import time
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

import pages
from gi.repository import Adw, GLib, Gtk

from ui import load_visual_style


def _descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _descendants(child)
        child = child.get_next_sibling()


def _settle():
    deadline = time.monotonic() + 0.35
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.005)


class SummaryPageLayoutTests(unittest.TestCase):
    def test_manual_zero_swap_requires_unified_swap_confirmation_before_disk_recheck(self):
        from test_manual_layout import manual_disk, selection
        from installer_core.model import Architecture, Firmware, SecureBoot
        from installer_core.probe import PlatformProbe
        from installer_core.storage_inventory import StorageInventory
        from installer_core.storage_ui import build_manual_storage_preview, build_storage_workflow
        from test_frontend import state
        disk = manual_disk()
        platform = PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED)
        workflow = build_storage_workflow(StorageInventory((disk,), "e" * 64), platform,
                                          physical_memory_probe=lambda: 8 * 1024**3)
        base = selection()
        chosen = replace(base, new_partitions=base.new_partitions[:1])
        preview = build_manual_storage_preview(workflow, chosen)
        shared = state()
        shared.update(development_mode=True, has_pro_entitlement=True, storage_mode="manual", filesystem="btrfs",
                      disk=disk.identity.path, manual_storage_preview_model=preview,
                      swap_size_mib=0, include_recovery=True,
                      _platform_probe_result=platform)
        window = Gtk.Window()
        self.addCleanup(window.destroy)
        nav = Mock()
        nav.get_root.return_value = window
        request = Mock()
        with patch("pages.LatestBackgroundRequest", return_value=request), \
                patch("pages.probe_physical_memory_bytes", return_value=8 * 1024**3):
            page = pages.build_summary_page(shared, nav)
            window.set_child(page)
            window.present()
            _settle()
            footer = next(w for w in _descendants(page) if w.has_css_class("wizard-navigation"))
            for response in ("back", "continue"):
                footer.next_button.emit("clicked")
                _settle()
                dialog = next(w for w in Gtk.Window.get_toplevels()
                              if isinstance(w, Adw.MessageDialog) and w.get_visible())
                self.addCleanup(dialog.destroy)
                self.assertEqual(dialog.get_heading(), "Review your custom Swap size")
                self.assertIn("ZRAM", dialog.get_body())
                self.assertEqual(dialog.get_default_response(), "back")
                self.assertEqual(dialog.get_close_response(), "back")
                self.assertEqual(dialog.get_response_label("back"), "Back")
                self.assertEqual(dialog.get_response_label("continue"), "Continue")
                self.assertEqual(dialog.get_response_appearance("continue"), Adw.ResponseAppearance.SUGGESTED)
                request.start.assert_not_called()
                nav.push.assert_not_called()
                dialog.response(response)
                _settle()
                if response == "back":
                    self.assertTrue(footer.next_button.get_sensitive())
                    request.start.assert_not_called()
                else:
                    request.start.assert_called_once()
                dialog.destroy()

    def test_long_disk_identity_keeps_navigation_visible_and_summary_scrollable(self):
        stable_id = "wwn:nvme." + "144d5336374b4e453057313030333830" * 6
        for lang in ("en_US", "zh_CN"):
            for width, height in ((800, 600), (960, 720)):
                with self.subTest(lang=lang, size=(width, height)):
                    window = Adw.Window(default_width=width, default_height=height)
                    try:
                        load_visual_style(window.get_display())
                        toolbar = Adw.ToolbarView()
                        toolbar.add_top_bar(Adw.HeaderBar())
                        navigation = Adw.NavigationView()
                        page = pages.build_summary_page({
                            "lang": lang,
                            "disk": "/dev/nvme0n1",
                            "disk_size": "953.9 GiB",
                            "disk_model": "SAMSUNG MZAL41T0HBLB-00BL2",
                            "disk_stable_id": stable_id,
                        }, navigation)
                        navigation.add(page)
                        toolbar.set_content(navigation)
                        window.set_content(toolbar)
                        window.present()
                        _settle()

                        widgets = list(_descendants(page))
                        summary = next(w for w in widgets
                                       if isinstance(w, Gtk.Label)
                                       and stable_id in w.get_text())
                        footer = next(w for w in widgets
                                      if w.has_css_class("wizard-navigation"))
                        scroll = next(w for w in widgets
                                      if isinstance(w, Gtk.ScrolledWindow)
                                      and summary in _descendants(w))
                        adjustment = scroll.get_vadjustment()
                        self.assertGreater(adjustment.get_upper(),
                                           adjustment.get_page_size())
                        for position in (0, adjustment.get_upper()
                                         - adjustment.get_page_size()):
                            adjustment.set_value(position)
                            _settle()
                            for button in (footer.back_button, footer.next_button):
                                self.assertTrue(button.get_mapped())
                                ok, bounds = button.compute_bounds(window)
                                self.assertTrue(ok)
                                self.assertGreaterEqual(bounds.get_x(), 0)
                                self.assertGreaterEqual(bounds.get_y(), 0)
                                self.assertLessEqual(bounds.get_x() + bounds.get_width(),
                                                     window.get_width())
                                self.assertLessEqual(bounds.get_y() + bounds.get_height(),
                                                     window.get_height())
                    finally:
                        window.destroy()

    def test_summary_rows_expose_key_value_accessible_labels(self):
        recorded_resets = []
        recorded_labels = []
        orig_reset = Gtk.Accessible.reset_relation
        orig_update = Gtk.Accessible.update_property

        def spy_reset(widget, relation):
            if isinstance(widget, Adw.ActionRow):
                recorded_resets.append((widget, relation))
            return orig_reset(widget, relation)

        def spy_update(widget, props, values):
            if isinstance(widget, Adw.ActionRow) and Gtk.AccessibleProperty.LABEL in props:
                idx = list(props).index(Gtk.AccessibleProperty.LABEL)
                recorded_labels.append((widget, values[idx]))
            return orig_update(widget, props, values)

        for lang, expected_entries in (
            (
                "en_US",
                (
                    "Filesystem: Btrfs",
                    "Computer Name: anduinos-test",
                    "SSH password login: enabled",
                    "Automatic desktop login: disabled",
                    "Account security: password required for login; sudo does not require a password",
                    "System updates: download and install",
                    "Third-party drivers: detect and install (may include non-free software)",
                    "Extended multimedia formats: download and install",
                ),
            ),
            (
                "zh_CN",
                (
                    "文件系统: Btrfs",
                    "计算机名称: anduinos-test",
                    "SSH 密码登录: 已启用",
                    "自动登录桌面: 已禁用",
                    "账户安全: 登录需要密码; sudo 不需要密码",
                    "系统更新: 下载并安装",
                    "第三方驱动程序: 检测并安装（可能包含非自由软件）",
                    "扩展多媒体格式: 下载并安装",
                ),
            ),
        ):
            recorded_resets.clear()
            recorded_labels.clear()
            with self.subTest(lang=lang):
                window = Adw.Window(default_width=1060, default_height=700)
                try:
                    navigation = Adw.NavigationView()
                    shared = {
                        "lang": lang,
                        "keyboard": "us",
                        "install_updates": True,
                        "install_third_party_drivers": True,
                        "install_multimedia_codecs": True,
                        "disk": "/dev/vda",
                        "disk_size": "128.0 GiB",
                        "disk_model": "QEMU HARDDISK",
                        "disk_stable_id": "wwn:test",
                        "filesystem": "btrfs",
                        "btrfs_compression": "balanced",
                        "full_name": "Anduin User",
                        "username": "anduin",
                        "hostname": "anduinos-test",
                        "timezone": "Asia/Shanghai",
                        "sudo_without_password": True,
                        "automatic_login": False,
                        "ssh_password_login": True,
                    }
                    with patch.object(Adw.ActionRow, "reset_relation", spy_reset), \
                            patch.object(Adw.ActionRow, "update_property", spy_update):
                        page = pages.build_summary_page(shared, navigation)
                    navigation.add(page)
                    window.set_content(navigation)
                    window.present()
                    _settle()

                    reset_rows = {
                        w for w, rel in recorded_resets
                        if rel == Gtk.AccessibleRelation.LABELLED_BY
                    }
                    labels_by_text = {text: w for w, text in recorded_labels}
                    for expected in expected_entries:
                        self.assertIn(expected, labels_by_text)
                        self.assertIn(labels_by_text[expected], reset_rows)
                finally:
                    window.destroy()

    def test_summary_autologin_pro_and_alongside_windows_truthful_copy(self):
        recorded_labels = []
        orig_update = Gtk.Accessible.update_property

        def spy_update(widget, props, values):
            if isinstance(widget, Adw.ActionRow) and Gtk.AccessibleProperty.LABEL in props:
                idx = list(props).index(Gtk.AccessibleProperty.LABEL)
                recorded_labels.append(values[idx])
            return orig_update(widget, props, values)

        window = Adw.Window(default_width=1060, default_height=700)
        try:
            navigation = Adw.NavigationView()
            shared = {
                "lang": "en_US",
                "keyboard": "us",
                "storage_mode": "manual",
                "storage_strategy": "alongside-windows",
                "pro_activation_mode": "online",
                "has_pro_entitlement": True,
                "disk": "/dev/vda",
                "disk_size": "128.0 GiB",
                "disk_model": "QEMU HARDDISK",
                "disk_stable_id": "wwn:test",
                "filesystem": "btrfs",
                "btrfs_compression": "balanced",
                "full_name": "Anduin User",
                "username": "anduin",
                "hostname": "anduinos-test",
                "timezone": "Asia/Shanghai",
                "sudo_without_password": False,
                "automatic_login": True,
                "ssh_password_login": False,
            }
            with patch.object(Adw.ActionRow, "update_property", spy_update):
                page = pages.build_summary_page(shared, navigation)
            navigation.add(page)
            window.set_content(navigation)
            window.present()
            _settle()

            self.assertIn("Storage mode: Install alongside Windows", recorded_labels)
            self.assertNotIn("Storage mode: Advanced manual GPT", recorded_labels)
            self.assertIn(
                "AnduinOS edition: AnduinOS 2 Pro (verified — activates during installation)",
                recorded_labels,
            )
            self.assertIn(
                "Account security: automatic desktop login (password required to unlock); sudo requires the account password",
                recorded_labels,
            )
            self.assertIn("Automatic desktop login: enabled", recorded_labels)
        finally:
            window.destroy()
