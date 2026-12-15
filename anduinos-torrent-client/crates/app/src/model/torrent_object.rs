// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};

use anduinos_torrent_engine::{TorrentState, TorrentSummary};
use gtk::glib;
use gtk::prelude::*;
use gtk::subclass::prelude::*;

mod imp {
    use super::*;

    #[derive(Debug, Default)]
    pub struct TorrentObject {
        pub summary: RefCell<Option<TorrentSummary>>,
        pub selected: Cell<bool>,
        pub revision: Cell<u64>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for TorrentObject {
        const NAME: &'static str = "AtcTorrentObject";
        type Type = super::TorrentObject;
        type ParentType = glib::Object;
    }

    impl ObjectImpl for TorrentObject {
        fn properties() -> &'static [glib::ParamSpec] {
            use std::sync::OnceLock;
            static PROPERTIES: OnceLock<Vec<glib::ParamSpec>> = OnceLock::new();
            PROPERTIES.get_or_init(|| {
                vec![
                    glib::ParamSpecBoolean::builder("selected").build(),
                    glib::ParamSpecUInt64::builder("revision").build(),
                ]
            })
        }

        fn set_property(&self, _id: usize, value: &glib::Value, pspec: &glib::ParamSpec) {
            match pspec.name() {
                "selected" => {
                    self.selected.set(value.get().unwrap());
                }
                "revision" => {
                    self.revision.set(value.get().unwrap());
                }
                _ => unimplemented!(),
            }
        }

        fn property(&self, _id: usize, pspec: &glib::ParamSpec) -> glib::Value {
            match pspec.name() {
                "selected" => self.selected.get().to_value(),
                "revision" => self.revision.get().to_value(),
                _ => unimplemented!(),
            }
        }
    }
}

glib::wrapper! {
    pub struct TorrentObject(ObjectSubclass<imp::TorrentObject>);
}

impl TorrentObject {
    pub fn new(summary: TorrentSummary) -> Self {
        let obj: Self = glib::Object::new();
        obj.imp().summary.replace(Some(summary));
        obj
    }

    pub fn update(&self, summary: TorrentSummary) {
        self.imp().summary.replace(Some(summary));
        let rev = self.imp().revision.get().wrapping_add(1);
        self.imp().revision.set(rev);
        self.notify("revision");
    }

    pub fn summary(&self) -> TorrentSummary {
        self.imp()
            .summary
            .borrow()
            .clone()
            .expect("TorrentObject always holds a TorrentSummary")
    }

    pub fn info_hash(&self) -> String {
        self.imp()
            .summary
            .borrow()
            .as_ref()
            .map(|s| s.info_hash.clone())
            .unwrap_or_default()
    }

    pub fn name(&self) -> String {
        self.imp()
            .summary
            .borrow()
            .as_ref()
            .map(|s| s.name.clone())
            .unwrap_or_default()
    }

    pub fn state(&self) -> TorrentState {
        self.imp()
            .summary
            .borrow()
            .as_ref()
            .map(|s| s.state)
            .unwrap_or(TorrentState::Paused)
    }

    pub fn selected(&self) -> bool {
        self.imp().selected.get()
    }

    pub fn set_selected(&self, selected: bool) {
        if self.imp().selected.get() != selected {
            self.imp().selected.set(selected);
            self.notify("selected");
        }
    }
}
