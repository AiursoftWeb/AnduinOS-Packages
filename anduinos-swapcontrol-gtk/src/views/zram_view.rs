//! Memory Compression View — ZRAM Devices (primary) + Zswap (mutually exclusive alternative).
//!
//! Preserves 100% compatibility with `/etc/default/anduinos-zram`,
//! `/etc/default/anduinos-zswap`, and `/usr/lib/anduinos-swapcontrol/helper`.

use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;

use crate::glass;
use crate::i18n::{i18n, i18n_fmt};
use crate::swap::{persist, ram_info, swapfile, zram, zswap};
use crate::utils;
use crate::widgets::usage_bar::UsageBar;

// Canonical list — keep in sync with zswap::get_available_compressors()
const COMPRESSORS: &[&str] = &["lz4", "lz4hc", "zstd", "lzo-rle", "lzo", "deflate", "842"];

mod imp {
    use super::*;
    use std::cell::RefCell;

    #[derive(Default)]
    pub struct ZramView {
        pub device_list: RefCell<Option<gtk::ListBox>>,
        pub empty_box: RefCell<Option<gtk::Box>>,
        pub create_btn: RefCell<Option<gtk::Button>>,
        pub spinner: RefCell<Option<gtk::Spinner>>,
        // Zswap alternative controls
        pub zswap_expander: RefCell<Option<adw::ExpanderRow>>,
        pub zswap_switch: RefCell<Option<adw::SwitchRow>>,
        pub compressor_dropdown: RefCell<Option<adw::ComboRow>>,
        pub pool_scale: RefCell<Option<gtk::Scale>>,
        pub threshold_scale: RefCell<Option<gtk::Scale>>,
        pub shrinker_switch: RefCell<Option<adw::SwitchRow>>,
        pub zswap_rows: RefCell<Vec<gtk::Widget>>,
        pub zswap_apply_revealer: RefCell<Option<gtk::Revealer>>,
        pub zswap_apply_btn: RefCell<Option<gtk::Button>>,
        pub refreshing: RefCell<bool>,
        pub operation_running: RefCell<bool>,
        pub orig_compressor: RefCell<String>,
        pub orig_pool: RefCell<u8>,
        pub orig_threshold: RefCell<u8>,
        pub orig_shrinker: RefCell<bool>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for ZramView {
        const NAME: &'static str = "ZramView";
        type Type = super::ZramView;
        type ParentType = gtk::Box;
    }

    impl ObjectImpl for ZramView {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.setup_ui();
        }
    }

    impl WidgetImpl for ZramView {}
    impl BoxImpl for ZramView {}
}

glib::wrapper! {
    pub struct ZramView(ObjectSubclass<imp::ZramView>)
        @extends gtk::Widget, gtk::Box,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget, gtk::Orientable;
}

impl ZramView {
    pub fn new() -> Self {
        glib::Object::builder().build()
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

        // Header + Create button
        let hdr_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(12)
            .build();
        let hdr_col = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(4)
            .hexpand(true)
            .build();
        hdr_col.append(
            &gtk::Label::builder()
                .label(&i18n("Memory Compression"))
                .css_classes(["title-1"])
                .halign(gtk::Align::Start)
                .build(),
        );
        hdr_col.append(
            &gtk::Label::builder()
                .label(&i18n("Compressed RAM block device — fast in-memory swap"))
                .css_classes(["caption", "dim-label"])
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .build(),
        );
        {
            let total_ram =
                crate::swap::sysctl::read_total_ram().unwrap_or(32 * 1024 * 1024 * 1024);
            let ram_gb = total_ram as f64 / (1024.0 * 1024.0 * 1024.0);
            let rec_mb = (total_ram / 2 / (1024 * 1024)) as u64;
            hdr_col.append(
                &gtk::Label::builder()
                    .use_markup(true)
                    .label(&i18n_fmt(
                        &i18n("<i>Recommended: {0} MiB, lz4, priority 100 (for {1} GiB RAM)</i>"),
                        &[&rec_mb.to_string(), &format!("{:.1}", ram_gb)],
                    ))
                    .css_classes(["caption", "dim-label"])
                    .halign(gtk::Align::Start)
                    .wrap(true)
                    .xalign(0.0)
                    .build(),
            );
        }
        hdr_row.append(&hdr_col);

        let create_btn = gtk::Button::builder()
            .label(&i18n("Create Zram Device"))
            .valign(gtk::Align::Center)
            .css_classes(["suggested-action", "pill"])
            .build();
        hdr_row.append(&create_btn);
        inner.append(&hdr_row);

        // Spinner
        let spinner = gtk::Spinner::builder()
            .halign(gtk::Align::Center)
            .visible(false)
            .build();
        inner.append(&spinner);
        *imp.spinner.borrow_mut() = Some(spinner);

        // ─── ZRAM Devices Section ────────────────────────────────────
        let zram_heading = gtk::Label::builder()
            .label(&i18n("Zram Devices"))
            .css_classes(["heading"])
            .halign(gtk::Align::Start)
            .build();
        inner.append(&zram_heading);

        let empty_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(6)
            .css_classes(["card"])
            .build();
        let empty_inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(6)
            .margin_start(20)
            .margin_end(20)
            .margin_top(22)
            .margin_bottom(22)
            .halign(gtk::Align::Center)
            .build();
        empty_inner.append(
            &gtk::Image::builder()
                .icon_name("media-flash-symbolic")
                .pixel_size(36)
                .css_classes(["dim-label"])
                .build(),
        );
        empty_inner.append(
            &gtk::Label::builder()
                .label(&i18n("No Zram Devices"))
                .css_classes(["title-4"])
                .build(),
        );
        empty_inner.append(
            &gtk::Label::builder()
                .label(&i18n(
                    "Create a compressed RAM swap device for faster memory pressure handling.",
                ))
                .css_classes(["caption", "dim-label"])
                .wrap(true)
                .justify(gtk::Justification::Center)
                .build(),
        );
        empty_box.append(&empty_inner);
        inner.append(&empty_box);

        let device_list = gtk::ListBox::builder()
            .css_classes(["boxed-list"])
            .selection_mode(gtk::SelectionMode::None)
            .visible(false)
            .build();
        inner.append(&device_list);

        // ─── Zswap Alternative Section (mutually exclusive with ZRAM) ───
        let zswap_group = adw::PreferencesGroup::builder()
            .title(&i18n("Zswap (Alternative Compressed Cache)"))
            .description(&i18n(
                "Compresses swap pages in RAM before writing to disk swap. Use Zram or Zswap, not both.",
            ))
            .build();

        let zswap_expander = adw::ExpanderRow::builder()
            .title(&i18n("Zswap configuration"))
            .subtitle(&i18n("Requires active disk swap — mutually exclusive with Zram"))
            .build();

        let zswap_switch = adw::SwitchRow::builder()
            .title(&i18n("Zswap"))
            .subtitle(&i18n(
                "Compress swap pages in a RAM pool — faster than disk swap. Use Zram or Zswap, not both.",
            ))
            .build();
        zswap_expander.add_row(&zswap_switch);

        let comp_row = adw::ComboRow::builder()
            .title(&i18n("Compression algorithm"))
            .subtitle(&i18n(
                "lz4 = fast (recommended), zstd = best ratio, lzo = legacy. Changing requires zswap restart.",
            ))
            .model(&gtk::StringList::new(COMPRESSORS))
            .build();
        zswap_expander.add_row(&comp_row);

        let pool_scale = gtk::Scale::builder()
            .orientation(gtk::Orientation::Horizontal)
            .adjustment(&gtk::Adjustment::new(20.0, 1.0, 50.0, 1.0, 5.0, 0.0))
            .draw_value(true)
            .value_pos(gtk::PositionType::Right)
            .hexpand(true)
            .width_request(200)
            .valign(gtk::Align::Center)
            .build();
        let pool_row = adw::ActionRow::builder()
            .title(&i18n("Maximum pool percent"))
            .subtitle(&i18n(
                "Max % of RAM the compressed pool may occupy. Recommended: 20%",
            ))
            .build();
        pool_row.add_suffix(&pool_scale);
        zswap_expander.add_row(&pool_row);

        let threshold_scale = gtk::Scale::builder()
            .orientation(gtk::Orientation::Horizontal)
            .adjustment(&gtk::Adjustment::new(90.0, 0.0, 100.0, 1.0, 10.0, 0.0))
            .draw_value(true)
            .value_pos(gtk::PositionType::Right)
            .hexpand(true)
            .width_request(200)
            .valign(gtk::Align::Center)
            .build();
        let thresh_row = adw::ActionRow::builder()
            .title(&i18n("Accept threshold percent"))
            .subtitle(&i18n(
                "Pool fill % below which Zswap resumes accepting pages after reaching max pool size. Recommended: 90%",
            ))
            .build();
        thresh_row.add_suffix(&threshold_scale);
        zswap_expander.add_row(&thresh_row);

        let shrinker_row = adw::SwitchRow::builder()
            .title(&i18n("Shrinker"))
            .subtitle(&i18n(
                "Reclaim pool pages under memory pressure. Recommended: ON",
            ))
            .build();
        zswap_expander.add_row(&shrinker_row);

        zswap_group.add(&zswap_expander);
        inner.append(&zswap_group);

        let zswap_revealer = gtk::Revealer::builder()
            .transition_type(gtk::RevealerTransitionType::SlideDown)
            .build();
        let zswap_apply_btn = gtk::Button::builder()
            .label(&i18n("Apply Zswap Settings"))
            .halign(gtk::Align::Center)
            .css_classes(["suggested-action", "pill"])
            .build();
        zswap_revealer.set_child(Some(&zswap_apply_btn));
        inner.append(&zswap_revealer);

        clamp.set_child(Some(&inner));
        scroll.set_child(Some(&clamp));
        self.append(&scroll);

        *imp.device_list.borrow_mut() = Some(device_list);
        *imp.empty_box.borrow_mut() = Some(empty_box);
        *imp.create_btn.borrow_mut() = Some(create_btn);
        *imp.zswap_expander.borrow_mut() = Some(zswap_expander);
        *imp.zswap_switch.borrow_mut() = Some(zswap_switch);
        *imp.zswap_rows.borrow_mut() = vec![
            comp_row.clone().upcast::<gtk::Widget>(),
            pool_row.upcast::<gtk::Widget>(),
            thresh_row.upcast::<gtk::Widget>(),
            shrinker_row.clone().upcast::<gtk::Widget>(),
        ];
        *imp.compressor_dropdown.borrow_mut() = Some(comp_row);
        *imp.pool_scale.borrow_mut() = Some(pool_scale);
        *imp.threshold_scale.borrow_mut() = Some(threshold_scale);
        *imp.shrinker_switch.borrow_mut() = Some(shrinker_row);
        *imp.zswap_apply_revealer.borrow_mut() = Some(zswap_revealer);
        *imp.zswap_apply_btn.borrow_mut() = Some(zswap_apply_btn);

        self.connect_signals();
    }

    fn connect_signals(&self) {
        let imp = self.imp();

        if let Some(btn) = imp.create_btn.borrow().as_ref() {
            let weak_self = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(view) = weak_self.upgrade() {
                    view.show_create_dialog();
                }
            });
        }

        if let Some(zsw) = imp.zswap_switch.borrow().as_ref() {
            let weak_self = self.downgrade();
            zsw.connect_notify_local(Some("active"), move |zsw, _| {
                if let Some(v) = weak_self.upgrade() {
                    if *v.imp().refreshing.borrow() {
                        return;
                    }
                    v.toggle_zswap(zsw.is_active());
                }
            });
        }

        if let Some(btn) = imp.zswap_apply_btn.borrow().as_ref() {
            let weak_self = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(v) = weak_self.upgrade() {
                    v.apply_zswap_params();
                }
            });
        }

        let weak_self = self.downgrade();
        let check = move || {
            if let Some(v) = weak_self.upgrade() {
                if !*v.imp().refreshing.borrow() {
                    v.check_zswap_changes();
                }
            }
        };
        if let Some(d) = imp.compressor_dropdown.borrow().as_ref() {
            let c = check.clone();
            d.connect_notify_local(Some("selected"), move |_, _| c());
        }
        if let Some(s) = imp.pool_scale.borrow().as_ref() {
            let c = check.clone();
            s.connect_value_changed(move |_| c());
        }
        if let Some(s) = imp.threshold_scale.borrow().as_ref() {
            let c = check.clone();
            s.connect_value_changed(move |_| c());
        }
        if let Some(s) = imp.shrinker_switch.borrow().as_ref() {
            let c = check;
            s.connect_notify_local(Some("active"), move |_, _| c());
        }
    }

    fn read_ui_zswap_params(&self) -> (String, u8, u8, bool) {
        let imp = self.imp();
        let comp = imp
            .compressor_dropdown
            .borrow()
            .as_ref()
            .and_then(|d| COMPRESSORS.get(d.selected() as usize).map(|s| s.to_string()))
            .unwrap_or_else(|| "lz4".to_string());
        let pool = imp
            .pool_scale
            .borrow()
            .as_ref()
            .map(|s| s.value() as u8)
            .unwrap_or(20);
        let thresh = imp
            .threshold_scale
            .borrow()
            .as_ref()
            .map(|s| s.value() as u8)
            .unwrap_or(90);
        let shrinker = imp
            .shrinker_switch
            .borrow()
            .as_ref()
            .map(|s| s.is_active())
            .unwrap_or(true);
        (comp, pool, thresh, shrinker)
    }

    fn check_zswap_changes(&self) {
        let imp = self.imp();
        let (comp, pool, thresh, shrinker) = self.read_ui_zswap_params();
        let changed = comp != *imp.orig_compressor.borrow()
            || pool != *imp.orig_pool.borrow()
            || thresh != *imp.orig_threshold.borrow()
            || shrinker != *imp.orig_shrinker.borrow();
        if let Some(r) = imp.zswap_apply_revealer.borrow().as_ref() {
            r.set_reveal_child(changed);
        }
    }

    fn run_zswap_op(&self, msg: String, task: impl FnOnce() -> Result<(), String> + Send + 'static) {
        if *self.imp().operation_running.borrow() {
            return;
        }
        *self.imp().operation_running.borrow_mut() = true;
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let win = weak
                .upgrade()
                .and_then(|v| v.root().and_then(|r| r.downcast::<gtk::Window>().ok()));
            let result = if let Some(p) = win {
                crate::progress_dialog::run_with_progress(&p, &msg, task).await
            } else {
                task()
            };
            if let Some(v) = weak.upgrade() {
                *v.imp().operation_running.borrow_mut() = false;
                v.refresh_all();
                if let Err(e) = result {
                    v.show_error(&e);
                }
                if let Some(r) = v.imp().zswap_apply_revealer.borrow().as_ref() {
                    r.set_reveal_child(false);
                }
            }
        });
    }

    fn toggle_zswap(&self, enable: bool) {
        let (comp, pool, thresh, shrinker) = self.read_ui_zswap_params();
        let msg = if enable {
            i18n("Enabling Zswap...")
        } else {
            i18n("Disabling Zswap...")
        };
        self.run_zswap_op(msg, move || {
            persist::persist_zswap(enable, &comp, pool, thresh, shrinker)
                .map(|_| ())
                .map_err(|e| e.to_string())
        });
    }

    fn apply_zswap_params(&self) {
        let enable = self
            .imp()
            .zswap_switch
            .borrow()
            .as_ref()
            .map(|s| s.is_active())
            .unwrap_or(false);
        let (comp, pool, thresh, shrinker) = self.read_ui_zswap_params();
        self.run_zswap_op(i18n("Applying settings…"), move || {
            persist::persist_zswap(enable, &comp, pool, thresh, shrinker)
                .map(|_| ())
                .map_err(|e| e.to_string())
        });
    }

    fn set_busy(&self, busy: bool) {
        let imp = self.imp();
        if let Some(spinner) = imp.spinner.borrow().as_ref() {
            spinner.set_visible(busy);
            if busy {
                spinner.start();
            } else {
                spinner.stop();
            }
        }
        if let Some(btn) = imp.create_btn.borrow().as_ref() {
            btn.set_sensitive(!busy);
        }
    }

    fn show_error(&self, msg: &str) {
        let win = self.root().and_then(|r| r.downcast::<gtk::Window>().ok());
        if let Some(parent) = win {
            utils::show_error(&parent, &i18n("Error"), msg);
        }
    }

    fn show_create_dialog(&self) {
        let parent = self.root().and_then(|r| r.downcast::<gtk::Window>().ok());

        let dialog = gtk::Dialog::builder()
            .title(&i18n("Create Zram Device"))
            .modal(true)
            .build();

        if let Some(ref p) = parent {
            dialog.set_transient_for(Some(p));
        }

        let content = dialog.content_area();

        let total_ram = crate::swap::sysctl::read_total_ram().unwrap_or(32 * 1024 * 1024 * 1024);
        let ram_gb = total_ram as f64 / (1024.0 * 1024.0 * 1024.0);
        let default_mb = (total_ram / 2 / (1024 * 1024)) as u64;
        let max_mb = (total_ram / (1024 * 1024)) as u64;

        let hint = gtk::Label::builder()
            .label(&i18n_fmt(
                &i18n("{0} MiB (50% of {1} GiB RAM — recommended)"),
                &[&default_mb.to_string(), &format!("{:.1}", ram_gb)],
            ))
            .css_classes(["caption"])
            .halign(gtk::Align::Start)
            .margin_start(12)
            .margin_end(12)
            .margin_top(12)
            .build();
        content.append(&hint);

        let scale = gtk::Scale::builder()
            .orientation(gtk::Orientation::Horizontal)
            .adjustment(&gtk::Adjustment::new(
                default_mb as f64,
                512.0,
                max_mb as f64 + 512.0,
                256.0,
                1024.0,
                0.0,
            ))
            .draw_value(true)
            .value_pos(gtk::PositionType::Right)
            .margin_start(12)
            .margin_end(12)
            .margin_top(6)
            .build();
        content.append(&scale);

        let expander = gtk::Expander::builder()
            .label(&i18n("Advanced options"))
            .margin_start(12)
            .margin_end(12)
            .margin_top(12)
            .margin_bottom(8)
            .build();

        let adv_grid = gtk::Grid::builder()
            .row_spacing(12)
            .column_spacing(12)
            .margin_start(12)
            .margin_top(8)
            .build();

        let size_spin = gtk::SpinButton::with_range(512.0, max_mb as f64 + 512.0, 64.0);
        size_spin.set_value(default_mb as f64);
        let spin_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .build();
        spin_row.append(
            &gtk::Label::builder()
                .label(&i18n("Size (MiB)"))
                .halign(gtk::Align::Start)
                .build(),
        );
        spin_row.append(&size_spin);
        adv_grid.attach(&spin_row, 0, 0, 1, 1);

        scale.connect_value_changed({
            let s = size_spin.clone();
            move |sc| s.set_value(sc.value())
        });
        size_spin.connect_value_changed({
            let sc = scale.clone();
            move |s| sc.set_value(s.value())
        });

        let algos = zram::get_available_algorithms();
        let algo_list = gtk::StringList::new(&algos.iter().map(|s| s.as_str()).collect::<Vec<_>>());
        let algo_combo = gtk::DropDown::builder().model(&algo_list).build();
        if !algos.is_empty() {
            algo_combo.set_selected(0);
        }
        let algo_tag = gtk::Label::builder()
            .css_classes(["caption"])
            .halign(gtk::Align::Start)
            .build();
        let algo_info = gtk::Label::builder()
            .css_classes(["caption", "dim-label"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .margin_start(4)
            .build();

        fn algo_info_for(name: &str) -> String {
            match name {
                "lz4" => i18n("Fastest decompression · Good ratio — Recommended"),
                "lzo-rle" => i18n("Fast · Good ratio — Desktop alternative"),
                "zstd" => i18n("Moderate speed · Best ratio — Best for small RAM"),
                "lz4hc" => i18n("Slower write · High ratio — Server workloads"),
                "lzo" => i18n("Fast · Legacy — Prefer lz4 or lzo-rle"),
                "deflate" => i18n("Slowest · High ratio — Avoid on desktops"),
                _ => String::new(),
            }
        }

        let algos_cb = algos.clone();
        let ai = algo_info.clone();
        let at = algo_tag.clone();
        algo_combo.connect_selected_item_notify(move |c| {
            let idx = c.selected() as usize;
            if let Some(n) = algos_cb.get(idx) {
                at.set_text(&if n == "lz4" {
                    i18n("(Recommended)")
                } else {
                    String::new()
                });
                ai.set_text(&algo_info_for(n));
            }
        });
        {
            let n = algos.first().cloned().unwrap_or_default();
            algo_tag.set_text(&if n == "lz4" {
                i18n("(Recommended)")
            } else {
                String::new()
            });
            algo_info.set_text(&algo_info_for(&n));
        }

        let algo_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(4)
            .build();
        let algo_hdr = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .build();
        algo_hdr.append(
            &gtk::Label::builder()
                .label(&i18n("Algorithm"))
                .halign(gtk::Align::Start)
                .build(),
        );
        algo_hdr.append(&algo_combo);
        algo_hdr.append(&algo_tag);
        algo_row.append(&algo_hdr);
        algo_row.append(&algo_info);
        adv_grid.attach(&algo_row, 0, 1, 1, 1);

        let prio_spin = gtk::SpinButton::with_range(-10.0, 32767.0, 1.0);
        prio_spin.set_value(100.0);
        let prio_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .build();
        prio_row.append(
            &gtk::Label::builder()
                .label(&i18n("Priority"))
                .halign(gtk::Align::Start)
                .build(),
        );
        prio_row.append(&prio_spin);
        adv_grid.attach(&prio_row, 0, 2, 1, 1);

        expander.set_child(Some(&adv_grid));
        content.append(&expander);

        dialog.add_button(&i18n("Cancel"), gtk::ResponseType::Cancel);
        dialog.add_button(&i18n("Create"), gtk::ResponseType::Ok);

        dialog.connect_response({
            let weak_self = self.downgrade();
            move |dialog, response| {
                if response != gtk::ResponseType::Ok {
                    dialog.close();
                    return;
                }
                let size_mb = size_spin.value() as u64;
                let algo_idx = algo_combo.selected() as usize;
                let algo = algos
                    .get(algo_idx)
                    .cloned()
                    .unwrap_or_else(|| "lz4".to_string());
                let priority = prio_spin.value() as i32;

                dialog.close();

                if let Some(view) = weak_self.upgrade() {
                    view.create_device(size_mb, &algo, priority);
                }
            }
        });

        dialog.present();
    }

    fn create_device(&self, size_mb: u64, algo: &str, priority: i32) {
        let weak_self = self.downgrade();
        self.set_busy(true);
        let algo_owned = algo.to_string();

        glib::spawn_future_local(async move {
            let Some(parent) = weak_self.upgrade().and_then(|view| {
                view.root()
                    .and_then(|root| root.downcast::<gtk::Window>().ok())
            }) else {
                return;
            };
            let result = crate::progress_dialog::run_with_progress(
                &parent,
                &i18n("Create Zram Device"),
                move || {
                    let current = zram::read_zram_devices();
                    let mut configs: Vec<(u64, String, i32)> = current
                        .iter()
                        .map(|d| {
                            (
                                d.size_bytes / (1024 * 1024),
                                d.comp_algorithm.clone(),
                                d.swap_priority,
                            )
                        })
                        .collect();
                    configs.push((size_mb, algo_owned, priority));
                    persist::persist_zram(&configs)
                },
            )
            .await;

            if let Some(view) = weak_self.upgrade() {
                view.set_busy(false);
                view.refresh_all();
                match &result {
                    Ok(_) => {
                        let win = view.root().and_then(|r| r.downcast::<gtk::Window>().ok());
                        if let Some(parent) = win {
                            utils::show_info(
                                &parent,
                                &i18n("Device Created"),
                                &i18n(
                                    "Zram configuration saved. The device will be created shortly.",
                                ),
                            );
                        }
                    }
                    Err(e) => view.show_error(e),
                }
            }
        });
    }

    fn destroy_device(&self, dev_path: String) {
        let weak_self = self.downgrade();
        self.set_busy(true);

        glib::spawn_future_local(async move {
            let Some(parent) = weak_self.upgrade().and_then(|view| {
                view.root()
                    .and_then(|root| root.downcast::<gtk::Window>().ok())
            }) else {
                return;
            };
            let result =
                crate::progress_dialog::run_with_progress(&parent, &i18n("Remove"), move || {
                    let current = zram::read_zram_devices();
                    let configs: Vec<(u64, String, i32)> = current
                        .iter()
                        .filter(|d| format!("/dev/{}", d.name) != dev_path)
                        .map(|d| {
                            (
                                d.size_bytes / (1024 * 1024),
                                d.comp_algorithm.clone(),
                                d.swap_priority,
                            )
                        })
                        .collect();
                    persist::persist_zram(&configs)
                })
                .await;

            if let Some(view) = weak_self.upgrade() {
                view.set_busy(false);
                view.refresh_all();
                if let Err(e) = result {
                    view.show_error(&e);
                }
            }
        });
    }

    fn refresh_all(&self) {
        self.refresh_data();
        if let Some(root) = self.root() {
            if let Ok(win) = root.downcast::<crate::window::SwapcontrolWindow>() {
                win.refresh_views();
            }
        }
    }

    pub fn refresh_data(&self) {
        let imp = self.imp();
        *imp.refreshing.borrow_mut() = true;

        let devices = zram::read_zram_devices();
        let empty = devices.is_empty();

        if let Some(eb) = imp.empty_box.borrow().as_ref() {
            eb.set_visible(empty);
        }
        if let Some(list) = imp.device_list.borrow().as_ref() {
            list.set_visible(!empty);
            while let Some(row) = list.first_child() {
                list.remove(&row);
            }

            for dev in &devices {
                let size_mb = dev.size_bytes as f64 / (1024.0 * 1024.0);
                let used_mb = dev.used_bytes as f64 / (1024.0 * 1024.0);
                let orig_mb = dev.orig_data_size as f64 / (1024.0 * 1024.0);
                let compr_mb = dev.compr_data_size as f64 / (1024.0 * 1024.0);
                let stats_text = if dev.used_bytes > 0 {
                    let used_mb_str = if used_mb >= 1.0 {
                        format!("{:.0}", used_mb)
                    } else {
                        format!("{:.2}", used_mb.max(0.01))
                    };
                    if orig_mb > 1.0 && compr_mb < orig_mb {
                        let saved = (1.0 - compr_mb / orig_mb) * 100.0;
                        i18n_fmt(
                            &i18n("{0} MiB used · saved {1}%"),
                            &[&used_mb_str, &format!("{:.0}", saved)],
                        )
                    } else {
                        i18n_fmt(&i18n("{0} MiB used"), &[&used_mb_str])
                    }
                } else {
                    i18n_fmt(
                        &i18n("Idle — {0} MiB available"),
                        &[&format!("{:.0}", size_mb)],
                    )
                };

                let frac = if dev.size_bytes > 0 {
                    dev.used_bytes as f64 / dev.size_bytes as f64
                } else {
                    0.0
                };
                let bar = UsageBar::new("", glass::COLOR_ZRAM_DARK);
                bar.set_fraction(
                    frac,
                    &ram_info::format_usage_pair(dev.used_bytes, dev.size_bytes),
                );

                let row = adw::ActionRow::builder()
                    .title(&format!("{} — {}", dev.name, dev.comp_algorithm))
                    .subtitle(&stats_text)
                    .build();
                row.add_suffix(&bar);

                let dev_path = format!("/dev/{}", dev.name);
                let destroy_btn = gtk::Button::builder()
                    .label(&i18n("Remove"))
                    .css_classes(["destructive-action"])
                    .valign(gtk::Align::Center)
                    .build();
                row.add_suffix(&destroy_btn);

                let path_clone = dev_path.clone();
                let path_clone2 = dev_path.clone();
                let weak_self = self.downgrade();
                destroy_btn.connect_clicked(move |_| {
                    if let Some(view) = weak_self.upgrade() {
                        let win = view.root().and_then(|r| r.downcast::<gtk::Window>().ok());
                        if let Some(parent) = win {
                            let path = path_clone2.clone();
                            let weak_self2 = view.downgrade();
                            let confirm_body = if swapfile::is_swap_active() {
                                i18n_fmt(
                                    &i18n(
                                        "This will immediately remove {0} and flush its contents to disk swap. Continue?",
                                    ),
                                    &[&path_clone],
                                )
                            } else {
                                i18n_fmt(
                                    &i18n(
                                        "This will immediately remove {0} and move its contents back to RAM. Continue?",
                                    ),
                                    &[&path_clone],
                                )
                            };
                            utils::show_confirm(
                                &parent,
                                &i18n("Destroy Zram Device"),
                                &confirm_body,
                                move || {
                                    if let Some(v) = weak_self2.upgrade() {
                                        v.destroy_device(path.clone());
                                    }
                                },
                            );
                        }
                    }
                });

                list.append(&row);
            }
        }

        // Refresh Zswap alternative section
        let disk_swap_active = swapfile::is_swap_active();
        if let Ok(zc) = zswap::read_zswap_config() {
            if let Some(exp) = imp.zswap_expander.borrow().as_ref() {
                let sub = if zc.enabled && !empty {
                    i18n("Warning: both Zram and Zswap are active — disable one")
                } else if zc.enabled {
                    i18n_fmt(
                        &i18n("Active ({0} · pool {1}%)"),
                        &[&zc.compressor, &zc.max_pool_percent.to_string()],
                    )
                } else if !disk_swap_active {
                    i18n("Requires active disk swap to take effect")
                } else {
                    i18n("Inactive — mutually exclusive with Zram")
                };
                exp.set_subtitle(&sub);
                if zc.enabled {
                    exp.set_expanded(true);
                }
            }
            if let Some(zsw) = imp.zswap_switch.borrow().as_ref() {
                zsw.set_active(zc.enabled);
                zsw.set_sensitive(disk_swap_active || zc.enabled);
            }
            if let Some(d) = imp.compressor_dropdown.borrow().as_ref() {
                let idx = COMPRESSORS
                    .iter()
                    .position(|c| *c == zc.compressor)
                    .unwrap_or(0);
                d.set_selected(idx as u32);
            }
            if let Some(s) = imp.pool_scale.borrow().as_ref() {
                s.set_value(zc.max_pool_percent as f64);
            }
            if let Some(s) = imp.threshold_scale.borrow().as_ref() {
                s.set_value(zc.accept_threshold_percent as f64);
            }
            if let Some(s) = imp.shrinker_switch.borrow().as_ref() {
                s.set_active(zc.shrinker_enabled);
            }
            for row in imp.zswap_rows.borrow().iter() {
                row.set_visible(zc.enabled);
            }
            *imp.orig_compressor.borrow_mut() = zc.compressor;
            *imp.orig_pool.borrow_mut() = zc.max_pool_percent;
            *imp.orig_threshold.borrow_mut() = zc.accept_threshold_percent;
            *imp.orig_shrinker.borrow_mut() = zc.shrinker_enabled;
        }

        if let Some(r) = imp.zswap_apply_revealer.borrow().as_ref() {
            r.set_reveal_child(false);
        }
        *imp.refreshing.borrow_mut() = false;
    }
}

impl Default for ZramView {
    fn default() -> Self {
        Self::new()
    }
}
