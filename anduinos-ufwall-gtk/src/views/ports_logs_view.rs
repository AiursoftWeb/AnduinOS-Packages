use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;
use std::cell::{Cell, RefCell};

use crate::i18n::i18n;
use crate::ufw::stats::{self, BlockedEvent, BlockedEventsSummary, FirewallLogError};

pub fn format_event_title(event: &BlockedEvent) -> String {
    if event.dst_port.is_empty() {
        if event.protocol.is_empty() {
            format!("{} → {}", event.src_ip, event.dst_ip)
        } else {
            format!("{} → {} ({})", event.src_ip, event.dst_ip, event.protocol)
        }
    } else if event.protocol.is_empty() {
        format!("{} → {}", event.src_ip, event.dst_port)
    } else {
        format!("{} → {} ({})", event.src_ip, event.dst_port, event.protocol)
    }
}

pub fn event_action_badge_label(action: &str) -> String {
    if action == "BLOCK" {
        i18n("BLOCK")
    } else {
        i18n("ALLOW")
    }
}

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct PortsLogsView {
        pub listening_group: RefCell<Option<adw::PreferencesGroup>>,
        pub top_ips_group: RefCell<Option<adw::PreferencesGroup>>,
        pub top_ports_group: RefCell<Option<adw::PreferencesGroup>>,
        pub log_list: RefCell<Option<gtk::ListBox>>,
        pub log_count_combo: RefCell<Option<adw::ComboRow>>,
        pub listening_rows: RefCell<Vec<gtk::Widget>>,
        pub top_ips_rows: RefCell<Vec<gtk::Widget>>,
        pub top_ports_rows: RefCell<Vec<gtk::Widget>>,
        pub log_rows: RefCell<Vec<gtk::Widget>>,
        pub ufw_active: Cell<bool>,
        pub logging_enabled: Cell<bool>,
        pub last_events: RefCell<Option<Result<Vec<BlockedEvent>, FirewallLogError>>>,
        pub last_listening: RefCell<Option<Vec<stats::ListeningPort>>>,
        pub on_counts_updated: RefCell<Option<Box<dyn Fn(usize, BlockedEventsSummary)>>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for PortsLogsView {
        const NAME: &'static str = "UfwallPortsLogsView";
        type Type = super::PortsLogsView;
        type ParentType = adw::PreferencesPage;
    }

    impl ObjectImpl for PortsLogsView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
        }
    }

    impl WidgetImpl for PortsLogsView {}
    impl PreferencesPageImpl for PortsLogsView {}
}

glib::wrapper! {
    pub struct PortsLogsView(ObjectSubclass<imp::PortsLogsView>)
        @extends gtk::Widget, adw::PreferencesPage,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl PortsLogsView {
    pub fn new() -> Self {
        glib::Object::builder()
            .property("title", i18n("Ports & Logs"))
            .property("icon-name", "network-server-symbolic")
            .build()
    }

    pub fn set_on_counts_updated<F: Fn(usize, BlockedEventsSummary) + 'static>(&self, cb: F) {
        *self.imp().on_counts_updated.borrow_mut() = Some(Box::new(cb));
    }

    /// Sync UFW active & logging state so empty log views distinguish logging-off from 0 events.
    pub fn set_logging_state(&self, ufw_active: bool, logging_enabled: bool) {
        let imp = self.imp();
        let changed =
            imp.ufw_active.get() != ufw_active || imp.logging_enabled.get() != logging_enabled;
        imp.ufw_active.set(ufw_active);
        imp.logging_enabled.set(logging_enabled);
        if changed {
            let cached_events = imp.last_events.borrow().clone();
            let cached_listening = imp.last_listening.borrow().clone();
            if let (Some(events), Some(listening)) = (cached_events, cached_listening) {
                self.render(events, listening);
            }
        }
    }

    fn setup_ui(&self) {
        let imp = self.imp();

        // 1. Listening ports first — most immediately actionable troubleshooting info
        let listening_group = adw::PreferencesGroup::builder()
            .title(i18n("Listening Ports"))
            .description(i18n("Local services currently accepting incoming connections."))
            .build();
        self.add(&listening_group);

        // 2. Top blocked connections
        let top_ips_group = adw::PreferencesGroup::builder()
            .title(i18n("Top Blocked Connections"))
            .build();
        self.add(&top_ips_group);

        // 3. Top blocked ports
        let top_ports_group = adw::PreferencesGroup::builder()
            .title(i18n("Top Blocked Ports"))
            .build();
        self.add(&top_ports_group);

        // 4. Recent firewall events (shows both BLOCK and ALLOW with explicit action badges)
        let log_group = adw::PreferencesGroup::builder()
            .title(i18n("Recent Firewall Events"))
            .build();

        let log_count_combo = adw::ComboRow::builder()
            .title(i18n("Show"))
            .model(&gtk::StringList::new(&["50", "100", "500", "1000"]))
            .build();
        log_count_combo.set_selected(0);
        log_group.add(&log_count_combo);

        let log_list = gtk::ListBox::builder()
            .css_classes(["boxed-list"])
            .selection_mode(gtk::SelectionMode::None)
            .margin_top(12)
            .build();
        log_group.add(&log_list);
        self.add(&log_group);

        let weak_self = self.downgrade();
        log_count_combo.connect_selected_notify(move |_| {
            if let Some(view) = weak_self.upgrade() {
                view.refresh_statistics();
            }
        });

        *imp.listening_group.borrow_mut() = Some(listening_group);
        *imp.top_ips_group.borrow_mut() = Some(top_ips_group);
        *imp.top_ports_group.borrow_mut() = Some(top_ports_group);
        *imp.log_list.borrow_mut() = Some(log_list);
        *imp.log_count_combo.borrow_mut() = Some(log_count_combo);
    }

    pub fn refresh_statistics(&self) {
        let imp = self.imp();
        let limit = match imp
            .log_count_combo
            .borrow()
            .as_ref()
            .map(|c| c.selected())
            .unwrap_or(0)
        {
            0 => 50,
            1 => 100,
            2 => 500,
            _ => 1000,
        };

        let weak_self = self.downgrade();
        glib::spawn_future_local(async move {
            let events = tokio::task::spawn_blocking(move || stats::read_blocked_events(limit))
                .await
                .unwrap();

            let listening = tokio::task::spawn_blocking(stats::read_listening_ports)
                .await
                .unwrap();

            if let Some(view) = weak_self.upgrade() {
                view.populate(events, listening);
            }
        });
    }

    fn populate(
        &self,
        events: Result<Vec<BlockedEvent>, FirewallLogError>,
        listening: Result<Vec<stats::ListeningPort>, crate::ufw::types::UfwError>,
    ) {
        let imp = self.imp();
        let listening_list = listening.unwrap_or_default();
        *imp.last_events.borrow_mut() = Some(events.clone());
        *imp.last_listening.borrow_mut() = Some(listening_list.clone());
        self.render(events, listening_list);
    }

    fn render(
        &self,
        events_result: Result<Vec<BlockedEvent>, FirewallLogError>,
        listening: Vec<stats::ListeningPort>,
    ) {
        let imp = self.imp();
        let ufw_active = imp.ufw_active.get();
        let logging_enabled = imp.logging_enabled.get();

        let blocked_summary = match &events_result {
            Ok(events) => BlockedEventsSummary::Count(
                events.iter().filter(|e| e.action == "BLOCK").count(),
            ),
            Err(err) => err.to_summary(),
        };

        if let Some(cb) = imp.on_counts_updated.borrow().as_ref() {
            cb(listening.len(), blocked_summary);
        }

        // Listening ports
        if let Some(group) = imp.listening_group.borrow().as_ref() {
            for row in imp.listening_rows.borrow().iter() {
                group.remove(row);
            }
            imp.listening_rows.borrow_mut().clear();

            if listening.is_empty() {
                let row = adw::ActionRow::builder()
                    .title(i18n("No listening ports detected"))
                    .activatable(false)
                    .build();
                group.add(&row);
                imp.listening_rows
                    .borrow_mut()
                    .push(row.upcast::<gtk::Widget>());
            } else {
                for lp in &listening {
                    let subtitle = if lp.process.is_empty() {
                        lp.local_address.clone()
                    } else {
                        format!("{} · {}", lp.local_address, lp.process)
                    };
                    let icon = gtk::Image::from_icon_name("network-server-symbolic");
                    let row = adw::ActionRow::builder()
                        .title(&format!("{}/{}", lp.port, lp.protocol))
                        .subtitle(&subtitle)
                        .activatable(false)
                        .build();
                    row.add_prefix(&icon);
                    group.add(&row);
                    imp.listening_rows
                        .borrow_mut()
                        .push(row.upcast::<gtk::Widget>());
                }
            }
        }

        let log_unreadable_title = match &events_result {
            Err(FirewallLogError::PermissionDenied(_)) => {
                Some(i18n("No permission to read system firewall logs"))
            }
            Err(FirewallLogError::Unavailable(_)) => {
                Some(i18n("System firewall logs are unavailable"))
            }
            Ok(_) => None,
        };

        // Top blocked connections
        if let Some(group) = imp.top_ips_group.borrow().as_ref() {
            for row in imp.top_ips_rows.borrow().iter() {
                group.remove(row);
            }
            imp.top_ips_rows.borrow_mut().clear();

            if let Some(err_title) = &log_unreadable_title {
                let row = adw::ActionRow::builder()
                    .title(err_title)
                    .activatable(false)
                    .build();
                group.add(&row);
                imp.top_ips_rows
                    .borrow_mut()
                    .push(row.upcast::<gtk::Widget>());
            } else {
                let events = events_result.as_ref().ok().map(|v| v.as_slice()).unwrap_or(&[]);
                let top = stats::top_blocked_connections(events, 7);
                if top.is_empty() {
                    let title = if ufw_active && !logging_enabled {
                        i18n("Firewall logging is turned off")
                    } else {
                        i18n("No blocked connections in recent events")
                    };
                    let row = adw::ActionRow::builder()
                        .title(&title)
                        .activatable(false)
                        .build();
                    group.add(&row);
                    imp.top_ips_rows
                        .borrow_mut()
                        .push(row.upcast::<gtk::Widget>());
                } else {
                    let max_count = top[0].1.max(1);
                    for (conn, count) in &top {
                        let box_widget = gtk::Box::builder()
                            .orientation(gtk::Orientation::Vertical)
                            .spacing(4)
                            .margin_top(6)
                            .margin_bottom(6)
                            .margin_start(12)
                            .margin_end(12)
                            .build();

                        let label_box = gtk::Box::builder()
                            .orientation(gtk::Orientation::Horizontal)
                            .build();
                        let title = gtk::Label::builder()
                            .label(conn)
                            .halign(gtk::Align::Start)
                            .hexpand(true)
                            .build();
                        let count_label = gtk::Label::builder()
                            .label(&count.to_string())
                            .css_classes(["dim-label"])
                            .build();
                        label_box.append(&title);
                        label_box.append(&count_label);

                        let progress = gtk::ProgressBar::builder()
                            .fraction(*count as f64 / max_count as f64)
                            .build();
                        progress.add_css_class("error");

                        box_widget.append(&label_box);
                        box_widget.append(&progress);

                        let row = adw::ActionRow::builder().child(&box_widget).build();
                        group.add(&row);
                        imp.top_ips_rows
                            .borrow_mut()
                            .push(row.upcast::<gtk::Widget>());
                    }
                }
            }
        }

        // Top blocked ports
        if let Some(group) = imp.top_ports_group.borrow().as_ref() {
            for row in imp.top_ports_rows.borrow().iter() {
                group.remove(row);
            }
            imp.top_ports_rows.borrow_mut().clear();

            if let Some(err_title) = &log_unreadable_title {
                let row = adw::ActionRow::builder()
                    .title(err_title)
                    .activatable(false)
                    .build();
                group.add(&row);
                imp.top_ports_rows
                    .borrow_mut()
                    .push(row.upcast::<gtk::Widget>());
            } else {
                let events = events_result.as_ref().ok().map(|v| v.as_slice()).unwrap_or(&[]);
                let top = stats::top_blocked_ports(events, 7);
                if top.is_empty() {
                    let title = if ufw_active && !logging_enabled {
                        i18n("Firewall logging is turned off")
                    } else {
                        i18n("No blocked ports in recent events")
                    };
                    let row = adw::ActionRow::builder()
                        .title(&title)
                        .activatable(false)
                        .build();
                    group.add(&row);
                    imp.top_ports_rows
                        .borrow_mut()
                        .push(row.upcast::<gtk::Widget>());
                } else {
                    let max_count = top[0].1.max(1);
                    for (port, count) in &top {
                        let box_widget = gtk::Box::builder()
                            .orientation(gtk::Orientation::Vertical)
                            .spacing(4)
                            .margin_top(6)
                            .margin_bottom(6)
                            .margin_start(12)
                            .margin_end(12)
                            .build();

                        let label_box = gtk::Box::builder()
                            .orientation(gtk::Orientation::Horizontal)
                            .build();
                        let title = gtk::Label::builder()
                            .label(port)
                            .halign(gtk::Align::Start)
                            .hexpand(true)
                            .build();
                        let count_label = gtk::Label::builder()
                            .label(&count.to_string())
                            .css_classes(["dim-label"])
                            .build();
                        label_box.append(&title);
                        label_box.append(&count_label);

                        let progress = gtk::ProgressBar::builder()
                            .fraction(*count as f64 / max_count as f64)
                            .build();
                        progress.add_css_class("warning");

                        box_widget.append(&label_box);
                        box_widget.append(&progress);

                        let row = adw::ActionRow::builder().child(&box_widget).build();
                        group.add(&row);
                        imp.top_ports_rows
                            .borrow_mut()
                            .push(row.upcast::<gtk::Widget>());
                    }
                }
            }
        }

        // Recent firewall events
        if let Some(list) = imp.log_list.borrow().as_ref() {
            for row in imp.log_rows.borrow().iter() {
                list.remove(row);
            }
            imp.log_rows.borrow_mut().clear();

            if let Some(err_title) = &log_unreadable_title {
                let row = adw::ActionRow::builder()
                    .title(err_title)
                    .activatable(false)
                    .build();
                list.append(&row);
                imp.log_rows.borrow_mut().push(row.upcast::<gtk::Widget>());
            } else {
                let events = events_result.as_ref().ok().map(|v| v.as_slice()).unwrap_or(&[]);
                if events.is_empty() {
                    let row = if ufw_active && !logging_enabled {
                        adw::ActionRow::builder()
                            .title(i18n("Firewall logging is turned off"))
                            .subtitle(i18n(
                                "Enable logging in Overview to record firewall events.",
                            ))
                            .activatable(false)
                            .build()
                    } else {
                        adw::ActionRow::builder()
                            .title(i18n("No recent firewall events"))
                            .activatable(false)
                            .build()
                    };
                    list.append(&row);
                    imp.log_rows.borrow_mut().push(row.upcast::<gtk::Widget>());
                } else {
                    // Show most recent events first (journalctl returns chronological order)
                    for event in events.iter().rev() {
                        let is_block = event.action == "BLOCK";
                        let icon_name = if is_block {
                            "security-high-symbolic"
                        } else {
                            "security-low-symbolic"
                        };
                        let icon = gtk::Image::from_icon_name(icon_name);
                        if is_block {
                            icon.add_css_class("error");
                        } else {
                            icon.add_css_class("success");
                        }

                        let badge_label = event_action_badge_label(&event.action);
                        let action_badge = gtk::Label::builder()
                            .label(&badge_label)
                            .valign(gtk::Align::Center)
                            .css_classes(if is_block {
                                ["caption", "heading", "error"]
                            } else {
                                ["caption", "heading", "success"]
                            })
                            .build();

                        let row = adw::ActionRow::builder()
                            .title(&format_event_title(event))
                            .subtitle(&event.timestamp)
                            .activatable(false)
                            .build();
                        row.add_prefix(&icon);
                        row.add_suffix(&action_badge);

                        list.append(&row);
                        imp.log_rows.borrow_mut().push(row.upcast::<gtk::Widget>());
                    }
                }
            }
        }
    }
}

impl Default for PortsLogsView {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::{event_action_badge_label, format_event_title};
    use crate::ufw::stats::BlockedEvent;

    #[test]
    fn event_action_badge_distinguishes_block_and_allow() {
        assert_eq!(event_action_badge_label("BLOCK"), "BLOCK");
        assert_eq!(event_action_badge_label("ALLOW"), "ALLOW");
    }

    #[test]
    fn formats_tcp_and_portless_icmp_event_titles_cleanly() {
        let tcp = BlockedEvent {
            timestamp: "2026-12-30T07:00:00+0000".to_string(),
            src_ip: "198.51.100.2".to_string(),
            dst_ip: "192.168.1.5".to_string(),
            dst_port: "22".to_string(),
            protocol: "TCP".to_string(),
            action: "BLOCK".to_string(),
        };
        assert_eq!(format_event_title(&tcp), "198.51.100.2 → 22 (TCP)");

        let icmp = BlockedEvent {
            dst_port: String::new(),
            protocol: "ICMP".to_string(),
            ..tcp
        };
        assert_eq!(
            format_event_title(&icmp),
            "198.51.100.2 → 192.168.1.5 (ICMP)"
        );
    }
}
