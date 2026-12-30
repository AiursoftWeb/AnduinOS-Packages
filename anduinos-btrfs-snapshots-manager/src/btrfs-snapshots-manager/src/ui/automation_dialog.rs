use std::cell::{Cell, RefCell};
use std::rc::Rc;

use adw::prelude::*;
use gtk::{gio, glib};
use libadwaita as adw;
use snapshots_manager_common::{
    AutomationConfig, DEFAULT_MINIMUM_FREE_SPACE_GIB, MAXIMUM_MINIMUM_FREE_SPACE_GIB,
    RetentionPolicy,
};

use crate::dbus_client::SnapshotsManagerHelperClient;
use crate::i18n::tr;

use super::SnapshotScope;

#[derive(Clone)]
struct AutomationWidgets {
    parent: glib::WeakRef<adw::ApplicationWindow>,
    toasts: glib::WeakRef<adw::ToastOverlay>,
    system_btn: gtk::ToggleButton,
    home_btn: gtk::ToggleButton,
    schedule_group: adw::PreferencesGroup,
    enabled: adw::SwitchRow,
    interval: adw::SpinRow,
    cleanup: adw::SwitchRow,
    all: adw::SpinRow,
    daily: adw::SpinRow,
    weekly: adw::SpinRow,
    monthly: adw::SpinRow,
    yearly: adw::SwitchRow,
    apt_before: adw::SwitchRow,
    apt_after: adw::SwitchRow,
    minimum_free_space: adw::SpinRow,
    low_space_revealer: gtk::Revealer,
    low_space_box: gtk::Box,
    low_space_subtitle: gtk::Label,
    low_space_manage_btn: gtk::Button,
    low_space_scope: Rc<Cell<SnapshotScope>>,
    save: gtk::Button,
    active_scope: Rc<Cell<SnapshotScope>>,
    syncing: Rc<Cell<bool>>,
    draft: Rc<RefCell<Option<AutomationConfig>>>,
}

#[derive(Clone)]
pub struct AutomationPage {
    root: gtk::ScrolledWindow,
    widgets: AutomationWidgets,
}

impl AutomationPage {
    pub fn new(parent: &adw::ApplicationWindow, toasts: &adw::ToastOverlay) -> Self {
        let scrolled = gtk::ScrolledWindow::new();
        scrolled.set_overlay_scrolling(true);
        scrolled.set_hscrollbar_policy(gtk::PolicyType::Never);
        scrolled.set_vscrollbar_policy(gtk::PolicyType::Automatic);
        scrolled.set_vexpand(true);

        let container = gtk::Box::new(gtk::Orientation::Vertical, 22);
        container.set_margin_top(18);
        container.set_margin_bottom(28);
        container.set_margin_start(24);
        container.set_margin_end(24);

        let scope_bar = gtk::Box::new(gtk::Orientation::Horizontal, 4);
        scope_bar.add_css_class("bsm-segment");
        scope_bar.set_halign(gtk::Align::Start);

        let system_btn = gtk::ToggleButton::with_label(&tr("System Snapshots"));
        system_btn.set_active(true);
        let home_btn = gtk::ToggleButton::with_label(&tr("User Data"));
        home_btn.set_group(Some(&system_btn));
        scope_bar.append(&system_btn);
        scope_bar.append(&home_btn);
        container.append(&scope_bar);

        // Above-the-fold low-space alert strip with quick jumps to Disk Info & Snapshots
        let low_space_box = gtk::Box::new(gtk::Orientation::Horizontal, 12);
        low_space_box.add_css_class("bsm-status-strip");
        low_space_box.add_css_class("bsm-status-strip-warn");
        let low_space_leading = gtk::Box::new(gtk::Orientation::Horizontal, 10);
        low_space_leading.set_hexpand(true);
        low_space_leading.set_valign(gtk::Align::Center);
        let low_space_icon = gtk::Image::from_icon_name("dialog-warning-symbolic");
        low_space_icon.set_pixel_size(18);
        low_space_icon.add_css_class("bsm-status-warn");
        low_space_icon.set_valign(gtk::Align::Center);
        let low_space_text = gtk::Box::new(gtk::Orientation::Vertical, 2);
        low_space_text.set_valign(gtk::Align::Center);
        let low_space_title = gtk::Label::new(Some(&tr("Automatic snapshots paused")));
        low_space_title.add_css_class("heading");
        low_space_title.set_halign(gtk::Align::Start);
        low_space_title.set_wrap(true);
        let low_space_subtitle = gtk::Label::new(None);
        low_space_subtitle.add_css_class("caption");
        low_space_subtitle.add_css_class("dim-label");
        low_space_subtitle.set_halign(gtk::Align::Start);
        low_space_subtitle.set_wrap(true);
        low_space_text.append(&low_space_title);
        low_space_text.append(&low_space_subtitle);
        low_space_leading.append(&low_space_icon);
        low_space_leading.append(&low_space_text);
        low_space_box.append(&low_space_leading);

        let low_space_actions = gtk::Box::new(gtk::Orientation::Horizontal, 6);
        low_space_actions.set_valign(gtk::Align::Center);
        let low_space_disk_btn = gtk::Button::with_label(&tr("Disk Info"));
        low_space_disk_btn.add_css_class("bsm-btn-secondary");
        low_space_disk_btn.add_css_class("bsm-row-action-btn");
        let low_space_manage_btn = gtk::Button::with_label(&tr("System Snapshots"));
        low_space_manage_btn.add_css_class("bsm-btn-secondary");
        low_space_manage_btn.add_css_class("bsm-row-action-btn");
        low_space_actions.append(&low_space_disk_btn);
        low_space_actions.append(&low_space_manage_btn);
        low_space_box.append(&low_space_actions);

        let low_space_revealer = gtk::Revealer::new();
        low_space_revealer.set_transition_type(gtk::RevealerTransitionType::SlideDown);
        low_space_revealer.set_reveal_child(false);
        low_space_revealer.set_child(Some(&low_space_box));
        container.append(&low_space_revealer);

        let weak_parent_for_disk = parent.downgrade();
        low_space_disk_btn.connect_clicked(move |_| {
            if let Some(window) = weak_parent_for_disk.upgrade() {
                let _ = gtk::prelude::WidgetExt::activate_action(
                    window.upcast_ref::<gtk::Widget>(),
                    "win.open-disk",
                    None,
                );
            }
        });
        let low_space_scope = Rc::new(Cell::new(SnapshotScope::System));
        let weak_parent_for_snaps = parent.downgrade();
        let scope_for_manage = low_space_scope.clone();
        low_space_manage_btn.connect_clicked(move |_| {
            if let Some(window) = weak_parent_for_snaps.upgrade() {
                let target = match scope_for_manage.get() {
                    SnapshotScope::System => "system",
                    SnapshotScope::Home => "home",
                };
                let _ = gtk::prelude::WidgetExt::activate_action(
                    window.upcast_ref::<gtk::Widget>(),
                    "win.open-snapshots",
                    Some(&target.to_variant()),
                );
            }
        });

        let schedule_group = adw::PreferencesGroup::new();
        schedule_group.set_title(&tr("Automatic System Snapshots"));
        let enabled = adw::SwitchRow::new();
        enabled.set_title(&tr("Automatic snapshots"));
        enabled.set_subtitle(&tr("Create snapshots on a schedule."));
        let interval = spin_row(&tr("Take a snapshot every"), &tr("Hours"), 1, 24);
        let cleanup = adw::SwitchRow::new();
        cleanup.set_title(&tr("Automatic cleanup"));
        cleanup.set_subtitle(&tr(
            "Older snapshots are kept less frequently to save disk space.",
        ));
        schedule_group.add(&enabled);
        schedule_group.add(&interval);
        schedule_group.add(&cleanup);
        enabled
            .bind_property("active", &interval, "visible")
            .sync_create()
            .build();

        let retention = adw::ExpanderRow::new();
        retention.set_title(&tr("Advanced retention settings"));
        retention.set_subtitle(&tr("See exactly how older snapshots are kept"));
        let all = spin_row(&tr("Keep all snapshots for"), &tr("Hours"), 1, 168);
        let daily = spin_row(&tr("Then keep one per day for"), &tr("Days"), 1, 90);
        let weekly = spin_row(&tr("Then keep one per week for"), &tr("Days"), 7, 365);
        let monthly = spin_row(&tr("Then keep one per month for"), &tr("Days"), 30, 3650);
        retention.add_row(&all);
        retention.add_row(&daily);
        retention.add_row(&weekly);
        retention.add_row(&monthly);
        let yearly = adw::SwitchRow::new();
        yearly.set_title(&tr("Then keep one per year"));
        yearly.set_subtitle(&tr("Forever"));
        retention.add_row(&yearly);
        schedule_group.add(&retention);
        container.append(&schedule_group);
        cleanup
            .bind_property("active", &retention, "visible")
            .sync_create()
            .build();

        let packages = adw::PreferencesGroup::new();
        packages.set_title(&tr("Package Changes"));
        let apt_before = adw::SwitchRow::new();
        apt_before.set_title(&tr("Create a system snapshot before changes"));
        let apt_after = adw::SwitchRow::new();
        apt_after.set_title(&tr("Create a system snapshot after successful changes"));
        packages.add(&apt_before);
        packages.add(&apt_after);
        container.append(&packages);

        let disk_space = adw::PreferencesGroup::new();
        disk_space.set_title(&tr("Disk Space Protection"));
        let minimum_free_space = spin_row(
            &tr("Minimum free space"),
            &tr("GiB"),
            0,
            MAXIMUM_MINIMUM_FREE_SPACE_GIB,
        );
        minimum_free_space.set_value(f64::from(DEFAULT_MINIMUM_FREE_SPACE_GIB));
        minimum_free_space.set_subtitle(&tr(
            "Applies to both System and Home automatic snapshots. Set to 0 to disable.",
        ));
        minimum_free_space.add_suffix(&gtk::Label::new(Some(&tr("GiB"))));
        disk_space.add(&minimum_free_space);
        container.append(&disk_space);

        let save = gtk::Button::with_label(&tr("Save Settings"));
        save.add_css_class("suggested-action");
        save.add_css_class("bsm-pill-btn");
        save.set_halign(gtk::Align::End);
        save.set_sensitive(false);
        container.append(&save);

        let clamp = adw::Clamp::new();
        clamp.set_maximum_size(1000);
        clamp.set_tightening_threshold(1000);
        clamp.set_child(Some(&container));
        scrolled.set_child(Some(&clamp));

        let widgets = AutomationWidgets {
            parent: parent.downgrade(),
            toasts: toasts.downgrade(),
            system_btn,
            home_btn,
            schedule_group,
            enabled,
            interval,
            cleanup,
            all,
            daily,
            weekly,
            monthly,
            yearly,
            apt_before,
            apt_after,
            minimum_free_space,
            low_space_revealer,
            low_space_box,
            low_space_subtitle,
            low_space_manage_btn,
            low_space_scope,
            save,
            active_scope: Rc::new(Cell::new(SnapshotScope::System)),
            syncing: Rc::new(Cell::new(false)),
            draft: Rc::new(RefCell::new(None)),
        };

        set_controls_sensitive(&widgets, false);
        connect_scope_switch(&widgets);
        connect_save(&widgets);

        Self {
            root: scrolled,
            widgets,
        }
    }

    pub fn widget(&self) -> &gtk::Widget {
        self.root.upcast_ref()
    }

    pub fn add_compact_setters(&self, breakpoint: &adw::Breakpoint) {
        breakpoint.add_setter(
            &self.widgets.low_space_box,
            "orientation",
            Some(&gtk::Orientation::Vertical.to_value()),
        );
    }

    pub fn select_scope(&self, scope: SnapshotScope) {
        match scope {
            SnapshotScope::System => self.widgets.system_btn.set_active(true),
            SnapshotScope::Home => self.widgets.home_btn.set_active(true),
        }
    }

    pub fn refresh(&self) {
        set_controls_sensitive(&self.widgets, false);
        let widgets = self.widgets.clone();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(|| {
                SnapshotsManagerHelperClient::new().and_then(|client| {
                    Ok((
                        client.get_automation_config()?,
                        client.get_automatic_space_status()?,
                        client.get_apt_snapshot_policy()?,
                    ))
                })
            })
            .await
            .map_err(|_| anyhow::anyhow!("The settings query stopped unexpectedly"))
            .and_then(|result| result);

            if widgets.parent.upgrade().is_none() {
                return;
            }
            match result {
                Ok((config, (system_paused, home_paused), (apt_before, apt_after))) => {
                    widgets.syncing.set(true);
                    widgets.apt_before.set_active(apt_before);
                    widgets.apt_after.set_active(apt_after);
                    widgets
                        .minimum_free_space
                        .set_value(f64::from(config.minimum_free_space_gib));
                    *widgets.draft.borrow_mut() = Some(config);
                    widgets.syncing.set(false);
                    apply_scope_to_controls(&widgets, widgets.active_scope.get());

                    let paused_target = match (system_paused, home_paused) {
                        (true, true) => Some((
                            tr("System and Home snapshots are waiting for more free space."),
                            widgets.active_scope.get(),
                        )),
                        (true, false) => Some((
                            tr("System snapshots are waiting for more free space."),
                            SnapshotScope::System,
                        )),
                        (false, true) => Some((
                            tr("Home snapshots are waiting for more free space."),
                            SnapshotScope::Home,
                        )),
                        (false, false) => None,
                    };
                    if let Some((description, scope)) = paused_target {
                        widgets.low_space_scope.set(scope);
                        widgets.low_space_manage_btn.set_label(&match scope {
                            SnapshotScope::System => tr("System Snapshots"),
                            SnapshotScope::Home => tr("User Data"),
                        });
                        widgets.low_space_subtitle.set_label(&description);
                        widgets.low_space_revealer.set_reveal_child(true);
                    } else {
                        widgets.low_space_revealer.set_reveal_child(false);
                    }
                    set_controls_sensitive(&widgets, true);
                }
                Err(problem) => {
                    log::warn!("Could not load automatic snapshot settings: {problem}");
                }
            }
        });
    }
}

fn connect_scope_switch(widgets: &AutomationWidgets) {
    let w = widgets.clone();
    widgets.system_btn.connect_toggled(move |btn| {
        if btn.is_active() && w.active_scope.get() != SnapshotScope::System {
            capture_current_scope_into_draft(&w);
            w.active_scope.set(SnapshotScope::System);
            apply_scope_to_controls(&w, SnapshotScope::System);
        }
    });
    let w = widgets.clone();
    widgets.home_btn.connect_toggled(move |btn| {
        if btn.is_active() && w.active_scope.get() != SnapshotScope::Home {
            capture_current_scope_into_draft(&w);
            w.active_scope.set(SnapshotScope::Home);
            apply_scope_to_controls(&w, SnapshotScope::Home);
        }
    });
}

fn read_policy_from_controls(widgets: &AutomationWidgets) -> RetentionPolicy {
    RetentionPolicy {
        is_auto_snapshot_enabled: widgets.enabled.is_active(),
        snapshot_interval_hours: widgets.interval.value().round() as u32,
        is_auto_cleanup_enabled: widgets.cleanup.is_active(),
        keep_all_hours: widgets.all.value().round() as u32,
        keep_daily_days: widgets.daily.value().round() as u32,
        keep_weekly_days: widgets.weekly.value().round() as u32,
        keep_monthly_days: widgets.monthly.value().round() as u32,
        keep_yearly: widgets.yearly.is_active(),
    }
}

fn capture_current_scope_into_draft(widgets: &AutomationWidgets) {
    if widgets.syncing.get() {
        return;
    }
    if let Some(config) = widgets.draft.borrow_mut().as_mut() {
        let policy = read_policy_from_controls(widgets);
        match widgets.active_scope.get() {
            SnapshotScope::System => config.system = policy,
            SnapshotScope::Home => config.home = policy,
        }
        config.minimum_free_space_gib = widgets.minimum_free_space.value().round() as u32;
    }
}

fn apply_scope_to_controls(widgets: &AutomationWidgets, scope: SnapshotScope) {
    widgets.schedule_group.set_title(&match scope {
        SnapshotScope::System => tr("Automatic System Snapshots"),
        SnapshotScope::Home => tr("Automatic Home Snapshots"),
    });
    let policy = widgets.draft.borrow().as_ref().map(|config| match scope {
        SnapshotScope::System => config.system.clone(),
        SnapshotScope::Home => config.home.clone(),
    });
    let Some(policy) = policy else {
        return;
    };
    widgets.syncing.set(true);
    widgets.enabled.set_active(policy.is_auto_snapshot_enabled);
    widgets
        .interval
        .set_value(f64::from(policy.snapshot_interval_hours));
    widgets.cleanup.set_active(policy.is_auto_cleanup_enabled);
    widgets.all.set_value(f64::from(policy.keep_all_hours));
    widgets.daily.set_value(f64::from(policy.keep_daily_days));
    widgets.weekly.set_value(f64::from(policy.keep_weekly_days));
    widgets
        .monthly
        .set_value(f64::from(policy.keep_monthly_days));
    widgets.yearly.set_active(policy.keep_yearly);
    widgets.syncing.set(false);
}

fn connect_save(widgets: &AutomationWidgets) {
    let w = widgets.clone();
    widgets.save.connect_clicked(move |button| {
        capture_current_scope_into_draft(&w);
        let Some(draft) = w.draft.borrow().clone() else {
            return;
        };
        if let Err(problem) = draft.system.validate().and_then(|()| draft.home.validate()) {
            if let Some(parent) = w.parent.upgrade() {
                show_error(&parent, &problem.to_string());
            }
            return;
        }
        let apt_before = w.apt_before.is_active();
        let apt_after = w.apt_after.is_active();
        let system_policy = draft.system;
        let home_policy = draft.home;
        let minimum_free_space_gib = draft.minimum_free_space_gib;

        button.set_sensitive(false);
        button.set_label(&tr("Saving…"));
        let w = w.clone();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(move || -> anyhow::Result<()> {
                let client = SnapshotsManagerHelperClient::new()?;
                let apt = client.save_apt_snapshot_policy(apt_before, apt_after)?;
                if !apt.0 {
                    anyhow::bail!(apt.1);
                }
                let mut config = client.get_automation_config()?;
                config.system = system_policy;
                config.home = home_policy;
                config.minimum_free_space_gib = minimum_free_space_gib;
                let saved = client.save_automation_config(&config)?;
                if !saved.0 {
                    anyhow::bail!(saved.1);
                }
                let scheduler = client.restart_scheduler()?;
                if !scheduler.0 {
                    anyhow::bail!(scheduler.1);
                }
                Ok(())
            })
            .await
            .map_err(|_| anyhow::anyhow!("The settings update stopped unexpectedly"))
            .and_then(|result| result);

            w.save.set_label(&tr("Save Settings"));
            w.save.set_sensitive(true);
            match result {
                Ok(()) => {
                    if let Some(toasts) = w.toasts.upgrade() {
                        toasts.add_toast(adw::Toast::new(&tr("Settings saved")));
                    }
                }
                Err(problem) => {
                    if let Some(parent) = w.parent.upgrade() {
                        show_error(&parent, &problem.to_string());
                    }
                }
            }
        });
    });
}

fn spin_row(title: &str, suffix: &str, min: u32, max: u32) -> adw::SpinRow {
    let adjustment = gtk::Adjustment::new(
        f64::from(min),
        f64::from(min),
        f64::from(max),
        1.0,
        10.0,
        0.0,
    );
    let row = adw::SpinRow::new(Some(&adjustment), 1.0, 0);
    row.set_title(title);
    row.set_subtitle(suffix);
    row
}

fn set_controls_sensitive(widgets: &AutomationWidgets, sensitive: bool) {
    for row in [
        &widgets.enabled,
        &widgets.cleanup,
        &widgets.yearly,
        &widgets.apt_before,
        &widgets.apt_after,
    ] {
        row.set_sensitive(sensitive);
    }
    for row in [
        &widgets.interval,
        &widgets.all,
        &widgets.daily,
        &widgets.weekly,
        &widgets.monthly,
        &widgets.minimum_free_space,
    ] {
        row.set_sensitive(sensitive);
    }
    widgets.save.set_sensitive(sensitive);
}

fn show_error(parent: &adw::ApplicationWindow, message: &str) {
    let dialog = adw::MessageDialog::new(
        Some(parent),
        Some(&tr("Could Not Save Settings")),
        Some(message),
    );
    dialog.add_response("close", &tr("Close"));
    dialog.present();
}
