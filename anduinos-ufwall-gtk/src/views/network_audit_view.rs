use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::gio;
use gtk::glib;
use std::cell::{Cell, RefCell};
use std::rc::Rc;

use crate::i18n::i18n;
use crate::ufw::traffic_monitor::{ConnectionStat, TrafficMonitorHandle};

// Distinct high-contrast colors on dark/light Glass Card surfaces:
// Upload = Emerald Green, Download = Blue, Red = strictly blocked / destructive.
const UPLOAD_RGB: (f64, f64, f64) = (0.18, 0.76, 0.49);
const DOWNLOAD_RGB: (f64, f64, f64) = (0.29, 0.60, 0.96);

fn block_button_tooltip(ufw_active: bool) -> String {
    if ufw_active {
        i18n("Block this IP")
    } else {
        i18n("Enable the firewall in Overview to block IPs")
    }
}

fn format_block_dialog_body(is_inbound: bool, process_name: &str, ip: &str) -> String {
    let lead = if is_inbound {
        i18n("Deny new inbound connections from")
    } else {
        i18n("Deny new outbound connections to")
    };
    format!(
        "{}: {} ({})\n{}",
        lead,
        ip,
        process_name,
        i18n("Applies system-wide to this IP for new connections only. Existing connections and earlier allow rules are unaffected.")
    )
}

fn format_block_toast_title(ip: &str) -> String {
    format!("{}: {}", i18n("Deny rule added"), ip)
}

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct NetworkAuditView {
        pub data_model: RefCell<Option<gio::ListStore>>,
        pub list_box: RefCell<Option<gtk::ListBox>>,
        pub resolve_dns_switch: RefCell<Option<gtk::Switch>>,
        pub pending_sender: RefCell<Option<async_channel::Sender<Result<Vec<ConnectionStat>, String>>>>,
        pub monitor_handle: Rc<RefCell<Option<TrafficMonitorHandle>>>,
        pub ufw_active: Rc<Cell<bool>>,
        pub block_buttons: Rc<RefCell<Vec<gtk::Button>>>,
        pub on_toast: Rc<RefCell<Option<Box<dyn Fn(adw::Toast)>>>>,
        pub on_rules_changed: Rc<RefCell<Option<Box<dyn Fn()>>>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for NetworkAuditView {
        const NAME: &'static str = "NetworkAuditView";
        type Type = super::NetworkAuditView;
        type ParentType = adw::Bin;
    }

    impl ObjectImpl for NetworkAuditView {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.setup_ui();
        }
    }

    impl WidgetImpl for NetworkAuditView {}
    impl BinImpl for NetworkAuditView {}
}

glib::wrapper! {
    pub struct NetworkAuditView(ObjectSubclass<imp::NetworkAuditView>)
        @extends gtk::Widget, adw::Bin,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl NetworkAuditView {
    pub fn new() -> Self {
        glib::Object::builder().build()
    }

    pub fn set_on_toast<F: Fn(adw::Toast) + 'static>(&self, cb: F) {
        *self.imp().on_toast.borrow_mut() = Some(Box::new(cb));
    }

    pub fn set_on_rules_changed<F: Fn() + 'static>(&self, cb: F) {
        *self.imp().on_rules_changed.borrow_mut() = Some(Box::new(cb));
    }

    /// Lazily start the background packet auditor on first entry into Live Traffic.
    pub fn ensure_monitoring_started(&self) {
        let imp = self.imp();
        if imp.monitor_handle.borrow().is_some() {
            return;
        }
        if let Some(sender) = imp.pending_sender.borrow_mut().take() {
            let resolve_dns = imp
                .resolve_dns_switch
                .borrow()
                .as_ref()
                .map(|s| s.is_active())
                .unwrap_or(false);
            let handle = crate::ufw::traffic_monitor::TrafficMonitor::start_monitoring(
                sender,
                resolve_dns,
            );
            *imp.monitor_handle.borrow_mut() = Some(handle);
        }
    }

    /// Stop the background packet auditor cleanly (e.g., when closing the window).
    pub fn stop_monitoring(&self) {
        let imp = self.imp();
        imp.pending_sender.borrow_mut().take();
        if let Some(handle) = imp.monitor_handle.borrow_mut().take() {
            handle.stop();
        }
    }

    /// Sync current UFW active status so IP deny buttons stay disabled while UFW is off.
    pub fn set_ufw_active(&self, active: bool) {
        let imp = self.imp();
        imp.ufw_active.set(active);
        let tooltip = block_button_tooltip(active);
        for btn in imp.block_buttons.borrow().iter() {
            btn.set_sensitive(active);
            btn.set_tooltip_text(Some(&tooltip));
        }
    }

    fn setup_ui(&self) {
        let imp = self.imp();

        let main_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(0)
            .build();

        // 1. Live Traffic Graph Card (native Pango legend above chart — zero CJK tofu & zero overlap)
        let graph_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .vexpand(false)
            .margin_top(16)
            .margin_bottom(12)
            .margin_start(16)
            .margin_end(16)
            .css_classes(["card"])
            .build();

        let legend_bar = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(16)
            .margin_top(10)
            .margin_bottom(4)
            .margin_start(14)
            .margin_end(14)
            .build();

        let legend_up = gtk::Label::builder()
            .label(&format!("▲ {}: 0 B/s", i18n("Upload")))
            .css_classes(["caption-heading", "monospace", "success", "ufw-speed-up"])
            .halign(gtk::Align::Start)
            .build();
        let legend_down = gtk::Label::builder()
            .label(&format!("▼ {}: 0 B/s", i18n("Download")))
            .css_classes(["caption-heading", "monospace", "accent", "ufw-speed-down"])
            .halign(gtk::Align::Start)
            .build();
        let legend_spacer = gtk::Box::builder().hexpand(true).build();
        let legend_max = gtk::Label::builder()
            .label(&format!("{}: 10.0 KB/s", i18n("Max")))
            .css_classes(["caption", "monospace", "dim-label"])
            .halign(gtk::Align::End)
            .build();

        legend_bar.append(&legend_up);
        legend_bar.append(&legend_down);
        legend_bar.append(&legend_spacer);
        legend_bar.append(&legend_max);
        graph_box.append(&legend_bar);

        let history: Rc<RefCell<Vec<(u64, u64)>>> = Rc::new(RefCell::new(Vec::new()));

        let drawing_area = gtk::DrawingArea::builder()
            .hexpand(true)
            .height_request(118)
            .margin_top(4)
            .margin_bottom(10)
            .margin_start(14)
            .margin_end(14)
            .tooltip_text(&i18n(
                "Network Traffic\nGreen line: Upload speed\nBlue line: Download speed",
            ))
            .build();

        let draw_history = history.clone();
        drawing_area.set_draw_func(move |_, cr, width, height| {
            let data = draw_history.borrow();
            let width = width as f64;
            let height = height as f64;

            // Subtle horizontal reference grid lines
            cr.set_line_width(1.0);
            cr.set_source_rgba(0.55, 0.62, 0.72, 0.14);
            for frac in [0.25, 0.50, 0.75] {
                let y = height * frac;
                cr.move_to(0.0, y);
                cr.line_to(width, y);
            }
            let _ = cr.stroke();

            let mut max_speed = 1024.0 * 10.0;
            for &(up, down) in data.iter() {
                let up = up as f64;
                let down = down as f64;
                if up > max_speed {
                    max_speed = up;
                }
                if down > max_speed {
                    max_speed = down;
                }
            }

            let max_points = 60_usize;
            let step_x = width / (max_points as f64 - 1.0);
            let scale_y = (height - 8.0) / max_speed;

            let start_idx = if data.len() > max_points {
                data.len() - max_points
            } else {
                0
            };
            let display_data = &data[start_idx..];

            if !display_data.is_empty() {
                // Draw Upload (Emerald Green)
                cr.set_source_rgba(UPLOAD_RGB.0, UPLOAD_RGB.1, UPLOAD_RGB.2, 0.96);
                cr.set_line_width(2.0);
                for (i, &(up, _)) in display_data.iter().enumerate() {
                    let x = width - ((display_data.len() - 1 - i) as f64 * step_x);
                    let y = height - 4.0 - (up as f64 * scale_y);
                    if i == 0 {
                        cr.move_to(x, y);
                    } else {
                        cr.line_to(x, y);
                    }
                }
                let _ = cr.stroke();

                // Draw Download (Blue)
                cr.set_source_rgba(DOWNLOAD_RGB.0, DOWNLOAD_RGB.1, DOWNLOAD_RGB.2, 0.98);
                cr.set_line_width(2.0);
                for (i, &(_, down)) in display_data.iter().enumerate() {
                    let x = width - ((display_data.len() - 1 - i) as f64 * step_x);
                    let y = height - 4.0 - (down as f64 * scale_y);
                    if i == 0 {
                        cr.move_to(x, y);
                    } else {
                        cr.line_to(x, y);
                    }
                }
                let _ = cr.stroke();
            }
        });

        graph_box.append(&drawing_area);
        main_box.append(&graph_box);

        // 2. Two-row responsive search and filter toolbar (never clips in long locales or narrow windows)
        let filter_container = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(8)
            .margin_start(16)
            .margin_end(16)
            .margin_bottom(12)
            .build();

        let search_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(10)
            .build();

        let search_entry = gtk::SearchEntry::builder()
            .hexpand(true)
            .placeholder_text(&i18n("Search Process or IP..."))
            .css_classes(["ufw-search"])
            .build();

        let resolve_dns_switch = gtk::Switch::builder()
            .valign(gtk::Align::Center)
            .active(false)
            .build();
        *imp.resolve_dns_switch.borrow_mut() = Some(resolve_dns_switch.clone());

        let monitor_handle_for_switch = imp.monitor_handle.clone();
        resolve_dns_switch.connect_active_notify(move |sw| {
            if let Some(handle) = monitor_handle_for_switch.borrow().as_ref() {
                handle.set_resolve_dns(sw.is_active());
            }
        });

        let switch_label = gtk::Label::builder()
            .label(&i18n("Resolve Domains"))
            .valign(gtk::Align::Center)
            .build();

        let pause_btn = gtk::ToggleButton::builder()
            .icon_name("media-playback-pause-symbolic")
            .tooltip_text(&i18n("Pause list updates"))
            .valign(gtk::Align::Center)
            .build();

        search_row.append(&search_entry);
        search_row.append(&pause_btn);
        search_row.append(&switch_label);
        search_row.append(&resolve_dns_switch);

        let chips_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(10)
            .build();

        let direction_box = gtk::Box::builder()
            .css_classes(["linked"])
            .valign(gtk::Align::Center)
            .build();
        let btn_all = gtk::ToggleButton::builder()
            .label(&i18n("All"))
            .active(true)
            .build();
        let btn_in = gtk::ToggleButton::builder()
            .label(&i18n("Inbound"))
            .group(&btn_all)
            .build();
        let btn_out = gtk::ToggleButton::builder()
            .label(&i18n("Outbound"))
            .group(&btn_all)
            .build();
        direction_box.append(&btn_all);
        direction_box.append(&btn_in);
        direction_box.append(&btn_out);

        let proto_box = gtk::Box::builder()
            .css_classes(["linked"])
            .valign(gtk::Align::Center)
            .build();
        let proto_all = gtk::ToggleButton::builder()
            .label(&i18n("All"))
            .active(true)
            .build();
        let proto_tcp = gtk::ToggleButton::builder()
            .label(&i18n("TCP"))
            .group(&proto_all)
            .build();
        let proto_udp = gtk::ToggleButton::builder()
            .label(&i18n("UDP"))
            .group(&proto_all)
            .build();
        proto_box.append(&proto_all);
        proto_box.append(&proto_tcp);
        proto_box.append(&proto_udp);

        chips_row.append(&direction_box);
        chips_row.append(&proto_box);

        filter_container.append(&search_row);
        filter_container.append(&chips_row);

        main_box.append(&filter_container);

        // 3. Connections list
        let list_store = gio::ListStore::new::<glib::Object>();
        *imp.data_model.borrow_mut() = Some(list_store);

        let list_box = gtk::ListBox::builder()
            .css_classes(["boxed-list"])
            .margin_start(16)
            .margin_end(16)
            .margin_bottom(16)
            .selection_mode(gtk::SelectionMode::None)
            .build();
        *imp.list_box.borrow_mut() = Some(list_box.clone());

        let scrolled_window = gtk::ScrolledWindow::builder()
            .hscrollbar_policy(gtk::PolicyType::Never)
            .vscrollbar_policy(gtk::PolicyType::Automatic)
            .overlay_scrolling(false)
            .vexpand(true)
            .child(&list_box)
            .build();

        main_box.append(&scrolled_window);
        self.set_child(Some(&main_box));

        // Defer spawning ufwall-auditor until the user first visits Live Traffic.
        let (sender, receiver) = async_channel::unbounded();
        *imp.pending_sender.borrow_mut() = Some(sender);

        let list_box_clone = list_box.clone();
        let resolve_dns_switch_clone = resolve_dns_switch.clone();
        let btn_in_clone = btn_in.clone();
        let btn_out_clone = btn_out.clone();
        let proto_tcp_clone = proto_tcp.clone();
        let proto_udp_clone = proto_udp.clone();
        let drawing_area_clone = drawing_area.clone();
        let legend_up_clone = legend_up.clone();
        let legend_down_clone = legend_down.clone();
        let legend_max_clone = legend_max.clone();
        let search_entry_clone = search_entry.clone();
        let pause_btn_clone = pause_btn.clone();
        let ufw_active_state = imp.ufw_active.clone();
        let block_buttons_store = imp.block_buttons.clone();
        let on_toast = imp.on_toast.clone();
        let on_rules_changed = imp.on_rules_changed.clone();

        let mut last_filter_state: Option<(bool, bool, bool, bool, bool, bool, String)> = None;
        let mut last_stats = Vec::new();

        glib::spawn_future_local(async move {
            while let Ok(msg) = receiver.recv().await {
                let stats = match msg {
                    Ok(s) => s,
                    Err(e) => {
                        let win = drawing_area_clone
                            .root()
                            .and_then(|r| r.downcast::<gtk::Window>().ok());
                        if let Some(w) = win {
                            crate::ufw::show_error(&w, &i18n("Auditor Error"), &e);
                        }
                        break;
                    }
                };
                let mut total_up = 0;
                let mut total_down = 0;
                for stat in &stats {
                    total_up += stat.upload_speed;
                    total_down += stat.download_speed;
                }

                let max_speed = {
                    let mut h = history.borrow_mut();
                    h.push((total_up, total_down));
                    if h.len() > 60 {
                        h.remove(0);
                    }
                    let mut m: f64 = 1024.0 * 10.0;
                    for &(u, d) in h.iter() {
                        m = m.max(u as f64).max(d as f64);
                    }
                    m
                };
                let format_speed = |speed: f64| -> String {
                    if speed >= 1024.0 * 1024.0 {
                        format!("{:.1} MB/s", speed / (1024.0 * 1024.0))
                    } else if speed >= 1024.0 {
                        format!("{:.1} KB/s", speed / 1024.0)
                    } else {
                        format!("{} B/s", speed as u64)
                    }
                };
                legend_up_clone.set_label(&format!(
                    "▲ {}: {}",
                    i18n("Upload"),
                    format_speed(total_up as f64)
                ));
                legend_down_clone.set_label(&format!(
                    "▼ {}: {}",
                    i18n("Download"),
                    format_speed(total_down as f64)
                ));
                legend_max_clone.set_label(&format!(
                    "{}: {}",
                    i18n("Max"),
                    format_speed(max_speed)
                ));
                drawing_area_clone.queue_draw();

                let search_text = search_entry_clone.text().to_string().to_lowercase();
                let resolve_dns_active = resolve_dns_switch_clone.is_active();
                let ufw_is_active = ufw_active_state.get();
                let current_filter_state = (
                    btn_in_clone.is_active(),
                    btn_out_clone.is_active(),
                    proto_tcp_clone.is_active(),
                    proto_udp_clone.is_active(),
                    resolve_dns_active,
                    ufw_is_active,
                    search_text.clone(),
                );

                let is_paused = pause_btn_clone.is_active();
                let filter_changed = last_filter_state.as_ref() != Some(&current_filter_state);

                if is_paused && !filter_changed {
                    continue;
                }

                last_filter_state = Some(current_filter_state);

                let stats_to_use = if is_paused {
                    last_stats.clone()
                } else {
                    last_stats = stats.clone();
                    stats
                };

                // Clear current list
                block_buttons_store.borrow_mut().clear();
                while let Some(child) = list_box_clone.first_child() {
                    list_box_clone.remove(&child);
                }

                let filtered_stats: Vec<_> = stats_to_use
                    .into_iter()
                    .filter(|s| {
                        if btn_in_clone.is_active() && s.direction != "Inbound" {
                            return false;
                        }
                        if btn_out_clone.is_active() && s.direction != "Outbound" {
                            return false;
                        }
                        if proto_tcp_clone.is_active()
                            && !s.protocol.to_uppercase().starts_with("TCP")
                        {
                            return false;
                        }
                        if proto_udp_clone.is_active()
                            && !s.protocol.to_uppercase().starts_with("UDP")
                        {
                            return false;
                        }
                        if !search_text.is_empty() {
                            let proc_match = s.process_name.to_lowercase().contains(&search_text);
                            let ip_match = s.remote_ip.to_lowercase().contains(&search_text);
                            let domain_match = resolve_dns_active
                                && s.domain_name
                                    .as_ref()
                                    .map(|d| d.to_lowercase().contains(&search_text))
                                    .unwrap_or(false);
                            let port_match = s.local_port.to_string().contains(&search_text)
                                || s.remote_port.to_string().contains(&search_text);
                            if !proc_match && !ip_match && !domain_match && !port_match {
                                return false;
                            }
                        }
                        true
                    })
                    .collect();

                let mut sorted_stats = filtered_stats;
                sorted_stats.sort_by(|a, b| {
                    (b.upload_speed + b.download_speed).cmp(&(a.upload_speed + a.download_speed))
                });

                if sorted_stats.is_empty() {
                    let (title, subtitle) = if btn_in_clone.is_active() {
                        (
                            i18n("No Inbound Connections"),
                            i18n("No external devices are connecting to your open ports."),
                        )
                    } else if btn_out_clone.is_active() {
                        (
                            i18n("No Outbound Connections"),
                            i18n("No applications are sending data to the internet."),
                        )
                    } else {
                        (
                            i18n("No Active Connections"),
                            i18n("No network activity detected."),
                        )
                    };

                    let empty_row = adw::ActionRow::builder()
                        .title(&title)
                        .subtitle(&subtitle)
                        .activatable(false)
                        .build();
                    let speed_label = gtk::Label::builder()
                        .label("0 B/s")
                        .css_classes(["dim-label"])
                        .build();
                    empty_row.add_suffix(&speed_label);
                    list_box_clone.append(&empty_row);
                    continue;
                }

                for stat in sorted_stats.iter() {
                    let format_compact = |speed: u64| -> String {
                        let speed_kb = speed as f64 / 1024.0;
                        if speed_kb > 1024.0 {
                            format!("{:.1} MB/s", speed_kb / 1024.0)
                        } else {
                            format!("{:.1} KB/s", speed_kb)
                        }
                    };

                    let up_str = format_compact(stat.upload_speed);
                    let down_str = format_compact(stat.download_speed);

                    let display_host = if resolve_dns_switch_clone.is_active() {
                        if let Some(domain) = &stat.domain_name {
                            format!("{} ({})", domain, stat.remote_ip)
                        } else {
                            stat.remote_ip.clone()
                        }
                    } else {
                        stat.remote_ip.clone()
                    };

                    let subtitle_text = if stat.direction == "Inbound" {
                        format!("{} {} -> {}", stat.protocol, display_host, stat.local_port)
                    } else {
                        format!("{} {} -> {}", stat.protocol, stat.local_port, display_host)
                    };

                    let row = adw::ActionRow::builder()
                        .title(&stat.process_name)
                        .title_lines(1)
                        .subtitle(&subtitle_text)
                        .activatable(false)
                        .build();

                    let is_connected = (stat.direction == "Inbound" && stat.total_uploaded > 0)
                        || (stat.direction == "Outbound" && stat.total_downloaded > 0);

                    let tooltip = if is_connected {
                        if stat.direction == "Inbound" {
                            i18n("Reply Traffic Observed:\nInbound traffic and a reply were observed. This does not confirm a successful application connection.")
                        } else {
                            i18n("Reply Traffic Observed:\nOutbound traffic and a reply were observed. This does not confirm a successful application connection.")
                        }
                    } else if stat.direction == "Inbound" {
                        i18n("No Reply Observed:\nIncoming traffic was observed without a reply. This does not prove that a firewall blocked it.")
                    } else {
                        i18n("No Reply Observed:\nOutgoing traffic was observed without a reply. This does not prove that a firewall blocked it.")
                    };

                    // Keep the observation visible without requiring a hover;
                    // a red icon alone is easily mistaken for a firewall verdict.
                    row.set_subtitle(&format!(
                        "{}\n{}",
                        subtitle_text,
                        tooltip.lines().next().unwrap_or("").trim_end_matches([':', '：'])
                    ));
                    let status_icon = gtk::Image::builder()
                        .icon_name(if is_connected {
                            "network-transmit-receive-symbolic"
                        } else {
                            "network-error-symbolic"
                        })
                        .css_classes(if is_connected {
                            ["success"].to_vec()
                        } else {
                            ["error"].to_vec()
                        })
                        .valign(gtk::Align::Center)
                        .margin_end(10)
                        .tooltip_text(&tooltip)
                        .build();
                    row.add_prefix(&status_icon);

                    let speed_box = gtk::Box::builder()
                        .orientation(gtk::Orientation::Horizontal)
                        .spacing(16)
                        .valign(gtk::Align::Center)
                        .build();

                    let up_label = gtk::Label::builder()
                        .label(&format!("▲ {}", up_str))
                        .css_classes(if stat.upload_speed > 0 {
                            ["success", "monospace", "ufw-speed-up"].to_vec()
                        } else {
                            ["dim-label", "monospace"].to_vec()
                        })
                        .build();

                    let down_label = gtk::Label::builder()
                        .label(&format!("▼ {}", down_str))
                        .css_classes(if stat.download_speed > 0 {
                            ["accent", "monospace", "ufw-speed-down"].to_vec()
                        } else {
                            ["dim-label", "monospace"].to_vec()
                        })
                        .build();

                    speed_box.append(&up_label);
                    speed_box.append(&down_label);

                    row.add_suffix(&speed_box);

                    let block_btn = gtk::Button::builder()
                        .icon_name("action-unavailable-symbolic")
                        .tooltip_text(&block_button_tooltip(ufw_is_active))
                        .css_classes(["destructive-action"])
                        .valign(gtk::Align::Center)
                        .sensitive(ufw_is_active)
                        .build();
                    block_buttons_store.borrow_mut().push(block_btn.clone());

                    let remote_ip_clone = stat.remote_ip.clone();
                    let process_name_clone = stat.process_name.clone();
                    let direction_clone = stat.direction.clone();
                    let btn_clone = block_btn.clone();
                    let ufw_active_for_click = ufw_active_state.clone();
                    let on_toast_cb = on_toast.clone();
                    let on_rules_cb = on_rules_changed.clone();

                    block_btn.connect_clicked(move |_| {
                        if !ufw_active_for_click.get() {
                            return;
                        }
                        let ip = remote_ip_clone.clone();
                        let proc_name = process_name_clone.clone();
                        let dir = direction_clone.clone();
                        let btn = btn_clone.clone();
                        let toast_cb = on_toast_cb.clone();
                        let rules_cb = on_rules_cb.clone();

                        let is_inbound = dir == "Inbound";
                        let dialog_body = format_block_dialog_body(is_inbound, &proc_name, &ip);

                        let parent = btn.root().and_then(|r| r.downcast::<gtk::Window>().ok());
                        let dialog = adw::AlertDialog::builder()
                            .heading(i18n("Add IP Deny Rule?"))
                            .body(dialog_body)
                            .build();
                        dialog.add_response("cancel", &i18n("Cancel"));
                        dialog.add_response("block", &i18n("Add Rule"));
                        dialog.set_response_appearance("block", adw::ResponseAppearance::Destructive);
                        dialog.set_default_response(Some("cancel"));
                        dialog.set_close_response("cancel");

                        dialog.choose(
                            parent.as_ref(),
                            gtk::gio::Cancellable::NONE,
                            move |response| {
                                if response == "block" {
                                    let ip_for_add = ip.clone();
                                    let ip_for_undo = ip.clone();
                                    let proc_for_comment = proc_name.clone();
                                    let rule_dir = if dir == "Inbound" {
                                        crate::ufw::types::Direction::In
                                    } else {
                                        crate::ufw::types::Direction::Out
                                    };
                                    let btn2 = btn.clone();
                                    let toast_cb2 = toast_cb.clone();
                                    let rules_cb2 = rules_cb.clone();

                                    glib::spawn_future_local(async move {
                                        let result = tokio::task::spawn_blocking(move || {
                                            let (from, to) = match rule_dir {
                                                crate::ufw::types::Direction::In => {
                                                    (Some(ip_for_add), None)
                                                }
                                                crate::ufw::types::Direction::Out => {
                                                    (None, Some(ip_for_add))
                                                }
                                            };
                                            let params = crate::ufw::types::RuleParams {
                                                port: String::new(),
                                                action: crate::ufw::types::Action::Deny,
                                                direction: Some(rule_dir),
                                                protocol: None,
                                                from,
                                                to,
                                                interface: None,
                                                comment: Some(format!(
                                                    "{}: {}",
                                                    i18n("Audit Block"),
                                                    proc_for_comment
                                                )),
                                                // Never use insert_position here: on a fresh system
                                                // with zero existing rules, `ufw insert 1` fails with
                                                // "ERROR: Invalid position 1".
                                                insert_position: None,
                                            };
                                            crate::ufw::backend::add_rule(&params)
                                        })
                                        .await
                                        .unwrap();

                                        match result {
                                            Ok(_) => {
                                                if let Some(cb) = rules_cb2.borrow().as_ref() {
                                                    cb();
                                                }
                                                let toast_title = format_block_toast_title(&ip_for_undo);
                                                let toast = adw::Toast::builder()
                                                    .title(&toast_title)
                                                    .button_label(i18n("Undo"))
                                                    .timeout(8)
                                                    .build();

                                                let undo_ip = ip_for_undo.clone();
                                                let undo_rules_cb = rules_cb2.clone();
                                                let undo_toast_cb = toast_cb2.clone();
                                                let undo_btn = btn2.clone();
                                                toast.connect_button_clicked(move |_| {
                                                    let ip_del = undo_ip.clone();
                                                    let rcb = undo_rules_cb.clone();
                                                    let tcb = undo_toast_cb.clone();
                                                    let b = undo_btn.clone();
                                                    glib::spawn_future_local(async move {
                                                        let res = tokio::task::spawn_blocking(move || {
                                                            crate::ufw::backend::delete_block_rule(
                                                                rule_dir, &ip_del,
                                                            )
                                                        })
                                                        .await
                                                        .unwrap();
                                                        match res {
                                                            Ok(_) => {
                                                                if let Some(cb) = rcb.borrow().as_ref() {
                                                                    cb();
                                                                }
                                                                if let Some(cb) = tcb.borrow().as_ref() {
                                                                    cb(adw::Toast::new(&i18n(
                                                                        "Block rule removed",
                                                                    )));
                                                                }
                                                            }
                                                            Err(e) => {
                                                                crate::ufw::show_error(
                                                                    &b,
                                                                    &i18n("Error"),
                                                                    &e.message,
                                                                );
                                                            }
                                                        }
                                                    });
                                                });

                                                if let Some(cb) = toast_cb2.borrow().as_ref() {
                                                    cb(toast);
                                                } else {
                                                    crate::ufw::show_info(
                                                        &btn2,
                                                        &i18n("Deny Rule Added"),
                                                        &toast_title,
                                                    );
                                                }
                                            }
                                            Err(e) => {
                                                crate::ufw::show_error(
                                                    &btn2,
                                                    &i18n("Failed to Block"),
                                                    &e.message,
                                                );
                                            }
                                        }
                                    });
                                }
                            },
                        );
                    });

                    row.add_suffix(&block_btn);
                    list_box_clone.append(&row);
                }
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::{block_button_tooltip, format_block_dialog_body, format_block_toast_title};

    #[test]
    fn block_button_tooltip_reflects_ufw_active_state() {
        let inactive = block_button_tooltip(false);
        assert!(inactive.contains("Enable the firewall"));
        let active = block_button_tooltip(true);
        assert_eq!(active, "Block this IP");
    }

    #[test]
    fn block_dialog_copy_states_system_wide_new_connections_and_rule_order() {
        let outbound = format_block_dialog_body(false, "firefox", "93.184.216.34");
        assert!(outbound.contains("93.184.216.34"));
        assert!(outbound.contains("firefox"));
        assert!(outbound.contains("system-wide"));
        assert!(outbound.contains("new connections"));
        assert!(outbound.contains("Existing connections"));
        assert!(outbound.contains("earlier allow rules"));
        assert!(!outbound.contains("any packets"));

        let inbound = format_block_dialog_body(true, "sshd", "203.0.113.10");
        assert!(inbound.contains("inbound"));
        assert!(inbound.contains("203.0.113.10"));
    }

    #[test]
    fn block_toast_reports_deny_rule_added_for_ip_not_blocked_process() {
        let toast = format_block_toast_title("93.184.216.34");
        assert_eq!(toast, "Deny rule added: 93.184.216.34");
        assert!(!toast.starts_with("Blocked:"));
    }
}
