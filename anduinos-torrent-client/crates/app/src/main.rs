// SPDX-License-Identifier: GPL-3.0-or-later

mod application;
mod config;
mod format;
mod geoip;
mod i18n;
mod model;
mod tray;
mod widgets;
mod window;

use gtk::gio;
use gtk::glib;
use gtk::prelude::*;

use crate::application::AtcApplication;

const GRESOURCE_BYTES: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/resources.gresource"));

fn main() -> glib::ExitCode {
    pretty_env_logger::init();
    i18n::init();

    let resource = gio::Resource::from_data(&glib::Bytes::from_static(GRESOURCE_BYTES))
        .expect("Failed to load embedded GResource bundle");
    gio::resources_register(&resource);

    let app = AtcApplication::new();
    app.run()
}
