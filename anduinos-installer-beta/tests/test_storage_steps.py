from installer_core.validation import ExecutionPolicy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fakes import FakeRunner
from helpers import valid_plan as _valid_plan


def _pro_context(*args, **kwargs):
    kwargs.setdefault("execution_policy", ExecutionPolicy.PRO)
    return InstallContext(*args, **kwargs)


def valid_plan(**kwargs):
    kwargs.setdefault("include_recovery", kwargs.get("filesystem", "btrfs") == "btrfs")
    return _valid_plan(**kwargs)
from installer_core.esp import NvramInspection
from installer_core.model import Filesystem, Architecture
from installer_core.steps import InstallContext
from installer_core.storage_steps import MountTargetStep, PrepareStorageStep


class PrepareStorageStepTests(unittest.TestCase):
    def test_rescue_started_after_preflight_blocks_before_storage_mutation(self):
        runner = FakeRunner()
        context = _pro_context(valid_plan(), lambda _message: None)
        with patch("installer_core.storage_steps.require_rescue_center_closed",
                   side_effect=RuntimeError("close Rescue Center normally")):
            with self.assertRaisesRegex(RuntimeError, "close Rescue Center"):
                PrepareStorageStep(runner).execute(context)
        self.assertEqual(runner.commands, [])

    def test_executes_partitioning_before_formatting(self):
        plan = valid_plan()
        runner = FakeRunner()
        context = _pro_context(plan, lambda _message: None)
        step = PrepareStorageStep(runner)

        with patch("installer_core.storage_steps.Path.exists", return_value=True):
            step.execute(context)

        argv = [item[0] for item in runner.commands]
        parted_index = next(i for i, cmd in enumerate(argv) if cmd[0] == "parted")
        btrfs_index = next(
            i for i, cmd in enumerate(argv) if cmd[0] == "mkfs.btrfs"
        )
        self.assertLess(parted_index, btrfs_index)
        self.assertEqual(
            context.values["partition_devices"]["swap"], "/dev/nvme0n1p3"
        )

    def test_preflight_requires_filesystem_tools(self):
        plan = valid_plan()
        runner = FakeRunner()
        context = _pro_context(plan, lambda _message: None)
        PrepareStorageStep(runner).preflight(context)
        self.assertIn("mkfs.btrfs", runner.required)
        self.assertIn("mkswap", runner.required)
        self.assertIn("swapon", runner.required)
        self.assertIn("swapoff", runner.required)
        execution_plan = context.values["erase_disk_execution_plan"]
        self.assertIs(
            context.values["storage_write_set"],
            execution_plan.write_set,
        )

    def test_uefi_erase_preflight_requires_writable_nvram(self):
        context = _pro_context(valid_plan(), lambda _message: None)
        step = PrepareStorageStep(
            FakeRunner(),
            nvram_inspector=lambda _runner: NvramInspection(
                False, "EFI variables are read-only"
            ),
        )
        with self.assertRaisesRegex(
            RuntimeError, "EFI variables are read-only"
        ):
            step.preflight(context)

    def test_recovery_partition_requires_formatter_but_not_optional_package(self):
        for architecture in Architecture:
            with self.subTest(architecture=architecture):
                context = _pro_context(
                    valid_plan(architecture=architecture), lambda _message: None,
                )
                runner = FakeRunner()
                PrepareStorageStep(runner).preflight(context)
                self.assertIn("mkfs.ext4", runner.required)
                self.assertNotIn("/usr/libexec/anduinos-recovery-env", runner.required)

    def test_zero_disk_swap_does_not_require_or_run_mkswap(self):
        plan = valid_plan(swap_size_mib=0)
        runner = FakeRunner()
        context = _pro_context(plan, lambda _message: None)
        step = PrepareStorageStep(runner)
        step.preflight(context)
        self.assertNotIn("mkswap", runner.required)
        self.assertIn("swapon", runner.required)
        self.assertIn("swapoff", runner.required)
        with patch("installer_core.storage_steps.Path.exists", return_value=True):
            step.execute(context)
        self.assertNotIn("swap", context.values["partition_devices"])
        self.assertFalse(
            any(
                command[0][0] == "mkswap"
                for command in runner.commands
            )
        )

    def test_execute_reuses_the_preflight_execution_plan(self):
        plan = valid_plan()
        runner = FakeRunner()
        context = _pro_context(plan, lambda _message: None)
        step = PrepareStorageStep(runner)
        step.preflight(context)
        frozen = context.values["erase_disk_execution_plan"]

        with patch("installer_core.storage_steps.Path.exists", return_value=True):
            step.execute(context)

        self.assertIs(context.values["erase_disk_execution_plan"], frozen)
        self.assertIs(context.values["layout"], frozen.layout)

    def test_retry_deactivates_only_selected_disk_swap_before_parted(self):
        plan = valid_plan()
        runner = FakeRunner()
        runner.outputs[
            ("swapon", "--show=NAME", "--noheadings", "--raw")
        ] = (
            "/dev/nvme0n1p3\n/swapfile\n/dev/sdb3\n",
            "",
            0,
        )
        logs = []
        context = _pro_context(plan, logs.append)

        with patch("installer_core.storage_steps.Path.exists", return_value=True):
            PrepareStorageStep(runner).execute(context)

        commands = [item[0] for item in runner.commands]
        swapoff = ("swapoff", "/dev/nvme0n1p3")
        first_parted = next(
            command for command in commands if command[0] == "parted"
        )
        self.assertIn(swapoff, commands)
        self.assertLess(commands.index(swapoff), commands.index(first_parted))
        self.assertNotIn(("swapoff", "/swapfile"), commands)
        self.assertNotIn(("swapoff", "/dev/sdb3"), commands)
        self.assertIn("earlier attempt", "\n".join(logs))

    def test_cleanup_deactivates_target_swap_and_refreshes_kernel(self):
        plan = valid_plan()
        runner = FakeRunner()
        runner.outputs[
            ("swapon", "--show=NAME", "--noheadings", "--raw")
        ] = ("/dev/nvme0n1p3\n", "", 0)
        context = _pro_context(
            plan,
            lambda _message: None,
            values={
                "partition_devices": {
                    "swap": "/dev/nvme0n1p3",
                }
            },
        )

        PrepareStorageStep(runner).cleanup(context)

        commands = [item[0] for item in runner.commands]
        self.assertEqual(commands[1], ("swapoff", "/dev/nvme0n1p3"))
        self.assertIn(("partprobe", "/dev/nvme0n1"), commands)
        self.assertIn(("udevadm", "settle", "--timeout=30"), commands)

    def test_retries_partition_table_once_after_kernel_rejects_update(self):
        plan = valid_plan()
        runner = FakeRunner()
        first_partition_command = (
            "parted",
            "--script",
            "/dev/nvme0n1",
            "mklabel",
            "gpt",
        )
        calls = 0
        original_run = runner.run

        def run(command, **kwargs):
            nonlocal calls
            if tuple(command) == first_partition_command:
                calls += 1
                if calls == 1:
                    runner.commands.append((tuple(command), kwargs))
                    return subprocess.CompletedProcess(
                        command,
                        1,
                        "",
                        "unable to inform the kernel of the change",
                    )
            if tuple(command) == ("partprobe", "/dev/nvme0n1"):
                runner.commands.append((tuple(command), kwargs))
                return subprocess.CompletedProcess(
                    command,
                    1,
                    "",
                    "partition table is still in use",
                )
            return original_run(command, **kwargs)

        runner.run = run
        logs = []
        context = _pro_context(plan, logs.append)

        with patch("installer_core.storage_steps.Path.exists", return_value=True):
            PrepareStorageStep(runner).execute(context)

        self.assertEqual(calls, 2)
        self.assertIn("retrying once", "\n".join(logs))


class MountTargetStepTests(unittest.TestCase):
    def test_btrfs_mounts_complete_subvolume_abi_and_efi(self):
        plan = valid_plan()
        runner = FakeRunner()
        context = _pro_context(
            plan,
            lambda _message: None,
            values={
                "partition_devices": {
                    "root": "/dev/nvme0n1p4",
                    "efi-system": "/dev/nvme0n1p2",
                }
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            MountTargetStep(runner, target=target).execute(context)

        commands = [item[0] for item in runner.commands]
        expected = {
            "@root": target,
            "@home": target / "home",
            "@log": target / "var/log",
            "@snapshots": target / ".snapshots",
            "@containers": target / "var/lib/containers",
            "@libvirt": target / "var/lib/libvirt/images",
        }
        for name, mount_path in expected.items():
            self.assertIn(
                (
                    "btrfs",
                    "subvolume",
                    "create",
                    str(target / name),
                ),
                commands,
            )
            self.assertIn(
                (
                    "mount",
                    "-o",
                    f"subvol={name},compress=zstd:3,noatime",
                    "/dev/nvme0n1p4",
                    str(mount_path),
                ),
                commands,
            )
        self.assertIn(
            ("mount", "/dev/nvme0n1p2", str(target / "boot/efi")),
            commands,
        )
        # @libvirt subvolume root receives +C immediately after creation
        libvirt_create_idx = commands.index(
            ("btrfs", "subvolume", "create", str(target / "@libvirt"))
        )
        libvirt_nocow_idx = commands.index(
            ("chattr", "+C", str(target / "@libvirt"))
        )
        umount_top_idx = commands.index(("umount", str(target)))
        self.assertLess(libvirt_create_idx, libvirt_nocow_idx)
        self.assertLess(libvirt_nocow_idx, umount_top_idx)
        # /var/tmp receives +C after @root is mounted
        root_mount_idx = commands.index(
            ("mount", "-o", "subvol=@root,compress=zstd:3,noatime", "/dev/nvme0n1p4", str(target))
        )
        var_tmp_nocow_idx = commands.index(
            ("chattr", "+C", str(target / "var/tmp"))
        )
        self.assertLess(root_mount_idx, var_tmp_nocow_idx)
        # Container subvolume and other subvolumes stay CoW
        for cow_subvol in ("@root", "@home", "@log", "@snapshots", "@containers"):
            self.assertNotIn(("chattr", "+C", str(target / cow_subvol)), commands)

    def test_ext4_mount_skips_btrfs_nocow_commands(self):
        plan = valid_plan(filesystem=Filesystem.EXT4)
        runner = FakeRunner()
        context = _pro_context(
            plan,
            lambda _message: None,
            values={
                "partition_devices": {
                    "root": "/dev/nvme0n1p4",
                    "efi-system": "/dev/nvme0n1p2",
                }
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            step = MountTargetStep(runner, target=target)
            runner.outputs[("findmnt", "--noheadings", "--mountpoint", str(target))] = (1, "", "")
            step.preflight(context)
            step.execute(context)

        commands = [item[0] for item in runner.commands]
        self.assertFalse(any(cmd[0] == "chattr" for cmd in commands))

    def test_verifies_every_mount_comes_from_selected_disk(self):
        runner = FakeRunner()
        target = Path("/target-test")
        mounts = [
            target,
            target / "home",
            target / "var/log",
        ]
        expected = {
            target: "/dev/sdb4[/@root]\n",
            target / "boot/efi": "/dev/sdb2\n",
            target / "home": "/dev/sdb4[/@home]\n",
            target / "var/log": "/dev/sdb4[/@log]\n",
        }
        for path, source in expected.items():
            runner.outputs[
                (
                    "findmnt",
                    "--noheadings",
                    "--output",
                    "SOURCE",
                    "--mountpoint",
                    str(path),
                )
            ] = (source, "", 0)
        logs = []
        context = _pro_context(
            valid_plan(),
            logs.append,
            values={
                "partition_devices": {
                    "root": "/dev/sdb4",
                    "efi-system": "/dev/sdb2",
                },
                "target_btrfs_mounts": mounts,
            },
        )

        MountTargetStep(runner, target=target).verify(context)

        self.assertEqual(
            sum("Verified mount source" in item for item in logs),
            len(expected),
        )

    def test_rejects_efi_mounted_from_another_windows_disk(self):
        runner = FakeRunner()
        target = Path("/target-test")
        runner.outputs[
            (
                "findmnt",
                "--noheadings",
                "--output",
                "SOURCE",
                "--mountpoint",
                str(target),
            )
        ] = ("/dev/sdb4\n", "", 0)
        runner.outputs[
            (
                "findmnt",
                "--noheadings",
                "--output",
                "SOURCE",
                "--mountpoint",
                str(target / "boot/efi"),
            )
        ] = ("/dev/sda1\n", "", 0)
        context = _pro_context(
            valid_plan(),
            lambda _message: None,
            values={
                "partition_devices": {
                    "root": "/dev/sdb4",
                    "efi-system": "/dev/sdb2",
                },
                "target_btrfs_mounts": [target],
            },
        )

        with self.assertRaisesRegex(
            RuntimeError, "expected /dev/sdb2, found /dev/sda1"
        ):
            MountTargetStep(runner, target=target).verify(context)

    def test_btrfs_cleanup_unmounts_deepest_mounts_before_root(self):
        runner = FakeRunner()
        target = Path("/target-test")
        mounts = [
            target,
            target / "home",
            target / "var/log",
            target / ".snapshots",
            target / "var/lib/containers",
            target / "var/lib/libvirt/images",
        ]
        context = _pro_context(
            valid_plan(),
            lambda _message: None,
            values={
                "target_efi_mounted": True,
                "target_btrfs_mounts": mounts,
            },
        )
        MountTargetStep(runner, target=target).cleanup(context)
        commands = [item[0] for item in runner.commands]
        self.assertEqual(commands[0], ("umount", "/target-test/boot/efi"))
        self.assertEqual(
            commands[1:],
            [("umount", str(path)) for path in reversed(mounts)],
        )

    def test_cleanup_unmounts_efi_before_root(self):
        plan = valid_plan()
        runner = FakeRunner()
        context = _pro_context(
            plan,
            lambda _message: None,
            values={
                "target_efi_mounted": True,
                "target_root_mounted": True,
            },
        )
        target = Path("/target-test")
        MountTargetStep(runner, target=target).cleanup(context)
        commands = [item[0] for item in runner.commands]
        self.assertEqual(commands[0], ("umount", "/target-test/boot/efi"))
        self.assertEqual(commands[1], ("umount", "/target-test"))
