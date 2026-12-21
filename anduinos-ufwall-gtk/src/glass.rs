//! Glass Card v1.3 Focus thin-skin CSS and light/dark state sync.
//!
//! Strictly adheres to AnduinOS Glass Card v1.3 rules and matches the Focus-tier
//! sibling workbenches (`anduinos-control-panel`, `anduinos-btrfs-snapshots-manager`):
//! - Only official public Libadwaita CSS variables (zero private selectors).
//! - Focus tier: Dark sidebar 44% / glint 11%, Light sidebar 8% / elevation 9%.
//! - Sapphire-slate velvet canvas (Dark) & cool-mist velvet canvas (Light).
//! - `boxed-list > row { background-color: transparent; }` so glass surfaces breathe.
//! - Zero hardcoded `--accent-bg-color` overrides (natively tracks GNOME accent).
//! - Zero-CSS degradation safe: structural margins live on GTK widgets,
//!   and status dots are drawn via Cairo.

use adw::prelude::*;

pub const GLASS_CSS: &str = r#"
window.ufw-window {
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
window.ufw-window headerbar {
  background: transparent;
  box-shadow: none;
}
.ufw-sidebar {
  background-color: transparent;
}

window.ufw-window.is-dark {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #3d69a1 22%, transparent) 0%, transparent 54%),
    linear-gradient(45deg, color-mix(in srgb, #0b1019 46%, transparent) 0%, transparent 60%),
    linear-gradient(155deg, #182334 0%, #121a28 56%, #0f1521 100%);
  --sidebar-bg-color: rgb(0 0 0 / 44%);
  --sidebar-backdrop-color: rgb(0 0 0 / 38%);
  --sidebar-shade-color: rgb(0 0 0 / 26%);
  --sidebar-border-color: rgb(255 255 255 / 8%);
  --popover-bg-color: oklch(22% 0.024 255);
  --glass-surface: rgb(255 255 255 / 5%);
  --glass-surface-hover: rgb(255 255 255 / 9%);
  --glass-surface-border: rgb(255 255 255 / 9%);
  --glass-glint: inset 0 1px 0 rgb(255 255 255 / 11%);
  --glass-hairline: rgba(255, 255, 255, 0.07);
  --glass-well-bg: rgba(255, 255, 255, 0.06);
  --glass-well-border: rgba(255, 255, 255, 0.09);
  --glass-active-bg: color-mix(in srgb, var(--accent-bg-color) 22%, rgb(255 255 255 / 4%));
  --glass-active-border: color-mix(in srgb, var(--accent-color) 32%, transparent);
  --ufw-up-color: #33d17a;
  --ufw-down-color: #62a0ea;
}

window.ufw-window.is-light {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #bfd6f6 22%, transparent) 0%, transparent 54%),
    linear-gradient(155deg, #eef2f8 0%, #f5f7fb 58%, #edf1f7 100%);
  --sidebar-bg-color: rgb(15 23 42 / 8%);
  --sidebar-backdrop-color: rgb(15 23 42 / 6%);
  --sidebar-shade-color: rgb(15 23 42 / 9%);
  --sidebar-border-color: rgb(15 23 42 / 10%);
  --popover-bg-color: oklch(99% 0.005 255);
  --glass-surface: rgb(255 255 255 / 78%);
  --glass-surface-hover: rgb(255 255 255 / 94%);
  --glass-surface-border: rgb(15 23 42 / 8%);
  --glass-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --glass-hairline: rgba(15, 23, 42, 0.07);
  --glass-well-bg: rgba(15, 23, 42, 0.045);
  --glass-well-border: rgba(15, 23, 42, 0.08);
  --glass-active-bg: color-mix(in srgb, var(--accent-bg-color) 13%, rgb(255 255 255 / 78%));
  --glass-active-border: color-mix(in srgb, var(--accent-bg-color) 28%, transparent);
  --ufw-up-color: #1f8a53;
  --ufw-down-color: #1c71d8;
}

.ufw-sidebar-controls {
  padding: 6px 0 2px 0;
  min-height: 36px;
}
.ufw-sidebar-title {
  font-size: 15px;
  font-weight: 800;
}
.ufw-sidebar-subtitle {
  font-size: 11.5px;
  opacity: 0.64;
}
.ufw-sidebar-divider {
  background-color: var(--glass-hairline);
  min-height: 1px;
}

window.ufw-window list.ufw-nav-list {
  background-color: transparent;
  padding: 2px 0;
}
window.ufw-window list.ufw-nav-list > row {
  border-radius: 12px;
  padding: 7px 9px;
  margin: 2px 0;
  border: 1px solid transparent;
  background-color: transparent;
  transition: background-color 130ms ease, border-color 130ms ease;
}
window.ufw-window list.ufw-nav-list > row:hover:not(:selected) {
  background-color: var(--glass-surface);
}
window.ufw-window list.ufw-nav-list > row:selected {
  background-color: var(--glass-active-bg);
  border-color: var(--glass-active-border);
}
.ufw-nav-badge {
  border-radius: 9px;
  background-color: var(--glass-well-bg);
  border: 1px solid var(--glass-well-border);
  color: alpha(@window_fg_color, 0.78);
}
window.ufw-window list.ufw-nav-list > row:selected .ufw-nav-badge {
  background-color: var(--accent-bg-color);
  border-color: transparent;
  color: #ffffff;
}
.ufw-nav-label {
  font-size: 13px;
  font-weight: 500;
}
window.ufw-window list.ufw-nav-list > row:selected .ufw-nav-label {
  font-weight: 700;
}
.ufw-nav-count {
  background-color: var(--glass-well-bg);
  color: alpha(@window_fg_color, 0.64);
  border-radius: 999px;
  padding: 1px 7px;
  font-size: 11px;
  font-weight: 600;
}
window.ufw-window list.ufw-nav-list > row:selected .ufw-nav-count {
  background-color: color-mix(in srgb, var(--accent-bg-color) 26%, transparent);
  color: var(--accent-color);
}

window.ufw-window .ufw-sidebar-pill {
  background-color: var(--glass-surface);
  border: 1px solid var(--glass-surface-border);
  border-radius: 999px;
  box-shadow: var(--glass-glint);
}

window.ufw-window .card,
window.ufw-window list.boxed-list,
window.ufw-window preferencesgroup list.boxed-list {
  background-color: var(--glass-surface);
  border: 1px solid var(--glass-surface-border);
  border-radius: 14px;
  box-shadow: var(--glass-glint);
}
window.ufw-window list.boxed-list > row,
window.ufw-window preferencesgroup list.boxed-list > row {
  background-color: transparent;
}

window.ufw-window .ufw-search {
  background-color: var(--glass-surface);
  border: 1px solid var(--glass-surface-border);
  border-radius: 10px;
  box-shadow: none;
  transition: background-color 150ms ease, border-color 150ms ease;
}
window.ufw-window .ufw-search:focus-within {
  background-color: var(--glass-surface-hover);
  border-color: color-mix(in srgb, var(--accent-bg-color) 62%, transparent);
}

window.ufw-window button.ufw-kpi-card {
  background-color: var(--glass-surface);
  border: 1px solid var(--glass-surface-border);
  border-radius: 14px;
  box-shadow: var(--glass-glint);
  padding: 0;
  transition: background-color 140ms ease, border-color 140ms ease;
}
window.ufw-window button.ufw-kpi-card:hover,
window.ufw-window button.ufw-kpi-card:focus-visible {
  background-color: var(--glass-surface-hover);
  border-color: var(--glass-active-border);
}

window.ufw-window .ufw-spotlight {
  border-radius: 14px;
}
window.ufw-window .ufw-spotlight-protected {
  border-color: color-mix(in srgb, #2ec27e 34%, var(--glass-surface-border));
}
window.ufw-window .ufw-spotlight-warning {
  border-color: color-mix(in srgb, #e5a50a 40%, var(--glass-surface-border));
}
window.ufw-window .ufw-spotlight-error {
  border-color: color-mix(in srgb, #e01b24 40%, var(--glass-surface-border));
}

window.ufw-window .ufw-speed-up {
  color: var(--ufw-up-color);
}
window.ufw-window .ufw-speed-down {
  color: var(--ufw-down-color);
}
"#;

pub fn apply_glass_theme(window: &adw::ApplicationWindow) {
    window.add_css_class("ufw-window");

    if let Some(display) = gtk::gdk::Display::default() {
        let provider = gtk::CssProvider::new();
        #[allow(deprecated)]
        provider.load_from_data(GLASS_CSS);
        gtk::style_context_add_provider_for_display(
            &display,
            &provider,
            gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
        );
    }

    let style_manager = adw::StyleManager::default();
    sync_color_scheme(window, style_manager.is_dark());
    let weak_win = window.downgrade();
    style_manager.connect_dark_notify(move |sm| {
        if let Some(win) = weak_win.upgrade() {
            sync_color_scheme(&win, sm.is_dark());
        }
    });
}

fn sync_color_scheme(window: &adw::ApplicationWindow, is_dark: bool) {
    if is_dark {
        window.add_css_class("is-dark");
        window.remove_css_class("is-light");
    } else {
        window.add_css_class("is-light");
        window.remove_css_class("is-dark");
    }
}

/// Draw a solid circular status dot via Cairo (Zero-CSS safe).
pub fn make_status_dot(size: i32, color: (f64, f64, f64)) -> gtk::DrawingArea {
    let dot = gtk::DrawingArea::builder()
        .content_width(size)
        .content_height(size)
        .valign(gtk::Align::Center)
        .halign(gtk::Align::Center)
        .build();
    set_status_dot_color(&dot, color);
    dot
}

pub fn set_status_dot_color(dot: &gtk::DrawingArea, (r, g, b): (f64, f64, f64)) {
    dot.set_draw_func(move |_, cr, w, h| {
        let cx = w as f64 / 2.0;
        let cy = h as f64 / 2.0;
        let radius = (w.min(h) as f64 / 2.0).max(1.0);
        // Subtle outer halo
        cr.set_source_rgba(r, g, b, 0.25);
        cr.arc(cx, cy, radius, 0.0, std::f64::consts::TAU);
        let _ = cr.fill();
        // Crisp inner core
        cr.set_source_rgb(r, g, b);
        cr.arc(cx, cy, (radius * 0.65).max(1.0), 0.0, std::f64::consts::TAU);
        let _ = cr.fill();
    });
    dot.queue_draw();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn glass_css_obeys_v13_thin_skin_guardrails() {
        for banned in [
            "overlay-split-view > border",
            "popover > arrow",
            "popover > contents",
            "scale slider",
            "scale trough",
            "color-mix(in oklch",
            "--accent-bg-color:",
            "backdrop-filter",
        ] {
            assert!(
                !GLASS_CSS.contains(banned),
                "GLASS_CSS must not contain banned v1.3 selector/override: {banned}"
            );
        }
        assert!(GLASS_CSS.contains("--sidebar-bg-color: rgb(0 0 0 / 44%);"));
        assert!(GLASS_CSS.contains("--sidebar-bg-color: rgb(15 23 42 / 8%);"));
        assert!(GLASS_CSS.contains("--glass-glint: inset 0 1px 0 rgb(255 255 255 / 11%);"));
        assert!(GLASS_CSS.contains("--popover-bg-color:"));
        assert!(GLASS_CSS.contains("list.boxed-list > row"));
        assert!(GLASS_CSS.contains("list.ufw-nav-list > row:selected"));
        assert!(GLASS_CSS.contains(".ufw-nav-badge"));
    }
}
