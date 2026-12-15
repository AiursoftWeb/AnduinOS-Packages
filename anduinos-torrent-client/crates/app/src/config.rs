// SPDX-License-Identifier: GPL-3.0-or-later

use std::path::PathBuf;

use anduinos_torrent_engine::{ProxySettings, ProxyType};
use gtk::gio;
use gtk::prelude::*;

pub const APP_ID: &str = "com.anduinos.TorrentClient";
pub const GETTEXT_PACKAGE: &str = "anduinos-torrent-client";
pub const APP_NAME: &str = "Torrent Client";
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

pub fn default_download_dir() -> PathBuf {
    dirs::download_dir()
        .or_else(dirs::home_dir)
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn resume_data_dir() -> PathBuf {
    dirs::data_local_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("anduinos-torrent-client")
        .join("resume")
}

pub fn load_settings() -> gio::Settings {
    if let Some(default_source) = gio::SettingsSchemaSource::default() {
        if default_source.lookup(APP_ID, true).is_some() {
            return gio::Settings::new(APP_ID);
        }
    }

    // Fallback to build-time compiled schema so `cargo run` works without installation.
    let local_dir = env!("LOCAL_SCHEMA_DIR");
    let source = gio::SettingsSchemaSource::from_directory(
        local_dir,
        gio::SettingsSchemaSource::default().as_ref(),
        false,
    )
    .expect("Failed to load local compiled GSettings schema");

    let schema = source
        .lookup(APP_ID, true)
        .expect("Schema com.anduinos.TorrentClient not found");

    gio::Settings::new_full(&schema, None::<&gio::SettingsBackend>, None)
}

pub fn effective_download_dir(settings: &gio::Settings) -> PathBuf {
    let raw = settings.string("download-dir");
    if raw.trim().is_empty() {
        default_download_dir()
    } else {
        PathBuf::from(raw.as_str())
    }
}

pub fn read_proxy_settings(settings: &gio::Settings) -> ProxySettings {
    ProxySettings {
        proxy_type: ProxyType::from_str_key(settings.string("proxy-type").as_str()),
        host: settings.string("proxy-host").to_string(),
        port: settings.int("proxy-port"),
        username: settings.string("proxy-username").to_string(),
        password: settings.string("proxy-password").to_string(),
        proxy_peer_connections: settings.boolean("proxy-peer-connections"),
        proxy_hostnames: settings.boolean("proxy-hostnames"),
    }
}
