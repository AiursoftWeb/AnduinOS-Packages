mod advanced_settings;
mod automation_dialog;
mod btrfs_settings;
pub(crate) mod factory_reset;
mod glass;
pub(crate) mod history;
mod snapshot_model;
mod snapshot_page;
pub(crate) use snapshot_page::{launch_system_rollback_from_window, rollback_confirmation};

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::time::Duration;

use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::{gio, glib};
use libadwaita as adw;

use crate::application::SnapshotsManagerApplication;
use crate::file_history_request::HistoryTarget;
use crate::i18n::{tr, trf};
use crate::signal_listener::SnapshotSignalMonitor;

pub use snapshot_model::SnapshotScope;

const MAIN_WINDOW_DEFAULT_WIDTH: i32 = 1120;
const MAIN_WINDOW_DEFAULT_HEIGHT: i32 = 760;

pub fn install_css() {
    glass::install_css();
}

pub fn show_personal_history_target(app: &SnapshotsManagerApplication, target: HistoryTarget) {
    history::show_target(app.upcast_ref(), target);
}

#[derive(Clone, Copy)]
struct NavSpec {
    id: &'static str,
    icon: &'static str,
    title: fn() -> String,
}

const NAV_ITEMS: [NavSpec; 5] = [
    NavSpec {
        id: "system",
        icon: "computer-symbolic",
        title: || tr("System Snapshots"),
    },
    NavSpec {
        id: "home",
        icon: "user-home-symbolic",
        title: || tr("User Data"),
    },
    NavSpec {
        id: "automation",
        icon: "preferences-system-time-symbolic",
        title: || tr("Auto Snapshot Settings"),
    },
    NavSpec {
        id: "disk",
        icon: "drive-harddisk-symbolic",
        title: || tr("Disk Info"),
    },
    NavSpec {
        id: "settings",
        icon: "emblem-system-symbolic",
        title: || tr("Settings"),
    },
];

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct MainWindow {
        pub split_view: RefCell<Option<adw::OverlaySplitView>>,
        pub stack: RefCell<Option<gtk::Stack>>,
        pub header_title: RefCell<Option<gtk::Label>>,
        pub nav_list: RefCell<Option<gtk::ListBox>>,
        pub nav_rows: RefCell<HashMap<&'static str, gtk::ListBoxRow>>,
        pub syncing_nav_selection: Cell<bool>,
        pub system_page: RefCell<Option<snapshot_page::SnapshotPage>>,
        pub home_page: RefCell<Option<snapshot_page::SnapshotPage>>,
        pub automation_page: RefCell<Option<automation_dialog::AutomationPage>>,
        pub disk_page: RefCell<Option<btrfs_settings::DiskInfoPage>>,
        pub settings_page: RefCell<Option<advanced_settings::SettingsPage>>,
        pub system_loaded: Cell<bool>,
        pub home_loaded: Cell<bool>,
        pub automation_loaded: Cell<bool>,
        pub disk_loaded: Cell<bool>,
        pub settings_loaded: Cell<bool>,
        pub signal_monitor: RefCell<Option<SnapshotSignalMonitor>>,
        pub signal_source: RefCell<Option<glib::SourceId>>,
        pub last_system_generation: Cell<u64>,
        pub last_home_generation: Cell<u64>,
        pub space_refreshing: Cell<bool>,
        pub space_revealer: RefCell<Option<gtk::Revealer>>,
        pub space_progress: RefCell<Option<gtk::ProgressBar>>,
        pub space_label: RefCell<Option<gtk::Label>>,
        pub space_free_label: RefCell<Option<gtk::Label>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for MainWindow {
        const NAME: &'static str = "SnapshotsManagerMainWindow";
        type Type = super::MainWindow;
        type ParentType = adw::ApplicationWindow;
    }

    impl ObjectImpl for MainWindow {
        fn dispose(&self) {
            if let Some(source) = self.signal_source.borrow_mut().take() {
                source.remove();
            }
            self.nav_rows.borrow_mut().clear();
            self.nav_list.borrow_mut().take();
            self.system_page.borrow_mut().take();
            self.home_page.borrow_mut().take();
            self.automation_page.borrow_mut().take();
            self.disk_page.borrow_mut().take();
            self.settings_page.borrow_mut().take();
            self.header_title.borrow_mut().take();
            self.stack.borrow_mut().take();
            self.split_view.borrow_mut().take();
            self.signal_monitor.borrow_mut().take();
            self.space_revealer.borrow_mut().take();
            self.space_progress.borrow_mut().take();
            self.space_label.borrow_mut().take();
            self.space_free_label.borrow_mut().take();
        }
    }

    impl WidgetImpl for MainWindow {}
    impl WindowImpl for MainWindow {}
    impl ApplicationWindowImpl for MainWindow {}
    impl AdwApplicationWindowImpl for MainWindow {}
}

glib::wrapper! {
    pub struct MainWindow(ObjectSubclass<imp::MainWindow>)
        @extends gtk::Widget, gtk::Window, gtk::ApplicationWindow, adw::ApplicationWindow,
        @implements gio::ActionGroup, gio::ActionMap, gtk::Accessible, gtk::Buildable,
                    gtk::ConstraintTarget, gtk::Native, gtk::Root, gtk::ShortcutManager;
}

impl MainWindow {
    pub fn new(app: &SnapshotsManagerApplication, monitor: SnapshotSignalMonitor) -> Self {
        let window: Self = glib::Object::builder()
            .property("application", app)
            .property("title", tr("Disk Snapshots Manager"))
            .property("default-width", MAIN_WINDOW_DEFAULT_WIDTH)
            .property("default-height", MAIN_WINDOW_DEFAULT_HEIGHT)
            .property("icon-name", crate::application::APP_ID)
            .build();
        window.setup_ui(monitor);
        window
    }

    pub fn navigate(&self, page_id: &str) {
        let Some(spec) = NAV_ITEMS.iter().find(|item| item.id == page_id) else {
            return;
        };
        if let Some(stack) = self.imp().stack.borrow().as_ref() {
            stack.set_visible_child_name(spec.id);
        }
        if let Some(title) = self.imp().header_title.borrow().as_ref() {
            title.set_label(&(spec.title)());
        }
        if let (Some(nav_list), Some(target_row)) = (
            self.imp().nav_list.borrow().as_ref(),
            self.imp().nav_rows.borrow().get(spec.id),
        ) && nav_list.selected_row().as_ref() != Some(target_row)
        {
            self.imp().syncing_nav_selection.set(true);
            nav_list.select_row(Some(target_row));
            self.imp().syncing_nav_selection.set(false);
        }
        if let Some(split_view) = self.imp().split_view.borrow().as_ref()
            && split_view.is_collapsed()
        {
            split_view.set_show_sidebar(false);
        }
        self.ensure_page_loaded(spec.id);
    }

    fn ensure_page_loaded(&self, page_id: &str) {
        match page_id {
            "system" if !self.imp().system_loaded.replace(true) => {
                if let Some(page) = self.imp().system_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            "home" if !self.imp().home_loaded.replace(true) => {
                if let Some(page) = self.imp().home_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            "automation" if !self.imp().automation_loaded.replace(true) => {
                if let Some(page) = self.imp().automation_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            "disk" if !self.imp().disk_loaded.replace(true) => {
                if let Some(page) = self.imp().disk_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            "settings" if !self.imp().settings_loaded.replace(true) => {
                if let Some(page) = self.imp().settings_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            _ => {}
        }
    }

    pub fn show_advanced_settings(&self) {
        self.navigate("settings");
    }

    pub fn show_information(&self) {
        self.navigate("disk");
    }

    pub fn show_automation(&self, scope: SnapshotScope) {
        if let Some(page) = self.imp().automation_page.borrow().as_ref() {
            page.select_scope(scope);
        }
        self.navigate("automation");
    }

    pub fn begin_factory_reset(&self) {
        self.navigate("system");
        if let Some(page) = self.imp().system_page.borrow().as_ref() {
            page.begin_factory_reset();
        }
    }

    fn setup_ui(&self, monitor: SnapshotSignalMonitor) {
        glass::apply_glass_window(self);

        let toasts = adw::ToastOverlay::new();
        let stack = gtk::Stack::new();
        stack.set_vexpand(true);
        stack.set_transition_type(gtk::StackTransitionType::Crossfade);
        stack.set_transition_duration(150);

        let system = snapshot_page::SnapshotPage::new(self.upcast_ref(), SnapshotScope::System);
        let home = snapshot_page::SnapshotPage::new(self.upcast_ref(), SnapshotScope::Home);
        let automation = automation_dialog::AutomationPage::new(self.upcast_ref(), &toasts);
        let disk = btrfs_settings::DiskInfoPage::new(self.upcast_ref());
        let settings = advanced_settings::SettingsPage::new(self.upcast_ref(), &toasts);

        stack.add_named(system.widget(), Some("system"));
        stack.add_named(home.widget(), Some("home"));
        stack.add_named(automation.widget(), Some("automation"));
        stack.add_named(disk.widget(), Some("disk"));
        stack.add_named(settings.widget(), Some("settings"));
        toasts.set_child(Some(&stack));

        let (sidebar, space_revealer, space_progress, space_label, space_free_label, nav_list, nav_rows) =
            self.build_sidebar();

        let split_view = adw::OverlaySplitView::new();
        split_view.set_min_sidebar_width(264.0);
        split_view.set_max_sidebar_width(304.0);
        split_view.set_sidebar_width_fraction(0.25);
        split_view.set_sidebar(Some(&sidebar));

        let header = adw::HeaderBar::new();
        let sidebar_toggle = gtk::ToggleButton::new();
        sidebar_toggle.set_icon_name("sidebar-show-symbolic");
        sidebar_toggle.set_tooltip_text(Some(&tr("Toggle Sidebar")));
        sidebar_toggle.set_visible(false);
        split_view
            .bind_property("collapsed", &sidebar_toggle, "visible")
            .sync_create()
            .build();
        split_view
            .bind_property("show-sidebar", &sidebar_toggle, "active")
            .bidirectional()
            .sync_create()
            .build();
        header.pack_start(&sidebar_toggle);

        let header_title = gtk::Label::new(Some(&tr("System Snapshots")));
        header_title.add_css_class("bsm-header-title");
        header.set_title_widget(Some(&header_title));

        let menu_model = gio::Menu::new();
        menu_model.append(Some(&tr("About Disk Snapshots Manager")), Some("app.about"));
        let menu_button = gtk::MenuButton::builder()
            .icon_name("open-menu-symbolic")
            .tooltip_text(tr("Main Menu"))
            .menu_model(&menu_model)
            .build();
        header.pack_end(&menu_button);

        let refresh = gtk::Button::from_icon_name("view-refresh-symbolic");
        refresh.set_tooltip_text(Some(&tr("Refresh snapshots")));
        refresh.set_action_name(Some("win.refresh"));
        header.pack_end(&refresh);

        let content_view = adw::ToolbarView::new();
        content_view.add_top_bar(&header);
        content_view.set_content(Some(&toasts));
        split_view.set_content(Some(&content_view));
        self.set_content(Some(&split_view));

        let medium = adw::Breakpoint::new(adw::BreakpointCondition::new_length(
            adw::BreakpointConditionLengthType::MaxWidth,
            1060.0,
            adw::LengthUnit::Sp,
        ));
        system.add_toolbar_wrap_setter(&medium);
        home.add_toolbar_wrap_setter(&medium);
        self.add_breakpoint(medium);

        let narrow = adw::Breakpoint::new(adw::BreakpointCondition::new_length(
            adw::BreakpointConditionLengthType::MaxWidth,
            880.0,
            adw::LengthUnit::Sp,
        ));
        narrow.add_setter(&split_view, "collapsed", Some(&true.to_value()));
        system.add_compact_setters(&narrow);
        home.add_compact_setters(&narrow);
        automation.add_compact_setters(&narrow);
        self.add_breakpoint(narrow);

        *self.imp().split_view.borrow_mut() = Some(split_view);
        *self.imp().stack.borrow_mut() = Some(stack);
        *self.imp().header_title.borrow_mut() = Some(header_title);
        *self.imp().nav_list.borrow_mut() = Some(nav_list);
        *self.imp().nav_rows.borrow_mut() = nav_rows;
        *self.imp().system_page.borrow_mut() = Some(system);
        *self.imp().home_page.borrow_mut() = Some(home);
        *self.imp().automation_page.borrow_mut() = Some(automation);
        *self.imp().disk_page.borrow_mut() = Some(disk);
        *self.imp().settings_page.borrow_mut() = Some(settings);
        *self.imp().space_revealer.borrow_mut() = Some(space_revealer);
        *self.imp().space_progress.borrow_mut() = Some(space_progress);
        *self.imp().space_label.borrow_mut() = Some(space_label);
        *self.imp().space_free_label.borrow_mut() = Some(space_free_label);

        let initial_page = std::env::var("ANDUINOS_BTRFS_SNAPSHOTS_MANAGER_INITIAL_PAGE")
            .ok()
            .filter(|id| NAV_ITEMS.iter().any(|spec| spec.id == id))
            .unwrap_or_else(|| "system".to_string());
        self.install_actions();
        self.start_signal_refresh(monitor);
        self.refresh_filesystem_space();
        self.navigate(&initial_page);
    }

    fn build_sidebar(
        &self,
    ) -> (
        gtk::Box,
        gtk::Revealer,
        gtk::ProgressBar,
        gtk::Label,
        gtk::Label,
        gtk::ListBox,
        HashMap<&'static str, gtk::ListBoxRow>,
    ) {
        let sidebar = gtk::Box::new(gtk::Orientation::Vertical, 0);
        sidebar.add_css_class("bsm-sidebar");
        sidebar.set_margin_start(12);
        sidebar.set_margin_end(12);
        sidebar.set_margin_bottom(12);

        // Mandatory Glass Card start WindowControls contract for left-aligned buttons.
        let controls_box = gtk::Box::new(gtk::Orientation::Horizontal, 0);
        controls_box.add_css_class("bsm-sidebar-controls");
        let start_controls = gtk::WindowControls::new(gtk::PackType::Start);
        controls_box.append(&start_controls);
        let controls_handle = gtk::WindowHandle::new();
        controls_handle.set_child(Some(&controls_box));
        sync_start_controls(&sidebar, &controls_handle, start_controls.is_empty());
        let weak_sidebar = sidebar.downgrade();
        let weak_handle = controls_handle.downgrade();
        start_controls.connect_empty_notify(move |controls| {
            if let (Some(sidebar), Some(handle)) = (weak_sidebar.upgrade(), weak_handle.upgrade()) {
                sync_start_controls(&sidebar, &handle, controls.is_empty());
            }
        });
        sidebar.append(&controls_handle);

        let brand_box = gtk::Box::new(gtk::Orientation::Horizontal, 10);
        brand_box.add_css_class("bsm-sidebar-header");
        brand_box.set_valign(gtk::Align::Center);
        brand_box.set_margin_top(14);
        brand_box.set_margin_bottom(10);
        brand_box.set_margin_start(6);
        brand_box.set_margin_end(6);
        let app_icon = gtk::Image::from_icon_name(crate::application::APP_ID);
        app_icon.set_pixel_size(32);
        app_icon.set_valign(gtk::Align::Center);
        let title_col = gtk::Box::new(gtk::Orientation::Vertical, 2);
        title_col.set_valign(gtk::Align::Center);
        title_col.set_hexpand(true);
        let brand_title = gtk::Label::new(Some(&tr("Disk Snapshots Manager")));
        brand_title.add_css_class("heading");
        brand_title.add_css_class("bsm-sidebar-title");
        brand_title.set_halign(gtk::Align::Start);
        brand_title.set_wrap(true);
        brand_title.set_wrap_mode(gtk::pango::WrapMode::WordChar);
        brand_title.set_lines(2);
        let brand_sub = gtk::Label::new(Some(&tr("AnduinOS Time Machine")));
        brand_sub.add_css_class("dim-label");
        brand_sub.add_css_class("caption");
        brand_sub.add_css_class("bsm-sidebar-subtitle");
        brand_sub.set_halign(gtk::Align::Start);
        brand_sub.set_wrap(true);
        brand_sub.set_wrap_mode(gtk::pango::WrapMode::WordChar);
        brand_sub.set_lines(2);
        title_col.append(&brand_title);
        title_col.append(&brand_sub);
        brand_box.append(&app_icon);
        brand_box.append(&title_col);
        let brand_handle = gtk::WindowHandle::new();
        brand_handle.set_child(Some(&brand_box));
        sidebar.append(&brand_handle);

        let divider = gtk::Separator::new(gtk::Orientation::Horizontal);
        divider.add_css_class("bsm-sidebar-divider");
        divider.set_margin_bottom(6);
        sidebar.append(&divider);

        let nav_list = gtk::ListBox::new();
        nav_list.set_selection_mode(gtk::SelectionMode::Single);
        nav_list.add_css_class("navigation-sidebar");
        nav_list.add_css_class("bsm-nav-list");
        nav_list.set_header_func(|row, before| {
            if before.is_some() && row.index() == 2 {
                let sep = gtk::Separator::new(gtk::Orientation::Horizontal);
                sep.add_css_class("bsm-sidebar-group-divider");
                row.set_header(Some(&sep));
            } else {
                row.set_header(None::<&gtk::Widget>);
            }
        });

        let mut nav_rows = HashMap::new();
        for spec in NAV_ITEMS.iter().copied() {
            let lb_row = gtk::ListBoxRow::new();
            lb_row.set_widget_name(spec.id);

            let row_box = gtk::Box::new(gtk::Orientation::Horizontal, 10);
            row_box.set_hexpand(true);
            row_box.set_halign(gtk::Align::Fill);
            row_box.set_valign(gtk::Align::Center);
            let badge = gtk::Box::new(gtk::Orientation::Horizontal, 0);
            badge.add_css_class("bsm-nav-badge");
            badge.set_size_request(28, 28);
            badge.set_hexpand(false);
            badge.set_halign(gtk::Align::Start);
            badge.set_valign(gtk::Align::Center);
            let icon = gtk::Image::from_icon_name(spec.icon);
            icon.set_pixel_size(15);
            icon.set_hexpand(true);
            icon.set_halign(gtk::Align::Center);
            icon.set_valign(gtk::Align::Center);
            badge.append(&icon);

            let title_text = (spec.title)();
            let label = gtk::Label::new(Some(&title_text));
            label.add_css_class("bsm-nav-label");
            label.set_halign(gtk::Align::Start);
            label.set_wrap(true);
            label.set_wrap_mode(gtk::pango::WrapMode::WordChar);
            label.set_lines(2);
            lb_row.set_tooltip_text(Some(&title_text));

            row_box.append(&badge);
            row_box.append(&label);
            lb_row.set_child(Some(&row_box));

            nav_list.append(&lb_row);
            nav_rows.insert(spec.id, lb_row);
        }

        let weak = self.downgrade();
        nav_list.connect_row_selected(move |_, row| {
            let Some(window) = weak.upgrade() else {
                return;
            };
            if window.imp().syncing_nav_selection.get() {
                return;
            }
            if let Some(row) = row {
                let target = row.widget_name();
                if !target.is_empty() {
                    window.navigate(target.as_str());
                }
            }
        });
        sidebar.append(&nav_list);

        let spacer = gtk::Box::new(gtk::Orientation::Vertical, 0);
        spacer.set_vexpand(true);
        sidebar.append(&spacer);

        let space_card = gtk::Box::new(gtk::Orientation::Vertical, 6);
        space_card.add_css_class("card");
        space_card.add_css_class("bsm-space-card");
        space_card.set_margin_top(10);
        let space_inner = gtk::Box::new(gtk::Orientation::Vertical, 6);
        space_inner.set_margin_top(8);
        space_inner.set_margin_bottom(8);
        space_inner.set_margin_start(10);
        space_inner.set_margin_end(10);
        let space_header = gtk::Box::new(gtk::Orientation::Horizontal, 6);
        let space_icon = gtk::Image::from_icon_name("drive-harddisk-symbolic");
        space_icon.set_pixel_size(14);
        space_icon.add_css_class("dim-label");
        let space_title = gtk::Label::new(Some(&tr("System storage")));
        space_title.add_css_class("caption-heading");
        space_title.add_css_class("bsm-space-title");
        space_title.set_halign(gtk::Align::Start);
        space_title.set_hexpand(true);
        space_header.append(&space_icon);
        space_header.append(&space_title);
        let space_progress = gtk::ProgressBar::new();
        space_progress.set_hexpand(true);
        let space_meta = gtk::Box::new(gtk::Orientation::Horizontal, 6);
        let space_label = gtk::Label::new(None);
        space_label.add_css_class("dim-label");
        space_label.add_css_class("caption");
        space_label.add_css_class("bsm-space-value");
        space_label.set_halign(gtk::Align::Start);
        space_label.set_hexpand(true);
        let space_free_label = gtk::Label::new(None);
        space_free_label.add_css_class("dim-label");
        space_free_label.add_css_class("caption");
        space_free_label.add_css_class("bsm-space-value");
        space_free_label.set_halign(gtk::Align::End);
        space_meta.append(&space_label);
        space_meta.append(&space_free_label);
        space_inner.append(&space_header);
        space_inner.append(&space_progress);
        space_inner.append(&space_meta);
        space_card.append(&space_inner);

        let space_revealer = gtk::Revealer::new();
        space_revealer.set_transition_type(gtk::RevealerTransitionType::Crossfade);
        space_revealer.set_child(Some(&space_card));
        sidebar.append(&space_revealer);

        (
            sidebar,
            space_revealer,
            space_progress,
            space_label,
            space_free_label,
            nav_list,
            nav_rows,
        )
    }

    fn install_actions(&self) {
        let refresh = gio::SimpleAction::new("refresh", None);
        let weak = self.downgrade();
        refresh.connect_activate(move |_, _| {
            if let Some(window) = weak.upgrade() {
                window.refresh_current();
            }
        });
        self.add_action(&refresh);

        let search = gio::SimpleAction::new("search", None);
        let weak = self.downgrade();
        search.connect_activate(move |_, _| {
            if let Some(window) = weak.upgrade()
                && let Some(page) = window.current_snapshot_page()
            {
                page.focus_search();
            }
        });
        self.add_action(&search);

        let create = gio::SimpleAction::new("create", None);
        let weak = self.downgrade();
        create.connect_activate(move |_, _| {
            if let Some(window) = weak.upgrade()
                && let Some(page) = window.current_snapshot_page()
            {
                page.create_snapshot();
            }
        });
        self.add_action(&create);

        let open_automation = gio::SimpleAction::new(
            "open-automation",
            Some(glib::VariantTy::STRING),
        );
        let weak = self.downgrade();
        open_automation.connect_activate(move |_, parameter| {
            if let Some(window) = weak.upgrade() {
                let scope = match parameter.and_then(|v| v.get::<String>()).as_deref() {
                    Some("home") => SnapshotScope::Home,
                    _ => SnapshotScope::System,
                };
                window.show_automation(scope);
            }
        });
        self.add_action(&open_automation);

        let open_disk = gio::SimpleAction::new("open-disk", None);
        let weak = self.downgrade();
        open_disk.connect_activate(move |_, _| {
            if let Some(window) = weak.upgrade() {
                window.navigate("disk");
            }
        });
        self.add_action(&open_disk);

        let open_snapshots = gio::SimpleAction::new(
            "open-snapshots",
            Some(glib::VariantTy::STRING),
        );
        let weak = self.downgrade();
        open_snapshots.connect_activate(move |_, parameter| {
            if let Some(window) = weak.upgrade() {
                let target = match parameter.and_then(|v| v.get::<String>()).as_deref() {
                    Some("home") => "home",
                    _ => "system",
                };
                window.navigate(target);
            }
        });
        self.add_action(&open_snapshots);

        let close = gio::SimpleAction::new("close", None);
        let weak = self.downgrade();
        close.connect_activate(move |_, _| {
            if let Some(window) = weak.upgrade() {
                window.close();
            }
        });
        self.add_action(&close);
    }

    fn visible_page_name(&self) -> Option<String> {
        self.imp()
            .stack
            .borrow()
            .as_ref()
            .and_then(|stack| stack.visible_child_name())
            .map(|name| name.to_string())
    }

    fn current_snapshot_page(&self) -> Option<snapshot_page::SnapshotPage> {
        match self.visible_page_name().as_deref() {
            Some("home") => self.imp().home_page.borrow().clone(),
            Some("system") => self.imp().system_page.borrow().clone(),
            _ => None,
        }
    }

    fn refresh_current(&self) {
        match self.visible_page_name().as_deref() {
            Some("system") => {
                self.imp().system_loaded.set(true);
                if let Some(page) = self.imp().system_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            Some("home") => {
                self.imp().home_loaded.set(true);
                if let Some(page) = self.imp().home_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            Some("automation") => {
                self.imp().automation_loaded.set(true);
                if let Some(page) = self.imp().automation_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            Some("disk") => {
                self.imp().disk_loaded.set(true);
                if let Some(page) = self.imp().disk_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            Some("settings") => {
                self.imp().settings_loaded.set(true);
                if let Some(page) = self.imp().settings_page.borrow().as_ref() {
                    page.refresh();
                }
            }
            _ => {}
        }
        self.refresh_filesystem_space();
    }

    fn refresh_filesystem_space(&self) {
        if self.imp().space_refreshing.replace(true) {
            return;
        }
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(probe_filesystem_space)
                .await
                .map_err(|_| "Filesystem space query stopped unexpectedly".to_string())
                .and_then(|result| result.map_err(|error| error.to_string()));
            let Some(window) = weak.upgrade() else {
                return;
            };
            window.imp().space_refreshing.set(false);
            match result {
                Ok((total, available)) if total > 0 => {
                    let used = total.saturating_sub(available);
                    let free_percent = ((available as f64 / total as f64) * 100.0)
                        .round()
                        .clamp(0.0, 100.0) as u64;
                    let available_tooltip = trf(
                        "{0} available",
                        &[&snapshots_manager_common::format_bytes(available)],
                    );
                    if let Some(progress) = window.imp().space_progress.borrow().as_ref() {
                        progress.set_fraction((used as f64 / total as f64).clamp(0.0, 1.0));
                    }
                    if let Some(label) = window.imp().space_label.borrow().as_ref() {
                        label.set_label(&format!(
                            "{} / {}",
                            snapshots_manager_common::format_bytes(used),
                            snapshots_manager_common::format_bytes(total)
                        ));
                    }
                    if let Some(free_label) = window.imp().space_free_label.borrow().as_ref() {
                        free_label.set_label(&trf("{0}% free", &[&free_percent.to_string()]));
                    }
                    if let Some(revealer) = window.imp().space_revealer.borrow().as_ref() {
                        if let Some(space_card) = revealer.child() {
                            space_card.set_tooltip_text(Some(&available_tooltip));
                        }
                        revealer.set_reveal_child(true);
                    }
                }
                Ok(_) => log::warn!("Filesystem reported a zero total size"),
                Err(error) => log::warn!("Could not query filesystem space: {error}"),
            }
        });
    }

    fn start_signal_refresh(&self, monitor: SnapshotSignalMonitor) {
        self.imp()
            .last_system_generation
            .set(monitor.system_generation());
        self.imp()
            .last_home_generation
            .set(monitor.home_generation());
        *self.imp().signal_monitor.borrow_mut() = Some(monitor);
        let weak = self.downgrade();
        let source = glib::timeout_add_local(Duration::from_millis(250), move || {
            let Some(window) = weak.upgrade() else {
                return glib::ControlFlow::Break;
            };
            let Some(monitor) = window.imp().signal_monitor.borrow().clone() else {
                return glib::ControlFlow::Break;
            };
            let system = monitor.system_generation();
            if system != window.imp().last_system_generation.replace(system)
                && let Some(page) = window.imp().system_page.borrow().as_ref()
            {
                page.refresh();
            }
            let home = monitor.home_generation();
            if home != window.imp().last_home_generation.replace(home)
                && let Some(page) = window.imp().home_page.borrow().as_ref()
            {
                page.refresh();
            }
            glib::ControlFlow::Continue
        });
        *self.imp().signal_source.borrow_mut() = Some(source);
    }
}

fn sync_start_controls(sidebar: &gtk::Box, handle: &gtk::WindowHandle, is_empty: bool) {
    handle.set_visible(!is_empty);
    if is_empty {
        sidebar.remove_css_class("has-start-controls");
    } else {
        sidebar.add_css_class("has-start-controls");
    }
}

fn probe_filesystem_space() -> std::io::Result<(u64, u64)> {
    let path = std::ffi::CString::new("/").expect("the root path contains no NUL byte");
    let mut values = std::mem::MaybeUninit::<libc::statvfs>::uninit();
    if unsafe { libc::statvfs(path.as_ptr(), values.as_mut_ptr()) } != 0 {
        return Err(std::io::Error::last_os_error());
    }
    let values = unsafe { values.assume_init() };
    let total = values
        .f_blocks
        .checked_mul(values.f_frsize)
        .ok_or_else(|| std::io::Error::other("filesystem size overflow"))?;
    let available = values
        .f_bavail
        .checked_mul(values.f_frsize)
        .ok_or_else(|| std::io::Error::other("available space overflow"))?;
    Ok((total, available))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn filesystem_footer_probe_reports_a_bounded_value() {
        let (total, available) = probe_filesystem_space().unwrap();
        assert!(total > 0);
        assert!(available <= total);
    }

    #[test]
    fn sidebar_navigation_contains_five_ordered_sections() {
        let ids: Vec<&str> = NAV_ITEMS.iter().map(|spec| spec.id).collect();
        assert_eq!(ids, vec!["system", "home", "automation", "disk", "settings"]);
    }
}
