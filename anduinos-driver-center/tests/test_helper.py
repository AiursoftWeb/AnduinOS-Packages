from importlib.machinery import SourceFileLoader
import contextlib
import io
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import call, patch


ROOT = Path(__file__).resolve().parents[1]
loader = SourceFileLoader("driver_helper", str(ROOT / "scripts/driver-helper"))
driver_helper = types.ModuleType(loader.name)
loader.exec_module(driver_helper)


class HelperTests(unittest.TestCase):

    def test_unprivileged_requests_cannot_reach_commands(self):
        with (
            patch.object(driver_helper.os, "geteuid", return_value=1000),
            patch.object(driver_helper.subprocess, "run") as run,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertNotEqual(driver_helper.main(["install-audio"]), 0)
            run.assert_not_called()

    def test_dispatch_rejects_unknown_extra_and_shell_arguments(self):
        for arguments in (
            [], ["install-audio", "extra"], ["set-printing-enabled", "maybe"],
            ["install; reboot"], ["$(id)"],
            ["recovery-prepare", "/dev/sda"], ["recovery-install", "other-package"],
            ["recovery-boot", "extra"], ["encryption-change", "/dev/sda"],
            ["encryption-inspect", "extra"],
            ["install-intel-acceleration", "linux-image-generic"],
            ["install-intel-acceleration", "--allow-unauthenticated"],
        ):
            with (
                self.subTest(arguments=arguments),
                patch.object(driver_helper.os, "geteuid", return_value=0),
                patch.object(driver_helper.subprocess, "run") as run,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertNotEqual(driver_helper.main(arguments), 0)
                run.assert_not_called()

    def test_intel_acceleration_install_requires_eligible_hardware_and_verifies_dpkg(self):
        package = "intel-opencl-icd"
        for eligible, installed, code in ((False, False, 1), (True, False, 1), (True, True, 0)):
            with (
                self.subTest(eligible=eligible, installed=installed),
                patch.object(driver_helper.os, "geteuid", return_value=0),
                patch("anduinos_driver_center.intel_graphics.discover", return_value=[]),
                patch("anduinos_driver_center.intel_graphics.supports_acceleration_packages", return_value=eligible),
                patch.object(driver_helper, "run") as run,
                patch("anduinos_driver_center.driver_update.install", return_value=None) as install,
                patch.object(driver_helper, "package_is_installed", return_value=installed) as verify,
                patch.object(driver_helper.sys, "stdin", io.StringIO("")),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(driver_helper.main(["install-intel-acceleration", package]), code)
                if eligible:
                    run.assert_called_once_with(["apt-get", "update"])
                    install.assert_called_once_with(f"{package}:amd64", None)
                    verify.assert_called_once_with(f"{package}:amd64")
                else:
                    run.assert_not_called()
                    install.assert_not_called()
                    verify.assert_not_called()

    def test_install_intel_acceleration_sends_and_reuses_removal_plan(self):
        from anduinos_driver_center.intel_graphics import INTEL_INSTALL_CONFIRMATION

        package = "intel-media-va-driver-non-free"
        native = f"{package}:amd64"
        plan = {"package": native, "changes": [
            {"package": "intel-media-va-driver:amd64", "before": "1", "after": None},
        ]}
        for approved in (False, True):
            with (
                self.subTest(approved=approved),
                patch.object(driver_helper.os, "geteuid", return_value=0),
                patch("anduinos_driver_center.intel_graphics.discover", return_value=[]),
                patch("anduinos_driver_center.intel_graphics.supports_acceleration_packages", return_value=True),
                patch("anduinos_driver_center.driver_update.install", return_value=None if approved else plan) as install,
                patch.object(driver_helper, "apt_update") as refresh,
                patch.object(driver_helper, "package_is_installed", return_value=True) as verify,
                patch.object(driver_helper.sys, "stdin", io.StringIO(json.dumps(plan) if approved else "")),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(driver_helper.main(["install-intel-acceleration", package]), 0)
                install.assert_called_once_with(native, plan if approved else None)
                if approved:
                    refresh.assert_not_called()
                    verify.assert_called_once_with(native)
                else:
                    refresh.assert_called_once_with()
                    verify.assert_not_called()
                    lines = output.getvalue().splitlines()
                    self.assertEqual(json.loads(lines[lines.index(INTEL_INSTALL_CONFIRMATION) + 1]), plan)

    def test_encryption_dispatch_uses_the_same_guarded_helper_and_private_stream(self):
        for action in ("inspect", "change"):
            with self.subTest(action=action), patch.object(driver_helper.os, "geteuid", return_value=0), \
                 patch.object(driver_helper, "require_pro_license_exact") as pro_gate, \
                 patch("anduinos_driver_center.encryption_credentials.main", return_value=0) as operation:
                self.assertEqual(driver_helper.main(["encryption-" + action]), 0)
                operation.assert_called_once_with(action, driver_helper.sys.stdin)
                if action == "change":
                    pro_gate.assert_called_once_with()
                else:
                    pro_gate.assert_not_called()

    def test_recovery_prepare_requires_anduinos_bootloader_before_partitioning(self):
        with (
            patch.object(driver_helper.os, "geteuid", return_value=0),
            patch.object(driver_helper, "require_pro_license_exact") as pro_gate,
            patch("anduinos_driver_center.recovery.require_recovery_bootloader",
                  side_effect=RuntimeError("Switch to AnduinOS Bootloader")) as boot_gate,
            patch("anduinos_driver_center.recovery_partition.prepare") as prepare,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(driver_helper.main(["recovery-prepare"]), 1)
            pro_gate.assert_called_once_with()
            boot_gate.assert_called_once_with()
            prepare.assert_not_called()

        with (
            patch.object(driver_helper.os, "geteuid", return_value=0),
            patch.object(driver_helper, "require_pro_license_exact") as pro_gate,
            patch("anduinos_driver_center.recovery.require_recovery_bootloader") as boot_gate,
            patch("anduinos_driver_center.recovery_partition.prepare") as prepare,
            patch.object(driver_helper.sys, "stdin", io.StringIO('{"disk": "/dev/vda"}')),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(driver_helper.main(["recovery-prepare"]), 0)
            pro_gate.assert_called_once_with()
            boot_gate.assert_called_once_with()
            prepare.assert_called_once_with({"disk": "/dev/vda"})

    def test_pro_mutations_require_exact_offline_hardware_license(self):
        for argv in (
            ["encryption-change"],
            ["encryption-migrate-keymap"],
            ["encryption-keyboard", ""],
            ["recovery-prepare"],
            ["recovery-install", "anduinos-recovery-env"],
            ["recovery-boot"],
        ):
            with self.subTest(argv=argv), \
                 patch.object(driver_helper.os, "geteuid", return_value=0), \
                 patch.object(driver_helper, "require_pro_license_exact", side_effect=PermissionError("Not activated")), \
                 patch.object(driver_helper.subprocess, "run") as run, \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(driver_helper.main(argv), 0)
                run.assert_not_called()

    def test_driver_helper_has_no_reverse_control_panel_dependency(self):
        source = (ROOT / "scripts/driver-helper").read_text(encoding="utf-8")
        self.assertNotIn("boot-settings-helper", source)
        self.assertNotIn("99-anduinos-control-panel.cfg", source)
        self.assertNotIn("encryption-display", source)
        with (
            patch.object(driver_helper.os, "geteuid", return_value=0),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(driver_helper.main(["encryption-display"]), 64)
            self.assertEqual(driver_helper.main(["encryption-display", "text"]), 64)

    def test_command_boundary_preserves_arguments_and_reports_failure(self):
        arguments = ["test-program", "literal; $(not-a-command)"]
        with (
            patch.object(driver_helper.subprocess, "run", return_value=types.SimpleNamespace(returncode=23)) as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaises(RuntimeError):
                driver_helper.run(arguments)
        self.assertEqual(run.call_args.args[0], arguments)
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_recommended_install_updates_sources_and_delegates_to_ubuntu_drivers(self):
        with (
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_recommended()
        update.assert_called_once_with()
        run.assert_called_once_with(["ubuntu-drivers", "install"])

    def test_refresh_driver_info_only_updates_software_sources(self):
        with patch.object(driver_helper, "apt_update") as update:
            driver_helper.refresh_driver_info()
        update.assert_called_once_with()

    def test_rejects_package_not_reported_by_ubuntu_drivers(self):
        for package in ("definitely-not-a-driver", "driver; reboot", "$(id)", "--reinstall"):
            with (
                self.subTest(package=package),
                patch.object(driver_helper, "available_driver_packages", return_value={"nvidia-driver-595-open"}),
                patch.object(driver_helper, "run") as run,
            ):
                with self.assertRaises(ValueError):
                    driver_helper.install_driver(package)
                run.assert_not_called()

    def test_selected_graphics_driver_is_delegated_to_ubuntu_drivers(self):
        with (
            patch.object(driver_helper, "available_driver_packages", return_value={"nvidia-driver-595-open"}),
            patch.object(driver_helper, "package_is_installed", return_value=False),
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_driver("nvidia-driver-595-open")
        update.assert_called_once_with()
        run.assert_called_once_with(["ubuntu-drivers", "install", "nvidia-driver-595-open"])

    def test_existing_graphics_driver_is_repaired_after_ubuntu_drivers(self):
        with (
            patch.object(driver_helper, "available_driver_packages", return_value={"nvidia-driver-595-open"}),
            patch.object(driver_helper, "package_is_installed", return_value=True),
            patch.object(driver_helper, "apt_update"),
            patch.object(driver_helper, "repair_nvidia_stack") as repair,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_driver("nvidia-driver-595-open")
        run.assert_called_once_with(
            ["ubuntu-drivers", "install", "nvidia-driver-595-open"]
        )
        repair.assert_called_once_with("nvidia-driver-595-open")

    def test_nvidia_repair_selects_only_requested_family_and_running_kernel(self):
        installed = [
            "libnvidia-compute-595:amd64",
            "nvidia-dkms-595-open",
            "nvidia-driver-595-open",
            "nvidia-firmware-595-595.10.20",
            "nvidia-utils-595",
            "xserver-xorg-video-nvidia-595",
            "linux-modules-nvidia-595-open-test-kernel",
            "linux-modules-nvidia-595-open-old-kernel",
            "nvidia-driver-580-open",
            "nvidia-utils-580",
            "nvidia-dkms-595-server-open",
            "libnvidia-egl-wayland1:amd64",
        ]
        with patch.object(
            driver_helper, "installed_nvidia_packages", return_value=installed
        ):
            selected = driver_helper.nvidia_repair_packages(
                "nvidia-driver-595-open", "test-kernel"
            )
        self.assertEqual(
            selected,
            sorted(
                [
                    "libnvidia-compute-595:amd64",
                    "linux-modules-nvidia-595-open-test-kernel",
                    "nvidia-dkms-595-open",
                    "nvidia-driver-595-open",
                    "nvidia-firmware-595-595.10.20",
                    "nvidia-utils-595",
                    "xserver-xorg-video-nvidia-595",
                ]
            ),
        )

    def test_nvidia_repair_never_loads_the_live_graphics_module(self):
        with (
            patch.object(
                driver_helper,
                "installed_nvidia_packages",
                return_value=["nvidia-driver-595-open", "nvidia-utils-595"],
            ),
            patch.object(
                driver_helper.os,
                "uname",
                return_value=types.SimpleNamespace(release="test-kernel"),
            ),
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.repair_nvidia_stack("nvidia-driver-595-open")
        self.assertEqual(
            run.call_args_list,
            [
                call([
                    "apt-get", "install", "-y", "--reinstall",
                    "nvidia-driver-595-open", "nvidia-utils-595",
                ]),
                call(["depmod", "-a", "test-kernel"]),
                call(["modinfo", "-k", "test-kernel", "nvidia"]),
            ],
        )

    def test_repair_action_validates_and_preserves_selected_package(self):
        with (
            patch.object(
                driver_helper,
                "available_driver_packages",
                return_value={"nvidia-driver-595-open"},
            ),
            patch.object(driver_helper, "package_is_installed", return_value=True),
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "repair_nvidia_stack") as repair,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.repair_nvidia_driver("nvidia-driver-595-open")
        update.assert_called_once_with()
        run.assert_called_once_with(
            ["ubuntu-drivers", "install", "nvidia-driver-595-open"]
        )
        repair.assert_called_once_with("nvidia-driver-595-open")

    def test_xbox_package_name_is_fixed(self):
        with (
            patch.object(driver_helper, "apt_update"),
            patch.object(driver_helper, "run") as run,
            patch.object(
                driver_helper.os,
                "uname",
                return_value=types.SimpleNamespace(release="test-kernel"),
            ),
        ):
            driver_helper.install_xbox(reinstall=True)
        self.assertEqual(
            run.call_args_list,
            [
                call([
                    "apt-get", "install", "-y", "--reinstall",
                    "linux-headers-test-kernel",
                    "anduinos-xbox-controller-driver",
                ]),
                call(["dkms", "autoinstall", "-k", "test-kernel"]),
                call(["depmod", "-a", "test-kernel"]),
                call(["modinfo", "-k", "test-kernel", "hid-xpadneo"]),
            ],
        )

    def test_audio_package_names_are_fixed(self):
        with (
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_audio()
        update.assert_called_once_with()
        run.assert_called_once_with(
            [
                "apt-get",
                "install",
                "-y",
                "firmware-sof-anduinos",
                "alsa-ucm-conf-anduinos",
            ]
        )

    def test_fingerprint_install_and_repair_packages_and_service(self):
        with (
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_fingerprint()
        update.assert_called_once_with()
        self.assertEqual(
            run.call_args_list,
            [
                unittest.mock.call(
                    [
                        "apt-get",
                        "install",
                        "-y",
                        "fprintd",
                        "libpam-fprintd",
                        "libfprint-2-2",
                        "libfprint-2-tod1",
                    ]
                ),
                unittest.mock.call(["systemctl", "unmask", "fprintd.service"]),
                unittest.mock.call(["systemctl", "restart", "fprintd.service"]),
            ],
        )

        with (
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_fingerprint(reinstall=True)
        update.assert_called_once_with()
        self.assertEqual(
            run.call_args_list,
            [
                unittest.mock.call(
                    [
                        "apt-get",
                        "install",
                        "-y",
                        "--reinstall",
                        "fprintd",
                        "libpam-fprintd",
                        "libfprint-2-2",
                        "libfprint-2-tod1",
                    ]
                ),
                unittest.mock.call(["systemctl", "unmask", "fprintd.service"]),
                unittest.mock.call(["systemctl", "restart", "fprintd.service"]),
            ],
        )

    def test_audio_repair_reinstalls_both_support_packages(self):
        with (
            patch.object(driver_helper, "apt_update"),
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_audio(reinstall=True)
        run.assert_called_once_with(
            ["apt-get", "install", "-y", "--reinstall", *driver_helper.AUDIO_PACKAGES]
        )

    def test_printing_support_package_names_are_fixed(self):
        with (
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_printing_support()
        update.assert_called_once_with()
        run.assert_called_once_with(
            ["apt-get", "install", "-y", *driver_helper.PRINTING_PACKAGES]
        )
        self.assertEqual(
            driver_helper.PRINTING_PACKAGES,
            (
                "cups",
                "cups-client",
                "cups-core-drivers",
                "cups-filters",
                "cups-filters-core-drivers",
                "cups-ipp-utils",
                "cups-browsed",
                "avahi-daemon",
                "ipp-usb",
                "cups-pk-helper",
                "printer-driver-all",
                "sane-airscan",
            ),
        )

    def test_disabling_printing_masks_every_activation_path(self):
        with patch.object(driver_helper, "run") as run:
            driver_helper.set_printing_enabled(False)
        run.assert_called_once_with(
            ["systemctl", "mask", "--now", *driver_helper.PRINTING_UNITS]
        )

    def test_enabling_printing_unmasks_then_starts_autostart_units(self):
        with patch.object(driver_helper, "run") as run:
            driver_helper.set_printing_enabled(True)
        self.assertEqual(
            run.call_args_list,
            [
                call(
                    ["systemctl", "unmask", *driver_helper.PRINTING_UNITS]
                ),
                call(
                    [
                        "systemctl",
                        "enable",
                        "--now",
                        *driver_helper.PRINTING_AUTOSTART_UNITS,
                    ]
                ),
            ],
        )

    def test_resume_print_queues_only_enables_paused_queues(self):
        result = types.SimpleNamespace(
            returncode=0,
            stdout=(
                "printer Office is idle. enabled since Monday\n"
                "printer Lab disabled since Tuesday\n"
            ),
            stderr="",
        )
        with (
            patch.object(driver_helper.subprocess, "run", return_value=result),
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.resume_print_queues()
        run.assert_called_once_with(["cupsenable", "Lab"])


    def test_nvidia_repair_installs_missing_prebuilt_module_and_flavor_metapackage(self):
        before = [
            "nvidia-driver-595-open",
            "nvidia-utils-595",
            "linux-modules-nvidia-595-open-7.0.0-44-generic",
            "linux-modules-nvidia-595-open-generic-hwe-26.04",
        ]
        after = [
            "nvidia-driver-595-open",
            "nvidia-utils-595",
            "linux-modules-nvidia-595-open-7.0.0-48-generic",
            "linux-modules-nvidia-595-open-generic-hwe-26.04",
        ]
        with (
            patch.object(
                driver_helper,
                "installed_nvidia_packages",
                side_effect=[before, after],
            ),
            patch.object(
                driver_helper,
                "package_has_candidate",
                side_effect=lambda pkg: pkg in {
                    "linux-modules-nvidia-595-open-7.0.0-48-generic",
                    "linux-modules-nvidia-595-open-generic-hwe-26.04",
                },
            ),
            patch.object(
                driver_helper.os,
                "uname",
                return_value=types.SimpleNamespace(release="7.0.0-48-generic"),
            ),
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.repair_nvidia_stack("nvidia-driver-595-open")
        self.assertEqual(
            run.call_args_list,
            [
                call([
                    "apt-get", "install", "-y",
                    "linux-modules-nvidia-595-open-7.0.0-48-generic",
                    "linux-modules-nvidia-595-open-generic-hwe-26.04",
                    "nvidia-driver-595-open",
                ]),
                call([
                    "apt-get", "install", "-y", "--reinstall",
                    "linux-modules-nvidia-595-open-7.0.0-48-generic",
                    "nvidia-driver-595-open",
                    "nvidia-utils-595",
                ]),
                call(["depmod", "-a", "7.0.0-48-generic"]),
                call(["modinfo", "-k", "7.0.0-48-generic", "nvidia"]),
            ],
        )

    def test_nvidia_repair_supports_transitional_branch_upgrade(self):
        before = [
            "nvidia-driver-615-open",
            "linux-modules-nvidia-615-open-7.0.0-44-generic",
            "linux-modules-nvidia-615-open-generic-hwe-26.04",
        ]
        after = [
            "nvidia-driver-620-open",
            "linux-modules-nvidia-620-open-7.0.0-48-generic",
            "linux-modules-nvidia-620-open-generic-hwe-26.04",
        ]
        with (
            patch.object(
                driver_helper,
                "installed_nvidia_packages",
                side_effect=[before, after],
            ),
            patch.object(
                driver_helper,
                "package_has_candidate",
                side_effect=lambda pkg: pkg == "linux-modules-nvidia-615-open-generic-hwe-26.04",
            ),
            patch.object(
                driver_helper.os,
                "uname",
                return_value=types.SimpleNamespace(release="7.0.0-48-generic"),
            ),
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.repair_nvidia_stack("nvidia-driver-615-open")
        self.assertEqual(
            run.call_args_list,
            [
                call([
                    "apt-get", "install", "-y",
                    "linux-modules-nvidia-615-open-generic-hwe-26.04",
                    "nvidia-driver-615-open",
                ]),
                call(["depmod", "-a", "7.0.0-48-generic"]),
                call(["modinfo", "-k", "7.0.0-48-generic", "nvidia"]),
            ],
        )

    def test_nvidia_repair_builds_missing_dkms_module_for_running_kernel(self):
        installed = ["nvidia-driver-595-open", "nvidia-dkms-595-open", "nvidia-utils-595"]
        with (
            patch.object(driver_helper, "installed_nvidia_packages", return_value=installed),
            patch.object(driver_helper, "kernel_has_nvidia_module", return_value=False),
            patch.object(driver_helper, "package_is_installed", return_value=False),
            patch.object(driver_helper, "package_has_candidate", return_value=True),
            patch.object(
                driver_helper.os,
                "uname",
                return_value=types.SimpleNamespace(release="7.0.0-48-generic"),
            ),
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.repair_nvidia_stack("nvidia-driver-595-open")
        self.assertEqual(
            run.call_args_list,
            [
                call(["apt-get", "install", "-y", "linux-headers-7.0.0-48-generic"]),
                call(["dkms", "autoinstall", "-k", "7.0.0-48-generic"]),
                call([
                    "apt-get", "install", "-y", "--reinstall",
                    "nvidia-dkms-595-open",
                    "nvidia-driver-595-open",
                    "nvidia-utils-595",
                ]),
                call(["depmod", "-a", "7.0.0-48-generic"]),
                call(["modinfo", "-k", "7.0.0-48-generic", "nvidia"]),
            ],
        )

    def test_nvidia_missing_kernel_packages_is_empty_when_running_module_is_installed(self):
        installed = [
            "nvidia-driver-595-open",
            "linux-modules-nvidia-595-open-7.0.0-48-generic",
            "linux-modules-nvidia-595-open-generic-hwe-26.04",
        ]
        with patch.object(driver_helper, "package_has_candidate") as candidate:
            result = driver_helper.nvidia_missing_kernel_packages(
                "nvidia-driver-595-open", "7.0.0-48-generic", installed
            )
        self.assertEqual(result, [])
        candidate.assert_not_called()


    def test_repair_nvidia_driver_allows_switching_from_installed_obsolete_branch(self):
        with (
            patch.object(
                driver_helper,
                "available_driver_packages",
                return_value={"nvidia-driver-620-open"},
            ),
            patch.object(driver_helper, "package_is_installed", return_value=False),
            patch.object(
                driver_helper,
                "installed_nvidia_packages",
                return_value=["nvidia-driver-615-open"],
            ),
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "repair_nvidia_stack") as repair,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.repair_nvidia_driver("nvidia-driver-620-open")
        update.assert_called_once_with()
        run.assert_called_once_with(["ubuntu-drivers", "install", "nvidia-driver-620-open"])
        repair.assert_called_once_with("nvidia-driver-620-open")

        with (
            patch.object(
                driver_helper,
                "available_driver_packages",
                return_value={"nvidia-driver-620-open"},
            ),
            patch.object(driver_helper, "package_is_installed", return_value=False),
            patch.object(driver_helper, "installed_nvidia_packages", return_value=[]),
            patch.object(driver_helper, "run") as run,
        ):
            with self.assertRaises(ValueError):
                driver_helper.repair_nvidia_driver("nvidia-driver-620-open")
            run.assert_not_called()

    def test_install_recommended_repairs_missing_nvidia_module_for_running_kernel(self):
        with (
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
            patch.object(
                driver_helper,
                "installed_nvidia_packages",
                return_value=["nvidia-driver-620-open", "nvidia-utils-620"],
            ),
            patch.object(
                driver_helper.os,
                "uname",
                return_value=types.SimpleNamespace(release="7.0.0-48-generic"),
            ),
            patch.object(driver_helper, "kernel_has_nvidia_module", return_value=False),
            patch.object(driver_helper, "repair_nvidia_stack") as repair,
        ):
            driver_helper.install_recommended()
        update.assert_called_once_with()
        run.assert_called_once_with(["ubuntu-drivers", "install"])
        repair.assert_called_once_with("nvidia-driver-620-open")

    def test_controller_rules_package_name_is_fixed(self):
        with (
            patch.object(driver_helper.os, "geteuid", return_value=0),
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
        ):
            self.assertEqual(driver_helper.main(["install-controller-rules"]), 0)
            self.assertEqual(driver_helper.main(["repair-controller-rules"]), 0)
        self.assertEqual(update.call_count, 2)
        self.assertEqual(
            run.call_args_list,
            [
                call(["apt-get", "install", "-y", "steam-devices"]),
                call([
                    "apt-get", "install", "-y", "--reinstall",
                    "steam-devices",
                ]),
            ],
        )

    def test_nvidia_driver_purge_packages_excludes_container_and_firmware_packages(self):
        installed = [
            "libnvidia-cfg1-595:amd64",
            "libnvidia-common-595",
            "libnvidia-compute-595:amd64",
            "libnvidia-container1:amd64",
            "libnvidia-container-tools",
            "libnvidia-decode-595:amd64",
            "libnvidia-egl-wayland1:amd64",
            "libnvidia-encode-595:amd64",
            "libnvidia-extra-595:amd64",
            "libnvidia-fbc1-595:amd64",
            "libnvidia-gl-595:amd64",
            "linux-firmware-nvidia-graphics",
            "linux-modules-nvidia-595-open-7.0.0-48-generic",
            "linux-modules-nvidia-595-open-generic-hwe-26.04",
            "nvidia-compute-utils-595",
            "nvidia-container-toolkit",
            "nvidia-container-toolkit-base",
            "nvidia-driver-595-open",
            "nvidia-firmware-595-595.112.07",
            "nvidia-kernel-common-595",
            "nvidia-kernel-source-595-open",
            "nvidia-prime",
            "nvidia-settings",
            "nvidia-utils-595",
            "xserver-xorg-video-nvidia-595",
            "xserver-xorg-video-nvidia-595-server",
        ]
        selected = driver_helper.nvidia_driver_purge_packages(installed)
        self.assertNotIn("nvidia-container-toolkit", selected)
        self.assertNotIn("nvidia-container-toolkit-base", selected)
        self.assertNotIn("libnvidia-container1:amd64", selected)
        self.assertNotIn("libnvidia-container-tools", selected)
        self.assertNotIn("linux-firmware-nvidia-graphics", selected)
        self.assertIn("nvidia-driver-595-open", selected)
        self.assertIn("nvidia-kernel-common-595", selected)
        self.assertIn("linux-modules-nvidia-595-open-7.0.0-48-generic", selected)
        self.assertIn("libnvidia-gl-595:amd64", selected)
        self.assertIn("libnvidia-egl-wayland1:amd64", selected)
        self.assertIn("nvidia-prime", selected)
        self.assertIn("nvidia-settings", selected)
        self.assertIn("xserver-xorg-video-nvidia-595-server", selected)
        self.assertEqual(len(selected), 21)

    def test_switching_to_open_source_nouveau_purges_nvidia_stack_offline(self):
        with (
            patch.object(
                driver_helper,
                "available_driver_packages",
                return_value={"nvidia-driver-595-open", "xserver-xorg-video-nouveau"},
            ),
            patch.object(
                driver_helper,
                "nvidia_driver_purge_packages",
                return_value=[
                    "libnvidia-gl-595:amd64",
                    "nvidia-driver-595-open",
                    "nvidia-kernel-common-595",
                ],
            ),
            patch.object(driver_helper, "verify_nvidia_purge_plan") as verify,
            patch.object(
                driver_helper.os,
                "uname",
                return_value=types.SimpleNamespace(release="7.0.0-48-generic"),
            ),
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
        ):
            driver_helper.install_driver("xserver-xorg-video-nouveau")
        update.assert_not_called()
        verify.assert_called_once_with([
            "libnvidia-gl-595:amd64",
            "nvidia-driver-595-open",
            "nvidia-kernel-common-595",
        ])
        self.assertEqual(
            run.call_args_list,
            [
                call([
                    "apt-get",
                    "purge",
                    "-y",
                    "--no-install-recommends",
                    "libnvidia-gl-595:amd64",
                    "nvidia-driver-595-open",
                    "nvidia-kernel-common-595",
                ]),
                call(["depmod", "-a", "7.0.0-48-generic"]),
            ],
        )

    def test_verify_nvidia_purge_plan_refuses_breaking_dependent_or_held_packages(self):
        import apt_pkg

        class FakePkg:
            def __init__(self, name, *, installed=True, held=False, important=False, essential=False, broken=False):
                self.name = name
                self.fullname = name
                self.installed = object() if installed else None
                self.essential = essential
                self.marked_delete = False
                self.marked_install = False
                self.marked_upgrade = False
                self.marked_downgrade = False
                self.is_inst_broken = broken
                self._pkg = types.SimpleNamespace(
                    selected_state=apt_pkg.SELSTATE_HOLD if held else apt_pkg.SELSTATE_INSTALL,
                    important=important,
                )

            def mark_delete(self, auto_fix=False, purge=False):
                self.marked_delete = True

        class FakeCache(dict):
            def __init__(self, pkgs, *, broken_after=0):
                super().__init__({p.name: p for p in pkgs})
                self._broken_after = broken_after
                self.broken_count = 0

            def clear(self):
                self.broken_count = 0

            def __iter__(self):
                return iter(self.values())

            def get_changes(self):
                return [p for p in self.values() if p.marked_delete or p.marked_install]

        # 1. Held package is refused before purge.
        held_cache = FakeCache([FakePkg("nvidia-driver-595-open", held=True)])
        with self.assertRaisesRegex(RuntimeError, "held package: nvidia-driver-595-open"):
            driver_helper.verify_nvidia_purge_plan(["nvidia-driver-595-open"], cache=held_cache)

        # 2. Dependent third-party app becoming broken refuses purge and names the app.
        nvidia_pkg = FakePkg("libnvidia-compute-595")
        user_app = FakePkg("my-cuda-app", broken=True)

        class BreakingCache(FakeCache):
            def __init__(self):
                super().__init__([nvidia_pkg, user_app])
                orig_mark = nvidia_pkg.mark_delete

                def mark_and_break(auto_fix=False, purge=False):
                    orig_mark(auto_fix=auto_fix, purge=purge)
                    self.broken_count = 1

                nvidia_pkg.mark_delete = mark_and_break

        with self.assertRaisesRegex(RuntimeError, "depend on them: my-cuda-app"):
            driver_helper.verify_nvidia_purge_plan(["libnvidia-compute-595"], cache=BreakingCache())

        # 3. Clean NVIDIA-only removal passes.
        clean_cache = FakeCache([FakePkg("nvidia-driver-595-open"), FakePkg("nvidia-kernel-common-595")])
        driver_helper.verify_nvidia_purge_plan(
            ["nvidia-driver-595-open", "nvidia-kernel-common-595"], cache=clean_cache
        )

    def test_query_nvidia_packages_includes_held_and_residual_config_for_purge(self):
        dpkg_output = (
            "nvidia-driver-595-open\tii \n"
            "nvidia-kernel-common-595\thi \n"
            "linux-modules-nvidia-595-open-7.0.0-44-generic\trc \n"
            "nvidia-utils-580\tun \n"
        )
        with patch.object(
            driver_helper.subprocess,
            "run",
            return_value=types.SimpleNamespace(returncode=0, stdout=dpkg_output, stderr=""),
        ):
            self.assertEqual(
                driver_helper.installed_nvidia_packages(),
                ["nvidia-driver-595-open"],
            )
            self.assertEqual(
                driver_helper.nvidia_driver_purge_packages(),
                [
                    "linux-modules-nvidia-595-open-7.0.0-44-generic",
                    "nvidia-driver-595-open",
                    "nvidia-kernel-common-595",
                ],
            )

    def test_switching_to_open_source_nouveau_is_clean_noop_without_nvidia_packages(self):
        with (
            patch.object(
                driver_helper,
                "available_driver_packages",
                return_value={"xserver-xorg-video-nouveau"},
            ),
            patch.object(driver_helper, "nvidia_driver_purge_packages", return_value=[]),
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "run") as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            driver_helper.install_driver("xserver-xorg-video-nouveau")
        update.assert_not_called()
        run.assert_not_called()

    def test_install_driver_installs_and_reinstalls_generic_dkms_package_via_apt(self):
        for already_installed in (False, True):
            with (
                self.subTest(already_installed=already_installed),
                patch.object(
                    driver_helper,
                    "available_driver_packages",
                    return_value={"intel-ipu6-dkms"},
                ),
                patch.object(
                    driver_helper,
                    "package_is_installed",
                    side_effect=lambda pkg: (
                        already_installed
                        if pkg == "intel-ipu6-dkms"
                        else False
                    ) if pkg != "__verify__" else True,
                ),
                patch.object(driver_helper, "package_has_candidate", return_value=True),
                patch.object(
                    driver_helper.os,
                    "uname",
                    return_value=types.SimpleNamespace(release="7.0.0-56-generic"),
                ),
                patch.object(driver_helper, "apt_update") as update,
                patch.object(driver_helper, "repair_nvidia_stack") as nvidia_repair,
                patch.object(driver_helper, "run") as run,
            ):
                # After install, package_is_installed(pkg) returns True on final verify.
                state = {"installed": already_installed}

                def fake_is_installed(pkg: str) -> bool:
                    if pkg == "intel-ipu6-dkms":
                        return state["installed"]
                    return False

                def fake_run(cmd: list[str], **_kwargs) -> None:
                    if "intel-ipu6-dkms" in cmd:
                        state["installed"] = True

                run.side_effect = fake_run
                with patch.object(driver_helper, "package_is_installed", side_effect=fake_is_installed):
                    driver_helper.install_driver("intel-ipu6-dkms")

            update.assert_called_once_with()
            nvidia_repair.assert_not_called()
            expected_install = (
                ["apt-get", "install", "-y", "--reinstall", "intel-ipu6-dkms"]
                if already_installed
                else ["apt-get", "install", "-y", "intel-ipu6-dkms"]
            )
            self.assertEqual(
                run.call_args_list,
                [
                    call(["apt-get", "install", "-y", "linux-headers-7.0.0-56-generic"]),
                    call(expected_install),
                    call(["dkms", "autoinstall", "-k", "7.0.0-56-generic"]),
                    call(["depmod", "-a", "7.0.0-56-generic"]),
                ],
            )

    def test_install_driver_installs_userspace_non_dkms_package_without_headers_or_dkms(self):
        state = {"installed": False}

        def fake_is_installed(pkg: str) -> bool:
            return pkg == "lenovo-cfgservice" and state["installed"]

        def fake_run(cmd: list[str], **_kwargs) -> None:
            if "lenovo-cfgservice" in cmd:
                state["installed"] = True

        with (
            patch.object(
                driver_helper,
                "available_driver_packages",
                return_value={"lenovo-cfgservice"},
            ),
            patch.object(driver_helper, "package_uses_dkms", return_value=False),
            patch.object(driver_helper, "package_is_installed", side_effect=fake_is_installed),
            patch.object(driver_helper, "apt_update") as update,
            patch.object(driver_helper, "repair_nvidia_stack") as nvidia_repair,
            patch.object(driver_helper, "run", side_effect=fake_run) as run,
        ):
            driver_helper.install_driver("lenovo-cfgservice")
        update.assert_called_once_with()
        nvidia_repair.assert_not_called()
        run.assert_called_once_with(["apt-get", "install", "-y", "lenovo-cfgservice"])

    def test_dedicated_encryption_and_recovery_helpers_enforce_strict_allowlists(self):
        from importlib.machinery import SourceFileLoader

        root = Path(__file__).resolve().parents[1]
        for script_name, allowed, forbidden in (
            (
                "encryption-helper",
                ["encryption-inspect"],
                (["recovery-boot"], ["install-xbox"], ["encryption-change", "extra"]),
            ),
            (
                "recovery-helper",
                ["recovery-install"],
                (["encryption-inspect"], ["install-xbox"], ["recovery-boot", "extra"]),
            ),
        ):
            loader = SourceFileLoader(script_name.replace("-", "_"), str(root / "scripts" / script_name))
            mod = types.ModuleType(loader.name)
            loader.exec_module(mod)
            with patch.object(mod.os, "geteuid", return_value=1000):
                self.assertEqual(mod.main(allowed), 77)
            with patch.object(mod.os, "geteuid", return_value=0):
                for bad in forbidden:
                    self.assertEqual(mod.main(bad), 64, f"{script_name} should reject {bad}")

    def test_helpers_honor_leading_bypass_payment_flag_for_pro_mutations(self):
        from importlib.machinery import SourceFileLoader

        root = Path(__file__).resolve().parents[1]
        enc_loader = SourceFileLoader("encryption_helper_bp", str(root / "scripts/encryption-helper"))
        enc_mod = types.ModuleType(enc_loader.name)
        enc_loader.exec_module(enc_mod)

        rec_loader = SourceFileLoader("recovery_helper_bp", str(root / "scripts/recovery-helper"))
        rec_mod = types.ModuleType(rec_loader.name)
        rec_loader.exec_module(rec_mod)

        # Standalone --bypass-payment or invalid trailing extra args stay rejected (exit 64).
        for mod in (driver_helper, enc_mod, rec_mod):
            with patch.object(mod.os, "geteuid", return_value=0), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(mod.main(["--bypass-payment"]), 64)
                self.assertEqual(mod.main(["--bypass-payment", "unknown-op"]), 64)

        # driver-helper & encryption-helper: encryption-change, encryption-migrate-keymap and encryption-keyboard
        for mod in (driver_helper, enc_mod):
            with (
                patch.object(mod.os, "geteuid", return_value=0),
                patch.object(mod, "require_pro_license_exact", side_effect=AssertionError("must be skipped")),
                patch("anduinos_driver_center.encryption_credentials.main", return_value=0) as cred_main,
            ):
                self.assertEqual(mod.main(["--bypass-payment", "encryption-change"]), 0)
                cred_main.assert_called_once()

            with (
                patch.object(mod.os, "geteuid", return_value=0),
                patch.object(mod, "require_pro_license_exact", side_effect=AssertionError("must be skipped")),
                patch("anduinos_driver_center.encryption_credentials.main", return_value=0) as cred_main,
            ):
                self.assertEqual(mod.main(["--bypass-payment", "encryption-migrate-keymap"]), 0)
                cred_main.assert_called_once()

            with (
                patch.object(mod.os, "geteuid", return_value=0),
                patch.object(mod, "require_pro_license_exact", side_effect=AssertionError("must be skipped")),
                patch("anduinos_secureboot.grub.unlock_keyboard_settings", return_value={"selected": "", "layouts": {}}) as kb,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(mod.main(["--bypass-payment", "encryption-keyboard", ""]), 0)
                kb.assert_called_once_with("")

        # driver-helper & recovery-helper: recovery-prepare, recovery-install, recovery-boot
        for mod in (driver_helper, rec_mod):
            with (
                patch.object(mod.os, "geteuid", return_value=0),
                patch.object(mod, "require_pro_license_exact", side_effect=AssertionError("must be skipped")),
                patch("anduinos_driver_center.recovery.require_recovery_bootloader") as boot_gate,
                patch("anduinos_driver_center.recovery_partition.prepare") as prepare,
                patch.object(mod.sys, "stdin", io.StringIO('{"disk": "/dev/vda"}')),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(mod.main(["--bypass-payment", "recovery-prepare"]), 0)
                boot_gate.assert_called_once_with()
                prepare.assert_called_once_with({"disk": "/dev/vda"})

            with (
                patch.object(mod.os, "geteuid", return_value=0),
                patch.object(mod, "require_pro_license_exact", side_effect=AssertionError("must be skipped")),
                patch("anduinos_driver_center.recovery.install_recovery") as install_rec,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(mod.main(["--bypass-payment", "recovery-install"]), 0)
                install_rec.assert_called_once_with()

            with (
                patch.object(mod.os, "geteuid", return_value=0),
                patch.object(mod, "require_pro_license_exact", side_effect=AssertionError("must be skipped")),
                patch("anduinos_driver_center.recovery.repair_boot") as repair_boot,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(mod.main(["--bypass-payment", "recovery-boot"]), 0)
                repair_boot.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
