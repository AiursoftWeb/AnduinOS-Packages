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

pub fn read_proxy_password(settings: &gio::Settings) -> String {
    // Migrate any legacy plaintext password out of dconf into Secret Service.
    let legacy = settings.string("proxy-password").to_string();
    if !legacy.is_empty() {
        store_proxy_password(settings, &legacy);
        return legacy;
    }
    if let Some(secret) = load_secret_proxy_password() {
        return secret;
    }
    SESSION_PROXY_PASSWORD
        .get_or_init(|| std::sync::Mutex::new(String::new()))
        .lock()
        .map(|g| g.clone())
        .unwrap_or_default()
}

pub fn store_proxy_password(settings: &gio::Settings, password: &str) {
    // Never persist plaintext proxy password in dconf/GSettings.
    if !settings.string("proxy-password").is_empty() {
        let _ = settings.set_string("proxy-password", "");
    }
    if let Ok(mut guard) = SESSION_PROXY_PASSWORD
        .get_or_init(|| std::sync::Mutex::new(String::new()))
        .lock()
    {
        *guard = password.to_string();
    }
    let _ = save_secret_proxy_password(password);
}

static SESSION_PROXY_PASSWORD: std::sync::OnceLock<std::sync::Mutex<String>> =
    std::sync::OnceLock::new();

fn secret_attributes() -> std::collections::HashMap<String, String> {
    let mut attrs = std::collections::HashMap::new();
    attrs.insert("application".to_string(), APP_ID.to_string());
    attrs.insert("key".to_string(), "proxy-password".to_string());
    attrs
}

fn load_secret_proxy_password() -> Option<String> {
    futures::executor::block_on(async {
        let conn = zbus::Connection::session().await.ok()?;
        let service = zbus::Proxy::new(
            &conn,
            "org.freedesktop.secrets",
            "/org/freedesktop/secrets",
            "org.freedesktop.Secret.Service",
        )
        .await
        .ok()?;
        let empty = zbus::zvariant::Value::from("");
        let (_out, session_path): (zbus::zvariant::OwnedValue, zbus::zvariant::OwnedObjectPath) =
            service.call("OpenSession", &("plain", &empty)).await.ok()?;
        let attrs = secret_attributes();
        let (mut unlocked, locked): (
            Vec<zbus::zvariant::OwnedObjectPath>,
            Vec<zbus::zvariant::OwnedObjectPath>,
        ) = service.call("SearchItems", &(&attrs,)).await.ok()?;
        if unlocked.is_empty() && !locked.is_empty() {
            let (now_unlocked, _prompt): (
                Vec<zbus::zvariant::OwnedObjectPath>,
                zbus::zvariant::OwnedObjectPath,
            ) = service.call("Unlock", &(&locked,)).await.ok()?;
            unlocked = now_unlocked;
        }
        let item_path = unlocked.first()?;
        let item = zbus::Proxy::new(
            &conn,
            "org.freedesktop.secrets",
            item_path.as_str(),
            "org.freedesktop.Secret.Item",
        )
        .await
        .ok()?;
        let (_sess, _params, value, _content_type): (
            zbus::zvariant::OwnedObjectPath,
            Vec<u8>,
            Vec<u8>,
            String,
        ) = item.call("GetSecret", &(&session_path,)).await.ok()?;
        String::from_utf8(value).ok()
    })
}

fn save_secret_proxy_password(password: &str) -> Result<(), zbus::Error> {
    futures::executor::block_on(async {
        let conn = zbus::Connection::session().await?;
        let service = zbus::Proxy::new(
            &conn,
            "org.freedesktop.secrets",
            "/org/freedesktop/secrets",
            "org.freedesktop.Secret.Service",
        )
        .await?;
        let attrs = secret_attributes();
        if password.is_empty() {
            let (unlocked, locked): (
                Vec<zbus::zvariant::OwnedObjectPath>,
                Vec<zbus::zvariant::OwnedObjectPath>,
            ) = service.call("SearchItems", &(&attrs,)).await?;
            for path in unlocked.into_iter().chain(locked.into_iter()) {
                if let Ok(item) = zbus::Proxy::new(
                    &conn,
                    "org.freedesktop.secrets",
                    path.as_str(),
                    "org.freedesktop.Secret.Item",
                )
                .await
                {
                    let _: Result<zbus::zvariant::OwnedObjectPath, _> =
                        item.call("Delete", &()).await;
                }
            }
            return Ok(());
        }

        let empty = zbus::zvariant::Value::from("");
        let (_out, session_path): (zbus::zvariant::OwnedValue, zbus::zvariant::OwnedObjectPath) =
            service.call("OpenSession", &("plain", &empty)).await?;

        let collection = zbus::Proxy::new(
            &conn,
            "org.freedesktop.secrets",
            "/org/freedesktop/secrets/aliases/default",
            "org.freedesktop.Secret.Collection",
        )
        .await?;

        let mut props: std::collections::HashMap<&str, zbus::zvariant::Value<'_>> =
            std::collections::HashMap::new();
        props.insert(
            "org.freedesktop.Secret.Item.Label",
            zbus::zvariant::Value::from("AnduinOS Torrent Client Proxy Password"),
        );
        props.insert(
            "org.freedesktop.Secret.Item.Attributes",
            zbus::zvariant::Value::from(attrs),
        );
        let secret = (
            session_path,
            Vec::<u8>::new(),
            password.as_bytes().to_vec(),
            "text/plain",
        );
        let _: (
            zbus::zvariant::OwnedObjectPath,
            zbus::zvariant::OwnedObjectPath,
        ) = collection
            .call("CreateItem", &(props, secret, true))
            .await?;
        Ok(())
    })
}

pub fn read_proxy_settings(settings: &gio::Settings) -> ProxySettings {
    ProxySettings {
        proxy_type: ProxyType::from_str_key(settings.string("proxy-type").as_str()),
        host: settings.string("proxy-host").to_string(),
        port: settings.int("proxy-port"),
        username: settings.string("proxy-username").to_string(),
        password: read_proxy_password(settings),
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
