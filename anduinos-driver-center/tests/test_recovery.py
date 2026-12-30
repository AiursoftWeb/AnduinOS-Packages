"""Recovery readiness must reflect actual disks, cached versions and GRUB output."""
import contextlib
import io
import json
import os
from importlib.machinery import SourceFileLoader
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from anduinos_driver_center import recovery


class RecoveryRunner:
    def __init__(self, *, installed="2.0.5-6", bootloader_installed="2.1.0-7",
                 candidate="2.0.5-6", comparison=0,
                 blocks=None, disk_error=False, probe=None):
        self.installed = installed
        self.bootloader_installed = bootloader_installed
        self.candidate, self.comparison = candidate, comparison
        self.blocks = blocks if blocks is not None else [
            dict(name="/dev/vda4", type="part", fstype="ext4", label="AOS_RECOVERY", uuid="ours")]
        self.disk_error, self.probe = disk_error, probe
        self.commands = []

    def run(self, command, timeout=10):
        self.commands.append(command)
        code, output = 0, ""
        if command[0] == "dpkg-query":
            version = self.bootloader_installed if command[-1] == recovery.BOOTLOADER_PACKAGE else self.installed
            code = 0 if version else 1
            output = (version if command[2] == "-f=${Version}" else "ii ") if version else ""
        elif command[0] == "apt-cache":
            output = "Candidate: " + (self.candidate or "(none)")
        elif command[0] == "dpkg":
            code = self.comparison
        elif command[0] == "lsblk":
            code = 1 if self.disk_error else 0
            output = json.dumps({"blockdevices": self.blocks})
        elif command[0] == "pkexec":
            code = 1 if self.probe is None else 0
            output = json.dumps({"grub_entry": self.probe})
        else:
            raise AssertionError(f"Unexpected command: {command}")
        return subprocess.CompletedProcess(command, code, output, "")


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.binding = Path(self.directory.name, "volume.json")
        self.grub = Path(self.directory.name, "grub.cfg")
        self.grub.write_text("menuentry 'AnduinOS Recovery Environment' --id anduinos-recovery-env {\n}\n")

    def scan(self, runner):
        state = recovery.recovery_state(runner, binding_path=self.binding, grub_path=self.grub)
        self.assertTrue(all(command[0] in {"dpkg-query", "apt-cache", "dpkg", "lsblk", "pkexec"}
                            for command in runner.commands))
        self.assertNotIn("update", [argument for command in runner.commands for argument in command])
        return state

    def test_prepared_partition_does_not_imply_package_or_menu_installed(self):
        self.grub.write_text("# anduinos-recovery-env\nmenuentry 'Ubuntu recovery mode' {\n}\n")
        state = self.scan(RecoveryRunner(installed=None))
        self.assertTrue(state.partition)
        self.assertFalse(state.package.installed)
        self.assertFalse(state.up_to_date)
        self.assertFalse(state.grub_entry)

    def test_cached_update_equal_and_locally_newer_versions(self):
        for comparison, expected in ((0, True), (1, False), (2, None)):
            with self.subTest(comparison=comparison):
                state = self.scan(RecoveryRunner(comparison=comparison))
                self.assertIs(state.up_to_date, expected)
                self.assertTrue(state.grub_entry)
        self.assertIsNone(self.scan(RecoveryRunner(candidate=None)).up_to_date)

    def test_only_one_matching_ext4_partition_counts_as_present(self):
        block = dict(name="/dev/vda4", type="part", fstype="ext4", label="AOS_RECOVERY", uuid="ours")
        for blocks, expected in (([], False), ([block], True), ([block, block], False),
                                 ([dict(block, fstype="btrfs")], False),
                                 ([dict(block, type="disk")], False)):
            with self.subTest(blocks=blocks):
                self.assertIs(self.scan(RecoveryRunner(blocks=blocks)).partition, expected)
        self.assertIsNone(self.scan(RecoveryRunner(disk_error=True)).partition)

    def test_binding_selects_its_volume_and_does_not_fall_back_to_another_label(self):
        self.binding.write_text(json.dumps({"volume_uuid": "foreign"}))
        self.assertFalse(self.scan(RecoveryRunner()).partition)
        self.binding.write_text(json.dumps({"volume_uuid": "ours"}))
        self.assertTrue(self.scan(RecoveryRunner()).partition)
        self.binding.write_text("invalid")
        self.assertIsNone(self.scan(RecoveryRunner()).partition)

    def test_menu_checks_generated_entry_id_instead_of_comments_or_generator(self):
        for text, expected in (
            ("# menuentry 'Recovery' --id anduinos-recovery-env {", False),
            ("menuentry 'Other recovery' --id other {", False),
            ("menuentry 'Recovery' --id=anduinos-recovery-env {", True),
            ('menuentry "Recovery" --id "anduinos-recovery-env" {', True),
        ):
            with self.subTest(text=text):
                self.grub.write_text(text)
                self.assertIs(recovery.grub_entry_present(self.grub), expected)
        self.grub.unlink()
        self.assertFalse(recovery.grub_entry_present(self.grub))

    def test_permission_denial_uses_fixed_probe_and_preserves_unknown_on_failure(self):
        for probe in (True, False, None, "true"):
            with self.subTest(probe=probe), patch.object(recovery, "grub_entry_present", return_value=None):
                runner = RecoveryRunner(probe=probe)
                state = self.scan(runner)
                self.assertIs(state.grub_entry, probe if type(probe) is bool else None)
                self.assertIn(["pkexec", "--disable-internal-agent", recovery.PROBE], runner.commands)

    def test_probe_rejects_arguments_and_unprivileged_calls_and_filters_private_context(self):
        path = Path(__file__).resolve().parents[1] / "scripts/recovery-probe"
        loader = SourceFileLoader("recovery_probe", str(path))
        probe = types.ModuleType(loader.name)
        loader.exec_module(probe)
        with patch.object(probe.os, "geteuid", return_value=1000):
            self.assertEqual(probe.main([]), 77)
        with patch.object(probe.os, "geteuid", return_value=0):
            self.assertEqual(probe.main(["/etc/shadow"]), 64)
            output = io.StringIO()
            with contextlib.redirect_stdout(output), patch.object(probe, "grub_entry_present", return_value=True), \
                 patch.object(probe, "inspect_partition", return_value={"reason": "ready", "plan": {"disk": "/dev/vda"},
                                                                       "table": {"private": "not exposed"}}):
                self.assertEqual(probe.main([]), 0)
            self.assertEqual(json.loads(output.getvalue()), {
                "grub_entry": True, "preparation": {"reason": "ready", "plan": {"disk": "/dev/vda"}}})

    def test_next_repair_step_follows_the_first_unfinished_prerequisite(self):
        from dataclasses import replace
        from anduinos_driver_center.core import PackageState, SecureBootState
        from anduinos_secureboot.model import GrubState
        ready_sb = SecureBootState(
            True, True, True, True, "serial",
            grub=GrubState(installed=True, signature="valid", enrollment="enrolled",
                           deployment="ready", active_chain="trusted"),
        )
        missing = recovery.RecoveryState(False, (), PackageState(recovery.PACKAGE, False, None),
                                         "2", False, False, {"reason": "ready", "plan": {"disk": "/dev/vda"}})
        self.assertEqual(recovery.repair_step(missing, ready_sb), ("prepare", "ready"))
        for reason in ("no-swap", "small-swap", "unsupported-layout", "interrupted"):
            self.assertEqual(recovery.repair_step(replace(missing, preparation={"reason": reason}), ready_sb), (None, reason))
        prepared = replace(missing, partition=True, devices=("/dev/vda4",), preparation={"reason": "existing-volume"})
        self.assertEqual(recovery.repair_step(prepared, ready_sb), ("install", "package-missing"))
        installed = replace(prepared, package=PackageState(recovery.PACKAGE, True, "1"))
        self.assertEqual(recovery.repair_step(installed, ready_sb), ("install", "package-update"))
        current = replace(installed, up_to_date=True)
        self.assertEqual(recovery.repair_step(current, ready_sb), ("boot", "menu-missing"))
        self.assertEqual(recovery.repair_step(replace(current, grub_entry=True), ready_sb), (None, "healthy"))
        self.assertEqual(recovery.repair_step(replace(current, grub_entry=None), ready_sb), ("scan", "menu-unknown"))
        self.assertEqual(recovery.repair_step(replace(current, up_to_date=None), ready_sb), ("scan", "package-unknown"))

    def test_bootloader_prerequisite_gates_all_recovery_steps(self):
        from dataclasses import replace
        from anduinos_driver_center.core import PackageState, SecureBootState
        from anduinos_secureboot.model import GrubState, SecureBootStatus
        missing = recovery.RecoveryState(
            False, (), PackageState(recovery.PACKAGE, False, None),
            "2", False, False, {"reason": "ready", "plan": {"disk": "/dev/vda"}},
            PackageState(recovery.BOOTLOADER_PACKAGE, False, None),
        )
        prepared = replace(missing, partition=True, devices=("/dev/vda4",), preparation={"reason": "existing-volume"})
        ready_menu = replace(prepared, package=PackageState(recovery.PACKAGE, True, "2"), up_to_date=True)

        for grub in (
            GrubState(),
            GrubState(installed=True, signature="missing", enrollment="enrolled", deployment="ready", active_chain="trusted"),
            GrubState(installed=True, signature="valid", enrollment="pending", deployment="ready", active_chain="trusted"),
            GrubState(installed=True, signature="valid", enrollment="enrolled", deployment="missing", active_chain="trusted"),
            GrubState(installed=True, signature="valid", enrollment="enrolled", deployment="ready", active_chain="untrusted"),
        ):
            sb = SecureBootState(True, True, True, True, "serial", grub=grub)
            for state in (missing, prepared, ready_menu):
                with self.subTest(grub=grub, partition=state.partition):
                    self.assertEqual(recovery.bootloader_status(state, sb), (False, "bootloader-required"))
                    self.assertEqual(recovery.repair_step(state, sb), ("secure-boot", "bootloader-required"))

        # Interrupted swap recovery still takes highest priority over bootloader checks.
        interrupted = replace(missing, preparation={"reason": "interrupted"})
        self.assertEqual(
            recovery.repair_step(interrupted, SecureBootState(True, True, True, True, "serial", grub=GrubState())),
            (None, "interrupted"),
        )

        # Unknown Secure Boot or bootloader probe fails closed to Scan again.
        for sb in (
            None,
            SecureBootState(False, False, False, False, None, status=SecureBootStatus.UNKNOWN),
            SecureBootState(True, True, True, True, "serial", grub=None),
            SecureBootState(True, True, True, True, "serial",
                            grub=GrubState(installed=True, active_chain="unknown")),
        ):
            with self.subTest(unknown_sb=sb):
                self.assertEqual(recovery.bootloader_status(missing, sb), (None, "bootloader-unknown"))
                self.assertEqual(recovery.repair_step(missing, sb), ("scan", "bootloader-unknown"))

        # Unsupported UEFI architecture or missing SecureBoot EFI variable cannot switch online.
        for sb in (
            SecureBootState(True, True, True, True, "serial", grub=GrubState(supported=False)),
            SecureBootState(False, False, False, False, None,
                            status=SecureBootStatus.UNSUPPORTED, firmware_reason="secureboot-variable-absent"),
        ):
            with self.subTest(unsupported_sb=sb):
                self.assertEqual(recovery.bootloader_status(missing, sb), (False, "bootloader-unsupported"))
                self.assertEqual(recovery.repair_step(missing, sb), (None, "bootloader-unsupported"))

        # Legacy BIOS is allowed only when anduinos-grub is already installed.
        legacy_sb = SecureBootState(
            False, False, False, False, None,
            status=SecureBootStatus.UNSUPPORTED, firmware_reason="legacy-bios",
        )
        self.assertEqual(recovery.bootloader_status(missing, legacy_sb), (False, "bootloader-unsupported"))
        self.assertEqual(recovery.repair_step(missing, legacy_sb), (None, "bootloader-unsupported"))
        legacy_installed = replace(missing, bootloader_package=PackageState(recovery.BOOTLOADER_PACKAGE, True, "2.1.0-7"))
        self.assertEqual(recovery.bootloader_status(legacy_installed, legacy_sb), (True, "bootloader-ready"))
        self.assertEqual(recovery.repair_step(legacy_installed, legacy_sb), ("prepare", "ready"))

    def test_require_recovery_bootloader_enforces_uefi_and_legacy_bios_contract(self):
        from anduinos_driver_center.core import PackageState
        from anduinos_secureboot.firmware import FirmwareEvidence
        from anduinos_secureboot.model import GrubState, SecureBootStatus

        ready_grub = GrubState(installed=True, signature="valid", enrollment="enrolled",
                               deployment="ready", active_chain="trusted")
        with patch("anduinos_secureboot.firmware.probe_firmware",
                   return_value=FirmwareEvidence(True, SecureBootStatus.ENABLED, "efi")), \
             patch("anduinos_secureboot.grub.inspect_grub", return_value=ready_grub) as inspect:
            recovery.require_recovery_bootloader(runner=object())
            inspect.assert_called_once()

        with patch("anduinos_secureboot.firmware.probe_firmware",
                   return_value=FirmwareEvidence(True, SecureBootStatus.DISABLED, "efi")), \
             patch("anduinos_secureboot.grub.inspect_grub", return_value=GrubState()):
            with self.assertRaisesRegex(RuntimeError, "Switch to AnduinOS Bootloader"):
                recovery.require_recovery_bootloader(runner=object())

        with patch("anduinos_secureboot.firmware.probe_firmware",
                   return_value=FirmwareEvidence(True, SecureBootStatus.ENABLED, "efi")), \
             patch("anduinos_secureboot.grub.inspect_grub", return_value=GrubState(supported=False)):
            with self.assertRaisesRegex(RuntimeError, "not supported"):
                recovery.require_recovery_bootloader(runner=object())

        with patch("anduinos_secureboot.firmware.probe_firmware",
                   return_value=FirmwareEvidence(True, SecureBootStatus.UNKNOWN, "probe-failed")):
            with self.assertRaisesRegex(RuntimeError, "Unable to verify"):
                recovery.require_recovery_bootloader(runner=object())

        with patch("anduinos_secureboot.firmware.probe_firmware",
                   return_value=FirmwareEvidence(False, SecureBootStatus.UNSUPPORTED, "legacy-bios")), \
             patch.object(recovery, "package_state",
                          return_value=PackageState(recovery.BOOTLOADER_PACKAGE, True, "2.1.0-7")):
            recovery.require_recovery_bootloader(runner=object())

        with patch("anduinos_secureboot.firmware.probe_firmware",
                   return_value=FirmwareEvidence(False, SecureBootStatus.UNSUPPORTED, "legacy-bios")), \
             patch.object(recovery, "package_state",
                          return_value=PackageState(recovery.BOOTLOADER_PACKAGE, False, None)):
            with self.assertRaisesRegex(RuntimeError, "cannot be switched online"):
                recovery.require_recovery_bootloader(runner=object())

        with patch("anduinos_secureboot.firmware.probe_firmware",
                   return_value=FirmwareEvidence(True, SecureBootStatus.UNSUPPORTED, "secureboot-variable-absent")):
            with self.assertRaisesRegex(RuntimeError, "cannot be switched online"):
                recovery.require_recovery_bootloader(runner=object())

    def test_recovery_package_action_never_refreshes_sources_or_removes_packages(self):
        from contextlib import nullcontext
        from anduinos_driver_center import recovery_partition
        commands = types.SimpleNamespace(run=unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 0, "ii ", "")))
        with patch.object(recovery_partition, "operation_lock", return_value=nullcontext()), \
             patch.object(recovery, "require_recovery_bootloader") as bootloader_gate, \
             patch.object(recovery, "require_recovery_volume", return_value="uuid"):
            recovery.install_recovery(commands)
        bootloader_gate.assert_called_once_with()
        self.assertEqual(commands.run.call_args_list, [
            unittest.mock.call("apt-get", "install", "-y", "--no-remove", recovery.PACKAGE,
                               stream=True, timeout=None),
            unittest.mock.call("dpkg-query", "-W", "-f=${db:Status-Abbrev}", recovery.PACKAGE)])

    def test_install_and_repair_boot_refuse_when_bootloader_not_ready(self):
        from contextlib import nullcontext
        from anduinos_driver_center import recovery_partition
        commands = types.SimpleNamespace(run=unittest.mock.Mock())
        with patch.object(recovery_partition, "operation_lock", return_value=nullcontext()), \
             patch.object(recovery, "require_recovery_bootloader", side_effect=RuntimeError("bootloader required")), \
             patch.object(recovery, "require_recovery_volume") as volume_gate:
            with self.assertRaisesRegex(RuntimeError, "bootloader required"):
                recovery.install_recovery(commands)
            volume_gate.assert_not_called()
            commands.run.assert_not_called()

        lock_file = Path(self.directory.name, "dpkg-lock")
        lock_file.write_text("")
        real_open = os.open
        with patch.object(recovery_partition, "operation_lock", return_value=nullcontext()), \
             patch("os.open", side_effect=lambda *_args: real_open(lock_file, os.O_RDWR)), \
             patch.object(recovery, "require_recovery_bootloader", side_effect=RuntimeError("bootloader required")), \
             patch.object(recovery, "require_recovery_volume") as volume_gate:
            with self.assertRaisesRegex(RuntimeError, "bootloader required"):
                recovery.repair_boot(commands)
            volume_gate.assert_not_called()
            commands.run.assert_not_called()

    def test_repair_requires_the_current_root_and_a_unique_unmounted_owned_volume(self):
        from anduinos_driver_center import recovery_partition
        root = {"fstype": "btrfs", "fsroot": "/@root", "uuid": "system"}
        disk = {"name": "/dev/vda", "type": "disk"}
        system = {"name": "/dev/vda3", "type": "part", "uuid": "system", "pkname": "/dev/vda"}
        volume = {"name": "/dev/vda4", "type": "part", "fstype": "ext4", "label": "AOS_RECOVERY",
                  "uuid": "11111111-1111-4111-8111-111111111111", "pkname": "/dev/vda"}
        blocks = [disk, system, volume]
        info = {"TYPE": "ext4", "LABEL": "AOS_RECOVERY", "UUID": volume["uuid"]}
        commands = unittest.mock.Mock()
        def text(*args):
            return json.dumps({"filesystems": [root]} if args[0] == "findmnt" else {"blockdevices": blocks})
        commands.text.side_effect = text
        commands.run.return_value = subprocess.CompletedProcess([], 1, "", "")
        with patch.object(recovery_partition, "BINDING", self.binding), \
             patch.object(recovery_partition, "STATE", Path(self.directory.name, "state")), \
             patch.object(recovery_partition, "identity", return_value=info):
            self.assertEqual(recovery.require_recovery_volume(commands), volume["uuid"])
            for binding in ({}, [], {"schema": 1, "root_uuid": "another", "volume_uuid": volume["uuid"]}):
                self.binding.write_text(json.dumps(binding))
                with self.assertRaises(RuntimeError):
                    recovery.require_recovery_volume(commands)
            self.binding.unlink()
            blocks.append(dict(volume))
            with self.assertRaises(RuntimeError):
                recovery.require_recovery_volume(commands)
            blocks.pop()
            commands.run.return_value = subprocess.CompletedProcess([], 0, json.dumps({
                "filesystems": [{"target": "/media/Recovery volume"}]}), "")
            with self.assertRaisesRegex(RuntimeError, "sudo umount -- '/media/Recovery volume'"):
                recovery.require_recovery_volume(commands)
            commands.run.return_value = subprocess.CompletedProcess([], 1, "", "")
            root["fstype"] = "ext4"
            with self.assertRaises(RuntimeError):
                recovery.require_recovery_volume(commands)

    def test_require_recovery_volume_supports_single_layer_luks2_encrypted_root(self):
        from anduinos_driver_center import recovery_partition
        root = {"fstype": "btrfs", "fsroot": "/@root", "uuid": "root-btrfs-uuid"}
        disk = {"name": "/dev/nvme0n1", "type": "disk"}
        luks_part = {"name": "/dev/nvme0n1p5", "type": "part", "fstype": "crypto_LUKS",
                     "uuid": "luks-outer-uuid", "pkname": "/dev/nvme0n1"}
        crypt_root = {"name": "/dev/mapper/anduinos-root", "type": "crypt", "fstype": "btrfs",
                      "uuid": "root-btrfs-uuid", "pkname": "/dev/nvme0n1p5"}
        volume = {"name": "/dev/nvme0n1p4", "type": "part", "fstype": "ext4", "label": "AOS_RECOVERY",
                  "uuid": "22222222-2222-4222-8222-222222222222", "pkname": "/dev/nvme0n1"}
        blocks = [disk, luks_part, crypt_root, volume]
        info = {"TYPE": "ext4", "LABEL": "AOS_RECOVERY", "UUID": volume["uuid"]}
        commands = unittest.mock.Mock()
        commands.text.side_effect = lambda *args: json.dumps(
            {"filesystems": [root]} if args[0] == "findmnt" else {"blockdevices": blocks}
        )
        commands.run.return_value = subprocess.CompletedProcess([], 1, "", "")
        self.binding.write_text(json.dumps({
            "schema": 1,
            "root_uuid": "root-btrfs-uuid",
            "volume_uuid": volume["uuid"],
            "luks_uuid": "luks-outer-uuid",
        }))
        with patch.object(recovery_partition, "BINDING", self.binding), \
             patch.object(recovery_partition, "STATE", Path(self.directory.name, "state")), \
             patch.object(recovery_partition, "identity", return_value=info):
            self.assertEqual(recovery.require_recovery_volume(commands), volume["uuid"])
            self.binding.write_text(json.dumps({
                "schema": 1,
                "root_uuid": "root-btrfs-uuid",
                "volume_uuid": volume["uuid"],
                "luks_uuid": "wrong-luks-uuid",
            }))
            with self.assertRaisesRegex(RuntimeError, "another installation"):
                recovery.require_recovery_volume(commands)

    def test_inspect_partition_reports_encrypted_root_or_existing_volume(self):
        from anduinos_driver_center import recovery_partition
        root = {"fstype": "btrfs", "fsroot": "/@root", "uuid": "root-btrfs-uuid"}
        disk = {"name": "/dev/nvme0n1", "type": "disk"}
        luks_part = {"name": "/dev/nvme0n1p5", "type": "part", "fstype": "crypto_LUKS",
                     "uuid": "luks-outer-uuid", "pkname": "/dev/nvme0n1"}
        crypt_root = {"name": "/dev/mapper/anduinos-root", "type": "crypt", "fstype": "btrfs",
                      "uuid": "root-btrfs-uuid", "pkname": "/dev/nvme0n1p5"}
        volume = {"name": "/dev/nvme0n1p4", "type": "part", "fstype": "ext4", "label": "AOS_RECOVERY",
                  "uuid": "22222222-2222-4222-8222-222222222222", "pkname": "/dev/nvme0n1"}
        blocks = [disk, luks_part, crypt_root]
        commands = unittest.mock.Mock()
        commands.text.side_effect = lambda *args: json.dumps(
            {"filesystems": [root]} if args[0] == "findmnt" else {"blockdevices": blocks}
        )
        with patch.object(recovery_partition, "BINDING", self.binding), \
             patch.object(recovery_partition, "STATE", Path(self.directory.name, "state")), \
             patch.object(recovery_partition.shutil, "which", return_value="/usr/bin/true"):
            self.assertEqual(recovery_partition.inspect_partition(commands), {"reason": "encrypted-root"})
            blocks.append(volume)
            self.assertEqual(recovery_partition.inspect_partition(commands), {"reason": "existing-volume"})
