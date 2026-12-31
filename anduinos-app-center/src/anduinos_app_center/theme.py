"""Glass Card v1.3 Airy thin-skin tokens, dark/light sync, and window state classes."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gtk

TINT_KEYS: tuple[str, ...] = (
    "work",
    "create",
    "develop",
    "play",
    "chat",
    "utilities",
)

# Glass Card v1.3 Airy thin skin (<=165 non-blank lines; public CSS variables only, zero private selectors).
STORE_CSS = """
window.store-window { --headerbar-bg-color: transparent; --headerbar-backdrop-color: transparent; --headerbar-shade-color: transparent; --headerbar-border-color: transparent; --view-bg-color: transparent; --card-shade-color: transparent; }
window.store-window headerbar, .store-sidebar { background: transparent; box-shadow: none; }

window.store-window.store-dark {
  color: rgba(255, 255, 255, 0.94);
  background-image: linear-gradient(155deg, #131b2a 0%, #101724 56%, #0c121d 100%);
  --sidebar-bg-color: rgb(0 0 0 / 24%);
  --sidebar-backdrop-color: rgb(0 0 0 / 20%);
  --sidebar-shade-color: rgb(0 0 0 / 18%);
  --sidebar-border-color: rgb(255 255 255 / 7%);
  --popover-bg-color: oklch(22% 0.024 255);
  --card-bg-color: rgb(255 255 255 / 5%);
  --store-surface: rgb(255 255 255 / 5%);
  --store-surface-hover: rgb(255 255 255 / 9%);
  --store-nav-hover: rgb(255 255 255 / 4%);
  --store-border: rgb(255 255 255 / 9%);
  --store-border-hover: rgb(255 255 255 / 18%);
  --store-glint: inset 0 1px 0 rgb(255 255 255 / 14%);
  --store-active-bg: rgb(255 255 255 / 11%);
  --store-active-border: rgb(255 255 255 / 16%);
  --store-pill-bg: rgb(255 255 255 / 8%);
  --store-pill-hover: rgb(255 255 255 / 15%);
  --store-muted: rgba(255, 255, 255, 0.65);
  --store-subtle: rgba(255, 255, 255, 0.48);
  --store-well: rgb(0 0 0 / 22%);
  --store-success: #4ade80;
  --store-success-bg: rgb(74 222 128 / 15%);
  --store-warning: #fbbf24;
  --store-danger: #f87171;
}

window.store-window.store-light {
  color: rgba(15, 23, 42, 0.94);
  background-image: linear-gradient(155deg, #f2f5fa 0%, #f6f8fc 56%, #edf1f7 100%);
  --sidebar-bg-color: rgb(15 23 42 / 4%);
  --sidebar-backdrop-color: rgb(15 23 42 / 3%);
  --sidebar-shade-color: rgb(15 23 42 / 6%);
  --sidebar-border-color: rgb(15 23 42 / 8%);
  --popover-bg-color: oklch(99% 0.005 255);
  --card-bg-color: rgb(255 255 255 / 78%);
  --store-surface: rgb(255 255 255 / 78%);
  --store-surface-hover: rgb(255 255 255 / 94%);
  --store-nav-hover: rgb(15 23 42 / 4%);
  --store-border: rgb(15 23 42 / 8%);
  --store-border-hover: rgb(15 23 42 / 16%);
  --store-glint: 0 1px 3px rgb(15 23 42 / 4%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --store-active-bg: rgb(255 255 255 / 88%);
  --store-active-border: rgb(15 23 42 / 12%);
  --store-pill-bg: rgb(15 23 42 / 6%);
  --store-pill-hover: rgb(15 23 42 / 12%);
  --store-muted: rgba(15, 23, 42, 0.66);
  --store-subtle: rgba(15, 23, 42, 0.48);
  --store-well: rgb(15 23 42 / 5%);
  --store-success: #15803d;
  --store-success-bg: rgb(21 128 61 / 12%);
  --store-warning: #b45309;
  --store-danger: #b91c1c;
}

.store-sidebar-divider, .updates-divider, .drawer-divider { background-color: var(--store-border); min-height: 1px; margin: 6px 0; }
.drawer-stat-vdiv { background-color: var(--store-border); min-width: 1px; margin: 2px 0; }
.store-brand-title { font-size: 15px; font-weight: 800; }
.spotlight-search { min-width: 300px; }

list.store-nav-list { background-color: transparent; padding: 2px 0; }
list.navigation-sidebar.store-nav-list > row, list.navigation-sidebar.store-nav-list > row.activatable { min-height: 36px; border-radius: 10px; padding: 2px 10px; margin: 1px 0; border: 1px solid transparent; background-color: transparent; transition: background-color 120ms ease, border-color 120ms ease; }
list.navigation-sidebar.store-nav-list > row.activatable:hover:not(:selected) { background-color: var(--store-nav-hover); }
list.navigation-sidebar.store-nav-list > row:selected, list.navigation-sidebar.store-nav-list > row.activatable:selected:hover { background-color: var(--store-active-bg); border-color: var(--store-active-border); box-shadow: inset 3px 0 0 var(--accent-bg-color); }
list.navigation-sidebar.store-nav-list > row:selected image { color: var(--accent-color); }
list.navigation-sidebar.store-nav-list > row:selected .store-nav-label { font-weight: 700; }
.store-nav-label { font-size: 13px; font-weight: 500; }
.store-nav-cat-hdr, .drawer-stat-label, .collection-eyebrow { font-size: 10.5px; font-weight: 700; letter-spacing: 0.07em; color: var(--store-subtle); }
.hero-eyebrow { font-size: 11px; font-weight: 700; letter-spacing: 0.07em; color: var(--accent-color); }
.store-nav-badge { min-height: 20px; min-width: 20px; padding: 0 7px; border-radius: 999px; font-size: 11.5px; font-weight: 700; }
.seg-bar { border-bottom: none; padding: 2px 0; }
.seg-track { background-color: rgb(0 0 0 / 26%); border: 1px solid rgb(255 255 255 / 9%); border-radius: 999px; padding: 4px; box-shadow: inset 0 1px 2px rgb(0 0 0 / 22%); }
window.store-window.store-light .seg-track { background-color: rgb(15 23 42 / 6%); border-color: rgb(15 23 42 / 8%); box-shadow: none; }
button.seg-tab { background: transparent; border: 1px solid transparent; border-radius: 999px; padding: 5px 15px; min-height: 30px; font-size: 13px; font-weight: 500; color: var(--store-muted); box-shadow: none; transition: background-color 130ms ease, color 130ms ease, border-color 130ms ease; }
button.seg-tab:hover { background-color: rgb(255 255 255 / 6%); color: rgba(255, 255, 255, 0.92); }
window.store-window.store-light button.seg-tab:hover { background-color: rgb(255 255 255 / 55%); color: rgba(15, 23, 42, 0.92); }
button.seg-tab-active { background-color: rgb(255 255 255 / 13%); border-color: rgb(255 255 255 / 18%); color: rgba(255, 255, 255, 0.98); font-weight: 700; box-shadow: 0 2px 6px rgb(0 0 0 / 24%), inset 0 1px 0 rgb(255 255 255 / 18%); }
window.store-window.store-light button.seg-tab-active { background-color: #ffffff; border-color: rgb(15 23 42 / 10%); color: rgba(15, 23, 42, 0.96); font-weight: 700; box-shadow: 0 1px 4px rgb(15 23 42 / 10%); }
.updates-status-title { font-size: 15px; font-weight: 650; }
.updates-row-title { font-size: 13.5px; font-weight: 500; }
.updates-row-sub, .updates-group-title { font-size: 12.5px; font-weight: 400; color: var(--store-muted); }
.updates-group-title { font-weight: 600; }
.updates-sec-inline { font-size: 12.5px; font-weight: 500; color: var(--store-danger); }
.updates-status-ok, .updates-status-pending { min-width: 28px; min-height: 28px; border-radius: 999px; }
.updates-status-ok { background-color: var(--store-success-bg); color: var(--store-success); }
.updates-status-pending { background-color: var(--store-pill-bg); color: var(--accent-color); }
list.updates-boxed-list { background-color: var(--store-surface); border: 1px solid var(--store-border); border-radius: 14px; box-shadow: var(--store-glint); }
list.updates-boxed-list > row { min-height: 56px; padding: 0; border-bottom: 1px solid var(--store-border); background-color: transparent; }
list.updates-boxed-list > row:last-child { border-bottom: none; }

.glass-card, .glass-card-interactive, .cinema-poster-card, .exe-banner-card, .fav-spotlight-card, .shelf-container-emerald, .collection-card-purple, .collection-card-green, .collection-card-blue, .cat-portal-create, .cat-portal-develop, .cat-portal-play, .cat-portal-work, .cat-portal-chat, .cat-portal-utilities { background-color: var(--store-surface); border: 1px solid var(--store-border); border-radius: 14px; box-shadow: var(--store-glint); padding: 0; transition: background-color 130ms ease, border-color 130ms ease; }
.glass-card-interactive:hover, .cinema-poster-card:hover, .collection-card-purple:hover, .collection-card-green:hover, .collection-card-blue:hover, .cat-portal-create:hover, .cat-portal-develop:hover, .cat-portal-play:hover, .cat-portal-work:hover, .cat-portal-chat:hover, .cat-portal-utilities:hover { background-color: var(--store-surface-hover); border-color: var(--store-border-hover); }
.cinema-poster-card, .shelf-container-emerald { border-radius: 18px; }
.hero-glass-card, .hero-glass-aotd, .showcase-hero-create, .showcase-hero-play, .showcase-hero-chat, .showcase-hero-develop, .showcase-hero-work, .showcase-hero-utilities { background-color: transparent; border: 1px solid rgb(255 255 255 / 13%); border-radius: 20px; box-shadow: inset 0 1px 0 rgb(255 255 255 / 16%); padding: 0; }
window.store-window.store-light .hero-glass-card, window.store-window.store-light .hero-glass-aotd, window.store-window.store-light .showcase-hero-create, window.store-window.store-light .showcase-hero-play, window.store-window.store-light .showcase-hero-chat, window.store-window.store-light .showcase-hero-develop, window.store-window.store-light .showcase-hero-work, window.store-window.store-light .showcase-hero-utilities { border-color: rgb(15 23 42 / 10%); box-shadow: 0 2px 10px rgb(15 23 42 / 6%), inset 0 1px 0 rgb(255 255 255 / 92%); }
.updates-reboot-banner { background-color: var(--store-surface); border: 1px solid var(--store-warning); border-radius: 14px; box-shadow: var(--store-glint); }
.drawer-glass-pane { background-color: var(--popover-bg-color); border-left: 1px solid var(--store-border-hover); box-shadow: -12px 0 32px rgb(0 0 0 / 28%); }
window.store-window.store-light .drawer-glass-pane { box-shadow: -10px 0 24px rgb(15 23 42 / 12%); }
.showcase-masthead-icon { min-width: 44px; min-height: 44px; border-radius: 12px; }
.poster-footer { background-color: var(--store-surface); border-top: 1px solid var(--store-border); }
.updates-log-well, .collection-icon-dock { background-color: var(--store-well); border: 1px solid var(--store-border); border-radius: 10px; }
.updates-log-well { padding: 8px 10px; }
.collection-icon-dock { padding: 6px 8px; }
.shot-frame { background-color: transparent; border: 1px solid var(--store-border); border-radius: 12px; }
.shot-frame-frameless, .shot-frame-hero { background-color: transparent; border: none; border-radius: 0; }
.shot-floating-alpha { filter: drop-shadow(0 10px 22px rgb(0 0 0 / 42%)); }
window.store-window.store-light .shot-floating-alpha { filter: drop-shadow(0 8px 18px rgb(15 23 42 / 16%)); }
.shot-window-mount { border-radius: 9px; border: 1px solid rgb(255 255 255 / 16%); box-shadow: 0 8px 22px rgb(0 0 0 / 42%); }
.shot-window-mount-hero { border-radius: 12px; border: 1px solid rgb(255 255 255 / 16%); box-shadow: 0 10px 26px rgb(0 0 0 / 44%); }
window.store-window.store-light .shot-window-mount, window.store-window.store-light .shot-window-mount-hero { border-color: rgb(15 23 42 / 12%); box-shadow: 0 6px 18px rgb(15 23 42 / 15%); }
.shot-window-clip { border-radius: 8px; }
.shot-window-clip-hero { border-radius: 11px; }
window.store-window.store-dark .shot-bright-tamed { filter: brightness(0.93); }
.lightbox-btn { padding: 0; border: none; background: transparent; box-shadow: none; }
textview.updates-log-view, textview.updates-log-view text { background-color: transparent; font-size: 12px; }

.store-hero-title { font-size: 24px; font-weight: 800; letter-spacing: -0.02em; }
.drawer-app-title { font-size: 22px; font-weight: 800; letter-spacing: -0.02em; }
.store-section-title, .collection-title { font-size: 17px; font-weight: 700; }
.drawer-section-title { font-size: 14.5px; font-weight: 700; }
.store-card-title { font-size: 13.5px; font-weight: 600; }
.store-card-summary, .store-muted { font-size: 12.5px; color: var(--store-muted); }
.store-subtle { font-size: 12px; color: var(--store-subtle); }
.chart-rank-num { font-size: 20px; font-weight: 800; color: var(--store-subtle); min-width: 26px; }
.chart-rank-top { font-size: 21px; font-weight: 800; color: var(--accent-color); min-width: 26px; }
.leaderboard-row { border-radius: 10px; padding: 6px 8px; border: 1px solid transparent; transition: background-color 120ms ease; }
.leaderboard-row:hover { background-color: var(--store-surface-hover); border-color: var(--store-border); }

.badge-tag-pill, .badge-verified-pill, .badge-installed-pill, .badge-safe, .badge-standard, .badge-broad, .badge-aotd-pill, .badge-trend-pill, .badge-fav-pill, .badge-new-pill, .badge-updates-alert { background-color: var(--store-pill-bg); color: var(--store-muted); border: 1px solid var(--store-border); border-radius: 999px; padding: 2px 8px; font-size: 11.5px; font-weight: 600; }
.badge-verified, .badge-verified-pill, .badge-standard, .badge-updates-alert, .badge-aotd-pill { color: var(--accent-color); font-weight: 700; }
.badge-installed-pill, .badge-safe, .badge-new-pill, .badge-live-dot { color: var(--store-success); font-weight: 700; }
.badge-broad, .badge-trend-pill { color: var(--store-warning); font-weight: 700; }
.badge-fav-pill { color: var(--store-danger); font-weight: 700; }
.poster-badge-floating, .poster-badge-flame, .poster-badge-violet, .poster-badge-gold, .poster-badge-silver, .poster-badge-bronze { background-color: rgb(15 23 42 / 78%); color: #ffffff; border: 1px solid rgb(255 255 255 / 22%); border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 700; }

button.btn-get-soft, button.quick-chip, button.showcase-nav-btn, button.showcase-slide-chip, button.drawer-back-btn, button.updates-reboot-btn { background-color: var(--store-pill-bg); border: 1px solid var(--store-border); border-radius: 999px; padding: 4px 13px; min-height: 28px; font-size: 12px; font-weight: 600; box-shadow: none; transition: background-color 120ms ease, border-color 120ms ease; }
button.btn-get-soft:hover, button.quick-chip:hover, button.showcase-nav-btn:hover, button.showcase-slide-chip:hover, button.drawer-back-btn:hover, button.updates-reboot-btn:hover { background-color: var(--store-pill-hover); border-color: var(--store-border-hover); }
button.showcase-nav-btn { padding: 0; min-width: 30px; min-height: 30px; }
button.hero-dot-btn { background: transparent; border: none; box-shadow: none; padding: 6px 4px; min-width: 0; min-height: 0; border-radius: 999px; }
button.hero-dot-btn:hover { background: transparent; }
.hero-dot-pip { min-width: 6px; min-height: 6px; border-radius: 999px; background-color: rgb(255 255 255 / 26%); transition: min-width 180ms ease, background-color 150ms ease; }
window.store-window.store-light .hero-dot-pip { background-color: rgb(15 23 42 / 22%); }
button.hero-dot-btn:hover .hero-dot-pip { background-color: rgb(255 255 255 / 55%); }
window.store-window.store-light button.hero-dot-btn:hover .hero-dot-pip { background-color: rgb(15 23 42 / 48%); }
button.hero-dot-active .hero-dot-pip, button.hero-dot-btn.hero-dot-active:hover .hero-dot-pip, window.store-window.store-light button.hero-dot-active .hero-dot-pip, window.store-window.store-light button.hero-dot-btn.hero-dot-active:hover .hero-dot-pip { min-width: 22px; background-color: var(--accent-bg-color); }
button.showcase-slide-chip-active { background-color: var(--store-active-bg); border: 1px solid var(--accent-color); border-radius: 999px; padding: 4px 11px; min-height: 28px; font-size: 12px; font-weight: 700; box-shadow: none; }
button.btn-primary-pill { background-color: var(--accent-bg-color); color: #ffffff; border: 1px solid transparent; border-radius: 999px; padding: 6px 18px; min-height: 30px; font-size: 12px; font-weight: 700; box-shadow: none; }
button.btn-danger-pill { background-color: var(--store-pill-bg); color: var(--store-danger); border: 1px solid var(--store-border); border-radius: 999px; padding: 6px 14px; font-weight: 700; box-shadow: none; }
button.updates-reboot-btn { color: var(--store-warning); font-weight: 700; }
"""

_INSTALLED_DISPLAYS: set[int] = set()


def build_css_provider(*, error_sink: list[str] | None = None) -> Gtk.CssProvider:
    """Create a Gtk.CssProvider loaded with STORE_CSS, capturing any parser diagnostics."""
    provider = Gtk.CssProvider()

    def _on_parsing_error(_prov: Gtk.CssProvider, section: Gtk.CssSection, err: object) -> None:
        msg = f"{section.to_string()}: {err}"
        if error_sink is not None:
            error_sink.append(msg)

    provider.connect("parsing-error", _on_parsing_error)
    provider.load_from_string(STORE_CSS)
    return provider


def install_store_css(
    display: Gdk.Display | None = None,
    *,
    error_sink: list[str] | None = None,
) -> Gtk.CssProvider | None:
    """Install the Glass Card v1.3 Airy stylesheet once per GDK display."""
    target = display or Gdk.Display.get_default()
    if target is None:
        return None
    display_key = hash(target)
    if display_key in _INSTALLED_DISPLAYS and error_sink is None:
        return None
    provider = build_css_provider(error_sink=error_sink)
    if display_key not in _INSTALLED_DISPLAYS:
        Gtk.StyleContext.add_provider_for_display(
            target, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        _INSTALLED_DISPLAYS.add(display_key)
    return provider


def set_window_category_tint(window: Gtk.Window, cat_key: str | None) -> str | None:
    """Track the active category key as a window CSS class, clearing any previous key."""
    resolved = cat_key if cat_key in TINT_KEYS else None
    target_cls = f"tint-{resolved}" if resolved else None
    for key in TINT_KEYS:
        cls = f"tint-{key}"
        if cls == target_cls:
            window.add_css_class(cls)
        else:
            window.remove_css_class(cls)
    return resolved


def apply_store_theme(window: Gtk.Window) -> Callable[[], None]:
    """Attach Glass Card v1.3 Airy styling and live dark/light sync to a window."""
    install_store_css(window.get_display())
    window.add_css_class("store-window")

    style_manager = Adw.StyleManager.get_default()

    def _sync_dark(*_args: object) -> None:
        if style_manager.get_dark():
            window.add_css_class("store-dark")
            window.remove_css_class("store-light")
        else:
            window.add_css_class("store-light")
            window.remove_css_class("store-dark")

    _sync_dark()
    handler_id = style_manager.connect("notify::dark", _sync_dark)

    def _cleanup(*_args: object) -> None:
        nonlocal handler_id
        if handler_id:
            try:
                style_manager.disconnect(handler_id)
            except Exception:
                pass
            handler_id = 0

    window.connect("destroy", _cleanup)
    return _sync_dark
