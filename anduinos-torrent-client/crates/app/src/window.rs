// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet, VecDeque};
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use adw::prelude::*;
use adw::subclass::prelude::*;
use anduinos_torrent_engine::{TorrentDetails, TorrentEngine, TorrentState, TorrentSummary};
use gtk::{gdk, gio, glib};

use crate::application::{normalize_magnet_uri, AtcApplication};
use crate::config::effective_download_dir;
use crate::format::{effective_target_size, format_bytes, format_speed};
use crate::i18n::{i18n, i18n_f, ni18n, ni18n_f};
use crate::model::TorrentObject;
use crate::widgets::{
    AddDialog, AddOutcome, DragOverlay, InspectorView, PreferencesDialog, RowAction, TorrentRow,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PendingAddRequest {
    Magnet(String),
    TorrentFile(PathBuf),
}

impl PendingAddRequest {
    pub fn from_torrent_path(path: PathBuf) -> Self {
        Self::TorrentFile(std::fs::canonicalize(&path).unwrap_or(path))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum EnqueueAction {
    OpenNow,
    Queued,
    DuplicateIgnored,
}

fn enqueue_add_request(
    active_dialog_open: bool,
    active_key: &Option<PendingAddRequest>,
    queue: &mut VecDeque<PendingAddRequest>,
    req: PendingAddRequest,
) -> EnqueueAction {
    if active_dialog_open {
        if active_key.as_ref() == Some(&req) || queue.iter().any(|q| q == &req) {
            return EnqueueAction::DuplicateIgnored;
        }
        queue.push_back(req);
        EnqueueAction::Queued
    } else {
        EnqueueAction::OpenNow
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum OpenFolderTarget {
    HighlightFile(PathBuf),
    OpenDirectory(PathBuf),
}

fn resolve_open_folder_target(save_path: &str, name: &str) -> OpenFolderTarget {
    let base = PathBuf::from(save_path);
    let name_path = Path::new(name);
    let is_single_safe_component = !name.is_empty()
        && !name_path.is_absolute()
        && name_path.components().count() == 1
        && matches!(name_path.components().next(), Some(Component::Normal(_)));
    if is_single_safe_component {
        let candidate = base.join(name_path);
        if let Ok(meta) = std::fs::metadata(&candidate) {
            if meta.is_file() {
                return OpenFolderTarget::HighlightFile(candidate);
            }
            if meta.is_dir() {
                return OpenFolderTarget::OpenDirectory(candidate);
            }
        }
    }
    OpenFolderTarget::OpenDirectory(base)
}

pub(crate) fn is_torrent_completed(s: &TorrentSummary) -> bool {
    s.total_wanted > 0 && s.total_done >= s.total_wanted
}

fn matches_filter(s: &TorrentSummary, mode: FilterMode, query: &str) -> bool {
    let state_ok = match mode {
        FilterMode::All => true,
        FilterMode::Downloading => matches!(
            s.state,
            TorrentState::Downloading
                | TorrentState::DownloadingMetadata
                | TorrentState::Checking
                | TorrentState::Queued
        ),
        FilterMode::Seeding => s.state == TorrentState::Seeding,
        FilterMode::Completed => is_torrent_completed(s),
        FilterMode::Stalled => s.state == TorrentState::Stalled,
        FilterMode::Paused => s.state == TorrentState::Paused,
        FilterMode::Error => s.state == TorrentState::Error,
    };
    if !state_ok {
        return false;
    }
    if query.is_empty() {
        return true;
    }
    s.name.to_lowercase().contains(query)
}

fn compare_summaries(sa: &TorrentSummary, sb: &TorrentSummary, mode: SortMode) -> std::cmp::Ordering {
    let ord = match mode {
        SortMode::Added => sb.added_time.cmp(&sa.added_time),
        SortMode::Name => sa.name.to_lowercase().cmp(&sb.name.to_lowercase()),
        SortMode::Progress => sb
            .progress
            .partial_cmp(&sa.progress)
            .unwrap_or(std::cmp::Ordering::Equal),
        SortMode::Speed => sb
            .download_rate
            .cmp(&sa.download_rate)
            .then_with(|| sb.upload_rate.cmp(&sa.upload_rate)),
        SortMode::Size => sb.total_wanted.cmp(&sa.total_wanted),
        SortMode::Ratio => sb
            .ratio
            .partial_cmp(&sa.ratio)
            .unwrap_or(std::cmp::Ordering::Equal),
    };
    ord.then_with(|| sa.info_hash.cmp(&sb.info_hash))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
enum FilterMode {
    #[default]
    All,
    Downloading,
    Seeding,
    Completed,
    Stalled,
    Paused,
    Error,
}

impl FilterMode {
    fn title(self) -> String {
        match self {
            Self::All => i18n("All Transfers"),
            Self::Downloading => i18n("Downloading"),
            Self::Seeding => i18n("Seeding"),
            Self::Completed => i18n("Completed"),
            Self::Stalled => i18n("Stalled"),
            Self::Paused => i18n("Paused"),
            Self::Error => i18n("Errors"),
        }
    }

    fn tint_class(self) -> &'static str {
        match self {
            Self::All => "tint-all",
            Self::Downloading => "tint-downloading",
            Self::Seeding => "tint-seeding",
            Self::Completed => "tint-completed",
            Self::Stalled => "tint-stalled",
            Self::Paused => "tint-paused",
            Self::Error => "tint-error",
        }
    }

    fn empty_copy(self) -> (&'static str, String, String) {
        match self {
            Self::All => (
                "view-list-symbolic",
                i18n("No Transfers"),
                i18n("Add a torrent file or magnet link to get started."),
            ),
            Self::Downloading => (
                "folder-download-symbolic",
                i18n("No Active Downloads"),
                i18n("All your downloads have finished or are currently paused."),
            ),
            Self::Seeding => (
                "go-up-symbolic",
                i18n("Nothing Seeding"),
                i18n("Completed transfers that are sharing with peers appear here."),
            ),
            Self::Completed => (
                "object-select-symbolic",
                i18n("No Completed Transfers"),
                i18n("Finished downloads will appear here."),
            ),
            Self::Stalled => (
                "object-select-symbolic",
                i18n("Nothing Stalled"),
                i18n("Transfers with no download activity for 30 seconds appear here."),
            ),
            Self::Paused => (
                "media-playback-pause-symbolic",
                i18n("No Paused Transfers"),
                i18n("Paused transfers will appear here."),
            ),
            Self::Error => (
                "object-select-symbolic",
                i18n("No Transfer Errors"),
                i18n("Transfers with storage or tracker errors appear here."),
            ),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
enum SortMode {
    #[default]
    Added,
    Name,
    Progress,
    Speed,
    Size,
    Ratio,
}

mod imp {
    use super::*;

    #[derive(Default, gtk::CompositeTemplate)]
    #[template(resource = "/com/anduinos/TorrentClient/window.ui")]
    pub struct AtcWindow {
        #[template_child]
        pub drag_overlay: TemplateChild<DragOverlay>,
        #[template_child]
        pub toast_overlay: TemplateChild<adw::ToastOverlay>,
        #[template_child]
        pub main_stack: TemplateChild<gtk::Stack>,
        #[template_child]
        pub nav_split_view: TemplateChild<adw::OverlaySplitView>,
        #[template_child]
        pub sidebar_title: TemplateChild<adw::WindowTitle>,
        #[template_child]
        pub nav_toggle_btn: TemplateChild<gtk::ToggleButton>,
        #[template_child]
        pub nav_list: TemplateChild<gtk::ListBox>,
        #[template_child]
        pub nav_row_all: TemplateChild<gtk::ListBoxRow>,
        #[template_child]
        pub nav_row_downloading: TemplateChild<gtk::ListBoxRow>,
        #[template_child]
        pub nav_row_seeding: TemplateChild<gtk::ListBoxRow>,
        #[template_child]
        pub nav_row_completed: TemplateChild<gtk::ListBoxRow>,
        #[template_child]
        pub nav_row_stalled: TemplateChild<gtk::ListBoxRow>,
        #[template_child]
        pub nav_row_paused: TemplateChild<gtk::ListBoxRow>,
        #[template_child]
        pub nav_row_error: TemplateChild<gtk::ListBoxRow>,
        #[template_child]
        pub sub_all_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub sub_downloading_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub sub_seeding_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub sub_completed_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub sub_stalled_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub sub_paused_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub sub_error_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub count_all_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub count_downloading_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub count_seeding_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub count_completed_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub count_stalled_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub count_paused_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub count_error_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub split_view: TemplateChild<adw::OverlaySplitView>,
        #[template_child]
        pub main_header_bar: TemplateChild<adw::HeaderBar>,
        #[template_child]
        pub view_title: TemplateChild<adw::WindowTitle>,
        #[template_child]
        pub inspector_view: TemplateChild<InspectorView>,
        #[template_child]
        pub search_toggle_btn: TemplateChild<gtk::ToggleButton>,
        #[template_child]
        pub select_mode_btn: TemplateChild<gtk::ToggleButton>,
        #[template_child]
        pub search_bar: TemplateChild<gtk::SearchBar>,
        #[template_child]
        pub search_entry: TemplateChild<gtk::SearchEntry>,
        #[template_child]
        pub list_stack: TemplateChild<gtk::Stack>,
        #[template_child]
        pub category_empty_status: TemplateChild<adw::StatusPage>,
        #[template_child]
        pub torrent_list_view: TemplateChild<gtk::ListView>,
        #[template_child]
        pub selection_action_bar: TemplateChild<gtk::ActionBar>,
        #[template_child]
        pub batch_select_all_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub selection_count_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub batch_resume_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub batch_pause_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub batch_remove_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub status_count_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub status_dl_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub status_dl_total_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub status_ul_label: TemplateChild<gtk::Label>,
        #[template_child]
        pub status_ul_total_label: TemplateChild<gtk::Label>,

        pub store: RefCell<Option<gio::ListStore>>,
        pub filter: RefCell<Option<gtk::CustomFilter>>,
        pub sorter: RefCell<Option<gtk::CustomSorter>>,
        pub selection: RefCell<Option<gtk::NoSelection>>,
        pub items_by_hash: RefCell<HashMap<String, TorrentObject>>,

        pub(super) filter_mode: Cell<FilterMode>,
        pub(super) sort_mode: Cell<SortMode>,
        pub search_query: RefCell<String>,
        pub selection_mode: Cell<bool>,
        pub active_count: Cell<usize>,
        pub last_error_count: Cell<usize>,
        pub close_dialog_open: Cell<bool>,
        pub force_close: Cell<bool>,
        pub active_add_dialog: RefCell<Option<glib::WeakRef<AddDialog>>>,
        pub active_add_key: RefCell<Option<PendingAddRequest>>,
        pub pending_add_queue: RefCell<VecDeque<PendingAddRequest>>,
        pub last_filter_sig: RefCell<Vec<(String, TorrentState, bool, String)>>,
        pub last_sort_sig: RefCell<Vec<(String, i64)>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for AtcWindow {
        const NAME: &'static str = "AtcWindow";
        type Type = super::AtcWindow;
        type ParentType = adw::ApplicationWindow;

        fn class_init(klass: &mut Self::Class) {
            DragOverlay::ensure_type();
            InspectorView::ensure_type();
            klass.bind_template();
        }

        fn instance_init(obj: &glib::subclass::InitializingObject<Self>) {
            obj.init_template();
        }
    }

    impl ObjectImpl for AtcWindow {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_actions();
            self.obj().setup_list_model();
            self.obj().setup_ui_signals();
            self.obj().setup_drop_target();
        }
    }

    impl WidgetImpl for AtcWindow {}

    impl WindowImpl for AtcWindow {
        fn close_request(&self) -> glib::Propagation {
            let obj = self.obj();
            obj.save_window_geometry();

            if self.force_close.get() {
                obj.set_hide_on_close(false);
                return self.parent_close_request();
            }

            let Some(app) = obj.atc_app() else {
                return self.parent_close_request();
            };
            let behavior = app.settings().string("close-behavior");
            match behavior.as_str() {
                "background" => {
                    app.hide_to_tray();
                    glib::Propagation::Stop
                }
                "quit" => {
                    app.quit_cleanly();
                    glib::Propagation::Stop
                }
                _ => {
                    obj.show_close_confirmation();
                    glib::Propagation::Stop
                }
            }
        }
    }

    impl ApplicationWindowImpl for AtcWindow {}
    impl AdwApplicationWindowImpl for AtcWindow {}
}

glib::wrapper! {
    pub struct AtcWindow(ObjectSubclass<imp::AtcWindow>)
        @extends gtk::Widget, gtk::Window, gtk::ApplicationWindow, adw::ApplicationWindow,
        @implements gio::ActionGroup, gio::ActionMap, gtk::Accessible, gtk::Buildable,
                    gtk::ConstraintTarget, gtk::Native, gtk::Root, gtk::ShortcutManager;
}

impl AtcWindow {
    pub fn new(app: &AtcApplication) -> Self {
        let win: Self = glib::Object::builder().property("application", app).build();
        win.restore_window_geometry();
        win.imp().inspector_view.set_engine(app.engine());
        win.bind_tinting_setting();
        win.imp().nav_list.select_row(Some(&*win.imp().nav_row_all));
        win.apply_ambient_tint();
        gtk::prelude::GtkWindowExt::set_focus(&win, gtk::Widget::NONE);
        win
    }

    fn bind_tinting_setting(&self) {
        let style_mgr = adw::StyleManager::default();
        style_mgr.connect_dark_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                this.apply_ambient_tint();
            }
        ));

        if let Some(app) = self.atc_app() {
            app.settings().connect_changed(
                Some("dynamic-tinting"),
                glib::clone!(
                    #[weak(rename_to = this)]
                    self,
                    move |_, _| {
                        this.apply_ambient_tint();
                    }
                ),
            );
        }
    }

    fn apply_ambient_tint(&self) {
        let is_dark = adw::StyleManager::default().is_dark();
        if is_dark {
            self.add_css_class("atc-dark");
            self.remove_css_class("atc-light");
        } else {
            self.add_css_class("atc-light");
            self.remove_css_class("atc-dark");
        }

        for cls in [
            "tinted",
            "tint-all",
            "tint-downloading",
            "tint-seeding",
            "tint-completed",
            "tint-stalled",
            "tint-paused",
            "tint-error",
        ] {
            self.remove_css_class(cls);
        }

        let enabled = self
            .atc_app()
            .map(|a| a.settings().boolean("dynamic-tinting"))
            .unwrap_or(true);
        if !enabled {
            return;
        }

        let mode = self.imp().filter_mode.get();
        self.add_css_class("tinted");
        self.add_css_class(mode.tint_class());
    }

    pub fn allow_force_close(&self) {
        self.imp().force_close.set(true);
        self.set_hide_on_close(false);
    }

    fn atc_app(&self) -> Option<AtcApplication> {
        self.application().and_downcast::<AtcApplication>()
    }

    fn engine(&self) -> Option<Arc<TorrentEngine>> {
        self.atc_app().map(|a| a.engine())
    }

    fn restore_window_geometry(&self) {
        if let Some(app) = self.atc_app() {
            let s = app.settings();
            let w = s.int("window-width").max(380);
            let h = s.int("window-height").max(520);
            self.set_default_size(w, h);
            if s.boolean("window-maximized") {
                self.maximize();
            }
        }
    }

    fn save_window_geometry(&self) {
        if let Some(app) = self.atc_app() {
            let s = app.settings();
            let is_max = self.is_maximized();
            let _ = s.set_boolean("window-maximized", is_max);
            if !is_max {
                let (w, h) = self.default_size();
                if w >= 380 && h >= 520 {
                    let _ = s.set_int("window-width", w);
                    let _ = s.set_int("window-height", h);
                }
            }
        }
    }

    pub fn show_toast(&self, message: &str) {
        let toast = adw::Toast::builder()
            .title(message)
            .use_markup(false)
            .timeout(3)
            .build();
        self.imp().toast_overlay.add_toast(toast);
    }

    fn has_active_add_dialog(&self) -> bool {
        self.imp()
            .active_add_dialog
            .borrow()
            .as_ref()
            .and_then(|w| w.upgrade())
            .is_some()
    }

    pub fn enqueue_add_requests(&self, requests: Vec<PendingAddRequest>) {
        for req in requests {
            let action = {
                let imp = self.imp();
                let open = self.has_active_add_dialog();
                let active_key = imp.active_add_key.borrow();
                let mut queue = imp.pending_add_queue.borrow_mut();
                enqueue_add_request(open, &active_key, &mut queue, req.clone())
            };
            if action == EnqueueAction::OpenNow {
                self.present_add_dialog(Some(req));
            }
        }
    }

    fn present_add_dialog(&self, request: Option<PendingAddRequest>) {
        let Some(app) = self.atc_app() else { return };
        let save_dir = effective_download_dir(&app.settings());
        let existing_hashes: HashSet<String> = self
            .imp()
            .items_by_hash
            .borrow()
            .keys()
            .cloned()
            .collect();
        let dialog = AddDialog::new(app.engine(), save_dir, existing_hashes);
        match &request {
            Some(PendingAddRequest::Magnet(m)) => dialog.set_initial_magnet(m),
            Some(PendingAddRequest::TorrentFile(p)) => dialog.set_initial_torrent_file(p.clone()),
            None => dialog.prefill_from_clipboard_if_magnet(),
        }

        self.imp().active_add_key.replace(request);
        self.imp()
            .active_add_dialog
            .replace(Some(dialog.downgrade()));

        dialog.connect_closed(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |closing| {
                let is_current = this
                    .imp()
                    .active_add_dialog
                    .borrow()
                    .as_ref()
                    .and_then(|w| w.upgrade())
                    .is_none_or(|active| active == *closing);
                if is_current {
                    this.imp().active_add_dialog.replace(None);
                    this.imp().active_add_key.replace(None);
                    let next = this.imp().pending_add_queue.borrow_mut().pop_front();
                    if let Some(req) = next {
                        this.present_add_dialog(Some(req));
                    }
                }
            }
        ));

        dialog.connect_added(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |res| match res {
                Ok(AddOutcome::Added(_)) => this.show_toast(&i18n("Transfer added")),
                Ok(AddOutcome::DuplicateShown(hash)) => {
                    this.reveal_transfer_by_hash(&hash);
                    this.show_toast(&i18n("Transfer is already in your list"));
                }
                Ok(AddOutcome::DuplicateTrackersMerged(hash)) => {
                    this.reveal_transfer_by_hash(&hash);
                    this.show_toast(&i18n("Merged trackers into existing transfer"));
                }
                Err(e) => this.show_toast(&i18n_f("Failed to add: {err}", &[("err", &e)])),
            }
        ));

        dialog.present(Some(self));
    }

    fn reveal_transfer_by_hash(&self, hash: &str) {
        let imp = self.imp();
        let visible = self.visible_objects().iter().any(|o| o.info_hash() == hash);
        if !visible {
            if !imp.search_query.borrow().is_empty() {
                imp.search_entry.set_text("");
            }
            if imp.filter_mode.get() != FilterMode::All {
                imp.nav_list.select_row(Some(&*imp.nav_row_all));
            }
        }
        self.open_inspector_for(hash);
    }

    pub fn open_add_magnet_dialog(&self, initial_magnet: Option<&str>) {
        if let Some(m) = initial_magnet {
            self.enqueue_add_requests(vec![PendingAddRequest::Magnet(m.to_string())]);
            return;
        }
        if self.has_active_add_dialog() {
            return;
        }
        self.present_add_dialog(None);
    }

    pub fn open_add_file_dialog(&self, path: Option<PathBuf>) {
        if let Some(p) = path {
            self.enqueue_add_requests(vec![PendingAddRequest::from_torrent_path(p)]);
            return;
        }
        if self.has_active_add_dialog() {
            return;
        }

        let filter = gtk::FileFilter::new();
        filter.set_name(Some(&i18n("BitTorrent Files (*.torrent)")));
        filter.add_pattern("*.torrent");
        filter.add_mime_type("application/x-bittorrent");

        let filters = gio::ListStore::new::<gtk::FileFilter>();
        filters.append(&filter);

        let file_dialog = gtk::FileDialog::builder()
            .title(i18n("Open Torrent File"))
            .filters(&filters)
            .build();

        file_dialog.open(
            Some(self),
            gio::Cancellable::NONE,
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |res| {
                    if let Ok(file) = res {
                        if let Some(p) = file.path() {
                            this.open_add_file_dialog(Some(p));
                        }
                    }
                }
            ),
        );
    }

    pub fn open_preferences(&self) {
        let Some(app) = self.atc_app() else { return };
        let dialog = PreferencesDialog::new(app.settings(), app.engine());
        dialog.present(Some(self));
    }

    pub fn open_folder_for(&self, save_path: &str, name: &str) {
        match resolve_open_folder_target(save_path, name) {
            OpenFolderTarget::HighlightFile(file_path) => {
                let file = gio::File::for_path(&file_path);
                let launcher = gtk::FileLauncher::new(Some(&file));
                let fallback_dir = save_path.to_string();
                launcher.open_containing_folder(
                    Some(self),
                    gio::Cancellable::NONE,
                    glib::clone!(
                        #[weak(rename_to = this)]
                        self,
                        move |res| {
                            if res.is_err() {
                                this.open_folder_path(&fallback_dir);
                            }
                        }
                    ),
                );
            }
            OpenFolderTarget::OpenDirectory(dir_path) => {
                self.open_folder_path(&dir_path.to_string_lossy());
            }
        }
    }

    pub fn open_folder_path(&self, path: &str) {
        let file = gio::File::for_path(path);
        let launcher = gtk::FileLauncher::new(Some(&file));
        launcher.launch(
            Some(self),
            gio::Cancellable::NONE,
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |res| {
                    if let Err(e) = res {
                        let err_s = e.to_string();
                        this.show_toast(&i18n_f(
                            "Could not open folder: {err}",
                            &[("err", &err_s)],
                        ));
                    }
                }
            ),
        );
    }

    pub fn apply_snapshot(
        &self,
        torrents: Vec<TorrentSummary>,
        selected_details: Option<TorrentDetails>,
    ) {
        let imp = self.imp();
        let Some(store) = imp.store.borrow().clone() else {
            return;
        };

        let mut total_dl: i64 = 0;
        let mut total_ul: i64 = 0;
        let mut sum_downloaded: i64 = 0;
        let mut sum_uploaded: i64 = 0;
        let mut active = 0usize;
        let mut cnt_downloading = 0usize;
        let mut dl_cat_rate: i64 = 0;
        let mut dl_cat_done: i64 = 0;
        let mut dl_cat_wanted: i64 = 0;
        let mut cnt_seeding = 0usize;
        let mut seed_cat_rate: i64 = 0;
        let mut seed_cat_uploaded: i64 = 0;
        let mut cnt_completed = 0usize;
        let mut done_cat_size: i64 = 0;
        let mut done_cat_ratio_sum: f64 = 0.0;
        let mut cnt_stalled = 0usize;
        let mut cnt_paused = 0usize;
        let mut cnt_error = 0usize;
        let mut paused_cat_done: i64 = 0;
        let mut paused_cat_wanted: i64 = 0;
        let mut seen = HashSet::with_capacity(torrents.len());

        {
            let mut map = imp.items_by_hash.borrow_mut();
            for summary in torrents {
                total_dl += summary.download_rate.max(0) as i64;
                total_ul += summary.upload_rate.max(0) as i64;
                sum_downloaded += summary.total_done.max(0);
                sum_uploaded += summary.total_uploaded.max(0);
                if summary.state.is_active() {
                    active += 1;
                }
                let wanted = effective_target_size(summary.total_wanted, summary.total_size);
                match summary.state {
                    TorrentState::Downloading
                    | TorrentState::DownloadingMetadata
                    | TorrentState::Checking
                    | TorrentState::Queued => {
                        cnt_downloading += 1;
                        dl_cat_rate += summary.download_rate.max(0) as i64;
                        dl_cat_done += summary.total_done.max(0);
                        dl_cat_wanted += wanted;
                    }
                    TorrentState::Seeding => {
                        cnt_seeding += 1;
                        seed_cat_rate += summary.upload_rate.max(0) as i64;
                        seed_cat_uploaded += summary.total_uploaded.max(0);
                    }
                    TorrentState::Stalled => cnt_stalled += 1,
                    TorrentState::Paused => {
                        cnt_paused += 1;
                        paused_cat_done += summary.total_done.max(0);
                        paused_cat_wanted += wanted;
                    }
                    TorrentState::Error => cnt_error += 1,
                }
                if is_torrent_completed(&summary) {
                    cnt_completed += 1;
                    done_cat_size += wanted;
                    done_cat_ratio_sum += summary.ratio;
                }

                let hash = summary.info_hash.clone();
                seen.insert(hash.clone());
                if let Some(existing) = map.get(&hash) {
                    existing.update(summary);
                } else {
                    let obj = TorrentObject::new(summary);
                    obj.connect_notify_local(
                        Some("selected"),
                        glib::clone!(
                            #[weak(rename_to = this)]
                            self,
                            move |_, _| {
                                this.update_selection_count_label();
                            }
                        ),
                    );
                    map.insert(hash, obj.clone());
                    store.append(&obj);
                }
            }

            // Remove vanished torrents
            let mut idx = 0;
            while idx < store.n_items() {
                if let Some(obj) = store.item(idx).and_downcast::<TorrentObject>() {
                    if !seen.contains(&obj.info_hash()) {
                        map.remove(&obj.info_hash());
                        store.remove(idx);
                        continue;
                    }
                }
                idx += 1;
            }
        }

        imp.active_count.set(active);
        imp.last_error_count.set(cnt_error);

        // Update sidebar navigation titles, subtitles, and badges
        let count = store.n_items();
        let count_s_nav = count.to_string();
        let nav_sub = ni18n_f(
            "{count} transfer",
            "{count} transfers",
            count,
            &[("count", &count_s_nav)],
        );
        imp.sidebar_title.set_subtitle(&nav_sub);

        imp.count_all_label.set_text(&count.to_string());
        imp.count_downloading_label
            .set_text(&cnt_downloading.to_string());
        imp.count_seeding_label.set_text(&cnt_seeding.to_string());
        imp.count_completed_label
            .set_text(&cnt_completed.to_string());
        imp.count_stalled_label.set_text(&cnt_stalled.to_string());
        imp.count_paused_label.set_text(&cnt_paused.to_string());
        imp.count_error_label.set_text(&cnt_error.to_string());

        let all_sub = if total_dl > 0 || total_ul > 0 {
            format!(
                "↓ {} · ↑ {}",
                format_speed(total_dl),
                format_speed(total_ul)
            )
        } else {
            let size_s = format_bytes(sum_downloaded);
            let active_s = active.to_string();
            i18n_f(
                "{size} · {active} active",
                &[("size", &size_s), ("active", &active_s)],
            )
        };
        imp.sub_all_label.set_text(&all_sub);

        let dl_sub = if cnt_downloading > 0 {
            if dl_cat_rate > 0 {
                format!(
                    "↓ {} · {} / {}",
                    format_speed(dl_cat_rate),
                    format_bytes(dl_cat_done),
                    format_bytes(dl_cat_wanted)
                )
            } else {
                format!(
                    "{} / {}",
                    format_bytes(dl_cat_done),
                    format_bytes(dl_cat_wanted)
                )
            }
        } else {
            i18n("No active downloads")
        };
        imp.sub_downloading_label.set_text(&dl_sub);

        let seed_sub = if cnt_seeding > 0 {
            let rate_s = format_speed(seed_cat_rate);
            let up_s = format_bytes(seed_cat_uploaded);
            i18n_f("↑ {rate} · {up} up", &[("rate", &rate_s), ("up", &up_s)])
        } else {
            i18n("Not seeding")
        };
        imp.sub_seeding_label.set_text(&seed_sub);

        let done_sub = if cnt_completed > 0 {
            let avg_ratio = done_cat_ratio_sum / cnt_completed as f64;
            let size_s = format_bytes(done_cat_size);
            let ratio_s = format!("{avg_ratio:.2}");
            i18n_f(
                "{size} · Ratio {ratio}",
                &[("size", &size_s), ("ratio", &ratio_s)],
            )
        } else {
            i18n("None yet")
        };
        imp.sub_completed_label.set_text(&done_sub);

        let stalled_sub = if cnt_stalled > 0 {
            let stalled_s = cnt_stalled.to_string();
            i18n_f("{count} waiting for peers", &[("count", &stalled_s)])
        } else {
            i18n("All transfers healthy")
        };
        imp.sub_stalled_label.set_text(&stalled_sub);

        let paused_sub = if cnt_paused > 0 {
            format!(
                "{} / {}",
                format_bytes(paused_cat_done),
                format_bytes(paused_cat_wanted)
            )
        } else {
            i18n("None paused")
        };
        imp.sub_paused_label.set_text(&paused_sub);

        let error_sub = if cnt_error > 0 {
            let err_s = cnt_error.to_string();
            ni18n_f(
                "{count} transfer needs attention",
                "{count} transfers need attention",
                cnt_error as u32,
                &[("count", &err_s)],
            )
        } else {
            i18n("No errors")
        };
        imp.sub_error_label.set_text(&error_sub);

        if cnt_stalled > 0 {
            imp.count_stalled_label.add_css_class("stalled-alert");
        } else {
            imp.count_stalled_label.remove_css_class("stalled-alert");
        }

        if cnt_error > 0 {
            imp.count_error_label.add_css_class("error-alert");
        } else {
            imp.count_error_label.remove_css_class("error-alert");
        }
        imp.nav_row_error
            .set_visible(cnt_error > 0 || imp.filter_mode.get() == FilterMode::Error);

        // Switch empty vs main page smoothly
        let desired_page = if count == 0 { "empty" } else { "main" };
        if imp.main_stack.visible_child_name().as_deref() != Some(desired_page) {
            imp.main_stack.set_visible_child_name(desired_page);
        }

        // Update sidebar telemetry card
        let count_s = count.to_string();
        let active_s = active.to_string();
        let status_summary = ni18n_f(
            "{count} transfer · {active} active",
            "{count} transfers · {active} active",
            count,
            &[("count", &count_s), ("active", &active_s)],
        );
        imp.status_count_label.set_text(&status_summary);
        imp.status_dl_label
            .set_text(&format!("↓ {}", format_speed(total_dl)));
        imp.status_dl_total_label
            .set_text(&format!("({})", format_bytes(sum_downloaded)));
        imp.status_ul_label
            .set_text(&format!("↑ {}", format_speed(total_ul)));
        imp.status_ul_total_label
            .set_text(&format!("({})", format_bytes(sum_uploaded)));

        // Re-evaluate filter & sort only when relevant membership or sort keys actually changed.
        let mut filter_sig: Vec<(String, TorrentState, bool, String)> =
            Vec::with_capacity(store.n_items() as usize);
        let sort_mode = imp.sort_mode.get();
        let mut sort_sig: Vec<(String, i64)> = Vec::with_capacity(store.n_items() as usize);
        for i in 0..store.n_items() {
            if let Some(obj) = store.item(i).and_downcast::<TorrentObject>() {
                let s = obj.summary();
                let completed = is_torrent_completed(&s);
                let sort_key = match sort_mode {
                    SortMode::Added => s.added_time,
                    SortMode::Name => 0,
                    SortMode::Progress => (s.progress * 10_000.0) as i64,
                    SortMode::Speed => {
                        ((s.download_rate.max(0) as i64) << 32) | (s.upload_rate.max(0) as i64)
                    }
                    SortMode::Size => s.total_wanted,
                    SortMode::Ratio => (s.ratio * 1000.0) as i64,
                };
                sort_sig.push((s.info_hash.clone(), sort_key));
                filter_sig.push((s.info_hash, s.state, completed, s.name));
            }
        }
        let filter_changed = *imp.last_filter_sig.borrow() != filter_sig;
        if filter_changed {
            imp.last_filter_sig.replace(filter_sig);
            if let Some(f) = imp.filter.borrow().as_ref() {
                f.changed(gtk::FilterChange::Different);
            }
        }
        let sort_changed = filter_changed || *imp.last_sort_sig.borrow() != sort_sig;
        if sort_changed {
            imp.last_sort_sig.replace(sort_sig);
            if let Some(s) = imp.sorter.borrow().as_ref() {
                s.changed(gtk::SorterChange::Different);
            }
        }

        self.update_view_title();

        // Update inspector details
        if let Some(details) = selected_details {
            imp.inspector_view.update_details(&details);
        } else if count == 0
            || imp
                .inspector_view
                .current_hash()
                .is_some_and(|h| !seen.contains(&h))
        {
            imp.inspector_view.clear();
            imp.split_view.set_show_sidebar(false);
            if let Some(engine) = self.engine() {
                engine.watch_details(None);
            }
        }

        self.update_selection_count_label();
    }

    fn setup_actions(&self) {
        let add_file = gio::ActionEntry::builder("add-file")
            .activate(|win: &AtcWindow, _, _| {
                win.open_add_file_dialog(None);
            })
            .build();

        let add_magnet = gio::ActionEntry::builder("add-magnet")
            .activate(|win: &AtcWindow, _, _| {
                win.open_add_magnet_dialog(None);
            })
            .build();

        let preferences = gio::ActionEntry::builder("preferences")
            .activate(|win: &AtcWindow, _, _| {
                win.open_preferences();
            })
            .build();

        let toggle_search = gio::ActionEntry::builder("toggle-search")
            .activate(|win: &AtcWindow, _, _| {
                let btn = &win.imp().search_toggle_btn;
                btn.set_active(!btn.is_active());
            })
            .build();

        let pause_all = gio::ActionEntry::builder("pause-all")
            .activate(|win: &AtcWindow, _, _| {
                if let Some(engine) = win.engine() {
                    for hash in win.imp().items_by_hash.borrow().keys() {
                        engine.pause_torrent(hash);
                    }
                    win.show_toast(&i18n("Paused all transfers"));
                }
            })
            .build();

        let resume_all = gio::ActionEntry::builder("resume-all")
            .activate(|win: &AtcWindow, _, _| {
                if let Some(engine) = win.engine() {
                    for hash in win.imp().items_by_hash.borrow().keys() {
                        engine.resume_torrent(hash);
                    }
                    win.show_toast(&i18n("Resumed all transfers"));
                }
            })
            .build();

        let sort_action = gio::ActionEntry::builder("sort")
            .parameter_type(Some(glib::VariantTy::STRING))
            .state("added".to_variant())
            .activate(|win: &AtcWindow, action, param| {
                if let Some(val) = param.and_then(|p| p.str()) {
                    action.set_state(&val.to_variant());
                    let mode = match val {
                        "name" => SortMode::Name,
                        "progress" => SortMode::Progress,
                        "speed" => SortMode::Speed,
                        "size" => SortMode::Size,
                        "ratio" => SortMode::Ratio,
                        _ => SortMode::Added,
                    };
                    win.imp().sort_mode.set(mode);
                    if let Some(sorter) = win.imp().sorter.borrow().as_ref() {
                        sorter.changed(gtk::SorterChange::Different);
                    }
                }
            })
            .build();

        let close_window = gio::ActionEntry::builder("close")
            .activate(|win: &AtcWindow, _, _| {
                win.close();
            })
            .build();

        self.add_action_entries([
            add_file,
            add_magnet,
            preferences,
            toggle_search,
            pause_all,
            resume_all,
            sort_action,
            close_window,
        ]);
    }

    fn setup_list_model(&self) {
        let imp = self.imp();
        let store = gio::ListStore::new::<TorrentObject>();

        let filter = gtk::CustomFilter::new(glib::clone!(
            #[weak(rename_to = this)]
            self,
            #[upgrade_or]
            true,
            move |obj| {
                let Some(t) = obj.downcast_ref::<TorrentObject>() else {
                    return false;
                };
                let s = t.summary();
                let mode = this.imp().filter_mode.get();
                let q = this.imp().search_query.borrow();
                matches_filter(&s, mode, q.as_str())
            }
        ));

        let sorter = gtk::CustomSorter::new(glib::clone!(
            #[weak(rename_to = this)]
            self,
            #[upgrade_or]
            gtk::Ordering::Equal,
            move |a, b| {
                let (Some(ta), Some(tb)) = (
                    a.downcast_ref::<TorrentObject>(),
                    b.downcast_ref::<TorrentObject>(),
                ) else {
                    return gtk::Ordering::Equal;
                };
                let sa = ta.summary();
                let sb = tb.summary();
                compare_summaries(&sa, &sb, this.imp().sort_mode.get()).into()
            }
        ));

        let filter_model = gtk::FilterListModel::new(Some(store.clone()), Some(filter.clone()));
        let sort_model = gtk::SortListModel::new(Some(filter_model), Some(sorter.clone()));
        let selection = gtk::NoSelection::new(Some(sort_model));

        imp.torrent_list_view.connect_activate(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_, pos| {
                let Some(sel) = this.imp().selection.borrow().clone() else {
                    return;
                };
                let Some(obj) = sel.item(pos).and_downcast::<TorrentObject>() else {
                    return;
                };
                if this.imp().selection_mode.get() {
                    obj.set_selected(!obj.selected());
                } else {
                    this.open_inspector_for(&obj.info_hash());
                }
            }
        ));

        let factory = gtk::SignalListItemFactory::new();
        factory.connect_setup(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_, item| {
                let list_item = item.downcast_ref::<gtk::ListItem>().unwrap();
                let row = TorrentRow::new();

                row.connect_action(glib::clone!(
                    #[weak]
                    this,
                    move |action| {
                        this.handle_row_action(action);
                    }
                ));

                list_item.set_child(Some(&row));
            }
        ));

        factory.connect_bind(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_, item| {
                let list_item = item.downcast_ref::<gtk::ListItem>().unwrap();
                let row = list_item.child().and_downcast::<TorrentRow>().unwrap();
                let obj = list_item.item().and_downcast::<TorrentObject>().unwrap();
                row.bind(&obj, this.imp().selection_mode.get());
            }
        ));

        factory.connect_unbind(move |_, item| {
            let list_item = item.downcast_ref::<gtk::ListItem>().unwrap();
            if let Some(row) = list_item.child().and_downcast::<TorrentRow>() {
                row.unbind();
            }
        });

        imp.torrent_list_view.set_model(Some(&selection));
        imp.torrent_list_view.set_factory(Some(&factory));

        imp.store.replace(Some(store));
        imp.filter.replace(Some(filter));
        imp.sorter.replace(Some(sorter));
        imp.selection.replace(Some(selection));
    }

    fn update_view_title(&self) {
        let imp = self.imp();
        let mode = imp.filter_mode.get();
        imp.view_title.set_title(&mode.title());
        if let Some(sel) = imp.selection.borrow().as_ref() {
            let n = sel.n_items();
            let n_s = n.to_string();
            let sub = ni18n_f("{count} transfer", "{count} transfers", n, &[("count", &n_s)]);
            imp.view_title.set_subtitle(&sub);

            if n == 0 {
                let (icon, title, desc) = if !imp.search_query.borrow().is_empty() {
                    (
                        "system-search-symbolic",
                        i18n("No Matching Transfers"),
                        i18n("Try a different search term or clear the filter."),
                    )
                } else {
                    mode.empty_copy()
                };
                imp.category_empty_status.set_icon_name(Some(icon));
                imp.category_empty_status.set_title(&title);
                imp.category_empty_status.set_description(Some(&desc));
                imp.list_stack.set_visible_child_name("empty-category");
            } else {
                imp.list_stack.set_visible_child_name("list");
            }
        }
    }

    fn setup_ui_signals(&self) {
        let imp = self.imp();

        // Left navigation sidebar toggle: only visible when collapsed on narrow windows
        imp.nav_split_view
            .bind_property("collapsed", &*imp.nav_toggle_btn, "visible")
            .sync_create()
            .build();
        imp.nav_split_view
            .bind_property("show-sidebar", &*imp.nav_toggle_btn, "active")
            .bidirectional()
            .sync_create()
            .build();

        // Left navigation category selection -> filter + ambient tint
        imp.nav_list.connect_row_selected(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_, row| {
                let Some(row) = row else { return };
                let imp = this.imp();
                let mode = if row == &*imp.nav_row_downloading {
                    FilterMode::Downloading
                } else if row == &*imp.nav_row_seeding {
                    FilterMode::Seeding
                } else if row == &*imp.nav_row_completed {
                    FilterMode::Completed
                } else if row == &*imp.nav_row_stalled {
                    FilterMode::Stalled
                } else if row == &*imp.nav_row_paused {
                    FilterMode::Paused
                } else if row == &*imp.nav_row_error {
                    FilterMode::Error
                } else {
                    FilterMode::All
                };

                imp.filter_mode.set(mode);
                imp.nav_row_error
                    .set_visible(imp.last_error_count.get() > 0 || mode == FilterMode::Error);
                if let Some(f) = imp.filter.borrow().as_ref() {
                    f.changed(gtk::FilterChange::Different);
                }
                this.clear_hidden_selections();
                this.apply_ambient_tint();
                this.update_view_title();
                this.update_selection_count_label();

                // Dismiss right-side inspector sheet when switching categories
                imp.split_view.set_show_sidebar(false);

                if imp.nav_split_view.is_collapsed() {
                    imp.nav_split_view.set_show_sidebar(false);
                }
            }
        ));

        // Search bar toggle
        imp.search_toggle_btn
            .bind_property("active", &*imp.search_bar, "search-mode-enabled")
            .bidirectional()
            .sync_create()
            .build();
        imp.search_bar.connect_entry(&*imp.search_entry);
        imp.search_entry.connect_search_changed(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |entry| {
                this.imp()
                    .search_query
                    .replace(entry.text().trim().to_lowercase());
                if let Some(f) = this.imp().filter.borrow().as_ref() {
                    f.changed(gtk::FilterChange::Different);
                }
                this.clear_hidden_selections();
                this.update_view_title();
                this.update_selection_count_label();
            }
        ));

        // When overlay sheet is dismissed, stop polling details
        imp.split_view.connect_show_sidebar_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |sv| {
                if !sv.shows_sidebar() {
                    if let Some(engine) = this.engine() {
                        engine.watch_details(None);
                    }
                }
            }
        ));

        // Keep exactly one set of window controls in the top-right corner
        imp.split_view
            .bind_property("show-sidebar", &*imp.main_header_bar, "show-end-title-buttons")
            .invert_boolean()
            .sync_create()
            .build();

        imp.inspector_view.connect_close(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move || {
                this.imp().split_view.set_show_sidebar(false);
            }
        ));

        imp.inspector_view.connect_open_folder(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |save_path, name| {
                this.open_folder_for(&save_path, &name);
            }
        ));

        imp.inspector_view.connect_toast(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |msg| {
                this.show_toast(&msg);
            }
        ));

        imp.inspector_view.connect_remove(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |hash, name| {
                this.confirm_remove_torrents(vec![(hash, name)]);
            }
        ));

        // Selection mode (Amberol pattern)
        imp.select_mode_btn.connect_toggled(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |btn| {
                let active = btn.is_active();
                this.imp().selection_mode.set(active);
                this.imp().selection_action_bar.set_revealed(active);
                if !active {
                    for obj in this.imp().items_by_hash.borrow().values() {
                        obj.set_selected(false);
                    }
                }
                // Force rows to update check visibility via revision bump or visible children
                this.refresh_row_selection_mode(active);
                this.update_selection_count_label();
            }
        ));

        imp.batch_select_all_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let visible = this.visible_objects();
                let all_selected = !visible.is_empty() && visible.iter().all(|o| o.selected());
                for obj in &visible {
                    obj.set_selected(!all_selected);
                }
                this.update_selection_count_label();
            }
        ));

        imp.batch_resume_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let hashes = this.selected_hashes();
                if let Some(engine) = this.engine() {
                    for h in &hashes {
                        engine.resume_torrent(h);
                    }
                    if !hashes.is_empty() {
                        let count_s = hashes.len().to_string();
                        this.show_toast(&ni18n_f(
                            "Resumed {count} transfer",
                            "Resumed {count} transfers",
                            hashes.len() as u32,
                            &[("count", &count_s)],
                        ));
                    }
                }
            }
        ));

        imp.batch_pause_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let hashes = this.selected_hashes();
                if let Some(engine) = this.engine() {
                    for h in &hashes {
                        engine.pause_torrent(h);
                    }
                    if !hashes.is_empty() {
                        let count_s = hashes.len().to_string();
                        this.show_toast(&ni18n_f(
                            "Paused {count} transfer",
                            "Paused {count} transfers",
                            hashes.len() as u32,
                            &[("count", &count_s)],
                        ));
                    }
                }
            }
        ));

        imp.batch_remove_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let targets: Vec<(String, String)> = this
                    .visible_objects()
                    .into_iter()
                    .filter(|o| o.selected())
                    .map(|o| (o.info_hash(), o.name()))
                    .collect();
                if !targets.is_empty() {
                    this.confirm_remove_torrents(targets);
                }
            }
        ));
    }

    fn visible_objects(&self) -> Vec<TorrentObject> {
        let Some(sel) = self.imp().selection.borrow().clone() else {
            return Vec::new();
        };
        let n = sel.n_items();
        let mut out = Vec::with_capacity(n as usize);
        for i in 0..n {
            if let Some(obj) = sel.item(i).and_downcast::<TorrentObject>() {
                out.push(obj);
            }
        }
        out
    }

    fn clear_hidden_selections(&self) {
        let visible_hashes: HashSet<String> = self
            .visible_objects()
            .into_iter()
            .map(|o| o.info_hash())
            .collect();
        for (hash, obj) in self.imp().items_by_hash.borrow().iter() {
            if !visible_hashes.contains(hash) && obj.selected() {
                obj.set_selected(false);
            }
        }
    }

    fn refresh_row_selection_mode(&self, active: bool) {
        let mut child = self.imp().torrent_list_view.first_child();
        while let Some(c) = child {
            if let Some(row_widget) = c.first_child().and_downcast::<TorrentRow>() {
                row_widget.set_selection_mode(active);
            }
            child = c.next_sibling();
        }
    }

    fn selected_hashes(&self) -> Vec<String> {
        self.visible_objects()
            .into_iter()
            .filter(|o| o.selected())
            .map(|o| o.info_hash())
            .collect()
    }

    fn update_selection_count_label(&self) {
        let count = self
            .visible_objects()
            .into_iter()
            .filter(|o| o.selected())
            .count();
        let count_s = count.to_string();
        self.imp()
            .selection_count_label
            .set_text(&i18n_f("{count} selected", &[("count", &count_s)]));
    }

    fn setup_drop_target(&self) {
        let drop_target = gtk::DropTarget::new(glib::Type::INVALID, gdk::DragAction::COPY);
        drop_target.set_types(&[gdk::FileList::static_type(), glib::Type::STRING]);

        drop_target.connect_drop(glib::clone!(
            #[weak(rename_to = this)]
            self,
            #[upgrade_or]
            false,
            move |_, value, _, _| {
                if let Ok(file_list) = value.get::<gdk::FileList>() {
                    let requests: Vec<PendingAddRequest> = file_list
                        .files()
                        .into_iter()
                        .filter_map(|file| file.path())
                        .filter(|path| {
                            path.extension()
                                .and_then(|e| e.to_str())
                                .is_some_and(|e| e.eq_ignore_ascii_case("torrent"))
                        })
                        .map(PendingAddRequest::from_torrent_path)
                        .collect();
                    if !requests.is_empty() {
                        this.enqueue_add_requests(requests);
                        return true;
                    }
                } else if let Ok(text) = value.get::<String>() {
                    if let Some(magnet) = normalize_magnet_uri(&text) {
                        this.enqueue_add_requests(vec![PendingAddRequest::Magnet(magnet)]);
                        return true;
                    }
                }
                this.show_toast(&i18n("Drop a .torrent file or magnet link"));
                false
            }
        ));

        self.imp().drag_overlay.set_drop_target(drop_target);
    }

    fn open_inspector_for(&self, hash: &str) {
        if let Some(engine) = self.engine() {
            engine.watch_details(Some(hash.to_string()));
        }
        self.imp().split_view.set_show_sidebar(true);
    }

    fn handle_row_action(&self, action: RowAction) {
        match action {
            RowAction::TogglePause { hash, is_paused } => {
                if let Some(engine) = self.engine() {
                    if is_paused {
                        engine.resume_torrent(&hash);
                    } else {
                        engine.pause_torrent(&hash);
                    }
                }
            }
            RowAction::ForceReannounce(hash) => {
                if let Some(engine) = self.engine() {
                    engine.force_reannounce(&hash);
                    self.show_toast(&i18n("Reannouncing to trackers & DHT…"));
                }
            }
            RowAction::ForceRecheck(hash) => {
                if let Some(engine) = self.engine() {
                    engine.force_recheck(&hash);
                    self.show_toast(&i18n("Started file verification"));
                }
            }
            RowAction::Redownload { hash, name } => {
                self.confirm_redownload(hash, name);
            }
            RowAction::Inspect(hash) => {
                self.open_inspector_for(&hash);
            }
            RowAction::OpenFolder { save_path, name } => {
                self.open_folder_for(&save_path, &name);
            }
            RowAction::CopyMagnet(magnet) => {
                if !magnet.is_empty() {
                    self.clipboard().set_text(&magnet);
                    self.show_toast(&i18n("Magnet link copied to clipboard"));
                }
            }
            RowAction::RemoveKeepFiles { hash, name } => {
                if let Some(engine) = self.engine() {
                    engine.remove_torrent(&hash, false);
                    self.show_toast(&i18n_f(
                        "Removed “{name}” (files kept)",
                        &[("name", &name)],
                    ));
                }
            }
            RowAction::RemoveWithFiles { hash, name } => {
                self.confirm_delete_with_files(hash, name);
            }
        }
    }

    fn confirm_delete_with_files(&self, hash: String, name: String) {
        let dialog = adw::AlertDialog::builder()
            .heading(i18n_f(
                "Delete “{name}” and its files?",
                &[("name", &name)],
            ))
            .body(i18n(
                "This permanently deletes the downloaded files from disk and removes the transfer.",
            ))
            .build();

        let cancel_lbl = i18n("Cancel");
        let delete_lbl = i18n("Delete Files");
        dialog.add_responses(&[("cancel", &cancel_lbl), ("delete", &delete_lbl)]);
        dialog.set_response_appearance("delete", adw::ResponseAppearance::Destructive);
        dialog.set_default_response(Some("cancel"));
        dialog.set_close_response("cancel");

        dialog.choose(
            Some(self),
            gio::Cancellable::NONE,
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |response| {
                    if response == "delete" {
                        if let Some(engine) = this.engine() {
                            engine.remove_torrent(&hash, true);
                        }
                        this.show_toast(&i18n("Removed transfer and deleted files"));
                    }
                }
            ),
        );
    }

    fn confirm_redownload(&self, hash: String, name: String) {
        let dialog = adw::AlertDialog::builder()
            .heading(i18n_f("Redownload “{name}”?", &[("name", &name)]))
            .body(i18n(
                "Existing downloaded files for this transfer will be deleted and downloaded again from the beginning.",
            ))
            .build();

        let cancel_lbl = i18n("Cancel");
        let redownload_lbl = i18n("Redownload");
        dialog.add_responses(&[("cancel", &cancel_lbl), ("redownload", &redownload_lbl)]);
        dialog.set_response_appearance("redownload", adw::ResponseAppearance::Destructive);
        dialog.set_default_response(Some("cancel"));
        dialog.set_close_response("cancel");

        dialog.choose(
            Some(self),
            gio::Cancellable::NONE,
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |response| {
                    if response == "redownload" {
                        if let Some(engine) = this.engine() {
                            engine.redownload_torrent(&hash);
                        }
                        this.show_toast(&i18n("Restarting download from scratch…"));
                    }
                }
            ),
        );
    }

    fn confirm_remove_torrents(&self, targets: Vec<(String, String)>) {
        if targets.is_empty() {
            return;
        }
        let heading = if targets.len() == 1 {
            i18n_f("Remove “{name}”?", &[("name", &targets[0].1)])
        } else {
            let count_s = targets.len().to_string();
            ni18n_f(
                "Remove {count} transfer?",
                "Remove {count} transfers?",
                targets.len() as u32,
                &[("count", &count_s)],
            )
        };

        let delete_files_check = gtk::CheckButton::builder()
            .label(i18n("Also delete downloaded files from disk"))
            .halign(gtk::Align::Center)
            .build();

        let body = ni18n(
            "This removes the transfer from your list.",
            "This removes these transfers from your list.",
            targets.len() as u32,
        );
        let dialog = adw::AlertDialog::builder()
            .heading(&heading)
            .body(&body)
            .extra_child(&delete_files_check)
            .build();

        let cancel_lbl = i18n("Cancel");
        let remove_lbl = i18n("Remove");
        dialog.add_responses(&[("cancel", &cancel_lbl), ("remove", &remove_lbl)]);
        dialog.set_response_appearance("remove", adw::ResponseAppearance::Destructive);
        dialog.set_default_response(Some("cancel"));
        dialog.set_close_response("cancel");

        dialog.choose(
            Some(self),
            gio::Cancellable::NONE,
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |response| {
                    if response == "remove" {
                        let delete_files = delete_files_check.is_active();
                        if let Some(engine) = this.engine() {
                            for (hash, _) in &targets {
                                engine.remove_torrent(hash, delete_files);
                            }
                        }
                        this.imp().select_mode_btn.set_active(false);
                        let toast = if targets.len() == 1 {
                            if delete_files {
                                i18n("Removed transfer and deleted files")
                            } else {
                                i18n("Removed transfer")
                            }
                        } else {
                            let count_s = targets.len().to_string();
                            if delete_files {
                                ni18n_f(
                                    "Removed {count} transfer and deleted files",
                                    "Removed {count} transfers and deleted files",
                                    targets.len() as u32,
                                    &[("count", &count_s)],
                                )
                            } else {
                                ni18n_f(
                                    "Removed {count} transfer",
                                    "Removed {count} transfers",
                                    targets.len() as u32,
                                    &[("count", &count_s)],
                                )
                            }
                        };
                        this.show_toast(&toast);
                    }
                }
            ),
        );
    }

    fn show_close_confirmation(&self) {
        if self.imp().close_dialog_open.get() {
            return;
        }
        self.imp().close_dialog_open.set(true);

        let dont_ask_check = gtk::CheckButton::builder()
            .label(i18n("Don't ask me again"))
            .halign(gtk::Align::Center)
            .build();

        let active = self.imp().active_count.get();
        let body = if active > 0 {
            let active_s = active.to_string();
            ni18n_f(
                "You have {count} active transfer. Do you want to minimize to the system tray or quit completely?",
                "You have {count} active transfers. Do you want to minimize to the system tray or quit completely?",
                active as u32,
                &[("count", &active_s)],
            )
        } else {
            i18n("Do you want to minimize to the system tray or quit completely?")
        };

        let dialog = adw::AlertDialog::builder()
            .heading(i18n("Close Torrent Client?"))
            .body(&body)
            .extra_child(&dont_ask_check)
            .build();

        let cancel_lbl = i18n("Cancel");
        let quit_lbl = i18n("Quit");
        let tray_lbl = i18n("Minimize to Tray");
        dialog.add_responses(&[
            ("cancel", &cancel_lbl),
            ("quit", &quit_lbl),
            ("background", &tray_lbl),
        ]);
        dialog.set_response_appearance("quit", adw::ResponseAppearance::Destructive);
        dialog.set_response_appearance("background", adw::ResponseAppearance::Suggested);
        dialog.set_default_response(Some("background"));
        dialog.set_close_response("cancel");

        dialog.choose(
            Some(self),
            gio::Cancellable::NONE,
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |response| {
                    this.imp().close_dialog_open.set(false);
                    let remember = dont_ask_check.is_active();
                    let Some(app) = this.atc_app() else { return };

                    match response.as_str() {
                        "quit" => {
                            if remember {
                                let _ = app.settings().set_string("close-behavior", "quit");
                            }
                            app.quit_cleanly();
                        }
                        "background" => {
                            if remember {
                                let _ = app.settings().set_string("close-behavior", "background");
                            }
                            app.hide_to_tray();
                        }
                        _ => {}
                    }
                }
            ),
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_summary(
        hash: &str,
        name: &str,
        state: TorrentState,
        total_wanted: i64,
        total_done: i64,
    ) -> TorrentSummary {
        let progress = if total_wanted > 0 {
            total_done as f64 / total_wanted as f64
        } else {
            0.0
        };
        TorrentSummary {
            info_hash: hash.to_string(),
            name: name.to_string(),
            state,
            progress,
            total_size: total_wanted,
            total_wanted,
            total_done,
            download_rate: 0,
            upload_rate: 0,
            total_uploaded: 0,
            ratio: 0.0,
            eta_secs: -1,
            num_peers: 0,
            num_seeds: 0,
            list_peers: 0,
            list_seeds: 0,
            added_time: 100,
            save_path: "/tmp".to_string(),
            error_message: String::new(),
            is_paused: state == TorrentState::Paused,
            download_limit: 0,
            upload_limit: 0,
            magnet_uri: String::new(),
        }
    }

    #[test]
    fn completed_requires_nonzero_wanted_and_exact_done_bytes() {
        // Large 100 GiB torrent missing final 5 MiB (progress 0.99995) is NOT completed
        let large = 100 * 1024 * 1024 * 1024_i64;
        let almost = sample_summary("a", "BigISO", TorrentState::Downloading, large, large - 5_000_000);
        assert!(!is_torrent_completed(&almost));

        // Zero-wanted (all files skipped or metadata pending) is NOT completed
        let skipped = sample_summary("b", "Skipped", TorrentState::Seeding, 0, 0);
        assert!(!is_torrent_completed(&skipped));

        // Exact completion matches Completed filter
        let done = sample_summary("c", "DoneISO", TorrentState::Seeding, large, large);
        assert!(is_torrent_completed(&done));
        assert!(matches_filter(&done, FilterMode::Completed, ""));
        assert!(matches_filter(&done, FilterMode::Seeding, ""));
        assert!(!matches_filter(&done, FilterMode::Paused, ""));
    }

    #[test]
    fn filter_and_sort_respect_category_and_search_query() {
        let a = sample_summary("1", "AnduinOS-2.1.iso", TorrentState::Downloading, 1000, 500);
        let b = sample_summary("2", "Ubuntu-26.04.iso", TorrentState::Paused, 1000, 100);

        assert!(matches_filter(&a, FilterMode::Downloading, "anduinos"));
        assert!(!matches_filter(&a, FilterMode::Paused, ""));
        assert!(matches_filter(&b, FilterMode::Paused, "ubuntu"));
        assert!(!matches_filter(&b, FilterMode::Downloading, ""));
        assert_eq!(compare_summaries(&a, &b, SortMode::Name), std::cmp::Ordering::Less);
    }

    #[test]
    fn sort_by_speed_breaks_ties_using_upload_rate_and_filters_errors() {
        let mut s1 = sample_summary("1", "SeedSlow", TorrentState::Seeding, 1000, 1000);
        s1.upload_rate = 10_000;
        let mut s2 = sample_summary("2", "SeedFast", TorrentState::Seeding, 1000, 1000);
        s2.upload_rate = 90_000;
        assert_eq!(
            compare_summaries(&s2, &s1, SortMode::Speed),
            std::cmp::Ordering::Less
        );

        let err = sample_summary("3", "Broken", TorrentState::Error, 1000, 100);
        assert!(matches_filter(&err, FilterMode::Error, ""));
        assert!(!matches_filter(&s1, FilterMode::Error, ""));
    }

    #[test]
    fn add_request_queue_deduplicates_active_and_pending_items() {
        let m1 = PendingAddRequest::Magnet("magnet:?xt=urn:btih:aaaa".to_string());
        let m2 = PendingAddRequest::Magnet("magnet:?xt=urn:btih:bbbb".to_string());
        let mut queue = VecDeque::new();

        // No dialog open -> opens immediately
        assert_eq!(
            enqueue_add_request(false, &None, &mut queue, m1.clone()),
            EnqueueAction::OpenNow
        );
        assert!(queue.is_empty());

        // Same magnet clicked again while dialog is active -> ignored
        let active = Some(m1.clone());
        assert_eq!(
            enqueue_add_request(true, &active, &mut queue, m1.clone()),
            EnqueueAction::DuplicateIgnored
        );

        // Distinct magnet arrives while dialog is active -> queued
        assert_eq!(
            enqueue_add_request(true, &active, &mut queue, m2.clone()),
            EnqueueAction::Queued
        );
        assert_eq!(queue.len(), 1);

        // Duplicate of already-queued magnet -> ignored
        assert_eq!(
            enqueue_add_request(true, &active, &mut queue, m2.clone()),
            EnqueueAction::DuplicateIgnored
        );
        assert_eq!(queue.len(), 1);
    }

    #[test]
    fn open_folder_target_highlights_file_enters_dir_and_rejects_traversal() {
        let root = std::env::temp_dir().join(format!("atc-open-folder-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let subdir = root.join("MultiAlbum");
        std::fs::create_dir_all(&subdir).unwrap();
        let iso = root.join("AnduinOS.iso");
        std::fs::write(&iso, b"iso").unwrap();

        assert_eq!(
            resolve_open_folder_target(root.to_str().unwrap(), "AnduinOS.iso"),
            OpenFolderTarget::HighlightFile(iso)
        );
        assert_eq!(
            resolve_open_folder_target(root.to_str().unwrap(), "MultiAlbum"),
            OpenFolderTarget::OpenDirectory(subdir)
        );
        assert_eq!(
            resolve_open_folder_target(root.to_str().unwrap(), "Missing.iso"),
            OpenFolderTarget::OpenDirectory(root.clone())
        );
        assert_eq!(
            resolve_open_folder_target(root.to_str().unwrap(), "../etc"),
            OpenFolderTarget::OpenDirectory(root.clone())
        );

        let _ = std::fs::remove_dir_all(&root);
    }
}
