use adw::prelude::*;
use gtk::{gio, glib};
use libadwaita as adw;

use crate::dbus_client::SnapshotsManagerHelperClient;
use crate::i18n::tr;

#[derive(Clone)]
struct SettingsWidgets {
    parent: glib::WeakRef<adw::ApplicationWindow>,
    toasts: glib::WeakRef<adw::ToastOverlay>,
    before_scheduled: adw::SwitchRow,
    after_success: adw::SwitchRow,
    after_cleanup: adw::SwitchRow,
    status: adw::ActionRow,
    status_icon: gtk::Image,
    save: gtk::Button,
}

#[derive(Clone)]
pub struct SettingsPage {
    root: gtk::ScrolledWindow,
    widgets: SettingsWidgets,
}

impl SettingsPage {
    pub fn new(parent: &adw::ApplicationWindow, toasts: &adw::ToastOverlay) -> Self {
        let scrolled = gtk::ScrolledWindow::new();
        scrolled.set_overlay_scrolling(false);
        scrolled.set_hscrollbar_policy(gtk::PolicyType::Never);
        scrolled.set_vscrollbar_policy(gtk::PolicyType::Automatic);
        scrolled.set_vexpand(true);

        let container = gtk::Box::new(gtk::Orientation::Vertical, 22);
        container.set_margin_top(16);
        container.set_margin_bottom(28);
        container.set_margin_start(22);
        container.set_margin_end(22);

        let notifications = adw::PreferencesGroup::new();
        notifications.set_title(&tr("Notifications"));
        let before_scheduled = adw::SwitchRow::new();
        before_scheduled.set_title(&tr("Notify before a scheduled snapshot"));
        let after_success = adw::SwitchRow::new();
        after_success.set_title(&tr("Notify after any snapshot succeeds"));
        let after_cleanup = adw::SwitchRow::new();
        after_cleanup.set_title(&tr("Notify after automatic cleanup removes snapshots"));
        after_cleanup.set_subtitle(&tr("Limited to one notification per minute"));
        notifications.add(&before_scheduled);
        notifications.add(&after_success);
        notifications.add(&after_cleanup);
        let failures = adw::ActionRow::new();
        failures.set_title(&tr("Failure notifications"));
        failures.set_subtitle(&tr("Always on"));
        failures.add_suffix(&gtk::Image::from_icon_name("object-select-symbolic"));
        notifications.add(&failures);
        container.append(&notifications);

        let service = adw::PreferencesGroup::new();
        service.set_title(&tr("Background Service"));
        let status = adw::ActionRow::new();
        status.set_title(&tr("Checking…"));
        status.set_subtitle(&tr(
            "The automatic snapshot infrastructure cannot be disabled here.",
        ));
        let status_icon = gtk::Image::from_icon_name("content-loading-symbolic");
        status.add_prefix(&status_icon);
        service.add(&status);
        container.append(&service);

        let save = gtk::Button::with_label(&tr("Save Settings"));
        save.add_css_class("suggested-action");
        save.add_css_class("bsm-pill-btn");
        save.set_halign(gtk::Align::End);
        save.set_sensitive(false);
        container.append(&save);

        let about_group = adw::PreferencesGroup::new();
        let about_row = adw::ActionRow::new();
        about_row.set_title(&tr("About Disk Snapshots Manager"));
        about_row.set_subtitle(env!("CARGO_PKG_VERSION"));
        about_row.set_activatable(true);
        let app_icon = gtk::Image::from_icon_name(crate::application::APP_ID);
        app_icon.set_pixel_size(24);
        about_row.add_prefix(&app_icon);
        let chevron = gtk::Image::from_icon_name("go-next-symbolic");
        chevron.add_css_class("dim-label");
        about_row.add_suffix(&chevron);
        about_row.set_action_name(Some("app.about"));
        about_group.add(&about_row);
        container.append(&about_group);

        let clamp = adw::Clamp::new();
        clamp.set_maximum_size(880);
        clamp.set_child(Some(&container));
        scrolled.set_child(Some(&clamp));

        let widgets = SettingsWidgets {
            parent: parent.downgrade(),
            toasts: toasts.downgrade(),
            before_scheduled,
            after_success,
            after_cleanup,
            status,
            status_icon,
            save,
        };

        set_sensitive(&widgets, false);
        connect_save(&widgets);

        Self {
            root: scrolled,
            widgets,
        }
    }

    pub fn widget(&self) -> &gtk::Widget {
        self.root.upcast_ref()
    }

    pub fn refresh(&self) {
        set_sensitive(&self.widgets, false);
        let w = self.widgets.clone();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(|| {
                SnapshotsManagerHelperClient::new().and_then(|client| {
                    Ok((
                        client.get_automation_config()?,
                        client.get_scheduler_status()?,
                    ))
                })
            })
            .await
            .map_err(|_| anyhow::anyhow!("The settings query stopped unexpectedly"))
            .and_then(|result| result);

            if w.parent.upgrade().is_none() {
                return;
            }
            match result {
                Ok((automation, scheduler)) => {
                    w.before_scheduled
                        .set_active(automation.notifications.notify_before_scheduled);
                    w.after_success
                        .set_active(automation.notifications.notify_after_success);
                    w.after_cleanup
                        .set_active(automation.notifications.notify_after_cleanup);
                    set_sensitive(&w, true);
                    w.status
                        .set_title(&tr("Automatic snapshot service is available"));
                    w.status.set_subtitle(&scheduler);
                    w.status_icon
                        .set_icon_name(Some("object-select-symbolic"));
                    w.status_icon.remove_css_class("warning");
                    w.status_icon.add_css_class("success");
                }
                Err(problem) => {
                    w.status
                        .set_title(&tr("Automatic snapshot service needs attention"));
                    w.status.set_subtitle(&problem.to_string());
                    w.status_icon
                        .set_icon_name(Some("dialog-warning-symbolic"));
                    w.status_icon.remove_css_class("success");
                    w.status_icon.add_css_class("warning");
                }
            }
        });
    }
}

fn connect_save(widgets: &SettingsWidgets) {
    let w = widgets.clone();
    widgets.save.connect_clicked(move |button| {
        button.set_sensitive(false);
        let notify_before = w.before_scheduled.is_active();
        let notify_after = w.after_success.is_active();
        let notify_cleanup = w.after_cleanup.is_active();
        button.set_label(&tr("Saving…"));
        let w = w.clone();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(move || -> anyhow::Result<()> {
                let client = SnapshotsManagerHelperClient::new()?;
                let mut automation = client.get_automation_config()?;
                automation.notifications.notify_before_scheduled = notify_before;
                automation.notifications.notify_after_success = notify_after;
                automation.notifications.notify_after_cleanup = notify_cleanup;
                let saved = client.save_automation_config(&automation)?;
                if !saved.0 {
                    anyhow::bail!(saved.1);
                }
                let timer = client.restart_scheduler()?;
                if !timer.0 {
                    anyhow::bail!(timer.1);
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

fn set_sensitive(widgets: &SettingsWidgets, sensitive: bool) {
    widgets.before_scheduled.set_sensitive(sensitive);
    widgets.after_success.set_sensitive(sensitive);
    widgets.after_cleanup.set_sensitive(sensitive);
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
