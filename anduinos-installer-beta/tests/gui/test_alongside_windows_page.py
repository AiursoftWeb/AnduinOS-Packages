"""Real GTK4 tests for the Install alongside Windows guided shell."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import pages
from frontend import StorageStrategy
from gi.repository import Gtk
from installer_core.manual_layout import MIB, ManualPartitionRole
from installer_core.model import Architecture, Firmware, SecureBoot
from installer_core.ntfs_resize import (
    NtfsResizeBlockReason,
    NtfsResizeInspection,
)
from installer_core.probe import PlatformProbe
from installer_core.storage_inventory import (
    EFI_SYSTEM_PARTITION_GUID,
    DiskIdentity,
    DiskInventory,
    FreeExtent,
    PartitionIdentity,
    PartitionInventory,
    StorageInventory,
)
from installer_core.storage_ui import (
    ManualStoragePreview,
    build_alongside_windows_selection,
    build_manual_storage_preview,
    build_storage_workflow,
    select_alongside_windows_shrink_candidate,
)
from test_esp_storage_page import descendants, dispatch_refresh
from test_frontend import state


def _windows_disk(*, with_free_space: bool = False, bitlocker: bool = False) -> DiskInventory:
    esp_size = 512 * MIB
    win_start = 528 * MIB
    win_size = 200 * 1024 * MIB
    winre_start = win_start + win_size
    winre_size = 800 * MIB
    free_extents = ()
    total_size = winre_start + winre_size + 16 * MIB
    if with_free_space:
        free_start = winre_start + winre_size
        free_size = 60 * 1024 * MIB
        free_extents = (
            FreeExtent(
                parent_disk_id="serial:win11-test",
                start_bytes=free_start,
                size_bytes=free_size,
            ),
        )
        total_size = free_start + free_size + 16 * MIB

    partitions = (
        PartitionInventory(
            parent_disk_id="serial:win11-test",
            identity=PartitionIdentity(
                path="/dev/nvme0n1p1",
                number=1,
                partuuid="esp-uuid-1",
                start_bytes=1 * MIB,
                size_bytes=esp_size,
            ),
            filesystem_type="vfat",
            filesystem_uuid="ESP-UUID",
            filesystem_label="SYSTEM",
            partition_type=EFI_SYSTEM_PARTITION_GUID,
            flags=("boot", "esp"),
            mountpoints=(),
        ),
        PartitionInventory(
            parent_disk_id="serial:win11-test",
            identity=PartitionIdentity(
                path="/dev/nvme0n1p2",
                number=2,
                partuuid="win-c-uuid",
                start_bytes=win_start,
                size_bytes=win_size,
            ),
            filesystem_type="BitLocker" if bitlocker else "ntfs",
            filesystem_uuid="WIN-C-UUID",
            filesystem_label="Windows",
            partition_type="ebd0a0a2-b9e5-4433-87c0-68b6b72699c7",
            flags=(),
            mountpoints=(),
        ),
        PartitionInventory(
            parent_disk_id="serial:win11-test",
            identity=PartitionIdentity(
                path="/dev/nvme0n1p3",
                number=3,
                partuuid="winre-uuid",
                start_bytes=winre_start,
                size_bytes=winre_size,
            ),
            filesystem_type="ntfs",
            filesystem_uuid="WINRE-UUID",
            filesystem_label="Recovery",
            partition_type="de94bba4-06d1-4d40-a16a-bfd50179d6ac",
            flags=("hidden", "diag"),
            mountpoints=(),
        ),
    )
    return DiskInventory(
        identity=DiskIdentity(
            path="/dev/nvme0n1",
            stable_id="serial:win11-test",
            expected_size_bytes=total_size,
            model="Test NVMe",
            serial="WIN11-1",
        ),
        partition_table="gpt",
        partition_table_uuid="disk-gpt-uuid",
        read_only=False,
        partitions=partitions,
        free_extents=free_extents,
        topology_digest="b" * 64,
    )


class AlongsideWindowsPageTests(unittest.TestCase):
    def test_strategy_page_shows_alongside_card_only_when_windows_detected(self):
        self.addCleanup(dispatch_refresh)
        for windows_detected, expected_count in ((False, 3), (True, 4)):
            with self.subTest(windows_detected=windows_detected):
                shared = state()
                shared["disk_erase_available"] = True
                shared["disk_windows_detected"] = windows_detected
                page = pages.build_storage_strategy_page(shared, Mock())
                cards = [
                    w
                    for w in descendants(page)
                    if isinstance(w, Gtk.ToggleButton)
                    and w.has_css_class("strategy-card")
                ]
                self.assertEqual(len(cards), expected_count)
                labels = [
                    w.get_text()
                    for w in descendants(page)
                    if isinstance(w, Gtk.Label)
                ]
                self.assertEqual(
                    any("Install alongside Windows" in t for t in labels),
                    windows_detected,
                )

    def test_shrink_candidate_skips_winre_and_builds_valid_manual_selection(self):
        disk = _windows_disk(with_free_space=False)
        workflow = build_storage_workflow(
            StorageInventory((disk,), "c" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3,
        )
        candidate = select_alongside_windows_shrink_candidate(disk)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.identity.path, "/dev/nvme0n1p2")

        selection = build_alongside_windows_selection(
            disk,
            shrink_partition=candidate,
            target_windows_mib=120 * 1024,
        )
        self.assertEqual(selection.reused_esp_partuuid, "esp-uuid-1")
        self.assertEqual(len(selection.resized_partitions), 1)
        self.assertEqual(selection.resized_partitions[0].target_size_mib, 120 * 1024)
        self.assertEqual(len(selection.new_partitions), 1)
        self.assertEqual(selection.new_partitions[0].role, ManualPartitionRole.ROOT)
        preview = build_manual_storage_preview(workflow, selection)
        self.assertIsInstance(preview, ManualStoragePreview)

    def test_alongside_page_uses_existing_free_space_without_touching_windows(self):
        self.addCleanup(dispatch_refresh)
        disk = _windows_disk(with_free_space=True)
        workflow = build_storage_workflow(
            StorageInventory((disk,), "c" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3,
        )
        requests, resize_requests = Mock(), Mock()
        shared = state()
        shared.update(
            disk_stable_id=disk.identity.stable_id,
            disk_size_bytes=disk.identity.expected_size_bytes,
            disk_topology_digest=disk.topology_digest,
            disk_windows_detected=True,
            storage_strategy=StorageStrategy.ALONGSIDE_WINDOWS.value,
        )
        with patch("pages.LatestBackgroundRequest", side_effect=(requests, resize_requests)), \
                patch("pages.bind_storage_target", return_value=False):
            page = pages.build_alongside_windows_page(shared, Mock())
            window = Gtk.Window(default_width=1200, default_height=900)
            self.addCleanup(window.destroy)
            window.set_child(page)
            window.present()
            dispatch_refresh()
            requests.start.call_args.args[1](workflow, None)
            dispatch_refresh()

            resize_requests.start.assert_not_called()
            self.assertIsInstance(
                shared["manual_storage_preview_model"], ManualStoragePreview
            )
            self.assertEqual(
                shared["manual_storage_selection_model"].resized_partitions, ()
            )
            labels = [
                w.get_text() for w in descendants(page) if isinstance(w, Gtk.Label)
            ]
            self.assertTrue(
                any("Windows partitions will not be touched" in t for t in labels)
            )

    def test_alongside_page_blocks_bitlocker_and_unsafe_ntfs(self):
        self.addCleanup(dispatch_refresh)
        # Case 1: BitLocker partition on disk.
        disk = _windows_disk(with_free_space=False, bitlocker=True)
        workflow = build_storage_workflow(
            StorageInventory((disk,), "c" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3,
        )
        requests, resize_requests = Mock(), Mock()
        shared = state()
        shared.update(
            disk_stable_id=disk.identity.stable_id,
            disk_size_bytes=disk.identity.expected_size_bytes,
            disk_topology_digest=disk.topology_digest,
            disk_windows_detected=True,
        )
        with patch("pages.LatestBackgroundRequest", side_effect=(requests, resize_requests)), \
                patch("pages.bind_storage_target", return_value=False):
            page = pages.build_alongside_windows_page(shared, Mock())
            window = Gtk.Window(default_width=1200, default_height=900)
            self.addCleanup(window.destroy)
            window.set_child(page)
            window.present()
            dispatch_refresh()
            requests.start.call_args.args[1](workflow, None)
            dispatch_refresh()

            resize_requests.start.assert_not_called()
            self.assertIsNone(shared.get("manual_storage_preview_model"))
            labels = [
                w.get_text() for w in descendants(page) if isinstance(w, Gtk.Label)
            ]
            self.assertTrue(any("BitLocker was detected" in t for t in labels))

        # Case 2: Hibernated / Fast Startup NTFS volume.
        disk2 = _windows_disk(with_free_space=False, bitlocker=False)
        workflow2 = build_storage_workflow(
            StorageInventory((disk2,), "c" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3,
        )
        blocked_inspection = NtfsResizeInspection(
            device="/dev/nvme0n1p2",
            filesystem="ntfs",
            current_size_bytes=200 * 1024 * MIB,
            minimum_size_bytes=80 * 1024 * MIB,
            maximum_size_bytes=199 * 1024 * MIB,
            block_reason=NtfsResizeBlockReason.HIBERNATED,
            message="hibernated",
        )
        requests2, resize_requests2 = Mock(), Mock()
        shared2 = state()
        shared2.update(
            disk_stable_id=disk2.identity.stable_id,
            disk_size_bytes=disk2.identity.expected_size_bytes,
            disk_topology_digest=disk2.topology_digest,
            disk_windows_detected=True,
        )
        with patch("pages.LatestBackgroundRequest", side_effect=(requests2, resize_requests2)), \
                patch("pages.bind_storage_target", return_value=False), \
                patch("pages.probe_partition_resize", return_value=blocked_inspection):
            page2 = pages.build_alongside_windows_page(shared2, Mock())
            window2 = Gtk.Window(default_width=1200, default_height=900)
            self.addCleanup(window2.destroy)
            window2.set_child(page2)
            window2.present()
            dispatch_refresh()
            requests2.start.call_args.args[1](workflow2, None)
            dispatch_refresh()
            worker, complete = resize_requests2.start.call_args.args
            complete(worker(), None)
            dispatch_refresh()

            self.assertIsNone(shared2.get("manual_storage_preview_model"))
            labels2 = [
                w.get_text() for w in descendants(page2) if isinstance(w, Gtk.Label)
            ]
            self.assertTrue(any("Fast Startup" in t for t in labels2))

    def test_alongside_page_safe_ntfs_slider_requires_backup_ack_and_updates_plan(self):
        self.addCleanup(dispatch_refresh)
        disk = _windows_disk(with_free_space=False, bitlocker=False)
        workflow = build_storage_workflow(
            StorageInventory((disk,), "c" * 64),
            PlatformProbe(Architecture.AMD64, Firmware.UEFI, SecureBoot.DISABLED),
            physical_memory_probe=lambda: 8 * 1024**3,
        )
        safe_inspection = NtfsResizeInspection(
            device="/dev/nvme0n1p2",
            filesystem="ntfs",
            current_size_bytes=200 * 1024 * MIB,
            minimum_size_bytes=60 * 1024 * MIB,
            maximum_size_bytes=199 * 1024 * MIB,
            block_reason=NtfsResizeBlockReason.NONE,
            message="ok",
        )
        requests, resize_requests = Mock(), Mock()
        shared = state()
        shared.update(
            disk_stable_id=disk.identity.stable_id,
            disk_size_bytes=disk.identity.expected_size_bytes,
            disk_topology_digest=disk.topology_digest,
            disk_windows_detected=True,
        )
        with patch("pages.LatestBackgroundRequest", side_effect=(requests, resize_requests)), \
                patch("pages.bind_storage_target", return_value=False), \
                patch("pages.probe_partition_resize", return_value=safe_inspection):
            page = pages.build_alongside_windows_page(shared, Mock())
            window = Gtk.Window(default_width=1200, default_height=900)
            self.addCleanup(window.destroy)
            window.set_child(page)
            window.present()
            dispatch_refresh()
            requests.start.call_args.args[1](workflow, None)
            dispatch_refresh()
            worker, complete = resize_requests.start.call_args.args
            complete(worker(), None)
            dispatch_refresh()

            next_btn = next(
                w
                for w in descendants(page)
                if isinstance(w, Gtk.Button) and w.has_css_class("suggested-action")
            )
            # Next must stay disabled until backup checkbox is explicitly checked.
            self.assertFalse(next_btn.get_sensitive())

            scale = next(w for w in descendants(page) if isinstance(w, Gtk.Scale))
            scale.set_value(110 * 1024)
            dispatch_refresh()
            self.assertEqual(
                shared["manual_storage_selection_model"].resized_partitions[0].target_size_mib,
                110 * 1024,
            )
            self.assertIsInstance(
                shared["manual_storage_preview_model"], ManualStoragePreview
            )
            self.assertFalse(next_btn.get_sensitive())

            ack = next(w for w in descendants(page) if isinstance(w, Gtk.CheckButton))
            ack.set_active(True)
            dispatch_refresh()
            self.assertTrue(next_btn.get_sensitive())
