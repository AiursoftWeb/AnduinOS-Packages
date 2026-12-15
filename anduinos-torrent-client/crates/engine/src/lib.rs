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
                run_engine_loop(resume_str, cmd_rx, event_tx, init_tx);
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
    cmd_rx: mpsc::Receiver<EngineCommand>,
    event_tx: Sender<EngineEvent>,
    init_tx: mpsc::Sender<Result<(), String>>,
) {
    let mut session = match ffi::create_session(&resume_dir) {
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
                let is_trying_to_download = !t.is_paused
                    && t.progress < 0.9999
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
            session.redownload_torrent(&hash);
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
    fn test_inspect_invalid_magnet_fails() {
        assert!(TorrentEngine::inspect_magnet_uri("https://example.com").is_err());
    }

    #[test]
    fn test_engine_lifecycle_and_proxy() {
        let tmp = std::env::temp_dir().join(format!(
            "anduinos-torrent-test-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&tmp);

        let engine = TorrentEngine::start(tmp.clone()).expect("start engine");
        engine.apply_global_limits(1024 * 1024, 512 * 1024);
        engine.apply_proxy(ProxySettings {
            proxy_type: ProxyType::Socks5,
            host: "127.0.0.1".to_string(),
            port: 1080,
            username: String::new(),
            password: String::new(),
            proxy_peer_connections: true,
            proxy_hostnames: true,
        });

        let hash = engine
            .add_magnet(
                "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=TestItem".into(),
                tmp.to_string_lossy().into_owned(),
                true,
                true,
            )
            .expect("add magnet paused");
        assert_eq!(hash, "0123456789abcdef0123456789abcdef01234567");

        engine.add_tracker(&hash, "udp://tracker.opentrackr.org:1337/announce", 0);
        engine.pause_torrent(&hash);
        engine.remove_torrent(&hash, false);
        engine.shutdown();

        let _ = std::fs::remove_dir_all(&tmp);
    }
}
