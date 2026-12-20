from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from anduinos_control_panel.model import (  # noqa: E402
    BOOTLOADER_UPGRADE_DOCS_URL,
    GRUB_DISPLAY_AUTOMATIC,
    GRUB_DISPLAY_HIGH_RESOLUTION,
    GRUB_DISPLAY_LARGE_TEXT,
    GRUB_DISPLAY_TEXT_CONSOLE,
    apply_saved_choice_to_inspection,
    flatpak_installed,
    is_live_session,
    legacy_bootloader_upgrade_recommended,
    package_installed,
    preview_boot_policy,
    read_boot_display_state,
    read_grub_display_mode,
    read_grub_timeouts,
    request_special_reboot,
)


def make_inspection(
    *,
    mode: str = "automatic",
    seconds: int | None = None,
    legacy_style: str | None = None,
    bfd: str = "available",
    dual_boot: bool = False,
    grub_cfg_status: str = "synced",
    external_sections: tuple[str, ...] = (),
    config_externally_unsupported: bool = False,
    safety_min: int | None = None,
    safety_menu: bool = False,
    boot_state: str = "normal",
    policy_engine_installed: bool = True,
) -> dict:
    entries = [
        {
            "section": "10_linux",
            "title": "AnduinOS GNU/Linux",
            "entry_id": "gnulinux-simple-root",
            "classes": ["anduinos", "gnu-linux", "os"],
            "is_foreign_os": False,
            "is_selectable_default": True,
            "index": 0,
            "conditional": False,
        }
    ]
    if dual_boot:
        entries.append(
            {
                "section": "30_os-prober",
                "title": "Windows Boot Manager",
                "entry_id": "osprober-efi-1234",
                "classes": ["windows", "os"],
                "is_foreign_os": True,
                "is_selectable_default": True,
                "index": 1,
                "conditional": False,
            }
        )
    return {
        "requested": {
            "mode": mode,
            "seconds": seconds,
            "explicit_style": "menu" if mode == "explicit" else None,
            "recordfail_timeout": 30,
            "legacy_style": legacy_style,
        },
        "capabilities": {
            "persistent_environment": bfd,
            "boot_failure_detection": bfd,
            "one_shot_boot": bfd,
            "reboot_to_firmware": "available",
            "reboot_to_boot_menu": "available",
        },
        "safety_constraints": {
            "min_timeout": safety_min,
            "require_menu": safety_menu,
            "sources": ["11_anduinos_intel_xe.cfg"] if safety_min else [],
        },
        "entries": entries,
        "operating_systems_known": grub_cfg_status != "unreadable",
        "grub_cfg_status": grub_cfg_status,
        "external_timeout_sections": list(external_sections),
        "config_externally_unsupported": config_externally_unsupported,
        "boot_state": boot_state,
        "policy_engine_installed": policy_engine_installed,
    }


class ProbeTests(unittest.TestCase):
    @staticmethod
    def runner_for(return_codes, output=""):
        calls = []

        def run(arguments, **_kwargs):
            calls.append(arguments)
            code = return_codes.pop(0)
            return subprocess.CompletedProcess(arguments, code, stdout=output)

        return run, calls

    def test_package_probe_requires_fully_installed_status(self):
        installed, calls = self.runner_for([0], "ii ")
        self.assertTrue(package_installed("flatseal", installed))
        self.assertEqual(calls[0][-1], "flatseal")

        removed, _calls = self.runner_for([0], "rc ")
        self.assertFalse(package_installed("flatseal", removed))

    def test_flatpak_probe_checks_user_then_system_scope(self):
        system_install, calls = self.runner_for([1, 0])
        self.assertTrue(flatpak_installed("org.example.App", system_install))
        self.assertEqual(calls[0][1], "--user")
        self.assertEqual(calls[1][1], "--system")

    def test_grub_timeout_probe_follows_shell_configuration_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "grub"
            drop_ins = root / "grub.d"
            drop_ins.mkdir()
            defaults.write_text(
                "GRUB_TIMEOUT=5\nGRUB_RECORDFAIL_TIMEOUT='30'\n"
            )
            (drop_ins / "10-vendor.cfg").write_text("GRUB_TIMEOUT=3\n")
            (drop_ins / "99-local.cfg").write_text(
                'export GRUB_TIMEOUT="10" # chosen locally\n'
                "GRUB_RECORDFAIL_TIMEOUT=10\n"
            )

            timeouts = read_grub_timeouts(defaults, drop_ins)

        self.assertEqual(timeouts.normal, 10)
        self.assertEqual(timeouts.after_interrupted_boot, 10)

    def test_grub_timeout_probe_does_not_execute_shell_expressions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "grub"
            defaults.write_text(
                "GRUB_TIMEOUT=$(touch /tmp/should-never-exist)\n"
                "GRUB_RECORDFAIL_TIMEOUT=-1\n"
            )

            timeouts = read_grub_timeouts(defaults, root / "missing")

        self.assertEqual(timeouts.normal, 10)
        self.assertEqual(timeouts.after_interrupted_boot, 30)

    def test_grub_display_probe_follows_drop_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "grub"
            drop_ins = root / "grub.d"
            drop_ins.mkdir()
            defaults.write_text('GRUB_GFXMODE="1024x768,auto"\n')
            (drop_ins / "99-local.cfg").write_text(
                'export GRUB_GFXMODE="auto" # automatic\n'
            )

            mode = read_grub_display_mode(defaults, drop_ins)

        self.assertEqual(mode, GRUB_DISPLAY_AUTOMATIC)

    def test_grub_display_probe_recognizes_high_resolution_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "grub"
            defaults.write_text('GRUB_GFXMODE="2560x1600,auto"\n')

            mode = read_grub_display_mode(defaults, root / "missing")

        self.assertEqual(mode, GRUB_DISPLAY_HIGH_RESOLUTION)

    def test_grub_display_probe_defaults_custom_values_to_large_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "grub"
            defaults.write_text('GRUB_GFXMODE="1920x1080,1280x720,auto"\n')

            mode = read_grub_display_mode(defaults, root / "missing")

        self.assertEqual(mode, GRUB_DISPLAY_LARGE_TEXT)

    def test_grub_display_probe_recognizes_text_console_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "grub"
            drop_ins = root / "grub.d"
            drop_ins.mkdir()
            defaults.write_text('GRUB_GFXMODE="2560x1600,auto"\n')
            (drop_ins / "99-anduinos-control-panel.cfg").write_text(
                'GRUB_TERMINAL_OUTPUT="console"\n'
            )

            mode = read_grub_display_mode(defaults, drop_ins)

        self.assertEqual(mode, GRUB_DISPLAY_TEXT_CONSOLE)

    def test_boot_display_state_reconciles_esp_watchdog_and_switch_back(self):
        from anduinos_secureboot.boot_chain import format_grubenv

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "grub"
            drop_ins = root / "grub.d"
            esp = root / "esp"
            vendor = esp / "EFI/AnduinOS"
            drop_ins.mkdir()
            vendor.mkdir(parents=True)
            defaults.write_text('GRUB_GFXMODE="auto"\n')
            (vendor / "grub.cfg").write_text("anduinos_unlock --uuid abc\n")

            # Watchdog switched ESP to text while 99-cfg still wants graphical
            (vendor / "unlock-grubenv").write_bytes(
                format_grubenv({"anduinos_unlock_mode": "text", "anduinos_unlock_pending": "0"})
            )
            watchdog = read_boot_display_state(defaults, drop_ins, esp)
            self.assertEqual(watchdog["configured_mode"], GRUB_DISPLAY_AUTOMATIC)
            self.assertEqual(watchdog["effective_mode"], GRUB_DISPLAY_TEXT_CONSOLE)
            self.assertEqual(watchdog["out_of_band"], "watchdog_text")

            # GRUB Switch back restored graphical while 99-cfg still says console
            (drop_ins / "99-anduinos-control-panel.cfg").write_text(
                'GRUB_TERMINAL_OUTPUT="console"\n'
            )
            (vendor / "unlock-grubenv").write_bytes(
                format_grubenv({"anduinos_unlock_mode": "graphical", "anduinos_unlock_pending": "0"})
            )
            switched = read_boot_display_state(defaults, drop_ins, esp)
            self.assertEqual(switched["configured_mode"], GRUB_DISPLAY_TEXT_CONSOLE)
            self.assertEqual(switched["effective_mode"], GRUB_DISPLAY_AUTOMATIC)
            self.assertEqual(switched["out_of_band"], "boot_switch_graphical")

    def test_preview_boot_policy_resolves_automatic_explicit_and_safety_constraints(self):
        single_ext4 = make_inspection(bfd="available", dual_boot=False)
        preview = preview_boot_policy(single_ext4, "automatic")
        self.assertEqual(preview.status, "resolved")
        self.assertEqual(preview.effective.predicted_timeout, 3)
        self.assertEqual(preview.effective.menu_visibility.value, "hidden")

        single_btrfs = make_inspection(bfd="unavailable", dual_boot=False)
        preview = preview_boot_policy(single_btrfs, "automatic")
        self.assertEqual(preview.effective.predicted_timeout, 3)
        self.assertEqual(preview.effective.menu_visibility.value, "visible")

        dual_boot = make_inspection(bfd="unavailable", dual_boot=True)
        preview = preview_boot_policy(dual_boot, "automatic")
        self.assertEqual(preview.effective.predicted_timeout, 10)
        self.assertEqual(preview.effective.menu_visibility.value, "visible")

        explicit_zero = preview_boot_policy(dual_boot, "0")
        self.assertEqual(explicit_zero.effective.predicted_timeout, 0)
        self.assertEqual(explicit_zero.effective.menu_visibility.value, "hidden")

        constrained = make_inspection(
            bfd="available",
            dual_boot=False,
            safety_min=5,
            safety_menu=True,
        )
        preview = preview_boot_policy(constrained, "0")
        self.assertEqual(preview.effective.predicted_timeout, 5)
        self.assertEqual(preview.effective.menu_visibility.value, "visible")
        self.assertTrue(preview.effective.safety_constrained)

        indefinite = preview_boot_policy(constrained, "indefinite")
        self.assertEqual(indefinite.effective.predicted_timeout, -1)
        self.assertEqual(indefinite.effective.menu_visibility.value, "visible")
        self.assertFalse(indefinite.effective.safety_constrained)

    def test_preview_boot_policy_preserves_legacy_pending_and_reports_honest_unknown_or_external(self):
        legacy_dual = make_inspection(mode="legacy-pending", dual_boot=True)
        preserved = preview_boot_policy(legacy_dual, "unchanged")
        self.assertEqual(preserved.status, "resolved")
        self.assertEqual(preserved.effective.predicted_timeout, 10)

        unreadable = make_inspection(grub_cfg_status="unreadable")
        self.assertEqual(preview_boot_policy(unreadable, "automatic").status, "unknown")

        stale = make_inspection(grub_cfg_status="stale")
        self.assertEqual(preview_boot_policy(stale, "automatic").status, "unknown")
        self.assertEqual(preview_boot_policy(stale, "5").status, "resolved")
        saved = apply_saved_choice_to_inspection(stale, "5")
        self.assertEqual(saved["grub_cfg_status"], "synced")
        self.assertEqual(preview_boot_policy(saved, "5").effective.predicted_timeout, 5)

        external = make_inspection(external_sections=("99_custom_timeout",))
        self.assertEqual(
            preview_boot_policy(external, "automatic").status,
            "externally_managed",
        )

    def test_apply_saved_choice_keeps_upstream_grub_externally_managed(self):
        upstream = make_inspection(
            grub_cfg_status="externally_managed",
            policy_engine_installed=False,
        )
        self.assertEqual(
            preview_boot_policy(upstream, "automatic").status,
            "externally_managed",
        )
        saved_auto = apply_saved_choice_to_inspection(upstream, "automatic")
        self.assertEqual(saved_auto["grub_cfg_status"], "externally_managed")
        self.assertEqual(
            preview_boot_policy(saved_auto, "automatic").status,
            "externally_managed",
        )
        saved_explicit = apply_saved_choice_to_inspection(upstream, "5")
        self.assertEqual(saved_explicit["grub_cfg_status"], "externally_managed")
        self.assertEqual(
            preview_boot_policy(saved_explicit, "5").status,
            "externally_managed",
        )

        # Structurally external grub.cfg without CUSTOM_UNSUPPORTED stays external.
        third_party_cfg = make_inspection(
            grub_cfg_status="externally_managed",
            mode="automatic",
            policy_engine_installed=True,
        )
        saved_third_party = apply_saved_choice_to_inspection(third_party_cfg, "5")
        self.assertEqual(saved_third_party["grub_cfg_status"], "externally_managed")

        # Control Panel CUSTOM_UNSUPPORTED on anduinos-grub recovers to synced.
        cp_unsupported = make_inspection(
            grub_cfg_status="externally_managed",
            mode="custom-unsupported",
            policy_engine_installed=True,
        )
        recovered = apply_saved_choice_to_inspection(cp_unsupported, "5")
        self.assertEqual(recovered["grub_cfg_status"], "synced")
        self.assertEqual(preview_boot_policy(recovered, "5").status, "resolved")
        self.assertEqual(preview_boot_policy(recovered, "5").effective.predicted_timeout, 5)

    def test_request_special_reboot_runs_exact_systemctl_targets(self):
        runner, calls = self.runner_for([0, 0])
        self.assertEqual(
            request_special_reboot("boot-loader-menu", runner).returncode, 0
        )
        self.assertEqual(
            request_special_reboot("firmware-setup", runner).returncode, 0
        )
        self.assertEqual(
            calls,
            [
                ["/usr/bin/systemctl", "reboot", "--boot-loader-menu=30s"],
                ["/usr/bin/systemctl", "reboot", "--firmware-setup"],
            ],
        )
        with self.assertRaises(ValueError):
            request_special_reboot("invalid-target", runner)

    def test_legacy_bootloader_upgrade_recommended_only_on_installed_supported_uefi(self):
        self.assertTrue(BOOTLOADER_UPGRADE_DOCS_URL.startswith("https://docs.anduinos.com/"))

        def make_runner(arch: str, installed: set[str]):
            def run(arguments, **_kwargs):
                if arguments == ["dpkg", "--print-architecture"]:
                    return subprocess.CompletedProcess(arguments, 0, stdout=f"{arch}\n")
                if arguments[:3] == ["dpkg-query", "--show", "--showformat=${db:Status-Abbrev}"]:
                    pkg = arguments[3]
                    if pkg in installed:
                        return subprocess.CompletedProcess(arguments, 0, stdout="ii ")
                    return subprocess.CompletedProcess(arguments, 1, stdout="")
                raise AssertionError(f"Unexpected command: {arguments}")

            return run

        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            efi_dir = tmp / "efi"
            efi_dir.mkdir()
            missing_efi = tmp / "no-efi"
            missing_live = (tmp / "live-a", tmp / "live-b")
            live_marker = tmp / "live-present"
            live_marker.write_text("live", encoding="utf-8")

            self.assertFalse(is_live_session(missing_live))
            self.assertTrue(is_live_session((tmp / "live-a", live_marker)))

            # Legacy UEFI amd64 without AnduinOS bootloader -> prompt
            self.assertTrue(
                legacy_bootloader_upgrade_recommended(
                    efi_dir=efi_dir,
                    live_markers=missing_live,
                    runner=make_runner("amd64", set()),
                )
            )
            # Partial installation (only anduinos-grub) on arm64 -> prompt
            self.assertTrue(
                legacy_bootloader_upgrade_recommended(
                    efi_dir=efi_dir,
                    live_markers=missing_live,
                    runner=make_runner("arm64", {"anduinos-grub"}),
                )
            )
            # Fully migrated UEFI system -> no prompt
            self.assertFalse(
                legacy_bootloader_upgrade_recommended(
                    efi_dir=efi_dir,
                    live_markers=missing_live,
                    runner=make_runner("amd64", {"anduinos-grub", "anduinos-shim-signed"}),
                )
            )
            # Legacy BIOS -> no prompt
            self.assertFalse(
                legacy_bootloader_upgrade_recommended(
                    efi_dir=missing_efi,
                    live_markers=missing_live,
                    runner=make_runner("amd64", set()),
                )
            )
            # Live USB session -> no prompt
            self.assertFalse(
                legacy_bootloader_upgrade_recommended(
                    efi_dir=efi_dir,
                    live_markers=(live_marker,),
                    runner=make_runner("amd64", set()),
                )
            )
            # Unsupported architecture -> no prompt
            self.assertFalse(
                legacy_bootloader_upgrade_recommended(
                    efi_dir=efi_dir,
                    live_markers=missing_live,
                    runner=make_runner("riscv64", set()),
                )
            )
            # OSError from dpkg -> fail closed (no prompt)
            def failing_runner(_arguments, **_kwargs):
                raise OSError("dpkg missing")

            self.assertFalse(
                legacy_bootloader_upgrade_recommended(
                    efi_dir=efi_dir,
                    live_markers=missing_live,
                    runner=failing_runner,
                )
            )


if __name__ == "__main__":
    unittest.main()
