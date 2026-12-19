"""Exhaustive unit and integration tests for AnduinOS unified boot policy."""

from __future__ import annotations

import importlib.util
import itertools
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
POLICY_SOURCE = ROOT.parent / "lib/boot_policy.py"
if not POLICY_SOURCE.is_file():
    POLICY_SOURCE = Path("/usr/lib/python3/dist-packages/anduinos_boot_policy.py")

policy_spec = importlib.util.spec_from_file_location(
    "anduinos_boot_policy", POLICY_SOURCE
)
assert policy_spec is not None and policy_spec.loader is not None
bp = importlib.util.module_from_spec(policy_spec)
sys.modules[policy_spec.name] = bp
policy_spec.loader.exec_module(bp)

patch_spec = importlib.util.spec_from_file_location(
    "patch_boot_policy", ROOT / "patch-boot-policy.py"
)
assert patch_spec is not None and patch_spec.loader is not None
patch_mod = importlib.util.module_from_spec(patch_spec)
sys.modules[patch_spec.name] = patch_mod
patch_spec.loader.exec_module(patch_mod)

GRUB_SCRIPT_CHECK = shutil.which("grub-script-check")


def _entry(
    section: str = "10_linux",
    title: str = "AnduinOS",
    entry_id: str | None = "gnulinux-simple-root",
    classes: tuple[str, ...] = ("anduinos", "gnu-linux", "gnu", "os"),
    is_foreign_os: bool = False,
    is_selectable_default: bool = True,
    index: int | None = 0,
) -> bp.BootEntry:
    return bp.BootEntry(
        section=section,
        title=title,
        entry_id=entry_id,
        classes=classes,
        is_foreign_os=is_foreign_os,
        is_selectable_default=is_selectable_default,
        index=index,
    )


def _caps(
    detection: bp.Capability = bp.Capability.AVAILABLE,
    firmware: bp.Capability = bp.Capability.AVAILABLE,
    boot_menu: bp.Capability = bp.Capability.UNAVAILABLE,
) -> bp.BootCapabilities:
    return bp.BootCapabilities(
        persistent_environment=detection,
        boot_failure_detection=detection,
        one_shot_boot=detection,
        reboot_to_firmware=firmware,
        reboot_to_boot_menu=boot_menu,
    )


class PureResolverTests(unittest.TestCase):
    def test_automatic_policy_matrix(self):
        single = (_entry(),)
        multi = (
            _entry(),
            _entry(
                section="42_anduinos_windows",
                title="Windows Boot Manager",
                entry_id="Windows Boot Manager",
                classes=("windows", "os"),
                is_foreign_os=True,
                index=1,
            ),
        )
        req = bp.RequestedBootPolicy(mode=bp.TimeoutMode.AUTOMATIC)
        no_safety = bp.SafetyConstraints()

        # Single OS + failure detection available -> 3s hidden.
        eff = bp.resolve(
            req,
            _caps(bp.Capability.AVAILABLE),
            single,
            no_safety,
            bp.BootFailureState.HEALTHY,
        )
        self.assertEqual(eff.normal_timeout, 3)
        self.assertEqual(eff.normal_style, "hidden")
        self.assertEqual(eff.predicted_timeout, 3)
        self.assertEqual(eff.menu_visibility, bp.MenuVisibility.HIDDEN)
        self.assertFalse(eff.multiple_operating_systems)

        # Single OS + failure detection unavailable (Btrfs / cryptodisk) -> 3s menu.
        for cap in (bp.Capability.UNAVAILABLE, bp.Capability.UNKNOWN):
            eff = bp.resolve(
                req, _caps(cap), single, no_safety, bp.BootFailureState.UNKNOWN
            )
            self.assertEqual(eff.normal_timeout, 3)
            self.assertEqual(eff.normal_style, "menu")
            self.assertEqual(eff.predicted_timeout, 3)
            self.assertEqual(eff.menu_visibility, bp.MenuVisibility.VISIBLE)

        # Multi-OS -> 10s visible menu regardless of failure detection support.
        for cap in bp.Capability:
            eff = bp.resolve(
                req, _caps(cap), multi, no_safety, bp.BootFailureState.HEALTHY
            )
            self.assertEqual(eff.normal_timeout, 10)
            self.assertEqual(eff.normal_style, "menu")
            self.assertEqual(eff.predicted_timeout, 10)
            self.assertEqual(eff.menu_visibility, bp.MenuVisibility.VISIBLE)
            self.assertTrue(eff.multiple_operating_systems)

    def test_explicit_zero_is_honored_even_on_dual_boot(self):
        multi = (
            _entry(),
            _entry(
                section="42_anduinos_windows",
                title="Windows Boot Manager",
                entry_id="Windows Boot Manager",
                classes=("windows", "os"),
                is_foreign_os=True,
                index=1,
            ),
        )
        req = bp.RequestedBootPolicy(mode=bp.TimeoutMode.EXPLICIT, seconds=0)
        eff = bp.resolve(
            req,
            _caps(bp.Capability.UNAVAILABLE),
            multi,
            bp.SafetyConstraints(),
            bp.BootFailureState.UNKNOWN,
        )
        self.assertEqual(eff.normal_timeout, 0)
        self.assertEqual(eff.normal_style, "menu")
        self.assertEqual(eff.predicted_timeout, 0)
        self.assertEqual(eff.menu_visibility, bp.MenuVisibility.HIDDEN)
        self.assertEqual(eff.failure_timeout, 30)

    def test_safety_constraints_enforce_floor_without_shortening_indefinite(self):
        single = (_entry(),)
        safety = bp.SafetyConstraints(
            min_timeout=5,
            require_menu=True,
            sources=("99-anduinos-intel-graphics.cfg",),
        )

        # Explicit 0s raised to 5s visible menu when safety constraint is active.
        eff_zero = bp.resolve(
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.EXPLICIT, seconds=0),
            _caps(bp.Capability.AVAILABLE),
            single,
            safety,
            bp.BootFailureState.HEALTHY,
        )
        self.assertEqual(eff_zero.normal_timeout, 5)
        self.assertEqual(eff_zero.normal_style, "menu")
        self.assertTrue(eff_zero.safety_constrained)
        self.assertEqual(eff_zero.menu_visibility, bp.MenuVisibility.VISIBLE)

        # Automatic single-OS 3s hidden raised to 5s visible menu.
        eff_auto = bp.resolve(
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.AUTOMATIC),
            _caps(bp.Capability.AVAILABLE),
            single,
            safety,
            bp.BootFailureState.HEALTHY,
        )
        self.assertEqual(eff_auto.normal_timeout, 5)
        self.assertEqual(eff_auto.normal_style, "menu")
        self.assertTrue(eff_auto.safety_constrained)

        # Explicit 10s stays 10s.
        eff_ten = bp.resolve(
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.EXPLICIT, seconds=10),
            _caps(bp.Capability.AVAILABLE),
            single,
            safety,
            bp.BootFailureState.HEALTHY,
        )
        self.assertEqual(eff_ten.normal_timeout, 10)
        self.assertEqual(eff_ten.normal_style, "menu")
        self.assertFalse(eff_ten.safety_constrained)

        # Indefinite (-1) must NEVER be shortened to 5s!
        eff_indef = bp.resolve(
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.INDEFINITE),
            _caps(bp.Capability.AVAILABLE),
            single,
            safety,
            bp.BootFailureState.HEALTHY,
        )
        self.assertEqual(eff_indef.normal_timeout, -1)
        self.assertEqual(eff_indef.normal_style, "menu")
        self.assertEqual(eff_indef.predicted_timeout, -1)
        self.assertFalse(eff_indef.safety_constrained)

    def test_detected_boot_failure_takes_highest_priority(self):
        single = (_entry(),)
        eff = bp.resolve(
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.EXPLICIT, seconds=0),
            _caps(bp.Capability.AVAILABLE),
            single,
            bp.SafetyConstraints(),
            bp.BootFailureState.FAILED,
        )
        self.assertEqual(eff.normal_timeout, 0)
        self.assertEqual(eff.failure_timeout, 30)
        self.assertEqual(eff.predicted_timeout, 30)
        self.assertEqual(eff.menu_visibility, bp.MenuVisibility.VISIBLE)

    def test_exhaustive_cartesian_determinism_and_grub_syntax(self):
        requests = (
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.AUTOMATIC),
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.EXPLICIT, seconds=0),
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.EXPLICIT, seconds=3),
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.EXPLICIT, seconds=10),
            bp.RequestedBootPolicy(
                mode=bp.TimeoutMode.EXPLICIT, seconds=3, explicit_style="hidden"
            ),
            bp.RequestedBootPolicy(
                mode=bp.TimeoutMode.EXPLICIT, seconds=4, explicit_style="countdown"
            ),
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.INDEFINITE),
            bp.RequestedBootPolicy(
                mode=bp.TimeoutMode.LEGACY_PENDING, seconds=10, legacy_style="menu"
            ),
            bp.RequestedBootPolicy(
                mode=bp.TimeoutMode.LEGACY_PENDING, seconds=0, legacy_style="hidden"
            ),
            bp.RequestedBootPolicy(mode=bp.TimeoutMode.CUSTOM_UNSUPPORTED),
        )
        entry_sets = (
            (_entry(),),
            (
                _entry(),
                _entry(
                    section="30_os-prober",
                    title="Fedora",
                    entry_id="osprober-gnulinux-simple-fedora",
                    classes=("gnu-linux", "os"),
                    is_foreign_os=True,
                    index=1,
                ),
            ),
        )
        safeties = (
            bp.SafetyConstraints(),
            bp.SafetyConstraints(min_timeout=5, require_menu=True),
        )
        for req, cap, entries, safety, state in itertools.product(
            requests,
            bp.Capability,
            entry_sets,
            safeties,
            bp.BootFailureState,
        ):
            caps = _caps(cap)
            first = bp.resolve(req, caps, entries, safety, state)
            second = bp.resolve(req, caps, entries, safety, state)
            self.assertEqual(first, second)
            block = bp.render_grub_policy_block(
                req,
                first,
                caps,
                original_inner_block="set timeout=5\n",
            )
            if GRUB_SCRIPT_CHECK:
                checked = subprocess.run(
                    [GRUB_SCRIPT_CHECK],
                    input=block + "\nmenuentry 'AnduinOS' {\n  true\n}\n",
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(checked.returncode, 0, checked.stderr)


class MenuAnalysisAndCapabilityTests(unittest.TestCase):
    def test_extra_kernels_recovery_firmware_and_snapshots_are_single_os(self):
        cfg = """
### BEGIN /etc/grub.d/00_header ###
set default=0
### BEGIN ANDUINOS_BOOT_POLICY ###
set timeout=30
### END ANDUINOS_BOOT_POLICY ###
### END /etc/grub.d/00_header ###
### BEGIN /etc/grub.d/01_anduinos_btrfs_snapshots_manager_env ###
if [ -n "${btrfs_snapshots_manager_next_entry}" ]; then
  set default=${btrfs_snapshots_manager_next_entry}
fi
### END /etc/grub.d/01_anduinos_btrfs_snapshots_manager_env ###
### BEGIN /etc/grub.d/10_linux ###
menuentry 'AnduinOS GNU/Linux' --class anduinos --class gnu-linux --class gnu --class os $menuentry_id_option 'gnulinux-simple-uuid1' {
  linux /boot/vmlinuz-6.17
}
submenu 'Advanced options for AnduinOS GNU/Linux' $menuentry_id_option 'gnulinux-advanced-uuid1' {
  menuentry 'AnduinOS, with Linux 6.17' --class gnu-linux --class os $menuentry_id_option 'gnulinux-6.17-advanced-uuid1' {
    linux /boot/vmlinuz-6.17
  }
  menuentry 'AnduinOS, with Linux 6.17 (recovery mode)' --class gnu-linux --class os $menuentry_id_option 'gnulinux-6.17-recovery-uuid1' {
    linux /boot/vmlinuz-6.17 single
  }
  menuentry 'AnduinOS, with Linux 6.14' --class gnu-linux --class os $menuentry_id_option 'gnulinux-6.14-advanced-uuid1' {
    linux /boot/vmlinuz-6.14
  }
}
### END /etc/grub.d/10_linux ###
### BEGIN /etc/grub.d/11_anduinos_display ###
menuentry 'AnduinOS (Display Compatibility)' --class anduinos --class gnu-linux --class gnu --class os $menuentry_id_option 'anduinos-display-compatibility' {
  linux /boot/vmlinuz-6.17 i915.enable_psr=0 xe.enable_psr=0
}
### END /etc/grub.d/11_anduinos_display ###
### BEGIN /etc/grub.d/20_memtest86+ ###
menuentry "Memory test (memtest86+x64.efi)" --class memtest $menuentry_id_option 'memtest86+' {
  chainloader /boot/memtest86+x64.efi
}
### END /etc/grub.d/20_memtest86+ ###
### BEGIN /etc/grub.d/30_uefi-firmware ###
if [ "$grub_platform" = "efi" ]; then
  menuentry 'UEFI Firmware Settings' $menuentry_id_option 'uefi-firmware' {
    fwsetup
  }
fi
### END /etc/grub.d/30_uefi-firmware ###
### BEGIN /etc/grub.d/41_anduinos_btrfs_snapshots_manager ###
submenu 'AnduinOS Snapshots' $menuentry_id_option 'anduinos-snapshots' {
  menuentry 'Snapshot #42' --class anduinos --class os {
    linux /@snapshots/42/boot/vmlinuz
  }
}
### END /etc/grub.d/41_anduinos_btrfs_snapshots_manager ###
"""
        analysis = bp.analyze_grub_cfg(cfg)
        self.assertTrue(analysis.has_mkconfig_structure)
        self.assertTrue(analysis.has_policy_block)
        self.assertFalse(any(e.is_foreign_os for e in analysis.entries))
        self.assertEqual(analysis.external_timeout_sections, ())
        self.assertEqual(analysis.current_default_id, "gnulinux-simple-uuid1")

        # Now add a foreign OS entry and verify multi-OS flips to True.
        dual_cfg = (
            cfg
            + """
### BEGIN /etc/grub.d/42_anduinos_windows ###
if search --no-floppy --fs-uuid --set=anduinos_win_esp 1234-ABCD; then
  if [ -f ($anduinos_win_esp)/EFI/Microsoft/Boot/bootmgfw.efi ]; then
    menuentry 'Windows Boot Manager' --class windows --class os {
      chainloader /EFI/Microsoft/Boot/bootmgfw.efi
    }
  fi
fi
### END /etc/grub.d/42_anduinos_windows ###
"""
        )
        dual_analysis = bp.analyze_grub_cfg(dual_cfg)
        self.assertTrue(any(e.is_foreign_os for e in dual_analysis.entries))
        self.assertEqual(
            [e.entry_id for e in dual_analysis.selectable_entries],
            ["gnulinux-simple-uuid1", "Windows Boot Manager"],
        )

    def test_detects_external_timeout_override_in_custom_script(self):
        cfg = """
### BEGIN /etc/grub.d/00_header ###
### BEGIN ANDUINOS_BOOT_POLICY ###
set timeout=3
### END ANDUINOS_BOOT_POLICY ###
### END /etc/grub.d/00_header ###
### BEGIN /etc/grub.d/40_custom ###
set timeout=25
### END /etc/grub.d/40_custom ###
"""
        analysis = bp.analyze_grub_cfg(cfg)
        self.assertEqual(analysis.external_timeout_sections, ("40_custom",))

    def test_capabilities_probe_actual_grubdir_device_and_logind_separately(self):
        def make_runner(
            fs_out: str, abs_out: str, fw: str = 's "yes"', menu: str = 's "no"'
        ):
            def runner(cmd):
                if "--target=fs" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, fs_out + "\n", "")
                if "--target=abstraction" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, abs_out + "\n", "")
                if cmd[:5] == [
                    "/usr/bin/busctl",
                    "call",
                    "org.freedesktop.login1",
                    "/org/freedesktop/login1",
                    "org.freedesktop.login1.Manager",
                ]:
                    if cmd[5] == "CanRebootToFirmwareSetup":
                        return subprocess.CompletedProcess(cmd, 0, fw + "\n", "")
                    if cmd[5] == "CanRebootToBootLoaderMenu":
                        return subprocess.CompletedProcess(cmd, 0, menu + "\n", "")
                raise AssertionError(f"Unexpected command: {cmd}")

            return runner

        # Plain ext4 /boot/grub (including separate unencrypted /boot over encrypted Btrfs /).
        ext4_caps = bp.detect_capabilities(
            Path("/boot/grub"),
            query_logind=True,
            runner=make_runner("ext2", "", fw='s "yes"', menu='s "no"'),
        )
        self.assertEqual(ext4_caps.persistent_environment, bp.Capability.AVAILABLE)
        self.assertEqual(ext4_caps.boot_failure_detection, bp.Capability.AVAILABLE)
        self.assertEqual(ext4_caps.one_shot_boot, bp.Capability.AVAILABLE)
        self.assertEqual(ext4_caps.reboot_to_firmware, bp.Capability.AVAILABLE)
        self.assertEqual(ext4_caps.reboot_to_boot_menu, bp.Capability.UNAVAILABLE)

        # Polkit-challenged capability ("challenge") is still supported/available!
        challenge_caps = bp.detect_capabilities(
            Path("/boot/grub"),
            query_logind=True,
            runner=make_runner("btrfs", "", fw='s "challenge"', menu='s "na"'),
        )
        self.assertEqual(challenge_caps.boot_failure_detection, bp.Capability.UNAVAILABLE)
        self.assertEqual(challenge_caps.reboot_to_firmware, bp.Capability.AVAILABLE)
        self.assertEqual(challenge_caps.reboot_to_boot_menu, bp.Capability.UNAVAILABLE)

        # LUKS2 + ext4 (/boot/grub inside cryptodisk) -> Unavailable!
        luks_ext4_caps = bp.detect_capabilities(
            Path("/boot/grub"),
            query_logind=True,
            runner=make_runner("ext2", "cryptodisk", fw='s "yes"', menu='s "na"'),
        )
        self.assertEqual(
            luks_ext4_caps.persistent_environment, bp.Capability.UNAVAILABLE
        )
        self.assertEqual(
            luks_ext4_caps.boot_failure_detection, bp.Capability.UNAVAILABLE
        )
        self.assertEqual(luks_ext4_caps.one_shot_boot, bp.Capability.UNAVAILABLE)
        self.assertEqual(luks_ext4_caps.reboot_to_firmware, bp.Capability.AVAILABLE)
        self.assertEqual(
            luks_ext4_caps.reboot_to_boot_menu, bp.Capability.UNAVAILABLE
        )

        # Plain Btrfs /boot/grub -> Unavailable!
        btrfs_caps = bp.detect_capabilities(
            Path("/boot/grub"),
            query_logind=False,
            runner=make_runner("btrfs", ""),
        )
        self.assertEqual(btrfs_caps.boot_failure_detection, bp.Capability.UNAVAILABLE)
        self.assertEqual(btrfs_caps.reboot_to_firmware, bp.Capability.UNKNOWN)
        self.assertEqual(btrfs_caps.reboot_to_boot_menu, bp.Capability.UNKNOWN)


class ConfigMigrationAndIntegrationTests(unittest.TestCase):
    def test_config_parser_never_executes_shell_and_respects_defaults_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            etc = root / "etc"
            (etc / "default/grub.d").mkdir(parents=True)

            # New template with ANDUINOS_BOOT_TIMEOUT_POLICY=automatic + user adds GRUB_TIMEOUT=0 at top.
            (etc / "default/grub").write_text(
                "GRUB_TIMEOUT=0\n"
                "GRUB_DEFAULT=0\n"
                "ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n",
                encoding="utf-8",
            )
            req, safety = bp.read_config_inputs(root)
            self.assertEqual(req.mode, bp.TimeoutMode.EXPLICIT)
            self.assertEqual(req.seconds, 0)
            self.assertIsNone(safety.min_timeout)

            # Dangerous command substitution in GRUB_TIMEOUT is rejected without executing.
            marker = root / "pwned"
            (etc / "default/grub").write_text(
                f'GRUB_TIMEOUT="$(touch {marker})"\n',
                encoding="utf-8",
            )
            req_bad, _ = bp.read_config_inputs(root)
            self.assertEqual(req_bad.mode, bp.TimeoutMode.CUSTOM_UNSUPPORTED)
            self.assertFalse(marker.exists())

    def test_legacy_zero_migration_preserves_dual_boot_10s_and_single_os_0s(self):
        # Case 1: Dual-boot user who only changed font in old Control Panel.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/default/grub.d").mkdir(parents=True)
            (root / "etc/grub.d").mkdir(parents=True)
            (root / "etc/default/grub.d/99-anduinos-control-panel.cfg").write_text(
                "# Managed by AnduinOS Control Panel.\n"
                "GRUB_TIMEOUT=0\n"
                "GRUB_RECORDFAIL_TIMEOUT=0\n"
                "GRUB_GFXMODE=1440x900,auto\n",
                encoding="utf-8",
            )
            (root / "etc/grub.d/42_anduinos_windows").write_text(
                "#!/bin/sh\n"
                "# Generated by AnduinOS Installer; re-run installer or edit carefully.\n"
                "cat << 'GRUBCFG'\n"
                'if [ "${timeout_style}" = hidden ]; then\n'
                "    set timeout_style=menu\n"
                "fi\n"
                'if [ "${timeout}" = 0 ]; then\n'
                "    set timeout=10\n"
                "fi\n"
                "menuentry 'Windows Boot Manager' --class windows --class os {\n"
                "    chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n"
                "}\n"
                "GRUBCFG\n",
                encoding="utf-8",
            )

            changed = bp.migrate_system(root)
            self.assertTrue(changed["control_panel"])
            self.assertTrue(changed["installer_scripts"])
            # Idempotent second run changes nothing.
            self.assertEqual(
                bp.migrate_system(root),
                {
                    "control_panel": False,
                    "driver_center": False,
                    "installer_scripts": False,
                },
            )

            migrated_cp = (
                root / "etc/default/grub.d/99-anduinos-control-panel.cfg"
            ).read_text(encoding="utf-8")
            self.assertIn("ANDUINOS_BOOT_TIMEOUT_POLICY=legacy-pending", migrated_cp)
            self.assertIn("ANDUINOS_BOOT_LEGACY_EFFECTIVE_TIMEOUT=10", migrated_cp)
            self.assertIn("ANDUINOS_BOOT_LEGACY_EFFECTIVE_STYLE=menu", migrated_cp)
            self.assertNotIn("GRUB_RECORDFAIL_TIMEOUT=0", migrated_cp)
            self.assertIn("GRUB_GFXMODE=1440x900,auto", migrated_cp)

            migrated_win = (root / "etc/grub.d/42_anduinos_windows").read_text(
                encoding="utf-8"
            )
            self.assertIn(bp.ANDUINOS_BOOT_POLICY_MODULE_PATH, migrated_win)
            self.assertIn("Windows Boot Manager", migrated_win)
            # Execute migrated script under BOTH bootloaders:
            present_marker = root / "present_policy.py"
            present_marker.write_text("# stub\n", encoding="utf-8")
            absent_marker = root / "absent_policy.py"
            native_win_out = subprocess.run(
                ["sh"],
                input=migrated_win.replace(
                    bp.ANDUINOS_BOOT_POLICY_MODULE_PATH, str(present_marker)
                ),
                text=True,
                capture_output=True,
                check=True,
            ).stdout
            self.assertNotIn("set timeout=10", native_win_out)
            self.assertIn("Windows Boot Manager", native_win_out)
            stock_win_out = subprocess.run(
                ["sh"],
                input=migrated_win.replace(
                    bp.ANDUINOS_BOOT_POLICY_MODULE_PATH, str(absent_marker)
                ),
                text=True,
                capture_output=True,
                check=True,
            ).stdout
            self.assertIn("set timeout_style=menu", stock_win_out)
            self.assertIn("set timeout=10", stock_win_out)
            self.assertIn("Windows Boot Manager", stock_win_out)

            req, safety = bp.read_config_inputs(root)
            self.assertEqual(req.mode, bp.TimeoutMode.LEGACY_PENDING)
            eff = bp.resolve(
                req,
                _caps(bp.Capability.UNAVAILABLE),
                (_entry(),),
                safety,
                bp.BootFailureState.UNKNOWN,
            )
            self.assertEqual(eff.normal_timeout, 10)
            self.assertEqual(eff.normal_style, "menu")
            self.assertTrue(eff.legacy_pending_confirmation)

        # Case 2: Single-OS user with legacy 0s keeps 0s hidden pending confirmation.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/default/grub.d").mkdir(parents=True)
            (root / "etc/default/grub.d/99-anduinos-control-panel.cfg").write_text(
                "# Managed by AnduinOS Control Panel.\n"
                "GRUB_TIMEOUT=0\n"
                "GRUB_RECORDFAIL_TIMEOUT=0\n",
                encoding="utf-8",
            )
            bp.migrate_system(root)
            req, safety = bp.read_config_inputs(root)
            self.assertEqual(req.mode, bp.TimeoutMode.LEGACY_PENDING)
            eff = bp.resolve(
                req,
                _caps(bp.Capability.UNAVAILABLE),
                (_entry(),),
                safety,
                bp.BootFailureState.UNKNOWN,
            )
            self.assertEqual(eff.normal_timeout, 0)
            self.assertEqual(eff.normal_style, "menu")
            self.assertEqual(eff.menu_visibility, bp.MenuVisibility.HIDDEN)
            self.assertEqual(eff.failure_timeout, 30)
            self.assertTrue(eff.legacy_pending_confirmation)

        # Case 3: Single-OS Intel iGPU user with legacy 11_anduinos_display + 0s
        # preserves pre-upgrade 5s menu pending confirmation and strips 11_anduinos_display.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/default/grub.d").mkdir(parents=True)
            (root / "etc/grub.d").mkdir(parents=True)
            (root / "etc/default/grub.d/99-anduinos-control-panel.cfg").write_text(
                "# Managed by AnduinOS Control Panel.\n"
                "GRUB_TIMEOUT=0\n"
                "GRUB_RECORDFAIL_TIMEOUT=0\n",
                encoding="utf-8",
            )
            display_script = root / "etc/grub.d/11_anduinos_display"
            display_script.write_text(
                '#!/usr/bin/python3\n'
                'ENTRY_ID = "anduinos-display-compatibility"\n'
                "def display_compatibility_entry():\n"
                '    return "\\n".join((\n'
                '        "set timeout_style=menu",\n'
                "        'if [ \"${timeout}\" -ge 0 -a \"${timeout}\" -lt 5 ]; then',\n"
                '        "  set timeout=5",\n'
                '        "fi",\n'
                '        "menuentry \'AnduinOS (Display Compatibility)\' {", "}",\n'
                "    ))\n",
                encoding="utf-8",
            )
            changed = bp.migrate_system(root)
            self.assertTrue(changed["control_panel"])
            self.assertTrue(changed["installer_scripts"])
            migrated_display = display_script.read_text(encoding="utf-8")
            self.assertIn(bp.ANDUINOS_BOOT_POLICY_MODULE_PATH, migrated_display)
            # Executing migrated 11_anduinos_display suppresses fallback under
            # anduinos-grub and restores 5s fallback if switched back to stock GRUB.
            present_marker = root / "present_policy.py"
            present_marker.write_text("# stub\n", encoding="utf-8")
            absent_marker = root / "absent_policy.py"
            ns_native: dict = {}
            exec(
                migrated_display.replace(
                    bp.ANDUINOS_BOOT_POLICY_MODULE_PATH, str(present_marker)
                ),
                ns_native,
            )
            self.assertNotIn("set timeout=5", ns_native["display_compatibility_entry"]())
            ns_stock: dict = {}
            exec(
                migrated_display.replace(
                    bp.ANDUINOS_BOOT_POLICY_MODULE_PATH, str(absent_marker)
                ),
                ns_stock,
            )
            self.assertIn("set timeout=5", ns_stock["display_compatibility_entry"]())
            # Also verify 43_anduinos_linux reversible guarded migration.
            linux_script = root / "etc/grub.d/43_anduinos_linux"
            linux_script.write_text(
                "#!/bin/sh\n"
                "# Generated by AnduinOS Installer; foreign systems are never written.\n"
                "cat <<'ANDUINOS_LINUX_EOF'\n"
                "if search --no-floppy --fs-uuid --set=anduinos_linux_esp ABCD-1234; then\n"
                "  if [ -f ($anduinos_linux_esp)/EFI/Ubuntu/shimx64.efi ]; then\n"
                "    set timeout_style=menu\n"
                '    if [ "${timeout}" = 0 ]; then set timeout=10; fi\n'
                "    menuentry 'Ubuntu — ESP ABCD-1234' --class gnu-linux --class os {\n"
                "      chainloader /EFI/Ubuntu/shimx64.efi\n"
                "    }\n"
                "  fi\n"
                "fi\n"
                "ANDUINOS_LINUX_EOF\n",
                encoding="utf-8",
            )
            changed_linux = bp.migrate_system(root)
            self.assertTrue(changed_linux["installer_scripts"])
            self.assertFalse(bp.migrate_system(root)["installer_scripts"])
            migrated_linux = linux_script.read_text(encoding="utf-8")
            native_linux_out = subprocess.run(
                ["sh"],
                input=migrated_linux.replace(
                    bp.ANDUINOS_BOOT_POLICY_MODULE_PATH, str(present_marker)
                ),
                text=True,
                capture_output=True,
                check=True,
            ).stdout
            self.assertNotIn("set timeout=10", native_linux_out)
            self.assertIn("Ubuntu — ESP ABCD-1234", native_linux_out)
            stock_linux_out = subprocess.run(
                ["sh"],
                input=migrated_linux.replace(
                    bp.ANDUINOS_BOOT_POLICY_MODULE_PATH, str(absent_marker)
                ),
                text=True,
                capture_output=True,
                check=True,
            ).stdout
            self.assertIn("set timeout_style=menu", stock_linux_out)
            self.assertIn("set timeout=10", stock_linux_out)
            req, safety = bp.read_config_inputs(root)
            self.assertEqual(req.mode, bp.TimeoutMode.LEGACY_PENDING)
            self.assertEqual(req.seconds, 5)
            self.assertEqual(req.legacy_style, "menu")

    def test_driver_center_migration_and_replay_cached_os_prober(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/default/grub.d").mkdir(parents=True)
            dc_file = root / "etc/default/grub.d/99-anduinos-intel-graphics.cfg"
            dc_file.write_text(
                "# Managed by AnduinOS Driver Center.\n"
                'GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT i915.force_probe=!a7a0 xe.force_probe=a7a0"\n'
                "\n"
                "GRUB_TIMEOUT_STYLE=menu\n"
                'case "$GRUB_TIMEOUT" in ""|0|1|2|3|4) GRUB_TIMEOUT=5 ;; esac\n'
                'GRUB_CMDLINE_LINUX_RECOVERY="systemd.unit=multi-user.target"\n',
                encoding="utf-8",
            )
            changed = bp.migrate_system(root)
            self.assertTrue(changed["driver_center"])
            req, safety = bp.read_config_inputs(root)
            self.assertEqual(req.mode, bp.TimeoutMode.AUTOMATIC)
            self.assertEqual(safety.min_timeout, 5)
            self.assertTrue(safety.require_menu)

            # Verify replay_cached_os_prober strips legacy adjust_timeout lines while
            # keeping the foreign OS menuentry intact.
            grub_cfg = root / "grub.cfg"
            grub_cfg.write_text(
                "### BEGIN /etc/grub.d/30_os-prober ###\n"
                "menuentry 'Windows Boot Manager (on /dev/nvme0n1p1)' --class windows --class os $menuentry_id_option 'osprober-efi-1234-5678' {\n"
                "  insmod part_gpt\n"
                "  chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n"
                "}\n"
                "set timeout_style=menu\n"
                'if [ "${timeout}" = 0 ]; then\n'
                "  set timeout=10\n"
                "fi\n"
                "### END /etc/grub.d/30_os-prober ###\n",
                encoding="utf-8",
            )
            replayed = bp.replay_cached_os_prober(grub_cfg)
            self.assertIn("osprober-efi-1234-5678", replayed)
            self.assertNotIn("set timeout=10", replayed)

    @unittest.skipUnless(
        Path("/usr/sbin/grub-mkconfig").is_file()
        and Path("/etc/grub.d/00_header").is_file()
        and Path("/etc/grub.d/30_os-prober").is_file()
        and GRUB_SCRIPT_CHECK is not None,
        "Requires installed GRUB scripts and grub-script-check",
    )
    def test_end_to_end_patched_grub_mkconfig_and_snapshot_refresh_invariants(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = root / "pylib"
            pkg_dir.mkdir()
            shutil.copyfile(POLICY_SOURCE, pkg_dir / "anduinos_boot_policy.py")

            bin_dir = root / "bin"
            bin_dir.mkdir()
            probe = bin_dir / "grub-probe"
            probe.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                '  *--target=device*) echo "/dev/vda2" ;;\n'
                '  *--target=fs_uuid*) echo "11111111-2222-3333-4444-555555555555" ;;\n'
                '  *--target=partuuid*) echo "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee" ;;\n'
                '  *--target=fs*) echo "${FAKE_FS:-btrfs}" ;;\n'
                '  *--target=abstraction*) echo "${FAKE_ABS:-}" ;;\n'
                '  *--target=drive*) echo "(hd0,gpt2)" ;;\n'
                '  *--target=compatibility_hint*) echo "hd0,gpt2" ;;\n'
                '  *--target=hints_string*) echo "--hint-bios=hd0,gpt2" ;;\n'
                "  *) exit 0 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            probe.chmod(0o755)

            sysconf = root / "etc"
            (sysconf / "default/grub.d").mkdir(parents=True)
            (sysconf / "grub.d").mkdir(parents=True)
            (root / "boot/grub").mkdir(parents=True)

            (sysconf / "default/grub").write_text(
                patch_mod.patch_defaults(
                    Path("/usr/share/grub/default/grub").read_text(encoding="utf-8")
                )
                + "\nGRUB_DISABLE_OS_PROBER=false\n",
                encoding="utf-8",
            )

            header = patch_mod.patch_header(
                Path("/etc/grub.d/00_header").read_text(encoding="utf-8")
            )
            header = header.replace(
                'grubdir="`echo "/boot/grub"', f'grubdir="`echo "{root}/boot/grub"'
            )
            header_file = sysconf / "grub.d/00_header"
            header_file.write_text(header, encoding="utf-8")
            header_file.chmod(0o755)

            linux_gen = sysconf / "grub.d/10_linux"
            linux_gen.write_text(
                "#!/bin/sh\n"
                "cat << 'EOF'\n"
                "menuentry 'AnduinOS' --class anduinos --class gnu-linux --class os --id 'gnulinux-simple-root' {\n"
                "  true\n"
                "}\n"
                "EOF\n",
                encoding="utf-8",
            )
            linux_gen.chmod(0o755)

            os_prober_gen = sysconf / "grub.d/30_os-prober"
            os_prober_gen.write_text(
                patch_mod.patch_os_prober(
                    Path("/etc/grub.d/30_os-prober").read_text(encoding="utf-8")
                ),
                encoding="utf-8",
            )
            os_prober_gen.chmod(0o755)

            mkconfig = patch_mod.patch_mkconfig(
                Path("/usr/sbin/grub-mkconfig").read_text(encoding="utf-8")
            )
            mkconfig = (
                mkconfig.replace('sysconfdir="/etc"', f'sysconfdir="{sysconf}"')
                .replace('grub_probe="${sbindir}/grub-probe"', f'grub_probe="{probe}"')
                .replace('if [ "$EUID" != 0 ] ; then', "if false ; then")
                .replace("/etc/grub.d", f"{sysconf}/grub.d")
            )
            mkconfig_file = bin_dir / "grub-mkconfig"
            mkconfig_file.write_text(mkconfig, encoding="utf-8")
            mkconfig_file.chmod(0o755)

            target_cfg = root / "boot/grub/grub.cfg"
            base_env = {
                **os.environ,
                "PYTHONPATH": str(pkg_dir),
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                "ANDUINOS_GRUBDIR": str(root / "boot/grub"),
                "FAKE_FS": "btrfs",
                "FAKE_ABS": "",
            }

            # 1. Single-OS Btrfs automatic -> 3s visible menu (no 30s fallback!).
            res = subprocess.run(
                [str(mkconfig_file), "-o", str(target_cfg)],
                env=base_env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            import stat as _stat
            self.assertEqual(_stat.S_IMODE(target_cfg.stat().st_mode), 0o600)
            cfg_text = target_cfg.read_text(encoding="utf-8")
            self.assertIn("# anduinos_policy_normal_timeout=3", cfg_text)
            self.assertIn("# anduinos_policy_normal_style=menu", cfg_text)

            # 2. Seed a 30_os-prober Windows entry, then run with no-os-prober stub
            #    into a STAGING file (`grub.cfg.anduinos-new`, just like
            #    `anduinos-dracut-verify --update-grub` and Driver Center):
            #    must locate sibling `grub.cfg`, replay Windows entry, and resolve
            #    to 10s multi-OS!
            seeded = cfg_text.replace(
                f"### BEGIN {sysconf}/grub.d/30_os-prober ###\n### END {sysconf}/grub.d/30_os-prober ###",
                "### BEGIN /etc/grub.d/30_os-prober ###\n"
                "menuentry 'Windows Boot Manager (on /dev/nvme0n1p1)' --class windows --class os --id 'osprober-efi-ABCD-1234' {\n"
                "  true\n"
                "}\n"
                "### END /etc/grub.d/30_os-prober ###",
            )
            target_cfg.write_text(seeded, encoding="utf-8")

            stub_dir = root / "no-os-prober"
            stub_dir.mkdir()
            (stub_dir / "os-prober").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (stub_dir / "os-prober").chmod(0o755)

            snap_env = {
                **base_env,
                "ANDUINOS_OS_PROBER_CACHE_ONLY": "1",
                "PATH": f"{stub_dir}:{base_env['PATH']}",
            }
            staging_cfg = root / "boot/grub/grub.cfg.anduinos-new"
            res_snap = subprocess.run(
                [str(mkconfig_file), "-o", str(staging_cfg)],
                env=snap_env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(res_snap.returncode, 0, res_snap.stderr)
            staging_cfg.replace(target_cfg)
            snap_cfg = target_cfg.read_text(encoding="utf-8")
            snap_analysis = bp.analyze_grub_cfg(snap_cfg)
            self.assertIn("osprober-efi-ABCD-1234", snap_cfg)
            self.assertIn("# anduinos_policy_multiple_os=true", snap_cfg)
            self.assertIn("# anduinos_policy_normal_timeout=10", snap_cfg)
            self.assertTrue(any(e.is_foreign_os for e in snap_analysis.entries))

            # 3. Failing generator preserves previous bootable grub.cfg untouched.
            previous_good = target_cfg.read_text(encoding="utf-8")
            broken = sysconf / "grub.d/99_broken"
            broken.write_text("#!/bin/sh\necho 'menuentry broken {'\n", encoding="utf-8")
            broken.chmod(0o755)
            res_fail = subprocess.run(
                [str(mkconfig_file), "-o", str(target_cfg)],
                env=snap_env,
                text=True,
                capture_output=True,
            )
            self.assertNotEqual(res_fail.returncode, 0)
            self.assertEqual(target_cfg.read_text(encoding="utf-8"), previous_good)

    @unittest.skipUnless(
        Path("/usr/sbin/grub-mkconfig").is_file()
        and Path("/etc/grub.d/00_header").is_file()
        and Path("/etc/grub.d/30_os-prober").is_file()
        and shutil.which("grub-script-check") is not None,
        "requires installed Ubuntu grub-mkconfig, 00_header, 30_os-prober, and grub-script-check",
    )
    def test_patched_grub_mkconfig_derives_grubdir_from_output_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sysconf = root / "etc"
            (sysconf / "default/grub.d").mkdir(parents=True)
            (sysconf / "grub.d").mkdir(parents=True)
            custom_grubdir = root / "custom-target/boot/grub"
            custom_grubdir.mkdir(parents=True)
            pkg_dir = root / "pypkg"
            pkg_dir.mkdir()
            (pkg_dir / "anduinos_boot_policy.py").write_text(
                POLICY_SOURCE.read_text(encoding="utf-8"),
                encoding="utf-8",
            )

            probe_log = root / "grub-probe.log"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            # Return ext4 for host /boot/grub, but btrfs for custom_grubdir, so
            # finalize-grub-cfg ONLY produces visible 3s btrfs Automatic policy
            # if grub-mkconfig derived --grubdir from `-o` instead of /boot/grub.
            (bin_dir / "grub-probe").write_text(
                "#!/bin/sh\n"
                f'printf "%s\n" "$*" >> "{probe_log}"\n'
                'case "$*" in\n'
                f'  "--target=fs {custom_grubdir}") echo btrfs ;;\n'
                '  --target=fs*) echo ext4 ;;\n'
                "  --target=abstraction*) echo '' ;;\n"
                "  --target=device*) echo /dev/sda1 ;;\n"
                "  *) echo '' ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            (bin_dir / "grub-probe").chmod(0o755)
            (bin_dir / "grub-mkrelpath").write_text(
                '#!/bin/sh\necho "$1"\n', encoding="utf-8"
            )
            (bin_dir / "grub-mkrelpath").chmod(0o755)

            (sysconf / "default/grub").write_text(
                'GRUB_DEFAULT=0\nANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n',
                encoding="utf-8",
            )
            header = patch_mod.patch_header(
                Path("/etc/grub.d/00_header").read_text(encoding="utf-8")
            )
            (sysconf / "grub.d/00_header").write_text(header, encoding="utf-8")
            (sysconf / "grub.d/00_header").chmod(0o755)
            (sysconf / "grub.d/10_linux").write_text(
                "#!/bin/sh\n"
                "cat <<'EOF'\n"
                "menuentry 'AnduinOS' --class anduinos --class gnu-linux --class os --id 'gnulinux-simple' {\n"
                "  true\n"
                "}\n"
                "EOF\n",
                encoding="utf-8",
            )
            (sysconf / "grub.d/10_linux").chmod(0o755)

            mkconfig = patch_mod.patch_mkconfig(
                Path("/usr/sbin/grub-mkconfig").read_text(encoding="utf-8")
            )
            mkconfig = (
                mkconfig.replace('sysconfdir="/etc"', f'sysconfdir="{sysconf}"')
                .replace('grub_probe="${sbindir}/grub-probe"', f'grub_probe="{bin_dir}/grub-probe"')
                .replace('if [ "$EUID" != 0 ] ; then', "if false ; then")
                .replace("/etc/grub.d", f"{sysconf}/grub.d")
            )
            mkconfig_file = bin_dir / "grub-mkconfig"
            mkconfig_file.write_text(mkconfig, encoding="utf-8")
            mkconfig_file.chmod(0o755)

            target_cfg = custom_grubdir / "grub.cfg"
            env = {k: v for k, v in os.environ.items() if k != "ANDUINOS_GRUBDIR"}
            env["PYTHONPATH"] = str(pkg_dir)
            env["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '')}"

            res = subprocess.run(
                [str(mkconfig_file), "-o", str(target_cfg)],
                env=env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            logged = probe_log.read_text(encoding="utf-8")
            self.assertIn(f"--target=fs {custom_grubdir}", logged)
            self.assertIn(f"--target=abstraction {custom_grubdir}", logged)
            finalized = target_cfg.read_text(encoding="utf-8")
            self.assertIn("# anduinos_policy_boot_failure_detection=unavailable", finalized)
            self.assertIn("# anduinos_policy_normal_style=menu", finalized)
            self.assertIn("# anduinos_policy_normal_timeout=3", finalized)

    def test_postinst_skips_migrate_system_inside_virtual_build_root(self):
        postinst = (ROOT / "scripts/postinst.sh").read_text(
            encoding="utf-8"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "calls.log"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            (root / "usr/lib/anduinos-grub").mkdir(parents=True)
            (root / "etc/default").mkdir(parents=True)
            (root / "etc/default/grub").write_text("GRUB_DEFAULT=0\n", encoding="utf-8")
            (bin_dir / "systemd-detect-virt").write_text(
                '#!/bin/sh\nexit "${TEST_VIRT_EXIT:-1}"\n', encoding="utf-8"
            )
            (bin_dir / "systemd-detect-virt").chmod(0o755)
            (bin_dir / "python3").write_text(
                f'#!/bin/sh\nprintf "python3 %s\n" "$*" >> "{log}"\n',
                encoding="utf-8",
            )
            (bin_dir / "python3").chmod(0o755)
            (bin_dir / "dpkg-trigger").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (bin_dir / "dpkg-trigger").chmod(0o755)

            isolated = (
                postinst.replace("/usr/bin/systemd-detect-virt", f"{bin_dir}/systemd-detect-virt")
                .replace("/etc/default/grub", f"{root}/etc/default/grub")
                .replace("/usr/share/grub/default/grub", f"{root}/usr/share/grub/default/grub")
                .replace("/usr/lib/anduinos-grub", f"{root}/usr/lib/anduinos-grub")
                .replace("/boot/grub/grub.cfg", f"{root}/boot/grub/grub.cfg")
                .replace("python3 ", f"{bin_dir}/python3 ")
                .replace("dpkg-trigger ", f"{bin_dir}/dpkg-trigger ")
            )
            script_path = root / "postinst.sh"
            script_path.write_text(isolated, encoding="utf-8")

            # Inside chroot/container: migrate-system must NOT run.
            res_virt = subprocess.run(
                ["sh", str(script_path), "configure"],
                env={**os.environ, "TEST_VIRT_EXIT": "0"},
                text=True,
                capture_output=True,
            )
            self.assertEqual(res_virt.returncode, 0, res_virt.stderr)
            self.assertFalse(log.exists())

            # On a real system: migrate-system MUST run.
            res_live = subprocess.run(
                ["sh", str(script_path), "configure"],
                env={**os.environ, "TEST_VIRT_EXIT": "1"},
                text=True,
                capture_output=True,
            )
            self.assertEqual(res_live.returncode, 0, res_live.stderr)
            self.assertIn(
                "python3 -m anduinos_boot_policy migrate-system",
                log.read_text(encoding="utf-8"),
            )

    def test_patched_header_keeps_console_after_text_unlock(self):
        header_path = Path("/etc/grub.d/00_header")
        if not header_path.is_file():
            self.skipTest("host /etc/grub.d/00_header unavailable")
        patched = patch_mod.patch_header(header_path.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            probe = bin_dir / "grub-probe"
            probe.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                '  *--target=fs*) echo ext4 ;;\n'
                '  *--target=abstraction*) echo "" ;;\n'
                '  *--target=device*) echo /dev/sda1 ;;\n'
                '  *--target=fs_uuid*) echo 11111111-2222-3333-4444-555555555555 ;;\n'
                '  *--target=drive*) echo "(hd0,gpt2)" ;;\n'
                '  *) exit 0 ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            probe.chmod(0o755)
            mkrelpath = bin_dir / "grub-mkrelpath"
            mkrelpath.write_text('#!/bin/sh\necho "$1"\n', encoding="utf-8")
            mkrelpath.chmod(0o755)
            header_file = root / "00_header"
            header_file.write_text(patched, encoding="utf-8")
            header_file.chmod(0o755)

            for terminal_output, expected_text, expected_gfx in (
                ("gfxterm", "terminal_output console", "terminal_output gfxterm"),
                ("gfxterm serial", "terminal_output console serial", "terminal_output gfxterm serial"),
                ("console", None, "terminal_output console"),
            ):
                with self.subTest(terminal_output=terminal_output):
                    env = {
                        **os.environ,
                        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                        "pkgdatadir": "/usr/share/grub",
                        "grub_probe": str(probe),
                        "grub_mkrelpath": str(mkrelpath),
                        "GRUB_TERMINAL_OUTPUT": terminal_output,
                        "GRUB_GFXMODE": "auto",
                    }
                    res = subprocess.run(
                        [str(header_file)], env=env, text=True, capture_output=True
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
                    if expected_text is not None:
                        self.assertIn('if [ "${anduinos_unlock_in_text}" = "1" ]; then', res.stdout)
                        self.assertIn('elif [ "${anduinos_unlock_mode}" = "text" ]; then', res.stdout)
                        self.assertIn(f"  {expected_text}\n", res.stdout)
                        self.assertIn(f"  {expected_gfx}\n", res.stdout)
                    else:
                        self.assertNotIn("anduinos_unlock_in_text", res.stdout)
                        self.assertIn(expected_gfx, res.stdout)
                    if GRUB_SCRIPT_CHECK:
                        chk = subprocess.run(
                            [GRUB_SCRIPT_CHECK],
                            input=res.stdout,
                            text=True,
                            capture_output=True,
                        )
                        self.assertEqual(chk.returncode, 0, chk.stderr)

    def test_upstream_patch_anchors_fail_closed_on_drift(self):
        for fn in (
            patch_mod.patch_header,
            patch_mod.patch_os_prober,
            patch_mod.patch_mkconfig,
            patch_mod.patch_defaults,
        ):
            with self.assertRaisesRegex(ValueError, "Upstream"):
                fn("unexpected upstream script contents\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
