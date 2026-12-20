from contextlib import contextmanager
import json
import shutil
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from anduinos_secureboot import boot_chain as boot
from anduinos_secureboot import grub
from anduinos_secureboot import operations
from anduinos_secureboot.firmware import FirmwareEvidence
from anduinos_secureboot.model import SecureBootStatus


UUID = "12345678-1234-1234-1234-123456789abc"


class Firmware:
    def __init__(self, esp, suffix="x64"):
        self.esp = esp
        self.order = "0000,0007,0003"
        self.current = "0007"
        self.suffix = suffix
        self.loader = f"grub{suffix}.efi"
        self.new = False
        self.fail_order = False
        self.rollback_order = self.order
        self.calls = []
        self.other_entry = ""
        self.fstab_source = "/dev/test1"
        self.boot_uuid = "abcd1234-1234-1234-1234-123456789abc"
        self.boot_prefix = "/boot/grub"
        self.crypt_uuid = "87654321-1234-1234-1234-123456789abc"
        self.hint_uuid = UUID
        self.parts = [{"path": "/dev/test1", "pkname": "/dev/test", "type": "part",
                       "parttype": boot.ESP_TYPE, "partuuid": UUID, "partn": 1}]

    def output(self):
        result = f"BootCurrent: {self.current}\nBootOrder: {self.order}\n"
        result += "Boot0000* Windows Boot Manager HD(1,GPT," + UUID + ",0x800,0x10000)/File(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)\n"
        result += f"Boot0007* AnduinOS HD(1,GPT,{UUID},0x800,0x10000)/File(\\EFI\\AnduinOS\\{self.loader})\n"
        if self.new:
            result += f"Boot0009* AnduinOS HD(1,GPT,{UUID},0x800,0x10000)/File(\\EFI\\AnduinOS\\shim{self.suffix}.efi)\n"
        return result + self.other_entry

    def run(self, args, **kwargs):
        self.calls.append(args)
        output = ""
        if args[0] == "findmnt" and "--noheadings" in args:
            output = self.hint_uuid
        elif args[0] == "findmnt":
            source = self.fstab_source if "--fstab" in args else "/dev/test1"
            output = json.dumps({"filesystems": [{"source": source, "target": str(self.esp), "fstype": "vfat", "options": "rw,nosuid"}]})
        elif args[0] == "grub-probe":
            output = self.crypt_uuid if "--target=cryptodisk_uuid" in args else self.boot_uuid
        elif args[0] == "grub-mkrelpath":
            output = self.boot_prefix
        elif args[0] == "lsblk":
            output = json.dumps({"blockdevices": self.parts})
        elif args == ["dpkg", "--print-architecture"]:
            output = "amd64" if self.suffix == "x64" else "arm64"
        elif args == ["efibootmgr", "--verbose"]:
            output = self.output()
        elif args[:2] == ["efibootmgr", "--create-only"]:
            self.new = True
        elif args[:2] == ["efibootmgr", "--bootorder"]:
            if self.fail_order and args[2] != self.rollback_order:
                return subprocess.CompletedProcess(args, 1, "", "NVRAM full")
            self.order = args[2]
        elif args[-1] == "--delete-bootnum":
            self.new = False
        elif args == ["sync", "-f", str(self.esp)]:
            pass
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, output, "")


class BootChainTests(unittest.TestCase):
    @contextmanager
    def fixture(self, suffix="x64"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            esp = root / "esp"
            vendor = esp / "EFI/AnduinOS"
            vendor.mkdir(parents=True)
            (vendor / "grub.cfg").write_text("search --fs-uuid root; configfile /boot/grub/grub.cfg")
            sources = {}
            for name in (f"shim{suffix}.efi", f"grub{suffix}.efi", f"mm{suffix}.efi"):
                (vendor / name).write_bytes(b"old " + name.encode())
                source = root / name
                source.write_bytes(b"new " + name.encode())
                sources[name] = source
            for name in ("Microsoft/Boot/bootmgfw.efi", f"BOOT/BOOT{suffix.upper()}.EFI"):
                path = esp / "EFI" / name
                path.parent.mkdir(parents=True)
                path.write_bytes(b"foreign loader")
            firmware = Firmware(esp, suffix)
            # Fake only package/signature and dpkg lock boundaries. All disk
            # selection, staging, file replacement and NVRAM logic executes.
            with (patch.object(boot, "payloads", return_value=(sources, 0x8664 if suffix == "x64" else 0xAA64)),
                  patch.object(boot, "EFI", esp),
                  patch.object(boot, "partition_number", return_value=1),
                  patch.object(boot, "verify_image"),
                  patch.object(boot, "open", side_effect=lambda *a: (root / "lock").open("a+"))):
                yield firmware, esp, vendor

    def test_keyboard_setting_updates_both_local_boot_stubs_and_preserves_loaders(self):
        with self.fixture() as (firmware, esp, vendor):
            original = f"anduinos_unlock {firmware.crypt_uuid.replace('-', '')} {firmware.boot_uuid} /boot/grub\n"
            fallback = esp / "EFI/BOOT"
            binary = b"set anduinos_unlock_keyboard=$5"
            for path in (vendor, fallback):
                (path / "grub.cfg").write_text(original)
                (path / "grubx64.efi").write_bytes(binary)
            shutil.copyfile(vendor / "shimx64.efi", fallback / "BOOTX64.EFI")
            with (
                patch.object(grub.os, "geteuid", return_value=0),
                patch.object(operations, "LOCK_FILE", esp.parent / "operation-lock"),
                patch.object(grub, "open", side_effect=lambda *_: (esp.parent / "dpkg-lock").open("a+"), create=True),
                patch.object(grub, "safe_path"),
                patch.object(grub, "signing_material", return_value=(None, esp.parent / "public-cert")),
                patch.object(grub, "verify_signature") as verify,
                patch.object(boot, "unlock_keyboards", return_value={"it": "Italian"}),
            ):
                self.assertEqual(grub.unlock_keyboard_settings("it", firmware, esp)["selected"], "it")
                self.assertEqual(grub.unlock_keyboard_settings(runner=firmware, esp=esp)["selected"], "it")
                verify.assert_called_once()
                for path in (vendor, fallback):
                    self.assertEqual((path / "grub.cfg").read_text(), original.rstrip() + " - it\n")
                    self.assertEqual((path / "grubx64.efi").read_bytes(), binary)
                self.assertEqual(grub.unlock_keyboard_settings("", firmware, esp)["selected"], "")
                for path in (vendor, fallback):
                    self.assertEqual((path / "grub.cfg").read_text(), original)

    def test_unlock_display_setting_updates_both_esp_grubenv_files_and_validates(self):
        with self.fixture() as (firmware, esp, vendor):
            original = f"anduinos_unlock {firmware.crypt_uuid.replace('-', '')} {firmware.boot_uuid} /boot/grub\n"
            fallback = esp / "EFI/BOOT"
            binary = b"unlock-grubenv"
            for path in (vendor, fallback):
                (path / "grub.cfg").write_text(original)
                (path / "grubx64.efi").write_bytes(binary)
            shutil.copyfile(vendor / "shimx64.efi", fallback / "BOOTX64.EFI")
            with (
                patch.object(grub.os, "geteuid", return_value=0),
                patch.object(operations, "LOCK_FILE", esp.parent / "operation-lock"),
                patch.object(grub, "open", side_effect=lambda *_: (esp.parent / "dpkg-lock").open("a+"), create=True),
                patch.object(grub, "safe_path"),
                patch.object(grub, "signing_material", return_value=(None, esp.parent / "public-cert")),
                patch.object(grub, "verify_signature") as verify,
            ):
                initial = grub.unlock_display_settings(runner=firmware, esp=esp)
                self.assertEqual(initial["mode"], "graphical")
                self.assertTrue(initial["supported"])
                self.assertFalse(initial["legacy_stub"])

                # Seed a stale pending=1 flag on both ESP copies to verify
                # unlock_display_settings clears it alongside updating mode.
                dirty = boot.format_grubenv({
                    "anduinos_unlock_mode": "graphical",
                    "anduinos_unlock_gfx_pending": "1",
                })
                for path in (vendor, fallback):
                    (path / boot.UNLOCK_ENV_NAME).write_bytes(dirty)

                updated = grub.unlock_display_settings("text", firmware, esp)
                self.assertEqual(updated["mode"], "text")
                verify.assert_called_once()
                for path in (vendor, fallback):
                    env_file = path / boot.UNLOCK_ENV_NAME
                    self.assertEqual(len(env_file.read_bytes()), 1024)
                    self.assertEqual(
                        boot.read_unlock_env(env_file),
                        {"anduinos_unlock_mode": "text", "anduinos_unlock_gfx_pending": "0"},
                    )
                self.assertEqual(grub.unlock_display_settings(runner=firmware, esp=esp)["mode"], "text")

                restored = grub.unlock_display_settings("graphical", firmware, esp)
                self.assertEqual(restored["mode"], "graphical")
                for path in (vendor, fallback):
                    self.assertEqual(
                        boot.read_unlock_env(path / boot.UNLOCK_ENV_NAME),
                        {"anduinos_unlock_mode": "graphical", "anduinos_unlock_gfx_pending": "0"},
                    )

                with self.assertRaisesRegex(ValueError, "Unsupported"):
                    grub.unlock_display_settings("invalid", firmware, esp)

    def test_unlock_display_setting_handles_legacy_text_stub_safely(self):
        with self.fixture() as (firmware, esp, vendor):
            legacy = (
                f"cryptomount -u {firmware.crypt_uuid.replace('-', '')}\n"
                f"search.fs_uuid {firmware.boot_uuid} root cryptouuid/{firmware.crypt_uuid.replace('-', '')}\n"
                "set prefix=($root)/boot/grub\n"
                "configfile $prefix/grub.cfg\n"
            )
            (vendor / "grub.cfg").write_text(legacy)
            with (
                patch.object(grub.os, "geteuid", return_value=0),
                patch.object(operations, "LOCK_FILE", esp.parent / "operation-lock"),
                patch.object(grub, "open", side_effect=lambda *_: (esp.parent / "dpkg-lock").open("a+"), create=True),
                patch.object(grub, "safe_path"),
            ):
                info = grub.unlock_display_settings(runner=firmware, esp=esp)
                self.assertEqual(info["mode"], "text")
                self.assertFalse(info["supported"])
                self.assertTrue(info["legacy_stub"])
                with self.assertRaisesRegex(ValueError, "legacy"):
                    grub.unlock_display_settings("graphical", firmware, esp)

    def test_grubenv_roundtrip_and_allowlist_filtering(self):
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / boot.UNLOCK_ENV_NAME
            raw = boot.format_grubenv({
                "anduinos_unlock_mode": "text",
                "anduinos_unlock_gfx_pending": "1",
                "evil_prefix": "(hd0,1)/evil",
            })
            self.assertEqual(len(raw), 1024)
            env_path.write_bytes(raw)
            self.assertEqual(
                boot.read_unlock_env(env_path),
                {"anduinos_unlock_mode": "text", "anduinos_unlock_gfx_pending": "1"},
            )
            env_path.write_bytes(b"short")
            with self.assertRaisesRegex(ValueError, "Invalid GRUB environment"):
                boot.read_unlock_env(env_path)

    def test_inspect_boot_display_state_single_source_of_truth(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "grub"
            defaults_dir = root / "grub.d"
            defaults_dir.mkdir()
            esp = root / "efi"
            vendor = esp / "EFI/AnduinOS"
            vendor.mkdir(parents=True)

            defaults.write_text('GRUB_GFXMODE="auto"\n', encoding="utf-8")

            # 1. Unencrypted installation (no unlock stub): follows 99-cfg directly.
            (vendor / "grub.cfg").write_text("search.fs_uuid 1111 root\n", encoding="utf-8")
            unenc = boot.inspect_boot_display_state(defaults, defaults_dir, esp)
            self.assertEqual(unenc["configured_mode"], "automatic")
            self.assertEqual(unenc["effective_mode"], "automatic")
            self.assertFalse(unenc["encrypted_unlock"])
            self.assertNotIn("out_of_band", unenc)

            (defaults_dir / "99-anduinos-control-panel.cfg").write_text(
                'GRUB_TERMINAL_OUTPUT="console"\n', encoding="utf-8"
            )
            unenc_text = boot.inspect_boot_display_state(defaults, defaults_dir, esp)
            self.assertEqual(unenc_text["effective_mode"], "text-console")
            self.assertEqual(unenc_text["effective_unlock_mode"], "text")

            # 2. Encrypted installation: ESP unlock-grubenv is the sole text/graphical authority,
            #    while 99-cfg supplies the graphical resolution preference.
            (vendor / "grub.cfg").write_text(
                "anduinos_unlock aaaa bbbb /@root/boot/grub cccc\n", encoding="utf-8"
            )
            (defaults_dir / "99-anduinos-control-panel.cfg").write_text(
                'GRUB_GFXMODE="1440x900,1280x800,1280x720,1024x768,auto"\n', encoding="utf-8"
            )
            (vendor / boot.UNLOCK_ENV_NAME).write_bytes(
                boot.format_grubenv({"anduinos_unlock_mode": "text", "anduinos_unlock_gfx_pending": "0"})
            )
            enc_text = boot.inspect_boot_display_state(defaults, defaults_dir, esp)
            self.assertEqual(enc_text["configured_mode"], "large-text")
            self.assertEqual(enc_text["effective_mode"], "text-console")
            self.assertEqual(enc_text["effective_unlock_mode"], "text")
            self.assertTrue(enc_text["encrypted_unlock"])

            # 3. Switching back to graphical on ESP immediately restores the preserved resolution.
            (vendor / boot.UNLOCK_ENV_NAME).write_bytes(
                boot.format_grubenv({"anduinos_unlock_mode": "graphical", "anduinos_unlock_gfx_pending": "0"})
            )
            enc_gfx = boot.inspect_boot_display_state(defaults, defaults_dir, esp)
            self.assertEqual(enc_gfx["effective_mode"], "large-text")
            self.assertEqual(enc_gfx["effective_unlock_mode"], "graphical")

            # 4. Leftover GRUB_TERMINAL_OUTPUT="console" in 99-cfg while ESP=graphical maps to automatic.
            (defaults_dir / "99-anduinos-control-panel.cfg").write_text(
                'GRUB_TERMINAL_OUTPUT="console"\n', encoding="utf-8"
            )
            leftover = boot.inspect_boot_display_state(defaults, defaults_dir, esp)
            self.assertEqual(leftover["effective_mode"], "automatic")
            self.assertEqual(leftover["effective_unlock_mode"], "graphical")

            # 5. Legacy cryptomount stub: always reports legacy text mode.
            (vendor / "grub.cfg").write_text("cryptomount -u aaaa\n", encoding="utf-8")
            legacy = boot.inspect_boot_display_state(defaults, defaults_dir, esp)
            self.assertTrue(legacy["legacy_stub"])
            self.assertEqual(legacy["effective_mode"], "text-console")

    def test_both_architectures_deploy_update_and_preserve_other_loaders(self):
        for suffix in ("x64", "aa64"):
            with self.subTest(suffix=suffix), self.fixture(suffix) as (firmware, esp, vendor):
                boot.prepare_boot_chain(firmware, esp)
                self.assertEqual(firmware.order, "0000,0009,0003")
                create = next(call for call in firmware.calls if call[:2] == ["efibootmgr", "--create-only"])
                self.assertEqual(create[-1], rf"\EFI\AnduinOS\shim{suffix}.efi")
                sources = {name: esp.parent / name for name in
                           (f"grub{suffix}.efi", f"shim{suffix}.efi", f"mm{suffix}.efi")}
                for source in sources.values():
                    source.write_bytes(b"updated " + source.name.encode())
                boot.prepare_boot_chain(firmware, esp)
                for name, source in sources.items():
                    self.assertEqual((vendor / name).read_bytes(), source.read_bytes())
                self.assertEqual(sum(call[:2] == ["efibootmgr", "--create-only"] for call in firmware.calls), 1)
                for name in ("Microsoft/Boot/bootmgfw.efi", f"BOOT/BOOT{suffix.upper()}.EFI"):
                    self.assertEqual((esp / "EFI" / name).read_bytes(), b"foreign loader")

    def test_both_architectures_restore_files_when_firmware_update_fails(self):
        for suffix in ("x64", "aa64"):
            with self.subTest(suffix=suffix), self.fixture(suffix) as (firmware, esp, vendor):
                before = {path.name: path.read_bytes() for path in vendor.iterdir()}
                firmware.fail_order = True
                with self.assertRaisesRegex(ValueError, "NVRAM full"):
                    boot.prepare_boot_chain(firmware, esp)
                self.assertEqual(before, {path.name: path.read_bytes() for path in vendor.iterdir()})
                self.assertEqual(firmware.order, "0000,0007,0003")
                self.assertFalse(firmware.new)

    def test_architecture_mismatch_fails_before_esp_or_nvram_writes(self):
        with self.fixture("aa64") as (firmware, esp, vendor):
            firmware.loader = "shimx64.efi"
            before = {path.name: path.read_bytes() for path in vendor.iterdir()}
            with self.assertRaisesRegex(ValueError, "architecture"):
                boot.prepare_boot_chain(firmware, esp)
            self.assertEqual(before, {path.name: path.read_bytes() for path in vendor.iterdir()})
            self.assertFalse(firmware.new)

    def test_nvram_parser_accepts_both_efibootmgr_path_formats(self):
        firmware = Firmware(Path("/boot/efi"))
        legacy = firmware.output()
        modern = legacy.replace("File(", "").replace(".efi)", ".efi")
        self.assertEqual(boot.entries(legacy), boot.entries(modern))
        self.assertEqual(len(boot.entries(modern)), 1)

    def test_legacy_vendor_path_requires_local_uuid_binding_before_repair(self):
        with self.fixture() as (firmware, esp, vendor):
            legacy = esp / 'EFI/AnduinOS-P44'
            vendor.rename(legacy)
            legacy.joinpath('grub.cfg').write_text(
                f'search.fs_uuid {firmware.boot_uuid} root\n'
                f'set prefix=($root){firmware.boot_prefix}\n'
                'configfile $prefix/grub.cfg\n')
            original = firmware.output
            firmware.output = lambda: original().replace('\\EFI\\AnduinOS\\', '\\EFI\\AnduinOS-P44\\')
            boot.prepare_boot_chain(firmware, esp)
            self.assertEqual((legacy / 'grubx64.efi').read_bytes(), b'new grubx64.efi')
            self.assertFalse(vendor.exists())
            self.assertEqual((esp / 'EFI/Microsoft/Boot/bootmgfw.efi').read_bytes(), b'foreign loader')

    def test_unknown_vendor_suffix_does_not_become_an_owned_boot_entry(self):
        output = Firmware(Path('/boot/efi')).output().replace('\\EFI\\AnduinOS\\', '\\EFI\\AnduinOS-other\\')
        self.assertEqual(boot.entries(output), ())

    def test_repair_preserves_foreign_files_and_boot_order_positions(self):
        with self.fixture() as (firmware, esp, vendor):
            boot.prepare_boot_chain(firmware, esp)
            self.assertEqual(firmware.order, "0000,0009,0003")
            self.assertEqual(boot.current_loader(firmware), "shim")
            sync_call = ["sync", "-f", str(esp)]
            create_index = next(i for i, call in enumerate(firmware.calls)
                                if call[:2] == ["efibootmgr", "--create-only"])
            self.assertIn(sync_call, firmware.calls[:create_index])
            self.assertEqual(firmware.calls[-2], sync_call)
            for name in ("shimx64.efi", "grubx64.efi", "mmx64.efi"):
                self.assertEqual((vendor / name).read_bytes(), b"new " + name.encode())
            for name in ("Microsoft/Boot/bootmgfw.efi", "BOOT/BOOTX64.EFI"):
                self.assertEqual((esp / "EFI" / name).read_bytes(), b"foreign loader")
            # Retrying after boot repair but before a reboot is idempotent too.
            times = {p.name: p.stat().st_mtime_ns for p in vendor.iterdir()}
            boot.prepare_boot_chain(firmware, esp)
            firmware.current = "0009"
            boot.prepare_boot_chain(firmware, esp)
            self.assertEqual(times, {p.name: p.stat().st_mtime_ns for p in vendor.iterdir()})
            self.assertEqual(sum(c[:2] == ["efibootmgr", "--create-only"] for c in firmware.calls), 1)

    def test_failed_nvram_update_restores_vendor_files_and_order(self):
        with self.fixture() as (firmware, esp, vendor):
            firmware.fail_order = True
            with self.assertRaisesRegex(ValueError, "NVRAM full"):
                boot.prepare_boot_chain(firmware, esp)
            self.assertEqual(firmware.order, "0000,0007,0003")
            self.assertFalse(firmware.new)
            self.assertEqual((vendor / "shimx64.efi").read_bytes(), b"old shimx64.efi")

    def test_failed_esp_sync_restores_files_before_selecting_loader(self):
        with self.fixture() as (firmware, esp, vendor):
            original = firmware.run
            failures = []

            def run(args, **kwargs):
                if args == ["sync", "-f", str(esp)] and not failures:
                    failures.append(True)
                    return subprocess.CompletedProcess(args, 1, "", "I/O error")
                return original(args, **kwargs)

            firmware.run = run
            with self.assertRaisesRegex(ValueError, "I/O error"):
                boot.prepare_boot_chain(firmware, esp)
            self.assertFalse(firmware.new)
            self.assertEqual(firmware.order, "0000,0007,0003")
            for name in ("grubx64.efi", "shimx64.efi", "mmx64.efi"):
                self.assertEqual((vendor / name).read_bytes(), b"old " + name.encode())
            self.assertIn(["sync", "-f", str(esp)], firmware.calls)

    def test_multiple_esps_fail_before_writes(self):
        with self.fixture() as (firmware, esp, vendor):
            firmware.parts.append({**firmware.parts[0], "path": "/dev/test2"})
            with self.assertRaisesRegex(ValueError, "Multiple"):
                boot.prepare_boot_chain(firmware, esp)
            self.assertFalse(firmware.new)
            self.assertEqual((vendor / "shimx64.efi").read_bytes(), b"old shimx64.efi")

    def test_other_current_boot_entry_is_not_repaired(self):
        with self.fixture() as (firmware, esp, _):
            firmware.current = "0000"
            with self.assertRaisesRegex(ValueError, "identify"):
                boot.prepare_boot_chain(firmware, esp)
            self.assertFalse(firmware.new)

    def bind_local_root(self, firmware, vendor):
        (vendor / "grub.cfg").write_text(
            f"search.fs_uuid {firmware.boot_uuid} root\n"
            f"set prefix=($root)'{firmware.boot_prefix}'\n"
            "configfile $prefix/grub.cfg\n")

    def test_bios_and_generic_efi_boots_update_the_bound_installation(self):
        for suffix, mode in (("x64", "bios"), ("x64", "usb"), ("aa64", "usb"),
                             ("x64", "no-entry"), ("aa64", "no-entry")):
            with self.subTest(suffix=suffix, mode=mode), self.fixture(suffix) as (firmware, esp, vendor):
                self.bind_local_root(firmware, vendor)
                firmware.loader = f"shim{suffix}.efi"
                firmware.current = "0003"
                if mode == "no-entry":
                    firmware.output = lambda: "BootCurrent: 0003\nBootOrder: 0003\n"
                before_order = firmware.order
                with patch.object(boot, "EFI", esp / "not-efi" if mode == "bios" else esp):
                    boot.prepare_boot_chain(firmware, esp)
                self.assertEqual((vendor / f"grub{suffix}.efi").read_bytes(), b"new " + f"grub{suffix}.efi".encode())
                self.assertEqual(firmware.order, before_order)
                self.assertFalse(any(c[:2] in (["efibootmgr", "--create-only"], ["efibootmgr", "--bootorder"])
                                     for c in firmware.calls))
                if mode == "bios":
                    self.assertFalse(any(c[0] == "efibootmgr" for c in firmware.calls))

    def test_owned_portable_chain_updates_and_rolls_back_with_vendor_chain(self):
        for suffix in ("x64", "aa64"):
            for fail in (False, True):
                with self.subTest(suffix=suffix, fail=fail), self.fixture(suffix) as (firmware, esp, vendor):
                    self.bind_local_root(firmware, vendor)
                    fallback = esp / "EFI/BOOT"
                    for name in ("grub.cfg", f"grub{suffix}.efi", f"mm{suffix}.efi"):
                        shutil.copyfile(vendor / name, fallback / name)
                    shutil.copyfile(vendor / f"shim{suffix}.efi", fallback / f"BOOT{suffix.upper()}.EFI")
                    before = {p: p.read_bytes() for d in (vendor, fallback) for p in d.iterdir()}
                    firmware.fail_order = fail
                    if fail:
                        with self.assertRaisesRegex(ValueError, "NVRAM full"):
                            boot.prepare_boot_chain(firmware, esp)
                        self.assertEqual(before, {p: p.read_bytes() for p in before})
                    else:
                        boot.prepare_boot_chain(firmware, esp)
                        for name in (f"grub{suffix}.efi", f"mm{suffix}.efi"):
                            self.assertEqual((fallback / name).read_bytes(), (vendor / name).read_bytes())
                        self.assertEqual((fallback / f"BOOT{suffix.upper()}.EFI").read_bytes(),
                                         (vendor / f"shim{suffix}.efi").read_bytes())
                        boot.prepare_boot_chain(firmware, esp)

    def test_local_grub_stub_cannot_claim_a_foreign_fallback_loader(self):
        with self.fixture() as (firmware, esp, vendor):
            self.bind_local_root(firmware, vendor)
            shutil.copyfile(vendor / "grub.cfg", esp / "EFI/BOOT/grub.cfg")
            with self.assertRaisesRegex(ValueError, "loader requires manual review"):
                boot.prepare_boot_chain(firmware, esp)
            self.assertEqual((esp / "EFI/BOOT/BOOTX64.EFI").read_bytes(), b"foreign loader")
            self.assertEqual((vendor / "shimx64.efi").read_bytes(), b"old shimx64.efi")

    def test_encrypted_root_binding_survives_native_loader_updates(self):
        for suffix in ("x64", "aa64"):
            for prefix in ("/boot/grub", "/@root/boot/grub"):
                with self.subTest(suffix=suffix, prefix=prefix), self.fixture(suffix) as (firmware, esp, vendor):
                    firmware.boot_prefix = prefix
                    firmware.current = "0003"  # Generic/fallback firmware boot.
                    self.bind_local_root(firmware, vendor)
                    ordinary = (vendor / "grub.cfg").read_text()
                    encrypted = "cryptomount -u " + firmware.crypt_uuid.replace("-", "") + "\n" + ordinary
                    (vendor / "grub.cfg").write_text(encrypted)
                    boot.prepare_boot_chain(firmware, esp)
                    self.assertEqual((vendor / "grub.cfg").read_text(), encrypted)
                    self.assertEqual((vendor / f"grub{suffix}.efi").read_bytes(), b"new grub" + suffix.encode() + b".efi")
                    firmware.crypt_uuid = "aaaaaaaa-1234-1234-1234-123456789abc"
                    with self.assertRaisesRegex(ValueError, "encrypted root does not match"):
                        boot.resolve_target(firmware, esp)

    def add_other_installation(self, firmware, vendor, *, chainloaded=True):
        other_uuid = "aaaaaaaa-1234-1234-1234-123456789abc"
        firmware.parts.append({**firmware.parts[0], "path": "/dev/test2", "partuuid": other_uuid})
        firmware.other_entry = f"Boot0008* AnduinOS HD(1,GPT,{other_uuid},0x800,0x10000)/File(\\EFI\\AnduinOS\\grubx64.efi)\n"
        firmware.order = "0000,0008,0007,0003"
        firmware.rollback_order = firmware.order
        if chainloaded:
            firmware.current = "0008"
        (vendor / "grub.cfg").write_text(
            f"search.fs_uuid {firmware.boot_uuid} root hd0,gpt1\n"
            f"set prefix=($root)'{firmware.boot_prefix}'\n"
            "configfile $prefix/grub.cfg\n")

    def test_chainloaded_repair_only_replaces_local_entry_and_preserves_other_esp(self):
        for prefix in ("/boot/grub", "/@/boot/grub"):
            with self.subTest(prefix=prefix), self.fixture() as (firmware, esp, vendor):
                firmware.boot_prefix = prefix
                self.add_other_installation(firmware, vendor)
                foreign = esp.parent / "foreign-esp/EFI/AnduinOS/shimx64.efi"
                foreign.parent.mkdir(parents=True)
                foreign.write_bytes(b"foreign shim")
                boot.prepare_boot_chain(firmware, esp)
                self.assertEqual(firmware.order, "0000,0008,0009,0003")
                self.assertEqual(foreign.read_bytes(), b"foreign shim")
                self.assertEqual(boot.resolve_target(firmware, esp).entry.number, "0009")
                boot.prepare_boot_chain(firmware, esp)
                self.assertEqual(sum(c[:2] == ["efibootmgr", "--create-only"] for c in firmware.calls), 1)

    def test_graphical_unlock_keyboard_is_data_and_preserves_recovery_binding(self):
        inner = "12345678-1234-1234-1234-123456789abc"
        outer = "87654321-4321-4321-4321-cba987654321"
        recovery = "e7777777-4444-4444-4444-444444444444"
        prefix = "/@root/boot/grub"
        original = (f"cryptomount -u {outer}\nsearch.fs_uuid {inner} root\n"
                    f"set prefix=($root){prefix}\nconfigfile $prefix/grub.cfg\n")
        for recovery_id in ("", recovery):
            new = boot.graphical_grub_configuration(original, inner, prefix, outer, recovery_id, keyboard="it")
            self.assertEqual(boot.verify_grub_configuration(new, inner, prefix, outer, recovery_id), "it")
            self.assertEqual(new.split()[-2], recovery_id or "-")
            reset = boot.graphical_grub_configuration(new, inner, prefix, outer, recovery_id)
            self.assertEqual(boot.verify_grub_configuration(reset, inner, prefix, outer, recovery_id), "")
            with self.assertRaises(ValueError):
                boot.verify_grub_configuration(new.replace(" it\n", " ../it\n"), inner, prefix, outer, recovery_id)

    def test_graphical_unlock_keeps_local_binding_and_owned_fallback(self):
        for prefix in ("/boot/grub", "/@root/boot/grub"):
            with self.subTest(prefix=prefix), self.fixture() as (firmware, esp, vendor):
                firmware.boot_prefix = prefix
                self.add_other_installation(firmware, vendor)
                original = "cryptomount -u " + firmware.crypt_uuid + "\n" + (vendor / "grub.cfg").read_text()
                configured = boot.graphical_grub_configuration(
                    original, firmware.boot_uuid, prefix, firmware.crypt_uuid,
                )
                (vendor / "grub.cfg").write_text(configured)
                fallback = esp / "EFI/BOOT"
                fallback.mkdir(parents=True, exist_ok=True)
                (fallback / "grub.cfg").write_text(configured)
                (fallback / "BOOTX64.EFI").write_bytes((vendor / "shimx64.efi").read_bytes())
                self.assertEqual(boot.resolve_target(firmware, esp).device, "/dev/test1")
                self.assertEqual(boot.owned_fallback(
                    firmware, esp, boot.resolve_target(firmware, esp), vendor / "shimx64.efi",
                ), fallback)
                for changed in (configured.replace(firmware.boot_uuid, "wrong-root"),
                                configured.replace(prefix, "/other/boot/grub"),
                                configured.replace(firmware.crypt_uuid.replace("-", ""), "0" * 32),
                                configured + "configfile /other/grub.cfg\n"):
                    with self.assertRaises(ValueError):
                        boot.verify_grub_configuration(changed, firmware.boot_uuid, prefix, firmware.crypt_uuid)
                with self.assertRaises(ValueError):
                    boot.verify_grub_configuration(configured, firmware.boot_uuid, prefix)

    def test_independent_recovery_requires_the_exact_optional_volume(self):
        outer = "12345678-1234-1234-1234-123456789abc"
        inner = "abcdef01-1234-1234-1234-123456789abc"
        recovery = "87654321-1234-1234-1234-123456789abc"
        prefix = "/@root/boot/grub"
        original = (f"cryptomount -u {outer}\n"
                    f"search.fs_uuid {inner} root cryptouuid/{outer.replace('-', '')}\n"
                    f"set prefix=($root){prefix}\nconfigfile $prefix/grub.cfg\n")
        configured = boot.graphical_grub_configuration(original, inner, prefix, outer, recovery)
        self.assertEqual(configured.split(), [
            "anduinos_unlock", outer.replace("-", ""), inner, prefix, recovery,
        ])
        boot.verify_grub_configuration(configured, inner, prefix, outer, recovery)
        for expected in ("", outer):
            with self.assertRaises(ValueError):
                boot.verify_grub_configuration(configured, inner, prefix, outer, expected)
        # Previously installed three-argument stubs continue to verify.
        legacy = boot.graphical_grub_configuration(original, inner, prefix, outer)
        boot.verify_grub_configuration(legacy, inner, prefix, outer, recovery)

    def test_independent_recovery_supports_the_ext4_root_prefix(self):
        outer = "12345678-1234-1234-1234-123456789abc"
        inner = "abcdef01-1234-1234-1234-123456789abc"
        recovery = "87654321-1234-1234-1234-123456789abc"
        prefix = "/boot/grub"
        original = (f"cryptomount -u {outer}\n"
                    f"search.fs_uuid {inner} root cryptouuid/{outer.replace('-', '')}\n"
                    f"set prefix=($root){prefix}\nconfigfile $prefix/grub.cfg\n")
        configured = boot.graphical_grub_configuration(original, inner, prefix, outer, recovery)
        boot.verify_grub_configuration(configured, inner, prefix, outer, recovery)
        with self.assertRaises(ValueError):
            boot.verify_grub_configuration(configured, inner, prefix, outer, outer)
        with self.assertRaises(ValueError):
            boot.graphical_grub_configuration(original, inner, "/other/boot/grub", outer, recovery)

    def test_multi_esp_direct_boot_is_allowed_with_local_binding(self):
        with self.fixture() as (firmware, esp, vendor):
            self.add_other_installation(firmware, vendor, chainloaded=False)
            self.assertEqual(boot.resolve_target(firmware, esp).device, "/dev/test1")

    def test_chainloaded_failed_repair_restores_order_without_changing_other_entry(self):
        with self.fixture() as (firmware, esp, vendor):
            self.add_other_installation(firmware, vendor)
            firmware.fail_order = True
            foreign_entry = firmware.other_entry
            with self.assertRaisesRegex(ValueError, "NVRAM full"):
                boot.prepare_boot_chain(firmware, esp)
            self.assertEqual(firmware.order, "0000,0008,0007,0003")
            self.assertEqual(firmware.other_entry, foreign_entry)
            self.assertFalse(firmware.new)
            self.assertEqual((vendor / "shimx64.efi").read_bytes(), b"old shimx64.efi")

    def test_chainloaded_repair_rejects_wrong_fstab_root_prefix_and_ambiguous_entries(self):
        for scenario in ("fstab", "root", "prefix", "configfile", "extra", "inline", "duplicate-entry"):
            with self.subTest(scenario=scenario), self.fixture() as (firmware, esp, vendor):
                self.add_other_installation(firmware, vendor)
                if scenario == "fstab":
                    firmware.fstab_source = "/dev/test2"
                elif scenario == "duplicate-entry":
                    firmware.new = True
                    firmware.order += ",0009"
                else:
                    cfg = vendor / "grub.cfg"
                    text = cfg.read_text()
                    if scenario == "root":
                        text = text.replace(firmware.boot_uuid, "foreign-root")
                    elif scenario == "prefix":
                        text = text.replace("'/boot/grub'", "'/@other/boot/grub'")
                    elif scenario == "configfile":
                        text = text.replace("$prefix/grub.cfg", "/foreign/grub.cfg")
                    elif scenario == "inline":
                        text = text.replace("hd0,gpt1", "hd0,gpt1; search.fs_uuid foreign root")
                    else:
                        text += "chainloader /EFI/other.efi\n"
                    cfg.write_text(text)
                with self.assertRaises(ValueError):
                    boot.prepare_boot_chain(firmware, esp)
                self.assertEqual((vendor / "shimx64.efi").read_bytes(), b"old shimx64.efi")
                self.assertFalse(any(c[:2] == ["efibootmgr", "--create-only"] for c in firmware.calls))

    def test_multi_installation_loader_hint_never_uses_foreign_bootcurrent(self):
        with self.fixture() as (firmware, esp, vendor):
            self.add_other_installation(firmware, vendor)
            firmware.loader = "shimx64.efi"
            self.assertEqual(boot.current_loader(firmware), "shim")
            self.assertFalse(any(c[0] == "grub-probe" for c in firmware.calls))
            firmware.hint_uuid = "unknown"
            self.assertEqual(boot.current_loader(firmware), "unknown")

    def test_symlink_and_invalid_signature_fail_before_writes(self):
        with self.fixture() as (firmware, esp, vendor):
            with patch.object(boot, "verify_image", side_effect=ValueError("invalid signature")):
                with self.assertRaisesRegex(ValueError, "invalid signature"):
                    boot.prepare_boot_chain(firmware, esp)
            path = vendor / "shimx64.efi"
            path.unlink()
            path.symlink_to(esp / "EFI/BOOT/BOOTX64.EFI")
            with self.assertRaisesRegex(ValueError, "Unsafe"):
                boot.prepare_boot_chain(firmware, esp)
            self.assertEqual(path.read_bytes(), b"foreign loader")
            self.assertFalse(firmware.new)

    def test_setup_mode_reads_efi_attributes_and_rejects_truncated_data(self):
        with tempfile.TemporaryDirectory() as directory:
            efi = Path(directory)
            (efi / "efivars").mkdir()
            var = efi / "efivars" / f"SetupMode-{boot.EFI_GLOBAL}"
            for data, expected in ((b"\x07\0\0\0\1", True), (b"\x07\0\0\0\0", False), (b"\1", None)):
                var.write_bytes(data)
                self.assertIs(boot.setup_mode(efi), expected)

    def test_wrong_pe_architecture_is_rejected_before_signature_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.efi"
            image = bytearray(70)
            image[:2] = b"MZ"
            struct.pack_into("<I", image, 60, 64)
            image[64:68] = b"PE\0\0"
            struct.pack_into("<H", image, 68, 0xAA64)
            path.write_bytes(image)
            with self.assertRaisesRegex(ValueError, "architecture"):
                boot.verify_image(path, 0x8664, None)

    @unittest.skipUnless(Path('/usr/lib/shim/shimx64.efi.signed.latest').is_file()
                         and shutil.which('sbattach') and shutil.which('sbverify'),
                         'requires installed signed amd64 shim and sbsigntool')
    def test_real_signature_detects_modified_executable_body(self):
        from anduinos_secureboot.inspect import SubprocessRunner
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'shim.efi'
            shutil.copyfile('/usr/lib/shim/shimx64.efi.signed.latest', path)
            boot.verify_image(path, 0x8664, SubprocessRunner())
            data = bytearray(path.read_bytes())
            pe_offset = struct.unpack_from('<I', data, 60)[0]
            optional_size = struct.unpack_from('<H', data, pe_offset + 20)[0]
            section = pe_offset + 24 + optional_size
            body = struct.unpack_from('<I', data, section + 20)[0]
            data[body + 16] ^= 1
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                boot.verify_image(path, 0x8664, SubprocessRunner())

    def test_boot_failure_prevents_mok_mutation(self):
        def run(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, "SecureBoot disabled\n", "")
        with (patch.object(operations, "probe_firmware", return_value=FirmwareEvidence(
                  True, SecureBootStatus.DISABLED, "mokutil")),
              patch.object(boot, "prepare_boot_chain", side_effect=ValueError("ambiguous ESP")),
              patch.object(operations, "prepare") as prepare):
            result = operations.execute("prepare", run)
            self.assertFalse(result.ok)
            self.assertEqual(result.steps["boot_chain"].status, "failed")
            prepare.assert_not_called()


if __name__ == "__main__":
    unittest.main()
