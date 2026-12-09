import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from fakes import FakeRunner
from helpers import valid_inventory, valid_plan
from installer_core.bootloader import (
    InstallBootloaderStep,
    _portable_fallback_paths,
)
from installer_core.model import Architecture, DiskIdentity
from installer_core.other_systems import (
    WINDOWS_GRUB_SCRIPT,
    WINDOWS_LOADER_RELATIVE,
    WINDOWS_RTC_ADJTIME,
    WINDOWS_RTC_ADJTIME_CONTENT,
    CheckOtherDiskSystemsStep,
    WindowsBootloader,
    build_windows_grub_script,
    discover_windows_bootloaders,
)
from installer_core.secure_boot import deploy_grub_companions
from installer_core.steps import InstallContext, StepSkipped
from installer_core.storage_inventory import StorageInventory
from test_coexistence import windows_disk


def write_pe(path: Path, machine: int) -> None:
    data = bytearray(70)
    data[:2] = b"MZ"
    data[0x3C:0x40] = (64).to_bytes(4, "little")
    data[64:68] = b"PE\0\0"
    data[68:70] = machine.to_bytes(2, "little")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def external_windows_disk():
    disk = windows_disk()
    identity = replace(
        disk.identity,
        path="/dev/nvme1n1",
        stable_id="serial:external-windows",
    )
    partitions = tuple(
        replace(
            partition,
            identity=replace(
                partition.identity,
                path=f"/dev/nvme1n1p{partition.identity.number}",
            ),
            parent_disk_id=identity.stable_id,
            filesystem_uuid=(
                "ABCD-1234"
                if partition.identity.number == 1
                else partition.filesystem_uuid
            ),
        )
        for partition in disk.partitions
    )
    return replace(disk, identity=identity, partitions=partitions)


class EspMountRunner(FakeRunner):
    def __init__(self, *, machine=0x8664):
        super().__init__()
        self.machine = machine

    def run(self, command, **kwargs):
        command = tuple(command)
        if command and command[0] == "mount":
            write_pe(
                Path(command[-1]) / WINDOWS_LOADER_RELATIVE,
                self.machine,
            )
        return super().run(command, **kwargs)


class OtherSystemDiscoveryTests(unittest.TestCase):
    def test_discovers_windows_loader_on_external_esp_read_only(self):
        plan = valid_plan()
        inventory = StorageInventory(
            (
                valid_inventory(plan).disks[0],
                external_windows_disk(),
            ),
            "inventory",
        )
        runner = EspMountRunner()
        logs = []
        with tempfile.TemporaryDirectory() as directory:
            found = discover_windows_bootloaders(
                inventory,
                target_disk_id=plan.storage.disk.stable_id,
                architecture=Architecture.AMD64,
                runner=runner,
                log=logs.append,
                scratch_root=Path(directory),
            )

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].filesystem_uuid, "ABCD-1234")
        self.assertEqual(found[0].partition_path, "/dev/nvme1n1p1")
        commands = [command for command, _kwargs in runner.commands]
        mount = commands[0]
        self.assertEqual(
            mount[:7],
            (
                "mount",
                "--read-only",
                "--types",
                "vfat",
                "--options",
                "nosuid,nodev,noexec",
                "/dev/nvme1n1p1",
            ),
        )
        self.assertEqual(commands[1][0], "umount")

    def test_rejects_loader_for_another_architecture(self):
        plan = valid_plan()
        inventory = StorageInventory(
            (external_windows_disk(),), "inventory"
        )
        runner = EspMountRunner(machine=0xAA64)
        logs = []
        with tempfile.TemporaryDirectory() as directory:
            found = discover_windows_bootloaders(
                inventory,
                target_disk_id=plan.storage.disk.stable_id,
                architecture=Architecture.AMD64,
                runner=runner,
                log=logs.append,
                scratch_root=Path(directory),
            )

        self.assertEqual(found, ())
        self.assertIn("another architecture", "\n".join(logs))

    def test_shared_target_esp_is_read_without_remounting_or_writing(self):
        for scenario in ("valid", "missing", "wrong-architecture", "wrong-device", "wrong-disk", "wrong-mount"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                esp = Path(directory) / "target/boot/efi"
                esp.mkdir(parents=True)
                if scenario != "missing":
                    write_pe(esp / WINDOWS_LOADER_RELATIVE,
                             0xAA64 if scenario == "wrong-architecture" else 0x8664)
                loader = esp / WINDOWS_LOADER_RELATIVE
                before = loader.read_bytes() if loader.exists() else None
                disk = external_windows_disk()
                partition = replace(disk.partitions[0], mountpoints=(str(esp),))
                # An ESP alone is sufficient; Windows data may be encrypted.
                disk = replace(disk, partitions=(partition,))
                runner = FakeRunner()
                found = discover_windows_bootloaders(
                    StorageInventory((disk,), "inventory"),
                    target_disk_id="other" if scenario == "wrong-disk" else disk.identity.stable_id,
                    target_esp=esp / "wrong" if scenario == "wrong-mount" else esp,
                    target_esp_device="/dev/other" if scenario == "wrong-device" else partition.identity.path,
                    architecture=Architecture.AMD64,
                    runner=runner, log=lambda message: None,
                    scratch_root=Path(directory) / "scratch",
                )
                self.assertEqual(len(found), 1 if scenario == "valid" else 0)
                self.assertEqual(loader.read_bytes() if loader.exists() else None, before)
                self.assertEqual(runner.commands, [])
                if found:
                    self.assertIn("--set=root ABCD-1234", build_windows_grub_script(found))

    def test_target_disk_separate_unmounted_esp_is_scanned_read_only(self):
        disk = external_windows_disk()
        runner = EspMountRunner()
        with tempfile.TemporaryDirectory() as directory:
            found = discover_windows_bootloaders(
                StorageInventory((disk,), "inventory"),
                target_disk_id=disk.identity.stable_id,
                target_esp=Path(directory) / "target/boot/efi",
                target_esp_device="/dev/nvme1n1p5",
                architecture=Architecture.AMD64,
                runner=runner, log=lambda message: None,
                scratch_root=Path(directory) / "scratch",
            )
        self.assertEqual(len(found), 1)
        self.assertIn("--read-only", runner.commands[0][0])
        self.assertEqual(runner.commands[-1][0][0], "umount")

    def test_same_and_other_disk_duplicate_uuids_are_rejected(self):
        disk = external_windows_disk()
        other = replace(disk, identity=replace(disk.identity, stable_id="serial:other"))
        runner = EspMountRunner()
        with tempfile.TemporaryDirectory() as directory:
            found = discover_windows_bootloaders(
                StorageInventory((disk, other), "inventory"),
                target_disk_id=disk.identity.stable_id,
                architecture=Architecture.AMD64,
                runner=runner, log=lambda message: None,
                scratch_root=Path(directory),
            )
        self.assertEqual(found, ())

    def test_generated_entry_is_stable_and_chainloads_windows(self):
        entry = WindowsBootloader(
            disk_stable_id="serial:windows",
            partition_path="/dev/nvme1n1p1",
            partuuid="part-windows",
            filesystem_uuid="ABCD-1234",
        )

        script = build_windows_grub_script((entry,))

        self.assertIn("menuentry 'Windows Boot Manager'", script)
        self.assertIn("--class windows --class os", script)
        self.assertIn(
            "if [ ! -f /usr/lib/python3/dist-packages/anduinos_boot_policy.py ]; then",
            script,
        )
        # Execute the real shell script under BOTH bootloaders:
        # - stock Ubuntu GRUB (policy module absent): emits 10s visible fallback
        # - anduinos-grub (policy module present): omits timeout overrides
        with tempfile.TemporaryDirectory() as directory:
            missing_policy = Path(directory) / "missing_policy.py"
            present_policy = Path(directory) / "present_policy.py"
            present_policy.write_text("# stub\n", encoding="utf-8")

            stock_script = script.replace(
                "/usr/lib/python3/dist-packages/anduinos_boot_policy.py",
                str(missing_policy),
            )
            stock_out = subprocess.run(
                ["sh"], input=stock_script, text=True, capture_output=True, check=True
            ).stdout
            self.assertIn("set timeout_style=menu", stock_out)
            self.assertIn("set timeout=10", stock_out)
            self.assertIn("menuentry 'Windows Boot Manager'", stock_out)

            native_script = script.replace(
                "/usr/lib/python3/dist-packages/anduinos_boot_policy.py",
                str(present_policy),
            )
            native_out = subprocess.run(
                ["sh"], input=native_script, text=True, capture_output=True, check=True
            ).stdout
            self.assertNotIn("timeout_style", native_out)
            self.assertNotIn("set timeout", native_out)
            self.assertIn("menuentry 'Windows Boot Manager'", native_out)
            if shutil.which("grub-script-check"):
                for output in (stock_out, native_out):
                    subprocess.run(
                        ["grub-script-check"],
                        input=output,
                        text=True,
                        capture_output=True,
                        check=True,
                    )
        self.assertIn(
            "search --no-floppy --fs-uuid --set=root ABCD-1234",
            script,
        )
        self.assertIn(
            "chainloader /EFI/Microsoft/Boot/bootmgfw.efi", script
        )
        self.assertNotIn("bootnext", script)
        self.assertNotIn("/dev/nvme1n1p1", script)

    def test_generated_entry_prefers_bootnext_with_valid_gpt_partuuid_and_keeps_fallback(self):
        uuid = "11223344-5566-7788-99AA-BBCCDDEEFF00"
        entry = WindowsBootloader(
            disk_stable_id="serial:windows",
            partition_path="/dev/nvme1n1p1",
            partuuid=uuid,
            filesystem_uuid="ABCD-1234",
        )
        for arch, suffix in ((Architecture.AMD64, "x64"), (Architecture.ARM64, "aa64")):
            with self.subTest(architecture=arch):
                script = build_windows_grub_script((entry,), architecture=arch)
                self.assertIn(f'if [ -n "${{fw_path}}" -a -f "${{fw_path}}/bootnext{suffix}.efi" ]; then', script)
                self.assertIn(
                    f'if chainloader "${{fw_path}}/bootnext{suffix}.efi" --partuuid {uuid.lower()} --loader /EFI/Microsoft/Boot/bootmgfw.efi; then',
                    script,
                )
                self.assertIn("            boot\n        fi\n    fi", script)
                self.assertIn("search --no-floppy --fs-uuid --set=root ABCD-1234", script)
                self.assertIn("chainloader /EFI/Microsoft/Boot/bootmgfw.efi", script)
                self.assertLess(
                    script.index(f"bootnext{suffix}.efi"),
                    script.index("search --no-floppy --fs-uuid --set=root ABCD-1234"),
                )


class BootNextCompanionDeploymentTests(unittest.TestCase):
    def test_deploy_grub_companions_runs_only_for_native_grub(self):
        for arch, suffix in ((Architecture.AMD64, "x64"), (Architecture.ARM64, "aa64")):
            with self.subTest(architecture=arch), tempfile.TemporaryDirectory() as directory:
                target = Path(directory)
                plan = valid_plan(architecture=arch)
                runner = FakeRunner()
                deploy_grub_companions(runner, target, plan)
                self.assertEqual(runner.commands, [])

                template = target / f"usr/lib/anduinos-grub/grub{suffix}.efi"
                template.parent.mkdir(parents=True)
                template.touch()
                deploy_grub_companions(runner, target, plan)
                self.assertEqual(
                    [cmd for cmd, _kwargs in runner.commands],
                    [("chroot", str(target), "/usr/libexec/anduinos-grub-update", "first-install-companions")],
                )

                failing = FakeRunner()
                failing.outputs[
                    ("chroot", str(target), "/usr/libexec/anduinos-grub-update", "first-install-companions")
                ] = ("", "companion error", 1)
                with self.assertRaisesRegex(RuntimeError, "companion error"):
                    deploy_grub_companions(failing, target, plan)

    def test_portable_fallback_paths_includes_bootnext_before_shim_when_present(self):
        for arch, suffix in ((Architecture.AMD64, "x64"), (Architecture.ARM64, "aa64")):
            with self.subTest(architecture=arch), tempfile.TemporaryDirectory() as directory:
                target = Path(directory)
                plan = valid_plan(architecture=arch)
                vendor = target / "boot/efi/EFI/AnduinOS"
                vendor.mkdir(parents=True)
                without = _portable_fallback_paths(target, plan)
                self.assertFalse(any("bootnext" in dst.name for _src, dst in without))

                (vendor / f"bootnext{suffix}.efi").write_bytes(b"bootnext")
                with_bn = _portable_fallback_paths(target, plan)
                names = [dst.name for _src, dst in with_bn]
                self.assertIn(f"bootnext{suffix}.efi", names)
                self.assertEqual(names[-1], f"BOOT{suffix.upper()}.EFI")

    def test_install_bootloader_deploys_companions_only_after_efi_grub_install(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            for executable in (
                "usr/sbin/grub-install",
                "usr/sbin/update-grub",
                "usr/bin/dracut",
                "usr/bin/lsinitrd",
            ):
                path = target / executable
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            for platform in ("i386-pc", "x86_64-efi", "arm64-efi"):
                info = target / f"usr/lib/grub/{platform}/modinfo.sh"
                info.parent.mkdir(parents=True, exist_ok=True)
                info.touch()
            (target / "boot/efi").mkdir(parents=True)
            template = target / "usr/lib/anduinos-grub/grubx64.efi"
            template.parent.mkdir(parents=True)
            template.touch()

            runner = FakeRunner()
            runner.outputs[("chroot", str(target), "grub-install", "--help")] = (
                "--target=TARGET --recheck --efi-directory=DIR --bootloader-id=ID --no-nvram --no-extra-removable --uefi-secure-boot",
                "",
                0,
            )
            runner.outputs[("blkid", "-s", "PARTUUID", "-o", "value", "/dev/nvme0n1p2")] = (
                "11223344-5566-7788-99aa-bbccddeeff00\n",
                "",
                0,
            )
            runner.outputs[("efibootmgr", "--verbose")] = (
                "BootOrder: 0007\n"
                "Boot0007* AnduinOS HD(2,GPT,11223344-5566-7788-99aa-bbccddeeff00,0x800,0x100000)/File(\\EFI\\AnduinOS\\shimx64.efi)\n",
                "",
                0,
            )
            context = InstallContext(
                valid_plan(architecture=Architecture.AMD64),
                lambda _msg: None,
                values={
                    "target": target,
                    "target_efi_mounted": True,
                    "partition_devices": {"efi-system": "/dev/nvme0n1p2"},
                },
            )
            InstallBootloaderStep(runner).execute(context)
            commands = [cmd for cmd, _kwargs in runner.commands]
            companion_cmd = ("chroot", str(target), "/usr/libexec/anduinos-grub-update", "first-install-companions")
            self.assertEqual(commands.count(companion_cmd), 1)
            efi_install_idx = next(
                i for i, cmd in enumerate(commands)
                if "grub-install" in cmd and "--target=x86_64-efi" in cmd
            )
            self.assertEqual(commands[efi_install_idx + 1], companion_cmd)


class CheckOtherDiskSystemsStepTests(unittest.TestCase):
    def entry(self):
        return WindowsBootloader(
            disk_stable_id="serial:windows",
            partition_path="/dev/nvme1n1p1",
            partuuid="11223344-5566-7788-99aa-bbccddeeff00",
            filesystem_uuid="ABCD-1234",
        )

    def test_writes_only_target_grub_source_and_regenerates_menu(self):
        runner = FakeRunner()
        entry = self.entry()
        logs = []
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "boot/grub").mkdir(parents=True)
            context = InstallContext(
                valid_plan(),
                logs.append,
                values={
                    "target": target,
                    "chroot_environment_ready": True,
                    "partition_devices": {"efi-system": "/dev/sda1"},
                },
            )
            probe = Mock(return_value=(entry,))
            step = CheckOtherDiskSystemsStep(
                runner,
                inventory_probe=lambda: StorageInventory((), "inventory"),
                windows_probe=probe,
            )
            step.preflight(context)
            step.execute(context)
            self.assertEqual(probe.call_args.kwargs["target_esp"], target / "boot/efi")
            self.assertEqual(probe.call_args.kwargs["target_esp_device"], "/dev/sda1")
            script_path = target / WINDOWS_GRUB_SCRIPT
            script = script_path.read_text(encoding="utf-8")
            adjtime_path = target / WINDOWS_RTC_ADJTIME
            (target / "boot/grub/grub.cfg").write_text(
                "menuentry 'AnduinOS' {}\n"
                "# AnduinOS Windows entry: ABCD-1234\n",
                encoding="utf-8",
            )
            step.verify(context)

            self.assertEqual(script_path.stat().st_mode & 0o777, 0o755)
            self.assertIn("Windows Boot Manager", script)
            self.assertIn("bootnextx64.efi", script)
            self.assertFalse(adjtime_path.is_symlink())
            self.assertEqual(adjtime_path.stat().st_mode & 0o777, 0o644)
            self.assertEqual(
                adjtime_path.read_text(encoding="utf-8"),
                WINDOWS_RTC_ADJTIME_CONTENT,
            )
            self.assertTrue(
                any("/etc/adjtime" in line and "local time" in line for line in logs)
            )

        commands = [command for command, _kwargs in runner.commands]
        self.assertEqual(
            commands[-1], ("chroot", str(target), "update-grub")
        )
        self.assertEqual(runner.required, ["mount", "umount", "chroot"])

    def test_no_windows_is_an_expected_skip(self):
        runner = FakeRunner()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            context = InstallContext(
                valid_plan(),
                lambda _message: None,
                values={
                    "target": target,
                    "chroot_environment_ready": True,
                },
            )
            step = CheckOtherDiskSystemsStep(
                runner,
                inventory_probe=lambda: StorageInventory((), "inventory"),
                windows_probe=lambda *_args, **_kwargs: (),
            )

            with self.assertRaisesRegex(StepSkipped, "No UEFI Windows"):
                step.execute(context)

            self.assertFalse((target / WINDOWS_RTC_ADJTIME).exists())

        self.assertEqual(runner.commands, [])

    def test_replaces_existing_utc_adjtime_with_local_when_windows_found(self):
        runner = FakeRunner()
        entry = self.entry()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "boot/grub").mkdir(parents=True)
            adjtime_path = target / WINDOWS_RTC_ADJTIME
            adjtime_path.parent.mkdir(parents=True, exist_ok=True)
            adjtime_path.write_text("0.0 0 0\n0\nUTC\n", encoding="utf-8")
            context = InstallContext(
                valid_plan(),
                lambda _message: None,
                values={
                    "target": target,
                    "chroot_environment_ready": True,
                },
            )
            step = CheckOtherDiskSystemsStep(
                runner,
                inventory_probe=lambda: StorageInventory((), "inventory"),
                windows_probe=Mock(return_value=(entry,)),
            )
            step.execute(context)
            (target / "boot/grub/grub.cfg").write_text(
                "# AnduinOS Windows entry: ABCD-1234\n",
                encoding="utf-8",
            )
            step.verify(context)
            self.assertEqual(
                adjtime_path.read_text(encoding="utf-8"),
                "0.0 0 0\n0\nLOCAL\n",
            )
            self.assertEqual(adjtime_path.stat().st_mode & 0o777, 0o644)

    def test_verify_rejects_invalid_windows_rtc_adjtime(self):
        entry = self.entry()
        cases = ("missing", "utc", "mode", "symlink")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                runner = FakeRunner()
                target = Path(directory)
                (target / "boot/grub").mkdir(parents=True)
                context = InstallContext(
                    valid_plan(),
                    lambda _message: None,
                    values={
                        "target": target,
                        "chroot_environment_ready": True,
                    },
                )
                step = CheckOtherDiskSystemsStep(
                    runner,
                    inventory_probe=lambda: StorageInventory((), "inventory"),
                    windows_probe=Mock(return_value=(entry,)),
                )
                step.execute(context)
                (target / "boot/grub/grub.cfg").write_text(
                    "# AnduinOS Windows entry: ABCD-1234\n",
                    encoding="utf-8",
                )
                adjtime_path = target / WINDOWS_RTC_ADJTIME
                if case == "missing":
                    adjtime_path.unlink()
                elif case == "utc":
                    adjtime_path.write_text("0.0 0 0\n0\nUTC\n", encoding="utf-8")
                elif case == "mode":
                    adjtime_path.chmod(0o600)
                elif case == "symlink":
                    real = target / "etc/adjtime.real"
                    adjtime_path.rename(real)
                    adjtime_path.symlink_to(real)

                with self.assertRaisesRegex(RuntimeError, "/etc/adjtime"):
                    step.verify(context)


if __name__ == "__main__":
    unittest.main()
