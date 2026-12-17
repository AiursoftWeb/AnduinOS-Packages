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
        key='style',
        title='Taskbar & Layout',
        icon_name='preferences-desktop-display-symbolic',
    ),
    NavSection(
        key='theme',
        title='Theme & Wallpaper',
        icon_name='preferences-desktop-wallpaper-symbolic',
    ),
    NavSection(
        key='widgets',
        title='Panel & Desktop',
        icon_name='application-x-addon-symbolic',
    ),
    NavSection(
        key='advanced',
        title='Backup & Advanced',
        icon_name='preferences-other-symbolic',
    ),
)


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


APPEARANCE_CSS = """
.appearance-window {
  --app-accent: #3584e4;
  --accent-bg-color: #3584e4;
  --accent-color: #62a0ea;
}
.appearance-window.appearance-light {
  --accent-color: #1c71d8;
}

/* Direction A: Ultra-restrained Sapphire-Slate family velvet for daily settings */
.appearance-window.appearance-dark {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #3d69a1 22%, transparent) 0%, transparent 54%),
    linear-gradient(45deg, color-mix(in srgb, #0b1019 46%, transparent) 0%, transparent 60%),
    linear-gradient(155deg, #182334 0%, #121a28 56%, #0f1521 100%);
  --app-sidebar-bg: rgba(8, 12, 20, 0.56);
  --app-sidebar-border: rgba(255, 255, 255, 0.08);
  --app-surface: rgba(255, 255, 255, 0.05);
  --app-surface-hover: rgba(255, 255, 255, 0.09);
  --app-surface-border: rgba(255, 255, 255, 0.095);
  --app-active-bg: color-mix(in srgb, #3584e4 20%, rgba(255, 255, 255, 0.03));
}
.appearance-window.appearance-light {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #bfd6f6 20%, transparent) 0%, transparent 54%),
    linear-gradient(155deg, #eef2f8 0%, #f5f7fb 100%);
  --app-sidebar-bg: rgba(255, 255, 255, 0.76);
  --app-sidebar-border: rgba(15, 23, 42, 0.08);
  --app-surface: rgba(255, 255, 255, 0.80);
  --app-surface-hover: rgba(255, 255, 255, 0.96);
  --app-surface-border: rgba(15, 23, 42, 0.09);
  --app-active-bg: color-mix(in srgb, #3584e4 12%, rgba(255, 255, 255, 0.76));
}

.appearance-window headerbar {
  background: transparent;
  box-shadow: none;
}

.appearance-sidebar {
  background-color: var(--app-sidebar-bg);
  border-right: 1px solid var(--app-sidebar-border);
  padding: 16px 12px 14px 12px;
}
.appearance-sidebar-header {
  padding: 4px 8px 14px 8px;
}
.appearance-sidebar-title {
  font-size: 15.5px;
  font-weight: 800;
}
.appearance-sidebar-subtitle {
  font-size: 11.5px;
  opacity: 0.64;
}

button.appearance-nav-row {
  border-radius: 12px;
  padding: 9px 10px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  font-weight: 400;
}
button.appearance-nav-row:hover {
  background-color: var(--app-surface);
}
button.appearance-nav-row.is-active {
  background-color: var(--app-active-bg);
  border-color: color-mix(in srgb, var(--accent-color) 28%, transparent);
}
.appearance-nav-icon {
  min-width: 30px;
  min-height: 30px;
  border-radius: 9px;
  background-color: alpha(@window_fg_color, 0.06);
  color: alpha(@window_fg_color, 0.68);
}
.appearance-nav-icon.is-active {
  background-color: var(--app-accent);
  color: #ffffff;
}
.appearance-nav-title {
  font-size: 13.5px;
  font-weight: 700;
}
.appearance-sidebar-footer {
  padding: 10px 10px 2px 10px;
  font-size: 11.5px;
  opacity: 0.56;
}

/* Translucent velvet cards & PreferencesGroup lists */
.appearance-window .card,
.appearance-window preferencesgroup list.boxed-list {
  background-color: var(--app-surface);
  border: 1px solid var(--app-surface-border);
  box-shadow: none;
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
  box-shadow: none;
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


def bind_appearance_window_theme(window: Gtk.Window) -> None:
    """Keep appearance-dark / appearance-light classes in sync with Adw.StyleManager."""
    install_appearance_style(window.get_display())
    window.add_css_class('appearance-window')
    manager = Adw.StyleManager.get_default()

    def _sync(*_args):
        if manager.get_dark():
            window.add_css_class('appearance-dark')
            window.remove_css_class('appearance-light')
        else:
            window.add_css_class('appearance-light')
            window.remove_css_class('appearance-dark')

    _sync()
    handler_id = manager.connect('notify::dark', _sync)
    window.connect('destroy', lambda _w: manager.disconnect(handler_id))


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


class AppearanceSidebar(Gtk.Box):
    """Left 4-section navigation sidebar for AnduinOS Appearance."""

    def __init__(self, *, translator, on_select_section, logo_path: str | None = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, width_request=236)
        self.add_css_class('appearance-sidebar')
        self._t = translator
        self._on_select = on_select_section
        self._rows: dict[str, tuple[Gtk.Button, Gtk.CenterBox]] = {}

        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            valign=Gtk.Align.CENTER,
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
        brand.add_css_class('appearance-sidebar-title')
        sub = Gtk.Label(label=self._t('Appearance Settings'), xalign=0, ellipsize=3)
        sub.add_css_class('appearance-sidebar-subtitle')
        brand_col.append(brand)
        brand_col.append(sub)
        header.append(brand_col)
        self.append(header)

        nav_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            vexpand=True,
        )
        for section in NAV_SECTIONS:
            btn = Gtk.Button(hexpand=True)
            btn.add_css_class('flat')
            btn.add_css_class('appearance-nav-row')
            btn.connect('clicked', lambda _b, key=section.key: self._on_select(key))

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
            btn.set_child(row)
            nav_box.append(btn)
            self._rows[section.key] = (btn, badge)
        self.append(nav_box)

        footer = Gtk.Label(label=read_os_pretty_name(), xalign=0, ellipsize=3)
        footer.add_css_class('appearance-sidebar-footer')
        self.append(footer)

    def set_active(self, section_key: str) -> None:
        for key, (btn, badge) in self._rows.items():
            if key == section_key:
                btn.add_css_class('is-active')
                badge.add_css_class('is-active')
            else:
                btn.remove_css_class('is-active')
                badge.remove_css_class('is-active')
