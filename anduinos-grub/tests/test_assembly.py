import importlib.util
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("assembly", ROOT / "assemble-efi.py")
assembly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assembly)
generator_spec = importlib.util.spec_from_file_location("linux_generator", ROOT / "patch-linux-generator.py")
linux_generator = importlib.util.module_from_spec(generator_spec)
generator_spec.loader.exec_module(linux_generator)


def pe_fixture(machine=0x8664, signed=False):
    data = bytearray(1024)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<HH", data, 68, machine, 1)
    struct.pack_into("<H", data, 84, 240)
    struct.pack_into("<H", data, 88, 0x20B)
    if signed:
        struct.pack_into("<II", data, 88 + 112 + 32, 900, 8)
    data[328:336] = b".sbat\0\0\0"
    struct.pack_into("<II", data, 328 + 16, 4, 512)
    data[512:516] = b"test"
    return bytes(data)


def module_fixture(name):
    data = bytearray(512)
    data[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<Q", data, 40, 64)
    struct.pack_into("<HHH", data, 58, 64, 2, 0)
    strings = b"\0.shstrtab\0.modname\0"
    struct.pack_into("<IIQQQQIIQQ", data, 64, 1, 3, 0, 0, 256, len(strings), 0, 0, 1, 0)
    encoded = name.encode() + b"\0"
    struct.pack_into("<IIQQQQIIQQ", data, 128, 11, 1, 0, 0, 320, len(encoded), 0, 0, 1, 0)
    data[256:256 + len(strings)] = strings
    data[320:320 + len(encoded)] = encoded
    return bytes(data)


class AssemblyTests(unittest.TestCase):
    def test_encrypted_linux_entries_use_runtime_handoff_for_every_kernel(self):
        # Redirect only the Linux-side credential path into this fixture. GRUB
        # paths still describe the real supported ext4/Btrfs root layouts.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key = root / "machine.key"
            key.write_bytes(os.urandom(64))
            source = '''#!/bin/sh
set -eu
uses_abstraction() { return 0; }
make_system_path_relative_to_its_root() { printf '%s' "$TEST_GRUB_PATH"; }
GRUB_DEVICE_BOOT=/dev/mapper/test-root
for version in current previous; do
  initrd="initrd.img-$version"
  initrd_path=" /boot/microcode /boot/$initrd"
  initrd_path_only_early=
  printf 'initrd %s\\n' "$initrd_path"
done
'''
            script = root / "10_linux"
            script.write_text(linux_generator.patch_generator(source).replace(
                "anduinos_key=/etc/anduinos-luks/machine.key", f"anduinos_key={key}"))
            for prefix in ("", "/@root"):
                environment = dict(
                    os.environ, GRUB_ANDUINOS_CRYPT_HANDOFF="y", GRUB_ENABLE_CRYPTODISK="y",
                    TEST_GRUB_PATH=prefix + "/etc/anduinos-luks/machine.key",
                )
                result = subprocess.run(["sh", str(script)], env=environment,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                for version, line in zip(("current", "previous"), result.stdout.splitlines(), strict=True):
                    self.assertEqual(line.split(), [
                        "initrd", "/boot/microcode", "/boot/initrd.img-" + version,
                        "newc:/anduinos-unlock.key:" + environment["TEST_GRUB_PATH"],
                    ])
                environment["GRUB_ANDUINOS_CRYPT_HANDOFF"] = ""
                ordinary = subprocess.run(["sh", str(script)], env=environment,
                                          capture_output=True, text=True)
                self.assertEqual(ordinary.returncode, 0, ordinary.stderr)
                self.assertNotIn("newc:", ordinary.stdout)
                self.assertIn("/boot/initrd.img-previous", ordinary.stdout)
            key.unlink()
            environment["GRUB_ANDUINOS_CRYPT_HANDOFF"] = "y"
            missing = subprocess.run(["sh", str(script)], env=environment,
                                     capture_output=True, text=True)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("handoff is not ready", missing.stderr)

    def test_upstream_generator_changes_require_review(self):
        for source in ("", linux_generator.ANCHOR * 2,
                       linux_generator.ANCHOR + "# GRUB_ANDUINOS_CRYPT_HANDOFF"):
            with self.assertRaisesRegex(ValueError, "review"):
                linux_generator.patch_generator(source)

    def test_update_hook_accepts_only_the_native_efi_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dpkg = root / "dpkg"
            dpkg.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_ARCH"\n')
            dpkg.chmod(0o755)
            update = root / "update"
            update.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
            update.chmod(0o755)
            hook = root / "hook"
            # Redirect only the privileged update executable into the fixture.
            hook.write_text((ROOT / "scripts/grub-multi-install").read_text().replace(
                "/usr/libexec/anduinos-grub-update", str(update)))
            for arch, target, other in (("amd64", "x86_64-efi", "arm64-efi"),
                                         ("arm64", "arm64-efi", "x86_64-efi")):
                environment = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", TEST_ARCH=arch)
                for arguments in ([], [f"--target={target}"]):
                    with self.subTest(arch=arch, arguments=arguments):
                        result = subprocess.run(["sh", str(hook), *arguments], env=environment,
                                                text=True, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stdout.strip(), "deploy")
                for arguments in ([f"--target={other}"], ["--target=i386-pc"],
                                  [f"--target={target}", "--force"]):
                    result = subprocess.run(["sh", str(hook), *arguments], env=environment,
                                            text=True, capture_output=True)
                    self.assertEqual(result.returncode, 64)
                    self.assertEqual(result.stdout, "")
            environment["TEST_ARCH"] = "riscv64"
            self.assertEqual(subprocess.run(["sh", str(hook)], env=environment,
                                            capture_output=True).returncode, 64)

    def test_reads_both_pe_architectures(self):
        for machine in (0x8664, 0xAA64):
            self.assertEqual(assembly.pe_sections(pe_fixture(machine)),
                             (machine, {".sbat": b"test"}))

    def test_signed_input_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unsigned"):
            assembly.pe_sections(pe_fixture(signed=True))

    def test_truncated_pe_fails_closed(self):
        for size in (0, 2, 60, 90, 350, 513):
            with self.assertRaises(ValueError):
                assembly.pe_sections(pe_fixture()[:size])

    def test_elf_module_names(self):
        for name in ("btrfs", "luks2", "argon2", "peimage"):
            self.assertEqual(assembly.elf_module_name(module_fixture(name)), name)
        with self.assertRaises(ValueError):
            assembly.elf_module_name(module_fixture("../bad"))

    def test_module_table(self):
        body = struct.pack("<II", 1, 16) + b"12345678"
        table = struct.pack("<IIQQ", 0x676D696D, 0, 24, 24 + len(body)) + body
        self.assertEqual(assembly.grub_objects(table), [(1, b"12345678")])
        with self.assertRaises(ValueError):
            assembly.grub_objects(table[:-1])
        malformed = bytearray(table)
        struct.pack_into("<I", malformed, 28, 0)
        with self.assertRaises(ValueError):
            assembly.grub_objects(bytes(malformed))

    def test_sbat_preserves_upstream_generations_without_version_pins(self):
        baseline = ("sbat,1,SBAT,sbat,1,https://example.test/\n"
                    "grub,99,GNU,grub,88.7,https://example.test/\n"
                    "grub.ubuntu,42,Ubuntu,grub2,88.7-9ubuntu6,https://example.test/\n"
                    "grub.peimage,8,Canonical,grub2,88.7-9ubuntu6,https://example.test/\n")
        result = assembly.sbat_with_identity(baseline.encode() + b"\0" * 16, "88.7-9ubuntu6")
        self.assertTrue(result.startswith(baseline))
        self.assertIn("grub.anduinos,1,AnduinOS,anduinos-grub,88.7-9ubuntu6,", result)
        with self.assertRaises(ValueError):
            assembly.sbat_with_identity(b"grub,1,missing,columns", "unused")
        with self.assertRaises(ValueError):
            assembly.sbat_with_identity(result.encode(), "unused")

    def test_bootstrap_exports_fw_path(self):
        bootstrap = (ROOT / "bootstrap.cfg").read_text()
        self.assertIn("export fw_path", bootstrap)

    def test_unlock_scripts_pass_grub_syntax_and_guard_esp_env(self):
        functions = (ROOT / "unlock/functions.cfg").read_text()
        menu = (ROOT / "unlock/menu.cfg").read_text()
        legacy_keyboard = (ROOT / "unlock/legacy-keyboard.cfg").read_text()
        legacy_menu = (ROOT / "unlock/legacy-menu.cfg").read_text()

        # Primary unlock path: zero ESP writes, 1080p cap + auto fallback, silent Esc backdoor, $5 sentinel only.
        self.assertIn('load_env -f "$fw_path/unlock-grubenv" anduinos_unlock_mode', functions)
        self.assertIn("keystatus --shift", functions)
        self.assertIn("elif ! sleep --interruptible 1; then", functions)
        self.assertIn("set gfxmode=1920x1080,auto", functions)
        self.assertIn("source (memdisk)/anduinos-unlock/legacy-keyboard.cfg", functions)
        self.assertIn('anduinos_unlock_legacy "$1" "$2" "$3" "$4" "$5"', functions)
        for removed in (
            "save_env",
            "gfx_pending",
            "auto_fallback",
            "commit_gfx",
            "try_graphics",
            "1280x800",
            "anduinos_unlock_keyboard",
            "anduinos_keyboard_name",
            "anduinos_keyboard_us_tip",
            "anduinos_native_keyboard",
        ):
            self.assertNotIn(removed, functions, f"Unexpected removed symbol in functions.cfg: {removed}")

        # Primary menu.cfg has a single minimal 'Unlock disk' entry.
        # timeout=1 is required so GRUB renders theme.txt before auto-entering; timeout=0 skips the theme.
        self.assertEqual(menu.count("menuentry "), 1)
        self.assertIn("set timeout=1", menu)
        self.assertIn("menuentry 'Unlock disk'", menu)
        self.assertIn("anduinos_unlock_root", menu)
        self.assertNotIn("try_graphics", menu)
        self.assertNotIn("text mode fallback", menu)

        # Isolated legacy $5 path: zero ESP writes, 1080p cap + auto fallback, keeps compatibility probes.
        self.assertTrue(legacy_keyboard.startswith("# ISOLATED LEGACY"))
        self.assertTrue(legacy_menu.startswith("# ISOLATED LEGACY"))
        self.assertIn("set anduinos_unlock_keyboard=$5", legacy_keyboard)
        self.assertIn("anduinos_keyboard_us_tip", legacy_keyboard)
        self.assertIn('load_env -f "$fw_path/unlock-grubenv" anduinos_unlock_mode', legacy_keyboard)
        self.assertIn("elif ! sleep --interruptible 1; then", legacy_keyboard)
        self.assertIn("set gfxmode=1920x1080,auto", legacy_keyboard)
        for forbidden_hint in ("Hold Shift", "Press Esc", "text mode"):
            self.assertNotIn(forbidden_hint, functions, f"Unexpected on-screen hint in functions.cfg: {forbidden_hint}")
        for forbidden_hint in ("Hold Shift", "text mode"):
            self.assertNotIn(forbidden_hint, legacy_keyboard, f"Unexpected on-screen hint in legacy-keyboard.cfg: {forbidden_hint}")
        # Keep boot_menu strictly inside the 30%..30%+400 terminal box at every resolution (incl. 4K).
        theme = (ROOT / "unlock/theme.txt").read_text()
        self.assertIn('terminal-height: "400"', theme)
        self.assertIn("top = 30%+120", theme)
        self.assertIn("height = 160", theme)
        for removed in ("save_env", "gfx_pending", "auto_fallback", "commit_gfx", "try_graphics", "1280x800"):
            self.assertNotIn(removed, legacy_keyboard, f"Unexpected removed symbol in legacy-keyboard.cfg: {removed}")
            self.assertNotIn(removed, legacy_menu, f"Unexpected removed symbol in legacy-menu.cfg: {removed}")

        # Never run bare load_env without the explicit single-variable allowlist.
        for name, text in (("functions.cfg", functions), ("legacy-keyboard.cfg", legacy_keyboard)):
            load_lines = [line.strip() for line in text.splitlines() if line.strip().startswith("load_env ")]
            self.assertEqual(
                load_lines,
                ['load_env -f "$fw_path/unlock-grubenv" anduinos_unlock_mode'],
                f"Unexpected load_env in {name}: {load_lines}",
            )

        if shutil.which("grub-script-check"):
            for script in (
                ROOT / "bootstrap.cfg",
                ROOT / "unlock/functions.cfg",
                ROOT / "unlock/menu.cfg",
                ROOT / "unlock/legacy-keyboard.cfg",
                ROOT / "unlock/legacy-menu.cfg",
                ROOT / "unlock/recovery-menu.cfg",
            ):
                if script.name in ("functions.cfg", "legacy-keyboard.cfg"):
                    # Function-library files define functions only; append a no-op command
                    # so grub-script-check still validates every function body.
                    result = subprocess.run(
                        ["grub-script-check"],
                        input=script.read_text() + "\ntrue\n",
                        capture_output=True, text=True,
                    )
                else:
                    result = subprocess.run(["grub-script-check", str(script)],
                                            capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, f"{script.name}: {result.stderr}")

    def test_us_fallback_tips_cover_all_unlock_keyboards_with_plain_ascii(self):
        rows = (ROOT / "unlock/keyboards.tsv").read_text().splitlines()
        layouts = [line.split("\t")[0] for line in rows if line.strip()]
        for layout in layouts:
            tip = assembly.US_FALLBACK_TIPS.get(layout, "")
            self.assertTrue(tip, f"Missing US fallback tip for {layout}")
            self.assertTrue(tip.isascii(), f"Non-ASCII fallback tip for {layout}: {tip}")
            self.assertFalse(any(ch in tip for ch in ('"', "$", "`", "\\", "\n")))
        self.assertIn("M is on ',' (right of N)", assembly.US_FALLBACK_TIPS["fr"])

    def test_bootnext_compiles_for_both_architectures(self):
        if not (shutil.which("clang") and shutil.which("lld-link")):
            self.skipTest("clang/lld-link not available in test environment")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for target, extra, expected_machine in (
                ("x86_64-unknown-windows", ["-mno-red-zone", "-mno-stack-arg-probe"], 0x8664),
                ("aarch64-unknown-windows", ["-mno-stack-arg-probe"], 0xAA64),
            ):
                with self.subTest(target=target):
                    obj = root / f"{target}.o"
                    efi = root / f"{target}.efi"
                    subprocess.run(
                        ["clang", "-target", target, "-ffreestanding", "-fno-stack-protector",
                         "-fshort-wchar", *extra, "-O2", "-Wall", "-Wextra", "-Werror",
                         "-c", str(ROOT / "bootnext/bootnext.c"), "-o", str(obj)],
                        check=True, capture_output=True, text=True,
                    )
                    subprocess.run(
                        ["lld-link", "/subsystem:efi_application", "/entry:efi_main",
                         "/nodefaultlib", "/nxcompat", "/Brepro", f"/out:{efi}", str(obj)],
                        check=True, capture_output=True, text=True,
                    )
                    assembly.verify_efi_app(efi.read_bytes(), expected_machine)

    def test_project_inputs_follow_suite_and_keep_both_native_tool_payloads(self):
        project = ET.parse(ROOT / "anduinos-grub.aosproj")
        self.assertEqual(project.findtext(".//TargetArchitectures").split(), ["amd64", "arm64"])
        inputs = {node.get("Id"): node for node in project.findall(".//BuildInput")}
        for arch in ("amd64", "arm64"):
            self.assertEqual(inputs["tools-" + arch].get("Arch"), arch)
        for source in project.findall(".//BuildSource"):
            self.assertEqual(source.get("Suites"), "$(SuiteShortName) $(SuiteShortName)-updates $(SuiteShortName)-security")
        self.assertEqual(inputs["bios"].get("Condition"), "'$(Arch)' == 'amd64'")
        self.assertFalse(project.findall(".//IncludeFolder"), "Do not package a shared/stale deploy tree")


if __name__ == "__main__":
    unittest.main()
