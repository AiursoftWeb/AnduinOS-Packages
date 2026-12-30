use std::cell::{Cell, RefCell};
use std::collections::HashSet;
use std::path::PathBuf;
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc;
use std::time::Duration;

use adw::prelude::*;
use gtk::{gdk, gio, glib};
use libadwaita as adw;

use crate::dbus_client::{
    PersonalDirectoryEntry, PersonalSnapshot, RecoveryDeployment, SnapshotsManagerHelperClient,
};
use crate::file_history_request::{HistoryScope, HistoryTarget, HistoryTargetKind};
use crate::i18n::{tr, trf};
use crate::ui::glass;
use crate::ui::history::compare::{
    AnnotatedEntry, DeletedAcrossSnapshotEntry, EntryDiskStatus, MAX_CROSS_SNAPSHOT_SCAN,
    StatusFilter, aggregate_deleted_across_snapshots, annotate_and_sort_entries,
    filter_annotated_entries, filter_deleted_across_entries, format_signed_size_delta,
    list_local_names, sort_annotated_entries,
};
use crate::ui::history::model::{
    FileCategory, breadcrumb_segments, entry_icon_name, entry_tint_css_class, entry_type_badge,
    format_human_size, format_size_with_exact, format_timestamp, history_query_failed,
    is_previewable_image, join_relative, shorten_middle,
};
use crate::ui::history::preview::{
    PreviewContent, TempPreviewGuard, load_local_image_bytes, load_preview_from_reader,
};
use crate::ui::history::restore::{
    RestoreItem, RestoreOutcome, RestoreProgress, RestoreTarget, execute_batch_restore,
    reveal_in_file_manager,
};
use crate::ui::history::timeline;
use crate::ui::history::{
    BrowserScope, SystemBrowserLease, app_error_dialog, clear_list, error_dialog, export_file,
    list_files,
};

const BROWSER_DEFAULT_WIDTH: i32 = 1180;
const BROWSER_DEFAULT_HEIGHT: i32 = 750;
const INSPECTOR_MIN_WIDTH: i32 = 376;
const FILENAME_SHORTEN_MAX_CHARS: usize = 40;
const INITIAL_RENDER_BATCH: usize = 250;
const RENDER_BATCH_STEP: usize = 250;
const SEARCH_DEBOUNCE_THRESHOLD: usize = 300;
const SEARCH_DEBOUNCE_MS: u64 = 120;

fn format_percent(pct: u32) -> String {
    format!("\u{2066}{pct}%\u{2069}")
}

fn compute_render_window(
    total: usize,
    current_limit: usize,
    preferred_index: Option<usize>,
) -> usize {
    if total == 0 {
        return 0;
    }
    let min_for_preferred = preferred_index.map_or(0, |idx| idx.saturating_add(1));
    current_limit
        .max(INITIAL_RENDER_BATCH)
        .max(min_for_preferred)
        .min(total)
}
const SMOKE_SNAPSHOT_PREFIX: &str = "00000000-0000-0000-0000-";

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
enum BrowserMode {
    #[default]
    SingleSnapshot,
    DeletedAcrossHistory,
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
enum InspectorImageMode {
    #[default]
    Snapshot,
    SideBySide,
}

#[derive(Clone, Debug)]
struct InspectedSelection {
    entry: PersonalDirectoryEntry,
    status: EntryDiskStatus,
    snapshot_id: String,
    snapshot_title: String,
    history_info: Option<(usize, usize)>, // (snapshot_count, distinct_version_count)
}

enum RestoreEvent {
    Progress(RestoreProgress),
    Finished(RestoreOutcome),
}

#[derive(Clone)]
struct TimelineSwitcherWidgets {
    container: gtk::Box,
    older_btn: gtk::Button,
    menu_label: gtk::Label,
    popover: gtk::Popover,
    popover_list: gtk::ListBox,
    newer_btn: gtk::Button,
}

#[derive(Clone)]
struct InspectorWidgets {
    kicker: gtk::Label,
    badge: gtk::Label,
    compare_segment: gtk::Box,
    compare_snap_btn: gtk::ToggleButton,
    compare_side_btn: gtk::ToggleButton,
    preview_stack: gtk::Stack,
    picture: gtk::Picture,
    image_dimensions: gtk::Label,
    compare_snap_picture: gtk::Picture,
    compare_snap_caption: gtk::Label,
    compare_live_picture: gtk::Picture,
    compare_live_caption: gtk::Label,
    text_view: gtk::TextView,
    text_truncated_note: gtk::Label,
    unsupported_icon: gtk::Image,
    unsupported_label: gtk::Label,
    name_label: gtk::Label,
    meta_box: gtk::Box,
    status_row: gtk::Box,
    status_value: gtk::Label,
    size_value: gtk::Label,
    modified_value: gtk::Label,
    current_modified_row: gtk::Box,
    current_modified_value: gtk::Label,
    path_value: gtk::Label,
    snapshot_key: gtk::Label,
    snapshot_value: gtk::Label,
    history_row: gtk::Box,
    history_value: gtk::Label,
    open_button: gtk::Button,
    versions_button: gtk::Button,
    preview_generation: Rc<Cell<u64>>,
    image_mode: Rc<Cell<InspectorImageMode>>,
    last_snap_texture: Rc<RefCell<Option<gdk::Texture>>>,
    last_live_texture: Rc<RefCell<Option<gdk::Texture>>>,
    syncing_compare_toggle: Rc<Cell<bool>>,
}

#[derive(Clone)]
struct FooterWidgets {
    left_stack: gtk::Stack,
    progress_label: gtk::Label,
    progress_percent: gtk::Label,
    progress_bar: gtk::ProgressBar,
    done_label: gtk::Label,
    done_open_btn: gtk::Button,
    error_label: gtk::Label,
    error_open_btn: gtk::Button,
    secondary_btn: gtk::Button,
    primary_btn: gtk::Button,
    stop_btn: gtk::Button,
}

#[derive(Clone, Debug)]
pub(crate) struct BrowserSnapshotEntry {
    pub id: String,
    pub kind: String,
    pub created_at: chrono::DateTime<chrono::Utc>,
    pub title: String,
    pub pinned: bool,
}

impl From<PersonalSnapshot> for BrowserSnapshotEntry {
    fn from(snap: PersonalSnapshot) -> Self {
        Self {
            id: snap.id,
            kind: snap.kind,
            created_at: snap.created_at,
            title: snap.title,
            pinned: snap.pinned,
        }
    }
}

impl From<RecoveryDeployment> for BrowserSnapshotEntry {
    fn from(dep: RecoveryDeployment) -> Self {
        Self {
            id: dep.id,
            kind: dep.kind,
            created_at: dep.created_at,
            title: dep.title,
            pinned: dep.pinned,
        }
    }
}

impl BrowserSnapshotEntry {
    fn into_personal_snapshot(self) -> PersonalSnapshot {
        PersonalSnapshot {
            id: self.id,
            kind: self.kind,
            state: "ready".into(),
            created_at: self.created_at,
            title: self.title,
            reason: String::new(),
            pinned: self.pinned,
        }
    }
}

#[derive(Clone)]
struct BrowserState {
    window: glib::WeakRef<adw::Window>,
    scope: BrowserScope,
    snapshot_id: Rc<RefCell<String>>,
    snapshot_title: Rc<RefCell<String>>,
    snapshots: Rc<RefCell<Vec<BrowserSnapshotEntry>>>,
    mode: Rc<Cell<BrowserMode>>,
    status_filter: Rc<Cell<StatusFilter>>,
    current_path: Rc<RefCell<String>>,
    all_entries: Rc<RefCell<Vec<AnnotatedEntry>>>,
    visible_entries: Rc<RefCell<Vec<AnnotatedEntry>>>,
    deleted_entries: Rc<RefCell<Vec<DeletedAcrossSnapshotEntry>>>,
    visible_deleted_entries: Rc<RefCell<Vec<DeletedAcrossSnapshotEntry>>>,
    deleted_scanned_count: Rc<Cell<usize>>,
    selected_names: Rc<RefCell<HashSet<String>>>,
    row_checks: Rc<RefCell<Vec<(String, gtk::CheckButton)>>>,
    highlighted_name: Rc<RefCell<Option<String>>>,
    inspected: Rc<RefCell<Option<InspectedSelection>>>,
    query: Rc<RefCell<String>>,
    category: Rc<Cell<FileCategory>>,
    syncing_select_all: Rc<Cell<bool>>,
    syncing_row_checks: Rc<Cell<bool>>,
    syncing_row_selection: Rc<Cell<bool>>,
    syncing_mode_toggles: Rc<Cell<bool>>,
    syncing_status_toggles: Rc<Cell<bool>>,
    load_generation: Rc<Cell<u64>>,
    search_debounce_gen: Rc<Cell<u64>>,
    render_limit: Rc<Cell<usize>>,
    rendered_count: Rc<Cell<usize>>,
    load_more_row: Rc<RefCell<Option<gtk::ListBoxRow>>>,
    last_destination: Rc<RefCell<Option<PathBuf>>>,
    last_restored_paths: Rc<RefCell<Vec<PathBuf>>>,
    active_cancel: Rc<RefCell<Option<Arc<AtomicBool>>>>,
    restoring: Rc<Cell<bool>>,
    folder_missing: Rc<Cell<bool>>,
    temp_preview: Arc<TempPreviewGuard>,
    up_button: gtk::Button,
    switcher: Option<TimelineSwitcherWidgets>,
    breadcrumbs_box: gtk::Box,
    mode_single_btn: Option<gtk::ToggleButton>,
    mode_deleted_btn: Option<gtk::ToggleButton>,
    search_entry: gtk::SearchEntry,
    category_dropdown: gtk::DropDown,
    filter_right_stack: gtk::Stack,
    status_all_btn: gtk::ToggleButton,
    status_deleted_btn: gtk::ToggleButton,
    status_changed_btn: gtk::ToggleButton,
    deleted_info_pill: gtk::Label,
    select_all_check: gtk::CheckButton,
    summary_label: gtk::Label,
    restoring_pill: gtk::Label,
    list_stack: gtk::Stack,
    missing_parent_btn: gtk::Button,
    list: gtk::ListBox,
    inspector: InspectorWidgets,
    footer: FooterWidgets,
}

impl BrowserState {
    fn window(&self) -> Option<adw::Window> {
        self.window.upgrade()
    }

    fn is_restoring(&self) -> bool {
        self.restoring.get()
    }

    fn is_smoke(&self) -> bool {
        self.snapshot_id.borrow().starts_with(SMOKE_SNAPSHOT_PREFIX)
    }

    fn local_folder_path(&self) -> Option<PathBuf> {
        if self.is_smoke() {
            return None;
        }
        let rel = self.current_path.borrow().clone();
        match &self.scope {
            BrowserScope::Home => {
                let home = dirs::home_dir()?;
                Some(if rel.is_empty() {
                    home
                } else {
                    home.join(rel)
                })
            }
            BrowserScope::System(_) => Some(if rel.is_empty() {
                PathBuf::from("/")
            } else {
                PathBuf::from("/").join(rel)
            }),
        }
    }
}

pub fn show_browser(
    parent: &impl IsA<gtk::Window>,
    scope: BrowserScope,
    snapshot_id: &str,
    title: &str,
    initial_path: &str,
    highlighted_name: Option<String>,
) {
    show_browser_with_entries(
        Some(parent.as_ref()),
        parent.application().and_then(|a| a.downcast::<adw::Application>().ok()).as_ref(),
        scope,
        snapshot_id,
        title,
        initial_path,
        highlighted_name,
        Vec::new(),
    );
}

pub fn show_browser_with_snapshots(
    parent: &impl IsA<gtk::Window>,
    scope: BrowserScope,
    snapshot_id: &str,
    title: &str,
    initial_path: &str,
    highlighted_name: Option<String>,
    initial_snapshots: Vec<PersonalSnapshot>,
) {
    show_browser_with_entries(
        Some(parent.as_ref()),
        parent.application().and_then(|a| a.downcast::<adw::Application>().ok()).as_ref(),
        scope,
        snapshot_id,
        title,
        initial_path,
        highlighted_name,
        initial_snapshots.into_iter().map(Into::into).collect(),
    );
}

pub(crate) fn show_system_browser_with_lease(
    parent: &impl IsA<gtk::Window>,
    lease: Arc<SystemBrowserLease>,
    snapshot_id: &str,
    title: &str,
    initial_path: &str,
    highlighted_name: Option<String>,
    initial_deployments: Vec<RecoveryDeployment>,
) {
    show_browser_with_entries(
        Some(parent.as_ref()),
        parent.application().and_then(|a| a.downcast::<adw::Application>().ok()).as_ref(),
        BrowserScope::System(lease),
        snapshot_id,
        title,
        initial_path,
        highlighted_name,
        initial_deployments.into_iter().map(Into::into).collect(),
    );
}

/// Launch File Time Machine directly at a Home folder from Nautilus ("Restore Earlier or Deleted Files…").
pub(crate) fn show_home_folder_for_app(app: &adw::Application, initial_path: String) {
    let hold = app.hold();
    let app_owned = app.clone();
    glib::spawn_future_local(async move {
        let loaded = gio::spawn_blocking(|| -> anyhow::Result<Vec<PersonalSnapshot>> {
            let client = SnapshotsManagerHelperClient::new()?;
            let status = client.recovery_engine_status()?;
            let mut snaps: Vec<PersonalSnapshot> = status
                .personal_snapshots
                .into_iter()
                .filter(|s| s.state == "ready")
                .collect();
            snaps.sort_by_key(|s| std::cmp::Reverse(s.created_at));
            Ok(snaps)
        })
        .await
        .map_err(|_| anyhow::anyhow!("The Personal Files snapshot query stopped unexpectedly"))
        .and_then(|res| res);

        match loaded {
            Ok(snaps) if !snaps.is_empty() => {
                let newest = snaps[0].clone();
                let entries: Vec<BrowserSnapshotEntry> = snaps.into_iter().map(Into::into).collect();
                show_browser_with_entries(
                    None,
                    Some(&app_owned),
                    BrowserScope::Home,
                    &newest.id,
                    &newest.title,
                    &initial_path,
                    None,
                    entries,
                );
                drop(hold);
            }
            Ok(_) => {
                app_error_dialog(
                    &app_owned,
                    &tr("No Home Snapshots Available"),
                    &tr("No Personal Files snapshots are available yet. Create a snapshot in Disk Snapshots Manager to browse earlier or deleted files."),
                    hold,
                );
            }
            Err(error) => {
                app_error_dialog(
                    &app_owned,
                    &tr("Personal History Unavailable"),
                    &error.to_string(),
                    hold,
                );
            }
        }
    });
}

/// Launch System Snapshot Browser directly at an `@root` folder from Nautilus ("Browse System Folder in Snapshots…").
pub(crate) fn show_system_folder_for_app(app: &adw::Application, initial_path: String) {
    let hold = app.hold();
    let app_owned = app.clone();
    glib::spawn_future_local(async move {
        let loaded = gio::spawn_blocking(|| -> anyhow::Result<(String, Vec<RecoveryDeployment>)> {
            let client = SnapshotsManagerHelperClient::new()?;
            let token = client.begin_system_history_browse()?;
            let status = match client.recovery_engine_status() {
                Ok(status) => status,
                Err(error) => {
                    let _ = client.end_system_snapshot_browse(token);
                    return Err(error);
                }
            };
            let mut deps: Vec<RecoveryDeployment> = status
                .deployments
                .into_iter()
                .filter(|d| d.state == "ready")
                .collect();
            deps.sort_by_key(|d| std::cmp::Reverse(d.created_at));
            if deps.is_empty() {
                let _ = client.end_system_snapshot_browse(token);
                return Ok((String::new(), deps));
            }
            Ok((token, deps))
        })
        .await
        .map_err(|_| anyhow::anyhow!("System snapshot authorization stopped unexpectedly"))
        .and_then(|res| res);

        match loaded {
            Ok((token, deps)) if !deps.is_empty() => {
                let newest = deps[0].clone();
                let lease = Arc::new(SystemBrowserLease::new_multi(token));
                let entries: Vec<BrowserSnapshotEntry> = deps.into_iter().map(Into::into).collect();
                show_browser_with_entries(
                    None,
                    Some(&app_owned),
                    BrowserScope::System(lease),
                    &newest.id,
                    &newest.title,
                    &initial_path,
                    None,
                    entries,
                );
                drop(hold);
            }
            Ok(_) => {
                app_error_dialog(
                    &app_owned,
                    &tr("No System Snapshots Available"),
                    &tr("No ready system snapshots are available to browse."),
                    hold,
                );
            }
            Err(error) => {
                app_error_dialog(
                    &app_owned,
                    &tr("Could Not Browse System Snapshot"),
                    &crate::ui::history::friendly_system_auth_error(&error),
                    hold,
                );
            }
        }
    });
}

#[allow(clippy::too_many_arguments)]
fn show_browser_with_entries(
    parent: Option<&gtk::Window>,
    app: Option<&adw::Application>,
    scope: BrowserScope,
    snapshot_id: &str,
    title: &str,
    initial_path: &str,
    highlighted_name: Option<String>,
    initial_snapshots: Vec<BrowserSnapshotEntry>,
) {
    let (window, state) = build_browser_window(
        parent,
        app,
        scope,
        snapshot_id,
        title,
        initial_path,
        initial_snapshots,
    );
    if state.scope.supports_snapshot_switching() && state.snapshots.borrow().is_empty() {
        load_snapshot_list(&state);
    }
    load_directory(&state, highlighted_name);
    window.present();
}

pub fn build_smoke_window(parent: &adw::ApplicationWindow) -> adw::Window {
    let sample_snapshots: Vec<BrowserSnapshotEntry> =
        smoke_snapshots().into_iter().map(Into::into).collect();
    let (window, state) = build_browser_window(
        Some(parent.upcast_ref()),
        parent
            .application()
            .and_then(|a| a.downcast::<adw::Application>().ok())
            .as_ref(),
        BrowserScope::Home,
        "00000000-0000-0000-0000-000000000001",
        "Today 14:00 · Hourly Snapshot",
        "Pictures/Kyoto-Trip",
        sample_snapshots,
    );
    let sample_entries = vec![
        AnnotatedEntry {
            entry: PersonalDirectoryEntry {
                name: "RAW-Originals".into(),
                kind: "directory".into(),
                size: 0,
                modified_unix_seconds: 1_767_000_000,
            },
            status: EntryDiskStatus::Unchanged,
        },
        AnnotatedEntry {
            entry: PersonalDirectoryEntry {
                name: "autumn-mountain-peak-4k.png".into(),
                kind: "file".into(),
                size: 5_054_136,
                modified_unix_seconds: 1_767_010_000,
            },
            status: EntryDiskStatus::Deleted,
        },
        AnnotatedEntry {
            entry: PersonalDirectoryEntry {
                name: "IMG_20261224_Kyoto_Temple_Sunset_HDR_0198.jpg".into(),
                kind: "file".into(),
                size: 3_420_012,
                modified_unix_seconds: 1_767_005_000,
            },
            status: EntryDiskStatus::Changed {
                size_delta: 262_144,
                disk_size: 3_157_868,
                disk_modified_unix_seconds: 1_767_015_000,
            },
        },
        AnnotatedEntry {
            entry: PersonalDirectoryEntry {
                name: "itinerary-notes.md".into(),
                kind: "file".into(),
                size: 14_820,
                modified_unix_seconds: 1_766_990_000,
            },
            status: EntryDiskStatus::Unchanged,
        },
    ];
    apply_loaded_entries(&state, sample_entries, Some("autumn-mountain-peak-4k.png"));
    window
}

pub fn build_smoke_deleted_window(parent: &adw::ApplicationWindow) -> adw::Window {
    let sample_snapshots: Vec<BrowserSnapshotEntry> =
        smoke_snapshots().into_iter().map(Into::into).collect();
    let (window, state) = build_browser_window(
        Some(parent.upcast_ref()),
        parent
            .application()
            .and_then(|a| a.downcast::<adw::Application>().ok())
            .as_ref(),
        BrowserScope::Home,
        "00000000-0000-0000-0000-000000000001",
        "Today 14:00 · Hourly Snapshot",
        "Documents/Projects",
        sample_snapshots,
    );
    state.mode.set(BrowserMode::DeletedAcrossHistory);
    sync_mode_ui(&state);
    let sample_deleted = vec![
        DeletedAcrossSnapshotEntry {
            name: "quarterly-roadmap-2027.md".into(),
            kind: "file".into(),
            size: 15_155,
            modified_unix_seconds: 1_767_008_000,
            last_seen_snapshot_id: "00000000-0000-0000-0000-000000000001".into(),
            last_seen_snapshot_title: "Today 14:00 · Hourly Snapshot".into(),
            last_seen_created_at: chrono::Utc::now() - chrono::Duration::hours(2),
            snapshot_count: 4,
            distinct_version_count: 2,
        },
        DeletedAcrossSnapshotEntry {
            name: "signed-vendor-invoice-09.pdf".into(),
            kind: "file".into(),
            size: 1_300_234,
            modified_unix_seconds: 1_766_900_000,
            last_seen_snapshot_id: "00000000-0000-0000-0000-000000000002".into(),
            last_seen_snapshot_title: "Yesterday 18:00 · Automatic".into(),
            last_seen_created_at: chrono::Utc::now() - chrono::Duration::days(1),
            snapshot_count: 2,
            distinct_version_count: 1,
        },
    ];
    apply_loaded_deleted_entries(&state, sample_deleted, 2);
    window
}

fn smoke_snapshots() -> Vec<PersonalSnapshot> {
    vec![
        PersonalSnapshot {
            id: "00000000-0000-0000-0000-000000000001".into(),
            kind: "automatic".into(),
            state: "ready".into(),
            created_at: chrono::Utc::now() - chrono::Duration::hours(1),
            title: "Today 14:00 · Hourly Snapshot".into(),
            reason: "Automatic".into(),
            pinned: false,
        },
        PersonalSnapshot {
            id: "00000000-0000-0000-0000-000000000002".into(),
            kind: "manual".into(),
            state: "ready".into(),
            created_at: chrono::Utc::now() - chrono::Duration::days(1),
            title: "Yesterday 18:00 · Manual".into(),
            reason: "Manual".into(),
            pinned: true,
        },
    ]
}

fn build_browser_window(
    parent: Option<&gtk::Window>,
    app: Option<&adw::Application>,
    scope: BrowserScope,
    snapshot_id: &str,
    snapshot_title: &str,
    initial_path: &str,
    initial_snapshots: Vec<BrowserSnapshotEntry>,
) -> (adw::Window, BrowserState) {
    let window = adw::Window::new();
    glass::apply_glass_window(&window);
    let browser_title = match &scope {
        BrowserScope::Home => tr("File Time Machine"),
        BrowserScope::System(_) => tr("Browse System Snapshot"),
    };
    window.set_title(Some(&browser_title));
    window.set_default_size(BROWSER_DEFAULT_WIDTH, BROWSER_DEFAULT_HEIGHT);
    if let Some(parent) = parent {
        window.set_transient_for(Some(parent));
    }
    if let Some(app) = app {
        window.set_application(Some(app));
    } else if let Some(parent) = parent
        && let Some(app) = parent.application()
    {
        window.set_application(Some(&app));
    }

    if let BrowserScope::System(lease) = &scope {
        lease.acquire_window();
    }

    let toolbar = adw::ToolbarView::new();
    let header = adw::HeaderBar::new();

    let up_button = gtk::Button::from_icon_name("go-up-symbolic");
    up_button.add_css_class("bsm-btn-secondary");
    up_button.set_tooltip_text(Some(&tr("Parent folder")));
    header.pack_start(&up_button);

    let switcher = if scope.supports_snapshot_switching() {
        let title_lbl = gtk::Label::new(Some(&browser_title));
        title_lbl.add_css_class("bsm-header-title");
        title_lbl.set_margin_start(6);
        header.pack_start(&title_lbl);

        let sw = build_timeline_switcher(snapshot_title);
        header.set_title_widget(Some(&sw.container));
        Some(sw)
    } else {
        header.set_title_widget(Some(&adw::WindowTitle::new(&browser_title, snapshot_title)));
        None
    };

    let refresh_button = gtk::Button::from_icon_name("view-refresh-symbolic");
    refresh_button.set_tooltip_text(Some(&tr("Refresh folder")));
    header.pack_end(&refresh_button);
    toolbar.add_top_bar(&header);

    // Sub-toolbar Row 1: breadcrumbs on start, Single Snapshot / Deleted Across History toggle on end (Home).
    let nav_row = gtk::Box::new(gtk::Orientation::Horizontal, 12);
    nav_row.set_margin_top(6);
    nav_row.set_margin_bottom(6);
    nav_row.set_margin_start(16);
    nav_row.set_margin_end(16);

    let crumb_scroll = gtk::ScrolledWindow::new();
    crumb_scroll.set_hscrollbar_policy(gtk::PolicyType::Automatic);
    crumb_scroll.set_vscrollbar_policy(gtk::PolicyType::Never);
    crumb_scroll.set_hexpand(true);
    let breadcrumbs_box = gtk::Box::new(gtk::Orientation::Horizontal, 4);
    breadcrumbs_box.set_valign(gtk::Align::Center);
    crumb_scroll.set_child(Some(&breadcrumbs_box));
    nav_row.append(&crumb_scroll);

    let (mode_single_btn, mode_deleted_btn) = if scope.is_home() {
        let mode_seg = gtk::Box::new(gtk::Orientation::Horizontal, 2);
        mode_seg.add_css_class("bsm-segment");
        mode_seg.add_css_class("bsm-segment-compact");
        mode_seg.set_valign(gtk::Align::Center);

        let single_btn = gtk::ToggleButton::with_label(&tr("This Snapshot"));
        single_btn.set_active(true);
        let deleted_btn = gtk::ToggleButton::with_label(&tr("Deleted Across History"));
        deleted_btn.set_group(Some(&single_btn));
        mode_seg.append(&single_btn);
        mode_seg.append(&deleted_btn);
        nav_row.append(&mode_seg);
        (Some(single_btn), Some(deleted_btn))
    } else {
        (None, None)
    };

    // Sub-toolbar Row 2: search + type filter on start, status filter pills (or deleted-scan info) on end.
    let filter_row = gtk::Box::new(gtk::Orientation::Horizontal, 10);
    filter_row.set_margin_bottom(8);
    filter_row.set_margin_start(16);
    filter_row.set_margin_end(16);

    let search_entry = gtk::SearchEntry::new();
    search_entry.add_css_class("bsm-search");
    search_entry.set_placeholder_text(Some(&tr("Search in folder…")));
    search_entry.set_width_chars(24);

    let category_labels: Vec<String> = FileCategory::FILTER_CHOICES
        .iter()
        .map(|cat| cat.label())
        .collect();
    let category_refs: Vec<&str> = category_labels.iter().map(String::as_str).collect();
    let category_dropdown = gtk::DropDown::from_strings(&category_refs);
    category_dropdown.set_tooltip_text(Some(&tr("Filter by file type")));

    let filter_spacer = gtk::Box::new(gtk::Orientation::Horizontal, 0);
    filter_spacer.set_hexpand(true);

    let filter_right_stack = gtk::Stack::new();
    filter_right_stack.set_valign(gtk::Align::Center);
    filter_right_stack.set_transition_type(gtk::StackTransitionType::Crossfade);

    let status_seg = gtk::Box::new(gtk::Orientation::Horizontal, 2);
    status_seg.add_css_class("bsm-segment");
    status_seg.add_css_class("bsm-segment-compact");
    let status_all_btn = gtk::ToggleButton::with_label(&tr("All"));
    status_all_btn.set_active(true);
    let status_deleted_btn = gtk::ToggleButton::with_label(&tr("Deleted"));
    status_deleted_btn.set_group(Some(&status_all_btn));
    let status_changed_btn = gtk::ToggleButton::with_label(&tr("Changed"));
    status_changed_btn.set_group(Some(&status_all_btn));
    status_seg.append(&status_all_btn);
    status_seg.append(&status_deleted_btn);
    status_seg.append(&status_changed_btn);
    filter_right_stack.add_named(&status_seg, Some("status"));

    let deleted_info_pill = gtk::Label::new(None);
    deleted_info_pill.add_css_class("bsm-pill");
    deleted_info_pill.set_halign(gtk::Align::End);
    filter_right_stack.add_named(&deleted_info_pill, Some("deleted-info"));
    filter_right_stack.set_visible_child_name("status");

    filter_row.append(&search_entry);
    filter_row.append(&category_dropdown);
    filter_row.append(&filter_spacer);
    filter_row.append(&filter_right_stack);

    // Split workspace: left file list card, right File Inspector card.
    let paned = gtk::Paned::new(gtk::Orientation::Horizontal);
    paned.set_vexpand(true);
    paned.set_hexpand(true);
    paned.set_margin_start(16);
    paned.set_margin_end(16);
    paned.set_margin_bottom(12);
    paned.set_shrink_start_child(false);
    paned.set_shrink_end_child(false);
    paned.set_resize_start_child(true);
    paned.set_resize_end_child(false);
    paned.set_position(768);

    // Left glass card
    let list_card = gtk::Box::new(gtk::Orientation::Vertical, 0);
    list_card.add_css_class("bsm-card");
    list_card.set_margin_end(8);
    list_card.set_hexpand(true);
    list_card.set_vexpand(true);

    let list_header = gtk::Box::new(gtk::Orientation::Horizontal, 10);
    list_header.set_margin_top(10);
    list_header.set_margin_bottom(10);
    list_header.set_margin_start(14);
    list_header.set_margin_end(14);
    let select_all_check = gtk::CheckButton::with_label(&tr("Select all"));
    select_all_check.set_valign(gtk::Align::Center);
    let summary_label = gtk::Label::new(None);
    summary_label.add_css_class("dim-label");
    summary_label.add_css_class("caption");
    summary_label.set_halign(gtk::Align::End);
    summary_label.set_hexpand(true);
    summary_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
    let restoring_pill = gtk::Label::new(Some(&tr("Restoring…")));
    restoring_pill.add_css_class("bsm-pill");
    restoring_pill.add_css_class("bsm-badge-changed");
    restoring_pill.set_valign(gtk::Align::Center);
    restoring_pill.set_visible(false);
    list_header.append(&select_all_check);
    list_header.append(&summary_label);
    list_header.append(&restoring_pill);
    list_card.append(&list_header);

    let list_sep = gtk::Separator::new(gtk::Orientation::Horizontal);
    list_sep.add_css_class("bsm-hairline");
    list_card.append(&list_sep);

    let list_stack = gtk::Stack::new();
    list_stack.set_vexpand(true);
    list_stack.set_transition_type(gtk::StackTransitionType::Crossfade);

    let loading_page = adw::StatusPage::new();
    loading_page.set_icon_name(Some("content-loading-symbolic"));
    loading_page.set_title(&tr("Loading folder…"));
    list_stack.add_named(&loading_page, Some("loading"));

    let empty_page = adw::StatusPage::new();
    empty_page.set_icon_name(Some("folder-symbolic"));
    empty_page.set_title(&tr("This folder is empty"));
    empty_page.set_description(Some(&tr(
        "No regular files or subfolders were recorded here in this snapshot.",
    )));
    list_stack.add_named(&empty_page, Some("empty"));

    let missing_page = adw::StatusPage::new();
    missing_page.set_icon_name(Some("folder-symbolic"));
    missing_page.set_title(&tr("Folder did not exist in this snapshot"));
    missing_page.set_description(Some(&tr(
        "This folder was created after this snapshot was taken, or had a different path.",
    )));
    let missing_parent_btn = gtk::Button::with_label(&tr("Go to Parent Folder"));
    missing_parent_btn.add_css_class("bsm-btn-secondary");
    missing_parent_btn.add_css_class("bsm-pill-btn");
    missing_parent_btn.set_halign(gtk::Align::Center);
    missing_page.set_child(Some(&missing_parent_btn));
    list_stack.add_named(&missing_page, Some("missing-in-snapshot"));

    let no_deleted_page = adw::StatusPage::new();
    no_deleted_page.set_icon_name(Some("object-select-symbolic"));
    no_deleted_page.set_title(&tr("No deleted files found in this folder"));
    no_deleted_page.set_description(Some(&tr(
        "Every file recorded across recent Home snapshots is still present here.",
    )));
    list_stack.add_named(&no_deleted_page, Some("no-deleted"));

    let no_matches_page = adw::StatusPage::new();
    no_matches_page.set_icon_name(Some("system-search-symbolic"));
    no_matches_page.set_title(&tr("No matching files"));
    no_matches_page.set_description(Some(&tr(
        "Try a different filename or clear the active filters.",
    )));
    let clear_filters_btn = gtk::Button::with_label(&tr("Clear filters"));
    clear_filters_btn.add_css_class("bsm-btn-secondary");
    clear_filters_btn.add_css_class("bsm-pill-btn");
    clear_filters_btn.set_halign(gtk::Align::Center);
    no_matches_page.set_child(Some(&clear_filters_btn));
    list_stack.add_named(&no_matches_page, Some("no-matches"));

    let scrolled = gtk::ScrolledWindow::new();
    scrolled.set_overlay_scrolling(false);
    scrolled.set_hscrollbar_policy(gtk::PolicyType::Never);
    scrolled.set_vscrollbar_policy(gtk::PolicyType::Automatic);
    scrolled.set_vexpand(true);
    let list = gtk::ListBox::new();
    list.set_selection_mode(gtk::SelectionMode::Single);
    list.set_activate_on_single_click(false);
    list.add_css_class("bsm-file-list");
    list.set_margin_top(6);
    list.set_margin_bottom(6);
    list.set_margin_start(6);
    list.set_margin_end(6);
    scrolled.set_child(Some(&list));
    list_stack.add_named(&scrolled, Some("list"));
    list_card.append(&list_stack);
    paned.set_start_child(Some(&list_card));

    // Right glass Inspector card
    let (inspector_card, inspector) = build_inspector_panel(&scope, snapshot_title);
    inspector_card.set_margin_start(8);
    paned.set_end_child(Some(&inspector_card));

    let body = gtk::Box::new(gtk::Orientation::Vertical, 0);
    body.append(&nav_row);
    body.append(&filter_row);
    body.append(&paned);
    toolbar.set_content(Some(&body));

    // Bottom non-blocking footer bar
    let (footer_widget, footer) = build_footer_bar(&scope);
    toolbar.add_bottom_bar(&footer_widget);

    window.set_content(Some(&toolbar));

    let temp_preview = Arc::new(TempPreviewGuard::new());
    let state = BrowserState {
        window: window.downgrade(),
        scope: scope.clone(),
        snapshot_id: Rc::new(RefCell::new(snapshot_id.to_string())),
        snapshot_title: Rc::new(RefCell::new(snapshot_title.to_string())),
        snapshots: Rc::new(RefCell::new(initial_snapshots)),
        mode: Rc::new(Cell::new(BrowserMode::SingleSnapshot)),
        status_filter: Rc::new(Cell::new(StatusFilter::All)),
        current_path: Rc::new(RefCell::new(initial_path.to_string())),
        all_entries: Rc::new(RefCell::new(Vec::new())),
        visible_entries: Rc::new(RefCell::new(Vec::new())),
        deleted_entries: Rc::new(RefCell::new(Vec::new())),
        visible_deleted_entries: Rc::new(RefCell::new(Vec::new())),
        deleted_scanned_count: Rc::new(Cell::new(0)),
        selected_names: Rc::new(RefCell::new(HashSet::new())),
        row_checks: Rc::new(RefCell::new(Vec::new())),
        highlighted_name: Rc::new(RefCell::new(None)),
        inspected: Rc::new(RefCell::new(None)),
        query: Rc::new(RefCell::new(String::new())),
        category: Rc::new(Cell::new(FileCategory::All)),
        syncing_select_all: Rc::new(Cell::new(false)),
        syncing_row_checks: Rc::new(Cell::new(false)),
        syncing_row_selection: Rc::new(Cell::new(false)),
        syncing_mode_toggles: Rc::new(Cell::new(false)),
        syncing_status_toggles: Rc::new(Cell::new(false)),
        load_generation: Rc::new(Cell::new(0)),
        search_debounce_gen: Rc::new(Cell::new(0)),
        render_limit: Rc::new(Cell::new(INITIAL_RENDER_BATCH)),
        rendered_count: Rc::new(Cell::new(0)),
        load_more_row: Rc::new(RefCell::new(None)),
        last_destination: Rc::new(RefCell::new(None)),
        last_restored_paths: Rc::new(RefCell::new(Vec::new())),
        active_cancel: Rc::new(RefCell::new(None)),
        restoring: Rc::new(Cell::new(false)),
        folder_missing: Rc::new(Cell::new(false)),
        temp_preview: Arc::clone(&temp_preview),
        up_button,
        switcher,
        breadcrumbs_box,
        mode_single_btn,
        mode_deleted_btn,
        search_entry,
        category_dropdown,
        filter_right_stack,
        status_all_btn,
        status_deleted_btn,
        status_changed_btn,
        deleted_info_pill,
        select_all_check,
        summary_label,
        restoring_pill,
        list_stack,
        missing_parent_btn,
        list,
        inspector,
        footer,
    };

    let scope_close = scope;
    let cancel_close = Rc::clone(&state.active_cancel);
    let preview_close = Arc::clone(&temp_preview);
    window.connect_close_request(move |_| {
        if let Some(cancel) = cancel_close.borrow().as_ref() {
            cancel.store(true, Ordering::Relaxed);
        }
        preview_close.cleanup();
        if let BrowserScope::System(lease) = &scope_close {
            lease.release_window();
        }
        glib::Propagation::Proceed
    });

    wire_browser_events(&window, &state, &refresh_button, &clear_filters_btn);
    rebuild_timeline_switcher(&state);
    rebuild_breadcrumbs(&state);
    update_footer_buttons(&state);

    (window, state)
}

fn build_timeline_switcher(snapshot_title: &str) -> TimelineSwitcherWidgets {
    let container = gtk::Box::new(gtk::Orientation::Horizontal, 2);
    container.add_css_class("bsm-timeline-switcher");
    container.set_valign(gtk::Align::Center);

    let older_btn = gtk::Button::from_icon_name("go-previous-symbolic");
    older_btn.set_tooltip_text(Some(&tr("Older snapshot")));
    older_btn.set_sensitive(false);

    let menu_content = gtk::Box::new(gtk::Orientation::Horizontal, 6);
    let clock_icon = gtk::Image::from_icon_name("document-open-recent-symbolic");
    clock_icon.set_pixel_size(14);
    let menu_label = gtk::Label::new(Some(snapshot_title));
    menu_label.add_css_class("caption");
    menu_label.set_max_width_chars(32);
    menu_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
    let arrow = gtk::Image::from_icon_name("pan-down-symbolic");
    arrow.set_pixel_size(12);
    menu_content.append(&clock_icon);
    menu_content.append(&menu_label);
    menu_content.append(&arrow);

    let popover = gtk::Popover::new();
    let pop_scroll = gtk::ScrolledWindow::new();
    pop_scroll.set_policy(gtk::PolicyType::Never, gtk::PolicyType::Automatic);
    pop_scroll.set_max_content_height(340);
    pop_scroll.set_propagate_natural_height(true);
    pop_scroll.set_min_content_width(300);
    let popover_list = gtk::ListBox::new();
    popover_list.set_selection_mode(gtk::SelectionMode::None);
    popover_list.add_css_class("bsm-file-list");
    popover_list.set_margin_top(4);
    popover_list.set_margin_bottom(4);
    popover_list.set_margin_start(4);
    popover_list.set_margin_end(4);
    pop_scroll.set_child(Some(&popover_list));
    popover.set_child(Some(&pop_scroll));

    let menu_btn = gtk::MenuButton::new();
    menu_btn.set_child(Some(&menu_content));
    menu_btn.set_popover(Some(&popover));
    menu_btn.set_tooltip_text(Some(&tr("Switch snapshot point in time")));

    let newer_btn = gtk::Button::from_icon_name("go-next-symbolic");
    newer_btn.set_tooltip_text(Some(&tr("Newer snapshot")));
    newer_btn.set_sensitive(false);

    container.append(&older_btn);
    container.append(&menu_btn);
    container.append(&newer_btn);

    TimelineSwitcherWidgets {
        container,
        older_btn,
        menu_label,
        popover,
        popover_list,
        newer_btn,
    }
}

fn build_inspector_panel(scope: &BrowserScope, snapshot_title: &str) -> (gtk::Box, InspectorWidgets) {
    let card = gtk::Box::new(gtk::Orientation::Vertical, 12);
    card.add_css_class("bsm-card");
    card.add_css_class("bsm-inspector");
    card.set_width_request(INSPECTOR_MIN_WIDTH);
    card.set_vexpand(true);

    let inner = gtk::Box::new(gtk::Orientation::Vertical, 12);
    inner.set_margin_top(16);
    inner.set_margin_bottom(16);
    inner.set_margin_start(16);
    inner.set_margin_end(16);
    inner.set_vexpand(true);

    let head = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let kicker = gtk::Label::new(Some(&tr("File Inspector")));
    kicker.add_css_class("caption-heading");
    kicker.add_css_class("dim-label");
    kicker.set_halign(gtk::Align::Start);
    kicker.set_hexpand(true);
    let badge = gtk::Label::new(None);
    badge.add_css_class("bsm-pill");
    badge.set_visible(false);

    let compare_segment = gtk::Box::new(gtk::Orientation::Horizontal, 2);
    compare_segment.add_css_class("bsm-segment");
    compare_segment.add_css_class("bsm-segment-compact");
    compare_segment.set_visible(false);
    let compare_snap_btn = gtk::ToggleButton::with_label(&tr("Snapshot"));
    compare_snap_btn.set_active(true);
    let compare_side_btn = gtk::ToggleButton::with_label(&tr("Side-by-Side"));
    compare_side_btn.set_group(Some(&compare_snap_btn));
    compare_segment.append(&compare_snap_btn);
    compare_segment.append(&compare_side_btn);

    head.append(&kicker);
    head.append(&badge);
    head.append(&compare_segment);
    inner.append(&head);

    let preview_well = gtk::Box::new(gtk::Orientation::Vertical, 0);
    preview_well.add_css_class("bsm-preview-well");
    preview_well.set_size_request(-1, 204);
    preview_well.set_vexpand(false);

    let preview_stack = gtk::Stack::new();
    preview_stack.set_vexpand(true);
    preview_stack.set_hexpand(true);
    preview_stack.set_vhomogeneous(false);
    preview_stack.set_transition_type(gtk::StackTransitionType::Crossfade);

    // 1. Empty state
    let empty_box = gtk::Box::new(gtk::Orientation::Vertical, 8);
    empty_box.set_valign(gtk::Align::Center);
    empty_box.set_halign(gtk::Align::Center);
    empty_box.set_margin_start(16);
    empty_box.set_margin_end(16);
    let empty_icon = gtk::Image::from_icon_name("document-properties-symbolic");
    empty_icon.set_pixel_size(32);
    empty_icon.add_css_class("dim-label");
    let empty_label = gtk::Label::new(Some(&tr("Select a file to inspect and preview it.")));
    empty_label.add_css_class("dim-label");
    empty_label.set_wrap(true);
    empty_label.set_justify(gtk::Justification::Center);
    empty_box.append(&empty_icon);
    empty_box.append(&empty_label);
    preview_stack.add_named(&empty_box, Some("empty"));

    // 2. Loading spinner
    let loading_box = gtk::Box::new(gtk::Orientation::Vertical, 8);
    loading_box.set_valign(gtk::Align::Center);
    loading_box.set_halign(gtk::Align::Center);
    let spinner = gtk::Spinner::new();
    spinner.set_spinning(true);
    spinner.set_size_request(28, 28);
    let loading_label = gtk::Label::new(Some(&tr("Loading preview…")));
    loading_label.add_css_class("dim-label");
    loading_label.add_css_class("caption");
    loading_box.append(&spinner);
    loading_box.append(&loading_label);
    preview_stack.add_named(&loading_box, Some("loading"));

    // 3. Single Image preview
    let image_box = gtk::Box::new(gtk::Orientation::Vertical, 4);
    image_box.set_margin_top(6);
    image_box.set_margin_bottom(6);
    image_box.set_margin_start(6);
    image_box.set_margin_end(6);
    let picture = gtk::Picture::new();
    picture.set_content_fit(gtk::ContentFit::Contain);
    picture.set_can_shrink(true);
    picture.set_vexpand(true);
    picture.set_hexpand(true);
    let image_dimensions = gtk::Label::new(None);
    image_dimensions.add_css_class("caption");
    image_dimensions.add_css_class("dim-label");
    image_dimensions.add_css_class("bsm-mono");
    image_dimensions.set_halign(gtk::Align::End);
    image_box.append(&picture);
    image_box.append(&image_dimensions);
    preview_stack.add_named(&image_box, Some("image"));

    // 4. Side-by-Side Image visual compare
    let compare_box = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    compare_box.set_homogeneous(true);
    compare_box.set_margin_top(6);
    compare_box.set_margin_bottom(6);
    compare_box.set_margin_start(6);
    compare_box.set_margin_end(6);

    let snap_col = gtk::Box::new(gtk::Orientation::Vertical, 2);
    snap_col.add_css_class("bsm-compare-card");
    let compare_snap_picture = gtk::Picture::new();
    compare_snap_picture.set_content_fit(gtk::ContentFit::Contain);
    compare_snap_picture.set_can_shrink(true);
    compare_snap_picture.set_vexpand(true);
    compare_snap_picture.set_hexpand(true);
    let compare_snap_title = gtk::Label::new(Some(&tr("Snapshot")));
    compare_snap_title.add_css_class("caption");
    compare_snap_title.set_ellipsize(gtk::pango::EllipsizeMode::End);
    let compare_snap_caption = gtk::Label::new(None);
    compare_snap_caption.add_css_class("caption");
    compare_snap_caption.add_css_class("dim-label");
    compare_snap_caption.add_css_class("bsm-mono");
    compare_snap_caption.set_ellipsize(gtk::pango::EllipsizeMode::End);
    snap_col.append(&compare_snap_picture);
    snap_col.append(&compare_snap_title);
    snap_col.append(&compare_snap_caption);

    let live_col = gtk::Box::new(gtk::Orientation::Vertical, 2);
    live_col.add_css_class("bsm-compare-card");
    let compare_live_picture = gtk::Picture::new();
    compare_live_picture.set_content_fit(gtk::ContentFit::Contain);
    compare_live_picture.set_can_shrink(true);
    compare_live_picture.set_vexpand(true);
    compare_live_picture.set_hexpand(true);
    let compare_live_title = gtk::Label::new(Some(&tr("Live")));
    compare_live_title.add_css_class("caption");
    compare_live_title.set_ellipsize(gtk::pango::EllipsizeMode::End);
    let compare_live_caption = gtk::Label::new(None);
    compare_live_caption.add_css_class("caption");
    compare_live_caption.add_css_class("dim-label");
    compare_live_caption.add_css_class("bsm-mono");
    compare_live_caption.set_ellipsize(gtk::pango::EllipsizeMode::End);
    live_col.append(&compare_live_picture);
    live_col.append(&compare_live_title);
    live_col.append(&compare_live_caption);

    compare_box.append(&snap_col);
    compare_box.append(&live_col);
    preview_stack.add_named(&compare_box, Some("image-compare"));

    // 5. Text preview
    let text_box = gtk::Box::new(gtk::Orientation::Vertical, 4);
    let text_scroll = gtk::ScrolledWindow::new();
    text_scroll.set_vexpand(true);
    text_scroll.set_hexpand(true);
    text_scroll.set_policy(gtk::PolicyType::Automatic, gtk::PolicyType::Automatic);
    let text_view = gtk::TextView::new();
    text_view.set_editable(false);
    text_view.set_cursor_visible(false);
    text_view.set_wrap_mode(gtk::WrapMode::WordChar);
    text_view.set_top_margin(8);
    text_view.set_bottom_margin(8);
    text_view.set_left_margin(10);
    text_view.set_right_margin(10);
    text_view.add_css_class("bsm-mono");
    text_view.add_css_class("bsm-text-preview");
    text_scroll.set_child(Some(&text_view));
    let text_truncated_note = gtk::Label::new(Some(&tr("Showing preview excerpt")));
    text_truncated_note.add_css_class("caption");
    text_truncated_note.add_css_class("dim-label");
    text_truncated_note.set_halign(gtk::Align::End);
    text_truncated_note.set_margin_end(8);
    text_truncated_note.set_margin_bottom(4);
    text_truncated_note.set_visible(false);
    text_box.append(&text_scroll);
    text_box.append(&text_truncated_note);
    preview_stack.add_named(&text_box, Some("text"));

    // 6. Unsupported / binary / folder
    let unsupported_box = gtk::Box::new(gtk::Orientation::Vertical, 8);
    unsupported_box.set_valign(gtk::Align::Center);
    unsupported_box.set_halign(gtk::Align::Center);
    unsupported_box.set_margin_start(16);
    unsupported_box.set_margin_end(16);
    let unsupported_icon = gtk::Image::from_icon_name("text-x-generic-symbolic");
    unsupported_icon.set_pixel_size(36);
    unsupported_icon.add_css_class("dim-label");
    let unsupported_label = gtk::Label::new(None);
    unsupported_label.add_css_class("dim-label");
    unsupported_label.add_css_class("caption");
    unsupported_label.set_wrap(true);
    unsupported_label.set_justify(gtk::Justification::Center);
    unsupported_box.append(&unsupported_icon);
    unsupported_box.append(&unsupported_label);
    preview_stack.add_named(&unsupported_box, Some("unsupported"));

    preview_stack.set_visible_child_name("empty");
    let preview_clamp = adw::Clamp::new();
    preview_clamp.set_orientation(gtk::Orientation::Vertical);
    preview_clamp.set_maximum_size(204);
    preview_clamp.set_tightening_threshold(204);
    preview_clamp.set_vexpand(true);
    preview_clamp.set_hexpand(true);
    preview_clamp.set_child(Some(&preview_stack));
    preview_well.append(&preview_clamp);

    let body_scroll = gtk::ScrolledWindow::new();
    body_scroll.set_policy(gtk::PolicyType::Never, gtk::PolicyType::Automatic);
    body_scroll.set_propagate_natural_height(false);
    body_scroll.set_vexpand(true);
    body_scroll.set_hexpand(true);

    let body_box = gtk::Box::new(gtk::Orientation::Vertical, 12);
    body_box.append(&preview_well);

    let name_label = gtk::Label::new(None);
    name_label.add_css_class("heading");
    name_label.set_halign(gtk::Align::Start);
    name_label.set_xalign(0.0);
    name_label.set_wrap(true);
    name_label.set_wrap_mode(gtk::pango::WrapMode::WordChar);
    name_label.set_selectable(true);
    body_box.append(&name_label);

    let meta_box = gtk::Box::new(gtk::Orientation::Vertical, 6);
    meta_box.set_visible(false);
    let (status_row, _, status_value) = meta_kv_row(&tr("Status"), false);
    status_row.set_visible(false);
    let (size_row, _, size_value) = meta_kv_row(&tr("Size"), false);
    let (modified_row, _, modified_value) = meta_kv_row(&tr("Modified"), false);
    let (current_modified_row, _, current_modified_value) =
        meta_kv_row(&tr("Current Modified"), false);
    current_modified_row.set_visible(false);
    let (path_row, _, path_value) = meta_kv_row(&tr("Location"), true);
    let (snapshot_row, snapshot_key, snapshot_value) = meta_kv_row(&tr("Snapshot"), false);
    snapshot_value.set_text(snapshot_title);
    let (history_row, _, history_value) = meta_kv_row(&tr("History"), false);
    history_row.set_visible(false);

    meta_box.append(&status_row);
    meta_box.append(&size_row);
    meta_box.append(&modified_row);
    meta_box.append(&current_modified_row);
    meta_box.append(&path_row);
    meta_box.append(&snapshot_row);
    meta_box.append(&history_row);
    body_box.append(&meta_box);

    body_scroll.set_child(Some(&body_box));
    inner.append(&body_scroll);

    let action_row = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let open_button = gtk::Button::with_label(&tr("Open Temporary Copy"));
    open_button.add_css_class("bsm-btn-secondary");
    open_button.set_hexpand(true);
    open_button.set_sensitive(false);

    let versions_button = gtk::Button::with_label(&tr("Versions"));
    versions_button.add_css_class("bsm-btn-secondary");
    versions_button.set_visible(scope.supports_snapshot_switching());
    versions_button.set_sensitive(false);
    versions_button.set_tooltip_text(Some(&tr("Inspect all snapshot versions of this item")));

    action_row.append(&open_button);
    action_row.append(&versions_button);
    inner.append(&action_row);

    card.append(&inner);

    let widgets = InspectorWidgets {
        kicker,
        badge,
        compare_segment,
        compare_snap_btn,
        compare_side_btn,
        preview_stack,
        picture,
        image_dimensions,
        compare_snap_picture,
        compare_snap_caption,
        compare_live_picture,
        compare_live_caption,
        text_view,
        text_truncated_note,
        unsupported_icon,
        unsupported_label,
        name_label,
        meta_box,
        status_row,
        status_value,
        size_value,
        modified_value,
        current_modified_row,
        current_modified_value,
        path_value,
        snapshot_key,
        snapshot_value,
        history_row,
        history_value,
        open_button,
        versions_button,
        preview_generation: Rc::new(Cell::new(0)),
        image_mode: Rc::new(Cell::new(InspectorImageMode::Snapshot)),
        last_snap_texture: Rc::new(RefCell::new(None)),
        last_live_texture: Rc::new(RefCell::new(None)),
        syncing_compare_toggle: Rc::new(Cell::new(false)),
    };
    (card, widgets)
}

fn meta_kv_row(label_text: &str, monospace: bool) -> (gtk::Box, gtk::Label, gtk::Label) {
    let row = gtk::Box::new(gtk::Orientation::Horizontal, 10);
    let key = gtk::Label::new(Some(label_text));
    key.add_css_class("dim-label");
    key.add_css_class("caption");
    key.set_halign(gtk::Align::Start);
    let value = gtk::Label::new(None);
    value.add_css_class("caption");
    if monospace {
        value.add_css_class("bsm-mono");
    }
    value.set_halign(gtk::Align::End);
    value.set_hexpand(true);
    value.set_ellipsize(gtk::pango::EllipsizeMode::Middle);
    value.set_selectable(true);
    row.append(&key);
    row.append(&value);
    (row, key, value)
}

fn build_footer_bar(scope: &BrowserScope) -> (gtk::Box, FooterWidgets) {
    let bar = gtk::Box::new(gtk::Orientation::Horizontal, 12);
    bar.add_css_class("bsm-footer-bar");
    bar.set_margin_top(8);
    bar.set_margin_bottom(10);
    bar.set_margin_start(16);
    bar.set_margin_end(16);

    let left_stack = gtk::Stack::new();
    left_stack.set_hexpand(true);
    left_stack.set_valign(gtk::Align::Center);
    left_stack.set_transition_type(gtk::StackTransitionType::Crossfade);

    let hint_box = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let shield_icon = gtk::Image::from_icon_name("security-high-symbolic");
    shield_icon.set_pixel_size(16);
    shield_icon.add_css_class("bsm-status-ok");
    let hint_text = if scope.is_home() {
        tr("Read-only snapshot — existing files are never overwritten automatically.")
    } else {
        tr("Administrator read-only system snapshot — exported files are saved as copies.")
    };
    let hint_label = gtk::Label::new(Some(&hint_text));
    hint_label.add_css_class("caption");
    hint_label.add_css_class("dim-label");
    hint_label.set_halign(gtk::Align::Start);
    hint_label.set_xalign(0.0);
    hint_label.set_wrap(true);
    hint_label.set_wrap_mode(gtk::pango::WrapMode::WordChar);
    hint_label.set_lines(2);
    hint_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
    hint_label.set_tooltip_text(Some(&hint_text));
    hint_box.append(&shield_icon);
    hint_box.append(&hint_label);
    left_stack.add_named(&hint_box, Some("hint"));

    let progress_box = gtk::Box::new(gtk::Orientation::Vertical, 4);
    progress_box.set_hexpand(true);
    let progress_head = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let progress_label = gtk::Label::new(Some(&tr("Recovering files…")));
    progress_label.add_css_class("caption");
    progress_label.set_halign(gtk::Align::Start);
    progress_label.set_hexpand(true);
    progress_label.set_ellipsize(gtk::pango::EllipsizeMode::Middle);
    let progress_percent = gtk::Label::new(None);
    progress_percent.set_text(&format_percent(0));
    progress_percent.add_css_class("caption");
    progress_percent.add_css_class("bsm-mono");
    progress_percent.add_css_class("accent");
    progress_percent.set_halign(gtk::Align::End);
    progress_head.append(&progress_label);
    progress_head.append(&progress_percent);
    let progress_bar = gtk::ProgressBar::new();
    progress_bar.set_hexpand(true);
    progress_box.append(&progress_head);
    progress_box.append(&progress_bar);
    left_stack.add_named(&progress_box, Some("progress"));

    let done_box = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let done_icon = gtk::Image::from_icon_name("object-select-symbolic");
    done_icon.set_pixel_size(16);
    done_icon.add_css_class("bsm-status-ok");
    let done_label = gtk::Label::new(None);
    done_label.add_css_class("caption");
    done_label.set_halign(gtk::Align::Start);
    done_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
    let done_open_btn = gtk::Button::with_label(&tr("Open in Files"));
    done_open_btn.add_css_class("bsm-btn-secondary");
    done_box.append(&done_icon);
    done_box.append(&done_label);
    done_box.append(&done_open_btn);
    left_stack.add_named(&done_box, Some("done"));

    let error_box = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let error_icon = gtk::Image::from_icon_name("dialog-warning-symbolic");
    error_icon.set_pixel_size(16);
    error_icon.add_css_class("bsm-status-warn");
    let error_label = gtk::Label::new(None);
    error_label.add_css_class("caption");
    error_label.set_halign(gtk::Align::Start);
    error_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
    let error_open_btn = gtk::Button::with_label(&tr("Open in Files"));
    error_open_btn.add_css_class("bsm-btn-secondary");
    error_open_btn.set_visible(false);
    error_box.append(&error_icon);
    error_box.append(&error_label);
    error_box.append(&error_open_btn);
    left_stack.add_named(&error_box, Some("error"));

    left_stack.set_visible_child_name("hint");
    bar.append(&left_stack);

    let actions = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let secondary_btn = gtk::Button::with_label(&if scope.is_home() {
        tr("Recover to…")
    } else {
        tr("Copy This Folder…")
    });
    secondary_btn.add_css_class("bsm-btn-secondary");

    let primary_btn = gtk::Button::with_label(&if scope.is_home() {
        tr("Restore Copy Here")
    } else {
        tr("Copy Selected to…")
    });
    primary_btn.add_css_class("suggested-action");

    let stop_btn = gtk::Button::with_label(&tr("Stop Recovery"));
    stop_btn.add_css_class("destructive-action");
    stop_btn.set_visible(false);

    actions.append(&secondary_btn);
    actions.append(&primary_btn);
    actions.append(&stop_btn);
    bar.append(&actions);

    let widgets = FooterWidgets {
        left_stack,
        progress_label,
        progress_percent,
        progress_bar,
        done_label,
        done_open_btn,
        error_label,
        error_open_btn,
        secondary_btn,
        primary_btn,
        stop_btn,
    };
    (bar, widgets)
}

fn wire_browser_events(
    window: &adw::Window,
    state: &BrowserState,
    refresh_button: &gtk::Button,
    clear_filters_btn: &gtk::Button,
) {
    // Parent folder button & missing-in-snapshot fallback button
    let st = state.clone();
    state.up_button.connect_clicked(move |_| {
        navigate_up(&st);
    });
    let st = state.clone();
    state.missing_parent_btn.connect_clicked(move |_| {
        navigate_up(&st);
    });

    // Timeline switcher older/newer buttons
    if let Some(switcher) = &state.switcher {
        let st = state.clone();
        switcher.older_btn.connect_clicked(move |_| {
            step_snapshot(&st, 1);
        });
        let st = state.clone();
        switcher.newer_btn.connect_clicked(move |_| {
            step_snapshot(&st, -1);
        });
    }

    // Mode switcher: This Snapshot / Deleted Across History
    if let (Some(single_btn), Some(deleted_btn)) = (&state.mode_single_btn, &state.mode_deleted_btn)
    {
        let st = state.clone();
        single_btn.connect_toggled(move |btn| {
            if st.syncing_mode_toggles.get() || !btn.is_active() {
                return;
            }
            if st.mode.get() != BrowserMode::SingleSnapshot {
                st.mode.set(BrowserMode::SingleSnapshot);
                st.selected_names.borrow_mut().clear();
                sync_mode_ui(&st);
                load_directory(&st, None);
            }
        });
        let st = state.clone();
        deleted_btn.connect_toggled(move |btn| {
            if st.syncing_mode_toggles.get() || !btn.is_active() {
                return;
            }
            if st.mode.get() != BrowserMode::DeletedAcrossHistory {
                st.mode.set(BrowserMode::DeletedAcrossHistory);
                st.selected_names.borrow_mut().clear();
                sync_mode_ui(&st);
                load_deleted_across_history(&st);
            }
        });
    }

    // Status filter pills: All / Deleted / Changed
    for (btn, filter) in [
        (&state.status_all_btn, StatusFilter::All),
        (&state.status_deleted_btn, StatusFilter::Deleted),
        (&state.status_changed_btn, StatusFilter::Changed),
    ] {
        let st = state.clone();
        btn.connect_toggled(move |toggle| {
            if st.syncing_status_toggles.get() || !toggle.is_active() {
                return;
            }
            if st.status_filter.get() != filter {
                st.status_filter.set(filter);
                render_current_list(&st, None);
            }
        });
    }

    // Refresh folder button
    let st = state.clone();
    refresh_button.connect_clicked(move |_| {
        if st.mode.get() == BrowserMode::DeletedAcrossHistory {
            load_deleted_across_history(&st);
        } else {
            let current_name = st
                .inspected
                .borrow()
                .as_ref()
                .map(|sel| sel.entry.name.clone());
            load_directory(&st, current_name);
        }
    });

    // Search changed (debounced automatically for large directories)
    let st = state.clone();
    state.search_entry.connect_search_changed(move |entry| {
        *st.query.borrow_mut() = entry.text().to_string();
        let debounce_gen = st.search_debounce_gen.get().wrapping_add(1);
        st.search_debounce_gen.set(debounce_gen);
        let large_dir = st.all_entries.borrow().len() > SEARCH_DEBOUNCE_THRESHOLD
            || st.deleted_entries.borrow().len() > SEARCH_DEBOUNCE_THRESHOLD;
        if !large_dir {
            render_current_list(&st, None);
            return;
        }
        let st_delayed = st.clone();
        glib::timeout_add_local_once(Duration::from_millis(SEARCH_DEBOUNCE_MS), move || {
            if st_delayed.search_debounce_gen.get() == debounce_gen
                && st_delayed.window().is_some()
            {
                render_current_list(&st_delayed, None);
            }
        });
    });

    // Category filter changed
    let st = state.clone();
    state
        .category_dropdown
        .connect_selected_notify(move |dropdown| {
            st.category.set(FileCategory::from_index(dropdown.selected()));
            render_current_list(&st, None);
        });

    // Clear filters button
    let st = state.clone();
    clear_filters_btn.connect_clicked(move |_| {
        reset_filters(&st);
        render_current_list(&st, None);
    });

    // Select all checkbox (updates row checks in-place without rebuilding list or reloading preview)
    let st = state.clone();
    state.select_all_check.connect_toggled(move |check| {
        if st.syncing_select_all.get() {
            return;
        }
        let visible_names = current_visible_names(&st);
        {
            let mut selected = st.selected_names.borrow_mut();
            if check.is_active() {
                for name in visible_names {
                    selected.insert(name);
                }
            } else {
                for name in visible_names {
                    selected.remove(&name);
                }
            }
        }
        sync_row_checkbuttons(&st);
        update_selection_summary(&st);
        update_footer_buttons(&st);
    });

    // Row single-click / arrow navigation updates Inspector
    let st = state.clone();
    state.list.connect_row_selected(move |_, row| {
        if st.syncing_row_selection.get() {
            return;
        }
        let selection = row
            .and_then(|r| usize::try_from(r.index()).ok())
            .and_then(|idx| visible_selection_at(&st, idx));
        inspect_selection(&st, selection);
    });

    // Double-click or Enter activates row (enters directory in Single Snapshot mode)
    let st = state.clone();
    state.list.connect_row_activated(move |_, row| {
        let Some(idx) = usize::try_from(row.index()).ok() else {
            return;
        };
        let Some(selection) = visible_selection_at(&st, idx) else {
            return;
        };
        if selection.entry.kind == "directory" {
            let next = join_relative(&st.current_path.borrow(), &selection.entry.name);
            if st.mode.get() == BrowserMode::DeletedAcrossHistory {
                *st.snapshot_id.borrow_mut() = selection.snapshot_id;
                *st.snapshot_title.borrow_mut() = selection.snapshot_title;
                st.mode.set(BrowserMode::SingleSnapshot);
                sync_mode_ui(&st);
                rebuild_timeline_switcher(&st);
            }
            navigate_to(&st, next, None);
        }
    });

    // Inspector Side-by-Side visual compare toggle
    for (btn, mode) in [
        (&state.inspector.compare_snap_btn, InspectorImageMode::Snapshot),
        (
            &state.inspector.compare_side_btn,
            InspectorImageMode::SideBySide,
        ),
    ] {
        let st = state.clone();
        btn.connect_toggled(move |toggle| {
            if st.inspector.syncing_compare_toggle.get() || !toggle.is_active() {
                return;
            }
            st.inspector.image_mode.set(mode);
            apply_inspector_image_view(&st.inspector);
        });
    }

    // Inspector action button (Open Temporary Copy for file / Open Folder for dir)
    let st = state.clone();
    state.inspector.open_button.connect_clicked(move |_| {
        let Some(selection) = st.inspected.borrow().clone() else {
            return;
        };
        if selection.entry.kind == "directory" {
            let next = join_relative(&st.current_path.borrow(), &selection.entry.name);
            if st.mode.get() == BrowserMode::DeletedAcrossHistory {
                *st.snapshot_id.borrow_mut() = selection.snapshot_id;
                *st.snapshot_title.borrow_mut() = selection.snapshot_title;
                st.mode.set(BrowserMode::SingleSnapshot);
                sync_mode_ui(&st);
                rebuild_timeline_switcher(&st);
            }
            navigate_to(&st, next, None);
        } else {
            open_temporary_copy(&st, &selection);
        }
    });

    // Inspector "Versions" button -> opens File / Folder History (Home) or System File History (@root)
    let st = state.clone();
    state.inspector.versions_button.connect_clicked(move |_| {
        if !st.scope.supports_snapshot_switching() {
            return;
        }
        let Some(selection) = st.inspected.borrow().clone() else {
            return;
        };
        let Some(win) = st.window() else {
            return;
        };
        let Some(app) = win.application().and_then(|a| a.downcast::<adw::Application>().ok())
        else {
            return;
        };
        let rel = join_relative(&st.current_path.borrow(), &selection.entry.name);
        let kind = if selection.entry.kind == "directory" {
            HistoryTargetKind::Directory
        } else {
            HistoryTargetKind::File
        };
        match &st.scope {
            BrowserScope::Home => {
                timeline::show_target(
                    &app,
                    HistoryTarget {
                        scope: HistoryScope::Home,
                        relative_path: rel,
                        kind,
                    },
                );
            }
            BrowserScope::System(lease) => {
                if kind == HistoryTargetKind::File {
                    timeline::show_system_target(
                        &app,
                        HistoryTarget {
                            scope: HistoryScope::System,
                            relative_path: rel,
                            kind,
                        },
                        Some(Arc::clone(lease)),
                    );
                }
            }
        }
    });

    // Footer: Open in Files buttons
    for btn in [&state.footer.done_open_btn, &state.footer.error_open_btn] {
        let st = state.clone();
        btn.connect_clicked(move |_| {
            let paths = st.last_restored_paths.borrow().clone();
            if paths.is_empty() {
                return;
            }
            let st_err = st.clone();
            glib::spawn_future_local(async move {
                let res = gio::spawn_blocking(move || reveal_in_file_manager(&paths))
                    .await
                    .map_err(|_| anyhow::anyhow!("Could not launch file manager"))
                    .and_then(|res| res);
                if let Err(error) = res
                    && let Some(win) = st_err.window()
                {
                    error_dialog(&win, &tr("Could Not Open Folder"), &error.to_string());
                }
            });
        });
    }

    // Footer: Stop Recovery button
    let st = state.clone();
    state.footer.stop_btn.connect_clicked(move |_| {
        if let Some(cancel) = st.active_cancel.borrow().as_ref() {
            cancel.store(true, Ordering::Relaxed);
            st.footer.progress_label.set_text(&tr("Stopping recovery…"));
        }
    });

    // Footer: Primary button (Home: Restore Copy Here; System: Copy Selected to…)
    let st = state.clone();
    state.footer.primary_btn.connect_clicked(move |_| {
        if st.is_restoring() {
            return;
        }
        let items = primary_action_restore_items(&st);
        if items.is_empty() {
            return;
        }
        if st.scope.is_home() {
            let Some(home_dir) = dirs::home_dir() else {
                if let Some(win) = st.window() {
                    error_dialog(
                        &win,
                        &tr("Recovery Failed"),
                        &tr("Your Home directory could not be located."),
                    );
                }
                return;
            };
            let timestamp_tag = chrono::Local::now().format("%Y-%m-%d %H-%M").to_string();
            start_batch_restore(
                &st,
                items,
                RestoreTarget::OriginalHomeFolder {
                    home_dir,
                    timestamp_tag,
                },
            );
        } else {
            choose_destination_folder(&st, items);
        }
    });

    // Footer: Secondary button (Home: Recover to… when checked/deleted, else Recover This Folder…; System: always Copy This Folder…)
    let st = state.clone();
    state.footer.secondary_btn.connect_clicked(move |_| {
        if st.is_restoring() {
            return;
        }
        let mut items = if st.scope.is_home() {
            if st.mode.get() == BrowserMode::DeletedAcrossHistory {
                primary_action_restore_items(&st)
            } else {
                selected_restore_items(&st)
            }
        } else {
            Vec::new()
        };
        if items.is_empty() {
            if st.mode.get() == BrowserMode::DeletedAcrossHistory {
                return;
            }
            let rel = st.current_path.borrow().clone();
            let fallback = if st.scope.is_home() {
                "Recovered Personal Files"
            } else {
                "Recovered System Files"
            };
            let leaf = std::path::Path::new(&rel)
                .file_name()
                .and_then(|v| v.to_str())
                .unwrap_or(fallback)
                .to_string();
            items.push(RestoreItem {
                relative_path: rel,
                name: leaf,
                is_directory: true,
                snapshot_id: None,
            });
        }
        choose_destination_folder(&st, items);
    });

    // Keyboard shortcuts: Ctrl+F search, Alt+Left/Right snapshot step, Backspace parent, Space toggle checkbox, Esc clear.
    let key = gtk::EventControllerKey::new();
    let st = state.clone();
    key.connect_key_pressed(move |_, keyval, _, modifiers| {
        let search_focused = is_search_focused(&st);

        if modifiers.contains(gdk::ModifierType::CONTROL_MASK)
            && matches!(keyval, gdk::Key::f | gdk::Key::F)
        {
            st.search_entry.grab_focus();
            return glib::Propagation::Stop;
        }
        if modifiers.contains(gdk::ModifierType::ALT_MASK)
            && st.scope.supports_snapshot_switching()
        {
            if keyval == gdk::Key::Left {
                step_snapshot(&st, 1);
                return glib::Propagation::Stop;
            }
            if keyval == gdk::Key::Right {
                step_snapshot(&st, -1);
                return glib::Propagation::Stop;
            }
        }
        if keyval == gdk::Key::BackSpace && !search_focused {
            navigate_up(&st);
            return glib::Propagation::Stop;
        }
        if keyval == gdk::Key::space
            && !search_focused
            && let Some(row) = st.list.selected_row()
            && row.has_focus()
            && let Some(idx) = usize::try_from(row.index()).ok()
            && let Some(selection) = visible_selection_at(&st, idx)
        {
            toggle_selection_for_name(&st, &selection.entry.name);
            return glib::Propagation::Stop;
        }
        if keyval == gdk::Key::Escape {
            if !st.query.borrow().is_empty()
                || st.category.get() != FileCategory::All
                || st.status_filter.get() != StatusFilter::All
            {
                reset_filters(&st);
                render_current_list(&st, None);
                return glib::Propagation::Stop;
            }
            if !st.selected_names.borrow().is_empty() {
                st.selected_names.borrow_mut().clear();
                sync_row_checkbuttons(&st);
                update_selection_summary(&st);
                update_footer_buttons(&st);
                return glib::Propagation::Stop;
            }
        }
        glib::Propagation::Proceed
    });
    window.add_controller(key);
}

fn reset_filters(state: &BrowserState) {
    state.search_entry.set_text("");
    state.category_dropdown.set_selected(0);
    *state.query.borrow_mut() = String::new();
    state.category.set(FileCategory::All);
    state.status_filter.set(StatusFilter::All);
    state.syncing_status_toggles.set(true);
    state.status_all_btn.set_active(true);
    state.syncing_status_toggles.set(false);
}

fn sync_mode_ui(state: &BrowserState) {
    let mode = state.mode.get();
    state.syncing_mode_toggles.set(true);
    if let Some(btn) = &state.mode_single_btn {
        btn.set_active(mode == BrowserMode::SingleSnapshot);
    }
    if let Some(btn) = &state.mode_deleted_btn {
        btn.set_active(mode == BrowserMode::DeletedAcrossHistory);
    }
    state.syncing_mode_toggles.set(false);

    match mode {
        BrowserMode::SingleSnapshot => {
            state.filter_right_stack.set_visible_child_name("status");
            state
                .search_entry
                .set_placeholder_text(Some(&tr("Search in folder…")));
        }
        BrowserMode::DeletedAcrossHistory => {
            state
                .filter_right_stack
                .set_visible_child_name("deleted-info");
            state
                .search_entry
                .set_placeholder_text(Some(&tr("Filter deleted files…")));
        }
    }
    rebuild_timeline_switcher(state);
    update_footer_buttons(state);
}

fn load_snapshot_list(state: &BrowserState) {
    if state.is_smoke() {
        return;
    }
    let is_home = state.scope.is_home();
    let st = state.clone();
    glib::spawn_future_local(async move {
        let loaded = gio::spawn_blocking(move || -> anyhow::Result<Vec<BrowserSnapshotEntry>> {
            let client = SnapshotsManagerHelperClient::new()?;
            let status = client.recovery_engine_status()?;
            let mut entries: Vec<BrowserSnapshotEntry> = if is_home {
                status
                    .personal_snapshots
                    .into_iter()
                    .filter(|s| s.state == "ready")
                    .map(Into::into)
                    .collect()
            } else {
                status
                    .deployments
                    .into_iter()
                    .filter(|d| d.state == "ready")
                    .map(Into::into)
                    .collect()
            };
            entries.sort_by_key(|s| std::cmp::Reverse(s.created_at));
            Ok(entries)
        })
        .await
        .ok()
        .and_then(|res| res.ok());

        if let Some(snaps) = loaded {
            *st.snapshots.borrow_mut() = snaps;
            rebuild_timeline_switcher(&st);
        }
    });
}

fn current_snapshot_index(state: &BrowserState) -> Option<usize> {
    let id = state.snapshot_id.borrow();
    state
        .snapshots
        .borrow()
        .iter()
        .position(|snap| snap.id == *id)
}

fn step_snapshot(state: &BrowserState, delta: isize) {
    if !state.scope.supports_snapshot_switching() || state.is_restoring() {
        return;
    }
    let snapshots = state.snapshots.borrow();
    let Some(idx) = current_snapshot_index(state) else {
        return;
    };
    let next_idx = idx as isize + delta;
    if next_idx < 0 || next_idx >= snapshots.len() as isize {
        return;
    }
    let target = snapshots[next_idx as usize].clone();
    drop(snapshots);
    switch_to_snapshot(state, target);
}

fn switch_to_snapshot(state: &BrowserState, snapshot: BrowserSnapshotEntry) {
    *state.snapshot_id.borrow_mut() = snapshot.id;
    *state.snapshot_title.borrow_mut() = snapshot.title;
    state.selected_names.borrow_mut().clear();
    if state.mode.get() != BrowserMode::SingleSnapshot {
        state.mode.set(BrowserMode::SingleSnapshot);
        sync_mode_ui(state);
    } else {
        rebuild_timeline_switcher(state);
    }
    let preserve = state
        .inspected
        .borrow()
        .as_ref()
        .map(|sel| sel.entry.name.clone());
    load_directory(state, preserve);
}

fn rebuild_timeline_switcher(state: &BrowserState) {
    let Some(switcher) = &state.switcher else {
        return;
    };
    let snapshots = state.snapshots.borrow().clone();
    let active_id = state.snapshot_id.borrow().clone();
    let active_title = state.snapshot_title.borrow().clone();

    if state.mode.get() == BrowserMode::DeletedAcrossHistory {
        let count = state
            .deleted_scanned_count
            .get()
            .max(snapshots.len().min(MAX_CROSS_SNAPSHOT_SCAN));
        let label = if count > 0 {
            trf("All {0} Snapshots · Deleted Files", &[&count.to_string()])
        } else {
            tr("Deleted Across History")
        };
        switcher.menu_label.set_text(&label);
        switcher.older_btn.set_sensitive(false);
        switcher.newer_btn.set_sensitive(false);
    } else {
        switcher.menu_label.set_text(&active_title);
        if let Some(idx) = snapshots.iter().position(|s| s.id == active_id) {
            switcher.older_btn.set_sensitive(idx + 1 < snapshots.len());
            switcher.newer_btn.set_sensitive(idx > 0);
        } else {
            switcher.older_btn.set_sensitive(false);
            switcher.newer_btn.set_sensitive(false);
        }
    }

    clear_list(&switcher.popover_list);
    for snap in snapshots {
        let row = gtk::ListBoxRow::new();
        row.add_css_class("bsm-file-row");
        let btn = gtk::Button::new();
        btn.add_css_class("flat");
        let hbox = gtk::Box::new(gtk::Orientation::Horizontal, 8);
        hbox.set_margin_top(4);
        hbox.set_margin_bottom(4);
        hbox.set_margin_start(6);
        hbox.set_margin_end(6);

        let text_col = gtk::Box::new(gtk::Orientation::Vertical, 2);
        text_col.set_hexpand(true);
        let title_lbl = gtk::Label::new(Some(&snap.title));
        title_lbl.add_css_class("bsm-file-name");
        title_lbl.set_halign(gtk::Align::Start);
        title_lbl.set_ellipsize(gtk::pango::EllipsizeMode::End);
        let created = snap
            .created_at
            .with_timezone(&chrono::Local)
            .format("%Y-%m-%d %H:%M")
            .to_string();
        let sub_lbl = gtk::Label::new(Some(&created));
        sub_lbl.add_css_class("caption");
        sub_lbl.add_css_class("dim-label");
        sub_lbl.set_halign(gtk::Align::Start);
        text_col.append(&title_lbl);
        text_col.append(&sub_lbl);
        hbox.append(&text_col);

        if snap.pinned {
            let pin = gtk::Image::from_icon_name("security-high-symbolic");
            pin.set_pixel_size(14);
            pin.add_css_class("dim-label");
            hbox.append(&pin);
        }
        if snap.id == active_id && state.mode.get() == BrowserMode::SingleSnapshot {
            let check = gtk::Image::from_icon_name("object-select-symbolic");
            check.set_pixel_size(14);
            check.add_css_class("bsm-status-ok");
            hbox.append(&check);
        }

        btn.set_child(Some(&hbox));
        let st = state.clone();
        let pop = switcher.popover.clone();
        btn.connect_clicked(move |_| {
            pop.popdown();
            switch_to_snapshot(&st, snap.clone());
        });
        row.set_child(Some(&btn));
        switcher.popover_list.append(&row);
    }
}

fn navigate_up(state: &BrowserState) {
    let current = state.current_path.borrow().clone();
    if current.is_empty() {
        return;
    }
    let next = current
        .rsplit_once('/')
        .map(|(parent, _)| parent.to_string())
        .unwrap_or_default();
    navigate_to(state, next, None);
}

fn navigate_to(state: &BrowserState, next_path: String, highlighted_name: Option<String>) {
    *state.current_path.borrow_mut() = next_path;
    state.selected_names.borrow_mut().clear();
    reset_filters(state);
    rebuild_breadcrumbs(state);
    if state.mode.get() == BrowserMode::DeletedAcrossHistory {
        load_deleted_across_history(state);
    } else {
        load_directory(state, highlighted_name);
    }
}

fn rebuild_breadcrumbs(state: &BrowserState) {
    while let Some(child) = state.breadcrumbs_box.first_child() {
        state.breadcrumbs_box.remove(&child);
    }
    let path = state.current_path.borrow().clone();
    state.up_button.set_sensitive(!path.is_empty());
    state.missing_parent_btn.set_visible(!path.is_empty());

    let segments = breadcrumb_segments(state.scope.is_home(), &path);
    let last_idx = segments.len().saturating_sub(1);
    for (idx, segment) in segments.into_iter().enumerate() {
        if idx > 0 {
            let sep = gtk::Image::from_icon_name("go-next-symbolic");
            sep.set_pixel_size(12);
            sep.add_css_class("dim-label");
            state.breadcrumbs_box.append(&sep);
        }
        let btn = gtk::Button::with_label(&segment.label);
        btn.add_css_class("bsm-crumb");
        if idx == last_idx {
            btn.add_css_class("bsm-crumb-current");
        }
        let target = segment.relative_path;
        let st = state.clone();
        btn.connect_clicked(move |_| {
            if *st.current_path.borrow() != target {
                navigate_to(&st, target.clone(), None);
            }
        });
        state.breadcrumbs_box.append(&btn);
    }
}

fn load_directory(state: &BrowserState, highlighted_name: Option<String>) {
    let request_generation = state.load_generation.get().wrapping_add(1);
    state.load_generation.set(request_generation);
    state.folder_missing.set(false);
    state.list_stack.set_visible_child_name("loading");
    clear_list(&state.list);
    state.all_entries.borrow_mut().clear();
    state.visible_entries.borrow_mut().clear();
    inspect_selection(state, None);
    update_status_filter_labels(state);
    update_selection_summary(state);
    update_footer_buttons(state);

    let id = state.snapshot_id.borrow().clone();
    let path = state.current_path.borrow().clone();
    let scope_worker = state.scope.clone();
    let local_dir = state.local_folder_path();
    let st = state.clone();
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(move || -> anyhow::Result<Vec<AnnotatedEntry>> {
            let client = SnapshotsManagerHelperClient::new()?;
            let entries = list_files(&client, &scope_worker, id, path)?;
            Ok(annotate_and_sort_entries(entries, local_dir.as_deref()))
        })
        .await
        .map_err(|_| anyhow::anyhow!("The snapshot folder query stopped unexpectedly"))
        .and_then(|result| result);

        if st.load_generation.get() != request_generation
            || st.mode.get() != BrowserMode::SingleSnapshot
        {
            return;
        }
        let Some(window) = st.window() else {
            return;
        };
        match result {
            Ok(entries) => {
                st.folder_missing.set(false);
                apply_loaded_entries(&st, entries, highlighted_name.as_deref());
            }
            Err(error) => {
                if !history_query_failed(&error) && !st.current_path.borrow().is_empty() {
                    st.folder_missing.set(true);
                    st.list_stack.set_visible_child_name("missing-in-snapshot");
                    update_footer_buttons(&st);
                } else {
                    st.folder_missing.set(false);
                    st.list_stack.set_visible_child_name("empty");
                    update_footer_buttons(&st);
                    error_dialog(&window, &tr("Could Not Browse History"), &error.to_string());
                }
            }
        }
    });
}

fn load_deleted_across_history(state: &BrowserState) {
    let request_generation = state.load_generation.get().wrapping_add(1);
    state.load_generation.set(request_generation);
    state.folder_missing.set(false);
    state.list_stack.set_visible_child_name("loading");
    clear_list(&state.list);
    state.deleted_entries.borrow_mut().clear();
    state.visible_deleted_entries.borrow_mut().clear();
    inspect_selection(state, None);
    update_selection_summary(state);
    update_footer_buttons(state);

    if state.is_smoke() {
        return;
    }

    let path = state.current_path.borrow().clone();
    let local_dir = state.local_folder_path();
    let existing_snaps: Vec<PersonalSnapshot> = state
        .snapshots
        .borrow()
        .iter()
        .cloned()
        .map(BrowserSnapshotEntry::into_personal_snapshot)
        .collect();
    let st = state.clone();

    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(
            move || -> anyhow::Result<(Vec<DeletedAcrossSnapshotEntry>, usize, Vec<PersonalSnapshot>)> {
                let client = SnapshotsManagerHelperClient::new()?;
                let snaps = if existing_snaps.is_empty() {
                    let status = client.recovery_engine_status()?;
                    let mut list: Vec<PersonalSnapshot> = status
                        .personal_snapshots
                        .into_iter()
                        .filter(|s| s.state == "ready")
                        .collect();
                    list.sort_by_key(|s| std::cmp::Reverse(s.created_at));
                    list
                } else {
                    existing_snaps
                };

                let scan_slice = &snaps[..snaps.len().min(MAX_CROSS_SNAPSHOT_SCAN)];
                let scanned_count = scan_slice.len();
                let mut per_snapshot = Vec::with_capacity(scanned_count);
                for snap in scan_slice {
                    match client.list_personal_files(snap.id.clone(), path.clone()) {
                        Ok(entries) => per_snapshot.push((snap.clone(), entries)),
                        Err(error) if history_query_failed(&error) => return Err(error),
                        Err(_) => {}
                    }
                }
                let local_names = local_dir
                    .as_deref()
                    .map(list_local_names)
                    .unwrap_or_default();
                let aggregated = aggregate_deleted_across_snapshots(&per_snapshot, &local_names);
                Ok((aggregated, scanned_count, snaps))
            },
        )
        .await
        .map_err(|_| anyhow::anyhow!("The deleted-files scan stopped unexpectedly"))
        .and_then(|res| res);

        if st.load_generation.get() != request_generation
            || st.mode.get() != BrowserMode::DeletedAcrossHistory
        {
            return;
        }
        let Some(window) = st.window() else {
            return;
        };
        match result {
            Ok((entries, scanned, snaps)) => {
                if st.snapshots.borrow().is_empty() {
                    *st.snapshots.borrow_mut() = snaps.into_iter().map(Into::into).collect();
                }
                apply_loaded_deleted_entries(&st, entries, scanned);
            }
            Err(error) => {
                st.list_stack.set_visible_child_name("no-deleted");
                error_dialog(&window, &tr("Could Not Browse History"), &error.to_string());
            }
        }
    });
}

fn apply_loaded_entries(
    state: &BrowserState,
    mut entries: Vec<AnnotatedEntry>,
    highlighted_name: Option<&str>,
) {
    sort_annotated_entries(&mut entries);
    *state.highlighted_name.borrow_mut() = highlighted_name.map(ToOwned::to_owned);
    *state.all_entries.borrow_mut() = entries;
    update_status_filter_labels(state);
    render_current_list(state, highlighted_name);
    if !is_search_focused(state)
        && let Some(row) = state.list.selected_row()
    {
        row.grab_focus();
    }
}

fn apply_loaded_deleted_entries(
    state: &BrowserState,
    entries: Vec<DeletedAcrossSnapshotEntry>,
    scanned_count: usize,
) {
    let count = entries.len();
    state.deleted_scanned_count.set(scanned_count);
    *state.deleted_entries.borrow_mut() = entries;
    if let Some(btn) = &state.mode_deleted_btn {
        if count > 0 {
            btn.set_label(&trf("Deleted Across History ({0})", &[&count.to_string()]));
        } else {
            btn.set_label(&tr("Deleted Across History"));
        }
    }
    state.deleted_info_pill.set_text(&trf(
        "Scanned {0} snapshots · Newest first",
        &[&scanned_count.to_string()],
    ));
    rebuild_timeline_switcher(state);
    render_current_list(state, None);
    if !is_search_focused(state)
        && let Some(row) = state.list.selected_row()
    {
        row.grab_focus();
    }
}

fn refresh_disk_status_after_restore(state: &BrowserState) {
    if !state.scope.is_home() || state.is_smoke() {
        return;
    }
    if state.mode.get() == BrowserMode::DeletedAcrossHistory {
        load_deleted_across_history(state);
        return;
    }
    let Some(local_dir) = state.local_folder_path() else {
        return;
    };
    let raw: Vec<PersonalDirectoryEntry> = state
        .all_entries
        .borrow()
        .iter()
        .map(|a| a.entry.clone())
        .collect();
    let updated = annotate_and_sort_entries(raw, Some(&local_dir));
    let keep_name = state
        .inspected
        .borrow()
        .as_ref()
        .map(|sel| sel.entry.name.clone());
    *state.all_entries.borrow_mut() = updated;
    update_status_filter_labels(state);
    render_current_list(state, keep_name.as_deref());
}

fn update_status_filter_labels(state: &BrowserState) {
    let all = state.all_entries.borrow();
    let total = all.len();
    let deleted = all.iter().filter(|a| a.status.is_deleted()).count();
    let changed = all.iter().filter(|a| a.status.is_changed()).count();
    state
        .status_all_btn
        .set_label(&trf("All ({0})", &[&total.to_string()]));
    state
        .status_deleted_btn
        .set_label(&trf("Deleted ({0})", &[&deleted.to_string()]));
    state
        .status_changed_btn
        .set_label(&trf("Changed ({0})", &[&changed.to_string()]));
}

fn is_search_focused(state: &BrowserState) -> bool {
    state.search_entry.has_focus()
        || state
            .search_entry
            .first_child()
            .is_some_and(|child| child.has_focus())
}

fn render_current_list(state: &BrowserState, preferred_name: Option<&str>) {
    state.render_limit.set(INITIAL_RENDER_BATCH);
    match state.mode.get() {
        BrowserMode::SingleSnapshot => render_single_snapshot_list(state, preferred_name),
        BrowserMode::DeletedAcrossHistory => render_deleted_across_list(state, preferred_name),
    }
}

fn build_load_more_row(state: &BrowserState, remaining: usize) -> gtk::ListBoxRow {
    let row = gtk::ListBoxRow::new();
    row.set_selectable(false);
    row.set_activatable(false);
    let btn = gtk::Button::with_label(&trf(
        "Show more ({0} remaining)",
        &[&remaining.to_string()],
    ));
    btn.add_css_class("bsm-btn-secondary");
    btn.add_css_class("bsm-pill-btn");
    btn.set_halign(gtk::Align::Center);
    btn.set_margin_top(8);
    btn.set_margin_bottom(10);
    let st = state.clone();
    btn.connect_clicked(move |_| append_next_page(&st));
    row.set_child(Some(&btn));
    row
}

fn append_next_page(state: &BrowserState) {
    if let Some(old_row) = state.load_more_row.borrow_mut().take() {
        state.list.remove(&old_row);
    }
    let start = state.rendered_count.get();
    let next_limit = state.render_limit.get().saturating_add(RENDER_BATCH_STEP);
    state.render_limit.set(next_limit);

    match state.mode.get() {
        BrowserMode::SingleSnapshot => {
            let visible = state.visible_entries.borrow().clone();
            let total = visible.len();
            let end = next_limit.min(total);
            let highlighted = state.highlighted_name.borrow().clone();
            for item in visible.iter().take(end).skip(start) {
                let row = build_file_row(state, item);
                if highlighted.as_deref() == Some(item.entry.name.as_str()) {
                    row.add_css_class("file-history-target");
                }
                state.list.append(&row);
            }
            state.rendered_count.set(end);
            if end < total {
                let more = build_load_more_row(state, total - end);
                state.list.append(&more);
                *state.load_more_row.borrow_mut() = Some(more);
            }
        }
        BrowserMode::DeletedAcrossHistory => {
            let visible = state.visible_deleted_entries.borrow().clone();
            let total = visible.len();
            let end = next_limit.min(total);
            for item in visible.iter().take(end).skip(start) {
                let row = build_deleted_across_row(state, item);
                state.list.append(&row);
            }
            state.rendered_count.set(end);
            if end < total {
                let more = build_load_more_row(state, total - end);
                state.list.append(&more);
                *state.load_more_row.borrow_mut() = Some(more);
            }
        }
    }
}

fn render_single_snapshot_list(state: &BrowserState, preferred_name: Option<&str>) {
    let all = state.all_entries.borrow();
    let query = state.query.borrow().clone();
    let category = state.category.get();
    let status_filter = state.status_filter.get();
    let filtered = filter_annotated_entries(&all, &query, category, status_filter);
    let total_all = all.len();
    drop(all);

    *state.visible_entries.borrow_mut() = filtered.clone();
    state.syncing_row_selection.set(true);
    state.row_checks.borrow_mut().clear();
    *state.load_more_row.borrow_mut() = None;
    state.rendered_count.set(0);
    clear_list(&state.list);

    if total_all == 0 {
        state.list_stack.set_visible_child_name("empty");
        state.syncing_row_selection.set(false);
        inspect_selection(state, None);
        update_selection_summary(state);
        update_footer_buttons(state);
        return;
    }
    if filtered.is_empty() {
        state.list_stack.set_visible_child_name("no-matches");
        state.syncing_row_selection.set(false);
        inspect_selection(state, None);
        update_selection_summary(state);
        update_footer_buttons(state);
        return;
    }

    let preferred_index = preferred_name.and_then(|name| {
        filtered
            .iter()
            .position(|item| item.entry.name.as_str() == name)
    });
    let window_end = compute_render_window(filtered.len(), state.render_limit.get(), preferred_index);
    state.render_limit.set(window_end);

    let highlighted = state.highlighted_name.borrow().clone();
    for item in filtered.iter().take(window_end) {
        let row = build_file_row(state, item);
        if highlighted.as_deref() == Some(item.entry.name.as_str()) {
            row.add_css_class("file-history-target");
        }
        state.list.append(&row);
    }
    state.rendered_count.set(window_end);
    if window_end < filtered.len() {
        let more = build_load_more_row(state, filtered.len() - window_end);
        state.list.append(&more);
        *state.load_more_row.borrow_mut() = Some(more);
    }
    state.list_stack.set_visible_child_name("list");

    let target_idx = preferred_index
        .and_then(|idx| i32::try_from(idx).ok())
        .unwrap_or(0);
    if let Some(row) = state.list.row_at_index(target_idx) {
        state.list.select_row(Some(&row));
        let chosen = usize::try_from(target_idx)
            .ok()
            .and_then(|i| visible_selection_at(state, i));
        state.syncing_row_selection.set(false);
        inspect_selection(state, chosen);
    } else {
        state.syncing_row_selection.set(false);
        inspect_selection(state, None);
    }

    update_selection_summary(state);
    update_footer_buttons(state);
}

fn render_deleted_across_list(state: &BrowserState, preferred_name: Option<&str>) {
    let all = state.deleted_entries.borrow();
    let query = state.query.borrow().clone();
    let category = state.category.get();
    let filtered = filter_deleted_across_entries(&all, &query, category);
    let total_all = all.len();
    drop(all);

    *state.visible_deleted_entries.borrow_mut() = filtered.clone();
    state.syncing_row_selection.set(true);
    state.row_checks.borrow_mut().clear();
    *state.load_more_row.borrow_mut() = None;
    state.rendered_count.set(0);
    clear_list(&state.list);

    if total_all == 0 {
        state.list_stack.set_visible_child_name("no-deleted");
        state.syncing_row_selection.set(false);
        inspect_selection(state, None);
        update_selection_summary(state);
        update_footer_buttons(state);
        return;
    }
    if filtered.is_empty() {
        state.list_stack.set_visible_child_name("no-matches");
        state.syncing_row_selection.set(false);
        inspect_selection(state, None);
        update_selection_summary(state);
        update_footer_buttons(state);
        return;
    }

    let preferred_index = preferred_name.and_then(|name| {
        filtered
            .iter()
            .position(|item| item.name.as_str() == name)
    });
    let window_end = compute_render_window(filtered.len(), state.render_limit.get(), preferred_index);
    state.render_limit.set(window_end);

    for item in filtered.iter().take(window_end) {
        let row = build_deleted_across_row(state, item);
        state.list.append(&row);
    }
    state.rendered_count.set(window_end);
    if window_end < filtered.len() {
        let more = build_load_more_row(state, filtered.len() - window_end);
        state.list.append(&more);
        *state.load_more_row.borrow_mut() = Some(more);
    }
    state.list_stack.set_visible_child_name("list");

    let target_idx = preferred_index
        .and_then(|idx| i32::try_from(idx).ok())
        .unwrap_or(0);
    if let Some(row) = state.list.row_at_index(target_idx) {
        state.list.select_row(Some(&row));
        let chosen = usize::try_from(target_idx)
            .ok()
            .and_then(|i| visible_selection_at(state, i));
        state.syncing_row_selection.set(false);
        inspect_selection(state, chosen);
    } else {
        state.syncing_row_selection.set(false);
        inspect_selection(state, None);
    }

    update_selection_summary(state);
    update_footer_buttons(state);
}

fn build_file_row(state: &BrowserState, item: &AnnotatedEntry) -> gtk::ListBoxRow {
    let entry = &item.entry;
    let row = gtk::ListBoxRow::new();
    row.add_css_class("bsm-file-row");

    let hbox = gtk::Box::new(gtk::Orientation::Horizontal, 10);
    hbox.set_margin_top(6);
    hbox.set_margin_bottom(6);
    hbox.set_margin_start(8);
    hbox.set_margin_end(10);

    let check = make_row_check(state, &entry.name);
    hbox.append(&check);
    hbox.append(&make_icon_tray(entry));

    let text_col = gtk::Box::new(gtk::Orientation::Vertical, 2);
    text_col.set_hexpand(true);
    text_col.set_valign(gtk::Align::Center);

    let display_name = shorten_middle(&entry.name, FILENAME_SHORTEN_MAX_CHARS);
    let title = gtk::Label::new(Some(&display_name));
    title.set_halign(gtk::Align::Start);
    title.set_xalign(0.0);
    title.set_ellipsize(gtk::pango::EllipsizeMode::End);
    title.add_css_class("bsm-file-name");
    if display_name != entry.name {
        title.set_tooltip_text(Some(&entry.name));
    }

    let modified = format_timestamp(entry.modified_unix_seconds);
    let subtitle_text = if entry.kind == "directory" {
        trf("Folder · {0}", &[&modified])
    } else {
        trf(
            "{0} · {1} · {2}",
            &[
                &entry_type_badge(entry),
                &format_human_size(entry.size),
                &modified,
            ],
        )
    };
    let subtitle = gtk::Label::new(Some(&subtitle_text));
    subtitle.set_halign(gtk::Align::Start);
    subtitle.set_xalign(0.0);
    subtitle.set_ellipsize(gtk::pango::EllipsizeMode::End);
    subtitle.add_css_class("dim-label");
    subtitle.add_css_class("caption");

    text_col.append(&title);
    text_col.append(&subtitle);
    hbox.append(&text_col);

    if let Some(status_pill) = build_status_pill(item.status) {
        hbox.append(&status_pill);
    }

    if entry.kind == "directory" {
        let open_dir_btn = gtk::Button::from_icon_name("go-next-symbolic");
        open_dir_btn.add_css_class("flat");
        open_dir_btn.set_valign(gtk::Align::Center);
        open_dir_btn.set_tooltip_text(Some(&tr("Open Folder")));
        let st = state.clone();
        let name = entry.name.clone();
        open_dir_btn.connect_clicked(move |_| {
            let next = join_relative(&st.current_path.borrow(), &name);
            navigate_to(&st, next, None);
        });
        hbox.append(&open_dir_btn);
    }

    row.set_child(Some(&hbox));
    row
}

fn build_deleted_across_row(
    state: &BrowserState,
    item: &DeletedAcrossSnapshotEntry,
) -> gtk::ListBoxRow {
    let dir_entry = item.as_directory_entry();
    let row = gtk::ListBoxRow::new();
    row.add_css_class("bsm-file-row");

    let hbox = gtk::Box::new(gtk::Orientation::Horizontal, 10);
    hbox.set_margin_top(6);
    hbox.set_margin_bottom(6);
    hbox.set_margin_start(8);
    hbox.set_margin_end(10);

    let check = make_row_check(state, &item.name);
    hbox.append(&check);
    hbox.append(&make_icon_tray(&dir_entry));

    let text_col = gtk::Box::new(gtk::Orientation::Vertical, 2);
    text_col.set_hexpand(true);
    text_col.set_valign(gtk::Align::Center);

    let display_name = shorten_middle(&item.name, FILENAME_SHORTEN_MAX_CHARS);
    let title = gtk::Label::new(Some(&display_name));
    title.set_halign(gtk::Align::Start);
    title.set_xalign(0.0);
    title.set_ellipsize(gtk::pango::EllipsizeMode::End);
    title.add_css_class("bsm-file-name");
    if display_name != item.name {
        title.set_tooltip_text(Some(&item.name));
    }

    let last_seen = item
        .last_seen_created_at
        .with_timezone(&chrono::Local)
        .format("%Y-%m-%d %H:%M")
        .to_string();
    let subtitle_text = if item.kind == "directory" {
        trf(
            "Folder · Last seen {0} ({1} snapshots)",
            &[&last_seen, &item.snapshot_count.to_string()],
        )
    } else {
        trf(
            "{0} · {1} · Last seen {2} ({3} snapshots)",
            &[
                &entry_type_badge(&dir_entry),
                &format_human_size(item.size),
                &last_seen,
                &item.snapshot_count.to_string(),
            ],
        )
    };
    let subtitle = gtk::Label::new(Some(&subtitle_text));
    subtitle.set_halign(gtk::Align::Start);
    subtitle.set_xalign(0.0);
    subtitle.set_ellipsize(gtk::pango::EllipsizeMode::End);
    subtitle.add_css_class("dim-label");
    subtitle.add_css_class("caption");

    text_col.append(&title);
    text_col.append(&subtitle);
    hbox.append(&text_col);

    if let Some(status_pill) = build_status_pill(EntryDiskStatus::Deleted) {
        hbox.append(&status_pill);
    }

    row.set_child(Some(&hbox));
    row
}

fn make_row_check(state: &BrowserState, name: &str) -> gtk::CheckButton {
    let check = gtk::CheckButton::new();
    check.set_valign(gtk::Align::Center);
    check.set_active(state.selected_names.borrow().contains(name));
    check.set_tooltip_text(Some(&tr("Select for recovery")));
    let st = state.clone();
    let entry_name = name.to_string();
    check.connect_toggled(move |btn| {
        if st.syncing_row_checks.get() {
            return;
        }
        {
            let mut selected = st.selected_names.borrow_mut();
            if btn.is_active() {
                selected.insert(entry_name.clone());
            } else {
                selected.remove(&entry_name);
            }
        }
        update_selection_summary(&st);
        update_footer_buttons(&st);
    });
    state
        .row_checks
        .borrow_mut()
        .push((name.to_string(), check.clone()));
    check
}

fn make_icon_tray(entry: &PersonalDirectoryEntry) -> gtk::Box {
    let icon_tray = gtk::Box::new(gtk::Orientation::Horizontal, 0);
    icon_tray.add_css_class("bsm-file-icon");
    icon_tray.add_css_class(entry_tint_css_class(entry));
    icon_tray.set_size_request(32, 32);
    icon_tray.set_hexpand(false);
    icon_tray.set_halign(gtk::Align::Start);
    icon_tray.set_valign(gtk::Align::Center);
    let icon = gtk::Image::from_icon_name(entry_icon_name(entry));
    icon.set_pixel_size(16);
    icon.set_hexpand(true);
    icon.set_halign(gtk::Align::Center);
    icon.set_valign(gtk::Align::Center);
    icon_tray.append(&icon);
    icon_tray
}

fn build_status_pill(status: EntryDiskStatus) -> Option<gtk::Label> {
    let (label, class) = match status {
        EntryDiskStatus::Deleted => (tr("Deleted"), "bsm-badge-deleted"),
        EntryDiskStatus::Changed { .. } => (tr("Changed"), "bsm-badge-changed"),
        EntryDiskStatus::Unchanged => (tr("Unchanged"), "bsm-badge-unchanged"),
        EntryDiskStatus::Unknown => return None,
    };
    let pill = gtk::Label::new(Some(&label));
    pill.add_css_class("bsm-pill");
    pill.add_css_class(class);
    pill.set_valign(gtk::Align::Center);
    Some(pill)
}

fn visible_selection_at(state: &BrowserState, idx: usize) -> Option<InspectedSelection> {
    if idx >= state.rendered_count.get() {
        return None;
    }
    match state.mode.get() {
        BrowserMode::SingleSnapshot => state.visible_entries.borrow().get(idx).map(|item| {
            InspectedSelection {
                entry: item.entry.clone(),
                status: item.status,
                snapshot_id: state.snapshot_id.borrow().clone(),
                snapshot_title: state.snapshot_title.borrow().clone(),
                history_info: None,
            }
        }),
        BrowserMode::DeletedAcrossHistory => {
            state
                .visible_deleted_entries
                .borrow()
                .get(idx)
                .map(|item| InspectedSelection {
                    entry: item.as_directory_entry(),
                    status: EntryDiskStatus::Deleted,
                    snapshot_id: item.last_seen_snapshot_id.clone(),
                    snapshot_title: item.last_seen_snapshot_title.clone(),
                    history_info: Some((item.snapshot_count, item.distinct_version_count)),
                })
        }
    }
}

fn current_visible_names(state: &BrowserState) -> Vec<String> {
    match state.mode.get() {
        BrowserMode::SingleSnapshot => state
            .visible_entries
            .borrow()
            .iter()
            .map(|e| e.entry.name.clone())
            .collect(),
        BrowserMode::DeletedAcrossHistory => state
            .visible_deleted_entries
            .borrow()
            .iter()
            .map(|e| e.name.clone())
            .collect(),
    }
}

fn sync_row_checkbuttons(state: &BrowserState) {
    let selected = state.selected_names.borrow();
    state.syncing_row_checks.set(true);
    for (name, check) in state.row_checks.borrow().iter() {
        let active = selected.contains(name);
        if check.is_active() != active {
            check.set_active(active);
        }
    }
    state.syncing_row_checks.set(false);
}

fn toggle_selection_for_name(state: &BrowserState, name: &str) {
    {
        let mut selected = state.selected_names.borrow_mut();
        if selected.contains(name) {
            selected.remove(name);
        } else {
            selected.insert(name.to_string());
        }
    }
    sync_row_checkbuttons(state);
    update_selection_summary(state);
    update_footer_buttons(state);
}

fn update_selection_summary(state: &BrowserState) {
    let visible_names = current_visible_names(state);
    let selected = state.selected_names.borrow();
    let visible_count = visible_names.len();
    let selected_visible = visible_names
        .iter()
        .filter(|name| selected.contains(*name))
        .count();
    let total_selected = selected.len();

    state.syncing_select_all.set(true);
    state.select_all_check.set_sensitive(visible_count > 0);
    state
        .select_all_check
        .set_active(visible_count > 0 && selected_visible == visible_count);
    state.syncing_select_all.set(false);

    let selected_bytes: u64 = match state.mode.get() {
        BrowserMode::SingleSnapshot => state
            .all_entries
            .borrow()
            .iter()
            .filter(|e| e.entry.kind != "directory" && selected.contains(&e.entry.name))
            .fold(0u64, |acc, e| acc.saturating_add(e.entry.size)),
        BrowserMode::DeletedAcrossHistory => state
            .deleted_entries
            .borrow()
            .iter()
            .filter(|e| e.kind != "directory" && selected.contains(&e.name))
            .fold(0u64, |acc, e| acc.saturating_add(e.size)),
    };

    let summary = if total_selected == 0 {
        trf("Showing {0} items", &[&visible_count.to_string()])
    } else if selected_bytes > 0 {
        trf(
            "Showing {0} items · {1} selected ({2})",
            &[
                &visible_count.to_string(),
                &total_selected.to_string(),
                &format_human_size(selected_bytes),
            ],
        )
    } else {
        trf(
            "Showing {0} items · {1} selected",
            &[&visible_count.to_string(), &total_selected.to_string()],
        )
    };
    state.summary_label.set_text(&summary);
}

fn update_footer_buttons(state: &BrowserState) {
    let restoring = state.is_restoring();
    let selected_count = selected_restore_items(state).len();
    let has_focused = state.inspected.borrow().is_some();
    let deleted_mode = state.mode.get() == BrowserMode::DeletedAcrossHistory;

    state.restoring_pill.set_visible(restoring);
    state.footer.stop_btn.set_visible(restoring);
    state.footer.secondary_btn.set_visible(!restoring);
    state.footer.primary_btn.set_visible(!restoring);
    if restoring {
        return;
    }

    if state.scope.is_home() {
        if selected_count > 0 {
            state.footer.primary_btn.set_label(&trf(
                "Restore Copy Here ({0})",
                &[&selected_count.to_string()],
            ));
            state.footer.primary_btn.set_sensitive(true);
            state.footer.secondary_btn.set_label(&tr("Recover to…"));
            state.footer.secondary_btn.set_sensitive(true);
        } else {
            state.footer.primary_btn.set_label(&tr("Restore Copy Here"));
            state.footer.primary_btn.set_sensitive(has_focused);
            if deleted_mode {
                state.footer.secondary_btn.set_label(&tr("Recover to…"));
                state.footer.secondary_btn.set_sensitive(has_focused);
            } else {
                state
                    .footer
                    .secondary_btn
                    .set_label(&tr("Recover This Folder…"));
                state
                    .footer
                    .secondary_btn
                    .set_sensitive(!state.folder_missing.get());
            }
        }
    } else if selected_count > 0 {
        state.footer.primary_btn.set_label(&trf(
            "Copy Selected to… ({0})",
            &[&selected_count.to_string()],
        ));
        state.footer.primary_btn.set_sensitive(true);
        state
            .footer
            .secondary_btn
            .set_label(&tr("Copy This Folder…"));
        state
            .footer
            .secondary_btn
            .set_sensitive(!state.folder_missing.get());
    } else {
        state
            .footer
            .primary_btn
            .set_label(&tr("Copy Selected to…"));
        state.footer.primary_btn.set_sensitive(has_focused);
        state
            .footer
            .secondary_btn
            .set_label(&tr("Copy This Folder…"));
        state
            .footer
            .secondary_btn
            .set_sensitive(!state.folder_missing.get());
    }
}

fn inspect_selection(state: &BrowserState, selection: Option<InspectedSelection>) {
    let generation = state
        .inspector
        .preview_generation
        .get()
        .wrapping_add(1);
    state.inspector.preview_generation.set(generation);
    *state.inspected.borrow_mut() = selection.clone();
    *state.inspector.last_snap_texture.borrow_mut() = None;
    *state.inspector.last_live_texture.borrow_mut() = None;
    state.inspector.image_mode.set(InspectorImageMode::Snapshot);
    state.inspector.syncing_compare_toggle.set(true);
    state.inspector.compare_snap_btn.set_active(true);
    state.inspector.syncing_compare_toggle.set(false);
    state.inspector.compare_segment.set_visible(false);
    state.inspector.kicker.set_text(&tr("File Inspector"));
    reset_badge_classes(&state.inspector.badge);

    let Some(selection) = selection else {
        state.inspector.badge.set_visible(false);
        state.inspector.preview_stack.set_visible_child_name("empty");
        state.inspector.name_label.set_text("");
        state.inspector.meta_box.set_visible(false);
        state.inspector.status_row.set_visible(false);
        state.inspector.current_modified_row.set_visible(false);
        state.inspector.history_row.set_visible(false);
        state.inspector.size_value.set_text("");
        state.inspector.modified_value.set_text("");
        state.inspector.path_value.set_text("");
        state
            .inspector
            .open_button
            .set_label(&tr("Open Temporary Copy"));
        state.inspector.open_button.set_sensitive(false);
        state.inspector.versions_button.set_sensitive(false);
        update_footer_buttons(state);
        return;
    };

    let entry = &selection.entry;
    match selection.status {
        EntryDiskStatus::Deleted => {
            state.inspector.badge.set_text(&tr("Deleted from disk"));
            state.inspector.badge.add_css_class("bsm-badge-deleted");
            state.inspector.badge.set_visible(true);
            state.inspector.status_row.set_visible(true);
            state
                .inspector
                .status_value
                .set_text(&tr("Deleted from disk"));
            state.inspector.current_modified_row.set_visible(false);
        }
        EntryDiskStatus::Changed {
            size_delta,
            disk_modified_unix_seconds,
            ..
        } => {
            state.inspector.badge.set_text(&tr("Changed"));
            state.inspector.badge.add_css_class("bsm-badge-changed");
            state.inspector.badge.set_visible(true);
            state.inspector.status_row.set_visible(true);
            let status_msg = if size_delta == 0 {
                tr("Modified since snapshot")
            } else {
                trf(
                    "Modified since snapshot ({0})",
                    &[&format_signed_size_delta(size_delta)],
                )
            };
            state.inspector.status_value.set_text(&status_msg);
            state.inspector.current_modified_row.set_visible(true);
            state
                .inspector
                .current_modified_value
                .set_text(&format_timestamp(disk_modified_unix_seconds));
        }
        EntryDiskStatus::Unchanged | EntryDiskStatus::Unknown => {
            state.inspector.badge.set_text(&entry_type_badge(entry));
            state.inspector.badge.set_visible(true);
            state.inspector.status_row.set_visible(false);
            state.inspector.current_modified_row.set_visible(false);
        }
    }

    state.inspector.name_label.set_text(&entry.name);
    state.inspector.meta_box.set_visible(true);
    state
        .inspector
        .modified_value
        .set_text(&format_timestamp(entry.modified_unix_seconds));
    state
        .inspector
        .path_value
        .set_text(&state.scope.browser_path(&state.current_path.borrow()));
    state.inspector.snapshot_value.set_text(&selection.snapshot_title);

    if let Some((snap_count, ver_count)) = selection.history_info {
        state.inspector.snapshot_key.set_text(&tr("Last seen in"));
        state.inspector.history_row.set_visible(true);
        state.inspector.history_value.set_text(&trf(
            "Present in {0} snapshots ({1} versions)",
            &[&snap_count.to_string(), &ver_count.to_string()],
        ));
        state.inspector.versions_button.set_label(&tr("All Versions"));
    } else {
        state.inspector.snapshot_key.set_text(&tr("Snapshot"));
        state.inspector.history_row.set_visible(false);
        state.inspector.versions_button.set_label(&tr("Versions"));
    }

    state.inspector.open_button.set_sensitive(true);
    let versions_enabled = match &state.scope {
        BrowserScope::Home => true,
        BrowserScope::System(lease) => lease.multi_snapshot && entry.kind != "directory",
    };
    state.inspector.versions_button.set_sensitive(versions_enabled);
    update_footer_buttons(state);

    if entry.kind == "directory" {
        state.inspector.size_value.set_text(&tr("Folder"));
        state
            .inspector
            .unsupported_icon
            .set_icon_name(Some("folder-symbolic"));
        state.inspector.unsupported_label.set_text(&tr(
            "Double-click or press Enter to browse this folder.",
        ));
        state
            .inspector
            .preview_stack
            .set_visible_child_name("unsupported");
        state
            .inspector
            .open_button
            .set_label(&tr("Open Folder"));
        return;
    }

    state
        .inspector
        .size_value
        .set_text(&format_size_with_exact(entry.size));
    state
        .inspector
        .open_button
        .set_label(&tr("Open Temporary Copy"));
    state
        .inspector
        .preview_stack
        .set_visible_child_name("loading");

    if selection.snapshot_id.starts_with(SMOKE_SNAPSHOT_PREFIX) {
        state
            .inspector
            .unsupported_icon
            .set_icon_name(Some(entry_icon_name(entry)));
        state
            .inspector
            .unsupported_label
            .set_text(&tr("Live preview loads directly from the read-only snapshot."));
        state
            .inspector
            .preview_stack
            .set_visible_child_name("unsupported");
        return;
    }

    let relative = join_relative(&state.current_path.borrow(), &entry.name);
    let snapshot_id = selection.snapshot_id.clone();
    let scope = state.scope.clone();
    let name = entry.name.clone();
    let size = entry.size;
    let icon_name = entry_icon_name(entry);
    let want_live_image = state.scope.is_home()
        && is_previewable_image(&entry.name)
        && selection.status.is_changed();
    let live_path = if want_live_image {
        state.local_folder_path().map(|dir| dir.join(&entry.name))
    } else {
        None
    };
    let live_size = match selection.status {
        EntryDiskStatus::Changed { disk_size, .. } => Some(disk_size),
        _ => None,
    };
    let st = state.clone();

    glib::spawn_future_local(async move {
        let loaded = gio::spawn_blocking(
            move || -> anyhow::Result<(PreviewContent, Option<Vec<u8>>)> {
                let client = SnapshotsManagerHelperClient::new()?;
                let mut file = export_file(&client, &scope, snapshot_id, relative)?;
                let preview = load_preview_from_reader(&name, size, &mut file)?;
                let live_bytes = live_path.as_deref().and_then(load_local_image_bytes);
                Ok((preview, live_bytes))
            },
        )
        .await
        .map_err(|_| anyhow::anyhow!("Preview worker stopped unexpectedly"))
        .and_then(|res| res);

        if st.inspector.preview_generation.get() != generation {
            return;
        }
        apply_preview_result(&st.inspector, loaded, icon_name, size, live_size);
    });
}

fn reset_badge_classes(badge: &gtk::Label) {
    badge.remove_css_class("bsm-badge-deleted");
    badge.remove_css_class("bsm-badge-changed");
    badge.remove_css_class("bsm-badge-unchanged");
    badge.remove_css_class("bsm-badge-live");
}

fn apply_preview_result(
    inspector: &InspectorWidgets,
    loaded: anyhow::Result<(PreviewContent, Option<Vec<u8>>)>,
    icon_name: &str,
    snap_size: u64,
    live_size: Option<u64>,
) {
    match loaded {
        Ok((PreviewContent::Image { bytes }, live_bytes)) => {
            let gbytes = glib::Bytes::from_owned(bytes);
            match gdk::Texture::from_bytes(&gbytes) {
                Ok(texture) => {
                    let dims = format!("\u{2066}{} × {}\u{2069}", texture.width(), texture.height());
                    inspector.picture.set_paintable(Some(&texture));
                    inspector.image_dimensions.set_text(&dims);
                    *inspector.last_snap_texture.borrow_mut() = Some(texture.clone());

                    let live_tex = live_bytes
                        .map(glib::Bytes::from_owned)
                        .and_then(|b| gdk::Texture::from_bytes(&b).ok());
                    *inspector.last_live_texture.borrow_mut() = live_tex.clone();

                    if let Some(live_texture) = live_tex {
                        inspector.compare_snap_picture.set_paintable(Some(&texture));
                        inspector
                            .compare_snap_caption
                            .set_text(&format_human_size(snap_size));
                        inspector
                            .compare_live_picture
                            .set_paintable(Some(&live_texture));
                        let live_sz = live_size.map(format_human_size).unwrap_or_default();
                        inspector.compare_live_caption.set_text(&live_sz);
                        inspector.badge.set_visible(false);
                        inspector.compare_segment.set_visible(true);
                    } else {
                        inspector.compare_segment.set_visible(false);
                    }
                    apply_inspector_image_view(inspector);
                }
                Err(_) => {
                    inspector.unsupported_icon.set_icon_name(Some(icon_name));
                    inspector.unsupported_label.set_text(&tr(
                        "This image could not be previewed. Use Open Temporary Copy to view it.",
                    ));
                    inspector.preview_stack.set_visible_child_name("unsupported");
                }
            }
        }
        Ok((PreviewContent::Text { text, truncated }, _)) => {
            inspector.text_view.buffer().set_text(&text);
            inspector.text_truncated_note.set_visible(truncated);
            inspector.preview_stack.set_visible_child_name("text");
        }
        Ok((PreviewContent::TooLarge { limit_bytes }, _)) => {
            inspector.unsupported_icon.set_icon_name(Some(icon_name));
            inspector.unsupported_label.set_text(&trf(
                "This image is larger than {0}. Use Open Temporary Copy to view it.",
                &[&format_human_size(limit_bytes)],
            ));
            inspector.preview_stack.set_visible_child_name("unsupported");
        }
        Ok((PreviewContent::Unsupported, _)) => {
            inspector.unsupported_icon.set_icon_name(Some(icon_name));
            inspector.unsupported_label.set_text(&tr(
                "Inline preview is unavailable for this file type. Use Open Temporary Copy to open it safely.",
            ));
            inspector.preview_stack.set_visible_child_name("unsupported");
        }
        Err(_) => {
            inspector.unsupported_icon.set_icon_name(Some(icon_name));
            inspector.unsupported_label.set_text(&tr(
                "Could not load preview from the snapshot.",
            ));
            inspector.preview_stack.set_visible_child_name("unsupported");
        }
    }
}

fn apply_inspector_image_view(inspector: &InspectorWidgets) {
    if inspector.image_mode.get() == InspectorImageMode::SideBySide
        && inspector.last_live_texture.borrow().is_some()
    {
        inspector.kicker.set_text(&tr("Visual Compare"));
        inspector
            .preview_stack
            .set_visible_child_name("image-compare");
    } else {
        inspector.kicker.set_text(&tr("File Inspector"));
        inspector.preview_stack.set_visible_child_name("image");
    }
}

fn open_temporary_copy(state: &BrowserState, selection: &InspectedSelection) {
    let relative = join_relative(&state.current_path.borrow(), &selection.entry.name);
    let snapshot_id = selection.snapshot_id.clone();
    let scope = state.scope.clone();
    let name = selection.entry.name.clone();
    let guard = Arc::clone(&state.temp_preview);
    let st = state.clone();

    state.inspector.open_button.set_sensitive(false);
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(move || -> anyhow::Result<PathBuf> {
            let client = SnapshotsManagerHelperClient::new()?;
            let mut file = export_file(&client, &scope, snapshot_id, relative)?;
            guard.write_readonly_copy(&name, &mut file)
        })
        .await
        .map_err(|_| anyhow::anyhow!("Temporary copy export stopped unexpectedly"))
        .and_then(|res| res);

        st.inspector.open_button.set_sensitive(true);
        let Some(window) = st.window() else {
            return;
        };
        match result {
            Ok(path) => {
                let uri = gio::File::for_path(&path).uri();
                if let Err(error) =
                    gio::AppInfo::launch_default_for_uri(&uri, None::<&gio::AppLaunchContext>)
                {
                    error_dialog(
                        &window,
                        &tr("Could Not Open Temporary Copy"),
                        &error.to_string(),
                    );
                }
            }
            Err(error) => {
                error_dialog(
                    &window,
                    &tr("Could Not Open Temporary Copy"),
                    &error.to_string(),
                );
            }
        }
    });
}

fn selected_restore_items(state: &BrowserState) -> Vec<RestoreItem> {
    let selected = state.selected_names.borrow();
    if selected.is_empty() {
        return Vec::new();
    }
    let parent = state.current_path.borrow().clone();
    match state.mode.get() {
        BrowserMode::SingleSnapshot => state
            .all_entries
            .borrow()
            .iter()
            .filter(|item| selected.contains(&item.entry.name))
            .map(|item| RestoreItem {
                relative_path: join_relative(&parent, &item.entry.name),
                name: item.entry.name.clone(),
                is_directory: item.entry.kind == "directory",
                snapshot_id: None,
            })
            .collect(),
        BrowserMode::DeletedAcrossHistory => state
            .deleted_entries
            .borrow()
            .iter()
            .filter(|item| selected.contains(&item.name))
            .map(|item| RestoreItem {
                relative_path: join_relative(&parent, &item.name),
                name: item.name.clone(),
                is_directory: item.kind == "directory",
                snapshot_id: Some(item.last_seen_snapshot_id.clone()),
            })
            .collect(),
    }
}

fn primary_action_restore_items(state: &BrowserState) -> Vec<RestoreItem> {
    let checked = selected_restore_items(state);
    if !checked.is_empty() {
        return checked;
    }
    let Some(selection) = state.inspected.borrow().clone() else {
        return Vec::new();
    };
    let parent = state.current_path.borrow().clone();
    vec![RestoreItem {
        relative_path: join_relative(&parent, &selection.entry.name),
        name: selection.entry.name,
        is_directory: selection.entry.kind == "directory",
        snapshot_id: Some(selection.snapshot_id),
    }]
}

fn choose_destination_folder(state: &BrowserState, items: Vec<RestoreItem>) {
    let Some(window) = state.window() else {
        return;
    };
    let dialog = gtk::FileDialog::new();
    dialog.set_title(&tr("Choose Destination Folder"));
    if let Some(folder) = state.last_destination.borrow().as_ref()
        && folder.is_dir()
    {
        dialog.set_initial_folder(Some(&gio::File::for_path(folder)));
    }
    let st = state.clone();
    dialog.select_folder(
        Some(&window),
        None::<&gio::Cancellable>,
        move |result| {
            let Ok(destination) = result else { return };
            let Some(path) = destination.path() else {
                if let Some(win) = st.window() {
                    error_dialog(
                        &win,
                        &tr("Unsupported Destination"),
                        &tr("Choose a local filesystem destination."),
                    );
                }
                return;
            };
            *st.last_destination.borrow_mut() = Some(path.clone());
            let timestamp_tag = chrono::Local::now().format("%Y-%m-%d %H-%M").to_string();
            start_batch_restore(
                &st,
                items,
                RestoreTarget::ChosenDirectory {
                    destination_dir: path,
                    timestamp_tag,
                },
            );
        },
    );
}

fn start_batch_restore(state: &BrowserState, items: Vec<RestoreItem>, target: RestoreTarget) {
    if items.is_empty() || state.is_restoring() {
        return;
    }
    let total = items.len();
    let cancel = Arc::new(AtomicBool::new(false));
    *state.active_cancel.borrow_mut() = Some(Arc::clone(&cancel));
    state.restoring.set(true);
    state.last_restored_paths.borrow_mut().clear();

    state.footer.progress_bar.set_fraction(0.0);
    state.footer.progress_percent.set_text(&format_percent(0));
    state.footer.progress_label.set_text(&trf(
        "Restoring 0 of {0}…",
        &[&total.to_string()],
    ));
    state.footer.left_stack.set_visible_child_name("progress");
    update_footer_buttons(state);

    let (tx, rx) = mpsc::channel::<RestoreEvent>();
    let scope = state.scope.clone();
    let snapshot_id = state.snapshot_id.borrow().clone();
    std::thread::Builder::new()
        .name("btrfs-snapshots-batch-restore".into())
        .spawn(move || {
            let tx_progress = tx.clone();
            let outcome = execute_batch_restore(
                scope,
                &snapshot_id,
                &items,
                &target,
                cancel,
                move |progress| {
                    let _ = tx_progress.send(RestoreEvent::Progress(progress));
                },
            );
            let _ = tx.send(RestoreEvent::Finished(outcome));
        })
        .ok();

    let st = state.clone();
    glib::timeout_add_local(Duration::from_millis(50), move || {
        if st.window().is_none() {
            return glib::ControlFlow::Break;
        }
        loop {
            match rx.try_recv() {
                Ok(RestoreEvent::Progress(progress)) => {
                    let frac = if progress.total > 0 {
                        (progress.completed as f64 / progress.total as f64).clamp(0.0, 1.0)
                    } else {
                        0.0
                    };
                    st.footer.progress_bar.set_fraction(frac);
                    let pct = (frac * 100.0).round() as u32;
                    st.footer.progress_percent.set_text(&format_percent(pct));
                    let display_completed = (progress.completed + 1).min(progress.total);
                    if progress.current_name.is_empty() {
                        st.footer.progress_label.set_text(&tr("Finishing recovery…"));
                    } else {
                        st.footer.progress_label.set_text(&trf(
                            "Restoring {0} of {1} · {2}",
                            &[
                                &display_completed.to_string(),
                                &progress.total.to_string(),
                                &shorten_middle(&progress.current_name, 30),
                            ],
                        ));
                    }
                }
                Ok(RestoreEvent::Finished(outcome)) => {
                    st.restoring.set(false);
                    *st.active_cancel.borrow_mut() = None;
                    *st.last_restored_paths.borrow_mut() = outcome.restored_paths.clone();
                    let saved = outcome.restored_paths.len();
                    if outcome.cancelled {
                        st.footer.error_label.set_text(&trf(
                            "Recovery stopped · {0} item(s) saved.",
                            &[&saved.to_string()],
                        ));
                        st.footer.error_open_btn.set_visible(saved > 0);
                        st.footer.left_stack.set_visible_child_name("error");
                    } else if let Some(error) = outcome.error {
                        let message = if saved > 0 {
                            trf(
                                "Saved {0} item(s) before error: {1}",
                                &[&saved.to_string(), &error],
                            )
                        } else {
                            trf("Recovery failed: {0}", &[&error])
                        };
                        st.footer.error_label.set_text(&message);
                        st.footer.error_open_btn.set_visible(saved > 0);
                        st.footer.left_stack.set_visible_child_name("error");
                    } else {
                        st.footer.done_label.set_text(&trf(
                            "Restored {0} item(s) safely.",
                            &[&saved.to_string()],
                        ));
                        st.footer.done_open_btn.set_visible(saved > 0);
                        st.footer.left_stack.set_visible_child_name("done");
                        if saved > 0 {
                            st.selected_names.borrow_mut().clear();
                            refresh_disk_status_after_restore(&st);
                        }
                    }
                    update_footer_buttons(&st);
                    return glib::ControlFlow::Break;
                }
                Err(mpsc::TryRecvError::Empty) => return glib::ControlFlow::Continue,
                Err(mpsc::TryRecvError::Disconnected) => {
                    st.restoring.set(false);
                    *st.active_cancel.borrow_mut() = None;
                    st.footer
                        .error_label
                        .set_text(&tr("The file recovery stopped unexpectedly."));
                    st.footer.error_open_btn.set_visible(false);
                    st.footer.left_stack.set_visible_child_name("error");
                    update_footer_buttons(&st);
                    return glib::ControlFlow::Break;
                }
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compute_render_window_bounds_large_directories_and_includes_preferred_target() {
        assert_eq!(compute_render_window(0, INITIAL_RENDER_BATCH, None), 0);
        assert_eq!(compute_render_window(42, INITIAL_RENDER_BATCH, None), 42);
        assert_eq!(
            compute_render_window(5_000, INITIAL_RENDER_BATCH, None),
            INITIAL_RENDER_BATCH
        );
        // Preferred target past the initial batch expands just enough to focus it.
        assert_eq!(
            compute_render_window(5_000, INITIAL_RENDER_BATCH, Some(412)),
            413
        );
        // Explicit pagination expands up to total cleanly.
        assert_eq!(compute_render_window(5_000, 750, None), 750);
        assert_eq!(compute_render_window(5_000, 9_999, None), 5_000);
    }
}
