// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};
use std::sync::Arc;
use std::time::Duration;

use adw::prelude::*;
use adw::subclass::prelude::*;
use anduinos_torrent_engine::TorrentEngine;
use gtk::{gio, glib};

use crate::config::{
    effective_download_dir, kib_to_bps, read_proxy_password, read_proxy_settings,
    store_proxy_password,
};
use crate::i18n::i18n;

mod imp {
    use super::*;

    #[derive(Default, gtk::CompositeTemplate)]
    #[template(resource = "/com/anduinos/TorrentClient/preferences-dialog.ui")]
    pub struct PreferencesDialog {
        #[template_child]
        pub download_dir_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub choose_download_dir_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub dynamic_tinting_row: TemplateChild<adw::SwitchRow>,
        #[template_child]
        pub close_behavior_row: TemplateChild<adw::ComboRow>,
        #[template_child]
        pub global_dl_limit_row: TemplateChild<adw::SpinRow>,
        #[template_child]
        pub global_ul_limit_row: TemplateChild<adw::SpinRow>,
        #[template_child]
        pub proxy_server_group: TemplateChild<adw::PreferencesGroup>,
        #[template_child]
        pub proxy_type_row: TemplateChild<adw::ComboRow>,
        #[template_child]
        pub proxy_host_row: TemplateChild<adw::EntryRow>,
        #[template_child]
        pub proxy_port_row: TemplateChild<adw::SpinRow>,
        #[template_child]
        pub proxy_auth_group: TemplateChild<adw::PreferencesGroup>,
        #[template_child]
        pub proxy_username_row: TemplateChild<adw::EntryRow>,
        #[template_child]
        pub proxy_password_row: TemplateChild<adw::PasswordEntryRow>,
        #[template_child]
        pub proxy_privacy_group: TemplateChild<adw::PreferencesGroup>,
        #[template_child]
        pub proxy_peers_row: TemplateChild<adw::SwitchRow>,
        #[template_child]
        pub proxy_hostnames_row: TemplateChild<adw::SwitchRow>,

        pub settings: RefCell<Option<gio::Settings>>,
        pub engine: RefCell<Option<Arc<TorrentEngine>>>,
        pub loading: Cell<bool>,
        pub proxy_debounce: RefCell<Option<glib::SourceId>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for PreferencesDialog {
        const NAME: &'static str = "AtcPreferencesDialog";
        type Type = super::PreferencesDialog;
        type ParentType = adw::PreferencesDialog;

        fn class_init(klass: &mut Self::Class) {
            klass.bind_template();
        }

        fn instance_init(obj: &glib::subclass::InitializingObject<Self>) {
            obj.init_template();
        }
    }

    impl ObjectImpl for PreferencesDialog {}
    impl WidgetImpl for PreferencesDialog {}
    impl AdwDialogImpl for PreferencesDialog {}
    impl PreferencesDialogImpl for PreferencesDialog {}
}

glib::wrapper! {
    pub struct PreferencesDialog(ObjectSubclass<imp::PreferencesDialog>)
        @extends gtk::Widget, adw::Dialog, adw::PreferencesDialog,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl PreferencesDialog {
    pub fn new(settings: gio::Settings, engine: Arc<TorrentEngine>) -> Self {
        let obj: Self = glib::Object::new();
        {
            let imp = obj.imp();
            imp.settings.replace(Some(settings));
            imp.engine.replace(Some(engine));
        }
        obj.load_from_settings();
        obj.bind_signals();
        obj
    }

    fn load_from_settings(&self) {
        let imp = self.imp();
        let Some(settings) = imp.settings.borrow().clone() else {
            return;
        };

        imp.loading.set(true);

        let dir = effective_download_dir(&settings);
        imp.download_dir_row.set_subtitle(&dir.to_string_lossy());
        imp.dynamic_tinting_row
            .set_active(settings.boolean("dynamic-tinting"));

        let close_idx = match settings.string("close-behavior").as_str() {
            "background" => 1,
            "quit" => 2,
            _ => 0,
        };
        imp.close_behavior_row.set_selected(close_idx);

        imp.global_dl_limit_row
            .set_value(settings.int("download-limit-kib") as f64);
        imp.global_ul_limit_row
            .set_value(settings.int("upload-limit-kib") as f64);

        let proxy_idx = match settings.string("proxy-type").as_str() {
            "socks5" => 1,
            "http" => 2,
            _ => 0,
        };
        imp.proxy_type_row.set_selected(proxy_idx);
        imp.proxy_host_row
            .set_text(settings.string("proxy-host").as_str());
        imp.proxy_port_row
            .set_value(settings.int("proxy-port") as f64);
        imp.proxy_username_row
            .set_text(settings.string("proxy-username").as_str());
        imp.proxy_password_row
            .set_text(&read_proxy_password(&settings));
        imp.proxy_peers_row
            .set_active(settings.boolean("proxy-peer-connections"));
        imp.proxy_hostnames_row
            .set_active(settings.boolean("proxy-hostnames"));

        self.update_proxy_sensitivity(proxy_idx);
        imp.loading.set(false);
    }

    fn update_proxy_sensitivity(&self, proxy_idx: u32) {
        let imp = self.imp();
        let enabled = proxy_idx != 0;
        imp.proxy_host_row.set_sensitive(enabled);
        imp.proxy_port_row.set_sensitive(enabled);
        imp.proxy_auth_group.set_sensitive(enabled);
        imp.proxy_privacy_group.set_sensitive(enabled);

        let host_empty = imp.proxy_host_row.text().trim().is_empty();
        if enabled && host_empty {
            imp.proxy_host_row.add_css_class("error");
            imp.proxy_server_group
                .set_description(Some(&i18n("Enter a proxy host.")));
        } else {
            imp.proxy_host_row.remove_css_class("error");
            if proxy_idx == 2 {
                imp.proxy_server_group.set_description(Some(&i18n(
                    "Route BitTorrent traffic through an HTTP proxy. DHT is disabled.",
                )));
            } else {
                imp.proxy_server_group.set_description(Some(&i18n(
                    "Route BitTorrent traffic through a SOCKS5 or HTTP proxy.",
                )));
            }
        }
    }

    fn sync_proxy_to_engine(&self) {
        let imp = self.imp();
        if let Some(id) = imp.proxy_debounce.borrow_mut().take() {
            id.remove();
        }
        if imp.loading.get() {
            return;
        }
        let Some(settings) = imp.settings.borrow().clone() else {
            return;
        };

        let proxy_idx = imp.proxy_type_row.selected();
        let ptype = match proxy_idx {
            1 => "socks5",
            2 => "http",
            _ => "none",
        };
        let _ = settings.set_string("proxy-type", ptype);
        let _ = settings.set_string("proxy-host", imp.proxy_host_row.text().trim());
        let _ = settings.set_int("proxy-port", imp.proxy_port_row.value() as i32);
        let _ = settings.set_string("proxy-username", imp.proxy_username_row.text().as_str());
        store_proxy_password(&settings, imp.proxy_password_row.text().as_str());
        let _ = settings.set_boolean("proxy-peer-connections", imp.proxy_peers_row.is_active());
        let _ = settings.set_boolean("proxy-hostnames", imp.proxy_hostnames_row.is_active());

        self.update_proxy_sensitivity(proxy_idx);

        if let Some(engine) = imp.engine.borrow().as_ref() {
            engine.apply_proxy(read_proxy_settings(&settings));
        }
    }

    fn schedule_proxy_sync(&self) {
        let imp = self.imp();
        if imp.loading.get() {
            return;
        }
        if let Some(id) = imp.proxy_debounce.borrow_mut().take() {
            id.remove();
        }
        let source_id = glib::timeout_add_local_once(
            Duration::from_millis(400),
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move || {
                    this.imp().proxy_debounce.borrow_mut().take();
                    this.sync_proxy_to_engine();
                }
            ),
        );
        imp.proxy_debounce.replace(Some(source_id));
    }

    fn bind_signals(&self) {
        let imp = self.imp();

        imp.choose_download_dir_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let Some(settings) = this.imp().settings.borrow().clone() else {
                    return;
                };
                let dialog = gtk::FileDialog::builder()
                    .title(i18n("Choose Default Download Folder"))
                    .build();
                dialog.set_initial_folder(Some(&gio::File::for_path(effective_download_dir(
                    &settings,
                ))));
                let parent = this.root().and_downcast::<gtk::Window>();
                dialog.select_folder(
                    parent.as_ref(),
                    gio::Cancellable::NONE,
                    glib::clone!(
                        #[weak]
                        this,
                        move |res| {
                            if let Ok(folder) = res {
                                if let Some(path) = folder.path() {
                                    let path_str = path.to_string_lossy().to_string();
                                    let _ = settings.set_string("download-dir", &path_str);
                                    this.imp().download_dir_row.set_subtitle(&path_str);
                                }
                            }
                        }
                    ),
                );
            }
        ));

        imp.dynamic_tinting_row.connect_active_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |row| {
                if this.imp().loading.get() {
                    return;
                }
                if let Some(settings) = this.imp().settings.borrow().as_ref() {
                    let _ = settings.set_boolean("dynamic-tinting", row.is_active());
                }
            }
        ));

        imp.close_behavior_row.connect_selected_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |row| {
                if this.imp().loading.get() {
                    return;
                }
                if let Some(settings) = this.imp().settings.borrow().as_ref() {
                    let val = match row.selected() {
                        1 => "background",
                        2 => "quit",
                        _ => "ask",
                    };
                    let _ = settings.set_string("close-behavior", val);
                }
            }
        ));

        let sync_limits = glib::clone!(
            #[weak(rename_to = this)]
            self,
            move || {
                let imp = this.imp();
                if imp.loading.get() {
                    return;
                }
                let dl = imp.global_dl_limit_row.value() as i32;
                let ul = imp.global_ul_limit_row.value() as i32;
                if let Some(settings) = imp.settings.borrow().as_ref() {
                    let _ = settings.set_int("download-limit-kib", dl);
                    let _ = settings.set_int("upload-limit-kib", ul);
                }
                if let Some(engine) = imp.engine.borrow().as_ref() {
                    engine.apply_global_limits(kib_to_bps(dl), kib_to_bps(ul));
                }
            }
        );

        let sync_dl = sync_limits.clone();
        imp.global_dl_limit_row
            .connect_value_notify(move |_| sync_dl());
        imp.global_ul_limit_row
            .connect_value_notify(move |_| sync_limits());

        imp.proxy_type_row.connect_selected_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| this.sync_proxy_to_engine()
        ));
        imp.proxy_host_row.connect_changed(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| this.schedule_proxy_sync()
        ));
        imp.proxy_port_row.connect_value_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| this.schedule_proxy_sync()
        ));
        imp.proxy_username_row.connect_changed(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| this.schedule_proxy_sync()
        ));
        imp.proxy_password_row.connect_changed(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| this.schedule_proxy_sync()
        ));
        imp.proxy_peers_row.connect_active_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| this.sync_proxy_to_engine()
        ));
        imp.proxy_hostnames_row.connect_active_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| this.sync_proxy_to_engine()
        ));
        self.connect_closed(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                if this.imp().proxy_debounce.borrow().is_some() {
                    this.sync_proxy_to_engine();
                }
            }
        ));
    }
}
