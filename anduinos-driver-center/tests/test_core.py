from __future__ import annotations

import gettext
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[2]
        / "anduinos-secureboot-toolkit"
        / "src"
    ),
)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from anduinos_driver_center.core import (  # noqa: E402
    HardwareDevice,
    audio_state,
    normalize_key,
    dkms_state,
    graphics_scan,
    parse_ubuntu_driver_devices,
    printing_state,
    secure_boot_state,
    XboxStatus,
    xbox_state,
)
from anduinos_secureboot import SecureBootStatus  # noqa: E402


class FakeRunner:
    def __init__(self, responses=None, installed=(), versions=None):
        self.responses = responses or {}
        self.installed = set(installed)
        self.versions = versions or {}

    def run(self, command, timeout=10):
        command = tuple(command)
        if command[:3] == ("dpkg-query", "-W", "-f=${db:Status-Abbrev}"):
            package = command[3]
            return subprocess.CompletedProcess(
                command,
                0 if package in self.installed else 1,
                "ii " if package in self.installed else "",
                "",
            )
        if command[:3] == ("dpkg-query", "-W", "-f=${Version}"):
            package = command[3]
            version = self.versions.get(package)
            return subprocess.CompletedProcess(
                command, 0 if version else 1, version or "", ""
            )
        return self.responses.get(
            command, subprocess.CompletedProcess(command, 1, "", "")
        )


class CoreTests(unittest.TestCase):
    def test_normalizes_certificate_and_module_key_formats(self):
        self.assertEqual(normalize_key("AB:12 cd 34"), "ab12cd34")
        self.assertIsNone(normalize_key("---"))

    def test_parses_ubuntu_drivers_device_and_recommendation(self):
        output = """== /sys/devices/pci0000:00/0000:01:00.0 ==
modalias : pci:v000010DEd00002820
vendor   : NVIDIA Corporation
model    : AD107M [GeForce RTX 4060 Max-Q]
driver   : nvidia-driver-590 - distro non-free recommended
driver   : xserver-xorg-video-nouveau - distro free builtin
"""
        devices = parse_ubuntu_driver_devices(
            output, FakeRunner(installed={"nvidia-driver-590"})
        )
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].vendor, "NVIDIA Corporation")
        self.assertEqual(devices[0].model, "AD107M [GeForce RTX 4060 Max-Q]")
        self.assertEqual(devices[0].title, "NVIDIA GeForce RTX 4060 Max-Q")
        self.assertTrue(devices[0].options[0].recommended)
        self.assertTrue(devices[0].options[0].installed)
        self.assertTrue(devices[0].options[1].free)
        self.assertTrue(devices[0].options[1].builtin)

    def test_graphics_title_localizes_only_the_missing_hardware_name(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "driver.mo"
            subprocess.run(["msgfmt", "-o", str(catalog), str(
                Path(__file__).resolve().parents[1] / "po/zh_CN.po")], check=True)
            with catalog.open("rb") as stream:
                translate = gettext.GNUTranslations(stream).gettext
            with patch("anduinos_driver_center.core._", side_effect=translate):
                for vendor, model, expected in (
                    ("", "", "图形设备"),
                    (" ", "\t", "图形设备"),
                    ("NVIDIA Corporation", "AD107M [GeForce RTX 4060 Max-Q]",
                     "NVIDIA GeForce RTX 4060 Max-Q"),
                    ("Intel Corporation", "", "Intel"),
                    ("", "Virtio GPU", "Virtio GPU"),
                ):
                    with self.subTest(vendor=vendor, model=model):
                        self.assertEqual(HardwareDevice("gpu", vendor, model).title, expected)

    def test_graphics_scan_distinguishes_no_devices_from_probe_failure(self):
        no_devices = graphics_scan(
            FakeRunner(
                {
                    ("ubuntu-drivers", "devices"): subprocess.CompletedProcess(
                        [], 0, "", ""
                    )
                }
            )
        )
        failed = graphics_scan(
            FakeRunner(
                {
                    ("ubuntu-drivers", "devices"): subprocess.CompletedProcess(
                        [], 1, "", "hardware database unavailable"
                    )
                }
            )
        )
        self.assertTrue(no_devices.successful)
        self.assertEqual(no_devices.devices, ())
        self.assertIsNone(no_devices.error)
        self.assertFalse(failed.successful)
        self.assertEqual(failed.devices, ())
        self.assertEqual(failed.error, "hardware database unavailable")

    def test_recommended_driver_reports_an_available_package_update(self):
        output = """== /sys/devices/pci0000:00/0000:01:00.0 ==
vendor   : NVIDIA Corporation
model    : NVIDIA GPU
driver   : nvidia-driver-595-open - distro non-free recommended
"""
        responses = {
            ("apt-cache", "policy", "nvidia-driver-595-open"):
                subprocess.CompletedProcess(
                    [],
                    0,
                    "Installed: 595.58.03-0ubuntu1\n"
                    "Candidate: 595.84-0ubuntu0.26.04.1\n",
                    "",
                ),
            (
                "dpkg", "--compare-versions",
                "595.58.03-0ubuntu1", "lt", "595.84-0ubuntu0.26.04.1",
            ): subprocess.CompletedProcess([], 0, "", ""),
        }
        option = parse_ubuntu_driver_devices(
            output,
            FakeRunner(
                responses,
                installed={"nvidia-driver-595-open"},
                versions={"nvidia-driver-595-open": "595.58.03-0ubuntu1"},
            ),
        )[0].options[0]
        self.assertEqual(option.installed_version, "595.58.03-0ubuntu1")
        self.assertEqual(option.candidate_version, "595.84-0ubuntu0.26.04.1")
        self.assertTrue(option.update_available)

    def test_graphics_marks_only_bound_nvidia_driver_as_active(self):
        path = "/sys/devices/pci0000:00/0000:00:01.0/0000:01:00.0"
        output = f"""== {path} ==
modalias : pci:v000010DEd00002584
vendor   : NVIDIA Corporation
model    : GA107 [GeForce RTX 3050 6GB]
driver   : nvidia-driver-595-open - distro non-free recommended
driver   : xserver-xorg-video-nouveau - distro free builtin
"""
        responses = {
            ("lspci", "-k", "-s", "0000:01:00.0"):
                subprocess.CompletedProcess(
                    [],
                    0,
                    "01:00.0 VGA compatible controller: NVIDIA GA107\n"
                    "\tKernel driver in use: nvidia\n"
                    "\tKernel modules: nouveau, nvidia\n",
                    "",
                ),
            ("modinfo", "-F", "version", "nvidia"):
                subprocess.CompletedProcess([], 0, "595.41.02\n", ""),
            (
                "nvidia-smi",
                "--query-gpu=driver_version",
                "--format=csv,noheader",
            ): subprocess.CompletedProcess([], 0, "595.41.02\n", ""),
        }
        devices = parse_ubuntu_driver_devices(
            output,
            FakeRunner(
                responses,
                installed={
                    "nvidia-driver-595-open",
                    "xserver-xorg-video-nouveau",
                },
            ),
        )

        self.assertEqual(devices[0].active_driver, "nvidia")
        self.assertTrue(devices[0].options[0].installed)
        self.assertTrue(devices[0].options[0].active)
        self.assertTrue(devices[0].options[1].installed)
        self.assertFalse(devices[0].options[1].active)
        self.assertTrue(devices[0].active_driver_healthy)
        self.assertEqual(devices[0].active_driver_version, "595.41.02")

    def test_graphics_reports_bound_nvidia_with_broken_userspace_as_unhealthy(self):
        path = "/sys/devices/pci0000:00/0000:01:00.0"
        output = f"""== {path} ==
vendor   : NVIDIA Corporation
model    : NVIDIA GPU
driver   : nvidia-driver-595-open - distro non-free recommended
"""
        responses = {
            ("lspci", "-k", "-s", "0000:01:00.0"):
                subprocess.CompletedProcess(
                    [], 0, "\tKernel driver in use: nvidia\n", ""
                ),
            ("modinfo", "-F", "version", "nvidia"):
                subprocess.CompletedProcess([], 0, "595.41.02\n", ""),
            (
                "nvidia-smi",
                "--query-gpu=driver_version",
                "--format=csv,noheader",
            ): subprocess.CompletedProcess(
                [], 9, "", "Failed to initialize NVML: Driver/library version mismatch\n"
            ),
        }
        device = parse_ubuntu_driver_devices(
            output,
            FakeRunner(responses, installed={"nvidia-driver-595-open"}),
        )[0]
        self.assertEqual(device.active_driver, "nvidia")
        self.assertTrue(device.options[0].active)
        self.assertFalse(device.active_driver_healthy)
        self.assertEqual(device.active_driver_version, "595.41.02")
        self.assertIn("version mismatch", device.active_driver_error)

    def test_graphics_marks_nouveau_active_when_it_owns_the_device(self):
        path = "/sys/devices/pci0000:00/0000:01:00.0"
        output = f"""== {path} ==
modalias : pci:v000010DEd00002584
vendor   : NVIDIA Corporation
model    : GA107 [GeForce RTX 3050 6GB]
driver   : nvidia-driver-595-open - distro non-free recommended
driver   : xserver-xorg-video-nouveau - distro free builtin
"""
        responses = {
            ("lspci", "-k", "-s", "0000:01:00.0"):
                subprocess.CompletedProcess(
                    [], 0, "\tKernel driver in use: nouveau\n", ""
                ),
        }
        devices = parse_ubuntu_driver_devices(
            output,
            FakeRunner(
                responses,
                installed={
                    "nvidia-driver-595-open",
                    "xserver-xorg-video-nouveau",
                },
            ),
        )

        self.assertEqual(devices[0].active_driver, "nouveau")
        self.assertFalse(devices[0].options[0].active)
        self.assertTrue(devices[0].options[1].active)

    def test_graphics_does_not_guess_between_installed_nvidia_variants(self):
        path = "/sys/devices/pci0000:00/0000:01:00.0"
        output = f"""== {path} ==
modalias : pci:v000010DEd00002584
vendor   : NVIDIA Corporation
model    : GA107 [GeForce RTX 3050 6GB]
driver   : nvidia-driver-595-open - distro non-free recommended
driver   : nvidia-driver-595-server-open - distro non-free
"""
        responses = {
            ("lspci", "-k", "-s", "0000:01:00.0"):
                subprocess.CompletedProcess(
                    [], 0, "\tKernel driver in use: nvidia\n", ""
                ),
        }
        devices = parse_ubuntu_driver_devices(
            output,
            FakeRunner(
                responses,
                installed={
                    "nvidia-driver-595-open",
                    "nvidia-driver-595-server-open",
                },
            ),
        )

        self.assertEqual(devices[0].active_driver, "nvidia")
        self.assertTrue(devices[0].driver_state_known)
        self.assertFalse(any(option.active for option in devices[0].options))

    def test_secure_boot_requires_key_certificate_and_enrollment(self):
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory) / "MOK.priv"
            certificate = Path(directory) / "MOK.der"
            configuration = Path(directory) / "anduinos-sb-sign.conf"
            efi_firmware = Path(directory) / "efi"
            private.write_text("private")
            certificate.write_text("certificate")
            configuration.write_text("configuration")
            efi_firmware.mkdir()
            responses = {
                ("mokutil", "--sb-state"): subprocess.CompletedProcess([], 0, "SecureBoot enabled\n", ""),
                ("mokutil", "--test-key", str(certificate)): subprocess.CompletedProcess([], 1, "MOK.der is already enrolled\n", ""),
                ("openssl", "x509", "-in", str(certificate), "-inform", "DER", "-noout", "-serial"): subprocess.CompletedProcess([], 0, "serial=AA12BB34\n", ""),
            }
            state = secure_boot_state(
                FakeRunner(responses),
                private,
                certificate,
                configuration,
                efi_firmware,
            )
            self.assertTrue(state.ready)
            self.assertEqual(state.certificate_serial, "aa12bb34")

    def test_unsupported_secure_boot_remains_a_known_non_enforcing_state(self):
        with tempfile.TemporaryDirectory() as directory:
            efi = Path(directory)
            (efi / "efivars").mkdir()
            with patch("anduinos_secureboot.firmware._mount_type", return_value="efivarfs"):
                state = secure_boot_state(
                    FakeRunner({("mokutil", "--sb-state"): subprocess.CompletedProcess(
                        [], 255, "", "This system doesn't support Secure Boot\n")}),
                    private_key=efi / "missing.priv",
                    certificate=efi / "missing.der",
                    configuration=efi / "missing.conf",
                    efi_firmware=efi,
                )
        self.assertEqual(state.status, SecureBootStatus.UNSUPPORTED)
        self.assertTrue(state.ready)
        self.assertTrue(state.enforcement_inactive)

    def test_failed_secure_boot_probe_blocks_driver_readiness(self):
        with tempfile.TemporaryDirectory() as directory:
            efi_firmware = Path(directory) / "efi"
            efi_firmware.mkdir()
            state = secure_boot_state(
                FakeRunner(), efi_firmware=efi_firmware
            )
            self.assertEqual(state.status, SecureBootStatus.UNKNOWN)
            self.assertFalse(state.ready)
            self.assertFalse(state.enforcement_inactive)

    def test_xbox_distinguishes_signature_mismatch_from_missing_module(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(True, True, True, True, "aa12")
        responses = {
            ("modinfo", "-F", "filename", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "/lib/modules/hid-xpadneo.ko\n", ""),
            ("modinfo", "hid-xpadneo"): subprocess.CompletedProcess([], 0, "sig_key: BB:34\n", ""),
            ("lsmod",): subprocess.CompletedProcess([], 0, "hid_xpadneo 40960 0\n", ""),
        }
        state = xbox_state(
            secure,
            FakeRunner(responses, installed={"anduinos-xbox-controller-driver"}),
        )
        self.assertTrue(state.installed)
        self.assertTrue(state.module_loaded)
        self.assertTrue(state.module_available)
        self.assertFalse(state.signature_matches)
        self.assertEqual(state.status, XboxStatus.SIGNATURE_MISMATCH)

    def test_xbox_reports_module_missing_for_current_kernel(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(True, True, True, True, "aa12")
        state = xbox_state(
            secure,
            FakeRunner(installed={"anduinos-xbox-controller-driver"}),
        )

        self.assertTrue(state.installed)
        self.assertFalse(state.module_available)
        self.assertEqual(state.status, XboxStatus.MODULE_MISSING)

    def test_xbox_accepts_previous_enrolled_certificate_after_identity_rotation(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(True, True, True, True, "aa12", enrolled_certificate_serials=("bb34",))
        responses = {
            ("modinfo", "-F", "filename", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "/lib/modules/hid-xpadneo.ko\n", ""),
            ("modinfo", "hid-xpadneo"): subprocess.CompletedProcess([], 0, "sig_key: BB:34\n", ""),
            ("lsmod",): subprocess.CompletedProcess([], 0, "hid_xpadneo 40960 0\n", ""),
        }
        state = xbox_state(secure, FakeRunner(responses, installed={"anduinos-xbox-controller-driver"}))
        self.assertFalse(state.signature_matches)
        self.assertEqual(state.status, XboxStatus.LOADED)
        responses[("lsmod",)] = subprocess.CompletedProcess([], 0, "", "")
        unloaded = xbox_state(secure, FakeRunner(responses, installed={"anduinos-xbox-controller-driver"}))
        self.assertEqual(unloaded.status, XboxStatus.READY)

    def test_xbox_reports_pending_enrollment_separately(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(
            True,
            True,
            True,
            False,
            "aa12",
            enrollment_pending=True,
        )
        responses = {
            ("modinfo", "-F", "filename", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "/lib/modules/hid-xpadneo.ko\n", ""),
            ("modinfo", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "sig_key: AA:12\n", ""),
            ("lsmod",): subprocess.CompletedProcess([], 0, "", ""),
        }
        state = xbox_state(
            secure,
            FakeRunner(responses, installed={"anduinos-xbox-controller-driver"}),
        )

        self.assertTrue(state.signature_matches)
        self.assertEqual(state.status, XboxStatus.ENROLLMENT_PENDING)

    def test_xbox_reports_unknown_secure_boot_probe_without_claiming_block(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(
            False,
            True,
            True,
            False,
            None,
            status=SecureBootStatus.UNKNOWN,
        )
        responses = {
            ("modinfo", "-F", "filename", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "/lib/modules/hid-xpadneo.ko\n", ""),
            ("modinfo", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "sig_key: AA:12\n", ""),
            ("lsmod",): subprocess.CompletedProcess([], 0, "", ""),
        }
        state = xbox_state(
            secure,
            FakeRunner(responses, installed={"anduinos-xbox-controller-driver"}),
        )

        self.assertEqual(state.status, XboxStatus.SECURE_BOOT_UNKNOWN)

    def test_xbox_reports_failed_load_state_probe_separately(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(False, False, False, False, None)
        responses = {
            ("modinfo", "-F", "filename", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "/lib/modules/hid-xpadneo.ko\n", ""),
        }
        state = xbox_state(
            secure,
            FakeRunner(responses, installed={"anduinos-xbox-controller-driver"}),
        )

        self.assertEqual(state.status, XboxStatus.LOAD_STATE_UNKNOWN)

    def test_xbox_treats_available_unloaded_module_as_ready_on_demand(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(True, True, True, True, "aa12")
        responses = {
            ("modinfo", "-F", "filename", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "/lib/modules/hid-xpadneo.ko\n", ""),
            ("modinfo", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "sig_key: AA:12\n", ""),
            ("lsmod",): subprocess.CompletedProcess([], 0, "", ""),
        }
        state = xbox_state(
            secure,
            FakeRunner(responses, installed={"anduinos-xbox-controller-driver"}),
        )

        self.assertFalse(state.module_loaded)
        self.assertEqual(state.status, XboxStatus.READY)

    def test_disabled_secure_boot_never_blocks_unsigned_driver_workflows(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(
            False,
            False,
            False,
            False,
            None,
            configuration_present=False,
        )
        responses = {
            ("modinfo", "-F", "filename", "hid-xpadneo"):
                subprocess.CompletedProcess([], 0, "/lib/modules/hid-xpadneo.ko\n", ""),
            ("modinfo", "hid-xpadneo"): subprocess.CompletedProcess(
                [], 0, "sig_key: BB:34\n", ""
            ),
            ("lsmod",): subprocess.CompletedProcess([], 0, "", ""),
        }
        state = xbox_state(
            secure,
            FakeRunner(
                responses, installed={"anduinos-xbox-controller-driver"}
            ),
        )
        self.assertTrue(secure.ready)
        self.assertTrue(secure.enrollment_required)
        self.assertEqual(state.status, XboxStatus.READY)

    def test_dkms_health_reports_modules_signed_by_a_different_key(self):
        from anduinos_driver_center.core import SecureBootState

        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory) / "example.ko.zst"
            module.write_text("module")
            secure = SecureBootState(True, True, True, True, "aa12")
            responses = {
                ("modinfo", str(module)): subprocess.CompletedProcess(
                    [], 0, "sig_key: BB:34\n", ""
                ),
            }
            state = dkms_state(secure, FakeRunner(responses), Path(directory))
            self.assertEqual(state.modules, ("example.ko.zst",))
            self.assertEqual(state.untrusted_modules, ("example.ko.zst",))
            self.assertFalse(state.ready)

    def test_audio_reports_packages_files_modules_and_active_drivers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            firmware = root / "sof"
            ucm = root / "ucm2"
            firmware.mkdir()
            ucm.mkdir()
            (firmware / "sof-tgl.ri").write_text("firmware")
            (ucm / "HiFi.conf").write_text("profile")
            responses = {
                ("lsmod",): subprocess.CompletedProcess(
                    [], 0, "snd_sof 438272 1\nsnd_hda_intel 65536 2\n", ""
                ),
                ("lspci", "-nnk"): subprocess.CompletedProcess(
                    [],
                    0,
                    "00:1f.3 Audio device [0403]: Intel Audio\n"
                    "\tKernel driver in use: snd_hda_intel\n",
                    "",
                ),
            }
            installed = {"firmware-sof-anduinos", "alsa-ucm-conf-anduinos"}
            versions = {
                "firmware-sof-anduinos": "2.0.1-1+resolute",
                "alsa-ucm-conf-anduinos": "2.0.0-1+resolute",
            }
            state = audio_state(
                FakeRunner(responses, installed, versions),
                (firmware,),
                ucm,
            )
            self.assertTrue(state.ready)
            self.assertEqual(state.sof_modules, ("snd_sof",))
            self.assertEqual(state.active_drivers, ("snd_hda_intel",))
            self.assertEqual(
                state.sof_package.version, "2.0.1-1+resolute"
            )

    def test_audio_missing_packages_are_not_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing"
            state = audio_state(
                FakeRunner(),
                (missing,),
                missing,
            )
            self.assertFalse(state.packages_installed)
            self.assertFalse(state.ready)
            self.assertIsNone(state.sof_package.version)

    def test_printing_reports_services_queues_default_and_packages(self):
        responses = {
            ("systemctl", "is-active", "cups.service"):
                subprocess.CompletedProcess([], 0, "active\n", ""),
            ("systemctl", "is-active", "cups.socket"):
                subprocess.CompletedProcess([], 3, "inactive\n", ""),
            ("systemctl", "is-enabled", "cups.service"):
                subprocess.CompletedProcess([], 0, "enabled\n", ""),
            ("systemctl", "is-enabled", "cups.socket"):
                subprocess.CompletedProcess([], 0, "enabled\n", ""),
            ("lpstat", "-p"): subprocess.CompletedProcess(
                [],
                0,
                "printer Office is idle. enabled since Monday\n"
                "printer Lab disabled since Tuesday\n",
                "",
            ),
            ("lpstat", "-d"): subprocess.CompletedProcess(
                [], 0, "system default destination: Office\n", ""
            ),
        }
        installed = {
            "cups",
            "cups-client",
            "cups-core-drivers",
            "cups-filters",
            "cups-filters-core-drivers",
            "cups-ipp-utils",
        }
        state = printing_state(
            FakeRunner(
                responses,
                installed,
                {"cups": "2.4.16-1ubuntu1.3"},
            )
        )
        self.assertTrue(state.service_running)
        self.assertTrue(state.startup_enabled)
        self.assertEqual(state.printers, ("Office", "Lab"))
        self.assertEqual(state.disabled_printers, ("Lab",))
        self.assertEqual(state.default_printer, "Office")
        self.assertEqual(state.core_packages[0].version, "2.4.16-1ubuntu1.3")
        self.assertTrue(state.core_ready)
        self.assertFalse(state.queues_ready)
        self.assertEqual(state.missing_required_packages, ())

    def test_printing_handles_missing_service_and_no_queues(self):
        state = printing_state(FakeRunner())
        self.assertFalse(state.service_running)
        self.assertFalse(state.startup_enabled)
        self.assertEqual(state.printers, ())
        self.assertIsNone(state.default_printer)
        self.assertFalse(state.core_ready)
        self.assertEqual(len(state.missing_packages), 12)
        self.assertEqual(len(state.missing_required_packages), 6)


    def test_graphics_reports_missing_nvidia_module_when_unbound(self):
        path = "/sys/devices/pci0000:00/0000:01:00.0"
        output = f"""== {path} ==
vendor   : NVIDIA Corporation
model    : TU106 [GeForce RTX 2060 SUPER]
driver   : nvidia-driver-595-open - distro non-free recommended
driver   : xserver-xorg-video-nouveau - distro free builtin
"""
        responses = {
            ("lspci", "-k", "-s", "0000:01:00.0"): subprocess.CompletedProcess(
                [],
                0,
                "01:00.0 VGA compatible controller: NVIDIA TU106\n"
                "\tKernel modules: nvidiafb, nouveau\n",
                "",
            ),
            ("modinfo", "-F", "version", "nvidia"): subprocess.CompletedProcess(
                [], 1, "", "modinfo: ERROR: Module nvidia not found.\n"
            ),
        }
        device = parse_ubuntu_driver_devices(
            output,
            FakeRunner(responses, installed={"nvidia-driver-595-open"}),
        )[0]
        self.assertTrue(device.driver_state_known)
        self.assertIsNone(device.active_driver)
        self.assertFalse(device.active_driver_healthy)
        self.assertIs(device.nvidia_module_available, False)
        self.assertIn("missing for the running kernel", device.active_driver_error)

    def test_graphics_distinguishes_unbound_nvidia_with_available_module(self):
        path = "/sys/devices/pci0000:00/0000:01:00.0"
        output = f"""== {path} ==
vendor   : NVIDIA Corporation
model    : TU106 [GeForce RTX 2060 SUPER]
driver   : nvidia-driver-595-open - distro non-free recommended
"""
        responses = {
            ("lspci", "-k", "-s", "0000:01:00.0"): subprocess.CompletedProcess(
                [],
                0,
                "01:00.0 VGA compatible controller: NVIDIA TU106\n"
                "\tKernel modules: nvidiafb, nouveau, nvidia\n",
                "",
            ),
            ("modinfo", "-F", "version", "nvidia"): subprocess.CompletedProcess(
                [], 0, "595.112.07\n", ""
            ),
        }
        device = parse_ubuntu_driver_devices(
            output,
            FakeRunner(responses, installed={"nvidia-driver-595-open"}),
        )[0]
        self.assertTrue(device.driver_state_known)
        self.assertIsNone(device.active_driver)
        self.assertFalse(device.active_driver_healthy)
        self.assertIs(device.nvidia_module_available, True)
        self.assertEqual(device.active_driver_error, "No kernel driver is bound to this device")


    def test_graphics_detects_missing_nvidia_module_for_obsolete_unlisted_branch(self):
        path = "/sys/devices/pci0000:00/0000:01:00.0"
        output = f"""== {path} ==
vendor   : NVIDIA Corporation
model    : TU106 [GeForce RTX 2060 SUPER]
driver   : nvidia-driver-620-open - distro non-free recommended
driver   : xserver-xorg-video-nouveau - distro free builtin
"""
        responses = {
            ("lspci", "-k", "-s", "0000:01:00.0"): subprocess.CompletedProcess(
                [],
                0,
                "01:00.0 VGA compatible controller: NVIDIA TU106\n"
                "\tKernel modules: nvidiafb, nouveau\n",
                "",
            ),
            (
                "dpkg-query",
                "-W",
                "-f=${binary:Package}\t${db:Status-Abbrev}\n",
                "nvidia-driver-*",
            ): subprocess.CompletedProcess(
                [], 0, "nvidia-driver-615-open\tii \n", ""
            ),
            ("modinfo", "-F", "version", "nvidia"): subprocess.CompletedProcess(
                [], 1, "", "modinfo: ERROR: Module nvidia not found.\n"
            ),
        }
        device = parse_ubuntu_driver_devices(output, FakeRunner(responses))[0]
        self.assertTrue(device.driver_state_known)
        self.assertIsNone(device.active_driver)
        self.assertFalse(device.active_driver_healthy)
        self.assertIs(device.nvidia_module_available, False)
        self.assertIn("missing for the running kernel", device.active_driver_error)

    def test_xbox_state_reports_controller_rules_for_steam_devices_or_launcher(self):
        from anduinos_driver_center.core import SecureBootState

        secure = SecureBootState(False, True, True, True, "aa12")
        with_steam_devices = xbox_state(
            secure,
            FakeRunner(installed={"steam-devices"}),
        )
        self.assertFalse(with_steam_devices.installed)
        self.assertEqual(with_steam_devices.status, XboxStatus.NOT_INSTALLED)
        self.assertTrue(with_steam_devices.controller_rules_installed)

        with_steam_launcher = xbox_state(
            secure,
            FakeRunner(installed={"steam-launcher"}),
        )
        self.assertFalse(with_steam_launcher.installed)
        self.assertTrue(with_steam_launcher.controller_rules_installed)

        without_rules = xbox_state(secure, FakeRunner(installed=set()))
        self.assertFalse(without_rules.installed)
        self.assertEqual(without_rules.status, XboxStatus.NOT_INSTALLED)
        self.assertFalse(without_rules.controller_rules_installed)

    def test_enrich_graphics_diagnostics_classifies_dkms_secure_boot_and_prebuilt_unbound(self):
        from anduinos_driver_center.core import (
            DriverOption,
            GraphicsScan,
            HardwareDevice,
            enrich_graphics_diagnostics,
        )
        from anduinos_secureboot import DkmsState, ModuleState, SecureBootState, SecureBootStatus

        unbound = HardwareDevice(
            "/sys/devices/pci0000:00/0000:01:00.0",
            "NVIDIA Corporation",
            "GA107 [GeForce RTX 3050 6GB]",
            active_driver=None,
            driver_state_known=True,
            active_driver_healthy=False,
            active_driver_error="No kernel driver is bound to this device",
            nvidia_module_available=True,
            options=(
                DriverOption("nvidia-driver-595-open", "distro non-free recommended", recommended=True, installed=True),
                DriverOption("xserver-xorg-video-nouveau", "distro free builtin", free=True, builtin=True),
            ),
        )
        sb_enabled = SecureBootState(
            enabled=True,
            key_present=True,
            certificate_present=True,
            enrolled=True,
            certificate_serial="aaaa",
            enrollment_pending=False,
            dkms_available=True,
            headers_available=True,
            configuration_present=True,
            status=SecureBootStatus.ENABLED,
            enrolled_certificate_serials=("aaaa",),
        )

        # 1. Untrusted DKMS nvidia module -> secure-boot-blocked
        untrusted_dkms = DkmsState(
            modules=("nvidia.ko.zst",),
            trusted_modules=(),
            untrusted_modules=("nvidia.ko.zst",),
            details=(
                ModuleState("nvidia.ko.zst", "/lib/modules/7.0.0-48-generic/updates/dkms/nvidia.ko.zst", "bbbb", False, False),
            ),
        )
        blocked = enrich_graphics_diagnostics(
            GraphicsScan(devices=(unbound,)), sb_enabled, untrusted_dkms, FakeRunner({})
        ).devices[0]
        self.assertEqual(blocked.nvidia_load_issue, "secure-boot-blocked")
        self.assertIn("blocked by Secure Boot", blocked.active_driver_error)

        # 2. Untrusted DKMS nvidia module + enrollment pending -> secure-boot-pending
        sb_pending = SecureBootState(
            enabled=True,
            key_present=True,
            certificate_present=True,
            enrolled=False,
            certificate_serial="aaaa",
            enrollment_pending=True,
            dkms_available=True,
            headers_available=True,
            configuration_present=True,
            status=SecureBootStatus.ENABLED,
        )
        pending = enrich_graphics_diagnostics(
            GraphicsScan(devices=(unbound,)), sb_pending, untrusted_dkms, FakeRunner({})
        ).devices[0]
        self.assertEqual(pending.nvidia_load_issue, "secure-boot-pending")
        self.assertIn("waiting for Secure Boot key enrollment", pending.active_driver_error)

        # 3. Canonical prebuilt module under /kernel/ must NEVER be falsely flagged as Secure Boot blocked
        prebuilt_runner = FakeRunner({
            ("modinfo", "-F", "filename", "nvidia"): subprocess.CompletedProcess(
                [], 0, "/lib/modules/7.0.0-48-generic/kernel/nvidia-595-open/nvidia.ko\n", ""
            ),
        })
        prebuilt = enrich_graphics_diagnostics(
            GraphicsScan(devices=(unbound,)), sb_enabled, DkmsState(), prebuilt_runner
        ).devices[0]
        self.assertEqual(prebuilt.nvidia_load_issue, "unbound-driver")
        self.assertIn("no kernel driver is bound", prebuilt.active_driver_error)

        # 4. Missing module -> module-missing
        missing_mod = HardwareDevice(
            "/sys/devices/pci0000:00/0000:01:00.0",
            "NVIDIA Corporation",
            "GA107 [GeForce RTX 3050 6GB]",
            active_driver=None,
            driver_state_known=True,
            active_driver_healthy=False,
            active_driver_error="NVIDIA kernel module is missing for the running kernel",
            nvidia_module_available=False,
        )
        missing = enrich_graphics_diagnostics(
            GraphicsScan(devices=(missing_mod,)), sb_enabled, DkmsState(), FakeRunner({})
        ).devices[0]
        self.assertEqual(missing.nvidia_load_issue, "module-missing")

    def test_graphics_reports_restart_required_after_purging_nvidia_before_reboot(self):
        path = "/sys/devices/pci0000:00/0000:01:00.0"
        output = f"""== {path} ==
vendor   : NVIDIA Corporation
model    : GA107 [GeForce RTX 3050 6GB]
driver   : nvidia-driver-595-open - distro non-free recommended
driver   : xserver-xorg-video-nouveau - distro free builtin
"""
        responses = {
            ("lspci", "-k", "-s", "0000:01:00.0"): subprocess.CompletedProcess(
                [],
                0,
                "01:00.0 VGA compatible controller: NVIDIA GA107\n"
                "\tKernel driver in use: nvidia\n"
                "\tKernel modules: nvidiafb, nouveau\n",
                "",
            ),
            ("modinfo", "-F", "version", "nvidia"): subprocess.CompletedProcess(
                [], 1, "", "modinfo: ERROR: Module nvidia not found.\n"
            ),
        }
        # Proprietary NVIDIA packages were just purged (none installed), while the
        # old nvidia module remains bound in RAM until reboot.
        device = parse_ubuntu_driver_devices(output, FakeRunner(responses, installed=set()))[0]
        self.assertTrue(device.driver_state_known)
        self.assertEqual(device.active_driver, "nvidia")
        self.assertTrue(device.active_driver_healthy)
        self.assertIsNone(device.active_driver_error)
        self.assertTrue(device.restart_required)

    def test_classifies_non_graphics_devices_and_localizes_fallback_titles(self):
        from anduinos_driver_center.core import DeviceKind, DriverOption

        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "driver.mo"
            subprocess.run(
                ["msgfmt", "-o", str(catalog), str(Path(__file__).resolve().parents[1] / "po/zh_CN.po")],
                check=True,
            )
            with catalog.open("rb") as stream:
                zh = gettext.GNUTranslations(stream).gettext

            ipu6 = HardwareDevice(
                "/sys/devices/pci0000:00/0000:00:05.0",
                "Intel Corporation",
                "",
                modalias="pci:v00008086d0000462Esv00008086sd00007270bc04sc80i00",
                options=(DriverOption("intel-ipu6-dkms", "distro free", free=True),),
            )
            self.assertEqual(ipu6.device_kind, DeviceKind.CAMERA)
            self.assertEqual(ipu6.icon_name, "camera-web-symbolic")
            self.assertFalse(ipu6.is_nvidia)
            with patch("anduinos_driver_center.core._", side_effect=lambda s: s):
                self.assertEqual(ipu6.title, "Intel Camera (IPU6)")
            with patch("anduinos_driver_center.core._", side_effect=zh):
                self.assertEqual(ipu6.title, "Intel 摄像头 (IPU6)")

            wifi = HardwareDevice(
                "/sys/devices/pci0000:00/0000:02:00.0",
                "Broadcom Inc.",
                "",
                modalias="pci:v000014E4d000043A0bc02sc80i00",
                options=(DriverOption("bcmwl-kernel-source", "distro non-free"),),
            )
            self.assertEqual(wifi.device_kind, DeviceKind.WIRELESS)
            self.assertEqual(wifi.icon_name, "network-wireless-symbolic")
            with patch("anduinos_driver_center.core._", side_effect=zh):
                self.assertEqual(wifi.title, "Broadcom Inc. 无线网卡")

            eth = HardwareDevice(
                "/sys/devices/pci0000:00/0000:03:00.0",
                "Realtek",
                "",
                modalias="pci:v000010ECd00008168bc02sc00i00",
                options=(DriverOption("r8168-dkms", "distro free", free=True),),
            )
            self.assertEqual(eth.device_kind, DeviceKind.ETHERNET)
            self.assertEqual(eth.icon_name, "network-wired-symbolic")

            dmi = HardwareDevice(
                "/sys/devices/virtual/dmi/id",
                "LENOVO",
                "",
                modalias="dmi:bvnLENOVO:bvrN3AET:pvrThinkPadX1",
                options=(DriverOption("lenovo-cfgservice", "distro free", free=True, requires_secure_boot=False),),
            )
            self.assertEqual(dmi.device_kind, DeviceKind.SYSTEM)
            self.assertEqual(dmi.icon_name, "preferences-system-symbolic")
            with patch("anduinos_driver_center.core._", side_effect=lambda s: s):
                self.assertEqual(dmi.title, "LENOVO System support")

    def test_ipu6_active_state_requires_installed_package_and_running_kernel_dkms_module(self):
        from anduinos_driver_center.core import DeviceKind

        output = """== /sys/devices/pci0000:00/0000:00:05.0 ==
modalias : pci:v00008086d0000462Esv00008086sd00007270bc04sc80i00
vendor   : Intel Corporation
driver   : intel-ipu6-dkms - distro free
"""
        base_responses = {
            ("lspci", "-k", "-s", "0000:00:05.0"): subprocess.CompletedProcess(
                [], 0, "\tKernel driver in use: intel-ipu6\n", ""
            ),
        }

        # 1. Not installed while in-tree intel-ipu6 is bound -> NOT active, healthy.
        uninstalled = parse_ubuntu_driver_devices(output, FakeRunner(base_responses, installed=set()))[0]
        self.assertEqual(uninstalled.device_kind, DeviceKind.CAMERA)
        self.assertEqual(uninstalled.active_driver, "intel-ipu6")
        self.assertTrue(uninstalled.active_driver_healthy)
        self.assertFalse(uninstalled.options[0].installed)
        self.assertFalse(uninstalled.options[0].active)
        self.assertTrue(uninstalled.options[0].requires_secure_boot)

        # 2. Installed and intel-ipu6-psys built for running kernel -> active & healthy.
        present_responses = {
            **base_responses,
            ("modinfo", "-F", "filename", "intel-ipu6-psys"): subprocess.CompletedProcess(
                [], 0, "/lib/modules/7.0.0-56-generic/updates/dkms/intel-ipu6-psys.ko.zst\n", ""
            ),
        }
        installed = parse_ubuntu_driver_devices(
            output, FakeRunner(present_responses, installed={"intel-ipu6-dkms"})
        )[0]
        self.assertTrue(installed.options[0].installed)
        self.assertTrue(installed.options[0].active)
        self.assertTrue(installed.active_driver_healthy)
        self.assertIsNone(installed.missing_module)

        # 3. Installed but intel-ipu6-psys missing for running kernel -> unhealthy & missing_module set.
        missing = parse_ubuntu_driver_devices(
            output, FakeRunner(base_responses, installed={"intel-ipu6-dkms"})
        )[0]
        self.assertTrue(missing.options[0].installed)
        self.assertFalse(missing.options[0].active)
        self.assertFalse(missing.active_driver_healthy)
        self.assertEqual(missing.missing_module, "intel-ipu6-psys")

    def test_usb_acpi_and_dmi_driver_resolution_avoids_parent_pci_misread(self):
        from anduinos_driver_center.core import DeviceKind

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            usb_path = root / "sys/devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0"
            usb_path.mkdir(parents=True)
            fake_drv = root / "sys/bus/usb/drivers/usbio"
            fake_drv.mkdir(parents=True)
            (usb_path / "driver").symlink_to(fake_drv)

            acpi_path = root / "sys/devices/LNXSYSTM:00/LNXSYBUS:00/INTC10E1:00"
            acpi_path.mkdir(parents=True)
            cvs_drv = root / "sys/bus/acpi/drivers/intel_cvs"
            cvs_drv.mkdir(parents=True)
            (acpi_path / "driver").symlink_to(cvs_drv)

            usb_output = """== /sys/devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0 ==
modalias : usb:v2AC1p20CBd0100dc00dsc00dp00icFFisc00ip00in00
vendor   : Intel Corporation
driver   : intel-usbio-dkms - distro free
"""
            responses = {
                ("lspci", "-k", "-s", "0000:00:14.0"): subprocess.CompletedProcess(
                    [], 0, "\tKernel driver in use: xhci_hcd\n", ""
                ),
                ("modinfo", "-F", "filename", "usbio"): subprocess.CompletedProcess(
                    [], 0, "/lib/modules/7.0/updates/dkms/usbio.ko.zst\n", ""
                ),
                ("modinfo", "-F", "filename", "intel_cvs"): subprocess.CompletedProcess(
                    [], 0, "/lib/modules/7.0/updates/dkms/intel_cvs.ko.zst\n", ""
                ),
            }
            usb_dev = parse_ubuntu_driver_devices(
                usb_output,
                FakeRunner(responses, installed={"intel-usbio-dkms"}),
                sysfs_root=root,
            )[0]
            self.assertEqual(usb_dev.device_kind, DeviceKind.CAMERA)
            self.assertEqual(usb_dev.active_driver, "usbio")
            self.assertTrue(usb_dev.options[0].active)
            with patch("anduinos_driver_center.core._", side_effect=lambda s: s):
                self.assertEqual(usb_dev.title, "Intel Camera (USBIO)")

            # Without sysfs node, USB path MUST NOT fall back to ancestor PCI controller xhci_hcd.
            usb_missing = parse_ubuntu_driver_devices(
                usb_output,
                FakeRunner(responses, installed=set()),
                sysfs_root=Path(tmp) / "empty",
            )[0]
            self.assertFalse(usb_missing.driver_state_known)
            self.assertIsNone(usb_missing.active_driver)

            # ACPI device reads its own sysfs driver symlink.
            acpi_output = """== /sys/devices/LNXSYSTM:00/LNXSYBUS:00/INTC10E1:00 ==
modalias : acpi:INTC10E1:
vendor   : Intel Corporation
driver   : intel-vision-dkms - distro free
"""
            acpi_dev = parse_ubuntu_driver_devices(
                acpi_output,
                FakeRunner(responses, installed={"intel-vision-dkms"}),
                sysfs_root=root,
            )[0]
            self.assertEqual(acpi_dev.active_driver, "intel_cvs")
            self.assertTrue(acpi_dev.options[0].active)
            with patch("anduinos_driver_center.core._", side_effect=lambda s: s):
                self.assertEqual(acpi_dev.title, "Intel Camera (Vision)")

            # DMI userspace OEM packages are independent: both installed -> both active!
            dmi_output = """== /sys/devices/virtual/dmi/id ==
modalias : dmi:bvnLENOVO:bvrN3AET:pvrThinkPadX1
vendor   : LENOVO
model    : ThinkPad X1 Carbon Gen 12
driver   : lenovo-cfgservice - distro free
driver   : lenovo-fccunlock - distro free
"""
            dmi_both = parse_ubuntu_driver_devices(
                dmi_output, FakeRunner(installed={"lenovo-cfgservice", "lenovo-fccunlock"})
            )[0]
            self.assertEqual(dmi_both.device_kind, DeviceKind.SYSTEM)
            self.assertTrue(dmi_both.driver_state_known)
            self.assertTrue(dmi_both.active_driver_healthy)
            self.assertIsNone(dmi_both.active_driver)
            self.assertTrue(all(opt.active for opt in dmi_both.options))
            self.assertTrue(all(not opt.requires_secure_boot for opt in dmi_both.options))

            dmi_partial = parse_ubuntu_driver_devices(
                dmi_output, FakeRunner(installed={"lenovo-cfgservice"})
            )[0]
            self.assertTrue(dmi_partial.options[0].active)
            self.assertFalse(dmi_partial.options[1].active)

    def test_vmware_and_broadcom_active_matching_checks_actual_bound_driver(self):
        vm_output = """== /sys/devices/pci0000:00/0000:00:0f.0 ==
modalias : pci:v000015ADd00000405bc03sc00i00
vendor   : VMware
model    : SVGA II Adapter
driver   : open-vm-tools-desktop - distro free
"""
        vm_resp = {
            ("lspci", "-k", "-s", "0000:00:0f.0"): subprocess.CompletedProcess(
                [], 0, "\tKernel driver in use: vmwgfx\n", ""
            ),
        }
        vm_inst = parse_ubuntu_driver_devices(
            vm_output, FakeRunner(vm_resp, installed={"open-vm-tools-desktop"})
        )[0]
        self.assertTrue(vm_inst.options[0].active)
        self.assertFalse(vm_inst.options[0].requires_secure_boot)

        vm_not = parse_ubuntu_driver_devices(vm_output, FakeRunner(vm_resp, installed=set()))[0]
        self.assertFalse(vm_not.options[0].active)

        bcm_output = """== /sys/devices/pci0000:00/0000:02:00.0 ==
modalias : pci:v000014E4d000043A0bc02sc80i00
vendor   : Broadcom Inc.
driver   : bcmwl-kernel-source - distro non-free
"""
        bcm_wl = parse_ubuntu_driver_devices(
            bcm_output,
            FakeRunner(
                {
                    ("lspci", "-k", "-s", "0000:02:00.0"): subprocess.CompletedProcess(
                        [], 0, "\tKernel driver in use: wl\n", ""
                    ),
                    ("modinfo", "-F", "filename", "wl"): subprocess.CompletedProcess(
                        [], 0, "/lib/modules/7.0/updates/dkms/wl.ko.zst\n", ""
                    ),
                },
                installed={"bcmwl-kernel-source"},
            ),
        )[0]
        self.assertTrue(bcm_wl.options[0].active)

        bcm_conflict = parse_ubuntu_driver_devices(
            bcm_output,
            FakeRunner(
                {
                    ("lspci", "-k", "-s", "0000:02:00.0"): subprocess.CompletedProcess(
                        [], 0, "\tKernel driver in use: bcma-pci-bridge\n", ""
                    ),
                    ("modinfo", "-F", "filename", "wl"): subprocess.CompletedProcess(
                        [], 0, "/lib/modules/7.0/updates/dkms/wl.ko.zst\n", ""
                    ),
                },
                installed={"bcmwl-kernel-source"},
            ),
        )[0]
        self.assertFalse(bcm_conflict.options[0].active)

    def test_detect_software_rendering_skips_virtual_machines_and_containers(self):
        from anduinos_driver_center.core import detect_software_rendering

        for virt in ("kvm", "qemu", "vmware", "oracle", "microsoft", "docker"):
            with self.subTest(virt=virt):
                called = []

                class TrackingRunner:
                    def run(self, command, timeout=10):
                        called.append(tuple(command))
                        if tuple(command) == ("systemd-detect-virt",):
                            return subprocess.CompletedProcess(command, 0, f"{virt}\n", "")
                        raise AssertionError(f"GL probe must not run inside VM: {command}")

                state = detect_software_rendering(TrackingRunner())
                self.assertFalse(state.active)
                self.assertTrue(state.virtualized)
                self.assertEqual(state.virtualization, virt)
                self.assertIsNone(state.renderer)
                self.assertEqual(called, [("systemd-detect-virt",)])

    def test_detect_software_rendering_bare_metal_llvmpipe_vs_hardware_and_fail_closed(self):
        from anduinos_driver_center.core import (
            _EGL_RENDERER_PROBE_SCRIPT,
            detect_software_rendering,
            is_llvmpipe_renderer,
            parse_gl_renderer,
        )

        self.assertTrue(is_llvmpipe_renderer("llvmpipe (LLVM 22.1.2, 256 bits)"))
        self.assertFalse(is_llvmpipe_renderer("NVIDIA GeForce RTX 4090/PCIe/SSE2"))
        self.assertFalse(is_llvmpipe_renderer(None))
        self.assertEqual(
            parse_gl_renderer("Extended renderer info:\n    OpenGL renderer string: llvmpipe (LLVM 19.1.7, 256 bits)\n"),
            "llvmpipe (LLVM 19.1.7, 256 bits)",
        )

        bare_metal = {("systemd-detect-virt",): subprocess.CompletedProcess(["systemd-detect-virt"], 1, "none\n", "")}

        # 1. Bare metal + glxinfo reports llvmpipe => active=True
        st_glx = detect_software_rendering(
            FakeRunner({
                **bare_metal,
                ("glxinfo", "-B"): subprocess.CompletedProcess(
                    ["glxinfo", "-B"], 0, "OpenGL renderer string: llvmpipe (LLVM 19.1.7, 256 bits)\n", ""
                ),
            })
        )
        self.assertTrue(st_glx.active)
        self.assertFalse(st_glx.virtualized)
        self.assertEqual(st_glx.renderer, "llvmpipe (LLVM 19.1.7, 256 bits)")

        # 2. Bare metal + glxinfo missing + eglinfo reports llvmpipe => active=True
        st_eglinfo = detect_software_rendering(
            FakeRunner({
                **bare_metal,
                ("glxinfo", "-B"): subprocess.CompletedProcess(["glxinfo", "-B"], 127, "", "not found"),
                ("eglinfo", "-B"): subprocess.CompletedProcess(
                    ["eglinfo", "-B"], 0, "OpenGL ES profile renderer: llvmpipe (LLVM 20.1.0, 256 bits)\n", ""
                ),
            })
        )
        self.assertTrue(st_eglinfo.active)
        self.assertEqual(st_eglinfo.renderer, "llvmpipe (LLVM 20.1.0, 256 bits)")

        # 3. Bare metal + no mesa-utils + EGL ctypes fallback reports llvmpipe => active=True
        st_egl_py = detect_software_rendering(
            FakeRunner({
                **bare_metal,
                ("glxinfo", "-B"): subprocess.CompletedProcess(["glxinfo", "-B"], 127, "", ""),
                ("eglinfo", "-B"): subprocess.CompletedProcess(["eglinfo", "-B"], 127, "", ""),
                (sys.executable, "-c", _EGL_RENDERER_PROBE_SCRIPT): subprocess.CompletedProcess(
                    [sys.executable], 0, "llvmpipe (LLVM 22.1.2, 256 bits)\n", ""
                ),
            })
        )
        self.assertTrue(st_egl_py.active)
        self.assertEqual(st_egl_py.renderer, "llvmpipe (LLVM 22.1.2, 256 bits)")

        # 4. Bare metal + real hardware GPU => active=False
        for hw in ("Mesa Intel(R) Xe Graphics (TGL GT2)", "NVIDIA GeForce RTX 4090/PCIe/SSE2", "AMD Radeon RX 7900 XTX"):
            st_hw = detect_software_rendering(
                FakeRunner({
                    **bare_metal,
                    ("glxinfo", "-B"): subprocess.CompletedProcess(
                        ["glxinfo", "-B"], 0, f"OpenGL renderer string: {hw}\n", ""
                    ),
                })
            )
            self.assertFalse(st_hw.active)
            self.assertEqual(st_hw.renderer, hw)

        # 5. Missing/errored systemd-detect-virt => fail-closed (active=False)
        st_missing = detect_software_rendering(
            FakeRunner({
                ("systemd-detect-virt",): subprocess.CompletedProcess(["systemd-detect-virt"], 127, "", "not found"),
                ("glxinfo", "-B"): subprocess.CompletedProcess(
                    ["glxinfo", "-B"], 0, "OpenGL renderer string: llvmpipe (LLVM 19.1.7, 256 bits)\n", ""
                ),
            })
        )
        self.assertFalse(st_missing.active)


if __name__ == "__main__":
    unittest.main()
