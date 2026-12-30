use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;
use std::cell::{Cell, RefCell};
use std::rc::Rc;

use crate::glass::{make_status_dot, set_status_dot_color};
use crate::i18n::i18n;
use crate::ufw::backend;
use crate::ufw::health;
use crate::ufw::show_error;
use crate::ufw::stats::BlockedEventsSummary;
use crate::ufw::types::{Direction, MdnsState, Policy, UfwStatus};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProtectionKind {
    Protected,
    PermissiveIncoming,
    Inactive,
    Unconfirmed,
    Conflict,
    MissingUfw,
}

impl ProtectionKind {
    pub fn dot_color(self) -> (f64, f64, f64) {
        match self {
            Self::Protected => (0.18, 0.76, 0.49),          // Emerald green
            Self::PermissiveIncoming => (0.90, 0.65, 0.04), // Amber warning
            Self::Inactive => (0.58, 0.62, 0.68),           // Neutral slate
            Self::Unconfirmed => (0.90, 0.65, 0.04),        // Amber warning
            Self::Conflict => (0.88, 0.17, 0.20),           // Crimson error
            Self::MissingUfw => (0.88, 0.17, 0.20),         // Crimson error
        }
    }

    pub fn spotlight_css_class(self) -> Option<&'static str> {
        match self {
            Self::Protected => Some("ufw-spotlight-protected"),
            Self::PermissiveIncoming | Self::Unconfirmed => Some("ufw-spotlight-warning"),
            Self::Conflict | Self::MissingUfw => Some("ufw-spotlight-error"),
            Self::Inactive => None,
        }
    }
}

/// Pure, testable evaluation of firewall protection state.
///
/// Crucially:
/// - UFW Active + Default Incoming Allow MUST NOT report Protected (green);
///   it degrades to `PermissiveIncoming` (amber warning).
pub fn evaluate_protection_state(
    ufw_available: bool,
    report: Option<&health::Health>,
    status: Option<&UfwStatus>,
) -> ProtectionKind {
    if !ufw_available {
        return ProtectionKind::MissingUfw;
    }
    if let Some(h) = report {
        if !h.ufw_available {
            return ProtectionKind::MissingUfw;
        }
        if h.needs_attention() {
            return ProtectionKind::Conflict;
        }
        if !h.errors.is_empty() {
            return ProtectionKind::Unconfirmed;
        }
    }
    match status {
        None => ProtectionKind::Unconfirmed,
        Some(st) if !st.active => ProtectionKind::Inactive,
        Some(st) if st.default_incoming == Policy::Allow => ProtectionKind::PermissiveIncoming,
        Some(_) => ProtectionKind::Protected,
    }
}

pub fn policy_display(policy: Policy) -> String {
    match policy {
        Policy::Deny => i18n("Deny"),
        Policy::Allow => i18n("Allow"),
        Policy::Reject => i18n("Reject"),
    }
}

pub fn incoming_policy_subtitle(policy: Policy) -> String {
    match policy {
        Policy::Deny => i18n("Silently drops unmatched traffic without replying (recommended)"),
        Policy::Allow => i18n("Allows all unmatched incoming connections"),
        Policy::Reject => i18n("Blocks traffic and immediately sends a refusal reply"),
    }
}

pub fn outgoing_policy_subtitle(policy: Policy) -> String {
    match policy {
        Policy::Deny => i18n("Silently drops unmatched traffic without replying"),
        Policy::Allow => i18n("Allows all unmatched outgoing connections (recommended)"),
        Policy::Reject => i18n("Blocks traffic and immediately sends a refusal reply"),
    }
}

pub fn format_rule_count(count: usize) -> String {
    if count == 1 {
        format!("1 {}", i18n("rule"))
    } else {
        format!("{} {}", count, i18n("rules"))
    }
}

pub fn format_blocked_kpi_label(
    ufw_active: bool,
    logging_enabled: bool,
    summary: Option<BlockedEventsSummary>,
) -> (String, bool) {
    if !ufw_active {
        return (i18n("Inactive"), true);
    }
    if !logging_enabled {
        return (i18n("Logging Off"), true);
    }
    match summary {
        Some(BlockedEventsSummary::Count(count)) => (count.to_string(), false),
        Some(BlockedEventsSummary::PermissionDenied | BlockedEventsSummary::Unavailable) => {
            (i18n("Unavailable"), true)
        }
        None => ("—".to_string(), true),
    }
}

mod imp {
    use super::*;

    pub struct OverviewView {
        // Spotlight
        pub spotlight_card: RefCell<Option<gtk::Box>>,
        pub spotlight_dot: RefCell<Option<gtk::DrawingArea>>,
        pub spotlight_title: RefCell<Option<gtk::Label>>,
        pub spotlight_summary: RefCell<Option<gtk::Label>>,
        pub spotlight_expander: RefCell<Option<gtk::Expander>>,
        pub spotlight_details: RefCell<Option<gtk::Label>>,
        pub retry_btn: RefCell<Option<gtk::Button>>,
        pub master_switch: RefCell<Option<gtk::Switch>>,

        // 3 Interactive Summary KPIs
        pub rules_kpi_btn: RefCell<Option<gtk::Button>>,
        pub rules_kpi_value: RefCell<Option<gtk::Label>>,
        pub ports_kpi_value: RefCell<Option<gtk::Label>>,
        pub blocked_kpi_value: RefCell<Option<gtk::Label>>,

        // Policies, Discovery, Logging
        pub policy_group: RefCell<Option<adw::PreferencesGroup>>,
        pub incoming_combo: RefCell<Option<adw::ComboRow>>,
        pub outgoing_combo: RefCell<Option<adw::ComboRow>>,
        pub mdns_switch: RefCell<Option<adw::SwitchRow>>,
        pub logging_combo: RefCell<Option<adw::ComboRow>>,

        // State guards & previous indices for safe revert on Polkit cancel
        pub syncing: Rc<Cell<bool>>,
        pub master_in_flight: Rc<Cell<bool>>,
        pub mdns_in_flight: Rc<Cell<bool>>,
        pub in_in_flight: Rc<Cell<bool>>,
        pub out_in_flight: Rc<Cell<bool>>,
        pub log_in_flight: Rc<Cell<bool>>,

        pub last_ufw_active: Rc<Cell<bool>>,
        pub last_incoming_idx: Rc<Cell<u32>>,
        pub last_outgoing_idx: Rc<Cell<u32>>,
        pub last_logging_idx: Rc<Cell<u32>>,
        pub last_listening_count: Cell<usize>,
        pub last_blocked_summary: Cell<Option<BlockedEventsSummary>>,

        pub in_handler: RefCell<Option<glib::SignalHandlerId>>,
        pub out_handler: RefCell<Option<glib::SignalHandlerId>>,
        pub log_handler: RefCell<Option<glib::SignalHandlerId>>,

        // Window callbacks
        pub on_navigate: RefCell<Option<Box<dyn Fn(&str)>>>,
        pub on_refresh_requested: RefCell<Option<Box<dyn Fn()>>>,
    }

    impl Default for OverviewView {
        fn default() -> Self {
            Self {
                spotlight_card: Default::default(),
                spotlight_dot: Default::default(),
                spotlight_title: Default::default(),
                spotlight_summary: Default::default(),
                spotlight_expander: Default::default(),
                spotlight_details: Default::default(),
                retry_btn: Default::default(),
                master_switch: Default::default(),
                rules_kpi_btn: Default::default(),
                rules_kpi_value: Default::default(),
                ports_kpi_value: Default::default(),
                blocked_kpi_value: Default::default(),
                policy_group: Default::default(),
                incoming_combo: Default::default(),
                outgoing_combo: Default::default(),
                mdns_switch: Default::default(),
                logging_combo: Default::default(),
                syncing: Rc::new(Cell::new(false)),
                master_in_flight: Rc::new(Cell::new(false)),
                mdns_in_flight: Rc::new(Cell::new(false)),
                in_in_flight: Rc::new(Cell::new(false)),
                out_in_flight: Rc::new(Cell::new(false)),
                log_in_flight: Rc::new(Cell::new(false)),
                last_ufw_active: Rc::new(Cell::new(false)),
                last_incoming_idx: Rc::new(Cell::new(0)),
                last_outgoing_idx: Rc::new(Cell::new(1)),
                last_logging_idx: Rc::new(Cell::new(0)),
                last_listening_count: Cell::new(0),
                last_blocked_summary: Cell::new(None),
                in_handler: Default::default(),
                out_handler: Default::default(),
                log_handler: Default::default(),
                on_navigate: Default::default(),
                on_refresh_requested: Default::default(),
            }
        }
    }

    #[glib::object_subclass]
    impl ObjectSubclass for OverviewView {
        const NAME: &'static str = "UfwallOverviewView";
        type Type = super::OverviewView;
        type ParentType = adw::PreferencesPage;
    }

    impl ObjectImpl for OverviewView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
        }
    }

    impl WidgetImpl for OverviewView {}
    impl PreferencesPageImpl for OverviewView {}
}

glib::wrapper! {
    pub struct OverviewView(ObjectSubclass<imp::OverviewView>)
        @extends gtk::Widget, adw::PreferencesPage,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl OverviewView {
    pub fn new() -> Self {
        glib::Object::builder()
            .property("title", i18n("Overview"))
            .property("icon-name", "security-high-symbolic")
            .build()
    }

    pub fn set_on_navigate<F: Fn(&str) + 'static>(&self, cb: F) {
        *self.imp().on_navigate.borrow_mut() = Some(Box::new(cb));
    }

    pub fn set_on_refresh_requested<F: Fn() + 'static>(&self, cb: F) {
        *self.imp().on_refresh_requested.borrow_mut() = Some(Box::new(cb));
    }

    fn trigger_navigate(&self, target: &str) {
        if let Some(cb) = self.imp().on_navigate.borrow().as_ref() {
            cb(target);
        }
    }

    fn trigger_refresh(&self) {
        if let Some(cb) = self.imp().on_refresh_requested.borrow().as_ref() {
            cb();
        }
    }

    fn make_kpi_card(
        &self,
        title: String,
        target: &'static str,
    ) -> (gtk::Button, gtk::Label) {
        let btn = gtk::Button::builder()
            .css_classes(["card", "activatable", "ufw-kpi-card"])
            .hexpand(true)
            .build();
        btn.set_cursor_from_name(Some("pointer"));

        let vbox = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(6)
            .margin_start(16)
            .margin_end(14)
            .margin_top(14)
            .margin_bottom(14)
            .build();

        let top = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(6)
            .build();

        let title_lbl = gtk::Label::builder()
            .label(&title)
            .css_classes(["dim-label", "caption"])
            .halign(gtk::Align::Start)
            .hexpand(true)
            .ellipsize(gtk::pango::EllipsizeMode::End)
            .build();

        let arrow = gtk::Image::builder()
            .icon_name("go-next-symbolic")
            .pixel_size(12)
            .css_classes(["dim-label"])
            .valign(gtk::Align::Center)
            .build();

        top.append(&title_lbl);
        top.append(&arrow);

        let value_lbl = gtk::Label::builder()
            .label("—")
            .css_classes(["title-2"])
            .halign(gtk::Align::Start)
            .ellipsize(gtk::pango::EllipsizeMode::End)
            .build();

        vbox.append(&top);
        vbox.append(&value_lbl);
        btn.set_child(Some(&vbox));

        let weak = self.downgrade();
        btn.connect_clicked(move |_| {
            if let Some(view) = weak.upgrade() {
                view.trigger_navigate(target);
            }
        });

        (btn, value_lbl)
    }

    fn setup_ui(&self) {
        let imp = self.imp();

        // ── 1. Firewall Protection Spotlight Card ──
        let spotlight_group = adw::PreferencesGroup::new();
        let spotlight_card = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .css_classes(["card", "ufw-spotlight"])
            .spacing(0)
            .build();

        let top_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(14)
            .margin_start(18)
            .margin_end(18)
            .margin_top(16)
            .margin_bottom(16)
            .build();

        let dot = make_status_dot(14, ProtectionKind::Inactive.dot_color());
        top_row.append(&dot);

        let text_col = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(3)
            .hexpand(true)
            .valign(gtk::Align::Center)
            .build();

        let spotlight_title = gtk::Label::builder()
            .label(i18n("Checking firewall configuration…"))
            .css_classes(["title-3"])
            .halign(gtk::Align::Start)
            .xalign(0.0)
            .wrap(true)
            .build();

        let spotlight_summary = gtk::Label::builder()
            .label(i18n("This application manages UFW only."))
            .css_classes(["dim-label", "caption"])
            .halign(gtk::Align::Start)
            .xalign(0.0)
            .wrap(true)
            .build();

        text_col.append(&spotlight_title);
        text_col.append(&spotlight_summary);
        top_row.append(&text_col);

        let controls_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(10)
            .valign(gtk::Align::Center)
            .build();

        let retry_btn = gtk::Button::builder()
            .label(i18n("Retry"))
            .css_classes(["pill"])
            .valign(gtk::Align::Center)
            .visible(false)
            .build();

        let master_switch = gtk::Switch::builder()
            .valign(gtk::Align::Center)
            .tooltip_text(i18n("Enable or disable UFW firewall"))
            .sensitive(false)
            .build();

        controls_box.append(&retry_btn);
        controls_box.append(&master_switch);
        top_row.append(&controls_box);
        spotlight_card.append(&top_row);

        let spotlight_details = gtk::Label::builder()
            .css_classes(["caption", "dim-label"])
            .halign(gtk::Align::Start)
            .xalign(0.0)
            .wrap(true)
            .selectable(true)
            .margin_top(6)
            .build();

        let spotlight_expander = gtk::Expander::builder()
            .label(i18n("Details"))
            .child(&spotlight_details)
            .margin_start(18)
            .margin_end(18)
            .margin_bottom(14)
            .visible(false)
            .build();
        spotlight_card.append(&spotlight_expander);

        spotlight_group.add(&spotlight_card);
        self.add(&spotlight_group);

        // ── 2. Three Interactive Summary KPI Cards ──
        let kpi_group = adw::PreferencesGroup::new();
        let kpi_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(12)
            .homogeneous(true)
            .build();

        let (rules_kpi_btn, rules_kpi_value) =
            self.make_kpi_card(i18n("Active Rules"), "rules");
        let (ports_kpi_btn, ports_kpi_value) =
            self.make_kpi_card(i18n("Listening Ports"), "ports");
        let (blocked_kpi_btn, blocked_kpi_value) =
            self.make_kpi_card(i18n("Blocked Events"), "ports");

        kpi_box.append(&rules_kpi_btn);
        kpi_box.append(&ports_kpi_btn);
        kpi_box.append(&blocked_kpi_btn);
        kpi_group.add(&kpi_box);
        self.add(&kpi_group);

        // ── 3. Default Policies ──
        let policy_group = adw::PreferencesGroup::builder()
            .title(i18n("Default Policies"))
            .description(i18n("How traffic is handled when no custom rule matches."))
            .sensitive(false)
            .build();

        let incoming_combo = adw::ComboRow::builder()
            .title(i18n("Incoming"))
            .subtitle(incoming_policy_subtitle(Policy::Deny))
            .model(&gtk::StringList::new(&[
                &i18n("Deny (Silent)"),
                &i18n("Allow"),
                &i18n("Reject (Notify)"),
            ]))
            .build();

        let outgoing_combo = adw::ComboRow::builder()
            .title(i18n("Outgoing"))
            .subtitle(outgoing_policy_subtitle(Policy::Allow))
            .model(&gtk::StringList::new(&[
                &i18n("Deny (Silent)"),
                &i18n("Allow"),
                &i18n("Reject (Notify)"),
            ]))
            .build();

        policy_group.add(&incoming_combo);
        policy_group.add(&outgoing_combo);
        self.add(&policy_group);

        // ── 4. Local Network Discovery (mDNS) ──
        let discovery_group = adw::PreferencesGroup::builder()
            .title(i18n("Local Network Discovery"))
            .description(i18n(
                "Control multicast DNS discovery and .local name resolution.",
            ))
            .build();

        let mdns_switch = adw::SwitchRow::builder()
            .title(i18n("Local Network Discovery (mDNS)"))
            .subtitle(i18n("Checking service status…"))
            .sensitive(false)
            .build();

        discovery_group.add(&mdns_switch);
        self.add(&discovery_group);

        // ── 5. Logging ──
        let logging_group = adw::PreferencesGroup::builder()
            .title(i18n("Logging"))
            .build();

        let logging_combo = adw::ComboRow::builder()
            .title(i18n("Log Level"))
            .model(&gtk::StringList::new(&[
                &i18n("Off"),
                &i18n("Low"),
                &i18n("Medium"),
                &i18n("High"),
                &i18n("Full"),
            ]))
            .sensitive(false)
            .build();

        logging_group.add(&logging_combo);
        self.add(&logging_group);

        // ── Signal Handlers ──

        // Retry button
        let weak_retry = self.downgrade();
        retry_btn.connect_clicked(move |_| {
            if let Some(view) = weak_retry.upgrade() {
                view.trigger_refresh();
            }
        });

        // Master UFW switch using state-set: lock sensitive=false during Polkit,
        // only commit state on backend Ok, cleanly revert on cancel/error.
        let syncing = imp.syncing.clone();
        let master_in_flight = imp.master_in_flight.clone();
        let last_ufw_active = imp.last_ufw_active.clone();
        let weak_sw = self.downgrade();
        master_switch.connect_state_set(move |sw, desired| {
            if syncing.get() {
                sw.set_state(desired);
                return glib::Propagation::Stop;
            }
            if master_in_flight.get() {
                let prev = last_ufw_active.get();
                syncing.set(true);
                sw.set_active(prev);
                sw.set_state(prev);
                syncing.set(false);
                return glib::Propagation::Stop;
            }
            master_in_flight.set(true);
            sw.set_sensitive(false);

            let sw_clone = sw.clone();
            let weak_v = weak_sw.clone();
            let sync_flag = syncing.clone();
            let in_flight = master_in_flight.clone();
            let prev_flag = last_ufw_active.clone();

            glib::spawn_future_local(async move {
                let result = tokio::task::spawn_blocking(move || backend::set_enabled(desired))
                    .await
                    .unwrap();
                in_flight.set(false);
                match result {
                    Ok(_) => {
                        prev_flag.set(desired);
                        sync_flag.set(true);
                        sw_clone.set_active(desired);
                        sw_clone.set_state(desired);
                        sync_flag.set(false);
                        sw_clone.set_sensitive(true);
                        if let Some(view) = weak_v.upgrade() {
                            view.trigger_refresh();
                        }
                    }
                    Err(e) => {
                        let prev = prev_flag.get();
                        sync_flag.set(true);
                        sw_clone.set_active(prev);
                        sw_clone.set_state(prev);
                        sync_flag.set(false);
                        sw_clone.set_sensitive(true);
                        show_error(&sw_clone, &i18n("Error"), &e.to_string());
                    }
                }
            });
            glib::Propagation::Stop
        });

        // Incoming policy combo
        let in_in_flight = imp.in_in_flight.clone();
        let last_in = imp.last_incoming_idx.clone();
        let weak_in = self.downgrade();
        let in_handler = incoming_combo.connect_selected_notify(move |combo| {
            let selected = combo.selected();
            if in_in_flight.get() {
                if let Some(view) = weak_in.upgrade() {
                    view.revert_incoming(last_in.get());
                }
                return;
            }
            if selected == last_in.get() {
                return;
            }
            in_in_flight.set(true);
            combo.set_sensitive(false);
            let policy = Policy::from_index(selected);
            let combo_clone = combo.clone();
            let weak_v = weak_in.clone();
            let flag = in_in_flight.clone();
            let prev = last_in.clone();

            glib::spawn_future_local(async move {
                let result = tokio::task::spawn_blocking(move || {
                    backend::set_default_policy(Direction::In, policy)
                })
                .await
                .unwrap();
                flag.set(false);
                combo_clone.set_sensitive(true);
                match result {
                    Ok(_) => {
                        prev.set(selected);
                        combo_clone.set_subtitle(&incoming_policy_subtitle(policy));
                        if let Some(view) = weak_v.upgrade() {
                            view.trigger_refresh();
                        }
                    }
                    Err(e) => {
                        if let Some(view) = weak_v.upgrade() {
                            view.revert_incoming(prev.get());
                        }
                        show_error(&combo_clone, &i18n("Error"), &e.to_string());
                    }
                }
            });
        });

        // Outgoing policy combo — with confirmation dialog before blocking all outbound traffic!
        let out_in_flight = imp.out_in_flight.clone();
        let last_out = imp.last_outgoing_idx.clone();
        let weak_out = self.downgrade();
        let out_handler = outgoing_combo.connect_selected_notify(move |combo| {
            let selected = combo.selected();
            if out_in_flight.get() {
                if let Some(view) = weak_out.upgrade() {
                    view.revert_outgoing(last_out.get());
                }
                return;
            }
            if selected == last_out.get() {
                return;
            }
            let policy = Policy::from_index(selected);
            let prev_idx = last_out.get();

            if matches!(policy, Policy::Deny | Policy::Reject) {
                let parent = combo.root().and_then(|r| r.downcast::<gtk::Window>().ok());
                let dialog = adw::AlertDialog::builder()
                    .heading(i18n("Block All Outgoing Traffic?"))
                    .body(i18n(
                        "Blocking outgoing traffic by default will disconnect applications and system updates unless matching outbound allow rules exist. Continue?",
                    ))
                    .build();
                dialog.add_response("cancel", &i18n("Cancel"));
                dialog.add_response("confirm", &i18n("Block Outgoing"));
                dialog.set_response_appearance("confirm", adw::ResponseAppearance::Destructive);
                dialog.set_default_response(Some("cancel"));
                dialog.set_close_response("cancel");

                let weak_v = weak_out.clone();
                dialog.choose(parent.as_ref(), gtk::gio::Cancellable::NONE, move |response| {
                    if let Some(view) = weak_v.upgrade() {
                        if response == "confirm" {
                            view.apply_outgoing_policy(selected, policy);
                        } else {
                            view.revert_outgoing(prev_idx);
                        }
                    }
                });
            } else if let Some(view) = weak_out.upgrade() {
                view.apply_outgoing_policy(selected, policy);
            }
        });

        // Logging level combo
        let log_in_flight = imp.log_in_flight.clone();
        let last_log = imp.last_logging_idx.clone();
        let weak_log = self.downgrade();
        let log_handler = logging_combo.connect_selected_notify(move |combo| {
            let selected = combo.selected();
            if log_in_flight.get() {
                if let Some(view) = weak_log.upgrade() {
                    view.revert_logging(last_log.get());
                }
                return;
            }
            if selected == last_log.get() {
                return;
            }
            log_in_flight.set(true);
            combo.set_sensitive(false);
            let level = match selected {
                0 => "off",
                1 => "low",
                2 => "medium",
                3 => "high",
                _ => "full",
            };
            let combo_clone = combo.clone();
            let weak_v = weak_log.clone();
            let flag = log_in_flight.clone();
            let prev = last_log.clone();

            glib::spawn_future_local(async move {
                let result = tokio::task::spawn_blocking(move || backend::set_logging(level))
                    .await
                    .unwrap();
                flag.set(false);
                combo_clone.set_sensitive(true);
                match result {
                    Ok(_) => {
                        prev.set(selected);
                        if let Some(view) = weak_v.upgrade() {
                            view.trigger_refresh();
                        }
                    }
                    Err(e) => {
                        if let Some(view) = weak_v.upgrade() {
                            view.revert_logging(prev.get());
                        }
                        show_error(&combo_clone, &i18n("Error"), &e.to_string());
                    }
                }
            });
        });

        // mDNS switch
        let mdns_in_flight = imp.mdns_in_flight.clone();
        let syncing_mdns = imp.syncing.clone();
        let weak_mdns = self.downgrade();
        mdns_switch.connect_active_notify(move |sw| {
            if syncing_mdns.get() || mdns_in_flight.get() {
                return;
            }
            mdns_in_flight.set(true);
            let enabled = sw.is_active();
            let sw_clone = sw.clone();
            let weak_v = weak_mdns.clone();
            let in_flight = mdns_in_flight.clone();
            glib::spawn_future_local(async move {
                sw_clone.set_sensitive(false);
                let result = tokio::task::spawn_blocking(move || backend::set_mdns_enabled(enabled))
                    .await
                    .unwrap();
                in_flight.set(false);
                if let Err(error) = &result {
                    show_error(
                        &sw_clone,
                        &i18n("Network Discovery Error"),
                        &error.to_string(),
                    );
                }
                if let Some(view) = weak_v.upgrade() {
                    view.refresh_mdns();
                }
            });
        });

        *imp.spotlight_card.borrow_mut() = Some(spotlight_card);
        *imp.spotlight_dot.borrow_mut() = Some(dot);
        *imp.spotlight_title.borrow_mut() = Some(spotlight_title);
        *imp.spotlight_summary.borrow_mut() = Some(spotlight_summary);
        *imp.spotlight_expander.borrow_mut() = Some(spotlight_expander);
        *imp.spotlight_details.borrow_mut() = Some(spotlight_details);
        *imp.retry_btn.borrow_mut() = Some(retry_btn);
        *imp.master_switch.borrow_mut() = Some(master_switch);
        *imp.rules_kpi_btn.borrow_mut() = Some(rules_kpi_btn);
        *imp.rules_kpi_value.borrow_mut() = Some(rules_kpi_value);
        *imp.ports_kpi_value.borrow_mut() = Some(ports_kpi_value);
        *imp.blocked_kpi_value.borrow_mut() = Some(blocked_kpi_value);
        *imp.policy_group.borrow_mut() = Some(policy_group);
        *imp.incoming_combo.borrow_mut() = Some(incoming_combo);
        *imp.outgoing_combo.borrow_mut() = Some(outgoing_combo);
        *imp.mdns_switch.borrow_mut() = Some(mdns_switch);
        *imp.logging_combo.borrow_mut() = Some(logging_combo);
        *imp.in_handler.borrow_mut() = Some(in_handler);
        *imp.out_handler.borrow_mut() = Some(out_handler);
        *imp.log_handler.borrow_mut() = Some(log_handler);
    }

    fn apply_outgoing_policy(&self, selected: u32, policy: Policy) {
        let imp = self.imp();
        let Some(combo) = imp.outgoing_combo.borrow().clone() else {
            return;
        };
        imp.out_in_flight.set(true);
        combo.set_sensitive(false);

        let weak_v = self.downgrade();
        let flag = imp.out_in_flight.clone();
        let prev = imp.last_outgoing_idx.clone();

        glib::spawn_future_local(async move {
            let result = tokio::task::spawn_blocking(move || {
                backend::set_default_policy(Direction::Out, policy)
            })
            .await
            .unwrap();
            flag.set(false);
            combo.set_sensitive(true);
            match result {
                Ok(_) => {
                    prev.set(selected);
                    combo.set_subtitle(&outgoing_policy_subtitle(policy));
                    if let Some(view) = weak_v.upgrade() {
                        view.trigger_refresh();
                    }
                }
                Err(e) => {
                    if let Some(view) = weak_v.upgrade() {
                        view.revert_outgoing(prev.get());
                    }
                    show_error(&combo, &i18n("Error"), &e.to_string());
                }
            }
        });
    }

    fn revert_incoming(&self, idx: u32) {
        let imp = self.imp();
        if let (Some(c), Some(h)) = (
            imp.incoming_combo.borrow().as_ref(),
            imp.in_handler.borrow().as_ref(),
        ) {
            c.block_signal(h);
            c.set_selected(idx);
            c.set_subtitle(&incoming_policy_subtitle(Policy::from_index(idx)));
            c.unblock_signal(h);
        }
    }

    fn revert_outgoing(&self, idx: u32) {
        let imp = self.imp();
        if let (Some(c), Some(h)) = (
            imp.outgoing_combo.borrow().as_ref(),
            imp.out_handler.borrow().as_ref(),
        ) {
            c.block_signal(h);
            c.set_selected(idx);
            c.set_subtitle(&outgoing_policy_subtitle(Policy::from_index(idx)));
            c.unblock_signal(h);
        }
    }

    fn revert_logging(&self, idx: u32) {
        let imp = self.imp();
        if let (Some(c), Some(h)) = (
            imp.logging_combo.borrow().as_ref(),
            imp.log_handler.borrow().as_ref(),
        ) {
            c.block_signal(h);
            c.set_selected(idx);
            c.unblock_signal(h);
        }
    }

    pub fn update_state(
        &self,
        ufw_available: bool,
        report: Option<&health::Health>,
        status: Option<&UfwStatus>,
    ) {
        let imp = self.imp();
        let kind = evaluate_protection_state(ufw_available, report, status);

        if let Some(card) = imp.spotlight_card.borrow().as_ref() {
            for cls in [
                "ufw-spotlight-protected",
                "ufw-spotlight-warning",
                "ufw-spotlight-error",
            ] {
                card.remove_css_class(cls);
            }
            if let Some(cls) = kind.spotlight_css_class() {
                card.add_css_class(cls);
            }
        }
        if let Some(dot) = imp.spotlight_dot.borrow().as_ref() {
            set_status_dot_color(dot, kind.dot_color());
        }

        let (title_text, summary_text, show_retry) = match kind {
            ProtectionKind::MissingUfw => (
                i18n("UFW Is Not Installed"),
                i18n("The UFW executable is unavailable. Install ufw to manage firewall rules."),
                false,
            ),
            ProtectionKind::Conflict => {
                let h = report.unwrap();
                (h.title(), h.summary(), true)
            }
            ProtectionKind::Unconfirmed => {
                let msg = report
                    .map(|h| h.summary())
                    .unwrap_or_else(|| i18n("Some checks could not be completed. Use Retry to authorize inspection."));
                (i18n("Cannot Confirm Firewall State"), msg, true)
            }
            ProtectionKind::Inactive => (
                i18n("Protection Off"),
                i18n("UFW firewall is inactive. Turn on the switch to filter incoming connections."),
                false,
            ),
            ProtectionKind::PermissiveIncoming => {
                let st = status.unwrap();
                (
                    i18n("Permissive Incoming"),
                    format!(
                        "{}: {} · {}: {} · {}",
                        i18n("Incoming"),
                        policy_display(st.default_incoming),
                        i18n("Outgoing"),
                        policy_display(st.default_outgoing),
                        format_rule_count(st.rules.len()),
                    ),
                    false,
                )
            }
            ProtectionKind::Protected => {
                let st = status.unwrap();
                (
                    i18n("Protected"),
                    format!(
                        "{}: {} · {}: {} · {}",
                        i18n("Incoming"),
                        policy_display(st.default_incoming),
                        i18n("Outgoing"),
                        policy_display(st.default_outgoing),
                        format_rule_count(st.rules.len()),
                    ),
                    false,
                )
            }
        };

        if let Some(lbl) = imp.spotlight_title.borrow().as_ref() {
            lbl.set_label(&title_text);
        }
        if let Some(lbl) = imp.spotlight_summary.borrow().as_ref() {
            lbl.set_label(&summary_text);
        }
        if let Some(btn) = imp.retry_btn.borrow().as_ref() {
            btn.set_visible(show_retry);
        }

        // Show collapsible health details whenever inspection found conflicts, other managers, or errors
        let show_details = report
            .map(|h| h.needs_attention() || !h.errors.is_empty() || h.has_other_manager_installed())
            .unwrap_or(false);
        if let Some(exp) = imp.spotlight_expander.borrow().as_ref() {
            exp.set_visible(show_details);
        }
        if show_details {
            if let (Some(lbl), Some(h)) = (imp.spotlight_details.borrow().as_ref(), report) {
                lbl.set_label(&h.explanation());
            }
        }

        // Sync master switch without triggering backend
        let ufw_active = status.map(|s| s.active).unwrap_or(false);
        imp.last_ufw_active.set(ufw_active);
        if let Some(sw) = imp.master_switch.borrow().as_ref() {
            imp.syncing.set(true);
            sw.set_active(ufw_active);
            sw.set_state(ufw_active);
            sw.set_sensitive(ufw_available && status.is_some() && !imp.master_in_flight.get());
            imp.syncing.set(false);
        }

        // Sync Policies & Logging
        if let Some(g) = imp.policy_group.borrow().as_ref() {
            g.set_sensitive(ufw_available && ufw_active);
        }
        if let Some(st) = status {
            let in_idx = st.default_incoming.index();
            let out_idx = st.default_outgoing.index();
            let log_idx = match st.logging.to_lowercase().as_str() {
                "low" => 1,
                "medium" => 2,
                "high" => 3,
                "full" => 4,
                _ => 0,
            };
            imp.last_incoming_idx.set(in_idx);
            imp.last_outgoing_idx.set(out_idx);
            imp.last_logging_idx.set(log_idx);
            self.revert_incoming(in_idx);
            self.revert_outgoing(out_idx);
            self.revert_logging(log_idx);
        }
        if let Some(c) = imp.logging_combo.borrow().as_ref() {
            c.set_sensitive(ufw_available && ufw_active && !imp.log_in_flight.get());
        }

        // Sync Active Rules & Blocked Events KPI cards
        if let Some(btn) = imp.rules_kpi_btn.borrow().as_ref() {
            btn.set_sensitive(ufw_available && ufw_active);
        }
        if let Some(lbl) = imp.rules_kpi_value.borrow().as_ref() {
            if ufw_active {
                let count = status.map(|s| s.rules.len()).unwrap_or(0);
                lbl.set_label(&count.to_string());
                lbl.remove_css_class("dim-label");
            } else {
                lbl.set_label(&i18n("Inactive"));
                lbl.add_css_class("dim-label");
            }
        }
        self.refresh_kpi_activity_labels();
    }

    pub fn update_activity_counts(&self, listening_count: usize, blocked_summary: BlockedEventsSummary) {
        let imp = self.imp();
        imp.last_listening_count.set(listening_count);
        imp.last_blocked_summary.set(Some(blocked_summary));
        self.refresh_kpi_activity_labels();
    }

    fn refresh_kpi_activity_labels(&self) {
        let imp = self.imp();
        let ufw_active = imp.last_ufw_active.get();
        let logging_enabled = imp.last_logging_idx.get() > 0;

        if let Some(lbl) = imp.ports_kpi_value.borrow().as_ref() {
            lbl.set_label(&imp.last_listening_count.get().to_string());
        }
        if let Some(lbl) = imp.blocked_kpi_value.borrow().as_ref() {
            let (text, is_dim) = format_blocked_kpi_label(
                ufw_active,
                logging_enabled,
                imp.last_blocked_summary.get(),
            );
            lbl.set_label(&text);
            if is_dim {
                lbl.add_css_class("dim-label");
            } else {
                lbl.remove_css_class("dim-label");
            }
        }
    }

    /// Refresh Avahi independently from UFW so authentication failures and
    /// external systemd changes always resolve back to the real unit state.
    pub fn refresh_mdns(&self) {
        let imp = self.imp();
        if let Some(switch) = imp.mdns_switch.borrow().as_ref() {
            switch.set_sensitive(false);
        }
        let weak_self = self.downgrade();
        glib::spawn_future_local(async move {
            let state = tokio::task::spawn_blocking(backend::read_mdns_state)
                .await
                .unwrap();
            if let Some(view) = weak_self.upgrade() {
                match state {
                    Ok(state) => view.apply_mdns_state(&state),
                    Err(error) => {
                        if let Some(switch) = view.imp().mdns_switch.borrow().as_ref() {
                            show_error(
                                switch,
                                &i18n("Network Discovery Error"),
                                &error.to_string(),
                            );
                        }
                    }
                }
            }
        });
    }

    fn apply_mdns_state(&self, state: &MdnsState) {
        let imp = self.imp();
        if let Some(switch) = imp.mdns_switch.borrow().as_ref() {
            imp.syncing.set(true);
            switch.set_active(state.enabled);
            let subtitle = if !state.available {
                i18n("Avahi is not installed.")
            } else if state.active {
                i18n("Avahi is running; .local names and service discovery are available.")
            } else if state.enabled {
                i18n("Avahi is enabled but not currently running.")
            } else {
                i18n("Avahi is blocked; .local names and service discovery are unavailable.")
            };
            switch.set_subtitle(&subtitle);
            switch.set_sensitive(state.available);
            imp.syncing.set(false);
        }
    }
}

impl Default for OverviewView {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_status(active: bool, incoming: Policy, outgoing: Policy) -> UfwStatus {
        UfwStatus {
            active,
            default_incoming: incoming,
            default_outgoing: outgoing,
            logging: "low".to_string(),
            rules: Vec::new(),
        }
    }

    fn clean_health() -> health::Health {
        health::Health {
            ufw_available: true,
            managers: Vec::new(),
            errors: Vec::new(),
            ufw_status: None,
            ufw_status_error: None,
        }
    }

    #[test]
    fn active_with_deny_incoming_is_protected() {
        let h = clean_health();
        let st = sample_status(true, Policy::Deny, Policy::Allow);
        assert_eq!(
            evaluate_protection_state(true, Some(&h), Some(&st)),
            ProtectionKind::Protected
        );
    }

    #[test]
    fn active_with_allow_incoming_degrades_to_permissive_warning() {
        let h = clean_health();
        let st = sample_status(true, Policy::Allow, Policy::Allow);
        assert_eq!(
            evaluate_protection_state(true, Some(&h), Some(&st)),
            ProtectionKind::PermissiveIncoming
        );
    }

    #[test]
    fn inactive_ufw_is_not_protected() {
        let h = clean_health();
        let st = sample_status(false, Policy::Deny, Policy::Allow);
        assert_eq!(
            evaluate_protection_state(true, Some(&h), Some(&st)),
            ProtectionKind::Inactive
        );
    }

    #[test]
    fn missing_status_is_unconfirmed() {
        let h = clean_health();
        assert_eq!(
            evaluate_protection_state(true, Some(&h), None),
            ProtectionKind::Unconfirmed
        );
    }

    #[test]
    fn health_errors_degrade_protected_to_unconfirmed() {
        let mut h = clean_health();
        h.errors.push("nftables inspection denied".to_string());
        let st = sample_status(true, Policy::Deny, Policy::Allow);
        assert_eq!(
            evaluate_protection_state(true, Some(&h), Some(&st)),
            ProtectionKind::Unconfirmed
        );
    }

    #[test]
    fn missing_ufw_takes_precedence() {
        let h = clean_health();
        assert_eq!(
            evaluate_protection_state(false, Some(&h), None),
            ProtectionKind::MissingUfw
        );
    }

    #[test]
    fn policy_subtitles_distinguish_deny_and_reject() {
        assert_ne!(
            incoming_policy_subtitle(Policy::Deny),
            incoming_policy_subtitle(Policy::Reject)
        );
        assert!(incoming_policy_subtitle(Policy::Deny).contains("Silently drops"));
        assert!(incoming_policy_subtitle(Policy::Reject).contains("refusal"));
        assert_ne!(
            outgoing_policy_subtitle(Policy::Deny),
            outgoing_policy_subtitle(Policy::Reject)
        );
        assert!(outgoing_policy_subtitle(Policy::Allow).contains("recommended"));
    }

    #[test]
    fn blocked_kpi_distinguishes_inactive_logging_off_unavailable_and_count() {
        use super::format_blocked_kpi_label;
        use crate::ufw::stats::BlockedEventsSummary;

        assert_eq!(
            format_blocked_kpi_label(false, true, Some(BlockedEventsSummary::Count(5))),
            ("Inactive".to_string(), true)
        );
        assert_eq!(
            format_blocked_kpi_label(true, false, Some(BlockedEventsSummary::Count(0))),
            ("Logging Off".to_string(), true)
        );
        assert_eq!(
            format_blocked_kpi_label(true, true, Some(BlockedEventsSummary::PermissionDenied)),
            ("Unavailable".to_string(), true)
        );
        assert_eq!(
            format_blocked_kpi_label(true, true, Some(BlockedEventsSummary::Unavailable)),
            ("Unavailable".to_string(), true)
        );
        assert_eq!(
            format_blocked_kpi_label(true, true, Some(BlockedEventsSummary::Count(12))),
            ("12".to_string(), false)
        );
    }
}
