// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::RefCell;
use std::path::PathBuf;
use std::sync::Arc;

use adw::prelude::*;
use adw::subclass::prelude::*;
use anduinos_torrent_engine::{FilePriority, TorrentEngine, TorrentPreview};
use gtk::{gio, glib};

use crate::application::normalize_magnet_uri;
use crate::format::{display_torrent_file_path, format_bytes};
use crate::i18n::{i18n, i18n_f};

#[derive(Debug, Clone)]
enum PendingSource {
    Magnet(String),
    TorrentFile(PathBuf),
}

type AddedCallback = Box<dyn Fn(Result<String, String>)>;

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
        pub save_dir_row: TemplateChild<adw::ActionRow>,
        #[template_child]
        pub browse_dir_btn: TemplateChild<gtk::Button>,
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
        pub(super) source: RefCell<Option<PendingSource>>,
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
    pub fn new(engine: Arc<TorrentEngine>, default_save_dir: PathBuf) -> Self {
        let obj: Self = glib::Object::new();
        {
            let imp = obj.imp();
            imp.engine.replace(Some(engine));
            imp.save_dir_row
                .set_subtitle(&default_save_dir.to_string_lossy());
            imp.save_dir.replace(default_save_dir);
        }
        obj
    }

    pub fn connect_added<F: Fn(Result<String, String>) + 'static>(&self, f: F) {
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
                        this.imp().confirm_btn.set_sensitive(false);
                        this.imp().files_section.set_visible(false);
                        this.imp().source_summary_row.set_visible(true);
                        this.imp().source_summary_row.set_title(&i18n("Invalid magnet link"));
                        this.imp().source_summary_row.set_subtitle(&err);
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
                self.imp()
                    .source
                    .replace(Some(PendingSource::TorrentFile(path)));
                self.apply_preview(&preview);
            }
            Err(err) => {
                self.imp().source.replace(None);
                self.imp().confirm_btn.set_sensitive(false);
                self.imp().files_section.set_visible(false);
                self.imp().source_summary_row.set_visible(true);
                self.imp()
                    .source_summary_row
                    .set_title(&i18n("Could not open torrent file"));
                self.imp().source_summary_row.set_subtitle(&err);
            }
        }
    }

    fn clear_preview(&self) {
        let imp = self.imp();
        imp.source.replace(None);
        imp.confirm_btn.set_sensitive(false);
        imp.files_section.set_visible(false);
        imp.source_summary_row.set_visible(false);
        imp.file_checks.borrow_mut().clear();
        while let Some(child) = imp.preview_files_list.first_child() {
            imp.preview_files_list.remove(&child);
        }
    }

    fn apply_preview(&self, preview: &TorrentPreview) {
        let imp = self.imp();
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
                i18n_f(
                    "{size} · {count} files",
                    &[("size", &size_s), ("count", &count_s)],
                )
            };
            imp.source_summary_row.set_subtitle(&subtitle);

            while let Some(child) = imp.preview_files_list.first_child() {
                imp.preview_files_list.remove(&child);
            }

            // Only show file selection list for multi-file torrents
            if preview.files.len() > 1 {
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

        self.update_confirm_sensitivity();
    }

    fn update_confirm_sensitivity(&self) {
        let imp = self.imp();
        if imp.source.borrow().is_none() {
            imp.confirm_btn.set_sensitive(false);
            return;
        }
        let checks = imp.file_checks.borrow();
        let has_selected_file = checks.is_empty() || checks.iter().any(|(_, c)| c.is_active());
        imp.confirm_btn.set_sensitive(has_selected_file);
    }

    fn submit(&self) {
        let imp = self.imp();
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
                    PendingSource::Magnet(uri) => {
                        engine.add_magnet(uri, save_dir, false, auto_seed)
                    }
                    PendingSource::TorrentFile(path) => engine.add_torrent_file(
                        path.to_string_lossy().to_string(),
                        save_dir,
                        priorities,
                        false,
                        auto_seed,
                    ),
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
