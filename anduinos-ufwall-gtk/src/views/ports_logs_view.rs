use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;
use std::cell::RefCell;

use crate::i18n::i18n;
use crate::ufw::stats;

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
        pub on_counts_updated: RefCell<Option<Box<dyn Fn(usize, usize)>>>,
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

    pub fn set_on_counts_updated<F: Fn(usize, usize) + 'static>(&self, cb: F) {
        *self.imp().on_counts_updated.borrow_mut() = Some(Box::new(cb));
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

        // 4. Recent blocked events
        let log_group = adw::PreferencesGroup::builder()
            .title(i18n("Recent Blocked Events"))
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
        events: Result<Vec<stats::BlockedEvent>, crate::ufw::types::UfwError>,
        listening: Result<Vec<stats::ListeningPort>, crate::ufw::types::UfwError>,
    ) {
        let imp = self.imp();
        let events = events.unwrap_or_default();
        let listening = listening.unwrap_or_default();
        let blocked_count = events.iter().filter(|e| e.action == "BLOCK").count();

        if let Some(cb) = imp.on_counts_updated.borrow().as_ref() {
            cb(listening.len(), blocked_count);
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

        // Top blocked connections
        if let Some(group) = imp.top_ips_group.borrow().as_ref() {
            for row in imp.top_ips_rows.borrow().iter() {
                group.remove(row);
            }
            imp.top_ips_rows.borrow_mut().clear();

            let top = stats::top_blocked_connections(&events, 7);
            if top.is_empty() {
                let row = adw::ActionRow::builder()
                    .title(i18n("No blocked connections in recent events"))
                    .build();
                group.add(&row);
                imp.top_ips_rows
                    .borrow_mut()
                    .push(row.upcast::<gtk::Widget>());
            } else {
                let max_count = top.first().map(|(_, c)| *c).unwrap_or(1);
                for (ip, count) in &top {
                    let box_widget = gtk::Box::builder()
                        .orientation(gtk::Orientation::Vertical)
                        .spacing(4)
                        .margin_top(8)
                        .margin_bottom(8)
                        .margin_start(12)
                        .margin_end(12)
                        .build();

                    let label_box = gtk::Box::builder()
                        .orientation(gtk::Orientation::Horizontal)
                        .build();
                    let title = gtk::Label::builder()
                        .label(ip)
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

        // Top blocked ports
        if let Some(group) = imp.top_ports_group.borrow().as_ref() {
            for row in imp.top_ports_rows.borrow().iter() {
                group.remove(row);
            }
            imp.top_ports_rows.borrow_mut().clear();

            let top = stats::top_blocked_ports(&events, 7);
            if top.is_empty() {
                let row = adw::ActionRow::builder()
                    .title(i18n("No blocked ports in recent events"))
                    .build();
                group.add(&row);
                imp.top_ports_rows
                    .borrow_mut()
                    .push(row.upcast::<gtk::Widget>());
            } else {
                let max_count = top.first().map(|(_, c)| *c).unwrap_or(1);
                for (port, count) in &top {
                    let box_widget = gtk::Box::builder()
                        .orientation(gtk::Orientation::Vertical)
                        .spacing(4)
                        .margin_top(8)
                        .margin_bottom(8)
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

        // Recent blocked events
        if let Some(list) = imp.log_list.borrow().as_ref() {
            for row in imp.log_rows.borrow().iter() {
                list.remove(row);
            }
            imp.log_rows.borrow_mut().clear();

            if events.is_empty() {
                let row = adw::ActionRow::builder()
                    .title(i18n("No recent firewall events"))
                    .activatable(false)
                    .build();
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

                    let row = adw::ActionRow::builder()
                        .title(&format!(
                            "{} → {} ({})",
                            event.src_ip, event.dst_port, event.protocol
                        ))
                        .subtitle(&event.timestamp)
                        .activatable(false)
                        .build();
                    row.add_prefix(&icon);

                    list.append(&row);
                    imp.log_rows.borrow_mut().push(row.upcast::<gtk::Widget>());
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
