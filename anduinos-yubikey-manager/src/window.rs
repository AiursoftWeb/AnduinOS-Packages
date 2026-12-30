use crate::application::YubiKeyManagerApplication;
use crate::backend;
use crate::device_monitor;
use crate::git_signing;
use crate::glass;
use crate::home::{HomePage, HomeSnapshot};
use crate::i18n::{i18n, i18n_fmt};
use crate::model::{Enrollment, GdmSignInMode, YubiKey};
use crate::passkeys;
use crate::progress_dialog;
use crate::ssh;
use crate::ssh_config;
use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::{gdk, gio, glib};
use std::cell::{Cell, RefCell};
use std::collections::{BTreeSet, HashMap};
use std::rc::Rc;
use std::time::Duration;
use zeroize::Zeroizing;

const YUBIKEY_DEVICE_SVG: &[u8] = include_bytes!("../data/yubikey-device.svg");
const BRAND_NAME: &str = "AnduinOS";

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct YubiKeyManagerWindow {
        pub toast_overlay: RefCell<Option<adw::ToastOverlay>>,
        pub stack: RefCell<Option<gtk::Stack>>,
        pub sidebar: RefCell<Option<gtk::ListBox>>,
        pub login_badge: RefCell<Option<gtk::Label>>,
        pub sudo_badge: RefCell<Option<gtk::Label>>,
        pub ssh_badge: RefCell<Option<gtk::Label>>,
        pub git_badge: RefCell<Option<gtk::Label>>,
        pub sidebar_dot: RefCell<Option<gtk::DrawingArea>>,
        pub sidebar_status_label: RefCell<Option<gtk::Label>>,
        pub home: RefCell<Option<HomePage>>,
        pub login: RefCell<Option<adw::PreferencesPage>>,
        pub sudo: RefCell<Option<adw::PreferencesPage>>,
        pub ssh: RefCell<Option<adw::PreferencesPage>>,
        pub git: RefCell<Option<adw::PreferencesPage>>,
        pub passkeys: RefCell<Option<gtk::Box>>,
        pub login_groups: RefCell<Vec<adw::PreferencesGroup>>,
        pub sudo_groups: RefCell<Vec<adw::PreferencesGroup>>,
        pub ssh_groups: RefCell<Vec<adw::PreferencesGroup>>,
        pub git_groups: RefCell<Vec<adw::PreferencesGroup>>,
        pub home_snapshot: RefCell<Option<HomeSnapshot>>,
        pub home_refreshing: Cell<bool>,
        pub home_device_refreshing: Cell<bool>,
        pub home_device_refresh_pending: Cell<bool>,
        pub home_debounce_source: RefCell<Option<glib::SourceId>>,
        pub home_poll_source: RefCell<Option<glib::SourceId>>,
        pub device_monitor: RefCell<Option<gio::Subprocess>>,
        pub login_refreshing: Cell<bool>,
        pub sudo_refreshing: Cell<bool>,
        pub ssh_refreshing: Cell<bool>,
        pub git_refreshing: Cell<bool>,
        pub passkeys_refreshing: Cell<bool>,
        pub ssh_results: RefCell<HashMap<String, Result<Vec<ssh::ResidentSshCredential>, String>>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for YubiKeyManagerWindow {
        const NAME: &'static str = "YubiKeyManagerWindow";
        type Type = super::YubiKeyManagerWindow;
        type ParentType = adw::ApplicationWindow;
    }

    impl ObjectImpl for YubiKeyManagerWindow {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
        }

        fn dispose(&self) {
            if let Some(source) = self.home_debounce_source.borrow_mut().take() {
                source.remove();
            }
            if let Some(source) = self.home_poll_source.borrow_mut().take() {
                source.remove();
            }
            if let Some(process) = self.device_monitor.borrow_mut().take() {
                process.force_exit();
            }
        }
    }
    impl WidgetImpl for YubiKeyManagerWindow {}
    impl WindowImpl for YubiKeyManagerWindow {}
    impl ApplicationWindowImpl for YubiKeyManagerWindow {}
    impl AdwApplicationWindowImpl for YubiKeyManagerWindow {}
}

glib::wrapper! {
    pub struct YubiKeyManagerWindow(ObjectSubclass<imp::YubiKeyManagerWindow>)
        @extends gtk::Widget, gtk::Window, gtk::ApplicationWindow, adw::ApplicationWindow,
        @implements gio::ActionGroup, gio::ActionMap, gtk::Accessible, gtk::Buildable,
                    gtk::ConstraintTarget, gtk::Native, gtk::Root, gtk::ShortcutManager;
}

impl YubiKeyManagerWindow {
    pub fn new(app: &YubiKeyManagerApplication) -> Self {
        glib::Object::builder()
            .property("application", app)
            .property("title", i18n("AnduinOS YubiKey Security Center"))
            .property("default-width", 1100)
            .property("default-height", 760)
            .property("icon-name", "com.anduinos.yubikeymanager")
            .build()
    }

    pub fn show_toast(&self, title: &str) {
        if let Some(overlay) = self.imp().toast_overlay.borrow().as_ref() {
            let toast = adw::Toast::builder()
                .title(title)
                .timeout(3)
                .build();
            overlay.add_toast(toast);
        }
    }

    fn setup_ui(&self) {
        glass::apply_glass_theme(self.upcast_ref());

        // Sidebar container — 100% pixel-symmetric with Control Panel, Firewall, and Snapshots
        let sidebar_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .css_classes(["yk-sidebar"])
            .margin_start(12)
            .margin_end(12)
            .margin_bottom(12)
            .build();

        // Auto-collapsing WindowControls(START) for left-side window buttons
        let controls_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .css_classes(["yk-sidebar-controls"])
            .build();
        let start_controls = gtk::WindowControls::new(gtk::PackType::Start);
        controls_box.append(&start_controls);
        let controls_handle = gtk::WindowHandle::new();
        controls_handle.set_child(Some(&controls_box));

        // Left-aligned Glass Card Brand Lockup (28px icon + Bold "AnduinOS" / Dim "Security Center")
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
            .icon_name("com.anduinos.yubikeymanager")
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
            .css_classes(["heading", "yk-sidebar-title"])
            .build();
        let brand_sub = gtk::Label::builder()
            .label(i18n("YubiKey Security Center"))
            .halign(gtk::Align::Start)
            .ellipsize(gtk::pango::EllipsizeMode::End)
            .css_classes(["dim-label", "caption", "yk-sidebar-subtitle"])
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
            .css_classes(["yk-sidebar-divider"])
            .margin_start(6)
            .margin_end(6)
            .margin_bottom(8)
            .build();

        // 2-Group (3 + 3) Sidebar Navigation List with 28x28 rounded icon trays & live badges
        let sidebar = gtk::ListBox::builder()
            .css_classes(["navigation-sidebar", "yk-nav-list"])
            .selection_mode(gtk::SelectionMode::Single)
            .vexpand(true)
            .build();
        sidebar.set_header_func(|row, before| {
            if before.is_some() && row.widget_name() == "ssh" {
                let sep = gtk::Separator::builder()
                    .orientation(gtk::Orientation::Horizontal)
                    .css_classes(["yk-sidebar-divider"])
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

        let (home_row, _) = nav_row("go-home-symbolic", &i18n("Overview"), "home", false);
        let (login_row, login_badge) =
            nav_row("system-lock-screen-symbolic", &i18n("Sign-in"), "login", true);
        let (sudo_row, sudo_badge) = nav_row(
            "security-high-symbolic",
            &i18n("Administrator (sudo)"),
            "sudo",
            true,
        );
        let (ssh_row, ssh_badge) =
            nav_row("network-server-symbolic", &i18n("SSH keys"), "ssh", true);
        let (git_row, git_badge) =
            nav_row("document-edit-symbolic", &i18n("Git signing"), "git", true);
        let (passkeys_row, _) =
            nav_row("dialog-password-symbolic", &i18n("Passkeys"), "passkeys", false);

        sidebar.append(&home_row);
        sidebar.append(&login_row);
        sidebar.append(&sudo_row);
        sidebar.append(&ssh_row);
        sidebar.append(&git_row);
        sidebar.append(&passkeys_row);
        sidebar.select_row(Some(&home_row));

        // Bottom single-line live hardware status pill (Zero-CSS safe Cairo dot)
        let sidebar_pill = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .css_classes(["yk-sidebar-pill"])
            .margin_top(8)
            .build();
        let pill_inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .margin_start(12)
            .margin_end(12)
            .margin_top(7)
            .margin_bottom(7)
            .build();
        let sidebar_dot = glass::make_status_dot(10, glass::DOT_MUTED);
        let sidebar_status_label = gtk::Label::builder()
            .label(i18n("Checking YubiKeys…"))
            .css_classes(["caption"])
            .halign(gtk::Align::Start)
            .ellipsize(gtk::pango::EllipsizeMode::End)
            .hexpand(true)
            .build();
        pill_inner.append(&sidebar_dot);
        pill_inner.append(&sidebar_status_label);
        sidebar_pill.append(&pill_inner);

        sidebar_box.append(&controls_handle);
        sidebar_box.append(&brand_handle);
        sidebar_box.append(&brand_divider);
        sidebar_box.append(&sidebar);
        sidebar_box.append(&sidebar_pill);

        let stack = gtk::Stack::builder()
            .transition_type(gtk::StackTransitionType::Crossfade)
            .build();
        let weak = self.downgrade();
        let navigate: Rc<dyn Fn(&str)> = Rc::new(move |target| {
            if let Some(window) = weak.upgrade() {
                window.navigate_to(target);
            }
        });
        let weak = self.downgrade();
        let retry: Rc<dyn Fn()> = Rc::new(move || {
            if let Some(window) = weak.upgrade() {
                window.refresh_home_full();
            }
        });
        let home = HomePage::new(navigate, retry);
        let login = adw::PreferencesPage::builder()
            .title(i18n("Sign-in"))
            .icon_name("system-lock-screen-symbolic")
            .build();
        let sudo = adw::PreferencesPage::builder()
            .title(i18n("Administrator (sudo)"))
            .icon_name("security-high-symbolic")
            .build();
        let ssh = adw::PreferencesPage::builder()
            .title(i18n("SSH keys"))
            .icon_name("network-server-symbolic")
            .build();
        let git = adw::PreferencesPage::builder()
            .title(i18n("Git signing"))
            .icon_name("document-edit-symbolic")
            .build();
        let (passkeys_page, passkeys_status) = build_passkeys_page();
        stack.add_named(home.widget(), Some("home"));
        stack.add_named(&login, Some("login"));
        stack.add_named(&sudo, Some("sudo"));
        stack.add_named(&ssh, Some("ssh"));
        stack.add_named(&git, Some("git"));
        stack.add_named(&passkeys_page, Some("passkeys"));

        let toast_overlay = adw::ToastOverlay::new();
        toast_overlay.set_child(Some(&stack));

        let menu = gio::Menu::new();
        menu.append(Some(&i18n("About")), Some("app.about"));
        let menu_button = gtk::MenuButton::builder()
            .icon_name("open-menu-symbolic")
            .menu_model(&menu)
            .build();
        let header = adw::HeaderBar::builder()
            .show_start_title_buttons(false)
            .show_end_title_buttons(true)
            .build();
        let page_title = adw::WindowTitle::new(&i18n("Overview"), "");
        header.set_title_widget(Some(&page_title));
        header.pack_end(&menu_button);
        let refresh_button = gtk::Button::builder()
            .icon_name("view-refresh-symbolic")
            .tooltip_text(i18n("Refresh connected YubiKeys"))
            .build();
        let weak = self.downgrade();
        refresh_button.connect_clicked(move |_| {
            if let Some(window) = weak.upgrade() {
                window.refresh();
            }
        });
        header.pack_end(&refresh_button);
        let toolbar = adw::ToolbarView::builder().content(&toast_overlay).build();
        toolbar.add_top_bar(&header);

        let split = adw::OverlaySplitView::builder()
            .sidebar(&sidebar_box)
            .content(&toolbar)
            .min_sidebar_width(260.0)
            .max_sidebar_width(260.0)
            .build();
        let toggle = gtk::ToggleButton::builder()
            .icon_name("sidebar-show-symbolic")
            .build();
        header.pack_start(&toggle);
        split
            .bind_property("show-sidebar", &toggle, "active")
            .sync_create()
            .bidirectional()
            .build();
        split
            .bind_property("collapsed", &toggle, "visible")
            .sync_create()
            .build();
        split
            .bind_property("collapsed", &header, "show-start-title-buttons")
            .sync_create()
            .build();

        let compact = adw::Breakpoint::new(
            adw::BreakpointCondition::parse("max-width: 720px")
                .expect("the compact window breakpoint must be valid"),
        );
        compact.add_setter(&split, "collapsed", Some(&true.to_value()));
        compact.add_setter(&split, "show-sidebar", Some(&false.to_value()));
        self.add_breakpoint(compact);

        let stack_clone = stack.clone();
        let page_title_clone = page_title.clone();
        let weak = self.downgrade();
        sidebar.connect_row_selected(move |_, row| {
            if let Some(row) = row {
                let title = match row.index() {
                    0 => i18n("Overview"),
                    1 => i18n("Sign-in"),
                    2 => i18n("Administrator (sudo)"),
                    3 => i18n("SSH keys"),
                    4 => i18n("Git signing"),
                    _ => i18n("Passkeys"),
                };
                page_title_clone.set_title(&title);
                stack_clone.set_visible_child_name(match row.index() {
                    0 => "home",
                    1 => "login",
                    2 => "sudo",
                    3 => "ssh",
                    4 => "git",
                    _ => "passkeys",
                });
                if let Some(window) = weak.upgrade() {
                    window.refresh();
                }
            }
        });

        AdwApplicationWindowExt::set_content(self, Some(&split));
        *self.imp().toast_overlay.borrow_mut() = Some(toast_overlay);
        *self.imp().stack.borrow_mut() = Some(stack);
        *self.imp().sidebar.borrow_mut() = Some(sidebar);
        *self.imp().login_badge.borrow_mut() = login_badge;
        *self.imp().sudo_badge.borrow_mut() = sudo_badge;
        *self.imp().ssh_badge.borrow_mut() = ssh_badge;
        *self.imp().git_badge.borrow_mut() = git_badge;
        *self.imp().sidebar_dot.borrow_mut() = Some(sidebar_dot);
        *self.imp().sidebar_status_label.borrow_mut() = Some(sidebar_status_label);
        *self.imp().home.borrow_mut() = Some(home);
        *self.imp().login.borrow_mut() = Some(login);
        *self.imp().sudo.borrow_mut() = Some(sudo);
        *self.imp().ssh.borrow_mut() = Some(ssh);
        *self.imp().git.borrow_mut() = Some(git);
        *self.imp().passkeys.borrow_mut() = Some(passkeys_status);

        self.start_device_monitor();

        let weak = self.downgrade();
        glib::idle_add_local_once(move || {
            if let Some(window) = weak.upgrade() {
                window.refresh();
            }
        });
    }

    fn refresh(&self) {
        let visible = self
            .imp()
            .stack
            .borrow()
            .as_ref()
            .and_then(|stack| stack.visible_child_name())
            .unwrap_or_default();
        if visible.as_str() == "home" {
            self.refresh_home_full();
        } else if visible.as_str() == "git" {
            self.refresh_git();
        } else if visible.as_str() == "ssh" {
            self.refresh_ssh();
        } else if visible.as_str() == "passkeys" {
            self.refresh_passkeys();
        } else if matches!(visible.as_str(), "login" | "sudo") {
            self.refresh_security_page(visible.as_str());
        }
    }

    fn navigate_to(&self, target: &str) {
        let index = match target {
            "home" => 0,
            "login" => 1,
            "sudo" => 2,
            "ssh" => 3,
            "git" => 4,
            "passkeys" => 5,
            _ => return,
        };
        if let Some(sidebar) = self.imp().sidebar.borrow().as_ref() {
            if let Some(row) = sidebar.row_at_index(index) {
                sidebar.select_row(Some(&row));
            }
        }
    }

    fn refresh_home_full(&self) {
        if self.imp().home_refreshing.replace(true) {
            return;
        }
        if self.imp().home_snapshot.borrow().is_none() {
            if let Some(home) = self.imp().home.borrow().as_ref() {
                home.show_loading();
            }
        }
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(|| {
                let username = backend::current_user().unwrap_or_else(|_| i18n("unknown"));
                let state = backend::security_state();
                HomeSnapshot {
                    devices: backend::list_yubikeys_fast(),
                    gdm_mode: state.gdm_sign_in_mode(),
                    passwordless_sudo: state.passwordless_sudo_for(&username),
                    enrollments: state.enrollments,
                    git_status: git_signing::status(),
                    username,
                }
            })
            .await;
            let Some(window) = weak.upgrade() else {
                return;
            };
            window.imp().home_refreshing.set(false);
            if let Ok(snapshot) = result {
                *window.imp().home_snapshot.borrow_mut() = Some(snapshot);
                window.render_home();
            }
        });
    }

    fn refresh_home_devices(&self) {
        if self.imp().home_device_refreshing.replace(true) {
            self.imp().home_device_refresh_pending.set(true);
            return;
        }
        if self.imp().home_snapshot.borrow().is_none() {
            self.imp().home_device_refreshing.set(false);
            self.refresh_home_full();
            return;
        }
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let devices = gio::spawn_blocking(backend::list_yubikeys_fast).await;
            let Some(window) = weak.upgrade() else {
                return;
            };
            window.imp().home_device_refreshing.set(false);
            if let Ok(devices) = devices {
                let changed = {
                    let mut stored = window.imp().home_snapshot.borrow_mut();
                    let Some(snapshot) = stored.as_mut() else {
                        return;
                    };
                    if snapshot.devices.as_ref().ok() != devices.as_ref().ok()
                        || snapshot.devices.as_ref().err() != devices.as_ref().err()
                    {
                        snapshot.devices = devices;
                        true
                    } else {
                        false
                    }
                };
                if changed {
                    window.render_home();
                }
            }
            if window.imp().home_device_refresh_pending.replace(false) {
                window.refresh_home_devices();
            }
        });
    }

    fn render_home(&self) {
        let snapshot = self.imp().home_snapshot.borrow().clone();
        let Some(snapshot) = snapshot else {
            return;
        };
        let inspected = self
            .imp()
            .ssh_results
            .borrow()
            .values()
            .filter_map(|result| result.as_ref().ok())
            .map(Vec::len)
            .reduce(|left, right| left + right);
        self.update_sidebar_indicators(&snapshot, inspected);
        if let Some(home) = self.imp().home.borrow().as_ref() {
            home.render(&snapshot, inspected);
        }
    }

    fn update_sidebar_indicators(
        &self,
        snapshot: &HomeSnapshot,
        inspected_ssh_keys: Option<usize>,
    ) {
        let gdm_count = snapshot
            .enrollments
            .iter()
            .filter(|e| e.username == snapshot.username && e.purpose == "gdm")
            .count();
        let sudo_count = snapshot
            .enrollments
            .iter()
            .filter(|e| e.username == snapshot.username && e.purpose == "sudo")
            .count();

        if let Some(badge) = self.imp().login_badge.borrow().as_ref() {
            badge.set_visible(gdm_count > 0);
            if gdm_count > 0 {
                badge.set_label(&gdm_count.to_string());
            }
        }
        if let Some(badge) = self.imp().sudo_badge.borrow().as_ref() {
            if snapshot.passwordless_sudo {
                badge.set_visible(true);
                badge.set_label("!");
                badge.add_css_class("yk-nav-count-warning");
            } else if sudo_count > 0 {
                badge.set_visible(true);
                badge.set_label(&sudo_count.to_string());
                badge.remove_css_class("yk-nav-count-warning");
            } else {
                badge.set_visible(false);
                badge.remove_css_class("yk-nav-count-warning");
            }
        }
        if let Some(badge) = self.imp().ssh_badge.borrow().as_ref() {
            if let Some(count) = inspected_ssh_keys.filter(|c| *c > 0) {
                badge.set_visible(true);
                badge.set_label(&count.to_string());
            } else {
                badge.set_visible(false);
            }
        }
        if let Some(badge) = self.imp().git_badge.borrow().as_ref() {
            let enabled = snapshot.git_status.enabled();
            badge.set_visible(enabled);
            if enabled {
                badge.set_label("✓");
            }
        }

        if let (Some(dot), Some(label)) = (
            self.imp().sidebar_dot.borrow().as_ref(),
            self.imp().sidebar_status_label.borrow().as_ref(),
        ) {
            match &snapshot.devices {
                Ok(devices) if devices.is_empty() => {
                    glass::set_status_dot_color(
                        dot,
                        if snapshot.passwordless_sudo {
                            glass::DOT_AMBER
                        } else {
                            glass::DOT_MUTED
                        },
                    );
                    label.set_label(&i18n("No YubiKey connected"));
                }
                Ok(devices) => {
                    glass::set_status_dot_color(
                        dot,
                        if snapshot.passwordless_sudo {
                            glass::DOT_AMBER
                        } else {
                            glass::DOT_GREEN
                        },
                    );
                    if devices.len() == 1 {
                        label.set_label(&i18n("YubiKey connected"));
                    } else {
                        label.set_label(&i18n_fmt(
                            &i18n("{0} YubiKeys connected"),
                            &[&devices.len().to_string()],
                        ));
                    }
                }
                Err(_) => {
                    glass::set_status_dot_color(dot, glass::DOT_AMBER);
                    label.set_label(&i18n("Check devices"));
                }
            }
        }
    }

    fn refresh_git(&self) {
        if self.imp().git_refreshing.replace(true) {
            return;
        }
        let Some(page) = self.imp().git.borrow().as_ref().cloned() else {
            self.imp().git_refreshing.set(false);
            return;
        };
        clear_groups(&page, &self.imp().git_groups);
        let loading = adw::PreferencesGroup::new();
        loading.add(&action_row_with_icon(
            &i18n("Checking Git signing…"),
            &i18n("Reading Git configuration and connected security keys."),
            "view-refresh-symbolic",
        ));
        page.add(&loading);
        *self.imp().git_groups.borrow_mut() = vec![loading];

        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(|| (git_signing::status(), ssh::list_fido_devices())).await;
            let Some(window) = weak.upgrade() else {
                return;
            };
            window.imp().git_refreshing.set(false);
            clear_groups(&page, &window.imp().git_groups);
            if let Ok((status, fido_devices)) = result {
                if let Some(snapshot) = window.imp().home_snapshot.borrow_mut().as_mut() {
                    snapshot.git_status = status.clone();
                }
                window.render_home();
                *window.imp().git_groups.borrow_mut() =
                    rebuild_git(&window, &page, status, fido_devices);
            }
        });
    }

    fn schedule_home_device_refresh(&self) {
        if let Some(source) = self.imp().home_debounce_source.borrow_mut().take() {
            source.remove();
        }
        let weak = self.downgrade();
        let source = glib::timeout_add_local_once(Duration::from_millis(350), move || {
            if let Some(window) = weak.upgrade() {
                window.imp().home_debounce_source.borrow_mut().take();
                window.refresh_home_devices();
            }
        });
        *self.imp().home_debounce_source.borrow_mut() = Some(source);
    }

    fn start_device_monitor(&self) {
        let weak = self.downgrade();
        if let Ok(process) = device_monitor::start(move || {
            if let Some(window) = weak.upgrade() {
                window.schedule_home_device_refresh();
            }
        }) {
            *self.imp().device_monitor.borrow_mut() = Some(process);
        }
        let weak = self.downgrade();
        let source = glib::timeout_add_local(Duration::from_secs(5), move || {
            let Some(window) = weak.upgrade() else {
                return glib::ControlFlow::Break;
            };
            if window.is_active() {
                window.refresh_home_devices();
            }
            glib::ControlFlow::Continue
        });
        *self.imp().home_poll_source.borrow_mut() = Some(source);
    }

    fn refresh_security_page(&self, visible: &str) {
        let (page, groups) = match visible {
            "login" if !self.imp().login_refreshing.replace(true) => (
                self.imp().login.borrow().as_ref().cloned(),
                &self.imp().login_groups,
            ),
            "sudo" if !self.imp().sudo_refreshing.replace(true) => (
                self.imp().sudo.borrow().as_ref().cloned(),
                &self.imp().sudo_groups,
            ),
            _ => return,
        };
        let Some(page) = page else {
            match visible {
                "login" => self.imp().login_refreshing.set(false),
                "sudo" => self.imp().sudo_refreshing.set(false),
                _ => {}
            }
            return;
        };
        clear_groups(&page, groups);
        let loading = adw::PreferencesGroup::new();
        loading.add(&action_row_with_icon(
            &i18n("Checking connected YubiKeys"),
            &i18n("Reading account security settings…"),
            "view-refresh-symbolic",
        ));
        page.add(&loading);
        *groups.borrow_mut() = vec![loading];

        let selected_page = visible.to_string();
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let needs_sudo_policy = selected_page == "sudo";
            let result = gio::spawn_blocking(move || {
                let username = backend::current_user().unwrap_or_else(|_| i18n("unknown"));
                let state = backend::security_state();
                SecurityPageSnapshot {
                    devices: backend::list_yubikeys_for_security(),
                    gdm_mode: state.gdm_sign_in_mode(),
                    passwordless_sudo: needs_sudo_policy
                        .then(|| state.passwordless_sudo_for(&username)),
                    enrollments: state.enrollments,
                    username,
                }
            })
            .await;
            let Some(window) = weak.upgrade() else {
                return;
            };
            match selected_page.as_str() {
                "login" => window.imp().login_refreshing.set(false),
                "sudo" => window.imp().sudo_refreshing.set(false),
                _ => {}
            }
            let groups = match selected_page.as_str() {
                "login" => &window.imp().login_groups,
                "sudo" => &window.imp().sudo_groups,
                _ => return,
            };
            clear_groups(&page, groups);
            match result {
                Ok(snapshot) => {
                    if let Some(home_snap) = window.imp().home_snapshot.borrow_mut().as_mut() {
                        home_snap.devices = snapshot.devices.clone();
                        home_snap.enrollments = snapshot.enrollments.clone();
                        home_snap.gdm_mode = snapshot.gdm_mode;
                        if let Some(pwless) = snapshot.passwordless_sudo {
                            home_snap.passwordless_sudo = pwless;
                        }
                    }
                    window.render_home();
                    let rebuilt = match selected_page.as_str() {
                        "login" => rebuild_login(
                            &window,
                            &page,
                            &snapshot.username,
                            snapshot.devices,
                            &snapshot.enrollments,
                            snapshot.gdm_mode,
                        ),
                        "sudo" => rebuild_sudo(
                            &window,
                            &page,
                            &snapshot.username,
                            snapshot.devices,
                            &snapshot.enrollments,
                            snapshot.passwordless_sudo.unwrap_or(false),
                        ),
                        _ => Vec::new(),
                    };
                    *groups.borrow_mut() = rebuilt;
                }
                Err(_) => {
                    let group = adw::PreferencesGroup::new();
                    group.add(&action_row_with_icon(
                        &i18n("Could not list YubiKeys"),
                        &i18n("The enrollment task failed."),
                        "dialog-warning-symbolic",
                    ));
                    page.add(&group);
                    *groups.borrow_mut() = vec![group];
                }
            }
        });
    }

    fn refresh_ssh(&self) {
        if self.imp().ssh_refreshing.replace(true) {
            return;
        }
        let Some(page) = self.imp().ssh.borrow().as_ref().cloned() else {
            self.imp().ssh_refreshing.set(false);
            return;
        };
        clear_groups(&page, &self.imp().ssh_groups);
        let loading = adw::PreferencesGroup::new();
        loading.add(&action_row_with_icon(
            &i18n("Checking SSH keys…"),
            &i18n("Looking for your SSH agent and connected YubiKeys."),
            "view-refresh-symbolic",
        ));
        page.add(&loading);
        *self.imp().ssh_groups.borrow_mut() = vec![loading];

        let parent: gtk::Window = self.clone().upcast();
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let result = progress_dialog::run_with_progress(
                &parent,
                &i18n("Checking SSH support…"),
                || {
                    Ok((
                        ssh::agent_status(),
                        ssh::list_fido_devices(),
                        ssh_config::inspect(),
                    ))
                },
            )
            .await;
            let Some(window) = weak.upgrade() else {
                return;
            };
            window.imp().ssh_refreshing.set(false);
            clear_groups(&page, &window.imp().ssh_groups);
            match result {
                Ok((agent, devices, persistence)) => {
                    window.render_home();
                    *window.imp().ssh_groups.borrow_mut() =
                        rebuild_ssh(&window, &page, agent, devices, persistence);
                }
                Err(error) => {
                    let group = adw::PreferencesGroup::new();
                    group.add(&action_row_with_icon(
                        &i18n("Could not check SSH keys"),
                        &error,
                        "dialog-warning-symbolic",
                    ));
                    page.add(&group);
                    *window.imp().ssh_groups.borrow_mut() = vec![group];
                }
            }
        });
    }

    fn refresh_passkeys(&self) {
        if self.imp().passkeys_refreshing.replace(true) {
            return;
        }
        let Some(page) = self.imp().passkeys.borrow().as_ref().cloned() else {
            self.imp().passkeys_refreshing.set(false);
            return;
        };
        clear_box(&page);
        page.append(&passkeys_loading_status());

        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let installed = gio::spawn_blocking(passkeys::is_installed).await;
            let Some(window) = weak.upgrade() else {
                return;
            };
            window.imp().passkeys_refreshing.set(false);
            clear_box(&page);
            if installed.unwrap_or(false) {
                let status = passkeys_management_status(
                    "object-select-symbolic",
                    &i18n("Yubico Authenticator is installed"),
                    &i18n("Available"),
                    "success",
                    None,
                );
                let open = gtk::Button::builder()
                    .label(i18n("Open Yubico Authenticator"))
                    .css_classes(["suggested-action", "pill"])
                    .halign(gtk::Align::Start)
                    .build();
                let weak = window.downgrade();
                open.connect_clicked(move |_| match passkeys::launch() {
                    Ok(mut child) => {
                        if let Some(window) = weak.upgrade() {
                            window.show_toast(&i18n("Opened Yubico Authenticator"));
                        }
                        let weak = weak.clone();
                        glib::spawn_future_local(async move {
                            let result = gio::spawn_blocking(move || child.wait()).await;
                            let Some(window) = weak.upgrade() else {
                                return;
                            };
                            match result {
                                Ok(Ok(status)) if status.success() => {}
                                Ok(Ok(status)) => show_error_with_heading(
                                    &window,
                                    &i18n("Could not open Yubico Authenticator"),
                                    &i18n_fmt(
                                        &i18n("Command exited with {0}"),
                                        &[&status.to_string()],
                                    ),
                                ),
                                Ok(Err(error)) => show_error_with_heading(
                                    &window,
                                    &i18n("Could not open Yubico Authenticator"),
                                    &error.to_string(),
                                ),
                                Err(_) => show_error_with_heading(
                                    &window,
                                    &i18n("Could not open Yubico Authenticator"),
                                    &i18n("Could not open Yubico Authenticator"),
                                ),
                            }
                        });
                    }
                    Err(error) => {
                        if let Some(window) = weak.upgrade() {
                            show_error_with_heading(
                                &window,
                                &i18n("Could not open Yubico Authenticator"),
                                &error.to_string(),
                            );
                        }
                    }
                });
                status.append(&open);
                page.append(&status);
            } else {
                let status = passkeys_management_status(
                    "software-update-available-symbolic",
                    &i18n("Yubico Authenticator is not installed"),
                    &i18n("Unavailable"),
                    "warning",
                    Some(&i18n(
                        "Install the official Yubico Authenticator first. When installation is complete, return here and refresh this page.",
                    )),
                );
                let store_content = adw::ButtonContent::builder()
                    .icon_name("adw-external-link-symbolic")
                    .label(i18n("View in Software"))
                    .build();
                let store = gtk::Button::builder()
                    .child(&store_content)
                    .css_classes(["suggested-action", "pill"])
                    .halign(gtk::Align::Start)
                    .build();
                store.connect_clicked(move |button| {
                    let parent = button.root().and_downcast::<gtk::Window>();
                    glib::spawn_future_local(async move {
                        let launcher = gtk::UriLauncher::new(passkeys::FLATPAK_REF_URI);
                        let _ = launcher.launch_future(parent.as_ref()).await;
                    });
                });
                status.append(&store);
                page.append(&status);
            }
        });
    }

    fn inspect_ssh_devices(&self, devices: Vec<ssh::FidoDevice>) {
        if devices.is_empty() {
            return;
        }
        let parent: gtk::Window = self.clone().upcast();
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let total = devices.len();
            for (index, device) in devices.into_iter().enumerate() {
                let device_name = friendly_fido_name(&device);
                let heading = if total == 1 {
                    i18n("Inspect this YubiKey")
                } else {
                    i18n_fmt(
                        &i18n("Inspect YubiKey {0} of {1}"),
                        &[&(index + 1).to_string(), &total.to_string()],
                    )
                };
                let Some(pin) = request_fido_pin_for(
                    &parent,
                    &heading,
                    &i18n_fmt(
                        &i18n("Enter the FIDO PIN for {0}. Touch it if it flashes. The PIN is never stored."),
                        &[&device_name],
                    ),
                    &i18n("Inspect"),
                )
                .await
                else {
                    break;
                };
                let task_path = device.path.clone();
                let result = progress_dialog::run_with_progress(
                    &parent,
                    &i18n_fmt(
                        &i18n("Reading SSH keys from {0}… Touch it if it flashes."),
                        &[&device_name],
                    ),
                    move || ssh::inspect_resident_ssh(&task_path, pin.as_str()),
                )
                .await;
                let Some(window) = weak.upgrade() else {
                    return;
                };
                window
                    .imp()
                    .ssh_results
                    .borrow_mut()
                    .insert(device.path, result);
            }
            if let Some(window) = weak.upgrade() {
                window.refresh();
            }
        });
    }
}

struct SecurityPageSnapshot {
    username: String,
    devices: Result<Vec<YubiKey>, String>,
    enrollments: Vec<Enrollment>,
    gdm_mode: GdmSignInMode,
    passwordless_sudo: Option<bool>,
}

fn nav_row(
    icon: &str,
    title: &str,
    name: &str,
    with_badge: bool,
) -> (gtk::ListBoxRow, Option<gtk::Label>) {
    let content = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(10)
        .margin_start(2)
        .margin_end(2)
        .margin_top(2)
        .margin_bottom(2)
        .hexpand(true)
        .build();
    let badge_box = adw::Bin::builder()
        .width_request(28)
        .height_request(28)
        .halign(gtk::Align::Start)
        .valign(gtk::Align::Center)
        .hexpand(false)
        .vexpand(false)
        .css_classes(["yk-nav-badge"])
        .child(
            &gtk::Image::builder()
                .icon_name(icon)
                .pixel_size(15)
                .halign(gtk::Align::Center)
                .valign(gtk::Align::Center)
                .build(),
        )
        .build();
    content.append(&badge_box);
    content.append(
        &gtk::Label::builder()
            .label(title)
            .css_classes(["yk-nav-label"])
            .halign(gtk::Align::Start)
            .xalign(0.0)
            .ellipsize(gtk::pango::EllipsizeMode::End)
            .hexpand(true)
            .build(),
    );
    let count_label = if with_badge {
        let lbl = gtk::Label::builder()
            .label("")
            .visible(false)
            .valign(gtk::Align::Center)
            .css_classes(["yk-nav-count"])
            .build();
        content.append(&lbl);
        Some(lbl)
    } else {
        None
    };
    let row = gtk::ListBoxRow::builder()
        .child(&content)
        .name(name)
        .build();
    (row, count_label)
}

fn clear_box(container: &gtk::Box) {
    while let Some(child) = container.first_child() {
        container.remove(&child);
    }
}

fn build_passkeys_page() -> (gtk::ScrolledWindow, gtk::Box) {
    let content = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(22)
        .margin_start(24)
        .margin_end(24)
        .margin_top(24)
        .margin_bottom(32)
        .build();

    let hero = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(16)
        .css_classes(["card", "yk-spotlight"])
        .build();
    let picture = ssh_device_picture(148, 112);
    picture.set_margin_start(22);
    picture.set_margin_end(4);
    picture.set_margin_top(16);
    picture.set_margin_bottom(16);
    picture.set_halign(gtk::Align::Start);
    picture.set_valign(gtk::Align::Center);
    picture.set_hexpand(false);
    hero.append(&picture);
    let hero_copy = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(6)
        .margin_start(4)
        .margin_end(24)
        .margin_top(18)
        .margin_bottom(18)
        .valign(gtk::Align::Center)
        .hexpand(true)
        .build();
    hero_copy.append(&passkeys_label(
        &i18n("Protect passkeys with your YubiKey"),
        &["title-2"],
    ));
    hero_copy.append(&passkeys_label(
        &i18n(
            "Passkeys are passwordless sign-in credentials stored on compatible security keys. Registration and sign-in begin in a supported website or app; follow its prompts to insert your YubiKey, enter the FIDO PIN, and touch the key.",
        ),
        &["dim-label"],
    ));
    hero.append(&hero_copy);
    content.append(&hero);

    content.append(&passkeys_label(&i18n("How to use"), &["title-3"]));
    let steps = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .css_classes(["card"])
        .build();
    for (index, title, description) in [
        (
            "1",
            i18n("Register a passkey"),
            i18n(
                "On a supported website or app, choose to create a passkey and select your security key.",
            ),
        ),
        (
            "2",
            i18n("Confirm it is you"),
            i18n("Insert your YubiKey, enter its FIDO PIN when asked, then touch the key."),
        ),
        (
            "3",
            i18n("Sign in next time"),
            i18n(
                "Choose the passkey option and follow the prompt to use the same YubiKey.",
            ),
        ),
    ] {
        if steps.first_child().is_some() {
            steps.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
        }
        steps.append(&passkeys_step(index, &title, &description));
    }
    steps.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
    let recovery = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(16)
        .margin_start(18)
        .margin_end(18)
        .margin_top(14)
        .margin_bottom(14)
        .build();
    recovery.append(
        &gtk::Image::builder()
            .icon_name("dialog-information-symbolic")
            .pixel_size(16)
            .width_request(28)
            .halign(gtk::Align::Center)
            .valign(gtk::Align::Center)
            .css_classes(["accent"])
            .build(),
    );
    recovery.append(&passkeys_label(
        &i18n("Keep a recovery method or a backup security key for important accounts."),
        &["dim-label"],
    ));
    steps.append(&recovery);
    content.append(&steps);

    let management = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .css_classes(["card"])
        .build();
    let management_intro = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(8)
        .margin_start(20)
        .margin_end(20)
        .margin_top(18)
        .margin_bottom(18)
        .build();
    management_intro.append(&passkeys_label(&i18n("Manage passkeys"), &["title-2"]));
    management_intro.append(&passkeys_label(
        &i18n(
            "Yubico Authenticator lets you view and manage passkeys stored on your YubiKey. This security center does not read, create, or delete passkeys; it only opens the installed app.",
        ),
        &["dim-label"],
    ));
    management.append(&management_intro);
    management.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
    let status = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .margin_start(20)
        .margin_end(20)
        .margin_top(18)
        .margin_bottom(20)
        .build();
    management.append(&status);
    content.append(&management);

    let clamp = adw::Clamp::builder()
        .maximum_size(900)
        .tightening_threshold(680)
        .child(&content)
        .build();
    let root = gtk::ScrolledWindow::builder()
        .hscrollbar_policy(gtk::PolicyType::Never)
        .vscrollbar_policy(gtk::PolicyType::Automatic)
        .overlay_scrolling(false)
        .child(&clamp)
        .build();
    (root, status)
}

fn passkeys_label(text: &str, classes: &[&str]) -> gtk::Label {
    gtk::Label::builder()
        .label(text)
        .css_classes(classes)
        .halign(gtk::Align::Start)
        .wrap(true)
        .xalign(0.0)
        .build()
}

fn passkeys_step(index: &str, title: &str, description: &str) -> gtk::Box {
    let row = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(16)
        .margin_start(18)
        .margin_end(18)
        .margin_top(16)
        .margin_bottom(16)
        .build();
    row.append(
        &gtk::Label::builder()
            .label(index)
            .css_classes(["title-2", "accent"])
            .width_request(28)
            .valign(gtk::Align::Start)
            .build(),
    );
    let copy = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(4)
        .hexpand(true)
        .build();
    copy.append(&passkeys_label(title, &["heading"]));
    copy.append(&passkeys_label(description, &["dim-label"]));
    row.append(&copy);
    row
}

fn passkeys_loading_status() -> gtk::Box {
    let loading = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(12)
        .build();
    loading.append(
        &gtk::Spinner::builder()
            .spinning(true)
            .valign(gtk::Align::Center)
            .build(),
    );
    loading.append(&passkeys_label(
        &i18n("Checking Passkeys support…"),
        &["heading"],
    ));
    loading
}

fn passkeys_management_status(
    icon: &str,
    title: &str,
    state: &str,
    state_class: &str,
    description: Option<&str>,
) -> gtk::Box {
    let status = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(8)
        .build();
    status.append(
        &gtk::Image::builder()
            .icon_name(icon)
            .pixel_size(24)
            .halign(gtk::Align::Start)
            .css_classes([state_class])
            .build(),
    );
    status.append(
        &gtk::Label::builder()
            .label(state)
            .css_classes(["caption", "pill", state_class])
            .halign(gtk::Align::Start)
            .accessible_role(gtk::AccessibleRole::Status)
            .build(),
    );
    status.append(&passkeys_label(title, &["heading"]));
    if let Some(description) = description {
        status.append(&passkeys_label(description, &["dim-label"]));
    }
    status
}

fn clear_groups(page: &adw::PreferencesPage, groups: &RefCell<Vec<adw::PreferencesGroup>>) {
    for group in groups.borrow_mut().drain(..) {
        page.remove(&group);
    }
}

#[derive(Clone, Copy)]
enum CapabilityState {
    Enabled,
    Disabled,
}

fn capability_badge(name: &str, state: CapabilityState) -> gtk::Label {
    let (symbol, css_class, tooltip) = match state {
        CapabilityState::Enabled => (
            "✓",
            "success",
            i18n_fmt(&i18n("{0} is enabled for this YubiKey"), &[name]),
        ),
        CapabilityState::Disabled => (
            "—",
            "dim-label",
            i18n_fmt(&i18n("{0} is not configured for this YubiKey"), &[name]),
        ),
    };
    gtk::Label::builder()
        .label(format!("{name} {symbol}"))
        .tooltip_text(&tooltip)
        .css_classes(["caption", "pill", css_class])
        .accessible_role(gtk::AccessibleRole::Status)
        .build()
}

fn rebuild_git(
    window: &YubiKeyManagerWindow,
    page: &adw::PreferencesPage,
    status: git_signing::GitStatus,
    fido_devices: Result<Vec<ssh::FidoDevice>, String>,
) -> Vec<adw::PreferencesGroup> {
    if !status.available {
        let group = adw::PreferencesGroup::new();
        let empty_state = adw::StatusPage::builder()
            .icon_name("software-update-available-symbolic")
            .title(i18n("Git is not installed"))
            .description(i18n(
                "Git is required for commit signing. Install it to continue.",
            ))
            .margin_top(72)
            .margin_bottom(48)
            .build();
        let install = gtk::Button::builder()
            .label(i18n("Install Git"))
            .css_classes(["suggested-action", "pill"])
            .halign(gtk::Align::Center)
            .build();
        let weak = window.downgrade();
        install.connect_clicked(move |button| {
            button.set_sensitive(false);
            button.set_label(&i18n("Installing Git…"));
            let button = button.clone();
            let weak = weak.clone();
            glib::spawn_future_local(async move {
                let Some(window) = weak.upgrade() else {
                    return;
                };
                let result = progress_dialog::run_with_progress(
                    window.upcast_ref(),
                    &i18n("Installing Git…"),
                    backend::install_git,
                )
                .await;
                match result {
                    Ok(()) => window.refresh(),
                    Err(error) => {
                        button.set_label(&i18n("Install Git"));
                        button.set_sensitive(true);
                        show_error(&button, &error);
                    }
                }
            });
        });
        empty_state.set_child(Some(&install));
        group.add(&empty_state);
        page.add(&group);
        return vec![group];
    }
    let devices_group = adw::PreferencesGroup::builder()
        .title(i18n("YubiKeys"))
        .build();
    match fido_devices {
        Ok(devices) if devices.is_empty() => devices_group.add(&action_row_with_icon(
            &i18n("No FIDO security key detected"),
            &i18n("Insert a YubiKey, then press Refresh."),
            "dialog-information-symbolic",
        )),
        Ok(devices) => {
            for device in devices {
                let inspected_count = window
                    .imp()
                    .ssh_results
                    .borrow()
                    .get(&device.path)
                    .and_then(|result| result.as_ref().ok())
                    .map(Vec::len);
                let row = adw::ActionRow::builder()
                    .title(friendly_fido_name(&device))
                    .subtitle(match inspected_count {
                        Some(0) => i18n("No resident SSH keys found"),
                        Some(count) => {
                            i18n_fmt(&i18n("{0} SSH keys loaded"), &[&count.to_string()])
                        }
                        None => device.path.clone(),
                    })
                    .build();
                row.add_prefix(
                    &gtk::Image::builder()
                        .icon_name("dialog-password-symbolic")
                        .build(),
                );
                let load = gtk::Button::builder()
                    .label(i18n("Load keys"))
                    .valign(gtk::Align::Center)
                    .build();
                let path = device.path.clone();
                let weak = window.downgrade();
                load.connect_clicked(move |button| {
                    let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
                        return;
                    };
                    let path = path.clone();
                    let weak = weak.clone();
                    glib::spawn_future_local(async move {
                        let Some(pin) = request_fido_pin_for(
                            &parent,
                            &i18n("Load SSH keys"),
                            &i18n("Enter the FIDO PIN. Touch the YubiKey if it flashes."),
                            &i18n("Load"),
                        )
                        .await
                        else {
                            return;
                        };
                        let task_path = path.clone();
                        let result = progress_dialog::run_with_progress(
                            &parent,
                            &i18n("Loading SSH keys… Touch the YubiKey if it flashes."),
                            move || ssh::inspect_resident_ssh(&task_path, pin.as_str()),
                        )
                        .await;
                        if let Err(error) = &result {
                            show_error(&parent, error);
                        }
                        if let Some(window) = weak.upgrade() {
                            window.imp().ssh_results.borrow_mut().insert(path, result);
                            window.refresh();
                        }
                    });
                });
                row.add_suffix(&load);
                devices_group.add(&row);
            }
        }
        Err(error) => devices_group.add(&action_row_with_icon(
            &i18n("FIDO device discovery is unavailable"),
            &error,
            "dialog-warning-symbolic",
        )),
    }
    page.add(&devices_group);

    let credentials = window
        .imp()
        .ssh_results
        .borrow()
        .values()
        .filter_map(|result| result.as_ref().ok())
        .flatten()
        .cloned()
        .collect::<Vec<_>>();
    let key_group = adw::PreferencesGroup::builder()
        .title(i18n("Commit signing"))
        .description(i18n("Choose one SSH key. The selection takes effect immediately for this user's Git commits."))
        .build();
    let no_signing = adw::ActionRow::builder()
        .title(i18n("No signing"))
        .subtitle(i18n("Do not sign new commits by default"))
        .activatable(status.available)
        .sensitive(status.available)
        .build();
    let first_check = gtk::CheckButton::new();
    first_check.set_active(!status.enabled());
    no_signing.add_prefix(&first_check);
    no_signing.set_activatable_widget(Some(&first_check));
    key_group.add(&no_signing);
    let weak = window.downgrade();
    first_check.connect_toggled(move |check| {
        if check.is_active() {
            if let Some(window) = weak.upgrade() {
                window.set_git_signing(None, check);
            }
        }
    });

    for credential in &credentials {
        let selector = git_signing::signing_selector(
            &credential.public_key,
            credential.local_handle_path.as_deref(),
            credential.loaded_in_agent,
        );
        let title = credential
            .local_label
            .clone()
            .filter(|label| !label.is_empty())
            .or_else(|| (!credential.username.is_empty()).then(|| credential.username.clone()))
            .unwrap_or_else(|| i18n("Unnamed SSH credential"));
        let availability = if credential.local_handle_path.is_some() {
            i18n("Available through local key handle")
        } else if credential.loaded_in_agent {
            i18n("Available through SSH agent")
        } else {
            i18n("Load this resident key into the SSH agent before signing")
        };
        let row = adw::ActionRow::builder()
            .title(title)
            .subtitle(format!(
                "{} · {} · {}",
                credential.algorithm, credential.fingerprint, availability
            ))
            .activatable(selector.is_ok() && status.available)
            .sensitive(selector.is_ok() && status.available)
            .build();
        let check = gtk::CheckButton::new();
        check.set_group(Some(&first_check));
        check.set_active(
            status.enabled()
                && selector.as_ref().ok().map(String::as_str)
                    == status.values.signing_key.as_deref(),
        );
        row.add_prefix(&check);
        row.set_activatable_widget(Some(&check));
        let credential = credential.clone();
        let weak = window.downgrade();
        check.connect_toggled(move |check| {
            if check.is_active() {
                if let Some(window) = weak.upgrade() {
                    window.set_git_signing(Some(credential.clone()), check);
                }
            }
        });
        key_group.add(&row);
    }
    page.add(&key_group);

    let mut groups = vec![devices_group, key_group];
    if status.enabled() {
        let configured_public_key =
            git_signing::configured_public_key(&status.values).or_else(|| {
                credentials
                    .iter()
                    .find(|credential| {
                        git_signing::signing_selector(
                            &credential.public_key,
                            credential.local_handle_path.as_deref(),
                            credential.loaded_in_agent,
                        )
                        .ok()
                        .as_deref()
                            == status.values.signing_key.as_deref()
                    })
                    .map(|credential| credential.public_key.clone())
            });
        if let Some(public_key) = configured_public_key {
            let ready_group = adw::PreferencesGroup::new();
            let ready = adw::ActionRow::builder()
                .title(i18n("Git signing is enabled"))
                .subtitle(format!(
                    "{}\n{}",
                    i18n("Add this public key to your Git hosting provider as a Signing Key."),
                    public_key
                ))
                .css_classes(["success"])
                .build();
            ready.add_prefix(
                &gtk::Image::builder()
                    .icon_name("object-select-symbolic")
                    .css_classes(["success"])
                    .build(),
            );
            let copy = gtk::Button::builder()
                .label(i18n("Copy public key"))
                .valign(gtk::Align::Center)
                .build();
            let copy_key = public_key.clone();
            let weak_copy = window.downgrade();
            copy.connect_clicked(move |button| {
                button.clipboard().set_text(&copy_key);
                if let Some(window) = weak_copy.upgrade() {
                    window.show_toast(&i18n("Public key copied to clipboard"));
                }
            });
            ready.add_suffix(&copy);
            if let Some(credential) = credentials.iter().find(|credential| {
                git_signing::signing_selector(
                    &credential.public_key,
                    credential.local_handle_path.as_deref(),
                    credential.loaded_in_agent,
                )
                .ok()
                .as_deref()
                    == status.values.signing_key.as_deref()
            }) {
                let test = gtk::Button::builder()
                    .label(i18n("Test signing"))
                    .valign(gtk::Align::Center)
                    .build();
                let credential = credential.clone();
                let weak = window.downgrade();
                test.connect_clicked(move |button| {
                    if let Some(window) = weak.upgrade() {
                        window.test_git_credential(button, credential.clone());
                    }
                });
                ready.add_suffix(&test);
            }
            ready_group.add(&ready);
            page.add(&ready_group);
            groups.push(ready_group);
        }
    }
    groups
}

impl YubiKeyManagerWindow {
    fn set_git_signing(
        &self,
        credential: Option<ssh::ResidentSshCredential>,
        check: &gtk::CheckButton,
    ) {
        let Some(parent) = check.root().and_downcast::<gtk::Window>() else {
            return;
        };
        let task = match credential {
            Some(credential) => {
                let selector = match git_signing::signing_selector(
                    &credential.public_key,
                    credential.local_handle_path.as_deref(),
                    credential.loaded_in_agent,
                ) {
                    Ok(selector) => selector,
                    Err(error) => {
                        show_error(&parent, &error);
                        self.refresh();
                        return;
                    }
                };
                Box::new(move || git_signing::select_key(&selector))
                    as Box<dyn FnOnce() -> Result<(), String> + Send>
            }
            None => Box::new(git_signing::disable),
        };
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let result = progress_dialog::run_with_progress(
                &parent,
                &i18n("Updating Git commit signing…"),
                task,
            )
            .await;
            if let Some(window) = weak.upgrade() {
                window.refresh();
                if let Err(error) = result {
                    show_error(&window, &error);
                }
            }
        });
    }

    fn test_git_credential(&self, button: &gtk::Button, credential: ssh::ResidentSshCredential) {
        let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
            return;
        };
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let pin = if credential.local_handle_path.is_some() {
                request_fido_pin_for(
                    &parent,
                    &i18n("Test Git signing"),
                    &i18n("Enter the FIDO PIN, then touch the selected YubiKey when it flashes. No commit will be created."),
                    &i18n("Test"),
                )
                .await
            } else {
                Some(Zeroizing::new(String::new()))
            };
            let Some(pin) = pin else {
                return;
            };
            let public_key = credential.public_key.clone();
            let handle = credential.local_handle_path.clone();
            let result = progress_dialog::run_with_progress(
                &parent,
                &i18n("Touch the YubiKey. Creating and verifying a temporary Git-format SSH signature…"),
                move || {
                    ssh::test_git_signing(
                        &public_key,
                        handle.as_deref(),
                        (!pin.is_empty()).then_some(pin.as_str()),
                    )
                },
            )
            .await;
            match result {
                Ok(()) => {
                    if let Some(window) = weak.upgrade() {
                        window.show_toast(&i18n("Git signing test passed"));
                    }
                }
                Err(error) => show_error(&parent, &error),
            }
        });
    }
}

fn rebuild_login(
    window: &YubiKeyManagerWindow,
    page: &adw::PreferencesPage,
    username: &str,
    devices: Result<Vec<YubiKey>, String>,
    enrollments: &[Enrollment],
    gdm_mode: GdmSignInMode,
) -> Vec<adw::PreferencesGroup> {
    let mode_group = adw::PreferencesGroup::builder()
        .title(i18n("Sign-in mode"))
        .description(i18n(
            "Choose when your YubiKey is used on the login and lock screens. Accounts without an enrolled key continue to use their password.",
        ))
        .build();
    let mode_busy = Rc::new(Cell::new(false));
    let active_mode_check: Rc<RefCell<Option<glib::WeakRef<gtk::CheckButton>>>> =
        Rc::new(RefCell::new(None));
    let mut first_mode_check: Option<gtk::CheckButton> = None;
    for (mode, title, subtitle) in [
        (
            GdmSignInMode::LockScreenOnly,
            i18n("Lock screen only (Recommended)"),
            i18n("Sign in with your password after boot so the login keyring unlocks automatically, then touch your YubiKey to unlock the lock screen."),
        ),
        (
            GdmSignInMode::TwoFactor,
            i18n("Password + YubiKey (Two-factor)"),
            i18n("Require both your password and an enrolled YubiKey on the login screen. The login keyring unlocks automatically."),
        ),
        (
            GdmSignInMode::Passwordless,
            i18n("Passwordless (YubiKey or password)"),
            i18n("Touch your YubiKey for both initial sign-in and screen unlock. Initial sign-in leaves the login keyring locked until you enter your password."),
        ),
    ] {
        let row = adw::ActionRow::builder()
            .title(title)
            .subtitle(subtitle)
            .activatable(true)
            .build();
        let check = gtk::CheckButton::new();
        if let Some(first) = &first_mode_check {
            check.set_group(Some(first));
        } else {
            first_mode_check = Some(check.clone());
        }
        check.set_active(mode == gdm_mode);
        if mode == gdm_mode {
            *active_mode_check.borrow_mut() = Some(check.downgrade());
        }
        row.add_prefix(&check);
        row.set_activatable_widget(Some(&check));
        let weak = window.downgrade();
        let busy = mode_busy.clone();
        let active_mode_check = active_mode_check.clone();
        let warn_backup = needs_two_factor_backup_confirmation(mode, username, enrollments);
        check.connect_toggled(move |button| {
            if !button.is_active() || mode == gdm_mode || busy.get() {
                return;
            }
            busy.set(true);
            let parent = button.root().and_downcast::<gtk::Window>();
            let weak = weak.clone();
            let busy = busy.clone();
            let active_mode_check = active_mode_check.clone();
            glib::spawn_future_local(async move {
                if warn_backup {
                    let confirmed = match parent.as_ref() {
                        Some(parent) => confirm_two_factor_without_backup(parent).await,
                        None => false,
                    };
                    if !confirmed {
                        if let Some(previous) = active_mode_check
                            .borrow()
                            .as_ref()
                            .and_then(|weak| weak.upgrade())
                        {
                            previous.set_active(true);
                        }
                        busy.set(false);
                        return;
                    }
                }
                let task = move || backend::set_gdm_mode(mode);
                let result = if let Some(parent) = parent {
                    progress_dialog::run_with_progress(
                        &parent,
                        &i18n("Updating sign-in settings…"),
                        task,
                    )
                    .await
                } else {
                    gio::spawn_blocking(task)
                        .await
                        .unwrap_or_else(|_| Err(i18n("The enrollment task failed.")))
                };
                busy.set(false);
                if let Some(window) = weak.upgrade() {
                    if let Err(error) = result {
                        show_error(&window, &error);
                    }
                    window.refresh();
                }
            });
        });
        mode_group.add(&row);
    }
    page.add(&mode_group);

    let keys_description = match gdm_mode {
        GdmSignInMode::LockScreenOnly => i18n_fmt(
            &i18n("Choose which YubiKeys may unlock {0} on the lock screen. Initial sign-in uses your password."),
            &[username],
        ),
        GdmSignInMode::TwoFactor => i18n_fmt(
            &i18n("Choose which YubiKeys are accepted as the second factor for {0}. Keep a backup key enrolled to avoid lockouts."),
            &[username],
        ),
        GdmSignInMode::Passwordless => i18n_fmt(
            &i18n("Choose which YubiKeys may unlock {0}. Password sign-in remains available."),
            &[username],
        ),
    };
    let group = adw::PreferencesGroup::builder()
        .title(i18n("Unlock the current user"))
        .description(keys_description)
        .build();
    match devices {
        Ok(keys) if keys.is_empty() && enrollments.iter().all(|item| item.username != username) => {
            group.add(
                &adw::ActionRow::builder()
                    .title(i18n("Insert a YubiKey"))
                    .subtitle(i18n("A key must be connected before it can be enrolled."))
                    .build(),
            )
        }
        Ok(mut keys) => {
            add_disconnected_enrollments(&mut keys, username, "gdm", enrollments);
            for key in keys {
                let active = enrollments.iter().any(|item| {
                    item.username == username && item.serial == key.serial && item.purpose == "gdm"
                });
                let connected = !key.firmware.is_empty();
                let row = adw::SwitchRow::builder()
                    .title(if key.serial.starts_with("usb-") {
                        i18n_fmt(&i18n("{0} · no hardware serial"), &[&key.name])
                    } else {
                        i18n_fmt(&i18n("{0} · {1}"), &[&key.name, &key.serial])
                    })
                    .subtitle(if active && !connected {
                        i18n("Allowed to unlock this user · not currently connected")
                    } else if active {
                        i18n("Allowed to unlock this user")
                    } else {
                        i18n("Touch this key when prompted to enroll it")
                    })
                    .active(active)
                    .build();
                let serial = key.serial.clone();
                let user = username.to_string();
                let weak = window.downgrade();
                let busy = Rc::new(Cell::new(false));
                let is_two_factor = gdm_mode == GdmSignInMode::TwoFactor;
                row.connect_active_notify(move |switch| {
                    if busy.get() {
                        return;
                    }
                    busy.set(true);
                    switch.set_sensitive(false);
                    let requested = switch.is_active();
                    let serial = serial.clone();
                    let user = user.clone();
                    let switch_clone = switch.clone();
                    let weak = weak.clone();
                    let busy = busy.clone();
                    let parent = switch.root().and_downcast::<gtk::Window>();
                    glib::spawn_future_local(async move {
                        if !requested && is_two_factor {
                            let dialog = adw::AlertDialog::builder()
                                .heading(i18n("Remove sign-in key?"))
                                .body(i18n(
                                    "Two-factor sign-in is active. Removing a key without a working backup can lock you out of your account.",
                                ))
                                .build();
                            dialog.add_response("cancel", &i18n("Cancel"));
                            dialog.add_response("remove", &i18n("Remove"));
                            dialog.set_response_appearance(
                                "remove",
                                adw::ResponseAppearance::Destructive,
                            );
                            dialog.set_default_response(Some("cancel"));
                            dialog.set_close_response("cancel");
                            let choice = dialog.choose_future(parent.as_ref()).await;
                            if choice != "remove" {
                                switch_clone.set_active(true);
                                switch_clone.set_sensitive(true);
                                busy.set(false);
                                return;
                            }
                        }
                        let task = move || {
                            if requested {
                                backend::register_credential("gdm", &user, &serial)
                            } else {
                                backend::remove_credential("gdm", &user, &serial)
                            }
                        };
                        let result = if let Some(parent) = parent {
                            let progress_message = if requested {
                                i18n("Touch your security key to continue.")
                            } else {
                                i18n("Updating sign-in settings…")
                            };
                            progress_dialog::run_with_progress(&parent, &progress_message, task)
                                .await
                        } else {
                            gio::spawn_blocking(task)
                                .await
                                .unwrap_or_else(|_| Err(i18n("The enrollment task failed.")))
                        };
                        switch_clone.set_sensitive(true);
                        if let Err(error) = result {
                            switch_clone.set_active(!requested);
                            show_error(&switch_clone, &error);
                        }
                        busy.set(false);
                        if let Some(window) = weak.upgrade() {
                            window.refresh();
                        }
                    });
                });
                group.add(&row);
            }
        }
        Err(error) => group.add(
            &adw::ActionRow::builder()
                .title(i18n("Could not list YubiKeys"))
                .subtitle(&error)
                .build(),
        ),
    }
    page.add(&group);

    let note = adw::PreferencesGroup::builder()
        .title(i18n("Enrollment safety"))
        .description(i18n("During enrollment, disconnect all other security keys. The selected key will blink; touch it to continue. Multiple keys can be enrolled one at a time."))
        .build();
    page.add(&note);
    vec![mode_group, group, note]
}

fn rebuild_sudo(
    window: &YubiKeyManagerWindow,
    page: &adw::PreferencesPage,
    username: &str,
    devices: Result<Vec<YubiKey>, String>,
    enrollments: &[Enrollment],
    passwordless: bool,
) -> Vec<adw::PreferencesGroup> {
    let policy_group = adw::PreferencesGroup::builder()
        .title(i18n("sudo authentication policy"))
        .description(i18n("This setting applies only to the current user."))
        .build();
    let passwordless_row = adw::SwitchRow::builder()
        .title(i18n("Allow sudo without authentication"))
        .subtitle(if passwordless {
            i18n("Enabled · programs can obtain administrator privileges without confirmation")
        } else {
            i18n("Disabled · sudo must authenticate with a YubiKey or account password")
        })
        .active(passwordless)
        .build();
    passwordless_row.add_css_class(if passwordless { "warning" } else { "success" });
    let policy_busy = Rc::new(Cell::new(false));
    let weak = window.downgrade();
    let user = username.to_string();
    passwordless_row.connect_active_notify(move |row| {
        if policy_busy.get() {
            return;
        }
        policy_busy.set(true);
        row.set_sensitive(false);
        let requested = row.is_active();
        let row_clone = row.clone();
        let busy = policy_busy.clone();
        let weak = weak.clone();
        let user = user.clone();
        let parent = row.root().and_downcast::<gtk::Window>();
        glib::spawn_future_local(async move {
            let task = move || backend::set_passwordless_sudo(&user, requested);
            let result = if let Some(parent) = parent {
                let progress_message = if requested {
                    i18n("Enabling passwordless sudo…")
                } else {
                    i18n("Enabling sudo authentication…")
                };
                progress_dialog::run_with_progress(&parent, &progress_message, task).await
            } else {
                gio::spawn_blocking(task)
                    .await
                    .unwrap_or_else(|_| Err(i18n("The sudo policy task failed.")))
            };
            if let Err(error) = result {
                row_clone.set_active(!requested);
                show_error(&row_clone, &error);
            }
            busy.set(false);
            row_clone.set_sensitive(true);
            if let Some(window) = weak.upgrade() {
                window.refresh();
            }
        });
    });
    policy_group.add(&passwordless_row);
    page.add(&policy_group);

    let key_group = adw::PreferencesGroup::builder()
        .title(i18n("Use YubiKey to unlock sudo"))
        .description(if passwordless {
            i18n("You may enroll keys now, but sudo bypasses PAM while passwordless access is enabled.")
        } else {
            i18n("An enrolled YubiKey or the account password can authorize sudo.")
        })
        .build();
    match devices {
        Ok(keys)
            if keys.is_empty()
                && enrollments
                    .iter()
                    .all(|item| item.username != username || item.purpose != "sudo") =>
        {
            key_group.add(
                &adw::ActionRow::builder()
                    .title(i18n("Insert a YubiKey"))
                    .subtitle(i18n("A key must be connected before it can be enrolled."))
                    .build(),
            );
        }
        Ok(mut keys) => {
            add_disconnected_enrollments(&mut keys, username, "sudo", enrollments);
            for key in keys {
                let active = enrollments.iter().any(|item| {
                    item.username == username && item.serial == key.serial && item.purpose == "sudo"
                });
                let connected = !key.firmware.is_empty();
                let row = adw::SwitchRow::builder()
                    .title(if key.serial.starts_with("usb-") {
                        i18n_fmt(&i18n("{0} · no hardware serial"), &[&key.name])
                    } else {
                        i18n_fmt(&i18n("{0} · {1}"), &[&key.name, &key.serial])
                    })
                    .subtitle(if active && passwordless {
                        i18n("Enrolled · inactive while sudo authentication is bypassed")
                    } else if active && !connected {
                        i18n("Allowed for sudo · not currently connected")
                    } else if active {
                        i18n("Allowed to authorize sudo")
                    } else {
                        i18n("Touch this key when prompted to enroll it for sudo")
                    })
                    .active(active)
                    .build();
                let serial = key.serial.clone();
                let user = username.to_string();
                let weak = window.downgrade();
                let busy = Rc::new(Cell::new(false));
                row.connect_active_notify(move |switch| {
                    if busy.get() {
                        return;
                    }
                    busy.set(true);
                    switch.set_sensitive(false);
                    let requested = switch.is_active();
                    let switch_clone = switch.clone();
                    let serial = serial.clone();
                    let user = user.clone();
                    let weak = weak.clone();
                    let busy = busy.clone();
                    let parent = switch.root().and_downcast::<gtk::Window>();
                    glib::spawn_future_local(async move {
                        let task = move || {
                            if requested {
                                backend::register_credential("sudo", &user, &serial)
                            } else {
                                backend::remove_credential("sudo", &user, &serial)
                            }
                        };
                        let result = if let Some(parent) = parent {
                            let progress_message = if requested {
                                i18n("Touch your security key to continue.")
                            } else {
                                i18n("Updating sudo settings…")
                            };
                            progress_dialog::run_with_progress(&parent, &progress_message, task)
                                .await
                        } else {
                            gio::spawn_blocking(task)
                                .await
                                .unwrap_or_else(|_| Err(i18n("The enrollment task failed.")))
                        };
                        if let Err(error) = result {
                            switch_clone.set_active(!requested);
                            show_error(&switch_clone, &error);
                        }
                        busy.set(false);
                        switch_clone.set_sensitive(true);
                        if let Some(window) = weak.upgrade() {
                            window.refresh();
                        }
                    });
                });
                key_group.add(&row);
            }
        }
        Err(error) => key_group.add(
            &adw::ActionRow::builder()
                .title(i18n("Could not list YubiKeys"))
                .subtitle(&error)
                .build(),
        ),
    }
    page.add(&key_group);
    vec![policy_group, key_group]
}

fn add_disconnected_enrollments(
    keys: &mut Vec<YubiKey>,
    username: &str,
    purpose: &str,
    enrollments: &[Enrollment],
) {
    for enrollment in enrollments
        .iter()
        .filter(|item| item.username == username && item.purpose == purpose)
    {
        if !keys.iter().any(|key| key.serial == enrollment.serial) {
            keys.push(YubiKey {
                name: i18n("YubiKey"),
                serial: enrollment.serial.clone(),
                firmware: String::new(),
                interfaces: String::new(),
            });
        }
    }
}

fn rebuild_ssh(
    window: &YubiKeyManagerWindow,
    page: &adw::PreferencesPage,
    agent: ssh::AgentStatus,
    fido_devices: Result<Vec<ssh::FidoDevice>, String>,
    persistence: Result<ssh_config::PersistenceSnapshot, String>,
) -> Vec<adw::PreferencesGroup> {
    let mut groups = Vec::new();
    let overview_group = ssh_overview_group(window, &fido_devices);
    page.add(&overview_group);
    groups.push(overview_group);

    let devices_group = adw::PreferencesGroup::builder()
        .title(i18n("Keys stored on your YubiKeys"))
        .description(i18n(
            "Inspect a connected YubiKey to reveal its resident SSH keys and available actions.",
        ))
        .build();
    match &fido_devices {
        Ok(devices) if devices.is_empty() => devices_group.add(&action_row_with_icon(
            &i18n("No YubiKey connected"),
            &i18n("Insert a YubiKey. This page will detect it when you refresh."),
            "drive-removable-media-symbolic",
        )),
        Ok(devices) => {
            let single_device = devices.len() == 1;
            for device in devices {
                let inspected = window.imp().ssh_results.borrow().get(&device.path).cloned();
                let all_loaded = matches!(
                    &inspected,
                    Some(Ok(credentials))
                        if !credentials.is_empty()
                            && credentials.iter().all(|credential| credential.loaded_in_agent)
                );
                let expected_fingerprints = match &inspected {
                    Some(Ok(credentials)) => credentials
                        .iter()
                        .map(|credential| credential.fingerprint.clone())
                        .collect::<Vec<_>>(),
                    _ => Vec::new(),
                };
                let credential_count = match &inspected {
                    Some(Ok(credentials)) => Some(credentials.len()),
                    _ => None,
                };
                let device_subtitle = match &inspected {
                    Some(Ok(credentials)) if credentials.is_empty() => {
                        i18n_fmt(&i18n("No resident SSH keys found · {0}"), &[&device.path])
                    }
                    Some(Ok(credentials)) if credentials.len() == 1 => {
                        i18n_fmt(&i18n("1 resident SSH key · {0}"), &[&device.path])
                    }
                    Some(Ok(credentials)) => i18n_fmt(
                        &i18n("{0} resident SSH keys · {1}"),
                        &[&credentials.len().to_string(), &device.path],
                    ),
                    Some(Err(_)) => {
                        i18n_fmt(&i18n("Inspection needs attention · {0}"), &[&device.path])
                    }
                    None => i18n_fmt(&i18n("Not inspected yet · {0}"), &[&device.path]),
                };
                let row = adw::ExpanderRow::builder()
                    .title(friendly_fido_name(device))
                    .subtitle(device_subtitle)
                    .expanded(matches!(inspected, Some(Ok(_))))
                    .build();
                let (state, state_class) = match &inspected {
                    Some(Ok(_)) => (i18n("Inspected"), "success"),
                    Some(Err(_)) => (i18n("Needs attention"), "warning"),
                    None => (i18n("Not inspected"), "warning"),
                };
                row.add_suffix(&ssh_status_badge(&state, state_class));
                let inspect = gtk::Button::builder()
                    .label(if inspected.is_some() {
                        i18n("Inspect again")
                    } else {
                        i18n("Inspect")
                    })
                    .valign(gtk::Align::Center)
                    .css_classes(if inspected.is_some() {
                        vec!["flat"]
                    } else {
                        Vec::new()
                    })
                    .build();
                let weak = window.downgrade();
                let inspect_device = device.clone();
                inspect.connect_clicked(move |_| {
                    if let Some(window) = weak.upgrade() {
                        window.inspect_ssh_devices(vec![inspect_device.clone()]);
                    }
                });
                row.add_suffix(&inspect);

                if matches!(credential_count, Some(count) if count > 0)
                    && single_device
                    && agent.available
                    && !all_loaded
                {
                    let load = gtk::Button::builder()
                        .label(i18n("Load all"))
                        .valign(gtk::Align::Center)
                        .tooltip_text(i18n("Load this YubiKey's resident SSH keys into the agent"))
                        .build();
                    let weak = window.downgrade();
                    load.connect_clicked(move |button| {
                        let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
                            return;
                        };
                        let weak = weak.clone();
                        let expected_fingerprints = expected_fingerprints.clone();
                        glib::spawn_future_local(async move {
                            let Some(pin) = request_fido_pin_for(
                                &parent,
                                &i18n("Load resident SSH keys"),
                                &i18n("The PIN is sent directly to ssh-add and is never stored."),
                                &i18n("Load"),
                            )
                            .await
                            else {
                                return;
                            };
                            let result = progress_dialog::run_with_progress(
                                &parent,
                                &i18n("Touch the YubiKey when prompted. Loading resident keys into the SSH agent…"),
                                move || {
                                    ssh::load_resident_keys(pin.as_str(), &expected_fingerprints)
                                },
                            )
                            .await;
                            match result {
                                Ok(load_result) => {
                                    if let Some(window) = weak.upgrade() {
                                        refresh_cached_agent_matches(&window);
                                        window.refresh();
                                        match load_result {
                                            ssh::LoadResult::AlreadyLoaded => {
                                                window.show_toast(&i18n("Already loaded"));
                                            }
                                            ssh::LoadResult::Loaded { added } => {
                                                let msg = if added == 1 {
                                                    i18n_fmt(&i18n("{0} new SSH identity was added to the agent."), &[&added.to_string()])
                                                } else {
                                                    i18n_fmt(&i18n("{0} new SSH identities were added to the agent."), &[&added.to_string()])
                                                };
                                                window.show_toast(&msg);
                                            }
                                        }
                                    }
                                }
                                Err(error) => show_error(&parent, &error),
                            }
                        });
                    });
                    row.add_suffix(&load);
                } else if all_loaded {
                    row.add_suffix(&ssh_status_badge(&i18n("Loaded"), "success"));
                }

                if let Some(result) = inspected {
                    match result {
                        Ok(credentials) if credentials.is_empty() => row.add_row(
                            &adw::ActionRow::builder()
                                .title(i18n("No resident SSH keys"))
                                .subtitle(i18n(
                                    "This YubiKey has no discoverable ssh:* credentials.",
                                ))
                                .build(),
                        ),
                        Ok(credentials) => {
                            for credential in credentials {
                                let credential_title = credential_display_title(&credential);
                                let credential_subtitle = format!(
                                    "{} · {}\n{}",
                                    short_ssh_algorithm(&credential.algorithm),
                                    credential.application,
                                    credential.fingerprint
                                );
                                let credential_row = adw::ActionRow::builder()
                                    .title(credential_title)
                                    .subtitle(credential_subtitle)
                                    .build();
                                credential_row.add_prefix(
                                    &gtk::Image::builder()
                                        .icon_name("network-server-symbolic")
                                        .build(),
                                );
                                credential_row.add_suffix(&capability_badge(
                                    &i18n("agent"),
                                    if credential.loaded_in_agent {
                                        CapabilityState::Enabled
                                    } else {
                                        CapabilityState::Disabled
                                    },
                                ));
                                let git_status = git_signing::status();
                                let used_for_git = git_status.enabled()
                                    && git_status.values.signing_key.as_deref().is_some_and(
                                        |configured| {
                                            git_signing::signing_selector(
                                                &credential.public_key,
                                                credential.local_handle_path.as_deref(),
                                                credential.loaded_in_agent,
                                            )
                                            .ok()
                                            .as_deref()
                                                == Some(configured)
                                        },
                                    );
                                if used_for_git {
                                    credential_row.add_suffix(&capability_badge(
                                        "Git",
                                        CapabilityState::Enabled,
                                    ));
                                }
                                credential_row.add_suffix(&credential_actions(
                                    window,
                                    device,
                                    &credential,
                                ));
                                row.add_row(&credential_row);
                            }
                        }
                        Err(error) => row.add_row(&action_row_with_icon(
                            &i18n("Could not inspect this YubiKey"),
                            &error,
                            "dialog-warning-symbolic",
                        )),
                    }
                }
                devices_group.add(&row);
            }
        }
        Err(error) => devices_group.add(&action_row_with_icon(
            &i18n("FIDO device discovery is unavailable"),
            error,
            "dialog-warning-symbolic",
        )),
    }
    page.add(&devices_group);
    groups.push(devices_group);

    let agent_group = adw::PreferencesGroup::builder()
        .title(i18n("SSH agent"))
        .description(i18n(
            "The SSH agent makes selected keys available to SSH applications during this session.",
        ))
        .build();
    let (agent_title, agent_description, agent_icon, agent_state, agent_class) = if agent.available
    {
        (
            i18n("SSH agent is ready"),
            if agent.identity_count == 1 {
                i18n("1 identity is currently available to SSH applications.")
            } else {
                i18n_fmt(
                    &i18n("{0} identities are currently available to SSH applications."),
                    &[&agent.identity_count.to_string()],
                )
            },
            "object-select-symbolic",
            i18n("Ready"),
            "success",
        )
    } else {
        (
            i18n("SSH agent unavailable"),
            agent
                .error
                .clone()
                .unwrap_or_else(|| i18n("No SSH agent was detected")),
            "dialog-warning-symbolic",
            i18n("Unavailable"),
            "warning",
        )
    };
    let agent_row = action_row_with_icon(&agent_title, &agent_description, agent_icon);
    agent_row.add_suffix(&ssh_status_badge(&agent_state, agent_class));
    if !agent.socket.is_empty() {
        agent_row.set_tooltip_text(Some(&agent.socket));
    }
    agent_group.add(&agent_row);
    page.add(&agent_group);
    groups.push(agent_group);

    let persistence_group = ssh_persistence_group(window, persistence);
    page.add(&persistence_group);
    groups.push(persistence_group);

    let create_group = rebuild_ssh_create(window, &fido_devices);
    page.add(&create_group);
    groups.push(create_group);
    groups
}

fn ssh_persistence_group(
    window: &YubiKeyManagerWindow,
    snapshot: Result<ssh_config::PersistenceSnapshot, String>,
) -> adw::PreferencesGroup {
    let group = adw::PreferencesGroup::builder()
        .title(i18n("SSH connection persistence"))
        .description(i18n(
            "After the first YubiKey authentication, later SSH sessions can reuse the connection. The last session remains available in the background for 10 minutes.",
        ))
        .build();

    let (active, sensitive, subtitle, warning, config_path, managed_path) = match &snapshot {
        Ok(snapshot) => match &snapshot.state {
            ssh_config::PersistenceState::Enabled => (
                true,
                true,
                i18n("Enabled · idle connections remain available for 10 minutes"),
                None,
                snapshot.config_path.to_string_lossy().into_owned(),
                snapshot.managed_path.to_string_lossy().into_owned(),
            ),
            ssh_config::PersistenceState::Disabled => (
                false,
                true,
                i18n("Disabled · each new connection authenticates separately"),
                None,
                snapshot.config_path.to_string_lossy().into_owned(),
                snapshot.managed_path.to_string_lossy().into_owned(),
            ),
            ssh_config::PersistenceState::NeedsAttention(reason) => (
                false,
                false,
                i18n("Needs attention · review the SSH configuration before continuing"),
                Some(reason.clone()),
                snapshot.config_path.to_string_lossy().into_owned(),
                snapshot.managed_path.to_string_lossy().into_owned(),
            ),
        },
        Err(error) => (
            false,
            false,
            i18n("Needs attention · the SSH configuration could not be located"),
            Some(error.clone()),
            i18n("Main SSH configuration unavailable"),
            i18n("Managed SSH configuration unavailable"),
        ),
    };

    let row = adw::SwitchRow::builder()
        .title(i18n("Reuse SSH connections in the background"))
        .subtitle(&subtitle)
        .active(active)
        .sensitive(sensitive)
        .build();
    row.add_css_class(if warning.is_some() {
        "warning"
    } else if active {
        "success"
    } else {
        "dim-label"
    });
    if warning.is_some() {
        row.add_suffix(&ssh_status_badge(&i18n("Needs attention"), "warning"));
    }

    if sensitive {
        let busy = Rc::new(Cell::new(false));
        let weak = window.downgrade();
        row.connect_active_notify(move |switch| {
            if busy.get() {
                return;
            }
            busy.set(true);
            switch.set_sensitive(false);
            let requested = switch.is_active();
            let switch_clone = switch.clone();
            let busy = busy.clone();
            let weak = weak.clone();
            glib::spawn_future_local(async move {
                let result = gio::spawn_blocking(move || ssh_config::set_enabled(requested))
                    .await
                    .unwrap_or_else(|_| {
                        Err(i18n("The SSH persistence update stopped unexpectedly."))
                    });
                let remain_sensitive = match result {
                    Ok(updated) => {
                        switch_clone.remove_css_class("success");
                        switch_clone.remove_css_class("dim-label");
                        match updated.state {
                            ssh_config::PersistenceState::Enabled => {
                                switch_clone.set_subtitle(&i18n(
                                    "Enabled · idle connections remain available for 10 minutes",
                                ));
                                switch_clone.add_css_class("success");
                                true
                            }
                            ssh_config::PersistenceState::Disabled => {
                                switch_clone.set_subtitle(&i18n(
                                    "Disabled · each new connection authenticates separately",
                                ));
                                switch_clone.add_css_class("dim-label");
                                true
                            }
                            ssh_config::PersistenceState::NeedsAttention(reason) => {
                                switch_clone.set_active(!requested);
                                switch_clone.set_subtitle(&i18n(
                                    "Needs attention · review the SSH configuration before continuing",
                                ));
                                switch_clone.add_css_class("warning");
                                show_error_with_heading(
                                    &switch_clone,
                                    &i18n("Could not update SSH connection persistence"),
                                    &reason,
                                );
                                false
                            }
                        }
                    }
                    Err(error) => {
                        switch_clone.set_active(!requested);
                        show_error_with_heading(
                            &switch_clone,
                            &i18n("Could not update SSH connection persistence"),
                            &error,
                        );
                        true
                    }
                };
                switch_clone.set_sensitive(remain_sensitive);
                busy.set(false);
                if let Some(window) = weak.upgrade() {
                    window.imp().ssh_refreshing.set(false);
                }
            });
        });
    }
    group.add(&row);

    if let Some(reason) = warning {
        group.add(&action_row_with_icon(
            &i18n("Manual review required"),
            &reason,
            "dialog-warning-symbolic",
        ));
    }

    let note = adw::ActionRow::builder()
        .title(i18n("What this setting changes"))
        .subtitle(i18n(
            "Only new SSH connections are affected. Turning this off does not stop existing background connections. Earlier host-specific OpenSSH settings still take priority.",
        ))
        .build();
    note.add_prefix(
        &gtk::Image::builder()
            .icon_name("dialog-information-symbolic")
            .build(),
    );
    group.add(&note);

    let preview = adw::ExpanderRow::builder()
        .title(i18n("Managed configuration preview"))
        .subtitle(i18n_fmt(
            &i18n("{0} includes {1}"),
            &[&config_path, &managed_path],
        ))
        .expanded(false)
        .build();
    let preview_row = adw::ActionRow::new();
    let preview_label = gtk::Label::builder()
        .label(ssh_config::CONFIG_PREVIEW)
        .selectable(true)
        .xalign(0.0)
        .halign(gtk::Align::Fill)
        .hexpand(true)
        .margin_top(8)
        .margin_bottom(8)
        .css_classes(["monospace"])
        .build();
    preview_row.add_suffix(&preview_label);
    preview.add_row(&preview_row);
    group.add(&preview);
    group
}

fn ssh_overview_group(
    window: &YubiKeyManagerWindow,
    devices: &Result<Vec<ssh::FidoDevice>, String>,
) -> adw::PreferencesGroup {
    let group = adw::PreferencesGroup::new();
    let card = gtk::Box::builder().css_classes(["card"]).build();
    let content = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(16)
        .margin_start(18)
        .margin_end(18)
        .margin_top(16)
        .margin_bottom(16)
        .build();
    let (title, subtitle, icon, status, status_class, pending) = match devices {
        Ok(devices) if devices.is_empty() => (
            i18n("Connect a YubiKey"),
            i18n(
                "Your resident SSH keys stay on the security key. Insert it to view and use them.",
            ),
            "drive-removable-media-symbolic",
            i18n("Waiting"),
            "dim-label",
            Vec::new(),
        ),
        Ok(devices) => {
            let pending = devices
                .iter()
                .filter(|device| {
                    !matches!(
                        window.imp().ssh_results.borrow().get(&device.path),
                        Some(Ok(_))
                    )
                })
                .cloned()
                .collect::<Vec<_>>();
            if pending.is_empty() {
                let credential_count = devices
                    .iter()
                    .filter_map(|device| {
                        window
                            .imp()
                            .ssh_results
                            .borrow()
                            .get(&device.path)
                            .and_then(|result| result.as_ref().ok())
                            .map(Vec::len)
                    })
                    .sum::<usize>();
                (
                    if credential_count == 0 {
                        i18n("Your YubiKeys are inspected")
                    } else {
                        i18n("Your hardware-backed SSH keys")
                    },
                    if credential_count == 0 {
                        i18n("No resident SSH keys were found on the connected YubiKeys.")
                    } else if credential_count == 1 {
                        i18n("1 resident SSH key is available from your connected YubiKey.")
                    } else {
                        i18n_fmt(
                            &i18n(
                                "{0} resident SSH keys are available from your connected YubiKeys.",
                            ),
                            &[&credential_count.to_string()],
                        )
                    },
                    "security-high-symbolic",
                    i18n("Ready"),
                    "success",
                    pending,
                )
            } else {
                (
                    if pending.len() == devices.len() {
                        i18n("Discover SSH keys on your YubiKeys")
                    } else {
                        i18n("Finish inspecting your YubiKeys")
                    },
                    i18n("Read the resident SSH keys already stored on your YubiKeys. You will enter each key's FIDO PIN and may need to touch it."),
                    "view-reveal-symbolic",
                    i18n_fmt(
                        &i18n("{0} to inspect"),
                        &[&pending.len().to_string()],
                    ),
                    "warning",
                    pending,
                )
            }
        }
        Err(error) => (
            i18n("Could not find security keys"),
            error.clone(),
            "dialog-warning-symbolic",
            i18n("Unavailable"),
            "warning",
            Vec::new(),
        ),
    };
    if matches!(devices, Ok(items) if !items.is_empty()) {
        content.append(&ssh_device_picture(42, 58));
    } else {
        content.append(
            &gtk::Image::builder()
                .icon_name(icon)
                .pixel_size(32)
                .valign(gtk::Align::Start)
                .css_classes([status_class])
                .build(),
        );
    }
    let labels = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(5)
        .hexpand(true)
        .build();
    labels.append(
        &gtk::Label::builder()
            .label(title)
            .css_classes(["title-2"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .xalign(0.0)
            .build(),
    );
    labels.append(
        &gtk::Label::builder()
            .label(subtitle)
            .css_classes(["dim-label"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .xalign(0.0)
            .build(),
    );
    content.append(&labels);
    let actions = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(9)
        .valign(gtk::Align::Center)
        .halign(gtk::Align::End)
        .build();
    actions.append(&ssh_status_badge(&status, status_class));
    if !pending.is_empty() {
        let inspect_all = gtk::Button::builder()
            .label(if pending.len() == 1 {
                i18n("Inspect YubiKey")
            } else {
                i18n("Inspect all keys")
            })
            .css_classes(["suggested-action", "pill"])
            .halign(gtk::Align::End)
            .build();
        let weak = window.downgrade();
        inspect_all.connect_clicked(move |_| {
            if let Some(window) = weak.upgrade() {
                window.inspect_ssh_devices(pending.clone());
            }
        });
        actions.append(&inspect_all);
    }
    content.append(&actions);
    card.append(&content);
    group.add(&card);
    group
}

fn ssh_status_badge(text: &str, css_class: &str) -> gtk::Label {
    gtk::Label::builder()
        .label(text)
        .css_classes(["caption", "pill", css_class])
        .accessible_role(gtk::AccessibleRole::Status)
        .build()
}

fn ssh_device_picture(width: i32, height: i32) -> gtk::Picture {
    let picture = gtk::Picture::builder()
        .width_request(width)
        .height_request(height)
        .content_fit(gtk::ContentFit::Contain)
        .can_shrink(true)
        .build();
    let bytes = glib::Bytes::from_static(YUBIKEY_DEVICE_SVG);
    if let Ok(texture) = gdk::Texture::from_bytes(&bytes) {
        picture.set_paintable(Some(&texture));
    }
    picture
}

fn friendly_fido_name(device: &ssh::FidoDevice) -> String {
    if let Some(name) = device
        .description
        .rsplit_once('(')
        .and_then(|(_, name)| name.strip_suffix(')'))
        .map(str::trim)
        .filter(|name| !name.is_empty())
    {
        return name.replace("Yubico YubiKey", "YubiKey");
    }
    let trimmed = device.description.trim();
    if trimmed.is_empty() || trimmed.starts_with("vendor=0x1050") {
        return "YubiKey FIDO".to_string();
    }
    trimmed.replace("Yubico YubiKey", "YubiKey")
}

fn credential_display_title(credential: &ssh::ResidentSshCredential) -> String {
    if let Some(label) = credential
        .local_label
        .as_deref()
        .filter(|label| human_ssh_label(label))
    {
        return label.to_string();
    }
    if human_ssh_label(&credential.username) {
        return credential.username.clone();
    }
    let application = credential
        .application
        .strip_prefix("ssh:")
        .filter(|application| !application.is_empty())
        .unwrap_or(&credential.application);
    i18n_fmt(&i18n("SSH key for {0}"), &[application])
}

fn human_ssh_label(label: &str) -> bool {
    let trimmed = label.trim();
    !trimmed.is_empty()
        && trimmed != i18n("Unnamed SSH credential")
        && !trimmed.chars().any(char::is_control)
        && !(trimmed.len() > 32
            && trimmed
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || b"+/=_-".contains(&byte)))
}

fn short_ssh_algorithm(algorithm: &str) -> &str {
    if algorithm.contains("ecdsa") {
        "ECDSA-SK"
    } else if algorithm.contains("ed25519") {
        "Ed25519-SK"
    } else {
        algorithm
    }
}

fn rebuild_ssh_create(
    window: &YubiKeyManagerWindow,
    devices: &Result<Vec<ssh::FidoDevice>, String>,
) -> adw::PreferencesGroup {
    let group = adw::PreferencesGroup::builder()
        .title(i18n("Add another SSH key"))
        .description(i18n(
            "Optional: create a new resident key only when you need another SSH identity. Its private key never leaves the selected YubiKey.",
        ))
        .build();
    let row = action_row_with_icon(
        &i18n("New hardware-backed SSH key"),
        &i18n("ECDSA-SK · resident · touch required · safe compatibility defaults"),
        "list-add-symbolic",
    );
    let create = gtk::Button::builder()
        .label(i18n("Create…"))
        .valign(gtk::Align::Center)
        .sensitive(matches!(devices, Ok(items) if !items.is_empty()))
        .tooltip_text(match devices {
            Ok(items) if items.is_empty() => i18n("Connect a FIDO security key first"),
            Err(_) => i18n("FIDO device discovery is unavailable"),
            _ => i18n("Create a resident SSH credential on a selected device"),
        })
        .build();
    let devices = devices.clone().unwrap_or_default();
    let weak = window.downgrade();
    create.connect_clicked(move |button| {
        let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
            return;
        };
        let devices = devices.clone();
        let weak = weak.clone();
        glib::spawn_future_local(async move {
            let username = backend::current_user().unwrap_or_else(|_| i18n("user"));
            let Some(options) =
                request_ssh_create_options(&parent, &devices, &username).await
            else {
                return;
            };
            if let Err(error) = ssh::validate_create_options(&options) {
                show_error(&parent, &error);
                return;
            }
            let Some(pin) = request_fido_pin_for(
                &parent,
                &i18n("Enter the selected YubiKey FIDO PIN"),
                &i18n("The PIN is sent through a private pipe to OpenSSH. It is never stored or placed in command arguments."),
                &i18n("Create"),
            )
            .await
            else {
                return;
            };
            let device_path = options.device.clone();
            let progress_device = options.device.clone();
            let result = progress_dialog::run_with_progress(
                &parent,
                &i18n_fmt(
                    &i18n("Touch the selected YubiKey. Creating an SSH resident key on {0}… Do not remove the key."),
                    &[&progress_device],
                ),
                move || ssh::create_resident_key(&options, pin.as_str()),
            )
            .await;
            match result {
                Ok(outcome) => {
                    if let Some(window) = weak.upgrade() {
                        window
                            .imp()
                            .ssh_results
                            .borrow_mut()
                            .insert(device_path, Ok(outcome.credentials.clone()));
                        window.refresh();
                        show_message(
                            &window,
                            &i18n("Resident SSH key created"),
                            &i18n_fmt(
                                &i18n("The non-exportable private key remains protected by the selected YubiKey.\n\nAlgorithm: {0}\nApplication: {1}\nResident username: {2}\nFingerprint: {3}\n\nLocal key handle: {4}\nPublic key: {5}\n\nThe key is not automatically loaded into the SSH agent."),
                                &[
                                    &outcome.credential.algorithm,
                                    &outcome.credential.application,
                                    &outcome.credential.username,
                                    &outcome.credential.fingerprint,
                                    &outcome.private_path.to_string_lossy(),
                                    &outcome.public_path.to_string_lossy(),
                                ],
                            ),
                        );
                    }
                }
                Err(error) => show_error(&parent, &error),
            }
        });
    });
    row.add_suffix(&create);
    group.add(&row);
    group
}

async fn request_ssh_create_options(
    parent: &gtk::Window,
    devices: &[ssh::FidoDevice],
    current_user: &str,
) -> Option<ssh::CreateOptions> {
    let device_labels = devices
        .iter()
        .map(|device| format!("{} · {}", friendly_fido_name(device), device.path))
        .collect::<Vec<_>>();
    let device_refs = device_labels.iter().map(String::as_str).collect::<Vec<_>>();
    let device_model = gtk::StringList::new(&device_refs);
    let device_row = adw::ComboRow::builder()
        .title(i18n("YubiKey"))
        .subtitle(i18n(
            "The credential will be created only on this exact device",
        ))
        .model(&device_model)
        .selected(0)
        .build();
    let label = adw::EntryRow::builder()
        .title(i18n("Local key label"))
        .text(format!("{}@{}", current_user, glib::host_name()))
        .build();

    let algorithm_labels = [
        i18n("ECDSA-SK (recommended compatibility)"),
        i18n("Ed25519-SK (newer YubiKeys)"),
    ];
    let algorithm_refs = algorithm_labels
        .iter()
        .map(String::as_str)
        .collect::<Vec<_>>();
    let algorithm_model = gtk::StringList::new(&algorithm_refs);
    let algorithm = adw::ComboRow::builder()
        .title(i18n("Algorithm"))
        .subtitle(i18n("ECDSA-SK works with the widest range of YubiKeys"))
        .model(&algorithm_model)
        .selected(0)
        .build();
    let application = adw::EntryRow::builder()
        .title(i18n("Application"))
        .text("ssh:anduinos")
        .build();
    let resident_user = adw::EntryRow::builder()
        .title(i18n("Resident username"))
        .text(current_user)
        .build();
    let output_path = adw::EntryRow::builder()
        .title(i18n("Local key handle path"))
        .text(ssh::default_key_path().to_string_lossy())
        .build();
    let browse = gtk::Button::builder()
        .icon_name("folder-open-symbolic")
        .valign(gtk::Align::Center)
        .tooltip_text(i18n("Choose a local key-handle file"))
        .css_classes(["flat"])
        .build();
    let output_path_clone = output_path.clone();
    browse.connect_clicked(move |button| {
        let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
            return;
        };
        let output_path = output_path_clone.clone();
        glib::spawn_future_local(async move {
            let dialog = gtk::FileDialog::builder()
                .title(i18n("Choose local SSH key-handle path"))
                .initial_name("id_ecdsa_sk_yubikey")
                .build();
            if let Ok(file) = dialog.save_future(Some(&parent)).await {
                if let Some(path) = file.path() {
                    output_path.set_text(&path.to_string_lossy());
                }
            }
        });
    });
    output_path.add_suffix(&browse);
    let verify = adw::SwitchRow::builder()
        .title(i18n("Require verification for every signature"))
        .subtitle(i18n("Requires the FIDO PIN each time this key signs"))
        .active(false)
        .build();
    let advanced = adw::ExpanderRow::builder()
        .title(i18n("Advanced options"))
        .subtitle(i18n(
            "OpenSSH/FIDO credential metadata and local file location",
        ))
        .build();
    for child in [
        algorithm.upcast_ref::<gtk::Widget>(),
        application.upcast_ref::<gtk::Widget>(),
        resident_user.upcast_ref::<gtk::Widget>(),
        output_path.upcast_ref::<gtk::Widget>(),
        verify.upcast_ref::<gtk::Widget>(),
    ] {
        advanced.add_row(child);
    }

    let group = adw::PreferencesGroup::new();
    group.add(&device_row);
    group.add(&label);
    group.add(&advanced);
    let content = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .width_request(560)
        .build();
    content.append(&group);
    let dialog = adw::AlertDialog::builder()
        .heading(i18n("Create a resident SSH key"))
        .body(i18n("Safe defaults use ECDSA-SK, require touch, and store a discoverable credential on the selected YubiKey."))
        .extra_child(&content)
        .close_response("cancel")
        .default_response("continue")
        .build();
    dialog.add_response("cancel", &i18n("Cancel"));
    dialog.add_response("continue", &i18n("Continue"));
    dialog.set_response_appearance("continue", adw::ResponseAppearance::Suggested);
    if dialog.choose_future(Some(parent)).await.as_str() != "continue" {
        return None;
    }
    let device = devices.get(device_row.selected() as usize)?.path.clone();
    Some(ssh::CreateOptions {
        device,
        algorithm: if algorithm.selected() == 0 {
            "ecdsa-sk".into()
        } else {
            "ed25519-sk".into()
        },
        application: application.text().trim().to_string(),
        username: resident_user.text().trim().to_string(),
        comment: label.text().trim().to_string(),
        output_path: output_path.text().trim().into(),
        verify_required: verify.is_active(),
    })
}

async fn request_fido_pin_for(
    parent: &gtk::Window,
    heading: &str,
    body: &str,
    accept_label: &str,
) -> Option<Zeroizing<String>> {
    request_fido_pin_with_appearance(
        parent,
        heading,
        body,
        accept_label,
        adw::ResponseAppearance::Suggested,
    )
    .await
}

async fn request_fido_pin_with_appearance(
    parent: &gtk::Window,
    heading: &str,
    body: &str,
    accept_label: &str,
    appearance: adw::ResponseAppearance,
) -> Option<Zeroizing<String>> {
    let entry = gtk::PasswordEntry::builder()
        .show_peek_icon(true)
        .placeholder_text(i18n("FIDO PIN"))
        .activates_default(true)
        .build();
    let dialog = adw::AlertDialog::builder()
        .heading(heading)
        .body(body)
        .extra_child(&entry)
        .close_response("cancel")
        .default_response("accept")
        .build();
    dialog.add_response("cancel", &i18n("Cancel"));
    dialog.add_response("accept", accept_label);
    dialog.set_response_appearance("accept", appearance);
    let response = dialog.clone().choose_future(Some(parent)).await;
    if response.as_str() != "accept" || entry.text().is_empty() {
        return None;
    }
    Some(Zeroizing::new(entry.text().to_string()))
}

fn credential_actions(
    window: &YubiKeyManagerWindow,
    device: &ssh::FidoDevice,
    credential: &ssh::ResidentSshCredential,
) -> gtk::MenuButton {
    let content = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(4)
        .margin_start(6)
        .margin_end(6)
        .margin_top(6)
        .margin_bottom(6)
        .build();
    let copy = gtk::Button::with_label(&i18n("Copy public key"));
    let export = gtk::Button::with_label(&i18n("Export .pub"));
    let test = gtk::Button::with_label(&i18n("Test signing"));
    let remove = gtk::Button::with_label(&i18n("Remove from agent"));
    let delete = gtk::Button::with_label(&i18n("Permanently delete from YubiKey…"));
    remove.set_sensitive(credential.loaded_in_agent);
    for button in [&copy, &export, &test, &remove] {
        button.set_halign(gtk::Align::Fill);
        content.append(button);
    }
    content.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
    delete.set_halign(gtk::Align::Fill);
    delete.add_css_class("destructive-action");
    content.append(&delete);
    let popover = gtk::Popover::builder().child(&content).build();
    let menu = gtk::MenuButton::builder()
        .icon_name("view-more-symbolic")
        .popover(&popover)
        .valign(gtk::Align::Center)
        .tooltip_text(i18n("SSH key actions"))
        .build();

    let public_key = credential.public_key.clone();
    let weak_copy = window.downgrade();
    copy.connect_clicked(move |button| {
        button.clipboard().set_text(&public_key);
        if let Some(popover) = button
            .ancestor(gtk::Popover::static_type())
            .and_downcast::<gtk::Popover>()
        {
            popover.popdown();
        }
        if let Some(window) = weak_copy.upgrade() {
            window.show_toast(&i18n("Public key copied to clipboard"));
        }
    });

    let public_key = credential.public_key.clone();
    let username = credential.username.clone();
    export.connect_clicked(move |button| {
        let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
            return;
        };
        let public_key = public_key.clone();
        let suggested = safe_pub_filename(&username);
        glib::spawn_future_local(async move {
            let dialog = gtk::FileDialog::builder()
                .title(i18n("Export SSH public key"))
                .initial_name(&suggested)
                .build();
            let Ok(file) = dialog.save_future(Some(&parent)).await else {
                return;
            };
            if let Err((_, error)) = file
                .replace_contents_future(
                    format!("{public_key}\n").into_bytes(),
                    None,
                    false,
                    gio::FileCreateFlags::REPLACE_DESTINATION,
                )
                .await
            {
                show_error(
                    &parent,
                    &i18n_fmt(
                        &i18n("Could not export the public key: {0}"),
                        &[&error.to_string()],
                    ),
                );
            }
        });
    });

    let public_key = credential.public_key.clone();
    let weak_test = window.downgrade();
    test.connect_clicked(move |button| {
        let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
            return;
        };
        let public_key = public_key.clone();
        let weak_test = weak_test.clone();
        glib::spawn_future_local(async move {
            let result = progress_dialog::run_with_progress(
                &parent,
                &i18n("Touch the YubiKey. Testing SSH signing and verification…"),
                move || ssh::test_signing(&public_key),
            )
            .await;
            match result {
                Ok(()) => {
                    if let Some(window) = weak_test.upgrade() {
                        window.show_toast(&i18n("Signing test passed"));
                    }
                }
                Err(error) => show_error(&parent, &error),
            }
        });
    });

    let public_key = credential.public_key.clone();
    let weak = window.downgrade();
    remove.connect_clicked(move |button| {
        let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
            return;
        };
        let public_key = public_key.clone();
        let weak = weak.clone();
        glib::spawn_future_local(async move {
            let result = progress_dialog::run_with_progress(
                &parent,
                &i18n("Removing this key from the SSH agent…"),
                move || ssh::remove_from_agent(&public_key),
            )
            .await;
            match result {
                Ok(()) => {
                    if let Some(window) = weak.upgrade() {
                        refresh_cached_agent_matches(&window);
                        window.refresh();
                        window.show_toast(&i18n("Removed key from SSH agent"));
                    }
                }
                Err(error) => show_error(&parent, &error),
            }
        });
    });

    let device = device.clone();
    let credential = credential.clone();
    let weak = window.downgrade();
    delete.connect_clicked(move |button| {
        let Some(parent) = button.root().and_downcast::<gtk::Window>() else {
            return;
        };
        if let Some(popover) = button
            .ancestor(gtk::Popover::static_type())
            .and_downcast::<gtk::Popover>()
        {
            popover.popdown();
        }
        let device = device.clone();
        let credential = credential.clone();
        let weak = weak.clone();
        glib::spawn_future_local(async move {
            if !confirm_resident_deletion(&parent, &device, &credential).await {
                return;
            }
            let Some(pin) = request_fido_pin_with_appearance(
                &parent,
                &i18n("Enter the selected YubiKey FIDO PIN"),
                &i18n("This PIN authorizes permanent deletion of the exact credential shown in the previous step. It is never stored."),
                &i18n("Permanently delete"),
                adw::ResponseAppearance::Destructive,
            )
            .await
            else {
                return;
            };
            let device_path = device.path.clone();
            let task_device = device.path.clone();
            let task_credential = credential.clone();
            let result = progress_dialog::run_with_progress(
                &parent,
                &i18n("Verifying and permanently deleting the selected resident credential. Do not unplug the YubiKey…"),
                move || {
                    ssh::delete_resident_credential(
                        &task_device,
                        &task_credential,
                        pin.as_str(),
                    )
                },
            )
            .await;
            match result {
                Ok(ssh::DeleteOutcome::Deleted { credentials }) => {
                    if let Some(window) = weak.upgrade() {
                        window
                            .imp()
                            .ssh_results
                            .borrow_mut()
                            .insert(device_path, Ok(credentials));
                        window.refresh();
                        show_message(
                            &window,
                            &i18n("Resident credential permanently deleted"),
                            &i18n("The exact resident credential is no longer present on the selected YubiKey. Local .pub or key-handle files and any SSH-agent entry were not removed."),
                        );
                    }
                }
                Ok(ssh::DeleteOutcome::Unknown { message }) => show_error_with_heading(
                    &parent,
                    &i18n("Deletion result is unknown"),
                    &message,
                ),
                Err(error) => show_error(&parent, &error),
            }
        });
    });
    menu
}

async fn confirm_resident_deletion(
    parent: &gtk::Window,
    device: &ssh::FidoDevice,
    credential: &ssh::ResidentSshCredential,
) -> bool {
    let suffix = credential
        .fingerprint
        .chars()
        .rev()
        .take(8)
        .collect::<String>()
        .chars()
        .rev()
        .collect::<String>();
    let username = if credential.username.is_empty() {
        i18n("Unnamed SSH credential")
    } else {
        credential.username.clone()
    };
    let details = gtk::Label::builder()
        .label(i18n_fmt(
            &i18n("YubiKey: {0}\nDevice: {1}\nApplication: {2}\nResident username: {3}\nAlgorithm: {4}\nFingerprint: {5}"),
            &[
                &device.description,
                &device.path,
                &credential.application,
                &username,
                &credential.algorithm,
                &credential.fingerprint,
            ],
        ))
        .selectable(true)
        .xalign(0.0)
        .wrap(true)
        .build();
    let confirmation = adw::EntryRow::builder()
        .title(i18n_fmt(&i18n("Type {0} to confirm"), &[&suffix]))
        .activates_default(true)
        .build();
    let group = adw::PreferencesGroup::new();
    group.add(&details);
    group.add(&confirmation);
    let content = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(12)
        .width_request(580)
        .build();
    content.append(&group);
    let dialog = adw::AlertDialog::builder()
        .heading(i18n("Permanently delete this resident SSH credential?"))
        .body(i18n("This removes the private credential from the selected YubiKey and cannot be undone. It does not remove local files or an identity already loaded in the SSH agent."))
        .extra_child(&content)
        .close_response("cancel")
        .default_response("delete")
        .build();
    dialog.add_response("cancel", &i18n("Cancel"));
    dialog.add_response("delete", &i18n("Continue to PIN"));
    dialog.set_response_appearance("delete", adw::ResponseAppearance::Destructive);
    dialog.set_response_enabled("delete", false);
    let weak_dialog = dialog.downgrade();
    confirmation.connect_changed(move |entry| {
        if let Some(dialog) = weak_dialog.upgrade() {
            dialog.set_response_enabled("delete", entry.text().as_str() == suffix);
        }
    });
    dialog.choose_future(Some(parent)).await.as_str() == "delete"
}

fn refresh_cached_agent_matches(window: &YubiKeyManagerWindow) {
    for result in window.imp().ssh_results.borrow_mut().values_mut() {
        if let Ok(credentials) = result {
            ssh::refresh_agent_matches(credentials);
        }
    }
}

fn safe_pub_filename(username: &str) -> String {
    let stem: String = username
        .chars()
        .map(|character| {
            if character.is_ascii_alphanumeric() || matches!(character, '-' | '_' | '.') {
                character
            } else {
                '_'
            }
        })
        .collect();
    format!(
        "{}.pub",
        if stem.is_empty() {
            "id_security_key"
        } else {
            &stem
        }
    )
}

fn show_message<W: IsA<gtk::Widget>>(widget: &W, heading: &str, body: &str) {
    let dialog = adw::AlertDialog::builder()
        .heading(heading)
        .body(body)
        .build();
    dialog.add_response("close", &i18n("Close"));
    dialog.present(widget.root().and_downcast_ref::<gtk::Window>());
}

fn action_row_with_icon(title: &str, subtitle: &str, icon: &str) -> adw::ActionRow {
    let row = adw::ActionRow::builder()
        .title(title)
        .subtitle(subtitle)
        .build();
    row.add_prefix(&gtk::Image::builder().icon_name(icon).build());
    row
}

fn show_error<W: IsA<gtk::Widget>>(widget: &W, message: &str) {
    show_error_with_heading(widget, &i18n("YubiKey configuration failed"), message);
}

fn show_error_with_heading<W: IsA<gtk::Widget>>(widget: &W, heading: &str, message: &str) {
    let dialog = adw::AlertDialog::builder()
        .heading(heading)
        .body(message)
        .build();
    dialog.add_response("close", &i18n("Close"));
    dialog.present(widget.root().and_downcast_ref::<gtk::Window>());
}

fn needs_two_factor_backup_confirmation(
    mode: GdmSignInMode,
    username: &str,
    enrollments: &[Enrollment],
) -> bool {
    if mode != GdmSignInMode::TwoFactor {
        return false;
    }
    let enrolled_keys = enrollments
        .iter()
        .filter(|item| item.username == username && item.purpose == "gdm")
        .map(|item| item.serial.as_str())
        .collect::<BTreeSet<_>>();
    enrolled_keys.len() < 2
}

async fn confirm_two_factor_without_backup(parent: &gtk::Window) -> bool {
    let dialog = adw::AlertDialog::builder()
        .heading(i18n("Enable two-factor sign-in without a backup key?"))
        .body(i18n(
            "You have fewer than two YubiKeys enrolled for sign-in. If your only enrolled YubiKey is lost or damaged, you will not be able to sign in on the graphical login screen. Enroll a second YubiKey as a backup to avoid lockouts.",
        ))
        .close_response("cancel")
        .default_response("cancel")
        .build();
    dialog.add_response("cancel", &i18n("Cancel"));
    dialog.add_response("enable", &i18n("Enable Two-Factor"));
    dialog.set_response_appearance("enable", adw::ResponseAppearance::Destructive);
    dialog.choose_future(Some(parent)).await.as_str() == "enable"
}

#[cfg(test)]
mod tests {
    use super::*;

    fn enrollment(username: &str, purpose: &str, serial: &str) -> Enrollment {
        Enrollment {
            username: username.to_string(),
            purpose: purpose.to_string(),
            serial: serial.to_string(),
            credential: "cred".to_string(),
        }
    }

    #[test]
    fn two_factor_requires_confirmation_when_user_has_fewer_than_two_gdm_keys() {
        let one_key_plus_other = vec![
            enrollment("alice", "gdm", "11111111"),
            enrollment("alice", "sudo", "22222222"),
            enrollment("bob", "gdm", "33333333"),
        ];
        assert!(needs_two_factor_backup_confirmation(
            GdmSignInMode::TwoFactor,
            "alice",
            &[],
        ));
        assert!(needs_two_factor_backup_confirmation(
            GdmSignInMode::TwoFactor,
            "alice",
            &one_key_plus_other,
        ));
        assert!(!needs_two_factor_backup_confirmation(
            GdmSignInMode::LockScreenOnly,
            "alice",
            &one_key_plus_other,
        ));
        assert!(!needs_two_factor_backup_confirmation(
            GdmSignInMode::Passwordless,
            "alice",
            &one_key_plus_other,
        ));

        let two_gdm_keys = vec![
            enrollment("alice", "gdm", "11111111"),
            enrollment("alice", "gdm", "22222222"),
        ];
        assert!(!needs_two_factor_backup_confirmation(
            GdmSignInMode::TwoFactor,
            "alice",
            &two_gdm_keys,
        ));
    }

    #[test]
    fn friendly_fido_name_strips_raw_vendor_and_normalizes_yubikey() {
        let with_parens = ssh::FidoDevice {
            path: "/dev/hidraw3".into(),
            description: "vendor=0x1050, product=0x0407 (Yubico YubiKey OTP+FIDO+CCID)".into(),
        };
        assert_eq!(friendly_fido_name(&with_parens), "YubiKey OTP+FIDO+CCID");

        let raw_vendor = ssh::FidoDevice {
            path: "/dev/hidraw4".into(),
            description: "vendor=0x1050, product=0x0402".into(),
        };
        assert_eq!(friendly_fido_name(&raw_vendor), "YubiKey FIDO");
    }
}
