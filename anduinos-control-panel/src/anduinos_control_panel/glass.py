"""AnduinOS Glass Card v1.3 thin-skin split-view shell styling (native Libadwaita accents)."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk  # noqa: E402


GLASS_CSS = """
.cp-window {
  /* Consume Libadwaita's native --accent-bg-color / --accent-color (all 9 GNOME accents) */
  --cp-accent: var(--accent-bg-color);
  --cp-accent-text: var(--accent-color);
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}

/* Sapphire-Slate Velvet Canvas — unified with Appearance Settings & Transfers.
   Each sidebar category subtly shifts --cp-canvas-tint to match its section
   color while keeping the same quiet Glass Card Tier 2 (Focus) luminance. */
.cp-window.cp-dark {
  --cp-canvas-tint: #3d69a1;
  background-image:
    linear-gradient(225deg, color-mix(in srgb, var(--cp-canvas-tint) 19%, transparent) 0%, transparent 55%),
    linear-gradient(45deg, color-mix(in srgb, #0b1019 46%, transparent) 0%, transparent 60%),
    linear-gradient(
      155deg,
      color-mix(in srgb, var(--cp-canvas-tint) 7%, #151e2c) 0%,
      color-mix(in srgb, var(--cp-canvas-tint) 3%, #111825) 56%,
      color-mix(in srgb, var(--cp-canvas-tint) 2%, #0e141f) 100%
    );
  /* Glass Card Tier 2 (Focus): serious system configuration apps */
  --sidebar-bg-color: rgb(0 0 0 / 44%);
  --sidebar-backdrop-color: rgb(0 0 0 / 38%);
  --sidebar-shade-color: rgb(0 0 0 / 26%);
  --sidebar-border-color: rgb(255 255 255 / 8%);
  --popover-bg-color: oklch(22% 0.024 255);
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
  --cp-pill-warning-bg: rgba(245, 158, 11, 0.16);
  --cp-pill-warning-fg: #fcd34d;
  --cp-spotlight-ready-bg: rgba(16, 185, 129, 0.12);
  --cp-spotlight-ready-border: rgba(52, 211, 153, 0.28);
  --cp-spotlight-attention-bg: rgba(245, 158, 11, 0.12);
  --cp-spotlight-attention-border: rgba(251, 191, 36, 0.30);
}

.cp-window.cp-light {
  --cp-canvas-tint: #bfd6f6;
  background-image:
    linear-gradient(225deg, color-mix(in srgb, var(--cp-canvas-tint) 21%, transparent) 0%, transparent 55%),
    linear-gradient(
      155deg,
      color-mix(in srgb, var(--cp-canvas-tint) 9%, #f1f3f7) 0%,
      color-mix(in srgb, var(--cp-canvas-tint) 4%, #f6f7fa) 58%,
      color-mix(in srgb, var(--cp-canvas-tint) 6%, #eef0f5) 100%
    );
  /* Glass Card Tier 2 (Focus): serious system configuration apps */
  --sidebar-bg-color: rgb(15 23 42 / 8%);
  --sidebar-backdrop-color: rgb(15 23 42 / 6%);
  --sidebar-shade-color: rgb(15 23 42 / 9%);
  --sidebar-border-color: rgb(15 23 42 / 10%);
  --popover-bg-color: oklch(99% 0.005 255);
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
  --cp-pill-warning-bg: rgba(217, 119, 6, 0.13);
  --cp-pill-warning-fg: #b45309;
  --cp-spotlight-ready-bg: rgba(22, 163, 74, 0.09);
  --cp-spotlight-ready-border: rgba(22, 163, 74, 0.24);
  --cp-spotlight-attention-bg: rgba(217, 119, 6, 0.10);
  --cp-spotlight-attention-border: rgba(217, 119, 6, 0.28);
}

/* Per-category whisper-subtle ambient canvas tints (matched to each category icon) */
.cp-window.cp-dark.cp-tab-home          { --cp-canvas-tint: #3d69a1; }
.cp-window.cp-dark.cp-tab-security      { --cp-canvas-tint: #586f8c; }
.cp-window.cp-dark.cp-tab-components    { --cp-canvas-tint: #367b8f; }
.cp-window.cp-dark.cp-tab-network       { --cp-canvas-tint: #227c9c; }
.cp-window.cp-dark.cp-tab-hardware      { --cp-canvas-tint: #427c4c; }
.cp-window.cp-dark.cp-tab-programs      { --cp-canvas-tint: #4869c9; }
.cp-window.cp-dark.cp-tab-compatibility { --cp-canvas-tint: #9a527c; }
.cp-window.cp-dark.cp-tab-appearance    { --cp-canvas-tint: #745ba8; }
.cp-window.cp-dark.cp-tab-accounts      { --cp-canvas-tint: #2b77bd; }
.cp-window.cp-dark.cp-tab-ai            { --cp-canvas-tint: #268c62; }
.cp-window.cp-dark.cp-tab-recovery      { --cp-canvas-tint: #9e7335; }

.cp-window.cp-light.cp-tab-home          { --cp-canvas-tint: #bfd6f6; }
.cp-window.cp-light.cp-tab-security      { --cp-canvas-tint: #c2cfe0; }
.cp-window.cp-light.cp-tab-components    { --cp-canvas-tint: #abd7e5; }
.cp-window.cp-light.cp-tab-network       { --cp-canvas-tint: #9ed6ea; }
.cp-window.cp-light.cp-tab-hardware      { --cp-canvas-tint: #b4dab8; }
.cp-window.cp-light.cp-tab-programs      { --cp-canvas-tint: #b8c8f6; }
.cp-window.cp-light.cp-tab-compatibility { --cp-canvas-tint: #e8bed6; }
.cp-window.cp-light.cp-tab-appearance    { --cp-canvas-tint: #d2c3f0; }
.cp-window.cp-light.cp-tab-accounts      { --cp-canvas-tint: #aad3f5; }
.cp-window.cp-light.cp-tab-ai            { --cp-canvas-tint: #a4e0c5; }
.cp-window.cp-light.cp-tab-recovery      { --cp-canvas-tint: #ebd0a5; }

.cp-window headerbar {
  background: transparent;
  box-shadow: none;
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

/* Left Glass Sidebar — native .sidebar-pane border & native Gtk.ListBox.navigation-sidebar */
.cp-sidebar {
  background-color: transparent;
}
.cp-sidebar-controls {
  padding: 6px 0 2px 0;
  min-height: 36px;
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

list.cp-nav-list {
  background-color: transparent;
  padding: 2px 0;
}
list.cp-nav-list > row {
  border-radius: 11px;
  padding: 7px 9px;
  margin: 1px 0;
  border: 1px solid transparent;
  background-color: transparent;
  font-weight: 400;
  transition: background-color 130ms ease, border-color 130ms ease;
}
list.cp-nav-list > row:hover:not(:selected) {
  background-color: var(--cp-surface);
}
list.cp-nav-list > row:selected {
  background-color: var(--cp-active-bg);
  border-color: var(--cp-active-border);
}
.cp-nav-badge {
  border-radius: 8px;
  background-color: var(--cp-well-bg);
  border: 1px solid var(--cp-well-border);
  color: alpha(@window_fg_color, 0.78);
}
list.cp-nav-list > row:selected .cp-nav-badge {
  background-color: var(--cp-accent);
  border-color: transparent;
  color: #ffffff;
}
.cp-nav-label {
  font-size: 13px;
  font-weight: 500;
}
list.cp-nav-list > row:selected .cp-nav-label {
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
list.cp-nav-list > row:selected .cp-nav-count {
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

/* Home Category Glass Card (2-column balanced 5x2 grid) */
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
.cp-pill-warning {
  background-color: var(--cp-pill-warning-bg);
  color: var(--cp-pill-warning-fg);
}
.cp-window .card.cp-gaming-spotlight {
  padding: 14px 16px;
  border-radius: 14px;
}
.cp-window .card.cp-gaming-spotlight-ready {
  background-color: var(--cp-spotlight-ready-bg);
  border-color: var(--cp-spotlight-ready-border);
}
.cp-window .card.cp-gaming-spotlight-ready image {
  color: var(--cp-pill-installed-fg);
}
.cp-window .card.cp-gaming-spotlight-attention {
  background-color: var(--cp-spotlight-attention-bg);
  border-color: var(--cp-spotlight-attention-border);
}
.cp-window .card.cp-gaming-spotlight-attention image {
  color: var(--cp-pill-warning-fg);
}
"""

_INSTALLED_DISPLAYS: set[int] = set()

TAB_TINT_SLUGS: tuple[str, ...] = (
    "home",
    "security",
    "components",
    "network",
    "hardware",
    "programs",
    "compatibility",
    "appearance",
    "accounts",
    "ai",
    "recovery",
)


def set_window_tab_tint(window: Gtk.Window, slug: str) -> str:
    """Apply one subtle per-tab canvas tint CSS class, removing any prior one."""
    resolved = slug if slug in TAB_TINT_SLUGS else "home"
    target_class = f"cp-tab-{resolved}"
    for candidate in TAB_TINT_SLUGS:
        css_class = f"cp-tab-{candidate}"
        if css_class == target_class:
            window.add_css_class(css_class)
        else:
            window.remove_css_class(css_class)
    return resolved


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


def apply_glass_window(window: Gtk.Window) -> None:
    """Attach Glass Card v1.3 velvet styling and light/dark sync."""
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

    sync_dark()
    dark_handler = style_manager.connect("notify::dark", sync_dark)

    def _cleanup(*_args) -> None:
        try:
            style_manager.disconnect(dark_handler)
        except Exception:
            pass

    window.connect("destroy", _cleanup)
