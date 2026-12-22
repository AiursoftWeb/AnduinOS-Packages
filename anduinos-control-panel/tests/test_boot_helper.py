import importlib.machinery
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader(
    "boot_settings_helper", str(ROOT / "scripts/boot-settings-helper")
)
boot_settings_helper = types.ModuleType(loader.name)
loader.exec_module(boot_settings_helper)


class BootSettingsHelperTests(unittest.TestCase):
    def test_timeout_is_restricted_to_a_small_numeric_range(self):
        self.assertEqual(boot_settings_helper.parse_timeout("10"), 10)
        for value in ("-1", "3.5", "ten", "301", "١٠"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                boot_settings_helper.parse_timeout(value)

    def test_timeout_policy_accepts_automatic_indefinite_unchanged_and_explicit(self):
        self.assertEqual(
            boot_settings_helper.parse_timeout_policy("automatic"),
            ("automatic", None),
        )
        self.assertEqual(
            boot_settings_helper.parse_timeout_policy("indefinite"),
            ("indefinite", -1),
        )
        self.assertEqual(
            boot_settings_helper.parse_timeout_policy("-1"),
            ("indefinite", -1),
        )
        self.assertEqual(
            boot_settings_helper.parse_timeout_policy("unchanged"),
            ("unchanged", None),
        )
        self.assertEqual(
            boot_settings_helper.parse_timeout_policy("0"),
            ("explicit", 0),
        )
        for bad in ("-2", "301", "automatic;reboot", "3.5", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                boot_settings_helper.parse_timeout_policy(bad)

    def test_setting_timeout_writes_explicit_policy_without_overwriting_recordfail(self):
        with tempfile.TemporaryDirectory() as directory:
            configuration = Path(directory) / "grub.d" / "99-test.cfg"
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
            ):
                boot_settings_helper.set_timeout(10)

            self.assertEqual(
                configuration.read_text(),
                "# Managed by AnduinOS Control Panel.\n"
                "ANDUINOS_BOOT_TIMEOUT_POLICY=explicit\n"
                "GRUB_TIMEOUT_STYLE=menu\n"
                "GRUB_TIMEOUT=10\n"
                'GRUB_GFXMODE="1440x900,1280x800,1280x720,1024x768,auto"\n'
                'GRUB_GFXPAYLOAD_LINUX="auto"\n',
            )
            self.assertNotIn("GRUB_RECORDFAIL_TIMEOUT", configuration.read_text())
            self.assertEqual(
                stat.S_IMODE(configuration.stat().st_mode), 0o644
            )
            update_grub.assert_called_once_with()

    def test_automatic_and_indefinite_policies_clean_up_legacy_pending_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            configuration = Path(directory) / "99-test.cfg"
            configuration.write_text(
                "# Managed by AnduinOS Control Panel.\n"
                "ANDUINOS_BOOT_TIMEOUT_POLICY=legacy-pending\n"
                "ANDUINOS_BOOT_LEGACY_EFFECTIVE_TIMEOUT=10\n"
                "ANDUINOS_BOOT_LEGACY_EFFECTIVE_STYLE=menu\n"
                "GRUB_RECORDFAIL_TIMEOUT=0\n"
                'GRUB_GFXMODE="auto"\n'
            )
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "policy_engine_installed", return_value=True),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
            ):
                # Display-only update while legacy-pending is still unconfirmed preserves it.
                boot_settings_helper.set_settings("unchanged", "large-text")
                preserved = configuration.read_text()
                self.assertIn("ANDUINOS_BOOT_TIMEOUT_POLICY=legacy-pending\n", preserved)
                self.assertIn("ANDUINOS_BOOT_LEGACY_EFFECTIVE_TIMEOUT=10\n", preserved)

                # Confirming Automatic replaces legacy-pending cleanly without GRUB_TIMEOUT.
                boot_settings_helper.set_settings("automatic", "automatic")
                auto_text = configuration.read_text()
                self.assertIn("ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n", auto_text)
                self.assertNotIn("ANDUINOS_BOOT_LEGACY_EFFECTIVE_TIMEOUT", auto_text)
                self.assertNotIn("GRUB_TIMEOUT=", auto_text)
                self.assertNotIn("GRUB_RECORDFAIL_TIMEOUT", auto_text)

                # Confirming Indefinite writes GRUB_TIMEOUT=-1.
                boot_settings_helper.set_settings("indefinite", "automatic")
                indef_text = configuration.read_text()
                self.assertIn("ANDUINOS_BOOT_TIMEOUT_POLICY=indefinite\n", indef_text)
                self.assertIn("GRUB_TIMEOUT=-1\n", indef_text)
                self.assertEqual(update_grub.call_count, 3)

    def test_automatic_policy_on_upstream_grub_writes_fallback_before_policy_marker(self):
        bp = boot_settings_helper.boot_policy
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "etc/default/grub.d").mkdir(parents=True)
            (root / "boot/grub").mkdir(parents=True)
            (root / "etc/default/grub").write_text(
                "GRUB_DEFAULT=0\nGRUB_TIMEOUT_STYLE=hidden\nGRUB_TIMEOUT=0\n"
            )
            config_path = root / "etc/default/grub.d/99-anduinos-control-panel.cfg"
            grub_cfg = root / "boot/grub/grub.cfg"
            grub_cfg.write_text(
                "### BEGIN /etc/grub.d/00_header ###\n"
                'set default="0"\n'
                "### END /etc/grub.d/00_header ###\n"
                "### BEGIN /etc/grub.d/10_linux ###\n"
                "menuentry 'AnduinOS' --class anduinos --class gnu-linux --class os $menuentry_id_option 'gnulinux-simple-abc' {\n"
                "  linux /boot/vmlinuz\n"
                "}\n"
                "### END /etc/grub.d/10_linux ###\n"
                "### BEGIN /etc/grub.d/30_os-prober ###\n"
                "menuentry 'Windows Boot Manager' --class windows --class os $menuentry_id_option 'osprober-efi-1234' {\n"
                "  chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n"
                "}\n"
                "### END /etc/grub.d/30_os-prober ###\n"
            )
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", config_path),
                patch.object(boot_settings_helper, "GRUB_MENU", grub_cfg),
                patch.object(boot_settings_helper, "policy_engine_installed", return_value=False),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
            ):
                boot_settings_helper.set_settings("automatic", "automatic")
                text = config_path.read_text()
                self.assertIn("GRUB_TIMEOUT_STYLE=menu\n", text)
                self.assertIn("GRUB_TIMEOUT=10\n", text)
                self.assertIn("ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n", text)
                self.assertLess(
                    text.index("GRUB_TIMEOUT=10\n"),
                    text.index("ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n"),
                )
                requested, _safety = bp.read_config_inputs(root)
                self.assertIs(requested.mode, bp.TimeoutMode.AUTOMATIC)
                self.assertIsNone(requested.seconds)

                inspection = boot_settings_helper.inspect_boot_policy()
                self.assertFalse(inspection["policy_engine_installed"])
                self.assertEqual(inspection["grub_cfg_status"], "externally_managed")

                # Display-only save preserves both fallback and automatic marker.
                boot_settings_helper.set_settings("unchanged", "large-text")
                preserved = config_path.read_text()
                self.assertIn("GRUB_TIMEOUT_STYLE=menu\n", preserved)
                self.assertIn("GRUB_TIMEOUT=10\n", preserved)
                self.assertIn("ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n", preserved)
                self.assertEqual(update_grub.call_count, 2)

    def test_end_to_end_helper_and_grub_finalizer_preserve_policy_contract(self):
        bp = boot_settings_helper.boot_policy
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "etc/default/grub.d").mkdir(parents=True)
            (root / "boot/grub").mkdir(parents=True)
            (root / "etc/default/grub").write_text(
                "GRUB_DEFAULT=0\nGRUB_TIMEOUT_STYLE=hidden\nGRUB_TIMEOUT=0\n"
            )
            (root / "etc/default/grub.d/10_anduinos.cfg").write_text(
                "ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n"
            )
            config_path = root / "etc/default/grub.d/99-anduinos-control-panel.cfg"
            grub_cfg = root / "boot/grub/grub.cfg"

            def fake_runner(argv):
                if argv[1:2] == ["--target=fs"]:
                    return subprocess.CompletedProcess(argv, 0, "btrfs\n", "")
                if argv[1:2] == ["--target=abstraction"]:
                    return subprocess.CompletedProcess(argv, 0, "\n", "")
                return subprocess.CompletedProcess(argv, 1, "", "")

            def fake_update_grub():
                requested, safety = bp.read_config_inputs(root)
                default_val = "0"
                if config_path.is_file():
                    match = re.search(
                        r"^GRUB_DEFAULT=['\"]?([^'\"\n]+)['\"]?",
                        config_path.read_text(),
                        re.MULTILINE,
                    )
                    if match:
                        default_val = match.group(1)
                assembled = (
                    "### BEGIN /etc/grub.d/00_header ###\n"
                    f'set default="{default_val}"\n'
                    f"{bp.POLICY_BEGIN}\n"
                    "set timeout=0\n"
                    f"{bp.POLICY_END}\n"
                    "### END /etc/grub.d/00_header ###\n"
                    "### BEGIN /etc/grub.d/10_linux ###\n"
                    "menuentry 'AnduinOS' --class anduinos --class gnu-linux --class os $menuentry_id_option 'gnulinux-simple-abc' {\n"
                    "  linux /boot/vmlinuz\n"
                    "}\n"
                    "### END /etc/grub.d/10_linux ###\n"
                    "### BEGIN /etc/grub.d/30_os-prober ###\n"
                    "menuentry 'Windows Boot Manager' --class windows --class os $menuentry_id_option 'osprober-efi-1234' {\n"
                    "  chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n"
                    "}\n"
                    "### END /etc/grub.d/30_os-prober ###\n"
                )
                caps = bp.detect_capabilities(
                    root / "boot/grub", query_logind=False, runner=fake_runner
                )
                finalized = bp.finalize_grub_cfg_text(
                    assembled,
                    requested=requested,
                    safety_constraints=safety,
                    capabilities=caps,
                )
                grub_cfg.write_text(finalized)

            fake_update_grub()
            orig_inspect = bp.inspect_system
            with (
                patch.object(boot_settings_helper.os, "geteuid", return_value=0),
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", config_path),
                patch.object(boot_settings_helper, "GRUB_MENU", grub_cfg),
                patch.object(boot_settings_helper, "update_grub", side_effect=fake_update_grub),
                patch.object(
                    bp,
                    "inspect_system",
                    side_effect=lambda *_a, **_kw: orig_inspect(
                        root, query_logind=False, runner=fake_runner
                    ),
                ),
            ):
                # Automatic on dual-boot -> 10s visible, synced.
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(boot_settings_helper.main(["list-systems"]), 0)
                listed = json.loads(out.getvalue())
                self.assertEqual(listed["inspection"]["grub_cfg_status"], "synced")
                self.assertEqual(
                    listed["inspection"]["effective"]["predicted_timeout"], 10
                )

                # Explicit 0s on dual-boot -> 0s menu/0, recordfail 30s intact!
                boot_settings_helper.set_settings("0", "automatic", "osprober-efi-1234")
                rendered_cfg = grub_cfg.read_text()
                self.assertIn("set timeout=30\n", rendered_cfg)
                self.assertIn("    set timeout_style=menu\n    set timeout=0\n", rendered_cfg)
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(boot_settings_helper.main(["list-systems"]), 0)
                listed = json.loads(out.getvalue())
                self.assertEqual(listed["current"], "osprober-efi-1234")
                self.assertEqual(listed["inspection"]["grub_cfg_status"], "synced")
                self.assertEqual(
                    listed["inspection"]["effective"]["predicted_timeout"], 0
                )

    def test_legacy_timeout_change_preserves_high_resolution_when_display_is_gone(self):
        with tempfile.TemporaryDirectory() as directory:
            configuration = Path(directory) / "99-test.cfg"
            configuration.write_text('GRUB_GFXMODE="2560x1440,auto"\n')
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "preferred_graphics_mode", side_effect=AssertionError("must not probe")),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
            ):
                boot_settings_helper.set_timeout(5)

            self.assertIn('GRUB_GFXMODE="2560x1440,auto"\n', configuration.read_text())
            update_grub.assert_called_once_with()

    def test_failed_grub_refresh_restores_the_previous_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            configuration = Path(directory) / "99-test.cfg"
            configuration.write_text("previous\n")
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(
                    boot_settings_helper,
                    "update_grub",
                    side_effect=RuntimeError("failed"),
                ),
                self.assertRaises(RuntimeError),
            ):
                boot_settings_helper.set_timeout(10)

            self.assertEqual(configuration.read_text(), "previous\n")

    def test_setting_automatic_writes_auto_gfxmode(self):
        with tempfile.TemporaryDirectory() as directory:
            configuration = Path(directory) / "grub.d" / "99-test.cfg"
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
            ):
                boot_settings_helper.set_settings(5, "automatic")

            self.assertIn('GRUB_GFXMODE="auto"\n', configuration.read_text())
            self.assertIn(
                'GRUB_GFXPAYLOAD_LINUX="auto"\n',
                configuration.read_text(),
            )
            update_grub.assert_called_once_with()

    def test_high_resolution_uses_connected_preferred_mode_with_auto_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disconnected = root / "card0-HDMI-A-1"
            disconnected.mkdir()
            (disconnected / "status").write_text("connected\n")
            (disconnected / "enabled").write_text("disabled\n")
            (disconnected / "modes").write_text("3840x2160\n")
            connected = root / "card1-eDP-1"
            connected.mkdir()
            (connected / "status").write_text("connected\n")
            (connected / "modes").write_text("2560x1600\n1920x1200\n")
            self.assertEqual(
                boot_settings_helper.preferred_graphics_mode(root), "2560x1600"
            )
            configuration = root / "grub.d" / "99-test.cfg"
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "preferred_graphics_mode", return_value="2560x1600"),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
            ):
                boot_settings_helper.set_settings(5, "high-resolution")
            self.assertIn('GRUB_GFXMODE="2560x1600,auto"\n', configuration.read_text())
            update_grub.assert_called_once_with()

    def test_high_resolution_rejects_unusable_connector_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            connector = root / "card0-eDP-1"
            connector.mkdir()
            (connector / "status").write_text("connected\n")
            (connector / "modes").write_text("2560x1600;reboot\n")
            with self.assertRaises(ValueError):
                boot_settings_helper.preferred_graphics_mode(root)

    def test_display_mode_is_restricted_to_fixed_choices(self):
        self.assertEqual(
            boot_settings_helper.parse_display_mode("large-text"),
            "large-text",
        )
        self.assertEqual(boot_settings_helper.parse_display_mode("native"), "automatic")
        self.assertEqual(boot_settings_helper.parse_display_mode("high-resolution"), "high-resolution")
        self.assertEqual(boot_settings_helper.parse_display_mode("text-console"), "text-console")
        with self.assertRaises(ValueError):
            boot_settings_helper.parse_display_mode("2560x1440; reboot")

    def test_text_console_writes_terminal_output_and_reverts_cleanly_to_graphics(self):
        with tempfile.TemporaryDirectory() as directory:
            configuration = Path(directory) / "grub.d" / "99-test.cfg"
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
            ):
                boot_settings_helper.set_settings("unchanged", "text-console")
                text_cfg = configuration.read_text()
                self.assertIn('GRUB_TERMINAL_OUTPUT="console"\n', text_cfg)
                self.assertNotIn("GRUB_GFXMODE=", text_cfg)
                # Timeout-only updates preserve text-console mode.
                boot_settings_helper.set_timeout(5)
                self.assertIn('GRUB_TERMINAL_OUTPUT="console"\n', configuration.read_text())
                # Switching back to a graphical mode clears GRUB_TERMINAL_OUTPUT.
                boot_settings_helper.set_settings("unchanged", "large-text")
                gfx_cfg = configuration.read_text()
                self.assertNotIn("GRUB_TERMINAL_OUTPUT=", gfx_cfg)
                self.assertIn("GRUB_GFXMODE=", gfx_cfg)
                self.assertEqual(update_grub.call_count, 3)

    def test_encrypted_uefi_uses_unlock_env_as_single_source_and_cleans_legacy_console(self):
        with tempfile.TemporaryDirectory() as directory:
            configuration = Path(directory) / "grub.d" / "99-anduinos-control-panel.cfg"
            state = {"mode": "graphical", "supported": True}
            calls: list[str | None] = []

            def fake_unlock_display_settings(mode=None):
                calls.append(mode)
                if mode is not None:
                    state["mode"] = mode
                return dict(state)

            fake_pkg = types.ModuleType("anduinos_secureboot")
            fake_grub = types.ModuleType("anduinos_secureboot.grub")
            fake_grub.unlock_display_settings = fake_unlock_display_settings
            fake_pkg.grub = fake_grub

            with (
                patch.object(boot_settings_helper, "DEFAULT_CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
                patch.object(boot_settings_helper, "_grub_cfg_is_synced", return_value=True) as synced,
                patch.dict(sys.modules, {"anduinos_secureboot": fake_pkg, "anduinos_secureboot.grub": fake_grub}),
            ):
                # 1. Fresh encrypted install (no 99-cfg): toggling Text console <-> Automatic
                #    writes ESP unlock-grubenv only, never creates 99-cfg, and skips update-grub.
                boot_settings_helper.set_settings("automatic", "text-console")
                self.assertEqual(state["mode"], "text")
                self.assertEqual(calls, [None, "text"])
                self.assertFalse(configuration.exists())
                update_grub.assert_not_called()

                calls.clear()
                boot_settings_helper.set_settings("automatic", "automatic")
                self.assertEqual(state["mode"], "graphical")
                self.assertEqual(calls, [None, "graphical"])
                self.assertFalse(configuration.exists())
                update_grub.assert_not_called()

                # 2. Save Large text mode -> writes GRUB_GFXMODE to 99-cfg and runs update-grub.
                calls.clear()
                boot_settings_helper.set_settings("automatic", "large-text")
                self.assertEqual(state["mode"], "graphical")
                self.assertEqual(update_grub.call_count, 1)
                self.assertIn(f'GRUB_GFXMODE="{boot_settings_helper.LARGE_TEXT_GFXMODE}"', configuration.read_text())

                # 3. Switch to Text console while Large text is saved: preserves GRUB_GFXMODE,
                #    never writes GRUB_TERMINAL_OUTPUT="console", skips update-grub!
                calls.clear()
                boot_settings_helper.set_settings("automatic", "text-console")
                self.assertEqual(state["mode"], "text")
                self.assertEqual(calls, [None, "text"])
                self.assertEqual(update_grub.call_count, 1)
                cfg_text = configuration.read_text()
                self.assertNotIn("GRUB_TERMINAL_OUTPUT=", cfg_text)
                self.assertIn(f'GRUB_GFXMODE="{boot_settings_helper.LARGE_TEXT_GFXMODE}"', cfg_text)

                # 4. While in Text console, changing ONLY timeout updates GRUB_TIMEOUT and
                #    preserves existing GRUB_GFXMODE verbatim without adding console!
                calls.clear()
                boot_settings_helper.set_settings(10, "text-console")
                self.assertEqual(state["mode"], "text")
                self.assertEqual(calls, [None, "text"])
                self.assertEqual(update_grub.call_count, 2)
                cfg_after_timeout = configuration.read_text()
                self.assertIn("GRUB_TIMEOUT=10\n", cfg_after_timeout)
                self.assertIn(f'GRUB_GFXMODE="{boot_settings_helper.LARGE_TEXT_GFXMODE}"', cfg_after_timeout)
                self.assertNotIn("GRUB_TERMINAL_OUTPUT=", cfg_after_timeout)

                # 5. Legacy cleanup: leftover GRUB_TERMINAL_OUTPUT="console" in 99-cfg IS
                #    stripped and triggers update-grub once even when staying in text-console!
                configuration.write_text(
                    "# Managed by AnduinOS Control Panel.\n"
                    "ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n"
                    'GRUB_TERMINAL_OUTPUT="console"\n'
                )
                calls.clear()
                boot_settings_helper.set_settings("automatic", "text-console")
                self.assertEqual(update_grub.call_count, 3)
                self.assertNotIn("GRUB_TERMINAL_OUTPUT=", configuration.read_text())
                self.assertEqual(calls, [None, "text"])

                # 6. Stale /boot/grub/grub.cfg still forces update-grub even when 99-cfg is unchanged.
                synced.return_value = False
                calls.clear()
                boot_settings_helper.set_settings("automatic", "text-console")
                self.assertEqual(update_grub.call_count, 4)
                self.assertEqual(calls, [None, "text"])
                synced.return_value = True

                # 7. Legacy timeout-only call does not touch unlock env.
                calls.clear()
                boot_settings_helper.set_timeout(5)
                self.assertEqual(calls, [])

                # 8. Unencrypted / unsupported installations write GRUB_TERMINAL_OUTPUT="console"
                #    to 99-cfg and run update-grub without touching ESP.
                state["supported"] = False
                calls.clear()
                before_calls = update_grub.call_count
                boot_settings_helper.set_settings("unchanged", "text-console")
                self.assertEqual(calls, [None])
                self.assertEqual(update_grub.call_count, before_calls + 1)
                self.assertIn('GRUB_TERMINAL_OUTPUT="console"\n', configuration.read_text())

    def test_encrypted_uefi_fast_path_clears_pending_on_both_esp_copies(self):
        from anduinos_secureboot import boot_chain, grub

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configuration = root / "grub.d" / "99-anduinos-control-panel.cfg"
            esp = root / "efi"
            vendor = esp / "EFI/AnduinOS"
            fallback = esp / "EFI/BOOT"
            vendor.mkdir(parents=True)
            fallback.mkdir(parents=True)
            dirty_env = boot_chain.format_grubenv({
                "anduinos_unlock_mode": "graphical",
                "anduinos_unlock_gfx_pending": "1",
            })
            for directory_path in (vendor, fallback):
                (directory_path / boot_chain.UNLOCK_ENV_NAME).write_bytes(dirty_env)

            def fake_unlock(mode=None):
                if mode is None:
                    current = boot_chain.read_unlock_env(vendor / boot_chain.UNLOCK_ENV_NAME)
                    return {"supported": True, "mode": current.get("anduinos_unlock_mode", "graphical")}
                encoded = boot_chain.format_grubenv({
                    "anduinos_unlock_mode": mode,
                    "anduinos_unlock_gfx_pending": "0",
                })
                for directory_path in (vendor, fallback):
                    (directory_path / boot_chain.UNLOCK_ENV_NAME).write_bytes(encoded)
                return {"supported": True, "mode": mode}

            with (
                patch.object(boot_settings_helper, "DEFAULT_CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "update_grub") as update_grub,
                patch.object(boot_settings_helper, "_grub_cfg_is_synced", return_value=True),
                patch.object(grub, "unlock_display_settings", side_effect=fake_unlock),
            ):
                boot_settings_helper.set_settings("automatic", "text-console")
                update_grub.assert_not_called()
                expected = {"anduinos_unlock_mode": "text", "anduinos_unlock_gfx_pending": "0"}
                self.assertEqual(boot_chain.read_unlock_env(vendor / boot_chain.UNLOCK_ENV_NAME), expected)
                self.assertEqual(boot_chain.read_unlock_env(fallback / boot_chain.UNLOCK_ENV_NAME), expected)

    def test_unlock_display_sync_handles_missing_toolkit_and_surfaces_write_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            configuration = Path(directory) / "grub.d" / "99-anduinos-control-panel.cfg"
            fake_pkg = types.ModuleType("anduinos_secureboot")
            fake_grub = types.ModuleType("anduinos_secureboot.grub")

            def failing_write(mode=None):
                if mode is None:
                    return {"supported": True, "mode": "graphical"}
                raise OSError("ESP read-only")

            fake_grub.unlock_display_settings = failing_write
            fake_pkg.grub = fake_grub

            with (
                patch.object(boot_settings_helper, "DEFAULT_CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "update_grub"),
                patch.object(boot_settings_helper, "_grub_cfg_is_synced", return_value=True),
                patch.dict(sys.modules, {"anduinos_secureboot": fake_pkg, "anduinos_secureboot.grub": fake_grub}),
                self.assertRaisesRegex(OSError, "ESP read-only"),
            ):
                boot_settings_helper.set_settings("automatic", "text-console")

            with (
                patch.object(boot_settings_helper, "DEFAULT_CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", configuration),
                patch.object(boot_settings_helper, "update_grub"),
                patch.dict(sys.modules, {"anduinos_secureboot": None, "anduinos_secureboot.grub": None}),
            ):
                boot_settings_helper.set_settings("unchanged", "automatic")
            self.assertIn('GRUB_GFXMODE="auto"\n', configuration.read_text())

    def test_main_requires_root_and_a_complete_fixed_action(self):
        with (
            patch.object(boot_settings_helper.os, "geteuid", return_value=1000),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(
                boot_settings_helper.main(["set-timeout", "10"]), 77
            )
        with (
            patch.object(boot_settings_helper.os, "geteuid", return_value=0),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(boot_settings_helper.main(["other", "10"]), 64)

    def test_main_passes_only_a_validated_integer_to_the_operation(self):
        with (
            patch.object(boot_settings_helper.os, "geteuid", return_value=0),
            patch.object(boot_settings_helper, "set_timeout") as set_timeout,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                boot_settings_helper.main(["set-timeout", "10"]), 0
            )
        set_timeout.assert_called_once_with(10)

    def test_main_passes_validated_combined_settings_and_policy_tokens(self):
        with (
            patch.object(boot_settings_helper.os, "geteuid", return_value=0),
            patch.object(boot_settings_helper, "set_settings") as set_settings,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                boot_settings_helper.main(
                    ["set-settings", "10", "native"]
                ),
                0,
            )
            self.assertEqual(
                boot_settings_helper.main(
                    ["set-settings", "automatic", "large-text"]
                ),
                0,
            )
            self.assertEqual(
                boot_settings_helper.main(
                    ["set-settings", "indefinite", "automatic", "gnulinux-simple-abc"]
                ),
                0,
            )
        self.assertEqual(
            [call.args for call in set_settings.call_args_list],
            [
                (10, "automatic"),
                ("automatic", "large-text"),
                ("indefinite", "automatic", "gnulinux-simple-abc"),
            ],
        )


    def test_set_settings_supports_utf8_linux_default_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = tmp_path / "etc/default/grub.d/99-anduinos-control-panel.cfg"
            menu = tmp_path / "boot/grub/grub.cfg"
            menu.parent.mkdir(parents=True)
            linux_title = "Ubuntu \u2014 ESP ABCD-1234"
            menu.write_text(
                "### BEGIN /etc/grub.d/00_header ###\n"
                "set default=\"0\"\n"
                "### END /etc/grub.d/00_header ###\n"
                "### BEGIN /etc/grub.d/10_linux ###\n"
                "menuentry 'AnduinOS' --class anduinos --class os $menuentry_id_option 'gnulinux-simple-1' {\n"
                "}\n"
                "### END /etc/grub.d/10_linux ###\n"
                "### BEGIN /etc/grub.d/43_anduinos_linux ###\n"
                f"menuentry '{linux_title}' --class gnu-linux --class os {{\n"
                "}\n"
                "### END /etc/grub.d/43_anduinos_linux ###\n",
                encoding="utf-8",
            )
            def fake_update() -> None:
                menu.write_text(
                    menu.read_text(encoding="utf-8").replace(
                        'set default="0"', f'set default="{linux_title}"', 1
                    ),
                    encoding="utf-8",
                )
            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", cfg),
                patch.object(boot_settings_helper, "GRUB_MENU", menu),
                patch.object(boot_settings_helper, "update_grub", side_effect=fake_update),
            ):
                boot_settings_helper.set_settings("automatic", "large-text", linux_title)
                written = cfg.read_text(encoding="utf-8")
                self.assertIn(f"GRUB_DEFAULT='{linux_title}'", written)
                boot_settings_helper.set_timeout(5)
                written2 = cfg.read_text(encoding="utf-8")
                self.assertIn("GRUB_TIMEOUT=5", written2)
                self.assertIn(f"GRUB_DEFAULT='{linux_title}'", written2)

    def test_changing_default_os_repeatedly_replaces_previous_grub_default_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = tmp_path / "etc/default/grub.d/99-anduinos-control-panel.cfg"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(
                "# Custom admin comment\n"
                "GRUB_DEFAULT='stale-entry-1'\n"
                "export GRUB_DEFAULT='stale-entry-2'\n"
                'GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n',
                encoding="utf-8",
            )
            menu = tmp_path / "boot/grub/grub.cfg"
            menu.parent.mkdir(parents=True)
            linux_title = "Ubuntu \u2014 ESP ABCD-1234"

            def write_menu(current_default: str) -> None:
                menu.write_text(
                    "### BEGIN /etc/grub.d/00_header ###\n"
                    f'set default="{current_default}"\n'
                    "### END /etc/grub.d/00_header ###\n"
                    "### BEGIN /etc/grub.d/10_linux ###\n"
                    "menuentry 'AnduinOS' --class anduinos --class os $menuentry_id_option 'gnulinux-simple-1' {\n"
                    "}\n"
                    "### END /etc/grub.d/10_linux ###\n"
                    "### BEGIN /etc/grub.d/42_anduinos_windows ###\n"
                    "menuentry 'Windows Boot Manager' --class windows --class os {\n"
                    "}\n"
                    "### END /etc/grub.d/42_anduinos_windows ###\n"
                    "### BEGIN /etc/grub.d/43_anduinos_linux ###\n"
                    f"menuentry '{linux_title}' --class gnu-linux --class os {{\n"
                    "}\n"
                    "### END /etc/grub.d/43_anduinos_linux ###\n",
                    encoding="utf-8",
                )

            write_menu("0")

            def fake_update() -> None:
                text = cfg.read_text(encoding="utf-8")
                defaults = [
                    line for line in text.splitlines()
                    if re.match(r"^\s*(?:export\s+)?GRUB_DEFAULT\s*=", line)
                ]
                self.assertEqual(len(defaults), 1, defaults)
                raw = defaults[0].split("=", 1)[1].strip()
                if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
                    raw = raw[1:-1]
                write_menu(raw)

            with (
                patch.object(boot_settings_helper, "CONFIGURATION_PATH", cfg),
                patch.object(boot_settings_helper, "GRUB_MENU", menu),
                patch.object(boot_settings_helper, "update_grub", side_effect=fake_update),
            ):
                for target in ("Windows Boot Manager", linux_title, "gnulinux-simple-1"):
                    boot_settings_helper.set_settings("automatic", "automatic", target)
                    text = cfg.read_text(encoding="utf-8")
                    default_lines = [
                        line for line in text.splitlines()
                        if re.match(r"^\s*(?:export\s+)?GRUB_DEFAULT\s*=", line)
                    ]
                    self.assertEqual(len(default_lines), 1, text)
                    self.assertIn("# Custom admin comment\n", text)
                    self.assertIn('GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', text)

                # Omitting default_id must still preserve the single GRUB_DEFAULT line.
                boot_settings_helper.set_settings("5", "automatic")
                final_text = cfg.read_text(encoding="utf-8")
                default_lines = [
                    line for line in final_text.splitlines()
                    if re.match(r"^\s*(?:export\s+)?GRUB_DEFAULT\s*=", line)
                ]
                self.assertEqual(default_lines, ["GRUB_DEFAULT=gnulinux-simple-1"])
                self.assertIn("GRUB_TIMEOUT=5\n", final_text)

    def test_list_systems_includes_boot_display_state(self) -> None:
        fake_display = {
            "configured_mode": "large-text",
            "effective_mode": "text-console",
            "effective_unlock_mode": "text",
            "esp_mode": "text",
            "encrypted_unlock": True,
            "legacy_stub": False,
        }
        with (
            patch.object(boot_settings_helper.os, "geteuid", return_value=0),
            patch.object(boot_settings_helper, "read_boot_systems", return_value={"entries": [], "current": None}),
            patch.object(boot_settings_helper, "inspect_boot_policy", return_value={"grub_cfg_status": "synced"}),
            patch.object(boot_settings_helper, "_inspect_boot_display_state", return_value=fake_display),
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(boot_settings_helper.main(["list-systems"]), 0)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["boot_display"], fake_display)

if __name__ == "__main__":
    unittest.main()
