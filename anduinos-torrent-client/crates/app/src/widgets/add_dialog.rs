// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::RefCell;
use std::collections::HashSet;
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use adw::prelude::*;
use adw::subclass::prelude::*;
use anduinos_torrent_engine::{FilePriority, TorrentEngine, TorrentPreview};
use gtk::{gio, glib};

use crate::application::normalize_magnet_uri;
use crate::format::{display_torrent_file_path, format_bytes};
use crate::i18n::{i18n, i18n_f, ni18n_f};

#[derive(Debug, Clone)]
enum PendingSource {
    Magnet(String),
    TorrentFile(PathBuf),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AddOutcome {
    Added(String),
    DuplicateShown(String),
    DuplicateTrackersMerged(String),
}

type AddedCallback = Box<dyn Fn(Result<AddOutcome, String>)>;

fn is_safe_relative_path(rel: &str) -> bool {
    let p = Path::new(rel);
    !rel.is_empty()
        && !p.is_absolute()
        && p.components().all(|c| matches!(c, Component::Normal(_)))
}

/// Returns `true` if `dir` already contains at least one non-empty payload file
/// belonging to `preview` (so libtorrent can hash-verify and seed/resume in place).
pub fn payload_exists_in_dir(dir: &Path, preview: &TorrentPreview) -> bool {
    if preview.is_magnet {
        return false;
    }
    if !preview.files.is_empty() {
        return preview.files.iter().any(|f| {
            is_safe_relative_path(&f.path)
                && dir
                    .join(&f.path)
                    .metadata()
                    .ok()
                    .is_some_and(|m| m.is_file() && (m.len() > 0 || f.size == 0))
        });
    }
    is_safe_relative_path(&preview.name)
        && dir
            .join(&preview.name)
            .metadata()
            .ok()
            .is_some_and(|m| m.is_file() && (m.len() > 0 || preview.total_size == 0))
}

/// Picks the initial save location when opening a `.torrent` file: if the payload
/// already exists alongside the `.torrent` file (for example an ISO sitting next
/// to its `.torrent` for seeding), prefer that sibling directory automatically.
pub fn resolve_initial_save_dir(
    default_save_dir: &Path,
    torrent_file_path: &Path,
    preview: &TorrentPreview,
) -> PathBuf {
    if let Some(sibling_dir) = torrent_file_path.parent().filter(|p| !p.as_os_str().is_empty()) {
        if payload_exists_in_dir(sibling_dir, preview) {
            return sibling_dir.to_path_buf();
        }
    }
    default_save_dir.to_path_buf()
}

mod imp {
    use super::*;

    #[derive(Default, gtk::CompositeTemplate)]
    #[template(resource = "/com/anduinos/TorrentClient/add-dialog.ui")]
    pub struct AddDialog {
        #[template_child]
        pub cancel_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub confirm_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub magnet_entry: TemplateChild<adw::EntryRow>,
        #[template_child]
        pub source_summary_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub duplicate_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub save_dir_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub browse_dir_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub existing_files_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub auto_seed_row: TemplateChild<adw::SwitchRow>,
        #[template_child]
        pub files_section: TemplateChild<gtk::Box>,
        #[template_child]
        pub select_all_files_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub select_none_files_btn: TemplateChild<gtk::Button>,
        #[template_child]
        pub preview_files_list: TemplateChild<gtk::ListBox>,

        pub engine: RefCell<Option<Arc<TorrentEngine>>>,
        pub save_dir: RefCell<PathBuf>,
        pub existing_hashes: RefCell<HashSet<String>>,
        pub(super) source: RefCell<Option<PendingSource>>,
        pub preview: RefCell<Option<TorrentPreview>>,
        pub file_checks: RefCell<Vec<(i32, gtk::CheckButton)>>,
        pub on_added: RefCell<Option<AddedCallback>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for AddDialog {
        const NAME: &'static str = "AtcAddDialog";
        type Type = super::AddDialog;
        type ParentType = adw::Dialog;

        fn class_init(klass: &mut Self::Class) {
            klass.bind_template();
        }

        fn instance_init(obj: &glib::subclass::InitializingObject<Self>) {
            obj.init_template();
        }
    }

    impl ObjectImpl for AddDialog {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_signals();
        }
    }

    impl WidgetImpl for AddDialog {}
    impl AdwDialogImpl for AddDialog {}
}

glib::wrapper! {
    pub struct AddDialog(ObjectSubclass<imp::AddDialog>)
        @extends gtk::Widget, adw::Dialog,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl AddDialog {
    pub fn new(
        engine: Arc<TorrentEngine>,
        default_save_dir: PathBuf,
        existing_hashes: HashSet<String>,
    ) -> Self {
        let obj: Self = glib::Object::new();
        {
            let imp = obj.imp();
            imp.engine.replace(Some(engine));
            imp.existing_hashes.replace(existing_hashes);
            imp.save_dir_row
                .set_subtitle(&default_save_dir.to_string_lossy());
            imp.save_dir.replace(default_save_dir);
        }
        obj
    }

    pub fn connect_added<F: Fn(Result<AddOutcome, String>) + 'static>(&self, f: F) {
        self.imp().on_added.replace(Some(Box::new(f)));
    }

    pub fn set_initial_magnet(&self, magnet: &str) {
        self.set_title(&i18n("Add Magnet Link"));
        self.imp().magnet_entry.set_visible(true);
        self.imp().magnet_entry.set_text(magnet);
    }

    pub fn set_initial_torrent_file(&self, path: PathBuf) {
        self.set_title(&i18n("Open Torrent"));
        self.imp().magnet_entry.set_visible(false);
        self.load_torrent_file(path);
    }

    pub fn prefill_from_clipboard_if_magnet(&self) {
        self.set_title(&i18n("Add Magnet Link"));
        self.imp().magnet_entry.set_visible(true);
        let clipboard = self.clipboard();
        clipboard.read_text_async(
            gio::Cancellable::NONE,
            glib::clone!(
                #[weak(rename_to = this)]
                self,
                move |res| {
                    if let Ok(Some(text)) = res {
                        if let Some(magnet) = normalize_magnet_uri(&text) {
                            if this.imp().magnet_entry.text().is_empty()
                                && this.imp().source.borrow().is_none()
                            {
                                this.imp().magnet_entry.set_text(&magnet);
                            }
                        }
                    }
                }
            ),
        );
    }

    fn setup_signals(&self) {
        let imp = self.imp();

        imp.cancel_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                this.close();
            }
        ));

        imp.magnet_entry.connect_changed(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |entry| {
                let text = entry.text().trim().to_string();
                if text.is_empty() {
                    if matches!(
                        this.imp().source.borrow().as_ref(),
                        Some(PendingSource::Magnet(_))
                    ) || this.imp().source.borrow().is_none()
                    {
                        this.clear_preview();
                    }
                    return;
                }
                let normalized = normalize_magnet_uri(&text).unwrap_or(text);
                match TorrentEngine::inspect_magnet_uri(&normalized) {
                    Ok(preview) => {
                        this.imp()
                            .source
                            .replace(Some(PendingSource::Magnet(normalized)));
                        this.apply_preview(&preview);
                    }
                    Err(err) => {
                        this.imp().source.replace(None);
                        this.imp().preview.replace(None);
                        this.imp().confirm_btn.set_sensitive(false);
                        this.imp().files_section.set_visible(false);
                        this.imp().source_summary_row.set_visible(true);
                        this.imp().source_summary_row.set_title(&i18n("Invalid magnet link"));
                        this.imp().source_summary_row.set_subtitle(&err);
                        this.refresh_existing_files_ui();
                    }
                }
            }
        ));

        imp.browse_dir_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                let dialog = gtk::FileDialog::builder()
                    .title(i18n("Choose Save Location"))
                    .build();
                let current = this.imp().save_dir.borrow().clone();
                dialog.set_initial_folder(Some(&gio::File::for_path(&current)));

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
                                    this.imp().save_dir_row.set_subtitle(&path.to_string_lossy());
                                    this.imp().save_dir.replace(path);
                                    this.refresh_existing_files_ui();
                                }
                            }
                        }
                    ),
                );
            }
        ));

        imp.select_all_files_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                for (_, chk) in this.imp().file_checks.borrow().iter() {
                    chk.set_active(true);
                }
                this.update_confirm_sensitivity();
            }
        ));

        imp.select_none_files_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                for (_, chk) in this.imp().file_checks.borrow().iter() {
                    chk.set_active(false);
                }
                this.update_confirm_sensitivity();
            }
        ));

        imp.auto_seed_row.connect_active_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                this.refresh_existing_files_ui();
            }
        ));

        imp.confirm_btn.connect_clicked(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |_| {
                this.submit();
            }
        ));
    }

    fn load_torrent_file(&self, path: PathBuf) {
        let path_str = path.to_string_lossy().to_string();
        match TorrentEngine::inspect_torrent_file(&path_str) {
            Ok(preview) => {
                let resolved_dir = {
                    let current_dir = self.imp().save_dir.borrow();
                    resolve_initial_save_dir(&current_dir, &path, &preview)
                };
                self.imp()
                    .save_dir_row
                    .set_subtitle(&resolved_dir.to_string_lossy());
                self.imp().save_dir.replace(resolved_dir);
                self.imp()
                    .source
                    .replace(Some(PendingSource::TorrentFile(path)));
                self.apply_preview(&preview);
            }
            Err(err) => {
                self.imp().source.replace(None);
                self.imp().preview.replace(None);
                self.imp().confirm_btn.set_sensitive(false);
                self.imp().files_section.set_visible(false);
                self.imp().source_summary_row.set_visible(true);
                self.imp()
                    .source_summary_row
                    .set_title(&i18n("Could not open torrent file"));
                self.imp().source_summary_row.set_subtitle(&err);
                self.refresh_existing_files_ui();
            }
        }
    }

    fn clear_preview(&self) {
        let imp = self.imp();
        imp.source.replace(None);
        imp.preview.replace(None);
        imp.confirm_btn.set_sensitive(false);
        imp.files_section.set_visible(false);
        imp.source_summary_row.set_visible(false);
        imp.file_checks.borrow_mut().clear();
        while let Some(child) = imp.preview_files_list.first_child() {
            imp.preview_files_list.remove(&child);
        }
        self.refresh_existing_files_ui();
    }

    fn is_duplicate_preview(&self) -> Option<(String, bool)> {
        let imp = self.imp();
        let existing = imp.existing_hashes.borrow();
        imp.preview.borrow().as_ref().and_then(|preview| {
            if existing.contains(&preview.info_hash) {
                Some((preview.info_hash.clone(), preview.is_magnet))
            } else {
                None
            }
        })
    }

    fn refresh_existing_files_ui(&self) {
        let imp = self.imp();
        if let Some((_, is_magnet)) = self.is_duplicate_preview() {
            imp.duplicate_row.set_visible(true);
            let sub = if is_magnet {
                i18n("This transfer is already in your list. Confirming will merge any new trackers and show it.")
            } else {
                i18n("This transfer is already in your list. Click below to view it.")
            };
            imp.duplicate_row.set_subtitle(&sub);
            imp.existing_files_row.set_visible(false);
            imp.files_section.set_visible(false);
            imp.save_dir_row.set_sensitive(false);
            imp.auto_seed_row.set_sensitive(false);
            let label = if is_magnet {
                i18n("Merge Trackers")
            } else {
                i18n("Show Transfer")
            };
            imp.confirm_btn.set_label(&label);
            return;
        }

        imp.duplicate_row.set_visible(false);
        imp.save_dir_row.set_sensitive(true);
        imp.auto_seed_row.set_sensitive(true);
        let has_existing = imp
            .preview
            .borrow()
            .as_ref()
            .is_some_and(|preview| payload_exists_in_dir(&imp.save_dir.borrow(), preview));
        imp.existing_files_row.set_visible(has_existing);
        let label = if has_existing {
            if imp.auto_seed_row.is_active() {
                i18n("Verify & Seed")
            } else {
                i18n("Verify Files")
            }
        } else {
            i18n("Download")
        };
        imp.confirm_btn.set_label(&label);
    }

    fn apply_preview(&self, preview: &TorrentPreview) {
        let imp = self.imp();
        imp.preview.replace(Some(preview.clone()));
        imp.source_summary_row.set_visible(true);
        imp.source_summary_row.set_title(&preview.name);

        if preview.is_magnet {
            let short_hash = &preview.info_hash[..preview.info_hash.len().min(12)];
            imp.source_summary_row.set_subtitle(&i18n_f(
                "Magnet · {hash}",
                &[("hash", short_hash)],
            ));
            imp.files_section.set_visible(false);
            imp.file_checks.borrow_mut().clear();
        } else {
            let size_s = format_bytes(preview.total_size);
            let subtitle = if preview.files.len() <= 1 {
                size_s
            } else {
                let count_s = preview.files.len().to_string();
                ni18n_f(
                    "{size} · {count} file",
                    "{size} · {count} files",
                    preview.files.len() as u32,
                    &[("size", &size_s), ("count", &count_s)],
                )
            };
            imp.source_summary_row.set_subtitle(&subtitle);

            while let Some(child) = imp.preview_files_list.first_child() {
                imp.preview_files_list.remove(&child);
            }

            // Only show file selection list for new multi-file torrents
            let is_duplicate = imp.existing_hashes.borrow().contains(&preview.info_hash);
            if !is_duplicate && preview.files.len() > 1 {
                let mut checks = Vec::with_capacity(preview.files.len());
                for f in &preview.files {
                    let display_path = display_torrent_file_path(&preview.name, &f.path);
                    let row = adw::ActionRow::builder()
                        .title(display_path)
                        .subtitle(&format_bytes(f.size))
                        .title_lines(2)
                        .use_markup(false)
                        .build();
                    let chk = gtk::CheckButton::builder()
                        .active(true)
                        .valign(gtk::Align::Center)
                        .build();
                    chk.connect_toggled(glib::clone!(
                        #[weak(rename_to = this)]
                        self,
                        move |_| {
                            this.update_confirm_sensitivity();
                        }
                    ));
                    row.add_prefix(&chk);
                    row.set_activatable_widget(Some(&chk));
                    imp.preview_files_list.append(&row);
                    checks.push((f.index, chk));
                }
                imp.file_checks.replace(checks);
                imp.files_section.set_visible(true);
            } else {
                imp.file_checks.borrow_mut().clear();
                imp.files_section.set_visible(false);
            }
        }

        self.refresh_existing_files_ui();
        self.update_confirm_sensitivity();
    }

    fn update_confirm_sensitivity(&self) {
        let imp = self.imp();
        if imp.source.borrow().is_none() {
            imp.confirm_btn.set_sensitive(false);
            return;
        }
        if self.is_duplicate_preview().is_some() {
            imp.confirm_btn.set_sensitive(true);
            return;
        }
        let checks = imp.file_checks.borrow();
        let has_selected_file = checks.is_empty() || checks.iter().any(|(_, c)| c.is_active());
        imp.confirm_btn.set_sensitive(has_selected_file);
    }

    fn submit(&self) {
        let imp = self.imp();
        if let Some((dup_hash, false)) = self.is_duplicate_preview() {
            if let Some(cb) = imp.on_added.borrow().as_ref() {
                cb(Ok(AddOutcome::DuplicateShown(dup_hash)));
            }
            self.close();
            return;
        }
        let is_dup_magnet = self
            .is_duplicate_preview()
            .is_some_and(|(_, is_magnet)| is_magnet);
        let Some(engine) = imp.engine.borrow().clone() else {
            return;
        };
        let Some(source) = imp.source.borrow().clone() else {
            return;
        };
        let save_dir = imp.save_dir.borrow().to_string_lossy().to_string();
        let auto_seed = imp.auto_seed_row.is_active();
        let priorities: Vec<FilePriority> = {
            let checks = imp.file_checks.borrow();
            let max_idx = checks
                .iter()
                .filter_map(|(idx, _)| usize::try_from(*idx).ok())
                .max();
            match max_idx {
                Some(m) => {
                    let mut slots = vec![FilePriority::Normal; m + 1];
                    for (idx, chk) in checks.iter() {
                        if let Ok(slot) = usize::try_from(*idx) {
                            slots[slot] = if chk.is_active() {
                                FilePriority::Normal
                            } else {
                                FilePriority::Skip
                            };
                        }
                    }
                    slots
                }
                None => Vec::new(),
            }
        };

        imp.confirm_btn.set_sensitive(false);
        glib::MainContext::default().spawn_local(glib::clone!(
            #[weak(rename_to = this)]
            self,
            async move {
                let result = gio::spawn_blocking(move || match source {
                    PendingSource::Magnet(uri) => engine
                        .add_magnet(uri, save_dir, false, auto_seed)
                        .map(|h| {
                            if is_dup_magnet {
                                AddOutcome::DuplicateTrackersMerged(h)
                            } else {
                                AddOutcome::Added(h)
                            }
                        }),
                    PendingSource::TorrentFile(path) => engine
                        .add_torrent_file(
                            path.to_string_lossy().to_string(),
                            save_dir,
                            priorities,
                            false,
                            auto_seed,
                        )
                        .map(AddOutcome::Added),
                })
                .await
                .unwrap_or_else(|_| Err("Worker task failed".to_string()));

                if let Some(cb) = this.imp().on_added.borrow().as_ref() {
                    cb(result);
                }
                this.close();
            }
        ));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use anduinos_torrent_engine::PreviewFile;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn unique_dir(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("atc-add-dialog-{tag}-{nanos}"));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn single_file_preview(name: &str, size: i64) -> TorrentPreview {
        TorrentPreview {
            info_hash: "0123456789abcdef0123456789abcdef01234567".to_string(),
            name: name.to_string(),
            total_size: size,
            files: vec![PreviewFile {
                index: 0,
                path: name.to_string(),
                size,
            }],
            is_magnet: false,
        }
    }

    #[test]
    fn resolves_sibling_dir_when_iso_sits_next_to_torrent() {
        let root = unique_dir("sibling-iso");
        let default_dl = root.join("Downloads");
        let release_dir = root.join("Releases");
        std::fs::create_dir_all(&default_dl).unwrap();
        std::fs::create_dir_all(&release_dir).unwrap();

        let iso_path = release_dir.join("AnduinOS-2.0.7.iso");
        std::fs::write(&iso_path, vec![0x5Au8; 4096]).unwrap();
        let torrent_path = release_dir.join("AnduinOS-2.0.7.torrent");
        let preview = single_file_preview("AnduinOS-2.0.7.iso", 4096);

        assert!(payload_exists_in_dir(&release_dir, &preview));
        assert!(!payload_exists_in_dir(&default_dl, &preview));
        assert_eq!(
            resolve_initial_save_dir(&default_dl, &torrent_path, &preview),
            release_dir
        );

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn keeps_default_dir_when_sibling_has_no_payload_or_only_empty_placeholder() {
        let root = unique_dir("no-sibling");
        let default_dl = root.join("Downloads");
        let tmp_dir = root.join("Temp");
        std::fs::create_dir_all(&default_dl).unwrap();
        std::fs::create_dir_all(&tmp_dir).unwrap();

        // A 0-byte placeholder must not trigger existing-file detection for a non-empty ISO
        std::fs::write(tmp_dir.join("AnduinOS-2.0.7.iso"), []).unwrap();
        let torrent_path = tmp_dir.join("AnduinOS-2.0.7.torrent");
        let preview = single_file_preview("AnduinOS-2.0.7.iso", 4096);

        assert!(!payload_exists_in_dir(&tmp_dir, &preview));
        assert_eq!(
            resolve_initial_save_dir(&default_dl, &torrent_path, &preview),
            default_dl
        );

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn detects_existing_multi_file_payload_and_ignores_unsafe_paths() {
        let root = unique_dir("multi-file");
        let bundle_dir = root.join("Bundle");
        std::fs::create_dir_all(&bundle_dir).unwrap();
        std::fs::write(bundle_dir.join("readme.txt"), b"hello").unwrap();

        let preview = TorrentPreview {
            info_hash: "0123456789abcdef0123456789abcdef01234567".to_string(),
            name: "Bundle".to_string(),
            total_size: 1024,
            files: vec![
                PreviewFile {
                    index: 0,
                    path: "Bundle/readme.txt".to_string(),
                    size: 5,
                },
                PreviewFile {
                    index: 1,
                    path: "Bundle/data.bin".to_string(),
                    size: 1019,
                },
            ],
            is_magnet: false,
        };
        assert!(payload_exists_in_dir(&root, &preview));

        let unsafe_preview = TorrentPreview {
            info_hash: "0123456789abcdef0123456789abcdef01234567".to_string(),
            name: "../etc".to_string(),
            total_size: 16,
            files: vec![PreviewFile {
                index: 0,
                path: "../etc/passwd".to_string(),
                size: 16,
            }],
            is_magnet: false,
        };
        assert!(!payload_exists_in_dir(&root, &unsafe_preview));

        let _ = std::fs::remove_dir_all(&root);
    }
}
