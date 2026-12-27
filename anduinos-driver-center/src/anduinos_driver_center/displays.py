"""Display refresh-rate and capability inspection via GNOME Mutter DisplayConfig."""

from __future__ import annotations

from dataclasses import dataclass
import subprocess
from typing import Any

HIGH_REFRESH_THRESHOLD_HZ = 75.0
_REFRESH_EPSILON_HZ = 0.5
_COLOR_MODE_HDR = 1


@dataclass(frozen=True)
class DisplayInfo:
    """One active connected display reported by Mutter DisplayConfig."""

    connector: str
    display_name: str
    width: int
    height: int
    current_refresh_hz: float
    max_refresh_hz: float
    product: str = ""
    is_builtin: bool = False
    is_primary: bool = False
    scale: float = 1.0
    vrr_supported: bool = False
    min_refresh_hz: int | None = None
    hdr_supported: bool = False
    hdr_enabled: bool = False
    supported_refresh_rates: tuple[float, ...] = ()

    @property
    def refresh_rate_warning(self) -> bool:
        """True when the panel supports >= 75 Hz at this resolution but runs below 75 Hz."""
        return (
            self.max_refresh_hz >= HIGH_REFRESH_THRESHOLD_HZ - _REFRESH_EPSILON_HZ
            and self.current_refresh_hz < HIGH_REFRESH_THRESHOLD_HZ - _REFRESH_EPSILON_HZ
        )

    @property
    def current_hz_label(self) -> str:
        return f"{round(self.current_refresh_hz)} Hz"

    @property
    def max_hz_label(self) -> str:
        return f"{round(self.max_refresh_hz)} Hz"

    @property
    def resolution_label(self) -> str:
        if self.width > 0 and self.height > 0:
            return f"{self.width} × {self.height}"
        return "—"

    @property
    def scale_label(self) -> str:
        return f"{round(self.scale * 100)}%"

    @property
    def rates_summary_label(self) -> str:
        if not self.supported_refresh_rates:
            return self.max_hz_label
        unique_ints = sorted({round(r) for r in self.supported_refresh_rates}, reverse=True)
        return " / ".join(str(r) for r in unique_ints[:8]) + " Hz"


@dataclass(frozen=True)
class DisplaysState:
    """Aggregated display state for the Displays tab and Overview health check."""

    displays: tuple[DisplayInfo, ...] = ()
    available: bool = False

    @property
    def warning_displays(self) -> tuple[DisplayInfo, ...]:
        return tuple(d for d in self.displays if d.refresh_rate_warning)

    @property
    def has_refresh_rate_warning(self) -> bool:
        return bool(self.warning_displays)


def parse_mutter_display_config(raw_state: tuple[Any, ...]) -> DisplaysState:
    """Parse the unpacked tuple returned by org.gnome.Mutter.DisplayConfig.GetCurrentState."""
    if not raw_state or len(raw_state) < 2:
        return DisplaysState(displays=(), available=False)

    monitors = raw_state[1]
    logical_monitors = raw_state[2] if len(raw_state) >= 3 else ()

    # Map connector -> (scale, is_primary) from logical_monitors
    logical_info: dict[str, tuple[float, bool]] = {}
    for logical in logical_monitors:
        if not logical or len(logical) < 6:
            continue
        scale = float(logical[2]) if logical[2] else 1.0
        is_primary = bool(logical[4])
        for attached in logical[5]:
            if attached and len(attached) >= 1 and attached[0]:
                logical_info[str(attached[0])] = (scale, is_primary)

    result: list[DisplayInfo] = []

    for monitor in monitors:
        if not monitor or len(monitor) < 3:
            continue
        spec, modes, props = monitor[0], monitor[1], monitor[2]
        connector = str(spec[0]) if len(spec) > 0 and spec[0] else ""
        vendor = str(spec[1]).strip() if len(spec) > 1 and spec[1] else ""
        product = str(spec[2]).strip() if len(spec) > 2 and spec[2] else ""
        if product.lower() == "unknown":
            product = ""

        props_dict = props if isinstance(props, dict) else {}
        display_name = str(props_dict.get("display-name") or "").strip()
        if not display_name:
            parts = [p for p in (vendor, product) if p and p.lower() != "unknown"]
            display_name = " ".join(parts) if parts else (connector or "Display")
        is_builtin = bool(props_dict.get("is-builtin", False))

        raw_min_rr = props_dict.get("min-refresh-rate")
        min_refresh_hz = int(raw_min_rr) if isinstance(raw_min_rr, (int, float)) and raw_min_rr > 0 else None
        vrr_supported = min_refresh_hz is not None

        supported_color_modes = props_dict.get("supported-color-modes") or ()
        hdr_supported = _COLOR_MODE_HDR in supported_color_modes
        hdr_enabled = props_dict.get("color-mode") == _COLOR_MODE_HDR

        current_width = 0
        current_height = 0
        current_hz = 0.0
        parsed_modes: list[tuple[int, int, float]] = []

        for mode in modes:
            if not mode or len(mode) < 7:
                continue
            width = int(mode[1])
            height = int(mode[2])
            refresh = float(mode[3])
            mode_props = mode[6] if isinstance(mode[6], dict) else {}
            parsed_modes.append((width, height, refresh))
            if mode_props.get("is-current"):
                current_width = width
                current_height = height
                current_hz = refresh
            if mode_props.get("is-vrr-allowed") or mode_props.get("variable-refresh-rate"):
                vrr_supported = True

        if current_hz <= 0.0:
            continue

        same_res_rates = sorted(
            {hz for (w, h, hz) in parsed_modes if w == current_width and h == current_height},
            reverse=True,
        )
        max_hz = same_res_rates[0] if same_res_rates else current_hz
        scale, is_primary = logical_info.get(connector, (1.0, False))

        result.append(
            DisplayInfo(
                connector=connector,
                display_name=display_name,
                product=product,
                width=current_width,
                height=current_height,
                current_refresh_hz=current_hz,
                max_refresh_hz=max_hz,
                is_builtin=is_builtin,
                is_primary=is_primary,
                scale=scale,
                vrr_supported=vrr_supported,
                min_refresh_hz=min_refresh_hz,
                hdr_supported=hdr_supported,
                hdr_enabled=hdr_enabled,
                supported_refresh_rates=tuple(same_res_rates),
            )
        )

    # Put primary display first for cleaner UI ordering
    result.sort(key=lambda d: (not d.is_primary, d.connector))
    return DisplaysState(displays=tuple(result), available=True)


def displays_state() -> DisplaysState:
    """Query GNOME Mutter DisplayConfig over session DBus (read-only, graceful fallback)."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        variant = bus.call_sync(
            "org.gnome.Mutter.DisplayConfig",
            "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig",
            "GetCurrentState",
            None,
            None,
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        return parse_mutter_display_config(variant.unpack())
    except Exception:
        return DisplaysState(displays=(), available=False)


def open_display_settings() -> bool:
    """Launch GNOME Control Center directly on the Displays panel."""
    try:
        subprocess.Popen(
            ["gnome-control-center", "display"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False
