use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::gio;
use gtk::glib;
use std::cell::{Cell, RefCell};

use crate::application::UfwallApplication;
use crate::glass::{apply_glass_theme, make_status_dot, set_status_dot_color};
use crate::i18n::i18n;
use crate::ufw::backend;
use crate::ufw::health;
use crate::ufw::show_error;
use crate::views::network_audit_view::NetworkAuditView;
use crate::views::overview_view::{
    evaluate_protection_state, format_rule_count, OverviewView, ProtectionKind,
};
use crate::views::ports_logs_view::PortsLogsView;
use crate::views::profiles_view::{count_allowed_profiles, ProfilesView};
use crate::views::rules_view::RulesView;

const BRAND_NAME: &str = "AnduinOS";

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct UfwallWindow {
        pub split_view: RefCell<Option<adw::OverlaySplitView>>,
        pub toast_overlay: RefCell<Option<adw::ToastOverlay>>,
        pub stack: RefCell<Option<gtk::Stack>>,
        pub content_title: RefCell<Option<adw::WindowTitle>>,
        pub refresh_btn: RefCell<Option<gtk::Button>>,
        pub sidebar_list: RefCell<Option<gtk::ListBox>>,

        pub overview_view: RefCell<Option<OverviewView>>,
        pub rules_view: RefCell<Option<RulesView>>,
        pub profiles_view: RefCell<Option<ProfilesView>>,
        pub network_audit_view: RefCell<Option<NetworkAuditView>>,
        pub ports_logs_view: RefCell<Option<PortsLogsView>>,

        pub overview_row: RefCell<Option<gtk::ListBoxRow>>,
        pub rules_row: RefCell<Option<gtk::ListBoxRow>>,
        pub profiles_row: RefCell<Option<gtk::ListBoxRow>>,
        pub audit_row: RefCell<Option<gtk::ListBoxRow>>,
        pub ports_row: RefCell<Option<gtk::ListBoxRow>>,

        pub rules_badge: RefCell<Option<gtk::Label>>,
        pub profiles_badge: RefCell<Option<gtk::Label>>,

        pub sidebar_dot: RefCell<Option<gtk::DrawingArea>>,
        pub sidebar_status_label: RefCell<Option<gtk::Label>>,

        pub refresh_in_flight: Cell<bool>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for UfwallWindow {
        const NAME: &'static str = "UfwallWindow";
        type Type = super::UfwallWindow;
        type ParentType = adw::ApplicationWindow;
    }

    impl ObjectImpl for UfwallWindow {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.setup_ui();
            obj.setup_monitoring();
        }

        fn dispose(&self) {
            if let Some(view) = self.network_audit_view.borrow().as_ref() {
                view.stop_monitoring();
            }
        }
    }

    impl WidgetImpl for UfwallWindow {}
    impl WindowImpl for UfwallWindow {}
    impl ApplicationWindowImpl for UfwallWindow {}
    impl AdwApplicationWindowImpl for UfwallWindow {}
}

glib::wrapper! {
    pub struct UfwallWindow(ObjectSubclass<imp::UfwallWindow>)
        @extends gtk::Widget, gtk::Window, gtk::ApplicationWindow, adw::ApplicationWindow,
        @implements gio::ActionGroup, gio::ActionMap, gtk::Accessible, gtk::Buildable,
                    gtk::ConstraintTarget, gtk::Native, gtk::Root, gtk::ShortcutManager;
}

impl UfwallWindow {
    pub fn new(app: &UfwallApplication) -> Self {
        glib::Object::builder()
            .property("application", app)
            .property("title", i18n("Firewall"))
            .property("default-width", 1070)
            .property("default-height", 770)
            .property("icon-name", "com.anduinos.ufwall")
            .build()
    }

    fn setup_ui(&self) {
        let imp = self.imp();

        apply_glass_theme(self.upcast_ref());

        // Right-side menu button
        let menu_button = gtk::MenuButton::builder()
            .icon_name("open-menu-symbolic")
            .tooltip_text(&i18n("Main Menu"))
            .build();
        let menu_model = gio::Menu::new();
        menu_model.append(Some(&i18n("About")), Some("app.about"));
        menu_button.set_menu_model(Some(&menu_model));

        // Header refresh button (disabled while a refresh is in flight to avoid overlapping Polkit prompts)
        let refresh_btn = gtk::Button::builder()
            .icon_name("view-refresh-symbolic")
            .tooltip_text(&i18n("Refresh"))
            .build();
        let weak_refresh = self.downgrade();
        refresh_btn.connect_clicked(move |_| {
            if let Some(win) = weak_refresh.upgrade() {
                win.refresh_views();
            }
        });

        // Sidebar container — 100% symmetric with Control Panel & Disk Snapshots Manager
        let sidebar_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .css_classes(["ufw-sidebar"])
            .margin_start(12)
            .margin_end(12)
            .margin_bottom(12)
            .build();

        // Auto-collapsing WindowControls(START) for left-side window buttons:
        // zero vertical space when buttons stay on the right; clean dedicated top row when on the left.
        let controls_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .css_classes(["ufw-sidebar-controls"])
            .build();
        let start_controls = gtk::WindowControls::new(gtk::PackType::Start);
        controls_box.append(&start_controls);
        let controls_handle = gtk::WindowHandle::new();
        controls_handle.set_child(Some(&controls_box));

        // Left-aligned Glass Card Brand Lockup (28px icon + Bold "AnduinOS" / Dim "Firewall")
        let brand_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(10)
            .valign(gtk::Align::Center)
            .margin_top(14)
            .margin_bottom(10)
            .margin_start(6)
            .margin_end(6)
            .build();
        let brand_icon = gtk::Image::builder()
            .icon_name("com.anduinos.ufwall")
            .pixel_size(28)
            .build();
        let brand_text = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(1)
            .valign(gtk::Align::Center)
            .build();
        let brand_title = gtk::Label::builder()
            .label(BRAND_NAME)
            .halign(gtk::Align::Start)
            .ellipsize(gtk::pango::EllipsizeMode::End)
            .css_classes(["heading", "ufw-sidebar-title"])
            .build();
        let brand_sub = gtk::Label::builder()
            .label(i18n("Firewall"))
            .halign(gtk::Align::Start)
            .ellipsize(gtk::pango::EllipsizeMode::End)
            .css_classes(["dim-label", "caption", "ufw-sidebar-subtitle"])
            .build();
        brand_text.append(&brand_title);
        brand_text.append(&brand_sub);
        brand_box.append(&brand_icon);
        brand_box.append(&brand_text);

        let sync_start_controls = |handle: &gtk::WindowHandle, brand: &gtk::Box, is_empty: bool| {
            handle.set_visible(!is_empty);
            brand.set_margin_top(if is_empty { 14 } else { 4 });
        };
        sync_start_controls(&controls_handle, &brand_box, start_controls.is_empty());
        let weak_handle = controls_handle.downgrade();
        let weak_brand = brand_box.downgrade();
        start_controls.connect_empty_notify(move |controls| {
            if let (Some(h), Some(b)) = (weak_handle.upgrade(), weak_brand.upgrade()) {
                let empty = controls.is_empty();
                h.set_visible(!empty);
                b.set_margin_top(if empty { 14 } else { 4 });
            }
        });

        let brand_handle = gtk::WindowHandle::new();
        brand_handle.set_child(Some(&brand_box));

        let brand_divider = gtk::Separator::builder()
            .orientation(gtk::Orientation::Horizontal)
            .css_classes(["ufw-sidebar-divider"])
            .margin_start(6)
            .margin_end(6)
            .margin_bottom(8)
            .build();

        // Sidebar Navigation List (2 groups, 5 sections, 28x28 glass icon trays)
        let sidebar_list = gtk::ListBox::builder()
            .css_classes(["navigation-sidebar", "ufw-nav-list"])
            .selection_mode(gtk::SelectionMode::Single)
            .vexpand(true)
            .build();

        sidebar_list.set_header_func(|row, before| {
            if before.is_some() && row.widget_name() == "audit" {
                let sep = gtk::Separator::builder()
                    .orientation(gtk::Orientation::Horizontal)
                    .css_classes(["ufw-sidebar-divider"])
                    .margin_top(6)
                    .margin_bottom(6)
                    .margin_start(8)
                    .margin_end(8)
                    .build();
                row.set_header(Some(&sep));
            } else {
                row.set_header(None::<&gtk::Widget>);
            }
        });

        let create_sidebar_row = |icon_name: &str,
                                  title: &str,
                                  name: &str,
                                  with_badge: bool|
         -> (gtk::ListBoxRow, Option<gtk::Label>) {
            let row_box = gtk::Box::builder()
                .orientation(gtk::Orientation::Horizontal)
                .spacing(10)
                .hexpand(true)
                .valign(gtk::Align::Center)
                .build();

            let icon_tray = gtk::Box::builder()
                .orientation(gtk::Orientation::Horizontal)
                .css_classes(["ufw-nav-badge"])
                .width_request(28)
                .height_request(28)
                .hexpand(false)
                .halign(gtk::Align::Start)
                .valign(gtk::Align::Center)
                .build();
            let icon = gtk::Image::builder()
                .icon_name(icon_name)
                .pixel_size(15)
                .hexpand(true)
                .halign(gtk::Align::Center)
                .valign(gtk::Align::Center)
                .build();
            icon_tray.append(&icon);

            let label = gtk::Label::builder()
                .label(title)
                .css_classes(["ufw-nav-label"])
                .halign(gtk::Align::Start)
                .xalign(0.0)
                .hexpand(true)
                .ellipsize(gtk::pango::EllipsizeMode::End)
                .build();

            row_box.append(&icon_tray);
            row_box.append(&label);

            let badge = if with_badge {
                let pill = gtk::Label::builder()
                    .label("0")
                    .css_classes(["ufw-nav-count", "numeric"])
                    .valign(gtk::Align::Center)
                    .visible(false)
                    .build();
                row_box.append(&pill);
                Some(pill)
            } else {
                None
            };

            let row = gtk::ListBoxRow::builder().child(&row_box).name(name).build();
            (row, badge)
        };

        let (overview_row, _) =
            create_sidebar_row("security-high-symbolic", &i18n("Overview"), "overview", false);
        let (rules_row, rules_badge) =
            create_sidebar_row("view-list-symbolic", &i18n("Rules"), "rules", true);
        let (profiles_row, profiles_badge) = create_sidebar_row(
            "application-x-executable-symbolic",
            &i18n("Profiles"),
            "profiles",
            true,
        );
        let (audit_row, _) = create_sidebar_row(
            "network-transmit-receive-symbolic",
            &i18n("Live Traffic"),
            "audit",
            false,
        );
        let (ports_row, _) = create_sidebar_row(
            "network-server-symbolic",
            &i18n("Ports & Logs"),
            "ports",
            false,
        );

        sidebar_list.append(&overview_row);
        sidebar_list.append(&rules_row);
        sidebar_list.append(&profiles_row);
        sidebar_list.append(&audit_row);
        sidebar_list.append(&ports_row);
        sidebar_list.select_row(Some(&overview_row));

        // Compact single-line sidebar bottom status pill (non-competing with Overview Spotlight)
        let sidebar_dot = make_status_dot(9, ProtectionKind::Unconfirmed.dot_color());
        let sidebar_status_label = gtk::Label::builder()
            .label(i18n("Checking status..."))
            .halign(gtk::Align::Start)
            .hexpand(true)
            .ellipsize(gtk::pango::EllipsizeMode::End)
            .css_classes(["caption", "numeric"])
            .build();

        let status_pill = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .margin_top(8)
            .css_classes(["ufw-sidebar-pill"])
            .build();
        let status_pill_inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .margin_start(12)
            .margin_end(12)
            .margin_top(7)
            .margin_bottom(7)
            .hexpand(true)
            .build();
        status_pill_inner.append(&sidebar_dot);
        status_pill_inner.append(&sidebar_status_label);
        status_pill.append(&status_pill_inner);

        sidebar_box.append(&controls_handle);
        sidebar_box.append(&brand_handle);
        sidebar_box.append(&brand_divider);
        sidebar_box.append(&sidebar_list);
        sidebar_box.append(&status_pill);

        // Content stack & views
        let stack = gtk::Stack::builder()
            .transition_type(gtk::StackTransitionType::Crossfade)
            .build();

        let overview_view = OverviewView::new();
        let rules_view = RulesView::new();
        let profiles_view = ProfilesView::new();
        let audit_view = NetworkAuditView::new();
        let ports_logs_view = PortsLogsView::new();

        stack.add_named(&overview_view, Some("overview"));
        stack.add_named(&rules_view, Some("rules"));
        stack.add_named(&profiles_view, Some("profiles"));
        stack.add_named(&audit_view, Some("audit"));
        stack.add_named(&ports_logs_view, Some("ports"));
        stack.set_visible_child_name("overview");

        let toast_overlay = adw::ToastOverlay::new();
        toast_overlay.set_child(Some(&stack));

        // Wire cross-view navigation, toast, and unified refresh callbacks
        let weak_nav_ov = self.downgrade();
        overview_view.set_on_navigate(move |target| {
            if let Some(win) = weak_nav_ov.upgrade() {
                win.navigate_to(target);
            }
        });
        let weak_ref_ov = self.downgrade();
        overview_view.set_on_refresh_requested(move || {
            if let Some(win) = weak_ref_ov.upgrade() {
                win.refresh_views();
            }
        });

        let weak_nav_rules = self.downgrade();
        rules_view.set_on_navigate(move |target| {
            if let Some(win) = weak_nav_rules.upgrade() {
                win.navigate_to(target);
            }
        });
        let weak_chg_rules = self.downgrade();
        rules_view.set_on_changed(move || {
            if let Some(win) = weak_chg_rules.upgrade() {
                win.refresh_views();
            }
        });

        let weak_chg_prof = self.downgrade();
        profiles_view.set_on_changed(move || {
            if let Some(win) = weak_chg_prof.upgrade() {
                win.refresh_views();
            }
        });

        let weak_toast_overlay = toast_overlay.downgrade();
        audit_view.set_on_toast(move |toast| {
            if let Some(overlay) = weak_toast_overlay.upgrade() {
                overlay.add_toast(toast);
            }
        });
        let weak_chg_audit = self.downgrade();
        audit_view.set_on_rules_changed(move || {
            if let Some(win) = weak_chg_audit.upgrade() {
                win.refresh_views();
            }
        });

        let weak_ov_counts = overview_view.downgrade();
        ports_logs_view.set_on_counts_updated(move |listening, blocked| {
            if let Some(ov) = weak_ov_counts.upgrade() {
                ov.update_activity_counts(listening, blocked);
            }
        });

        // Content HeaderBar: native Libadwaita start/end title buttons automatically follow
        // desktop gtk-decoration-layout (left OR right window controls).
        let content_title = adw::WindowTitle::builder()
            .title(i18n("Overview"))
            .build();
        let content_header = adw::HeaderBar::builder()
            .title_widget(&content_title)
            .show_start_title_buttons(false)
            .show_end_title_buttons(true)
            .build();
        content_header.pack_end(&menu_button);
        content_header.pack_end(&refresh_btn);

        let content_toolbar = adw::ToolbarView::builder()
            .content(&toast_overlay)
            .build();
        content_toolbar.add_top_bar(&content_header);

        // OverlaySplitView
        let split_view = adw::OverlaySplitView::builder()
            .sidebar(&sidebar_box)
            .content(&content_toolbar)
            .max_sidebar_width(260.0)
            .min_sidebar_width(240.0)
            .build();

        // Sidebar toggle button when collapsed
        let toggle_button = gtk::ToggleButton::builder()
            .icon_name("sidebar-show-symbolic")
            .tooltip_text(&i18n("Toggle Sidebar"))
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

        // Adaptive title buttons: when expanded, sidebar WindowControls(START) owns left buttons
        // and content owns end buttons; when collapsed, content owns both start and end buttons.
        split_view
            .bind_property("collapsed", &content_header, "show-start-title-buttons")
            .sync_create()
            .build();

        // Collapse before expanded sidebar + content overflows horizontal bounds.
        let compact = adw::Breakpoint::new(
            adw::BreakpointCondition::parse("max-width: 1050px")
                .expect("the compact window breakpoint must be valid"),
        );
        compact.add_setter(&split_view, "collapsed", Some(&true.to_value()));
        compact.add_setter(&split_view, "show-sidebar", Some(&false.to_value()));
        self.add_breakpoint(compact);

        // Connect sidebar selection to stack and dynamic header title
        let weak_sel = self.downgrade();
        sidebar_list.connect_row_selected(move |_, row| {
            if let (Some(win), Some(row)) = (weak_sel.upgrade(), row) {
                let name = row.widget_name();
                win.activate_section(&name);
            }
        });

        self.set_content(Some(&split_view));

        *imp.split_view.borrow_mut() = Some(split_view);
        *imp.toast_overlay.borrow_mut() = Some(toast_overlay);
        *imp.stack.borrow_mut() = Some(stack);
        *imp.content_title.borrow_mut() = Some(content_title);
        *imp.refresh_btn.borrow_mut() = Some(refresh_btn);
        *imp.sidebar_list.borrow_mut() = Some(sidebar_list);

        *imp.overview_view.borrow_mut() = Some(overview_view);
        *imp.rules_view.borrow_mut() = Some(rules_view);
        *imp.profiles_view.borrow_mut() = Some(profiles_view);
        *imp.network_audit_view.borrow_mut() = Some(audit_view);
        *imp.ports_logs_view.borrow_mut() = Some(ports_logs_view);

        *imp.overview_row.borrow_mut() = Some(overview_row);
        *imp.rules_row.borrow_mut() = Some(rules_row);
        *imp.profiles_row.borrow_mut() = Some(profiles_row);
        *imp.audit_row.borrow_mut() = Some(audit_row);
        *imp.ports_row.borrow_mut() = Some(ports_row);

        *imp.rules_badge.borrow_mut() = rules_badge;
        *imp.profiles_badge.borrow_mut() = profiles_badge;
        *imp.sidebar_dot.borrow_mut() = Some(sidebar_dot);
        *imp.sidebar_status_label.borrow_mut() = Some(sidebar_status_label);

        self.connect_close_request(|win| {
            if let Some(view) = win.imp().network_audit_view.borrow().as_ref() {
                view.stop_monitoring();
            }
            glib::Propagation::Proceed
        });

        // Defer initial refresh until main loop is running (needed for polkit auth dialog)
        let weak = self.downgrade();
        glib::idle_add_local_once(move || {
            if let Some(win) = weak.upgrade() {
                win.refresh_views();
            }
        });
    }

    fn activate_section(&self, name: &str) {
        let imp = self.imp();
        if let Some(stack) = imp.stack.borrow().as_ref() {
            stack.set_visible_child_name(name);
        }
        if name == "audit" {
            if let Some(view) = imp.network_audit_view.borrow().as_ref() {
                view.ensure_monitoring_started();
            }
        }
        if let Some(title) = imp.content_title.borrow().as_ref() {
            let label = match name {
                "rules" => i18n("Rules"),
                "profiles" => i18n("Profiles"),
                "audit" => i18n("Live Traffic"),
                "ports" => i18n("Ports & Logs"),
                _ => i18n("Overview"),
            };
            title.set_title(&label);
        }
        if let Some(split) = imp.split_view.borrow().as_ref() {
            if split.is_collapsed() {
                split.set_show_sidebar(false);
            }
        }
    }

    pub fn navigate_to(&self, name: &str) {
        let imp = self.imp();
        let row = match name {
            "rules" => imp.rules_row.borrow().clone(),
            "profiles" => imp.profiles_row.borrow().clone(),
            "audit" => imp.audit_row.borrow().clone(),
            "ports" => imp.ports_row.borrow().clone(),
            _ => imp.overview_row.borrow().clone(),
        };
        if let (Some(list), Some(r)) = (imp.sidebar_list.borrow().as_ref(), row.as_ref()) {
            if r.is_visible() {
                list.select_row(Some(r));
                return;
            }
        }
        self.activate_section(name);
    }

    fn update_sidebar_pill(&self, kind: ProtectionKind, rules_count: Option<usize>) {
        let imp = self.imp();
        if let Some(dot) = imp.sidebar_dot.borrow().as_ref() {
            set_status_dot_color(dot, kind.dot_color());
        }
        let text = match kind {
            ProtectionKind::Protected => format!(
                "{} · {}",
                i18n("Protected"),
                format_rule_count(rules_count.unwrap_or(0)),
            ),
            ProtectionKind::PermissiveIncoming => format!(
                "{} · {}",
                i18n("Permissive"),
                format_rule_count(rules_count.unwrap_or(0)),
            ),
            ProtectionKind::Inactive => i18n("Protection Off"),
            ProtectionKind::Unconfirmed => i18n("State Unconfirmed"),
            ProtectionKind::Conflict => i18n("Conflict Detected"),
            ProtectionKind::MissingUfw => i18n("UFW Not Installed"),
        };
        if let Some(lbl) = imp.sidebar_status_label.borrow().as_ref() {
            lbl.set_label(&text);
        }
    }

    fn refresh_views(&self) {
        let imp = self.imp();
        if imp.refresh_in_flight.get() {
            return;
        }
        imp.refresh_in_flight.set(true);
        if let Some(btn) = imp.refresh_btn.borrow().as_ref() {
            btn.set_sensitive(false);
        }

        // Non-UFW data refreshes independently without blocking on UFW Polkit auth.
        if let Some(view) = imp.overview_view.borrow().as_ref() {
            view.refresh_mdns();
        }
        if let Some(view) = imp.ports_logs_view.borrow().as_ref() {
            view.refresh_statistics();
        }

        let weak_win = self.downgrade();
        glib::spawn_future_local(async move {
            let (available, report, profiles_res) = tokio::task::spawn_blocking(|| {
                let report = health::inspect();
                let available = health::ufw_available();
                let profiles = backend::read_profiles();
                (available, report, profiles)
            })
            .await
            .unwrap();

            let Some(win) = weak_win.upgrade() else {
                return;
            };
            let imp = win.imp();
            imp.refresh_in_flight.set(false);
            if let Some(btn) = imp.refresh_btn.borrow().as_ref() {
                btn.set_sensitive(true);
            }

            let status_res = if available {
                Some(backend::read_status_from_report(&report))
            } else {
                None
            };
            let status_ok = status_res.as_ref().and_then(|r| r.as_ref().ok());

            let kind = evaluate_protection_state(available, Some(&report), status_ok);
            win.update_sidebar_pill(kind, status_ok.map(|s| s.rules.len()));

            if let Some(view) = imp.overview_view.borrow().as_ref() {
                view.update_state(available, Some(&report), status_ok);
            }

            let active = available && status_ok.map(|s| s.active).unwrap_or(false);
            let logging_enabled = status_ok
                .map(|s| !s.logging.eq_ignore_ascii_case("off") && !s.logging.trim().is_empty())
                .unwrap_or(false);
            if let Some(view) = imp.network_audit_view.borrow().as_ref() {
                view.set_ufw_active(active);
            }
            if let Some(view) = imp.ports_logs_view.borrow().as_ref() {
                view.set_logging_state(active, logging_enabled);
            }
            if let Some(row) = imp.rules_row.borrow().as_ref() {
                row.set_visible(active);
            }
            if let Some(row) = imp.profiles_row.borrow().as_ref() {
                row.set_visible(active);
            }
            if !active {
                if let Some(stack) = imp.stack.borrow().as_ref() {
                    if matches!(
                        stack.visible_child_name().as_deref(),
                        Some("rules" | "profiles")
                    ) {
                        win.navigate_to("overview");
                    }
                }
            }

            // Update Rules view & sidebar count badge
            if let Some(st) = status_ok {
                if let Some(badge) = imp.rules_badge.borrow().as_ref() {
                    badge.set_label(&st.rules.len().to_string());
                    badge.set_visible(st.active);
                }
                if let Some(view) = imp.rules_view.borrow().as_ref() {
                    view.update(st);
                }
                if let Some(view) = imp.profiles_view.borrow().as_ref() {
                    view.update_rules(&st.rules);
                }
            } else if let Some(Err(e)) = &status_res {
                if let Some(badge) = imp.rules_badge.borrow().as_ref() {
                    badge.set_visible(false);
                }
                if report.ufw_status_error.is_some() {
                    show_error(
                        &win,
                        &i18n("Error"),
                        &format!("{}: {}", i18n("Failed to read firewall status"), e),
                    );
                }
            }

            // Update Profiles view & synchronized enabled-profiles count badge
            match profiles_res {
                Ok(profiles) => {
                    let allowed_count = status_ok
                        .map(|st| count_allowed_profiles(&st.rules, &profiles))
                        .unwrap_or(0);
                    if let Some(badge) = imp.profiles_badge.borrow().as_ref() {
                        badge.set_label(&allowed_count.to_string());
                        badge.set_visible(active && allowed_count > 0);
                    }
                    if let Some(view) = imp.profiles_view.borrow().as_ref() {
                        view.update_profiles(profiles);
                    }
                }
                Err(e) => {
                    if let Some(badge) = imp.profiles_badge.borrow().as_ref() {
                        badge.set_visible(false);
                    }
                    show_error(
                        &win,
                        &i18n("Error"),
                        &format!("{}: {}", i18n("Failed to read profiles"), e),
                    );
                }
            }
        });
    }

    fn setup_monitoring(&self) {
        let weak_self = self.downgrade();
        crate::ufw::monitor::UfwMonitor::start(move || {
            if let Some(window) = weak_self.upgrade() {
                window.refresh_views();
            }
        });
    }
}
