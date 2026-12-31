"""Unit tests for headless firmware notification in AnduinOS Driver Center."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PKG_ROOT / "src"))

from anduinos_driver_center import app, firmware_notify  # noqa: E402
from anduinos_driver_center.firmware import (  # noqa: E402
    DEVICE_FLAG_SUPPORTED,
    DEVICE_FLAG_UPDATABLE,
    FirmwareDevice,
    FirmwareRelease,
    FirmwareSnapshot,
    is_managed_device_flags,
)
from anduinos_driver_center.firmware_notify import (  # noqa: E402
    FIRMWARE_COOLDOWN_SECONDS,
    FirmwareNotifyStatus,
    FirmwareUpdateItem,
    HostGuards,
    clear_firmware_notification,
    collect_firmware_updates,
    dispatch_firmware_notification,
    evaluate_firmware_notification,
    is_low_battery,
    load_notify_state,
    reload_translations,
)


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

    def test_headless_module_and_script_have_zero_gtk_adw_imports_and_exec_bit(self) -> None:
        script = PKG_ROOT / "scripts" / "firmware-notify"
        self.assertTrue(bool(os.stat(script).st_mode & stat.S_IXUSR))
        for path in (script, PKG_ROOT / "src" / "anduinos_driver_center" / "firmware_notify.py"):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"\b(Gtk|Adw|Gdk)\b", text),
                f"Headless firmware notifier must not import GTK/Adw/Gdk in {path.name}",
            )

    def test_shared_filter_and_read_only_fwupd_probe_with_graceful_degradation(self) -> None:
        self.assertTrue(is_managed_device_flags(DEVICE_FLAG_UPDATABLE))
        self.assertTrue(is_managed_device_flags(DEVICE_FLAG_SUPPORTED))
        self.assertFalse(is_managed_device_flags(0))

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
        status = collect_firmware_updates(client=client)
        self.assertTrue(status.available)
        self.assertEqual(status.update_count, 2)
        self.assertEqual([u.device_id for u in status.updates], ["dev-nvme", "dev-uefi"])
        self.assertNotIn("get_upgrades:dev-ro", client.calls)
        self.assertEqual(status.fingerprint(), collect_firmware_updates(client=client).fingerprint())

        # Missing Fwupd typelib => available=False without raising
        with mock.patch.object(firmware_notify, "Fwupd", None):
            unavail = collect_firmware_updates()
        self.assertFalse(unavail.available)

        # Client get_devices failure => available=False without raising
        bad_client = mock.Mock()
        bad_client.get_devices.side_effect = RuntimeError("fwupd masked")
        self.assertFalse(collect_firmware_updates(client=bad_client).available)

        # No hardware => available=True, empty
        empty = collect_firmware_updates(client=_FakeFwupdClient([], {}))
        self.assertTrue(empty.available)
        self.assertEqual(empty.update_count, 0)
        self.assertEqual(empty.fingerprint(), "empty")

    def test_low_battery_sysfs_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = pathlib.Path(tmp)
            # Desktop (no batteries) -> False
            self.assertFalse(is_low_battery(ps_dir))

            bat = ps_dir / "BAT0"
            bat.mkdir()
            (bat / "type").write_text("Battery\n", encoding="utf-8")
            (bat / "status").write_text("Discharging\n", encoding="utf-8")
            (bat / "capacity").write_text("15\n", encoding="utf-8")
            self.assertTrue(is_low_battery(ps_dir))

            # Plugged into AC -> False
            ac = ps_dir / "AC0"
            ac.mkdir()
            (ac / "type").write_text("Mains\n", encoding="utf-8")
            (ac / "online").write_text("1\n", encoding="utf-8")
            self.assertFalse(is_low_battery(ps_dir))

    def test_7d_cooldown_new_version_fingerprint_guards_and_fallback(self) -> None:
        self.assertEqual(FIRMWARE_COOLDOWN_SECONDS, 7 * 24 * 3600)

        # Unavailable fwupd must not clear active notification
        d_unavail = evaluate_firmware_notification(
            FirmwareNotifyStatus(updates=(), available=False),
            {"active": True, "last_sent_at": 1000},
            now_ts=2000,
        )
        self.assertEqual((d_unavail.action, d_unavail.reason), ("skip", "fwupd_unavailable"))

        fw_v1 = FirmwareNotifyStatus(
            updates=(FirmwareUpdateItem("dev-uefi", "System Firmware", "1.0", "1.1", urgency=2),),
            available=True,
        )
        self.assertEqual(
            evaluate_firmware_notification(fw_v1, {}, guards=HostGuards(on_metered_network=True), now_ts=2000).reason,
            "metered_network",
        )
        self.assertEqual(
            evaluate_firmware_notification(fw_v1, {}, guards=HostGuards(low_battery=True), now_ts=2000).reason,
            "low_battery",
        )

        d1 = evaluate_firmware_notification(fw_v1, {}, now_ts=10_000)
        self.assertEqual((d1.action, d1.reason, d1.route), ("notify", "firmware_ready", "driver_center_gtk"))

        prev = {"active": True, "fingerprint": fw_v1.fingerprint(), "last_sent_at": 10_000, "count": 1}
        d_within = evaluate_firmware_notification(
            fw_v1, prev, now_ts=10_000 + FIRMWARE_COOLDOWN_SECONDS - 1
        )
        self.assertEqual((d_within.action, d_within.reason), ("skip", "deduplicated_cooldown"))

        d_after = evaluate_firmware_notification(
            fw_v1, prev, now_ts=10_000 + FIRMWARE_COOLDOWN_SECONDS
        )
        self.assertEqual((d_after.action, d_after.reason), ("notify", "firmware_ready"))

        fw_v2 = FirmwareNotifyStatus(
            updates=(FirmwareUpdateItem("dev-uefi", "System Firmware", "1.0", "1.2", urgency=4),),
            available=True,
        )
        d_new = evaluate_firmware_notification(fw_v2, prev, now_ts=10_000 + 3600)
        self.assertEqual((d_new.action, d_new.reason), ("notify", "new_firmware_version"))

        # Dispatch + clear + FDO fallback
        with tempfile.TemporaryDirectory() as tmp:
            state_path = pathlib.Path(tmp) / "firmware-notify-state.json"
            gtk_calls: list[tuple[str, str, bool]] = []
            r1 = dispatch_firmware_notification(
                fw_v2,
                state_path=state_path,
                gtk_sender=lambda t, b, u: gtk_calls.append((t, b, u)) or True,
                now_fn=lambda: 50_000,
            )
            self.assertEqual((r1["action"], r1["route"], r1["delivered"]), ("notify", "driver_center_gtk", True))
            self.assertTrue(gtk_calls[0][2])  # urgency=4 -> urgent=True
            self.assertTrue(load_notify_state(state_path)["active"])

            # Clear via clear_firmware_notification() withdraws banner and zeroes last_sent_at
            cleared: list[bool] = []
            ok = clear_firmware_notification(
                state_path=state_path,
                gtk_clearer=lambda: cleared.append(True) or True,
            )
            self.assertTrue(ok)
            self.assertEqual(cleared, [True])
            st = load_notify_state(state_path)
            self.assertFalse(st["active"])
            self.assertEqual(st["last_sent_at"], 0)

            # GTK failure -> FDO fallback omitting "Click to review"
            fdo_calls: list[tuple[str, str]] = []
            r_fb = dispatch_firmware_notification(
                fw_v2,
                state_path=state_path,
                gtk_sender=lambda t, b, u: False,
                fdo_sender=lambda t, b, u: fdo_calls.append((t, b)) or True,
                now_fn=lambda: 51_000,
            )
            self.assertEqual((r_fb["route"], r_fb["delivered"]), ("fdo_fallback", True))
            self.assertNotIn("Click to review", fdo_calls[0][1])
            self.assertIn("Open Driver Center", fdo_calls[0][1])

    def test_app_firmware_state_changed_clears_zombie_notification_when_updates_hit_zero(self) -> None:
        window = mock.Mock(_firmware_row=None, _secure_boot=None)
        window.stack.get_child_by_name.return_value = None

        # While still loading or errored, MUST NOT clear
        loading_state = FirmwareSnapshot(connected=True, loading=True, devices=())
        with mock.patch.object(app, "clear_firmware_notification") as mock_clear:
            app.DriverCenterWindow._firmware_state_changed(window, loading_state)
        mock_clear.assert_not_called()

        # When pending updates still exist, MUST NOT clear
        pending_dev = FirmwareDevice(
            "dev-uefi", "System Firmware", "Vendor", "1.0", None,
            True, True, False, False, False, False, 0, None,
            release=FirmwareRelease(version="1.1"),
        )
        pending_state = FirmwareSnapshot(connected=True, loading=False, error=None, devices=(pending_dev,))
        with mock.patch.object(app, "clear_firmware_notification") as mock_clear:
            app.DriverCenterWindow._firmware_state_changed(window, pending_state)
        mock_clear.assert_not_called()

        # When connected, finished loading, error=None, and len(updates)==0 => MUST clear immediately!
        clean_state = FirmwareSnapshot(connected=True, loading=False, error=None, devices=())
        with mock.patch.object(app, "clear_firmware_notification") as mock_clear:
            app.DriverCenterWindow._firmware_state_changed(window, clean_state)
        mock_clear.assert_called_once_with()

    def test_localized_zh_cn_and_de_firmware_notifications_and_cli_json(self) -> None:
        po_dir = PKG_ROOT / "po"
        with tempfile.TemporaryDirectory() as tmp:
            loc_root = pathlib.Path(tmp) / "locale"
            for lang in ("zh_CN", "de"):
                po_file = po_dir / f"{lang}.po"
                out_mo = loc_root / lang / "LC_MESSAGES" / "anduinos-driver-center.mo"
                out_mo.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["msgfmt", "--check", "-o", str(out_mo), str(po_file)],
                    check=True,
                    capture_output=True,
                    text=True,
                )

            fw = FirmwareNotifyStatus(
                updates=(FirmwareUpdateItem("dev-uefi", "System Firmware", "1.0", "1.2"),),
                available=True,
            )
            reload_translations(locale_tag="zh_CN", locale_dir=loc_root)
            d_zh = evaluate_firmware_notification(fw, {}, now_ts=1000)
            self.assertEqual(d_zh.title, "有可用的固件更新")
            self.assertIn("驱动中心", d_zh.body)

            reload_translations(locale_tag="de_DE", locale_dir=loc_root)
            d_de = evaluate_firmware_notification(fw, {}, now_ts=1000)
            self.assertEqual(d_de.title, "Firmware-Updates verfügbar")
            self.assertIn("Treibercenter", d_de.body)

        buf = io.StringIO()
        with (
            mock.patch.object(firmware_notify, "collect_firmware_updates", return_value=FirmwareNotifyStatus(available=False)),
            mock.patch.object(firmware_notify, "probe_host_guards", return_value=HostGuards()),
        ):
            with contextlib.redirect_stdout(buf):
                rc = firmware_notify.main(["--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["reason"], "fwupd_unavailable")


if __name__ == "__main__":
    unittest.main()
