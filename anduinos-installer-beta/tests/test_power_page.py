import re
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch

from installer_core.model import Architecture, Firmware, SecureBoot
from installer_core.power import PowerProbeResult
from installer_core.probe import PlatformProbe
from pages import (
    _planned_page_route,
    build_post_welcome_page,
    confirm_low_battery_override,
    low_battery_warning_needed,
    reboot_computer,
    reboot_to_firmware_settings,
    recheck_power_requirement,
    secure_boot_recommendation_needed,
    uefi_recommendation_needed,
)

class PowerPageRoutingTests(unittest.TestCase):
    def low(self):
        return PowerProbeResult(25, True, 1)

    def safe(self):
        return PowerProbeResult(26, True, 1)

    def platform(self, secure_boot):
        return PlatformProbe(
            Architecture.AMD64,
            Firmware.UEFI,
            secure_boot,
        )

    def test_low_battery_page_precedes_network_page(self):
        shared = {}
        nav = object()
        low_page = object()
        with (
            patch("pages.build_low_battery_page", return_value=low_page) as low,
            patch("pages.build_network_page") as network,
            patch("pages.build_keyboard_page") as keyboard,
        ):
            result = build_post_welcome_page(shared, nav, result=self.low())
        self.assertIs(result, low_page)
        low.assert_called_once_with(shared, nav, self.low())
        network.assert_not_called()
        keyboard.assert_not_called()

    def test_safe_or_missing_battery_routes_through_secure_boot_page(self):
        for power in (
            self.safe(),
            PowerProbeResult(None, False, 0),
        ):
            with self.subTest(power=power):
                shared = {"development_mode": False, "_platform_probe_result": self.platform(SecureBoot.DISABLED)}
                nav = object()
                network_page = object()
                with (
                    patch("pages.build_low_battery_page") as low,
                    patch(
                        "pages.probe_platform",
                        return_value=self.platform(SecureBoot.DISABLED),
                    ),
                    patch(
                        "pages.build_secure_boot_page",
                        return_value=network_page,
                    ) as secure_boot,
                ):
                    result = build_post_welcome_page(
                        shared, nav, result=power
                    )
                self.assertIs(result, network_page)
                low.assert_not_called()
                secure_boot.assert_called_once_with(shared, nav)

    def test_development_mode_always_previews_low_battery_page_first(self):
        shared = {"development_mode": True}
        nav = object()
        low_page = object()
        safe_power = PowerProbeResult(None, False, 0)
        with (
            patch(
                "pages.build_low_battery_page", return_value=low_page
            ) as low,
            patch("pages.build_secure_boot_page") as secure_boot,
        ):
            result = build_post_welcome_page(
                shared, nav, result=safe_power
            )
        self.assertIs(result, low_page)
        low.assert_called_once_with(shared, nav, safe_power)
        secure_boot.assert_not_called()

    def test_full_connectivity_still_skips_network_after_power_check(self):
        shared = {"development_mode": False, "_platform_probe_result": self.platform(SecureBoot.ENABLED)}
        nav = object()
        keyboard_page = object()
        with (
            patch("pages.should_show_network_page", return_value=False),
            patch(
                "pages.probe_platform",
                return_value=self.platform(SecureBoot.ENABLED),
            ),
            patch("pages.build_low_battery_page") as low,
            patch("pages.build_network_page") as network,
            patch(
                "pages.build_keyboard_page", return_value=keyboard_page
            ) as keyboard,
        ):
            result = build_post_welcome_page(
                shared, nav, result=self.safe()
            )
        self.assertIs(result, keyboard_page)
        low.assert_not_called()
        network.assert_not_called()
        keyboard.assert_called_once_with(shared, nav)

    def test_unknown_platform_routes_to_detection_without_synchronous_probe(self):
        shared = {}
        nav = object()
        expected = object()
        with (patch("pages.build_firmware_check_page", return_value=expected) as page,
              patch("pages.probe_platform") as probe):
            result = build_post_welcome_page(shared, nav, result=self.safe())
        self.assertIs(result, expected)
        page.assert_called_once_with(shared, nav)
        probe.assert_not_called()

    def test_unsupported_firmware_skips_recommendation(self):
        shared = {"_platform_probe_result": self.platform(SecureBoot.UNSUPPORTED)}
        with (patch("pages._build_keyboard_first_page", return_value="next"),
              patch("pages.build_secure_boot_page") as recommendation,
              patch("pages.probe_platform") as probe):
            result = build_post_welcome_page(shared, object(), result=self.safe())
        self.assertEqual(result, "next")
        recommendation.assert_not_called()
        probe.assert_not_called()

    def test_secure_boot_recommendation_routing(self):
        with patch("pages.probe_platform") as probe:
            self.assertFalse(
                secure_boot_recommendation_needed(
                    {}, self.platform(SecureBoot.ENABLED)
                )
            )
            self.assertTrue(
                secure_boot_recommendation_needed(
                    {}, self.platform(SecureBoot.DISABLED)
                )
            )
            self.assertFalse(
                secure_boot_recommendation_needed(
                    {}, self.platform(SecureBoot.UNSUPPORTED)
                )
            )
            self.assertTrue(
                secure_boot_recommendation_needed(
                    {"development_mode": True},
                    self.platform(SecureBoot.ENABLED),
                )
            )
        probe.assert_not_called()

    def test_firmware_reboot_uses_systemd_firmware_setup_request(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, "", "")

        succeeded, error = reboot_to_firmware_settings(run)
        self.assertTrue(succeeded)
        self.assertEqual(error, "")
        self.assertEqual(
            calls[0][0], ["systemctl", "reboot", "--firmware-setup"]
        )

    def test_firmware_reboot_reports_systemd_failure(self):
        def run(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, "", "not supported")

        succeeded, error = reboot_to_firmware_settings(run)
        self.assertFalse(succeeded)
        self.assertEqual(error, "not supported")

    def test_bios_routes_through_uefi_recommendation_not_secure_boot(self):
        bios_platform = PlatformProbe(
            Architecture.AMD64, Firmware.BIOS, SecureBoot.NOT_APPLICABLE
        )
        shared = {
            "development_mode": False,
            "_platform_probe_result": bios_platform,
        }
        nav = object()
        uefi_page = object()
        with (
            patch("pages.build_low_battery_page") as low,
            patch(
                "pages.build_uefi_recommendation_page", return_value=uefi_page
            ) as uefi,
            patch("pages.build_secure_boot_page") as secure_boot,
            patch("pages.probe_platform") as probe,
        ):
            result = build_post_welcome_page(shared, nav, result=self.safe())
        self.assertIs(result, uefi_page)
        low.assert_not_called()
        uefi.assert_called_once_with(shared, nav)
        secure_boot.assert_not_called()
        probe.assert_not_called()

    def test_uefi_recommendation_routing(self):
        bios = PlatformProbe(
            Architecture.AMD64, Firmware.BIOS, SecureBoot.NOT_APPLICABLE
        )
        bios_disabled = PlatformProbe(
            Architecture.AMD64, Firmware.BIOS, SecureBoot.DISABLED
        )
        with patch("pages.probe_platform") as probe:
            self.assertTrue(uefi_recommendation_needed({}, bios))
            self.assertTrue(uefi_recommendation_needed({}, bios_disabled))
            self.assertFalse(secure_boot_recommendation_needed({}, bios))
            self.assertFalse(
                secure_boot_recommendation_needed({}, bios_disabled)
            )
            self.assertFalse(
                secure_boot_recommendation_needed(
                    {"development_mode": True}, bios
                )
            )
            self.assertFalse(
                uefi_recommendation_needed(
                    {}, self.platform(SecureBoot.DISABLED)
                )
            )
            self.assertFalse(
                uefi_recommendation_needed(
                    {"development_mode": True},
                    self.platform(SecureBoot.ENABLED),
                )
            )
        probe.assert_not_called()

    def test_plain_reboot_uses_systemctl_reboot_without_firmware_setup(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, "", "")

        succeeded, error = reboot_computer(run)
        self.assertTrue(succeeded)
        self.assertEqual(error, "")
        self.assertEqual(calls[0][0], ["systemctl", "reboot"])

    def test_plain_reboot_reports_systemd_failure(self):
        def run(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, "", "denied")

        succeeded, error = reboot_computer(run)
        self.assertFalse(succeeded)
        self.assertEqual(error, "denied")

    def test_risk_override_requires_confirmation_and_is_session_only(self):
        first_session = {}
        self.assertTrue(low_battery_warning_needed(first_session, self.low()))
        self.assertFalse(
            confirm_low_battery_override(first_session, confirmed=False)
        )
        self.assertTrue(low_battery_warning_needed(first_session, self.low()))
        self.assertTrue(
            confirm_low_battery_override(first_session, confirmed=True)
        )
        self.assertFalse(low_battery_warning_needed(first_session, self.low()))
        self.assertTrue(low_battery_warning_needed({}, self.low()))

    def test_override_hides_warning_when_route_is_visited_again(self):
        shared = {"development_mode": True}
        confirm_low_battery_override(shared, True)
        nav = object()
        network_page = object()
        with (
            patch("pages.build_low_battery_page") as low,
            patch(
                "pages.build_secure_boot_page", return_value=network_page
            ),
        ):
            result = build_post_welcome_page(
                shared, nav, result=self.low()
            )
        self.assertIs(result, network_page)
        low.assert_not_called()

    def test_recheck_allows_progress_after_power_improves(self):
        shared = {}
        result, warning_needed = recheck_power_requirement(
            shared, power_probe=self.safe
        )
        self.assertEqual(result, self.safe())
        self.assertFalse(warning_needed)
        self.assertIs(shared["_power_probe_result"], result)

    def test_page_route_has_one_entry_per_real_normal_page(self):
        shared = {
            "_page_route_initialized": True,
            "_power_probe_result": self.safe(),
            "_platform_probe_result": self.platform(SecureBoot.ENABLED),
            "_network_page_planned": False,
            "storage_strategy": "erase-btrfs",
        }
        self.assertEqual(
            _planned_page_route(shared),
            (
                "welcome",
                "keyboard",
                "software",
                "edition",
                "disk",
                "storage-strategy",
                "disk-layout",
                "user",
                "advanced-options",
                "timezone",
                "summary",
                "progress",
            ),
        )

    def test_page_route_includes_each_selected_conditional_page(self):
        shared = {
            "development_mode": True,
            "_page_route_initialized": True,
            "_power_probe_result": self.safe(),
            "_platform_probe_result": self.platform(SecureBoot.ENABLED),
            "_network_page_planned": True,
            "storage_strategy": "advanced-manual",
        }
        route = _planned_page_route(shared)
        self.assertEqual(len(route), 16)
        self.assertEqual(route[:5], (
            "welcome",
            "low-battery",
            "secure-boot-recommendation",
            "keyboard",
            "network",
        ))
        self.assertEqual(route[9:11], ("advanced-storage", "disk-layout"))

    def test_every_registered_footer_has_a_progress_route_entry(self):
        shared = {
            "lang": "zh_CN",
            "development_mode": True,
            "_page_route_initialized": True,
            "_power_probe_result": self.safe(),
            "_platform_probe_result": self.platform(SecureBoot.ENABLED),
            "_network_page_planned": True,
            "storage_strategy": "advanced-manual",
        }
        source = Path("src/pages.py").read_text(encoding="utf-8")
        registered_tags = set(re.findall(r'page_tag="([^"]+)"', source))
        manual_route = set(_planned_page_route(shared))

        bios_shared = {
            **shared,
            "_platform_probe_result": PlatformProbe(
                Architecture.AMD64, Firmware.BIOS, SecureBoot.NOT_APPLICABLE
            ),
        }
        bios_route = set(_planned_page_route(bios_shared))
        self.assertIn("uefi-recommendation", bios_route)
        self.assertNotIn("secure-boot-recommendation", bios_route)
        self.assertIn("secure-boot-recommendation", manual_route)
        self.assertNotIn("uefi-recommendation", manual_route)

        alongside_route = set(
            _planned_page_route({**shared, "storage_strategy": "alongside-windows"})
        )
        self.assertIn("alongside-windows", alongside_route)
        self.assertIn("disk-layout", alongside_route)

        self.assertEqual(
            registered_tags - {"guided-storage", "firmware-check"},
            # Installation retains its route position but has a task progress
            # bar instead of the configuration pages' navigation footer.
            (manual_route | bios_route | alongside_route) - {"progress"},
        )

        erase_shared = {
            **shared,
            "storage_strategy": "erase-btrfs",
        }
        erase_route = set(_planned_page_route(erase_shared))
        self.assertIn("disk-layout", erase_route)
        self.assertNotIn("advanced-storage", erase_route)

    def test_bypass_payment_omits_edition_page_from_route(self):
        shared = {
            "_page_route_initialized": True,
            "_power_probe_result": self.safe(),
            "_platform_probe_result": self.platform(SecureBoot.ENABLED),
            "_network_page_planned": False,
            "storage_strategy": "erase-btrfs",
            "pro_bypass_payment": True,
        }
        route = _planned_page_route(shared)
        self.assertNotIn("edition", route)
        self.assertEqual(
            route[route.index("software") : route.index("disk") + 1],
            ("software", "disk"),
        )


if __name__ == "__main__":
    unittest.main()
