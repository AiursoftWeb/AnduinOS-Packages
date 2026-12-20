"""Restrained family velvet shell, sidebar, and visual selector cards for AnduinOS Appearance."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GdkPixbuf, Gtk


@dataclass(frozen=True)
class NavSection:
    key: str
    title: str
    icon_name: str


NAV_SECTIONS: tuple[NavSection, ...] = (
    NavSection(
        key='theme',
        title='Theme & Wallpaper',
        icon_name='preferences-desktop-wallpaper-symbolic',
    ),
    NavSection(
        key='layout',
        title='Desktop Layout',
        icon_name='preferences-desktop-display-symbolic',
    ),
    NavSection(
        key='taskbar',
        title='Taskbar',
        icon_name='preferences-desktop-apps-symbolic',
    ),
    NavSection(
        key='desktop',
        title='Desktop & Windows',
        icon_name='user-desktop-symbolic',
    ),
    NavSection(
        key='advanced',
        title='Backup & Advanced',
        icon_name='preferences-other-symbolic',
    ),
)

# Exact 9 official GNOME / AnduinOS Fluent accent colors (matching brgvos extensions).
ACCENT_COLORS: tuple[tuple[str, str, str], ...] = (
    ('blue', 'Blue', '#3584e4'),
    ('teal', 'Teal', '#2190a4'),
    ('green', 'Green', '#3a944a'),
    ('yellow', 'Yellow', '#c88800'),
    ('orange', 'Orange', '#ed5b00'),
    ('red', 'Red', '#e62d42'),
    ('pink', 'Pink', '#d56199'),
    ('purple', 'Purple', '#9141ac'),
    ('slate', 'Slate', '#6f8396'),
)

FLUENT_ACCENT_SUFFIX: dict[str, str] = {
    'blue': '',
    'teal': '-teal',
    'green': '-green',
    'yellow': '-yellow',
    'orange': '-orange',
    'red': '-red',
    'pink': '-pink',
    'purple': '-purple',
    'slate': '-grey',
}


def read_os_pretty_name() -> str:
    """Return a clean AnduinOS version line from /etc/os-release."""
    try:
        for line in Path('/etc/os-release').read_text(encoding='utf-8').splitlines():
            if line.startswith('PRETTY_NAME='):
                value = line.split('=', 1)[1].strip().strip('"').strip("'")
                if value:
                    return value
    except OSError:
        pass
    return 'AnduinOS'


def centered_icon_badge(
    icon_name: str,
    pixel_size: int,
    box_size: int,
    *css_classes: str,
) -> Gtk.CenterBox:
    """Geometrically centered symbolic icon inside a fixed-size container."""
    box = Gtk.CenterBox(
        width_request=box_size,
        height_request=box_size,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
        hexpand=False,
        vexpand=False,
    )
    for cls in css_classes:
        box.add_css_class(cls)
    icon = Gtk.Image.new_from_icon_name(icon_name)
    icon.set_pixel_size(pixel_size)
    icon.set_halign(Gtk.Align.CENTER)
    icon.set_valign(Gtk.Align.CENTER)
    box.set_center_widget(icon)
    return box


def _rounded_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


def _draw_theme_mini_desktop(_area, cr, w: int, h: int, is_dark: bool) -> None:
    """Render a crisp miniature AnduinOS desktop preview for Light/Dark selection."""
    if w <= 2 or h <= 2:
        return
    cr.save()
    _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 8.0)
    cr.clip()

    if is_dark:
        cr.set_source_rgb(0.08, 0.125, 0.21)
    else:
        cr.set_source_rgb(0.87, 0.91, 0.97)
    cr.paint()

    if is_dark:
        cr.set_source_rgba(0.24, 0.44, 0.72, 0.24)
    else:
        cr.set_source_rgba(0.56, 0.75, 0.96, 0.28)
    cr.arc(w * 0.85, h * 0.12, max(w, h) * 0.48, 0.0, 2.0 * math.pi)
    cr.fill()

    wx = round(w * 0.11)
    wy = round(h * 0.13)
    ww = round(w * 0.78)
    wh = round(h * 0.62)
    _rounded_rect(cr, wx, wy, ww, wh, 5.5)
    if is_dark:
        cr.set_source_rgb(0.115, 0.155, 0.23)
    else:
        cr.set_source_rgb(0.99, 0.995, 1.0)
    cr.fill_preserve()
    if is_dark:
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.12)
    else:
        cr.set_source_rgba(0.08, 0.14, 0.26, 0.11)
    cr.set_line_width(1.0)
    cr.stroke()

    bar_x = wx + 10
    accent_w = max(24.0, ww * 0.28)
    _rounded_rect(cr, bar_x, wy + 7.5, accent_w, 4.2, 2.1)
    if is_dark:
        cr.set_source_rgb(0.38, 0.63, 0.92)
    else:
        cr.set_source_rgb(0.21, 0.52, 0.89)
    cr.fill()

    for idx in range(3):
        cx = wx + ww - 10 - idx * 6.5
        cy = wy + 9.6
        cr.arc(cx, cy, 1.6, 0.0, 2.0 * math.pi)
        if is_dark:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.24)
        else:
            cr.set_source_rgba(0.12, 0.18, 0.30, 0.20)
        cr.fill()

    _rounded_rect(cr, bar_x, wy + 17, ww * 0.54, 3.8, 1.9)
    if is_dark:
        cr.set_source_rgba(0.76, 0.84, 0.95, 0.24)
    else:
        cr.set_source_rgba(0.20, 0.28, 0.42, 0.20)
    cr.fill()

    _rounded_rect(cr, bar_x, wy + 24.5, ww * 0.36, 3.6, 1.8)
    if is_dark:
        cr.set_source_rgba(0.76, 0.84, 0.95, 0.14)
    else:
        cr.set_source_rgba(0.20, 0.28, 0.42, 0.12)
    cr.fill()

    tb_h = 10.5
    tb_y = h - tb_h
    cr.rectangle(0.0, tb_y, w, tb_h)
    if is_dark:
        cr.set_source_rgba(0.05, 0.07, 0.12, 0.90)
    else:
        cr.set_source_rgba(0.97, 0.98, 1.0, 0.90)
    cr.fill()

    dot_colors = (
        (0.21, 0.52, 0.89),
        (0.90, 0.42, 0.24),
        (0.20, 0.72, 0.48),
        (0.90, 0.68, 0.16),
    )
    dot_size = 4.8
    dot_gap = 4.0
    total_w = len(dot_colors) * dot_size + (len(dot_colors) - 1) * dot_gap
    start_x = (w - total_w) / 2.0
    dot_y = tb_y + (tb_h - dot_size) / 2.0
    for idx, rgb in enumerate(dot_colors):
        _rounded_rect(cr, start_x + idx * (dot_size + dot_gap), dot_y, dot_size, dot_size, 1.2)
        cr.set_source_rgb(*rgb)
        cr.fill()

    cr.restore()

    _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 8.0)
    if is_dark:
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.11)
    else:
        cr.set_source_rgba(0.08, 0.14, 0.26, 0.12)
    cr.set_line_width(1.0)
    cr.stroke()


def build_theme_preview_card(label: str, *, is_dark: bool) -> Gtk.ToggleButton:
    """Create a Light/Dark selector card with a miniature desktop preview."""
    btn = Gtk.ToggleButton(hexpand=True)
    btn.add_css_class('flat')
    btn.add_css_class('appearance-choice-card')

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

    preview = Gtk.DrawingArea()
    preview.set_content_height(64)
    preview.set_hexpand(True)
    preview.set_draw_func(_draw_theme_mini_desktop, is_dark)
    box.append(preview)

    footer = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=8,
        valign=Gtk.Align.CENTER,
    )
    title_lbl = Gtk.Label(label=label, xalign=0, hexpand=True)
    title_lbl.add_css_class('appearance-choice-title')
    footer.append(title_lbl)

    check_badge = centered_icon_badge(
        'object-select-symbolic', 12, 20, 'appearance-choice-check'
    )
    check_icon = check_badge.get_center_widget()
    footer.append(check_badge)
    box.append(footer)
    btn.set_child(box)

    def _sync_selected(*_args):
        active = btn.get_active()
        if active:
            btn.add_css_class('is-selected')
            check_badge.add_css_class('is-selected')
            check_icon.set_opacity(1.0)
        else:
            btn.remove_css_class('is-selected')
            check_badge.remove_css_class('is-selected')
            check_icon.set_opacity(0.0)

    btn.connect('notify::active', _sync_selected)
    _sync_selected()
    return btn


def build_layout_preview_card(
    label: str,
    style_key: str,
    position_getter,
    draw_preview_fn,
) -> tuple[Gtk.Button, Gtk.DrawingArea, object]:
    """Create a clickable layout card with a live mini taskbar preview and check badge."""
    btn = Gtk.Button(hexpand=True)
    btn.add_css_class('flat')
    btn.add_css_class('appearance-choice-card')

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)

    preview_frame = Gtk.Frame()
    preview_frame.add_css_class('appearance-mini-preview-frame')
    preview_frame.set_overflow(Gtk.Overflow.HIDDEN)
    preview = Gtk.DrawingArea()
    preview.set_content_height(56)
    preview.set_hexpand(True)

    def _draw(area, cr, w, h):
        pos = 'bottom' if style_key == 'gnome' else position_getter()
        draw_preview_fn(area, cr, w, h, style_key, pos)

    preview.set_draw_func(_draw)
    preview_frame.set_child(preview)
    box.append(preview_frame)

    footer = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=8,
        valign=Gtk.Align.CENTER,
    )
    title_lbl = Gtk.Label(label=label, xalign=0, hexpand=True)
    title_lbl.add_css_class('appearance-choice-title')
    footer.append(title_lbl)

    check_badge = centered_icon_badge(
        'object-select-symbolic', 12, 20, 'appearance-choice-check'
    )
    check_icon = check_badge.get_center_widget()
    footer.append(check_badge)
    box.append(footer)
    btn.set_child(box)

    def set_selected(selected: bool) -> None:
        if selected:
            btn.add_css_class('suggested-action')
            btn.add_css_class('is-selected')
            check_badge.add_css_class('is-selected')
            check_icon.set_opacity(1.0)
        else:
            btn.remove_css_class('suggested-action')
            btn.remove_css_class('is-selected')
            check_badge.remove_css_class('is-selected')
            check_icon.set_opacity(0.0)

    set_selected(False)
    return btn, preview, set_selected


def _hex_to_rgb_floats(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip('#')
    return (
        int(h[0:2], 16) / 255.0,
        int(h[2:4], 16) / 255.0,
        int(h[4:6], 16) / 255.0,
    )


def build_accent_color_dots(
    *, translator, on_select
) -> tuple[Gtk.Box, dict[str, Gtk.ToggleButton]]:
    """Create the 9-color circular GNOME/AnduinOS accent swatch row.

    Colors are painted directly via Cairo inside each button's Gtk.DrawingArea
    so all 9 swatches remain vivid, distinguishable, and usable even with zero
    application CSS (Glass Card v1.3 graceful-degradation rule).
    """
    row = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=6,
        valign=Gtk.Align.CENTER,
        halign=Gtk.Align.END,
    )
    buttons: dict[str, Gtk.ToggleButton] = {}
    first: Gtk.ToggleButton | None = None
    for key, label, hex_color in ACCENT_COLORS:
        rgb = _hex_to_rgb_floats(hex_color)
        btn = Gtk.ToggleButton()
        btn.add_css_class('flat')
        btn.add_css_class('circular')
        btn.add_css_class('appearance-accent-dot')
        btn.set_valign(Gtk.Align.CENTER)
        btn.set_halign(Gtk.Align.CENTER)
        localized_label = translator(label)
        btn.set_tooltip_text(localized_label)
        btn.update_property([Gtk.AccessibleProperty.LABEL], [localized_label])

        swatch = Gtk.DrawingArea()
        swatch.set_content_width(26)
        swatch.set_content_height(26)

        def _draw_swatch(_area, cr, w, h, color_rgb=rgb, button=btn):
            cx = w / 2.0
            cy = h / 2.0
            radius = min(w, h) / 2.0 - 2.0
            if radius <= 1.0:
                return
            active = button.get_active()
            # Filled accent circle
            cr.arc(cx, cy, radius, 0.0, 2.0 * math.pi)
            cr.set_source_rgb(*color_rgb)
            cr.fill()
            # Subtle inner rim for contrast on both light and dark surfaces
            cr.arc(cx, cy, radius - 0.5, 0.0, 2.0 * math.pi)
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.16)
            cr.set_line_width(1.0)
            cr.stroke()
            if active:
                # Crisp white selection ring + checkmark
                cr.arc(cx, cy, radius + 0.75, 0.0, 2.0 * math.pi)
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.94)
                cr.set_line_width(1.8)
                cr.stroke()
                cr.set_source_rgb(1.0, 1.0, 1.0)
                cr.set_line_width(2.0)
                cr.set_line_cap(1)   # CAIRO_LINE_CAP_ROUND
                cr.set_line_join(1)  # CAIRO_LINE_JOIN_ROUND
                cr.move_to(cx - 4.2, cy + 0.3)
                cr.line_to(cx - 1.2, cy + 3.3)
                cr.line_to(cx + 4.5, cy - 3.2)
                cr.stroke()

        swatch.set_draw_func(_draw_swatch)
        btn.set_child(swatch)

        if first is None:
            first = btn
        else:
            btn.set_group(first)

        def _sync_dot(button, _pspec=None, area=swatch):
            active = button.get_active()
            if active:
                button.add_css_class('is-selected')
            else:
                button.remove_css_class('is-selected')
            area.queue_draw()

        btn.connect('notify::active', _sync_dot)
        btn.connect('toggled', lambda b, k=key: on_select(b, k))
        row.append(btn)
        buttons[key] = btn
    return row, buttons


APPEARANCE_CSS = """
.appearance-window {
  --app-accent: #3584e4;
  --accent-bg-color: #3584e4;
  --accent-color: #62a0ea;
}
.appearance-window.appearance-light {
  --accent-color: #1c71d8;
}

/* Explicit per-accent overrides synced from org.gnome.desktop.interface accent-color
   so Ubuntu's orange Libadwaita fallback never bleeds in, while clicking any dot
   immediately recolors the entire window live. */
.appearance-window.appearance-accent-blue   { --app-accent: #3584e4; --accent-bg-color: #3584e4; --accent-color: #62a0ea; }
.appearance-window.appearance-accent-teal   { --app-accent: #2190a4; --accent-bg-color: #2190a4; --accent-color: #4db8cc; }
.appearance-window.appearance-accent-green  { --app-accent: #3a944a; --accent-bg-color: #3a944a; --accent-color: #5bc26e; }
.appearance-window.appearance-accent-yellow { --app-accent: #c88800; --accent-bg-color: #c88800; --accent-color: #e6ac2e; }
.appearance-window.appearance-accent-orange { --app-accent: #ed5b00; --accent-bg-color: #ed5b00; --accent-color: #ff8533; }
.appearance-window.appearance-accent-red    { --app-accent: #e62d42; --accent-bg-color: #e62d42; --accent-color: #f66151; }
.appearance-window.appearance-accent-pink   { --app-accent: #d56199; --accent-bg-color: #d56199; --accent-color: #ec8ab8; }
.appearance-window.appearance-accent-purple { --app-accent: #9141ac; --accent-bg-color: #9141ac; --accent-color: #c061cb; }
.appearance-window.appearance-accent-slate  { --app-accent: #6f8396; --accent-bg-color: #6f8396; --accent-color: #96aabf; }

.appearance-window.appearance-light.appearance-accent-blue   { --accent-color: #1c71d8; }
.appearance-window.appearance-light.appearance-accent-teal   { --accent-color: #167283; }
.appearance-window.appearance-light.appearance-accent-green  { --accent-color: #2b7a3a; }
.appearance-window.appearance-light.appearance-accent-yellow { --accent-color: #9e6b00; }
.appearance-window.appearance-light.appearance-accent-orange { --accent-color: #c64600; }
.appearance-window.appearance-light.appearance-accent-red    { --accent-color: #c01c28; }
.appearance-window.appearance-light.appearance-accent-pink   { --accent-color: #b43f78; }
.appearance-window.appearance-light.appearance-accent-purple { --accent-color: #772e90; }
.appearance-window.appearance-light.appearance-accent-slate  { --accent-color: #4f6375; }

/* Direction A: Ultra-restrained Sapphire-Slate family velvet for daily settings */
.appearance-window {
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
.appearance-window.appearance-dark {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #3d69a1 22%, transparent) 0%, transparent 54%),
    linear-gradient(45deg, color-mix(in srgb, #0b1019 46%, transparent) 0%, transparent 60%),
    linear-gradient(155deg, #182334 0%, #121a28 56%, #0f1521 100%);
  /* Glass Card Tier 1 (Airy): visual & welcome apps */
  --sidebar-bg-color: rgb(0 0 0 / 24%);
  --sidebar-backdrop-color: rgb(0 0 0 / 20%);
  --sidebar-shade-color: rgb(0 0 0 / 18%);
  --sidebar-border-color: rgb(255 255 255 / 7%);
  --popover-bg-color: oklch(22% 0.024 255);
  /* Shared Glass Card Surface Tokens (Dark) */
  --app-surface: rgb(255 255 255 / 5%);
  --app-surface-hover: rgb(255 255 255 / 9%);
  --app-surface-border: rgb(255 255 255 / 9%);
  --app-surface-glint: inset 0 1px 0 rgb(255 255 255 / 18%);
  --app-active-bg: color-mix(in srgb, var(--accent-bg-color) 22%, rgb(255 255 255 / 4%));
  --app-active-border: color-mix(in srgb, var(--accent-color) 32%, transparent);
}
.appearance-window.appearance-light {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #bfd6f6 20%, transparent) 0%, transparent 54%),
    linear-gradient(155deg, #eef2f8 0%, #f5f7fb 100%);
  /* Glass Card Tier 1 (Airy): visual & welcome apps */
  --sidebar-bg-color: rgb(15 23 42 / 4%);
  --sidebar-backdrop-color: rgb(15 23 42 / 3%);
  --sidebar-shade-color: rgb(15 23 42 / 6%);
  --sidebar-border-color: rgb(15 23 42 / 8%);
  --popover-bg-color: oklch(99% 0.005 255);
  /* Shared Glass Card Surface Tokens (Light) */
  --app-surface: rgb(255 255 255 / 78%);
  --app-surface-hover: rgb(255 255 255 / 94%);
  --app-surface-border: rgb(15 23 42 / 8%);
  --app-surface-glint: 0 1px 3px rgb(15 23 42 / 4%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --app-active-bg: color-mix(in srgb, var(--accent-bg-color) 13%, rgb(255 255 255 / 78%));
  --app-active-border: color-mix(in srgb, var(--accent-bg-color) 28%, transparent);
}

.appearance-window headerbar {
  background: transparent;
  box-shadow: none;
}

.appearance-sidebar {
  background-color: transparent;
}
.appearance-sidebar-controls {
  padding: 6px 0 2px 0;
  min-height: 36px;
}
.appearance-sidebar-title {
  font-size: 15.5px;
  font-weight: 800;
}
.appearance-sidebar-subtitle {
  font-size: 11.5px;
  opacity: 0.64;
}

/* Standard Gtk.ListBox (.navigation-sidebar) — native keyboard nav & zero-CSS selection */
list.appearance-nav-list {
  background-color: transparent;
  padding: 2px 0;
}
list.appearance-nav-list > row {
  border-radius: 12px;
  padding: 8px 10px;
  margin: 2px 0;
  border: 1px solid transparent;
  background-color: transparent;
  font-weight: 400;
}
list.appearance-nav-list > row:hover:not(:selected) {
  background-color: var(--app-surface);
}
list.appearance-nav-list > row:selected {
  background-color: var(--app-active-bg);
  border-color: var(--app-active-border);
}
.appearance-nav-icon {
  min-width: 30px;
  min-height: 30px;
  border-radius: 9px;
  background-color: alpha(@window_fg_color, 0.06);
  color: alpha(@window_fg_color, 0.68);
}
list.appearance-nav-list > row:selected .appearance-nav-icon {
  background-color: var(--app-accent);
  color: #ffffff;
}
.appearance-nav-title {
  font-size: 13.5px;
  font-weight: 700;
}
.appearance-sidebar-footer {
  font-size: 11.5px;
  opacity: 0.56;
}

/* Translucent velvet cards & PreferencesGroup lists */
.appearance-window .card,
.appearance-window preferencesgroup list.boxed-list {
  background-color: var(--app-surface);
  border: 1px solid var(--app-surface-border);
  box-shadow: var(--app-surface-glint);
}
.appearance-window preferencesgroup list.boxed-list > row {
  background-color: transparent;
}

/* Visual choice cards (Light/Dark + 2x2 Taskbar Layouts) */
button.appearance-choice-card,
button.appearance-choice-card.suggested-action {
  background-color: var(--app-surface);
  color: @window_fg_color;
  border: 1.5px solid var(--app-surface-border);
  border-radius: 14px;
  padding: 10px 11px 9px 11px;
  box-shadow: var(--app-surface-glint);
  transition: background-color 150ms ease, border-color 150ms ease;
}
button.appearance-choice-card:hover,
button.appearance-choice-card.suggested-action:hover {
  background-color: var(--app-surface-hover);
}
button.appearance-choice-card.is-selected,
button.appearance-choice-card.suggested-action.is-selected {
  background-color: var(--app-active-bg);
  border-color: var(--app-accent);
}
.appearance-choice-title {
  font-size: 13.5px;
  font-weight: 700;
}
.appearance-choice-check {
  min-width: 20px;
  min-height: 20px;
  border-radius: 999px;
  border: 1.5px solid alpha(@window_fg_color, 0.24);
  background-color: transparent;
  color: #ffffff;
}
.appearance-choice-check.is-selected {
  border-color: transparent;
  background-color: var(--app-accent);
  color: #ffffff;
}
.appearance-mini-preview-frame {
  border-radius: 8px;
  border: 1px solid alpha(@window_fg_color, 0.10);
}

/* Linked segmented controls (Position + inline Icon Theme) */
.appearance-segmented button {
  min-height: 34px;
  font-weight: 600;
}
.appearance-inline-segmented button {
  min-height: 0;
  padding: 5px 12px;
  font-size: 13px;
  font-weight: 600;
}
.appearance-gdm-placeholder {
  border-radius: 12px;
  background-color: var(--app-surface);
  border: 1px dashed var(--app-surface-border);
  padding: 22px 16px;
}

/* 9-color circular accent swatches (colors drawn natively via Cairo; CSS adds subtle hover) */
button.appearance-accent-dot {
  min-width: 28px;
  min-height: 28px;
  padding: 1px;
  border-radius: 999px;
  background: transparent;
  box-shadow: none;
  transition: transform 140ms ease;
}
button.appearance-accent-dot:hover {
  transform: scale(1.08);
  background: transparent;
}
button.appearance-accent-dot:checked {
  background: transparent;
}
"""

_STYLE_INSTALLED = False


def install_appearance_style(display: Gdk.Display | None = None) -> None:
    """Install the Appearance velvet CSS stylesheet once per display."""
    global _STYLE_INSTALLED
    if _STYLE_INSTALLED:
        return
    display = display or Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(APPEARANCE_CSS)
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    _STYLE_INSTALLED = True


_ACCENT_CSS_CLASSES = tuple(f'appearance-accent-{k}' for k, _, _ in ACCENT_COLORS)


def bind_appearance_window_theme(window: Gtk.Window) -> None:
    """Keep dark/light and accent classes in sync with Adw.StyleManager and GSettings."""
    from gi.repository import Gio

    install_appearance_style(window.get_display())
    window.add_css_class('appearance-window')
    manager = Adw.StyleManager.get_default()

    def _sync_dark(*_args):
        if manager.get_dark():
            window.add_css_class('appearance-dark')
            window.remove_css_class('appearance-light')
        else:
            window.add_css_class('appearance-light')
            window.remove_css_class('appearance-dark')

    _sync_dark()
    dark_handler = manager.connect('notify::dark', _sync_dark)

    accent_settings = None
    accent_handler = None
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup('org.gnome.desktop.interface', True) if source else None
    if schema is not None and schema.has_key('accent-color'):
        accent_settings = Gio.Settings.new('org.gnome.desktop.interface')

    def _sync_accent(*_args):
        accent = 'blue'
        if accent_settings is not None:
            try:
                val = accent_settings.get_string('accent-color')
                if val in FLUENT_ACCENT_SUFFIX:
                    accent = val
            except Exception:
                pass
        target = f'appearance-accent-{accent}'
        for cls in _ACCENT_CSS_CLASSES:
            if cls == target:
                window.add_css_class(cls)
            else:
                window.remove_css_class(cls)

    _sync_accent()
    if accent_settings is not None:
        accent_handler = accent_settings.connect('changed::accent-color', _sync_accent)

    def _on_destroy(_w):
        manager.disconnect(dark_handler)
        if accent_settings is not None and accent_handler is not None:
            accent_settings.disconnect(accent_handler)

    window.connect('destroy', _on_destroy)


def _load_brand_logo(svg_path: str | None) -> Gtk.Image:
    if svg_path and os.path.isfile(svg_path):
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(svg_path, 30, 30, True)
            img = Gtk.Image.new_from_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
            img.set_pixel_size(30)
            img.set_halign(Gtk.Align.CENTER)
            img.set_valign(Gtk.Align.CENTER)
            return img
        except Exception:
            pass
    img = Gtk.Image.new_from_icon_name('anduinos-appearance')
    img.set_pixel_size(30)
    return img


def build_sidebar_start_controls(sidebar: Gtk.Widget, css_class: str) -> tuple[Gtk.WindowHandle, Gtk.WindowControls]:
    """Host start-side window buttons at the top of an OverlaySplitView sidebar.

    Adw.OverlaySplitView automatically hides start-side title buttons on the
    content pane's Adw.HeaderBar while the sidebar is visible. Keeping a
    Gtk.WindowControls(side=START) here ensures switching GNOME window buttons
    to the left (e.g. ``close,minimize,maximize:``) shows real controls at the
    top-left corner while adding zero vertical space when buttons stay on the
    right.
    """
    handle = Gtk.WindowHandle(hexpand=True)
    handle.add_css_class(css_class)
    controls = Gtk.WindowControls(side=Gtk.PackType.START)
    controls.set_halign(Gtk.Align.START)
    controls.set_valign(Gtk.Align.CENTER)
    handle.set_child(controls)

    def _sync_visible(*_args) -> None:
        has_controls = not controls.get_empty()
        handle.set_visible(has_controls)
        if has_controls:
            sidebar.add_css_class('has-start-controls')
        else:
            sidebar.remove_css_class('has-start-controls')

    controls.connect('notify::empty', _sync_visible)
    _sync_visible()
    return handle, controls


class AppearanceSidebar(Gtk.Box):
    """Left 5-section navigation sidebar using standard Gtk.ListBox.navigation-sidebar."""

    def __init__(self, *, translator, on_select_section, logo_path: str | None = None):
        super().__init__(
            orientation=Gtk.Orientation.VERTICAL,
            width_request=236,
            margin_start=12,
            margin_end=12,
            margin_bottom=14,
        )
        self.add_css_class('appearance-sidebar')
        self._t = translator
        self._on_select = on_select_section
        self._syncing_selection = False
        self._rows: dict[str, Gtk.ListBoxRow] = {}

        self._start_controls_handle, self._start_controls = build_sidebar_start_controls(
            self, 'appearance-sidebar-controls'
        )
        self.append(self._start_controls_handle)

        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            valign=Gtk.Align.CENTER,
            margin_top=14,
            margin_bottom=12,
            margin_start=6,
            margin_end=6,
        )
        header.add_css_class('appearance-sidebar-header')
        header.append(_load_brand_logo(logo_path))

        brand_col = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=1,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )
        brand = Gtk.Label(label='AnduinOS', xalign=0, ellipsize=3)
        brand.add_css_class('heading')
        brand.add_css_class('appearance-sidebar-title')
        sub = Gtk.Label(label=self._t('Appearance Settings'), xalign=0, ellipsize=3)
        sub.add_css_class('dim-label')
        sub.add_css_class('caption')
        sub.add_css_class('appearance-sidebar-subtitle')
        brand_col.append(brand)
        brand_col.append(sub)
        header.append(brand_col)
        self.append(header)

        self._nav_list = Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.SINGLE,
            vexpand=True,
        )
        self._nav_list.add_css_class('navigation-sidebar')
        self._nav_list.add_css_class('appearance-nav-list')
        for section in NAV_SECTIONS:
            lb_row = Gtk.ListBoxRow()
            lb_row._section_key = section.key  # type: ignore[attr-defined]
            row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                valign=Gtk.Align.CENTER,
            )
            badge = centered_icon_badge(section.icon_name, 15, 30, 'appearance-nav-icon')
            title = Gtk.Label(label=self._t(section.title), xalign=0, hexpand=True, ellipsize=3)
            title.add_css_class('appearance-nav-title')
            row.append(badge)
            row.append(title)
            lb_row.set_child(row)
            self._nav_list.append(lb_row)
            self._rows[section.key] = lb_row
        self._nav_list.connect('row-selected', self._on_row_selected)
        self.append(self._nav_list)

        footer = Gtk.Label(
            label=read_os_pretty_name(),
            xalign=0,
            ellipsize=3,
            margin_top=10,
            margin_start=8,
            margin_end=8,
        )
        footer.add_css_class('dim-label')
        footer.add_css_class('caption')
        footer.add_css_class('appearance-sidebar-footer')
        self.append(footer)

    def _on_row_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._syncing_selection or row is None:
            return
        key = getattr(row, '_section_key', None)
        if key:
            self._on_select(key)

    def set_active(self, section_key: str) -> None:
        target = self._rows.get(section_key)
        if target is None or self._nav_list.get_selected_row() is target:
            return
        self._syncing_selection = True
        try:
            self._nav_list.select_row(target)
        finally:
            self._syncing_selection = False
