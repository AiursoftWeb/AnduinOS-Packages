// SPDX-License-Identifier: GPL-3.0-or-later

use crate::bridge::ffi;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TorrentState {
    Checking,
    DownloadingMetadata,
    Downloading,
    Seeding,
    Paused,
    Queued,
    Error,
    Stalled,
}

impl TorrentState {
    pub fn from_u8(v: u8) -> Self {
        match v {
            0 => Self::Checking,
            1 => Self::DownloadingMetadata,
            2 => Self::Downloading,
            3 => Self::Seeding,
            4 => Self::Paused,
            5 => Self::Queued,
            6 => Self::Error,
            7 => Self::Stalled,
            _ => Self::Downloading,
        }
    }

    pub fn is_active(self) -> bool {
        matches!(
            self,
            Self::Checking
                | Self::DownloadingMetadata
                | Self::Downloading
                | Self::Seeding
                | Self::Stalled
        )
    }

    pub fn label(self) -> &'static str {
        match self {
            Self::Checking => "Checking",
            Self::DownloadingMetadata => "Fetching Metadata",
            Self::Downloading => "Downloading",
            Self::Seeding => "Seeding",
            Self::Paused => "Paused",
            Self::Queued => "Queued",
            Self::Error => "Error",
            Self::Stalled => "Stalled",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum FilePriority {
    Skip = 0,
    Low = 1,
    Normal = 4,
    High = 7,
}

impl FilePriority {
    pub fn from_u8(v: u8) -> Self {
        match v {
            0 => Self::Skip,
            1..=3 => Self::Low,
            4..=6 => Self::Normal,
            _ => Self::High,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum ProxyType {
    #[default]
    None,
    Socks5,
    Http,
}

impl ProxyType {
    pub fn from_str_key(s: &str) -> Self {
        match s {
            "socks5" => Self::Socks5,
            "http" => Self::Http,
            _ => Self::None,
        }
    }

    pub fn as_str_key(self) -> &'static str {
        match self {
            Self::None => "none",
            Self::Socks5 => "socks5",
            Self::Http => "http",
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct ProxySettings {
    pub proxy_type: ProxyType,
    pub host: String,
    pub port: i32,
    pub username: String,
    pub password: String,
    pub proxy_peer_connections: bool,
    pub proxy_hostnames: bool,
}

impl ProxySettings {
    pub(crate) fn to_ffi(&self) -> ffi::FfiProxyConfig {
        ffi::FfiProxyConfig {
            proxy_type: match self.proxy_type {
                ProxyType::None => 0,
                ProxyType::Socks5 => 1,
                ProxyType::Http => 2,
            },
            host: self.host.clone(),
            port: self.port,
            username: self.username.clone(),
            password: self.password.clone(),
            proxy_peer_connections: self.proxy_peer_connections,
            proxy_hostnames: self.proxy_hostnames,
        }
    }
}

#[derive(Debug, Clone)]
pub struct SessionConfig {
    pub download_limit: i32,
    pub upload_limit: i32,
    pub proxy: ProxySettings,
    pub enable_network_discovery: bool,
    pub listen_interfaces: String,
}

impl Default for SessionConfig {
    fn default() -> Self {
        Self {
            download_limit: 0,
            upload_limit: 0,
            proxy: ProxySettings::default(),
            enable_network_discovery: true,
            listen_interfaces: String::new(),
        }
    }
}

impl SessionConfig {
    pub(crate) fn to_ffi(&self) -> ffi::FfiSessionConfig {
        ffi::FfiSessionConfig {
            download_limit: self.download_limit.max(0),
            upload_limit: self.upload_limit.max(0),
            proxy: self.proxy.to_ffi(),
            enable_network_discovery: self.enable_network_discovery,
            listen_interfaces: self.listen_interfaces.clone(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct TorrentSummary {
    pub info_hash: String,
    pub name: String,
    pub state: TorrentState,
    pub progress: f64,
    pub total_size: i64,
    pub total_wanted: i64,
    pub total_done: i64,
    pub download_rate: i32,
    pub upload_rate: i32,
    pub total_uploaded: i64,
    pub ratio: f64,
    pub eta_secs: i64,
    pub num_peers: i32,
    pub num_seeds: i32,
    pub list_peers: i32,
    pub list_seeds: i32,
    pub added_time: i64,
    pub save_path: String,
    pub error_message: String,
    pub is_paused: bool,
    pub download_limit: i32,
    pub upload_limit: i32,
    pub magnet_uri: String,
}

impl From<ffi::FfiTorrentSummary> for TorrentSummary {
    fn from(v: ffi::FfiTorrentSummary) -> Self {
        Self {
            info_hash: v.info_hash,
            name: v.name,
            state: TorrentState::from_u8(v.state),
            progress: v.progress,
            total_size: v.total_size,
            total_wanted: v.total_wanted,
            total_done: v.total_done,
            download_rate: v.download_rate,
            upload_rate: v.upload_rate,
            total_uploaded: v.total_uploaded,
            ratio: v.ratio,
            eta_secs: v.eta_secs,
            num_peers: v.num_peers,
            num_seeds: v.num_seeds,
            list_peers: v.list_peers,
            list_seeds: v.list_seeds,
            added_time: v.added_time,
            save_path: v.save_path,
            error_message: v.error_message,
            is_paused: v.is_paused,
            download_limit: v.download_limit,
            upload_limit: v.upload_limit,
            magnet_uri: v.magnet_uri,
        }
    }
}

#[derive(Debug, Clone)]
pub struct FileEntry {
    pub index: i32,
    pub path: String,
    pub size: i64,
    pub progress: f64,
    pub priority: FilePriority,
}

#[derive(Debug, Clone)]
pub struct TrackerEntry {
    pub url: String,
    pub tier: i32,
    pub status: String,
    pub message: String,
    pub peers: i32,
    pub seeds: i32,
    pub leechers: i32,
}

#[derive(Debug, Clone)]
pub struct PeerEntry {
    pub ip: String,
    pub port: u16,
    pub client: String,
    pub progress: f64,
    pub download_rate: i32,
    pub upload_rate: i32,
    pub total_download: i64,
    pub total_upload: i64,
    pub flags: String,
}

#[derive(Debug, Clone)]
pub struct TorrentDetails {
    pub summary: TorrentSummary,
    pub num_pieces: i32,
    pub piece_length: i32,
    pub pieces_have: Vec<u8>,
    pub comment: String,
    pub creator: String,
    pub files: Vec<FileEntry>,
    pub trackers: Vec<TrackerEntry>,
    pub peers: Vec<PeerEntry>,
}

#[derive(Debug, Clone)]
pub struct PreviewFile {
    pub index: i32,
    pub path: String,
    pub size: i64,
}

#[derive(Debug, Clone)]
pub struct TorrentPreview {
    pub info_hash: String,
    pub name: String,
    pub total_size: i64,
    pub is_magnet: bool,
    pub files: Vec<PreviewFile>,
}

impl From<ffi::FfiTorrentPreview> for TorrentPreview {
    fn from(v: ffi::FfiTorrentPreview) -> Self {
        Self {
            info_hash: v.info_hash,
            name: v.name,
            total_size: v.total_size,
            is_magnet: v.is_magnet,
            files: v
                .files
                .into_iter()
                .map(|f| PreviewFile {
                    index: f.index,
                    path: f.path,
                    size: f.size,
                })
                .collect(),
        }
    }
}

#[derive(Debug, Clone)]
pub enum EngineEvent {
    Snapshot {
        torrents: Vec<TorrentSummary>,
        selected_details: Option<TorrentDetails>,
    },
    TorrentFinished {
        info_hash: String,
        name: String,
        save_path: String,
        auto_seeded: bool,
    },
    MetadataReceived {
        info_hash: String,
        name: String,
    },
    Error {
        info_hash: String,
        name: String,
        message: String,
    },
}
