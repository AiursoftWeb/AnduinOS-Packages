use std::cell::{Cell, RefCell};
use std::path::PathBuf;
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc;
use std::time::Duration;

use adw::prelude::*;
use gtk::{gdk, gio, glib};
use libadwaita as adw;

use crate::dbus_client::{PersonalDirectoryEntry, PersonalSnapshot, SnapshotsManagerHelperClient};
use crate::file_history_request::{HistoryTarget, HistoryTargetKind};
use crate::i18n::{tr, trf};
use crate::ui::glass;
use crate::ui::history::browser;
use crate::ui::history::compare::{
    LiveFileMeta, deduplicate_consecutive, format_signed_size_delta, read_live_file_meta,
};
use crate::ui::history::diff::{
    DiffOutcome, TextDiff, compute_bytes_diff, compute_text_diff, read_bounded_for_diff,
    read_local_file_for_diff, render_diff_to_buffer,
};
use crate::ui::history::model::{
    display_relative_path, entry_icon_name, entry_type_badge, format_human_size,
    format_size_with_exact, format_timestamp, history_query_failed, is_previewable_image,
    split_file_target,
};
use crate::ui::history::preview::{
    PreviewContent, TempPreviewGuard, load_local_image_bytes, load_preview_from_reader,
};
use crate::ui::history::restore::{
    RestoreItem, RestoreOutcome, RestoreProgress, RestoreTarget, ensure_safe_replace_target,
    execute_batch_restore, reveal_in_file_manager,
};
use crate::ui::history::{BrowserScope, clear_list, error_dialog};

const TIMELINE_DEFAULT_WIDTH: i32 = 1140;
const TIMELINE_DEFAULT_HEIGHT: i32 = 720;
const SMOKE_SNAPSHOT_PREFIX: &str = "00000000-0000-0000-0000-";

#[derive(Clone)]
struct TargetVersion {
    snapshot: PersonalSnapshot,
    entry: Option<PersonalDirectoryEntry>,
}

#[derive(Clone)]
enum TimelineRowItem {
    LiveDisk(LiveFileMeta),
    Snapshot {
        version: TargetVersion,
        captured_in_snapshots: usize,
    },
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
enum TimelineViewMode {
    #[default]
    Preview,
    DiffVsCurrent,
}

enum TimelineRestoreEvent {
    Progress(RestoreProgress),
    Finished(RestoreOutcome),
}

enum LoadedRightPane {
    Preview(PreviewContent),
    TextDiff(DiffOutcome),
    ImageCompare {
        snap_bytes: Vec<u8>,
        live_bytes: Option<Vec<u8>>,
        snap_size: u64,
        live_size: u64,
    },
    ImageTooLarge {
        limit_bytes: u64,
    },
    MissingLiveOnDisk,
}

#[derive(Clone)]
struct TimelineState {
    window: glib::WeakRef<adw::Window>,
    target: HistoryTarget,
    all_ready_snapshots: Rc<RefCell<Vec<PersonalSnapshot>>>,
    all_versions: Rc<RefCell<Vec<TargetVersion>>>,
    displayed_rows: Rc<RefCell<Vec<TimelineRowItem>>>,
    selected: Rc<RefCell<Option<TimelineRowItem>>>,
    live_meta: Rc<RefCell<Option<LiveFileMeta>>>,
    replaced_snapshot_id: Rc<RefCell<Option<String>>>,
    show_all_snapshots: Rc<Cell<bool>>,
    view_mode: Rc<Cell<TimelineViewMode>>,
    last_diff: Rc<RefCell<Option<TextDiff>>>,
    load_generation: Rc<Cell<u64>>,
    preview_generation: Rc<Cell<u64>>,
    syncing_selection: Rc<Cell<bool>>,
    syncing_dedup_toggles: Rc<Cell<bool>>,
    syncing_view_toggles: Rc<Cell<bool>>,
    last_destination: Rc<RefCell<Option<PathBuf>>>,
    last_restored_paths: Rc<RefCell<Vec<PathBuf>>>,
    active_cancel: Rc<RefCell<Option<Arc<AtomicBool>>>>,
    restoring: Rc<Cell<bool>>,
    temp_preview: Arc<TempPreviewGuard>,
    dedup_segment: Option<gtk::Box>,
    dedup_changed_btn: Option<gtk::ToggleButton>,
    dedup_all_btn: Option<gtk::ToggleButton>,
    list_stack: gtk::Stack,
    list: gtk::ListBox,
    count_label: gtk::Label,
    show_unchanged_box: gtk::Box,
    show_unchanged_btn: gtk::Button,
    issue_banner: adw::Banner,
    preview_mode_btn: Option<gtk::ToggleButton>,
    diff_mode_btn: Option<gtk::ToggleButton>,
    diff_removed_pill: gtk::Label,
    diff_added_pill: gtk::Label,
    preview_stack: gtk::Stack,
    picture: gtk::Picture,
    image_dims: gtk::Label,
    compare_snap_picture: gtk::Picture,
    compare_snap_caption: gtk::Label,
    compare_live_picture: gtk::Picture,
    compare_live_caption: gtk::Label,
    text_view: gtk::TextView,
    text_truncated: gtk::Label,
    diff_view: gtk::TextView,
    unsupported_icon: gtk::Image,
    unsupported_label: gtk::Label,
    detail_title: gtk::Label,
    detail_size: gtk::Label,
    detail_modified: gtk::Label,
    detail_snapshot_time: gtk::Label,
    open_temp_btn: gtk::Button,
    browse_folder_btn: gtk::Button,
    footer_stack: gtk::Stack,
    progress_label: gtk::Label,
    progress_bar: gtk::ProgressBar,
    done_label: gtk::Label,
    done_open_btn: gtk::Button,
    error_label: gtk::Label,
    error_open_btn: gtk::Button,
    save_as_btn: gtk::Button,
    replace_current_btn: gtk::Button,
    restore_copy_btn: gtk::Button,
    stop_btn: gtk::Button,
}

impl TimelineState {
    fn window(&self) -> Option<adw::Window> {
        self.window.upgrade()
    }

    fn live_disk_path(&self) -> Option<PathBuf> {
        let home = dirs::home_dir()?;
        Some(if self.target.relative_path.is_empty() {
            home
        } else {
            home.join(&self.target.relative_path)
        })
    }

    fn selected_snapshot_version(&self) -> Option<TargetVersion> {
        match self.selected.borrow().as_ref() {
            Some(TimelineRowItem::Snapshot { version, .. }) => Some(version.clone()),
            _ => None,
        }
    }
}

/// Open the focused File/Folder History surface used by the Nautilus extension
/// and the Time Machine "Versions" action.
pub fn show_target(app: &adw::Application, target: HistoryTarget) {
    let (window, state) = build_timeline_window(app, target);
    load_target_versions(&state);
    window.present();
}

pub fn build_smoke_window(app: &adw::Application) -> adw::Window {
    let target = HistoryTarget {
        relative_path: "Documents/architecture-notes.md".to_string(),
        kind: HistoryTargetKind::File,
    };
    let (window, state) = build_timeline_window(app, target);
    *state.live_meta.borrow_mut() = Some(LiveFileMeta {
        size: 43_820,
        modified_unix_seconds: 1_767_020_000,
        is_symlink: false,
    });
    let sample = vec![
        TargetVersion {
            snapshot: PersonalSnapshot {
                id: "00000000-0000-0000-0000-000000000001".into(),
                kind: "automatic".into(),
                state: "ready".into(),
                created_at: chrono::Utc::now() - chrono::Duration::hours(1),
                title: "Today 14:00 · Automatic".into(),
                reason: "Automatic".into(),
                pinned: false,
            },
            entry: Some(PersonalDirectoryEntry {
                name: "architecture-notes.md".into(),
                kind: "file".into(),
                size: 42_188,
                modified_unix_seconds: 1_767_010_000,
            }),
        },
        TargetVersion {
            snapshot: PersonalSnapshot {
                id: "00000000-0000-0000-0000-000000000002".into(),
                kind: "automatic".into(),
                state: "ready".into(),
                created_at: chrono::Utc::now() - chrono::Duration::hours(2),
                title: "Today 13:00 · Automatic".into(),
                reason: "Automatic".into(),
                pinned: false,
            },
            entry: Some(PersonalDirectoryEntry {
                name: "architecture-notes.md".into(),
                kind: "file".into(),
                size: 42_188,
                modified_unix_seconds: 1_767_010_000,
            }),
        },
        TargetVersion {
            snapshot: PersonalSnapshot {
                id: "00000000-0000-0000-0000-000000000003".into(),
                kind: "manual".into(),
                state: "ready".into(),
                created_at: chrono::Utc::now() - chrono::Duration::days(1),
                title: "Before chapter 3 rewrite".into(),
                reason: "Manual".into(),
                pinned: true,
            },
            entry: Some(PersonalDirectoryEntry {
                name: "architecture-notes.md".into(),
                kind: "file".into(),
                size: 38_912,
                modified_unix_seconds: 1_766_920_000,
            }),
        },
    ];
    state.view_mode.set(TimelineViewMode::DiffVsCurrent);
    if let Some(diff_btn) = &state.diff_mode_btn {
        state.syncing_view_toggles.set(true);
        diff_btn.set_active(true);
        state.syncing_view_toggles.set(false);
    }
    apply_versions(&state, sample, 0);
    window
}

fn build_timeline_window(
    app: &adw::Application,
    target: HistoryTarget,
) -> (adw::Window, TimelineState) {
    let window = adw::Window::new();
    glass::apply_glass_window(&window);
    window.set_application(Some(app));
    let win_title = match target.kind {
        HistoryTargetKind::File => tr("File History"),
        HistoryTargetKind::Directory => tr("Folder History"),
    };
    window.set_title(Some(&win_title));
    window.set_default_size(TIMELINE_DEFAULT_WIDTH, TIMELINE_DEFAULT_HEIGHT);

    let toolbar = adw::ToolbarView::new();
    let header = adw::HeaderBar::new();
    let display_path = display_relative_path(&target.relative_path);

    let (dedup_segment, dedup_changed_btn, dedup_all_btn) =
        if target.kind == HistoryTargetKind::File {
            let start_box = gtk::Box::new(gtk::Orientation::Vertical, 0);
            start_box.set_valign(gtk::Align::Center);
            start_box.set_margin_start(4);
            let t_lbl = gtk::Label::new(Some(&win_title));
            t_lbl.add_css_class("bsm-header-title");
            t_lbl.set_halign(gtk::Align::Start);
            let p_lbl = gtk::Label::new(Some(&display_path));
            p_lbl.add_css_class("caption");
            p_lbl.add_css_class("dim-label");
            p_lbl.add_css_class("bsm-mono");
            p_lbl.set_halign(gtk::Align::Start);
            p_lbl.set_max_width_chars(34);
            p_lbl.set_ellipsize(gtk::pango::EllipsizeMode::Middle);
            start_box.append(&t_lbl);
            start_box.append(&p_lbl);
            header.pack_start(&start_box);

            let seg = gtk::Box::new(gtk::Orientation::Horizontal, 2);
            seg.add_css_class("bsm-segment");
            seg.add_css_class("bsm-segment-compact");
            seg.set_valign(gtk::Align::Center);
            seg.set_visible(false);
            let changed_btn = gtk::ToggleButton::with_label(&tr("Changed Versions"));
            changed_btn.set_active(true);
            let all_btn = gtk::ToggleButton::with_label(&tr("All Snapshots"));
            all_btn.set_group(Some(&changed_btn));
            seg.append(&changed_btn);
            seg.append(&all_btn);
            header.set_title_widget(Some(&seg));
            (Some(seg), Some(changed_btn), Some(all_btn))
        } else {
            header.set_title_widget(Some(&adw::WindowTitle::new(&win_title, &display_path)));
            (None, None, None)
        };

    let refresh = gtk::Button::from_icon_name("view-refresh-symbolic");
    refresh.set_tooltip_text(Some(&tr("Refresh file history")));
    header.pack_end(&refresh);
    toolbar.add_top_bar(&header);

    let root = gtk::Box::new(gtk::Orientation::Vertical, 0);
    let issue_banner = adw::Banner::new("");
    issue_banner.set_revealed(false);
    root.append(&issue_banner);

    let paned = gtk::Paned::new(gtk::Orientation::Horizontal);
    paned.set_vexpand(true);
    paned.set_hexpand(true);
    paned.set_margin_top(10);
    paned.set_margin_bottom(12);
    paned.set_margin_start(16);
    paned.set_margin_end(16);
    paned.set_shrink_start_child(false);
    paned.set_shrink_end_child(false);
    paned.set_resize_start_child(false);
    paned.set_resize_end_child(true);
    paned.set_position(390);

    // Left glass card: Version timeline list
    let left_card = gtk::Box::new(gtk::Orientation::Vertical, 0);
    left_card.add_css_class("bsm-card");
    left_card.set_width_request(330);
    left_card.set_margin_end(8);
    left_card.set_vexpand(true);

    let left_head = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    left_head.set_margin_top(12);
    left_head.set_margin_bottom(10);
    left_head.set_margin_start(14);
    left_head.set_margin_end(14);
    let kicker = gtk::Label::new(Some(&tr("Version Timeline")));
    kicker.add_css_class("caption-heading");
    kicker.add_css_class("dim-label");
    kicker.set_halign(gtk::Align::Start);
    kicker.set_hexpand(true);
    let count_label = gtk::Label::new(None);
    count_label.add_css_class("bsm-pill");
    count_label.set_visible(false);
    left_head.append(&kicker);
    left_head.append(&count_label);
    left_card.append(&left_head);

    let left_sep = gtk::Separator::new(gtk::Orientation::Horizontal);
    left_sep.add_css_class("bsm-hairline");
    left_card.append(&left_sep);

    let list_stack = gtk::Stack::new();
    list_stack.set_vexpand(true);
    list_stack.set_transition_type(gtk::StackTransitionType::Crossfade);

    let loading = adw::StatusPage::new();
    loading.set_title(&tr("Looking for earlier versions…"));
    loading.set_description(Some(&display_path));
    loading.set_icon_name(Some("document-open-recent-symbolic"));
    list_stack.add_named(&loading, Some("loading"));

    let empty = adw::StatusPage::new();
    empty.set_title(&tr("No earlier version was found"));
    empty.set_description(Some(&tr(
        "This item was not present in the available Home snapshots.",
    )));
    empty.set_icon_name(Some("document-open-recent-symbolic"));
    list_stack.add_named(&empty, Some("empty"));

    let scrolled = gtk::ScrolledWindow::new();
    scrolled.set_overlay_scrolling(false);
    scrolled.set_hscrollbar_policy(gtk::PolicyType::Never);
    scrolled.set_vscrollbar_policy(gtk::PolicyType::Automatic);
    scrolled.set_vexpand(true);
    let list = gtk::ListBox::new();
    list.set_selection_mode(gtk::SelectionMode::Single);
    list.add_css_class("bsm-file-list");
    list.set_margin_top(6);
    list.set_margin_bottom(6);
    list.set_margin_start(6);
    list.set_margin_end(6);
    scrolled.set_child(Some(&list));
    list_stack.add_named(&scrolled, Some("content"));
    left_card.append(&list_stack);

    let show_unchanged_box = gtk::Box::new(gtk::Orientation::Vertical, 0);
    show_unchanged_box.set_visible(false);
    let bottom_sep = gtk::Separator::new(gtk::Orientation::Horizontal);
    bottom_sep.add_css_class("bsm-hairline");
    let show_unchanged_btn = gtk::Button::new();
    show_unchanged_btn.add_css_class("flat");
    show_unchanged_btn.set_margin_top(4);
    show_unchanged_btn.set_margin_bottom(4);
    show_unchanged_btn.set_margin_start(8);
    show_unchanged_btn.set_margin_end(8);
    show_unchanged_box.append(&bottom_sep);
    show_unchanged_box.append(&show_unchanged_btn);
    left_card.append(&show_unchanged_box);

    paned.set_start_child(Some(&left_card));

    // Right glass card: Live Version Inspector, Preview & Diff vs Current
    let right_card = gtk::Box::new(gtk::Orientation::Vertical, 0);
    right_card.add_css_class("bsm-card");
    right_card.add_css_class("bsm-inspector");
    right_card.set_margin_start(8);
    right_card.set_vexpand(true);
    right_card.set_hexpand(true);

    let right_inner = gtk::Box::new(gtk::Orientation::Vertical, 12);
    right_inner.set_margin_top(14);
    right_inner.set_margin_bottom(14);
    right_inner.set_margin_start(16);
    right_inner.set_margin_end(16);
    right_inner.set_vexpand(true);

    let right_head = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let (preview_mode_btn, diff_mode_btn) = if target.kind == HistoryTargetKind::File {
        let mode_seg = gtk::Box::new(gtk::Orientation::Horizontal, 2);
        mode_seg.add_css_class("bsm-segment");
        mode_seg.add_css_class("bsm-segment-compact");
        let prev_btn = gtk::ToggleButton::with_label(&tr("Preview"));
        prev_btn.set_active(true);
        let diff_btn = gtk::ToggleButton::with_label(&tr("Diff vs Current"));
        diff_btn.set_group(Some(&prev_btn));
        diff_btn.set_sensitive(false);
        mode_seg.append(&prev_btn);
        mode_seg.append(&diff_btn);
        right_head.append(&mode_seg);
        (Some(prev_btn), Some(diff_btn))
    } else {
        let preview_kicker = gtk::Label::new(Some(&tr("Version Preview")));
        preview_kicker.add_css_class("caption-heading");
        preview_kicker.add_css_class("dim-label");
        preview_kicker.set_halign(gtk::Align::Start);
        right_head.append(&preview_kicker);
        (None, None)
    };

    let head_spacer = gtk::Box::new(gtk::Orientation::Horizontal, 0);
    head_spacer.set_hexpand(true);
    right_head.append(&head_spacer);

    let diff_removed_pill = gtk::Label::new(None);
    diff_removed_pill.add_css_class("bsm-pill");
    diff_removed_pill.add_css_class("bsm-badge-deleted");
    diff_removed_pill.set_visible(false);
    let diff_added_pill = gtk::Label::new(None);
    diff_added_pill.add_css_class("bsm-pill");
    diff_added_pill.add_css_class("bsm-badge-live");
    diff_added_pill.set_visible(false);
    right_head.append(&diff_removed_pill);
    right_head.append(&diff_added_pill);
    right_inner.append(&right_head);

    let preview_well = gtk::Box::new(gtk::Orientation::Vertical, 0);
    preview_well.add_css_class("bsm-preview-well");
    preview_well.set_vexpand(true);

    let preview_stack = gtk::Stack::new();
    preview_stack.set_vexpand(true);
    preview_stack.set_hexpand(true);
    preview_stack.set_transition_type(gtk::StackTransitionType::Crossfade);

    // 1. Empty
    let empty_preview = gtk::Box::new(gtk::Orientation::Vertical, 8);
    empty_preview.set_valign(gtk::Align::Center);
    empty_preview.set_halign(gtk::Align::Center);
    let empty_preview_icon = gtk::Image::from_icon_name("document-properties-symbolic");
    empty_preview_icon.set_pixel_size(36);
    empty_preview_icon.add_css_class("dim-label");
    let empty_preview_label = gtk::Label::new(Some(&tr(
        "Choose a snapshot version from the timeline to inspect it.",
    )));
    empty_preview_label.add_css_class("dim-label");
    empty_preview.append(&empty_preview_icon);
    empty_preview.append(&empty_preview_label);
    preview_stack.add_named(&empty_preview, Some("empty"));

    // 2. Loading
    let loading_preview = gtk::Box::new(gtk::Orientation::Vertical, 8);
    loading_preview.set_valign(gtk::Align::Center);
    loading_preview.set_halign(gtk::Align::Center);
    let spinner = gtk::Spinner::new();
    spinner.set_spinning(true);
    spinner.set_size_request(28, 28);
    let loading_lbl = gtk::Label::new(Some(&tr("Loading preview…")));
    loading_lbl.add_css_class("dim-label");
    loading_lbl.add_css_class("caption");
    loading_preview.append(&spinner);
    loading_preview.append(&loading_lbl);
    preview_stack.add_named(&loading_preview, Some("loading"));

    // 3. Single Image
    let image_box = gtk::Box::new(gtk::Orientation::Vertical, 4);
    image_box.set_margin_top(8);
    image_box.set_margin_bottom(8);
    image_box.set_margin_start(8);
    image_box.set_margin_end(8);
    let picture = gtk::Picture::new();
    picture.set_content_fit(gtk::ContentFit::Contain);
    picture.set_can_shrink(true);
    picture.set_vexpand(true);
    picture.set_hexpand(true);
    let image_dims = gtk::Label::new(None);
    image_dims.add_css_class("caption");
    image_dims.add_css_class("dim-label");
    image_dims.add_css_class("bsm-mono");
    image_dims.set_halign(gtk::Align::End);
    image_box.append(&picture);
    image_box.append(&image_dims);
    preview_stack.add_named(&image_box, Some("image"));

    // 4. Side-by-Side Image Compare
    let compare_box = gtk::Box::new(gtk::Orientation::Horizontal, 10);
    compare_box.set_homogeneous(true);
    compare_box.set_margin_top(10);
    compare_box.set_margin_bottom(10);
    compare_box.set_margin_start(10);
    compare_box.set_margin_end(10);

    let snap_col = gtk::Box::new(gtk::Orientation::Vertical, 6);
    snap_col.add_css_class("bsm-compare-card");
    let compare_snap_picture = gtk::Picture::new();
    compare_snap_picture.set_content_fit(gtk::ContentFit::Contain);
    compare_snap_picture.set_can_shrink(true);
    compare_snap_picture.set_vexpand(true);
    compare_snap_picture.set_hexpand(true);
    let compare_snap_caption = gtk::Label::new(None);
    compare_snap_caption.add_css_class("caption");
    compare_snap_caption.add_css_class("dim-label");
    compare_snap_caption.set_ellipsize(gtk::pango::EllipsizeMode::End);
    snap_col.append(&compare_snap_picture);
    snap_col.append(&compare_snap_caption);

    let live_col = gtk::Box::new(gtk::Orientation::Vertical, 6);
    live_col.add_css_class("bsm-compare-card");
    let compare_live_picture = gtk::Picture::new();
    compare_live_picture.set_content_fit(gtk::ContentFit::Contain);
    compare_live_picture.set_can_shrink(true);
    compare_live_picture.set_vexpand(true);
    compare_live_picture.set_hexpand(true);
    let compare_live_caption = gtk::Label::new(None);
    compare_live_caption.add_css_class("caption");
    compare_live_caption.add_css_class("dim-label");
    compare_live_caption.set_ellipsize(gtk::pango::EllipsizeMode::End);
    live_col.append(&compare_live_picture);
    live_col.append(&compare_live_caption);

    compare_box.append(&snap_col);
    compare_box.append(&live_col);
    preview_stack.add_named(&compare_box, Some("image-compare"));

    // 5. Text preview
    let text_box = gtk::Box::new(gtk::Orientation::Vertical, 4);
    let text_scroll = gtk::ScrolledWindow::new();
    text_scroll.set_vexpand(true);
    text_scroll.set_hexpand(true);
    let text_view = gtk::TextView::new();
    text_view.set_editable(false);
    text_view.set_cursor_visible(false);
    text_view.set_wrap_mode(gtk::WrapMode::WordChar);
    text_view.set_top_margin(10);
    text_view.set_bottom_margin(10);
    text_view.set_left_margin(12);
    text_view.set_right_margin(12);
    text_view.add_css_class("bsm-mono");
    text_view.add_css_class("bsm-text-preview");
    text_scroll.set_child(Some(&text_view));
    let text_truncated = gtk::Label::new(Some(&tr("Showing preview excerpt")));
    text_truncated.add_css_class("caption");
    text_truncated.add_css_class("dim-label");
    text_truncated.set_halign(gtk::Align::End);
    text_truncated.set_margin_end(8);
    text_truncated.set_margin_bottom(4);
    text_truncated.set_visible(false);
    text_box.append(&text_scroll);
    text_box.append(&text_truncated);
    preview_stack.add_named(&text_box, Some("text"));

    // 6. Unified Diff view
    let diff_scroll = gtk::ScrolledWindow::new();
    diff_scroll.set_vexpand(true);
    diff_scroll.set_hexpand(true);
    diff_scroll.set_policy(gtk::PolicyType::Automatic, gtk::PolicyType::Automatic);
    let diff_view = gtk::TextView::new();
    diff_view.set_editable(false);
    diff_view.set_cursor_visible(false);
    diff_view.set_wrap_mode(gtk::WrapMode::None);
    diff_view.set_top_margin(10);
    diff_view.set_bottom_margin(10);
    diff_view.set_left_margin(10);
    diff_view.set_right_margin(10);
    diff_view.set_direction(gtk::TextDirection::Ltr);
    diff_view.add_css_class("bsm-mono");
    diff_view.add_css_class("bsm-text-preview");
    diff_scroll.set_child(Some(&diff_view));
    preview_stack.add_named(&diff_scroll, Some("diff"));

    // 7. Unsupported / informational
    let unsupported_box = gtk::Box::new(gtk::Orientation::Vertical, 8);
    unsupported_box.set_valign(gtk::Align::Center);
    unsupported_box.set_halign(gtk::Align::Center);
    unsupported_box.set_margin_start(24);
    unsupported_box.set_margin_end(24);
    let unsupported_icon = gtk::Image::from_icon_name("folder-symbolic");
    unsupported_icon.set_pixel_size(40);
    unsupported_icon.add_css_class("dim-label");
    let unsupported_label = gtk::Label::new(None);
    unsupported_label.add_css_class("dim-label");
    unsupported_label.set_wrap(true);
    unsupported_label.set_justify(gtk::Justification::Center);
    unsupported_box.append(&unsupported_icon);
    unsupported_box.append(&unsupported_label);
    preview_stack.add_named(&unsupported_box, Some("unsupported"));

    preview_stack.set_visible_child_name("empty");
    preview_well.append(&preview_stack);
    right_inner.append(&preview_well);

    // Selected version title + secondary actions row (zero collision even in DE/RU)
    let detail_head = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let detail_title = gtk::Label::new(None);
    detail_title.add_css_class("heading");
    detail_title.set_halign(gtk::Align::Start);
    detail_title.set_hexpand(true);
    detail_title.set_ellipsize(gtk::pango::EllipsizeMode::End);

    let open_temp_btn = gtk::Button::with_label(&tr("Open Temporary Copy"));
    open_temp_btn.add_css_class("bsm-btn-secondary");
    open_temp_btn.set_visible(target.kind == HistoryTargetKind::File);
    open_temp_btn.set_sensitive(false);

    let browse_folder_btn = gtk::Button::with_label(&tr("Browse Folder at This Time"));
    browse_folder_btn.add_css_class("bsm-btn-secondary");
    browse_folder_btn.set_visible(target.kind == HistoryTargetKind::File);
    browse_folder_btn.set_sensitive(false);

    detail_head.append(&detail_title);
    detail_head.append(&open_temp_btn);
    detail_head.append(&browse_folder_btn);
    right_inner.append(&detail_head);

    let meta_row = gtk::Box::new(gtk::Orientation::Horizontal, 14);
    let detail_size = gtk::Label::new(None);
    detail_size.add_css_class("caption");
    detail_size.add_css_class("dim-label");
    detail_size.set_ellipsize(gtk::pango::EllipsizeMode::End);
    let detail_modified = gtk::Label::new(None);
    detail_modified.add_css_class("caption");
    detail_modified.add_css_class("dim-label");
    detail_modified.set_ellipsize(gtk::pango::EllipsizeMode::End);
    let detail_snapshot_time = gtk::Label::new(None);
    detail_snapshot_time.add_css_class("caption");
    detail_snapshot_time.add_css_class("dim-label");
    detail_snapshot_time.set_ellipsize(gtk::pango::EllipsizeMode::End);
    meta_row.append(&detail_size);
    meta_row.append(&detail_modified);
    meta_row.append(&detail_snapshot_time);
    right_inner.append(&meta_row);

    right_card.append(&right_inner);
    paned.set_end_child(Some(&right_card));
    root.append(&paned);
    toolbar.set_content(Some(&root));

    // Bottom non-blocking footer bar
    let footer = gtk::Box::new(gtk::Orientation::Horizontal, 12);
    footer.add_css_class("bsm-footer-bar");
    footer.set_margin_top(8);
    footer.set_margin_bottom(10);
    footer.set_margin_start(16);
    footer.set_margin_end(16);

    let footer_stack = gtk::Stack::new();
    footer_stack.set_hexpand(true);
    footer_stack.set_valign(gtk::Align::Center);
    footer_stack.set_transition_type(gtk::StackTransitionType::Crossfade);

    let hint_box = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let shield_icon = gtk::Image::from_icon_name("security-high-symbolic");
    shield_icon.set_pixel_size(16);
    shield_icon.add_css_class("bsm-status-ok");
    let hint_label = gtk::Label::new(Some(&match target.kind {
        HistoryTargetKind::File => tr(
            "Snapshot is read-only. Restore as Copy keeps your current file untouched.",
        ),
        HistoryTargetKind::Directory => tr(
            "Choose an earlier version to browse or recover. Your current files will not be changed automatically.",
        ),
    }));
    hint_label.add_css_class("caption");
    hint_label.add_css_class("dim-label");
    hint_label.set_halign(gtk::Align::Start);
    hint_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
    hint_box.append(&shield_icon);
    hint_box.append(&hint_label);
    footer_stack.add_named(&hint_box, Some("hint"));

    let progress_box = gtk::Box::new(gtk::Orientation::Vertical, 4);
    let progress_label = gtk::Label::new(Some(&tr("Recovering files…")));
    progress_label.add_css_class("caption");
    progress_label.set_halign(gtk::Align::Start);
    progress_label.set_ellipsize(gtk::pango::EllipsizeMode::Middle);
    let progress_bar = gtk::ProgressBar::new();
    progress_bar.set_hexpand(true);
    progress_box.append(&progress_label);
    progress_box.append(&progress_bar);
    footer_stack.add_named(&progress_box, Some("progress"));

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
    footer_stack.add_named(&done_box, Some("done"));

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
    footer_stack.add_named(&error_box, Some("error"));

    footer_stack.set_visible_child_name("hint");
    footer.append(&footer_stack);

    let actions = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let save_as_btn = gtk::Button::with_label(&match target.kind {
        HistoryTargetKind::File => tr("Save As…"),
        HistoryTargetKind::Directory => tr("Recover Folder to…"),
    });
    save_as_btn.add_css_class("bsm-btn-secondary");
    save_as_btn.set_sensitive(false);

    let replace_current_btn = gtk::Button::with_label(&tr("Replace Current…"));
    replace_current_btn.add_css_class("bsm-btn-warning");
    replace_current_btn.set_visible(target.kind == HistoryTargetKind::File);
    replace_current_btn.set_sensitive(false);

    let restore_copy_btn = gtk::Button::with_label(&match target.kind {
        HistoryTargetKind::File => tr("Restore as Copy"),
        HistoryTargetKind::Directory => tr("Browse Folder"),
    });
    restore_copy_btn.add_css_class("suggested-action");
    restore_copy_btn.set_sensitive(false);

    let stop_btn = gtk::Button::with_label(&tr("Stop Recovery"));
    stop_btn.add_css_class("destructive-action");
    stop_btn.set_visible(false);

    actions.append(&save_as_btn);
    actions.append(&replace_current_btn);
    actions.append(&restore_copy_btn);
    actions.append(&stop_btn);
    footer.append(&actions);
    toolbar.add_bottom_bar(&footer);

    window.set_content(Some(&toolbar));

    let temp_preview = Arc::new(TempPreviewGuard::new());
    let state = TimelineState {
        window: window.downgrade(),
        target,
        all_ready_snapshots: Rc::new(RefCell::new(Vec::new())),
        all_versions: Rc::new(RefCell::new(Vec::new())),
        displayed_rows: Rc::new(RefCell::new(Vec::new())),
        selected: Rc::new(RefCell::new(None)),
        live_meta: Rc::new(RefCell::new(None)),
        replaced_snapshot_id: Rc::new(RefCell::new(None)),
        show_all_snapshots: Rc::new(Cell::new(false)),
        view_mode: Rc::new(Cell::new(TimelineViewMode::Preview)),
        last_diff: Rc::new(RefCell::new(None)),
        load_generation: Rc::new(Cell::new(0)),
        preview_generation: Rc::new(Cell::new(0)),
        syncing_selection: Rc::new(Cell::new(false)),
        syncing_dedup_toggles: Rc::new(Cell::new(false)),
        syncing_view_toggles: Rc::new(Cell::new(false)),
        last_destination: Rc::new(RefCell::new(None)),
        last_restored_paths: Rc::new(RefCell::new(Vec::new())),
        active_cancel: Rc::new(RefCell::new(None)),
        restoring: Rc::new(Cell::new(false)),
        temp_preview: Arc::clone(&temp_preview),
        dedup_segment,
        dedup_changed_btn,
        dedup_all_btn,
        list_stack,
        list,
        count_label,
        show_unchanged_box,
        show_unchanged_btn,
        issue_banner,
        preview_mode_btn,
        diff_mode_btn,
        diff_removed_pill,
        diff_added_pill,
        preview_stack,
        picture,
        image_dims,
        compare_snap_picture,
        compare_snap_caption,
        compare_live_picture,
        compare_live_caption,
        text_view,
        text_truncated,
        diff_view,
        unsupported_icon,
        unsupported_label,
        detail_title,
        detail_size,
        detail_modified,
        detail_snapshot_time,
        open_temp_btn,
        browse_folder_btn,
        footer_stack,
        progress_label,
        progress_bar,
        done_label,
        done_open_btn,
        error_label,
        error_open_btn,
        save_as_btn,
        replace_current_btn,
        restore_copy_btn,
        stop_btn,
    };

    // Re-color active diff tags immediately if system switches Dark <-> Light.
    let style_manager = adw::StyleManager::default();
    let st_dark = state.clone();
    let dark_handler = style_manager.connect_dark_notify(move |manager| {
        if let Some(diff) = st_dark.last_diff.borrow().as_ref() {
            render_diff_to_buffer(&st_dark.diff_view.buffer(), diff, manager.is_dark());
        }
    });
    let sm_cleanup = style_manager.clone();
    let dark_handler = RefCell::new(Some(dark_handler));
    window.connect_destroy(move |_| {
        if let Some(handler) = dark_handler.borrow_mut().take() {
            sm_cleanup.disconnect(handler);
        }
    });

    let cancel_close = Rc::clone(&state.active_cancel);
    let preview_close = Arc::clone(&temp_preview);
    window.connect_close_request(move |_| {
        if let Some(cancel) = cancel_close.borrow().as_ref() {
            cancel.store(true, Ordering::Relaxed);
        }
        preview_close.cleanup();
        glib::Propagation::Proceed
    });

    wire_timeline_events(&state, &refresh);
    (window, state)
}

fn wire_timeline_events(state: &TimelineState, refresh: &gtk::Button) {
    let st = state.clone();
    refresh.connect_clicked(move |_| {
        load_target_versions(&st);
    });

    // Header deduplication toggles: Changed Versions / All Snapshots
    if let (Some(changed_btn), Some(all_btn)) = (&state.dedup_changed_btn, &state.dedup_all_btn) {
        let st = state.clone();
        changed_btn.connect_toggled(move |btn| {
            if st.syncing_dedup_toggles.get() || !btn.is_active() {
                return;
            }
            if st.show_all_snapshots.replace(false) {
                rebuild_timeline_list(&st);
            }
        });
        let st = state.clone();
        all_btn.connect_toggled(move |btn| {
            if st.syncing_dedup_toggles.get() || !btn.is_active() {
                return;
            }
            if !st.show_all_snapshots.replace(true) {
                rebuild_timeline_list(&st);
            }
        });
    }

    // Bottom "Show N unchanged snapshots" button
    let st = state.clone();
    state.show_unchanged_btn.connect_clicked(move |_| {
        st.show_all_snapshots.set(true);
        if let Some(all_btn) = &st.dedup_all_btn {
            st.syncing_dedup_toggles.set(true);
            all_btn.set_active(true);
            st.syncing_dedup_toggles.set(false);
        }
        rebuild_timeline_list(&st);
    });

    // Right pane mode toggles: Preview / Diff vs Current
    if let (Some(prev_btn), Some(diff_btn)) = (&state.preview_mode_btn, &state.diff_mode_btn) {
        let st = state.clone();
        prev_btn.connect_toggled(move |btn| {
            if st.syncing_view_toggles.get() || !btn.is_active() {
                return;
            }
            if st.view_mode.replace(TimelineViewMode::Preview) != TimelineViewMode::Preview {
                let current = st.selected.borrow().clone();
                inspect_row_item(&st, current);
            }
        });
        let st = state.clone();
        diff_btn.connect_toggled(move |btn| {
            if st.syncing_view_toggles.get() || !btn.is_active() {
                return;
            }
            if st.view_mode.replace(TimelineViewMode::DiffVsCurrent)
                != TimelineViewMode::DiffVsCurrent
            {
                let current = st.selected.borrow().clone();
                inspect_row_item(&st, current);
            }
        });
    }

    let st = state.clone();
    state.list.connect_row_selected(move |_, row| {
        if st.syncing_selection.get() {
            return;
        }
        let chosen = row
            .and_then(|r| usize::try_from(r.index()).ok())
            .and_then(|idx| st.displayed_rows.borrow().get(idx).cloned());
        inspect_row_item(&st, chosen);
    });

    let st = state.clone();
    state.browse_folder_btn.connect_clicked(move |_| {
        open_selected_in_browser(&st);
    });

    let st = state.clone();
    state.open_temp_btn.connect_clicked(move |_| {
        open_selected_temp_copy(&st);
    });

    for btn in [&state.done_open_btn, &state.error_open_btn] {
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

    let st = state.clone();
    state.stop_btn.connect_clicked(move |_| {
        if let Some(cancel) = st.active_cancel.borrow().as_ref() {
            cancel.store(true, Ordering::Relaxed);
            st.progress_label.set_text(&tr("Stopping recovery…"));
        }
    });

    // Save As / Recover Folder to…
    let st = state.clone();
    state.save_as_btn.connect_clicked(move |_| {
        if st.restoring.get() {
            return;
        }
        let Some(version) = st.selected_snapshot_version() else {
            return;
        };
        let Some(window) = st.window() else {
            return;
        };
        match st.target.kind {
            HistoryTargetKind::File => {
                let (_, name) = split_file_target(&st.target.relative_path);
                let dialog = gtk::FileDialog::new();
                dialog.set_title(&tr("Recover Historical File"));
                dialog.set_initial_name(Some(name));
                if let Some(folder) = st.last_destination.borrow().as_ref()
                    && folder.is_dir()
                {
                    dialog.set_initial_folder(Some(&gio::File::for_path(folder)));
                }
                let st_save = st.clone();
                let snapshot_id = version.snapshot.id;
                let rel = st.target.relative_path.clone();
                let name_owned = name.to_string();
                dialog.save(
                    Some(&window),
                    None::<&gio::Cancellable>,
                    move |result| {
                        let Ok(dest) = result else { return };
                        let Some(path) = dest.path() else {
                            if let Some(win) = st_save.window() {
                                error_dialog(
                                    &win,
                                    &tr("Unsupported Destination"),
                                    &tr("Choose a local filesystem destination."),
                                );
                            }
                            return;
                        };
                        if let Some(parent) = path.parent() {
                            *st_save.last_destination.borrow_mut() = Some(parent.to_path_buf());
                        }
                        run_timeline_restore(
                            &st_save,
                            snapshot_id,
                            RestoreItem {
                                relative_path: rel,
                                name: name_owned,
                                is_directory: false,
                                snapshot_id: None,
                            },
                            RestoreTarget::ExplicitFilePath { destination: path },
                            false,
                        );
                    },
                );
            }
            HistoryTargetKind::Directory => {
                let dialog = gtk::FileDialog::new();
                dialog.set_title(&tr("Choose Where to Recover This Folder"));
                if let Some(folder) = st.last_destination.borrow().as_ref()
                    && folder.is_dir()
                {
                    dialog.set_initial_folder(Some(&gio::File::for_path(folder)));
                }
                let st_save = st.clone();
                let snapshot_id = version.snapshot.id;
                let rel = st.target.relative_path.clone();
                let leaf = std::path::Path::new(&rel)
                    .file_name()
                    .and_then(|v| v.to_str())
                    .unwrap_or("Recovered Personal Files")
                    .to_string();
                dialog.select_folder(
                    Some(&window),
                    None::<&gio::Cancellable>,
                    move |result| {
                        let Ok(dest) = result else { return };
                        let Some(path) = dest.path() else {
                            if let Some(win) = st_save.window() {
                                error_dialog(
                                    &win,
                                    &tr("Unsupported Destination"),
                                    &tr("Choose a local filesystem destination."),
                                );
                            }
                            return;
                        };
                        *st_save.last_destination.borrow_mut() = Some(path.clone());
                        let tag = chrono::Local::now().format("%Y-%m-%d %H-%M").to_string();
                        run_timeline_restore(
                            &st_save,
                            snapshot_id,
                            RestoreItem {
                                relative_path: rel,
                                name: leaf,
                                is_directory: true,
                                snapshot_id: None,
                            },
                            RestoreTarget::ChosenDirectory {
                                destination_dir: path,
                                timestamp_tag: tag,
                            },
                            false,
                        );
                    },
                );
            }
        }
    });

    // Replace Current… (guarded atomic overwrite for personal files only)
    let st = state.clone();
    state.replace_current_btn.connect_clicked(move |_| {
        if st.restoring.get() || st.target.kind != HistoryTargetKind::File {
            return;
        }
        let Some(version) = st.selected_snapshot_version() else {
            return;
        };
        let Some(window) = st.window() else {
            return;
        };
        let Some(live_path) = st.live_disk_path() else {
            error_dialog(
                &window,
                &tr("Recovery Failed"),
                &tr("Your Home directory could not be located."),
            );
            return;
        };
        if let Err(error) = ensure_safe_replace_target(&live_path) {
            error_dialog(
                &window,
                &tr("Cannot Replace Current File"),
                &error.to_string(),
            );
            return;
        }
        let (_, name) = split_file_target(&st.target.relative_path);
        let snap_time = version
            .snapshot
            .created_at
            .with_timezone(&chrono::Local)
            .format("%Y-%m-%d %H:%M")
            .to_string();
        let body = trf(
            "“{0}” will be atomically replaced with the version from “{1}” ({2}). Your current file on disk will be overwritten.",
            &[name, &version.snapshot.title, &snap_time],
        );
        let dialog = adw::MessageDialog::new(
            Some(&window),
            Some(&tr("Replace Current File?")),
            Some(&body),
        );
        dialog.add_response("cancel", &tr("Cancel"));
        dialog.add_response("replace", &tr("Replace Current File"));
        dialog.set_response_appearance("replace", adw::ResponseAppearance::Destructive);
        dialog.set_default_response(Some("cancel"));
        dialog.set_close_response("cancel");

        let st_confirm = st.clone();
        let snapshot_id = version.snapshot.id;
        let rel = st.target.relative_path.clone();
        let name_owned = name.to_string();
        dialog.connect_response(None, move |dlg, response| {
            dlg.close();
            if response != "replace" {
                return;
            }
            if let Some(parent) = live_path.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            run_timeline_restore(
                &st_confirm,
                snapshot_id.clone(),
                RestoreItem {
                    relative_path: rel.clone(),
                    name: name_owned.clone(),
                    is_directory: false,
                    snapshot_id: None,
                },
                RestoreTarget::ExplicitFilePath {
                    destination: live_path.clone(),
                },
                true,
            );
        });
        dialog.present();
    });

    // Restore as Copy / Browse Folder
    let st = state.clone();
    state.restore_copy_btn.connect_clicked(move |_| {
        if st.restoring.get() {
            return;
        }
        if st.target.kind == HistoryTargetKind::Directory {
            open_selected_in_browser(&st);
            return;
        }
        let Some(version) = st.selected_snapshot_version() else {
            return;
        };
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
        let (_, name) = split_file_target(&st.target.relative_path);
        let timestamp_tag = version
            .snapshot
            .created_at
            .with_timezone(&chrono::Local)
            .format("%Y-%m-%d %H-%M")
            .to_string();
        let was_deleted = st.live_meta.borrow().is_none();
        run_timeline_restore(
            &st,
            version.snapshot.id,
            RestoreItem {
                relative_path: st.target.relative_path.clone(),
                name: name.to_string(),
                is_directory: false,
                snapshot_id: None,
            },
            RestoreTarget::OriginalHomeFolder {
                home_dir,
                timestamp_tag,
            },
            was_deleted,
        );
    });
}

fn load_target_versions(state: &TimelineState) {
    let request_generation = state.load_generation.get().wrapping_add(1);
    state.load_generation.set(request_generation);
    state.list_stack.set_visible_child_name("loading");
    clear_list(&state.list);
    state.all_versions.borrow_mut().clear();
    state.displayed_rows.borrow_mut().clear();
    inspect_row_item(state, None);

    if state.target.kind == HistoryTargetKind::File {
        *state.replaced_snapshot_id.borrow_mut() = None;
        let meta = state
            .live_disk_path()
            .as_deref()
            .and_then(read_live_file_meta);
        *state.live_meta.borrow_mut() = meta;
    }

    let target_for_query = state.target.clone();
    let st = state.clone();
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(
            move || -> anyhow::Result<(Vec<TargetVersion>, Vec<PersonalSnapshot>, usize)> {
                let client = SnapshotsManagerHelperClient::new()?;
                let status = client.recovery_engine_status()?;
                let mut ready_snaps: Vec<PersonalSnapshot> = status
                    .personal_snapshots
                    .into_iter()
                    .filter(|snapshot| snapshot.state == "ready")
                    .collect();
                ready_snaps.sort_by_key(|s| std::cmp::Reverse(s.created_at));

                let mut versions = Vec::new();
                for snapshot in &ready_snaps {
                    match target_for_query.kind {
                        HistoryTargetKind::Directory => {
                            match client.list_personal_files(
                                snapshot.id.clone(),
                                target_for_query.relative_path.clone(),
                            ) {
                                Ok(_) => versions.push(TargetVersion {
                                    snapshot: snapshot.clone(),
                                    entry: None,
                                }),
                                Err(error) if history_query_failed(&error) => return Err(error),
                                Err(_) => {}
                            }
                        }
                        HistoryTargetKind::File => {
                            let (parent, name) = split_file_target(&target_for_query.relative_path);
                            let entry = match client
                                .list_personal_files(snapshot.id.clone(), parent.to_string())
                            {
                                Ok(entries) => entries
                                    .into_iter()
                                    .find(|entry| entry.name == name && entry.kind != "directory"),
                                Err(error) if history_query_failed(&error) => return Err(error),
                                Err(_) => None,
                            };
                            if let Some(entry) = entry {
                                versions.push(TargetVersion {
                                    snapshot: snapshot.clone(),
                                    entry: Some(entry),
                                });
                            }
                        }
                    }
                }
                Ok((versions, ready_snaps, status.personal_issues.len()))
            },
        )
        .await
        .map_err(|_| anyhow::anyhow!("The file-history query stopped unexpectedly"))
        .and_then(|res| res);

        if st.load_generation.get() != request_generation {
            return;
        }
        let Some(window) = st.window() else {
            return;
        };
        match result {
            Ok((versions, ready_snaps, issue_count)) => {
                *st.all_ready_snapshots.borrow_mut() = ready_snaps;
                apply_versions(&st, versions, issue_count);
            }
            Err(error) => {
                st.list_stack.set_visible_child_name("empty");
                error_dialog(
                    &window,
                    &tr("Personal History Unavailable"),
                    &error.to_string(),
                );
            }
        }
    });
}

fn apply_versions(state: &TimelineState, versions: Vec<TargetVersion>, issue_count: usize) {
    if issue_count > 0 {
        state.issue_banner.set_title(&trf(
            "Some snapshots could not be loaded ({0} damaged metadata entries were ignored)",
            &[&issue_count.to_string()],
        ));
        state.issue_banner.set_revealed(true);
    } else {
        state.issue_banner.set_revealed(false);
    }

    *state.all_versions.borrow_mut() = versions;
    rebuild_timeline_list(state);
}

fn rebuild_timeline_list(state: &TimelineState) {
    let all = state.all_versions.borrow().clone();
    let total_count = all.len();
    let live_meta = state.live_meta.borrow().clone();

    state.syncing_selection.set(true);
    clear_list(&state.list);
    state.displayed_rows.borrow_mut().clear();

    if total_count == 0 {
        state.count_label.set_visible(false);
        state.show_unchanged_box.set_visible(false);
        if let Some(seg) = &state.dedup_segment {
            seg.set_visible(false);
        }
        state.list_stack.set_visible_child_name("empty");
        state.syncing_selection.set(false);
        inspect_row_item(state, None);
        return;
    }

    let is_file = state.target.kind == HistoryTargetKind::File;
    let deduped = if is_file {
        deduplicate_consecutive(all.clone(), |v| {
            v.entry.as_ref().map(|e| (e.size, e.modified_unix_seconds))
        })
    } else {
        all.iter()
            .cloned()
            .map(|v| crate::ui::history::compare::DeduplicatedItem {
                item: v,
                captured_in_snapshots: 1,
            })
            .collect()
    };
    let changed_count = deduped.len();
    let hidden_count = total_count.saturating_sub(changed_count);

    if let (Some(seg), Some(changed_btn), Some(all_btn)) = (
        &state.dedup_segment,
        &state.dedup_changed_btn,
        &state.dedup_all_btn,
    ) {
        seg.set_visible(true);
        changed_btn.set_label(&trf("Changed Versions ({0})", &[&changed_count.to_string()]));
        all_btn.set_label(&trf("All Snapshots ({0})", &[&total_count.to_string()]));
    }

    let show_all = !is_file || state.show_all_snapshots.get();
    if is_file && !show_all && hidden_count > 0 {
        state.count_label.set_text(&trf(
            "{0} unchanged hidden",
            &[&hidden_count.to_string()],
        ));
        state.show_unchanged_btn.set_label(&trf(
            "Show {0} unchanged snapshots",
            &[&hidden_count.to_string()],
        ));
        state.show_unchanged_box.set_visible(true);
    } else {
        state
            .count_label
            .set_text(&trf("{0} snapshots", &[&total_count.to_string()]));
        state.show_unchanged_box.set_visible(false);
    }
    state.count_label.set_visible(true);

    let mut rows: Vec<TimelineRowItem> = Vec::new();
    let mut initial_select_index: i32 = 0;

    if is_file && let Some(live) = live_meta.clone() {
        rows.push(TimelineRowItem::LiveDisk(live));
        initial_select_index = 1; // Select newest snapshot by default so Restore / Diff are ready!
    }

    if show_all {
        for v in all {
            rows.push(TimelineRowItem::Snapshot {
                version: v,
                captured_in_snapshots: 1,
            });
        }
    } else {
        for item in deduped {
            rows.push(TimelineRowItem::Snapshot {
                version: item.item,
                captured_in_snapshots: item.captured_in_snapshots,
            });
        }
    }

    // Preserve previous selection if it is still visible in the rebuilt list.
    let prev_snap_id = state.selected_snapshot_version().map(|v| v.snapshot.id);
    if let Some(prev_id) = prev_snap_id
        && let Some(pos) = rows.iter().position(|r| match r {
            TimelineRowItem::Snapshot { version, .. } => version.snapshot.id == prev_id,
            TimelineRowItem::LiveDisk(_) => false,
        })
        && let Ok(i) = i32::try_from(pos)
    {
        initial_select_index = i;
    }

    let replaced_id = state.replaced_snapshot_id.borrow().clone();
    for item in &rows {
        let row = build_timeline_row(item, live_meta.as_ref(), replaced_id.as_deref());
        state.list.append(&row);
    }
    *state.displayed_rows.borrow_mut() = rows.clone();
    state.list_stack.set_visible_child_name("content");

    if let Some(target_row) = state.list.row_at_index(initial_select_index) {
        state.list.select_row(Some(&target_row));
        let chosen = usize::try_from(initial_select_index)
            .ok()
            .and_then(|idx| rows.get(idx).cloned());
        state.syncing_selection.set(false);
        inspect_row_item(state, chosen);
    } else {
        state.syncing_selection.set(false);
        inspect_row_item(state, None);
    }
}

fn build_timeline_row(
    item: &TimelineRowItem,
    live_meta: Option<&LiveFileMeta>,
    replaced_snapshot_id: Option<&str>,
) -> gtk::ListBoxRow {
    let row = gtk::ListBoxRow::new();
    row.add_css_class("bsm-file-row");

    let vbox = gtk::Box::new(gtk::Orientation::Vertical, 4);
    vbox.set_margin_top(8);
    vbox.set_margin_bottom(8);
    vbox.set_margin_start(10);
    vbox.set_margin_end(10);

    match item {
        TimelineRowItem::LiveDisk(live) => {
            let top = gtk::Box::new(gtk::Orientation::Horizontal, 8);
            let dot = gtk::Box::new(gtk::Orientation::Horizontal, 0);
            dot.add_css_class("bsm-live-dot");
            dot.set_valign(gtk::Align::Center);
            let title = gtk::Label::new(Some(&tr("Current file on disk")));
            title.add_css_class("bsm-file-name");
            title.set_halign(gtk::Align::Start);
            title.set_hexpand(true);
            title.set_ellipsize(gtk::pango::EllipsizeMode::End);
            let pill = gtk::Label::new(Some(&tr("Live")));
            pill.add_css_class("bsm-pill");
            pill.add_css_class("bsm-badge-live");
            pill.set_valign(gtk::Align::Center);
            top.append(&dot);
            top.append(&title);
            top.append(&pill);
            vbox.append(&top);

            let sub_text = trf(
                "{0} · Modified {1}",
                &[
                    &format_human_size(live.size),
                    &format_timestamp(live.modified_unix_seconds),
                ],
            );
            let subtitle = gtk::Label::new(Some(&sub_text));
            subtitle.add_css_class("dim-label");
            subtitle.add_css_class("caption");
            subtitle.set_halign(gtk::Align::Start);
            subtitle.set_ellipsize(gtk::pango::EllipsizeMode::End);
            vbox.append(&subtitle);
        }
        TimelineRowItem::Snapshot {
            version,
            captured_in_snapshots,
        } => {
            let top = gtk::Box::new(gtk::Orientation::Horizontal, 8);
            let title = gtk::Label::new(Some(&version.snapshot.title));
            title.add_css_class("bsm-file-name");
            title.set_halign(gtk::Align::Start);
            title.set_hexpand(true);
            title.set_ellipsize(gtk::pango::EllipsizeMode::End);
            top.append(&title);

            if version.snapshot.pinned {
                let pin_icon = gtk::Image::from_icon_name("security-high-symbolic");
                pin_icon.set_pixel_size(14);
                pin_icon.add_css_class("dim-label");
                pin_icon.set_tooltip_text(Some(&tr("Protected snapshot")));
                top.append(&pin_icon);
            }

            if let (Some(entry), Some(live)) = (&version.entry, live_meta) {
                let is_just_replaced =
                    replaced_snapshot_id == Some(version.snapshot.id.as_str())
                        && entry.size == live.size;
                if (entry.size == live.size
                    && entry.modified_unix_seconds == live.modified_unix_seconds)
                    || is_just_replaced
                {
                    let same_pill = gtk::Label::new(Some(&tr("Same")));
                    same_pill.add_css_class("bsm-pill");
                    same_pill.add_css_class("bsm-badge-unchanged");
                    same_pill.set_valign(gtk::Align::Center);
                    top.append(&same_pill);
                } else {
                    let delta = (entry.size as i128 - live.size as i128)
                        .clamp(i64::MIN as i128, i64::MAX as i128)
                        as i64;
                    let pill_text = if delta != 0 {
                        format_signed_size_delta(delta)
                    } else {
                        tr("Changed")
                    };
                    let delta_pill = gtk::Label::new(Some(&pill_text));
                    delta_pill.add_css_class("bsm-pill");
                    delta_pill.add_css_class("bsm-badge-changed");
                    delta_pill.set_valign(gtk::Align::Center);
                    top.append(&delta_pill);
                }
            }
            vbox.append(&top);

            let created = version
                .snapshot
                .created_at
                .with_timezone(&chrono::Local)
                .format("%Y-%m-%d %H:%M")
                .to_string();
            let sub_text = if let Some(entry) = &version.entry {
                if *captured_in_snapshots > 1 {
                    trf(
                        "{0} · {1} · Captured in {2} snapshots",
                        &[
                            &format_human_size(entry.size),
                            &created,
                            &captured_in_snapshots.to_string(),
                        ],
                    )
                } else {
                    trf("{0} · {1}", &[&format_human_size(entry.size), &created])
                }
            } else {
                trf("Snapshot {0} · Folder", &[&created])
            };
            let subtitle = gtk::Label::new(Some(&sub_text));
            subtitle.add_css_class("dim-label");
            subtitle.add_css_class("caption");
            subtitle.set_halign(gtk::Align::Start);
            subtitle.set_ellipsize(gtk::pango::EllipsizeMode::End);
            vbox.append(&subtitle);
        }
    }

    row.set_child(Some(&vbox));
    row
}

fn inspect_row_item(state: &TimelineState, row_item: Option<TimelineRowItem>) {
    let generation = state.preview_generation.get().wrapping_add(1);
    state.preview_generation.set(generation);
    *state.selected.borrow_mut() = row_item.clone();
    *state.last_diff.borrow_mut() = None;
    state.diff_removed_pill.set_visible(false);
    state.diff_added_pill.set_visible(false);

    let Some(row_item) = row_item else {
        state.preview_stack.set_visible_child_name("empty");
        state.detail_title.set_text("");
        state.detail_size.set_text("");
        state.detail_modified.set_text("");
        state.detail_snapshot_time.set_text("");
        state.open_temp_btn.set_sensitive(false);
        state.browse_folder_btn.set_sensitive(false);
        state.save_as_btn.set_sensitive(false);
        state.replace_current_btn.set_sensitive(false);
        state.restore_copy_btn.set_sensitive(false);
        if let Some(diff_btn) = &state.diff_mode_btn {
            diff_btn.set_sensitive(false);
        }
        return;
    };

    match row_item {
        TimelineRowItem::LiveDisk(live) => {
            state.detail_title.set_text(&tr("Current file on disk"));
            state.detail_size.set_text(&format_size_with_exact(live.size));
            state.detail_modified.set_visible(true);
            state.detail_modified.set_text(&trf(
                "Modified {0}",
                &[&format_timestamp(live.modified_unix_seconds)],
            ));
            state.detail_snapshot_time.set_text(&tr("Live"));
            state.open_temp_btn.set_sensitive(false);
            state.browse_folder_btn.set_sensitive(false);
            state.save_as_btn.set_sensitive(false);
            state.replace_current_btn.set_sensitive(false);
            state.restore_copy_btn.set_sensitive(false);
            if let (Some(prev_btn), Some(diff_btn)) = (&state.preview_mode_btn, &state.diff_mode_btn)
            {
                diff_btn.set_sensitive(false);
                if state.view_mode.get() == TimelineViewMode::DiffVsCurrent {
                    state.view_mode.set(TimelineViewMode::Preview);
                    state.syncing_view_toggles.set(true);
                    prev_btn.set_active(true);
                    state.syncing_view_toggles.set(false);
                }
            }
            load_live_disk_preview(state, generation, &live);
        }
        TimelineRowItem::Snapshot {
            version,
            captured_in_snapshots,
        } => {
            inspect_snapshot_version(state, generation, version, captured_in_snapshots);
        }
    }
}

fn load_live_disk_preview(state: &TimelineState, generation: u64, live: &LiveFileMeta) {
    let Some(path) = state.live_disk_path() else {
        state.preview_stack.set_visible_child_name("empty");
        return;
    };
    let (_, name) = split_file_target(&state.target.relative_path);
    let name_owned = name.to_string();
    let size = live.size;
    let fake_entry = PersonalDirectoryEntry {
        name: name_owned.clone(),
        kind: "file".into(),
        size,
        modified_unix_seconds: live.modified_unix_seconds,
    };
    let icon_name = entry_icon_name(&fake_entry);
    let badge_hint = entry_type_badge(&fake_entry);

    if state
        .all_versions
        .borrow()
        .first()
        .is_some_and(|v| v.snapshot.id.starts_with(SMOKE_SNAPSHOT_PREFIX))
    {
        state.unsupported_icon.set_icon_name(Some(icon_name));
        state
            .unsupported_label
            .set_text(&tr("Live preview loads directly from the current file on disk."));
        state.preview_stack.set_visible_child_name("unsupported");
        return;
    }

    state.preview_stack.set_visible_child_name("loading");
    let st = state.clone();
    glib::spawn_future_local(async move {
        let loaded = gio::spawn_blocking(move || -> anyhow::Result<PreviewContent> {
            use std::os::unix::fs::OpenOptionsExt;
            let mut file = std::fs::OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW | libc::O_NONBLOCK)
                .open(&path)?;
            let meta = file.metadata()?;
            anyhow::ensure!(meta.is_file(), "Not a regular file");
            load_preview_from_reader(&name_owned, size, &mut file)
        })
        .await
        .map_err(|_| anyhow::anyhow!("Preview worker stopped unexpectedly"))
        .and_then(|res| res);

        if st.preview_generation.get() != generation {
            return;
        }
        apply_right_pane_result(
            &st,
            loaded.map(LoadedRightPane::Preview),
            icon_name,
            &badge_hint,
        );
    });
}

fn inspect_snapshot_version(
    state: &TimelineState,
    generation: u64,
    version: TargetVersion,
    captured_in_snapshots: usize,
) {
    let created = version
        .snapshot
        .created_at
        .with_timezone(&chrono::Local)
        .format("%Y-%m-%d %H:%M")
        .to_string();
    state.detail_title.set_text(&version.snapshot.title);
    let captured_text = if captured_in_snapshots > 1 {
        trf(
            "Captured {0} · {1} snapshots",
            &[&created, &captured_in_snapshots.to_string()],
        )
    } else {
        trf("Captured {0}", &[&created])
    };
    state.detail_snapshot_time.set_text(&captured_text);
    state.browse_folder_btn.set_sensitive(true);
    let can_act = !state.restoring.get();
    state.save_as_btn.set_sensitive(can_act);
    state.restore_copy_btn.set_sensitive(can_act);

    let Some(entry) = version.entry else {
        state.detail_size.set_text(&tr("Folder"));
        state.detail_modified.set_text("");
        state.detail_modified.set_visible(false);
        state.open_temp_btn.set_sensitive(false);
        state.replace_current_btn.set_sensitive(false);
        state
            .unsupported_icon
            .set_icon_name(Some("folder-symbolic"));
        state.unsupported_label.set_text(&tr(
            "Open this snapshot in File Time Machine to browse, search, preview, and restore files from this folder.",
        ));
        state.preview_stack.set_visible_child_name("unsupported");
        return;
    };

    let live_exists_regular = state
        .live_meta
        .borrow()
        .as_ref()
        .is_some_and(|m| !m.is_symlink);
    state.open_temp_btn.set_sensitive(true);
    state
        .replace_current_btn
        .set_sensitive(can_act && live_exists_regular);
    if let Some(diff_btn) = &state.diff_mode_btn {
        diff_btn.set_sensitive(true);
    }
    state.detail_modified.set_visible(true);
    state
        .detail_size
        .set_text(&format_size_with_exact(entry.size));
    state.detail_modified.set_text(&trf(
        "Modified {0}",
        &[&format_timestamp(entry.modified_unix_seconds)],
    ));

    let view_mode = state.view_mode.get();
    let icon_name = entry_icon_name(&entry);
    let badge_hint = entry_type_badge(&entry);

    // Smoke-test synthetic ID populates deterministic sample preview / diff without D-Bus.
    if version.snapshot.id.starts_with(SMOKE_SNAPSHOT_PREFIX) {
        if view_mode == TimelineViewMode::DiffVsCurrent {
            let sample_old = "# Recovery Transport Design\nAll historical file reads cross D-Bus as read-only file descriptors.\nThe helper resolves every path with openat2(RESOLVE_BENEATH).\nRecovery writes one file at a time via a modal save dialog.\nPreviews are not supported inside the snapshot browser.\n";
            let sample_new = "# Recovery Transport Design\nAll historical file reads cross D-Bus as read-only file descriptors.\nThe helper resolves every path with openat2(RESOLVE_BENEATH).\nBatch recovery streams selected files with inline cancellation.\nImage and UTF-8 text previews decode directly from the read-only FD.\nCompleted restores highlight output items in Nautilus via ShowItems.\n";
            apply_right_pane_result(
                state,
                Ok(LoadedRightPane::TextDiff(compute_text_diff(
                    sample_old, sample_new,
                ))),
                icon_name,
                &badge_hint,
            );
        } else {
            state.unsupported_icon.set_icon_name(Some(icon_name));
            state
                .unsupported_label
                .set_text(&tr("Live preview loads directly from the read-only snapshot."));
            state.preview_stack.set_visible_child_name("unsupported");
        }
        return;
    }

    state.preview_stack.set_visible_child_name("loading");

    let snapshot_id = version.snapshot.id.clone();
    let rel = state.target.relative_path.clone();
    let name = entry.name.clone();
    let size = entry.size;
    let live_path = state.live_disk_path();
    let live_size = state.live_meta.borrow().as_ref().map(|m| m.size).unwrap_or(0);
    let st = state.clone();

    glib::spawn_future_local(async move {
        let loaded = gio::spawn_blocking(move || -> anyhow::Result<LoadedRightPane> {
            let client = SnapshotsManagerHelperClient::new()?;
            let mut file = client.export_personal_file(snapshot_id, rel)?;
            match view_mode {
                TimelineViewMode::Preview => {
                    let preview = load_preview_from_reader(&name, size, &mut file)?;
                    Ok(LoadedRightPane::Preview(preview))
                }
                TimelineViewMode::DiffVsCurrent => {
                    let Some(live_path) = live_path else {
                        return Ok(LoadedRightPane::MissingLiveOnDisk);
                    };
                    if !live_path.exists() {
                        return Ok(LoadedRightPane::MissingLiveOnDisk);
                    }
                    if is_previewable_image(&name) {
                        match load_preview_from_reader(&name, size, &mut file)? {
                            PreviewContent::Image { bytes } => {
                                let live_bytes = load_local_image_bytes(&live_path);
                                Ok(LoadedRightPane::ImageCompare {
                                    snap_bytes: bytes,
                                    live_bytes,
                                    snap_size: size,
                                    live_size,
                                })
                            }
                            PreviewContent::TooLarge { limit_bytes } => {
                                Ok(LoadedRightPane::ImageTooLarge { limit_bytes })
                            }
                            _ => Ok(LoadedRightPane::TextDiff(DiffOutcome::Binary)),
                        }
                    } else {
                        let Some(snap_bytes) = read_bounded_for_diff(&mut file)? else {
                            return Ok(LoadedRightPane::TextDiff(DiffOutcome::TooLarge {
                                limit_bytes: crate::ui::history::diff::MAX_DIFF_BYTES,
                                limit_lines: crate::ui::history::diff::MAX_DIFF_LINES,
                            }));
                        };
                        let Some(live_bytes) = read_local_file_for_diff(&live_path)? else {
                            return Ok(LoadedRightPane::TextDiff(DiffOutcome::TooLarge {
                                limit_bytes: crate::ui::history::diff::MAX_DIFF_BYTES,
                                limit_lines: crate::ui::history::diff::MAX_DIFF_LINES,
                            }));
                        };
                        Ok(LoadedRightPane::TextDiff(compute_bytes_diff(
                            &snap_bytes,
                            &live_bytes,
                        )))
                    }
                }
            }
        })
        .await
        .map_err(|_| anyhow::anyhow!("Preview worker stopped unexpectedly"))
        .and_then(|res| res);

        if st.preview_generation.get() != generation {
            return;
        }
        apply_right_pane_result(&st, loaded, icon_name, &badge_hint);
    });
}

fn apply_right_pane_result(
    state: &TimelineState,
    loaded: anyhow::Result<LoadedRightPane>,
    icon_name: &str,
    badge_hint: &str,
) {
    state.diff_removed_pill.set_visible(false);
    state.diff_added_pill.set_visible(false);
    *state.last_diff.borrow_mut() = None;

    match loaded {
        Ok(LoadedRightPane::Preview(PreviewContent::Image { bytes })) => {
            let gbytes = glib::Bytes::from_owned(bytes);
            match gdk::Texture::from_bytes(&gbytes) {
                Ok(texture) => {
                    let dims = format!(
                        "\u{2066}{} × {}\u{2069} · {}",
                        texture.width(),
                        texture.height(),
                        badge_hint
                    );
                    state.picture.set_paintable(Some(&texture));
                    state.image_dims.set_text(&dims);
                    state.preview_stack.set_visible_child_name("image");
                }
                Err(_) => {
                    state.unsupported_icon.set_icon_name(Some(icon_name));
                    state.unsupported_label.set_text(&tr(
                        "This image could not be previewed. Use Open Temporary Copy to view it.",
                    ));
                    state.preview_stack.set_visible_child_name("unsupported");
                }
            }
        }
        Ok(LoadedRightPane::Preview(PreviewContent::Text { text, truncated })) => {
            state.text_view.buffer().set_text(&text);
            state.text_truncated.set_visible(truncated);
            state.preview_stack.set_visible_child_name("text");
        }
        Ok(LoadedRightPane::Preview(PreviewContent::TooLarge { limit_bytes }))
        | Ok(LoadedRightPane::ImageTooLarge { limit_bytes }) => {
            state.unsupported_icon.set_icon_name(Some(icon_name));
            state.unsupported_label.set_text(&trf(
                "This image is larger than {0}. Use Open Temporary Copy to view it.",
                &[&format_human_size(limit_bytes)],
            ));
            state.preview_stack.set_visible_child_name("unsupported");
        }
        Ok(LoadedRightPane::Preview(PreviewContent::Unsupported)) => {
            state.unsupported_icon.set_icon_name(Some(icon_name));
            state.unsupported_label.set_text(&tr(
                "Inline preview is unavailable for this file type. Use Open Temporary Copy to open it safely.",
            ));
            state.preview_stack.set_visible_child_name("unsupported");
        }
        Ok(LoadedRightPane::ImageCompare {
            snap_bytes,
            live_bytes,
            snap_size,
            live_size,
        }) => {
            let snap_tex = gdk::Texture::from_bytes(&glib::Bytes::from_owned(snap_bytes)).ok();
            let live_tex = live_bytes
                .map(glib::Bytes::from_owned)
                .and_then(|b| gdk::Texture::from_bytes(&b).ok());
            if let (Some(stex), Some(ltex)) = (snap_tex, live_tex) {
                let snap_dims = format!("\u{2066}{} × {}\u{2069}", stex.width(), stex.height());
                state.compare_snap_picture.set_paintable(Some(&stex));
                state.compare_snap_caption.set_text(&trf(
                    "Snapshot · {0} · {1}",
                    &[&snap_dims, &format_human_size(snap_size)],
                ));
                let live_dims = format!("\u{2066}{} × {}\u{2069}", ltex.width(), ltex.height());
                state.compare_live_picture.set_paintable(Some(&ltex));
                state.compare_live_caption.set_text(&trf(
                    "Current on disk · {0} · {1}",
                    &[&live_dims, &format_human_size(live_size)],
                ));
                state.preview_stack.set_visible_child_name("image-compare");
            } else {
                state.unsupported_icon.set_icon_name(Some(icon_name));
                state.unsupported_label.set_text(&tr(
                    "Could not decode both images for side-by-side comparison. Use Open Temporary Copy to compare them externally.",
                ));
                state.preview_stack.set_visible_child_name("unsupported");
            }
        }
        Ok(LoadedRightPane::TextDiff(DiffOutcome::Diff(diff))) => {
            if diff.is_identical() {
                state
                    .unsupported_icon
                    .set_icon_name(Some("object-select-symbolic"));
                state.unsupported_label.set_text(&tr(
                    "No differences — this snapshot version is identical to your current file on disk.",
                ));
                state.preview_stack.set_visible_child_name("unsupported");
            } else {
                let is_dark = adw::StyleManager::default().is_dark();
                render_diff_to_buffer(&state.diff_view.buffer(), &diff, is_dark);
                if diff.removed_lines > 0 {
                    let count = format!("\u{2066}-{}\u{2069}", diff.removed_lines);
                    state
                        .diff_removed_pill
                        .set_text(&trf("{0} lines", &[&count]));
                    state.diff_removed_pill.set_visible(true);
                }
                if diff.added_lines > 0 {
                    let count = format!("\u{2066}+{}\u{2069}", diff.added_lines);
                    state
                        .diff_added_pill
                        .set_text(&trf("{0} lines", &[&count]));
                    state.diff_added_pill.set_visible(true);
                }
                *state.last_diff.borrow_mut() = Some(diff);
                state.preview_stack.set_visible_child_name("diff");
            }
        }
        Ok(LoadedRightPane::TextDiff(DiffOutcome::Binary)) => {
            state.unsupported_icon.set_icon_name(Some(icon_name));
            state.unsupported_label.set_text(&tr(
                "Line-by-line diff is unavailable for binary files. Use Open Temporary Copy to compare them externally.",
            ));
            state.preview_stack.set_visible_child_name("unsupported");
        }
        Ok(LoadedRightPane::TextDiff(DiffOutcome::TooLarge {
            limit_bytes,
            limit_lines,
        })) => {
            state.unsupported_icon.set_icon_name(Some(icon_name));
            state.unsupported_label.set_text(&trf(
                "This file exceeds the inline diff limit ({0} or {1} lines). Use Open Temporary Copy to inspect it.",
                &[
                    &format_human_size(limit_bytes as u64),
                    &limit_lines.to_string(),
                ],
            ));
            state.preview_stack.set_visible_child_name("unsupported");
        }
        Ok(LoadedRightPane::MissingLiveOnDisk) => {
            state
                .unsupported_icon
                .set_icon_name(Some("user-trash-symbolic"));
            state.unsupported_label.set_text(&tr(
                "This file is no longer on disk. Use Restore as Copy to bring it back under its original name.",
            ));
            state.preview_stack.set_visible_child_name("unsupported");
        }
        Err(_) => {
            state.unsupported_icon.set_icon_name(Some(icon_name));
            state
                .unsupported_label
                .set_text(&tr("Could not load preview from the snapshot."));
            state.preview_stack.set_visible_child_name("unsupported");
        }
    }
}

fn open_selected_in_browser(state: &TimelineState) {
    let Some(window) = state.window() else {
        return;
    };
    let Some(version) = state.selected_snapshot_version() else {
        return;
    };
    let (initial_path, highlighted) = match state.target.kind {
        HistoryTargetKind::File => {
            let (parent, name) = split_file_target(&state.target.relative_path);
            (parent.to_string(), Some(name.to_string()))
        }
        HistoryTargetKind::Directory => (state.target.relative_path.clone(), None),
    };
    let snaps = state.all_ready_snapshots.borrow().clone();
    browser::show_browser_with_snapshots(
        &window,
        BrowserScope::Home,
        &version.snapshot.id,
        &version.snapshot.title,
        &initial_path,
        highlighted,
        snaps,
    );
}

fn open_selected_temp_copy(state: &TimelineState) {
    let Some(version) = state.selected_snapshot_version() else {
        return;
    };
    let Some(entry) = version.entry else {
        return;
    };
    let snapshot_id = version.snapshot.id;
    let rel = state.target.relative_path.clone();
    let name = entry.name;
    let guard = Arc::clone(&state.temp_preview);
    let st = state.clone();

    state.open_temp_btn.set_sensitive(false);
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(move || -> anyhow::Result<PathBuf> {
            let client = SnapshotsManagerHelperClient::new()?;
            let mut file = client.export_personal_file(snapshot_id, rel)?;
            guard.write_readonly_copy(&name, &mut file)
        })
        .await
        .map_err(|_| anyhow::anyhow!("Temporary copy export stopped unexpectedly"))
        .and_then(|res| res);

        st.open_temp_btn.set_sensitive(true);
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

fn run_timeline_restore(
    state: &TimelineState,
    snapshot_id: String,
    item: RestoreItem,
    target: RestoreTarget,
    refresh_live_after: bool,
) {
    let cancel = Arc::new(AtomicBool::new(false));
    *state.active_cancel.borrow_mut() = Some(Arc::clone(&cancel));
    state.restoring.set(true);
    state.last_restored_paths.borrow_mut().clear();

    state.stop_btn.set_visible(true);
    state.save_as_btn.set_visible(false);
    state.replace_current_btn.set_visible(false);
    state.restore_copy_btn.set_visible(false);
    state.progress_bar.set_fraction(0.2);
    state.progress_label.set_text(&tr("Recovering files…"));
    state.footer_stack.set_visible_child_name("progress");

    let (tx, rx) = mpsc::channel::<TimelineRestoreEvent>();
    let snapshot_id_for_done = snapshot_id.clone();
    std::thread::Builder::new()
        .name("btrfs-snapshots-timeline-restore".into())
        .spawn(move || {
            let tx_progress = tx.clone();
            let outcome = execute_batch_restore(
                BrowserScope::Home,
                &snapshot_id,
                &[item],
                &target,
                cancel,
                move |progress| {
                    let _ = tx_progress.send(TimelineRestoreEvent::Progress(progress));
                },
            );
            let _ = tx.send(TimelineRestoreEvent::Finished(outcome));
        })
        .ok();

    let st = state.clone();
    glib::timeout_add_local(Duration::from_millis(50), move || {
        if st.window().is_none() {
            return glib::ControlFlow::Break;
        }
        loop {
            match rx.try_recv() {
                Ok(TimelineRestoreEvent::Progress(progress)) => {
                    let frac = if progress.total > 0 {
                        ((progress.completed as f64 + 0.5) / progress.total as f64).clamp(0.0, 1.0)
                    } else {
                        0.5
                    };
                    st.progress_bar.set_fraction(frac);
                }
                Ok(TimelineRestoreEvent::Finished(outcome)) => {
                    st.restoring.set(false);
                    *st.active_cancel.borrow_mut() = None;
                    *st.last_restored_paths.borrow_mut() = outcome.restored_paths.clone();
                    let saved = outcome.restored_paths.len();
                    st.stop_btn.set_visible(false);
                    st.save_as_btn.set_visible(true);
                    st.replace_current_btn
                        .set_visible(st.target.kind == HistoryTargetKind::File);
                    st.restore_copy_btn.set_visible(true);

                    if outcome.cancelled {
                        st.error_label.set_text(&tr("Recovery cancelled."));
                        st.error_open_btn.set_visible(false);
                        st.footer_stack.set_visible_child_name("error");
                    } else if let Some(error) = outcome.error {
                        st.error_label
                            .set_text(&trf("Recovery failed: {0}", &[&error]));
                        st.error_open_btn.set_visible(false);
                        st.footer_stack.set_visible_child_name("error");
                    } else {
                        if refresh_live_after && saved > 0 {
                            if st.target.kind == HistoryTargetKind::File {
                                *st.live_meta.borrow_mut() =
                                    st.live_disk_path().as_deref().and_then(read_live_file_meta);
                                *st.replaced_snapshot_id.borrow_mut() =
                                    Some(snapshot_id_for_done.clone());
                            }
                            rebuild_timeline_list(&st);
                            st.done_label.set_text(&tr("Current file replaced safely."));
                        } else {
                            st.done_label.set_text(&trf(
                                "Restored {0} item(s) safely.",
                                &[&saved.to_string()],
                            ));
                        }
                        st.done_open_btn.set_visible(saved > 0);
                        st.footer_stack.set_visible_child_name("done");
                    }
                    let has_snap = st.selected_snapshot_version().is_some();
                    let live_ok = st
                        .live_meta
                        .borrow()
                        .as_ref()
                        .is_some_and(|m| !m.is_symlink);
                    st.save_as_btn.set_sensitive(has_snap);
                    st.replace_current_btn.set_sensitive(has_snap && live_ok);
                    st.restore_copy_btn.set_sensitive(has_snap);
                    return glib::ControlFlow::Break;
                }
                Err(mpsc::TryRecvError::Empty) => return glib::ControlFlow::Continue,
                Err(mpsc::TryRecvError::Disconnected) => {
                    st.restoring.set(false);
                    *st.active_cancel.borrow_mut() = None;
                    st.stop_btn.set_visible(false);
                    st.save_as_btn.set_visible(true);
                    st.replace_current_btn
                        .set_visible(st.target.kind == HistoryTargetKind::File);
                    st.restore_copy_btn.set_visible(true);
                    st.error_label
                        .set_text(&tr("The file recovery stopped unexpectedly."));
                    st.error_open_btn.set_visible(false);
                    st.footer_stack.set_visible_child_name("error");
                    return glib::ControlFlow::Break;
                }
            }
        }
    });
}
