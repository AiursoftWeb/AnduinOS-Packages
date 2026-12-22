// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};
use std::sync::Arc;

use adw::prelude::*;
use adw::subclass::prelude::*;
use anduinos_torrent_engine::{FilePriority, TorrentDetails, TorrentEngine, TorrentState};
use gtk::{gio, glib, pango};

use crate::config::kib_to_bps;
use crate::format::{
    display_torrent_file_path, effective_target_size, format_bytes, format_eta, format_percent,
    format_speed,
};
use crate::geoip;
use crate::i18n::{i18n, i18n_f, ni18n_f};
use crate::model::{index_to_priority, priority_to_index, FileEntryObject};
use crate::widgets::{PieceMap, PieceMapTone};
use crate::window::is_torrent_completed;

fn is_valid_tracker_url(url: &str) -> bool {
    let trimmed = url.trim();
    if trimmed.is_empty() || trimmed.chars().any(char::is_whitespace) {
        return false;
    }
    let lower = trimmed.to_ascii_lowercase();
    for prefix in ["http://", "https://", "udp://", "ws://", "wss://"] {
        if let Some(rest) = lower.strip_prefix(prefix) {
            let host = rest.split('/').next().unwrap_or("");
            return !host.is_empty() && !host.starts_with(':');
        }
    }
    false
}

type PriorityChangedCallback = Box<dyn Fn(String, i32, FilePriority)>;

mod file_row_imp {
    use super::*;

    #[derive(Default)]
    pub struct InspectorFileRow {
        pub check: RefCell<Option<gtk::CheckButton>>,
        pub title_label: RefCell<Option<gtk::Label>>,
        pub subtitle_label: RefCell<Option<gtk::Label>>,
        pub dropdown: RefCell<Option<gtk::DropDown>>,
        pub bound: RefCell<Option<(FileEntryObject, glib::SignalHandlerId)>>,
        pub syncing: Cell<bool>,
        pub on_priority_changed: RefCell<Option<PriorityChangedCallback>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for InspectorFileRow {
        const NAME: &'static str = "AtcInspectorFileRow";
        type Type = super::InspectorFileRow;
        type ParentType = gtk::Box;
    }

    impl ObjectImpl for InspectorFileRow {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.set_orientation(gtk::Orientation::Horizontal);
            obj.set_spacing(10);

            let check = gtk::CheckButton::builder()
                .valign(gtk::Align::Center)
                .build();

            let text_box = gtk::Box::builder()
                .orientation(gtk::Orientation::Vertical)
                .spacing(2)
                .hexpand(true)
                .valign(gtk::Align::Center)
                .build();

            let title_label = gtk::Label::builder()
                .xalign(0.0)
                .hexpand(true)
                .wrap(true)
                .wrap_mode(pango::WrapMode::WordChar)
                .lines(2)
                .ellipsize(pango::EllipsizeMode::Middle)
                .build();

            let subtitle_label = gtk::Label::builder()
                .xalign(0.0)
                .css_classes(["caption", "dim-label", "numeric"])
                .build();

            text_box.append(&title_label);
            text_box.append(&subtitle_label);

            let prio_labels = [i18n("Skip"), i18n("Low"), i18n("Normal"), i18n("High")];
            let prio_refs: Vec<&str> = prio_labels.iter().map(String::as_str).collect();
            let dropdown = gtk::DropDown::from_strings(&prio_refs);
            dropdown.set_valign(gtk::Align::Center);

            obj.append(&check);
            obj.append(&text_box);
            obj.append(&dropdown);

            check.connect_toggled(glib::clone!(
                #[weak]
                obj,
                move |btn| {
                    let imp = obj.imp();
                    if imp.syncing.get() {
                        return;
                    }
                    let target = if btn.is_active() {
                        FilePriority::Normal
                    } else {
                        FilePriority::Skip
                    };
                    imp.syncing.set(true);
                    if let Some(dd) = imp.dropdown.borrow().as_ref() {
                        dd.set_selected(priority_to_index(target));
                    }
                    imp.syncing.set(false);

                    let info = imp.bound.borrow().as_ref().map(|(entry, _)| {
                        entry.set_priority_local(target);
                        (entry.info_hash(), entry.file_index())
                    });
                    if let (Some((hash, idx)), Some(cb)) =
                        (info, imp.on_priority_changed.borrow().as_ref())
                    {
                        cb(hash, idx, target);
                    }
                }
            ));

            dropdown.connect_selected_notify(glib::clone!(
                #[weak]
                obj,
                move |dd| {
                    let imp = obj.imp();
                    if imp.syncing.get() {
                        return;
                    }
                    let prio = index_to_priority(dd.selected());
                    let want_active = prio != FilePriority::Skip;
                    imp.syncing.set(true);
                    if let Some(chk) = imp.check.borrow().as_ref() {
                        if chk.is_active() != want_active {
                            chk.set_active(want_active);
                        }
                    }
                    imp.syncing.set(false);

                    let info = imp.bound.borrow().as_ref().map(|(entry, _)| {
                        entry.set_priority_local(prio);
                        (entry.info_hash(), entry.file_index())
                    });
                    if let (Some((hash, idx)), Some(cb)) =
                        (info, imp.on_priority_changed.borrow().as_ref())
                    {
                        cb(hash, idx, prio);
                    }
                }
            ));

            self.check.replace(Some(check));
            self.title_label.replace(Some(title_label));
            self.subtitle_label.replace(Some(subtitle_label));
            self.dropdown.replace(Some(dropdown));
        }

        fn dispose(&self) {
            self.obj().unbind();
        }
    }

    impl WidgetImpl for InspectorFileRow {}
    impl BoxImpl for InspectorFileRow {}
}

glib::wrapper! {
    pub struct InspectorFileRow(ObjectSubclass<file_row_imp::InspectorFileRow>)
        @extends gtk::Widget, gtk::Box,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget, gtk::Orientable;
}

impl InspectorFileRow {
    fn new() -> Self {
        glib::Object::new()
    }

    fn connect_priority_changed<F: Fn(String, i32, FilePriority) + 'static>(&self, f: F) {
        self.imp().on_priority_changed.replace(Some(Box::new(f)));
    }

    fn sync_from_object(&self, entry: &FileEntryObject) {
        let imp = self.imp();
        imp.syncing.set(true);
        if let Some(title) = imp.title_label.borrow().as_ref() {
            let path = entry.display_path();
            if title.text().as_str() != path {
                title.set_text(&path);
            }
        }
        if let Some(sub) = imp.subtitle_label.borrow().as_ref() {
            sub.set_text(&format!(
                "{} · {}",
                format_bytes(entry.size()),
                format_percent(entry.progress())
            ));
        }
        let prio = entry.priority();
        let want_active = prio != FilePriority::Skip;
        if let Some(chk) = imp.check.borrow().as_ref() {
            if chk.is_active() != want_active {
                chk.set_active(want_active);
            }
        }
        let want_idx = priority_to_index(prio);
        if let Some(dd) = imp.dropdown.borrow().as_ref() {
            if dd.selected() != want_idx {
                dd.set_selected(want_idx);
            }
        }
        imp.syncing.set(false);
    }

    fn bind(&self, entry: &FileEntryObject) {
        self.unbind();
        self.sync_from_object(entry);
        let handler = entry.connect_notify_local(
            Some("revision"),
            glib::clone!(
                #[weak(rename_to = row)]
                self,
                move |entry, _| {
                    row.sync_from_object(entry);
                }
            ),
        );
        self.imp().bound.replace(Some((entry.clone(), handler)));
    }

    fn unbind(&self) {
        if let Some((entry, handler)) = self.imp().bound.borrow_mut().take() {
            entry.disconnect(handler);
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
enum PeerSortField {
    #[default]
    DownloadSpeed,
    Downloaded,
    UploadSpeed,
    Uploaded,
}

type RemoveCallback = Box<dyn Fn(String, String)>;
type OpenFolderCallback = Box<dyn Fn(String, String)>;
type ToastCallback = Box<dyn Fn(String)>;
type CloseCallback = Box<dyn Fn()>;

mod imp {
    use super::*;

    #[derive(Default, gtk::CompositeTemplate)]
    #[template(resource = "/com/anduinos/TorrentClient/inspector-view.ui")]
    pub struct InspectorView {
        #[template_child]
        pub close_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub header_title: TemplateChild<adw::WindowTitle>,
        #[template_child]
        pub content_stack: TemplateChild<gtk::Stack>,
        #[template_child]
        pub details_stack: TemplateChild<adw::ViewStack>,
        #[template_child]
        pub hero_card: TemplateChild<gtk::Box>,
        #[template_child]
        pub hero_state_pill: TemplateChild<gtk::Label>,
        #[template_child]
        pub piece_summary_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub piece_map: TemplateChild<PieceMap>,
        #[template_child]
        pub stat_dl_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub stat_ul_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub stat_ratio_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub overview_pause_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub overview_reannounce_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub overview_recheck_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub overview_remove_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub info_status_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub info_size_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub info_peers_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub info_save_path_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub open_path_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub info_hash_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub copy_magnet_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub dl_limit_row: TemplateChild<adw::SpinRow>,
        #[template_child]
        pub ul_limit_row: TemplateChild<adw::SpinRow>,
        #[template_child]
        pub files_stack: TemplateChild<gtk::Stack>,
        #[template_child]
        pub files_list_view: TemplateChild<gtk::ListView>,
        #[template_child]
        pub add_tracker_entry: TemplateChild<gtk::Entry>,
        #[template_child]
        pub add_tracker_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub trackers_reannounce_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub trackers_list: TemplateChild<gtk::ListBox>,
        #[template_child]
        pub peers_count_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub peers_sort_dropdown: TemplateChild<gtk::DropDown>,
        #[template_child]
        pub peers_sort_dir_btn: TemplateChild<gtk::ToggleButton>,
        #[template_child]
        pub peers_list: TemplateChild<gtk::ListBox>,

        pub engine: RefCell<Option<Arc<TorrentEngine>>>,
        pub current_hash: RefCell<Option<String>>,
        pub current_name: RefCell<String>,
        pub current_save_path: RefCell<String>,
        pub current_magnet: RefCell<String>,
        pub current_paused: Cell<bool>,
        pub updating_limits: Cell<bool>,
        pub last_files_sig: RefCell<String>,
        pub last_trackers_sig: RefCell<String>,
        pub last_peers_sig: RefCell<String>,
        pub files_store: RefCell<Option<gio::ListStore>>,
        pub files_store_key: RefCell<Option<(String, usize)>>,
        pub last_details: RefCell<Option<TorrentDetails>>,
        pub(super) peer_sort_field: Cell<PeerSortField>,
        pub peer_sort_asc: Cell<bool>,

        pub on_close: RefCell<Option<CloseCallback>>,
        pub on_remove: RefCell<Option<RemoveCallback>>,
        pub on_open_folder: RefCell<Option<OpenFolderCallback>>,
        pub on_toast: RefCell<Option<ToastCallback>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for InspectorView {
        const NAME: &'static str = "AtcInspectorView";
        type Type = super::InspectorView;
        type ParentType = adw::Bin;

        fn class_init(klass: &mut Self::Class) {
            PieceMap::ensure_type();
            klass.bind_template();
        }

        fn instance_init(obj: &glib::subclass::InitializingObject<Self>) {
            obj.init_template();
        }
    }

    impl ObjectImpl for InspectorView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_files_list();
            self.obj().setup_signals();
        }
    }

    impl WidgetImpl for InspectorView {}
    impl BinImpl for InspectorView {}
}

glib::wrapper! {
    pub struct InspectorView(ObjectSubclass<imp::InspectorView>)
        @extends gtk::Widget, adw::Bin,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl InspectorView {
    pub fn set_engine(&self, engine: Arc<TorrentEngine>) {
        self.imp().engine.replace(Some(engine));
    }

    pub fn current_hash(&self) -> Option<String> {
        self.imp().current_hash.borrow().clone()
    }

    pub fn connect_close<F: Fn() + 'static>(&self, f: F) {
        self.imp().on_close.replace(Some(Box::new(f)));
    }

    pub fn connect_remove<F: Fn(String, String) + 'static>(&self, f: F) {
        self.imp().on_remove.replace(Some(Box::new(f)));
    }

    pub fn connect_open_folder<F: Fn(String, String) + 'static>(&self, f: F) {
        self.imp().on_open_folder.replace(Some(Box::new(f)));
    }

    pub fn connect_toast<F: Fn(String) + 'static>(&self, f: F) {
        self.imp().on_toast.replace(Some(Box::new(f)));
    }

    fn setup_files_list(&self) {
        let imp = self.imp();
        let store = gio::ListStore::new::<FileEntryObject>();
        let selection = gtk::NoSelection::new(Some(store.clone()));

        let factory = gtk::SignalListItemFactory::new();
        factory.connect_setup(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_, item| {
                let list_item = item.downcast_ref::<gtk::ListItem>().unwrap();
                let row = InspectorFileRow::new();
                row.connect_priority_changed(glib::clone!(
                    #[weak]
                    this,
                    move |hash, file_idx, prio| {
                        if let Some(engine) = this.imp().engine.borrow().as_ref() {
                            engine.set_file_priority(&hash, file_idx, prio);
                        }
                    }
                ));
                list_item.set_child(Some(&row));
            }
        ));

        factory.connect_bind(move |_, item| {
            let list_item = item.downcast_ref::<gtk::ListItem>().unwrap();
            let row = list_item
                .child()
                .and_downcast::<InspectorFileRow>()
                .unwrap();
            let entry = list_item
                .item()
                .and_downcast::<FileEntryObject>()
                .unwrap();
            row.bind(&entry);
        });

        factory.connect_unbind(move |_, item| {
            let list_item = item.downcast_ref::<gtk::ListItem>().unwrap();
            if let Some(row) = list_item.child().and_downcast::<InspectorFileRow>() {
                row.unbind();
            }
        });

        imp.files_list_view.set_model(Some(&selection));
        imp.files_list_view.set_factory(Some(&factory));
        imp.files_store.replace(Some(store));
    }

    fn setup_signals(&self) {
        let imp = self.imp();

        imp.close_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                if let Some(cb) = this.imp().on_close.borrow().as_ref() {
                    cb();
                }
            }
        ));

        imp.overview_pause_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let imp = this.imp();
                if let (Some(engine), Some(hash)) = (
                    imp.engine.borrow().as_ref(),
                    imp.current_hash.borrow().as_ref(),
                ) {
                    if imp.current_paused.get() {
                        engine.resume_torrent(hash);
                    } else {
                        engine.pause_torrent(hash);
                    }
                }
            }
        ));

        let do_reannounce = glib::clone!(
            #[weak(rename_to = this)]
            self,
            move || {
                let imp = this.imp();
                if let (Some(engine), Some(hash)) = (
                    imp.engine.borrow().as_ref(),
                    imp.current_hash.borrow().as_ref(),
                ) {
                    engine.force_reannounce(hash);
                    if let Some(cb) = imp.on_toast.borrow().as_ref() {
                        cb(i18n("Reannouncing to trackers & DHT…"));
                    }
                }
            }
        );

        let reannounce_1 = do_reannounce.clone();
        imp.overview_reannounce_btn
            .connect_clicked(move |_| reannounce_1());
        imp.trackers_reannounce_btn
            .connect_clicked(move |_| do_reannounce());

        imp.overview_recheck_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let imp = this.imp();
                if let (Some(engine), Some(hash)) = (
                    imp.engine.borrow().as_ref(),
                    imp.current_hash.borrow().as_ref(),
                ) {
                    engine.force_recheck(hash);
                    if let Some(cb) = imp.on_toast.borrow().as_ref() {
                        cb(i18n("Started file verification"));
                    }
                }
            }
        ));

        imp.overview_remove_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let imp = this.imp();
                if let Some(hash) = imp.current_hash.borrow().clone() {
                    let name = imp.current_name.borrow().clone();
                    if let Some(cb) = imp.on_remove.borrow().as_ref() {
                        cb(hash, name);
                    }
                }
            }
        ));

        imp.open_path_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let path = this.imp().current_save_path.borrow().clone();
                let name = this.imp().current_name.borrow().clone();
                if !path.is_empty() {
                    if let Some(cb) = this.imp().on_open_folder.borrow().as_ref() {
                        cb(path, name);
                    }
                }
            }
        ));

        imp.copy_magnet_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let magnet = this.imp().current_magnet.borrow().clone();
                if !magnet.is_empty() {
                    this.clipboard().set_text(&magnet);
                    if let Some(cb) = this.imp().on_toast.borrow().as_ref() {
                        cb(i18n("Magnet link copied to clipboard"));
                    }
                }
            }
        ));

        let apply_limits = glib::clone!(
            #[weak(rename_to = this)]
            self,
            move || {
                let imp = this.imp();
                if imp.updating_limits.get() {
                    return;
                }
                if let (Some(engine), Some(hash)) = (
                    imp.engine.borrow().as_ref(),
                    imp.current_hash.borrow().as_ref(),
                ) {
                    let dl_bps = kib_to_bps(imp.dl_limit_row.value() as i32);
                    let ul_bps = kib_to_bps(imp.ul_limit_row.value() as i32);
                    engine.set_torrent_limits(hash, dl_bps, ul_bps);
                }
            }
        );

        let apply_dl = apply_limits.clone();
        imp.dl_limit_row.connect_value_notify(move |_| apply_dl());
        imp.ul_limit_row
            .connect_value_notify(move |_| apply_limits());

        let do_add_tracker = glib::clone!(
            #[weak(rename_to = this)]
            self,
            move || {
                let imp = this.imp();
                let url = imp.add_tracker_entry.text().trim().to_string();
                if url.is_empty() {
                    return;
                }
                if !is_valid_tracker_url(&url) {
                    if let Some(cb) = imp.on_toast.borrow().as_ref() {
                        cb(i18n("Invalid tracker URL"));
                    }
                    return;
                }
                let already_exists = imp
                    .last_details
                    .borrow()
                    .as_ref()
                    .is_some_and(|d| d.trackers.iter().any(|t| t.url == url));
                if already_exists {
                    if let Some(cb) = imp.on_toast.borrow().as_ref() {
                        cb(i18n("Tracker already exists"));
                    }
                    return;
                }
                if let (Some(engine), Some(hash)) = (
                    imp.engine.borrow().as_ref(),
                    imp.current_hash.borrow().as_ref(),
                ) {
                    engine.add_tracker(hash, &url, 0);
                    imp.add_tracker_entry.set_text("");
                    if let Some(cb) = imp.on_toast.borrow().as_ref() {
                        cb(i18n("Tracker added"));
                    }
                }
            }
        );

        let add_click = do_add_tracker.clone();
        imp.add_tracker_btn.connect_clicked(move |_| add_click());
        imp.add_tracker_entry
            .connect_activate(move |_| do_add_tracker());

        imp.peers_sort_dropdown.connect_selected_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |dd| {
                let field = match dd.selected() {
                    1 => PeerSortField::Downloaded,
                    2 => PeerSortField::UploadSpeed,
                    3 => PeerSortField::Uploaded,
                    _ => PeerSortField::DownloadSpeed,
                };
                this.imp().peer_sort_field.set(field);
                this.imp().last_peers_sig.replace(String::new());
                if let Some(details) = this.imp().last_details.borrow().clone() {
                    this.rebuild_peers(&details, true);
                }
            }
        ));

        imp.peers_sort_dir_btn.connect_toggled(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |btn| {
                let asc = btn.is_active();
                this.imp().peer_sort_asc.set(asc);
                btn.set_icon_name(if asc {
                    "view-sort-ascending-symbolic"
                } else {
                    "view-sort-descending-symbolic"
                });
                this.imp().last_peers_sig.replace(String::new());
                if let Some(details) = this.imp().last_details.borrow().clone() {
                    this.rebuild_peers(&details, true);
                }
            }
        ));

        imp.details_stack.connect_visible_child_name_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                if let Some(details) = this.imp().last_details.borrow().clone() {
                    this.sync_active_tab(&details, false);
                }
            }
        ));
    }

    pub fn clear(&self) {
        let imp = self.imp();
        imp.current_hash.replace(None);
        imp.last_details.replace(None);
        imp.last_files_sig.replace(String::new());
        imp.last_trackers_sig.replace(String::new());
        imp.last_peers_sig.replace(String::new());
        imp.files_store_key.replace(None);
        if let Some(store) = imp.files_store.borrow().as_ref() {
            store.remove_all();
        }
        imp.files_stack.set_visible_child_name("empty");
        imp.header_title.set_title(&i18n("Details"));
        imp.header_title.set_subtitle("");
        imp.content_stack.set_visible_child_name("empty");
    }

    pub fn update_details(&self, details: &TorrentDetails) {
        let imp = self.imp();
        let s = &details.summary;

        let hash_changed = imp.current_hash.borrow().as_deref() != Some(s.info_hash.as_str());
        imp.current_hash.replace(Some(s.info_hash.clone()));
        imp.current_name.replace(s.name.clone());
        imp.current_save_path.replace(s.save_path.clone());
        imp.current_magnet.replace(s.magnet_uri.clone());
        imp.current_paused.set(s.is_paused);

        imp.content_stack.set_visible_child_name("details");
        let state_label = i18n(s.state.label());
        imp.header_title.set_title(&s.name);
        imp.header_title
            .set_subtitle(&format!("{} · {}", state_label, format_percent(s.progress)));

        // Hero card tone & piece map
        for cls in ["seeding", "completed", "stalled", "paused", "error"] {
            imp.hero_card.remove_css_class(cls);
            imp.hero_state_pill.remove_css_class(cls);
        }

        let is_completed_paused = s.state == TorrentState::Paused && is_torrent_completed(s);
        let (hero_cls, pill_text, map_tone) = if is_completed_paused {
            (
                Some("completed"),
                i18n("Completed"),
                PieceMapTone::Completed,
            )
        } else {
            match s.state {
                TorrentState::Seeding => (Some("seeding"), i18n("Seeding"), PieceMapTone::Seeding),
                TorrentState::Stalled => (Some("stalled"), i18n("Stalled"), PieceMapTone::Stalled),
                TorrentState::Paused | TorrentState::Queued => {
                    (Some("paused"), state_label.clone(), PieceMapTone::Paused)
                }
                TorrentState::Error => (Some("error"), i18n("Error"), PieceMapTone::Stalled),
                _ => (None, state_label.clone(), PieceMapTone::Downloading),
            }
        };

        if let Some(cls) = hero_cls {
            imp.hero_card.add_css_class(cls);
            imp.hero_state_pill.add_css_class(cls);
        }
        imp.hero_state_pill.set_text(&pill_text);

        if s.state == TorrentState::Stalled {
            imp.overview_reannounce_btn.add_css_class("suggested-action");
        } else {
            imp.overview_reannounce_btn.remove_css_class("suggested-action");
        }

        let have_pieces = details.pieces_have.iter().filter(|&&p| p != 0).count();
        let piece_len_str = if details.piece_length > 0 {
            let size_s = format_bytes(details.piece_length as i64);
            format!(" ({})", i18n_f("{size} each", &[("size", &size_s)]))
        } else {
            String::new()
        };
        imp.piece_summary_label.set_text(&format!(
            "{} / {}{}",
            have_pieces, details.num_pieces, piece_len_str
        ));
        imp.piece_map.set_pieces(details.pieces_have.clone(), map_tone);

        // Stat tiles
        imp.stat_dl_label
            .set_text(&format_speed(s.download_rate as i64));
        imp.stat_ul_label
            .set_text(&format_speed(s.upload_rate as i64));
        imp.stat_ratio_label.set_text(&format!("{:.2}", s.ratio));

        // Quick action button label
        let pause_label = if s.is_paused {
            if is_torrent_completed(s) {
                i18n("Start Seeding")
            } else {
                i18n("Resume")
            }
        } else if s.state == TorrentState::Seeding {
            i18n("Stop Seeding")
        } else {
            i18n("Pause")
        };
        imp.overview_pause_btn.set_label(&pause_label);

        // Info rows
        let status_text = if s.state == TorrentState::Error {
            i18n_f("Error: {msg}", &[("msg", &s.error_message)])
        } else if s.state == TorrentState::Downloading {
            let eta_s = format_eta(s.eta_secs);
            i18n_f(
                "{state} · ETA {eta}",
                &[("state", &state_label), ("eta", &eta_s)],
            )
        } else {
            state_label
        };
        imp.info_status_row.set_subtitle(&status_text);
        let done_s = format_bytes(s.total_done);
        let total_s = format_bytes(effective_target_size(s.total_wanted, s.total_size));
        let uploaded_s = format_bytes(s.total_uploaded);
        imp.info_size_row.set_subtitle(&i18n_f(
            "{done} / {total} (Uploaded {uploaded})",
            &[
                ("done", &done_s),
                ("total", &total_s),
                ("uploaded", &uploaded_s),
            ],
        ));
        let num_seeds_s = s.num_seeds.to_string();
        let list_seeds_s = s.list_seeds.to_string();
        let num_peers_s = s.num_peers.to_string();
        let list_peers_s = s.list_peers.to_string();
        imp.info_peers_row.set_subtitle(&i18n_f(
            "{seeds} seeds ({total_seeds} total) · {peers} peers ({total_peers} total)",
            &[
                ("seeds", &num_seeds_s),
                ("total_seeds", &list_seeds_s),
                ("peers", &num_peers_s),
                ("total_peers", &list_peers_s),
            ],
        ));
        imp.info_save_path_row.set_subtitle(&s.save_path);
        imp.info_hash_row.set_subtitle(&s.info_hash);

        if hash_changed {
            imp.updating_limits.set(true);
            imp.dl_limit_row
                .set_value((s.download_limit / 1024) as f64);
            imp.ul_limit_row
                .set_value((s.upload_limit / 1024) as f64);
            imp.updating_limits.set(false);
            imp.last_files_sig.replace(String::new());
            imp.last_trackers_sig.replace(String::new());
            imp.last_peers_sig.replace(String::new());
        }

        imp.last_details.replace(Some(details.clone()));
        self.sync_active_tab(details, hash_changed);
    }

    fn sync_active_tab(&self, details: &TorrentDetails, force: bool) {
        match self.imp().details_stack.visible_child_name().as_deref() {
            Some("files") => self.rebuild_files(details, force),
            Some("trackers") => self.rebuild_trackers(details, force),
            Some("peers") => self.rebuild_peers(details, force),
            _ => {}
        }
    }

    fn rebuild_files(&self, details: &TorrentDetails, force: bool) {
        let imp = self.imp();
        let sig: String = details
            .files
            .iter()
            .map(|f| {
                format!(
                    "{}:{}:{:.1};",
                    f.index,
                    f.priority as u8,
                    (f.progress * 100.0).round()
                )
            })
            .collect();

        if !force && *imp.last_files_sig.borrow() == sig {
            return;
        }
        imp.last_files_sig.replace(sig);

        let Some(store) = imp.files_store.borrow().clone() else {
            return;
        };

        if details.files.is_empty() {
            imp.files_store_key.replace(None);
            if store.n_items() > 0 {
                store.remove_all();
            }
            imp.files_stack.set_visible_child_name("empty");
            return;
        }

        let key = (details.summary.info_hash.clone(), details.files.len());
        if imp.files_store_key.borrow().as_ref() == Some(&key)
            && store.n_items() as usize == details.files.len()
        {
            // Update model items in place: only visible bound rows refresh via `revision`.
            for (pos, f) in details.files.iter().enumerate() {
                if let Some(entry) = store.item(pos as u32).and_downcast::<FileEntryObject>() {
                    entry.update(f.size, f.progress, f.priority);
                }
            }
            imp.files_stack.set_visible_child_name("list");
            return;
        }

        let hash = details.summary.info_hash.clone();
        let new_items: Vec<FileEntryObject> = details
            .files
            .iter()
            .map(|f| {
                let display_path =
                    display_torrent_file_path(&details.summary.name, &f.path).to_string();
                FileEntryObject::new(
                    hash.clone(),
                    f.index,
                    display_path,
                    f.size,
                    f.progress,
                    f.priority,
                )
            })
            .collect();
        let old_len = store.n_items();
        store.splice(0, old_len, &new_items);
        imp.files_store_key.replace(Some(key));
        imp.files_stack.set_visible_child_name("list");
    }

    fn rebuild_trackers(&self, details: &TorrentDetails, force: bool) {
        let imp = self.imp();
        let sig: String = details
            .trackers
            .iter()
            .map(|t| {
                format!(
                    "{}|{}|{}|{}|{}|{};",
                    t.url, t.tier, t.status, t.message, t.seeds, t.leechers
                )
            })
            .collect();

        if !force && *imp.last_trackers_sig.borrow() == sig {
            return;
        }
        imp.last_trackers_sig.replace(sig);

        while let Some(child) = imp.trackers_list.first_child() {
            imp.trackers_list.remove(&child);
        }

        if details.trackers.is_empty() {
            let row = adw::ActionRow::builder()
                .title(i18n("No trackers"))
                .subtitle(i18n("Using DHT / PEX / Local Service Discovery."))
                .build();
            imp.trackers_list.append(&row);
            return;
        }

        let hash = details.summary.info_hash.clone();
        for t in &details.trackers {
            let tier_s = t.tier.to_string();
            let sub = if !t.message.is_empty() {
                i18n_f(
                    "Tier {tier} · {msg}",
                    &[("tier", &tier_s), ("msg", &t.message)],
                )
            } else if t.seeds >= 0 || t.leechers >= 0 {
                let seeds_s = t.seeds.max(0).to_string();
                let leechers_s = t.leechers.max(0).to_string();
                i18n_f(
                    "Tier {tier} · {seeds} seeds · {leechers} leechers",
                    &[
                        ("tier", &tier_s),
                        ("seeds", &seeds_s),
                        ("leechers", &leechers_s),
                    ],
                )
            } else {
                i18n_f("Tier {tier}", &[("tier", &tier_s)])
            };

            let row = adw::ActionRow::builder()
                .title(&t.url)
                .subtitle(&sub)
                .title_lines(2)
                .use_markup(false)
                .build();

            let status_translated = i18n(&t.status);
            let pill = gtk::Label::new(Some(&status_translated));
            pill.set_valign(gtk::Align::Center);
            pill.add_css_class("tracker-status-pill");
            if t.status == "Working" {
                pill.add_css_class("working");
            } else if t.status == "Error" {
                pill.add_css_class("error");
            }

            let del_btn = gtk::Button::builder()
                .icon_name("user-trash-symbolic")
                .valign(gtk::Align::Center)
                .tooltip_text(i18n("Remove Tracker"))
                .css_classes(["flat", "circular"])
                .build();

            let h = hash.clone();
            let url = t.url.clone();
            del_btn.connect_clicked(glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |_| {
                    if let Some(engine) = this.imp().engine.borrow().as_ref() {
                        engine.remove_tracker(&h, &url);
                    }
                }
            ));

            row.add_suffix(&pill);
            row.add_suffix(&del_btn);
            imp.trackers_list.append(&row);
        }
    }

    fn rebuild_peers(&self, details: &TorrentDetails, force: bool) {
        let imp = self.imp();

        let mut sorted = details.peers.clone();
        let field = imp.peer_sort_field.get();
        let asc = imp.peer_sort_asc.get();
        sorted.sort_by(|a, b| {
            let cmp = match field {
                PeerSortField::DownloadSpeed => a
                    .download_rate
                    .cmp(&b.download_rate)
                    .then_with(|| a.total_download.cmp(&b.total_download)),
                PeerSortField::Downloaded => a
                    .total_download
                    .cmp(&b.total_download)
                    .then_with(|| a.download_rate.cmp(&b.download_rate)),
                PeerSortField::UploadSpeed => a
                    .upload_rate
                    .cmp(&b.upload_rate)
                    .then_with(|| a.total_upload.cmp(&b.total_upload)),
                PeerSortField::Uploaded => a
                    .total_upload
                    .cmp(&b.total_upload)
                    .then_with(|| a.upload_rate.cmp(&b.upload_rate)),
            };
            let ordered = if asc { cmp } else { cmp.reverse() };
            ordered.then_with(|| a.ip.cmp(&b.ip))
        });

        let sig: String = sorted
            .iter()
            .map(|p| {
                format!(
                    "{}:{}|{}|{:.1}|{}|{}|{}|{}|{};",
                    p.ip,
                    p.port,
                    p.client,
                    p.progress * 100.0,
                    p.download_rate,
                    p.upload_rate,
                    p.total_download,
                    p.total_upload,
                    p.flags
                )
            })
            .collect();
        if !force && *imp.last_peers_sig.borrow() == sig && imp.peers_list.first_child().is_some() {
            return;
        }
        imp.last_peers_sig.replace(sig);

        while let Some(child) = imp.peers_list.first_child() {
            imp.peers_list.remove(&child);
        }

        let count = sorted.len();
        let count_s = count.to_string();
        let count_text = ni18n_f(
            "{count} peer",
            "{count} peers",
            count as u32,
            &[("count", &count_s)],
        );
        imp.peers_count_label.set_text(&count_text);

        if sorted.is_empty() {
            let row = adw::ActionRow::builder()
                .title(i18n("No connected peers"))
                .subtitle(i18n("Peers will appear here while actively transferring."))
                .build();
            imp.peers_list.append(&row);
            return;
        }

        for p in &sorted {
            let country = geoip::lookup_ip(&p.ip);
            let unknown_client = i18n("Unknown client");
            let client = if p.client.is_empty() {
                unknown_client.as_str()
            } else {
                &p.client
            };
            let title = format!("{}:{}", p.ip, p.port);
            let subtitle = format!(
                "{} · {} · {}",
                client,
                format_percent(p.progress),
                p.flags
            );
            let row = adw::ActionRow::builder()
                .title(&title)
                .subtitle(&subtitle)
                .use_markup(false)
                .build();

            let flag_label = gtk::Label::new(Some(&country.flag));
            flag_label.set_valign(gtk::Align::Center);
            flag_label.add_css_class("peer-flag");
            flag_label.set_tooltip_text(Some(&format!("{} ({})", country.name, country.code)));
            row.add_prefix(&flag_label);

            let stats_box = gtk::Box::builder()
                .orientation(gtk::Orientation::Vertical)
                .valign(gtk::Align::Center)
                .halign(gtk::Align::End)
                .spacing(2)
                .build();

            let speed_label = gtk::Label::new(Some(&format!(
                "↓ {}  ↑ {}",
                format_speed(p.download_rate as i64),
                format_speed(p.upload_rate as i64)
            )));
            speed_label.set_xalign(1.0);
            speed_label.add_css_class("caption");
            speed_label.add_css_class("numeric");

            let total_label = gtk::Label::new(Some(&format!(
                "↓ {}  ↑ {}",
                format_bytes(p.total_download),
                format_bytes(p.total_upload)
            )));
            total_label.set_xalign(1.0);
            total_label.add_css_class("caption");
            total_label.add_css_class("numeric");
            total_label.add_css_class("dim-label");

            stats_box.append(&speed_label);
            stats_box.append(&total_label);

            row.add_suffix(&stats_box);
            imp.peers_list.append(&row);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tracker_url_validation_accepts_known_schemes_and_rejects_junk() {
        assert!(is_valid_tracker_url("udp://tracker.opentrackr.org:1337/announce"));
        assert!(is_valid_tracker_url("https://tracker.example.org/announce"));
        assert!(is_valid_tracker_url("HTTP://example.com:80/announce"));
        assert!(is_valid_tracker_url("wss://tracker.openwebtorrent.com"));

        assert!(!is_valid_tracker_url(""));
        assert!(!is_valid_tracker_url("   "));
        assert!(!is_valid_tracker_url("not a url"));
        assert!(!is_valid_tracker_url("ftp://example.com/announce"));
        assert!(!is_valid_tracker_url("udp://"));
        assert!(!is_valid_tracker_url("http://:8080/announce"));
        assert!(!is_valid_tracker_url("udp://tracker.example.org/announce extra"));
    }

    #[test]
    fn file_priority_index_roundtrips() {
        for prio in [
            FilePriority::Skip,
            FilePriority::Low,
            FilePriority::Normal,
            FilePriority::High,
        ] {
            assert_eq!(index_to_priority(priority_to_index(prio)), prio);
        }
    }
}
