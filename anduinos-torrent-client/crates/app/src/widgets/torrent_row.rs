// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};

use anduinos_torrent_engine::TorrentState;
use gtk::{gdk, gio, glib};
use gtk::prelude::*;
use gtk::subclass::prelude::*;

use crate::format::{effective_target_size, format_bytes, format_eta, format_percent, format_speed};
use crate::i18n::{i18n, i18n_f};
use crate::model::TorrentObject;
use crate::window::is_torrent_completed;

#[derive(Debug, Clone)]
pub enum RowAction {
    TogglePause { hash: String, is_paused: bool },
    ForceReannounce(String),
    ForceRecheck(String),
    Redownload { hash: String, name: String },
    Inspect(String),
    OpenFolder { save_path: String, name: String },
    CopyMagnet(String),
    RemoveKeepFiles { hash: String, name: String },
    RemoveWithFiles { hash: String, name: String },
}

type ActionCallback = Box<dyn Fn(RowAction)>;

mod imp {
    use super::*;

    #[derive(Default, gtk::CompositeTemplate)]
    #[template(resource = "/com/anduinos/TorrentClient/torrent-row.ui")]
    pub struct TorrentRow {
        #[template_child]
        pub select_check: TemplateChild<gtk::CheckButton>,
        #[template_child]
        pub state_icon: TemplateChild<gtk::Image>,
        #[template_child]
        pub title_label: TemplateChild<gtk::Inscription>,
        #[template_child]
        pub state_pill: TemplateChild<gtk::Label>,
        #[template_child]
        pub percent_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub progress_bar: TemplateChild<gtk::ProgressBar>,
        #[template_child]
        pub meta_label: TemplateChild<gtk::Inscription>,
        #[template_child]
        pub toggle_pause_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub open_folder_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub more_btn: TemplateChild<gtk::MenuButton>,

        pub bound_object: RefCell<Option<TorrentObject>>,
        pub revision_handler: RefCell<Option<glib::SignalHandlerId>>,
        pub selected_handler: RefCell<Option<glib::SignalHandlerId>>,
        pub context_popover: RefCell<Option<gtk::PopoverMenu>>,
        pub updating_check: Cell<bool>,
        pub on_action: RefCell<Option<ActionCallback>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for TorrentRow {
        const NAME: &'static str = "AtcTorrentRow";
        type Type = super::TorrentRow;
        type ParentType = gtk::Box;

        fn class_init(klass: &mut Self::Class) {
            klass.bind_template();
        }

        fn instance_init(obj: &glib::subclass::InitializingObject<Self>) {
            obj.init_template();
        }
    }

    impl ObjectImpl for TorrentRow {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_interactions();
        }

        fn dispose(&self) {
            self.obj().unbind();
            if let Some(pop) = self.context_popover.borrow_mut().take() {
                pop.unparent();
            }
        }
    }

    impl WidgetImpl for TorrentRow {}
    impl BoxImpl for TorrentRow {}
}

glib::wrapper! {
    pub struct TorrentRow(ObjectSubclass<imp::TorrentRow>)
        @extends gtk::Widget, gtk::Box,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget, gtk::Orientable;
}

impl Default for TorrentRow {
    fn default() -> Self {
        Self::new()
    }
}

impl TorrentRow {
    pub fn new() -> Self {
        glib::Object::new()
    }

    pub fn set_selection_mode(&self, active: bool) {
        self.imp().select_check.set_visible(active);
    }

    pub fn connect_action<F: Fn(RowAction) + 'static>(&self, f: F) {
        self.imp().on_action.replace(Some(Box::new(f)));
    }

    fn emit_action(&self, action: RowAction) {
        if let Some(cb) = self.imp().on_action.borrow().as_ref() {
            cb(action);
        }
    }

    fn build_context_menu(&self) -> gio::Menu {
        let pause_label = if let Some(obj) = self.imp().bound_object.borrow().as_ref() {
            let s = obj.summary();
            if s.is_paused {
                if is_torrent_completed(&s) {
                    i18n("Start Seeding")
                } else {
                    i18n("Resume")
                }
            } else if s.state == TorrentState::Seeding {
                i18n("Stop Seeding")
            } else {
                i18n("Pause")
            }
        } else {
            i18n("Pause / Resume")
        };

        let menu = gio::Menu::new();

        let s1 = gio::Menu::new();
        s1.append(Some(&pause_label), Some("row.toggle-pause"));
        s1.append(Some(&i18n("Force Reannounce")), Some("row.reannounce"));
        s1.append(Some(&i18n("Force Recheck")), Some("row.recheck"));
        s1.append(Some(&i18n("Redownload…")), Some("row.redownload"));
        menu.append_section(None, &s1);

        let s2 = gio::Menu::new();
        s2.append(Some(&i18n("Show Details")), Some("row.inspect"));
        s2.append(Some(&i18n("Open Save Folder")), Some("row.open-folder"));
        s2.append(Some(&i18n("Copy Magnet Link")), Some("row.copy-magnet"));
        menu.append_section(None, &s2);

        let s3 = gio::Menu::new();
        s3.append(Some(&i18n("Remove from List")), Some("row.remove"));
        s3.append(
            Some(&i18n("Remove & Delete Files…")),
            Some("row.remove-with-files"),
        );
        menu.append_section(None, &s3);

        menu
    }

    fn setup_interactions(&self) {
        let imp = self.imp();

        // Action group for both right-click PopoverMenu and the ⋯ MenuButton
        let group = gio::SimpleActionGroup::new();

        let add_act = |name: &str, f: Box<dyn Fn(&TorrentRow)>| {
            let act = gio::SimpleAction::new(name, None);
            act.connect_activate(glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |_, _| {
                    f(&this);
                }
            ));
            group.add_action(&act);
        };

        add_act(
            "toggle-pause",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    let s = obj.summary();
                    row.emit_action(RowAction::TogglePause {
                        hash: s.info_hash,
                        is_paused: s.is_paused,
                    });
                }
            }),
        );
        add_act(
            "reannounce",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    row.emit_action(RowAction::ForceReannounce(obj.info_hash()));
                }
            }),
        );
        add_act(
            "recheck",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    row.emit_action(RowAction::ForceRecheck(obj.info_hash()));
                }
            }),
        );
        add_act(
            "redownload",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    row.emit_action(RowAction::Redownload {
                        hash: obj.info_hash(),
                        name: obj.name(),
                    });
                }
            }),
        );
        add_act(
            "inspect",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    row.emit_action(RowAction::Inspect(obj.info_hash()));
                }
            }),
        );
        add_act(
            "open-folder",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    let s = obj.summary();
                    row.emit_action(RowAction::OpenFolder {
                        save_path: s.save_path,
                        name: s.name,
                    });
                }
            }),
        );
        add_act(
            "copy-magnet",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    row.emit_action(RowAction::CopyMagnet(obj.summary().magnet_uri));
                }
            }),
        );
        add_act(
            "remove",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    row.emit_action(RowAction::RemoveKeepFiles {
                        hash: obj.info_hash(),
                        name: obj.name(),
                    });
                }
            }),
        );
        add_act(
            "remove-with-files",
            Box::new(|row| {
                if let Some(obj) = row.imp().bound_object.borrow().as_ref() {
                    row.emit_action(RowAction::RemoveWithFiles {
                        hash: obj.info_hash(),
                        name: obj.name(),
                    });
                }
            }),
        );

        self.insert_action_group("row", Some(&group));

        // ⋯ MenuButton builds fresh state-aware menu every time it opens
        imp.more_btn.set_create_popup_func(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |btn| {
                let menu = this.build_context_menu();
                btn.set_menu_model(Some(&menu));
            }
        ));

        // Right-click gesture anywhere on the row opens the same context menu at cursor
        let right_click = gtk::GestureClick::builder()
            .button(gdk::BUTTON_SECONDARY)
            .build();
        right_click.connect_pressed(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |gesture, _, x, y| {
                gesture.set_state(gtk::EventSequenceState::Claimed);
                let menu = this.build_context_menu();
                let popover = gtk::PopoverMenu::from_model(Some(&menu));
                popover.set_parent(&this);
                popover.set_has_arrow(false);
                popover.set_halign(gtk::Align::Start);
                popover.set_pointing_to(Some(&gdk::Rectangle::new(x as i32, y as i32, 1, 1)));

                if let Some(old) = this.imp().context_popover.replace(Some(popover.clone())) {
                    old.unparent();
                }
                popover.popup();
            }
        ));
        self.add_controller(right_click);

        imp.select_check.connect_toggled(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |btn| {
                if this.imp().updating_check.get() {
                    return;
                }
                if let Some(obj) = this.imp().bound_object.borrow().as_ref() {
                    obj.set_selected(btn.is_active());
                }
            }
        ));

        imp.toggle_pause_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                if let Some(obj) = this.imp().bound_object.borrow().as_ref() {
                    let s = obj.summary();
                    this.emit_action(RowAction::TogglePause {
                        hash: s.info_hash,
                        is_paused: s.is_paused,
                    });
                }
            }
        ));

        imp.open_folder_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                if let Some(obj) = this.imp().bound_object.borrow().as_ref() {
                    let s = obj.summary();
                    this.emit_action(RowAction::OpenFolder {
                        save_path: s.save_path,
                        name: s.name,
                    });
                }
            }
        ));
    }

    pub fn bind(&self, obj: &TorrentObject, selection_mode: bool) {
        self.unbind();

        let imp = self.imp();
        imp.select_check.set_visible(selection_mode);
        imp.bound_object.replace(Some(obj.clone()));

        let rev_id = obj.connect_notify_local(
            Some("revision"),
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |o, _| {
                    this.refresh(o);
                }
            ),
        );
        imp.revision_handler.replace(Some(rev_id));

        let sel_id = obj.connect_notify_local(
            Some("selected"),
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |o, _| {
                    this.imp().updating_check.set(true);
                    this.imp().select_check.set_active(o.selected());
                    this.imp().updating_check.set(false);
                }
            ),
        );
        imp.selected_handler.replace(Some(sel_id));

        self.refresh(obj);
    }

    pub fn unbind(&self) {
        let imp = self.imp();
        if let Some(old) = imp.bound_object.borrow_mut().take() {
            if let Some(id) = imp.revision_handler.borrow_mut().take() {
                old.disconnect(id);
            }
            if let Some(id) = imp.selected_handler.borrow_mut().take() {
                old.disconnect(id);
            }
        }
    }

    fn refresh(&self, obj: &TorrentObject) {
        let imp = self.imp();
        let s = obj.summary();

        imp.updating_check.set(true);
        imp.select_check.set_active(obj.selected());
        imp.updating_check.set(false);

        imp.title_label.set_text(Some(&s.name));
        imp.percent_label.set_text(&format_percent(s.progress));
        imp.progress_bar.set_fraction(s.progress.clamp(0.0, 1.0));

        for cls in [
            "downloading",
            "seeding",
            "completed",
            "stalled",
            "paused",
            "error",
            "checking",
        ] {
            imp.state_icon.remove_css_class(cls);
            imp.progress_bar.remove_css_class(cls);
            imp.state_pill.remove_css_class(cls);
        }

        let is_completed_paused = s.state == TorrentState::Paused && is_torrent_completed(&s);
        let (icon_name, badge_cls, pill_text) = if is_completed_paused {
            ("object-select-symbolic", Some("completed"), i18n("Completed"))
        } else {
            match s.state {
                TorrentState::Downloading => (
                    "folder-download-symbolic",
                    Some("downloading"),
                    i18n("Downloading"),
                ),
                TorrentState::DownloadingMetadata => (
                    "network-transmit-receive-symbolic",
                    Some("downloading"),
                    i18n("Metadata"),
                ),
                TorrentState::Seeding => ("go-up-symbolic", Some("seeding"), i18n("Seeding")),
                TorrentState::Stalled => ("alarm-symbolic", Some("stalled"), i18n("Stalled")),
                TorrentState::Paused => (
                    "media-playback-pause-symbolic",
                    Some("paused"),
                    i18n("Paused"),
                ),
                TorrentState::Queued => ("alarm-symbolic", Some("paused"), i18n("Queued")),
                TorrentState::Checking => (
                    "view-refresh-symbolic",
                    Some("checking"),
                    i18n("Checking"),
                ),
                TorrentState::Error => ("dialog-error-symbolic", Some("error"), i18n("Error")),
            }
        };
        imp.state_icon.set_icon_name(Some(icon_name));
        imp.state_pill.set_text(&pill_text);
        if let Some(cls) = badge_cls {
            if cls != "downloading" {
                imp.state_icon.add_css_class(cls);
                imp.progress_bar.add_css_class(cls);
            }
            imp.state_pill.add_css_class(cls);
        }

        if s.is_paused {
            imp.toggle_pause_btn
                .set_icon_name("media-playback-start-symbolic");
            let tip = if is_torrent_completed(&s) {
                i18n("Start Seeding")
            } else {
                i18n("Resume")
            };
            imp.toggle_pause_btn.set_tooltip_text(Some(&tip));
        } else {
            imp.toggle_pause_btn
                .set_icon_name("media-playback-pause-symbolic");
            let tip = if s.state == TorrentState::Seeding {
                i18n("Stop Seeding")
            } else {
                i18n("Pause")
            };
            imp.toggle_pause_btn.set_tooltip_text(Some(&tip));
        }

        let done_s = format_bytes(s.total_done);
        let total_s = format_bytes(effective_target_size(s.total_wanted, s.total_size));
        let dl_s = format_speed(s.download_rate as i64);
        let ul_s = format_speed(s.upload_rate as i64);
        let ratio_s = format!("{:.2}", s.ratio);
        let peers_s = s.num_peers.to_string();
        let meta = match s.state {
            TorrentState::Error => i18n_f("Error: {msg}", &[("msg", &s.error_message)]),
            TorrentState::DownloadingMetadata => {
                i18n_f("Fetching metadata… · {peers} peers", &[("peers", &peers_s)])
            }
            TorrentState::Checking => {
                let pct_s = format_percent(s.progress);
                i18n_f("Checking files… · {progress}", &[("progress", &pct_s)])
            }
            TorrentState::Stalled => i18n_f(
                "{done} / {total} · Stalled · {peers} peers",
                &[("done", &done_s), ("total", &total_s), ("peers", &peers_s)],
            ),
            TorrentState::Seeding => i18n_f(
                "{total} · Seeding · ↑ {ul} · Ratio {ratio} · {peers} peers",
                &[
                    ("total", &total_s),
                    ("ul", &ul_s),
                    ("ratio", &ratio_s),
                    ("peers", &peers_s),
                ],
            ),
            TorrentState::Paused => {
                if is_torrent_completed(&s) {
                    i18n_f(
                        "{total} · Completed · Ratio {ratio}",
                        &[("total", &total_s), ("ratio", &ratio_s)],
                    )
                } else {
                    i18n_f(
                        "{done} / {total} · Paused · Ratio {ratio}",
                        &[("done", &done_s), ("total", &total_s), ("ratio", &ratio_s)],
                    )
                }
            }
            TorrentState::Queued => i18n_f(
                "{done} / {total} · Queued",
                &[("done", &done_s), ("total", &total_s)],
            ),
            TorrentState::Downloading => {
                let eta_s = format_eta(s.eta_secs);
                i18n_f(
                    "{done} / {total} · ↓ {dl} · ↑ {ul} · {eta} · {peers} peers",
                    &[
                        ("done", &done_s),
                        ("total", &total_s),
                        ("dl", &dl_s),
                        ("ul", &ul_s),
                        ("eta", &eta_s),
                        ("peers", &peers_s),
                    ],
                )
            }
        };
        imp.meta_label.set_text(Some(&meta));
    }
}
