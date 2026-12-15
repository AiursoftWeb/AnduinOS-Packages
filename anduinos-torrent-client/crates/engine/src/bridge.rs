// SPDX-License-Identifier: GPL-3.0-or-later

#[cxx::bridge(namespace = "anduinos_torrent")]
pub mod ffi {
    #[derive(Debug, Clone)]
    struct FfiProxyConfig {
        /// 0 = None, 1 = SOCKS5, 2 = HTTP
        proxy_type: u8,
        host: String,
        port: i32,
        username: String,
        password: String,
        proxy_peer_connections: bool,
        proxy_hostnames: bool,
    }

    #[derive(Debug, Clone)]
    struct FfiSessionConfig {
        download_limit: i32,
        upload_limit: i32,
        proxy: FfiProxyConfig,
        enable_network_discovery: bool,
        listen_interfaces: String,
    }

    #[derive(Debug, Clone)]
    struct FfiTorrentSummary {
        info_hash: String,
        name: String,
        /// 0=Checking, 1=DownloadingMetadata, 2=Downloading, 3=Seeding, 4=Paused, 5=Queued, 6=Error
        state: u8,
        progress: f64,
        total_size: i64,
        total_wanted: i64,
        total_done: i64,
        download_rate: i32,
        upload_rate: i32,
        total_uploaded: i64,
        ratio: f64,
        eta_secs: i64,
        num_peers: i32,
        num_seeds: i32,
        list_peers: i32,
        list_seeds: i32,
        added_time: i64,
        save_path: String,
        error_message: String,
        is_paused: bool,
        download_limit: i32,
        upload_limit: i32,
        magnet_uri: String,
    }

    #[derive(Debug, Clone)]
    struct FfiFileEntry {
        index: i32,
        path: String,
        size: i64,
        progress: f64,
        priority: u8,
    }

    #[derive(Debug, Clone)]
    struct FfiTrackerEntry {
        url: String,
        tier: i32,
        status: String,
        message: String,
        peers: i32,
        seeds: i32,
        leechers: i32,
    }

    #[derive(Debug, Clone)]
    struct FfiPeerEntry {
        ip: String,
        port: u16,
        client: String,
        progress: f64,
        download_rate: i32,
        upload_rate: i32,
        total_download: i64,
        total_upload: i64,
        flags: String,
    }

    #[derive(Debug, Clone)]
    struct FfiTorrentDetails {
        found: bool,
        summary: FfiTorrentSummary,
        num_pieces: i32,
        piece_length: i32,
        pieces_have: Vec<u8>,
        comment: String,
        creator: String,
        files: Vec<FfiFileEntry>,
        trackers: Vec<FfiTrackerEntry>,
        peers: Vec<FfiPeerEntry>,
    }

    #[derive(Debug, Clone)]
    struct FfiPreviewFile {
        index: i32,
        path: String,
        size: i64,
    }

    #[derive(Debug, Clone)]
    struct FfiTorrentPreview {
        info_hash: String,
        name: String,
        total_size: i64,
        is_magnet: bool,
        files: Vec<FfiPreviewFile>,
    }

    #[derive(Debug, Clone)]
    struct FfiEngineEvent {
        /// 0 = TorrentFinished, 1 = MetadataReceived, 2 = Error
        kind: u8,
        info_hash: String,
        name: String,
        message: String,
    }

    unsafe extern "C++" {
        include!("engine_bridge.hpp");

        type LibtorrentSession;

        fn create_session(
            resume_dir: &str,
            config: &FfiSessionConfig,
        ) -> Result<UniquePtr<LibtorrentSession>>;
        fn inspect_torrent_file(torrent_path: &str) -> Result<FfiTorrentPreview>;
        fn inspect_magnet_uri(magnet_uri: &str) -> Result<FfiTorrentPreview>;

        fn apply_global_limits(
            self: Pin<&mut LibtorrentSession>,
            download_bytes_per_sec: i32,
            upload_bytes_per_sec: i32,
        );
        fn apply_proxy(self: Pin<&mut LibtorrentSession>, proxy: &FfiProxyConfig);

        fn add_magnet(
            self: Pin<&mut LibtorrentSession>,
            magnet_uri: &str,
            save_path: &str,
            start_paused: bool,
            auto_seed: bool,
        ) -> Result<String>;

        fn add_torrent_file(
            self: Pin<&mut LibtorrentSession>,
            torrent_path: &str,
            save_path: &str,
            file_priorities: &[u8],
            start_paused: bool,
            auto_seed: bool,
        ) -> Result<String>;

        fn pause_torrent(self: Pin<&mut LibtorrentSession>, info_hash: &str);
        fn resume_torrent(self: Pin<&mut LibtorrentSession>, info_hash: &str);
        fn force_recheck(self: Pin<&mut LibtorrentSession>, info_hash: &str);
        fn force_reannounce(self: Pin<&mut LibtorrentSession>, info_hash: &str);
        fn redownload_torrent(self: Pin<&mut LibtorrentSession>, info_hash: &str) -> Result<()>;
        fn remove_torrent(self: Pin<&mut LibtorrentSession>, info_hash: &str, delete_files: bool);

        fn set_torrent_limits(
            self: Pin<&mut LibtorrentSession>,
            info_hash: &str,
            download_bytes_per_sec: i32,
            upload_bytes_per_sec: i32,
        );
        fn set_file_priority(
            self: Pin<&mut LibtorrentSession>,
            info_hash: &str,
            file_index: i32,
            priority: u8,
        );
        fn add_tracker(self: Pin<&mut LibtorrentSession>, info_hash: &str, url: &str, tier: i32);
        fn remove_tracker(self: Pin<&mut LibtorrentSession>, info_hash: &str, url: &str);

        fn poll_events(self: Pin<&mut LibtorrentSession>) -> Vec<FfiEngineEvent>;
        fn list_torrents(self: Pin<&mut LibtorrentSession>) -> Vec<FfiTorrentSummary>;
        fn get_torrent_details(
            self: Pin<&mut LibtorrentSession>,
            info_hash: &str,
        ) -> FfiTorrentDetails;

        fn save_resume_data_periodic(self: Pin<&mut LibtorrentSession>);
        fn shutdown(self: Pin<&mut LibtorrentSession>);
    }
}
