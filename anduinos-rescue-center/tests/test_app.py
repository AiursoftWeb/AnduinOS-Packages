"""GUI, Glass Card v1.3 CSS compliance, and AT-SPI contract tests for Rescue Center."""

from __future__ import annotations

import os
import re
import unittest
from unittest.mock import patch

from anduinos_rescue_center import app as rc_app


def _walk_widgets(root):
    if root is None:
        return
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


class GlassCardV13CssComplianceTests(unittest.TestCase):
    def test_css_forbids_private_selectors_and_hardcoded_accents(self):
        css = rc_app.GLASS_CARD_CSS
        forbidden = (
            "overlay-split-view > border",
            "popover > contents",
            "popover > arrow",
            "color-mix(in oklch",
            "--accent-bg-color:",
            "scale trough",
            "scale highlight",
            "scale slider",
            "listbox",
        )
        for token in forbidden:
            self.assertNotIn(token, css, f"Forbidden Glass Card v1.3 CSS token: {token}")

        # Must declare Focus tier sidebar tokens for both dark and light modes.
        self.assertIn("--sidebar-bg-color: rgb(0 0 0 / 44%);", css)
        self.assertIn("--sidebar-bg-color: rgb(15 23 42 / 8%);", css)
        self.assertIn("--rc-glint: inset 0 1px 0 rgb(255 255 255 / 11%);", css)
        self.assertIn(
            "--rc-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);",
            css,
        )
        self.assertIn("--popover-bg-color: oklch(22% 0.024 255);", css)
        self.assertIn("--popover-bg-color: oklch(99% 0.005 255);", css)
        # Must use GTK4's `list.navigation-sidebar` node selector.
        self.assertIn("list.navigation-sidebar", css)
        # Keep skin layer concise and maintainable.
        non_empty_lines = [line for line in css.splitlines() if line.strip()]
        self.assertLessEqual(len(non_empty_lines), 160)

    def test_css_parses_cleanly_in_gtk_css_provider(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        provider = Gtk.CssProvider()
        errors: list[str] = []
        provider.connect("parsing-error", lambda _p, _sec, err: errors.append(str(err)))
        provider.load_from_string(rc_app.GLASS_CARD_CSS)
        self.assertEqual(errors, [])


def _has_display() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


MOCK_PROBE = {
    "disks": [
        {
            "path": "/dev/nvme0n1",
            "model": "Test NVMe SSD",
            "size_bytes": 512000000000,
            "live_medium": False,
            "partitions": [
                {
                    "path": "/dev/nvme0n1p2",
                    "identity": "root-1",
                    "filesystem": "btrfs",
                    "size_bytes": 500000000000,
                    "os_kind": "anduinos",
                    "os_name": "AnduinOS 2.1",
                    "hostname": "rescue-box",
                    "active_system": False,
                    "encrypted": False,
                },
            ],
        }
    ]
}

MOCK_TARGET = {
    "system": {
        "name": "AnduinOS 2.1",
        "version": "2.1.2",
        "hostname": "rescue-box",
        "filesystem": "btrfs",
        "kernels": ["6.14.0-15-generic"],
        "btrfs_layout": True,
    },
    "target": {"path": "/dev/nvme0n1p2", "identity": "root-1"},
    "users": [
        {"name": "anduin", "display_name": "Anduin", "home": "/home/anduin", "locked": False}
    ],
}

MOCK_SNAPSHOTS = {
    "deployments": [
        {
            "id": "snap-1",
            "title": "Before update 2026-12-20",
            "created_at": "2026-12-20 09:00",
            "kind": "apt-pre",
            "state": "ready",
        }
    ]
}

MOCK_BOOT_ISSUES = {
    "target": "/dev/nvme0n1p2",
    "esp": "/dev/nvme0n1p1",
    "esp_identity": "esp-1",
    "complete_pairs": 1,
    "kernel_count": 1,
    "grub_config": True,
    "efi_loader": False,
    "nvram_entry": False,
    "repairable": True,
    "issues": [
        "AnduinOS EFI loader is missing.",
        "Firmware boot entry is missing.",
    ],
    "changes": ["Reinstall signed GRUB"],
}

MOCK_BOOT_OK = {
    "target": "/dev/nvme0n1p2",
    "esp": "/dev/nvme0n1p1",
    "esp_identity": "esp-1",
    "complete_pairs": 1,
    "kernel_count": 1,
    "grub_config": True,
    "efi_loader": True,
    "nvram_entry": True,
    "repairable": True,
    "issues": [],
    "changes": ["Reinstall signed GRUB"],
}


@unittest.skipUnless(_has_display(), "GTK GUI tests require a display")
class RescueWindowUiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gio

        cls.Adw = Adw
        cls.app = Adw.Application(
            application_id="com.anduinos.RescueCenter.Test",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        cls.app.register(None)

    def _make_window(self):
        with patch.object(rc_app, "is_live_environment", return_value=True), patch.object(
            rc_app, "probe", return_value=MOCK_PROBE
        ):
            win = rc_app.RescueWindow(self.app)
        return win

    def test_picker_and_workspace_atspi_contract_roles_and_names(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        win = self._make_window()
        try:
            # Theme class sync works for both dark and light schemes.
            win.add_css_class("rc-glass-window")
            self.assertTrue(win.has_css_class("is-dark") or win.has_css_class("is-light"))

            # Stage 2: Picker renders expected AT-SPI heading and installation button.
            win._render(MOCK_PROBE)
            labels = [w.get_label() for w in _walk_widgets(win.content) if isinstance(w, Gtk.Label)]
            self.assertIn("Find the system you want to repair", labels)
            self.assertIn("AnduinOS 2.1", labels)
            buttons = [w for w in _walk_widgets(win.content) if isinstance(w, Gtk.Button)]
            picker_btn = next(
                (
                    b
                    for b in buttons
                    if b.get_accessible_role() == Gtk.AccessibleRole.BUTTON
                    and "AnduinOS 2.1" in [
                        lbl.get_label()
                        for lbl in _walk_widgets(b)
                        if isinstance(lbl, Gtk.Label)
                    ]
                ),
                None,
            )
            self.assertIsNotNone(picker_btn)
            self.assertTrue(picker_btn.get_sensitive())

            # Stage 3: Workspace renders grouped sidebar, top target card switcher, and 2-col home grid.
            win._render_target(MOCK_TARGET)

            # Sidebar target card owns the "Choose another system" switcher button.
            target_buttons = [
                w for w in _walk_widgets(win.target_card) if isinstance(w, Gtk.Button)
            ]
            self.assertTrue(
                any(
                    b.get_tooltip_text() == "Choose another system"
                    and b.get_accessible_role() == Gtk.AccessibleRole.BUTTON
                    for b in target_buttons
                ),
                "Target card must contain the accessible 'Choose another system' button",
            )

            # Sidebar Snapshots row preserves AT-SPI contract label & list-item role.
            snap_row = win._nav_rows["snapshots"]
            self.assertEqual(snap_row.get_accessible_role(), Gtk.AccessibleRole.LIST_ITEM)
            snap_row_labels = [
                w.get_label() for w in _walk_widgets(snap_row) if isinstance(w, Gtk.Label)
            ]
            self.assertIn("Snapshots & restore", snap_row_labels)

            # Home page uses a 2-column homogeneous FlowBox with accessible tool buttons.
            home_widget = win.workspace_pages.get_child_by_name("home")
            flowboxes = [w for w in _walk_widgets(home_widget) if isinstance(w, Gtk.FlowBox)]
            self.assertEqual(len(flowboxes), 1)
            self.assertEqual(flowboxes[0].get_max_children_per_line(), 2)
            self.assertTrue(flowboxes[0].get_homogeneous())
            home_buttons = [w for w in _walk_widgets(flowboxes[0]) if isinstance(w, Gtk.Button)]
            self.assertEqual(len(home_buttons), 6)
            for btn in home_buttons:
                self.assertEqual(btn.get_accessible_role(), Gtk.AccessibleRole.BUTTON)
                btn_labels = [w for w in _walk_widgets(btn) if isinstance(w, Gtk.Label)]
                self.assertTrue(all(lbl.get_wrap() for lbl in btn_labels))

            # File browser & Emergency terminal widen clamp to 1200 while Home stays 900.
            home_clamps = [w for w in _walk_widgets(home_widget) if isinstance(w, self.Adw.Clamp)]
            self.assertEqual(home_clamps[0].get_maximum_size(), 900)
            file_clamp = win.file_page.stack.get_child_by_name("files")
            self.assertIsInstance(file_clamp, self.Adw.Clamp)
            self.assertEqual(file_clamp.get_maximum_size(), 1200)
            term_widget = win.workspace_pages.get_child_by_name("terminal")
            term_clamps = [w for w in _walk_widgets(term_widget) if isinstance(w, self.Adw.Clamp)]
            self.assertEqual(term_clamps[0].get_maximum_size(), 1200)

            # SnapshotPage preserves AT-SPI contract: row title + descendant "Restore" button.
            win.snapshot_page._render(MOCK_SNAPSHOTS)
            rows = [
                w
                for w in _walk_widgets(win.snapshot_page.listbox)
                if isinstance(w, self.Adw.ActionRow)
            ]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].get_title(), "Before update 2026-12-20")
            restore_btns = [
                w
                for w in _walk_widgets(rows[0])
                if isinstance(w, Gtk.Button) and w.get_label() == "Restore"
            ]
            self.assertEqual(len(restore_btns), 1)
            self.assertEqual(restore_btns[0].get_accessible_role(), Gtk.AccessibleRole.BUTTON)

            # BootRepairPage spotlight switches cleanly between issues (pluralized) and healthy.
            win.boot_page._render(MOCK_BOOT_ISSUES)
            self.assertTrue(win.boot_page.spotlight_card.has_css_class("tone-warning"))
            boot_labels = [
                w.get_label()
                for w in _walk_widgets(win.boot_page.spotlight_card)
                if isinstance(w, Gtk.Label)
            ]
            self.assertIn("2 boot issues found", boot_labels)
            self.assertTrue(win.boot_page.repair_button.get_sensitive())

            win.boot_page._render(MOCK_BOOT_OK)
            self.assertTrue(win.boot_page.spotlight_card.has_css_class("tone-healthy"))
            boot_ok_labels = [
                w.get_label()
                for w in _walk_widgets(win.boot_page.spotlight_card)
                if isinstance(w, Gtk.Label)
            ]
            self.assertIn("Static boot checks passed", boot_ok_labels)

            # BootRepairPage surfaces MOK enrollment when Secure Boot lacks target trust.
            mock_boot_mok = {
                **MOCK_BOOT_OK,
                "mok_trust": "absent",
                "mok_enrollable": True,
                "repairable": False,
                "issues": [
                    "Secure Boot is enabled, but this computer does not trust the system's boot certificate"
                ],
            }
            win.boot_page._render(mock_boot_mok)
            self.assertTrue(win.boot_page.spotlight_card.has_css_class("tone-warning"))
            mok_buttons = [
                w
                for w in _walk_widgets(win.boot_page.spotlight_card)
                if isinstance(w, Gtk.Button) and w.get_label() == "Enroll boot certificate"
            ]
            self.assertEqual(len(mok_buttons), 1)
            self.assertTrue(mok_buttons[0].get_sensitive())
            detail_labels = [
                w.get_label()
                for w in _walk_widgets(win.boot_page.details)
                if isinstance(w, Gtk.Label)
            ]
            self.assertIn("Not enrolled", detail_labels)

            # Verify sidebar WindowControls(side=START) exists for left/right decoration parity.
            sidebar_widget = win.split.get_sidebar()
            controls = [
                w for w in _walk_widgets(sidebar_widget) if isinstance(w, Gtk.WindowControls)
            ]
            self.assertTrue(
                any(c.get_side() == Gtk.PackType.START for c in controls),
                "Sidebar must host Gtk.WindowControls(side=START)",
            )
        finally:
            win.close()

    def test_restore_dialog_contract(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        win = self._make_window()
        captured_dialogs: list[object] = []
        orig_present = self.Adw.MessageDialog.present
        try:
            win._render_target(MOCK_TARGET)
            with patch.object(
                self.Adw.MessageDialog,
                "present",
                lambda dlg: captured_dialogs.append(dlg),
            ):
                win.snapshot_page._restore_dialog(MOCK_SNAPSHOTS["deployments"][0])
            self.assertEqual(len(captured_dialogs), 1)
            dlg = captured_dialogs[0]
            self.assertEqual(dlg.get_heading(), "Restore Before update 2026-12-20?")
            self.assertEqual(dlg.get_response_label("restore"), "Restore system")
            extra = dlg.get_extra_child()
            self.assertIsInstance(extra, Gtk.CheckButton)
            self.assertEqual(
                extra.get_label(),
                "Create a safety snapshot of the current system first",
            )
            self.assertEqual(extra.get_active(), True)
            dlg.close()
        finally:
            _ = orig_present
            win.close()

    def test_mok_enrolled_dialog_guides_live_reboot_when_efi_loader_missing(self):
        win = self._make_window()
        captured: list[object] = []
        try:
            win._render_target(MOCK_TARGET)
            with patch.object(self.Adw.MessageDialog, "present", lambda dlg: captured.append(dlg)):
                win.boot_page._mok_enrolled({**MOCK_BOOT_OK, "efi_loader": True, "mok_trust": "pending"})
                win.boot_page._mok_enrolled({**MOCK_BOOT_OK, "efi_loader": False, "mok_trust": "pending"})
            self.assertEqual(len(captured), 2)
            self.assertIn("remove the installation media", captured[0].get_body())
            self.assertIn("Restart into the Live media", captured[1].get_body())
            for dlg in captured:
                dlg.close()
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
