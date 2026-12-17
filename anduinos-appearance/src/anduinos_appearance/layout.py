"""Shared ArcMenu and Dash-to-Panel layout configuration."""

import json
import subprocess


ARC = "/org/gnome/shell/extensions/arcmenu"
DTP = "/org/gnome/shell/extensions/dash-to-panel"

# (menu layout, forced menu location) for each style and panel position.
MENU_CONFIG = {
    ("classic", "bottom"): ("arcmenu", "BottomLeft"),
    ("classic", "top"): ("arcmenu", "TopLeft"),
    ("classic", "left"): ("arcmenu", "TopLeft"),
    ("classic", "right"): ("arcmenu", "TopRight"),
    ("eleven", "bottom"): ("11", "BottomCentered"),
    ("eleven", "top"): ("11", "TopCentered"),
    ("eleven", "left"): ("11", "Off"),
    ("eleven", "right"): ("11", "Off"),
    ("separated", "bottom"): ("arcmenu", "BottomLeft"),
    ("separated", "top"): ("arcmenu", "TopLeft"),
    ("separated", "left"): ("arcmenu", "TopLeft"),
    ("separated", "right"): ("arcmenu", "TopRight"),
}

MIN_MENU_HEIGHT = 650
MAX_MENU_HEIGHT = 785
MIN_SCREEN_HEIGHT = 768
MAX_SCREEN_HEIGHT = 1080

MENU_MAX_HEIGHT = {
    "eleven": MIN_MENU_HEIGHT,
    "classic": MAX_MENU_HEIGHT,
    # Separated uses the same ArcMenu layout as Classic.
    "separated": MAX_MENU_HEIGHT,
}

POSITIONS = {
    "bottom": "BOTTOM",
    "top": "TOP",
    "left": "LEFT",
    "right": "RIGHT",
}

PANEL_SIZE_PRESETS = {
    "compact": 38,
    "standard": 48,
    "large": 56,
}


def _make_panel_element_positions(style: str, monitors: list[str]) -> str:
    """Build Dash-to-Panel's panel-element-positions JSON."""
    if style == "separated":
        elements = [
            {"element": "centerBox", "visible": True, "position": "stackedTL"},
            {"element": "taskbar", "visible": True, "position": "centerMonitor"},
            {"element": "showAppsButton", "visible": False, "position": "stackedTL"},
            {"element": "activitiesButton", "visible": True, "position": "stackedBR"},
            {"element": "leftBox", "visible": True, "position": "stackedBR"},
            {"element": "rightBox", "visible": True, "position": "stackedBR"},
            {"element": "systemMenu", "visible": True, "position": "stackedBR"},
            {"element": "dateMenu", "visible": True, "position": "stackedBR"},
            {"element": "desktopButton", "visible": True, "position": "stackedBR"},
        ]
    elif style == "eleven":
        elements = [
            {"element": "activitiesButton", "visible": True, "position": "stackedTL"},
            {"element": "showAppsButton", "visible": False, "position": "stackedTL"},
            {"element": "leftBox", "visible": True, "position": "stackedTL"},
            {"element": "centerBox", "visible": True, "position": "stackedBR"},
            {"element": "taskbar", "visible": True, "position": "centerMonitor"},
            {"element": "rightBox", "visible": True, "position": "stackedBR"},
            {"element": "systemMenu", "visible": True, "position": "stackedBR"},
            {"element": "dateMenu", "visible": True, "position": "stackedBR"},
            {"element": "desktopButton", "visible": True, "position": "stackedBR"},
        ]
    else:
        elements = [
            {"element": "centerBox", "visible": True, "position": "stackedTL"},
            {"element": "taskbar", "visible": True, "position": "stackedTL"},
            {"element": "showAppsButton", "visible": False, "position": "stackedTL"},
            {"element": "activitiesButton", "visible": True, "position": "stackedBR"},
            {"element": "leftBox", "visible": True, "position": "stackedBR"},
            {"element": "rightBox", "visible": True, "position": "stackedBR"},
            {"element": "systemMenu", "visible": True, "position": "stackedBR"},
            {"element": "dateMenu", "visible": True, "position": "stackedBR"},
            {"element": "desktopButton", "visible": True, "position": "stackedBR"},
        ]
    return json.dumps({monitor: elements for monitor in monitors})


def dconf_read(key: str) -> str | None:
    """Read one dconf value, returning None when it cannot be read."""
    try:
        result = subprocess.run(
            ["dconf", "read", key], capture_output=True, text=True
        )
        return result.stdout.strip() if result.returncode == 0 else None
    except Exception:
        return None


def detect_current() -> tuple[str, str]:
    """Detect the current taskbar style and position."""
    menu_layout = dconf_read(f"{ARC}/menu-layout")
    if menu_layout and "arcmenu" in menu_layout:
        elements = dconf_read(f"{DTP}/panel-element-positions")
        style = "separated" if elements and "centerMonitor" in elements else "classic"
    else:
        style = "eleven"

    panel_positions = dconf_read(f"{DTP}/panel-positions")
    position = "bottom"
    if panel_positions:
        for candidate, dconf_value in POSITIONS.items():
            if dconf_value in panel_positions:
                position = candidate
                break
    return style, position


def read_group_apps() -> bool:
    value = dconf_read(f"{DTP}/group-apps")
    return value != "false"


def write_group_apps(enabled: bool) -> None:
    subprocess.run(
        ["dconf", "write", f"{DTP}/group-apps", "true" if enabled else "false"],
        check=True,
    )


def read_use_launchers() -> bool:
    return dconf_read(f"{DTP}/group-apps-use-launchers") == "true"


def write_use_launchers(enabled: bool) -> None:
    subprocess.run(
        [
            "dconf",
            "write",
            f"{DTP}/group-apps-use-launchers",
            "true" if enabled else "false",
        ],
        check=True,
    )


def _parse_dconf_json_dict(raw: str | None) -> dict | None:
    """Parse a dconf GVariant-quoted JSON string (e.g. `'{\"0\": 38}'`) into a dict."""
    if not raw:
        return None
    try:
        mapping = json.loads(raw.strip().strip("'").replace("'", '"'))
        if isinstance(mapping, dict):
            return mapping
    except Exception:
        pass
    return None


def _known_monitors() -> list[str]:
    monitors = ["0", "1", "2"]
    for key in ("panel-anchors", "panel-sizes", "panel-positions"):
        mapping = _parse_dconf_json_dict(dconf_read(f"{DTP}/{key}"))
        if mapping:
            for monitor in mapping:
                if monitor not in monitors:
                    monitors.append(monitor)
    return monitors


def read_panel_size() -> int:
    """Return the active Dash-to-Panel bar thickness in pixels."""
    mapping = _parse_dconf_json_dict(dconf_read(f"{DTP}/panel-sizes"))
    if mapping:
        for value in mapping.values():
            if isinstance(value, (int, float)) and value > 0:
                return int(value)
    fallback = dconf_read(f"{DTP}/panel-size")
    if fallback:
        try:
            size = int(fallback)
            if size > 0:
                return size
        except ValueError:
            pass
    return PANEL_SIZE_PRESETS["standard"]


def panel_size_preset(size_px: int) -> str:
    """Map a taskbar pixel height to compact / standard / large."""
    if size_px <= 42:
        return "compact"
    if size_px >= 53:
        return "large"
    return "standard"


def start_button_icon_size(size_px: int) -> int:
    """Compute a visually matched ArcMenu Start icon size for a taskbar height.

    Dash-to-Panel uses ``appicon-padding=8`` (16px vertical padding), while
    AnduinOS's factory default at 48px sets ``menu-button-icon-size=34``
    (``panel_size - 14``) to optically match 32px app icons:
      - Compact (38px) -> 24px
      - Standard (48px) -> 34px
      - Large (56px) -> 42px
    """
    return max(20, int(size_px) - 14)


def write_panel_size(size_px: int) -> bool:
    """Write a uniform taskbar thickness and matching Start icon size across monitors."""
    monitors = _known_monitors()
    sizes_json = json.dumps({monitor: int(size_px) for monitor in monitors})
    icon_px = start_button_icon_size(size_px)
    try:
        subprocess.run(
            ["dconf", "write", f"{DTP}/panel-sizes", f"'{sizes_json}'"],
            check=True,
        )
        subprocess.run(
            ["dconf", "write", f"{DTP}/panel-size", str(int(size_px))],
            check=True,
        )
        subprocess.run(
            ["dconf", "write", f"{ARC}/menu-button-icon-size", str(icon_px)],
            check=True,
        )
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def _panel_sizes(monitors: list[str]) -> str:
    existing = _parse_dconf_json_dict(dconf_read(f"{DTP}/panel-sizes"))
    if existing:
        sizes = {monitor: existing.get(monitor, 48) for monitor in monitors}
    else:
        sizes = {monitor: 48 for monitor in monitors}
    return json.dumps(sizes)


def _smallest_monitor_height() -> int | None:
    """Return the smallest monitor's logical height when GDK is available."""
    try:
        import gi

        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        if display is None:
            return None

        monitors = display.get_monitors()
        heights = [
            monitors.get_item(index).get_geometry().height
            for index in range(monitors.get_n_items())
        ]
        return min(heights) if heights else None
    except (ImportError, ValueError, AttributeError):
        return None


def calculate_menu_height(style: str, screen_height: int | None = None) -> int:
    """Calculate an ArcMenu height that fits the smallest display.

    Classic-sized menus grow linearly from 650 px at a 768 px-tall display to
    785 px at 1080 px. Values outside that range are clamped. Eleven keeps its
    intentional 650 px maximum.
    """
    if screen_height is None:
        screen_height = _smallest_monitor_height()

    if screen_height is None:
        adaptive_height = MENU_MAX_HEIGHT[style]
    else:
        height_range = MAX_MENU_HEIGHT - MIN_MENU_HEIGHT
        screen_range = MAX_SCREEN_HEIGHT - MIN_SCREEN_HEIGHT
        progress = (screen_height - MIN_SCREEN_HEIGHT) / screen_range
        adaptive_height = round(MIN_MENU_HEIGHT + height_range * progress)
        adaptive_height = max(
            MIN_MENU_HEIGHT, min(MAX_MENU_HEIGHT, adaptive_height)
        )

    return min(MENU_MAX_HEIGHT[style], adaptive_height)


def apply_style_and_position(style: str, position: str, *, screen_height=None) -> bool:
    """Apply one complete taskbar style and position through dconf."""
    menu_layout, force_menu = MENU_CONFIG[(style, position)]
    panel_position = POSITIONS[position]
    monitors = _known_monitors()
    element_positions = _make_panel_element_positions(style, monitors)
    panel_positions = json.dumps(
        {monitor: panel_position for monitor in monitors}
    )
    panel_sizes = _panel_sizes(monitors)
    menu_height = calculate_menu_height(style, screen_height)

    try:
        subprocess.run(
            ["dconf", "write", f"{DTP}/dot-position", f"'{panel_position}'"],
            check=True,
        )
        subprocess.run(
            ["dconf", "write", f"{DTP}/panel-positions", f"'{panel_positions}'"],
            check=True,
        )
        subprocess.run(
            ["dconf", "write", f"{DTP}/panel-sizes", f"'{panel_sizes}'"],
            check=True,
        )
        subprocess.run(
            [
                "dconf",
                "write",
                f"{DTP}/panel-element-positions",
                f"'{element_positions}'",
            ],
            check=True,
        )
        subprocess.run(
            ["dconf", "write", f"{ARC}/menu-height", str(menu_height)],
            check=True,
        )
        subprocess.run(
            ["dconf", "write", f"{ARC}/force-menu-location", f"'{force_menu}'"],
            check=True,
        )
        subprocess.run(
            ["dconf", "write", f"{ARC}/menu-layout", f"'{menu_layout}'"],
            check=True,
        )
        if style == "eleven":
            subprocess.run(
                ["dconf", "reset", f"{ARC}/menu-arrow-rise"],
                check=True,
            )
            write_group_apps(True)
            write_use_launchers(True)
        else:
            subprocess.run(
                [
                    "dconf",
                    "write",
                    f"{ARC}/menu-arrow-rise",
                    "(true, -8)",
                ],
                check=True,
            )
        return True
    except (OSError, subprocess.CalledProcessError):
        return False
