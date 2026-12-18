mod filesystem;
mod health;
mod maintenance;
mod shared;

use adw::prelude::*;
use libadwaita as adw;

#[derive(Clone)]
pub struct DiskInfoPage {
    root: gtk::ScrolledWindow,
    maintenance: maintenance::MaintenanceSection,
    health: health::HealthSection,
    filesystem: filesystem::FilesystemSection,
}

impl DiskInfoPage {
    pub fn new(parent: &adw::ApplicationWindow) -> Self {
        let scrolled = gtk::ScrolledWindow::new();
        scrolled.set_overlay_scrolling(false);
        scrolled.set_hscrollbar_policy(gtk::PolicyType::Never);
        scrolled.set_vscrollbar_policy(gtk::PolicyType::Automatic);
        scrolled.set_vexpand(true);

        let container = gtk::Box::new(gtk::Orientation::Vertical, 24);
        container.set_margin_top(16);
        container.set_margin_bottom(28);
        container.set_margin_start(22);
        container.set_margin_end(22);

        let maintenance = maintenance::append_maintenance_groups(parent, &container);
        let health = health::append_health_groups(parent, &container);
        let filesystem = filesystem::append_filesystem_groups(parent, &container);

        let clamp = adw::Clamp::new();
        clamp.set_maximum_size(880);
        clamp.set_child(Some(&container));
        scrolled.set_child(Some(&clamp));

        Self {
            root: scrolled,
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
