use std::cell::RefCell;

use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;

use crate::i18n::{i18n, i18n_fmt};
use crate::progress_dialog;
use crate::swap::resource_protection::{
    self, ApplyAction, InstallOutcome, ResourcePatch, ResourceStatus, CUSTOM_PRIORITY_INDEX,
    MEMORY_MAX_MIB, MEMORY_MIN_MIB,
};
use crate::swap::sysctl;

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct MemoryProtectionView {
        pub loading: RefCell<bool>,
        pub busy: RefCell<bool>,
        pub updating: RefCell<bool>,
        pub reset_pending: RefCell<bool>,
        pub saved: RefCell<Option<ResourceStatus>>,
        pub saved_memory: RefCell<Option<u32>>,

        pub missing_box: RefCell<Option<gtk::Box>>,
        pub install_btn: RefCell<Option<gtk::Button>>,
        pub installed_box: RefCell<Option<gtk::Box>>,

        pub spinner: RefCell<Option<gtk::Spinner>>,
        pub status_icon: RefCell<Option<gtk::Image>>,
        pub enabled_row: RefCell<Option<adw::SwitchRow>>,
        pub personal_warning: RefCell<Option<gtk::Label>>,
        pub override_notice: RefCell<Option<gtk::Label>>,
        pub retry_btn: RefCell<Option<gtk::Button>>,

        pub expander: RefCell<Option<adw::ExpanderRow>>,
        pub memory_row: RefCell<Option<adw::ActionRow>>,
        pub memory_spin: RefCell<Option<gtk::SpinButton>>,
        pub custom_memory_btn: RefCell<Option<gtk::Button>>,
        pub priority_row: RefCell<Option<adw::ComboRow>>,
        pub reset_btn: RefCell<Option<gtk::Button>>,
        pub output_view: RefCell<Option<gtk::TextView>>,

        pub apply_revealer: RefCell<Option<gtk::Revealer>>,
        pub apply_btn: RefCell<Option<gtk::Button>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for MemoryProtectionView {
        const NAME: &'static str = "MemoryProtectionView";
        type Type = super::MemoryProtectionView;
        type ParentType = gtk::Box;
    }

    impl ObjectImpl for MemoryProtectionView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
        }
    }

    impl WidgetImpl for MemoryProtectionView {}
    impl BoxImpl for MemoryProtectionView {}
}

glib::wrapper! {
    pub struct MemoryProtectionView(ObjectSubclass<imp::MemoryProtectionView>)
        @extends gtk::Widget, gtk::Box,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget, gtk::Orientable;
}

impl MemoryProtectionView {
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
        clamp.set_child(Some(&inner));
        scroll.set_child(Some(&clamp));

        // Title + subtitle
        inner.append(
            &gtk::Label::builder()
                .label(&i18n("Memory Protection"))
                .css_classes(["title-1"])
                .halign(gtk::Align::Start)
                .build(),
        );
        inner.append(
            &gtk::Label::builder()
                .label(&i18n(
                    "Protect desktop responsiveness under load with cgroup memory reclaim protection and foreground priority — does not statically lock RAM",
                ))
                .css_classes(["caption"])
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .margin_start(2)
                .build(),
        );

        // Missing-component card (shown when anduinos-uresourced is not installed)
        let missing_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(16)
            .visible(false)
            .build();

        let missing_card = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(12)
            .css_classes(["card"])
            .build();
        let missing_inner = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(12)
            .margin_start(28)
            .margin_end(28)
            .margin_top(32)
            .margin_bottom(32)
            .halign(gtk::Align::Center)
            .build();

        missing_inner.append(
            &gtk::Image::builder()
                .icon_name("security-high-symbolic")
                .pixel_size(48)
                .halign(gtk::Align::Center)
                .css_classes(["dim-label"])
                .build(),
        );
        missing_inner.append(
            &gtk::Label::builder()
                .label(&i18n("Memory Protection is not installed"))
                .css_classes(["title-2"])
                .halign(gtk::Align::Center)
                .justify(gtk::Justification::Center)
                .wrap(true)
                .build(),
        );
        missing_inner.append(
            &gtk::Label::builder()
                .label(&i18n(
                    "The recommended anduinos-uresourced component is not installed on this system. Install it to enable desktop cgroup memory reclaim protection and foreground application priority.",
                ))
                .css_classes(["dim-label"])
                .halign(gtk::Align::Center)
                .justify(gtk::Justification::Center)
                .wrap(true)
                .max_width_chars(60)
                .build(),
        );

        let install_btn = gtk::Button::builder()
            .label(&i18n("Install Memory Protection"))
            .halign(gtk::Align::Center)
            .margin_top(8)
            .css_classes(["suggested-action", "pill"])
            .build();
        missing_inner.append(&install_btn);
        missing_card.append(&missing_inner);
        missing_box.append(&missing_card);
        inner.append(&missing_box);

        *imp.missing_box.borrow_mut() = Some(missing_box);
        *imp.install_btn.borrow_mut() = Some(install_btn);

        // Installed-component container
        let installed_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(16)
            .build();

        // Loading spinner
        let spinner = gtk::Spinner::builder()
            .halign(gtk::Align::Center)
            .visible(false)
            .build();
        installed_box.append(&spinner);
        *imp.spinner.borrow_mut() = Some(spinner);

        // Main toggle group
        let main_group = adw::PreferencesGroup::builder()
            .description(&i18n("Applies to all graphical users on this computer."))
            .build();

        let enabled_row = adw::SwitchRow::builder()
            .title(&i18n("Prioritize resources needed by the desktop (recommended)"))
            .subtitle(&i18n("Loading..."))
            .build();
        let status_icon = gtk::Image::builder()
            .icon_name("security-high-symbolic")
            .pixel_size(24)
            .build();
        enabled_row.add_prefix(&status_icon);
        main_group.add(&enabled_row);
        installed_box.append(&main_group);

        *imp.status_icon.borrow_mut() = Some(status_icon);
        *imp.enabled_row.borrow_mut() = Some(enabled_row);

        // Warnings & retry feedback
        let personal_warning = gtk::Label::builder()
            .label(&i18n(
                "Some personal application settings could not be read. You can still change the system settings.",
            ))
            .css_classes(["warning"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .xalign(0.0)
            .visible(false)
            .build();
        installed_box.append(&personal_warning);
        *imp.personal_warning.borrow_mut() = Some(personal_warning);

        let override_notice = gtk::Label::builder()
            .label(&i18n(
                "Some choices are overridden by administrator or personal configuration.",
            ))
            .css_classes(["dim-label"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .xalign(0.0)
            .visible(false)
            .build();
        installed_box.append(&override_notice);
        *imp.override_notice.borrow_mut() = Some(override_notice);

        let retry_btn = gtk::Button::builder()
            .label(&i18n("Retry"))
            .halign(gtk::Align::Start)
            .visible(false)
            .build();
        installed_box.append(&retry_btn);
        *imp.retry_btn.borrow_mut() = Some(retry_btn);

        // Advanced settings expander (matching SwapView)
        let adv_group = adw::PreferencesGroup::builder().build();
        let expander = adw::ExpanderRow::builder()
            .title(&i18n("Advanced settings"))
            .build();

        // Memory protection amount (32–4096 MiB or custom unchanged button)
        let memory_row = adw::ActionRow::builder()
            .title(&i18n("Desktop memory protection"))
            .subtitle(&i18n(
                "MiB; protection is capped by the shared memory budget, not reserved.",
            ))
            .build();
        let memory_spin =
            gtk::SpinButton::with_range(MEMORY_MIN_MIB as f64, MEMORY_MAX_MIB as f64, 1.0);
        memory_spin.set_valign(gtk::Align::Center);
        memory_spin.set_value(250.0);
        memory_row.add_suffix(&memory_spin);

        let custom_memory_btn = gtk::Button::builder()
            .valign(gtk::Align::Center)
            .visible(false)
            .build();
        memory_row.add_suffix(&custom_memory_btn);
        expander.add_row(&memory_row);

        // Foreground priority selector
        let normal = i18n("Normal");
        let recommended = i18n("Recommended");
        let higher = i18n("Higher");
        let custom = i18n("Custom (unchanged)");
        let priority_model = gtk::StringList::new(&[&normal, &recommended, &higher, &custom]);
        let priority_row = adw::ComboRow::builder()
            .title(&i18n("Foreground application priority"))
            .model(&priority_model)
            .build();
        expander.add_row(&priority_row);

        // Restore Recommended Settings row
        let reset_row = adw::ActionRow::builder()
            .title(&i18n("Restore Recommended Settings"))
            .build();
        let reset_btn = gtk::Button::builder()
            .label(&i18n("Restore Recommended Settings"))
            .valign(gtk::Align::Center)
            .build();
        reset_row.add_suffix(&reset_btn);
        expander.add_row(&reset_row);

        // Diagnostic / command output inside expander
        let output_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(8)
            .margin_start(12)
            .margin_end(12)
            .margin_top(12)
            .margin_bottom(12)
            .build();
        output_box.append(
            &gtk::Label::builder()
                .label(&i18n("Advanced Output"))
                .css_classes(["heading"])
                .halign(gtk::Align::Start)
                .build(),
        );
        let output_view = gtk::TextView::builder()
            .editable(false)
            .cursor_visible(false)
            .monospace(true)
            .wrap_mode(gtk::WrapMode::WordChar)
            .top_margin(8)
            .bottom_margin(8)
            .left_margin(8)
            .right_margin(8)
            .build();
        let output_scroll = gtk::ScrolledWindow::builder()
            .min_content_height(160)
            .hscrollbar_policy(gtk::PolicyType::Never)
            .child(&output_view)
            .build();
        output_scroll.add_css_class("card");
        output_box.append(&output_scroll);

        let output_row = gtk::ListBoxRow::builder()
            .activatable(false)
            .selectable(false)
            .child(&output_box)
            .build();
        expander.add_row(&output_row);

        adv_group.add(&expander);
        installed_box.append(&adv_group);

        *imp.expander.borrow_mut() = Some(expander);
        *imp.memory_row.borrow_mut() = Some(memory_row);
        *imp.memory_spin.borrow_mut() = Some(memory_spin);
        *imp.custom_memory_btn.borrow_mut() = Some(custom_memory_btn);
        *imp.priority_row.borrow_mut() = Some(priority_row);
        *imp.reset_btn.borrow_mut() = Some(reset_btn);
        *imp.output_view.borrow_mut() = Some(output_view);

        // Apply button revealer (matching SwapView)
        let revealer = gtk::Revealer::builder()
            .transition_type(gtk::RevealerTransitionType::SlideDown)
            .build();
        let apply_btn = gtk::Button::builder()
            .label(&i18n("Apply Settings"))
            .halign(gtk::Align::Center)
            .css_classes(["suggested-action", "pill"])
            .build();
        revealer.set_child(Some(&apply_btn));
        installed_box.append(&revealer);
        *imp.apply_revealer.borrow_mut() = Some(revealer);
        *imp.apply_btn.borrow_mut() = Some(apply_btn);

        inner.append(&installed_box);
        *imp.installed_box.borrow_mut() = Some(installed_box);

        self.append(&scroll);
        self.connect_signals();
        self.update_sensitivity();
    }

    fn connect_signals(&self) {
        let imp = self.imp();

        if let Some(sw) = imp.enabled_row.borrow().as_ref() {
            let weak = self.downgrade();
            sw.connect_notify_local(Some("active"), move |_, _| {
                if let Some(view) = weak.upgrade() {
                    if !*view.imp().updating.borrow() {
                        view.update_sensitivity();
                    }
                }
            });
        }

        if let Some(spin) = imp.memory_spin.borrow().as_ref() {
            let weak = self.downgrade();
            spin.connect_value_changed(move |_| {
                if let Some(view) = weak.upgrade() {
                    if !*view.imp().updating.borrow() {
                        view.update_sensitivity();
                    }
                }
            });
        }

        if let Some(btn) = imp.custom_memory_btn.borrow().as_ref() {
            let weak = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(view) = weak.upgrade() {
                    view.begin_edit_custom_memory();
                }
            });
        }

        if let Some(prio) = imp.priority_row.borrow().as_ref() {
            let weak = self.downgrade();
            prio.connect_notify_local(Some("selected"), move |_, _| {
                if let Some(view) = weak.upgrade() {
                    if !*view.imp().updating.borrow() {
                        view.update_sensitivity();
                    }
                }
            });
        }

        if let Some(btn) = imp.reset_btn.borrow().as_ref() {
            let weak = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(view) = weak.upgrade() {
                    view.stage_reset();
                }
            });
        }

        if let Some(btn) = imp.retry_btn.borrow().as_ref() {
            let weak = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(view) = weak.upgrade() {
                    view.load_status(None);
                }
            });
        }

        if let Some(btn) = imp.install_btn.borrow().as_ref() {
            let weak = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(view) = weak.upgrade() {
                    view.install_memory_protection();
                }
            });
        }

        if let Some(btn) = imp.apply_btn.borrow().as_ref() {
            let weak = self.downgrade();
            btn.connect_clicked(move |_| {
                if let Some(view) = weak.upgrade() {
                    view.apply_changes();
                }
            });
        }
    }

    pub fn show_missing_state(&self) {
        let imp = self.imp();
        *imp.loading.borrow_mut() = false;
        *imp.saved.borrow_mut() = None;
        *imp.reset_pending.borrow_mut() = false;
        if let Some(sp) = imp.spinner.borrow().as_ref() {
            sp.stop();
            sp.set_visible(false);
        }
        if let Some(installed) = imp.installed_box.borrow().as_ref() {
            installed.set_visible(false);
        }
        if let Some(missing) = imp.missing_box.borrow().as_ref() {
            missing.set_visible(true);
        }
        if let Some(btn) = imp.install_btn.borrow().as_ref() {
            btn.set_sensitive(!*imp.busy.borrow());
        }
    }

    pub fn show_installed_state(&self) {
        let imp = self.imp();
        if let Some(missing) = imp.missing_box.borrow().as_ref() {
            missing.set_visible(false);
        }
        if let Some(installed) = imp.installed_box.borrow().as_ref() {
            installed.set_visible(true);
        }
    }

    pub fn refresh_data(&self) {
        if *self.imp().busy.borrow() {
            return;
        }
        if !resource_protection::is_available() {
            self.show_missing_state();
            return;
        }
        self.show_installed_state();
        self.load_status(None);
    }

    fn install_memory_protection(&self) {
        let imp = self.imp();
        if *imp.busy.borrow() {
            return;
        }
        *imp.busy.borrow_mut() = true;
        if let Some(btn) = imp.install_btn.borrow().as_ref() {
            btn.set_sensitive(false);
        }

        let parent = self.root().and_then(|r| r.downcast::<gtk::Window>().ok());
        let receiver = resource_protection::start_install_memory_protection();
        let weak_finished = self.downgrade();
        let weak_closed = self.downgrade();

        progress_dialog::run_streaming_install_dialog(
            parent.as_ref(),
            &i18n("Install Memory Protection"),
            &i18n("Installing Memory Protection…"),
            i18n("Memory Protection installed."),
            receiver,
            move |outcome| {
                if let Some(view) = weak_finished.upgrade() {
                    if matches!(outcome, InstallOutcome::Succeeded) {
                        view.show_installed_state();
                        view.load_status(Some(i18n("Memory Protection installed.")));
                    }
                }
            },
            move || {
                if let Some(view) = weak_closed.upgrade() {
                    *view.imp().busy.borrow_mut() = false;
                    if resource_protection::is_available() {
                        view.show_installed_state();
                        if view.imp().saved.borrow().is_none() && !*view.imp().loading.borrow() {
                            view.load_status(None);
                        } else {
                            view.update_sensitivity();
                        }
                    } else {
                        view.show_missing_state();
                    }
                }
            },
        );
    }

    fn current_patch_for(&self, saved: &ResourceStatus) -> ResourcePatch {
        let imp = self.imp();
        let enabled = imp
            .enabled_row
            .borrow()
            .as_ref()
            .map(|r| r.is_active())
            .unwrap_or(saved.values.enabled);
        let memory = imp
            .memory_spin
            .borrow()
            .as_ref()
            .map(|s| {
                s.value_as_int()
                    .clamp(MEMORY_MIN_MIB as i32, MEMORY_MAX_MIB as i32) as u32
            })
            .unwrap_or(250);
        let priority = imp
            .priority_row
            .borrow()
            .as_ref()
            .map(|p| p.selected())
            .unwrap_or(CUSTOM_PRIORITY_INDEX);
        resource_protection::compute_patch(
            &saved.values,
            *imp.saved_memory.borrow(),
            enabled,
            memory,
            priority,
        )
    }

    fn begin_edit_custom_memory(&self) {
        let imp = self.imp();
        if let Some(btn) = imp.custom_memory_btn.borrow().as_ref() {
            btn.set_visible(false);
        }
        if let Some(spin) = imp.memory_spin.borrow().as_ref() {
            spin.set_visible(true);
            spin.grab_focus();
        }
        *imp.saved_memory.borrow_mut() = None;
        self.update_sensitivity();
    }

    fn stage_reset(&self) {
        let imp = self.imp();
        *imp.reset_pending.borrow_mut() = true;
        if let Some(row) = imp.enabled_row.borrow().as_ref() {
            row.set_subtitle(&i18n("Restore Recommended Settings"));
        }
        self.update_sensitivity();
    }

    fn update_sensitivity(&self) {
        let imp = self.imp();
        let loading = *imp.loading.borrow();
        let busy = *imp.busy.borrow();
        let reset_pending = *imp.reset_pending.borrow();
        let saved_ref = imp.saved.borrow();
        let readable = saved_ref.is_some() && !loading;
        let usable = readable && !busy;
        let enabled_active = imp
            .enabled_row
            .borrow()
            .as_ref()
            .map(|r| r.is_active())
            .unwrap_or(false);

        if let Some(row) = imp.enabled_row.borrow().as_ref() {
            row.set_sensitive(usable && !reset_pending);
        }
        if let Some(row) = imp.memory_row.borrow().as_ref() {
            row.set_sensitive(usable && enabled_active && !reset_pending);
        }
        if let Some(row) = imp.priority_row.borrow().as_ref() {
            row.set_sensitive(usable && enabled_active && !reset_pending);
        }
        if let Some(btn) = imp.reset_btn.borrow().as_ref() {
            let can_reset = saved_ref.as_ref().map(|s| s.can_reset).unwrap_or(false);
            btn.set_sensitive(usable && can_reset && !reset_pending);
        }
        if let Some(btn) = imp.retry_btn.borrow().as_ref() {
            btn.set_sensitive(!busy && !loading);
        }

        let can_apply = if usable {
            saved_ref.as_ref().is_some_and(|status| {
                let patch = self.current_patch_for(status);
                resource_protection::decide_apply_action(status, reset_pending, patch).is_some()
            })
        } else {
            false
        };

        if let Some(btn) = imp.apply_btn.borrow().as_ref() {
            btn.set_sensitive(can_apply);
        }
        if let Some(rev) = imp.apply_revealer.borrow().as_ref() {
            rev.set_reveal_child(can_apply);
        }
    }

    fn append_output(&self, text: &str) {
        if text.is_empty() {
            return;
        }
        if let Some(view) = self.imp().output_view.borrow().as_ref() {
            let buf = view.buffer();
            let mut end = buf.end_iter();
            buf.insert(&mut end, text);
            if !text.ends_with('\n') {
                buf.insert(&mut end, "\n");
            }
        }
    }

    fn set_status_style(&self, css_class: &str) {
        if let Some(icon) = self.imp().status_icon.borrow().as_ref() {
            for cls in ["success", "warning", "error", "dim-label"] {
                icon.remove_css_class(cls);
            }
            if !css_class.is_empty() {
                icon.add_css_class(css_class);
            }
        }
    }

    fn load_status(&self, message: Option<String>) {
        let imp = self.imp();
        *imp.loading.borrow_mut() = true;
        if let Some(btn) = imp.retry_btn.borrow().as_ref() {
            btn.set_visible(false);
        }
        if let Some(sp) = imp.spinner.borrow().as_ref() {
            sp.set_visible(true);
            sp.start();
        }
        self.update_sensitivity();

        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let res = tokio::task::spawn_blocking(resource_protection::read_status).await;
            let Some(view) = weak.upgrade() else {
                return;
            };
            match res {
                Ok(Ok(status)) => view.on_loaded(status, message),
                Ok(Err(err)) => view.on_load_failed(err),
                Err(err) => view.on_load_failed(err.to_string()),
            }
        });
    }

    fn on_load_failed(&self, error: String) {
        self.show_installed_state();
        let imp = self.imp();
        *imp.loading.borrow_mut() = false;
        *imp.saved.borrow_mut() = None;
        *imp.reset_pending.borrow_mut() = false;
        if let Some(sp) = imp.spinner.borrow().as_ref() {
            sp.stop();
            sp.set_visible(false);
        }
        if let Some(btn) = imp.retry_btn.borrow().as_ref() {
            btn.set_visible(true);
        }
        if let Some(warn) = imp.personal_warning.borrow().as_ref() {
            warn.set_visible(false);
        }
        if let Some(notice) = imp.override_notice.borrow().as_ref() {
            notice.set_visible(false);
        }
        if let Some(row) = imp.enabled_row.borrow().as_ref() {
            row.set_subtitle(&i18n_fmt(
                &i18n("Could not read resource settings: {0}"),
                &[&error],
            ));
        }
        self.set_status_style("error");
        self.append_output(&error);
        self.update_sensitivity();
    }

    fn on_loaded(&self, status: ResourceStatus, message: Option<String>) {
        self.show_installed_state();
        let imp = self.imp();
        *imp.loading.borrow_mut() = false;
        *imp.reset_pending.borrow_mut() = false;
        *imp.updating.borrow_mut() = true;

        if let Some(sp) = imp.spinner.borrow().as_ref() {
            sp.stop();
            sp.set_visible(false);
        }

        let total_ram = sysctl::read_total_ram().unwrap_or(0);
        let parsed_mib = resource_protection::parse_memory_to_mib(&status.values.memory, total_ram);
        let (is_custom, spin_val) = match parsed_mib {
            Some(mib) => (
                resource_protection::is_custom_memory_mib(mib),
                resource_protection::clamp_memory_mib(mib),
            ),
            None => (true, 250),
        };

        if let Some(row) = imp.enabled_row.borrow().as_ref() {
            row.set_active(status.values.enabled);
        }
        if let Some(spin) = imp.memory_spin.borrow().as_ref() {
            spin.set_visible(!is_custom);
            spin.set_value(spin_val as f64);
        }
        if let Some(btn) = imp.custom_memory_btn.borrow().as_ref() {
            let label = format!(
                "{} · {}  ✎",
                i18n("Custom (unchanged)"),
                status.values.memory
            );
            btn.set_label(&label);
            btn.set_visible(is_custom);
        }
        *imp.saved_memory.borrow_mut() = Some(spin_val);

        if let Some(prio) = imp.priority_row.borrow().as_ref() {
            let idx = resource_protection::priority_index(
                status.values.cpu_weight,
                status.values.io_weight,
            );
            prio.set_selected(idx);
        }

        if let Some(warn) = imp.personal_warning.borrow().as_ref() {
            warn.set_visible(!status.personal_errors.is_empty());
        }
        if let Some(notice) = imp.override_notice.borrow().as_ref() {
            notice.set_visible(status.overridden);
        }

        let unhealthy = resource_protection::services_unhealthy(&status);
        let (subtitle, style) = if let Some(msg) = message {
            (
                msg,
                if unhealthy {
                    "warning"
                } else if status.values.enabled {
                    "success"
                } else {
                    "dim-label"
                },
            )
        } else if unhealthy {
            (
                i18n("The resource services do not match the saved setting."),
                "warning",
            )
        } else if status.values.enabled {
            (i18n("Desktop resource priority is enabled."), "success")
        } else {
            (i18n("Desktop resource priority is disabled."), "dim-label")
        };

        if let Some(row) = imp.enabled_row.borrow().as_ref() {
            row.set_subtitle(&subtitle);
        }
        self.set_status_style(style);

        let diag = resource_protection::format_diagnostics(&status);
        self.append_output(&diag);

        *imp.saved.borrow_mut() = Some(status);
        *imp.updating.borrow_mut() = false;
        self.update_sensitivity();
    }

    fn apply_changes(&self) {
        let imp = self.imp();
        if *imp.busy.borrow() {
            return;
        }
        let action: Option<ApplyAction> = {
            let saved_ref = imp.saved.borrow();
            saved_ref.as_ref().and_then(|status| {
                let reset_pending = *imp.reset_pending.borrow();
                let patch = self.current_patch_for(status);
                resource_protection::decide_apply_action(status, reset_pending, patch)
            })
        };
        let Some(action) = action else {
            return;
        };

        *imp.busy.borrow_mut() = true;
        if let Some(row) = imp.enabled_row.borrow().as_ref() {
            row.set_subtitle(&i18n("Applying…"));
        }
        self.update_sensitivity();

        let weak = self.downgrade();
        let parent = self.root().and_then(|r| r.downcast::<gtk::Window>().ok());
        glib::spawn_future_local(async move {
            let result = if let Some(win) = parent {
                progress_dialog::run_with_progress(&win, &i18n("Applying…"), move || {
                    resource_protection::apply_action(&action)
                })
                .await
            } else {
                tokio::task::spawn_blocking(move || resource_protection::apply_action(&action))
                    .await
                    .map_err(|e| e.to_string())
                    .and_then(|r| r)
            };

            let Some(view) = weak.upgrade() else {
                return;
            };
            *view.imp().busy.borrow_mut() = false;
            match result {
                Ok(out) => {
                    view.append_output(&out);
                    view.load_status(Some(i18n("Resource settings applied.")));
                }
                Err(err) => {
                    if let Some(exp) = view.imp().expander.borrow().as_ref() {
                        exp.set_expanded(true);
                    }
                    view.append_output(&err);
                    let msg = i18n_fmt(&i18n("Could not apply settings: {0}"), &[&err]);
                    view.load_status(Some(msg));
                }
            }
        });
    }
}

impl Default for MemoryProtectionView {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::swap::resource_protection::{ResourceSources, ResourceValues};

    fn sample_status() -> ResourceStatus {
        ResourceStatus {
            values: ResourceValues {
                enabled: true,
                memory: "250M".to_string(),
                cpu_weight: 300,
                io_weight: 300,
            },
            personal: ResourceValues {
                enabled: true,
                memory: "250M".to_string(),
                cpu_weight: 300,
                io_weight: 300,
            },
            personal_errors: vec![],
            sources: ResourceSources {
                system: "/etc/uresourced.conf".to_string(),
                applications: "/etc/uresourced.conf".to_string(),
            },
            overridden: false,
            system_active: true,
            user_active: true,
            can_reset: true,
        }
    }

    #[test]
    #[ignore = "requires a graphical display; run with apkg test --profile gui"]
    fn memory_protection_view_preserves_custom_values_and_state_invariants() {
        adw::init().expect("libadwaita should initialize in headless GUI test");
        let view = MemoryProtectionView::new();
        let imp = view.imp();

        // 1. Healthy loaded state -> apply hidden/insensitive
        let status = sample_status();
        view.on_loaded(status.clone(), None);
        assert!(imp.enabled_row.borrow().as_ref().unwrap().is_active());
        assert!(!imp.apply_btn.borrow().as_ref().unwrap().is_sensitive());
        assert!(!imp.apply_revealer.borrow().as_ref().unwrap().reveals_child());

        // 2. Toggling switch disables tuning rows and reveals Apply
        imp.enabled_row.borrow().as_ref().unwrap().set_active(false);
        assert!(imp.apply_btn.borrow().as_ref().unwrap().is_sensitive());
        assert!(imp.apply_revealer.borrow().as_ref().unwrap().reveals_child());
        assert!(!imp.memory_row.borrow().as_ref().unwrap().is_sensitive());
        assert!(!imp.priority_row.borrow().as_ref().unwrap().is_sensitive());

        // 3. Custom memory + custom priority remain untouched when toggling switch
        let mut custom = sample_status();
        custom.values.memory = "8192M".to_string();
        custom.values.cpu_weight = 711;
        custom.values.io_weight = 912;
        view.on_loaded(custom.clone(), None);
        assert!(imp.custom_memory_btn.borrow().as_ref().unwrap().is_visible());
        assert!(!imp.memory_spin.borrow().as_ref().unwrap().is_visible());
        assert_eq!(
            imp.priority_row.borrow().as_ref().unwrap().selected(),
            CUSTOM_PRIORITY_INDEX
        );
        imp.enabled_row.borrow().as_ref().unwrap().set_active(false);
        assert_eq!(
            view.current_patch_for(&custom),
            ResourcePatch {
                enabled: Some(false),
                memory_mib: None,
                priority: None,
            }
        );

        // 4. Clicking custom memory button exposes clamped SpinButton and marks memory_mib dirty
        view.begin_edit_custom_memory();
        assert!(!imp.custom_memory_btn.borrow().as_ref().unwrap().is_visible());
        assert!(imp.memory_spin.borrow().as_ref().unwrap().is_visible());
        assert_eq!(
            view.current_patch_for(&custom).memory_mib,
            Some(MEMORY_MAX_MIB)
        );

        // 5. Personal errors show warning while keeping machine controls usable
        let mut with_err = sample_status();
        with_err.personal_errors = vec!["Invalid ActiveCPUWeight".to_string()];
        view.on_loaded(with_err, None);
        assert!(imp.personal_warning.borrow().as_ref().unwrap().is_visible());
        assert!(imp.enabled_row.borrow().as_ref().unwrap().is_sensitive());

        // 6. Stage reset locks controls and enables Apply
        view.stage_reset();
        assert!(!imp.enabled_row.borrow().as_ref().unwrap().is_sensitive());
        assert!(imp.apply_btn.borrow().as_ref().unwrap().is_sensitive());

        // 7. Failed load disables controls & Apply, reveals Retry
        view.on_load_failed("Invalid administrator configuration".to_string());
        assert!(!imp.enabled_row.borrow().as_ref().unwrap().is_sensitive());
        assert!(!imp.apply_btn.borrow().as_ref().unwrap().is_sensitive());
        assert!(imp.retry_btn.borrow().as_ref().unwrap().is_visible());

        // 8. Service mismatch keeps Apply enabled for reconciliation
        let mut mismatched = sample_status();
        mismatched.values.enabled = false;
        view.on_loaded(mismatched, None);
        assert!(imp.apply_btn.borrow().as_ref().unwrap().is_sensitive());

        // 9. Missing component state hides controls and reveals Install card
        view.show_missing_state();
        assert!(imp.missing_box.borrow().as_ref().unwrap().is_visible());
        assert!(!imp.installed_box.borrow().as_ref().unwrap().is_visible());
        assert!(imp.install_btn.borrow().as_ref().unwrap().is_sensitive());

        // 10. Transitioning back to installed state restores controls cleanly
        view.on_loaded(sample_status(), Some("Memory Protection installed.".to_string()));
        assert!(!imp.missing_box.borrow().as_ref().unwrap().is_visible());
        assert!(imp.installed_box.borrow().as_ref().unwrap().is_visible());
        assert!(imp.enabled_row.borrow().as_ref().unwrap().is_active());

        // 11. Streaming install dialog invariants (collapsed while running, auto-expanded on error)
        let dialog = progress_dialog::StreamingInstallDialog::new(
            None,
            "Install Memory Protection",
            "Installing Memory Protection…",
        );
        assert!(dialog.is_running());
        assert!(!dialog.close_button.is_sensitive());
        assert!(!dialog.advanced_expander.is_expanded());
        dialog.append_output("Reading package lists...\n");
        let buf = dialog.output_view.buffer();
        let text = buf.text(&buf.start_iter(), &buf.end_iter(), true);
        assert!(text.contains("Reading package lists..."));

        dialog.finish(
            &InstallOutcome::Failed("E: Unable to locate package".to_string()),
            "Memory Protection installed.",
        );
        assert!(!dialog.is_running());
        assert!(dialog.close_button.is_sensitive());
        assert!(dialog.advanced_expander.is_expanded());
        assert_eq!(dialog.progress_bar.fraction(), 0.0);
        let text_after = buf.text(&buf.start_iter(), &buf.end_iter(), true);
        assert!(text_after.contains("E: Unable to locate package"));
        dialog.window.close();

        // 12. Successful dialog keeps expander collapsed and sets progress to 1.0
        let ok_dialog = progress_dialog::StreamingInstallDialog::new(
            None,
            "Install Memory Protection",
            "Installing Memory Protection…",
        );
        ok_dialog.finish(&InstallOutcome::Succeeded, "Memory Protection installed.");
        assert!(!ok_dialog.is_running());
        assert!(ok_dialog.close_button.is_sensitive());
        assert!(!ok_dialog.advanced_expander.is_expanded());
        assert_eq!(ok_dialog.progress_bar.fraction(), 1.0);
        ok_dialog.window.close();

        // 13. Main window sidebar visibility matches resource_protection::should_show_tab()
        let app = crate::application::SwapcontrolApplication::new();
        let _ = app.register(None::<&gtk::gio::Cancellable>);
        let main_win = crate::window::SwapcontrolWindow::new(&app);
        let sidebar = main_win.imp().sidebar_list.borrow();
        let sidebar = sidebar.as_ref().expect("sidebar list");
        let mut found_row = false;
        let mut idx = 0;
        while let Some(row) = sidebar.row_at_index(idx) {
            if row.widget_name().as_str() == "memory-protection" {
                found_row = true;
                break;
            }
            idx += 1;
        }
        let expected_tab = resource_protection::should_show_tab();
        assert_eq!(
            found_row, expected_tab,
            "Memory Protection sidebar row presence must match should_show_tab()"
        );
        assert_eq!(
            main_win.imp().memory_protection_view.borrow().is_some(),
            expected_tab,
            "MemoryProtectionView mount state must match should_show_tab()"
        );
        main_win.close();
    }
}
