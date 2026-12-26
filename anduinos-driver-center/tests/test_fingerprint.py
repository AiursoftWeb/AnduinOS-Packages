from pathlib import Path
import subprocess
import tempfile
import unittest

from anduinos_driver_center.core import PackageState


def CommandResult(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)
from anduinos_driver_center.fingerprint import (
    FINGERPRINT_PACKAGES,
    FingerprintDevice,
    FingerprintState,
    discover_usb_fingerprint_devices,
    fingerprint_state,
    google_driver_search_url,
    linux_hardware_url,
    normalize_usb_id,
    query_fprintd_devices,
)


class FakeRunner:
    def __init__(self, responses: dict[tuple[str, ...], CommandResult] | None = None):
        self.responses = responses or {}
        self.calls: list[tuple[str, ...]] = []

    def run(self, command: list[str], timeout: int = 10) -> subprocess.CompletedProcess[str]:
        key = tuple(command)
        self.calls.append(key)
        return self.responses.get(key, CommandResult(1, "", ""))


def _pkg_responses(installed: dict[str, str]) -> dict[tuple[str, ...], CommandResult]:
    responses: dict[tuple[str, ...], CommandResult] = {}
    for pkg in FINGERPRINT_PACKAGES:
        if pkg in installed:
            responses[("dpkg-query", "-W", "-f=${db:Status-Abbrev}", pkg)] = CommandResult(0, "ii ", "")
            responses[("dpkg-query", "-W", "-f=${Version}", pkg)] = CommandResult(0, installed[pkg], "")
        else:
            responses[("dpkg-query", "-W", "-f=${db:Status-Abbrev}", pkg)] = CommandResult(1, "", "")
    return responses


class FingerprintTests(unittest.TestCase):
    def test_url_helpers_and_usb_id_normalization(self):
        self.assertEqual(normalize_usb_id(" 27C6:5335 "), "27c6:5335")
        self.assertIsNone(normalize_usb_id("invalid"))
        self.assertEqual(
            linux_hardware_url("27C6:5335"),
            "https://linux-hardware.org/?id=usb:27c6-5335",
        )
        self.assertIsNone(linux_hardware_url("bad"))

        dev = FingerprintDevice(
            name="Goodix Fingerprint Device",
            supported=False,
            usb_id="27c6:5335",
        )
        search_url = google_driver_search_url(dev)
        self.assertTrue(search_url.startswith("https://www.google.com/search?q="))
        self.assertIn("27c6%3A5335", search_url)
        self.assertIn("Goodix+Fingerprint+Device", search_url)
        self.assertIn("linux+ubuntu+fingerprint+driver", search_url)

    def test_discover_usb_fingerprint_devices_from_sysfs_and_lsusb(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Non-fingerprint device
            cam = root / "1-1"
            cam.mkdir()
            (cam / "idVendor").write_text("0c45\n")
            (cam / "idProduct").write_text("6723\n")
            (cam / "product").write_text("Integrated_Webcam_HD\n")

            # Unsupported Goodix fingerprint device
            fp = root / "1-2"
            fp.mkdir()
            (fp / "idVendor").write_text("27c6\n")
            (fp / "idProduct").write_text("5335\n")
            (fp / "manufacturer").write_text("Shenzhen Goodix Technology Co.,Ltd.\n")
            (fp / "product").write_text("Goodix Fingerprint Device\n")

            runner = FakeRunner(
                {
                    ("lsusb",): CommandResult(
                        0,
                        "Bus 003 Device 004: ID 27c6:5335 Shenzhen Goodix Technology Co.,Ltd. Goodix Fingerprint Device\n"
                        "Bus 003 Device 009: ID 04f3:0c4c Elan Microelectronics Corp. ELAN:Fingerprint\n",
                        "",
                    )
                }
            )
            devices = discover_usb_fingerprint_devices(runner, sysfs_root=root)
            self.assertEqual(len(devices), 2)
            self.assertEqual(devices[0].usb_id, "27c6:5335")
            self.assertEqual(devices[0].name, "Goodix Fingerprint Device")
            self.assertEqual(devices[0].manufacturer, "Shenzhen Goodix Technology Co.,Ltd.")
            self.assertEqual(devices[1].usb_id, "04f3:0c4c")
            self.assertIn("ELAN:Fingerprint", devices[1].name)

    def test_query_fprintd_devices_parses_busctl_output(self):
        runner = FakeRunner(
            {
                (
                    "busctl",
                    "call",
                    "net.reactivated.Fprint",
                    "/net/reactivated/Fprint/Manager",
                    "net.reactivated.Fprint.Manager",
                    "GetDevices",
                ): CommandResult(0, 'ao 1 "/net/reactivated/Fprint/Device/0"\n', ""),
                (
                    "busctl",
                    "get-property",
                    "net.reactivated.Fprint",
                    "/net/reactivated/Fprint/Device/0",
                    "net.reactivated.Fprint.Device",
                    "name",
                ): CommandResult(0, 's "Synaptics Sensors"\n', ""),
            }
        )
        devices = query_fprintd_devices(runner)
        self.assertEqual(len(devices), 1)
        self.assertTrue(devices[0].supported)
        self.assertEqual(devices[0].name, "Synaptics Sensors")
        self.assertEqual(devices[0].object_path, "/net/reactivated/Fprint/Device/0")

    def test_fingerprint_state_supported_ready(self):
        responses = _pkg_responses(
            {
                "fprintd": "1.94.5-4",
                "libpam-fprintd": "1.94.5-4",
                "libfprint-2-2": "1:1.95.1+tod1-0ubuntu2",
                "libfprint-2-tod1": "1:1.95.1+tod1-0ubuntu2",
            }
        )
        responses[
            ("systemctl", "show", "-p", "LoadState", "-p", "ActiveState", "--value", "fprintd.service")
        ] = CommandResult(0, "loaded\ninactive\n", "")
        responses[("lsusb",)] = CommandResult(
            0,
            "Bus 001 Device 004: ID 06cb:00bd Synaptics, Inc. Prometheus MIS Touch Fingerprint Reader\n",
            "",
        )
        responses[
            (
                "busctl",
                "call",
                "net.reactivated.Fprint",
                "/net/reactivated/Fprint/Manager",
                "net.reactivated.Fprint.Manager",
                "GetDevices",
            )
        ] = CommandResult(0, 'ao 1 "/net/reactivated/Fprint/Device/0"\n', "")
        responses[
            (
                "busctl",
                "get-property",
                "net.reactivated.Fprint",
                "/net/reactivated/Fprint/Device/0",
                "net.reactivated.Fprint.Device",
                "name",
            )
        ] = CommandResult(0, 's "Synaptics Sensors"\n', "")

        with tempfile.TemporaryDirectory() as empty_sysfs:
            state = fingerprint_state(FakeRunner(responses), sysfs_root=Path(empty_sysfs))

        self.assertTrue(state.detected)
        self.assertTrue(state.has_supported)
        self.assertFalse(state.has_unsupported)
        self.assertTrue(state.ready)
        self.assertEqual(state.supported_devices[0].usb_id, "06cb:00bd")

    def test_fingerprint_state_unsupported_goodix_27c6_5335(self):
        responses = _pkg_responses(
            {
                "fprintd": "1.94.5-4",
                "libpam-fprintd": "1.94.5-4",
                "libfprint-2-2": "1:1.95.1+tod1-0ubuntu2",
                "libfprint-2-tod1": "1:1.95.1+tod1-0ubuntu2",
            }
        )
        responses[
            ("systemctl", "show", "-p", "LoadState", "-p", "ActiveState", "--value", "fprintd.service")
        ] = CommandResult(0, "loaded\ninactive\n", "")
        responses[("lsusb",)] = CommandResult(
            0,
            "Bus 003 Device 004: ID 27c6:5335 Shenzhen Goodix Technology Co.,Ltd. Goodix Fingerprint Device\n",
            "",
        )
        responses[
            (
                "busctl",
                "call",
                "net.reactivated.Fprint",
                "/net/reactivated/Fprint/Manager",
                "net.reactivated.Fprint.Manager",
                "GetDevices",
            )
        ] = CommandResult(0, "ao 0\n", "")

        with tempfile.TemporaryDirectory() as empty_sysfs:
            state = fingerprint_state(FakeRunner(responses), sysfs_root=Path(empty_sysfs))

        self.assertTrue(state.detected)
        self.assertFalse(state.has_supported)
        self.assertTrue(state.has_unsupported)
        self.assertFalse(state.ready)
        self.assertEqual(state.unsupported_devices[0].usb_id, "27c6:5335")

    def test_fingerprint_state_none_detected(self):
        responses = _pkg_responses(
            {
                "fprintd": "1.94.5-4",
                "libpam-fprintd": "1.94.5-4",
                "libfprint-2-2": "1:1.95.1+tod1-0ubuntu2",
                "libfprint-2-tod1": "1:1.95.1+tod1-0ubuntu2",
            }
        )
        responses[
            ("systemctl", "show", "-p", "LoadState", "-p", "ActiveState", "--value", "fprintd.service")
        ] = CommandResult(0, "loaded\ninactive\n", "")
        responses[("lsusb",)] = CommandResult(
            0,
            "Bus 001 Device 001: ID 1d6b:0002 Linux Foundation 2.0 root hub\n",
            "",
        )
        responses[
            (
                "busctl",
                "call",
                "net.reactivated.Fprint",
                "/net/reactivated/Fprint/Manager",
                "net.reactivated.Fprint.Manager",
                "GetDevices",
            )
        ] = CommandResult(0, "ao 0\n", "")

        with tempfile.TemporaryDirectory() as empty_sysfs:
            state = fingerprint_state(FakeRunner(responses), sysfs_root=Path(empty_sysfs))

        self.assertFalse(state.detected)
        self.assertFalse(state.has_supported)
        self.assertFalse(state.has_unsupported)

    def test_state_missing_packages_marks_not_ready(self):
        state = FingerprintState(
            supported_devices=(FingerprintDevice("Synaptics", supported=True, usb_id="06cb:00bd"),),
            packages=(
                PackageState("fprintd", True, "1.94.5-4"),
                PackageState("libpam-fprintd", False, None),
            ),
            service_state="inactive",
            service_unit_present=True,
        )
        self.assertTrue(state.has_supported)
        self.assertFalse(state.packages_installed)
        self.assertFalse(state.ready)
        self.assertTrue(state.needs_attention)
        self.assertEqual([p.name for p in state.missing_packages], ["libpam-fprintd"])

    def test_missing_fprintd_marks_usb_reader_unverified_instead_of_unsupported(self):
        responses = _pkg_responses({})
        responses[
            ("systemctl", "show", "-p", "LoadState", "-p", "ActiveState", "--value", "fprintd.service")
        ] = CommandResult(0, "not-found\ninactive\n", "")
        responses[("lsusb",)] = CommandResult(
            0,
            "Bus 001 Device 004: ID 06cb:00bd Synaptics, Inc. Prometheus MIS Touch Fingerprint Reader\n",
            "",
        )

        with tempfile.TemporaryDirectory() as empty_sysfs:
            state = fingerprint_state(FakeRunner(responses), sysfs_root=Path(empty_sysfs))

        self.assertTrue(state.detected)
        self.assertFalse(state.has_supported)
        self.assertTrue(state.has_unverified)
        self.assertFalse(state.has_unsupported)
        self.assertTrue(state.needs_attention)
        self.assertEqual(state.unverified_devices[0].usb_id, "06cb:00bd")

    def test_failed_fprintd_service_marks_usb_reader_unverified(self):
        responses = _pkg_responses(
            {
                "fprintd": "1.94.5-4",
                "libpam-fprintd": "1.94.5-4",
                "libfprint-2-2": "1:1.95.1+tod1-0ubuntu2",
                "libfprint-2-tod1": "1:1.95.1+tod1-0ubuntu2",
            }
        )
        responses[
            ("systemctl", "show", "-p", "LoadState", "-p", "ActiveState", "--value", "fprintd.service")
        ] = CommandResult(0, "loaded\nfailed\n", "")
        responses[("lsusb",)] = CommandResult(
            0,
            "Bus 003 Device 004: ID 27c6:5335 Shenzhen Goodix Technology Co.,Ltd. Goodix Fingerprint Device\n",
            "",
        )

        with tempfile.TemporaryDirectory() as empty_sysfs:
            state = fingerprint_state(FakeRunner(responses), sysfs_root=Path(empty_sysfs))

        self.assertTrue(state.detected)
        self.assertTrue(state.has_unverified)
        self.assertFalse(state.has_unsupported)
        self.assertTrue(state.needs_attention)


if __name__ == "__main__":
    unittest.main()
