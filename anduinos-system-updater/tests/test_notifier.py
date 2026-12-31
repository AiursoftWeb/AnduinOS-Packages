"""Unit tests for desktop notification evaluation, deduplication, routing, and i18n."""

from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest

from anduinos_system_updater import notifier as notifier_mod
from anduinos_system_updater.i18n import reload_translations
from anduinos_system_updater.models import EnvironmentStatus, SystemUpdateStatus, UpgradablePackage
from anduinos_system_updater.notifier import (
    NORMAL_COOLDOWN_SECONDS,
    URGENT_COOLDOWN_SECONDS,
    dispatch_update_notification,
    evaluate_notification,
    load_notify_state,
    reset_notify_state,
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

    def test_tiered_72h_normal_cooldown(self) -> None:
        self.assertEqual(NORMAL_COOLDOWN_SECONDS, 72 * 3600)
        self.assertEqual(URGENT_COOLDOWN_SECONDS, 24 * 3600)
        self.assertFalse(hasattr(notifier_mod, "DEFAULT_COOLDOWN_SECONDS"))

        base_status = SystemUpdateStatus(upgradable=(_make_pkg("curl"),))
        first = evaluate_notification(base_status, {}, has_store=True, now_ts=10_000)
        self.assertEqual((first.action, first.reason), ("notify", "updates_ready"))

        prev = {
            "active": True,
            "fingerprint": base_status.fingerprint(),
            "last_sent_at": 10_000,
            "security_count": 0,
            "reboot_required": False,
        }
        # Within 72h (including past 24h), same fingerprint => deduplicated_cooldown
        at_25h = evaluate_notification(base_status, prev, has_store=True, now_ts=10_000 + 25 * 3600)
        self.assertEqual((at_25h.action, at_25h.reason), ("skip", "deduplicated_cooldown"))

        just_before_72h = evaluate_notification(
            base_status, prev, has_store=True, now_ts=10_000 + NORMAL_COOLDOWN_SECONDS - 1
        )
        self.assertEqual((just_before_72h.action, just_before_72h.reason), ("skip", "deduplicated_cooldown"))

        # Within 72h, extra non-security package => cooldown_active
        extra_nonsec = SystemUpdateStatus(upgradable=(_make_pkg("curl"), _make_pkg("wget")))
        within_extra = evaluate_notification(
            extra_nonsec, prev, has_store=True, now_ts=10_000 + NORMAL_COOLDOWN_SECONDS - 1
        )
        self.assertEqual((within_extra.action, within_extra.reason), ("skip", "cooldown_active"))

        # At/after 72h normal cooldown expires => notify again
        after_72h = evaluate_notification(
            base_status, prev, has_store=True, now_ts=10_000 + NORMAL_COOLDOWN_SECONDS
        )
        self.assertEqual((after_72h.action, after_72h.reason), ("notify", "updates_ready"))

    def test_tiered_24h_urgent_cooldown_and_no_6h_repeat_spam(self) -> None:
        sec_status = SystemUpdateStatus(upgradable=(_make_pkg("openssl", security=True),))
        prev_sec = {
            "active": True,
            "fingerprint": sec_status.fingerprint(),
            "last_sent_at": 10_000,
            "security_count": 1,
            "reboot_required": False,
        }
        # Within 24h, same security fingerprint => deduplicated_cooldown
        within_24h = evaluate_notification(
            sec_status, prev_sec, has_store=True, now_ts=10_000 + URGENT_COOLDOWN_SECONDS - 1
        )
        self.assertEqual((within_24h.action, within_24h.reason), ("skip", "deduplicated_cooldown"))

        # Pending security update + new non-security package 6h later => throttled (no 6h spam!)
        sec_plus_normal = SystemUpdateStatus(
            upgradable=(_make_pkg("openssl", security=True), _make_pkg("curl"))
        )
        at_6h = evaluate_notification(sec_plus_normal, prev_sec, has_store=True, now_ts=10_000 + 6 * 3600)
        self.assertEqual((at_6h.action, at_6h.reason), ("skip", "cooldown_active"))

        # After 24h urgent cooldown expires => notifies again
        after_24h = evaluate_notification(
            sec_plus_normal, prev_sec, has_store=True, now_ts=10_000 + URGENT_COOLDOWN_SECONDS
        )
        self.assertEqual((after_24h.action, after_24h.reason), ("notify", "updates_ready"))

        # Reboot-required also uses 24h urgent cooldown
        reboot_status = SystemUpdateStatus(upgradable=(), environment=EnvironmentStatus(reboot_required=True))
        prev_reboot = {
            "active": True,
            "fingerprint": reboot_status.fingerprint(),
            "last_sent_at": 20_000,
            "security_count": 0,
            "reboot_required": True,
        }
        reb_within = evaluate_notification(
            reboot_status, prev_reboot, has_store=True, now_ts=20_000 + URGENT_COOLDOWN_SECONDS - 1
        )
        self.assertEqual((reb_within.action, reb_within.reason), ("skip", "deduplicated_cooldown"))
        reb_after = evaluate_notification(
            reboot_status, prev_reboot, has_store=True, now_ts=20_000 + URGENT_COOLDOWN_SECONDS
        )
        self.assertEqual((reb_after.action, reb_after.kind, reb_after.reason), ("notify", "reboot", "updates_ready"))

    def test_security_and_reboot_escalation_break_cooldown_immediately(self) -> None:
        base_status = SystemUpdateStatus(upgradable=(_make_pkg("curl"),))
        prev_normal = {
            "active": True,
            "fingerprint": base_status.fingerprint(),
            "last_sent_at": 10_000,
            "security_count": 0,
            "reboot_required": False,
        }
        # New security update arrives 1h later => instant escalation!
        sec_status = SystemUpdateStatus(upgradable=(_make_pkg("curl"), _make_pkg("openssl", security=True)))
        esc_sec = evaluate_notification(sec_status, prev_normal, has_store=True, now_ts=10_000 + 3600)
        self.assertEqual((esc_sec.action, esc_sec.reason), ("notify", "escalated"))

        # Higher security count (2 > 1) also escalates immediately
        prev_one_sec = {
            "active": True,
            "fingerprint": sec_status.fingerprint(),
            "last_sent_at": 13_600,
            "security_count": 1,
            "reboot_required": False,
        }
        two_sec = SystemUpdateStatus(
            upgradable=(_make_pkg("openssl", security=True), _make_pkg("gnutls", security=True))
        )
        esc_sec2 = evaluate_notification(two_sec, prev_one_sec, has_store=True, now_ts=13_600 + 1800)
        self.assertEqual((esc_sec2.action, esc_sec2.reason), ("notify", "escalated"))

        # Newly appearing reboot_required breaks cooldown immediately!
        reboot_status = SystemUpdateStatus(
            upgradable=(_make_pkg("curl"),),
            environment=EnvironmentStatus(reboot_required=True),
        )
        esc_reb = evaluate_notification(reboot_status, prev_normal, has_store=True, now_ts=10_000 + 1800)
        self.assertEqual((esc_reb.action, esc_reb.kind, esc_reb.reason), ("notify", "reboot", "escalated"))

    def test_clear_and_reset_notify_state_zero_cooldown_for_next_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = pathlib.Path(tmp) / "notify-state.json"
            first_normal = SystemUpdateStatus(upgradable=(_make_pkg("curl"),))
            sent: list[str] = []

            # 1. Notify initial normal update at t=50_000
            r1 = dispatch_update_notification(
                first_normal,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-app-center",
                gtk_sender=lambda t, b, u: sent.append(b) or True,
                now_fn=lambda: 50_000,
            )
            self.assertEqual(r1["action"], "notify")
            self.assertEqual(load_notify_state(state_path)["last_sent_at"], 50_000)

            # 2. All updates cleared => clear branch zeroes last_sent_at
            r_clear = dispatch_update_notification(
                SystemUpdateStatus(upgradable=()),
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-app-center",
                gtk_clearer=lambda: True,
                now_fn=lambda: 50_200,
            )
            self.assertEqual(r_clear["action"], "clear")
            cleared_state = load_notify_state(state_path)
            self.assertFalse(cleared_state["active"])
            self.assertEqual(cleared_state["last_sent_at"], 0)
            self.assertEqual(cleared_state["security_count"], 0)
            self.assertFalse(cleared_state["reboot_required"])

            # 3. 1h later, a new normal update arrives => notifies immediately!
            next_normal = SystemUpdateStatus(upgradable=(_make_pkg("wget"),))
            r_next = dispatch_update_notification(
                next_normal,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-app-center",
                gtk_sender=lambda t, b, u: sent.append(b) or True,
                now_fn=lambda: 50_200 + 3600,
            )
            self.assertEqual((r_next["action"], r_next["reason"]), ("notify", "updates_ready"))
            self.assertEqual(len(sent), 2)

            # 4. reset_notify_state() after --upgrade resets cooldown and clears active banner
            cleared_calls: list[bool] = []
            st_reset = reset_notify_state(
                reboot_required=False,
                state_path=state_path,
                gtk_clearer=lambda: cleared_calls.append(True) or True,
            )
            self.assertEqual(cleared_calls, [True])
            self.assertEqual(
                st_reset,
                {
                    "active": False,
                    "fingerprint": "",
                    "last_sent_at": 0,
                    "security_count": 0,
                    "reboot_required": False,
                },
            )
            self.assertEqual(load_notify_state(state_path), st_reset)

            # 1h after reset, new normal update notifies immediately
            r_after_reset = dispatch_update_notification(
                SystemUpdateStatus(upgradable=(_make_pkg("git"),)),
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-app-center",
                gtk_sender=lambda t, b, u: sent.append(b) or True,
                now_fn=lambda: 50_200 + 7200,
            )
            self.assertEqual((r_after_reset["action"], r_after_reset["reason"]), ("notify", "updates_ready"))

            # 5. reset_notify_state(reboot_required=True) preserves reboot_required=True while zeroing cooldown
            st_reboot = reset_notify_state(
                reboot_required=True,
                state_path=state_path,
                gtk_clearer=lambda: True,
            )
            self.assertTrue(st_reboot["reboot_required"])
            self.assertFalse(st_reboot["active"])
            self.assertEqual(st_reboot["last_sent_at"], 0)
            self.assertEqual(st_reboot["security_count"], 0)
            d_reb = evaluate_notification(
                SystemUpdateStatus(upgradable=(), environment=EnvironmentStatus(reboot_required=True)),
                st_reboot,
                has_store=True,
                now_ts=50_200 + 7300,
            )
            self.assertEqual((d_reb.action, d_reb.kind, d_reb.reason), ("notify", "reboot", "updates_ready"))

    def test_dispatch_store_gtk_fallback_and_clear_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = pathlib.Path(tmp) / "notify-state.json"
            status = SystemUpdateStatus(upgradable=(_make_pkg("openssl", security=True),))

            calls: list[tuple[str, str, str, bool]] = []

            # 1. With store installed and GTK notifications succeeding
            r1 = dispatch_update_notification(
                status,
                state_path=state_path,
                which_fn=lambda name: "/usr/bin/anduinos-app-center" if name == "anduinos-app-center" else None,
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
                which_fn=lambda name: "/usr/bin/anduinos-app-center",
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
                which_fn=lambda name: "/usr/bin/anduinos-app-center",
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
                which_fn=lambda name: "/usr/bin/anduinos-app-center",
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
