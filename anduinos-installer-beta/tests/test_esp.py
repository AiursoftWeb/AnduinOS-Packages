import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fakes import FakeRunner
from test_coexistence import windows_disk
from installer_core.esp import (
    capture_esp_vendor_tree,
    capture_preserved_esp_tree,
    inspect_esp_for_reuse,
    inspect_nvram,
    stale_vendor_nvram_entries,
    verify_nvram_entry,
    verify_preserved_esp_tree,
)


class EspInspectionTests(unittest.TestCase):
    def test_checks_fat_read_only_and_measures_free_space(self):
        esp = windows_disk(free_gib=24).partitions[0]
        runner = FakeRunner()
        with tempfile.TemporaryDirectory() as directory:
            inspection = inspect_esp_for_reuse(
                esp,
                runner,
                scratch_root=Path(directory),
                statvfs=lambda _path: SimpleNamespace(
                    f_bavail=70,
                    f_frsize=1024 * 1024,
                ),
            )

        self.assertTrue(inspection.healthy)
        self.assertEqual(inspection.free_bytes, 70 * 1024 * 1024)
        commands = [item[0] for item in runner.commands]
        self.assertEqual(commands[0], ("fsck.fat", "-n", esp.identity.path))
        mount = commands[1]
        self.assertEqual(mount[:7], (
            "mount",
            "--read-only",
            "--types",
            "vfat",
            "--options",
            "nosuid,nodev,noexec",
            esp.identity.path,
        ))
        self.assertEqual(commands[2][0], "umount")
        self.assertEqual(runner.required, ["fsck.fat", "mount", "umount"])

    def test_unhealthy_fat_is_never_mounted(self):
        esp = windows_disk(free_gib=24).partitions[0]
        runner = FakeRunner()
        runner.outputs[("fsck.fat", "-n", esp.identity.path)] = (
            "",
            "filesystem has errors",
            1,
        )
        with tempfile.TemporaryDirectory() as directory:
            inspection = inspect_esp_for_reuse(
                esp,
                runner,
                scratch_root=Path(directory),
            )

        self.assertFalse(inspection.healthy)
        self.assertEqual(inspection.free_bytes, 0)
        self.assertIn("filesystem has errors", inspection.reason)
        self.assertEqual(len(runner.commands), 1)

    def test_windows_esp_bpb_root_label_mismatch_is_treated_as_healthy(self):
        esp = windows_disk(free_gib=24).partitions[0]
        runner = FakeRunner()
        runner.outputs[("fsck.fat", "-n", esp.identity.path)] = (
            "fsck.fat 4.2 (2021-01-31)\n"
            "There is no label in boot sector, but there is volume label 'SYSTEM' stored in root directory\n"
            "  Auto-copying volume label from root directory to boot sector.\n"
            "\n"
            "Leaving filesystem unchanged.\n"
            f"{esp.identity.path}: 185 files, 6848/130048 clusters\n",
            "",
            1,
        )
        with tempfile.TemporaryDirectory() as directory:
            inspection = inspect_esp_for_reuse(
                esp,
                runner,
                scratch_root=Path(directory),
                statvfs=lambda _path: SimpleNamespace(
                    f_bavail=400,
                    f_frsize=1024 * 1024,
                ),
            )

        self.assertTrue(inspection.healthy)
        self.assertEqual(inspection.free_bytes, 400 * 1024 * 1024)
        self.assertEqual(len(runner.commands), 3)

    def test_label_mismatch_combined_with_dirty_bit_still_fails_closed(self):
        esp = windows_disk(free_gib=24).partitions[0]
        runner = FakeRunner()
        runner.outputs[("fsck.fat", "-n", esp.identity.path)] = (
            "fsck.fat 4.2 (2021-01-31)\n"
            "0x41: Dirty bit is set. Fs was not properly unmounted and some data may be corrupt.\n"
            "There is no label in boot sector, but there is volume label 'SYSTEM' stored in root directory\n"
            "  Auto-copying volume label from root directory to boot sector.\n"
            "Leaving filesystem unchanged.\n"
            f"{esp.identity.path}: 185 files, 6848/130048 clusters\n",
            "",
            1,
        )
        with tempfile.TemporaryDirectory() as directory:
            inspection = inspect_esp_for_reuse(
                esp,
                runner,
                scratch_root=Path(directory),
            )

        self.assertFalse(inspection.healthy)
        self.assertIn("Dirty bit is set", inspection.reason)
        self.assertEqual(len(runner.commands), 1)

    def test_nvram_probe_is_read_only_and_fail_closed(self):
        available_runner = FakeRunner()
        self.assertTrue(inspect_nvram(available_runner).available)
        self.assertEqual(
            available_runner.commands[0][0],
            ("efibootmgr", "--verbose"),
        )

        unavailable_runner = FakeRunner()
        unavailable_runner.outputs[("efibootmgr", "--verbose")] = (
            "",
            "EFI variables are not supported",
            1,
        )
        result = inspect_nvram(unavailable_runner)
        self.assertFalse(result.available)
        self.assertIn("not supported", result.reason)

    def test_nvram_verification_binds_partition_and_vendor_loader(self):
        output = (
            "BootOrder: 0007,0001\n"
            "Boot0001* Windows Boot Manager "
            "HD(1,GPT,part-1,0x800,0x100000)/"
            "File(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)\n"
            "Boot0007* AnduinOS "
            "HD(1,GPT,PART-1,0x800,0x100000)/"
            "File(\\EFI\\AnduinOS\\shimx64.efi)\n"
        )
        verify_nvram_entry(
            output,
            label="AnduinOS",
            partuuid="part-1",
            loader=r"\EFI\AnduinOS\shimx64.efi",
            require_first=True,
        )
        with self.assertRaisesRegex(RuntimeError, "was not created"):
            verify_nvram_entry(
                output,
                label="AnduinOS",
                partuuid="other-partition",
                loader=r"\EFI\AnduinOS\shimx64.efi",
            )

        wrong_order = output.replace(
            "BootOrder: 0007,0001", "BootOrder: 0001,0007"
        )
        with self.assertRaisesRegex(RuntimeError, "not first"):
            verify_nvram_entry(
                wrong_order,
                label="AnduinOS",
                partuuid="part-1",
                loader=r"\EFI\AnduinOS\shimx64.efi",
                require_first=True,
            )

    def test_nvram_verification_accepts_raw_efi_device_paths(self):
        output = (
            "BootOrder: 0000,0001\n"
            "Boot0000* AnduinOS "
            "HD(2,GPT,part-2,0x1800,0x200000)/"
            "\\EFI\\ANDUINOS\\SHIMX64.EFI\n"
        )
        self.assertEqual(
            verify_nvram_entry(
                output,
                label="AnduinOS",
                partuuid="part-2",
                loader=r"\EFI\AnduinOS\shimx64.efi",
                require_first=True,
            ),
            "0000",
        )

    def test_vendor_tree_can_change_but_windows_and_fallback_cannot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            microsoft = root / "EFI/Microsoft/Boot/bootmgfw.efi"
            fallback = root / "EFI/BOOT/BOOTX64.EFI"
            vendor = root / "EFI/AnduinOS/shimx64.efi"
            for path, data in (
                (microsoft, b"windows"),
                (fallback, b"fallback"),
                (vendor, b"old-anduinos"),
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            snapshot = capture_preserved_esp_tree(root)
            vendor_snapshot = capture_esp_vendor_tree(root)
            self.assertEqual(
                tuple(item.relative_path for item in vendor_snapshot),
                ("EFI/AnduinOS", "EFI/AnduinOS/shimx64.efi"),
            )

            vendor.write_bytes(b"new-anduinos")
            verify_preserved_esp_tree(snapshot, root)

            microsoft.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "outside EFI/AnduinOS"):
                verify_preserved_esp_tree(snapshot, root)

    def test_new_efi_parent_is_allowed_only_for_the_first_vendor_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "keep"
            marker.write_bytes(b"original")
            before = capture_preserved_esp_tree(root)
            parent = root / "EFI"
            parent.mkdir()
            with self.assertRaisesRegex(RuntimeError, "outside EFI/AnduinOS"):
                verify_preserved_esp_tree(before, root)
            vendor = parent / "AnduinOS"
            vendor.mkdir()
            (vendor / "grubx64.efi").write_bytes(b"loader")
            verify_preserved_esp_tree(before, root)
            third_party = parent / "other"
            third_party.mkdir()
            with self.assertRaisesRegex(RuntimeError, "outside EFI/AnduinOS"):
                verify_preserved_esp_tree(before, root)
            third_party.rmdir()
            marker.unlink()
            with self.assertRaisesRegex(RuntimeError, "outside EFI/AnduinOS"):
                verify_preserved_esp_tree(before, root)

    def test_empty_and_mixed_case_vendor_directories_are_occupied(self):
        for name in ("EFI/AnduinOS", "efi/ANDUINOS", "EfI/anduinos"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / name).mkdir(parents=True)
                entries = capture_esp_vendor_tree(root)
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0].relative_path, name)
                self.assertEqual(entries[0].kind, "directory")

    def test_vendor_inspection_rejects_redirected_or_invalid_namespace(self):
        for name in ("efi", "efi/ANDUINOS"):
            for kind in ("file", "symlink"):
                with self.subTest(name=name, kind=kind):
                    with tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        path = root / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        if kind == "file":
                            path.write_bytes(b"occupied")
                        else:
                            path.symlink_to(root / "missing")
                        with self.assertRaisesRegex(RuntimeError, "Invalid EFI"):
                            capture_esp_vendor_tree(root)

    def test_vendor_inspection_rejects_ambiguous_case_variants(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "EFI/AnduinOS").mkdir(parents=True)
            (root / "EFI/ANDUINOS").mkdir()
            with self.assertRaisesRegex(RuntimeError, "Ambiguous EFI"):
                capture_esp_vendor_tree(root)

    def test_vendor_inspection_propagates_directory_read_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "EFI/AnduinOS").mkdir(parents=True)
            with patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
                with self.assertRaises(PermissionError):
                    capture_esp_vendor_tree(root)

            def unreadable_walk(_path, *, followlinks, onerror):
                onerror(PermissionError("denied"))
                return iter(())

            with patch("installer_core.esp.os.walk", side_effect=unreadable_walk):
                with self.assertRaises(PermissionError):
                    capture_esp_vendor_tree(root)

    def test_stale_vendor_nvram_entries_deletes_only_missing_anduinos_partuuids(self):
        output = (
            "BootOrder: 0016,0015,0014,0013,0012\n"
            "Boot0012* Ubuntu HD(1,GPT,cb994286-1465-4a10-8271-3fa6f8680bb5,0x800,0x219800)/\\EFI\\ubuntu\\shimx64.efi\n"
            "Boot0013* AnduinOS HD(2,GPT,8dfd3742-849f-45c4-a1b1-69e82f6fdeea,0x1800,0x200000)/\\EFI\\AnduinOS\\shimx64.efi\n"
            "Boot0014* AnduinOS HD(2,GPT,14c21339-28ff-4b81-abb0-a194d41f71aa,0x1800,0x200000)/\\EFI\\AnduinOS\\shimx64.efi\n"
            "Boot0016* AnduinOS HD(2,GPT,a2104861-0478-4582-9766-863a4a351841,0x1800,0x200000)/\\EFI\\AnduinOS\\shimx64.efi\n"
        )
        live = {"a2104861-0478-4582-9766-863a4a351841"}
        self.assertEqual(stale_vendor_nvram_entries(output, live), ("0013", "0014"))
        self.assertEqual(stale_vendor_nvram_entries(output, set()), ())


if __name__ == "__main__":
    unittest.main()
