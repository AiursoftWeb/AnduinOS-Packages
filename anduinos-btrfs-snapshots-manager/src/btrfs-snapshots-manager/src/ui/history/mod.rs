pub mod browser;
pub mod compare;
pub mod diff;
pub mod model;
pub mod preview;
pub mod restore;
pub mod timeline;

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

use adw::prelude::*;
use gtk::{gio, glib};
use libadwaita as adw;

use crate::dbus_client::{PersonalDirectoryEntry, SnapshotsManagerHelperClient};
use crate::file_history_request::{HistoryScope, HistoryTarget, HistoryTargetKind};
use crate::i18n::tr;

pub fn show_snapshot_browser(parent: &adw::ApplicationWindow, id: &str, title: &str) {
    browser::show_browser(parent, BrowserScope::Home, id, title, "", None);
}

pub fn show_system_snapshot_browser(parent: &adw::ApplicationWindow, id: &str, title: &str) {
    let weak_parent = parent.downgrade();
    let id = id.to_string();
    let title = title.to_string();
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(move || {
            SnapshotsManagerHelperClient::new()
                .and_then(|client| client.begin_system_history_browse())
        })
        .await
        .map_err(|_| anyhow::anyhow!("System snapshot authorization stopped unexpectedly"))
        .and_then(|result| result);
        let Some(parent) = weak_parent.upgrade() else {
            return;
        };
        match result {
            Ok(token) => browser::show_browser(
                &parent,
                BrowserScope::System(Arc::new(SystemBrowserLease::new_multi(token))),
                &id,
                &title,
                "",
                None,
            ),
            Err(error) => {
                let dialog = adw::MessageDialog::new(
                    Some(&parent),
                    Some(&tr("Could Not Browse System Snapshot")),
                    Some(&error.to_string()),
                );
                dialog.add_response("close", &tr("Close"));
                dialog.present();
            }
        }
    });
}

pub fn show_target(app: &adw::Application, target: HistoryTarget) {
    match (target.scope, target.kind) {
        (HistoryScope::Home, HistoryTargetKind::File) => timeline::show_target(app, target),
        (HistoryScope::Home, HistoryTargetKind::Directory) => {
            browser::show_home_folder_for_app(app, target.relative_path);
        }
        (HistoryScope::System, HistoryTargetKind::File) => {
            timeline::show_system_target(app, target, None);
        }
        (HistoryScope::System, HistoryTargetKind::Directory) => {
            browser::show_system_folder_for_app(app, target.relative_path);
        }
    }
}

pub fn build_smoke_browser_window(parent: &adw::ApplicationWindow) -> adw::Window {
    browser::build_smoke_window(parent)
}

pub fn build_smoke_deleted_browser_window(parent: &adw::ApplicationWindow) -> adw::Window {
    browser::build_smoke_deleted_window(parent)
}

pub fn build_smoke_timeline_window(app: &adw::Application) -> adw::Window {
    timeline::build_smoke_window(app)
}

pub fn build_smoke_system_timeline_window(app: &adw::Application) -> adw::Window {
    timeline::build_smoke_system_window(app)
}

#[derive(Clone)]
pub(crate) enum BrowserScope {
    Home,
    System(Arc<SystemBrowserLease>),
}

impl BrowserScope {
    pub(crate) fn is_home(&self) -> bool {
        matches!(self, Self::Home)
    }

    pub(crate) fn supports_snapshot_switching(&self) -> bool {
        match self {
            Self::Home => true,
            Self::System(lease) => lease.multi_snapshot,
        }
    }

    pub(crate) fn authorize_export(
        &self,
        client: &SnapshotsManagerHelperClient,
        snapshot_id: &str,
    ) -> anyhow::Result<Self> {
        match self {
            Self::Home => Ok(Self::Home),
            Self::System(_) => client
                .begin_system_snapshot_browse(snapshot_id.to_string())
                .map(|token| Self::System(Arc::new(SystemBrowserLease::new_single(token)))),
        }
    }

    pub(crate) fn browser_path(&self, relative: &str) -> String {
        match self {
            Self::Home if relative.is_empty() => "~/".into(),
            Self::Home => format!("~/{relative}"),
            Self::System(_) if relative.is_empty() => "/".into(),
            Self::System(_) => format!("/{relative}"),
        }
    }
}

pub(crate) struct SystemBrowserLease {
    pub(crate) token: String,
    pub(crate) multi_snapshot: bool,
    active_windows: AtomicUsize,
    released: AtomicBool,
}

impl SystemBrowserLease {
    pub(crate) fn new_single(token: String) -> Self {
        Self {
            token,
            multi_snapshot: false,
            active_windows: AtomicUsize::new(0),
            released: AtomicBool::new(false),
        }
    }

    pub(crate) fn new_multi(token: String) -> Self {
        Self {
            token,
            multi_snapshot: true,
            active_windows: AtomicUsize::new(0),
            released: AtomicBool::new(false),
        }
    }

    /// Track each open window sharing this lease so closing one window does
    /// not revoke access while a child browser or timeline window is still open.
    pub(crate) fn acquire_window(&self) {
        self.active_windows.fetch_add(1, Ordering::AcqRel);
    }

    pub(crate) fn release_window(&self) {
        let prev = self.active_windows.fetch_sub(1, Ordering::AcqRel);
        if prev <= 1 {
            self.release();
        }
    }

    pub(crate) fn release(&self) {
        if !self.released.swap(true, Ordering::AcqRel) {
            let token = self.token.clone();
            let _ = std::thread::Builder::new()
                .name("btrfs-snapshots-manager-browse-release".into())
                .spawn(move || {
                    if let Err(error) = SnapshotsManagerHelperClient::new()
                        .and_then(|client| client.end_system_snapshot_browse(token))
                    {
                        log::debug!("Could not release system browser lease: {error}");
                    }
                });
        }
    }
}

impl Drop for SystemBrowserLease {
    fn drop(&mut self) {
        self.release();
    }
}

pub(crate) fn list_files(
    client: &SnapshotsManagerHelperClient,
    scope: &BrowserScope,
    id: String,
    path: String,
) -> anyhow::Result<Vec<PersonalDirectoryEntry>> {
    match scope {
        BrowserScope::Home => client.list_personal_files(id, path),
        BrowserScope::System(lease) => {
            client.list_system_snapshot_files(lease.token.clone(), id, path)
        }
    }
}

pub(crate) fn export_file(
    client: &SnapshotsManagerHelperClient,
    scope: &BrowserScope,
    id: String,
    path: String,
) -> anyhow::Result<std::fs::File> {
    match scope {
        BrowserScope::Home => client.export_personal_file(id, path),
        BrowserScope::System(lease) => {
            client.export_system_snapshot_file(lease.token.clone(), id, path)
        }
    }
}

pub(crate) fn clear_list(list: &gtk::ListBox) {
    while let Some(child) = list.first_child() {
        list.remove(&child);
    }
}

pub(crate) fn error_dialog(window: &adw::Window, title: &str, message: &str) {
    let dialog = adw::MessageDialog::new(Some(window), Some(title), Some(message));
    dialog.add_response("close", &tr("Close"));
    dialog.present();
}

pub(crate) fn app_error_dialog(
    app: &adw::Application,
    title: &str,
    message: &str,
    hold: gio::ApplicationHoldGuard,
) {
    let dialog = adw::MessageDialog::new(None::<&gtk::Window>, Some(title), Some(message));
    dialog.set_application(Some(app));
    dialog.add_response("close", &tr("Close"));
    dialog.set_default_response(Some("close"));
    dialog.set_close_response("close");
    let hold_cell = std::cell::RefCell::new(Some(hold));
    dialog.connect_response(None, move |dlg, _| {
        dlg.close();
        hold_cell.borrow_mut().take();
    });
    dialog.present();
}
