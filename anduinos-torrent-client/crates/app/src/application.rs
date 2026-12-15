// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use adw::prelude::*;
use adw::subclass::prelude::*;
use anduinos_torrent_engine::{EngineEvent, TorrentEngine};
use ashpd::desktop::background::Background;
use futures::StreamExt;
use gtk::{gdk, gio, glib};
use log::{debug, info, warn};

use crate::config::{
    load_settings, read_proxy_settings, resume_data_dir, APP_ID, APP_NAME, VERSION,
};
use crate::format::format_speed;
use crate::i18n::{i18n, i18n_f};
use crate::tray::{TrayAction, TrayHandle};
use crate::window::AtcWindow;

mod imp {
    use super::*;

    pub struct AtcApplication {
        pub engine: Arc<TorrentEngine>,
        pub settings: gio::Settings,
        pub main_window: RefCell<Option<AtcWindow>>,
        pub background_hold: RefCell<Option<gio::ApplicationHoldGuard>>,
        pub tray: RefCell<Option<TrayHandle>>,
        pub pending_activation_token: RefCell<Option<String>>,
        pub portal_requested: Cell<bool>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for AtcApplication {
        const NAME: &'static str = "AtcApplication";
        type Type = super::AtcApplication;
        type ParentType = adw::Application;

        fn new() -> Self {
            let settings = load_settings();
            let engine = Arc::new(
                TorrentEngine::start(resume_data_dir())
                    .expect("Failed to start libtorrent engine"),
            );

            // Apply saved global speed limits and proxy settings immediately
            let dl_kib = settings.int("download-limit-kib");
            let ul_kib = settings.int("upload-limit-kib");
            engine.apply_global_limits(dl_kib * 1024, ul_kib * 1024);
            engine.apply_proxy(read_proxy_settings(&settings));

            Self {
                engine,
                settings,
                main_window: RefCell::new(None),
                background_hold: RefCell::new(None),
                tray: RefCell::new(None),
                pending_activation_token: RefCell::new(None),
                portal_requested: Cell::new(false),
            }
        }
    }

    impl ObjectImpl for AtcApplication {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.setup_actions();
            obj.setup_accels();
            obj.setup_unix_signals();
            obj.setup_tray();
            obj.setup_engine_event_loop();
        }
    }

    impl ApplicationImpl for AtcApplication {
        fn startup(&self) {
            self.parent_startup();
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
            for file in files {
                let uri = file.uri();
                if uri.starts_with("magnet:?") {
                    win.open_add_magnet_dialog(Some(uri.as_str()));
                } else if let Some(path) = file.path() {
                    win.open_add_file_dialog(Some(path));
                }
            }
        }

        fn shutdown(&self) {
            info!("Shutting down AnduinOS Torrent Client cleanly...");
            self.tray.replace(None);
            self.background_hold.replace(None);
            self.engine.shutdown();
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
        self.imp().engine.clone()
    }

    pub fn settings(&self) -> gio::Settings {
        self.imp().settings.clone()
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
        if let Some(tray) = self.imp().tray.borrow().as_ref() {
            tray.set_window_visible(true);
        }
        self.imp().engine.refresh_now();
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
        static QUIT_REQUESTED: AtomicBool = AtomicBool::new(false);

        extern "C" fn on_signal(_sig: i32) {
            QUIT_REQUESTED.store(true, Ordering::Relaxed);
        }

        unsafe extern "C" {
            fn signal(sig: i32, handler: extern "C" fn(i32)) -> usize;
        }

        // SIGINT (2) and SIGTERM (15): async-signal-safe flag -> graceful quit on GTK main loop
        unsafe {
            signal(2, on_signal);
            signal(15, on_signal);
        }

        glib::timeout_add_local(
            Duration::from_millis(250),
            glib::clone!(
                #[weak(rename_to = app)]
                self,
                #[upgrade_or]
                glib::ControlFlow::Break,
                move || {
                    if QUIT_REQUESTED.swap(false, Ordering::Relaxed) {
                        info!("Received termination signal, flushing resume data and exiting cleanly...");
                        app.quit_cleanly();
                        return glib::ControlFlow::Break;
                    }
                    glib::ControlFlow::Continue
                }
            ),
        );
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
        let rx = self.imp().engine.event_receiver();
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
                    let dl_s = format_speed(dl as i32);
                    let ul_s = format_speed(ul as i32);
                    let count_s = torrents.len().to_string();
                    tray.update_tooltip(i18n_f(
                        "↓ {dl} · ↑ {ul} · {count} transfers",
                        &[("dl", &dl_s), ("ul", &ul_s), ("count", &count_s)],
                    ));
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
        if self.imp().portal_requested.replace(true) {
            return;
        }
        // Do NOT export a Wayland WindowIdentifier while hiding/unmapping the window,
        // as zxdg_exporter_v2 on an unmapping surface triggers Wayland Error 71.
        glib::MainContext::default().spawn_local(async move {
            let reason = i18n("Continuing active BitTorrent downloads and seeding");
            let res = Background::request()
                .reason(reason.as_str())
                .auto_start(false)
                .send()
                .await;

            match res {
                Ok(_) => debug!("Background portal permission granted"),
                Err(e) => {
                    warn!("Background portal request failed (continuing with hold guard): {e}")
                }
            }
        });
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
