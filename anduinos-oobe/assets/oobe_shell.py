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


def detect_pro_edition() -> bool:
    """Detect whether the local system has AnduinOS 2 Pro entitlement/edition."""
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


OOBE_CSS = """
.oobe-window {
  --oobe-accent: #3584e4;
  --accent-bg-color: #3584e4;
  --accent-color: #62a0ea;
}
.oobe-window.oobe-light {
  --accent-color: #1c71d8;
}

/* Restrained Sapphire-Slate velvet canvas (Standard) */
.oobe-window.oobe-dark {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #4472ad 34%, transparent) 0%, transparent 56%),
    linear-gradient(40deg, color-mix(in srgb, #0b111c 56%, transparent) 0%, transparent 62%),
    linear-gradient(155deg, #1b2a42 0%, #131e30 56%, #0e1624 100%);
  --oobe-sidebar-bg: rgba(9, 13, 21, 0.56);
  --oobe-sidebar-border: rgba(255, 255, 255, 0.08);
  --oobe-surface: rgba(255, 255, 255, 0.055);
  --oobe-surface-hover: rgba(255, 255, 255, 0.095);
  --oobe-surface-border: rgba(255, 255, 255, 0.10);
  --oobe-active-bg: color-mix(in srgb, #4472ad 26%, rgba(255, 255, 255, 0.04));
  --oobe-done-bg: rgba(46, 194, 126, 0.16);
  --oobe-done-fg: #57e389;
}
.oobe-window.oobe-light {
  background-image:
    linear-gradient(220deg, color-mix(in srgb, #b8d2f4 24%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #edf2f9 0%, #f4f6fa 100%);
  --oobe-sidebar-bg: rgba(255, 255, 255, 0.72);
  --oobe-sidebar-border: rgba(15, 23, 42, 0.08);
  --oobe-surface: rgba(255, 255, 255, 0.78);
  --oobe-surface-hover: rgba(255, 255, 255, 0.94);
  --oobe-surface-border: rgba(15, 23, 42, 0.09);
  --oobe-active-bg: color-mix(in srgb, #3584e4 13%, rgba(255, 255, 255, 0.7));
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
    linear-gradient(220deg, color-mix(in srgb, #3d5a8a 28%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #121722 0%, #0d111a 56%, #090c12 100%);
  --oobe-sidebar-bg: rgba(7, 9, 14, 0.72);
  --oobe-sidebar-border: rgba(212, 178, 106, 0.16);
  --oobe-active-bg: color-mix(in srgb, #c8a252 14%, rgba(255, 255, 255, 0.04));
}
.oobe-window.oobe-pro.oobe-light {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 26%, color-mix(in srgb, #d4b26a 15%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #cbd6e8 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #f3f1ec 0%, #f6f6f8 100%);
  --oobe-sidebar-bg: rgba(255, 255, 255, 0.78);
  --oobe-sidebar-border: rgba(154, 117, 42, 0.16);
  --oobe-active-bg: color-mix(in srgb, #c8a252 14%, rgba(255, 255, 255, 0.72));
}

.oobe-window headerbar {
  background: transparent;
  box-shadow: none;
}

.oobe-sidebar {
  background-color: var(--oobe-sidebar-bg);
  border-right: 1px solid var(--oobe-sidebar-border);
  padding: 18px 14px 16px 14px;
}
.oobe-sidebar-header {
  padding: 4px 8px 14px 8px;
}
.oobe-sidebar-title {
  font-size: 15.5px;
  font-weight: 800;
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
  border-color: color-mix(in srgb, var(--accent-color) 28%, transparent);
}
.oobe-pro button.oobe-step-row.is-active {
  border-color: rgba(212, 178, 106, 0.34);
}
button.oobe-step-row:disabled {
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
  padding: 10px 10px 2px 10px;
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

/* Bottom bar & navigation pills */
.oobe-bottom-bar {
  padding: 12px 36px 20px 36px;
  border-top: 1px solid alpha(@window_fg_color, 0.06);
}
button.oobe-nav-pill {
  border-radius: 999px;
  min-height: 40px;
  padding: 0 24px;
  font-weight: 700;
}
button.oobe-nav-secondary {
  background-color: var(--oobe-surface);
  border: 1px solid var(--oobe-surface-border);
}
button.oobe-nav-secondary:hover {
  background-color: var(--oobe-surface-hover);
}

/* Translucent velvet cards & surfaces inside pages */
.oobe-window .card,
.oobe-window preferencesgroup list.boxed-list {
  background-color: var(--oobe-surface);
  border: 1px solid var(--oobe-surface-border);
  box-shadow: none;
}
.oobe-window preferencesgroup list.boxed-list > row {
  background-color: transparent;
}
.oobe-window flowboxchild.card {
  border-radius: 16px;
  transition: background-color 150ms ease, border-color 150ms ease;
}
.oobe-window flowboxchild.card:hover {
  background-color: var(--oobe-surface-hover);
  border-color: color-mix(in srgb, var(--accent-color) 36%, transparent);
}

.oobe-privacy-card {
  background-color: var(--oobe-surface);
  border: 1px solid var(--oobe-surface-border);
  border-radius: 16px;
  padding: 16px 20px;
}
.oobe-privacy-check {
  color: var(--oobe-done-fg);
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
  border-radius: 16px;
  padding: 14px 22px;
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
        super().__init__(orientation=Gtk.Orientation.VERTICAL, width_request=252)
        self.add_css_class('oobe-sidebar')
        self._is_oobe = is_oobe
        self._is_pro = is_pro
        self._t = translator
        self._on_select_stage = on_select_stage
        self._rows: list[tuple[OobeStage, Gtk.Button, Gtk.CenterBox, Gtk.Image, Gtk.Label, Gtk.Label]] = []

        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            valign=Gtk.Align.CENTER,
        )
        header.add_css_class('oobe-sidebar-header')
        if os.path.isfile(logo_path):
            header.append(fixed_svg_image(logo_path, 30))
        brand = Gtk.Label(
            label=self._t('AnduinOS Setup') if is_oobe else self._t('AnduinOS Welcome'),
            xalign=0,
            hexpand=True,
            ellipsize=3,
        )
        brand.add_css_class('oobe-sidebar-title')
        header.append(brand)
        if is_pro:
            pro_tag = Gtk.Label(label='PRO', valign=Gtk.Align.CENTER)
            pro_tag.add_css_class('oobe-pro-tag')
            header.append(pro_tag)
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
        self._footer_label = Gtk.Label(label=footer_text, xalign=0, ellipsize=3)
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
