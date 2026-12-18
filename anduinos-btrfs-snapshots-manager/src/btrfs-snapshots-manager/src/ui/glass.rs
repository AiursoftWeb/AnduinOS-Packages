use adw::prelude::*;
use gtk::{gdk, gio};
use libadwaita as adw;

pub const VALID_ACCENTS: [&str; 9] = [
    "blue", "teal", "green", "yellow", "orange", "red", "pink", "purple", "slate",
];

pub const GLASS_CSS: &str = r#"
/* AnduinOS Glass Card v1.2 — Tier 2 (Focus: serious system & recovery tools) */
window.bsm-window {
  --bsm-accent: #3584e4;
  --bsm-accent-text: #78b4f4;
  --accent-bg-color: #3584e4;
  --accent-color: #62a0ea;
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
window.bsm-window.bsm-light {
  --bsm-accent-text: #1c71d8;
  --accent-color: #1c71d8;
}

/* Explicit 9-color GNOME accent palette synced from org.gnome.desktop.interface */
window.bsm-window.bsm-accent-blue   { --bsm-accent: #3584e4; --bsm-accent-text: #78b4f4; --accent-bg-color: #3584e4; --accent-color: #62a0ea; }
window.bsm-window.bsm-accent-teal   { --bsm-accent: #2190a4; --bsm-accent-text: #5ac7db; --accent-bg-color: #2190a4; --accent-color: #4db8cc; }
window.bsm-window.bsm-accent-green  { --bsm-accent: #3a944a; --bsm-accent-text: #6cd07f; --accent-bg-color: #3a944a; --accent-color: #5bc26e; }
window.bsm-window.bsm-accent-yellow { --bsm-accent: #c88800; --bsm-accent-text: #f0be4a; --accent-bg-color: #c88800; --accent-color: #e6ac2e; }
window.bsm-window.bsm-accent-orange { --bsm-accent: #ed5b00; --bsm-accent-text: #ff9852; --accent-bg-color: #ed5b00; --accent-color: #ff8533; }
window.bsm-window.bsm-accent-red    { --bsm-accent: #e62d42; --bsm-accent-text: #ff7c8a; --accent-bg-color: #e62d42; --accent-color: #f66151; }
window.bsm-window.bsm-accent-pink   { --bsm-accent: #d56199; --bsm-accent-text: #f49ac5; --accent-bg-color: #d56199; --accent-color: #ec8ab8; }
window.bsm-window.bsm-accent-purple { --bsm-accent: #9141ac; --bsm-accent-text: #cf7ee0; --accent-bg-color: #9141ac; --accent-color: #c061cb; }
window.bsm-window.bsm-accent-slate  { --bsm-accent: #6f8396; --bsm-accent-text: #a6b9cc; --accent-bg-color: #6f8396; --accent-color: #96aabf; }

window.bsm-window.bsm-light.bsm-accent-blue   { --bsm-accent-text: #1c71d8; --accent-color: #1c71d8; }
window.bsm-window.bsm-light.bsm-accent-teal   { --bsm-accent-text: #167283; --accent-color: #167283; }
window.bsm-window.bsm-light.bsm-accent-green  { --bsm-accent-text: #2b7a3a; --accent-color: #2b7a3a; }
window.bsm-window.bsm-light.bsm-accent-yellow { --bsm-accent-text: #9e6b00; --accent-color: #9e6b00; }
window.bsm-window.bsm-light.bsm-accent-orange { --bsm-accent-text: #c64600; --accent-color: #c64600; }
window.bsm-window.bsm-light.bsm-accent-red    { --bsm-accent-text: #c01c28; --accent-color: #c01c28; }
window.bsm-window.bsm-light.bsm-accent-pink   { --bsm-accent-text: #b43f78; --accent-color: #b43f78; }
window.bsm-window.bsm-light.bsm-accent-purple { --bsm-accent-text: #772e90; --accent-color: #772e90; }
window.bsm-window.bsm-light.bsm-accent-slate  { --bsm-accent-text: #4f6375; --accent-color: #4f6375; }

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

window.bsm-window overlay-split-view > border {
  background: var(--sidebar-border-color);
}

.bsm-header-title {
  font-size: 14px;
  font-weight: 700;
}

/* Single-layer glass sidebar — never set background or border-right here */
.bsm-sidebar {
  background-color: transparent;
  padding: 0 12px 12px 12px;
}

.bsm-sidebar-controls {
  padding: 8px 0 2px 0;
  min-height: 36px;
}

.bsm-sidebar-header {
  padding: 18px 8px 14px 8px;
}

.bsm-sidebar.has-start-controls .bsm-sidebar-header {
  padding-top: 6px;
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

button.bsm-nav-row {
  border-radius: 12px;
  padding: 8px 10px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  font-weight: 400;
  transition: background-color 130ms ease, border-color 130ms ease;
}

button.bsm-nav-row:hover {
  background-color: var(--bsm-surface);
}

button.bsm-nav-row.is-active {
  background-color: var(--bsm-active-bg);
  border-color: var(--bsm-active-border);
}

.bsm-nav-badge {
  border-radius: 9px;
  background-color: var(--bsm-well-bg);
  border: 1px solid var(--bsm-well-border);
  color: alpha(@window_fg_color, 0.78);
}

button.bsm-nav-row.is-active .bsm-nav-badge {
  background-color: var(--bsm-accent);
  border-color: transparent;
  color: #ffffff;
}

.bsm-nav-label {
  font-size: 13px;
  font-weight: 500;
}

button.bsm-nav-row.is-active .bsm-nav-label {
  font-weight: 700;
}

/* Sidebar footer frosted disk-space summary card */
.bsm-space-card {
  background-color: var(--bsm-surface);
  border: 1px solid var(--bsm-surface-border);
  border-radius: 12px;
  padding: 10px 12px;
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

.file-history-target {
  background-color: alpha(@accent_color, 0.12);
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

    sync_accent(&window, &read_gnome_accent());
    let accent_binding = connect_gnome_accent(&window);

    let style_manager_cleanup = style_manager.clone();
    let dark_handler = std::cell::RefCell::new(Some(dark_handler));
    let accent_binding = std::cell::RefCell::new(accent_binding);
    window.connect_destroy(move |_| {
        if let Some(handler) = dark_handler.borrow_mut().take() {
            style_manager_cleanup.disconnect(handler);
        }
        if let Some((settings, handler)) = accent_binding.borrow_mut().take() {
            settings.disconnect(handler);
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

fn sync_accent(window: &gtk::Window, accent: &str) {
    let chosen = if VALID_ACCENTS.contains(&accent) {
        accent
    } else {
        "blue"
    };
    for name in VALID_ACCENTS {
        let class = format!("bsm-accent-{name}");
        if name == chosen {
            window.add_css_class(&class);
        } else {
            window.remove_css_class(&class);
        }
    }
}

fn read_gnome_accent() -> String {
    let Some(source) = gio::SettingsSchemaSource::default() else {
        return "blue".to_string();
    };
    let Some(schema) = source.lookup("org.gnome.desktop.interface", true) else {
        return "blue".to_string();
    };
    if !schema.has_key("accent-color") {
        return "blue".to_string();
    }
    let settings = gio::Settings::new("org.gnome.desktop.interface");
    let value = settings.string("accent-color").trim().to_ascii_lowercase();
    if VALID_ACCENTS.contains(&value.as_str()) {
        value
    } else {
        "blue".to_string()
    }
}

fn connect_gnome_accent(window: &gtk::Window) -> Option<(gio::Settings, glib::SignalHandlerId)> {
    let source = gio::SettingsSchemaSource::default()?;
    let schema = source.lookup("org.gnome.desktop.interface", true)?;
    if !schema.has_key("accent-color") {
        return None;
    }
    let settings = gio::Settings::new("org.gnome.desktop.interface");
    let weak = window.downgrade();
    let handler = settings.connect_changed(Some("accent-color"), move |settings, _| {
        if let Some(win) = weak.upgrade() {
            let value = settings.string("accent-color").trim().to_ascii_lowercase();
            sync_accent(&win, &value);
        }
    });
    Some((settings, handler))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn glass_css_matches_v12_focus_tokens() {
        for required in [
            "--headerbar-bg-color: transparent;",
            "--view-bg-color: transparent;",
            "--card-shade-color: transparent;",
            "overlay-split-view > border",
            "--sidebar-bg-color: rgb(0 0 0 / 44%);",
            "--sidebar-bg-color: rgb(15 23 42 / 8%);",
            "--bsm-surface: rgb(255 255 255 / 5%);",
            "--bsm-surface: rgb(255 255 255 / 78%);",
            "--bsm-glint: inset 0 1px 0 rgb(255 255 255 / 11%);",
            "--bsm-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);",
            "list.boxed-list",
            ".file-history-target",
        ] {
            assert!(
                GLASS_CSS.contains(required),
                "GLASS_CSS missing required v1.2 Focus token: {required}"
            );
        }
        assert!(
            !GLASS_CSS.contains("listbox"),
            "GTK4 CSS node for GtkListBox must be `list`, not `listbox`"
        );
        assert!(
            !GLASS_CSS.contains("border-right:"),
            "Sidebar must not paint border-right; overlay-split-view > border owns the 1px seam"
        );
    }
}
