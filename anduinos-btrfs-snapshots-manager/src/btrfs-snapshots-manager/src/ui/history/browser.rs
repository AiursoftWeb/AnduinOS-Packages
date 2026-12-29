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

use crate::dbus_client::{PersonalDirectoryEntry, SnapshotsManagerHelperClient};
use crate::i18n::{tr, trf};
use crate::ui::glass;
use crate::ui::history::model::{
    FileCategory, breadcrumb_segments, entry_icon_name, entry_tint_css_class, entry_type_badge,
    filter_entries, format_human_size, format_size_with_exact, format_timestamp, join_relative,
    shorten_middle, sort_entries,
};
use crate::ui::history::preview::{PreviewContent, TempPreviewGuard, load_preview_from_reader};
use crate::ui::history::restore::{
    RestoreItem, RestoreOutcome, RestoreProgress, RestoreTarget, execute_batch_restore,
    reveal_in_file_manager,
};
use crate::ui::history::{BrowserScope, clear_list, error_dialog, export_file, list_files};

const BROWSER_DEFAULT_WIDTH: i32 = 1140;
const BROWSER_DEFAULT_HEIGHT: i32 = 740;
const INSPECTOR_MIN_WIDTH: i32 = 340;
const FILENAME_SHORTEN_MAX_CHARS: usize = 42;

enum RestoreEvent {
    Progress(RestoreProgress),
    Finished(RestoreOutcome),
}

#[derive(Clone)]
struct InspectorWidgets {
    badge: gtk::Label,
    preview_stack: gtk::Stack,
    picture: gtk::Picture,
    image_dimensions: gtk::Label,
    text_view: gtk::TextView,
    text_truncated_note: gtk::Label,
    unsupported_icon: gtk::Image,
    unsupported_label: gtk::Label,
    name_label: gtk::Label,
    meta_box: gtk::Box,
    size_value: gtk::Label,
    modified_value: gtk::Label,
    path_value: gtk::Label,
    open_button: gtk::Button,
    preview_generation: Rc<Cell<u64>>,
}

#[derive(Clone)]
struct FooterWidgets {
    left_stack: gtk::Stack,
    progress_label: gtk::Label,
    progress_bar: gtk::ProgressBar,
    done_label: gtk::Label,
    done_open_btn: gtk::Button,
    error_label: gtk::Label,
    error_open_btn: gtk::Button,
    secondary_btn: gtk::Button,
    primary_btn: gtk::Button,
    stop_btn: gtk::Button,
}

#[derive(Clone)]
struct BrowserState {
    window: glib::WeakRef<adw::Window>,
    scope: BrowserScope,
    snapshot_id: String,
    current_path: Rc<RefCell<String>>,
    all_entries: Rc<RefCell<Vec<PersonalDirectoryEntry>>>,
    visible_entries: Rc<RefCell<Vec<PersonalDirectoryEntry>>>,
    selected_names: Rc<RefCell<HashSet<String>>>,
    row_checks: Rc<RefCell<Vec<(String, gtk::CheckButton)>>>,
    highlighted_name: Rc<RefCell<Option<String>>>,
    inspected_entry: Rc<RefCell<Option<PersonalDirectoryEntry>>>,
    query: Rc<RefCell<String>>,
    category: Rc<Cell<FileCategory>>,
    syncing_select_all: Rc<Cell<bool>>,
    syncing_row_checks: Rc<Cell<bool>>,
    syncing_row_selection: Rc<Cell<bool>>,
    load_generation: Rc<Cell<u64>>,
    last_destination: Rc<RefCell<Option<PathBuf>>>,
    last_restored_paths: Rc<RefCell<Vec<PathBuf>>>,
    active_cancel: Rc<RefCell<Option<Arc<AtomicBool>>>>,
    restoring: Rc<Cell<bool>>,
    temp_preview: Arc<TempPreviewGuard>,
    up_button: gtk::Button,
    breadcrumbs_box: gtk::Box,
    search_entry: gtk::SearchEntry,
    category_dropdown: gtk::DropDown,
    select_all_check: gtk::CheckButton,
    summary_label: gtk::Label,
    list_stack: gtk::Stack,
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
}

pub fn show_browser(
    parent: &impl IsA<gtk::Window>,
    scope: BrowserScope,
    snapshot_id: &str,
    title: &str,
    initial_path: &str,
    highlighted_name: Option<String>,
) {
    let (window, state) = build_browser_window(Some(parent), scope, snapshot_id, title, initial_path);
    load_directory(&state, highlighted_name);
    window.present();
}

pub fn build_smoke_window(parent: &adw::ApplicationWindow) -> adw::Window {
    let (window, state) = build_browser_window(
        Some(parent),
        BrowserScope::Home,
        "00000000-0000-0000-0000-000000000001",
        "2026-12-29 14:00 · Hourly Snapshot",
        "Pictures/Kyoto-Trip",
    );
    let sample_entries = vec![
        PersonalDirectoryEntry {
            name: "RAW-Originals".into(),
            kind: "directory".into(),
            size: 0,
            modified_unix_seconds: 1_767_000_000,
        },
        PersonalDirectoryEntry {
            name: "autumn-mountain-peak-4k.png".into(),
            kind: "file".into(),
            size: 5_054_136,
            modified_unix_seconds: 1_767_010_000,
        },
        PersonalDirectoryEntry {
            name: "IMG_20261224_Kyoto_Temple_Sunset_HDR_0198.jpg".into(),
            kind: "file".into(),
            size: 3_420_012,
            modified_unix_seconds: 1_767_005_000,
        },
        PersonalDirectoryEntry {
            name: "itinerary-notes.md".into(),
            kind: "file".into(),
            size: 14_820,
            modified_unix_seconds: 1_766_990_000,
        },
    ];
    apply_loaded_entries(&state, sample_entries, Some("autumn-mountain-peak-4k.png"));
    window
}

fn build_browser_window(
    parent: Option<&impl IsA<gtk::Window>>,
    scope: BrowserScope,
    snapshot_id: &str,
    snapshot_title: &str,
    initial_path: &str,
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

    let toolbar = adw::ToolbarView::new();
    let header = adw::HeaderBar::new();
    header.set_title_widget(Some(&adw::WindowTitle::new(&browser_title, snapshot_title)));

    let up_button = gtk::Button::from_icon_name("go-up-symbolic");
    up_button.add_css_class("bsm-btn-secondary");
    up_button.set_tooltip_text(Some(&tr("Parent folder")));
    header.pack_start(&up_button);

    let refresh_button = gtk::Button::from_icon_name("view-refresh-symbolic");
    refresh_button.set_tooltip_text(Some(&tr("Refresh folder")));
    header.pack_end(&refresh_button);
    toolbar.add_top_bar(&header);

    // Sub-toolbar: breadcrumbs on start, search + category filter on end.
    let subbar = gtk::Box::new(gtk::Orientation::Horizontal, 12);
    subbar.set_margin_top(6);
    subbar.set_margin_bottom(8);
    subbar.set_margin_start(16);
    subbar.set_margin_end(16);

    let crumb_scroll = gtk::ScrolledWindow::new();
    crumb_scroll.set_hscrollbar_policy(gtk::PolicyType::Automatic);
    crumb_scroll.set_vscrollbar_policy(gtk::PolicyType::Never);
    crumb_scroll.set_hexpand(true);
    let breadcrumbs_box = gtk::Box::new(gtk::Orientation::Horizontal, 4);
    breadcrumbs_box.set_valign(gtk::Align::Center);
    crumb_scroll.set_child(Some(&breadcrumbs_box));
    subbar.append(&crumb_scroll);

    let filter_box = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    filter_box.set_valign(gtk::Align::Center);
    let search_entry = gtk::SearchEntry::new();
    search_entry.add_css_class("bsm-search");
    search_entry.set_placeholder_text(Some(&tr("Search in folder…")));
    search_entry.set_width_chars(22);

    let category_labels: Vec<String> = FileCategory::FILTER_CHOICES
        .iter()
        .map(|cat| cat.label())
        .collect();
    let category_refs: Vec<&str> = category_labels.iter().map(String::as_str).collect();
    let category_dropdown = gtk::DropDown::from_strings(&category_refs);
    category_dropdown.set_tooltip_text(Some(&tr("Filter by file type")));
    filter_box.append(&search_entry);
    filter_box.append(&category_dropdown);
    subbar.append(&filter_box);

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
    paned.set_position(740);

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
    list_header.append(&select_all_check);
    list_header.append(&summary_label);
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

    let no_matches_page = adw::StatusPage::new();
    no_matches_page.set_icon_name(Some("system-search-symbolic"));
    no_matches_page.set_title(&tr("No matching files"));
    no_matches_page.set_description(Some(&tr(
        "Try a different filename or clear the active type filter.",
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
    let (inspector_card, inspector) = build_inspector_panel(snapshot_title);
    inspector_card.set_margin_start(8);
    paned.set_end_child(Some(&inspector_card));

    let body = gtk::Box::new(gtk::Orientation::Vertical, 0);
    body.append(&subbar);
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
        snapshot_id: snapshot_id.to_string(),
        current_path: Rc::new(RefCell::new(initial_path.to_string())),
        all_entries: Rc::new(RefCell::new(Vec::new())),
        visible_entries: Rc::new(RefCell::new(Vec::new())),
        selected_names: Rc::new(RefCell::new(HashSet::new())),
        row_checks: Rc::new(RefCell::new(Vec::new())),
        highlighted_name: Rc::new(RefCell::new(None)),
        inspected_entry: Rc::new(RefCell::new(None)),
        query: Rc::new(RefCell::new(String::new())),
        category: Rc::new(Cell::new(FileCategory::All)),
        syncing_select_all: Rc::new(Cell::new(false)),
        syncing_row_checks: Rc::new(Cell::new(false)),
        syncing_row_selection: Rc::new(Cell::new(false)),
        load_generation: Rc::new(Cell::new(0)),
        last_destination: Rc::new(RefCell::new(None)),
        last_restored_paths: Rc::new(RefCell::new(Vec::new())),
        active_cancel: Rc::new(RefCell::new(None)),
        restoring: Rc::new(Cell::new(false)),
        temp_preview: Arc::clone(&temp_preview),
        up_button: up_button.clone(),
        breadcrumbs_box,
        search_entry: search_entry.clone(),
        category_dropdown: category_dropdown.clone(),
        select_all_check: select_all_check.clone(),
        summary_label,
        list_stack,
        list: list.clone(),
        inspector: inspector.clone(),
        footer: footer.clone(),
    };

    // Release system lease, cancel active recovery, and clean temporary preview copies on close.
    let scope_close = scope.clone();
    let cancel_close = Rc::clone(&state.active_cancel);
    let preview_close = Arc::clone(&temp_preview);
    window.connect_close_request(move |_| {
        if let Some(cancel) = cancel_close.borrow().as_ref() {
            cancel.store(true, Ordering::Relaxed);
        }
        preview_close.cleanup();
        if let BrowserScope::System(lease) = &scope_close {
            lease.release();
        }
        glib::Propagation::Proceed
    });

    wire_browser_events(&window, &state, &refresh_button, &clear_filters_btn);
    rebuild_breadcrumbs(&state);
    update_footer_buttons(&state);

    (window, state)
}

fn build_inspector_panel(snapshot_title: &str) -> (gtk::Box, InspectorWidgets) {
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
    head.append(&kicker);
    head.append(&badge);
    inner.append(&head);

    let preview_well = gtk::Box::new(gtk::Orientation::Vertical, 0);
    preview_well.add_css_class("bsm-preview-well");
    preview_well.set_size_request(-1, 204);

    let preview_stack = gtk::Stack::new();
    preview_stack.set_vexpand(true);
    preview_stack.set_hexpand(true);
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

    // 3. Image preview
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

    // 4. Text preview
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

    // 5. Unsupported / binary / folder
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
    preview_well.append(&preview_stack);
    inner.append(&preview_well);

    let name_label = gtk::Label::new(None);
    name_label.add_css_class("heading");
    name_label.set_halign(gtk::Align::Start);
    name_label.set_xalign(0.0);
    name_label.set_wrap(true);
    name_label.set_wrap_mode(gtk::pango::WrapMode::WordChar);
    name_label.set_selectable(true);
    inner.append(&name_label);

    let meta_box = gtk::Box::new(gtk::Orientation::Vertical, 8);
    meta_box.set_visible(false);
    let (size_row, size_value) = meta_kv_row(&tr("Size"), false);
    let (modified_row, modified_value) = meta_kv_row(&tr("Modified"), false);
    let (path_row, path_value) = meta_kv_row(&tr("Location"), true);
    let (snapshot_row, snapshot_value) = meta_kv_row(&tr("Snapshot"), false);
    snapshot_value.set_text(snapshot_title);
    meta_box.append(&size_row);
    meta_box.append(&modified_row);
    meta_box.append(&path_row);
    meta_box.append(&snapshot_row);
    inner.append(&meta_box);

    let spacer = gtk::Box::new(gtk::Orientation::Vertical, 0);
    spacer.set_vexpand(true);
    inner.append(&spacer);

    let open_button = gtk::Button::with_label(&tr("Open Temporary Copy"));
    open_button.add_css_class("bsm-btn-secondary");
    open_button.set_sensitive(false);
    inner.append(&open_button);

    card.append(&inner);

    let widgets = InspectorWidgets {
        badge,
        preview_stack,
        picture,
        image_dimensions,
        text_view,
        text_truncated_note,
        unsupported_icon,
        unsupported_label,
        name_label,
        meta_box,
        size_value,
        modified_value,
        path_value,
        open_button,
        preview_generation: Rc::new(Cell::new(0)),
    };
    (card, widgets)
}

fn meta_kv_row(label_text: &str, monospace: bool) -> (gtk::Box, gtk::Label) {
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
    (row, value)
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

    // 1. Default read-only hint
    let hint_box = gtk::Box::new(gtk::Orientation::Horizontal, 8);
    let shield_icon = gtk::Image::from_icon_name("security-high-symbolic");
    shield_icon.set_pixel_size(16);
    shield_icon.add_css_class("bsm-status-ok");
    let hint_label = gtk::Label::new(Some(&if scope.is_home() {
        tr("Read-only snapshot — existing files are never overwritten automatically.")
    } else {
        tr("Administrator read-only system snapshot — exported files are saved as copies.")
    }));
    hint_label.add_css_class("caption");
    hint_label.add_css_class("dim-label");
    hint_label.set_halign(gtk::Align::Start);
    hint_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
    hint_box.append(&shield_icon);
    hint_box.append(&hint_label);
    left_stack.add_named(&hint_box, Some("hint"));

    // 2. Active progress bar
    let progress_box = gtk::Box::new(gtk::Orientation::Vertical, 4);
    progress_box.set_hexpand(true);
    let progress_label = gtk::Label::new(Some(&tr("Recovering files…")));
    progress_label.add_css_class("caption");
    progress_label.set_halign(gtk::Align::Start);
    progress_label.set_ellipsize(gtk::pango::EllipsizeMode::Middle);
    let progress_bar = gtk::ProgressBar::new();
    progress_bar.set_hexpand(true);
    progress_box.append(&progress_label);
    progress_box.append(&progress_bar);
    left_stack.add_named(&progress_box, Some("progress"));

    // 3. Done status + Open in Files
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

    // 4. Error/cancelled status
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
    // Parent folder button
    let st = state.clone();
    state.up_button.connect_clicked(move |_| {
        navigate_up(&st);
    });

    // Refresh folder button
    let st = state.clone();
    refresh_button.connect_clicked(move |_| {
        let current_name = st
            .inspected_entry
            .borrow()
            .as_ref()
            .map(|entry| entry.name.clone());
        load_directory(&st, current_name);
    });

    // Search changed
    let st = state.clone();
    state.search_entry.connect_search_changed(move |entry| {
        *st.query.borrow_mut() = entry.text().to_string();
        render_filtered_list(&st, None);
    });

    // Category filter changed
    let st = state.clone();
    state
        .category_dropdown
        .connect_selected_notify(move |dropdown| {
            st.category.set(FileCategory::from_index(dropdown.selected()));
            render_filtered_list(&st, None);
        });

    // Clear filters button
    let st = state.clone();
    clear_filters_btn.connect_clicked(move |_| {
        st.search_entry.set_text("");
        st.category_dropdown.set_selected(0);
        *st.query.borrow_mut() = String::new();
        st.category.set(FileCategory::All);
        render_filtered_list(&st, None);
    });

    // Select all checkbox (updates row checks in-place without rebuilding list or reloading preview)
    let st = state.clone();
    state.select_all_check.connect_toggled(move |check| {
        if st.syncing_select_all.get() {
            return;
        }
        let visible = st.visible_entries.borrow().clone();
        {
            let mut selected = st.selected_names.borrow_mut();
            if check.is_active() {
                for entry in &visible {
                    selected.insert(entry.name.clone());
                }
            } else {
                for entry in &visible {
                    selected.remove(&entry.name);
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
        let Some(row) = row else {
            inspect_entry(&st, None);
            return;
        };
        let index = row.index();
        let entry = usize::try_from(index)
            .ok()
            .and_then(|idx| st.visible_entries.borrow().get(idx).cloned());
        inspect_entry(&st, entry);
    });

    // Double-click or Enter activates row (enters directory)
    let st = state.clone();
    state.list.connect_row_activated(move |_, row| {
        let index = row.index();
        let entry = usize::try_from(index)
            .ok()
            .and_then(|idx| st.visible_entries.borrow().get(idx).cloned());
        if let Some(entry) = entry
            && entry.kind == "directory"
        {
            let next = join_relative(&st.current_path.borrow(), &entry.name);
            navigate_to(&st, next, None);
        }
    });

    // Inspector action button (Open Temporary Copy for file / Open Folder for dir)
    let st = state.clone();
    state.inspector.open_button.connect_clicked(move |_| {
        let Some(entry) = st.inspected_entry.borrow().clone() else {
            return;
        };
        if entry.kind == "directory" {
            let next = join_relative(&st.current_path.borrow(), &entry.name);
            navigate_to(&st, next, None);
        } else {
            open_temporary_copy(&st, &entry);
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

    // Footer: Secondary button (Home: Recover to… when checked, else Recover This Folder…; System: always Copy This Folder…)
    let st = state.clone();
    state.footer.secondary_btn.connect_clicked(move |_| {
        if st.is_restoring() {
            return;
        }
        let mut items = if st.scope.is_home() {
            selected_restore_items(&st)
        } else {
            Vec::new()
        };
        if items.is_empty() {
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
            });
        }
        choose_destination_folder(&st, items);
    });

    // Keyboard shortcuts on window: Ctrl+F search, Backspace parent, Space toggle checkbox (only on list rows), Esc clear.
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
        if keyval == gdk::Key::BackSpace && !search_focused {
            navigate_up(&st);
            return glib::Propagation::Stop;
        }
        if keyval == gdk::Key::space
            && !search_focused
            && let Some(row) = st.list.selected_row()
            && row.has_focus()
            && let Some(entry) = usize::try_from(row.index())
                .ok()
                .and_then(|idx| st.visible_entries.borrow().get(idx).cloned())
        {
            toggle_selection_for_name(&st, &entry.name);
            return glib::Propagation::Stop;
        }
        if keyval == gdk::Key::Escape {
            if !st.query.borrow().is_empty() || st.category.get() != FileCategory::All {
                st.search_entry.set_text("");
                st.category_dropdown.set_selected(0);
                *st.query.borrow_mut() = String::new();
                st.category.set(FileCategory::All);
                render_filtered_list(&st, None);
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
    *state.query.borrow_mut() = String::new();
    state.search_entry.set_text("");
    state.category.set(FileCategory::All);
    state.category_dropdown.set_selected(0);
    rebuild_breadcrumbs(state);
    load_directory(state, highlighted_name);
}

fn rebuild_breadcrumbs(state: &BrowserState) {
    while let Some(child) = state.breadcrumbs_box.first_child() {
        state.breadcrumbs_box.remove(&child);
    }
    let path = state.current_path.borrow().clone();
    state.up_button.set_sensitive(!path.is_empty());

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
    state.list_stack.set_visible_child_name("loading");
    clear_list(&state.list);
    state.all_entries.borrow_mut().clear();
    state.visible_entries.borrow_mut().clear();
    inspect_entry(state, None);
    update_selection_summary(state);
    update_footer_buttons(state);

    let id = state.snapshot_id.clone();
    let path = state.current_path.borrow().clone();
    let scope_worker = state.scope.clone();
    let st = state.clone();
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(move || {
            SnapshotsManagerHelperClient::new()
                .and_then(|client| list_files(&client, &scope_worker, id, path))
        })
        .await
        .map_err(|_| anyhow::anyhow!("The snapshot folder query stopped unexpectedly"))
        .and_then(|result| result);

        if st.load_generation.get() != request_generation {
            return;
        }
        let Some(window) = st.window() else {
            return;
        };
        match result {
            Ok(mut entries) => {
                sort_entries(&mut entries);
                apply_loaded_entries(&st, entries, highlighted_name.as_deref());
            }
            Err(error) => {
                st.list_stack.set_visible_child_name("empty");
                error_dialog(&window, &tr("Could Not Browse History"), &error.to_string());
            }
        }
    });
}

fn apply_loaded_entries(
    state: &BrowserState,
    entries: Vec<PersonalDirectoryEntry>,
    highlighted_name: Option<&str>,
) {
    *state.highlighted_name.borrow_mut() = highlighted_name.map(ToOwned::to_owned);
    *state.all_entries.borrow_mut() = entries;
    render_filtered_list(state, highlighted_name);
    if !is_search_focused(state)
        && let Some(row) = state.list.selected_row()
    {
        row.grab_focus();
    }
}

fn is_search_focused(state: &BrowserState) -> bool {
    state.search_entry.has_focus()
        || state
            .search_entry
            .first_child()
            .is_some_and(|child| child.has_focus())
}

fn render_filtered_list(state: &BrowserState, preferred_name: Option<&str>) {
    let all = state.all_entries.borrow();
    let query = state.query.borrow().clone();
    let category = state.category.get();
    let filtered = filter_entries(&all, &query, category);
    let total_all = all.len();
    drop(all);

    *state.visible_entries.borrow_mut() = filtered.clone();
    state.syncing_row_selection.set(true);
    state.row_checks.borrow_mut().clear();
    clear_list(&state.list);

    if total_all == 0 {
        state.list_stack.set_visible_child_name("empty");
        state.syncing_row_selection.set(false);
        inspect_entry(state, None);
        update_selection_summary(state);
        update_footer_buttons(state);
        return;
    }
    if filtered.is_empty() {
        state.list_stack.set_visible_child_name("no-matches");
        state.syncing_row_selection.set(false);
        inspect_entry(state, None);
        update_selection_summary(state);
        update_footer_buttons(state);
        return;
    }

    let highlighted = state.highlighted_name.borrow().clone();
    let mut select_index: Option<i32> = None;
    for (idx, entry) in filtered.iter().enumerate() {
        let row = build_file_row(state, entry);
        if highlighted.as_deref() == Some(entry.name.as_str()) {
            row.add_css_class("file-history-target");
        }
        if preferred_name == Some(entry.name.as_str()) {
            select_index = i32::try_from(idx).ok();
        }
        state.list.append(&row);
    }
    state.list_stack.set_visible_child_name("list");

    let target_idx = select_index.unwrap_or(0);
    if let Some(row) = state.list.row_at_index(target_idx) {
        state.list.select_row(Some(&row));
        let chosen = usize::try_from(target_idx)
            .ok()
            .and_then(|i| filtered.get(i).cloned());
        state.syncing_row_selection.set(false);
        inspect_entry(state, chosen);
    } else {
        state.syncing_row_selection.set(false);
        inspect_entry(state, None);
    }

    update_selection_summary(state);
    update_footer_buttons(state);
}

fn build_file_row(state: &BrowserState, entry: &PersonalDirectoryEntry) -> gtk::ListBoxRow {
    let row = gtk::ListBoxRow::new();
    row.add_css_class("bsm-file-row");

    let hbox = gtk::Box::new(gtk::Orientation::Horizontal, 10);
    hbox.set_margin_top(6);
    hbox.set_margin_bottom(6);
    hbox.set_margin_start(8);
    hbox.set_margin_end(10);

    let check = gtk::CheckButton::new();
    check.set_valign(gtk::Align::Center);
    check.set_active(state.selected_names.borrow().contains(&entry.name));
    check.set_tooltip_text(Some(&tr("Select for recovery")));
    let st = state.clone();
    let entry_name = entry.name.clone();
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
        .push((entry.name.clone(), check.clone()));
    hbox.append(&check);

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
    hbox.append(&icon_tray);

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
    let visible = state.visible_entries.borrow();
    let selected = state.selected_names.borrow();
    let visible_count = visible.len();
    let selected_visible = visible
        .iter()
        .filter(|entry| selected.contains(&entry.name))
        .count();
    let total_selected = selected.len();

    state.syncing_select_all.set(true);
    state.select_all_check.set_sensitive(visible_count > 0);
    state
        .select_all_check
        .set_active(visible_count > 0 && selected_visible == visible_count);
    state.syncing_select_all.set(false);

    let summary = if total_selected == 0 {
        trf("Showing {0} items", &[&visible_count.to_string()])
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
    let has_focused = state.inspected_entry.borrow().is_some();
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
        } else {
            state.footer.primary_btn.set_label(&tr("Restore Copy Here"));
            state.footer.primary_btn.set_sensitive(has_focused);
            state
                .footer
                .secondary_btn
                .set_label(&tr("Recover This Folder…"));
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
    }
}

fn inspect_entry(state: &BrowserState, entry: Option<PersonalDirectoryEntry>) {
    let generation = state
        .inspector
        .preview_generation
        .get()
        .wrapping_add(1);
    state.inspector.preview_generation.set(generation);
    *state.inspected_entry.borrow_mut() = entry.clone();

    let Some(entry) = entry else {
        state.inspector.badge.set_visible(false);
        state.inspector.preview_stack.set_visible_child_name("empty");
        state.inspector.name_label.set_text("");
        state.inspector.meta_box.set_visible(false);
        state.inspector.size_value.set_text("");
        state.inspector.modified_value.set_text("");
        state.inspector.path_value.set_text("");
        state
            .inspector
            .open_button
            .set_label(&tr("Open Temporary Copy"));
        state.inspector.open_button.set_sensitive(false);
        update_footer_buttons(state);
        return;
    };

    state.inspector.badge.set_text(&entry_type_badge(&entry));
    state.inspector.badge.set_visible(true);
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
    state.inspector.open_button.set_sensitive(true);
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

    // In smoke mode (synthetic snapshot ID with no real D-Bus helper), skip blocking export.
    if state.snapshot_id == "00000000-0000-0000-0000-000000000001" {
        state
            .inspector
            .unsupported_icon
            .set_icon_name(Some(entry_icon_name(&entry)));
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
    let snapshot_id = state.snapshot_id.clone();
    let scope = state.scope.clone();
    let name = entry.name.clone();
    let size = entry.size;
    let icon_name = entry_icon_name(&entry);
    let st = state.clone();

    glib::spawn_future_local(async move {
        let loaded = gio::spawn_blocking(move || -> anyhow::Result<PreviewContent> {
            let client = SnapshotsManagerHelperClient::new()?;
            let mut file = export_file(&client, &scope, snapshot_id, relative)?;
            load_preview_from_reader(&name, size, &mut file)
        })
        .await
        .map_err(|_| anyhow::anyhow!("Preview worker stopped unexpectedly"))
        .and_then(|res| res);

        if st.inspector.preview_generation.get() != generation {
            return;
        }
        apply_preview_result(&st.inspector, loaded, icon_name);
    });
}

fn apply_preview_result(
    inspector: &InspectorWidgets,
    loaded: anyhow::Result<PreviewContent>,
    icon_name: &str,
) {
    match loaded {
        Ok(PreviewContent::Image { bytes }) => {
            let gbytes = glib::Bytes::from_owned(bytes);
            match gdk::Texture::from_bytes(&gbytes) {
                Ok(texture) => {
                    let dims = format!("\u{2066}{} × {}\u{2069}", texture.width(), texture.height());
                    inspector.picture.set_paintable(Some(&texture));
                    inspector.image_dimensions.set_text(&dims);
                    inspector.preview_stack.set_visible_child_name("image");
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
        Ok(PreviewContent::Text { text, truncated }) => {
            inspector.text_view.buffer().set_text(&text);
            inspector.text_truncated_note.set_visible(truncated);
            inspector.preview_stack.set_visible_child_name("text");
        }
        Ok(PreviewContent::TooLarge { limit_bytes }) => {
            inspector.unsupported_icon.set_icon_name(Some(icon_name));
            inspector.unsupported_label.set_text(&trf(
                "This image is larger than {0}. Use Open Temporary Copy to view it.",
                &[&format_human_size(limit_bytes)],
            ));
            inspector.preview_stack.set_visible_child_name("unsupported");
        }
        Ok(PreviewContent::Unsupported) => {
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

fn open_temporary_copy(state: &BrowserState, entry: &PersonalDirectoryEntry) {
    let relative = join_relative(&state.current_path.borrow(), &entry.name);
    let snapshot_id = state.snapshot_id.clone();
    let scope = state.scope.clone();
    let name = entry.name.clone();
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
    state
        .all_entries
        .borrow()
        .iter()
        .filter(|entry| selected.contains(&entry.name))
        .map(|entry| RestoreItem {
            relative_path: join_relative(&parent, &entry.name),
            name: entry.name.clone(),
            is_directory: entry.kind == "directory",
        })
        .collect()
}

fn primary_action_restore_items(state: &BrowserState) -> Vec<RestoreItem> {
    let checked = selected_restore_items(state);
    if !checked.is_empty() {
        return checked;
    }
    let Some(entry) = state.inspected_entry.borrow().clone() else {
        return Vec::new();
    };
    let parent = state.current_path.borrow().clone();
    vec![RestoreItem {
        relative_path: join_relative(&parent, &entry.name),
        name: entry.name,
        is_directory: entry.kind == "directory",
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
    state.footer.progress_label.set_text(&trf(
        "Restoring 0 of {0}…",
        &[&total.to_string()],
    ));
    state.footer.left_stack.set_visible_child_name("progress");
    update_footer_buttons(state);

    let (tx, rx) = mpsc::channel::<RestoreEvent>();
    let scope = state.scope.clone();
    let snapshot_id = state.snapshot_id.clone();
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
