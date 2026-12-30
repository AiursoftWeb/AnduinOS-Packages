mod filesystem;
mod health;
mod maintenance;
mod shared;

use adw::prelude::*;
use libadwaita as adw;

use crate::i18n::tr;

#[derive(Clone)]
pub struct DiskInfoPage {
    root: gtk::Box,
    maintenance: maintenance::MaintenanceSection,
    health: health::HealthSection,
    filesystem: filesystem::FilesystemSection,
}

impl DiskInfoPage {
    pub fn new(parent: &adw::ApplicationWindow) -> Self {
        let root = gtk::Box::new(gtk::Orientation::Vertical, 0);
        root.set_vexpand(true);

        let header_box = gtk::Box::new(gtk::Orientation::Vertical, 0);
        header_box.set_margin_top(18);
        header_box.set_margin_bottom(8);
        header_box.set_margin_start(24);
        header_box.set_margin_end(24);

        let tab_bar = gtk::Box::new(gtk::Orientation::Horizontal, 4);
        tab_bar.add_css_class("bsm-segment");
        tab_bar.set_halign(gtk::Align::Start);

        let maintenance_btn = gtk::ToggleButton::with_label(&tr("Maintenance"));
        let health_btn = gtk::ToggleButton::with_label(&tr("Disk Health"));
        health_btn.set_group(Some(&maintenance_btn));
        let filesystem_btn = gtk::ToggleButton::with_label(&tr("File System"));
        filesystem_btn.set_group(Some(&maintenance_btn));
        tab_bar.append(&maintenance_btn);
        tab_bar.append(&health_btn);
        tab_bar.append(&filesystem_btn);
        header_box.append(&tab_bar);

        let header_clamp = adw::Clamp::new();
        header_clamp.set_maximum_size(1000);
        header_clamp.set_tightening_threshold(1000);
        header_clamp.set_child(Some(&header_box));
        root.append(&header_clamp);

        let stack = gtk::Stack::new();
        stack.set_vexpand(true);
        stack.set_transition_type(gtk::StackTransitionType::Crossfade);
        stack.set_transition_duration(150);

        let (maintenance_page, maintenance_box) = build_tab_scroll_container();
        let maintenance = maintenance::append_maintenance_groups(parent, &maintenance_box);
        stack.add_named(&maintenance_page, Some("maintenance"));

        let (health_page, health_box) = build_tab_scroll_container();
        let health = health::append_health_groups(parent, &health_box);
        stack.add_named(&health_page, Some("health"));

        let (filesystem_page, filesystem_box) = build_tab_scroll_container();
        let filesystem = filesystem::append_filesystem_groups(parent, &filesystem_box);
        stack.add_named(&filesystem_page, Some("filesystem"));

        root.append(&stack);

        connect_tab_button(&maintenance_btn, &stack, "maintenance");
        connect_tab_button(&health_btn, &stack, "health");
        connect_tab_button(&filesystem_btn, &stack, "filesystem");

        match std::env::var("ANDUINOS_BTRFS_SNAPSHOTS_MANAGER_DISK_TAB")
            .ok()
            .as_deref()
        {
            Some("health") => {
                health_btn.set_active(true);
                stack.set_visible_child_name("health");
            }
            Some("filesystem") => {
                filesystem_btn.set_active(true);
                stack.set_visible_child_name("filesystem");
            }
            _ => {
                maintenance_btn.set_active(true);
                stack.set_visible_child_name("maintenance");
            }
        }

        Self {
            root,
            maintenance,
            health,
            filesystem,
        }
    }

    pub fn widget(&self) -> &gtk::Widget {
        self.root.upcast_ref()
    }

    pub fn refresh(&self) {
        self.maintenance.refresh();
        self.health.refresh();
        self.filesystem.refresh();
    }
}

fn build_tab_scroll_container() -> (gtk::ScrolledWindow, gtk::Box) {
    let scrolled = gtk::ScrolledWindow::new();
    scrolled.set_overlay_scrolling(true);
    scrolled.set_hscrollbar_policy(gtk::PolicyType::Never);
    scrolled.set_vscrollbar_policy(gtk::PolicyType::Automatic);
    scrolled.set_vexpand(true);

    let container = gtk::Box::new(gtk::Orientation::Vertical, 22);
    container.set_margin_top(12);
    container.set_margin_bottom(28);
    container.set_margin_start(24);
    container.set_margin_end(24);

    let clamp = adw::Clamp::new();
    clamp.set_maximum_size(1000);
    clamp.set_tightening_threshold(1000);
    clamp.set_child(Some(&container));
    scrolled.set_child(Some(&clamp));
    (scrolled, container)
}

fn connect_tab_button(button: &gtk::ToggleButton, stack: &gtk::Stack, page_name: &'static str) {
    let weak_stack = stack.downgrade();
    button.connect_toggled(move |toggle| {
        if toggle.is_active()
            && let Some(stack) = weak_stack.upgrade()
        {
            stack.set_visible_child_name(page_name);
        }
    });
}
