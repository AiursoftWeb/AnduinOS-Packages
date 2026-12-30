"""Unit tests for desktop notification evaluation, deduplication, routing, and i18n."""

from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest

from anduinos_system_updater.i18n import reload_translations
from anduinos_system_updater.models import EnvironmentStatus, SystemUpdateStatus, UpgradablePackage
from anduinos_system_updater.notifier import (
    DEFAULT_COOLDOWN_SECONDS,
    dispatch_update_notification,
    evaluate_notification,
    load_notify_state,
)

REPO_PKG_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _make_pkg(name: str, *, security: bool = False, size: int = 2_000_000) -> UpgradablePackage:
    return UpgradablePackage(
        name=name,
        current_version="1.0-1",
        candidate_version="1.0-2",
        download_bytes=size,
        is_security=security,
    )


class NotifierTests(unittest.TestCase):
    def tearDown(self) -> None:
        reload_translations(locale_tag="C")

    def test_up_to_date_skip_and_stale_clear(self) -> None:
        empty = SystemUpdateStatus(upgradable=(), environment=EnvironmentStatus())
        d1 = evaluate_notification(empty, {}, has_store=True, now_ts=1000)
        self.assertEqual(d1.action, "skip")
        self.assertEqual(d1.reason, "up_to_date")

        d2 = evaluate_notification(empty, {"active": True, "last_sent_at": 900}, has_store=True, now_ts=1000)
        self.assertEqual(d2.action, "clear")
        self.assertEqual(d2.reason, "up_to_date")

    def test_metered_and_low_battery_guards_and_reboot_override(self) -> None:
        pkgs = (_make_pkg("curl"),)
        metered = SystemUpdateStatus(upgradable=pkgs, environment=EnvironmentStatus(on_metered_network=True))
        d_met = evaluate_notification(metered, {}, has_store=True, now_ts=1000)
        self.assertEqual((d_met.action, d_met.reason), ("skip", "metered_network"))

        # --force bypasses metered guard
        d_force = evaluate_notification(metered, {}, has_store=True, force=True, now_ts=1000)
        self.assertEqual(d_force.action, "notify")
        self.assertEqual(d_force.reason, "forced")

        low_batt = SystemUpdateStatus(upgradable=pkgs, environment=EnvironmentStatus(low_battery=True, battery_percent=15))
        d_batt = evaluate_notification(low_batt, {}, has_store=True, now_ts=1000)
        self.assertEqual((d_batt.action, d_batt.reason), ("skip", "low_battery"))

        # Reboot-required still notifies even on metered network (already downloaded/installed!)
        reboot_metered = SystemUpdateStatus(
            upgradable=(),
            environment=EnvironmentStatus(on_metered_network=True, reboot_required=True),
        )
        d_reb = evaluate_notification(reboot_metered, {}, has_store=True, now_ts=1000)
        self.assertEqual((d_reb.action, d_reb.kind), ("notify", "reboot"))

    def test_singular_and_plural_copy_for_store_vs_standalone(self) -> None:
        one_normal = SystemUpdateStatus(upgradable=(_make_pkg("curl", size=2_500_000),))
        d_store_1 = evaluate_notification(one_normal, {}, has_store=True, now_ts=1000)
        self.assertEqual(d_store_1.route, "store_gtk")
        self.assertIn("1 system update is ready (2.5 MB)", d_store_1.body)
        self.assertIn("App Center", d_store_1.body)

        d_cli_1 = evaluate_notification(one_normal, {}, has_store=False, now_ts=1000)
        self.assertEqual(d_cli_1.route, "fdo_terminal")
        self.assertIn("1 system update is ready.", d_cli_1.body)
        self.assertIn("sudo apt upgrade", d_cli_1.body)

        one_sec = SystemUpdateStatus(upgradable=(_make_pkg("openssl", security=True, size=1_200_000),))
        d_store_1s = evaluate_notification(one_sec, {}, has_store=True, now_ts=1000)
        self.assertIn("1 security update is ready (1.2 MB)", d_store_1s.body)

        d_cli_1s = evaluate_notification(one_sec, {}, has_store=False, now_ts=1000)
        self.assertIn("1 security update is ready.", d_cli_1s.body)

        multi_sec = SystemUpdateStatus(
            upgradable=(_make_pkg("openssl", security=True, size=3_000_000), _make_pkg("curl", size=1_000_000))
        )
        d_store_m = evaluate_notification(multi_sec, {}, has_store=True, now_ts=1000)
        self.assertIn("2 system updates are ready (1 security · 4.0 MB)", d_store_m.body)

    def test_24h_dedup_cooldown_and_security_escalation(self) -> None:
        base_status = SystemUpdateStatus(upgradable=(_make_pkg("curl"),))
        first = evaluate_notification(base_status, {}, has_store=True, now_ts=10_000)
        self.assertEqual(first.action, "notify")

        prev = {
            "active": True,
            "fingerprint": base_status.fingerprint(),
            "last_sent_at": 10_000,
            "security_count": 0,
            "reboot_required": False,
        }
        # Within 24h, same fingerprint => skip
        within = evaluate_notification(base_status, prev, has_store=True, now_ts=10_000 + 3600)
        self.assertEqual((within.action, within.reason), ("skip", "deduplicated_cooldown"))

        # Within 24h, extra non-security package => still suppressed by 24h cooldown
        extra_nonsec = SystemUpdateStatus(upgradable=(_make_pkg("curl"), _make_pkg("wget")))
        within_extra = evaluate_notification(extra_nonsec, prev, has_store=True, now_ts=10_000 + 7200)
        self.assertEqual((within_extra.action, within_extra.reason), ("skip", "cooldown_active"))

        # Within 24h, new security update arrives => instant escalation!
        sec_status = SystemUpdateStatus(upgradable=(_make_pkg("curl"), _make_pkg("openssl", security=True)))
        escalated = evaluate_notification(sec_status, prev, has_store=True, now_ts=10_000 + 7200)
        self.assertEqual((escalated.action, escalated.reason), ("notify", "escalated"))

        # After 24h cooldown expires => notify again
        after = evaluate_notification(
            base_status, prev, has_store=True, now_ts=10_000 + DEFAULT_COOLDOWN_SECONDS + 1
        )
        self.assertEqual(after.action, "notify")

    def test_dispatch_store_gtk_fallback_and_clear_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = pathlib.Path(tmp) / "notify-state.json"
            status = SystemUpdateStatus(upgradable=(_make_pkg("openssl", security=True),))

            calls: list[tuple[str, str, str, bool]] = []

            # 1. With store installed and GTK notifications succeeding
            r1 = dispatch_update_notification(
                status,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-store" if name == "anduinos-store" else None,
                gtk_sender=lambda t, b, u: calls.append(("gtk", t, b, u)) or True,
                fdo_sender=lambda t, b, u: calls.append(("fdo", t, b, u)) or True,
                now_fn=lambda: 50_000,
            )
            self.assertEqual(r1["action"], "notify")
            self.assertEqual(r1["route"], "store_gtk")
            self.assertTrue(r1["delivered"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "gtk")
            self.assertTrue(calls[0][3])  # urgent=True for security update
            saved = load_notify_state(state_path)
            self.assertTrue(saved["active"])
            self.assertEqual(saved["route"], "store_gtk")

            # 2. Immediate second call skips due to cooldown
            r2 = dispatch_update_notification(
                status,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-store",
                gtk_sender=lambda t, b, u: True,
                fdo_sender=lambda t, b, u: True,
                now_fn=lambda: 50_100,
            )
            self.assertEqual((r2["action"], r2["reason"]), ("skip", "deduplicated_cooldown"))

            # 3. Updates installed => empty status triggers RemoveNotification clear
            cleared: list[bool] = []
            empty = SystemUpdateStatus(upgradable=())
            r3 = dispatch_update_notification(
                empty,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-store",
                gtk_clearer=lambda: cleared.append(True) or True,
                now_fn=lambda: 50_200,
            )
            self.assertEqual(r3["action"], "clear")
            self.assertEqual(cleared, [True])
            self.assertFalse(load_notify_state(state_path)["active"])

            # 4. If org.gtk.Notifications fails, falls back gracefully to org.freedesktop.Notifications
            #    and omits the misleading "Click to review in App Center." tail since FDO toast has no actions.
            fdo_calls: list[tuple[str, str]] = []
            r4 = dispatch_update_notification(
                status,
                force=True,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-store",
                gtk_sender=lambda t, b, u: False,
                fdo_sender=lambda t, b, u: fdo_calls.append((t, b)) or True,
                now_fn=lambda: 60_000,
            )
            self.assertEqual(r4["route"], "fdo_fallback")
            self.assertTrue(r4["delivered"])
            self.assertEqual(len(fdo_calls), 1)
            self.assertNotIn("Click to review", fdo_calls[0][1])

    def test_localized_zh_cn_and_de_notifications(self) -> None:
        po_dir = REPO_PKG_ROOT / "po"
        with tempfile.TemporaryDirectory() as tmp:
            loc_root = pathlib.Path(tmp) / "locale"
            for lang in ("zh_CN", "de"):
                po_file = po_dir / f"{lang}.po"
                if not po_file.is_file():
                    self.skipTest(f"Missing {po_file}")
                out_mo = loc_root / lang / "LC_MESSAGES" / "anduinos-system-updater.mo"
                out_mo.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["msgfmt", "--check", "-o", str(out_mo), str(po_file)],
                    check=True,
                    capture_output=True,
                    text=True,
                )

            status = SystemUpdateStatus(
                upgradable=(_make_pkg("openssl", security=True, size=5_000_000), _make_pkg("curl", size=1_000_000))
            )

            reload_translations(locale_tag="zh_CN", locale_dir=loc_root)
            d_zh = evaluate_notification(status, {}, has_store=True, now_ts=1000)
            self.assertNotEqual(d_zh.title, "System Updates Available")
            self.assertIn("应用中心", d_zh.body)
            self.assertIn("6.0 MB", d_zh.body)

            reload_translations(locale_tag="de_DE", locale_dir=loc_root)
            d_de = evaluate_notification(status, {}, has_store=True, now_ts=1000)
            self.assertNotEqual(d_de.title, "System Updates Available")
            self.assertIn("6.0 MB", d_de.body)


if __name__ == "__main__":
    unittest.main()
