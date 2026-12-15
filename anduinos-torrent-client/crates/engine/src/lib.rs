// SPDX-License-Identifier: GPL-3.0-or-later

mod bridge;
pub mod types;

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::{mpsc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use async_channel::{Receiver, Sender};
use log::{error, info, warn};

use crate::bridge::ffi;
pub use crate::types::*;

enum EngineCommand {
    ApplyGlobalLimits {
        download_bps: i32,
        upload_bps: i32,
    },
    ApplyProxy(ProxySettings),
    AddMagnet {
        uri: String,
        save_path: String,
        start_paused: bool,
        auto_seed: bool,
        reply: mpsc::Sender<Result<String, String>>,
    },
    AddTorrentFile {
        path: String,
        save_path: String,
        priorities: Vec<u8>,
        start_paused: bool,
        auto_seed: bool,
        reply: mpsc::Sender<Result<String, String>>,
    },
    Pause(String),
    Resume(String),
    ForceRecheck(String),
    ForceReannounce(String),
    Redownload(String),
    Remove {
        info_hash: String,
        delete_files: bool,
    },
    SetTorrentLimits {
        info_hash: String,
        download_bps: i32,
        upload_bps: i32,
    },
    SetFilePriority {
        info_hash: String,
        file_index: i32,
        priority: FilePriority,
    },
    AddTracker {
        info_hash: String,
        url: String,
        tier: i32,
    },
    RemoveTracker {
        info_hash: String,
        url: String,
    },
    WatchDetails(Option<String>),
    RefreshNow,
    Shutdown(mpsc::Sender<()>),
}

pub struct TorrentEngine {
    cmd_tx: mpsc::Sender<EngineCommand>,
    event_rx: Receiver<EngineEvent>,
    worker: Mutex<Option<JoinHandle<()>>>,
}

impl TorrentEngine {
    pub fn start(resume_dir: PathBuf) -> Result<Self, String> {
        Self::start_with_config(resume_dir, SessionConfig::default())
    }

    pub fn start_with_config(resume_dir: PathBuf, config: SessionConfig) -> Result<Self, String> {
        let resume_str = resume_dir
            .to_str()
            .ok_or_else(|| "Resume directory path is not valid UTF-8".to_string())?
            .to_string();

        let (cmd_tx, cmd_rx) = mpsc::channel::<EngineCommand>();
        let (event_tx, event_rx) = async_channel::unbounded::<EngineEvent>();
        let (init_tx, init_rx) = mpsc::channel::<Result<(), String>>();

        let worker = thread::Builder::new()
            .name("libtorrent-engine".to_string())
            .spawn(move || {
                run_engine_loop(resume_str, config, cmd_rx, event_tx, init_tx);
            })
            .map_err(|e| format!("Failed to spawn engine thread: {e}"))?;

        match init_rx.recv() {
            Ok(Ok(())) => Ok(Self {
                cmd_tx,
                event_rx,
                worker: Mutex::new(Some(worker)),
            }),
            Ok(Err(e)) => {
                let _ = worker.join();
                Err(e)
            }
            Err(e) => {
                let _ = worker.join();
                Err(format!("Engine thread terminated during startup: {e}"))
            }
        }
    }

    pub fn event_receiver(&self) -> Receiver<EngineEvent> {
        self.event_rx.clone()
    }

    pub fn inspect_torrent_file(path: &str) -> Result<TorrentPreview, String> {
        ffi::inspect_torrent_file(path)
            .map(TorrentPreview::from)
            .map_err(|e| e.to_string())
    }

    pub fn inspect_magnet_uri(uri: &str) -> Result<TorrentPreview, String> {
        ffi::inspect_magnet_uri(uri)
            .map(TorrentPreview::from)
            .map_err(|e| e.to_string())
    }

    pub fn apply_global_limits(&self, download_bps: i32, upload_bps: i32) {
        let _ = self.cmd_tx.send(EngineCommand::ApplyGlobalLimits {
            download_bps,
            upload_bps,
        });
    }

    pub fn apply_proxy(&self, proxy: ProxySettings) {
        let _ = self.cmd_tx.send(EngineCommand::ApplyProxy(proxy));
    }

    pub fn add_magnet(
        &self,
        uri: String,
        save_path: String,
        start_paused: bool,
        auto_seed: bool,
    ) -> Result<String, String> {
        let (reply, rx) = mpsc::channel();
        self.cmd_tx
            .send(EngineCommand::AddMagnet {
                uri,
                save_path,
                start_paused,
                auto_seed,
                reply,
            })
            .map_err(|_| "Engine thread is not running".to_string())?;
        rx.recv()
            .map_err(|_| "Engine failed to respond".to_string())?
    }

    pub fn add_torrent_file(
        &self,
        path: String,
        save_path: String,
        priorities: Vec<FilePriority>,
        start_paused: bool,
        auto_seed: bool,
    ) -> Result<String, String> {
        let (reply, rx) = mpsc::channel();
        let raw_priorities: Vec<u8> = priorities.into_iter().map(|p| p as u8).collect();
        self.cmd_tx
            .send(EngineCommand::AddTorrentFile {
                path,
                save_path,
                priorities: raw_priorities,
                start_paused,
                auto_seed,
                reply,
            })
            .map_err(|_| "Engine thread is not running".to_string())?;
        rx.recv()
            .map_err(|_| "Engine failed to respond".to_string())?
    }

    pub fn pause_torrent(&self, info_hash: impl Into<String>) {
        let _ = self.cmd_tx.send(EngineCommand::Pause(info_hash.into()));
    }

    pub fn resume_torrent(&self, info_hash: impl Into<String>) {
        let _ = self.cmd_tx.send(EngineCommand::Resume(info_hash.into()));
    }

    pub fn force_recheck(&self, info_hash: impl Into<String>) {
        let _ = self
            .cmd_tx
            .send(EngineCommand::ForceRecheck(info_hash.into()));
    }

    pub fn force_reannounce(&self, info_hash: impl Into<String>) {
        let _ = self
            .cmd_tx
            .send(EngineCommand::ForceReannounce(info_hash.into()));
    }

    pub fn redownload_torrent(&self, info_hash: impl Into<String>) {
        let _ = self
            .cmd_tx
            .send(EngineCommand::Redownload(info_hash.into()));
    }

    pub fn remove_torrent(&self, info_hash: impl Into<String>, delete_files: bool) {
        let _ = self.cmd_tx.send(EngineCommand::Remove {
            info_hash: info_hash.into(),
            delete_files,
        });
    }

    pub fn set_torrent_limits(
        &self,
        info_hash: impl Into<String>,
        download_bps: i32,
        upload_bps: i32,
    ) {
        let _ = self.cmd_tx.send(EngineCommand::SetTorrentLimits {
            info_hash: info_hash.into(),
            download_bps,
            upload_bps,
        });
    }

    pub fn set_file_priority(
        &self,
        info_hash: impl Into<String>,
        file_index: i32,
        priority: FilePriority,
    ) {
        let _ = self.cmd_tx.send(EngineCommand::SetFilePriority {
            info_hash: info_hash.into(),
            file_index,
            priority,
        });
    }

    pub fn add_tracker(&self, info_hash: impl Into<String>, url: impl Into<String>, tier: i32) {
        let _ = self.cmd_tx.send(EngineCommand::AddTracker {
            info_hash: info_hash.into(),
            url: url.into(),
            tier,
        });
    }

    pub fn remove_tracker(&self, info_hash: impl Into<String>, url: impl Into<String>) {
        let _ = self.cmd_tx.send(EngineCommand::RemoveTracker {
            info_hash: info_hash.into(),
            url: url.into(),
        });
    }

    pub fn watch_details(&self, info_hash: Option<String>) {
        let _ = self.cmd_tx.send(EngineCommand::WatchDetails(info_hash));
    }

    pub fn refresh_now(&self) {
        let _ = self.cmd_tx.send(EngineCommand::RefreshNow);
    }

    pub fn shutdown(&self) {
        let (tx, rx) = mpsc::channel();
        if self.cmd_tx.send(EngineCommand::Shutdown(tx)).is_ok() {
            let _ = rx.recv_timeout(Duration::from_secs(7));
        }
        if let Ok(mut guard) = self.worker.lock() {
            if let Some(handle) = guard.take() {
                let _ = handle.join();
            }
        }
    }
}

impl Drop for TorrentEngine {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn convert_details(raw: ffi::FfiTorrentDetails) -> Option<TorrentDetails> {
    if !raw.found {
        return None;
    }
    Some(TorrentDetails {
        summary: raw.summary.into(),
        num_pieces: raw.num_pieces,
        piece_length: raw.piece_length,
        pieces_have: raw.pieces_have,
        comment: raw.comment,
        creator: raw.creator,
        files: raw
            .files
            .into_iter()
            .map(|f| FileEntry {
                index: f.index,
                path: f.path,
                size: f.size,
                progress: f.progress,
                priority: FilePriority::from_u8(f.priority),
            })
            .collect(),
        trackers: raw
            .trackers
            .into_iter()
            .map(|t| TrackerEntry {
                url: t.url,
                tier: t.tier,
                status: t.status,
                message: t.message,
                peers: t.peers,
                seeds: t.seeds,
                leechers: t.leechers,
            })
            .collect(),
        peers: raw
            .peers
            .into_iter()
            .map(|p| PeerEntry {
                ip: p.ip,
                port: p.port,
                client: p.client,
                progress: p.progress,
                download_rate: p.download_rate,
                upload_rate: p.upload_rate,
                total_download: p.total_download,
                total_upload: p.total_upload,
                flags: p.flags,
            })
            .collect(),
    })
}

fn run_engine_loop(
    resume_dir: String,
    config: SessionConfig,
    cmd_rx: mpsc::Receiver<EngineCommand>,
    event_tx: Sender<EngineEvent>,
    init_tx: mpsc::Sender<Result<(), String>>,
) {
    let ffi_config = config.to_ffi();
    let mut session = match ffi::create_session(&resume_dir, &ffi_config) {
        Ok(s) => {
            let _ = init_tx.send(Ok(()));
            s
        }
        Err(e) => {
            let msg = format!("Failed to initialize libtorrent session: {e}");
            error!("{msg}");
            let _ = init_tx.send(Err(msg));
            return;
        }
    };

    info!("libtorrent session started (resume dir: {resume_dir})");

    let mut watched_hash: Option<String> = None;
    let mut last_snapshot = Instant::now() - Duration::from_secs(2);
    let mut last_resume_flush = Instant::now();
    let mut zero_dl_since: HashMap<String, Instant> = HashMap::new();
    let snapshot_interval = Duration::from_millis(1000);
    let resume_flush_interval = Duration::from_secs(30);
    let stall_threshold = Duration::from_secs(30);

    loop {
        let mut dirty = false;
        let timeout = Duration::from_millis(150);

        match cmd_rx.recv_timeout(timeout) {
            Ok(cmd) => {
                if handle_command(
                    session.pin_mut(),
                    cmd,
                    &mut watched_hash,
                    &mut dirty,
                ) {
                    break;
                }
                while let Ok(next_cmd) = cmd_rx.try_recv() {
                    if handle_command(
                        session.pin_mut(),
                        next_cmd,
                        &mut watched_hash,
                        &mut dirty,
                    ) {
                        return;
                    }
                }
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                session.pin_mut().shutdown();
                break;
            }
        }

        // Poll libtorrent alerts
        let alerts = session.pin_mut().poll_events();
        for ev in alerts {
            match ev.kind {
                0 | 3 => {
                    let _ = event_tx.try_send(EngineEvent::TorrentFinished {
                        info_hash: ev.info_hash,
                        name: ev.name,
                        save_path: ev.message,
                        auto_seeded: ev.kind == 0,
                    });
                    dirty = true;
                }
                1 => {
                    let _ = event_tx.try_send(EngineEvent::MetadataReceived {
                        info_hash: ev.info_hash,
                        name: ev.name,
                    });
                    dirty = true;
                }
                2 => {
                    warn!("Torrent error ({}): {}", ev.name, ev.message);
                    let _ = event_tx.try_send(EngineEvent::Error {
                        info_hash: ev.info_hash,
                        name: ev.name,
                        message: ev.message,
                    });
                    dirty = true;
                }
                _ => {}
            }
        }

        if last_resume_flush.elapsed() >= resume_flush_interval {
            session.pin_mut().save_resume_data_periodic();
            last_resume_flush = Instant::now();
        }

        if dirty || last_snapshot.elapsed() >= snapshot_interval {
            let now = Instant::now();
            let mut active_hashes = HashSet::new();
            let mut torrents: Vec<TorrentSummary> = session
                .pin_mut()
                .list_torrents()
                .into_iter()
                .map(TorrentSummary::from)
                .collect();

            for t in &mut torrents {
                active_hashes.insert(t.info_hash.clone());
                let is_incomplete = t.total_wanted == 0 || t.total_done < t.total_wanted;
                let is_trying_to_download = !t.is_paused
                    && is_incomplete
                    && matches!(
                        t.state,
                        TorrentState::Downloading | TorrentState::DownloadingMetadata
                    );
                if is_trying_to_download && t.download_rate <= 0 {
                    let since = *zero_dl_since.entry(t.info_hash.clone()).or_insert(now);
                    if now.duration_since(since) >= stall_threshold {
                        t.state = TorrentState::Stalled;
                    }
                } else {
                    zero_dl_since.remove(&t.info_hash);
                }
            }
            zero_dl_since.retain(|k, _| active_hashes.contains(k));

            let mut selected_details = watched_hash.as_deref().and_then(|hash| {
                convert_details(session.pin_mut().get_torrent_details(hash))
            });
            if let Some(ref mut det) = selected_details {
                if let Some(matched) = torrents.iter().find(|t| t.info_hash == det.summary.info_hash)
                {
                    det.summary.state = matched.state;
                }
            }

            let _ = event_tx.try_send(EngineEvent::Snapshot {
                torrents,
                selected_details,
            });
            last_snapshot = now;
        }
    }

    info!("libtorrent engine thread exited cleanly");
}

fn handle_command(
    session: std::pin::Pin<&mut ffi::LibtorrentSession>,
    cmd: EngineCommand,
    watched_hash: &mut Option<String>,
    dirty: &mut bool,
) -> bool {
    match cmd {
        EngineCommand::ApplyGlobalLimits {
            download_bps,
            upload_bps,
        } => {
            session.apply_global_limits(download_bps, upload_bps);
        }
        EngineCommand::ApplyProxy(proxy) => {
            let cfg = proxy.to_ffi();
            session.apply_proxy(&cfg);
        }
        EngineCommand::AddMagnet {
            uri,
            save_path,
            start_paused,
            auto_seed,
            reply,
        } => {
            let res = session
                .add_magnet(&uri, &save_path, start_paused, auto_seed)
                .map_err(|e| e.to_string());
            if res.is_ok() {
                *dirty = true;
            }
            let _ = reply.send(res);
        }
        EngineCommand::AddTorrentFile {
            path,
            save_path,
            priorities,
            start_paused,
            auto_seed,
            reply,
        } => {
            let res = session
                .add_torrent_file(&path, &save_path, &priorities, start_paused, auto_seed)
                .map_err(|e| e.to_string());
            if res.is_ok() {
                *dirty = true;
            }
            let _ = reply.send(res);
        }
        EngineCommand::Pause(hash) => {
            session.pause_torrent(&hash);
            *dirty = true;
        }
        EngineCommand::Resume(hash) => {
            session.resume_torrent(&hash);
            *dirty = true;
        }
        EngineCommand::ForceRecheck(hash) => {
            session.force_recheck(&hash);
            *dirty = true;
        }
        EngineCommand::ForceReannounce(hash) => {
            session.force_reannounce(&hash);
            *dirty = true;
        }
        EngineCommand::Redownload(hash) => {
            if let Err(err) = session.redownload_torrent(&hash) {
                warn!("Failed to redownload torrent {hash}: {err}");
            }
            *dirty = true;
        }
        EngineCommand::Remove {
            info_hash,
            delete_files,
        } => {
            if watched_hash.as_deref() == Some(info_hash.as_str()) {
                *watched_hash = None;
            }
            session.remove_torrent(&info_hash, delete_files);
            *dirty = true;
        }
        EngineCommand::SetTorrentLimits {
            info_hash,
            download_bps,
            upload_bps,
        } => {
            session.set_torrent_limits(&info_hash, download_bps, upload_bps);
            *dirty = true;
        }
        EngineCommand::SetFilePriority {
            info_hash,
            file_index,
            priority,
        } => {
            session.set_file_priority(&info_hash, file_index, priority as u8);
            *dirty = true;
        }
        EngineCommand::AddTracker {
            info_hash,
            url,
            tier,
        } => {
            session.add_tracker(&info_hash, &url, tier);
            *dirty = true;
        }
        EngineCommand::RemoveTracker { info_hash, url } => {
            session.remove_tracker(&info_hash, &url);
            *dirty = true;
        }
        EngineCommand::WatchDetails(hash) => {
            *watched_hash = hash;
            *dirty = true;
        }
        EngineCommand::RefreshNow => {
            *dirty = true;
        }
        EngineCommand::Shutdown(ack) => {
            session.shutdown();
            let _ = ack.send(());
            return true;
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static TEST_COUNTER: AtomicU64 = AtomicU64::new(1);

    fn unique_test_dir(tag: &str) -> PathBuf {
        let n = TEST_COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "anduinos-torrent-test-{}-{}-{}",
            std::process::id(),
            tag,
            n
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("create temp test dir");
        dir
    }

    fn offline_test_config() -> SessionConfig {
        SessionConfig {
            download_limit: 0,
            upload_limit: 0,
            proxy: ProxySettings::default(),
            enable_network_discovery: false,
            listen_interfaces: "127.0.0.1:0".to_string(),
        }
    }

    fn bencode_bytes(data: &[u8]) -> Vec<u8> {
        let mut out = format!("{}:", data.len()).into_bytes();
        out.extend_from_slice(data);
        out
    }

    /// Build a minimal valid bencoded single-file or multi-file .torrent payload.
    /// Allows raw non-UTF-8 byte slices in name/comment/creator/paths to test FFI safety.
    fn make_raw_torrent(
        name: &[u8],
        comment: &[u8],
        creator: &[u8],
        files: Option<&[(&[u8], usize)]>,
        single_len: usize,
    ) -> Vec<u8> {
        let piece_len = 16384usize;
        let total_len: usize = match files {
            Some(list) => list.iter().map(|(_, len)| *len).sum(),
            None => single_len,
        };
        let num_pieces = (total_len.max(1) + piece_len - 1) / piece_len;
        let pieces = vec![0x42u8; num_pieces * 20];

        let mut info = Vec::new();
        info.push(b'd');
        if let Some(list) = files {
            info.extend_from_slice(&bencode_bytes(b"files"));
            info.push(b'l');
            for (path_part, len) in list {
                info.push(b'd');
                info.extend_from_slice(&bencode_bytes(b"length"));
                info.extend_from_slice(format!("i{len}e").as_bytes());
                info.extend_from_slice(&bencode_bytes(b"path"));
                info.push(b'l');
                info.extend_from_slice(&bencode_bytes(path_part));
                info.push(b'e');
                info.push(b'e');
            }
            info.push(b'e');
        } else {
            info.extend_from_slice(&bencode_bytes(b"length"));
            info.extend_from_slice(format!("i{single_len}e").as_bytes());
        }
        info.extend_from_slice(&bencode_bytes(b"name"));
        info.extend_from_slice(&bencode_bytes(name));
        info.extend_from_slice(&bencode_bytes(b"piece length"));
        info.extend_from_slice(format!("i{piece_len}e").as_bytes());
        info.extend_from_slice(&bencode_bytes(b"pieces"));
        info.extend_from_slice(&bencode_bytes(&pieces));
        info.push(b'e');

        let mut root = Vec::new();
        root.push(b'd');
        if !comment.is_empty() {
            root.extend_from_slice(&bencode_bytes(b"comment"));
            root.extend_from_slice(&bencode_bytes(comment));
        }
        if !creator.is_empty() {
            root.extend_from_slice(&bencode_bytes(b"created by"));
            root.extend_from_slice(&bencode_bytes(creator));
        }
        root.extend_from_slice(&bencode_bytes(b"info"));
        root.extend_from_slice(&info);
        root.push(b'e');
        root
    }

    fn wait_for_snapshot<F>(
        engine: &TorrentEngine,
        timeout: Duration,
        mut predicate: F,
    ) -> Option<(Vec<TorrentSummary>, Option<TorrentDetails>)>
    where
        F: FnMut(&[TorrentSummary], &Option<TorrentDetails>) -> bool,
    {
        let rx = engine.event_receiver();
        let deadline = Instant::now() + timeout;
        engine.refresh_now();
        while Instant::now() < deadline {
            if let Ok(EngineEvent::Snapshot {
                torrents,
                selected_details,
            }) = rx.try_recv()
            {
                if predicate(&torrents, &selected_details) {
                    return Some((torrents, selected_details));
                }
            } else {
                thread::sleep(Duration::from_millis(40));
            }
        }
        None
    }

    #[test]
    fn test_inspect_magnet_uri() {
        let uri = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=AnduinOS-ISO";
        let preview = TorrentEngine::inspect_magnet_uri(uri).expect("valid magnet");
        assert!(preview.is_magnet);
        assert_eq!(preview.name, "AnduinOS-ISO");
        assert_eq!(
            preview.info_hash,
            "0123456789abcdef0123456789abcdef01234567"
        );
    }

    #[test]
    fn test_inspect_v2_magnet_uri_preserves_full_sha256_hash() {
        let v2_hash = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
        let uri = format!("magnet:?xt=urn:btmh:1220{v2_hash}&dn=V2Sample");
        let preview = TorrentEngine::inspect_magnet_uri(&uri).expect("valid v2 magnet");
        assert!(preview.is_magnet);
        assert_eq!(preview.name, "V2Sample");
        assert_eq!(preview.info_hash, v2_hash);
    }

    #[test]
    fn test_inspect_invalid_magnet_fails() {
        assert!(TorrentEngine::inspect_magnet_uri("https://example.com").is_err());
    }

    #[test]
    fn test_non_utf8_torrent_metadata_converts_lossily_without_aborting() {
        let tmp = unique_test_dir("nonutf8");
        let torrent_path = tmp.join("gbk.torrent");
        // Raw invalid UTF-8 bytes (e.g. GBK / Latin-1) in name, comment, creator, and filename
        let raw = make_raw_torrent(
            b"Archive-\xD6\xD0\xCE\xC4",
            b"Comment-\xFF\xFE\x80",
            b"Creator-\xC0\xAF",
            Some(&[(b"track-\xB0\xA1.bin", 1024)]),
            0,
        );
        std::fs::write(&torrent_path, raw).expect("write torrent");

        let preview = TorrentEngine::inspect_torrent_file(torrent_path.to_str().unwrap())
            .expect("inspect non-utf8 torrent");
        assert!(preview.name.starts_with("Archive-"));
        assert_eq!(preview.files.len(), 1);
        assert!(preview.files[0].path.contains("track-"));

        // Non-UTF-8 percent-encoded magnet dn= must also convert lossily instead of aborting
        let mag_preview = TorrentEngine::inspect_magnet_uri(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Bad%FF%FEName",
        )
        .expect("inspect non-utf8 magnet");
        assert!(mag_preview.name.contains('\u{FFFD}'));

        let engine = TorrentEngine::start_with_config(tmp.join("resume"), offline_test_config())
            .expect("start engine");
        let hash = engine
            .add_torrent_file(
                torrent_path.to_string_lossy().into_owned(),
                tmp.join("downloads").to_string_lossy().into_owned(),
                vec![FilePriority::Normal],
                true,
                true,
            )
            .expect("add non-utf8 torrent");
        engine.watch_details(Some(hash.clone()));

        let (_, details) = wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, det| {
            torrents.iter().any(|t| t.info_hash == hash)
                && det
                    .as_ref()
                    .is_some_and(|d| d.summary.info_hash == hash && !d.files.is_empty())
        })
        .expect("received snapshot with non-utf8 details");

        let det = details.expect("details present");
        assert!(det.summary.name.starts_with("Archive-"));
        assert!(det.comment.starts_with("Comment-"));
        assert!(det.creator.starts_with("Creator-"));
        assert!(det.files[0].path.contains("track-"));

        // Adding a non-UTF-8 magnet URI into the live session exercises non-Result FFI
        // list_torrents() / get_torrent_details() paths that would std::abort() without lossy UTF-8.
        let mag_hash = engine
            .add_magnet(
                "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Bad%FF%FEName"
                    .to_string(),
                tmp.join("downloads").to_string_lossy().into_owned(),
                true,
                true,
            )
            .expect("add non-utf8 magnet");
        engine.watch_details(Some(mag_hash.clone()));

        let (_, mag_details) =
            wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, det| {
                torrents
                    .iter()
                    .any(|t| t.info_hash == mag_hash && t.name.contains('\u{FFFD}'))
                    && det
                        .as_ref()
                        .is_some_and(|d| d.summary.info_hash == mag_hash)
            })
            .expect("received snapshot for non-utf8 magnet without aborting");
        assert!(mag_details.unwrap().summary.name.contains('\u{FFFD}'));

        engine.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_torrent_file_priorities_limits_trackers_and_restart_persistence() {
        let tmp = unique_test_dir("persist");
        let resume_dir = tmp.join("resume");
        let save_dir = tmp.join("downloads");
        let torrent_path = tmp.join("multi.torrent");
        let raw = make_raw_torrent(
            b"MultiBundle",
            b"Test bundle",
            b"TestSuite",
            Some(&[(b"first.bin", 8192), (b"second.bin", 8192)]),
            0,
        );
        std::fs::write(&torrent_path, raw).expect("write multi torrent");

        let hash = {
            let engine = TorrentEngine::start_with_config(resume_dir.clone(), offline_test_config())
                .expect("start engine 1");
            let hash = engine
                .add_torrent_file(
                    torrent_path.to_string_lossy().into_owned(),
                    save_dir.to_string_lossy().into_owned(),
                    vec![FilePriority::Normal, FilePriority::Skip],
                    true,
                    false,
                )
                .expect("add multi torrent");

            engine.set_torrent_limits(&hash, 256 * 1024, 128 * 1024);
            engine.add_tracker(&hash, "http://127.0.0.1:9999/announce", 0);
            engine.set_file_priority(&hash, 0, FilePriority::High);
            engine.watch_details(Some(hash.clone()));

            let (_, details) =
                wait_for_snapshot(&engine, Duration::from_secs(5), |_, det| {
                    det.as_ref().is_some_and(|d| {
                        d.summary.info_hash == hash
                            && d.summary.download_limit == 256 * 1024
                            && d.files.len() == 2
                            && d.files[0].priority == FilePriority::High
                            && d.files[1].priority == FilePriority::Skip
                            && d.trackers
                                .iter()
                                .any(|t| t.url == "http://127.0.0.1:9999/announce")
                    })
                })
                .expect("initial state applied");
            assert!(details.unwrap().summary.is_paused);

            engine.shutdown();
            hash
        };

        assert!(resume_dir.join(format!("{hash}.resume")).is_file());
        assert!(resume_dir.join(format!("{hash}.torrent")).is_file());
        assert!(std::fs::read_to_string(resume_dir.join("no_seed.list"))
            .unwrap_or_default()
            .contains(&hash));

        // Restart a fresh engine against the same resume_dir and verify state persisted
        let engine2 = TorrentEngine::start_with_config(resume_dir.clone(), offline_test_config())
            .expect("start engine 2");
        engine2.watch_details(Some(hash.clone()));
        let (_, details2) = wait_for_snapshot(&engine2, Duration::from_secs(5), |torrents, det| {
            torrents.iter().any(|t| t.info_hash == hash)
                && det
                    .as_ref()
                    .is_some_and(|d| d.summary.info_hash == hash && d.files.len() == 2)
        })
        .expect("torrent restored after restart");

        let det2 = details2.unwrap();
        assert!(det2.summary.is_paused);
        assert_eq!(det2.summary.download_limit, 256 * 1024);
        assert_eq!(det2.summary.upload_limit, 128 * 1024);
        assert_eq!(det2.files[0].priority, FilePriority::High);
        assert_eq!(det2.files[1].priority, FilePriority::Skip);
        assert!(det2
            .trackers
            .iter()
            .any(|t| t.url == "http://127.0.0.1:9999/announce"));

        // Removing cleans up resume/torrent/no_seed state
        engine2.remove_torrent(&hash, false);
        wait_for_snapshot(&engine2, Duration::from_secs(5), |torrents, _| {
            torrents.is_empty()
        })
        .expect("torrent removed");
        assert!(!resume_dir.join(format!("{hash}.resume")).exists());
        assert!(!resume_dir.join(format!("{hash}.torrent")).exists());
        assert!(!std::fs::read_to_string(resume_dir.join("no_seed.list"))
            .unwrap_or_default()
            .contains(&hash));

        engine2.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_redownload_async_deletes_old_file_and_readds_cleanly() {
        let tmp = unique_test_dir("redownload");
        let resume_dir = tmp.join("resume");
        let save_dir = tmp.join("downloads");
        std::fs::create_dir_all(&save_dir).expect("create save dir");

        let payload_path = save_dir.join("payload.bin");
        std::fs::write(&payload_path, vec![0xAAu8; 4096]).expect("write existing payload");

        let torrent_path = tmp.join("single.torrent");
        let raw = make_raw_torrent(b"payload.bin", b"", b"", None, 4096);
        std::fs::write(&torrent_path, raw).expect("write single torrent");

        let engine = TorrentEngine::start_with_config(resume_dir, offline_test_config())
            .expect("start engine");
        let hash = engine
            .add_torrent_file(
                torrent_path.to_string_lossy().into_owned(),
                save_dir.to_string_lossy().into_owned(),
                vec![FilePriority::Normal],
                true,
                true,
            )
            .expect("add torrent");

        wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, _| {
            torrents.iter().any(|t| t.info_hash == hash)
        })
        .expect("torrent present before redownload");

        engine.redownload_torrent(&hash);

        // Wait until async removal + deletion + re-add finishes cleanly
        let (torrents, _) = wait_for_snapshot(&engine, Duration::from_secs(6), |torrents, _| {
            !payload_path.exists()
                && torrents
                    .iter()
                    .any(|t| t.info_hash == hash && !t.is_paused)
        })
        .expect("redownload completed without racing or dropping torrent");
        assert_eq!(torrents.len(), 1);
        assert!(!payload_path.exists());

        engine.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_initial_proxy_config_and_invalid_proxy_fallback() {
        let tmp = unique_test_dir("proxy");
        let mut cfg = offline_test_config();
        cfg.download_limit = 1024 * 1024;
        cfg.upload_limit = 512 * 1024;
        cfg.proxy = ProxySettings {
            proxy_type: ProxyType::Socks5,
            host: "127.0.0.1".to_string(),
            port: 1080,
            username: String::new(),
            password: String::new(),
            proxy_peer_connections: true,
            proxy_hostnames: true,
        };

        let engine = TorrentEngine::start_with_config(tmp.join("resume"), cfg)
            .expect("start engine with initial proxy");

        // Empty host with proxy enabled must degrade safely without crashing
        engine.apply_proxy(ProxySettings {
            proxy_type: ProxyType::Http,
            host: "   ".to_string(),
            port: 8080,
            username: String::new(),
            password: String::new(),
            proxy_peer_connections: true,
            proxy_hostnames: true,
        });

        let hash = engine
            .add_magnet(
                "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=TestItem".into(),
                tmp.join("dl").to_string_lossy().into_owned(),
                true,
                true,
            )
            .expect("add magnet paused");
        assert_eq!(hash, "0123456789abcdef0123456789abcdef01234567");

        let (torrents, _) = wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, _| {
            torrents.iter().any(|t| t.info_hash == hash)
        })
        .expect("magnet appears in snapshot");
        // Metadata-less magnet must report unknown ETA (-1), not 0 ("Done")
        assert_eq!(torrents[0].eta_secs, -1);

        engine.remove_torrent(&hash, false);
        engine.shutdown();

        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_inspect_and_add_gio_mangled_magnet_uri() {
        let mangled =
            "magnet:///?xt=urn:btih:fedcba9876543210fedcba9876543210fedcba98&dn=GioMangled";
        let preview = TorrentEngine::inspect_magnet_uri(mangled)
            .expect("GIO-mangled magnet:///? URI should normalize and inspect cleanly");
        assert!(preview.is_magnet);
        assert_eq!(preview.name, "GioMangled");
        assert_eq!(
            preview.info_hash,
            "fedcba9876543210fedcba9876543210fedcba98"
        );

        let tmp = unique_test_dir("gio-magnet");
        let engine = TorrentEngine::start_with_config(tmp.join("resume"), offline_test_config())
            .expect("start engine");
        let hash = engine
            .add_magnet(
                mangled.to_string(),
                tmp.join("dl").to_string_lossy().into_owned(),
                true,
                true,
            )
            .expect("add GIO-mangled magnet");
        assert_eq!(hash, "fedcba9876543210fedcba9876543210fedcba98");
        engine.remove_torrent(&hash, false);
        engine.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_pad_files_are_filtered_and_real_indices_preserved() {
        let tmp = unique_test_dir("pad-files");
        let torrent_path = tmp.join("padded.torrent");

        // Build a BEP-47 multi-file torrent:
        //   index 0: readme.txt (4096 B)
        //   index 1: .pad/12288 (12288 B, attr="p")
        //   index 2: payload.bin (16384 B)
        let piece_len = 16384usize;
        let num_pieces = 2usize;
        let pieces = vec![0x33u8; num_pieces * 20];

        let mut info = Vec::new();
        info.push(b'd');
        info.extend_from_slice(&bencode_bytes(b"files"));
        info.push(b'l');

        // index 0: readme.txt
        info.push(b'd');
        info.extend_from_slice(&bencode_bytes(b"length"));
        info.extend_from_slice(b"i4096e");
        info.extend_from_slice(&bencode_bytes(b"path"));
        info.push(b'l');
        info.extend_from_slice(&bencode_bytes(b"readme.txt"));
        info.push(b'e');
        info.push(b'e');

        // index 1: BEP-47 pad file (keys sorted: attr < length < path)
        info.push(b'd');
        info.extend_from_slice(&bencode_bytes(b"attr"));
        info.extend_from_slice(&bencode_bytes(b"p"));
        info.extend_from_slice(&bencode_bytes(b"length"));
        info.extend_from_slice(b"i12288e");
        info.extend_from_slice(&bencode_bytes(b"path"));
        info.push(b'l');
        info.extend_from_slice(&bencode_bytes(b".pad"));
        info.extend_from_slice(&bencode_bytes(b"12288"));
        info.push(b'e');
        info.push(b'e');

        // index 2: payload.bin
        info.push(b'd');
        info.extend_from_slice(&bencode_bytes(b"length"));
        info.extend_from_slice(b"i16384e");
        info.extend_from_slice(&bencode_bytes(b"path"));
        info.push(b'l');
        info.extend_from_slice(&bencode_bytes(b"payload.bin"));
        info.push(b'e');
        info.push(b'e');

        info.push(b'e'); // end files list
        info.extend_from_slice(&bencode_bytes(b"name"));
        info.extend_from_slice(&bencode_bytes(b"PaddedSample"));
        info.extend_from_slice(&bencode_bytes(b"piece length"));
        info.extend_from_slice(format!("i{piece_len}e").as_bytes());
        info.extend_from_slice(&bencode_bytes(b"pieces"));
        info.extend_from_slice(&bencode_bytes(&pieces));
        info.push(b'e');

        let mut root = Vec::new();
        root.push(b'd');
        root.extend_from_slice(&bencode_bytes(b"info"));
        root.extend_from_slice(&info);
        root.push(b'e');
        std::fs::write(&torrent_path, root).expect("write padded torrent");

        let preview = TorrentEngine::inspect_torrent_file(torrent_path.to_str().unwrap())
            .expect("inspect padded torrent");
        assert_eq!(preview.files.len(), 2, "pad file must be hidden from preview");
        assert_eq!(preview.total_size, 4096 + 16384, "total_size must exclude pad bytes");
        assert_eq!(preview.files[0].index, 0);
        assert!(preview.files[0].path.ends_with("readme.txt"));
        assert_eq!(preview.files[1].index, 2, "real libtorrent index must be preserved");
        assert!(preview.files[1].path.ends_with("payload.bin"));

        let engine = TorrentEngine::start_with_config(tmp.join("resume"), offline_test_config())
            .expect("start engine");
        // Simulate AddDialog building priority slots keyed by real libtorrent index:
        // index 0 -> Normal, index 1 (pad) -> Normal, index 2 -> Skip
        let hash = engine
            .add_torrent_file(
                torrent_path.to_string_lossy().into_owned(),
                tmp.join("dl").to_string_lossy().into_owned(),
                vec![FilePriority::Normal, FilePriority::Normal, FilePriority::Skip],
                true,
                true,
            )
            .expect("add padded torrent");
        engine.watch_details(Some(hash.clone()));

        let (_, details) = wait_for_snapshot(&engine, Duration::from_secs(5), |_, det| {
            det.as_ref().is_some_and(|d| {
                d.summary.info_hash == hash
                    && d.files.len() == 2
                    && d.files[1].priority == FilePriority::Skip
            })
        })
        .expect("padded torrent details received");
        let det = details.unwrap();
        assert_eq!(det.summary.total_size, 4096 + 16384);
        assert_eq!(det.summary.total_wanted, 4096);
        assert_eq!(det.files[0].index, 0);
        assert_eq!(det.files[0].priority, FilePriority::Normal);
        assert_eq!(det.files[1].index, 2);
        assert_eq!(det.files[1].priority, FilePriority::Skip);

        // Changing priority via the preserved real file_index (2) must target payload.bin
        engine.set_file_priority(&hash, 2, FilePriority::High);
        let (_, updated) = wait_for_snapshot(&engine, Duration::from_secs(5), |_, det| {
            det.as_ref().is_some_and(|d| {
                d.summary.info_hash == hash
                    && d.files.len() == 2
                    && d.files[1].priority == FilePriority::High
                    && d.summary.total_wanted == 4096 + 16384
            })
        })
        .expect("priority update and total_wanted applied to real file index 2");
        assert_eq!(updated.unwrap().summary.total_wanted, 4096 + 16384);

        engine.remove_torrent(&hash, false);
        engine.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    fn sha1_digest(data: &[u8]) -> [u8; 20] {
        let mut h: [u32; 5] = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0];
        let bit_len = (data.len() as u64) * 8;
        let mut padded = data.to_vec();
        padded.push(0x80);
        while (padded.len() % 64) != 56 {
            padded.push(0);
        }
        padded.extend_from_slice(&bit_len.to_be_bytes());

        for chunk in padded.chunks_exact(64) {
            let mut w = [0u32; 80];
            for i in 0..16 {
                w[i] = u32::from_be_bytes([
                    chunk[i * 4],
                    chunk[i * 4 + 1],
                    chunk[i * 4 + 2],
                    chunk[i * 4 + 3],
                ]);
            }
            for i in 16..80 {
                w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
            }
            let [mut a, mut b, mut c, mut d, mut e] = h;
            for (i, &wi) in w.iter().enumerate() {
                let (f, k) = match i {
                    0..=19 => ((b & c) | ((!b) & d), 0x5A827999),
                    20..=39 => (b ^ c ^ d, 0x6ED9EBA1),
                    40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1BBCDC),
                    _ => (b ^ c ^ d, 0xCA62C1D6),
                };
                let temp = a
                    .rotate_left(5)
                    .wrapping_add(f)
                    .wrapping_add(e)
                    .wrapping_add(k)
                    .wrapping_add(wi);
                e = d;
                d = c;
                c = b.rotate_left(30);
                b = a;
                a = temp;
            }
            h[0] = h[0].wrapping_add(a);
            h[1] = h[1].wrapping_add(b);
            h[2] = h[2].wrapping_add(c);
            h[3] = h[3].wrapping_add(d);
            h[4] = h[4].wrapping_add(e);
        }
        let mut out = [0u8; 20];
        for (i, word) in h.iter().enumerate() {
            out[i * 4..i * 4 + 4].copy_from_slice(&word.to_be_bytes());
        }
        out
    }

    #[test]
    fn test_existing_files_verify_and_transition_directly_to_seeding() {
        let tmp = unique_test_dir("seed-existing");
        let release_dir = tmp.join("releases");
        std::fs::create_dir_all(&release_dir).expect("create release dir");

        let piece_len = 16384usize;
        let payload: Vec<u8> = (0..(piece_len * 2))
            .map(|i| ((i * 31 + 17) & 0xFF) as u8)
            .collect();
        let iso_path = release_dir.join("AnduinOS-Demo.iso");
        std::fs::write(&iso_path, &payload).expect("write existing iso");

        let mut pieces = Vec::with_capacity(40);
        for piece in payload.chunks(piece_len) {
            pieces.extend_from_slice(&sha1_digest(piece));
        }

        let mut info = Vec::new();
        info.push(b'd');
        info.extend_from_slice(&bencode_bytes(b"length"));
        info.extend_from_slice(format!("i{}e", payload.len()).as_bytes());
        info.extend_from_slice(&bencode_bytes(b"name"));
        info.extend_from_slice(&bencode_bytes(b"AnduinOS-Demo.iso"));
        info.extend_from_slice(&bencode_bytes(b"piece length"));
        info.extend_from_slice(format!("i{piece_len}e").as_bytes());
        info.extend_from_slice(&bencode_bytes(b"pieces"));
        info.extend_from_slice(&bencode_bytes(&pieces));
        info.push(b'e');

        let mut root = Vec::new();
        root.push(b'd');
        root.extend_from_slice(&bencode_bytes(b"info"));
        root.extend_from_slice(&info);
        root.push(b'e');

        let torrent_path = release_dir.join("AnduinOS-Demo.torrent");
        std::fs::write(&torrent_path, &root).expect("write torrent");

        let engine = TorrentEngine::start_with_config(tmp.join("resume"), offline_test_config())
            .expect("start engine");
        let hash = engine
            .add_torrent_file(
                torrent_path.to_string_lossy().into_owned(),
                release_dir.to_string_lossy().into_owned(),
                Vec::new(),
                false,
                true,
            )
            .expect("add existing-file torrent");

        let rx = engine.event_receiver();
        let deadline = Instant::now() + Duration::from_secs(8);
        let mut seeded = None;
        let mut saw_finished_notif = false;
        while Instant::now() < deadline {
            match rx.try_recv() {
                Ok(EngineEvent::TorrentFinished { .. }) => {
                    saw_finished_notif = true;
                }
                Ok(EngineEvent::Snapshot { torrents, .. }) => {
                    if let Some(t) = torrents.into_iter().find(|t| t.info_hash == hash) {
                        if t.state == TorrentState::Seeding && t.total_done == payload.len() as i64 {
                            seeded = Some(t);
                            break;
                        }
                    }
                }
                _ => thread::sleep(Duration::from_millis(40)),
            }
        }

        let summary = seeded.expect("existing ISO must hash-verify and enter Seeding directly");
        assert!(summary.progress >= 0.999);
        assert_eq!(summary.total_size, payload.len() as i64);
        assert_eq!(summary.total_wanted, payload.len() as i64);
        assert!(!saw_finished_notif, "0-byte local verify should not fire Download Complete");
        assert_eq!(
            std::fs::read(&iso_path).expect("read back iso"),
            payload,
            "existing ISO file bytes must stay untouched"
        );

        engine.remove_torrent(&hash, false);
        engine.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_redownload_immediate_shutdown_preserves_torrent_on_restart() {
        let tmp = unique_test_dir("redownload-shutdown");
        let resume_dir = tmp.join("resume");
        let save_dir = tmp.join("downloads");
        std::fs::create_dir_all(&save_dir).expect("create save dir");

        let payload_path = save_dir.join("retry.bin");
        std::fs::write(&payload_path, vec![0xBBu8; 4096]).expect("write existing payload");

        let torrent_path = tmp.join("retry.torrent");
        let raw = make_raw_torrent(b"retry.bin", b"", b"", None, 4096);
        std::fs::write(&torrent_path, raw).expect("write torrent");

        let hash = {
            let engine =
                TorrentEngine::start_with_config(resume_dir.clone(), offline_test_config())
                    .expect("start engine 1");
            let hash = engine
                .add_torrent_file(
                    torrent_path.to_string_lossy().into_owned(),
                    save_dir.to_string_lossy().into_owned(),
                    vec![FilePriority::Normal],
                    true,
                    true,
                )
                .expect("add torrent");
            engine.add_tracker(&hash, "http://127.0.0.1:9111/announce", 0);
            engine.set_torrent_limits(&hash, 64 * 1024, 32 * 1024);

            wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, _| {
                torrents.iter().any(|t| t.info_hash == hash)
            })
            .expect("torrent visible before redownload");

            // Trigger redownload and shut down immediately before async deletion finishes
            engine.redownload_torrent(&hash);
            engine.shutdown();
            hash
        };

        assert!(
            resume_dir.join(format!("{hash}.resume")).is_file(),
            "in-flight redownload must persist resume file on shutdown"
        );
        assert!(
            resume_dir.join(format!("{hash}.torrent")).is_file(),
            "in-flight redownload must persist torrent metadata on shutdown"
        );

        let engine2 = TorrentEngine::start_with_config(resume_dir.clone(), offline_test_config())
            .expect("start engine 2");
        engine2.watch_details(Some(hash.clone()));
        let (_, details2) = wait_for_snapshot(&engine2, Duration::from_secs(5), |torrents, det| {
            torrents.iter().any(|t| t.info_hash == hash)
                && det
                    .as_ref()
                    .is_some_and(|d| d.summary.info_hash == hash)
        })
        .expect("torrent must be restored after quitting mid-redownload");
        let det2 = details2.unwrap();
        assert_eq!(det2.summary.download_limit, 64 * 1024);
        assert_eq!(det2.summary.upload_limit, 32 * 1024);
        assert!(det2
            .trackers
            .iter()
            .any(|t| t.url == "http://127.0.0.1:9111/announce"));

        engine2.remove_torrent(&hash, false);
        engine2.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_duplicate_magnet_merges_trackers_without_overwriting_existing() {
        let tmp = unique_test_dir("dup-magnet");
        let save_dir_a = tmp.join("dir_a");
        let save_dir_b = tmp.join("dir_b");
        std::fs::create_dir_all(&save_dir_a).expect("create dir a");
        std::fs::create_dir_all(&save_dir_b).expect("create dir b");

        let engine = TorrentEngine::start_with_config(tmp.join("resume"), offline_test_config())
            .expect("start engine");

        let hash_hex = "1111111111222222222233333333334444444444";
        let uri_a = format!(
            "magnet:?xt=urn:btih:{hash_hex}&dn=DupTest&tr=http%3A%2F%2F127.0.0.1%3A9001%2Fannounce"
        );
        let uri_b = format!(
            "magnet:?xt=urn:btih:{hash_hex}&dn=DupTest&tr=http%3A%2F%2F127.0.0.1%3A9001%2Fannounce&tr=http%3A%2F%2F127.0.0.1%3A9002%2Fannounce"
        );

        let h1 = engine
            .add_magnet(
                uri_a,
                save_dir_a.to_string_lossy().into_owned(),
                true,
                true,
            )
            .expect("add first magnet");
        assert_eq!(h1, hash_hex);

        // Re-adding the same magnet with a different save path & new tracker must merge trackers only
        let h2 = engine
            .add_magnet(
                uri_b,
                save_dir_b.to_string_lossy().into_owned(),
                false,
                false,
            )
            .expect("add duplicate magnet");
        assert_eq!(h2, hash_hex);

        engine.watch_details(Some(h1.clone()));
        let (torrents, details) =
            wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, det| {
                torrents.len() == 1
                    && det.as_ref().is_some_and(|d| {
                        d.summary.info_hash == hash_hex && d.trackers.len() >= 2
                    })
            })
            .expect("duplicate magnet merged trackers");
        assert_eq!(torrents.len(), 1);
        let det = details.unwrap();
        assert_eq!(det.summary.save_path, save_dir_a.to_string_lossy());
        assert!(det.summary.is_paused, "existing paused state must remain intact");
        assert!(det
            .trackers
            .iter()
            .any(|t| t.url == "http://127.0.0.1:9001/announce"));
        assert!(det
            .trackers
            .iter()
            .any(|t| t.url == "http://127.0.0.1:9002/announce"));

        engine.remove_torrent(&h1, false);
        engine.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_remove_torrent_does_not_resurrect_after_pending_resume_save() {
        let tmp = unique_test_dir("remove-race");
        let resume_dir = tmp.join("resume");
        let save_dir = tmp.join("downloads");
        let torrent_path = tmp.join("race.torrent");
        let raw = make_raw_torrent(b"race.bin", b"", b"", None, 4096);
        std::fs::write(&torrent_path, raw).expect("write torrent");

        let hash = {
            let engine =
                TorrentEngine::start_with_config(resume_dir.clone(), offline_test_config())
                    .expect("start engine 1");
            let hash = engine
                .add_torrent_file(
                    torrent_path.to_string_lossy().into_owned(),
                    save_dir.to_string_lossy().into_owned(),
                    vec![FilePriority::Normal],
                    false,
                    true,
                )
                .expect("add torrent");

            wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, _| {
                torrents.iter().any(|t| t.info_hash == hash)
            })
            .expect("torrent present");

            // Queue async save_resume_data via pause + limits, then immediately remove
            engine.set_torrent_limits(&hash, 128 * 1024, 64 * 1024);
            engine.pause_torrent(&hash);
            engine.remove_torrent(&hash, false);

            wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, _| {
                torrents.is_empty()
            })
            .expect("torrent removed from live list");

            // Give libtorrent time to emit any late save_resume_data_alert before shutdown
            thread::sleep(Duration::from_millis(400));
            engine.shutdown();
            hash
        };

        assert!(
            !resume_dir.join(format!("{hash}.resume")).exists(),
            "late save_resume_data_alert must not resurrect .resume file"
        );
        assert!(
            !resume_dir.join(format!("{hash}.torrent")).exists(),
            "removed torrent metadata must not remain"
        );

        let engine2 = TorrentEngine::start_with_config(resume_dir, offline_test_config())
            .expect("start engine 2");
        let (torrents, _) = wait_for_snapshot(&engine2, Duration::from_secs(3), |_, _| true)
            .expect("initial snapshot after restart");
        assert!(
            torrents.is_empty(),
            "removed torrent must not resurrect after restart"
        );
        engine2.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_resume_completed_no_seed_torrent_clears_no_seed_for_recheck() {
        let tmp = unique_test_dir("no-seed-recheck");
        let resume_dir = tmp.join("resume");
        let release_dir = tmp.join("releases");
        std::fs::create_dir_all(&release_dir).expect("create release dir");

        let piece_len = 16384usize;
        let payload: Vec<u8> = (0..(piece_len * 2))
            .map(|i| ((i * 19 + 7) & 0xFF) as u8)
            .collect();
        let iso_path = release_dir.join("VerifyOnly.iso");
        std::fs::write(&iso_path, &payload).expect("write existing iso");

        let mut pieces = Vec::with_capacity(40);
        for piece in payload.chunks(piece_len) {
            pieces.extend_from_slice(&sha1_digest(piece));
        }

        let mut info = Vec::new();
        info.push(b'd');
        info.extend_from_slice(&bencode_bytes(b"length"));
        info.extend_from_slice(format!("i{}e", payload.len()).as_bytes());
        info.extend_from_slice(&bencode_bytes(b"name"));
        info.extend_from_slice(&bencode_bytes(b"VerifyOnly.iso"));
        info.extend_from_slice(&bencode_bytes(b"piece length"));
        info.extend_from_slice(format!("i{piece_len}e").as_bytes());
        info.extend_from_slice(&bencode_bytes(b"pieces"));
        info.extend_from_slice(&bencode_bytes(&pieces));
        info.push(b'e');

        let mut root = Vec::new();
        root.push(b'd');
        root.extend_from_slice(&bencode_bytes(b"info"));
        root.extend_from_slice(&info);
        root.push(b'e');

        let torrent_path = release_dir.join("VerifyOnly.torrent");
        std::fs::write(&torrent_path, &root).expect("write torrent");

        let engine = TorrentEngine::start_with_config(resume_dir.clone(), offline_test_config())
            .expect("start engine");
        // auto_seed = false: verifies existing ISO and auto-pauses when complete
        let hash = engine
            .add_torrent_file(
                torrent_path.to_string_lossy().into_owned(),
                release_dir.to_string_lossy().into_owned(),
                Vec::new(),
                false,
                false,
            )
            .expect("add torrent");

        wait_for_snapshot(&engine, Duration::from_secs(8), |torrents, _| {
            torrents.iter().any(|t| {
                t.info_hash == hash && t.is_paused && t.total_done == payload.len() as i64
            })
        })
        .expect("auto_seed=false torrent should verify and auto-pause at 100%");

        // User explicitly clicks Start Seeding -> must clear no_seed suppression
        engine.resume_torrent(&hash);
        wait_for_snapshot(&engine, Duration::from_secs(5), |torrents, _| {
            torrents
                .iter()
                .any(|t| t.info_hash == hash && t.state == TorrentState::Seeding && !t.is_paused)
        })
        .expect("resumed completed torrent should enter Seeding");

        assert!(
            !std::fs::read_to_string(resume_dir.join("no_seed.list"))
                .unwrap_or_default()
                .contains(&hash),
            "resuming a completed torrent must clear no_seed.list"
        );

        // Force recheck afterwards -> must return to Seeding instead of re-pausing
        engine.force_recheck(&hash);
        thread::sleep(Duration::from_millis(400));
        wait_for_snapshot(&engine, Duration::from_secs(8), |torrents, _| {
            torrents
                .iter()
                .any(|t| t.info_hash == hash && t.state == TorrentState::Seeding && !t.is_paused)
        })
        .expect("rechecked torrent should remain Seeding after user resumed seeding");

        engine.remove_torrent(&hash, false);
        engine.shutdown();
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
