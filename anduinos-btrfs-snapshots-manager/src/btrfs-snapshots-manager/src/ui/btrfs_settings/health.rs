use std::cell::{Cell, RefCell};
use std::rc::Rc;

use adw::prelude::*;
use gtk::{gio, glib};
use libadwaita as adw;
use snapshots_manager_common::{
    DEFAULT_SCRUB_INTERVAL_DAYS, DEFAULT_SCRUB_SPEED_LIMIT_MIB_PER_SEC, IntegrityPolicy,
    MAX_SCRUB_INTERVAL_DAYS, MAX_SCRUB_SPEED_LIMIT_MIB_PER_SEC, MIN_SCRUB_INTERVAL_DAYS,
};

use super::filesystem::format_bytes;
use crate::dbus_client::{
    BtrfsFilesystemStatus, BtrfsIntegrityAlert, BtrfsIntegrityStatus, SmartDiskHealth,
    SmartHealthStatus, SnapshotsManagerHelperClient,
};
use crate::i18n::{tr, trf};

const MIN_SCRUB_SPEED_LIMIT_MIB_PER_SEC: u32 = 10;
const UNCHECKED_VALUE: &str = "—";
const PERSISTENT_FAILURE_DISPLAY_THRESHOLD: u32 = 3;

#[derive(Clone, Debug, PartialEq, Eq)]
struct IntegrityPresentation {
    title: String,
    subtitle: String,
    icon_name: &'static str,
    css_class: &'static str,
}

#[derive(Clone)]
struct IntegrityWidgets {
    summary_row: adw::ActionRow,
    summary_icon: gtk::Image,
    auto_switch: adw::SwitchRow,
    last_check_value: gtk::Label,
    next_due_value: gtk::Label,
    interval_value: gtk::Label,
    repaired_value: gtk::Label,
    uncorrectable_value: gtk::Label,
    interval_spin: adw::SpinRow,
    speed_spin: adw::SpinRow,
    battery_switch: adw::SwitchRow,
    save_button: gtk::Button,
    details_button: gtk::Button,
    syncing: Rc<Cell<bool>>,
    latest_status: Rc<RefCell<Option<BtrfsFilesystemStatus>>>,
}

#[derive(Clone)]
pub(super) struct HealthSection {
    parent: glib::WeakRef<adw::ApplicationWindow>,
    disks_container: glib::WeakRef<gtk::Box>,
    integrity_widgets: IntegrityWidgets,
    summary_row: adw::ActionRow,
    summary_icon: gtk::Image,
}

impl HealthSection {
    pub(super) fn refresh(&self) {
        if let Some(parent) = self.parent.upgrade() {
            refresh_integrity(&parent, &self.integrity_widgets);
            refresh_smart(
                &parent,
                &self.disks_container,
                &self.summary_row,
                &self.summary_icon,
            );
        }
    }
}

pub(super) fn append_health_groups(
    parent: &adw::ApplicationWindow,
    container: &gtk::Box,
) -> HealthSection {
    let summary = adw::PreferencesGroup::new();
    summary.set_title(&tr("System Drive Health"));
    summary.set_description(Some(&tr(
        "Only physical drives backing the current root Btrfs file system are shown.",
    )));
    let summary_row = adw::ActionRow::new();
    summary_row.set_title(&tr("Checking system storage…"));
    summary_row.set_subtitle(&tr("Reading the most important reliability indicators"));
    let summary_icon = gtk::Image::from_icon_name("content-loading-symbolic");
    summary_row.add_prefix(&summary_icon);
    summary.add(&summary_row);
    container.append(&summary);

    let disks_container = gtk::Box::new(gtk::Orientation::Vertical, 18);
    disks_container.set_visible(false);
    container.append(&disks_container);

    let (integrity_group, integrity_widgets) = build_integrity_group();
    container.append(&integrity_group);
    connect_integrity_controls(parent, &integrity_widgets);

    HealthSection {
        parent: parent.downgrade(),
        disks_container: disks_container.downgrade(),
        integrity_widgets,
        summary_row,
        summary_icon,
    }
}

fn refresh_smart(
    parent: &adw::ApplicationWindow,
    weak_container: &glib::WeakRef<gtk::Box>,
    summary_row: &adw::ActionRow,
    summary_icon: &gtk::Image,
) {
    let weak_parent = parent.downgrade();
    let weak_container = weak_container.clone();
    let summary_row = summary_row.clone();
    let summary_icon = summary_icon.clone();
    glib::spawn_future_local(async move {
        let result =
            gio::spawn_blocking(|| SnapshotsManagerHelperClient::new()?.get_smart_disk_health())
                .await
                .map_err(|_| anyhow::anyhow!("The S.M.A.R.T. query stopped unexpectedly"))
                .and_then(|result| result);
        if weak_parent.upgrade().is_none() {
            return;
        }
        let Some(container) = weak_container.upgrade() else {
            return;
        };
        while let Some(child) = container.first_child() {
            container.remove(&child);
        }
        match result {
            Ok(status) if status.available && !status.devices.is_empty() => {
                apply_summary(&summary_row, &summary_icon, &status);
                for disk in &status.devices {
                    container.append(&disk_group(disk));
                }
                container.set_visible(true);
            }
            Ok(status) => {
                container.set_visible(false);
                set_unavailable(
                    &summary_row,
                    &summary_icon,
                    status
                        .error
                        .as_deref()
                        .unwrap_or(&tr("No system storage device found")),
                );
            }
            Err(error) => {
                container.set_visible(false);
                set_unavailable(&summary_row, &summary_icon, &error.to_string());
            }
        }
    });
}

fn build_integrity_group() -> (adw::PreferencesGroup, IntegrityWidgets) {
    let group = adw::PreferencesGroup::new();
    group.set_title(&tr("File System Integrity"));

    let summary_row = adw::ActionRow::new();
    summary_row.set_title(&tr("Checking file system integrity…"));
    summary_row.set_subtitle(&tr("Reading integrity schedule and latest results"));
    let summary_icon = gtk::Image::from_icon_name("content-loading-symbolic");
    summary_row.add_prefix(&summary_icon);
    group.add(&summary_row);

    let auto_switch = adw::SwitchRow::new();
    auto_switch.set_title(&tr("Automatic integrity checks"));
    auto_switch.set_subtitle(&tr(
        "Periodically verify data and automatically repair corruption when possible.",
    ));
    auto_switch.set_sensitive(false);
    group.add(&auto_switch);

    let (last_check_row, last_check_value) =
        integrity_value_row(&tr("Last full check"), "preferences-system-time-symbolic");
    group.add(&last_check_row);

    let (next_due_row, next_due_value) =
        integrity_value_row(&tr("Next check due"), "x-office-calendar-symbolic");
    group.add(&next_due_row);

    let (interval_row, interval_value) =
        integrity_value_row(&tr("Check interval"), "view-refresh-symbolic");
    group.add(&interval_row);

    let (repaired_row, repaired_value) =
        integrity_value_row(&tr("Repaired errors"), "emblem-system-symbolic");
    group.add(&repaired_row);

    let (uncorrectable_row, uncorrectable_value) =
        integrity_value_row(&tr("Uncorrectable errors"), "dialog-warning-symbolic");
    group.add(&uncorrectable_row);

    let advanced = adw::ExpanderRow::new();
    advanced.set_title(&tr("Advanced settings"));
    advanced.set_subtitle(&tr("Check speed, battery policy, and detailed logs"));

    let interval_spin = integrity_spin_row(
        &tr("Check interval"),
        &tr("Days between automatic full checks"),
        MIN_SCRUB_INTERVAL_DAYS,
        MAX_SCRUB_INTERVAL_DAYS,
        1,
        DEFAULT_SCRUB_INTERVAL_DAYS,
    );
    interval_spin.set_sensitive(false);
    advanced.add_row(&interval_spin);

    let speed_spin = integrity_spin_row(
        &tr("Read speed limit"),
        &tr("MiB/s per storage device during automatic checks"),
        MIN_SCRUB_SPEED_LIMIT_MIB_PER_SEC,
        MAX_SCRUB_SPEED_LIMIT_MIB_PER_SEC,
        10,
        DEFAULT_SCRUB_SPEED_LIMIT_MIB_PER_SEC,
    );
    speed_spin.set_sensitive(false);
    advanced.add_row(&speed_spin);

    let battery_switch = adw::SwitchRow::new();
    battery_switch.set_title(&tr("Defer on battery power"));
    battery_switch.set_subtitle(&tr(
        "Pause automatic checks on battery and resume on AC power",
    ));
    battery_switch.set_active(true);
    battery_switch.set_sensitive(false);
    advanced.add_row(&battery_switch);

    let save_row = adw::ActionRow::new();
    save_row.set_title(&tr("Apply schedule and limits"));
    save_row.set_subtitle(&tr("Does not interrupt any running manual check"));
    let save_button = gtk::Button::with_label(&tr("Save Settings"));
    save_button.add_css_class("suggested-action");
    save_button.set_valign(gtk::Align::Center);
    save_button.set_sensitive(false);
    save_row.add_suffix(&save_button);
    advanced.add_row(&save_row);

    let details_row = adw::ActionRow::new();
    details_row.set_title(&tr("Detailed logs and counters"));
    details_row.set_subtitle(&tr(
        "Inspect last check details, diagnostic counters, and deferral status",
    ));
    let details_button = gtk::Button::with_label(&tr("View Details"));
    details_button.add_css_class("bsm-btn-secondary");
    details_button.set_valign(gtk::Align::Center);
    details_button.set_sensitive(false);
    details_row.add_suffix(&details_button);
    advanced.add_row(&details_row);

    group.add(&advanced);

    let widgets = IntegrityWidgets {
        summary_row,
        summary_icon,
        auto_switch,
        last_check_value,
        next_due_value,
        interval_value,
        repaired_value,
        uncorrectable_value,
        interval_spin,
        speed_spin,
        battery_switch,
        save_button,
        details_button,
        syncing: Rc::new(Cell::new(false)),
        latest_status: Rc::new(RefCell::new(None)),
    };
    (group, widgets)
}

fn integrity_value_row(title: &str, icon: &str) -> (adw::ActionRow, gtk::Label) {
    let row = adw::ActionRow::new();
    row.set_title(title);
    row.add_prefix(&gtk::Image::from_icon_name(icon));
    let label = gtk::Label::new(None);
    label.set_text(UNCHECKED_VALUE);
    label.set_selectable(true);
    label.set_valign(gtk::Align::Center);
    label.add_css_class("dim-label");
    row.add_suffix(&label);
    (row, label)
}

fn integrity_spin_row(
    title: &str,
    subtitle: &str,
    min: u32,
    max: u32,
    step: u32,
    default_value: u32,
) -> adw::SpinRow {
    let adjustment = gtk::Adjustment::new(
        f64::from(default_value),
        f64::from(min),
        f64::from(max),
        f64::from(step),
        f64::from(step * 5),
        0.0,
    );
    let row = adw::SpinRow::new(Some(&adjustment), f64::from(step), 0);
    row.set_title(title);
    row.set_subtitle(subtitle);
    row
}

fn connect_integrity_controls(parent: &adw::ApplicationWindow, widgets: &IntegrityWidgets) {
    // Toggling automatic checks saves immediately without touching any running manual check.
    let weak_parent = parent.downgrade();
    let toggle_widgets = widgets.clone();
    widgets.auto_switch.connect_active_notify(move |switch| {
        if toggle_widgets.syncing.get() {
            return;
        }
        let desired = switch.is_active();
        set_integrity_inputs_sensitive(&toggle_widgets, false);
        let weak_parent = weak_parent.clone();
        let widgets = toggle_widgets.clone();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(move || -> anyhow::Result<()> {
                let client = SnapshotsManagerHelperClient::new()?;
                let mut config = client.get_automation_config()?;
                config.integrity.is_auto_scrub_enabled = desired;
                let (ok, message) = client.save_automation_config(&config)?;
                if !ok {
                    anyhow::bail!(message);
                }
                Ok(())
            })
            .await
            .map_err(|_| anyhow::anyhow!("The integrity settings update stopped unexpectedly"))
            .and_then(|result| result);

            let Some(parent) = weak_parent.upgrade() else {
                return;
            };
            match result {
                Ok(()) => refresh_integrity(&parent, &widgets),
                Err(error) => {
                    widgets.syncing.set(true);
                    widgets.auto_switch.set_active(!desired);
                    widgets.syncing.set(false);
                    set_integrity_inputs_sensitive(&widgets, true);
                    show_integrity_error(&parent, &error.to_string());
                }
            }
        });
    });

    let weak_parent = parent.downgrade();
    let save_widgets = widgets.clone();
    widgets.save_button.connect_clicked(move |button| {
        let policy = IntegrityPolicy {
            is_auto_scrub_enabled: save_widgets.auto_switch.is_active(),
            scrub_interval_days: save_widgets.interval_spin.value().round() as u32,
            scrub_speed_limit_mib_per_sec: save_widgets.speed_spin.value().round() as u32,
            defer_on_battery: save_widgets.battery_switch.is_active(),
        };
        if let Err(problem) = policy.validate() {
            if let Some(parent) = weak_parent.upgrade() {
                show_integrity_error(&parent, &problem.to_string());
            }
            return;
        }
        set_integrity_inputs_sensitive(&save_widgets, false);
        button.set_label(&tr("Saving…"));
        let weak_parent = weak_parent.clone();
        let widgets = save_widgets.clone();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(move || -> anyhow::Result<()> {
                let client = SnapshotsManagerHelperClient::new()?;
                let mut config = client.get_automation_config()?;
                config.integrity = policy;
                let (ok, message) = client.save_automation_config(&config)?;
                if !ok {
                    anyhow::bail!(message);
                }
                Ok(())
            })
            .await
            .map_err(|_| anyhow::anyhow!("The integrity settings update stopped unexpectedly"))
            .and_then(|result| result);

            let Some(parent) = weak_parent.upgrade() else {
                return;
            };
            widgets.save_button.set_label(&tr("Save Settings"));
            match result {
                Ok(()) => refresh_integrity(&parent, &widgets),
                Err(error) => {
                    set_integrity_inputs_sensitive(&widgets, true);
                    show_integrity_error(&parent, &error.to_string());
                }
            }
        });
    });

    let weak_parent = parent.downgrade();
    let details_status = widgets.latest_status.clone();
    widgets.details_button.connect_clicked(move |_| {
        let Some(parent) = weak_parent.upgrade() else {
            return;
        };
        let status = details_status.borrow().clone();
        let body = match status.as_ref() {
            Some(status) => integrity_diagnostics_body(status),
            None => tr("File system integrity status is unavailable"),
        };
        let dialog = adw::MessageDialog::new(
            Some(&parent),
            Some(&tr("File System Integrity Details")),
            Some(&body),
        );
        dialog.add_response("close", &tr("Close"));
        dialog.present();
    });
}

fn refresh_integrity(parent: &adw::ApplicationWindow, widgets: &IntegrityWidgets) {
    let weak_parent = parent.downgrade();
    let widgets = widgets.clone();
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(|| {
            let client = SnapshotsManagerHelperClient::new()?;
            let status = client.get_btrfs_filesystem_status()?;
            let policy = client
                .get_automation_config()
                .map(|config| config.integrity)
                .ok();
            Ok::<_, anyhow::Error>((status, policy))
        })
        .await
        .map_err(|_| anyhow::anyhow!("The integrity status query stopped unexpectedly"))
        .and_then(|result| result);

        if weak_parent.upgrade().is_none() {
            return;
        }
        match result {
            Ok((status, policy)) => {
                apply_integrity_status(&widgets, &status, policy.as_ref());
                *widgets.latest_status.borrow_mut() = Some(status);
            }
            Err(error) => {
                widgets
                    .summary_row
                    .set_title(&tr("File system integrity status is unavailable"));
                widgets.summary_row.set_subtitle(&error.to_string());
                set_summary_icon(&widgets.summary_icon, "dialog-warning-symbolic", "warning");
                set_integrity_inputs_sensitive(&widgets, false);
                widgets.details_button.set_sensitive(false);
            }
        }
    });
}

fn apply_integrity_status(
    widgets: &IntegrityWidgets,
    status: &BtrfsFilesystemStatus,
    policy: Option<&IntegrityPolicy>,
) {
    let presentation = integrity_summary_presentation(status);
    widgets.summary_row.set_title(&presentation.title);
    widgets.summary_row.set_subtitle(&presentation.subtitle);
    set_summary_icon(
        &widgets.summary_icon,
        presentation.icon_name,
        presentation.css_class,
    );

    let integrity = &status.integrity;
    let enabled = policy
        .map(|p| p.is_auto_scrub_enabled)
        .unwrap_or(integrity.enabled);
    let interval_days = policy
        .map(|p| p.scrub_interval_days)
        .filter(|days| *days >= MIN_SCRUB_INTERVAL_DAYS)
        .or_else(|| {
            (integrity.interval_days >= MIN_SCRUB_INTERVAL_DAYS).then_some(integrity.interval_days)
        })
        .unwrap_or(DEFAULT_SCRUB_INTERVAL_DAYS);
    let speed_limit = policy
        .map(|p| p.scrub_speed_limit_mib_per_sec)
        .filter(|speed| *speed >= MIN_SCRUB_SPEED_LIMIT_MIB_PER_SEC)
        .or_else(|| {
            (integrity.per_device_speed_limit_mib_per_sec >= MIN_SCRUB_SPEED_LIMIT_MIB_PER_SEC)
                .then_some(integrity.per_device_speed_limit_mib_per_sec)
        })
        .unwrap_or(DEFAULT_SCRUB_SPEED_LIMIT_MIB_PER_SEC);
    let defer_on_battery = policy
        .map(|p| p.defer_on_battery)
        .unwrap_or(integrity.defer_on_battery);

    widgets.syncing.set(true);
    widgets.auto_switch.set_active(enabled);
    widgets.interval_spin.set_value(f64::from(interval_days));
    widgets.speed_spin.set_value(f64::from(speed_limit));
    widgets.battery_switch.set_active(defer_on_battery);
    widgets.syncing.set(false);

    widgets
        .last_check_value
        .set_text(&last_check_label(integrity));
    widgets.next_due_value.set_text(&next_due_label(integrity));
    widgets
        .interval_value
        .set_text(&trf("{0} days", &[&interval_days.to_string()]));

    let has_completed_check = integrity.last_completed_at.is_some();
    let (repaired_text, repaired_class) = error_count_display(
        has_completed_check,
        integrity.last_completed_corrected_errors,
        "warning",
    );
    apply_value_label(&widgets.repaired_value, &repaired_text, repaired_class);

    let (uncorrectable_text, uncorrectable_class) = error_count_display(
        has_completed_check,
        integrity.last_completed_uncorrectable_errors,
        "error",
    );
    apply_value_label(
        &widgets.uncorrectable_value,
        &uncorrectable_text,
        uncorrectable_class,
    );

    set_integrity_inputs_sensitive(widgets, status.available);
    widgets.details_button.set_sensitive(status.available);
}

fn set_integrity_inputs_sensitive(widgets: &IntegrityWidgets, sensitive: bool) {
    widgets.auto_switch.set_sensitive(sensitive);
    widgets.interval_spin.set_sensitive(sensitive);
    widgets.speed_spin.set_sensitive(sensitive);
    widgets.battery_switch.set_sensitive(sensitive);
    widgets.save_button.set_sensitive(sensitive);
}

fn apply_value_label(label: &gtk::Label, text: &str, css_class: &str) {
    label.set_text(text);
    for class in ["dim-label", "warning", "error", "success"] {
        label.remove_css_class(class);
    }
    if !css_class.is_empty() {
        label.add_css_class(css_class);
    }
}

fn show_integrity_error(parent: &adw::ApplicationWindow, message: &str) {
    let dialog = adw::MessageDialog::new(
        Some(parent),
        Some(&tr("Could Not Save Settings")),
        Some(message),
    );
    dialog.add_response("close", &tr("Close"));
    dialog.present();
}

fn integrity_summary_presentation(status: &BtrfsFilesystemStatus) -> IntegrityPresentation {
    if !status.available {
        return IntegrityPresentation {
            title: tr("File system integrity status is unavailable"),
            subtitle: status
                .error
                .clone()
                .unwrap_or_else(|| tr("The root Btrfs file system could not be queried.")),
            icon_name: "dialog-warning-symbolic",
            css_class: "warning",
        };
    }

    if status.scrub == "running" {
        let subtitle = match (
            status.scrub_details.bytes_scrubbed,
            status.scrub_details.total_bytes,
        ) {
            (Some(checked), Some(total)) if checked > 0 && total > 0 => {
                let percent = ((checked as f64 / total as f64) * 100.0).clamp(0.0, 100.0);
                trf(
                    "{0}% complete · {1} of {2} checked",
                    &[
                        &format!("{percent:.0}"),
                        &format_bytes(checked),
                        &format_bytes(total),
                    ],
                )
            }
            _ => tr("Verifying allocated data and metadata in the background"),
        };
        return IntegrityPresentation {
            title: tr("Integrity check in progress"),
            subtitle,
            icon_name: "content-loading-symbolic",
            css_class: "",
        };
    }

    let integrity = &status.integrity;
    if let Some(error) = integrity.state_error.as_deref() {
        return IntegrityPresentation {
            title: tr("File system integrity status is unavailable"),
            subtitle: error.to_string(),
            icon_name: "dialog-warning-symbolic",
            css_class: "warning",
        };
    }

    // Current health status is driven strictly by the latest completed check and
    // current failure streak, never conflated with historical undelivered alerts.
    if integrity.last_completed_uncorrectable_errors > 0 {
        return IntegrityPresentation {
            title: tr("Uncorrectable errors found"),
            subtitle: tr("Back up important files and check your storage drive."),
            icon_name: "dialog-error-symbolic",
            css_class: "error",
        };
    }

    if integrity.last_completed_corrected_errors > 0 {
        return IntegrityPresentation {
            title: tr("Damaged data was detected and repaired"),
            subtitle: tr(
                "Repairs succeeded, but data corruption can be an early hardware warning. Keep backups current and watch drive health.",
            ),
            icon_name: "dialog-warning-symbolic",
            css_class: "warning",
        };
    }

    if integrity.consecutive_failures >= PERSISTENT_FAILURE_DISPLAY_THRESHOLD {
        let reason = integrity.last_failure_reason.as_deref();
        let subtitle = match reason {
            Some("speed_limit_unavailable") => tr(
                "Recent automatic checks were deferred because the speed limit could not be applied.",
            ),
            Some("read_only_filesystem") => tr(
                "Recent automatic checks could not run because the root file system is read-only.",
            ),
            _ => {
                tr("Recent automatic checks could not finish. Open Advanced settings for details.")
            }
        };
        return IntegrityPresentation {
            title: tr("Automatic integrity checks need attention"),
            subtitle,
            icon_name: "dialog-warning-symbolic",
            css_class: "warning",
        };
    }

    if integrity.last_completed_at.is_some() {
        let has_historical_corruption = integrity
            .pending_alerts
            .iter()
            .chain(integrity.pending_alert.iter())
            .any(|alert| matches!(alert.kind.as_str(), "uncorrectable" | "repaired"));
        let subtitle = if has_historical_corruption {
            tr("Earlier checks recorded data errors. Open Advanced settings for details.")
        } else if integrity.last_deferred_reason.as_deref() == Some("on_battery") {
            tr("A scheduled follow-up check is waiting for AC power.")
        } else if integrity.resume_pending {
            tr("An interrupted check will resume automatically.")
        } else {
            tr("All verified data and metadata matched their checksums.")
        };
        return IntegrityPresentation {
            title: tr("No errors found in the last check"),
            subtitle,
            icon_name: if has_historical_corruption {
                "dialog-warning-symbolic"
            } else {
                "object-select-symbolic"
            },
            css_class: if has_historical_corruption {
                "warning"
            } else {
                "success"
            },
        };
    }

    // Never checked yet: neutral presentation, never green healthy.
    let subtitle = if integrity.last_deferred_reason.as_deref() == Some("on_battery") {
        tr("Deferred while on battery power. The first check will run on AC power.")
    } else if integrity.resume_pending {
        tr("An interrupted check will resume automatically on AC power.")
    } else if integrity.enabled {
        tr("No full integrity check has finished yet.")
    } else {
        tr("No full integrity check has finished yet. Automatic checks are disabled.")
    };
    IntegrityPresentation {
        title: tr("Not checked yet"),
        subtitle,
        icon_name: "dialog-information-symbolic",
        css_class: "dim-label",
    }
}

fn format_integrity_date(timestamp: &str) -> Option<String> {
    chrono::DateTime::parse_from_rfc3339(timestamp)
        .ok()
        .map(|dt| {
            dt.with_timezone(&chrono::Local)
                .format("%Y-%m-%d")
                .to_string()
        })
}

fn last_check_label(integrity: &BtrfsIntegrityStatus) -> String {
    if integrity.state_error.is_some() {
        return UNCHECKED_VALUE.to_string();
    }
    integrity
        .last_completed_at
        .as_deref()
        .and_then(format_integrity_date)
        .unwrap_or_else(|| tr("Not checked yet"))
}

fn next_due_label(integrity: &BtrfsIntegrityStatus) -> String {
    if integrity.state_error.is_some() {
        return UNCHECKED_VALUE.to_string();
    }
    if !integrity.enabled {
        return tr("Disabled");
    }
    if integrity.last_deferred_reason.as_deref() == Some("on_battery") {
        return tr("Waiting for AC power");
    }
    if integrity.resume_pending {
        return tr("Waiting to resume");
    }
    integrity
        .next_due_at
        .as_deref()
        .and_then(format_integrity_date)
        .unwrap_or_else(|| tr("Scheduled after initial setup"))
}

fn error_count_display(
    has_completed_check: bool,
    count: u64,
    nonzero_class: &'static str,
) -> (String, &'static str) {
    if !has_completed_check {
        return (UNCHECKED_VALUE.to_string(), "dim-label");
    }
    if count == 0 {
        ("0".to_string(), "dim-label")
    } else {
        (count.to_string(), nonzero_class)
    }
}

fn localized_integrity_reason(reason: &str) -> String {
    match reason {
        "on_battery" => tr("On battery power"),
        "speed_limit_unavailable" => tr("I/O speed limit is unavailable"),
        "read_only_filesystem" => tr("File system is mounted read-only"),
        other => other.to_string(),
    }
}

fn integrity_diagnostics_body(status: &BtrfsFilesystemStatus) -> String {
    let integrity = &status.integrity;
    let scrub = &status.scrub_details;
    let mut lines = Vec::new();
    if let Some(error) = integrity.state_error.as_deref() {
        lines.push(tr("File system integrity status is unavailable"));
        lines.push(error.to_string());
        lines.push(String::new());
    }
    if let Some(fsid) = integrity.fsid.as_deref() {
        lines.push(trf("Root file system UUID: {0}", &[fsid]));
    }
    lines.push(trf("Last full check: {0}", &[&last_check_label(integrity)]));
    lines.push(trf("Next check due: {0}", &[&next_due_label(integrity)]));
    if let Some(bytes) = integrity
        .last_completed_bytes_scrubbed
        .or(scrub.bytes_scrubbed)
    {
        lines.push(trf("Checked: {0}", &[&format_bytes(bytes)]));
    }
    lines.push(trf(
        "Per-device speed limit: {0} MiB/s",
        &[&integrity.per_device_speed_limit_mib_per_sec.to_string()],
    ));
    if let Some(reason) = integrity.last_deferred_reason.as_deref() {
        let localized = localized_integrity_reason(reason);
        lines.push(trf("Last deferral reason: {0}", &[&localized]));
    }
    if let Some(reason) = integrity.last_interrupted_reason.as_deref() {
        let localized = localized_integrity_reason(reason);
        lines.push(trf("Last interruption: {0}", &[&localized]));
    }
    if integrity.consecutive_failures > 0 {
        lines.push(trf(
            "Consecutive maintenance failures: {0}",
            &[&integrity.consecutive_failures.to_string()],
        ));
    }
    if let Some(reason) = integrity.last_failure_reason.as_deref() {
        lines.push(trf("Last maintenance failure: {0}", &[reason]));
    }

    let mut historical_alerts: Vec<&BtrfsIntegrityAlert> =
        integrity.pending_alerts.iter().collect();
    if historical_alerts.is_empty()
        && let Some(alert) = integrity.pending_alert.as_ref()
    {
        historical_alerts.push(alert);
    }
    if !historical_alerts.is_empty() {
        lines.push(String::new());
        lines.push(tr("Recorded integrity alerts"));
        for alert in historical_alerts {
            let date = format_integrity_date(&alert.occurred_at)
                .unwrap_or_else(|| alert.occurred_at.clone());
            let detail = match alert.kind.as_str() {
                "uncorrectable" => trf(
                    "{0}: {1} uncorrectable error(s)",
                    &[&date, &alert.uncorrectable_errors.to_string()],
                ),
                "repaired" => trf(
                    "{0}: {1} repaired error(s)",
                    &[&date, &alert.corrected_errors.to_string()],
                ),
                "maintenance_failed" => trf(
                    "{0}: automatic checks failed {1} time(s)",
                    &[&date, &alert.consecutive_failures.to_string()],
                ),
                _ => continue,
            };
            lines.push(detail);
        }
    }

    lines.push(String::new());
    lines.push(tr("Diagnostic counters"));
    lines.push(trf("Read errors: {0}", &[&scrub.read_errors.to_string()]));
    lines.push(trf(
        "Checksum errors: {0}",
        &[&scrub.checksum_errors.to_string()],
    ));
    lines.push(trf(
        "Verification errors: {0}",
        &[&scrub.verify_errors.to_string()],
    ));
    lines.push(trf(
        "Superblock errors: {0}",
        &[&scrub.superblock_errors.to_string()],
    ));
    lines.push(trf(
        "Corrected errors: {0}",
        &[&scrub.corrected_errors.to_string()],
    ));
    lines.push(trf(
        "Uncorrectable errors: {0}",
        &[&scrub.uncorrectable_errors.to_string()],
    ));
    lines.push(trf(
        "Unverified errors: {0}",
        &[&scrub.unverified_errors.to_string()],
    ));
    lines.push(String::new());
    lines.push(trf(
        "Detailed service logs: {0}",
        &["journalctl -u anduinos-btrfs-snapshots-manager-scrub.service"],
    ));
    lines.join(
        "
",
    )
}

fn apply_summary(row: &adw::ActionRow, icon: &gtk::Image, status: &SmartHealthStatus) {
    let healthy = status
        .devices
        .iter()
        .filter(|disk| disk.assessment == "healthy")
        .count();
    let attention = status.devices.len().saturating_sub(healthy);
    if attention == 0 {
        row.set_title(&if healthy == 1 {
            tr("The system drive looks healthy")
        } else {
            tr("All system drives look healthy")
        });
        row.set_subtitle(&tr("No important S.M.A.R.T. warning signs were detected"));
        set_summary_icon(icon, "object-select-symbolic", "success");
    } else {
        row.set_title(&if status.devices.len() == 1 {
            tr("The system drive needs attention")
        } else {
            tr("Some system drives need attention")
        });
        row.set_subtitle(&trf(
            "Review the highlighted indicators on {0} system drive(s)",
            &[&attention.to_string()],
        ));
        set_summary_icon(icon, "dialog-warning-symbolic", "warning");
    }
}

fn set_unavailable(row: &adw::ActionRow, icon: &gtk::Image, message: &str) {
    row.set_title(&tr("Disk health is unavailable"));
    row.set_subtitle(message);
    set_summary_icon(icon, "dialog-warning-symbolic", "warning");
}

fn set_summary_icon(icon: &gtk::Image, icon_name: &str, style: &str) {
    icon.set_icon_name(Some(icon_name));
    for class in ["success", "warning", "error", "dim-label"] {
        icon.remove_css_class(class);
    }
    if !style.is_empty() {
        icon.add_css_class(style);
    }
}

fn disk_group(disk: &SmartDiskHealth) -> adw::PreferencesGroup {
    let group = adw::PreferencesGroup::new();
    let title = if disk.model.is_empty() {
        tr("Unknown storage device")
    } else {
        disk.model.clone()
    };
    group.set_title(&title);
    group.set_description(Some(&device_identity(disk)));

    let health = adw::ActionRow::new();
    health.set_title(&tr("Overall health"));
    health.set_subtitle(&assessment_detail(disk));
    let drive_icon = gtk::Image::from_icon_name(if is_solid_state(disk) {
        "media-flash-symbolic"
    } else {
        "drive-harddisk-symbolic"
    });
    drive_icon.set_pixel_size(32);
    health.add_prefix(&drive_icon);
    let (label, style) = assessment_label(&disk.assessment);
    let badge = gtk::Label::new(Some(&label));
    badge.add_css_class("pill");
    badge.add_css_class(style);
    badge.set_valign(gtk::Align::Center);
    health.add_suffix(&badge);
    group.add(&health);

    if let Some(temperature) = disk.temperature_celsius {
        group.add(&metric_row(
            &tr("Temperature"),
            &trf("{0} °C", &[&temperature.to_string()]),
            "weather-clear-symbolic",
            false,
        ));
    }
    if let Some(hours) = disk.power_on_hours {
        group.add(&metric_row(
            &tr("Powered on"),
            &trf(
                "{0} hours · about {1} days",
                &[&hours.to_string(), &(hours / 24).to_string()],
            ),
            "preferences-system-time-symbolic",
            false,
        ));
    }
    if let Some(cycles) = disk.power_cycles {
        group.add(&metric_row(
            &tr("Power cycles"),
            &cycles.to_string(),
            "system-shutdown-symbolic",
            false,
        ));
    }
    if let Some(used) = disk.lifetime_used_percent {
        group.add(&endurance_row(used));
    }
    if let Some(warning) = disk.critical_warning {
        group.add(&detail_row(
            &tr("NVMe critical warning"),
            &critical_warning_detail(warning),
            if warning == 0 {
                "object-select-symbolic"
            } else {
                "dialog-error-symbolic"
            },
            warning != 0,
        ));
    }
    if let Some(spare) = disk.available_spare_percent {
        let value = disk
            .available_spare_threshold_percent
            .map(|threshold| {
                trf(
                    "{0}% · warning threshold {1}%",
                    &[&spare.to_string(), &threshold.to_string()],
                )
            })
            .unwrap_or_else(|| trf("{0}%", &[&spare.to_string()]));
        let warning = disk
            .available_spare_threshold_percent
            .is_some_and(|threshold| spare <= threshold);
        group.add(&metric_row(
            &tr("Available spare capacity"),
            &value,
            "battery-level-100-symbolic",
            warning,
        ));
    }
    if let Some(bytes) = disk.bytes_read {
        group.add(&metric_row(
            &tr("Total data read"),
            &format_decimal_bytes(bytes),
            "go-down-symbolic",
            false,
        ));
    }
    if let Some(bytes) = disk.bytes_written {
        group.add(&metric_row(
            &tr("Total data written"),
            &format_decimal_bytes(bytes),
            "go-up-symbolic",
            false,
        ));
    }
    if let Some(value) = disk.unsafe_shutdowns {
        group.add(&metric_row(
            &tr("Unsafe shutdowns"),
            &value.to_string(),
            "dialog-warning-symbolic",
            false,
        ));
    }
    if let Some(value) = disk.error_log_entries {
        group.add(&metric_row(
            &tr("Error log entries"),
            &value.to_string(),
            "view-list-symbolic",
            false,
        ));
    }
    if let Some(minutes) = disk.warning_temperature_minutes.filter(|value| *value > 0) {
        group.add(&metric_row(
            &tr("Time above warning temperature"),
            &trf("{0} minutes", &[&minutes.to_string()]),
            "weather-clear-symbolic",
            true,
        ));
    }
    if let Some(minutes) = disk.critical_temperature_minutes.filter(|value| *value > 0) {
        group.add(&metric_row(
            &tr("Time above critical temperature"),
            &trf("{0} minutes", &[&minutes.to_string()]),
            "dialog-error-symbolic",
            true,
        ));
    }
    for (title, value, icon, warning) in reliability_metrics(disk) {
        group.add(&metric_row(&title, &value.to_string(), icon, warning));
    }
    if disk.threshold_exceeded_in_past {
        let threshold_status = if disk.threshold_failing_now {
            tr("A critical threshold is failing now")
        } else {
            tr("A threshold was exceeded in the past")
        };
        group.add(&detail_row(
            &tr("Attribute thresholds"),
            &threshold_status,
            "dialog-warning-symbolic",
            true,
        ));
    }
    if let Some(error) = &disk.error {
        let row = adw::ActionRow::new();
        row.set_title(&tr("Device report"));
        row.set_subtitle(error);
        row.add_prefix(&gtk::Image::from_icon_name("dialog-warning-symbolic"));
        group.add(&row);
    }
    group
}

fn metric_row(title: &str, value: &str, icon: &str, warning: bool) -> adw::ActionRow {
    let row = adw::ActionRow::new();
    row.set_title(title);
    row.add_prefix(&gtk::Image::from_icon_name(icon));
    let label = gtk::Label::new(Some(value));
    label.set_selectable(true);
    label.set_valign(gtk::Align::Center);
    if warning {
        label.add_css_class("warning");
    } else {
        label.add_css_class("dim-label");
    }
    row.add_suffix(&label);
    row
}

fn detail_row(title: &str, detail: &str, icon: &str, warning: bool) -> adw::ActionRow {
    let row = adw::ActionRow::new();
    row.set_title(title);
    row.set_subtitle(detail);
    let image = gtk::Image::from_icon_name(icon);
    if warning {
        image.add_css_class("warning");
    }
    row.add_prefix(&image);
    row
}

fn endurance_row(used: u64) -> adw::ActionRow {
    let remaining = 100_u64.saturating_sub(used.min(100));
    let row = adw::ActionRow::new();
    row.set_title(&tr("Estimated SSD life remaining"));
    row.set_subtitle(&tr("Based on the manufacturer endurance counter"));
    row.add_prefix(&gtk::Image::from_icon_name("battery-level-100-symbolic"));
    let meter = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let progress = gtk::ProgressBar::new();
    progress.set_fraction(remaining as f64 / 100.0);
    progress.set_size_request(110, -1);
    progress.set_valign(gtk::Align::Center);
    if remaining <= 10 {
        progress.add_css_class("error");
    } else if remaining <= 20 {
        progress.add_css_class("warning");
    }
    let label = gtk::Label::new(Some(&trf("{0}%", &[&remaining.to_string()])));
    label.add_css_class("numeric");
    meter.append(&progress);
    meter.append(&label);
    row.add_suffix(&meter);
    row
}

fn reliability_metrics(disk: &SmartDiskHealth) -> Vec<(String, u64, &'static str, bool)> {
    let mut metrics = Vec::new();
    if let Some(value) = disk.media_errors {
        metrics.push((
            tr("Media errors"),
            value,
            "dialog-warning-symbolic",
            value > 0,
        ));
    }
    if let Some(value) = disk.reallocated_sectors {
        metrics.push((
            tr("Reallocated sectors"),
            value,
            "drive-harddisk-symbolic",
            value > 0,
        ));
    }
    if let Some(value) = disk.pending_sectors {
        metrics.push((
            tr("Pending sectors"),
            value,
            "document-open-recent-symbolic",
            value > 0,
        ));
    }
    if let Some(value) = disk.offline_uncorrectable {
        metrics.push((
            tr("Offline uncorrectable sectors"),
            value,
            "dialog-error-symbolic",
            value > 0,
        ));
    }
    if let Some(value) = disk.reported_uncorrectable {
        metrics.push((
            tr("Reported uncorrectable errors"),
            value,
            "dialog-error-symbolic",
            value > 0,
        ));
    }
    if let Some(value) = disk.interface_crc_errors {
        metrics.push((
            tr("Interface CRC errors"),
            value,
            "network-wired-symbolic",
            value > 0,
        ));
    }
    if let Some(value) = disk.spin_retry_count {
        metrics.push((
            tr("Spin retry count"),
            value,
            "media-playback-start-symbolic",
            value > 0,
        ));
    }
    metrics
}

fn device_identity(disk: &SmartDiskHealth) -> String {
    let mut parts = vec![disk.protocol.clone(), disk.device.clone()];
    match disk.rotation_rate_rpm {
        Some(0) => parts.push(tr("Solid-state drive")),
        Some(rpm) => parts.push(trf("{0} RPM", &[&rpm.to_string()])),
        None => {}
    }
    if let Some(capacity) = disk.capacity_bytes {
        parts.push(format_bytes(capacity));
    }
    parts.join(" · ")
}

fn assessment_label(assessment: &str) -> (String, &'static str) {
    match assessment {
        "healthy" => (tr("Healthy"), "success"),
        "warning" => (tr("Attention"), "warning"),
        "failing" => (tr("Failing"), "error"),
        "disabled" => (tr("Disabled"), "warning"),
        "unavailable" => (tr("Unavailable"), "warning"),
        _ => (tr("Unknown"), "dim-label"),
    }
}

fn assessment_detail(disk: &SmartDiskHealth) -> String {
    match disk.assessment.as_str() {
        "healthy" => tr("No important S.M.A.R.T. warning signs were detected"),
        "warning" => tr("One or more reliability indicators should be reviewed"),
        "failing" => tr("S.M.A.R.T. reports an imminent or current drive failure"),
        "disabled" => tr("S.M.A.R.T. is supported but disabled on this device"),
        "unavailable" if disk.error.is_some() => {
            tr("S.M.A.R.T. could not be read from this device")
        }
        "unavailable" if !disk.smart_available => tr("S.M.A.R.T. is not available for this device"),
        "unknown" if disk.smart_available && disk.smart_enabled => {
            tr("Only partial S.M.A.R.T. data was returned")
        }
        _ => tr("The drive did not provide a conclusive health result"),
    }
}

fn is_solid_state(disk: &SmartDiskHealth) -> bool {
    disk.protocol.eq_ignore_ascii_case("NVMe")
        || disk.rotation_rate_rpm == Some(0)
        || disk.lifetime_used_percent.is_some()
}

fn format_decimal_bytes(bytes: u64) -> String {
    const UNITS: [&str; 6] = ["B", "kB", "MB", "GB", "TB", "PB"];
    let mut value = bytes as f64;
    let mut unit = 0;
    while value >= 1000.0 && unit < UNITS.len() - 1 {
        value /= 1000.0;
        unit += 1;
    }
    if unit == 0 {
        format!("{bytes} {}", UNITS[unit])
    } else {
        format!("{value:.1} {}", UNITS[unit])
    }
}

fn critical_warning_detail(warning: u64) -> String {
    if warning == 0 {
        return tr("None (0x00)");
    }
    let mut details = Vec::new();
    if warning & (1 << 0) != 0 {
        details.push(tr("Available spare is below its threshold"));
    }
    if warning & (1 << 1) != 0 {
        details.push(tr("Temperature is outside the safe range"));
    }
    if warning & (1 << 2) != 0 {
        details.push(tr("Device reliability is degraded"));
    }
    if warning & (1 << 3) != 0 {
        details.push(tr("Storage media is read-only"));
    }
    if warning & (1 << 4) != 0 {
        details.push(tr("Volatile memory backup failed"));
    }
    if warning & (1 << 5) != 0 {
        details.push(tr("Persistent memory is read-only"));
    }
    if warning & !0x3f != 0 {
        details.push(tr("The device reported an unknown warning bit"));
    }
    format!("0x{warning:02X} · {}", details.join(" · "))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn health_labels_are_stable_wire_mappings() {
        assert_eq!(assessment_label("healthy").0, tr("Healthy"));
        assert_eq!(assessment_label("failing").1, "error");
        assert_eq!(assessment_label("future-value").0, tr("Unknown"));
    }

    #[test]
    fn device_identity_contains_only_system_device_details() {
        let disk = SmartDiskHealth {
            device: "/dev/nvme0".into(),
            protocol: "NVMe".into(),
            capacity_bytes: Some(1024 * 1024 * 1024),
            ..SmartDiskHealth::default()
        };
        let identity = device_identity(&disk);
        assert_eq!(identity, "NVMe · /dev/nvme0 · 1.0 GiB");
    }

    #[test]
    fn formats_nvme_data_units_as_decimal_storage_totals() {
        assert_eq!(format_decimal_bytes(16_654_546_944_000), "16.7 TB");
        assert_eq!(format_decimal_bytes(999), "999 B");
    }

    #[test]
    fn never_checked_is_neutral_and_never_shown_as_healthy() {
        let status = BtrfsFilesystemStatus {
            available: true,
            scrub: "never-run".into(),
            integrity: BtrfsIntegrityStatus {
                enabled: true,
                interval_days: 30,
                per_device_speed_limit_mib_per_sec: 100,
                defer_on_battery: true,
                first_seen_at: Some("2026-12-01T00:00:00Z".into()),
                next_due_at: Some("2026-12-31T00:00:00Z".into()),
                ..BtrfsIntegrityStatus::default()
            },
            ..BtrfsFilesystemStatus::default()
        };
        let summary = integrity_summary_presentation(&status);
        assert_eq!(summary.title, tr("Not checked yet"));
        assert_ne!(summary.css_class, "success");
        assert_ne!(summary.icon_name, "object-select-symbolic");
        assert_eq!(
            error_count_display(false, 0, "warning"),
            (UNCHECKED_VALUE.to_string(), "dim-label")
        );
        assert_eq!(
            error_count_display(false, 0, "error"),
            (UNCHECKED_VALUE.to_string(), "dim-label")
        );
    }

    #[test]
    fn completed_clean_and_error_states_are_distinct() {
        let clean = BtrfsFilesystemStatus {
            available: true,
            scrub: "finished-clean".into(),
            integrity: BtrfsIntegrityStatus {
                enabled: true,
                interval_days: 30,
                last_completed_at: Some("2026-12-01T06:00:00Z".into()),
                next_due_at: Some("2026-12-31T06:00:00Z".into()),
                last_completed_status: Some("finished-clean".into()),
                ..BtrfsIntegrityStatus::default()
            },
            ..BtrfsFilesystemStatus::default()
        };
        let clean_summary = integrity_summary_presentation(&clean);
        assert_eq!(clean_summary.title, tr("No errors found in the last check"));
        assert_eq!(clean_summary.css_class, "success");

        // Repaired corruption must not be treated as green/ignorable.
        let mut repaired = clean.clone();
        repaired.integrity.last_completed_corrected_errors = 4;
        repaired.integrity.last_completed_status = Some("finished-repaired:4".into());
        let repaired_summary = integrity_summary_presentation(&repaired);
        assert_eq!(
            repaired_summary.title,
            tr("Damaged data was detected and repaired")
        );
        assert_eq!(repaired_summary.css_class, "warning");
        assert_eq!(
            error_count_display(true, 4, "warning"),
            ("4".to_string(), "warning")
        );

        // Uncorrectable errors keep completion timestamp independent and show error severity.
        let mut broken = clean;
        broken.integrity.last_completed_uncorrectable_errors = 2;
        broken.integrity.last_completed_status = Some("finished-with-errors:2".into());
        let broken_summary = integrity_summary_presentation(&broken);
        assert_eq!(broken_summary.title, tr("Uncorrectable errors found"));
        assert_eq!(broken_summary.css_class, "error");
        assert_eq!(
            error_count_display(true, 2, "error"),
            ("2".to_string(), "error")
        );
        assert_ne!(last_check_label(&broken.integrity), tr("Not checked yet"));
    }

    #[test]
    fn persistent_maintenance_failure_and_battery_deferral_render_accurately() {
        let deferred = BtrfsFilesystemStatus {
            available: true,
            integrity: BtrfsIntegrityStatus {
                enabled: true,
                interval_days: 30,
                last_deferred_reason: Some("on_battery".into()),
                ..BtrfsIntegrityStatus::default()
            },
            ..BtrfsFilesystemStatus::default()
        };
        assert_eq!(
            next_due_label(&deferred.integrity),
            tr("Waiting for AC power")
        );
        assert_eq!(
            integrity_summary_presentation(&deferred).title,
            tr("Not checked yet")
        );

        let failed = BtrfsFilesystemStatus {
            available: true,
            integrity: BtrfsIntegrityStatus {
                enabled: true,
                interval_days: 30,
                consecutive_failures: 3,
                last_failure_reason: Some("speed_limit_unavailable".into()),
                ..BtrfsIntegrityStatus::default()
            },
            ..BtrfsFilesystemStatus::default()
        };
        let failed_summary = integrity_summary_presentation(&failed);
        assert_eq!(
            failed_summary.title,
            tr("Automatic integrity checks need attention")
        );
        assert_eq!(failed_summary.css_class, "warning");
        assert!(failed_summary.subtitle.contains("speed limit"));

        let disabled = BtrfsIntegrityStatus {
            enabled: false,
            ..BtrfsIntegrityStatus::default()
        };
        assert_eq!(next_due_label(&disabled), tr("Disabled"));
    }

    #[test]
    fn diagnostics_body_includes_counters_and_maintenance_details() {
        let status = BtrfsFilesystemStatus {
            available: true,
            scrub: "finished-repaired:3".into(),
            scrub_details: crate::dbus_client::BtrfsScrubDetails {
                checksum_errors: 3,
                corrected_errors: 3,
                ..Default::default()
            },
            integrity: BtrfsIntegrityStatus {
                fsid: Some("fb243e52-7c79-4261-a9e6-657b745d10c6".into()),
                enabled: true,
                interval_days: 30,
                per_device_speed_limit_mib_per_sec: 100,
                defer_on_battery: true,
                last_completed_at: Some("2026-12-01T08:00:00Z".into()),
                last_completed_corrected_errors: 3,
                last_completed_uncorrectable_errors: 0,
                last_completed_bytes_scrubbed: Some(1024 * 1024 * 1024),
                ..BtrfsIntegrityStatus::default()
            },
            ..BtrfsFilesystemStatus::default()
        };
        let body = integrity_diagnostics_body(&status);
        assert!(body.contains("fb243e52-7c79-4261-a9e6-657b745d10c6"));
        assert!(body.contains("100 MiB/s"));
        assert!(body.contains("journalctl -u anduinos-btrfs-snapshots-manager-scrub.service"));
    }

    #[test]
    fn decodes_nvme_critical_warning_bits() {
        assert_eq!(critical_warning_detail(0), tr("None (0x00)"));
        let detail = critical_warning_detail(0b1100);
        assert!(detail.contains("0x0C"));
        assert!(detail.contains(&tr("Device reliability is degraded")));
        assert!(detail.contains(&tr("Storage media is read-only")));
    }
    #[test]
    fn clean_latest_check_separates_current_health_from_historical_alerts() {
        let status = BtrfsFilesystemStatus {
            available: true,
            scrub: "finished-clean".into(),
            integrity: BtrfsIntegrityStatus {
                enabled: true,
                interval_days: 30,
                last_completed_at: Some("2026-12-31T06:00:00Z".into()),
                last_completed_status: Some("finished-clean".into()),
                last_completed_corrected_errors: 0,
                last_completed_uncorrectable_errors: 0,
                pending_alerts: vec![BtrfsIntegrityAlert {
                    event_id: "fsid:uncorrectable:1".into(),
                    kind: "uncorrectable".into(),
                    occurred_at: "2026-12-01T06:00:00Z".into(),
                    corrected_errors: 0,
                    uncorrectable_errors: 2,
                    consecutive_failures: 0,
                    reason: None,
                }],
                ..BtrfsIntegrityStatus::default()
            },
            ..BtrfsFilesystemStatus::default()
        };
        let summary = integrity_summary_presentation(&status);
        assert_eq!(summary.title, tr("No errors found in the last check"));
        assert_eq!(
            summary.subtitle,
            tr("Earlier checks recorded data errors. Open Advanced settings for details.")
        );
        assert_eq!(summary.css_class, "warning");
        let details = integrity_diagnostics_body(&status);
        assert!(details.contains(&tr("Recorded integrity alerts")));
        assert!(details.contains("2"));
    }

    #[test]
    fn unreadable_state_shows_unavailable_not_never_checked() {
        let status = BtrfsFilesystemStatus {
            available: true,
            scrub: "never-run".into(),
            integrity: BtrfsIntegrityStatus {
                enabled: true,
                interval_days: 30,
                state_error: Some("Could not parse integrity state JSON".into()),
                ..BtrfsIntegrityStatus::default()
            },
            ..BtrfsFilesystemStatus::default()
        };
        let summary = integrity_summary_presentation(&status);
        assert_eq!(
            summary.title,
            tr("File system integrity status is unavailable")
        );
        assert!(
            summary
                .subtitle
                .contains("Could not parse integrity state JSON")
        );
        assert_eq!(summary.css_class, "warning");
        assert_eq!(last_check_label(&status.integrity), UNCHECKED_VALUE);
        assert_eq!(next_due_label(&status.integrity), UNCHECKED_VALUE);
        let details = integrity_diagnostics_body(&status);
        assert!(details.contains(&tr("File system integrity status is unavailable")));
        assert!(details.contains("Could not parse integrity state JSON"));
    }

    #[test]
    fn integrity_diagnostics_localizes_deferral_and_interruption_reasons() {
        let status = BtrfsFilesystemStatus {
            available: true,
            integrity: BtrfsIntegrityStatus {
                last_deferred_reason: Some("on_battery".into()),
                last_interrupted_reason: Some("read_only_filesystem".into()),
                ..BtrfsIntegrityStatus::default()
            },
            ..BtrfsFilesystemStatus::default()
        };
        let details = integrity_diagnostics_body(&status);
        assert!(!details.contains("on_battery"));
        assert!(!details.contains("read_only_filesystem"));
        assert!(details.contains(&tr("On battery power")));
        assert!(details.contains(&tr("File system is mounted read-only")));
    }
}
