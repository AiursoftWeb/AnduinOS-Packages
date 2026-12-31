"""Unit tests for read-only Fwupd cache probe and 7-day firmware update notifications."""

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from anduinos_system_updater import cli
from anduinos_system_updater.firmware_probe import (
    DEVICE_FLAG_SUPPORTED,
    DEVICE_FLAG_UPDATABLE,
    FirmwareUpdateItem,
    FirmwareUpdateStatus,
    collect_firmware_update_status,
)
from anduinos_system_updater.i18n import reload_translations
from anduinos_system_updater.models import EnvironmentStatus, SystemUpdateStatus
from anduinos_system_updater.notifier import (
    FIRMWARE_COOLDOWN_SECONDS,
    dispatch_firmware_notification,
    evaluate_firmware_notification,
    load_notify_state,
)

REPO_PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]


class _FakeFwupdRelease:
    def __init__(self, version: str, urgency: int = 1) -> None:
        self._version = version
        self._urgency = urgency

    def get_version(self) -> str:
        return self._version

    def get_urgency(self) -> int:
        return self._urgency


class _FakeFwupdDevice:
    def __init__(self, dev_id: str, name: str, version: str, flags: int) -> None:
        self._id = dev_id
        self._name = name
        self._version = version
        self._flags = flags

    def get_id(self) -> str:
        return self._id

    def get_name(self) -> str:
        return self._name

    def get_version(self) -> str:
        return self._version

    def get_flags(self) -> int:
        return self._flags


class _FakeFwupdClient:
    def __init__(
        self,
        devices: list[_FakeFwupdDevice],
        upgrades: dict[str, list[_FakeFwupdRelease] | Exception],
    ) -> None:
        self._devices = devices
        self._upgrades = upgrades
        self.calls: list[str] = []

    def get_devices(self, _cancellable: object = None) -> list[_FakeFwupdDevice]:
        self.calls.append("get_devices")
        return self._devices

    def get_upgrades(self, dev_id: str, _cancellable: object = None) -> list[_FakeFwupdRelease]:
        self.calls.append(f"get_upgrades:{dev_id}")
        val = self._upgrades.get(dev_id, [])
        if isinstance(val, Exception):
            raise val
        return val


class FirmwareNotifyTests(unittest.TestCase):
    def tearDown(self) -> None:
        reload_translations(locale_tag="C")

    def test_collect_firmware_update_status_read_only_and_partial_error_resilience(self) -> None:
        devices = [
            _FakeFwupdDevice("dev-uefi", "System Firmware", "1.0.0", DEVICE_FLAG_UPDATABLE | DEVICE_FLAG_SUPPORTED),
            _FakeFwupdDevice("dev-nvme", "NVMe SSD", "2.1.0", DEVICE_FLAG_UPDATABLE),
            _FakeFwupdDevice("dev-broken", "Flaky Hub", "0.9", DEVICE_FLAG_UPDATABLE),
            _FakeFwupdDevice("dev-same", "Webcam", "3.0", DEVICE_FLAG_SUPPORTED),
            _FakeFwupdDevice("dev-ro", "ReadOnly Sensor", "1.0", 0),
        ]
        client = _FakeFwupdClient(
            devices,
            {
                "dev-uefi": [_FakeFwupdRelease("1.2.0", urgency=4)],
                "dev-nvme": [_FakeFwupdRelease("2.2.0", urgency=1)],
                "dev-broken": RuntimeError("NOTHING_TO_DO"),
                "dev-same": [_FakeFwupdRelease("3.0", urgency=1)],
            },
        )
        status = collect_firmware_update_status(client=client)
        self.assertTrue(status.available)
        self.assertEqual(status.update_count, 2)
        # Sorted alphabetically by device_name: NVMe SSD, System Firmware
        self.assertEqual([u.device_id for u in status.updates], ["dev-nvme", "dev-uefi"])
        self.assertEqual(status.updates[1].urgency, 4)
        # Read-only sensor with flags=0 must not be queried at all
        self.assertNotIn("get_upgrades:dev-ro", client.calls)
        self.assertEqual(status.fingerprint(), collect_firmware_update_status(client=client).fingerprint())

    def test_collect_firmware_graceful_degradation_when_fwupd_unavailable_or_empty(self) -> None:
        # 1. No Fwupd typelib and D-Bus unavailable => available=False without raising
        with mock.patch("anduinos_system_updater.firmware_probe._load_fwupd_client", return_value=None):
            unavailable = collect_firmware_update_status(
                dbus_collector=lambda: (_ for _ in ()).throw(RuntimeError("ServiceUnknown"))
            )
        self.assertFalse(unavailable.available)
        self.assertEqual(unavailable.update_count, 0)

        # 2. Client.get_devices raises => available=False without raising
        bad_client = mock.Mock()
        bad_client.get_devices.side_effect = RuntimeError("fwupd masked")
        unavail2 = collect_firmware_update_status(client=bad_client)
        self.assertFalse(unavail2.available)

        # 3. No updatable hardware => available=True, update_count=0
        empty_client = _FakeFwupdClient([], {})
        empty = collect_firmware_update_status(client=empty_client)
        self.assertTrue(empty.available)
        self.assertEqual(empty.update_count, 0)
        self.assertEqual(empty.fingerprint(), "empty")

    def test_evaluate_firmware_7d_cooldown_version_fingerprint_and_guards(self) -> None:
        self.assertEqual(FIRMWARE_COOLDOWN_SECONDS, 7 * 24 * 3600)

        # fwupd unavailable => skip without clearing active notification
        d_unavail = evaluate_firmware_notification(
            FirmwareUpdateStatus(updates=(), available=False),
            {"active": True, "last_sent_at": 1000},
            has_driver_center=True,
            now_ts=2000,
        )
        self.assertEqual((d_unavail.action, d_unavail.reason), ("skip", "fwupd_unavailable"))

        # Up to date: skip if inactive, clear if previously active
        empty = FirmwareUpdateStatus(updates=(), available=True)
        self.assertEqual(
            evaluate_firmware_notification(empty, {}, has_driver_center=True, now_ts=2000).action,
            "skip",
        )
        self.assertEqual(
            evaluate_firmware_notification(empty, {"active": True}, has_driver_center=True, now_ts=2000).action,
            "clear",
        )

        # Metered network & low battery guards respected unless forced
        fw_v1 = FirmwareUpdateStatus(
            updates=(FirmwareUpdateItem("dev-uefi", "System Firmware", "1.0", "1.1", urgency=2),),
            available=True,
        )
        self.assertEqual(
            evaluate_firmware_notification(
                fw_v1, {}, has_driver_center=True, environment=EnvironmentStatus(on_metered_network=True), now_ts=2000
            ).reason,
            "metered_network",
        )
        self.assertEqual(
            evaluate_firmware_notification(
                fw_v1, {}, has_driver_center=True, environment=EnvironmentStatus(low_battery=True), now_ts=2000
            ).reason,
            "low_battery",
        )

        # First notification -> driver_center_gtk
        d1 = evaluate_firmware_notification(fw_v1, {}, has_driver_center=True, now_ts=10_000)
        self.assertEqual((d1.action, d1.reason, d1.route), ("notify", "firmware_ready", "driver_center_gtk"))
        self.assertIn("System Firmware", d1.body)
        self.assertIn("Driver Center", d1.body)

        prev = {"active": True, "fingerprint": fw_v1.fingerprint(), "last_sent_at": 10_000, "count": 1}

        # Same version fingerprint within 7 days => deduplicated_cooldown
        d_within = evaluate_firmware_notification(
            fw_v1, prev, has_driver_center=True, now_ts=10_000 + FIRMWARE_COOLDOWN_SECONDS - 1
        )
        self.assertEqual((d_within.action, d_within.reason), ("skip", "deduplicated_cooldown"))

        # Same version fingerprint after 7 days => remind again
        d_after = evaluate_firmware_notification(
            fw_v1, prev, has_driver_center=True, now_ts=10_000 + FIRMWARE_COOLDOWN_SECONDS
        )
        self.assertEqual((d_after.action, d_after.reason), ("notify", "firmware_ready"))

        # New firmware version fingerprint within 7 days => notifies immediately!
        fw_v2 = FirmwareUpdateStatus(
            updates=(FirmwareUpdateItem("dev-uefi", "System Firmware", "1.0", "1.2", urgency=4),),
            available=True,
        )
        d_new = evaluate_firmware_notification(fw_v2, prev, has_driver_center=True, now_ts=10_000 + 3600)
        self.assertEqual((d_new.action, d_new.reason), ("notify", "new_firmware_version"))

    def test_dispatch_firmware_gtk_fallback_clear_and_headless_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = pathlib.Path(tmp) / "firmware-notify-state.json"
            fw_multi = FirmwareUpdateStatus(
                updates=(
                    FirmwareUpdateItem("dev-uefi", "System Firmware", "1.0", "1.2", urgency=4),
                    FirmwareUpdateItem("dev-nvme", "NVMe SSD", "2.0", "2.1", urgency=1),
                ),
                available=True,
            )

            gtk_calls: list[tuple[str, str, bool]] = []
            r1 = dispatch_firmware_notification(
                fw_multi,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-driver-center" if name == "anduinos-driver-center" else None,
                gtk_sender=lambda t, b, u: gtk_calls.append((t, b, u)) or True,
                now_fn=lambda: 100_000,
            )
            self.assertEqual((r1["action"], r1["route"], r1["delivered"]), ("notify", "driver_center_gtk", True))
            self.assertEqual(len(gtk_calls), 1)
            self.assertTrue(gtk_calls[0][2])  # urgent=True because urgency=4 >= 3
            self.assertIn("2 firmware updates are ready", gtk_calls[0][1])
            self.assertTrue(load_notify_state(state_path)["active"])

            # Clear when installed -> zeroes last_sent_at
            cleared: list[bool] = []
            r_clear = dispatch_firmware_notification(
                FirmwareUpdateStatus(updates=(), available=True),
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-driver-center",
                gtk_clearer=lambda: cleared.append(True) or True,
                now_fn=lambda: 100_500,
            )
            self.assertEqual(r_clear["action"], "clear")
            self.assertEqual(cleared, [True])
            st_cleared = load_notify_state(state_path)
            self.assertFalse(st_cleared["active"])
            self.assertEqual(st_cleared["last_sent_at"], 0)

            # GTK failure -> falls back to FDO with non-clickable Driver Center copy
            fdo_calls: list[tuple[str, str]] = []
            r_fb = dispatch_firmware_notification(
                fw_multi,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-driver-center",
                gtk_sender=lambda t, b, u: False,
                fdo_sender=lambda t, b, u: fdo_calls.append((t, b)) or True,
                now_fn=lambda: 101_000,
            )
            self.assertEqual((r_fb["route"], r_fb["delivered"]), ("fdo_fallback", True))
            self.assertNotIn("Click to review", fdo_calls[0][1])
            self.assertIn("Open Driver Center", fdo_calls[0][1])

            # Without Driver Center -> headless fdo_terminal with fwupdmgr copy
            cli_calls: list[tuple[str, str]] = []
            r_cli = dispatch_firmware_notification(
                fw_multi,
                force=True,
                state_path=state_path,
                which_fn=lambda _name: None,
                fdo_sender=lambda t, b, u: cli_calls.append((t, b)) or True,
                now_fn=lambda: 102_000,
            )
            self.assertEqual((r_cli["route"], r_cli["delivered"]), ("fdo_terminal", True))
            self.assertIn("fwupdmgr update", cli_calls[0][1])

    def test_localized_zh_cn_and_de_firmware_notifications(self) -> None:
        po_dir = REPO_PKG_ROOT / "po"
        with tempfile.TemporaryDirectory() as tmp:
            loc_root = pathlib.Path(tmp) / "locale"
            for lang in ("zh_CN", "de"):
                po_file = po_dir / f"{lang}.po"
                out_mo = loc_root / lang / "LC_MESSAGES" / "anduinos-system-updater.mo"
                out_mo.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["msgfmt", "--check", "-o", str(out_mo), str(po_file)],
                    check=True,
                    capture_output=True,
                    text=True,
                )

            fw = FirmwareUpdateStatus(
                updates=(FirmwareUpdateItem("dev-uefi", "System Firmware", "1.0", "1.2"),),
                available=True,
            )
            reload_translations(locale_tag="zh_CN", locale_dir=loc_root)
            d_zh = evaluate_firmware_notification(fw, {}, has_driver_center=True, now_ts=1000)
            self.assertEqual(d_zh.title, "有可用的固件更新")
            self.assertIn("驱动中心", d_zh.body)
            self.assertIn("System Firmware", d_zh.body)

            reload_translations(locale_tag="de_DE", locale_dir=loc_root)
            d_de = evaluate_firmware_notification(fw, {}, has_driver_center=True, now_ts=1000)
            self.assertEqual(d_de.title, "Firmware-Updates verfügbar")
            self.assertIn("Treibercenter", d_de.body)

    def test_cli_check_and_notify_piggybacks_firmware_and_isolates_errors(self) -> None:
        fake_apt = SystemUpdateStatus(upgradable=(), environment=EnvironmentStatus())
        fake_fw = FirmwareUpdateStatus(
            updates=(FirmwareUpdateItem("dev-uefi", "System Firmware", "1.0", "1.2"),),
            available=True,
        )
        buf = io.StringIO()
        with (
            mock.patch.object(cli, "collect_system_update_status", return_value=fake_apt),
            mock.patch.object(
                cli,
                "dispatch_update_notification",
                return_value={"action": "skip", "reason": "up_to_date", "delivered": False},
            ),
            mock.patch.object(cli, "collect_firmware_update_status", return_value=fake_fw),
            mock.patch.object(
                cli,
                "dispatch_firmware_notification",
                return_value={"action": "notify", "reason": "firmware_ready", "route": "driver_center_gtk", "delivered": True},
            ),
        ):
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["--check-and-notify", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["action"], "skip")
        self.assertEqual(parsed["firmware"]["action"], "notify")
        self.assertEqual(parsed["firmware"]["route"], "driver_center_gtk")

        # Unexpected firmware probe failure must never fail APT check-and-notify
        buf = io.StringIO()
        with (
            mock.patch.object(cli, "collect_system_update_status", return_value=fake_apt),
            mock.patch.object(
                cli,
                "dispatch_update_notification",
                return_value={"action": "skip", "reason": "up_to_date", "delivered": False},
            ),
            mock.patch.object(cli, "collect_firmware_update_status", side_effect=RuntimeError("boom")),
        ):
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["--check-and-notify", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["firmware"]["reason"], "fwupd_unavailable")


if __name__ == "__main__":
    unittest.main()
