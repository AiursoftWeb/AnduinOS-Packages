import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from anduinos_rescue_center.boot import Esp, _boot_files, _efi_spec, _locate_esp, _nvram_entry, _run_streaming_command, diagnose_boot, enroll_boot_mok, repair_boot
from anduinos_rescue_center.model import Partition


IDENTITY = "a" * 64
EFI_IDENTITY = "b" * 64


def partition() -> Partition:
    return Partition(
        path="/dev/sda2", parent="/dev/sda", size_bytes=10**10,
        filesystem="ext4", filesystem_uuid="root-uuid", label="",
        partuuid="root-part", mountpoints=(), identity=IDENTITY,
    )


def prepare_root(root: Path) -> None:
    (root / "usr/lib").mkdir(parents=True)
    (root / "usr/lib/os-release").write_text("ID=anduinos\n", encoding="utf-8")
    (root / "etc").mkdir()
    (root / "etc/fstab").write_text(
        "UUID=1234-ABCD /boot/efi vfat defaults 0 1\n", encoding="utf-8"
    )
    (root / "boot/grub").mkdir(parents=True)
    (root / "boot/vmlinuz-7.0-test").write_bytes(b"kernel")
    (root / "boot/initrd.img-7.0-test").write_bytes(b"initrd")
    (root / "boot/grub/grub.cfg").write_text(
        "menuentry AnduinOS {\n linux /vmlinuz-7.0-test root=UUID=root\n"
        " initrd /initrd.img-7.0-test\n}\n",
        encoding="utf-8",
    )


def prepare_encrypted_root(root: Path, filesystem: str) -> tuple[Partition, Path]:
    prepare_root(root)
    part = replace(partition(), filesystem=filesystem, encrypted=True,
                   container_path="/dev/sda2",
                   luks_uuid="11111111-1111-4111-8111-111111111111")
    (root / "etc/crypttab").write_text(
        f"anduinos-root UUID={part.luks_uuid} none luks,x-initrd.attach\n")
    with (root / "etc/fstab").open("a") as stream:
        stream.write(f"UUID={part.filesystem_uuid} / {filesystem} defaults 0 0\n")
    key = root / "etc/anduinos-luks/machine.key"
    key.parent.mkdir()
    key.write_bytes(b"fixture-public-key"[:1] * 64)
    key.chmod(0o600)
    (root / "usr/lib/anduinos-grub").mkdir()
    suffix = "x64" if __import__("platform").machine() == "x86_64" else "aa64"
    (root / f"usr/lib/anduinos-grub/grub{suffix}.efi").write_bytes(b"function anduinos_unlock {")
    (root / "etc/grub.d").mkdir()
    (root / "etc/grub.d/10_linux").write_text("GRUB_ANDUINOS_CRYPT_HANDOFF")
    return part, key


class BootRepairTests(unittest.TestCase):
    def setUp(self):
        # Existing legacy fixtures contain x64 files, independent of the host.
        # The managed-chain cases below explicitly exercise both architectures.
        self.enterContext(patch("anduinos_rescue_center.boot.platform.machine", return_value="x86_64"))

    def test_own_grub_is_prepared_and_final_signature_checked_on_both_architectures(self):
        for machine, suffix in (("x86_64", "x64"), ("aarch64", "aa64")):
            for failure in (None, "prepare", "first-install-check", "missing-helper"):
                with self.subTest(machine=machine, failure=failure), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    prepare_root(root)
                    tools = ["usr/bin/dracut", "usr/bin/lsinitrd", "usr/sbin/grub-install",
                             "usr/sbin/update-grub"]
                    helper = "/usr/libexec/anduinos-grub-update"
                    if failure != "missing-helper":
                        tools.append(helper.lstrip("/"))
                    for tool in tools:
                        path = root / tool
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(b"tool")
                    (root / "usr/lib/anduinos-grub").mkdir()
                    vendor = root / "boot/efi/EFI/AnduinOS"
                    vendor.mkdir(parents=True)
                    for name in (f"shim{suffix}.efi", f"grub{suffix}.efi", "grub.cfg"):
                        (vendor / name).write_bytes(b"boot")
                    fallback = root / "boot/efi/EFI/BOOT"
                    fallback.mkdir()
                    (fallback / "foreign.efi").write_bytes(b"leave unchanged")
                    esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)
                    calls = []

                    @contextmanager
                    def readonly(*_args, **_kwargs):
                        yield root

                    @contextmanager
                    def opened(*_args, **_kwargs):
                        yield root, partition()

                    def run(command, **_kwargs):
                        calls.append(command)
                        failed = command[-1] == failure
                        return subprocess.CompletedProcess(command, int(failed), "", "invalid EFI signature" if failed else "")

                    report = {"repairable": True, "esp_identity": EFI_IDENTITY, "nvram_entry": False}
                    with (patch("anduinos_rescue_center.boot.diagnose_boot", return_value=report) as diagnosis,
                          patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                          patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                          patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                          patch("anduinos_rescue_center.boot.opened_system", opened),
                          patch("anduinos_rescue_center.boot.platform.machine", return_value=machine),
                          patch("anduinos_rescue_center.boot._firmware_available", return_value=True)):
                        if failure:
                            with self.assertRaises(RuntimeError):
                                repair_boot("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
                            self.assertEqual(diagnosis.call_count, 1, "Failure must not become a successful diagnosis")
                            self.assertFalse(any(c[0] == "efibootmgr" for c in calls))
                            if failure in ("prepare", "missing-helper"):
                                self.assertFalse(any("grub-install" in c for c in calls))
                        else:
                            repair_boot("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
                            prepare = calls.index(["chroot", str(root), helper, "prepare"])
                            install = next(i for i, c in enumerate(calls) if "grub-install" in c)
                            verify = calls.index(["chroot", str(root), helper, "first-install-check"])
                            entry = next(i for i, c in enumerate(calls) if c[0] == "efibootmgr")
                            self.assertLess(prepare, install)
                            self.assertLess(install, verify)
                            self.assertLess(verify, entry)
                            self.assertIn("--no-extra-removable", calls[install])
                            self.assertIn("--no-nvram", calls[install])
                    self.assertEqual((fallback / "foreign.efi").read_bytes(), b"leave unchanged")

    def test_command_output_is_visible_before_the_command_finishes(self):
        lines = []
        output = _run_streaming_command(
            [sys.executable, "-B", "-u", "-c",
             "import time; print('working', flush=True); time.sleep(0.1); print('finished')"],
            3,
            lambda line: lines.append(line),
        )
        self.assertEqual(lines, ["  working", "  finished"])
        self.assertIn("finished", output)

    def test_grub_reference_in_comment_is_not_a_boot_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prepare_root(root)
            (root / "boot/grub/grub.cfg").write_text(
                "# linux /vmlinuz-7.0-test\n# initrd /initrd.img-7.0-test\n",
                encoding="utf-8",
            )
            self.assertFalse(_boot_files(root)[2])

    def test_firmware_entry_must_be_active_ordered_and_match_exact_loader(self):
        esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)

        def check(output):
            def run(command, **_kwargs):
                return subprocess.CompletedProcess(command, 0, output, "")
            return _nvram_entry(esp, run=run)

        valid = ("BootOrder: 0002,0001\n"
                 "Boot0002* AnduinOS HD(1,GPT,1234-ABCD,0x800,0x10000)/"
                 "File(\\EFI\\AnduinOS\\shimx64.efi)\n")
        with patch("anduinos_rescue_center.boot.platform.machine", return_value="x86_64"):
            self.assertTrue(check(valid))
            self.assertFalse(check(valid.replace("shimx64.efi", "grubx64.efi")))
            self.assertIsNone(check(valid.replace("Boot0002*", "Boot0002")))
            self.assertIsNone(check(valid.replace("0002,0001", "0001")))

    def test_efi_partition_must_match_fstab_on_selected_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prepare_root(root)
            self.assertEqual(_efi_spec(root), ("uuid", "1234-abcd"))

        tree = {"blockdevices": [
            {"path": "/dev/sdb", "children": [
                {"path": "/dev/sdb1", "type": "part", "uuid": "1234-ABCD",
                 "fstype": "vfat", "parttype": "c12a7328-f81f-11d2-ba4b-00a0c93ec93b",
                 "partn": 1, "partuuid": "wrong-disk"},
            ]},
            {"path": "/dev/sda", "children": [
                {"path": "/dev/sda1", "type": "part", "uuid": "1234-ABCD",
                 "fstype": "vfat", "parttype": "c12a7328-f81f-11d2-ba4b-00a0c93ec93b",
                 "partn": 1, "partuuid": "correct-disk",
                 "maj:min": "8:1", "size": 104857600, "mountpoints": []},
            ]},
        ]}

        def run(command, **_kwargs):
            return subprocess.CompletedProcess(command, 0, json.dumps(tree), "")

        esp = _locate_esp(partition(), ("uuid", "1234-abcd"), run=run)
        self.assertEqual(esp.path, "/dev/sda1")
        self.assertEqual(esp.partuuid, "correct-disk")
        tree["blockdevices"][1]["children"][0]["parttype"] = "microsoft-basic-data"
        with self.assertRaisesRegex(RuntimeError, "not marked as an EFI"):
            _locate_esp(partition(), ("uuid", "1234-abcd"), run=run)
        tree["blockdevices"][1]["children"][0]["parttype"] = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
        tree["blockdevices"][1]["children"] = []
        with self.assertRaisesRegex(RuntimeError, "selected disk"):
            _locate_esp(partition(), ("uuid", "1234-abcd"), run=run)

    def test_diagnosis_reads_kernel_grub_efi_and_firmware_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            top = Path(directory) / "root"
            efi = Path(directory) / "efi"
            top.mkdir()
            (efi / "EFI/AnduinOS").mkdir(parents=True)
            (efi / "EFI/AnduinOS/shimx64.efi").write_bytes(b"shim")
            (efi / "EFI/AnduinOS/grubx64.efi").write_bytes(b"grub")
            (efi / "EFI/AnduinOS/grub.cfg").write_bytes(b"config")
            prepare_root(top)
            esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)
            seen = []

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                seen.append(path)
                yield top if path == "/dev/sda2" else efi

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", return_value=True),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True)):
                report = diagnose_boot("/dev/sda2", IDENTITY)
            self.assertEqual(seen, ["/dev/sda2", "/dev/sda1"])
            self.assertEqual(report["complete_pairs"], 1)
            self.assertTrue(report["grub_config"])
            self.assertTrue(report["efi_loader"])
            self.assertEqual(report["issues"], [])

    def test_repair_refuses_changed_efi_identity_before_any_write(self):
        with patch("anduinos_rescue_center.boot.diagnose_boot", return_value={
            "repairable": True, "esp_identity": EFI_IDENTITY,
        }), patch("anduinos_rescue_center.boot.opened_system") as opened:
            with self.assertRaisesRegex(RuntimeError, "changed"):
                repair_boot("/dev/sda2", IDENTITY, "c" * 64)
            opened.assert_not_called()

    def test_repair_runs_vendor_only_grub_install_and_verifies_result(self):
        with tempfile.TemporaryDirectory() as directory:
            top = Path(directory) / "root"
            top.mkdir()
            prepare_root(top)
            (top / "usr/lib/modules/stale-kernel").mkdir(parents=True)
            (top / "usr/lib/modules/stale-kernel/modules.dep").write_text("stale")
            for tool in ("usr/bin/dracut", "usr/bin/lsinitrd", "usr/sbin/grub-install", "usr/sbin/update-grub"):
                path = top / tool
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"tool")
            shim = top / "boot/efi/EFI/AnduinOS/shimx64.efi"
            shim.parent.mkdir(parents=True)
            shim.write_bytes(b"shim")
            (shim.parent / "grubx64.efi").write_bytes(b"grub")
            (shim.parent / "grub.cfg").write_bytes(b"config")
            esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)
            commands = []

            @contextmanager
            def readonly(_path, _filesystem, **_kwargs):
                yield top

            @contextmanager
            def opened(*_args, **_kwargs):
                yield top, partition()

            def run(command, **_kwargs):
                commands.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

            report = {"repairable": True, "esp_identity": EFI_IDENTITY,
                      "nvram_entry": True, "esp": "/dev/sda1"}
            with (patch("anduinos_rescue_center.boot.diagnose_boot", return_value=report),
                  patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot.opened_system", opened)):
                repair_boot("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
            self.assertEqual(len(commands), 4)
            self.assertNotIn("--regenerate-all", commands[0])
            version = next((top / "boot").glob("vmlinuz-*")).name.removeprefix("vmlinuz-")
            self.assertEqual(commands[0][-2:], [f"/boot/initrd.img-{version}", version])
            self.assertEqual(commands[1][2:4], ["lsinitrd", "-m"])
            self.assertIn("--no-extra-removable", commands[2])
            self.assertIn("--no-nvram", commands[2])
            self.assertNotIn("EFI/BOOT", " ".join(" ".join(item) for item in commands))

    def test_missing_firmware_entry_is_created_only_on_selected_efi_partition(self):
        with tempfile.TemporaryDirectory() as directory:
            top = Path(directory) / "root"
            top.mkdir()
            prepare_root(top)
            for tool in ("usr/bin/dracut", "usr/bin/lsinitrd", "usr/sbin/grub-install", "usr/sbin/update-grub"):
                path = top / tool
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"tool")
            vendor = top / "boot/efi/EFI/AnduinOS"
            vendor.mkdir(parents=True)
            for name in ("shimx64.efi", "grubx64.efi", "grub.cfg"):
                (vendor / name).write_bytes(b"boot")
            esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)
            calls = []

            @contextmanager
            def readonly(_path, _filesystem, **_kwargs):
                yield top

            @contextmanager
            def opened(*_args, **_kwargs):
                yield top, partition()

            def run(command, **_kwargs):
                calls.append(command)
                return subprocess.CompletedProcess(command, 0, "", "")

            report = {"repairable": True, "esp_identity": EFI_IDENTITY,
                      "nvram_entry": False, "esp": "/dev/sda1"}
            with (patch("anduinos_rescue_center.boot.diagnose_boot", return_value=report),
                  patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot.opened_system", opened)):
                repair_boot("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
            self.assertEqual(calls[4][:7],
                             ["efibootmgr", "--create", "--disk", "/dev/sda",
                              "--part", "1", "--label"])
            self.assertEqual(calls[4][-2:], ["--loader", r"\EFI\AnduinOS\shimx64.efi"])

    def test_live_modules_in_rebuilt_initrd_stop_repair_before_grub_write(self):
        with tempfile.TemporaryDirectory() as directory:
            top = Path(directory)
            prepare_root(top)
            for tool in ("usr/bin/dracut", "usr/bin/lsinitrd", "usr/sbin/grub-install", "usr/sbin/update-grub"):
                path = top / tool
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"tool")
            esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)
            commands = []

            @contextmanager
            def readonly(_path, _filesystem, **_kwargs):
                yield top

            @contextmanager
            def opened(*_args, **_kwargs):
                yield top, partition()

            def run(command, **_kwargs):
                commands.append(command)
                output = "dmsquash-live\n" if "lsinitrd" in command else ""
                return subprocess.CompletedProcess(command, 0, output, "")

            report = {"repairable": True, "esp_identity": EFI_IDENTITY, "nvram_entry": True}
            with (patch("anduinos_rescue_center.boot.diagnose_boot", return_value=report),
                  patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot.opened_system", opened)):
                with self.assertRaisesRegex(RuntimeError, "Live boot modules"):
                    repair_boot("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
            self.assertEqual([command[2] for command in commands], ["dracut", "lsinitrd"])

    def test_diagnosis_disables_repair_when_firmware_variables_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            top = Path(directory) / "root"
            efi = Path(directory) / "efi"
            top.mkdir()
            efi.mkdir()
            prepare_root(top)
            esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield top if path == "/dev/sda2" else efi

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", return_value=False),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=False)):
                report = diagnose_boot("/dev/sda2", IDENTITY)
            self.assertFalse(report["repairable"])
            self.assertTrue(any("UEFI variables" in issue for issue in report["issues"]))


if __name__ == "__main__":
    unittest.main()

class EncryptedBootRepairTests(unittest.TestCase):
    def test_diagnosis_rejects_missing_or_unusable_machine_key_before_repair_writes(self):
        for filesystem in ("btrfs", "ext4"):
            for state in ("missing", "rejected", "timeout", "accepted"):
                with self.subTest(filesystem=filesystem, state=state), tempfile.TemporaryDirectory() as directory:
                    top = Path(directory) / "root"
                    top.mkdir()
                    part, key = prepare_encrypted_root(top, filesystem)
                    # system_root resolves @root on Btrfs in the real mount.
                    efi = Path(directory) / "efi"
                    vendor = efi / "EFI/AnduinOS"
                    vendor.mkdir(parents=True)
                    for name in ("shimx64.efi", "grubx64.efi", "grub.cfg"):
                        (vendor / name).write_bytes(b"present")
                    if state == "missing":
                        key.unlink()
                    calls = []

                    def run(command, **_kwargs):
                        calls.append(command)
                        if state == "timeout":
                            raise subprocess.TimeoutExpired(command, 30)
                        return subprocess.CompletedProcess(command, 0 if state == "accepted" else 2, "", "")

                    @contextmanager
                    def readonly(path, _filesystem, **_kwargs):
                        yield top if path == part.path else efi

                    esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)
                    with (patch("anduinos_rescue_center.boot.resolve_target", return_value=part),
                          patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                          patch("anduinos_rescue_center.boot.system_root", side_effect=lambda root, _part: root),
                          patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                          patch("anduinos_rescue_center.boot._nvram_entry", return_value=True),
                          patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                          patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=False),
                          patch("anduinos_rescue_center.boot.platform.machine", return_value="x86_64"),
                          patch("anduinos_rescue_center.boot.opened_system") as opened):
                        # Both native payloads keep the test independent of host architecture.
                        (top / "usr/lib/anduinos-grub/grubx64.efi").write_bytes(b"function anduinos_unlock {")
                        report = diagnose_boot(part.path, part.identity, run=run)
                        self.assertEqual(report["repairable"], state == "accepted")
                        if state == "accepted":
                            self.assertEqual(report["issues"], [])
                        else:
                            self.assertTrue(any("unlock key" in issue for issue in report["issues"]))
                            with self.assertRaisesRegex(RuntimeError, "cannot be repaired safely"):
                                repair_boot(part.path, part.identity, EFI_IDENTITY, run=run)
                            opened.assert_not_called()
                    expected = ["cryptsetup", "open", "--type", "luks2", "--test-passphrase",
                                "--key-file", str(key), "--", part.container_path]
                    self.assertEqual(calls, [] if state == "missing" else [expected] * (1 if state == "accepted" else 2))

    def test_repair_rechecks_machine_key_after_diagnosis_before_opening_writable_root(self):
        for filesystem in ("btrfs", "ext4"):
            with self.subTest(filesystem=filesystem), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                part, _key = prepare_encrypted_root(root, filesystem)

                def rejected(command, **_kwargs):
                    return subprocess.CompletedProcess(command, 2, "", "")

                @contextmanager
                def readonly(*_args, **_kwargs):
                    yield root

                with (patch("anduinos_rescue_center.boot.diagnose_boot", return_value={
                          "repairable": True, "esp_identity": EFI_IDENTITY}),
                      patch("anduinos_rescue_center.boot.resolve_target", return_value=part),
                      patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                      patch("anduinos_rescue_center.boot.system_root", return_value=root),
                      patch("anduinos_rescue_center.boot.opened_system") as opened):
                    with self.assertRaisesRegex(RuntimeError, "unlock key"):
                        repair_boot(part.path, part.identity, EFI_IDENTITY, run=rejected)
                    opened.assert_not_called()

    def test_bound_encryption_policy_and_private_key_are_required_without_rewriting_them(self):
        from dataclasses import replace
        from anduinos_rescue_center.boot import _encrypted_inputs
        for filesystem in ('btrfs', 'ext4'):
            with self.subTest(filesystem=filesystem), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                part, key = prepare_encrypted_root(root, filesystem)
                crypttab = root / 'etc/crypttab'
                text = crypttab.read_text()

                def run(command, **_kwargs):
                    return subprocess.CompletedProcess(command, 0, '', '')

                _encrypted_inputs(root, part, run=run)
                self.assertEqual(crypttab.read_text(), text)
                ssd_text = (
                    f"anduinos-root UUID={part.luks_uuid} none "
                    "luks,discard,no-read-workqueue,no-write-workqueue,x-initrd.attach\n"
                )
                crypttab.write_text(ssd_text)
                _encrypted_inputs(root, part, run=run)
                self.assertEqual(crypttab.read_text(), ssd_text)
                crypttab.write_text(text)
                crypttab.write_text(text.replace(part.luks_uuid, '22222222-2222-4222-8222-222222222222'))
                with self.assertRaisesRegex(RuntimeError, 'inconsistent'):
                    _encrypted_inputs(root, part, run=run)
                crypttab.write_text(text)
                key.chmod(0o644)
                with self.assertRaisesRegex(RuntimeError, 'unsafe'):
                    _encrypted_inputs(root, part, run=run)

    def test_graphical_stub_rebind_keeps_root_uuids_and_ram_handoff(self):
        from dataclasses import replace
        from anduinos_rescue_center.boot import _encrypted_output
        outer = '11111111-1111-4111-8111-111111111111'
        for filesystem in ('btrfs', 'ext4'):
            with self.subTest(filesystem=filesystem), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                prepare_root(root)
                part = replace(partition(), filesystem=filesystem, encrypted=True, luks_uuid=outer)
                prefix = '/@root' if filesystem == 'btrfs' else ''
                stub = root / 'boot/efi/EFI/AnduinOS/grub.cfg'
                stub.parent.mkdir(parents=True)
                stub.write_text(f'cryptomount -u {outer.replace("-", "")}\n'
                                f'search.fs_uuid {part.filesystem_uuid} root cryptouuid/{outer.replace("-", "")}\n'
                                f'set prefix=($root){prefix}/boot/grub\nconfigfile $prefix/grub.cfg\n')
                (root / 'boot/grub/grub.cfg').write_text(
                    '### BEGIN /etc/grub.d/10_linux ###\n'
                    f' linux\t/vmlinuz-test root=UUID={part.filesystem_uuid} rd.luks.uuid=luks-{outer}\n'
                    f' initrd\t/initrd-test newc:/anduinos-unlock.key:{prefix}/etc/anduinos-luks/machine.key\n'
                    '### END /etc/grub.d/10_linux ###\n')
                def run(command, **kwargs):
                    value = part.filesystem_uuid if '--target=fs_uuid' in command else outer
                    return subprocess.CompletedProcess(command, 0, value, '')
                _encrypted_output(root, part, run, None)
                self.assertEqual(stub.read_text(), f'anduinos_unlock {outer.replace("-", "")} {part.filesystem_uuid} {prefix}/boot/grub\n')


class BootMokEnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("anduinos_rescue_center.boot.platform.machine", return_value="x86_64"))

    def _prepare_own_grub_target(self, directory: str):
        root = Path(directory) / "root"
        efi = Path(directory) / "efi"
        root.mkdir()
        prepare_root(root)
        (root / "usr/lib/anduinos-grub").mkdir()
        cert = root / "var/lib/anduinos-grub/certificate.der"
        cert.parent.mkdir(parents=True)
        cert.write_bytes(b"DER-CERT-BYTES")
        vendor = efi / "EFI/AnduinOS"
        vendor.mkdir(parents=True)
        for name in ("shimx64.efi", "grubx64.efi", "grub.cfg"):
            (vendor / name).write_bytes(b"boot")
        esp = Esp("/dev/sda1", EFI_IDENTITY, "1234-ABCD", 1, "/dev/sda", False)
        return root, efi, cert, esp

    def test_diagnosis_detects_missing_mok_trust_and_enables_enrollment(self):
        with tempfile.TemporaryDirectory() as directory:
            root, efi, _cert, esp = self._prepare_own_grub_target(directory)

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield root if path == "/dev/sda2" else efi

            def run(command, **_kwargs):
                if command[:2] == ["openssl", "x509"] and "-fingerprint" in command:
                    return subprocess.CompletedProcess(command, 0, "SHA1 Fingerprint=AA:BB:CC:DD\n", "")
                if command[:2] == ["openssl", "x509"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 0, "Signature verification OK\n", "")
                if command == ["mokutil", "--list-enrolled"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command == ["mokutil", "--list-new"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", return_value=True),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=True)):
                report = diagnose_boot("/dev/sda2", IDENTITY, run=run)
            self.assertEqual(report["mok_trust"], "absent")
            self.assertTrue(report["mok_enrollable"])
            self.assertFalse(report["repairable"])
            self.assertTrue(any("boot certificate" in issue for issue in report["issues"]))

    def test_diagnosis_rejects_mismatched_grub_signature_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root, efi, _cert, esp = self._prepare_own_grub_target(directory)

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield root if path == "/dev/sda2" else efi

            def run(command, **_kwargs):
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 1, "", "Signature verification failed")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", return_value=True),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=True)):
                report = diagnose_boot("/dev/sda2", IDENTITY, run=run)
            self.assertEqual(report["mok_trust"], "mismatch")
            self.assertFalse(report["mok_enrollable"])
            self.assertFalse(report["repairable"])

    def test_enroll_boot_mok_queues_verified_public_cert_without_writing_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            root, efi, cert, esp = self._prepare_own_grub_target(directory)
            queued_state = {"pending": False}
            import_inputs = []
            calls = []

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield root if path == "/dev/sda2" else efi

            def run(command, **kwargs):
                calls.append(command)
                if command[:2] == ["openssl", "x509"] and "-fingerprint" in command:
                    return subprocess.CompletedProcess(command, 0, "SHA1 Fingerprint=AA:BB:CC:DD\n", "")
                if command[:2] == ["openssl", "x509"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 0, "Signature verification OK\n", "")
                if command == ["mokutil", "--list-enrolled"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command == ["mokutil", "--list-new"]:
                    out = "SHA1 Fingerprint: aa:bb:cc:dd\n" if queued_state["pending"] else ""
                    return subprocess.CompletedProcess(command, 0, out, "")
                if command[:2] == ["mokutil", "--import"]:
                    self.assertEqual(command[2], str(cert))
                    import_inputs.append(kwargs.get("input"))
                    queued_state["pending"] = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command == ["mokutil", "--timeout", "-1"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", return_value=True),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=True),
                  patch("anduinos_rescue_center.boot.opened_system") as opened):
                report = enroll_boot_mok("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
            opened.assert_not_called()
            self.assertEqual(import_inputs, ["123456\n123456\n"])
            self.assertIn(["mokutil", "--timeout", "-1"], calls)
            self.assertEqual(report["mok_trust"], "pending")
            self.assertFalse(report["mok_enrollable"])

    def test_enroll_boot_mok_rejects_mismatched_signature_and_never_calls_mokutil(self):
        with tempfile.TemporaryDirectory() as directory:
            root, efi, _cert, esp = self._prepare_own_grub_target(directory)
            calls = []

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield root if path == "/dev/sda2" else efi

            def run(command, **_kwargs):
                calls.append(command)
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 1, "", "Signature verification failed")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=True)):
                with self.assertRaisesRegex(RuntimeError, "not signed"):
                    enroll_boot_mok("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
            self.assertFalse(any(c[:2] == ["mokutil", "--import"] for c in calls))

    def test_diagnosis_allows_rebuild_on_esp_mismatch_when_unified_mok_is_enrolled(self):
        with tempfile.TemporaryDirectory() as directory:
            root, efi, _cert, esp = self._prepare_own_grub_target(directory)

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield root if path == "/dev/sda2" else efi

            def run(command, **_kwargs):
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 1, "", "Signature verification failed")
                if command[:2] == ["openssl", "x509"] and "-text" in command:
                    return subprocess.CompletedProcess(
                        command, 0, "X509v3 Extended Key Usage:\n    Code Signing\n", "",
                    )
                if command[:2] == ["openssl", "x509"] and "-fingerprint" in command:
                    return subprocess.CompletedProcess(command, 0, "SHA1 Fingerprint=AA:BB:CC:DD\n", "")
                if command == ["mokutil", "--list-enrolled"]:
                    return subprocess.CompletedProcess(command, 0, "SHA1 Fingerprint: aa:bb:cc:dd\n", "")
                if command == ["mokutil", "--list-new"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", return_value=True),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=True)):
                report = diagnose_boot("/dev/sda2", IDENTITY, run=run)
            self.assertEqual(report["mok_trust"], "mismatch")
            self.assertFalse(report["mok_enrollable"])
            self.assertTrue(report["repairable"])

    def test_diagnosis_blocks_rebuild_on_esp_mismatch_when_unified_mok_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            root, efi, _cert, esp = self._prepare_own_grub_target(directory)

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield root if path == "/dev/sda2" else efi

            def run(command, **_kwargs):
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 1, "", "Signature verification failed")
                if command[:2] == ["openssl", "x509"] and "-text" in command:
                    return subprocess.CompletedProcess(
                        command, 0, "X509v3 Extended Key Usage:\n    Code Signing\n", "",
                    )
                if command[:2] == ["openssl", "x509"] and "-fingerprint" in command:
                    return subprocess.CompletedProcess(command, 0, "SHA1 Fingerprint=AA:BB:CC:DD\n", "")
                if command in (["mokutil", "--list-enrolled"], ["mokutil", "--list-new"]):
                    return subprocess.CompletedProcess(command, 0, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", return_value=True),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=True)):
                report = diagnose_boot("/dev/sda2", IDENTITY, run=run)
            self.assertEqual(report["mok_trust"], "mismatch")
            self.assertFalse(report["mok_enrollable"])
            self.assertFalse(report["repairable"])

    def test_enroll_boot_mok_restores_missing_nvram_entry_when_vendor_loader_present(self):
        with tempfile.TemporaryDirectory() as directory:
            root, efi, _cert, esp = self._prepare_own_grub_target(directory)
            state = {"pending": False, "nvram": False}
            calls = []

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield root if path == "/dev/sda2" else efi

            def run(command, **_kwargs):
                calls.append(command)
                if command[:2] == ["openssl", "x509"] and "-fingerprint" in command:
                    return subprocess.CompletedProcess(command, 0, "SHA1 Fingerprint=AA:BB:CC:DD\n", "")
                if command[:2] == ["openssl", "x509"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 0, "Signature verification OK\n", "")
                if command == ["mokutil", "--list-enrolled"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command == ["mokutil", "--list-new"]:
                    out = "SHA1 Fingerprint: aa:bb:cc:dd\n" if state["pending"] else ""
                    return subprocess.CompletedProcess(command, 0, out, "")
                if command[:2] == ["mokutil", "--import"]:
                    state["pending"] = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["efibootmgr", "--create"]:
                    state["nvram"] = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", side_effect=lambda *_a, **_k: state["nvram"]),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=True),
                  patch("anduinos_rescue_center.boot.opened_system") as opened):
                report = enroll_boot_mok("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
            opened.assert_not_called()
            self.assertEqual(report["mok_trust"], "pending")
            self.assertTrue(report["nvram_entry"])
            efiboot_creates = [c for c in calls if c[:2] == ["efibootmgr", "--create"]]
            self.assertEqual(len(efiboot_creates), 1)
            self.assertIn("--label", efiboot_creates[0])
            self.assertIn("AnduinOS", efiboot_creates[0])

    def test_enroll_boot_mok_skips_nvram_create_when_vendor_loader_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root, efi, _cert, esp = self._prepare_own_grub_target(directory)
            for item in (efi / "EFI/AnduinOS").iterdir():
                item.unlink()
            state = {"pending": False}
            calls = []

            @contextmanager
            def readonly(path, _filesystem, **_kwargs):
                yield root if path == "/dev/sda2" else efi

            def run(command, **_kwargs):
                calls.append(command)
                if command[:2] == ["openssl", "x509"] and "-text" in command:
                    return subprocess.CompletedProcess(
                        command, 0, "X509v3 Extended Key Usage:\n    Code Signing\n", "",
                    )
                if command[:2] == ["openssl", "x509"] and "-fingerprint" in command:
                    return subprocess.CompletedProcess(command, 0, "SHA1 Fingerprint=AA:BB:CC:DD\n", "")
                if command == ["mokutil", "--list-enrolled"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command == ["mokutil", "--list-new"]:
                    out = "SHA1 Fingerprint: aa:bb:cc:dd\n" if state["pending"] else ""
                    return subprocess.CompletedProcess(command, 0, out, "")
                if command[:2] == ["mokutil", "--import"]:
                    state["pending"] = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (patch("anduinos_rescue_center.boot.resolve_target", return_value=partition()),
                  patch("anduinos_rescue_center.boot.mounted_readonly", readonly),
                  patch("anduinos_rescue_center.boot._locate_esp", return_value=esp),
                  patch("anduinos_rescue_center.boot._nvram_entry", return_value=False),
                  patch("anduinos_rescue_center.boot._firmware_available", return_value=True),
                  patch("anduinos_rescue_center.boot._secure_boot_enabled", return_value=True)):
                report = enroll_boot_mok("/dev/sda2", IDENTITY, EFI_IDENTITY, run=run)
            self.assertEqual(report["mok_trust"], "pending")
            self.assertFalse(any(c[:2] == ["efibootmgr", "--create"] for c in calls))
