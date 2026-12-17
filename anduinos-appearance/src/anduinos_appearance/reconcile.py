"""Declarative state models and pure plan compilers for AnduinOS Appearance.

Two strongly-coupled setting domains are compiled deterministically from
immutable state snapshots so button click order can never drift or clobber
unrelated settings:

1. ``ThemeState`` -> ``compile_theme_plan`` (color-scheme, accent, GTK & icon theme)
2. ``TaskbarState`` -> ``compile_taskbar_plan`` (Dash-to-Panel + ArcMenu keys)
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import subprocess
from typing import Callable, Mapping, Sequence

from . import layout


# Exact mapping matching accent-icons-theme@brgvos and Fluent-round-* themes.
ACCENT_SUFFIXES: dict[str, str] = {
    "blue": "",
    "teal": "-teal",
    "green": "-green",
    "yellow": "-yellow",
    "orange": "-orange",
    "red": "-red",
    "pink": "-pink",
    "purple": "-purple",
    "slate": "-grey",
}


@dataclass(frozen=True)
class DconfOp:
    """Single atomic dconf mutation."""

    action: str  # "write" | "reset"
    key: str
    value: str | None = None


@dataclass(frozen=True)
class ThemeState:
    """Declarative representation of the Theme & Accent settings domain."""

    dark: bool = True
    accent: str = "blue"
    icon_pack: str = "anduinos"  # "anduinos" | "default"


@dataclass(frozen=True)
class TaskbarState:
    """Declarative representation of the coupled Dash-to-Panel + ArcMenu domain."""

    style: str = "eleven"  # "classic" | "separated" | "eleven"
    position: str = "bottom"  # "bottom" | "top" | "left" | "right"
    size_px: int = 48
    monitor_sizes: tuple[tuple[str, int], ...] = ()
    show_activities: bool = False
    group_apps: bool = True
    use_launchers: bool = False
    monitors: tuple[str, ...] = ("0", "1", "2")
    screen_height: int | None = None


def fluent_gtk_theme_for(accent: str, dark: bool) -> str:
    suffix = ACCENT_SUFFIXES.get(accent, "")
    polarity = "Dark" if dark else "Light"
    return f"Fluent-round{suffix}-{polarity}"


def fluent_icon_theme_for(accent: str, dark: bool) -> str:
    suffix = ACCENT_SUFFIXES.get(accent, "")
    polarity = "dark" if dark else "light"
    return f"Fluent{suffix}-{polarity}"


def read_theme_state_from_map(values: Mapping[str, str]) -> ThemeState:
    scheme = (values.get("color-scheme") or "prefer-dark").lower()
    dark = "dark" in scheme
    accent = values.get("accent-color") or "blue"
    if accent not in ACCENT_SUFFIXES:
        accent = "blue"
    icon_theme = values.get("icon-theme") or ""
    icon_pack = "anduinos" if icon_theme.startswith("Fluent") else "default"
    return ThemeState(dark=dark, accent=accent, icon_pack=icon_pack)


def compile_theme_plan(
    state: ThemeState, *, current_gtk_theme: str | None = None
) -> dict[str, str]:
    """Compile a ThemeState into exact org.gnome.desktop.interface string writes."""
    accent = state.accent if state.accent in ACCENT_SUFFIXES else "blue"
    plan: dict[str, str] = {
        "color-scheme": "prefer-dark" if state.dark else "prefer-light",
        "accent-color": accent,
        "icon-theme": (
            fluent_icon_theme_for(accent, state.dark)
            if state.icon_pack == "anduinos"
            else "Adwaita"
        ),
    }
    if current_gtk_theme and current_gtk_theme.startswith("Fluent"):
        plan["gtk-theme"] = fluent_gtk_theme_for(accent, state.dark)
    return plan


def _monitors_from_read(read_fn: Callable[[str], str | None]) -> tuple[str, ...]:
    monitors = ["0", "1", "2"]
    for key in ("panel-anchors", "panel-sizes", "panel-positions"):
        mapping = layout._parse_dconf_json_dict(read_fn(f"{layout.DTP}/{key}"))
        if mapping:
            for monitor in mapping:
                if monitor not in monitors:
                    monitors.append(monitor)
    return tuple(monitors)


def read_taskbar_state(
    *,
    read_fn: Callable[[str], str | None] | None = None,
    screen_height: int | None = None,
) -> TaskbarState:
    """Read the complete current TaskbarState from dconf."""
    reader = read_fn or layout.dconf_read

    menu_layout = reader(f"{layout.ARC}/menu-layout")
    if menu_layout and "arcmenu" in menu_layout:
        elements = reader(f"{layout.DTP}/panel-element-positions")
        style = "separated" if elements and "centerMonitor" in elements else "classic"
    else:
        style = "eleven"

    panel_positions = reader(f"{layout.DTP}/panel-positions")
    position = "bottom"
    if panel_positions:
        for candidate, dconf_value in layout.POSITIONS.items():
            if dconf_value in panel_positions:
                position = candidate
                break

    monitors = _monitors_from_read(reader)
    sizes_map = layout._parse_dconf_json_dict(reader(f"{layout.DTP}/panel-sizes")) or {}
    parsed_sizes: dict[str, int] = {}
    for monitor, val in sizes_map.items():
        if isinstance(val, (int, float)) and val > 0:
            parsed_sizes[monitor] = int(val)

    size_px: int | None = None
    for val in parsed_sizes.values():
        size_px = val
        break
    if size_px is None:
        fallback = reader(f"{layout.DTP}/panel-size")
        if fallback:
            try:
                parsed = int(fallback)
                if parsed > 0:
                    size_px = parsed
            except ValueError:
                pass
    if size_px is None:
        size_px = layout.PANEL_SIZE_PRESETS["standard"]

    monitor_sizes = tuple((m, parsed_sizes[m]) for m in monitors if m in parsed_sizes)
    show_activities = reader(f"{layout.ARC}/show-activities-button") == "true"
    group_apps = reader(f"{layout.DTP}/group-apps") != "false"
    use_launchers = reader(f"{layout.DTP}/group-apps-use-launchers") == "true"

    return TaskbarState(
        style=style,
        position=position,
        size_px=size_px,
        monitor_sizes=monitor_sizes,
        show_activities=show_activities,
        group_apps=group_apps,
        use_launchers=use_launchers,
        monitors=monitors,
        screen_height=screen_height,
    )


def read_taskbar_state_from_map(
    values: Mapping[str, str], *, screen_height: int | None = None
) -> TaskbarState:
    return read_taskbar_state(read_fn=values.get, screen_height=screen_height)


def compile_taskbar_plan(
    state: TaskbarState,
    *,
    explicit_size: bool = False,
    include_activities: bool = False,
    include_grouping: bool = False,
) -> tuple[DconfOp, ...]:
    """Deterministically compile all coupled Dash-to-Panel + ArcMenu operations."""
    menu_layout, force_menu = layout.MENU_CONFIG[(state.style, state.position)]
    panel_position = layout.POSITIONS[state.position]
    monitors = list(state.monitors) if state.monitors else ["0", "1", "2"]
    element_positions = layout._make_panel_element_positions(state.style, monitors)
    panel_positions = json.dumps({m: panel_position for m in monitors})

    existing_sizes = dict(state.monitor_sizes)
    if explicit_size or not existing_sizes:
        sizes_dict = {m: int(state.size_px) for m in monitors}
    else:
        sizes_dict = {m: existing_sizes.get(m, int(state.size_px)) for m in monitors}
    panel_sizes = json.dumps(sizes_dict)

    effective_size = int(state.size_px)
    icon_px = layout.start_button_icon_size(effective_size)
    menu_height = layout.calculate_menu_height(state.style, state.screen_height)

    ops: list[DconfOp] = [
        DconfOp("write", f"{layout.DTP}/dot-position", f"'{panel_position}'"),
        DconfOp("write", f"{layout.DTP}/panel-positions", f"'{panel_positions}'"),
        DconfOp("write", f"{layout.DTP}/panel-sizes", f"'{panel_sizes}'"),
        DconfOp("write", f"{layout.DTP}/panel-size", str(effective_size)),
        DconfOp("write", f"{layout.ARC}/menu-button-icon-size", str(icon_px)),
        DconfOp(
            "write",
            f"{layout.DTP}/panel-element-positions",
            f"'{element_positions}'",
        ),
        DconfOp("write", f"{layout.ARC}/menu-height", str(menu_height)),
        DconfOp("write", f"{layout.ARC}/force-menu-location", f"'{force_menu}'"),
        DconfOp("write", f"{layout.ARC}/menu-layout", f"'{menu_layout}'"),
    ]

    if state.style == "eleven":
        ops.append(DconfOp("reset", f"{layout.ARC}/menu-arrow-rise"))
        ops.append(DconfOp("write", f"{layout.DTP}/group-apps", "true"))
        ops.append(DconfOp("write", f"{layout.DTP}/group-apps-use-launchers", "true"))
    else:
        ops.append(DconfOp("write", f"{layout.ARC}/menu-arrow-rise", "(true, -8)"))
        if include_grouping:
            ops.append(
                DconfOp(
                    "write",
                    f"{layout.DTP}/group-apps",
                    "true" if state.group_apps else "false",
                )
            )
            ops.append(
                DconfOp(
                    "write",
                    f"{layout.DTP}/group-apps-use-launchers",
                    "true" if state.use_launchers else "false",
                )
            )

    if include_activities:
        ops.append(
            DconfOp(
                "write",
                f"{layout.ARC}/show-activities-button",
                "true" if state.show_activities else "false",
            )
        )

    return tuple(ops)


def diff_dconf_ops(
    ops: Sequence[DconfOp], read_fn: Callable[[str], str | None]
) -> tuple[DconfOp, ...]:
    """Filter out no-op writes and already-unset resets to prevent shell flicker."""
    filtered: list[DconfOp] = []
    for op in ops:
        current = read_fn(op.key)
        if op.action == "write":
            if current == op.value:
                continue
            filtered.append(op)
        elif op.action == "reset":
            if not current:
                continue
            filtered.append(op)
    return tuple(filtered)


def apply_dconf_ops(
    ops: Sequence[DconfOp], *, runner: Callable[..., object] | None = None
) -> bool:
    """Execute compiled dconf operations via subprocess."""
    run = runner or layout.subprocess.run
    try:
        for op in ops:
            if op.action == "write":
                assert op.value is not None
                run(["dconf", "write", op.key, op.value], check=True)
            elif op.action == "reset":
                run(["dconf", "reset", op.key], check=True)
            else:
                raise ValueError(f"Unsupported dconf op: {op.action}")
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def reconcile_taskbar_state(
    state: TaskbarState,
    *,
    read_fn: Callable[[str], str | None] | None = None,
    apply_fn: Callable[[tuple[DconfOp, ...]], bool] | None = None,
    explicit_size: bool = False,
    include_activities: bool = False,
    include_grouping: bool = False,
    diff_only: bool = True,
) -> bool:
    """Compile desired TaskbarState, optionally diff against current dconf, and apply."""
    plan = compile_taskbar_plan(
        state,
        explicit_size=explicit_size,
        include_activities=include_activities,
        include_grouping=include_grouping,
    )
    if diff_only:
        reader = read_fn or layout.dconf_read
        plan = diff_dconf_ops(plan, reader)
    executor = apply_fn or apply_dconf_ops
    return executor(plan)
