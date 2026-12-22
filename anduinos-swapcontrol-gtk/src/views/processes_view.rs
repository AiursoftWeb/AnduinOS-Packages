//! Processes / Memory Usage View — Zero-root live memory & ZRAM/Swap consumers.
//!
//! Directly answers "what is consuming my RAM and compressed swap right now?"
//! by aggregating `/proc/<pid>/status` (`VmRSS` + `VmSwap`) per application.

use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;
use std::cell::RefCell;

use crate::glass;
use crate::i18n::{i18n, i18n_fmt};
use crate::swap::consumers::{
    read_top_consumers, sort_consumers, AppMemoryConsumer, ConsumerSort,
};
use crate::swap::{ram_info, swapfile, zram};

const MAX_DISPLAY_ROWS: usize = 30;

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct ProcessesView {
        pub search_entry: RefCell<Option<gtk::SearchEntry>>,
        pub sort_dropdown: RefCell<Option<gtk::DropDown>>,
        pub summary_label: RefCell<Option<gtk::Label>>,
        pub list_box: RefCell<Option<gtk::ListBox>>,
        pub empty_label: RefCell<Option<gtk::Label>>,
        pub cached: RefCell<Vec<AppMemoryConsumer>>,
        pub sort_mode: RefCell<Option<ConsumerSort>>,
        pub refresh_timer: RefCell<Option<glib::SourceId>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for ProcessesView {
        const NAME: &'static str = "SwapProcessesView";
        type Type = super::ProcessesView;
        type ParentType = gtk::Box;
    }

    impl ObjectImpl for ProcessesView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
            self.obj().start_auto_refresh();
        }
        fn dispose(&self) {
            self.obj().stop_auto_refresh();
        }
    }

    impl WidgetImpl for ProcessesView {}
    impl BoxImpl for ProcessesView {}
}

glib::wrapper! {
    pub struct ProcessesView(ObjectSubclass<imp::ProcessesView>)
        @extends gtk::Widget, gtk::Box,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget, gtk::Orientable;
}

impl ProcessesView {
    pub fn new() -> Self {
        glib::Object::builder().build()
    }

    fn start_auto_refresh(&self) {
        let weak = self.downgrade();
        let id = glib::timeout_add_local(std::time::Duration::from_millis(1800), move || {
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

    fn setup_ui(&self) {
        let imp = self.imp();
        self.set_orientation(gtk::Orientation::Vertical);
        self.set_spacing(0);
        self.set_vexpand(true);
        *imp.sort_mode.borrow_mut() = Some(ConsumerSort::PhysicalRam);

        let scroll = gtk::ScrolledWindow::builder()
            .hscrollbar_policy(gtk::PolicyType::Never)
            .vscrollbar_policy(gtk::PolicyType::Automatic)
            .overlay_scrolling(false)
            .vexpand(true)
            .build();

        let clamp = adw::Clamp::builder()
            .maximum_size(940)
            .tightening_threshold(640)
            .build();

        let inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(16)
            .margin_start(24)
            .margin_end(24)
            .margin_top(20)
            .margin_bottom(24)
            .valign(gtk::Align::Start)
            .build();

        // Title + subtitle
        let header = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(4)
            .build();
        header.append(
            &gtk::Label::builder()
                .label(&i18n("Memory Usage"))
                .css_classes(["title-1"])
                .halign(gtk::Align::Start)
                .build(),
        );
        header.append(
            &gtk::Label::builder()
                .label(&i18n(
                    "Live per-application physical RAM, ZRAM compressed footprint, and disk swap usage",
                ))
                .css_classes(["caption", "dim-label"])
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .build(),
        );
        inner.append(&header);

        // Search + Sort toolbar
        let controls = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(10)
            .build();

        let search = gtk::SearchEntry::builder()
            .placeholder_text(&i18n("Filter applications…"))
            .hexpand(true)
            .css_classes(["swap-search"])
            .build();
        controls.append(&search);

        let sort_labels = [
            i18n("Sort: Physical RAM"),
            i18n("Sort: Swapped"),
            i18n("Sort: Total Footprint"),
        ];
        let sort_refs: Vec<&str> = sort_labels.iter().map(|s| s.as_str()).collect();
        let sort_dropdown = gtk::DropDown::builder()
            .model(&gtk::StringList::new(&sort_refs))
            .valign(gtk::Align::Center)
            .build();
        controls.append(&sort_dropdown);
        inner.append(&controls);

        // Summary caption
        let summary_label = gtk::Label::builder()
            .label("")
            .css_classes(["caption", "dim-label"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .xalign(0.0)
            .build();
        inner.append(&summary_label);

        // Glass boxed-list of top consumers
        let list_box = gtk::ListBox::builder()
            .css_classes(["boxed-list"])
            .selection_mode(gtk::SelectionMode::None)
            .build();
        inner.append(&list_box);

        let empty_label = gtk::Label::builder()
            .label(&i18n("No matching applications found"))
            .css_classes(["dim-label"])
            .margin_top(24)
            .margin_bottom(24)
            .visible(false)
            .build();
        inner.append(&empty_label);

        clamp.set_child(Some(&inner));
        scroll.set_child(Some(&clamp));
        self.append(&scroll);

        // Wire search & sort signals
        let weak_s = self.downgrade();
        search.connect_search_changed(move |_| {
            if let Some(v) = weak_s.upgrade() {
                v.render_list();
            }
        });

        let weak_d = self.downgrade();
        sort_dropdown.connect_selected_notify(move |dd| {
            if let Some(v) = weak_d.upgrade() {
                let mode = match dd.selected() {
                    1 => ConsumerSort::Swapped,
                    2 => ConsumerSort::Combined,
                    _ => ConsumerSort::PhysicalRam,
                };
                *v.imp().sort_mode.borrow_mut() = Some(mode);
                v.render_list();
            }
        });

        *imp.search_entry.borrow_mut() = Some(search);
        *imp.sort_dropdown.borrow_mut() = Some(sort_dropdown);
        *imp.summary_label.borrow_mut() = Some(summary_label);
        *imp.list_box.borrow_mut() = Some(list_box);
        *imp.empty_label.borrow_mut() = Some(empty_label);
    }

    pub fn refresh_data(&self) {
        let zdevs = zram::read_zram_devices();
        let zram_used: u64 = zdevs.iter().map(|d| d.used_bytes).sum();
        let zram_mem: u64 = zdevs.iter().map(|d| d.mem_used_total).sum();
        let zram_orig: u64 = zdevs.iter().map(|d| d.orig_data_size).sum();
        let disk_swap_used = swapfile::read_swap_status()
            .map(|s| s.used_bytes)
            .unwrap_or(0);

        let consumers = read_top_consumers(zram_used, zram_mem, zram_orig, disk_swap_used);
        *self.imp().cached.borrow_mut() = consumers;
        self.render_list();
    }

    fn render_list(&self) {
        let imp = self.imp();
        let query = imp
            .search_entry
            .borrow()
            .as_ref()
            .map(|e| e.text().to_string().to_ascii_lowercase())
            .unwrap_or_default();
        let sort_mode = imp
            .sort_mode
            .borrow()
            .unwrap_or(ConsumerSort::PhysicalRam);

        let mut items: Vec<AppMemoryConsumer> = imp
            .cached
            .borrow()
            .iter()
            .filter(|c| query.is_empty() || c.app_name.to_ascii_lowercase().contains(&query))
            .cloned()
            .collect();
        sort_consumers(&mut items, sort_mode);

        let total_rss: u64 = items.iter().map(|c| c.rss_bytes).sum();
        let total_swap: u64 = items.iter().map(|c| c.swap_bytes).sum();
        let max_footprint = items
            .first()
            .map(|c| c.total_footprint_bytes().max(1))
            .unwrap_or(1);

        if let Some(lbl) = imp.summary_label.borrow().as_ref() {
            lbl.set_text(&i18n_fmt(
                &i18n("Showing top {0} of {1} applications · RSS {2} · Swapped {3}"),
                &[
                    &items.len().min(MAX_DISPLAY_ROWS).to_string(),
                    &items.len().to_string(),
                    &ram_info::format_compact_bytes(total_rss),
                    &ram_info::format_compact_bytes(total_swap),
                ],
            ));
        }

        let Some(list) = imp.list_box.borrow().clone() else {
            return;
        };
        while let Some(child) = list.first_child() {
            list.remove(&child);
        }

        let is_empty = items.is_empty();
        list.set_visible(!is_empty);
        if let Some(empty) = imp.empty_label.borrow().as_ref() {
            empty.set_visible(is_empty);
        }

        let dark = adw::StyleManager::default().is_dark();
        let app_col = if dark {
            glass::COLOR_APP_DARK
        } else {
            glass::COLOR_APP_LIGHT
        };
        let zram_col = if dark {
            glass::COLOR_ZRAM_DARK
        } else {
            glass::COLOR_ZRAM_LIGHT
        };
        let swap_col = if dark {
            glass::COLOR_SWAP_DARK
        } else {
            glass::COLOR_SWAP_LIGHT
        };

        for item in items.iter().take(MAX_DISPLAY_ROWS) {
            let row_box = gtk::Box::builder()
                .orientation(gtk::Orientation::Horizontal)
                .spacing(12)
                .margin_start(14)
                .margin_end(14)
                .margin_top(10)
                .margin_bottom(10)
                .build();

            // Left: App name + process count + proportional dual bar
            let left = gtk::Box::builder()
                .orientation(gtk::Orientation::Vertical)
                .spacing(5)
                .hexpand(true)
                .build();

            let title_row = gtk::Box::builder()
                .orientation(gtk::Orientation::Horizontal)
                .spacing(8)
                .build();
            title_row.append(
                &gtk::Label::builder()
                    .label(&item.app_name)
                    .css_classes(["heading"])
                    .halign(gtk::Align::Start)
                    .ellipsize(pango::EllipsizeMode::End)
                    .build(),
            );
            if item.process_count > 1 {
                title_row.append(
                    &gtk::Label::builder()
                        .label(&i18n_fmt(
                            &i18n("{0} procs"),
                            &[&item.process_count.to_string()],
                        ))
                        .css_classes(["swap-chip", "dim-label"])
                        .valign(gtk::Align::Center)
                        .build(),
                );
            }
            left.append(&title_row);

            // Mini Cairo proportional bar (Blue = RSS, Purple = ZRAM, Amber = Disk Swap)
            let rss_frac = item.rss_bytes as f64 / max_footprint as f64;
            let zram_frac = (item.swap_bytes.saturating_sub(item.disk_swap_est_bytes)) as f64
                / max_footprint as f64;
            let disk_frac = item.disk_swap_est_bytes as f64 / max_footprint as f64;

            let bar = gtk::DrawingArea::builder()
                .content_height(6)
                .hexpand(true)
                .build();
            bar.set_draw_func(move |_, cr, w, h| {
                let fw = w as f64;
                let fh = h as f64;
                cr.set_source_rgba(0.5, 0.55, 0.65, 0.16);
                cr.rectangle(0.0, 0.0, fw, fh);
                let _ = cr.fill();

                let mut x = 0.0;
                for (frac, (r, g, b)) in [
                    (rss_frac, app_col),
                    (zram_frac, zram_col),
                    (disk_frac, swap_col),
                ] {
                    let sw = (fw * frac.clamp(0.0, 1.0)).max(0.0);
                    if sw > 0.5 {
                        cr.set_source_rgb(r, g, b);
                        cr.rectangle(x, 0.0, sw, fh);
                        let _ = cr.fill();
                        x += sw;
                    }
                }
            });
            left.append(&bar);
            row_box.append(&left);

            // Right: Exact RAM + compressed swap readout
            let right = gtk::Box::builder()
                .orientation(gtk::Orientation::Vertical)
                .spacing(2)
                .halign(gtk::Align::End)
                .valign(gtk::Align::Center)
                .build();

            let rss_label = gtk::Label::builder()
                .label(&ram_info::format_compact_bytes(item.rss_bytes))
                .css_classes(["heading", "monospace"])
                .halign(gtk::Align::End)
                .build();
            right.append(&rss_label);

            if item.swap_bytes > 0 {
                let swap_text = if item.zram_in_ram_est_bytes > 0 && item.disk_swap_est_bytes == 0 {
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
                };
                right.append(
                    &gtk::Label::builder()
                        .label(&swap_text)
                        .css_classes(["caption", "dim-label", "monospace"])
                        .halign(gtk::Align::End)
                        .build(),
                );
            }

            row_box.append(&right);

            let row = gtk::ListBoxRow::builder()
                .activatable(false)
                .selectable(false)
                .child(&row_box)
                .build();
            list.append(&row);
        }
    }
}

impl Default for ProcessesView {
    fn default() -> Self {
        Self::new()
    }
}
