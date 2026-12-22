//! Overview View — Memory Health Spotlight + Live Hardware Memory Map + Top Consumers Preview.
//!
//! Zero Polkit / `pkexec` prompts on launch: hardware topology, storage dual bars,
//! battery/fan sensors, and top consumers are all read from world-readable `/proc`
//! and `/sys`. Physical DIMM speed/vendor via `dmidecode` is strictly opt-in via
//! the "Unlock DIMM details" button.

use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;
use std::cell::RefCell;

use crate::glass;
use crate::i18n::{i18n, i18n_fmt};
use crate::swap::consumers::read_top_consumers;
use crate::swap::hardware_topology::{probe_topology, ChassisKind};
use crate::swap::ram_info::{self, MemoryBreakdown, RamInfo};
use crate::swap::{hibernation, swapfile, sysctl, zram, zswap};
use crate::widgets::hardware_map::HardwareMap;

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct DashboardView {
        pub ram_pill_label: RefCell<Option<gtk::Label>>,
        pub unlock_dmi_btn: RefCell<Option<gtk::Button>>,
        pub dmi_info: RefCell<Option<RamInfo>>,
        pub dmidecode_pending: RefCell<bool>,
        pub recommendation_box: RefCell<Option<gtk::Box>>,
        pub hardware_map: RefCell<Option<HardwareMap>>,
        pub legend_app_val: RefCell<Option<gtk::Label>>,
        pub legend_zram_val: RefCell<Option<gtk::Label>>,
        pub legend_cache_val: RefCell<Option<gtk::Label>>,
        pub legend_swap_val: RefCell<Option<gtk::Label>>,
        pub top_apps_list: RefCell<Option<gtk::ListBox>>,
        pub status_strip_label: RefCell<Option<gtk::Label>>,
        pub last_consumers_at: RefCell<Option<std::time::Instant>>,
        pub refresh_timer: RefCell<Option<glib::SourceId>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for DashboardView {
        const NAME: &'static str = "DashboardView";
        type Type = super::DashboardView;
        type ParentType = gtk::Box;
    }

    impl ObjectImpl for DashboardView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
            self.obj().start_auto_refresh();
        }
        fn dispose(&self) {
            self.obj().stop_auto_refresh();
        }
    }
    impl WidgetImpl for DashboardView {}
    impl BoxImpl for DashboardView {}
}

glib::wrapper! {
    pub struct DashboardView(ObjectSubclass<imp::DashboardView>)
        @extends gtk::Widget, gtk::Box,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget, gtk::Orientable;
}

impl DashboardView {
    pub fn new() -> Self {
        glib::Object::builder().build()
    }

    fn start_auto_refresh(&self) {
        let weak = self.downgrade();
        let id = glib::timeout_add_local(std::time::Duration::from_millis(1000), move || {
            let Some(view) = weak.upgrade() else {
                return glib::ControlFlow::Break;
            };
            if view.is_mapped() && view.is_visible() {
                view.refresh_data();
            }
            glib::ControlFlow::Continue
        });
        *self.imp().refresh_timer.borrow_mut() = Some(id);
    }

    fn stop_auto_refresh(&self) {
        if let Some(id) = self.imp().refresh_timer.borrow_mut().take() {
            id.remove();
        }
    }

    fn navigate_to(&self, page: &str) {
        if let Some(root) = self.root() {
            if let Ok(win) = root.downcast::<crate::window::SwapcontrolWindow>() {
                win.select_page(page);
            }
        }
    }

    fn unlock_dimm_details(&self) {
        let imp = self.imp();
        if *imp.dmidecode_pending.borrow() {
            return;
        }
        *imp.dmidecode_pending.borrow_mut() = true;
        if let Some(btn) = imp.unlock_dmi_btn.borrow().as_ref() {
            btn.set_sensitive(false);
        }

        let (tx, rx) = async_channel::bounded(1);
        tokio::spawn(async move {
            let full = ram_info::read_ram_info_full();
            let _ = tx.send(full).await;
        });

        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let result = rx.recv().await;
            let Some(view) = weak.upgrade() else { return };
            let imp = view.imp();
            *imp.dmidecode_pending.borrow_mut() = false;
            if let Ok(full) = result {
                if full.dimms.iter().any(|d| d.size_gb > 0) || !full.ram_type.is_empty() {
                    *imp.dmi_info.borrow_mut() = Some(full);
                    if let Some(btn) = imp.unlock_dmi_btn.borrow().as_ref() {
                        btn.set_visible(false);
                    }
                    view.refresh_data();
                    return;
                }
            }
            if let Some(btn) = imp.unlock_dmi_btn.borrow().as_ref() {
                btn.set_sensitive(true);
            };
        });
    }

    fn setup_ui(&self) {
        let imp = self.imp();
        self.set_orientation(gtk::Orientation::Vertical);
        self.set_spacing(0);
        self.set_vexpand(true);

        let scroll = gtk::ScrolledWindow::builder()
            .hscrollbar_policy(gtk::PolicyType::Never)
            .vscrollbar_policy(gtk::PolicyType::Automatic)
            .overlay_scrolling(false)
            .vexpand(true)
            .build();

        let clamp = adw::Clamp::builder()
            .maximum_size(1180)
            .tightening_threshold(720)
            .build();

        let inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(14)
            .margin_start(24)
            .margin_end(24)
            .margin_top(8)
            .margin_bottom(24)
            .valign(gtk::Align::Start)
            .build();

        // ─── Header row: Title + exact RAM pill + optional Unlock DIMM button ─
        let header_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(12)
            .build();

        let title_col = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(3)
            .hexpand(true)
            .build();
        title_col.append(
            &gtk::Label::builder()
                .label(&i18n("Memory Overview"))
                .css_classes(["title-1"])
                .halign(gtk::Align::Start)
                .build(),
        );
        title_col.append(
            &gtk::Label::builder()
                .label(&i18n("Live hardware memory topology, swap health, and top consumers"))
                .css_classes(["caption", "dim-label"])
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .build(),
        );
        header_row.append(&title_col);

        let right_tools = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .valign(gtk::Align::Center)
            .build();

        let unlock_btn = gtk::Button::builder()
            .label(&i18n("Unlock DIMM details"))
            .tooltip_text(&i18n(
                "Authenticate once to read physical RAM speed, vendor, and part numbers via dmidecode",
            ))
            .css_classes(["flat"])
            .valign(gtk::Align::Center)
            .build();
        let weak_u = self.downgrade();
        unlock_btn.connect_clicked(move |_| {
            if let Some(v) = weak_u.upgrade() {
                v.unlock_dimm_details();
            }
        });
        right_tools.append(&unlock_btn);

        let ram_pill = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .css_classes(["swap-sidebar-pill"])
            .valign(gtk::Align::Center)
            .build();
        let pill_inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(7)
            .margin_start(12)
            .margin_end(12)
            .margin_top(6)
            .margin_bottom(6)
            .build();
        pill_inner.append(&glass::make_status_dot(9, glass::COLOR_APP_DARK));
        let ram_pill_label = gtk::Label::builder()
            .label("—")
            .css_classes(["caption", "monospace"])
            .build();
        pill_inner.append(&ram_pill_label);
        ram_pill.append(&pill_inner);
        right_tools.append(&ram_pill);

        header_row.append(&right_tools);
        inner.append(&header_row);

        *imp.ram_pill_label.borrow_mut() = Some(ram_pill_label);
        *imp.unlock_dmi_btn.borrow_mut() = Some(unlock_btn);

        // ─── Memory Health Spotlight (highest priority single banner) ────────
        let rec_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(6)
            .valign(gtk::Align::Start)
            .vexpand_set(true)
            .vexpand(false)
            .build();
        inner.append(&rec_box);
        *imp.recommendation_box.borrow_mut() = Some(rec_box);

        // ─── Hero Glass Card: Live Hardware Cutaway + 4-Color Legend Strip ───
        let map_card = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(12)
            .css_classes(["card"])
            .build();
        let map_inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(12)
            .margin_start(14)
            .margin_end(14)
            .margin_top(14)
            .margin_bottom(14)
            .build();

        let hw_map = HardwareMap::new();
        map_inner.append(&hw_map);
        *imp.hardware_map.borrow_mut() = Some(hw_map);

        // 4-column equal-luminance legend strip (Zero-CSS safe & 29-locale safe)
        let legend_grid = gtk::FlowBox::builder()
            .homogeneous(true)
            .selection_mode(gtk::SelectionMode::None)
            .min_children_per_line(2)
            .max_children_per_line(4)
            .column_spacing(10)
            .row_spacing(8)
            .build();

        let (l_app_box, l_app_val) = legend_item(glass::COLOR_APP_DARK, &i18n("Apps"));
        let (l_zram_box, l_zram_val) = legend_item(glass::COLOR_ZRAM_DARK, &i18n("ZRAM"));
        let (l_cache_box, l_cache_val) = legend_item(glass::COLOR_CACHE_DARK, &i18n("Cache"));
        let (l_swap_box, l_swap_val) = legend_item(glass::COLOR_SWAP_DARK, &i18n("Disk Swap"));
        legend_grid.insert(&l_app_box, -1);
        legend_grid.insert(&l_zram_box, -1);
        legend_grid.insert(&l_cache_box, -1);
        legend_grid.insert(&l_swap_box, -1);
        map_inner.append(&legend_grid);

        map_card.append(&map_inner);
        inner.append(&map_card);

        *imp.legend_app_val.borrow_mut() = Some(l_app_val);
        *imp.legend_zram_val.borrow_mut() = Some(l_zram_val);
        *imp.legend_cache_val.borrow_mut() = Some(l_cache_val);
        *imp.legend_swap_val.borrow_mut() = Some(l_swap_val);

        // ─── Bottom Section: Top 3 Memory Consumers Preview ──────────────────
        let top_header = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .build();
        top_header.append(
            &gtk::Label::builder()
                .label(&i18n("Top Memory Consumers"))
                .css_classes(["heading"])
                .halign(gtk::Align::Start)
                .hexpand(true)
                .build(),
        );
        let view_all_btn = gtk::Button::builder()
            .label(&i18n("View all"))
            .css_classes(["flat"])
            .valign(gtk::Align::Center)
            .build();
        let weak_nav = self.downgrade();
        view_all_btn.connect_clicked(move |_| {
            if let Some(v) = weak_nav.upgrade() {
                v.navigate_to("processes");
            }
        });
        top_header.append(&view_all_btn);
        inner.append(&top_header);

        let top_apps_list = gtk::ListBox::builder()
            .css_classes(["boxed-list"])
            .selection_mode(gtk::SelectionMode::None)
            .build();
        inner.append(&top_apps_list);
        *imp.top_apps_list.borrow_mut() = Some(top_apps_list);

        // Compact single-line subsystem summary footer (Swappiness · Hibernation · Zswap)
        let status_strip = gtk::Label::builder()
            .label("")
            .css_classes(["caption", "dim-label"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .xalign(0.0)
            .build();
        inner.append(&status_strip);
        *imp.status_strip_label.borrow_mut() = Some(status_strip);

        clamp.set_child(Some(&inner));
        scroll.set_child(Some(&clamp));
        self.append(&scroll);
    }

    pub fn refresh_data(&self) {
        let imp = self.imp();

        let mem = ram_info::read_meminfo();
        let zdevs = zram::read_zram_devices();
        let bd = MemoryBreakdown::compute(mem, &zdevs);
        let swap_inv = swapfile::read_swap_inventory().unwrap_or_default();
        let disk_swap = swapfile::read_swap_status().unwrap_or_default();
        let zswap_cfg = zswap::read_zswap_config().unwrap_or_default();
        let swappiness = sysctl::read_swappiness().unwrap_or(60);
        let hiber = hibernation::check_hibernation();

        let dmi_guard = imp.dmi_info.borrow();
        let topo = probe_topology(bd.total, &swap_inv, dmi_guard.as_ref());

        // Hide "Unlock DIMM details" on VMs or after already unlocked
        if let Some(btn) = imp.unlock_dmi_btn.borrow().as_ref() {
            let show = topo.chassis != ChassisKind::VirtualMachine && !topo.dmidecode_unlocked;
            btn.set_visible(show);
        }

        // Exact top RAM pill (preserving #49 MemTotal - MemAvailable accounting!)
        let pct = if bd.total > 0 {
            (bd.used as f64 / bd.total as f64 * 100.0).round()
        } else {
            0.0
        };
        let installed = dmi_guard
            .as_ref()
            .and_then(|r| ram_info::installed_ram_gb(&r.dimms));
        let total_str = ram_info::format_ram_total(
            bd.total as f64 / (1024.0 * 1024.0 * 1024.0),
            installed,
        );
        let used_gib = bd.used as f64 / (1024.0 * 1024.0 * 1024.0);
        if let Some(lbl) = imp.ram_pill_label.borrow().as_ref() {
            lbl.set_text(&format!("{:.1} / {} · {:.0}%", used_gib, total_str, pct));
        }

        // Update animated hardware cutaway
        if let Some(map) = imp.hardware_map.borrow().as_ref() {
            map.update(bd, topo);
        }

        // Update 4-column legend strip (exact non-double-counted numbers!)
        let tot = bd.total.max(1) as f64;
        if let Some(l) = imp.legend_app_val.borrow().as_ref() {
            let p_app = (bd.apps_active as f64 / tot * 100.0).round();
            l.set_text(&format!(
                "{} · {:.0}%",
                ram_info::format_compact_bytes(bd.apps_active),
                p_app
            ));
        }
        if let Some(l) = imp.legend_zram_val.borrow().as_ref() {
            if bd.zram_disk_size == 0 {
                l.set_text(&i18n("Off"));
            } else if bd.zram_in_ram > 0 && bd.zram_orig_data >= 1024 * 1024 {
                let ratio_str = bd
                    .compression_ratio
                    .map(|r| format!(" ({:.1}×)", r))
                    .unwrap_or_default();
                l.set_text(&format!(
                    "{} → {}{}",
                    ram_info::format_compact_bytes(bd.zram_in_ram),
                    ram_info::format_compact_bytes(bd.zram_orig_data),
                    ratio_str
                ));
            } else {
                l.set_text(&i18n_fmt(
                    &i18n("Idle · {0}"),
                    &[&ram_info::format_compact_bytes(bd.zram_disk_size)],
                ));
            }
        }
        if let Some(l) = imp.legend_cache_val.borrow().as_ref() {
            let cache_total = bd.buffers.saturating_add(bd.cached);
            let p_cache = (cache_total as f64 / tot * 100.0).round();
            l.set_text(&format!(
                "{} · {:.0}%",
                ram_info::format_compact_bytes(cache_total),
                p_cache
            ));
        }
        if let Some(l) = imp.legend_swap_val.borrow().as_ref() {
            if disk_swap.active && disk_swap.size_bytes > 0 {
                l.set_text(&ram_info::format_usage_pair(
                    disk_swap.used_bytes,
                    disk_swap.size_bytes,
                ));
            } else {
                l.set_text(&i18n("Inactive"));
            }
        }

        // Compact subsystem summary footer
        let hiber_str = if hiber.ready {
            i18n("Ready")
        } else if !hiber.system_supports || hiber.disk_modes.is_empty() {
            i18n("Unsupported")
        } else {
            i18n("Not configured")
        };
        let zswap_str = if zswap_cfg.enabled {
            i18n("On")
        } else {
            i18n("Off")
        };
        if let Some(strip) = imp.status_strip_label.borrow().as_ref() {
            strip.set_text(&i18n_fmt(
                &i18n("Swappiness: {0}  ·  Zswap: {1}  ·  Hibernation: {2}"),
                &[&swappiness.to_string(), &zswap_str, &hiber_str],
            ));
        }

        // Update Memory Health Spotlight (at most one highest-priority banner)
        self.update_health_spotlight(
            disk_swap.active,
            !zdevs.is_empty(),
            zswap_cfg.enabled,
            swappiness,
        );

        // Refresh Top 3 Memory Consumers every 2 seconds to keep CPU minimal
        let now = std::time::Instant::now();
        let should_scan = imp
            .last_consumers_at
            .borrow()
            .is_none_or(|t| now.duration_since(t) >= std::time::Duration::from_secs(2));
        if should_scan {
            *imp.last_consumers_at.borrow_mut() = Some(now);
            let consumers = read_top_consumers(
                bd.zram_used_bytes,
                bd.zram_in_ram,
                bd.zram_orig_data,
                disk_swap.used_bytes,
            );
            self.render_top_consumers(&consumers);
        }
    }

    fn update_health_spotlight(
        &self,
        swap_active: bool,
        has_zram: bool,
        zswap_on: bool,
        swappiness: u8,
    ) {
        let Some(rec_box) = self.imp().recommendation_box.borrow().clone() else {
            return;
        };
        while let Some(c) = rec_box.first_child() {
            rec_box.remove(&c);
        }

        let (accent, css_mod, title, subtitle, action_btn): (
            (f64, f64, f64),
            &str,
            String,
            String,
            Option<(String, &'static str)>,
        ) = if has_zram && zswap_on {
            (
                (0.878, 0.106, 0.141),
                "swap-spotlight-error",
                i18n("Zram and Zswap are both active"),
                i18n("Zram and Zswap are mutually exclusive — running both creates competing compressed pools and wastes CPU. Disable one of them."),
                Some((i18n("Open ZRAM"), "zram")),
            )
        } else if !swap_active {
            (
                glass::COLOR_SWAP_DARK,
                "swap-spotlight-warning",
                i18n("No disk swap detected"),
                i18n("When RAM is full the kernel may terminate applications. Enable disk swap for a reliable safety net."),
                Some((i18n("Configure Disk Swap"), "swap")),
            )
        } else if has_zram && swappiness < 100 {
            let rec = sysctl::recommended_swappiness();
            (
                glass::COLOR_SWAP_DARK,
                "swap-spotlight-warning",
                i18n("Swappiness not optimized for Zram"),
                i18n_fmt(
                    &i18n("Zram is active but swappiness is {0} instead of {1}. Raise it to {1} to prefer fast compressed RAM over dropping file cache."),
                    &[&swappiness.to_string(), &rec.to_string()],
                ),
                Some((i18n("Adjust in Disk Swap"), "swap")),
            )
        } else if !has_zram && !zswap_on {
            (
                glass::COLOR_SWAP_DARK,
                "swap-spotlight-warning",
                i18n("No memory compression enabled"),
                i18n("Enable Zram for fast compressed in-memory swap — dramatically reducing disk I/O under pressure."),
                Some((i18n("Configure ZRAM"), "zram")),
            )
        } else {
            (
                glass::COLOR_CACHE_DARK,
                "swap-spotlight-ok",
                i18n("Optimal memory configuration"),
                i18n("Disk swap and memory compression are active and tuned for smooth desktop responsiveness."),
                None,
            )
        };

        let card = build_rec_card(accent, &title, &subtitle);
        card.add_css_class(css_mod);
        if let Some((btn_label, target_page)) = action_btn {
            let btn = gtk::Button::builder()
                .label(&btn_label)
                .valign(gtk::Align::Center)
                .margin_end(12)
                .css_classes(["pill"])
                .build();
            let weak = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(v) = weak.upgrade() {
                    v.navigate_to(target_page);
                }
            });
            card.append(&btn);
        }
        rec_box.append(&card);
    }

    fn render_top_consumers(&self, consumers: &[crate::swap::consumers::AppMemoryConsumer]) {
        let Some(list) = self.imp().top_apps_list.borrow().clone() else {
            return;
        };
        while let Some(c) = list.first_child() {
            list.remove(&c);
        }

        for item in consumers.iter().take(3) {
            let subtitle = if item.swap_bytes > 0 {
                if item.zram_in_ram_est_bytes > 0 && item.disk_swap_est_bytes == 0 {
                    i18n_fmt(
                        &i18n("Swapped {0} (~{1} in ZRAM)"),
                        &[
                            &ram_info::format_compact_bytes(item.swap_bytes),
                            &ram_info::format_compact_bytes(item.zram_in_ram_est_bytes),
                        ],
                    )
                } else {
                    i18n_fmt(
                        &i18n("Swapped {0}"),
                        &[&ram_info::format_compact_bytes(item.swap_bytes)],
                    )
                }
            } else if item.process_count > 1 {
                i18n_fmt(&i18n("{0} processes"), &[&item.process_count.to_string()])
            } else {
                i18n("Active in physical RAM")
            };

            let row = adw::ActionRow::builder()
                .title(&item.app_name)
                .subtitle(&subtitle)
                .build();
            row.add_suffix(
                &gtk::Label::builder()
                    .label(&ram_info::format_compact_bytes(item.rss_bytes))
                    .css_classes(["heading", "monospace"])
                    .valign(gtk::Align::Center)
                    .build(),
            );
            list.append(&row);
        }
    }
}

impl Default for DashboardView {
    fn default() -> Self {
        Self::new()
    }
}

fn legend_item(color: (f64, f64, f64), title: &str) -> (gtk::Box, gtk::Label) {
    let row = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(8)
        .margin_start(6)
        .margin_end(6)
        .margin_top(4)
        .margin_bottom(4)
        .build();
    row.append(&glass::make_status_dot(10, color));
    let col = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(1)
        .build();
    col.append(
        &gtk::Label::builder()
            .label(title)
            .css_classes(["caption"])
            .halign(gtk::Align::Start)
            .build(),
    );
    let val = gtk::Label::builder()
        .label("—")
        .css_classes(["caption", "monospace"])
        .halign(gtk::Align::Start)
        .build();
    col.append(&val);
    row.append(&col);
    (row, val)
}

fn build_rec_card(accent: (f64, f64, f64), title: &str, subtitle: &str) -> gtk::Box {
    let card = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .css_classes(["card"])
        // Keep the full-height accent inside the theme's rounded card edges,
        // and block upward vexpand propagation from the accent bar on tall screens.
        .overflow(gtk::Overflow::Hidden)
        .spacing(12)
        .valign(gtk::Align::Start)
        .vexpand_set(true)
        .vexpand(false)
        .build();
    let bar = gtk::DrawingArea::builder()
        .content_width(4)
        .vexpand(true)
        .halign(gtk::Align::Fill)
        .valign(gtk::Align::Fill)
        .build();
    let (r, g, b) = accent;
    bar.set_draw_func(move |_, ctx, w, h| {
        ctx.set_source_rgb(r, g, b);
        ctx.rectangle(0.0, 0.0, w as f64, h as f64);
        ctx.fill().ok();
    });
    card.append(&bar);
    let inner = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(2)
        .hexpand(true)
        .margin_start(10)
        .margin_end(14)
        .margin_top(10)
        .margin_bottom(10)
        .build();
    inner.append(
        &gtk::Label::builder()
            .label(title)
            .css_classes(["heading"])
            .halign(gtk::Align::Start)
            .build(),
    );
    inner.append(
        &gtk::Label::builder()
            .label(subtitle)
            .css_classes(["caption", "dim-label"])
            .wrap(true)
            .xalign(0.0)
            .halign(gtk::Align::Start)
            .build(),
    );
    card.append(&inner);
    card
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::views::stress_test_view::StressTestView;
    use crate::widgets::usage_bar::UsageBar;
    use std::time::{Duration, Instant};

    fn settle() {
        let end = Instant::now() + Duration::from_millis(200);
        while Instant::now() < end {
            glib::MainContext::default().iteration(false);
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    fn accent_cards(widget: &gtk::Widget, result: &mut Vec<gtk::Widget>) {
        if widget.has_css_class("card")
            && widget
                .first_child()
                .is_some_and(|child| child.is::<gtk::DrawingArea>())
        {
            result.push(widget.clone());
        }
        let mut child = widget.first_child();
        while let Some(current) = child {
            accent_cards(&current, result);
            child = current.next_sibling();
        }
    }

    fn assert_rounded_clip(card: &gtk::Widget) {
        assert_eq!(card.overflow(), gtk::Overflow::Hidden);
        let width = card.width() as f64;
        let height = card.height() as f64;
        assert!(width > 24.0 && height > 24.0);
        for (x, y) in [
            (1.0, 1.0),
            (width - 2.0, 1.0),
            (1.0, height - 2.0),
            (width - 2.0, height - 2.0),
        ] {
            assert!(card.pick(x, y, gtk::PickFlags::DEFAULT).is_none());
        }
        assert!(card
            .pick(width / 2.0, height / 2.0, gtk::PickFlags::DEFAULT)
            .is_some());
    }

    #[test]
    #[ignore = "requires a graphical display; run with apkg test --profile gui"]
    fn accent_cards_clip_rounded_corners_in_both_themes() {
        adw::init().expect("GTK must initialize for the widget test");
        let manager = adw::StyleManager::default();
        for scheme in [adw::ColorScheme::ForceLight, adw::ColorScheme::ForceDark] {
            manager.set_color_scheme(scheme);
            let recommendation = build_rec_card(
                (0.15, 0.72, 0.25),
                "Recommendation",
                "Rounded card test",
            );
            let usage_bar = UsageBar::new("Zram", (1.0, 0.47, 0.0));
            usage_bar.set_fraction(0.072, "573.4 MiB / 7.7 GiB · économisé 66%");
            let narrow_bars = gtk::Box::builder()
                .orientation(gtk::Orientation::Vertical)
                .width_request(280)
                .halign(gtk::Align::Start)
                .build();
            narrow_bars.append(&usage_bar);
            let stress = StressTestView::new();
            let content = gtk::Box::builder()
                .orientation(gtk::Orientation::Vertical)
                .spacing(16)
                .margin_start(24)
                .margin_end(24)
                .margin_top(24)
                .margin_bottom(24)
                .build();
            content.append(&recommendation);
            content.append(&narrow_bars);
            content.append(&stress);
            let window = gtk::Window::builder()
                .default_width(800)
                .default_height(700)
                .child(&content)
                .build();
            window.present();
            settle();
            assert_rounded_clip(recommendation.upcast_ref());
            assert!(
                recommendation.height() < 140,
                "recommendation card must not expand vertically on tall displays (got {}px)",
                recommendation.height()
            );
            usage_bar.assert_two_row_non_overlapping();
            let mut warnings = Vec::new();
            accent_cards(stress.upcast_ref(), &mut warnings);
            assert_eq!(warnings.len(), 1, "find the actual stress warning card");
            assert_rounded_clip(&warnings[0]);
            assert!(!*stress.imp().test_running.borrow());
            // Verify DashboardView never opens a vertical chasm when maximized on tall displays (e.g. 2560x1440).
            let tall_view = DashboardView::new();
            tall_view.refresh_data();
            let tall_win = gtk::Window::builder()
                .default_width(1920)
                .default_height(1440)
                .child(&tall_view)
                .build();
            tall_win.present();
            settle();
            let rec_box = tall_view.imp().recommendation_box.borrow().clone().unwrap();
            let hw_map = tall_view.imp().hardware_map.borrow().clone().unwrap();
            assert!(
                rec_box.height() < 150,
                "recommendation_box must stay compact on tall displays (got {}px)",
                rec_box.height()
            );
            if let (Some(rec_bounds), Some(map_bounds)) = (
                rec_box.compute_bounds(&tall_view),
                hw_map.compute_bounds(&tall_view),
            ) {
                let gap = map_bounds.y() - (rec_bounds.y() + rec_bounds.height());
                assert!(
                    gap < 80.0,
                    "unexpected vertical chasm ({gap:.1}px) between spotlight and hardware map on tall display"
                );
            }
            tall_win.destroy();
            settle();
            window.destroy();
            settle();
        }
    }
}
