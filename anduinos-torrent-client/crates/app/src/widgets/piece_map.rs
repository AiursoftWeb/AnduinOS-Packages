// SPDX-License-Identifier: GPL-3.0-or-later

use std::cell::{Cell, RefCell};

use gtk::gdk;
use gtk::glib;
use gtk::graphene;
use gtk::gsk;
use gtk::prelude::*;
use gtk::subclass::prelude::*;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum PieceMapTone {
    #[default]
    Downloading,
    Seeding,
    Completed,
    Stalled,
    Paused,
}

mod imp {
    use super::*;

    #[derive(Debug, Default)]
    pub struct PieceMap {
        pub pieces: RefCell<Vec<u8>>,
        pub(super) tone: Cell<PieceMapTone>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for PieceMap {
        const NAME: &'static str = "AtcPieceMap";
        type Type = super::PieceMap;
        type ParentType = gtk::Widget;

        fn class_init(klass: &mut Self::Class) {
            klass.set_css_name("piecemap");
        }
    }

    impl ObjectImpl for PieceMap {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.set_hexpand(true);
            obj.set_height_request(32);
        }
    }

    impl WidgetImpl for PieceMap {
        fn snapshot(&self, snapshot: &gtk::Snapshot) {
            let obj = self.obj();
            let width = obj.width() as f32;
            let height = obj.height() as f32;
            if width <= 1.0 || height <= 1.0 {
                return;
            }

            let rect = graphene::Rect::new(0.0, 0.0, width, height);
            let rounded = gsk::RoundedRect::from_rect(rect, 8.0);
            snapshot.push_rounded_clip(&rounded);

            let bg = gdk::RGBA::new(0.5, 0.5, 0.5, 0.13);
            snapshot.append_color(&bg, &rect);

            let pieces = self.pieces.borrow();
            let tone = self.tone.get();
            let total = pieces.len();

            if total > 0 {
                let buckets = total.min((width / 4.5).max(16.0) as usize).min(96);
                let gap = 1.5_f32;
                let bar_w = ((width - gap * (buckets.saturating_sub(1) as f32)) / buckets as f32)
                    .max(1.0);

                let (r, g, b_col) = match tone {
                    PieceMapTone::Downloading => (0.31, 0.72, 0.91), // Luminous Ocean Teal-Blue
                    PieceMapTone::Seeding => (0.62, 0.53, 0.94),     // Velvety Royal Lavender
                    PieceMapTone::Completed => (0.28, 0.81, 0.58),   // Luminous Emerald Mint
                    PieceMapTone::Stalled => (0.91, 0.51, 0.35),     // Warm Burnt Copper-Coral
                    PieceMapTone::Paused => (0.65, 0.68, 0.74),      // Soft Frosted Slate
                };

                for b in 0..buckets {
                    let start = (b * total) / buckets;
                    let end = (((b + 1) * total) / buckets).max(start + 1).min(total);
                    let have_count = pieces[start..end].iter().filter(|&&p| p != 0).count();
                    let frac = have_count as f32 / (end - start) as f32;

                    if frac > 0.0 {
                        let color = gdk::RGBA::new(r, g, b_col, 0.32 + 0.68 * frac);
                        let x = b as f32 * (bar_w + gap);
                        let bar_h = height * (0.26 + 0.74 * frac);
                        let y = height - bar_h;
                        let bar_rect = graphene::Rect::new(x, y, bar_w, bar_h);
                        let bar_round = gsk::RoundedRect::from_rect(bar_rect, 2.0);
                        snapshot.push_rounded_clip(&bar_round);
                        snapshot.append_color(&color, &bar_rect);
                        snapshot.pop();
                    }
                }
            }

            snapshot.pop();
        }
    }
}

glib::wrapper! {
    pub struct PieceMap(ObjectSubclass<imp::PieceMap>)
        @extends gtk::Widget,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl PieceMap {
    pub fn set_pieces(&self, pieces: Vec<u8>, tone: PieceMapTone) {
        let imp = self.imp();
        *imp.pieces.borrow_mut() = pieces;
        imp.tone.set(tone);
        self.queue_draw();
    }
}
