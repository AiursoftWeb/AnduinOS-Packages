"""Interactive AnduinOS Glass Card v1.3 showcase and live baseline token workbench."""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

from .tokens import (
    ACCENT_COLORS,
    ACCENT_SWATCH_HEX,
    BASE_CSS,
    TIER_SPECS,
    VALID_ACCENTS,
    VALID_TIERS,
    GlassTuning,
    build_override_css,
    export_css_snippet,
)

APP_ID = "com.anduinos.GlassCardDemo"

_NAV_ITEMS: tuple[tuple[str, str, str, str], ...] = (
    ("overview", "Overview & Tiers", "go-home-symbolic", "tiers dark light accent pills buttons"),
    ("components", "Cards & Components", "view-grid-symbolic", "cards grid choice preferences switch expander"),
    ("lab", "Live Token Lab", "preferences-system-symbolic", "sliders tuning opacity radius export css"),
)


def _hex_to_rgb_floats(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def _draw_swatch_circle(cr, w: int, h: int, rgb: tuple[float, float, float], *, selected: bool, dark_check: bool = False) -> None:
    cx, cy = w / 2.0, h / 2.0
    radius = min(w, h) / 2.0 - 2.0
    if radius <= 1.0:
        return
    cr.arc(cx, cy, radius, 0.0, 2.0 * math.pi)
    cr.set_source_rgb(*rgb)
    cr.fill()
    cr.arc(cx, cy, radius - 0.5, 0.0, 2.0 * math.pi)
    cr.set_source_rgba(0.0, 0.0, 0.0, 0.16)
    cr.set_line_width(1.0)
    cr.stroke()
    if selected:
        cr.arc(cx, cy, radius + 0.75, 0.0, 2.0 * math.pi)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.94)
        cr.set_line_width(1.8)
        cr.stroke()
        if dark_check:
            cr.set_source_rgb(0.08, 0.07, 0.05)
        else:
            cr.set_source_rgb(1.0, 1.0, 1.0)
        cr.set_line_width(2.0)
        cr.set_line_cap(1)
        cr.set_line_join(1)
        cr.move_to(cx - 4.2, cy + 0.3)
        cr.line_to(cx - 1.2, cy + 3.3)
        cr.line_to(cx + 4.5, cy - 3.2)
        cr.stroke()


def _icon_badge(icon_name: str, *, box_size: int = 30, pixel_size: int = 16, css_class: str = "gcd-nav-icon") -> Gtk.CenterBox:
    box = Gtk.CenterBox(
        width_request=box_size,
        height_request=box_size,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
    )
    box.add_css_class(css_class)
    icon = Gtk.Image.new_from_icon_name(icon_name)
    icon.set_pixel_size(pixel_size)
    box.set_center_widget(icon)
    return box


def _brand_emblem(size: int = 32) -> Gtk.Image:
    """Load bundled Glass Card SVG in source trees or fall back to installed icon theme."""
    candidates = (
        Path(__file__).resolve().parents[2] / "data" / "anduinos-glass-card-demo.svg",
        Path("/usr/share/icons/hicolor/scalable/apps/anduinos-glass-card-demo.svg"),
    )
    for path in candidates:
        if path.is_file():
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
                img = Gtk.Image.new_from_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
                img.set_pixel_size(size)
                return img
            except Exception:
                pass
    img = Gtk.Image.new_from_icon_name("anduinos-glass-card-demo")
    img.set_pixel_size(size)
    return img


class GlassCardShowcaseWindow(Adw.ApplicationWindow):
    """Reference Glass Card v1.3 workbench with live tier, accent, theme, and token controls."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(
            application=app,
            title="AnduinOS Glass Card Showcase",
            default_width=1120,
            default_height=760,
        )
        self.set_size_request(760, 560)
        self.add_css_class("gcd-window")

        self._style_mgr = Adw.StyleManager.get_default()
        self._tier = "focus"
        self._accent = self._read_system_accent()
        self._syncing_sliders = False
        self._tuning_by_key: dict[tuple[bool, str], GlassTuning] = {}

        # Install base v1.3 thin-skin stylesheet + live override provider
        display = self.get_display() or Gdk.Display.get_default()
        self._base_provider = Gtk.CssProvider()
        self._base_provider.load_from_string(BASE_CSS)
        self._override_provider = Gtk.CssProvider()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, self._base_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            Gtk.StyleContext.add_provider_for_display(
                display, self._override_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER
            )

        self._toast_overlay = Adw.ToastOverlay()
        self._split = Adw.OverlaySplitView(
            min_sidebar_width=242,
            max_sidebar_width=272,
            sidebar_width_fraction=0.25,
        )
        self._split.set_sidebar(self._build_sidebar())
        self._split.set_content(self._build_content())
        self._toast_overlay.set_child(self._split)
        self.set_content(self._toast_overlay)

        # Narrow breakpoint automatically collapses sidebar and reveals toggle button
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 780sp"))
        bp.add_setter(self._split, "collapsed", True)
        bp.add_setter(self._sidebar_toggle, "visible", True)
        self.add_breakpoint(bp)

        self._dark_handler = self._style_mgr.connect("notify::dark", self._on_dark_changed)
        self.connect("destroy", self._on_destroy)

        self.set_tier("focus")
        self.set_accent(self._accent)
        self._on_dark_changed()

    def _on_destroy(self, *_args) -> None:
        if self._dark_handler:
            self._style_mgr.disconnect(self._dark_handler)
            self._dark_handler = 0
        display = self.get_display() or Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self._override_provider)
            Gtk.StyleContext.remove_provider_for_display(display, self._base_provider)

    @staticmethod
    def _read_system_accent() -> str:
        try:
            source = Gio.SettingsSchemaSource.get_default()
            schema = source.lookup("org.gnome.desktop.interface", True) if source else None
            if schema and schema.has_key("accent-color"):
                val = Gio.Settings.new("org.gnome.desktop.interface").get_string("accent-color")
                if val in VALID_ACCENTS:
                    return val
        except Exception:
            pass
        return "blue"

    @property
    def is_dark(self) -> bool:
        return bool(self._style_mgr.get_dark())

    @property
    def current_tier(self) -> str:
        return self._tier

    @property
    def current_accent(self) -> str:
        return self._accent

    @property
    def current_tuning(self) -> GlassTuning:
        key = (self.is_dark, self._tier)
        if key not in self._tuning_by_key:
            self._tuning_by_key[key] = GlassTuning.baseline(is_dark=self.is_dark, tier=self._tier)
        return self._tuning_by_key[key]

    # ── State mutators ──────────────────────────────────────────────────────
    def set_tier(self, tier: str) -> None:
        if tier not in VALID_TIERS:
            return
        self._tier = tier
        for candidate in VALID_TIERS:
            cls = f"gcd-tier-{candidate}"
            if candidate == tier:
                self.add_css_class(cls)
            else:
                self.remove_css_class(cls)
        for key, btn in self._tier_buttons.items():
            if key == tier:
                btn.add_css_class("suggested-action")
            else:
                btn.remove_css_class("suggested-action")
        self._tier_desc_label.set_label(TIER_SPECS[tier].summary)
        is_obsidian = tier == "obsidian"
        if hasattr(self, "_accent_stack"):
            self._accent_stack.set_visible_child_name("obsidian" if is_obsidian else "dots")
        if hasattr(self, "_accent_sub_label"):
            self._accent_sub_label.set_label(
                "Obsidian uses the dedicated Pro Champagne Gold palette across sidebar, switches, and actions."
                if is_obsidian
                else "Perceptually uniform OKLCH accents synced across sidebar, pills, switches, and focus rings."
            )
        self._load_tuning_into_lab()
        self._apply_live_overrides()

    def set_accent(self, accent: str) -> None:
        if accent not in VALID_ACCENTS:
            return
        self._accent = accent
        for candidate in VALID_ACCENTS:
            cls = f"gcd-accent-{candidate}"
            if candidate == accent:
                self.add_css_class(cls)
            else:
                self.remove_css_class(cls)
        for key, btn in self._accent_dots.items():
            if key == accent:
                btn.add_css_class("is-selected")
            else:
                btn.remove_css_class("is-selected")
            child = btn.get_child()
            if child is not None:
                child.queue_draw()

    def set_dark_mode(self, dark: bool) -> None:
        self._style_mgr.set_color_scheme(
            Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT
        )

    def select_page(self, key: str) -> None:
        row = self._nav_rows.get(key)
        if row is not None and self._nav_list.get_selected_row() is not row:
            self._nav_list.select_row(row)
        self._activate_page(key)

    def _activate_page(self, key: str) -> None:
        self._stack.set_visible_child_name(key)
        for item_key, title, _icon, _kw in _NAV_ITEMS:
            if item_key == key:
                self._window_title.set_title(title)
                break

    def _on_nav_row_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        key = getattr(row, "_page_key", None)
        if key:
            self._activate_page(key)

    def _on_dark_changed(self, *_args) -> None:
        dark = self.is_dark
        if dark:
            self.add_css_class("gcd-dark")
            self.remove_css_class("gcd-light")
            self._theme_toggle_btn.set_icon_name("weather-clear-symbolic")
            self._theme_toggle_btn.set_tooltip_text("Switch to Light Mode")
        else:
            self.add_css_class("gcd-light")
            self.remove_css_class("gcd-dark")
            self._theme_toggle_btn.set_icon_name("weather-clear-night-symbolic")
            self._theme_toggle_btn.set_tooltip_text("Switch to Dark Mode")

        for mode_key, btn in self._mode_buttons.items():
            is_match = (mode_key == "dark") == dark
            if is_match:
                btn.add_css_class("suggested-action")
            else:
                btn.remove_css_class("suggested-action")

        self._load_tuning_into_lab()
        self._apply_live_overrides()

    def _load_tuning_into_lab(self) -> None:
        tuning = self.current_tuning
        self._syncing_sliders = True
        try:
            self._sliders["sidebar"].set_value(tuning.sidebar_pct)
            self._sliders["surface"].set_value(tuning.surface_pct)
            self._sliders["border"].set_value(tuning.border_pct)
            self._sliders["glint"].set_value(tuning.glint_pct)
            self._sliders["radius"].set_value(tuning.card_radius_px)
        finally:
            self._syncing_sliders = False
        self._refresh_lab_readouts()

    def _on_slider_changed(self, *_args) -> None:
        if self._syncing_sliders:
            return
        self._tuning_by_key[(self.is_dark, self._tier)] = GlassTuning(
            sidebar_pct=int(round(self._sliders["sidebar"].get_value())),
            surface_pct=int(round(self._sliders["surface"].get_value())),
            border_pct=int(round(self._sliders["border"].get_value())),
            glint_pct=int(round(self._sliders["glint"].get_value())),
            card_radius_px=int(round(self._sliders["radius"].get_value())),
        )
        self._refresh_lab_readouts()
        self._apply_live_overrides()

    def reset_current_tuning(self) -> None:
        self._tuning_by_key[(self.is_dark, self._tier)] = GlassTuning.baseline(
            is_dark=self.is_dark, tier=self._tier
        )
        self._load_tuning_into_lab()
        self._apply_live_overrides()
        self._toast_overlay.add_toast(Adw.Toast.new("Reset to Glass Card v1.3 baseline"))

    def _refresh_lab_readouts(self) -> None:
        tuning = self.current_tuning
        spec = TIER_SPECS[self._tier]
        mode_name = "Dark" if self.is_dark else "Light"
        self._value_labels["sidebar"].set_label(f"{tuning.sidebar_pct}%")
        self._value_labels["surface"].set_label(f"{tuning.surface_pct}%")
        self._value_labels["border"].set_label(f"{tuning.border_pct}%")
        self._value_labels["glint"].set_label(f"{tuning.glint_pct}%")
        self._value_labels["radius"].set_label(f"{tuning.card_radius_px}px")
        self._header_badge.set_label(f"{spec.title} · {tuning.sidebar_pct}% ({mode_name})")
        self._lab_context_pill.set_label(f"Editing: {mode_name} · {spec.title} Tier")

        snippet = export_css_snippet(is_dark=self.is_dark, tier=self._tier, tuning=tuning)
        self._code_buffer.set_text(snippet)

    def _apply_live_overrides(self) -> None:
        tuning = self.current_tuning
        baseline = GlassTuning.baseline(is_dark=self.is_dark, tier=self._tier)
        if tuning == baseline:
            self._override_provider.load_from_string("")
        else:
            css = build_override_css(is_dark=self.is_dark, tier=self._tier, tuning=tuning)
            self._override_provider.load_from_string(css)

    def _copy_tokens_to_clipboard(self, *_args) -> None:
        snippet = export_css_snippet(
            is_dark=self.is_dark, tier=self._tier, tuning=self.current_tuning
        )
        display = self.get_display() or Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(snippet)
        self._toast_overlay.add_toast(Adw.Toast.new("Copied Glass Card CSS tokens"))

    # ── Sidebar construction ────────────────────────────────────────────────
    def _build_sidebar(self) -> Gtk.Box:
        sidebar = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            margin_start=12,
            margin_end=12,
            margin_bottom=12,
        )
        sidebar.add_css_class("gcd-sidebar")

        # Mandatory Glass Card contract: left-aligned window controls
        self._start_controls = Gtk.WindowControls(side=Gtk.PackType.START)
        self._controls_handle = Gtk.WindowHandle(child=self._start_controls)
        self._controls_handle.add_css_class("gcd-sidebar-controls")

        def _sync_start_controls(*_args) -> None:
            has_controls = not self._start_controls.get_empty()
            self._controls_handle.set_visible(has_controls)
            if has_controls:
                sidebar.add_css_class("has-start-controls")
            else:
                sidebar.remove_css_class("has-start-controls")

        self._start_controls.connect("notify::empty", _sync_start_controls)
        _sync_start_controls()
        sidebar.append(self._controls_handle)

        # Brand header (native GTK margins & typography for zero-CSS readiness)
        brand = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            margin_top=14,
            margin_bottom=10,
            margin_start=6,
            margin_end=6,
        )
        brand.add_css_class("gcd-sidebar-header")
        brand.append(_brand_emblem(32))
        brand_titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        t1 = Gtk.Label(label="AnduinOS", xalign=0)
        t1.add_css_class("heading")
        t1.add_css_class("gcd-sidebar-title")
        t2 = Gtk.Label(label="Glass Card Showcase", xalign=0)
        t2.add_css_class("dim-label")
        t2.add_css_class("caption")
        t2.add_css_class("gcd-sidebar-subtitle")
        brand_titles.append(t1)
        brand_titles.append(t2)
        brand.append(brand_titles)
        sidebar.append(brand)

        # Sidebar search entry (tests real input-vs-sidebar contrast across tiers & Light/Dark!)
        self._search_entry = Gtk.SearchEntry(placeholder_text="Filter sections…", margin_bottom=10)
        self._search_entry.add_css_class("gcd-sidebar-search")
        self._search_entry.connect("changed", self._on_search_changed)
        sidebar.append(self._search_entry)

        # Standard Gtk.ListBox (.navigation-sidebar) for native keyboard nav & a11y
        self._nav_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self._nav_list.add_css_class("navigation-sidebar")
        self._nav_list.add_css_class("gcd-nav-list")
        self._nav_rows: dict[str, Gtk.ListBoxRow] = {}
        first_row: Gtk.ListBoxRow | None = None
        for idx, (key, title, icon_name, _kw) in enumerate(_NAV_ITEMS):
            lb_row = Gtk.ListBoxRow()
            lb_row._page_key = key  # type: ignore[attr-defined]
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.append(_icon_badge(icon_name))
            row.append(Gtk.Label(label=title, xalign=0, hexpand=True))
            lb_row.set_child(row)
            self._nav_list.append(lb_row)
            self._nav_rows[key] = lb_row
            if idx == 0:
                first_row = lb_row
        if first_row is not None:
            self._nav_list.select_row(first_row)
        self._nav_list.connect("row-selected", self._on_nav_row_selected)
        sidebar.append(self._nav_list)

        sidebar.append(Gtk.Box(vexpand=True))
        footer = Gtk.Label(
            label="Glass Card v1.3 · Dev Workbench",
            xalign=0,
            margin_top=10,
            margin_start=8,
            margin_end=8,
        )
        footer.add_css_class("dim-label")
        footer.add_css_class("caption")
        footer.add_css_class("gcd-sidebar-footer")
        sidebar.append(footer)
        return sidebar

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        query = entry.get_text().strip().lower()
        for key, title, _icon, keywords in _NAV_ITEMS:
            visible = not query or query in title.lower() or query in keywords
            self._nav_rows[key].set_visible(visible)

    # ── Main content pane ───────────────────────────────────────────────────
    def _build_content(self) -> Adw.ToolbarView:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self._sidebar_toggle = Gtk.ToggleButton(
            icon_name="sidebar-show-symbolic",
            tooltip_text="Toggle sidebar",
            visible=False,
        )
        self._sidebar_toggle.connect(
            "toggled", lambda b: self._split.set_show_sidebar(b.get_active())
        )
        header.pack_start(self._sidebar_toggle)

        self._header_badge = Gtk.Label(label="Focus · 44% (Dark)")
        self._header_badge.add_css_class("gcd-header-badge")
        header.pack_start(self._header_badge)

        self._window_title = Adw.WindowTitle(title="Overview & Tiers")
        header.set_title_widget(self._window_title)

        self._theme_toggle_btn = Gtk.Button(
            icon_name="weather-clear-symbolic",
            tooltip_text="Switch Dark / Light",
        )
        self._theme_toggle_btn.connect("clicked", lambda *_: self.set_dark_mode(not self.is_dark))
        header.pack_end(self._theme_toggle_btn)

        toolbar.add_top_bar(header)

        self._stack = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            hhomogeneous=False,
            vhomogeneous=False,
        )
        self._stack.add_named(self._build_overview_page(), "overview")
        self._stack.add_named(self._build_components_page(), "components")
        self._stack.add_named(self._build_lab_page(), "lab")
        toolbar.set_content(self._stack)
        return toolbar

    @staticmethod
    def _wrap_scroll(child: Gtk.Widget) -> Gtk.ScrolledWindow:
        clamp = Adw.Clamp(
            maximum_size=780,
            margin_top=14,
            margin_bottom=24,
            margin_start=22,
            margin_end=22,
        )
        clamp.set_child(child)
        return Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp)

    # ── Page 1: Overview & Tiers ────────────────────────────────────────────
    def _build_overview_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)

        # Tier & Mode Control Hero Card
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hero.add_css_class("gcd-card")

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        h1 = Gtk.Label(label="Glass Card v1.3 Design Baseline", xalign=0)
        h1.add_css_class("title-2")
        sub = Gtk.Label(
            label="Thin-skin Libadwaita styling: public CSS variables, native Gtk.ListBox navigation, zero private internal selectors.",
            xalign=0,
            wrap=True,
        )
        sub.add_css_class("dim-label")
        titles.append(h1)
        titles.append(sub)
        top_row.append(titles)

        # Dark / Light segmented toggle
        mode_seg = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, valign=Gtk.Align.START)
        mode_seg.add_css_class("linked")
        mode_seg.add_css_class("gcd-tier-seg")
        self._mode_buttons: dict[str, Gtk.Button] = {}
        for mode_key, mode_label in (("light", "Light"), ("dark", "Dark")):
            b = Gtk.Button(label=mode_label)
            b.connect("clicked", lambda _b, d=(mode_key == "dark"): self.set_dark_mode(d))
            mode_seg.append(b)
            self._mode_buttons[mode_key] = b
        top_row.append(mode_seg)
        hero.append(top_row)

        # 3-Tier segmented selector
        tier_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, margin_top=4)
        tier_seg = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        tier_seg.add_css_class("linked")
        tier_seg.add_css_class("gcd-tier-seg")
        self._tier_buttons: dict[str, Gtk.Button] = {}
        for key, label in (
            ("airy", "Airy (24% / 4%)"),
            ("focus", "Focus (44% / 8%)"),
            ("obsidian", "Obsidian (64% / 74%)"),
        ):
            btn = Gtk.Button(label=label)
            btn.connect("clicked", lambda _b, k=key: self.set_tier(k))
            tier_seg.append(btn)
            self._tier_buttons[key] = btn
        tier_row.append(tier_seg)
        hero.append(tier_row)

        self._tier_desc_label = Gtk.Label(label=TIER_SPECS["focus"].summary, xalign=0, wrap=True)
        self._tier_desc_label.add_css_class("dim-label")
        self._tier_desc_label.add_css_class("caption")
        hero.append(self._tier_desc_label)
        box.append(hero)

        # 9-Color Accent Palette Card
        accent_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        accent_card.add_css_class("gcd-card")
        acc_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        acc_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        acc_t = Gtk.Label(label="GNOME 9-Color Accent Matrix", xalign=0)
        acc_t.add_css_class("heading")
        acc_s = Gtk.Label(
            label="Perceptually uniform OKLCH accents synced across sidebar, pills, switches, and focus rings.",
            xalign=0,
            wrap=True,
        )
        acc_s.add_css_class("dim-label")
        acc_s.add_css_class("caption")
        self._accent_sub_label = acc_s
        acc_text.append(acc_t)
        acc_text.append(acc_s)
        acc_top.append(acc_text)
        accent_card.append(acc_top)

        dots_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, valign=Gtk.Align.CENTER)
        self._accent_dots: dict[str, Gtk.Button] = {}
        for key, label, _bg, _dfg, _lfg in ACCENT_COLORS:
            rgb = _hex_to_rgb_floats(ACCENT_SWATCH_HEX[key])
            dot = Gtk.Button(tooltip_text=label)
            dot.add_css_class("flat")
            dot.add_css_class("circular")
            dot.add_css_class("gcd-accent-dot")
            swatch = Gtk.DrawingArea(content_width=26, content_height=26)
            swatch.set_draw_func(
                lambda _a, cr, w, h, c=rgb, k=key: _draw_swatch_circle(
                    cr, w, h, c, selected=(self._accent == k)
                )
            )
            dot.set_child(swatch)
            dot.connect("clicked", lambda _b, k=key: self.set_accent(k))
            dots_box.append(dot)
            self._accent_dots[key] = dot

        obsidian_lock_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, valign=Gtk.Align.CENTER)
        pro_rgb = _hex_to_rgb_floats("#d4b26a")
        pro_dot = Gtk.DrawingArea(content_width=26, content_height=26, valign=Gtk.Align.CENTER)
        pro_dot.set_draw_func(
            lambda _a, cr, w, h: _draw_swatch_circle(cr, w, h, pro_rgb, selected=True, dark_check=True)
        )
        obsidian_lock_row.append(pro_dot)

        lock_pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, valign=Gtk.Align.CENTER)
        lock_pill.add_css_class("gcd-pill")
        lock_pill.add_css_class("gcd-pill-pro")
        lock_icon = Gtk.Image.new_from_icon_name("changes-prevent-symbolic")
        lock_icon.set_pixel_size(13)
        lock_pill.append(lock_icon)
        lock_pill.append(Gtk.Label(label="Pro Champagne Gold (Fixed)"))
        obsidian_lock_row.append(lock_pill)

        self._accent_stack = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            transition_duration=140,
            vhomogeneous=True,
        )
        self._accent_stack.add_named(dots_box, "dots")
        self._accent_stack.add_named(obsidian_lock_row, "obsidian")
        self._accent_stack.set_visible_child_name("dots")
        accent_card.append(self._accent_stack)
        box.append(accent_card)

        # Buttons & Status Pills Card
        ctrl_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        ctrl_card.add_css_class("gcd-card")
        ctrl_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ctrl_title = Gtk.Label(label="Status Pills & Action Hierarchy", xalign=0, hexpand=True)
        ctrl_title.add_css_class("heading")
        b_toast = Gtk.Button(label="Preview Toast")
        b_toast.add_css_class("gcd-btn-secondary")
        b_toast.connect(
            "clicked",
            lambda *_: self._toast_overlay.add_toast(
                Adw.Toast(title="Frosted Glass Toast · backdrop-filter: blur(20px)", timeout=4)
            ),
        )
        b_single = Gtk.Button(label="Single-Page Window…")
        b_single.add_css_class("gcd-btn-secondary")
        b_single.connect("clicked", self._open_single_page_preview)
        ctrl_header.append(ctrl_title)
        ctrl_header.append(b_toast)
        ctrl_header.append(b_single)
        ctrl_card.append(ctrl_header)

        pills_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for text, cls in (
            ("Active", "gcd-pill-success"),
            ("PRO", "gcd-pill-pro"),
            ("Attention", "gcd-pill-warning"),
            ("Error", "gcd-pill-error"),
            ("In Progress", "gcd-pill-accent"),
        ):
            p = Gtk.Label(label=text)
            p.add_css_class("gcd-pill")
            p.add_css_class(cls)
            pills_row.append(p)
        ctrl_card.append(pills_row)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        b_primary = Gtk.Button(label="Primary Action")
        b_primary.add_css_class("suggested-action")
        b_primary.add_css_class("pill")
        b_secondary = Gtk.Button(label="Secondary Surface")
        b_secondary.add_css_class("gcd-btn-secondary")
        b_pro = Gtk.Button(label="Pro Gold CTA")
        b_pro.add_css_class("gcd-btn-pro")
        b_danger = Gtk.Button(label="Destructive")
        b_danger.add_css_class("destructive-action")
        b_danger.add_css_class("pill")

        for b in (b_primary, b_secondary, b_pro, b_danger):
            btn_row.append(b)
        ctrl_card.append(btn_row)
        box.append(ctrl_card)

        return self._wrap_scroll(box)

    # ── Page 2: Cards & Components ──────────────────────────────────────────
    def _build_components_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)

        # 2x2 Interactive Glass Card Grid
        grid_heading = Gtk.Label(label="Interactive Glass Cards (14px radius · 1px rim · top glint)", xalign=0)
        grid_heading.add_css_class("heading")
        box.append(grid_heading)

        grid = Gtk.Grid(column_spacing=12, row_spacing=12, column_homogeneous=True)
        cards_data = (
            ("preferences-desktop-appearance-symbolic", "Surface Luminance", "Dark 5% → 9% hover · Light 78% → 94% hover", "Airy"),
            ("security-high-symbolic", "Single-Pixel Seam", "Native --sidebar-border-color on .sidebar-pane with zero private selectors", "Focus"),
            ("starred-symbolic", "Obsidian Edition", "Champagne-gold seam & warm ivory light sidebar for Pro", "Obsidian"),
            ("applications-system-symbolic", "Thin-Skin Standard", "Public Libadwaita vars + native ListBox, sliders & popovers", "Baseline"),
        )
        for idx, (icon_name, title, desc, tag) in enumerate(cards_data):
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            card.add_css_class("gcd-card")
            card.add_css_class("is-interactive")
            card.append(_icon_badge(icon_name, box_size=38, pixel_size=18, css_class="gcd-icon-well"))
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            tl = Gtk.Label(label=title, xalign=0, hexpand=True)
            tl.add_css_class("heading")
            pill = Gtk.Label(label=tag)
            pill.add_css_class("gcd-pill")
            pill.add_css_class("gcd-pill-pro" if tag == "Obsidian" else "gcd-pill-accent")
            top.append(tl)
            top.append(pill)
            dl = Gtk.Label(label=desc, xalign=0, wrap=True)
            dl.add_css_class("dim-label")
            dl.add_css_class("caption")
            text.append(top)
            text.append(dl)
            card.append(text)
            grid.attach(card, idx % 2, idx // 2, 1, 1)
        box.append(grid)

        # Selectable Choice Cards
        choice_heading = Gtk.Label(label="Visual Choice Cards", xalign=0)
        choice_heading.add_css_class("heading")
        box.append(choice_heading)

        choice_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        self._choice_cards: list[Gtk.Button] = []
        for idx, (title, sub) in enumerate(
            (
                ("Compact Density", "38 px taskbar · high information density"),
                ("Standard Density", "48 px taskbar · balanced daily workspace"),
                ("Spacious Density", "56 px taskbar · touch & HiDPI friendly"),
            )
        ):
            btn = Gtk.Button()
            btn.add_css_class("gcd-choice-card")
            if idx == 1:
                btn.add_css_class("is-selected")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            cl = Gtk.Label(label=title, xalign=0)
            cl.add_css_class("heading")
            cs = Gtk.Label(label=sub, xalign=0, wrap=True)
            cs.add_css_class("dim-label")
            cs.add_css_class("caption")
            col.append(cl)
            col.append(cs)
            check = Gtk.CenterBox(width_request=20, height_request=20, valign=Gtk.Align.CENTER)
            check.add_css_class("gcd-choice-check")
            check.set_center_widget(Gtk.Image.new_from_icon_name("object-select-symbolic"))
            inner.append(col)
            inner.append(check)
            btn.set_child(inner)
            btn.connect("clicked", self._on_choice_card_clicked, btn)
            choice_row.append(btn)
            self._choice_cards.append(btn)
        box.append(choice_row)

        # Standard Adw.PreferencesGroup
        pref_group = Adw.PreferencesGroup(
            title="Adw.PreferencesGroup (Boxed List)",
            description="Automatically inherits frosted glass surface, 1px rim, glint, and transparent rows.",
        )
        pref_group.add(
            Adw.SwitchRow(
                title="Transparent Boxed-List Rows",
                subtitle="Rows stay background-color: transparent so the parent glass surface shines cleanly",
                active=True,
            )
        )
        action_row = Adw.ActionRow(
            title="Status Pill Inside ActionRow",
            subtitle="Clean alignment for diagnostic or entitlement readiness states",
        )
        ready_pill = Gtk.Label(label="Verified", valign=Gtk.Align.CENTER)
        ready_pill.add_css_class("gcd-pill")
        ready_pill.add_css_class("gcd-pill-success")
        action_row.add_suffix(ready_pill)
        pref_group.add(action_row)

        combo = Adw.ComboRow(
            title="Combo Selector",
            subtitle="Standard GNOME dropdown row over translucent glass",
            model=Gtk.StringList.new(["Airy (24% / 4%)", "Focus (44% / 8%)", "Obsidian (64% / 74%)"]),
            selected=1,
        )
        pref_group.add(combo)

        expander = Adw.ExpanderRow(
            title="Expandable Details Row",
            subtitle="Reveals secondary options without crowding the primary surface",
        )
        expander.add_row(Adw.SwitchRow(title="Nested Option", subtitle="Inherits row transparency cleanly", active=False))
        pref_group.add(expander)
        box.append(pref_group)

        return self._wrap_scroll(box)

    def _on_choice_card_clicked(self, _btn, target: Gtk.Button) -> None:
        for card in self._choice_cards:
            if card is target:
                card.add_css_class("is-selected")
            else:
                card.remove_css_class("is-selected")

    # ── Page 3: Live Token Lab ──────────────────────────────────────────────
    def _build_lab_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        header_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header_card.add_css_class("gcd-card")
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        ht = Gtk.Label(label="Live Baseline Token Tuner", xalign=0)
        ht.add_css_class("title-3")
        hs = Gtk.Label(
            label="Drag sliders to override Glass Card CSS live across this window, then copy the generated tokens.",
            xalign=0,
            wrap=True,
        )
        hs.add_css_class("dim-label")
        left.append(ht)
        left.append(hs)
        header_card.append(left)

        self._lab_context_pill = Gtk.Label(label="Editing: Dark · Focus Tier", valign=Gtk.Align.CENTER)
        self._lab_context_pill.add_css_class("gcd-pill")
        self._lab_context_pill.add_css_class("gcd-pill-accent")
        header_card.append(self._lab_context_pill)
        box.append(header_card)

        # Sliders group
        slider_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        slider_card.add_css_class("gcd-card")
        self._sliders: dict[str, Gtk.Scale] = {}
        self._value_labels: dict[str, Gtk.Label] = {}

        specs = (
            ("sidebar", "Sidebar Opacity", "Controls --sidebar-bg-color transparency for the active tier", 0, 85, 1),
            ("surface", "Card Surface Opacity", "Controls --glass-surface frost strength (v1.3: Dark 5% / Light 78%)", 0, 100, 1),
            ("border", "Card Border Opacity", "Controls 1px rim opacity (v1.3: Dark 9% / Light 8%)", 0, 35, 1),
            ("glint", "Glint / Elevation Opacity", "Controls Dark top glint (Airy 18% / Focus 11% / Obsidian 25%) or Light elevation (4% / 9% / 14%)", 0, 30, 1),
            ("radius", "Card Corner Radius", "Controls main card border-radius (v1.3: 14px)", 6, 22, 1),
        )
        for key, title, desc, lo, hi, step in specs:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            tl = Gtk.Label(label=title, xalign=0, hexpand=True)
            tl.add_css_class("heading")
            vl = Gtk.Label(label="0%", xalign=1)
            vl.add_css_class("gcd-pill")
            vl.add_css_class("gcd-pill-accent")
            top.append(tl)
            top.append(vl)

            sub = Gtk.Label(label=desc, xalign=0, wrap=True)
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")

            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
            scale.set_draw_value(False)
            scale.set_hexpand(True)
            scale.connect("value-changed", self._on_slider_changed)

            row.append(top)
            row.append(sub)
            row.append(scale)
            slider_card.append(row)
            self._sliders[key] = scale
            self._value_labels[key] = vl

        box.append(slider_card)

        # Exported CSS code card + action buttons
        export_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        export_card.add_css_class("gcd-card")
        exp_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        et = Gtk.Label(label="Live Exported CSS Tokens", xalign=0, hexpand=True)
        et.add_css_class("heading")

        reset_btn = Gtk.Button(label="Reset to v1.3")
        reset_btn.add_css_class("gcd-btn-secondary")
        reset_btn.connect("clicked", lambda *_: self.reset_current_tuning())

        copy_btn = Gtk.Button(label="Copy CSS Tokens")
        copy_btn.add_css_class("suggested-action")
        copy_btn.add_css_class("pill")
        copy_btn.connect("clicked", self._copy_tokens_to_clipboard)

        exp_top.append(et)
        exp_top.append(reset_btn)
        exp_top.append(copy_btn)
        export_card.append(exp_top)

        self._code_buffer = Gtk.TextBuffer()
        code_view = Gtk.TextView(
            buffer=self._code_buffer,
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.NONE,
        )
        code_view.add_css_class("gcd-code-view")
        code_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        code_box.add_css_class("gcd-code-box")
        code_box.append(code_view)
        export_card.append(code_box)
        box.append(export_card)

        return self._wrap_scroll(box)

    # ── Single-Page Window Preview (like About AnduinOS) ────────────────────
    def build_single_page_preview(self) -> Adw.Window:
        modal = Adw.Window(
            transient_for=self,
            modal=True,
            title="Single-Page Glass Card Preview",
            default_width=540,
            default_height=340,
        )
        modal.add_css_class("gcd-modal")
        modal.add_css_class("gcd-dark" if self.is_dark else "gcd-light")
        modal.add_css_class(f"gcd-accent-{self._accent}")
        modal.add_css_class(f"gcd-tier-{self._tier}")

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Single-Page Glass Card"))
        toolbar.add_top_bar(header)

        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=14,
            margin_top=8,
            margin_bottom=20,
            margin_start=24,
            margin_end=24,
        )
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        hero.append(_brand_emblem(48))
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        t = Gtk.Label(label="AnduinOS Single-Page Pattern", xalign=0)
        t.add_css_class("title-2")
        s = Gtk.Label(
            label="Used by About AnduinOS and Offline Updater: no sidebar, shared Glass Card v1.3 surfaces & transparent chrome.",
            xalign=0,
            wrap=True,
        )
        s.add_css_class("dim-label")
        col.append(t)
        col.append(s)
        hero.append(col)
        content.append(hero)

        info_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        info_card.add_css_class("gcd-card")
        info_card.append(
            Gtk.Label(
                label="This modal inherits the exact surface, border, glint, and corner-radius tokens from your Live Token Lab.",
                xalign=0,
                wrap=True,
            )
        )
        content.append(info_card)

        close_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, halign=Gtk.Align.END, margin_top=6)
        close_btn = Gtk.Button(label="Done")
        close_btn.add_css_class("suggested-action")
        close_btn.add_css_class("pill")
        close_btn.connect("clicked", lambda *_: modal.close())
        close_row.append(close_btn)
        content.append(close_row)

        toolbar.set_content(content)
        modal.set_content(toolbar)
        return modal

    def _open_single_page_preview(self, *_args) -> None:
        self.build_single_page_preview().present()


class GlassCardShowcaseApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def do_activate(self) -> None:
        win = self.props.active_window
        if win is None:
            win = GlassCardShowcaseWindow(self)
        win.present()


def main(argv: list[str] | None = None) -> int:
    app = GlassCardShowcaseApp()
    return int(app.run(argv if argv is not None else sys.argv))


if __name__ == "__main__":
    raise SystemExit(main())
