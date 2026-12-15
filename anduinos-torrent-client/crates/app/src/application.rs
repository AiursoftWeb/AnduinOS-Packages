// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};
use std::sync::Arc;

use adw::prelude::*;
use adw::subclass::prelude::*;
use anduinos_torrent_engine::{EngineEvent, TorrentEngine};
use ashpd::desktop::background::Background;
use futures::StreamExt;
use gtk::{gdk, gio, glib};
use log::{debug, info, warn};

use crate::config::{
    load_settings, read_session_config, resume_data_dir, APP_ID, APP_NAME, VERSION,
};
use crate::format::format_speed;
use crate::i18n::{i18n, i18n_f};
use crate::tray::{TrayAction, TrayHandle};
use crate::window::{AtcWindow, PendingAddRequest};

const INCOMING_TRANSFER_NOTIF_ID: &str = "incoming-transfer";

/// Normalizes a BitTorrent magnet URI, including GLib/GVfs `GFile` forms such as
/// `magnet:///?xt=...` produced when `GApplication` parses `%U` command-line arguments.
pub fn normalize_magnet_uri(uri: &str) -> Option<String> {
    let trimmed = uri.trim();
    let rest = trimmed
        .get(..7)
        .filter(|prefix| prefix.eq_ignore_ascii_case("magnet:"))
        .map(|_| &trimmed[7..])?;
    let after_slashes = rest.trim_start_matches('/');
    if after_slashes.starts_with('?') && after_slashes.len() > 1 {
        Some(format!("magnet:{after_slashes}"))
    } else {
        None
    }
}

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct AtcApplication {
        pub engine: RefCell<Option<Arc<TorrentEngine>>>,
        pub settings: RefCell<Option<gio::Settings>>,
        pub main_window: RefCell<Option<AtcWindow>>,
        pub background_hold: RefCell<Option<gio::ApplicationHoldGuard>>,
        pub tray: RefCell<Option<TrayHandle>>,
        pub pending_activation_token: RefCell<Option<String>>,
        pub portal_granted: Cell<bool>,
        pub portal_in_flight: Cell<bool>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for AtcApplication {
        const NAME: &'static str = "AtcApplication";
        type Type = super::AtcApplication;
        type ParentType = adw::Application;
    }

    impl ObjectImpl for AtcApplication {}

    impl ApplicationImpl for AtcApplication {
        fn startup(&self) {
            self.parent_startup();
            let obj = self.obj();

            // Initialize GSettings, libtorrent engine, tray, and signal handlers ONLY
            // inside startup(), which GIO runs exclusively in the primary instance.
            // Secondary invocations forwarding .torrent/magnet: open() exit without
            // spawning a duplicate libtorrent session or touching resume_data_dir().
            let settings = load_settings();
            let session_config = read_session_config(&settings);
            let engine = Arc::new(
                TorrentEngine::start_with_config(resume_data_dir(), session_config)
                    .expect("Failed to start libtorrent engine"),
            );
            self.settings.replace(Some(settings));
            self.engine.replace(Some(engine));

            obj.setup_actions();
            obj.setup_accels();
            obj.setup_unix_signals();
            obj.setup_tray();
            obj.setup_engine_event_loop();

            gtk::Window::set_default_icon_name(APP_ID);

            let provider = gtk::CssProvider::new();
            provider.connect_parsing_error(|_, section, err| {
                warn!("CSS parse error ({:?}): {err}", section.start_location());
            });
            provider.load_from_resource("/com/anduinos/TorrentClient/style.css");
            if let Some(display) = gdk::Display::default() {
                gtk::style_context_add_provider_for_display(
                    &display,
                    &provider,
                    gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
                );
            }
        }

        fn activate(&self) {
            self.obj().present_main_window();
        }

        fn open(&self, files: &[gio::File], _hint: &str) {
            let app = self.obj();
            let win = app.present_main_window();
            let mut requests = Vec::new();
            for file in files {
                let uri = file.uri();
                if let Some(magnet) = normalize_magnet_uri(uri.as_str()) {
                    requests.push(PendingAddRequest::Magnet(magnet));
                } else if let Some(path) = file.path() {
                    requests.push(PendingAddRequest::from_torrent_path(path));
                }
            }
            if !requests.is_empty() {
                win.enqueue_add_requests(requests);
                // On Wayland, browsers launching magnet: links often omit an xdg-activation
                // token, causing GNOME Shell to leave the window in the background. If we still
                // lack foreground focus shortly after open(), offer a clickable notification
                // whose activation carries a valid compositor token.
                let weak_app = app.downgrade();
                let weak_win = win.downgrade();
                glib::timeout_add_local_once(
                    std::time::Duration::from_millis(400),
                    move || {
                        if let (Some(app), Some(win)) = (weak_app.upgrade(), weak_win.upgrade()) {
                            if !win.is_active() {
                                let notif = gio::Notification::new(&i18n("Ready to Add Transfer"));
                                notif.set_body(Some(&i18n(
                                    "Click to bring Torrent Client to the front and confirm your transfer.",
                                )));
                                notif.set_default_action("app.present");
                                app.send_notification(Some(INCOMING_TRANSFER_NOTIF_ID), &notif);
                            }
                        }
                    },
                );
            }
        }

        fn shutdown(&self) {
            info!("Shutting down AnduinOS Torrent Client cleanly...");
            self.tray.replace(None);
            self.background_hold.replace(None);
            if let Some(engine) = self.engine.borrow_mut().take() {
                engine.shutdown();
            }
            self.parent_shutdown();
        }
    }

    impl GtkApplicationImpl for AtcApplication {}
    impl AdwApplicationImpl for AtcApplication {}
}

glib::wrapper! {
    pub struct AtcApplication(ObjectSubclass<imp::AtcApplication>)
        @extends gio::Application, gtk::Application, adw::Application,
        @implements gio::ActionGroup, gio::ActionMap;
}

impl Default for AtcApplication {
    fn default() -> Self {
        glib::Object::builder()
            .property("application-id", APP_ID)
            .property("flags", gio::ApplicationFlags::HANDLES_OPEN)
            .property("resource-base-path", "/com/anduinos/TorrentClient")
            .build()
    }
}

impl AtcApplication {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn engine(&self) -> Arc<TorrentEngine> {
        self.imp()
            .engine
            .borrow()
            .as_ref()
            .expect("AtcApplication engine is initialized during startup")
            .clone()
    }

    pub fn settings(&self) -> gio::Settings {
        self.imp()
            .settings
            .borrow()
            .as_ref()
            .expect("AtcApplication settings are initialized during startup")
            .clone()
    }

    pub fn is_window_visible(&self) -> bool {
        self.imp()
            .main_window
            .borrow()
            .as_ref()
            .is_some_and(|w| w.is_visible())
    }

    pub fn present_main_window(&self) -> AtcWindow {
        // Leaving background mode when window is presented again
        self.imp().background_hold.replace(None);

        let win = if let Some(existing) = self.imp().main_window.borrow().clone() {
            existing
        } else {
            let created = AtcWindow::new(self);
            created.connect_is_active_notify(glib::clone!(
                #[weak(rename_to = app)]
                self,
                move |w| {
                    if w.is_active() {
                        app.withdraw_notification(INCOMING_TRANSFER_NOTIF_ID);
                    }
                }
            ));
            created.connect_destroy(glib::clone!(
                #[weak(rename_to = app)]
                self,
                move |_| {
                    if let Ok(mut slot) = app.imp().main_window.try_borrow_mut() {
                        *slot = None;
                    }
                    if let Some(tray) = app.imp().tray.borrow().as_ref() {
                        tray.set_window_visible(false);
                    }
                }
            ));
            self.imp().main_window.replace(Some(created.clone()));
            created
        };

        if let Some(token) = self.imp().pending_activation_token.borrow_mut().take() {
            win.set_startup_id(&token);
        }

        win.set_visible(true);
        win.present();
        if win.is_active() {
            self.withdraw_notification(INCOMING_TRANSFER_NOTIF_ID);
        }
        if let Some(tray) = self.imp().tray.borrow().as_ref() {
            tray.set_window_visible(true);
        }
        if let Some(engine) = self.imp().engine.borrow().as_ref() {
            engine.refresh_now();
        }
        win
    }

    pub fn hide_to_tray(&self) {
        self.enter_background_mode();
        if let Some(win) = self.imp().main_window.borrow().clone() {
            win.set_visible(false);
        }
        if let Some(tray) = self.imp().tray.borrow().as_ref() {
            tray.set_window_visible(false);
        }
    }

    pub fn toggle_main_window(&self) {
        if self.is_window_visible() {
            self.hide_to_tray();
            return;
        }
        self.present_main_window();
    }

    pub fn enter_background_mode(&self) {
        if self.imp().background_hold.borrow().is_none() {
            self.imp().background_hold.replace(Some(self.hold()));
        }
        self.request_background_portal();
    }

    pub fn quit_cleanly(&self) {
        self.imp().tray.replace(None);
        self.imp().background_hold.replace(None);
        let win = self.imp().main_window.borrow_mut().take();
        if let Some(win) = win {
            win.allow_force_close();
            win.destroy();
        }
        self.quit();
    }

    fn setup_actions(&self) {
        let quit = gio::ActionEntry::builder("quit")
            .activate(|app: &AtcApplication, _, _| {
                app.quit_cleanly();
            })
            .build();

        let about = gio::ActionEntry::builder("about")
            .activate(|app: &AtcApplication, _, _| {
                app.show_about();
            })
            .build();

        let present = gio::ActionEntry::builder("present")
            .activate(|app: &AtcApplication, _, _| {
                app.present_main_window();
            })
            .build();

        self.add_action_entries([quit, about, present]);
    }

    fn setup_accels(&self) {
        self.set_accels_for_action("app.quit", &["<primary>q"]);
        self.set_accels_for_action("win.close", &["<primary>w"]);
        self.set_accels_for_action("win.add-file", &["<primary>o"]);
        self.set_accels_for_action("win.add-magnet", &["<primary>l"]);
        self.set_accels_for_action("win.preferences", &["<primary>comma"]);
        self.set_accels_for_action("win.toggle-search", &["<primary>f"]);
    }

    fn setup_unix_signals(&self) {
        const G_PRIORITY_DEFAULT: i32 = 0;
        const SIGINT: i32 = 2;
        const SIGTERM: i32 = 15;

        unsafe extern "C" {
            fn g_unix_signal_add_full(
                priority: i32,
                signum: i32,
                function: unsafe extern "C" fn(*mut std::ffi::c_void) -> i32,
                user_data: *mut std::ffi::c_void,
                notify: Option<unsafe extern "C" fn(*mut std::ffi::c_void)>,
            ) -> u32;
        }

        unsafe extern "C" fn on_unix_signal(data: *mut std::ffi::c_void) -> i32 {
            let weak = unsafe { &*(data as *const glib::WeakRef<AtcApplication>) };
            if let Some(app) = weak.upgrade() {
                info!("Received termination signal, flushing resume data and exiting cleanly...");
                app.quit_cleanly();
            }
            0 // G_SOURCE_REMOVE
        }

        unsafe extern "C" fn drop_weak_app(data: *mut std::ffi::c_void) {
            unsafe {
                drop(Box::from_raw(data as *mut glib::WeakRef<AtcApplication>));
            }
        }

        for sig in [SIGINT, SIGTERM] {
            let boxed = Box::into_raw(Box::new(self.downgrade()));
            unsafe {
                g_unix_signal_add_full(
                    G_PRIORITY_DEFAULT,
                    sig,
                    on_unix_signal,
                    boxed.cast(),
                    Some(drop_weak_app),
                );
            }
        }
    }

    fn setup_tray(&self) {
        let (tx, rx) = async_channel::unbounded::<TrayAction>();

        glib::MainContext::default().spawn_local(glib::clone!(
            #[weak(rename_to = app)]
            self,
            async move {
                let handle = TrayHandle::start(tx, app.is_window_visible()).await;
                handle.set_window_visible(app.is_window_visible());
                app.imp().tray.replace(Some(handle));
            }
        ));

        glib::MainContext::default().spawn_local(glib::clone!(
            #[weak(rename_to = app)]
            self,
            async move {
                let mut stream = std::pin::pin!(rx);
                while let Some(action) = stream.next().await {
                    match action {
                        TrayAction::ActivationToken(token) => {
                            app.imp().pending_activation_token.replace(Some(token));
                        }
                        TrayAction::ToggleWindow => app.toggle_main_window(),
                        TrayAction::ResumeAll => {
                            if let Some(win) = app.imp().main_window.borrow().as_ref() {
                                let _ = WidgetExt::activate_action(win, "win.resume-all", None);
                            }
                        }
                        TrayAction::PauseAll => {
                            if let Some(win) = app.imp().main_window.borrow().as_ref() {
                                let _ = WidgetExt::activate_action(win, "win.pause-all", None);
                            }
                        }
                        TrayAction::Quit => app.quit_cleanly(),
                    }
                }
            }
        ));
    }

    fn setup_engine_event_loop(&self) {
        let rx = self.engine().event_receiver();
        glib::MainContext::default().spawn_local(glib::clone!(
            #[weak(rename_to = app)]
            self,
            async move {
                let mut stream = std::pin::pin!(rx);
                while let Some(event) = stream.next().await {
                    app.handle_engine_event(event);
                }
            }
        ));
    }

    fn handle_engine_event(&self, event: EngineEvent) {
        match event {
            EngineEvent::Snapshot {
                torrents,
                selected_details,
            } => {
                if let Some(tray) = self.imp().tray.borrow().as_ref() {
                    let dl: i64 = torrents.iter().map(|t| t.download_rate.max(0) as i64).sum();
                    let ul: i64 = torrents.iter().map(|t| t.upload_rate.max(0) as i64).sum();
                    let dl_s = format_speed(dl);
                    let ul_s = format_speed(ul);
                    let count = torrents.len();
                    let count_s = count.to_string();
                    let tooltip = if count == 1 {
                        i18n_f(
                            "↓ {dl} · ↑ {ul} · {count} transfer",
                            &[("dl", &dl_s), ("ul", &ul_s), ("count", &count_s)],
                        )
                    } else {
                        i18n_f(
                            "↓ {dl} · ↑ {ul} · {count} transfers",
                            &[("dl", &dl_s), ("ul", &ul_s), ("count", &count_s)],
                        )
                    };
                    tray.update_tooltip(tooltip);
                }
                if let Some(win) = self.imp().main_window.borrow().as_ref() {
                    win.apply_snapshot(torrents, selected_details);
                }
            }
            EngineEvent::TorrentFinished {
                info_hash,
                name,
                save_path: _,
                auto_seeded,
            } => {
                info!("Download completed (auto_seeded={auto_seeded}): {name}");
                let notif = gio::Notification::new(&i18n("Download Complete"));
                let body = if auto_seeded {
                    i18n_f(
                        "{name} has finished downloading and is now seeding.",
                        &[("name", &name)],
                    )
                } else {
                    i18n_f("{name} has finished downloading.", &[("name", &name)])
                };
                notif.set_body(Some(&body));
                notif.set_default_action("app.present");
                self.send_notification(Some(&format!("finished-{info_hash}")), &notif);

                if let Some(win) = self.imp().main_window.borrow().as_ref() {
                    if win.is_visible() {
                        win.show_toast(&i18n_f("Completed: {name}", &[("name", &name)]));
                    }
                }
            }
            EngineEvent::MetadataReceived { name, .. } => {
                debug!("Metadata received for {name}");
            }
            EngineEvent::Error { name, message, .. } => {
                warn!("Transfer error for {name}: {message}");
                if let Some(win) = self.imp().main_window.borrow().as_ref() {
                    if win.is_visible() {
                        win.show_toast(&format!("{name}: {message}"));
                    }
                }
            }
        }
    }

    fn request_background_portal(&self) {
        let imp = self.imp();
        if imp.portal_granted.get() || imp.portal_in_flight.replace(true) {
            return;
        }
        // Do NOT export a Wayland WindowIdentifier while hiding/unmapping the window,
        // as zxdg_exporter_v2 on an unmapping surface triggers Wayland Error 71.
        glib::MainContext::default().spawn_local(glib::clone!(
            #[weak(rename_to = app)]
            self,
            async move {
                let reason = i18n("Continuing active BitTorrent downloads and seeding");
                let res = Background::request()
                    .reason(reason.as_str())
                    .auto_start(false)
                    .send()
                    .await;

                app.imp().portal_in_flight.set(false);
                match res {
                    Ok(_) => {
                        app.imp().portal_granted.set(true);
                        debug!("Background portal permission granted");
                    }
                    Err(e) => {
                        warn!(
                            "Background portal request failed (continuing with hold guard): {e}"
                        )
                    }
                }
            }
        ));
    }

    fn show_about(&self) {
        let dialog = adw::AboutDialog::builder()
            .application_icon(APP_ID)
            .application_name(i18n(APP_NAME))
            .developer_name("AnduinOS Team")
            .version(VERSION)
            .website("https://www.anduinos.com/")
            .license_type(gtk::License::Gpl30)
            .comments(i18n("A clean, single-process BitTorrent client powered by GTK4, libadwaita, and libtorrent-rasterbar."))
            .build();

        if let Some(win) = self.active_window() {
            dialog.present(Some(&win));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn magnet_uri_detection_and_normalization_handles_gio_mangled_uris() {
        let canonical = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Test";
        assert_eq!(
            normalize_magnet_uri(canonical).as_deref(),
            Some(canonical)
        );
        assert_eq!(
            normalize_magnet_uri("  MAGNET:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Test  ")
                .as_deref(),
            Some(canonical)
        );
        // GLib GFile::new_for_commandline_arg("magnet:?...") rewrites to "magnet:///?..."
        assert_eq!(
            normalize_magnet_uri("magnet:///?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Test")
                .as_deref(),
            Some(canonical)
        );
        assert_eq!(
            normalize_magnet_uri("magnet://?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Test")
                .as_deref(),
            Some(canonical)
        );
        assert_eq!(
            normalize_magnet_uri("magnet:/?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Test")
                .as_deref(),
            Some(canonical)
        );
        assert!(normalize_magnet_uri("https://example.com/file.torrent").is_none());
        assert!(normalize_magnet_uri("种子测试链接内容").is_none());
        assert!(normalize_magnet_uri("magnet:").is_none());
        assert!(normalize_magnet_uri("magnet:?").is_none());
        assert!(normalize_magnet_uri("magnet:///").is_none());
        assert!(normalize_magnet_uri("").is_none());
    }
}
