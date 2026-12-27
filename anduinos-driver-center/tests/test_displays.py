"""Unit tests for display refresh-rate detection, Mutter parsing, and warning policy."""

from __future__ import annotations

import unittest

from anduinos_driver_center.displays import (
    DisplayInfo,
    DisplaysState,
    parse_mutter_display_config,
)
from anduinos_driver_center.displays_ui import (
    displays_navigation_summary,
    displays_navigation_tone,
    displays_overview_description,
)


def _mutter_state(monitors, logical_monitors=()):
    return (1, monitors, logical_monitors, {})


def _monitor(
    connector,
    vendor,
    product,
    modes,
    *,
    display_name="",
    is_builtin=False,
    min_refresh_rate=None,
    color_mode=0,
    supported_color_modes=(0,),
):
    props = {
        "is-builtin": is_builtin,
        "color-mode": color_mode,
        "supported-color-modes": list(supported_color_modes),
    }
    if display_name:
        props["display-name"] = display_name
    if min_refresh_rate is not None:
        props["min-refresh-rate"] = min_refresh_rate
    return ((connector, vendor, product, "0000"), modes, props)


def _mode(w, h, hz, *, current=False, vrr=False):
    props = {}
    if current:
        props["is-current"] = True
    if vrr:
        props["is-vrr-allowed"] = True
    return (f"{w}x{h}@{hz}", w, h, hz, 1.0, [1.0], props)


class DisplaysPolicyTests(unittest.TestCase):
    def test_real_philips_280hz_at_60hz_triggers_warning_and_parses_vrr_hdr(self):
        raw = _mutter_state(
            [
                _monitor(
                    "DP-1",
                    "PHL",
                    "27M2N6500P",
                    [
                        _mode(2560, 1440, 280.001),
                        _mode(2560, 1440, 240.0),
                        _mode(2560, 1440, 120.0),
                        _mode(2560, 1440, 59.95, current=True),
                    ],
                    display_name='Philips Consumer Electronics Company 27"',
                    min_refresh_rate=48,
                    color_mode=0,
                    supported_color_modes=(0, 2, 1),
                )
            ],
            logical_monitors=[
                (0, 0, 1.0, 0, True, [("DP-1", "PHL", "27M2N6500P", "AU02520003949")], {})
            ],
        )
        state = parse_mutter_display_config(raw)
        self.assertTrue(state.available)
        self.assertEqual(len(state.displays), 1)
        d = state.displays[0]
        self.assertEqual(d.display_name, 'Philips Consumer Electronics Company 27"')
        self.assertEqual(d.product, "27M2N6500P")
        self.assertEqual(d.resolution_label, "2560 × 1440")
        self.assertTrue(d.is_primary)
        self.assertTrue(d.vrr_supported)
        self.assertEqual(d.min_refresh_hz, 48)
        self.assertTrue(d.hdr_supported)
        self.assertFalse(d.hdr_enabled)
        self.assertTrue(d.refresh_rate_warning)
        self.assertTrue(state.has_refresh_rate_warning)
        self.assertEqual(displays_navigation_tone(state), "warning")
        self.assertIn("60 Hz", displays_navigation_summary(state))
        self.assertIn("280 Hz", displays_navigation_summary(state))
        self.assertIn("280 / 240 / 120 / 60 Hz", d.rates_summary_label)

    def test_280hz_monitor_at_120hz_clears_warning(self):
        raw = _mutter_state([
            _monitor(
                "DP-1",
                "PHL",
                "27M2N6500P",
                [
                    _mode(2560, 1440, 280.0),
                    _mode(2560, 1440, 120.0, current=True),
                    _mode(2560, 1440, 60.0),
                ],
                display_name="Philips 27M2N6500P",
                color_mode=1,
                supported_color_modes=(0, 1),
            )
        ])
        state = parse_mutter_display_config(raw)
        self.assertFalse(state.has_refresh_rate_warning)
        self.assertIsNone(displays_navigation_tone(state))
        self.assertEqual(displays_overview_description(state), "")
        self.assertTrue(state.displays[0].hdr_enabled)

    def test_75hz_threshold_boundary(self):
        warn_75 = DisplayInfo("HDMI-1", "Test 75Hz", 1920, 1080, 60.0, 75.0)
        ok_75 = DisplayInfo("HDMI-1", "Test 75Hz", 1920, 1080, 75.0, 75.0)
        ok_60 = DisplayInfo("HDMI-1", "Office 60Hz", 1920, 1080, 60.0, 60.0)
        self.assertTrue(warn_75.refresh_rate_warning)
        self.assertFalse(ok_75.refresh_rate_warning)
        self.assertFalse(ok_60.refresh_rate_warning)

    def test_multi_monitor_flags_only_misconfigured_panel_and_sorts_primary_first(self):
        raw = _mutter_state(
            [
                _monitor("HDMI-1", "DEL", "U2419H", [_mode(1920, 1080, 60.0, current=True)]),
                _monitor(
                    "DP-1",
                    "PHL",
                    "27M2N6500P",
                    [_mode(2560, 1440, 144.0), _mode(2560, 1440, 60.0, current=True)],
                ),
            ],
            logical_monitors=[
                (0, 0, 1.25, 0, True, [("DP-1", "PHL", "27M2N6500P", "0000")], {}),
                (2560, 0, 1.0, 0, False, [("HDMI-1", "DEL", "U2419H", "0000")], {}),
            ],
        )
        state = parse_mutter_display_config(raw)
        self.assertEqual(state.displays[0].connector, "DP-1")
        self.assertEqual(state.displays[0].scale_label, "125%")
        self.assertEqual(len(state.warning_displays), 1)
        self.assertEqual(state.warning_displays[0].connector, "DP-1")


if __name__ == "__main__":
    unittest.main()
