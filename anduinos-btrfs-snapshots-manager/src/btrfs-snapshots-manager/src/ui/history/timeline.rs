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
use crate::ui::history::model::{
    display_relative_path, entry_icon_name, entry_type_badge, format_human_size,
    format_size_with_exact, format_timestamp, history_query_failed, split_file_target,
};
use crate::ui::history::preview::{PreviewContent, TempPreviewGuard, load_preview_from_reader};
use crate::ui::history::restore::{
    RestoreItem, RestoreOutcome, RestoreProgress, RestoreTarget, execute_batch_restore,
    reveal_in_file_manager,
};
use crate::ui::history::{BrowserScope, clear_list, error_dialog};

const TIMELINE_DEFAULT_WIDTH: i32 = 1100;
const TIMELINE_DEFAULT_HEIGHT: i32 = 700;

#[derive(Clone)]
struct TargetVersion {
    snapshot: PersonalSnapshot,
    entry: Option<PersonalDirectoryEntry>,
}

enum TimelineRestoreEvent {
    Progress(RestoreProgress),
    Finished(RestoreOutcome),
}

#[derive(Clone)]
struct TimelineState {
    window: glib::WeakRef<adw::Window>,
    target: HistoryTarget,
    versions: Rc<RefCell<Vec<TargetVersion>>>,
    selected: Rc<RefCell<Option<TargetVersion>>>,
    load_generation: Rc<Cell<u64>>,
    preview_generation: Rc<Cell<u64>>,
    syncing_selection: Rc<Cell<bool>>,
    last_destination: Rc<RefCell<Option<PathBuf>>>,
    last_restored_paths: Rc<RefCell<Vec<PathBuf>>>,
    active_cancel: Rc<RefCell<Option<Arc<AtomicBool>>>>,
    restoring: Rc<Cell<bool>>,
    temp_preview: Arc<TempPreviewGuard>,
    list_stack: gtk::Stack,
    list: gtk::ListBox,
    count_label: gtk::Label,
    issue_banner: adw::Banner,
    preview_stack: gtk::Stack,
    picture: gtk::Picture,
    image_dims: gtk::Label,
    text_view: gtk::TextView,
    text_truncated: gtk::Label,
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
    restore_copy_btn: gtk::Button,
    stop_btn: gtk::Button,
}

impl TimelineState {
    fn window(&self) -> Option<adw::Window> {
        self.window.upgrade()
    }
}

/// Open the focused File/Folder History surface used by the Nautilus extension.
/// It is an application-owned top-level Glass Card v1.3 window, and all
/// historical reads go through SnapshotsManagerHelperClient.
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
    let sample = vec![
        TargetVersion {
            snapshot: PersonalSnapshot {
                id: "00000000-0000-0000-0000-000000000001".into(),
                kind: "automatic".into(),
                state: "ready".into(),
                created_at: chrono::Utc::now(),
                title: "Today 14:00 · Hourly Snapshot".into(),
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
    apply_versions(&state, sample, 0);
    window
}

fn build_timeline_window(app: &adw::Application, target: HistoryTarget) -> (adw::Window, TimelineState) {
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
    header.set_title_widget(Some(&adw::WindowTitle::new(&win_title, &display_path)));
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
    paned.set_position(380);

    // Left glass card: Version timeline list
    let left_card = gtk::Box::new(gtk::Orientation::Vertical, 0);
    left_card.add_css_class("bsm-card");
    left_card.set_width_request(310);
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
    paned.set_start_child(Some(&left_card));

    // Right glass card: Live Version Inspector & Preview
    let right_card = gtk::Box::new(gtk::Orientation::Vertical, 0);
    right_card.add_css_class("bsm-card");
    right_card.add_css_class("bsm-inspector");
    right_card.set_margin_start(8);
    right_card.set_vexpand(true);
    right_card.set_hexpand(true);

    let right_inner = gtk::Box::new(gtk::Orientation::Vertical, 12);
    right_inner.set_margin_top(16);
    right_inner.set_margin_bottom(16);
    right_inner.set_margin_start(16);
    right_inner.set_margin_end(16);
    right_inner.set_vexpand(true);

    let right_head = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let preview_kicker = gtk::Label::new(Some(&tr("Version Preview")));
    preview_kicker.add_css_class("caption-heading");
    preview_kicker.add_css_class("dim-label");
    preview_kicker.set_halign(gtk::Align::Start);
    preview_kicker.set_hexpand(true);
    let open_temp_btn = gtk::Button::with_label(&tr("Open Temporary Copy"));
    open_temp_btn.add_css_class("bsm-btn-secondary");
    open_temp_btn.set_visible(target.kind == HistoryTargetKind::File);
    open_temp_btn.set_sensitive(false);
    let browse_folder_btn = gtk::Button::with_label(&tr("Browse Folder at This Time"));
    browse_folder_btn.add_css_class("bsm-btn-secondary");
    browse_folder_btn.set_visible(target.kind == HistoryTargetKind::File);
    browse_folder_btn.set_sensitive(false);
    right_head.append(&preview_kicker);
    right_head.append(&open_temp_btn);
    right_head.append(&browse_folder_btn);
    right_inner.append(&right_head);

    let preview_well = gtk::Box::new(gtk::Orientation::Vertical, 0);
    preview_well.add_css_class("bsm-preview-well");
    preview_well.set_vexpand(true);

    let preview_stack = gtk::Stack::new();
    preview_stack.set_vexpand(true);
    preview_stack.set_hexpand(true);
    preview_stack.set_transition_type(gtk::StackTransitionType::Crossfade);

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

    let detail_title = gtk::Label::new(None);
    detail_title.add_css_class("heading");
    detail_title.set_halign(gtk::Align::Start);
    detail_title.set_ellipsize(gtk::pango::EllipsizeMode::End);
    right_inner.append(&detail_title);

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
    let hint_label = gtk::Label::new(Some(&tr(
        "Choose an earlier version to browse or recover. Your current files will not be changed automatically.",
    )));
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
    actions.append(&restore_copy_btn);
    actions.append(&stop_btn);
    footer.append(&actions);
    toolbar.add_bottom_bar(&footer);

    window.set_content(Some(&toolbar));

    let temp_preview = Arc::new(TempPreviewGuard::new());
    let state = TimelineState {
        window: window.downgrade(),
        target,
        versions: Rc::new(RefCell::new(Vec::new())),
        selected: Rc::new(RefCell::new(None)),
        load_generation: Rc::new(Cell::new(0)),
        preview_generation: Rc::new(Cell::new(0)),
        syncing_selection: Rc::new(Cell::new(false)),
        last_destination: Rc::new(RefCell::new(None)),
        last_restored_paths: Rc::new(RefCell::new(Vec::new())),
        active_cancel: Rc::new(RefCell::new(None)),
        restoring: Rc::new(Cell::new(false)),
        temp_preview: Arc::clone(&temp_preview),
        list_stack,
        list,
        count_label,
        issue_banner,
        preview_stack,
        picture,
        image_dims,
        text_view,
        text_truncated,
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
        restore_copy_btn,
        stop_btn,
    };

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

    let st = state.clone();
    state.list.connect_row_selected(move |_, row| {
        if st.syncing_selection.get() {
            return;
        }
        let chosen = row
            .and_then(|r| usize::try_from(r.index()).ok())
            .and_then(|idx| st.versions.borrow().get(idx).cloned());
        inspect_version(&st, chosen);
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

    let st = state.clone();
    state.save_as_btn.connect_clicked(move |_| {
        if st.restoring.get() {
            return;
        }
        let Some(version) = st.selected.borrow().clone() else {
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
                            },
                            RestoreTarget::ExplicitFilePath { destination: path },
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
                            },
                            RestoreTarget::ChosenDirectory {
                                destination_dir: path,
                                timestamp_tag: tag,
                            },
                        );
                    },
                );
            }
        }
    });

    let st = state.clone();
    state.restore_copy_btn.connect_clicked(move |_| {
        if st.restoring.get() {
            return;
        }
        if st.target.kind == HistoryTargetKind::Directory {
            open_selected_in_browser(&st);
            return;
        }
        let Some(version) = st.selected.borrow().clone() else {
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
        run_timeline_restore(
            &st,
            version.snapshot.id,
            RestoreItem {
                relative_path: st.target.relative_path.clone(),
                name: name.to_string(),
                is_directory: false,
            },
            RestoreTarget::OriginalHomeFolder {
                home_dir,
                timestamp_tag,
            },
        );
    });
}

fn load_target_versions(state: &TimelineState) {
    let request_generation = state.load_generation.get().wrapping_add(1);
    state.load_generation.set(request_generation);
    state.list_stack.set_visible_child_name("loading");
    clear_list(&state.list);
    state.versions.borrow_mut().clear();
    inspect_version(state, None);

    let target_for_query = state.target.clone();
    let st = state.clone();
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(move || -> anyhow::Result<(Vec<TargetVersion>, usize)> {
            let client = SnapshotsManagerHelperClient::new()?;
            let status = client.recovery_engine_status()?;
            let mut versions = Vec::new();
            for snapshot in status
                .personal_snapshots
                .into_iter()
                .filter(|snapshot| snapshot.state == "ready")
            {
                match target_for_query.kind {
                    HistoryTargetKind::Directory => {
                        match client.list_personal_files(
                            snapshot.id.clone(),
                            target_for_query.relative_path.clone(),
                        ) {
                            Ok(_) => versions.push(TargetVersion {
                                snapshot,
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
                                snapshot,
                                entry: Some(entry),
                            });
                        }
                    }
                }
            }
            versions.sort_by_key(|item| std::cmp::Reverse(item.snapshot.created_at));
            Ok((versions, status.personal_issues.len()))
        })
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
            Ok((versions, issue_count)) => apply_versions(&st, versions, issue_count),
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

    *state.versions.borrow_mut() = versions.clone();
    state.syncing_selection.set(true);
    clear_list(&state.list);

    if versions.is_empty() {
        state.count_label.set_visible(false);
        state.list_stack.set_visible_child_name("empty");
        state.syncing_selection.set(false);
        inspect_version(state, None);
        return;
    }

    state
        .count_label
        .set_text(&trf("{0} snapshots", &[&versions.len().to_string()]));
    state.count_label.set_visible(true);

    for version in &versions {
        let row = build_version_row(version);
        state.list.append(&row);
    }
    state.list_stack.set_visible_child_name("content");

    if let Some(first_row) = state.list.row_at_index(0) {
        state.list.select_row(Some(&first_row));
        state.syncing_selection.set(false);
        inspect_version(state, versions.into_iter().next());
    } else {
        state.syncing_selection.set(false);
        inspect_version(state, None);
    }
}

fn build_version_row(version: &TargetVersion) -> gtk::ListBoxRow {
    let row = gtk::ListBoxRow::new();
    row.add_css_class("bsm-file-row");

    let vbox = gtk::Box::new(gtk::Orientation::Vertical, 4);
    vbox.set_margin_top(8);
    vbox.set_margin_bottom(8);
    vbox.set_margin_start(10);
    vbox.set_margin_end(10);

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
    vbox.append(&top);

    let created = version
        .snapshot
        .created_at
        .with_timezone(&chrono::Local)
        .format("%Y-%m-%d %H:%M")
        .to_string();
    let sub_text = if let Some(entry) = &version.entry {
        trf("{0} · {1}", &[&format_human_size(entry.size), &created])
    } else {
        trf("Snapshot {0} · Folder", &[&created])
    };
    let subtitle = gtk::Label::new(Some(&sub_text));
    subtitle.add_css_class("dim-label");
    subtitle.add_css_class("caption");
    subtitle.set_halign(gtk::Align::Start);
    subtitle.set_ellipsize(gtk::pango::EllipsizeMode::End);
    vbox.append(&subtitle);

    row.set_child(Some(&vbox));
    row
}

fn inspect_version(state: &TimelineState, version: Option<TargetVersion>) {
    let generation = state.preview_generation.get().wrapping_add(1);
    state.preview_generation.set(generation);
    *state.selected.borrow_mut() = version.clone();

    let Some(version) = version else {
        state.preview_stack.set_visible_child_name("empty");
        state.detail_title.set_text("");
        state.detail_size.set_text("");
        state.detail_modified.set_text("");
        state.detail_snapshot_time.set_text("");
        state.open_temp_btn.set_sensitive(false);
        state.browse_folder_btn.set_sensitive(false);
        state.save_as_btn.set_sensitive(false);
        state.restore_copy_btn.set_sensitive(false);
        return;
    };

    let created = version
        .snapshot
        .created_at
        .with_timezone(&chrono::Local)
        .format("%Y-%m-%d %H:%M")
        .to_string();
    state.detail_title.set_text(&version.snapshot.title);
    state
        .detail_snapshot_time
        .set_text(&trf("Captured {0}", &[&created]));
    state.browse_folder_btn.set_sensitive(true);
    state.save_as_btn.set_sensitive(!state.restoring.get());
    state.restore_copy_btn.set_sensitive(!state.restoring.get());

    let Some(entry) = version.entry else {
        state.detail_size.set_text(&tr("Folder"));
        state.detail_modified.set_text("");
        state.detail_modified.set_visible(false);
        state.open_temp_btn.set_sensitive(false);
        state
            .unsupported_icon
            .set_icon_name(Some("folder-symbolic"));
        state.unsupported_label.set_text(&tr(
            "Open this snapshot in File Time Machine to browse, search, preview, and restore files from this folder.",
        ));
        state.preview_stack.set_visible_child_name("unsupported");
        return;
    };

    state.open_temp_btn.set_sensitive(true);
    state.detail_modified.set_visible(true);
    state
        .detail_size
        .set_text(&format_size_with_exact(entry.size));
    state.detail_modified.set_text(&trf(
        "Modified {0}",
        &[&format_timestamp(entry.modified_unix_seconds)],
    ));
    state.preview_stack.set_visible_child_name("loading");

    // Smoke-test synthetic ID skips blocking D-Bus export.
    if version.snapshot.id.starts_with("00000000-0000-0000-0000-") {
        state
            .unsupported_icon
            .set_icon_name(Some(entry_icon_name(&entry)));
        state
            .unsupported_label
            .set_text(&tr("Live preview loads directly from the read-only snapshot."));
        state.preview_stack.set_visible_child_name("unsupported");
        return;
    }

    let snapshot_id = version.snapshot.id.clone();
    let rel = state.target.relative_path.clone();
    let name = entry.name.clone();
    let size = entry.size;
    let icon_name = entry_icon_name(&entry);
    let badge_hint = entry_type_badge(&entry);
    let st = state.clone();

    glib::spawn_future_local(async move {
        let loaded = gio::spawn_blocking(move || -> anyhow::Result<PreviewContent> {
            let client = SnapshotsManagerHelperClient::new()?;
            let mut file = client.export_personal_file(snapshot_id, rel)?;
            load_preview_from_reader(&name, size, &mut file)
        })
        .await
        .map_err(|_| anyhow::anyhow!("Preview worker stopped unexpectedly"))
        .and_then(|res| res);

        if st.preview_generation.get() != generation {
            return;
        }
        match loaded {
            Ok(PreviewContent::Image { bytes }) => {
                let gbytes = glib::Bytes::from_owned(bytes);
                match gdk::Texture::from_bytes(&gbytes) {
                    Ok(texture) => {
                        let dims = format!(
                            "\u{2066}{} × {}\u{2069} · {}",
                            texture.width(),
                            texture.height(),
                            badge_hint
                        );
                        st.picture.set_paintable(Some(&texture));
                        st.image_dims.set_text(&dims);
                        st.preview_stack.set_visible_child_name("image");
                    }
                    Err(_) => {
                        st.unsupported_icon.set_icon_name(Some(icon_name));
                        st.unsupported_label.set_text(&tr(
                            "This image could not be previewed. Use Open Temporary Copy to view it.",
                        ));
                        st.preview_stack.set_visible_child_name("unsupported");
                    }
                }
            }
            Ok(PreviewContent::Text { text, truncated }) => {
                st.text_view.buffer().set_text(&text);
                st.text_truncated.set_visible(truncated);
                st.preview_stack.set_visible_child_name("text");
            }
            Ok(PreviewContent::TooLarge { limit_bytes }) => {
                st.unsupported_icon.set_icon_name(Some(icon_name));
                st.unsupported_label.set_text(&trf(
                    "This image is larger than {0}. Use Open Temporary Copy to view it.",
                    &[&format_human_size(limit_bytes)],
                ));
                st.preview_stack.set_visible_child_name("unsupported");
            }
            Ok(PreviewContent::Unsupported) => {
                st.unsupported_icon.set_icon_name(Some(icon_name));
                st.unsupported_label.set_text(&tr(
                    "Inline preview is unavailable for this file type. Use Open Temporary Copy to open it safely.",
                ));
                st.preview_stack.set_visible_child_name("unsupported");
            }
            Err(_) => {
                st.unsupported_icon.set_icon_name(Some(icon_name));
                st.unsupported_label
                    .set_text(&tr("Could not load preview from the snapshot."));
                st.preview_stack.set_visible_child_name("unsupported");
            }
        }
    });
}

fn open_selected_in_browser(state: &TimelineState) {
    let Some(window) = state.window() else {
        return;
    };
    let Some(version) = state.selected.borrow().clone() else {
        return;
    };
    let (initial_path, highlighted) = match state.target.kind {
        HistoryTargetKind::File => {
            let (parent, name) = split_file_target(&state.target.relative_path);
            (parent.to_string(), Some(name.to_string()))
        }
        HistoryTargetKind::Directory => (state.target.relative_path.clone(), None),
    };
    browser::show_browser(
        &window,
        BrowserScope::Home,
        &version.snapshot.id,
        &version.snapshot.title,
        &initial_path,
        highlighted,
    );
}

fn open_selected_temp_copy(state: &TimelineState) {
    let Some(version) = state.selected.borrow().clone() else {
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
) {
    let cancel = Arc::new(AtomicBool::new(false));
    *state.active_cancel.borrow_mut() = Some(Arc::clone(&cancel));
    state.restoring.set(true);
    state.last_restored_paths.borrow_mut().clear();

    state.stop_btn.set_visible(true);
    state.save_as_btn.set_visible(false);
    state.restore_copy_btn.set_visible(false);
    state.progress_bar.set_fraction(0.2);
    state.progress_label.set_text(&tr("Recovering files…"));
    state.footer_stack.set_visible_child_name("progress");

    let (tx, rx) = mpsc::channel::<TimelineRestoreEvent>();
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
                    st.restore_copy_btn.set_visible(true);
                    let has_sel = st.selected.borrow().is_some();
                    st.save_as_btn.set_sensitive(has_sel);
                    st.restore_copy_btn.set_sensitive(has_sel);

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
                        st.done_label.set_text(&trf(
                            "Restored {0} item(s) safely.",
                            &[&saved.to_string()],
                        ));
                        st.done_open_btn.set_visible(saved > 0);
                        st.footer_stack.set_visible_child_name("done");
                    }
                    return glib::ControlFlow::Break;
                }
                Err(mpsc::TryRecvError::Empty) => return glib::ControlFlow::Continue,
                Err(mpsc::TryRecvError::Disconnected) => {
                    st.restoring.set(false);
                    *st.active_cancel.borrow_mut() = None;
                    st.stop_btn.set_visible(false);
                    st.save_as_btn.set_visible(true);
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
