use adw::prelude::*;
use gtk::gdk;
use libadwaita as adw;

pub const GLASS_CSS: &str = r#"
/* AnduinOS Glass Card v1.3 — Tier 2 (Focus: thin-skin, native Libadwaita accents & ListBox) */
window.bsm-window {
  --bsm-accent: var(--accent-bg-color);
  --bsm-accent-text: var(--accent-color);
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}

/* Sapphire-Slate Velvet Canvas — Dark Focus (44% sidebar · 11% glint) */
window.bsm-window.bsm-dark {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #3d69a1 22%, transparent) 0%, transparent 54%),
    linear-gradient(45deg, color-mix(in srgb, #0b1019 46%, transparent) 0%, transparent 60%),
    linear-gradient(155deg, #182334 0%, #121a28 56%, #0f1521 100%);
  --sidebar-bg-color: rgb(0 0 0 / 44%);
  --sidebar-backdrop-color: rgb(0 0 0 / 38%);
  --sidebar-shade-color: rgb(0 0 0 / 26%);
  --sidebar-border-color: rgb(255 255 255 / 8%);
  --popover-bg-color: oklch(22% 0.024 255);
  --bsm-surface: rgb(255 255 255 / 5%);
  --bsm-surface-hover: rgb(255 255 255 / 9%);
  --bsm-surface-border: rgb(255 255 255 / 9%);
  --bsm-glint: inset 0 1px 0 rgb(255 255 255 / 11%);
  --bsm-hairline: rgba(255, 255, 255, 0.07);
  --bsm-well-bg: rgba(255, 255, 255, 0.06);
  --bsm-well-border: rgba(255, 255, 255, 0.09);
  --bsm-active-bg: color-mix(in srgb, var(--accent-bg-color) 22%, rgb(255 255 255 / 4%));
  --bsm-active-border: color-mix(in srgb, var(--accent-color) 32%, transparent);
  --bsm-btn-secondary-bg: rgb(255 255 255 / 8%);
  --bsm-btn-secondary-border: rgb(255 255 255 / 16%);
  --bsm-trough-bg: rgba(255, 255, 255, 0.10);
}

/* Cool Mist Velvet Canvas — Light Focus (8% sidebar · 9% elevation) */
window.bsm-window.bsm-light {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #bfd6f6 22%, transparent) 0%, transparent 54%),
    linear-gradient(155deg, #eef2f8 0%, #f5f7fb 58%, #edf1f7 100%);
  --sidebar-bg-color: rgb(15 23 42 / 8%);
  --sidebar-backdrop-color: rgb(15 23 42 / 6%);
  --sidebar-shade-color: rgb(15 23 42 / 9%);
  --sidebar-border-color: rgb(15 23 42 / 10%);
  --popover-bg-color: oklch(99% 0.005 255);
  --bsm-surface: rgb(255 255 255 / 78%);
  --bsm-surface-hover: rgb(255 255 255 / 94%);
  --bsm-surface-border: rgb(15 23 42 / 8%);
  --bsm-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --bsm-hairline: rgba(15, 23, 42, 0.07);
  --bsm-well-bg: rgba(15, 23, 42, 0.045);
  --bsm-well-border: rgba(15, 23, 42, 0.08);
  --bsm-active-bg: color-mix(in srgb, var(--accent-bg-color) 13%, rgb(255 255 255 / 78%));
  --bsm-active-border: color-mix(in srgb, var(--accent-bg-color) 28%, transparent);
  --bsm-btn-secondary-bg: rgb(255 255 255 / 86%);
  --bsm-btn-secondary-border: rgb(15 23 42 / 12%);
  --bsm-trough-bg: rgba(15, 23, 42, 0.10);
}

window.bsm-window headerbar {
  background: transparent;
  box-shadow: none;
}

.bsm-header-title {
  font-size: 14px;
  font-weight: 700;
}

/* Single-layer glass sidebar — .sidebar-pane paints the 1px seam from --sidebar-border-color */
.bsm-sidebar {
  background-color: transparent;
}

.bsm-sidebar-controls {
  padding: 6px 0 2px 0;
  min-height: 36px;
}

.bsm-sidebar-title {
  font-size: 14.5px;
  font-weight: 800;
}

.bsm-sidebar-subtitle {
  font-size: 11.5px;
  opacity: 0.64;
}

.bsm-sidebar-divider {
  background-color: var(--bsm-hairline);
  min-height: 1px;
  margin: 4px 6px 10px 6px;
}

.bsm-sidebar-group-divider {
  background-color: var(--bsm-hairline);
  min-height: 1px;
  margin: 6px 8px;
}

list.bsm-nav-list {
  background-color: transparent;
  padding: 2px 0;
}

list.bsm-nav-list > row {
  border-radius: 12px;
  padding: 8px 10px;
  margin: 2px 0;
  border: 1px solid transparent;
  background-color: transparent;
  font-weight: 400;
  transition: background-color 130ms ease, border-color 130ms ease;
}

list.bsm-nav-list > row:hover:not(:selected) {
  background-color: var(--bsm-surface);
}

list.bsm-nav-list > row:selected {
  background-color: var(--bsm-active-bg);
  border-color: var(--bsm-active-border);
}

.bsm-nav-badge {
  border-radius: 9px;
  background-color: var(--bsm-well-bg);
  border: 1px solid var(--bsm-well-border);
  color: alpha(@window_fg_color, 0.78);
}

list.bsm-nav-list > row:selected .bsm-nav-badge {
  background-color: var(--bsm-accent);
  border-color: transparent;
  color: #ffffff;
}

.bsm-nav-label {
  font-size: 13px;
  font-weight: 500;
}

list.bsm-nav-list > row:selected .bsm-nav-label {
  font-weight: 700;
}

/* Sidebar footer frosted disk-space summary card */
.bsm-space-card {
  background-color: var(--bsm-surface);
  border: 1px solid var(--bsm-surface-border);
  border-radius: 12px;
  padding: 2px;
  box-shadow: var(--bsm-glint);
}

.bsm-space-title {
  font-size: 11.5px;
  font-weight: 700;
  opacity: 0.78;
}

.bsm-space-value {
  font-size: 11px;
  opacity: 0.66;
}

.bsm-space-card progressbar trough {
  min-height: 6px;
  border-radius: 999px;
  background-color: var(--bsm-trough-bg);
}

.bsm-space-card progressbar progress {
  min-height: 6px;
  border-radius: 999px;
  background-color: var(--bsm-accent);
}

/* Glass Card surfaces for snapshot lists and preference groups */
window.bsm-window .bsm-card,
window.bsm-window list.boxed-list,
window.bsm-window preferencesgroup list.boxed-list {
  background-color: var(--bsm-surface);
  border: 1px solid var(--bsm-surface-border);
  border-radius: 14px;
  box-shadow: var(--bsm-glint);
}

window.bsm-window list.boxed-list > row,
window.bsm-window preferencesgroup list.boxed-list > row {
  background-color: transparent;
}

window.bsm-window list.boxed-list > row:hover {
  background-color: var(--bsm-surface-hover);
}

/* Frosted search bar and selection toolbar */
window.bsm-window .bsm-search {
  background-color: var(--bsm-surface);
  background-image: none;
  border: 1px solid var(--bsm-surface-border);
  border-radius: 10px;
  box-shadow: var(--bsm-glint);
  transition: background-color 140ms ease, border-color 140ms ease;
}

window.bsm-window .bsm-search:focus-within {
  background-color: var(--bsm-surface-hover);
  border-color: color-mix(in srgb, var(--bsm-accent) 62%, transparent);
}

.bsm-selection-bar {
  background-color: var(--bsm-surface);
  border: 1px solid var(--bsm-surface-border);
  border-radius: 12px;
  padding: 8px 14px;
  box-shadow: var(--bsm-glint);
}

/* Secondary frosted buttons so actions stay crisp on dark velvet */
button.bsm-btn-secondary,
togglebutton.bsm-btn-secondary,
menubutton.bsm-btn-secondary > button {
  background-color: var(--bsm-btn-secondary-bg);
  border: 1px solid var(--bsm-btn-secondary-border);
  box-shadow: none;
  transition: background-color 130ms ease, border-color 130ms ease;
}

button.bsm-btn-secondary:hover,
togglebutton.bsm-btn-secondary:hover,
menubutton.bsm-btn-secondary > button:hover {
  background-color: var(--bsm-surface-hover);
  border-color: color-mix(in srgb, var(--bsm-accent) 44%, var(--bsm-btn-secondary-border));
}

togglebutton.bsm-btn-secondary:checked {
  background-color: var(--bsm-active-bg);
  border-color: var(--bsm-active-border);
}

/* Segmented scope switcher on Auto Snapshots page */
.bsm-segment {
  background-color: var(--bsm-surface);
  border: 1px solid var(--bsm-surface-border);
  border-radius: 12px;
  padding: 3px;
  box-shadow: var(--bsm-glint);
}

.bsm-segment button {
  min-height: 30px;
  padding: 4px 16px;
  border-radius: 9px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  font-size: 13px;
  font-weight: 600;
  color: alpha(@window_fg_color, 0.78);
  transition: background-color 130ms ease, color 130ms ease;
}

.bsm-segment button:hover {
  background-color: var(--bsm-surface-hover);
  color: @window_fg_color;
}

.bsm-segment button:checked {
  background-color: var(--bsm-accent);
  color: #ffffff;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.22);
}

/* Pill primary buttons */
button.bsm-pill-btn {
  border-radius: 999px;
  padding: 6px 18px;
}

/* Time Machine browser & File Inspector (Glass Card v1.3 additive skin) */
.bsm-hairline {
  background-color: var(--bsm-hairline);
  min-height: 1px;
}

list.bsm-file-list {
  background-color: transparent;
}

list.bsm-file-list > row.bsm-file-row {
  border-radius: 10px;
  border: 1px solid transparent;
  margin: 2px 0;
  background-color: transparent;
  transition: background-color 120ms ease, border-color 120ms ease;
}

window.bsm-window list.bsm-file-list > row.bsm-file-row:hover:not(:selected) {
  background-color: var(--bsm-surface-hover);
}

window.bsm-window list.bsm-file-list > row.bsm-file-row:selected,
window.bsm-window list.bsm-file-list > row.bsm-file-row:selected:hover {
  background-color: var(--bsm-active-bg);
  border-color: var(--bsm-active-border);
  color: inherit;
}

.bsm-file-name {
  font-size: 13px;
  font-weight: 600;
}

.bsm-file-icon {
  border-radius: 8px;
  background-color: var(--bsm-well-bg);
  border: 1px solid var(--bsm-well-border);
}

.bsm-fi-folder {
  background-color: rgb(245 158 11 / 16%);
  color: #f59e0b;
}

.bsm-fi-image {
  background-color: rgb(14 165 233 / 16%);
  color: #38bdf8;
}

.bsm-fi-doc {
  background-color: rgb(59 130 246 / 16%);
  color: #60a5fa;
}

.bsm-fi-code {
  background-color: rgb(16 185 129 / 16%);
  color: #34d399;
}

.bsm-fi-archive {
  background-color: rgb(168 85 247 / 16%);
  color: #c084fc;
}

.bsm-fi-media {
  background-color: rgb(236 72 153 / 16%);
  color: #f472b6;
}

.bsm-fi-file {
  color: alpha(@window_fg_color, 0.78);
}

window.bsm-window.bsm-light .bsm-fi-folder { color: #b45309; }
window.bsm-window.bsm-light .bsm-fi-image { color: #0369a1; }
window.bsm-window.bsm-light .bsm-fi-doc { color: #1d4ed8; }
window.bsm-window.bsm-light .bsm-fi-code { color: #047857; }
window.bsm-window.bsm-light .bsm-fi-archive { color: #7e22ce; }
window.bsm-window.bsm-light .bsm-fi-media { color: #be185d; }

button.bsm-crumb {
  min-height: 26px;
  padding: 2px 10px;
  border-radius: 8px;
  font-size: 12.5px;
  font-weight: 600;
  background-color: var(--bsm-well-bg);
  border: 1px solid var(--bsm-well-border);
  box-shadow: none;
}

button.bsm-crumb:hover {
  background-color: var(--bsm-surface-hover);
}

button.bsm-crumb.bsm-crumb-current {
  background-color: var(--bsm-active-bg);
  border-color: var(--bsm-active-border);
}

.bsm-pill {
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  background-color: var(--bsm-well-bg);
  border: 1px solid var(--bsm-well-border);
}

.bsm-preview-well {
  border-radius: 10px;
  background-color: var(--bsm-well-bg);
  border: 1px solid var(--bsm-well-border);
}

.bsm-mono {
  font-family: monospace;
}

textview.bsm-text-preview,
textview.bsm-text-preview text {
  background-color: transparent;
  font-size: 12px;
}

.bsm-footer-bar {
  background-color: var(--bsm-surface);
  border-top: 1px solid var(--bsm-hairline);
  border-radius: 12px;
  padding: 8px 14px;
  box-shadow: var(--bsm-glint);
}

.bsm-status-ok {
  color: #10b981;
}

.bsm-status-warn {
  color: #f59e0b;
}

.file-history-target {
  background-color: color-mix(in srgb, var(--accent-bg-color) 12%, transparent);
}

/* Wave 2: Timeline switcher, status badges, diff/compare chrome, and warning replace CTA */
.bsm-segment-compact {
  padding: 2px;
  border-radius: 10px;
}

.bsm-segment-compact button {
  min-height: 26px;
  padding: 2px 11px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 600;
}

.bsm-timeline-switcher {
  background-color: var(--bsm-surface);
  border: 1px solid var(--bsm-surface-border);
  border-radius: 10px;
  padding: 2px;
  box-shadow: var(--bsm-glint);
}

.bsm-timeline-switcher button,
.bsm-timeline-switcher menubutton > button {
  min-height: 26px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
}

.bsm-timeline-switcher button:hover,
.bsm-timeline-switcher menubutton > button:hover {
  background-color: var(--bsm-surface-hover);
}

.bsm-badge-deleted {
  background-color: rgba(239, 68, 68, 0.16);
  border-color: rgba(239, 68, 68, 0.36);
  color: #fca5a5;
}

window.bsm-window.bsm-light .bsm-badge-deleted {
  background-color: rgba(239, 68, 68, 0.12);
  border-color: rgba(220, 38, 38, 0.30);
  color: #b91c1c;
}

.bsm-badge-changed {
  background-color: color-mix(in srgb, var(--bsm-accent) 18%, transparent);
  border-color: color-mix(in srgb, var(--bsm-accent) 38%, transparent);
  color: #93c5fd;
}

window.bsm-window.bsm-light .bsm-badge-changed {
  background-color: color-mix(in srgb, var(--bsm-accent) 12%, transparent);
  border-color: color-mix(in srgb, var(--bsm-accent) 32%, transparent);
  color: #1d4ed8;
}

.bsm-badge-unchanged {
  opacity: 0.72;
}

.bsm-badge-live {
  background-color: rgba(16, 185, 129, 0.16);
  border-color: rgba(16, 185, 129, 0.36);
  color: #6ee7b7;
}

window.bsm-window.bsm-light .bsm-badge-live {
  background-color: rgba(16, 185, 129, 0.12);
  border-color: rgba(5, 150, 105, 0.30);
  color: #047857;
}

button.bsm-btn-warning {
  background-color: rgba(245, 158, 11, 0.15);
  border: 1px solid rgba(245, 158, 11, 0.42);
  color: #fcd34d;
  box-shadow: none;
  transition: background-color 130ms ease, border-color 130ms ease;
}

button.bsm-btn-warning:hover {
  background-color: rgba(245, 158, 11, 0.25);
  border-color: rgba(245, 158, 11, 0.62);
}

window.bsm-window.bsm-light button.bsm-btn-warning {
  background-color: rgba(245, 158, 11, 0.14);
  border-color: rgba(217, 119, 6, 0.40);
  color: #92400e;
}

window.bsm-window.bsm-light button.bsm-btn-warning:hover {
  background-color: rgba(245, 158, 11, 0.24);
  border-color: rgba(217, 119, 6, 0.58);
}

.bsm-compare-card {
  border-radius: 8px;
  background-color: var(--bsm-surface);
  border: 1px solid var(--bsm-surface-border);
  padding: 6px;
}

.bsm-live-dot {
  min-width: 8px;
  min-height: 8px;
  border-radius: 999px;
  background-color: #10b981;
}

/* Wave 3: Main window date groups, snapshot row hierarchy, capsules, and status strips */
.bsm-group-heading {
  font-size: 12px;
  font-weight: 700;
  opacity: 0.72;
}

.bsm-snap-title {
  font-size: 14px;
  font-weight: 700;
}

.bsm-snap-icon-well {
  border-radius: 10px;
  background-color: var(--bsm-well-bg);
  border: 1px solid var(--bsm-well-border);
}

.bsm-snap-icon-ready {
  background-color: rgba(16, 185, 129, 0.14);
  border-color: rgba(16, 185, 129, 0.30);
  color: #34d399;
}

window.bsm-window.bsm-light .bsm-snap-icon-ready {
  background-color: rgba(16, 185, 129, 0.12);
  border-color: rgba(5, 150, 105, 0.28);
  color: #047857;
}

.bsm-snap-icon-pinned {
  background-color: color-mix(in srgb, var(--bsm-accent) 16%, transparent);
  border-color: color-mix(in srgb, var(--bsm-accent) 32%, transparent);
  color: #93c5fd;
}

window.bsm-window.bsm-light .bsm-snap-icon-pinned {
  background-color: color-mix(in srgb, var(--bsm-accent) 12%, transparent);
  border-color: color-mix(in srgb, var(--bsm-accent) 28%, transparent);
  color: #1d4ed8;
}

.bsm-snap-icon-factory,
.bsm-snap-icon-warn {
  background-color: rgba(245, 158, 11, 0.14);
  border-color: rgba(245, 158, 11, 0.32);
  color: #fbbf24;
}

window.bsm-window.bsm-light .bsm-snap-icon-factory,
window.bsm-window.bsm-light .bsm-snap-icon-warn {
  background-color: rgba(245, 158, 11, 0.12);
  border-color: rgba(217, 119, 6, 0.30);
  color: #b45309;
}

.bsm-snap-icon-error {
  background-color: rgba(239, 68, 68, 0.15);
  border-color: rgba(239, 68, 68, 0.34);
  color: #f87171;
}

window.bsm-window.bsm-light .bsm-snap-icon-error {
  background-color: rgba(239, 68, 68, 0.12);
  border-color: rgba(220, 38, 38, 0.30);
  color: #b91c1c;
}

.bsm-badge-amber {
  background-color: rgba(245, 158, 11, 0.15);
  border-color: rgba(245, 158, 11, 0.36);
  color: #fcd34d;
}

window.bsm-window.bsm-light .bsm-badge-amber {
  background-color: rgba(245, 158, 11, 0.12);
  border-color: rgba(217, 119, 6, 0.30);
  color: #92400e;
}

.bsm-status-strip {
  background-color: var(--bsm-surface);
  border: 1px solid var(--bsm-surface-border);
  border-radius: 12px;
  padding: 10px 14px;
  box-shadow: var(--bsm-glint);
}

.bsm-status-strip-warn {
  background-color: rgba(245, 158, 11, 0.12);
  border-color: rgba(245, 158, 11, 0.34);
}

window.bsm-window.bsm-light .bsm-status-strip-warn {
  background-color: rgba(245, 158, 11, 0.10);
  border-color: rgba(217, 119, 6, 0.32);
}

.bsm-row-action-btn {
  min-height: 30px;
  padding: 4px 12px;
  font-size: 12.5px;
  font-weight: 600;
}

/* Wave 4: System File History read-only lease header pill and timeline dots */
.bsm-lease-pill {
  padding: 4px 12px;
  font-size: 11.5px;
}

.bsm-timeline-dot {
  min-width: 8px;
  min-height: 8px;
  border-radius: 999px;
  border: 2px solid alpha(@window_fg_color, 0.42);
  background-color: transparent;
}

window.bsm-window list.bsm-file-list > row.bsm-file-row:selected .bsm-timeline-dot {
  border-color: var(--bsm-accent);
  background-color: var(--bsm-accent);
}
"#;

pub fn install_css() {
    let provider = gtk::CssProvider::new();
    provider.load_from_data(GLASS_CSS);
    if let Some(display) = gdk::Display::default() {
        gtk::style_context_add_provider_for_display(
            &display,
            &provider,
            gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
        );
    } else {
        log::warn!("Disk Snapshots Manager started without a graphical display");
    }
}

pub fn apply_glass_window(window: &impl IsA<gtk::Window>) {
    let window = window.as_ref().clone();
    window.add_css_class("bsm-window");

    let style_manager = adw::StyleManager::default();
    sync_dark(&window, style_manager.is_dark());
    let weak_for_dark = window.downgrade();
    let dark_handler = style_manager.connect_dark_notify(move |manager| {
        if let Some(win) = weak_for_dark.upgrade() {
            sync_dark(&win, manager.is_dark());
        }
    });

    let style_manager_cleanup = style_manager.clone();
    let dark_handler = std::cell::RefCell::new(Some(dark_handler));
    window.connect_destroy(move |_| {
        if let Some(handler) = dark_handler.borrow_mut().take() {
            style_manager_cleanup.disconnect(handler);
        }
    });
}

fn sync_dark(window: &gtk::Window, is_dark: bool) {
    if is_dark {
        window.add_css_class("bsm-dark");
        window.remove_css_class("bsm-light");
    } else {
        window.add_css_class("bsm-light");
        window.remove_css_class("bsm-dark");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn glass_css_matches_v13_thin_skin_focus_tokens() {
        for required in [
            "--headerbar-bg-color: transparent;",
            "--view-bg-color: transparent;",
            "--card-shade-color: transparent;",
            "--popover-bg-color: oklch(22% 0.024 255);",
            "--popover-bg-color: oklch(99% 0.005 255);",
            "--sidebar-bg-color: rgb(0 0 0 / 44%);",
            "--sidebar-bg-color: rgb(15 23 42 / 8%);",
            "--bsm-surface: rgb(255 255 255 / 5%);",
            "--bsm-surface: rgb(255 255 255 / 78%);",
            "--bsm-glint: inset 0 1px 0 rgb(255 255 255 / 11%);",
            "--bsm-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);",
            "list.bsm-nav-list > row:selected",
            "window.bsm-window list.bsm-file-list > row.bsm-file-row:selected",
            "color: inherit;",
            "list.boxed-list",
            ".bsm-footer-bar",
            ".file-history-target",
        ] {
            assert!(
                GLASS_CSS.contains(required),
                "GLASS_CSS missing required v1.3 Focus token: {required}"
            );
        }
        for banned in [
            "listbox",
            "border-right:",
            "overlay-split-view > border",
            "popover > arrow",
            "popover > contents",
            "scale slider",
            "scale trough",
            "color-mix(in oklch",
            "--accent-bg-color:",
            "bsm-accent-blue",
        ] {
            assert!(
                !GLASS_CSS.contains(banned),
                "GLASS_CSS must not contain banned v1.3 pattern: {banned}"
            );
        }
    }
}
