"""AnduinOS Glass Card design system, split-view shell styling, and live accent sync."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402


VALID_ACCENTS: tuple[str, ...] = (
    "blue",
    "teal",
    "green",
    "yellow",
    "orange",
    "red",
    "pink",
    "purple",
    "slate",
)

GLASS_CSS = """
.cp-window {
  --cp-accent: #3584e4;
  --cp-accent-text: #78b4f4;
  --accent-bg-color: #3584e4;
  --accent-color: #62a0ea;
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
.cp-window.cp-light {
  --cp-accent-text: #1c71d8;
  --accent-color: #1c71d8;
}

/* Explicit 9-color GNOME accent palette synced from org.gnome.desktop.interface
   so Ubuntu's orange Libadwaita fallback never bleeds in, while dynamically
   tracking any user-selected GNOME accent color live. */
.cp-window.cp-accent-blue   { --cp-accent: #3584e4; --cp-accent-text: #78b4f4; --accent-bg-color: #3584e4; --accent-color: #62a0ea; }
.cp-window.cp-accent-teal   { --cp-accent: #2190a4; --cp-accent-text: #5ac7db; --accent-bg-color: #2190a4; --accent-color: #4db8cc; }
.cp-window.cp-accent-green  { --cp-accent: #3a944a; --cp-accent-text: #6cd07f; --accent-bg-color: #3a944a; --accent-color: #5bc26e; }
.cp-window.cp-accent-yellow { --cp-accent: #c88800; --cp-accent-text: #f0be4a; --accent-bg-color: #c88800; --accent-color: #e6ac2e; }
.cp-window.cp-accent-orange { --cp-accent: #ed5b00; --cp-accent-text: #ff9852; --accent-bg-color: #ed5b00; --accent-color: #ff8533; }
.cp-window.cp-accent-red    { --cp-accent: #e62d42; --cp-accent-text: #ff7c8a; --accent-bg-color: #e62d42; --accent-color: #f66151; }
.cp-window.cp-accent-pink   { --cp-accent: #d56199; --cp-accent-text: #f49ac5; --accent-bg-color: #d56199; --accent-color: #ec8ab8; }
.cp-window.cp-accent-purple { --cp-accent: #9141ac; --cp-accent-text: #cf7ee0; --accent-bg-color: #9141ac; --accent-color: #c061cb; }
.cp-window.cp-accent-slate  { --cp-accent: #6f8396; --cp-accent-text: #a6b9cc; --accent-bg-color: #6f8396; --accent-color: #96aabf; }

.cp-window.cp-light.cp-accent-blue   { --cp-accent-text: #1c71d8; --accent-color: #1c71d8; }
.cp-window.cp-light.cp-accent-teal   { --cp-accent-text: #167283; --accent-color: #167283; }
.cp-window.cp-light.cp-accent-green  { --cp-accent-text: #2b7a3a; --accent-color: #2b7a3a; }
.cp-window.cp-light.cp-accent-yellow { --cp-accent-text: #9e6b00; --accent-color: #9e6b00; }
.cp-window.cp-light.cp-accent-orange { --cp-accent-text: #c64600; --accent-color: #c64600; }
.cp-window.cp-light.cp-accent-red    { --cp-accent-text: #c01c28; --accent-color: #c01c28; }
.cp-window.cp-light.cp-accent-pink   { --cp-accent-text: #b43f78; --accent-color: #b43f78; }
.cp-window.cp-light.cp-accent-purple { --cp-accent-text: #772e90; --accent-color: #772e90; }
.cp-window.cp-light.cp-accent-slate  { --cp-accent-text: #4f6375; --accent-color: #4f6375; }

/* Sapphire-Slate Velvet Canvas — unified with Appearance Settings & Transfers */
.cp-window.cp-dark {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #3d69a1 22%, transparent) 0%, transparent 54%),
    linear-gradient(45deg, color-mix(in srgb, #0b1019 46%, transparent) 0%, transparent 60%),
    linear-gradient(155deg, #182334 0%, #121a28 56%, #0f1521 100%);
  /* Glass Card Tier 2 (Focus): serious system configuration apps */
  --sidebar-bg-color: rgb(0 0 0 / 44%);
  --sidebar-backdrop-color: rgb(0 0 0 / 38%);
  --sidebar-shade-color: rgb(0 0 0 / 26%);
  --sidebar-border-color: rgb(255 255 255 / 8%);
  /* Shared Glass Card Surface Tokens (Dark) */
  --cp-surface: rgb(255 255 255 / 5%);
  --cp-surface-hover: rgb(255 255 255 / 9%);
  --cp-surface-border: rgb(255 255 255 / 9%);
  --cp-surface-border-hover: rgba(255, 255, 255, 0.16);
  --cp-surface-glint: inset 0 1px 0 rgb(255 255 255 / 11%);
  --cp-hairline: rgba(255, 255, 255, 0.07);
  --cp-well-bg: rgba(255, 255, 255, 0.058);
  --cp-well-border: rgba(255, 255, 255, 0.085);
  --cp-active-bg: color-mix(in srgb, var(--accent-bg-color) 22%, rgb(255 255 255 / 4%));
  --cp-active-border: color-mix(in srgb, var(--accent-color) 32%, transparent);
  --cp-task-fg: color-mix(in srgb, var(--cp-accent-text) 52%, @window_fg_color);
  --cp-task-hover-bg: color-mix(in srgb, var(--cp-accent) 18%, rgba(255, 255, 255, 0.03));
  --cp-task-hover-fg: #ffffff;
  --cp-pill-installed-bg: rgba(52, 211, 153, 0.14);
  --cp-pill-installed-fg: #6ee7b7;
  --cp-pill-muted-bg: rgba(255, 255, 255, 0.07);
  --cp-pill-muted-fg: rgba(255, 255, 255, 0.64);
  --cp-pill-pro-bg: rgba(212, 175, 106, 0.16);
  --cp-pill-pro-fg: #e7c988;
  --cp-pill-pro-border: rgba(212, 175, 106, 0.34);
  --cp-pill-accent-bg: color-mix(in srgb, var(--cp-accent) 20%, transparent);
  --cp-pill-accent-fg: var(--cp-accent-text);
}

.cp-window.cp-light {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #bfd6f6 22%, transparent) 0%, transparent 54%),
    linear-gradient(155deg, #eef2f8 0%, #f5f7fb 58%, #edf1f7 100%);
  /* Glass Card Tier 2 (Focus): serious system configuration apps */
  --sidebar-bg-color: rgb(15 23 42 / 8%);
  --sidebar-backdrop-color: rgb(15 23 42 / 6%);
  --sidebar-shade-color: rgb(15 23 42 / 9%);
  --sidebar-border-color: rgb(15 23 42 / 10%);
  /* Shared Glass Card Surface Tokens (Light) */
  --cp-surface: rgb(255 255 255 / 78%);
  --cp-surface-hover: rgb(255 255 255 / 94%);
  --cp-surface-border: rgb(15 23 42 / 8%);
  --cp-surface-border-hover: rgba(15, 23, 42, 0.15);
  --cp-surface-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --cp-hairline: rgba(15, 23, 42, 0.07);
  --cp-well-bg: rgba(15, 23, 42, 0.042);
  --cp-well-border: rgba(15, 23, 42, 0.075);
  --cp-active-bg: color-mix(in srgb, var(--accent-bg-color) 13%, rgb(255 255 255 / 78%));
  --cp-active-border: color-mix(in srgb, var(--accent-bg-color) 28%, transparent);
  --cp-task-fg: color-mix(in srgb, var(--cp-accent-text) 78%, @window_fg_color);
  --cp-task-hover-bg: color-mix(in srgb, var(--cp-accent) 11%, rgba(255, 255, 255, 0.72));
  --cp-task-hover-fg: var(--cp-accent-text);
  --cp-pill-installed-bg: rgba(22, 163, 74, 0.12);
  --cp-pill-installed-fg: #15803d;
  --cp-pill-muted-bg: rgba(15, 23, 42, 0.06);
  --cp-pill-muted-fg: rgba(15, 23, 42, 0.58);
  --cp-pill-pro-bg: rgba(180, 134, 48, 0.14);
  --cp-pill-pro-fg: #8c6216;
  --cp-pill-pro-border: rgba(180, 134, 48, 0.30);
  --cp-pill-accent-bg: color-mix(in srgb, var(--cp-accent) 13%, transparent);
  --cp-pill-accent-fg: var(--cp-accent-text);
}

.cp-window headerbar {
  background: transparent;
  box-shadow: none;
}
.cp-window overlay-split-view > border {
  background: var(--sidebar-border-color);
}

.cp-header-title {
  font-size: 14px;
  font-weight: 700;
}

/* Sub-windows (Startup & Boot, Software Source, etc.) inherit frosted Glass Cards */
.cp-window .card,
.cp-window preferencesgroup list.boxed-list {
  background-color: var(--cp-surface);
  border: 1px solid var(--cp-surface-border);
  box-shadow: var(--cp-surface-glint);
}
.cp-window preferencesgroup list.boxed-list > row {
  background-color: transparent;
}

/* Left Glass Sidebar — sibling to Appearance Settings & Transfers */
.cp-sidebar {
  background-color: transparent;
  padding: 0 12px 12px 12px;
}
.cp-sidebar-controls {
  padding: 8px 0 2px 0;
  min-height: 36px;
}
.cp-sidebar-header {
  padding: 18px 8px 12px 8px;
}
.cp-sidebar.has-start-controls .cp-sidebar-header {
  padding-top: 6px;
}
.cp-sidebar-title {
  font-size: 15.5px;
  font-weight: 800;
}
.cp-sidebar-subtitle {
  font-size: 11.5px;
  opacity: 0.64;
}

.cp-sidebar-search {
  background-color: var(--cp-surface);
  border: 1px solid var(--cp-surface-border);
  border-radius: 10px;
  min-height: 32px;
  margin: 0 2px 10px 2px;
  box-shadow: none;
  transition: background-color 150ms ease, border-color 150ms ease;
}
.cp-sidebar-search:focus-within {
  background-color: var(--cp-surface-hover);
  border-color: color-mix(in srgb, var(--cp-accent) 62%, transparent);
}

.cp-sidebar-divider {
  background-color: var(--cp-hairline);
  min-height: 1px;
  margin: 6px 6px;
}

button.cp-nav-row {
  border-radius: 11px;
  padding: 7px 9px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  font-weight: 400;
  transition: background-color 130ms ease, border-color 130ms ease;
}
button.cp-nav-row:hover {
  background-color: var(--cp-surface);
}
button.cp-nav-row.is-active {
  background-color: var(--cp-active-bg);
  border-color: var(--cp-active-border);
}
.cp-nav-badge {
  border-radius: 8px;
  background-color: var(--cp-well-bg);
  border: 1px solid var(--cp-well-border);
  color: alpha(@window_fg_color, 0.78);
}
button.cp-nav-row.is-active .cp-nav-badge {
  background-color: var(--cp-accent);
  border-color: transparent;
  color: #ffffff;
}
.cp-nav-label {
  font-size: 13px;
  font-weight: 500;
}
button.cp-nav-row.is-active .cp-nav-label {
  font-weight: 700;
}
.cp-nav-count {
  font-size: 11px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 999px;
  background-color: var(--cp-well-bg);
  color: alpha(@window_fg_color, 0.62);
}
button.cp-nav-row.is-active .cp-nav-count {
  background-color: color-mix(in srgb, var(--cp-accent) 26%, transparent);
  color: var(--cp-accent-text);
}

button.cp-sidebar-footer-btn {
  border-radius: 9px;
  padding: 7px 10px;
  background: transparent;
  border: 1px solid transparent;
  box-shadow: none;
  font-size: 11.5px;
  color: alpha(@window_fg_color, 0.58);
}
button.cp-sidebar-footer-btn:hover {
  background-color: var(--cp-surface);
  color: alpha(@window_fg_color, 0.88);
}

/* Home Live System Overview Glass Banner */
.cp-system-banner {
  background-color: var(--cp-surface);
  border: 1px solid var(--cp-surface-border);
  border-radius: 14px;
  padding: 12px 16px;
  box-shadow: var(--cp-surface-glint);
}
.cp-system-name {
  font-size: 15px;
  font-weight: 800;
}
.cp-system-meta {
  font-size: 12px;
  opacity: 0.66;
}
button.cp-banner-btn {
  min-height: 30px;
  padding: 4px 12px;
  border-radius: 9px;
  background-color: var(--cp-well-bg);
  border: 1px solid var(--cp-well-border);
  font-size: 12.5px;
  font-weight: 600;
  box-shadow: none;
  transition: background-color 140ms ease, border-color 140ms ease;
}
button.cp-banner-btn:hover {
  background-color: var(--cp-surface-hover);
  border-color: color-mix(in srgb, var(--cp-accent) 45%, var(--cp-surface-border));
}

/* Win7-inspired Home Command Baseline */
.cp-section-heading {
  font-size: 15px;
  font-weight: 700;
}
.cp-view-label {
  font-size: 12px;
  font-weight: 600;
  opacity: 0.62;
}
.cp-view-switcher {
  background-color: var(--cp-surface);
  border: 1px solid var(--cp-surface-border);
  border-radius: 10px;
  padding: 2px;
  box-shadow: var(--cp-surface-glint);
}
.cp-view-switcher button {
  min-height: 24px;
  padding: 2px 11px;
  border-radius: 7px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  font-size: 12px;
  font-weight: 600;
  color: alpha(@window_fg_color, 0.76);
  transition: background-color 130ms ease, color 130ms ease;
}
.cp-view-switcher button:hover {
  background-color: var(--cp-surface-hover);
  color: @window_fg_color;
}
.cp-view-switcher button:checked {
  background-color: var(--cp-accent);
  color: #ffffff;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.22);
}

/* Home Category Glass Card (2-column balanced 4x2 grid) */
.cp-cat-card {
  background-color: var(--cp-surface);
  border: 1px solid var(--cp-surface-border);
  border-radius: 14px;
  padding: 8px 10px 9px 10px;
  box-shadow: var(--cp-surface-glint);
  transition: background-color 150ms ease, border-color 150ms ease;
}
.cp-cat-card:hover {
  border-color: var(--cp-surface-border-hover);
}

button.cp-cat-head {
  padding: 5px 6px;
  border-radius: 10px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  transition: background-color 130ms ease;
}
button.cp-cat-head:hover {
  background-color: var(--cp-surface-hover);
}
.cp-cat-icon-well {
  background-color: var(--cp-well-bg);
  border: 1px solid var(--cp-well-border);
  border-radius: 9px;
}
.cp-cat-title {
  color: @window_fg_color;
  font-size: 14px;
  font-weight: 700;
}
.cp-cat-head-arrow {
  opacity: 0.42;
  transition: opacity 130ms ease;
}
button.cp-cat-head:hover .cp-cat-head-arrow {
  opacity: 0.92;
  color: var(--cp-accent-text);
}

.cp-cat-divider {
  background-color: var(--cp-hairline);
  min-height: 1px;
  margin: 4px 6px 5px 6px;
}

/* Direct quick-action rows inside Home Category Glass Cards */
button.cp-task-row {
  min-height: 0;
  padding: 4px 8px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  transition: background-color 120ms ease, border-color 120ms ease;
}
button.cp-task-row:hover,
button.cp-task-row:focus-visible {
  background-color: var(--cp-task-hover-bg);
  border-color: color-mix(in srgb, var(--cp-accent) 32%, transparent);
}
button.cp-task-row .cp-task-label {
  color: var(--cp-task-fg);
  font-size: 13px;
  font-weight: 500;
  transition: color 120ms ease;
}
button.cp-task-row:hover .cp-task-label,
button.cp-task-row:focus-visible .cp-task-label {
  color: var(--cp-task-hover-fg);
}
button.cp-task-row .cp-task-chevron {
  opacity: 0.24;
  transition: opacity 120ms ease, color 120ms ease;
}
button.cp-task-row:hover .cp-task-chevron,
button.cp-task-row:focus-visible .cp-task-chevron {
  opacity: 0.90;
  color: var(--cp-accent-text);
}

/* Transfers-style Full-Width Detail & Search Glass Cards */
.cp-detail-hero-well {
  background-color: var(--cp-surface);
  border: 1px solid var(--cp-surface-border);
  border-radius: 14px;
  box-shadow: var(--cp-surface-glint);
}
.cp-detail-hero-title {
  font-size: 20px;
  font-weight: 800;
}
.cp-detail-hero-sub {
  font-size: 13px;
  opacity: 0.66;
}

button.cp-detail-card {
  background-color: var(--cp-surface);
  border: 1px solid var(--cp-surface-border);
  border-radius: 14px;
  padding: 13px 16px;
  box-shadow: var(--cp-surface-glint);
  font-weight: 400;
  transition: background-color 140ms ease, border-color 140ms ease;
}
button.cp-detail-card:hover,
button.cp-detail-card:focus-visible {
  background-color: var(--cp-surface-hover);
  border-color: color-mix(in srgb, var(--cp-accent) 44%, var(--cp-surface-border));
}
.cp-detail-icon-well {
  background-color: var(--cp-well-bg);
  border: 1px solid var(--cp-well-border);
  border-radius: 11px;
}
.cp-detail-title {
  color: @window_fg_color;
  font-size: 14.5px;
  font-weight: 700;
}
.cp-detail-desc {
  color: @window_fg_color;
  font-size: 12.5px;
  opacity: 0.68;
}
.cp-detail-arrow {
  opacity: 0.45;
  transition: opacity 130ms ease, color 130ms ease;
}
button.cp-detail-card:hover .cp-detail-arrow {
  opacity: 0.95;
  color: var(--cp-accent-text);
}

/* Home Large Icons 2-column Glass Applet Cards */
button.cp-applet-card {
  background-color: var(--cp-surface);
  border: 1px solid var(--cp-surface-border);
  border-radius: 13px;
  padding: 11px 13px;
  box-shadow: var(--cp-surface-glint);
  font-weight: 400;
  transition: background-color 140ms ease, border-color 140ms ease;
}
button.cp-applet-card:hover,
button.cp-applet-card:focus-visible {
  background-color: var(--cp-surface-hover);
  border-color: color-mix(in srgb, var(--cp-accent) 44%, var(--cp-surface-border));
}
.cp-applet-icon-well {
  background-color: var(--cp-well-bg);
  border: 1px solid var(--cp-well-border);
  border-radius: 10px;
}
.cp-applet-title {
  color: @window_fg_color;
  font-size: 13.5px;
  font-weight: 700;
}
.cp-applet-subtitle {
  color: @window_fg_color;
  font-size: 12px;
  opacity: 0.65;
}

/* Semantic Frosted Status Pills */
.cp-pill {
  font-size: 11px;
  font-weight: 700;
  padding: 2px 9px;
  border-radius: 999px;
}
.cp-pill-installed {
  background-color: var(--cp-pill-installed-bg);
  color: var(--cp-pill-installed-fg);
}
.cp-pill-muted {
  background-color: var(--cp-pill-muted-bg);
  color: var(--cp-pill-muted-fg);
}
.cp-pill-accent {
  background-color: var(--cp-pill-accent-bg);
  color: var(--cp-pill-accent-fg);
}
.cp-pill-pro {
  background-color: var(--cp-pill-pro-bg);
  color: var(--cp-pill-pro-fg);
  border: 1px solid var(--cp-pill-pro-border);
}
"""

_INSTALLED_DISPLAYS: set[int] = set()


def install_glass_style(display: Gdk.Display | None = None) -> None:
    """Install the Glass Card CSS provider once per GDK display."""
    target = display or Gdk.Display.get_default()
    if target is None:
        return
    display_id = hash(target)
    if display_id in _INSTALLED_DISPLAYS:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(GLASS_CSS)
    Gtk.StyleContext.add_provider_for_display(
        target, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    _INSTALLED_DISPLAYS.add(display_id)


def _read_gnome_accent() -> str:
    """Read GNOME's native accent-color preference, defaulting to AnduinOS blue."""
    try:
        source = Gio.SettingsSchemaSource.get_default()
        if source is None:
            return "blue"
        schema = source.lookup("org.gnome.desktop.interface", True)
        if schema is None or not schema.has_key("accent-color"):
            return "blue"
        settings = Gio.Settings.new("org.gnome.desktop.interface")
        value = (settings.get_string("accent-color") or "").strip().lower()
        return value if value in VALID_ACCENTS else "blue"
    except Exception:
        return "blue"


def apply_glass_window(window: Gtk.Window) -> None:
    """Attach Glass Card velvet styling, light/dark sync, and live accent sync."""
    install_glass_style(window.get_display())
    window.add_css_class("cp-window")

    style_manager = Adw.StyleManager.get_default()

    def sync_dark(*_args) -> None:
        is_dark = bool(style_manager.get_dark())
        if is_dark:
            window.add_css_class("cp-dark")
            window.remove_css_class("cp-light")
        else:
            window.add_css_class("cp-light")
            window.remove_css_class("cp-dark")

    def sync_accent(accent_name: str) -> None:
        chosen = accent_name if accent_name in VALID_ACCENTS else "blue"
        for name in VALID_ACCENTS:
            cls = f"cp-accent-{name}"
            if name == chosen:
                window.add_css_class(cls)
            else:
                window.remove_css_class(cls)

    sync_dark()
    sync_accent(_read_gnome_accent())

    dark_handler = style_manager.connect("notify::dark", sync_dark)
    iface_settings = None
    accent_handler = None
    try:
        source = Gio.SettingsSchemaSource.get_default()
        schema = (
            source.lookup("org.gnome.desktop.interface", True)
            if source is not None
            else None
        )
        if schema is not None and schema.has_key("accent-color"):
            iface_settings = Gio.Settings.new("org.gnome.desktop.interface")

            def _on_accent_changed(settings: Gio.Settings, _key: str) -> None:
                sync_accent((settings.get_string("accent-color") or "").strip().lower())

            accent_handler = iface_settings.connect(
                "changed::accent-color", _on_accent_changed
            )
    except Exception:
        iface_settings = None
        accent_handler = None

    window._cp_glass_iface_settings = iface_settings

    def _cleanup(*_args) -> None:
        try:
            style_manager.disconnect(dark_handler)
        except Exception:
            pass
        if iface_settings is not None and accent_handler is not None:
            try:
                iface_settings.disconnect(accent_handler)
            except Exception:
                pass
        window._cp_glass_iface_settings = None

    window.connect("destroy", _cleanup)
