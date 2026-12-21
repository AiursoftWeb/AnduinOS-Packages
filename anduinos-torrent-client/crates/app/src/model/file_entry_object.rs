// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};

use anduinos_torrent_engine::FilePriority;
use gtk::glib;
use gtk::prelude::*;
use gtk::subclass::prelude::*;

pub fn priority_to_index(prio: FilePriority) -> u32 {
    match prio {
        FilePriority::Skip => 0,
        FilePriority::Low => 1,
        FilePriority::Normal => 2,
        FilePriority::High => 3,
    }
}

pub fn index_to_priority(idx: u32) -> FilePriority {
    match idx {
        0 => FilePriority::Skip,
        1 => FilePriority::Low,
        2 => FilePriority::Normal,
        _ => FilePriority::High,
    }
}

mod imp {
    use super::*;

    #[derive(Debug, Default)]
    pub struct FileEntryObject {
        pub info_hash: RefCell<String>,
        pub file_index: Cell<i32>,
        pub display_path: RefCell<String>,
        pub size: Cell<i64>,
        pub progress: Cell<f64>,
        pub priority: Cell<u32>,
        pub revision: Cell<u64>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for FileEntryObject {
        const NAME: &'static str = "AtcFileEntryObject";
        type Type = super::FileEntryObject;
        type ParentType = glib::Object;
    }

    impl ObjectImpl for FileEntryObject {
        fn properties() -> &'static [glib::ParamSpec] {
            use std::sync::OnceLock;
            static PROPERTIES: OnceLock<Vec<glib::ParamSpec>> = OnceLock::new();
            PROPERTIES.get_or_init(|| {
                vec![glib::ParamSpecUInt64::builder("revision").build()]
            })
        }

        fn set_property(&self, _id: usize, value: &glib::Value, pspec: &glib::ParamSpec) {
            match pspec.name() {
                "revision" => self.revision.set(value.get().unwrap()),
                _ => unimplemented!(),
            }
        }

        fn property(&self, _id: usize, pspec: &glib::ParamSpec) -> glib::Value {
            match pspec.name() {
                "revision" => self.revision.get().to_value(),
                _ => unimplemented!(),
            }
        }
    }
}

glib::wrapper! {
    pub struct FileEntryObject(ObjectSubclass<imp::FileEntryObject>);
}

impl FileEntryObject {
    pub fn new(
        info_hash: String,
        file_index: i32,
        display_path: String,
        size: i64,
        progress: f64,
        priority: FilePriority,
    ) -> Self {
        let obj: Self = glib::Object::new();
        let imp = obj.imp();
        imp.info_hash.replace(info_hash);
        imp.file_index.set(file_index);
        imp.display_path.replace(display_path);
        imp.size.set(size);
        imp.progress.set(progress);
        imp.priority.set(priority_to_index(priority));
        obj
    }

    /// Update mutable fields in place and emit a single `revision` notification
    /// only when user-visible values changed.
    pub fn update(&self, size: i64, progress: f64, priority: FilePriority) -> bool {
        let imp = self.imp();
        let new_prio = priority_to_index(priority);
        let old_pct = (imp.progress.get() * 1000.0).round() as i64;
        let new_pct = (progress * 1000.0).round() as i64;
        if imp.size.get() == size && old_pct == new_pct && imp.priority.get() == new_prio {
            return false;
        }
        imp.size.set(size);
        imp.progress.set(progress);
        imp.priority.set(new_prio);
        let rev = imp.revision.get().wrapping_add(1);
        imp.revision.set(rev);
        self.notify("revision");
        true
    }

    /// Optimistically update the model's priority when the user toggles a checkbox
    /// or dropdown so scrolled/recycled rows immediately reflect the choice.
    pub fn set_priority_local(&self, priority: FilePriority) {
        self.imp().priority.set(priority_to_index(priority));
    }

    pub fn info_hash(&self) -> String {
        self.imp().info_hash.borrow().clone()
    }

    pub fn file_index(&self) -> i32 {
        self.imp().file_index.get()
    }

    pub fn display_path(&self) -> String {
        self.imp().display_path.borrow().clone()
    }

    pub fn size(&self) -> i64 {
        self.imp().size.get()
    }

    pub fn progress(&self) -> f64 {
        self.imp().progress.get()
    }

    pub fn priority(&self) -> FilePriority {
        index_to_priority(self.imp().priority.get())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_entry_object_updates_only_on_visible_change() {
        let obj = FileEntryObject::new(
            "deadbeef".to_string(),
            7,
            "sub/file.iso".to_string(),
            1024,
            0.25,
            FilePriority::Normal,
        );
        assert_eq!(obj.info_hash(), "deadbeef");
        assert_eq!(obj.file_index(), 7);
        assert_eq!(obj.display_path(), "sub/file.iso");
        assert_eq!(obj.size(), 1024);
        assert_eq!(obj.priority(), FilePriority::Normal);

        // No-op update does not bump revision
        assert!(!obj.update(1024, 0.25001, FilePriority::Normal));

        // Priority change bumps revision
        assert!(obj.update(1024, 0.25, FilePriority::High));
        assert_eq!(obj.priority(), FilePriority::High);

        // Progress change bumps revision
        assert!(obj.update(1024, 0.75, FilePriority::High));
        assert!((obj.progress() - 0.75).abs() < 1e-9);

        // Local optimistic update persists without waiting for engine snapshot
        obj.set_priority_local(FilePriority::Skip);
        assert_eq!(obj.priority(), FilePriority::Skip);
    }
}
