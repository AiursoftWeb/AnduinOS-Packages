use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::gio;
use gtk::glib;

use std::cell::RefCell;

use crate::application::SwapcontrolApplication;
use crate::glass;
use crate::i18n::i18n;
use crate::swap::resource_protection;
use crate::views::{
    dashboard_view::DashboardView, memory_protection_view::MemoryProtectionView,
    processes_view::ProcessesView, stress_test_view::StressTestView, swap_view::SwapView,
    zram_view::ZramView,
};

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct SwapcontrolWindow {
        pub sidebar_list: RefCell<Option<gtk::ListBox>>,
        pub stack: RefCell<Option<gtk::Stack>>,
        pub dashboard_view: RefCell<Option<DashboardView>>,
        pub processes_view: RefCell<Option<ProcessesView>>,
        pub swap_view: RefCell<Option<SwapView>>,
        pub zram_view: RefCell<Option<ZramView>>,
        pub memory_protection_view: RefCell<Option<MemoryProtectionView>>,
        pub stress_test_view: RefCell<Option<StressTestView>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for SwapcontrolWindow {
        const NAME: &'static str = "SwapcontrolWindow";
        type Type = super::SwapcontrolWindow;
        type ParentType = adw::ApplicationWindow;
    }

    impl ObjectImpl for SwapcontrolWindow {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.setup_ui();
        }
    }

    impl WidgetImpl for SwapcontrolWindow {}
    impl WindowImpl for SwapcontrolWindow {}
    impl ApplicationWindowImpl for SwapcontrolWindow {}
    impl AdwApplicationWindowImpl for SwapcontrolWindow {}
}

glib::wrapper! {
    pub struct SwapcontrolWindow(ObjectSubclass<imp::SwapcontrolWindow>)
        @extends gtk::Widget, gtk::Window, gtk::ApplicationWindow, adw::ApplicationWindow,
        @implements gio::ActionGroup, gio::ActionMap, gtk::Accessible, gtk::Buildable,
                    gtk::ConstraintTarget, gtk::Native, gtk::Root, gtk::ShortcutManager;
}

impl SwapcontrolWindow {
    pub fn new(app: &SwapcontrolApplication) -> Self {
        let (w, h) = std::env::var("ANDUINOS_WINDOW_SIZE")
            .ok()
            .and_then(|s| {
                let (ws, hs) = s.split_once('x')?;
                Some((ws.parse::<i32>().ok()?, hs.parse::<i32>().ok()?))
            })
            .unwrap_or((1280, 720));
        glib::Object::builder()
            .property("application", app)
            .property("title", i18n("Swap Control"))
            .property("default-width", w)
            .property("default-height", h)
            .property("icon-name", "com.anduinos.swapcontrol")
            .build()
    }

    fn setup_ui(&self) {
        let imp = self.imp();

        // Apply canonical Glass Card v1.3 Focus thin-skin
        glass::apply_glass_theme(self.upcast_ref());

        // Menu button (right)
        let menu_button = gtk::MenuButton::builder()
            .icon_name("open-menu-symbolic")
            .build();

        let menu_model = gio::Menu::new();
        menu_model.append(Some(&i18n("About")), Some("app.about"));
        menu_button.set_menu_model(Some(&menu_model));

        // ─── Glass Sidebar with 3 Semantic Groups ────────────────────
        let sidebar_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(8)
            .margin_start(12)
            .margin_end(12)
            .margin_bottom(12)
            .css_classes(["swap-sidebar"])
            .build();

        // Brand identity header
        let brand_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(10)
            .margin_start(6)
            .margin_end(6)
            .margin_top(2)
            .margin_bottom(4)
            .build();
        let brand_icon_name = gtk::gdk::Display::default()
            .map(|d| gtk::IconTheme::for_display(&d))
            .filter(|t| t.has_icon("com.anduinos.swapcontrol"))
            .map(|_| "com.anduinos.swapcontrol")
            .unwrap_or("media-flash-symbolic");
        brand_row.append(
            &gtk::Image::builder()
                .icon_name(brand_icon_name)
                .pixel_size(28)
                .build(),
        );
        let brand_col = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(1)
            .valign(gtk::Align::Center)
            .build();
        brand_col.append(
            &gtk::Label::builder()
                .label(&i18n("Swap Control"))
                .css_classes(["swap-sidebar-title"])
                .halign(gtk::Align::Start)
                .build(),
        );
        brand_col.append(
            &gtk::Label::builder()
                .label(&i18n("Virtual Memory"))
                .css_classes(["swap-sidebar-subtitle"])
                .halign(gtk::Align::Start)
                .build(),
        );
        brand_row.append(&brand_col);
        sidebar_box.append(&brand_row);

        let divider = gtk::Box::builder()
            .css_classes(["swap-sidebar-divider"])
            .margin_bottom(2)
            .build();
        sidebar_box.append(&divider);

        let sidebar_list = gtk::ListBox::builder()
            .css_classes(["swap-nav-list"])
            .selection_mode(gtk::SelectionMode::Single)
            .build();

        // Section headers via GTK native set_header_func (Zero-CSS safe!)
        let hdr_monitor = i18n("MONITOR");
        let hdr_config = i18n("CONFIGURATION");
        let hdr_tools = i18n("TOOLS");
        sidebar_list.set_header_func(move |row, _before| {
            let name = row.widget_name();
            let title = match name.as_str() {
                "dashboard" => Some(hdr_monitor.as_str()),
                "zram" => Some(hdr_config.as_str()),
                "stress" => Some(hdr_tools.as_str()),
                _ => None,
            };
            if let Some(t) = title {
                let lbl = gtk::Label::builder()
                    .label(t)
                    .halign(gtk::Align::Start)
                    .css_classes(["swap-nav-section-header"])
                    .build();
                row.set_header(Some(&lbl));
            } else {
                row.set_header(None::<&gtk::Widget>);
            }
        });

        let create_sidebar_row = |page_name: &str, icon_name: &str, title: &str| -> gtk::ListBoxRow {
            let box_ = gtk::Box::builder()
                .orientation(gtk::Orientation::Horizontal)
                .spacing(10)
                .halign(gtk::Align::Fill)
                .hexpand(true)
                .build();

            let badge = gtk::Box::builder()
                .halign(gtk::Align::Start)
                .valign(gtk::Align::Center)
                .hexpand(false)
                .width_request(28)
                .height_request(28)
                .css_classes(["swap-nav-badge"])
                .build();
            let icon = gtk::Image::builder()
                .icon_name(icon_name)
                .pixel_size(15)
                .halign(gtk::Align::Center)
                .valign(gtk::Align::Center)
                .margin_start(6)
                .margin_end(6)
                .build();
            badge.append(&icon);

            let label = gtk::Label::builder()
                .label(title)
                .halign(gtk::Align::Fill)
                .xalign(0.0)
                .hexpand(true)
                .ellipsize(pango::EllipsizeMode::End)
                .css_classes(["swap-nav-label"])
                .build();

            box_.append(&badge);
            box_.append(&label);

            let row = gtk::ListBoxRow::builder().child(&box_).build();
            row.set_widget_name(page_name);
            row
        };

        let show_memory_protection = resource_protection::should_show_tab();

        // Monitor group
        let dashboard_row =
            create_sidebar_row("dashboard", "computer-symbolic", &i18n("Overview"));
        let processes_row = create_sidebar_row(
            "processes",
            "view-list-symbolic",
            &i18n("Memory Usage"),
        );

        // Configuration group
        let zram_row =
            create_sidebar_row("zram", "media-flash-symbolic", &i18n("Memory Compression"));
        let swap_row =
            create_sidebar_row("swap", "drive-harddisk-symbolic", &i18n("Disk Swap"));

        // Tools group
        let stress_row = create_sidebar_row(
            "stress",
            "applications-engineering-symbolic",
            &i18n("Stress Test"),
        );

        sidebar_list.append(&dashboard_row);
        sidebar_list.append(&processes_row);
        sidebar_list.append(&zram_row);
        sidebar_list.append(&swap_row);
        if show_memory_protection {
            let protection_row = create_sidebar_row(
                "memory-protection",
                "security-high-symbolic",
                &i18n("Memory Protection"),
            );
            sidebar_list.append(&protection_row);
        }
        sidebar_list.append(&stress_row);
        sidebar_list.select_row(Some(&dashboard_row));

        let sidebar_scroll = gtk::ScrolledWindow::builder()
            .hscrollbar_policy(gtk::PolicyType::Never)
            .vscrollbar_policy(gtk::PolicyType::Automatic)
            .vexpand(true)
            .child(&sidebar_list)
            .build();
        sidebar_box.append(&sidebar_scroll);

        let sidebar_header = adw::HeaderBar::builder()
            .show_title(false)
            .show_end_title_buttons(false)
            .show_start_title_buttons(true)
            .build();

        let sidebar_toolbar = adw::ToolbarView::builder().content(&sidebar_box).build();
        sidebar_toolbar.add_top_bar(&sidebar_header);

        // ─── Content Stack ───────────────────────────────────────────
        let stack = gtk::Stack::builder()
            .transition_type(gtk::StackTransitionType::Crossfade)
            .build();

        let dashboard_view = DashboardView::new();
        let processes_view = ProcessesView::new();
        let zram_view = ZramView::new();
        let swap_view = SwapView::new();
        let stress_test_view = StressTestView::new();

        stack.add_named(&dashboard_view, Some("dashboard"));
        stack.add_named(&processes_view, Some("processes"));
        stack.add_named(&zram_view, Some("zram"));
        stack.add_named(&swap_view, Some("swap"));
        let memory_protection_view = if show_memory_protection {
            let view = MemoryProtectionView::new();
            stack.add_named(&view, Some("memory-protection"));
            Some(view)
        } else {
            None
        };
        stack.add_named(&stress_test_view, Some("stress"));

        let content_header = adw::HeaderBar::builder()
            .show_title(false)
            .show_start_title_buttons(false)
            .show_end_title_buttons(true)
            .build();
        content_header.pack_end(&menu_button);

        let content_toolbar = adw::ToolbarView::builder().content(&stack).build();
        content_toolbar.add_top_bar(&content_header);

        let split_view = adw::OverlaySplitView::builder()
            .sidebar(&sidebar_toolbar)
            .content(&content_toolbar)
            .max_sidebar_width(260.0)
            .min_sidebar_width(220.0)
            .build();

        let toggle_button = gtk::ToggleButton::builder()
            .icon_name("sidebar-show-symbolic")
            .build();
        content_header.pack_start(&toggle_button);

        split_view
            .bind_property("show-sidebar", &toggle_button, "active")
            .sync_create()
            .bidirectional()
            .build();

        split_view
            .bind_property("collapsed", &toggle_button, "visible")
            .sync_create()
            .build();

        split_view
            .bind_property("collapsed", &sidebar_header, "show-start-title-buttons")
            .sync_create()
            .invert_boolean()
            .build();

        let compact = adw::Breakpoint::new(
            adw::BreakpointCondition::parse("max-width: 960px")
                .expect("the compact window breakpoint must be valid"),
        );
        compact.add_setter(&split_view, "collapsed", Some(&true.to_value()));
        compact.add_setter(&split_view, "show-sidebar", Some(&false.to_value()));
        self.add_breakpoint(compact);

        let stack_clone = stack.clone();
        let weak_for_switch = self.downgrade();
        sidebar_list.connect_row_selected(move |_, row| {
            if let Some(row) = row {
                let name = row.widget_name();
                stack_clone.set_visible_child_name(name.as_str());
                if let Some(win) = weak_for_switch.upgrade() {
                    win.refresh_views();
                }
            }
        });

        self.set_content(Some(&split_view));

        *imp.sidebar_list.borrow_mut() = Some(sidebar_list);
        *imp.stack.borrow_mut() = Some(stack);
        *imp.dashboard_view.borrow_mut() = Some(dashboard_view);
        *imp.processes_view.borrow_mut() = Some(processes_view);
        *imp.swap_view.borrow_mut() = Some(swap_view);
        *imp.zram_view.borrow_mut() = Some(zram_view);
        *imp.memory_protection_view.borrow_mut() = memory_protection_view;
        *imp.stress_test_view.borrow_mut() = Some(stress_test_view);

        // Initial zero-root data refresh once main loop is running
        let weak = self.downgrade();
        glib::idle_add_local_once(move || {
            if let Some(win) = weak.upgrade() {
                if let Ok(initial_page) = std::env::var("ANDUINOS_INITIAL_PAGE") {
                    if !initial_page.is_empty() {
                        win.select_page(&initial_page);
                    }
                }
                win.refresh_views();
            }
        });
    }

    /// Programmatically navigate to a sidebar page (used by Overview spotlight actions).
    pub fn select_page(&self, page_name: &str) {
        let imp = self.imp();
        if let Some(list) = imp.sidebar_list.borrow().as_ref() {
            let mut idx = 0;
            while let Some(row) = list.row_at_index(idx) {
                if row.widget_name().as_str() == page_name {
                    list.select_row(Some(&row));
                    return;
                }
                idx += 1;
            }
        }
        if let Some(stack) = imp.stack.borrow().as_ref() {
            stack.set_visible_child_name(page_name);
            self.refresh_views();
        }
    }

    pub fn refresh_views(&self) {
        let imp = self.imp();

        let visible = imp
            .stack
            .borrow()
            .as_ref()
            .and_then(|s| s.visible_child_name())
            .map(|n| n.as_str().to_string())
            .unwrap_or_default();
        match visible.as_str() {
            "dashboard" => {
                if let Some(v) = imp.dashboard_view.borrow().as_ref() {
                    v.refresh_data();
                }
            }
            "processes" => {
                if let Some(v) = imp.processes_view.borrow().as_ref() {
                    v.refresh_data();
                }
            }
            "zram" => {
                if let Some(v) = imp.zram_view.borrow().as_ref() {
                    v.refresh_data();
                }
            }
            "swap" => {
                if let Some(v) = imp.swap_view.borrow().as_ref() {
                    v.refresh_data();
                }
            }
            "memory-protection" => {
                if let Some(v) = imp.memory_protection_view.borrow().as_ref() {
                    v.refresh_data();
                }
            }
            "stress" => {
                if let Some(v) = imp.stress_test_view.borrow().as_ref() {
                    v.refresh_data();
                }
            }
            _ => {}
        }
    }
}
