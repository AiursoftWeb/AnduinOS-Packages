// SPDX-License-Identifier: GPL-3.0-or-later

use std::path::{Path, PathBuf};

use anduinos_torrent_engine::{ProxySettings, ProxyType, SessionConfig};
use gtk::gio;
use gtk::prelude::*;

pub const APP_ID: &str = "com.anduinos.TorrentClient";
pub const GETTEXT_PACKAGE: &str = "anduinos-torrent-client";
pub const APP_NAME: &str = "Torrent Client";
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

pub fn app_version() -> String {
    std::process::Command::new("dpkg-query")
        .args(["-W", "-f=${Version}", "anduinos-torrent-client"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .and_then(|o| String::from_utf8(o.stdout).ok())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| VERSION.to_string())
}

pub fn default_download_dir() -> PathBuf {
    dirs::download_dir()
        .or_else(|| dirs::home_dir().map(|h| h.join("Downloads")))
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn resume_data_dir() -> PathBuf {
    dirs::data_local_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("anduinos-torrent-client")
        .join("resume")
}

pub fn kib_to_bps(kib: i32) -> i32 {
    kib.max(0).saturating_mul(1024)
}

pub fn load_settings() -> gio::Settings {
    if let Some(default_source) = gio::SettingsSchemaSource::default() {
        if default_source.lookup(APP_ID, true).is_some() {
            return gio::Settings::new(APP_ID);
        }
    }

    // Fallback to build-time compiled schema in debug builds so `cargo run` works without installation.
    if let Some(local_dir) = option_env!("LOCAL_SCHEMA_DIR") {
        if Path::new(local_dir).is_dir() {
            let source = gio::SettingsSchemaSource::from_directory(
                local_dir,
                gio::SettingsSchemaSource::default().as_ref(),
                false,
            )
            .expect("Failed to load local compiled GSettings schema");

            let schema = source
                .lookup(APP_ID, true)
                .expect("Schema com.anduinos.TorrentClient not found");

            return gio::Settings::new_full(&schema, None::<&gio::SettingsBackend>, None);
        }
    }

    panic!(
        "GSettings schema '{APP_ID}' is not installed. Ensure /usr/share/glib-2.0/schemas/com.anduinos.TorrentClient.gschema.xml is compiled."
    );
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

pub fn read_session_config(settings: &gio::Settings) -> SessionConfig {
    SessionConfig {
        download_limit: kib_to_bps(settings.int("download-limit-kib")),
        upload_limit: kib_to_bps(settings.int("upload-limit-kib")),
        proxy: read_proxy_settings(settings),
        enable_network_discovery: true,
        listen_interfaces: String::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kib_to_bps_clamps_negative_and_saturates_overflow() {
        assert_eq!(kib_to_bps(-50), 0);
        assert_eq!(kib_to_bps(0), 0);
        assert_eq!(kib_to_bps(512), 512 * 1024);
        assert_eq!(kib_to_bps(i32::MAX), i32::MAX);
    }
}
