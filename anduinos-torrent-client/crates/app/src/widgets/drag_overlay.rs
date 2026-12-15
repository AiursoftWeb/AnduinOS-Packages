// SPDX-License-Identifier: GPL-3.0-or-later
// Adapted from Amberol's DragOverlay pattern (GPL-3.0-or-later).

use std::cell::RefCell;

use adw::subclass::prelude::*;
use gtk::{glib, prelude::*};

mod imp {
    use super::*;

    #[derive(Debug, Default)]
    pub struct DragOverlay {
        pub overlay: gtk::Overlay,
        pub revealer: gtk::Revealer,
        pub status: adw::StatusPage,
        pub drop_target: RefCell<Option<gtk::DropTarget>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for DragOverlay {
        const NAME: &'static str = "AtcDragOverlay";
        type Type = super::DragOverlay;
        type ParentType = gtk::Widget;

        fn class_init(klass: &mut Self::Class) {
            klass.set_layout_manager_type::<gtk::BinLayout>();
            klass.set_css_name("dragoverlay");
        }
    }

    impl ObjectImpl for DragOverlay {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();

            self.overlay.set_parent(&*obj);
            self.overlay.add_overlay(&self.revealer);

            self.revealer.set_can_target(false);
            self.revealer
                .set_transition_type(gtk::RevealerTransitionType::Crossfade);
            self.revealer.set_reveal_child(false);

            self.status.set_icon_name(Some("folder-download-symbolic"));
            self.status.add_css_class("drag-overlay-status-page");
            self.revealer.set_child(Some(&self.status));
        }

        fn dispose(&self) {
            self.overlay.unparent();
        }

        fn properties() -> &'static [glib::ParamSpec] {
            use std::sync::OnceLock;
            static PROPERTIES: OnceLock<Vec<glib::ParamSpec>> = OnceLock::new();
            PROPERTIES.get_or_init(|| {
                vec![
                    glib::ParamSpecString::builder("title").build(),
                    glib::ParamSpecObject::builder::<gtk::Widget>("child").build(),
                ]
            })
        }

        fn set_property(&self, _id: usize, value: &glib::Value, pspec: &glib::ParamSpec) {
            match pspec.name() {
                "title" => {
                    let title: Option<String> = value.get().unwrap();
                    self.status.set_title(title.as_deref().unwrap_or_default());
                }
                "child" => {
                    let child: Option<gtk::Widget> = value.get().unwrap();
                    self.overlay.set_child(child.as_ref());
                }
                _ => unimplemented!(),
            }
        }

        fn property(&self, _id: usize, pspec: &glib::ParamSpec) -> glib::Value {
            match pspec.name() {
                "title" => self.status.title().to_value(),
                "child" => self.overlay.child().to_value(),
                _ => unimplemented!(),
            }
        }
    }

    impl WidgetImpl for DragOverlay {}
}

glib::wrapper! {
    pub struct DragOverlay(ObjectSubclass<imp::DragOverlay>)
        @extends gtk::Widget,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl DragOverlay {
    pub fn set_drop_target(&self, drop_target: gtk::DropTarget) {
        let imp = self.imp();
        if let Some(old) = imp.drop_target.borrow_mut().take() {
            self.remove_controller(&old);
        }

        drop_target.connect_current_drop_notify(glib::clone!(
            #[weak(rename_to = this)]
            self,
            move |dt| {
                let active = dt.current_drop().is_some();
                this.set_reveal_overlay(active);
            }
        ));

        self.add_controller(drop_target.clone());
        imp.drop_target.replace(Some(drop_target));
    }

    pub fn set_reveal_overlay(&self, active: bool) {
        let imp = self.imp();
        imp.revealer.set_reveal_child(active);
        if let Some(child) = imp.overlay.child() {
            if active {
                child.add_css_class("blurred");
            } else {
                child.remove_css_class("blurred");
            }
        }
    }
}
