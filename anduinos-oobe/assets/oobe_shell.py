"""Velvet shell, 6-stage sidebar, and Pro visual theming for AnduinOS OOBE."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GdkPixbuf, Gtk
import math


@dataclass(frozen=True)
class OobeStage:
    key: str
    title: str
    icon_name: str
    page_names: tuple[str, ...]


OOBE_STAGES: tuple[OobeStage, ...] = (
    OobeStage(
        key='welcome',
        title='Welcome & Network',
        icon_name='go-home-symbolic',
        page_names=('welcome', 'network'),
    ),
    OobeStage(
        key='system',
        title='Appearance & System',
        icon_name='preferences-desktop-appearance-symbolic',
        page_names=('appearance', 'security'),
    ),
    OobeStage(
        key='compat',
        title='Drivers & Compatibility',
        icon_name='applications-system-symbolic',
        page_names=('drivers', 'sources', 'sandbox'),
    ),
    OobeStage(
        key='tools',
        title='Productivity & Tools',
        icon_name='view-app-grid-symbolic',
        page_names=('shortcuts', 'apps', 'agents'),
    ),
    OobeStage(
        key='community',
        title='Privacy & Community',
        icon_name='security-high-symbolic',
        page_names=('privacy', 'support'),
    ),
    OobeStage(
        key='finish',
        title='All Set',
        icon_name='object-select-symbolic',
        page_names=('finish',),
    ),
)

_STAGE_CLASS_NAMES = tuple(f'oobe-stage-{idx}' for idx in range(len(OOBE_STAGES)))


def stage_index_for_page_name(page_name: str | None) -> int | None:
    if not page_name:
        return None
    for index, stage in enumerate(OOBE_STAGES):
        if page_name in stage.page_names:
            return index
    return None


_STANDARD_EDITION_OVERRIDES = frozenset({'standard', 'community'})


def is_forced_standard_edition() -> bool:
    """Return True when ANDUINOS_FORCE_EDITION explicitly requests Standard/Community UI."""
    value = os.environ.get('ANDUINOS_FORCE_EDITION', '').strip().lower()
    return value in _STANDARD_EDITION_OVERRIDES


def detect_pro_edition() -> bool:
    """Detect whether the local system has AnduinOS 2 Pro entitlement/edition."""
    if is_forced_standard_edition():
        return False
    try:
        from anduinos_license.state import read_system_license
    except ModuleNotFoundError:
        about_src = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__), '..', '..', 'anduinos-about', 'src'
            )
        )
        if os.path.isdir(about_src) and about_src not in sys.path:
            sys.path.insert(0, about_src)
        try:
            from anduinos_license.state import read_system_license
        except Exception:
            return False
    except Exception:
        return False

    try:
        status = read_system_license()
        return bool(
            getattr(status, 'is_pro_edition', False)
            or getattr(status, 'licensed', False)
        )
    except Exception:
        return False


def fixed_svg_image(path: str | Path, size: int) -> Gtk.Image:
    """Load an SVG at an exact pixel size without aspect distortion."""
    pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
    image = Gtk.Image.new_from_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
    image.set_pixel_size(size)
    image.set_halign(Gtk.Align.CENTER)
    image.set_valign(Gtk.Align.CENTER)
    return image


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
    # Rounded desktop wallpaper canvas
    cr.save()
    _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 8.0)
    cr.clip()

    # Wallpaper gradient
    if is_dark:
        cr.set_source_rgb(0.08, 0.13, 0.22)
    else:
        cr.set_source_rgb(0.87, 0.91, 0.97)
    cr.paint()

    # Soft top-right highlight
    if is_dark:
        cr.set_source_rgba(0.24, 0.44, 0.72, 0.26)
    else:
        cr.set_source_rgba(0.56, 0.75, 0.96, 0.30)
    cr.arc(w * 0.85, h * 0.12, max(w, h) * 0.48, 0.0, 2.0 * math.pi)
    cr.fill()

    # Miniature application window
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

    # Window title accent pill + two skeleton content bars
    bar_x = wx + 10
    accent_w = max(24.0, ww * 0.28)
    _rounded_rect(cr, bar_x, wy + 8, accent_w, 4.5, 2.2)
    if is_dark:
        cr.set_source_rgb(0.38, 0.63, 0.92)
    else:
        cr.set_source_rgb(0.21, 0.52, 0.89)
    cr.fill()

    # Three tiny right-aligned window controls
    for idx in range(3):
        cx = wx + ww - 10 - idx * 6.5
        cy = wy + 10.2
        cr.arc(cx, cy, 1.7, 0.0, 2.0 * math.pi)
        if is_dark:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.24)
        else:
            cr.set_source_rgba(0.12, 0.18, 0.30, 0.20)
        cr.fill()

    # Content skeleton lines
    _rounded_rect(cr, bar_x, wy + 18, ww * 0.54, 4.0, 2.0)
    if is_dark:
        cr.set_source_rgba(0.76, 0.84, 0.95, 0.24)
    else:
        cr.set_source_rgba(0.20, 0.28, 0.42, 0.20)
    cr.fill()

    _rounded_rect(cr, bar_x, wy + 26, ww * 0.36, 3.8, 1.9)
    if is_dark:
        cr.set_source_rgba(0.76, 0.84, 0.95, 0.14)
    else:
        cr.set_source_rgba(0.20, 0.28, 0.42, 0.12)
    cr.fill()

    # Bottom miniature taskbar strip
    tb_h = 11.0
    tb_y = h - tb_h
    cr.rectangle(0.0, tb_y, w, tb_h)
    if is_dark:
        cr.set_source_rgba(0.05, 0.07, 0.12, 0.90)
    else:
        cr.set_source_rgba(0.97, 0.98, 1.0, 0.90)
    cr.fill()

    # Centered miniature taskbar icons
    dot_colors = (
        (0.21, 0.52, 0.89),
        (0.90, 0.42, 0.24),
        (0.20, 0.72, 0.48),
        (0.90, 0.68, 0.16),
    )
    dot_size = 5.0
    dot_gap = 4.0
    total_w = len(dot_colors) * dot_size + (len(dot_colors) - 1) * dot_gap
    start_x = (w - total_w) / 2.0
    dot_y = tb_y + (tb_h - dot_size) / 2.0
    for idx, rgb in enumerate(dot_colors):
        _rounded_rect(cr, start_x + idx * (dot_size + dot_gap), dot_y, dot_size, dot_size, 1.3)
        cr.set_source_rgb(*rgb)
        cr.fill()

    cr.restore()

    # Subtle outer hairline border on the preview canvas
    _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 8.0)
    if is_dark:
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.11)
    else:
        cr.set_source_rgba(0.08, 0.14, 0.26, 0.12)
    cr.set_line_width(1.0)
    cr.stroke()


def build_theme_preview_card(label: str, *, is_dark: bool) -> Gtk.ToggleButton:
    """Create a sleek Light/Dark selector card with a miniature desktop preview."""
    btn = Gtk.ToggleButton(hexpand=True)
    btn.add_css_class('flat')
    btn.add_css_class('oobe-theme-card')

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

    preview = Gtk.DrawingArea()
    preview.set_content_height(56)
    preview.set_hexpand(True)
    preview.set_draw_func(_draw_theme_mini_desktop, is_dark)
    box.append(preview)

    footer = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=8,
        valign=Gtk.Align.CENTER,
    )
    title_lbl = Gtk.Label(label=label, xalign=0, hexpand=True)
    title_lbl.add_css_class('oobe-theme-card-title')
    footer.append(title_lbl)

    check_badge = centered_icon_badge(
        'object-select-symbolic', 12, 20, 'oobe-theme-check'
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


OOBE_CSS = """
.oobe-window {
  --oobe-accent: var(--accent-bg-color);
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
.oobe-window.oobe-dark {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #4472ad 34%, transparent) 0%, transparent 56%),
    linear-gradient(40deg, color-mix(in srgb, #0b111c 56%, transparent) 0%, transparent 62%),
    linear-gradient(155deg, #1b2a42 0%, #131e30 56%, #0e1624 100%);
  /* Glass Card Tier 1 (Airy): standard welcome wizard */
  --sidebar-bg-color: rgb(0 0 0 / 24%);
  --sidebar-backdrop-color: rgb(0 0 0 / 20%);
  --sidebar-shade-color: rgb(0 0 0 / 18%);
  --sidebar-border-color: rgb(255 255 255 / 7%);
  /* Shared Glass Card Surface Tokens (Dark) */
  --oobe-surface: rgb(255 255 255 / 5%);
  --oobe-surface-hover: rgb(255 255 255 / 9%);
  --oobe-surface-border: rgb(255 255 255 / 9%);
  --oobe-surface-glint: inset 0 1px 0 rgb(255 255 255 / 18%);
  --oobe-active-bg: color-mix(in srgb, var(--accent-bg-color) 22%, rgb(255 255 255 / 4%));
  --oobe-active-border: color-mix(in srgb, var(--accent-color) 32%, transparent);
  --oobe-done-bg: rgba(46, 194, 126, 0.16);
  --oobe-done-fg: #57e389;
}
.oobe-window.oobe-light {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #b8d2f4 24%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #edf2f9 0%, #f4f6fa 100%);
  /* Glass Card Tier 1 (Airy): standard welcome wizard */
  --sidebar-bg-color: rgb(15 23 42 / 4%);
  --sidebar-backdrop-color: rgb(15 23 42 / 3%);
  --sidebar-shade-color: rgb(15 23 42 / 6%);
  --sidebar-border-color: rgb(15 23 42 / 8%);
  /* Shared Glass Card Surface Tokens (Light) */
  --oobe-surface: rgb(255 255 255 / 78%);
  --oobe-surface-hover: rgb(255 255 255 / 94%);
  --oobe-surface-border: rgb(15 23 42 / 8%);
  --oobe-surface-glint: 0 1px 3px rgb(15 23 42 / 4%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --oobe-active-bg: color-mix(in srgb, var(--accent-bg-color) 13%, rgb(255 255 255 / 78%));
  --oobe-active-border: color-mix(in srgb, var(--accent-bg-color) 28%, transparent);
  --oobe-done-bg: rgba(38, 162, 105, 0.14);
  --oobe-done-fg: #1b8a57;
}

/* Subtle cool sapphire-slate stage shifts (Standard dark) */
.oobe-window.oobe-dark.oobe-stage-1 {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #3c7ca3 34%, transparent) 0%, transparent 56%),
    linear-gradient(40deg, color-mix(in srgb, #0a141c 56%, transparent) 0%, transparent 62%),
    linear-gradient(155deg, #182e3f 0%, #11212f 56%, #0d1722 100%);
}
.oobe-window.oobe-dark.oobe-stage-2 {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #3f76a8 34%, transparent) 0%, transparent 56%),
    linear-gradient(40deg, color-mix(in srgb, #0b131d 56%, transparent) 0%, transparent 62%),
    linear-gradient(155deg, #192b40 0%, #122030 56%, #0d1723 100%);
}
.oobe-window.oobe-dark.oobe-stage-3 {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #4d6fa6 34%, transparent) 0%, transparent 56%),
    linear-gradient(40deg, color-mix(in srgb, #0d111c 56%, transparent) 0%, transparent 62%),
    linear-gradient(155deg, #1d2942 0%, #141d31 56%, #0f1625 100%);
}
.oobe-window.oobe-dark.oobe-stage-4 {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #3b7a99 34%, transparent) 0%, transparent 56%),
    linear-gradient(40deg, color-mix(in srgb, #0a141a 56%, transparent) 0%, transparent 62%),
    linear-gradient(155deg, #172d3c 0%, #11202c 56%, #0c1720 100%);
}
.oobe-window.oobe-dark.oobe-stage-5 {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #3a7c8c 34%, transparent) 0%, transparent 56%),
    linear-gradient(40deg, color-mix(in srgb, #0a1519 56%, transparent) 0%, transparent 62%),
    linear-gradient(155deg, #172f38 0%, #11222a 56%, #0c181f 100%);
}

/* AnduinOS 2 Pro edition: Obsidian velvet + restrained champagne-gold accent */
.oobe-window.oobe-pro.oobe-dark {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 28%, color-mix(in srgb, #c8a252 13%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #446292 28%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #171d2a 0%, #111621 56%, #0c1018 100%);
  /* Glass Card Tier 3 (Obsidian): black-gold Pro edition */
  --sidebar-bg-color: rgb(0 0 0 / 64%);
  --sidebar-backdrop-color: rgb(0 0 0 / 56%);
  --sidebar-shade-color: rgb(0 0 0 / 34%);
  --sidebar-border-color: rgba(212, 178, 106, 0.16);
  --oobe-surface-glint: inset 0 1px 0 rgb(255 255 255 / 25%);
  --oobe-active-bg: color-mix(in srgb, #c8a252 14%, rgba(255, 255, 255, 0.04));
}
.oobe-window.oobe-pro.oobe-light {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 26%, color-mix(in srgb, #d4b26a 15%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #cbd6e8 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #f3f1ec 0%, #f6f6f8 100%);
  /* Glass Card Tier 3 (Obsidian Light): black-gold Pro edition */
  --sidebar-bg-color: rgb(255 255 255 / 74%);
  --sidebar-backdrop-color: rgb(255 255 255 / 66%);
  --sidebar-shade-color: rgb(0 0 0 / 6%);
  --sidebar-border-color: rgba(154, 117, 42, 0.16);
  --oobe-surface-glint: 0 1px 3px rgb(15 23 42 / 14%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --oobe-active-bg: color-mix(in srgb, #c8a252 14%, rgba(255, 255, 255, 0.72));
}

.oobe-window headerbar {
  background: transparent;
  box-shadow: none;
}

.oobe-sidebar {
  background-color: transparent;
}
.oobe-sidebar-controls {
  padding: 6px 0 2px 0;
  min-height: 36px;
}
.oobe-sidebar-title {
  font-size: 15.5px;
  font-weight: 800;
}
.oobe-sidebar-subtitle {
  font-size: 11.5px;
  opacity: 0.62;
}
.oobe-pro-tag {
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 0.06em;
  padding: 2px 7px;
  border-radius: 999px;
  background-color: rgba(212, 178, 106, 0.18);
  border: 1px solid rgba(212, 178, 106, 0.44);
  color: #e9cf93;
}
.oobe-light .oobe-pro-tag {
  background-color: rgba(176, 132, 42, 0.14);
  border-color: rgba(154, 117, 42, 0.42);
  color: #7c5b16;
}

button.oobe-step-row {
  border-radius: 12px;
  padding: 9px 10px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  font-weight: 400;
}
button.oobe-step-row:hover:not(:disabled) {
  background-color: var(--oobe-surface);
}
button.oobe-step-row.is-active {
  background-color: var(--oobe-active-bg);
  border-color: var(--oobe-active-border);
}
.oobe-pro button.oobe-step-row.is-active {
  border-color: rgba(212, 178, 106, 0.34);
}
button.oobe-step-row:disabled {
  filter: none;
  opacity: 1.0;
}

.oobe-step-icon {
  min-width: 30px;
  min-height: 30px;
  border-radius: 9px;
  background-color: alpha(@window_fg_color, 0.06);
  color: alpha(@window_fg_color, 0.52);
}
.oobe-step-icon.is-done {
  background-color: var(--oobe-done-bg);
  color: var(--oobe-done-fg);
}
.oobe-step-icon.is-active {
  background-color: var(--oobe-accent);
  color: #ffffff;
}
.oobe-pro .oobe-step-icon.is-active {
  background-color: #c8a252;
  color: #11151d;
}
.oobe-step-title {
  font-size: 13.5px;
  font-weight: 700;
}
.oobe-step-title.is-upcoming {
  font-weight: 600;
  opacity: 0.68;
}
.oobe-step-summary {
  font-size: 11.5px;
  opacity: 0.68;
}
.oobe-sidebar-footer {
  font-size: 11.5px;
  opacity: 0.58;
}

/* Pro welcome & CTA accents */
.oobe-pro-edition-line {
  font-size: 14px;
  font-weight: 700;
  color: #e9cf93;
  letter-spacing: 0.04em;
}
.oobe-light .oobe-pro-edition-line {
  color: #8a6418;
}
button.oobe-pro-cta {
  background-color: #d4b26a;
  color: #11151d;
}
button.oobe-pro-cta:hover {
  background-color: #dfc17f;
}
.oobe-light button.oobe-pro-cta {
  background-color: #9e7523;
  color: #ffffff;
}
.oobe-light button.oobe-pro-cta:hover {
  background-color: #896319;
}

/* Bottom bar & navigation pills (outer wrapper carries full-width hairline;
   inner Gtk.CenterBox carries native GTK margins for zero-CSS safety) */
.oobe-bottom-bar {
  border-top: 1px solid alpha(@window_fg_color, 0.06);
}
button.oobe-nav-pill {
  border-radius: 999px;
  min-height: 40px;
  padding: 0 24px;
  font-weight: 700;
}
button.oobe-nav-secondary {
  background-color: rgb(255 255 255 / 86%);
  border: 1px solid rgb(15 23 42 / 12%);
}
button.oobe-nav-secondary:hover {
  background-color: var(--oobe-surface-hover);
}
.oobe-dark button.oobe-nav-secondary {
  background-color: rgb(255 255 255 / 8%);
  border-color: rgb(255 255 255 / 16%);
}
.oobe-dark button.oobe-nav-secondary:hover {
  background-color: rgb(255 255 255 / 14%);
  border-color: rgb(255 255 255 / 24%);
}

/* Translucent velvet cards & surfaces inside pages */
.oobe-window .card,
.oobe-window preferencesgroup list.boxed-list {
  background-color: var(--oobe-surface);
  border: 1px solid var(--oobe-surface-border);
  box-shadow: var(--oobe-surface-glint);
}
.oobe-window preferencesgroup list.boxed-list > row {
  background-color: transparent;
}
.oobe-window flowboxchild.card {
  border-radius: 14px;
  transition: background-color 150ms ease, border-color 150ms ease;
}
.oobe-window flowboxchild.card:hover {
  background-color: var(--oobe-surface-hover);
  border-color: color-mix(in srgb, var(--accent-color) 36%, transparent);
}

.oobe-privacy-card {
  background-color: var(--oobe-surface);
  border: 1px solid var(--oobe-surface-border);
  box-shadow: var(--oobe-surface-glint);
  border-radius: 14px;
  padding: 16px 20px;
}
.oobe-privacy-check {
  color: var(--oobe-done-fg);
}
menubutton.oobe-info-btn > button {
  color: #62a0ea;
  background-color: rgba(98, 160, 234, 0.14);
}
menubutton.oobe-info-btn > button:hover {
  background-color: rgba(98, 160, 234, 0.24);
}
.oobe-light menubutton.oobe-info-btn > button {
  color: #1c71d8;
  background-color: rgba(28, 113, 216, 0.12);
}
.oobe-light menubutton.oobe-info-btn > button:hover {
  background-color: rgba(28, 113, 216, 0.22);
}

.oobe-complete-badge {
  min-width: 30px;
  min-height: 30px;
  border-radius: 999px;
  background-color: #26a269;
  color: #ffffff;
  border: 3px solid #13222b;
}
.oobe-light .oobe-complete-badge {
  border-color: #edf2f9;
}
.oobe-rating-card {
  background-color: var(--oobe-surface);
  border: 1px solid var(--oobe-surface-border);
  box-shadow: var(--oobe-surface-glint);
  border-radius: 14px;
  padding: 14px 22px;
}

/* Custom Light/Dark miniature desktop selector cards */
button.oobe-theme-card {
  background-color: var(--oobe-surface);
  border: 1.5px solid var(--oobe-surface-border);
  border-radius: 14px;
  padding: 10px 12px 9px 12px;
  box-shadow: var(--oobe-surface-glint);
  transition: background-color 150ms ease, border-color 150ms ease;
}
button.oobe-theme-card:hover {
  background-color: var(--oobe-surface-hover);
}
button.oobe-theme-card.is-selected {
  background-color: var(--oobe-active-bg);
  border-color: var(--oobe-accent);
}
.oobe-pro button.oobe-theme-card.is-selected {
  border-color: #c8a252;
}
.oobe-theme-card-title {
  font-size: 13.5px;
  font-weight: 700;
}
.oobe-theme-check {
  min-width: 20px;
  min-height: 20px;
  border-radius: 999px;
  border: 1.5px solid alpha(@window_fg_color, 0.24);
  background-color: transparent;
  color: #ffffff;
}
.oobe-theme-check.is-selected {
  border-color: transparent;
  background-color: var(--oobe-accent);
  color: #ffffff;
}
.oobe-pro .oobe-theme-check.is-selected {
  background-color: #c8a252;
  color: #11151d;
}
"""

_STYLE_INSTALLED = False


def install_oobe_style(display: Gdk.Display | None = None) -> None:
    """Install the OOBE velvet CSS stylesheet once per display."""
    global _STYLE_INSTALLED
    if _STYLE_INSTALLED:
        return
    display = display or Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(OOBE_CSS)
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    _STYLE_INSTALLED = True


def bind_oobe_window_theme(window: Gtk.Window, *, is_pro: bool = False) -> None:
    """Keep oobe-dark / oobe-light and oobe-pro classes in sync with Adw.StyleManager."""
    install_oobe_style(window.get_display())
    window.add_css_class('oobe-window')
    if is_pro:
        window.add_css_class('oobe-pro')
    manager = Adw.StyleManager.get_default()

    def _sync(*_args):
        if manager.get_dark():
            window.add_css_class('oobe-dark')
            window.remove_css_class('oobe-light')
        else:
            window.add_css_class('oobe-light')
            window.remove_css_class('oobe-dark')

    _sync()
    handler_id = manager.connect('notify::dark', _sync)
    window.connect('destroy', lambda _w: manager.disconnect(handler_id))


def set_window_stage_class(window: Gtk.Window, stage_index: int | None) -> None:
    for cls in _STAGE_CLASS_NAMES:
        window.remove_css_class(cls)
    if stage_index is not None and 0 <= stage_index < len(_STAGE_CLASS_NAMES):
        window.add_css_class(_STAGE_CLASS_NAMES[stage_index])


def build_sidebar_start_controls(sidebar: Gtk.Widget, css_class: str) -> tuple[Gtk.WindowHandle, Gtk.WindowControls]:
    """Host start-side window buttons at the top of an OverlaySplitView sidebar."""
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


class OobeStepSidebar(Gtk.Box):
    """Left 6-stage milestone sidebar shared by First-Run OOBE and Welcome Center."""

    def __init__(
        self,
        *,
        is_oobe: bool,
        is_pro: bool,
        logo_path: str,
        os_version: str,
        translator,
        on_select_stage,
    ):
        super().__init__(
            orientation=Gtk.Orientation.VERTICAL,
            width_request=252,
            margin_start=14,
            margin_end=14,
            margin_bottom=16,
        )
        self.add_css_class('oobe-sidebar')
        self._is_oobe = is_oobe
        self._is_pro = is_pro
        self._t = translator
        self._on_select_stage = on_select_stage
        self._rows: list[tuple[OobeStage, Gtk.Button, Gtk.CenterBox, Gtk.Image, Gtk.Label, Gtk.Label]] = []

        self._start_controls_handle, self._start_controls = build_sidebar_start_controls(
            self, 'oobe-sidebar-controls'
        )
        self.append(self._start_controls_handle)

        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            valign=Gtk.Align.CENTER,
            margin_top=16,
            margin_bottom=12,
            margin_start=6,
            margin_end=6,
        )
        header.add_css_class('oobe-sidebar-header')
        if os.path.isfile(logo_path):
            header.append(fixed_svg_image(logo_path, 30))
        brand_col = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=1,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )
        brand_top = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=7,
            valign=Gtk.Align.CENTER,
        )
        brand = Gtk.Label(
            label='AnduinOS',
            xalign=0,
            ellipsize=3,
        )
        brand.add_css_class('oobe-sidebar-title')
        brand_top.append(brand)
        if is_pro:
            pro_tag = Gtk.Label(label='PRO', valign=Gtk.Align.CENTER)
            pro_tag.add_css_class('oobe-pro-tag')
            brand_top.append(pro_tag)
        brand_col.append(brand_top)
        sub_brand = Gtk.Label(
            label=self._t('Welcome Center'),
            xalign=0,
            ellipsize=3,
        )
        sub_brand.add_css_class('oobe-sidebar-subtitle')
        brand_col.append(sub_brand)
        header.append(brand_col)
        self.append(header)

        steps_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            vexpand=True,
        )
        for index, stage in enumerate(OOBE_STAGES):
            btn = Gtk.Button(hexpand=True)
            btn.add_css_class('flat')
            btn.add_css_class('oobe-step-row')
            btn.connect('clicked', lambda _b, idx=index: self._on_select_stage(idx))

            row_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=11,
                valign=Gtk.Align.CENTER,
            )
            badge = centered_icon_badge(stage.icon_name, 15, 30, 'oobe-step-icon')
            icon = badge.get_center_widget()

            col = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=1,
                valign=Gtk.Align.CENTER,
                hexpand=True,
            )
            title_lbl = Gtk.Label(
                label=self._t(stage.title),
                xalign=0,
                ellipsize=3,
            )
            title_lbl.add_css_class('oobe-step-title')
            summary_lbl = Gtk.Label(xalign=0, ellipsize=3)
            summary_lbl.add_css_class('oobe-step-summary')
            col.append(title_lbl)
            col.append(summary_lbl)

            row_box.append(badge)
            row_box.append(col)
            btn.set_child(row_box)
            steps_box.append(btn)
            self._rows.append((stage, btn, badge, icon, title_lbl, summary_lbl))
        self.append(steps_box)

        footer_text = f'{os_version} Pro' if (is_pro and 'Pro' not in os_version) else os_version
        self._footer_label = Gtk.Label(
            label=footer_text,
            xalign=0,
            ellipsize=3,
            margin_top=10,
            margin_start=8,
            margin_end=8,
        )
        self._footer_label.add_css_class('dim-label')
        self._footer_label.add_css_class('caption')
        self._footer_label.add_css_class('oobe-sidebar-footer')
        self.append(self._footer_label)

    def sync(
        self,
        active_stage_index: int | None,
        *,
        available_stage_indices: set[int],
        locked: bool = False,
    ) -> None:
        """Update row states, checkmarks, visibility, and jumpability."""
        active = active_stage_index if active_stage_index is not None else 0
        for index, (stage, btn, badge, icon, title_lbl, summary_lbl) in enumerate(self._rows):
            btn.set_visible(index in available_stage_indices)
            btn.remove_css_class('is-active')
            badge.remove_css_class('is-done')
            badge.remove_css_class('is-active')
            title_lbl.remove_css_class('is-upcoming')

            if index == active:
                btn.add_css_class('is-active')
                badge.add_css_class('is-active')
                icon.set_from_icon_name(stage.icon_name)
                summary_lbl.set_label(self._t('Current step'))
                btn.set_sensitive(not locked)
            elif self._is_oobe and index < active:
                badge.add_css_class('is-done')
                icon.set_from_icon_name('object-select-symbolic')
                summary_lbl.set_label(self._t('Completed'))
                btn.set_sensitive(not locked)
            elif not self._is_oobe:
                icon.set_from_icon_name(stage.icon_name)
                summary_lbl.set_label('')
                btn.set_sensitive(not locked)
            else:
                icon.set_from_icon_name(stage.icon_name)
                title_lbl.add_css_class('is-upcoming')
                summary_lbl.set_label(self._t('Up next'))
                btn.set_sensitive(False)
