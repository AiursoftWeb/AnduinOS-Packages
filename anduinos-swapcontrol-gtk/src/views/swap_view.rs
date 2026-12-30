//! Disk Swap & Hibernation View — Partitions, Legacy Swapfile, Hibernation & Swappiness.
//!
//! Preserves 100% compatibility with installer swap partitions, `/swapfile`,
//! `/etc/sysctl.d/90-anduinos-swapcontrol.conf`, and `/usr/lib/anduinos-swapcontrol/helper`.

use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;
use std::cell::RefCell;

use crate::glass;
use crate::i18n::{i18n, i18n_fmt};
use crate::swap::{hibernation, ram_info, swapfile, sysctl, zram};
use crate::utils;
use crate::widgets::usage_bar::UsageBar;

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct SwapView {
        pub operation_running: RefCell<bool>,
        pub usage_bar: RefCell<Option<UsageBar>>,
        pub partition_icon: RefCell<Option<gtk::Image>>,
        pub partition_row: RefCell<Option<adw::ActionRow>>,
        pub status_icon: RefCell<Option<gtk::Image>>,
        pub enable_row: RefCell<Option<adw::SwitchRow>>,
        pub size_scale: RefCell<Option<gtk::Scale>>,
        pub remove_file_btn: RefCell<Option<gtk::Button>>,
        pub size_row: RefCell<Option<adw::ActionRow>>,
        pub hibernation_icon: RefCell<Option<gtk::Image>>,
        pub hibernation_row: RefCell<Option<adw::ActionRow>>,
        pub swappiness_row: RefCell<Option<adw::ActionRow>>,
        pub swappiness_scale: RefCell<Option<gtk::Scale>>,
        pub swappiness_rec_btn: RefCell<Option<gtk::Button>>,
        pub apply_revealer: RefCell<Option<gtk::Revealer>>,
        pub apply_btn: RefCell<Option<gtk::Button>>,
        pub spinner: RefCell<Option<gtk::Spinner>>,
        pub refreshing: RefCell<bool>,
        pub orig_swap: RefCell<u8>,
        pub orig_size: RefCell<u64>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for SwapView {
        const NAME: &'static str = "SwapView";
        type Type = super::SwapView;
        type ParentType = gtk::Box;
    }
    impl ObjectImpl for SwapView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
        }
    }
    impl WidgetImpl for SwapView {}
    impl BoxImpl for SwapView {}
}

glib::wrapper! {
    pub struct SwapView(ObjectSubclass<imp::SwapView>)
        @extends gtk::Widget, gtk::Box,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget, gtk::Orientable;
}

impl SwapView {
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

        // Title + subtitle
        let hdr = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(4)
            .build();
        hdr.append(
            &gtk::Label::builder()
                .label(&i18n("Disk Swap"))
                .css_classes(["title-1"])
                .halign(gtk::Align::Start)
                .build(),
        );
        hdr.append(
            &gtk::Label::builder()
                .label(&i18n(
                    "Review installer-managed swap partitions, manage optional swap files, hibernation readiness, and kernel swappiness",
                ))
                .css_classes(["caption", "dim-label"])
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .build(),
        );
        inner.append(&hdr);

        let spinner = gtk::Spinner::builder()
            .halign(gtk::Align::Center)
            .visible(false)
            .build();
        inner.append(&spinner);
        *imp.spinner.borrow_mut() = Some(spinner);

        // Disk swap usage bar card
        let bar_card = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .css_classes(["card"])
            .build();
        let bar_inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .margin_start(16)
            .margin_end(16)
            .margin_top(12)
            .margin_bottom(12)
            .build();
        let usage_bar = UsageBar::new(&i18n("Disk swap usage"), glass::COLOR_SWAP_DARK);
        bar_inner.append(&usage_bar);
        bar_card.append(&bar_inner);
        inner.append(&bar_card);
        *imp.usage_bar.borrow_mut() = Some(usage_bar);

        // ─── Disk Swap Storage ───────────────────────────────────────
        let settings_group = adw::PreferencesGroup::builder()
            .title(&i18n("Swap Storage"))
            .build();

        let partition_row = adw::ActionRow::builder()
            .title(&i18n("Swap partition"))
            .subtitle(&i18n("Loading..."))
            .build();
        let partition_icon = gtk::Image::builder()
            .icon_name("drive-harddisk-symbolic")
            .pixel_size(24)
            .build();
        partition_row.add_prefix(&partition_icon);
        settings_group.add(&partition_row);
        *imp.partition_icon.borrow_mut() = Some(partition_icon);
        *imp.partition_row.borrow_mut() = Some(partition_row);

        let enable_row = adw::SwitchRow::builder()
            .title(&i18n("Additional swap file"))
            .subtitle(&i18n("Loading..."))
            .build();
        let status_icon = gtk::Image::builder().pixel_size(24).build();
        enable_row.add_prefix(&status_icon);
        settings_group.add(&enable_row);
        *imp.status_icon.borrow_mut() = Some(status_icon);
        *imp.enable_row.borrow_mut() = Some(enable_row);

        let size_row = adw::ActionRow::builder()
            .title(&i18n("Additional swap file size"))
            .subtitle(&i18n("0 GiB means no supplementary swap file"))
            .build();
        let size_scale = gtk::Scale::builder()
            .orientation(gtk::Orientation::Horizontal)
            .adjustment(&gtk::Adjustment::new(0.0, 0.0, 64.0, 1.0, 4.0, 0.0))
            .draw_value(true)
            .value_pos(gtk::PositionType::Right)
            .hexpand(true)
            .width_request(200)
            .valign(gtk::Align::Center)
            .build();
        let remove_file_btn = gtk::Button::builder()
            .label(&i18n("Remove incompatible file"))
            .css_classes(["destructive-action"])
            .valign(gtk::Align::Center)
            .visible(false)
            .build();
        size_row.add_suffix(&remove_file_btn);
        size_row.add_suffix(&size_scale);
        settings_group.add(&size_row);
        *imp.size_scale.borrow_mut() = Some(size_scale);
        *imp.remove_file_btn.borrow_mut() = Some(remove_file_btn);
        *imp.size_row.borrow_mut() = Some(size_row);

        inner.append(&settings_group);

        // ─── Hibernation Readiness ───────────────────────────────────
        let hiber_group = adw::PreferencesGroup::builder()
            .title(&i18n("Hibernation"))
            .build();
        let hiber_row = adw::ActionRow::builder()
            .title(&i18n("Suspend-to-disk status"))
            .subtitle(&i18n("Loading..."))
            .build();
        let hiber_icon = gtk::Image::builder()
            .icon_name("weather-clear-night-symbolic")
            .pixel_size(24)
            .build();
        hiber_row.add_prefix(&hiber_icon);
        hiber_group.add(&hiber_row);
        inner.append(&hiber_group);
        *imp.hibernation_icon.borrow_mut() = Some(hiber_icon);
        *imp.hibernation_row.borrow_mut() = Some(hiber_row);

        // ─── Kernel Swap Tuning (Swappiness) ─────────────────────────
        let tuning_group = adw::PreferencesGroup::builder()
            .title(&i18n("Kernel Swap Tuning"))
            .build();

        let rec_sw = sysctl::recommended_swappiness();
        let swappiness_scale = gtk::Scale::builder()
            .orientation(gtk::Orientation::Horizontal)
            .adjustment(&gtk::Adjustment::new(
                rec_sw as f64,
                0.0,
                100.0,
                1.0,
                10.0,
                0.0,
            ))
            .draw_value(true)
            .value_pos(gtk::PositionType::Right)
            .hexpand(true)
            .width_request(190)
            .valign(gtk::Align::Center)
            .build();
        let sw_rec_btn = gtk::Button::builder()
            .label(&i18n("Use recommended"))
            .css_classes(["flat"])
            .valign(gtk::Align::Center)
            .build();
        let sw_row = adw::ActionRow::builder()
            .title(&i18n("Swappiness"))
            .subtitle(&i18n("Loading..."))
            .build();
        sw_row.add_suffix(&sw_rec_btn);
        sw_row.add_suffix(&swappiness_scale);
        tuning_group.add(&sw_row);
        inner.append(&tuning_group);

        *imp.swappiness_row.borrow_mut() = Some(sw_row);
        *imp.swappiness_scale.borrow_mut() = Some(swappiness_scale);
        *imp.swappiness_rec_btn.borrow_mut() = Some(sw_rec_btn);

        // ─── Apply button (revealed on change) ───────────────────────
        let revealer = gtk::Revealer::builder()
            .transition_type(gtk::RevealerTransitionType::SlideDown)
            .build();
        let apply_btn = gtk::Button::builder()
            .label(&i18n("Apply Settings"))
            .halign(gtk::Align::Center)
            .css_classes(["suggested-action", "pill"])
            .build();
        revealer.set_child(Some(&apply_btn));
        inner.append(&revealer);
        *imp.apply_btn.borrow_mut() = Some(apply_btn);
        *imp.apply_revealer.borrow_mut() = Some(revealer);

        clamp.set_child(Some(&inner));
        scroll.set_child(Some(&clamp));
        self.append(&scroll);
        self.connect_signals();
    }

    fn connect_signals(&self) {
        let imp = self.imp();

        if let Some(sw) = imp.enable_row.borrow().as_ref() {
            let weak_self = self.downgrade();
            sw.connect_notify_local(Some("active"), move |sw, _| {
                if let Some(v) = weak_self.upgrade() {
                    if *v.imp().refreshing.borrow() {
                        return;
                    }
                    v.toggle_swap(sw.is_active());
                }
            });
        }

        if let Some(btn) = imp.apply_btn.borrow().as_ref() {
            let weak_self = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(v) = weak_self.upgrade() {
                    v.apply_all();
                }
            });
        }

        if let Some(btn) = imp.remove_file_btn.borrow().as_ref() {
            let weak_self = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(view) = weak_self.upgrade() {
                    view.run_op(i18n("Removing incompatible swap file…"), || {
                        swapfile::resize_swapfile(0).map(|_| ())
                    });
                }
            });
        }

        if let Some(btn) = imp.swappiness_rec_btn.borrow().as_ref() {
            let weak_self = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(view) = weak_self.upgrade() {
                    let rec = sysctl::recommended_swappiness();
                    if let Some(s) = view.imp().swappiness_scale.borrow().as_ref() {
                        s.set_value(rec as f64);
                    }
                    view.check_changes();
                }
            });
        }

        let weak_self = self.downgrade();
        let check = move || {
            if let Some(v) = weak_self.upgrade() {
                if !*v.imp().refreshing.borrow() {
                    v.check_changes();
                }
            }
        };
        if let Some(s) = imp.swappiness_scale.borrow().as_ref() {
            let c = check.clone();
            s.connect_value_changed(move |_| c());
        }
        if let Some(s) = imp.size_scale.borrow().as_ref() {
            let c = check;
            s.connect_value_changed(move |_| c());
        }
    }

    fn check_changes(&self) {
        let imp = self.imp();
        let sw = imp
            .swappiness_scale
            .borrow()
            .as_ref()
            .map(|s| s.value() as u8)
            .unwrap_or(10);
        let sz = imp
            .size_scale
            .borrow()
            .as_ref()
            .map(|s| s.value() as u64)
            .unwrap_or(0);
        let changed = sw != *imp.orig_swap.borrow() || sz != *imp.orig_size.borrow();
        if let Some(r) = imp.apply_revealer.borrow().as_ref() {
            r.set_reveal_child(changed);
        }
    }

    fn run_op(&self, msg: String, task: impl FnOnce() -> Result<(), String> + Send + 'static) {
        if *self.imp().operation_running.borrow() {
            return;
        }
        *self.imp().operation_running.borrow_mut() = true;
        let w = self.downgrade();
        glib::spawn_future_local(async move {
            let win = w
                .upgrade()
                .and_then(|v| v.root().and_then(|r| r.downcast::<gtk::Window>().ok()));
            let result: Result<(), String> = if let Some(p) = win {
                crate::progress_dialog::run_with_progress(&p, &msg, task).await
            } else {
                task()
            };
            if let Some(v) = w.upgrade() {
                *v.imp().operation_running.borrow_mut() = false;
                v.refresh_data();
                if let Err(e) = result {
                    let win = v.root().and_then(|r| r.downcast::<gtk::Window>().ok());
                    if let Some(p) = win {
                        utils::show_error(&p, &i18n("Error"), &e);
                    }
                }
                if let Some(r) = v.imp().apply_revealer.borrow().as_ref() {
                    r.set_reveal_child(false);
                }
            }
        });
    }

    fn toggle_swap(&self, enable: bool) {
        let is_active = swapfile::read_managed_swapfile()
            .map(|status| status.active)
            .unwrap_or(false);
        if enable == is_active {
            return;
        }
        let needs_confirm = is_active && hibernation::managed_swapfile_is_resume_target();
        let weak_self = self.downgrade();

        let do_toggle = move || {
            let msg = if is_active {
                i18n("Disabling swap…")
            } else {
                i18n("Enabling swap…")
            };
            if let Some(v) = weak_self.upgrade() {
                v.run_op(msg, move || {
                    if is_active {
                        swapfile::disable_swapfile().map(|_| ())
                    } else {
                        swapfile::enable_swapfile().map(|_| ())
                    }
                });
            }
        };

        if needs_confirm {
            let win = self.root().and_then(|r| r.downcast::<gtk::Window>().ok());
            if let Some(p) = win {
                let weak_cancel = self.downgrade();
                utils::show_confirm_or_cancel(
                    &p,
                    &i18n("Hibernation Warning"),
                    &i18n("This swap file is the configured resume target. Disabling it will break hibernation. Continue?"),
                    do_toggle,
                    move || {
                        if let Some(v) = weak_cancel.upgrade() {
                            v.refresh_data();
                        }
                    },
                );
            } else {
                self.refresh_data();
            }
        } else {
            do_toggle();
        }
    }

    fn apply_all(&self) {
        let imp = self.imp();
        let sw = imp
            .swappiness_scale
            .borrow()
            .as_ref()
            .map(|s| s.value() as u8)
            .unwrap_or(10);
        let sz = imp
            .size_scale
            .borrow()
            .as_ref()
            .map(|s| s.value() as u64)
            .unwrap_or(0);
        let size_changed = sz != *imp.orig_size.borrow();
        let sw_changed = sw != *imp.orig_swap.borrow();
        let weak_self = self.downgrade();
        let weak_self2 = weak_self.clone();

        let hibernation = hibernation::check_hibernation();
        let resize_blocked = size_changed && hibernation.managed_swapfile_is_target;

        let do_apply = move || {
            if let Some(v) = weak_self2.upgrade() {
                v.run_op(i18n("Applying settings…"), move || {
                    let mut errs = Vec::new();
                    if size_changed {
                        if let Err(e) = swapfile::resize_swapfile(sz) {
                            return Err(format!("{}: {}", i18n("Resize"), e));
                        }
                    }
                    if sw_changed {
                        if let Err(e) = sysctl::set_swappiness(sw) {
                            errs.push(format!("{}: {}", i18n("Swappiness"), e));
                        }
                    }
                    if errs.is_empty() {
                        Ok(())
                    } else {
                        Err(errs.join("\n"))
                    }
                });
            }
        };

        if resize_blocked {
            if let Some(view) = weak_self.upgrade() {
                let win = view.root().and_then(|r| r.downcast::<gtk::Window>().ok());
                if let Some(p) = win {
                    utils::show_error(
                        &p,
                        &i18n("Hibernation Warning"),
                        &i18n("This swap file is the configured resume target. Its physical offset would change, so resize is blocked until hibernation is disabled."),
                    );
                }
            }
        } else {
            do_apply();
        }
    }

    pub fn refresh_data(&self) {
        let imp = self.imp();
        *imp.refreshing.borrow_mut() = true;

        let aggregate = swapfile::read_swap_status().unwrap_or_default();
        let partitions = swapfile::read_swap_partitions().unwrap_or_default();
        let managed = swapfile::read_managed_swapfile().unwrap_or_default();
        let (filesystem_supported, filesystem) =
            swapfile::swapfile_management_support().unwrap_or((false, i18n("unknown")));
        let hiber = hibernation::check_hibernation();
        let maximum_file_gib = swapfile::maximum_swapfile_size_gib(managed.size_bytes);
        let resize_supported = filesystem_supported
            && !hiber.managed_swapfile_is_target
            && (managed.size_bytes > 0 || maximum_file_gib > 0);

        if let Some(icon) = imp.partition_icon.borrow().as_ref() {
            icon.set_icon_name(Some(if partitions.is_empty() {
                "drive-harddisk-symbolic"
            } else {
                "object-select-symbolic"
            }));
        }
        if let Some(row) = imp.partition_row.borrow().as_ref() {
            if partitions.is_empty() {
                row.set_subtitle(&i18n(
                    "No swap partition — a legacy swap file can be managed below",
                ));
            } else {
                let details = partitions
                    .iter()
                    .map(|item| {
                        format!(
                            "{} · {:.1} GiB",
                            item.path,
                            item.size_bytes as f64 / (1024.0 * 1024.0 * 1024.0)
                        )
                    })
                    .collect::<Vec<_>>()
                    .join(", ");
                row.set_subtitle(&i18n_fmt(
                    &i18n("{0} — installer-managed; size cannot be changed while the system is running"),
                    &[&details],
                ));
            }
        }

        if let Some(icon) = imp.status_icon.borrow().as_ref() {
            icon.set_icon_name(Some(if managed.active {
                "object-select-symbolic"
            } else {
                "drive-harddisk-symbolic"
            }));
        }
        if let Some(row) = imp.enable_row.borrow().as_ref() {
            row.set_active(managed.active);
            row.set_sensitive(managed.active || (filesystem_supported && managed.size_bytes > 0));
            if managed.active {
                let used_gb = managed.used_bytes as f64 / (1024.0 * 1024.0 * 1024.0);
                let used_str = if managed.used_bytes > 0 && used_gb < 0.01 {
                    "<0.01".to_string()
                } else if managed.used_bytes > 0 && used_gb < 0.1 {
                    format!("{:.2}", used_gb)
                } else {
                    format!("{:.1}", used_gb)
                };
                row.set_subtitle(&i18n_fmt(
                    &i18n("Active — {0} GiB used / {1} GiB total"),
                    &[
                        &used_str,
                        &format!(
                            "{:.1}",
                            managed.size_bytes as f64 / (1024.0 * 1024.0 * 1024.0)
                        ),
                    ],
                ));
            } else if managed.size_bytes > 0 && !filesystem_supported {
                row.set_subtitle(&i18n_fmt(
                    &i18n("Present but inactive — activation is disabled on {0}"),
                    &[&filesystem],
                ));
            } else if managed.size_bytes > 0 {
                row.set_subtitle(&i18n("Present but inactive"));
            } else if resize_supported {
                row.set_subtitle(&i18n("Not created — choose a size below to add one"));
            } else if filesystem_supported && maximum_file_gib == 0 {
                row.set_subtitle(&i18n("Not created — at least 20 GiB must remain free"));
            } else {
                row.set_subtitle(&i18n_fmt(
                    &i18n("Unavailable on {0}; the swap partition remains active"),
                    &[&filesystem],
                ));
            }
        }

        if let Some(bar) = imp.usage_bar.borrow().as_ref() {
            if aggregate.active && aggregate.size_bytes > 0 {
                let frac = aggregate.used_bytes as f64 / aggregate.size_bytes as f64;
                bar.set_fraction(
                    frac,
                    &ram_info::format_usage_pair(aggregate.used_bytes, aggregate.size_bytes),
                );
            } else {
                bar.set_fraction(0.0, &i18n("Inactive"));
            }
        }

        let file_gib = if managed.size_bytes == 0 {
            0
        } else {
            managed.size_bytes.div_ceil(1024 * 1024 * 1024)
        };
        if let Some(scale) = imp.size_scale.borrow().as_ref() {
            scale.adjustment().set_upper(maximum_file_gib as f64);
            scale.set_value(file_gib as f64);
            scale.set_sensitive(resize_supported);
        }
        if let Some(button) = imp.remove_file_btn.borrow().as_ref() {
            button.set_visible(!filesystem_supported && managed.size_bytes > 0 && !managed.active);
        }
        if let Some(row) = imp.size_row.borrow().as_ref() {
            row.set_sensitive(resize_supported);
            let subtitle = if hiber.managed_swapfile_is_target {
                i18n("Resize is locked because this file is the configured hibernation resume target")
            } else if resize_supported {
                i18n("Optional compatibility file; 0 GiB removes it and 20 GiB remains reserved for the system")
            } else if filesystem == "btrfs" {
                i18n("Disabled on Btrfs because a root-subvolume swap file would prevent Disk Snapshots Manager recovery points")
            } else {
                i18n_fmt(
                    &i18n("Swap file resizing is unsupported on {0}"),
                    &[&filesystem],
                )
            };
            row.set_subtitle(&subtitle);
        }
        *imp.orig_size.borrow_mut() = file_gib;

        // Hibernation readiness details
        if let Some(row) = imp.hibernation_row.borrow().as_ref() {
            let req_gb = hiber.required_size_bytes as f64 / (1024.0 * 1024.0 * 1024.0);
            let sub = if hiber.ready {
                let target = hiber
                    .resolved_target
                    .as_deref()
                    .or(hiber.configured_target.as_deref())
                    .unwrap_or("swap");
                i18n_fmt(
                    &i18n("Ready — resume target {0} ({1} GiB)"),
                    &[
                        &target,
                        &format!("{:.1}", hiber.target_size_bytes as f64 / (1024.0 * 1024.0 * 1024.0)),
                    ],
                )
            } else if !hiber.system_supports || hiber.disk_modes.is_empty() {
                i18n("Unsupported by firmware or kernel lockdown")
            } else if hiber.configured_target.is_none() {
                i18n_fmt(
                    &i18n("Not configured (optional — requires ≥ {0} GiB resume swap)"),
                    &[&format!("{:.1}", req_gb)],
                )
            } else if hiber.resolved_target.is_none() {
                i18n("Resume target missing")
            } else if !hiber.target_active {
                i18n("Resume target inactive")
            } else if hiber.target_size_bytes < hiber.required_size_bytes {
                i18n_fmt(
                    &i18n("Swap too small for hibernation (needs ≥ {0} GiB)"),
                    &[&format!("{:.1}", req_gb)],
                )
            } else {
                i18n("Not ready")
            };
            row.set_subtitle(&sub);
        }

        // Swappiness tuning
        let rec_sw = sysctl::recommended_swappiness();
        let has_zram = !zram::read_zram_devices().is_empty();
        if let Some(row) = imp.swappiness_row.borrow().as_ref() {
            let sw_subtitle = if has_zram {
                i18n_fmt(
                    &i18n("How aggressively the kernel swaps — with Zram active, set to {0} to prefer fast compressed RAM over disk cache (recommended: {0})"),
                    &[&rec_sw.to_string()],
                )
            } else {
                i18n_fmt(
                    &i18n("How aggressively the kernel swaps — lower = stay in RAM longer (recommended: {0})"),
                    &[&rec_sw.to_string()],
                )
            };
            row.set_subtitle(&sw_subtitle);
        }
        if let Ok(val) = sysctl::read_swappiness() {
            if let Some(s) = imp.swappiness_scale.borrow().as_ref() {
                s.set_value(val as f64);
            }
            if let Some(btn) = imp.swappiness_rec_btn.borrow().as_ref() {
                btn.set_visible(val != rec_sw);
            }
            *imp.orig_swap.borrow_mut() = val;
        }

        if let Some(r) = imp.apply_revealer.borrow().as_ref() {
            r.set_reveal_child(false);
        }
        *imp.refreshing.borrow_mut() = false;
    }
}

impl Default for SwapView {
    fn default() -> Self {
        Self::new()
    }
}
